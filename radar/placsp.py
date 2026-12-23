"""Licitaciones públicas: Plataforma de Contratación del Sector Público (PLACSP).

Se lee el feed oficial de "licitaciones publicadas en los perfiles del contratante"
(formato CODICE), que se publica de dos maneras con los mismos datos:

- Ficheros mensuales ZIP, regenerados cada madrugada: cubren todo el mes. Son la base del índice.
  Un mes completo pesa ~190 MB y el servidor va a ~300 KB/s y corta a los ~11 minutos, así que se
  aprovecha lo que haya llegado y el resto se pide por páginas. El límite es por conexión.
- Páginas ATOM de ~9 MB con unos cientos de actualizaciones. En día laborable una página cubre
  alrededor de UNA HORA, así que solo sirven para completar lo más reciente.

De día el servidor baja a ~50 KB/s y una carga completa llevaría horas. Por eso una tarea de GitHub la
hace de madrugada y guarda el índice en la rama `datos` (INDICE_PUBLICADO), que es lo que leen la web y el aviso.

Una dirección que no existe responde 200 con una página HTML, no 404.

Se publica por tandas, normalmente una cada noche, pero a veces tarda más de una semana (la del
22/12/2026 traía desde el día 15). Por eso cada licitación lleva dos fechas: `actualizado` (cuándo
cambió) y `publicado` (la tanda en la que salió). Para saber qué es nuevo hay que usar la segunda.

Más información: https://www.hacienda.gob.es/es-ES/GobiernoAbierto/Datos%20Abiertos/Paginas/licitaciones_plataforma_contratacion.aspx
"""
from __future__ import annotations

import gzip
import io
import json
import os
import re
import struct
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urljoin

import httpx

from .comunidades import COMUNIDADES, clave_comunidad, comunidad_de_nuts, nuts_de
from .util import contiene_palabras, hoy, http

SERVIDORES = ("https://contrataciondelestado.es", "https://contrataciondelsectorpublico.gob.es")  # mismos datos
FEED = SERVIDORES[0] + "/sindicacion/sindicacion_643/licitacionesPerfilesContratanteCompleto3.atom"
FEED_MES = FEED.removesuffix(".atom") + "_{:%Y%m}.zip"
MAX_PAGINAS = 100                     # una semana acumulada son ~40
SIMULTANEAS = 4                       # páginas a la vez
MINIMO_APROVECHABLE = 20_000_000      # bytes de un fichero mensual cortado; con menos se reintenta
INDICE_PUBLICADO = os.environ.get(
    "RADAR_INDICE_URL", "https://raw.githubusercontent.com/Alejandrouxp/radar-gestorias/datos/licitaciones.json.gz")
MAX_DIAS_SIN_COMPROBAR = 2            # con un índice más viejo hay que ir a la fuente oficial
FUENTE = "Plataforma de Contratación del Sector Público (Ministerio de Hacienda)"

NS = {
    "a": "http://www.w3.org/2005/Atom",
    "cbc": "urn:dgpe:names:draft:codice:schema:xsd:CommonBasicComponents-2",
    "cac": "urn:dgpe:names:draft:codice:schema:xsd:CommonAggregateComponents-2",
    "ext": "urn:dgpe:names:draft:codice-place-ext:schema:xsd:CommonAggregateComponents-2",
    "cbcext": "urn:dgpe:names:draft:codice-place-ext:schema:xsd:CommonBasicComponents-2",
}

ESTADOS = {"PRE": "anuncio previo", "PUB": "en plazo", "EV": "pendiente de adjudicación",
           "ADJ": "adjudicada", "RES": "resuelta", "ANUL": "anulada"}
TIPOS_CONTRATO = {"1": "suministros", "2": "servicios", "3": "obras", "21": "gestión de servicios públicos",
                  "22": "concesión de servicios", "31": "concesión de obras públicas", "32": "concesión de obras",
                  "7": "administrativo especial", "8": "privado", "50": "patrimonial", "999": "otros"}



def _txt(el, ruta: str) -> str | None:
    x = el.find(ruta, NS)
    return x.text.strip() if x is not None and x.text else None


def _parse_entry(e) -> dict | None:
    cfs = e.find("ext:ContractFolderStatus", NS)
    if cfs is None:
        return None
    proyecto = cfs.find("cac:ProcurementProject", NS)
    nuts = None
    cpvs: list[str] = []
    importe = None
    tipo = None
    if proyecto is not None:
        nuts = _txt(proyecto, "cac:RealizedLocation/cbc:CountrySubentityCode")
        cpvs = [x.text for x in proyecto.findall("cac:RequiredCommodityClassification/cbc:ItemClassificationCode", NS) if x.text]
        imp = _txt(proyecto, "cac:BudgetAmount/cbc:TaxExclusiveAmount") or _txt(proyecto, "cac:BudgetAmount/cbc:EstimatedOverallContractAmount")
        importe = float(imp) if imp else None
        tipo = _txt(proyecto, "cbc:TypeCode")
    lugar = _txt(proyecto, "cac:RealizedLocation/cbc:CountrySubentity") if proyecto is not None else None
    fin = _txt(cfs, "cac:TenderingProcess/cac:TenderSubmissionDeadlinePeriod/cbc:EndDate")
    hora = _txt(cfs, "cac:TenderingProcess/cac:TenderSubmissionDeadlinePeriod/cbc:EndTime")
    estado = _txt(cfs, "cbcext:ContractFolderStatusCode")
    link = e.find("a:link", NS)
    return {
        "id": _txt(e, "a:id"),
        "expediente": _txt(cfs, "cbc:ContractFolderID"),
        "titulo": (_txt(e, "a:title") or "").strip(),
        "organo": _txt(cfs, "ext:LocatedContractingParty/cac:Party/cac:PartyName/cbc:Name"),
        "estado": ESTADOS.get(estado or "", estado),
        "_estado": estado,
        "tipo_contrato": TIPOS_CONTRATO.get(tipo or "", tipo),
        "importe_sin_iva_eur": importe,
        "cpv": cpvs,
        "lugar": lugar,
        "nuts": nuts,
        "comunidad": COMUNIDADES[c][0] if (c := comunidad_de_nuts(nuts)) else None,
        "fin_presentacion": fin,
        "hora_fin": hora,
        "actualizado": _txt(e, "a:updated"),
        "enlace": link.get("href") if link is not None else None,
    }


def _en_plazo(d: dict) -> bool:
    return d["_estado"] == "PUB" and (d["fin_presentacion"] or "") >= hoy().isoformat()


class NoPublicado(OSError):
    """El servidor responde, pero con una página HTML en lugar del fichero."""


def _con_reintentos(url: str, leer, intentos: int = 4, espera: float = 20):
    """Llama a leer(url), alternando los dos servidores oficiales. Un 404 no se reintenta."""
    for n in range(1, intentos + 1):
        try:
            return leer(url.replace(SERVIDORES[0], SERVIDORES[(n - 1) % 2]))
        except (httpx.HTTPError, OSError, ET.ParseError) as ex:
            no_existe = isinstance(ex, httpx.HTTPStatusError) and ex.response.status_code == 404
            if no_existe or n == intentos:
                raise
            time.sleep(espera * (n // 2))
    raise AssertionError


def descargar_mes(mes: date, destino: Path) -> bool:
    """Baja el ZIP de un mes, quizá cortado (ver leer_mes). False si no está publicado."""
    def bajar(url):
        with http().stream("GET", url) as r:
            r.raise_for_status()
            with destino.open("wb") as f:
                try:
                    for trozo in r.iter_bytes(1 << 20):
                        f.write(trozo)
                except httpx.TransportError:
                    if f.tell() < MINIMO_APROVECHABLE:
                        raise
        with destino.open("rb") as f:
            firma = f.read(4)
        if firma != b"PK\3\4":
            raise NoPublicado(url)
    try:
        _con_reintentos(FEED_MES.format(mes), bajar)
    except NoPublicado:
        return False
    except httpx.HTTPStatusError as ex:
        if ex.response.status_code == 404:
            return False
        raise
    return True


def _leer_feed(f, enlaces: dict | None = None):
    """Recorre las licitaciones de un ATOM sin cargarlo entero. En `enlaces` deja los de la cabecera (next...)."""
    a = f"{{{NS['a']}}}"
    publicado, raiz, en_entrada = None, None, False
    for evento, el in ET.iterparse(f, events=("start", "end")):
        if raiz is None:
            raiz = el
            if el.tag != a + "feed":
                raise NoPublicado(el.tag)
        if el.tag == a + "entry":
            en_entrada = evento == "start"
            if evento == "end":
                if d := _parse_entry(el):
                    yield {**d, "publicado": publicado}
                raiz.clear()
        elif evento == "end" and not en_entrada:
            if el.tag == a + "updated":
                publicado = (el.text or "").strip() or None
            elif el.tag == a + "link" and enlaces is not None:
                enlaces[el.get("rel")] = el.get("href")


def _miembros(fichero: Path):
    """(nombre, contenido) de cada fichero de un ZIP, en orden. Si está cortado, acaba en (nombre, None).

    Se leen las cabeceras locales porque el índice de un ZIP va al final: en uno cortado, zipfile no puede.
    """
    nombre = ""
    with fichero.open("rb") as f:
        while True:
            c = f.read(30)
            if c[:4] in (b"PK\1\2", b"PK\5\6"):  # índice final: están todos
                return
            if len(c) < 30:
                break
            firma, _, marcas, metodo, _, _, crc, tam, _, n, extra = struct.unpack("<4sHHHHHIIIHH", c)
            if firma != b"PK\3\4" or marcas & 8 or metodo not in (0, 8):
                raise OSError("formato de ZIP inesperado")
            nombre = f.read(n).decode("utf-8", "replace")
            f.read(extra)
            datos = f.read(tam)
            if len(datos) < tam:
                break
            datos = zlib.decompress(datos, -15) if metodo == 8 else datos
            if zlib.crc32(datos) != crc:
                raise OSError("ZIP dañado")
            yield nombre, datos
    yield nombre, None


def _siguiente_probable(url: str) -> str | None:
    """Las páginas de una tanda se numeran: X.atom, X_1.atom, X_2.atom... Así se pueden pedir varias a la vez."""
    m = re.fullmatch(r"(.*_\d{8}_\d{6})(?:_(\d+))?\.atom", url)
    return f"{m[1]}_{int(m[2] or 0) + 1}.atom" if m else None


def _tanda(nombre: str) -> str:
    """'..._20261127_201859_2.atom' -> '20261127_201859'. La página de cabecera no lleva: ''."""
    m = re.search(r"_(\d{8}_\d{6})(?:_\d+)?\.atom$", nombre)
    return m[1] if m else ""


def leer_mes(fichero: Path, recibir) -> tuple[bool, str, str | None]:
    """Pasa cada licitación del fichero a recibir(d).

    Devuelve (completo, sin_huecos, anterior): hasta qué fecha de actualización no falta nada, y la
    dirección de la página que sigue hacia atrás a la más antigua del fichero.
    """
    hasta: dict[str, str] = {}      # tanda -> actualización más reciente
    nombres, siguientes, completo, ultima = set(), set(), True, ""
    for nombre, datos in _miembros(fichero):
        ultima = max(ultima, _tanda(nombre))
        if datos is None:
            completo = False
            break
        enlaces: dict = {}
        nombres.add(nombre.rsplit("/", 1)[-1])
        for d in _leer_feed(io.BytesIO(datos), enlaces):
            recibir(d)
            t = _tanda(nombre)
            hasta[t] = max(hasta.get(t, ""), d["actualizado"] or "")
        if enlaces.get("next"):
            siguientes.add(urljoin(FEED, enlaces["next"]))   # en los ZIP vienen relativos
    # Cortado: la última tanda puede estar a medias, y la cabecera es más nueva que lo que falta
    fiables = [h for t, h in hasta.items() if completo or (t and t < ultima)]
    if not fiables:
        raise OSError("fichero mensual sin datos aprovechables")
    fuera = [u for u in siguientes if u.rsplit("/", 1)[-1] not in nombres]
    if not completo:   # descarta los enlaces que llevan a la parte que falta
        fuera = [u for u in fuera if _tanda(u) < min(t for t in hasta if t)]
    return completo, max(fiables), min(fuera, key=_tanda, default=None)


class _Indice:
    """Índice en memoria de licitaciones, alimentado en segundo plano desde el feed oficial.

    Cada `refresco` segundos lee el índice publicado en GitHub. Solo si falta o es viejo va a la
    fuente oficial: la página más reciente, los ficheros mensuales y las páginas posteriores.
    """

    def __init__(self, refresco: int = 3600):
        self.refresco = refresco
        self.datos: dict[str, dict] = {}
        self.desde: str | None = None      # fecha de actualización más antigua cubierta
        self.hasta: str | None = None      # más reciente
        self.publicado: str | None = None    # última tanda oficial leída
        self.comprobado: str | None = None   # último día en que se llegó al final del feed oficial
        self._sin_huecos: str | None = None  # hasta aquí no falta nada: las páginas se leen de más nueva a más vieja
        self.cargando = False
        self.error: str | None = None
        self._lock = threading.Lock()
        self._hilo: threading.Thread | None = None

    def _pagina(self, url: str, intentos: int = 4):
        def leer(u):
            r = http().get(u)
            r.raise_for_status()
            enlaces: dict = {}
            entradas = list(_leer_feed(io.BytesIO(r.content), enlaces))
            return entradas, urljoin(url, enlaces["next"]) if enlaces.get("next") else None
        return _con_reintentos(url, leer, intentos)

    def _paginas(self, url: str | None):
        """Páginas en orden, de más nueva a más vieja, pidiendo por adelantado las que probablemente siguen."""
        with ThreadPoolExecutor(SIMULTANEAS) as ex:
            pedidas: dict = {}
            try:
                while url:
                    futuro = pedidas.pop(url, None)
                    prevista = url
                    for _ in range(SIMULTANEAS - 1):
                        prevista = _siguiente_probable(prevista)
                        if not prevista:
                            break
                        if prevista not in pedidas:
                            pedidas[prevista] = ex.submit(self._pagina, prevista, 1)
                    try:
                        entradas, url = futuro.result() if futuro else self._pagina(url)
                    except (httpx.HTTPError, OSError, ET.ParseError):
                        if futuro is None:
                            raise
                        entradas, url = self._pagina(url)
                    yield entradas, url
            finally:
                for f in pedidas.values():
                    f.cancel()

    def cargar_meses(self) -> None:
        """Lee el mes actual y el anterior. Solo conserva lo que sigue en plazo: el resto son cientos de miles."""
        primero = hoy().replace(day=1)
        anterior = (primero - timedelta(days=1)).replace(day=1)
        ultima: dict[str, str] = {}      # id -> fecha de su actualización más reciente
        vivas: dict[str, dict] = {}
        publicado = ""

        def recibir(d: dict) -> None:
            nonlocal publicado
            u = d["actualizado"] or ""
            publicado = max(publicado, d["publicado"] or "")
            if u < ultima.get(d["id"], ""):
                return
            ultima[d["id"]] = u
            if _en_plazo(d):
                vivas[d["id"]] = d
            else:
                vivas.pop(d["id"], None)

        sin_huecos, enlace = None, None
        with tempfile.TemporaryDirectory() as carpeta:
            zips = Path(carpeta, "actual.zip"), Path(carpeta, "anterior.zip")
            with ThreadPoolExecutor(2) as ex:
                hay_actual, hay_anterior = ex.map(descargar_mes, (primero, anterior), zips)
            if hay_actual:
                _, sin_huecos, enlace = leer_mes(zips[0], recibir)
            elif hoy().day > 2:
                raise OSError(f"no está el fichero de {primero:%Y-%m}")
            if not hay_anterior:
                raise OSError(f"no está el fichero de {anterior:%Y-%m}")
            completo, tope, _ = leer_mes(zips[1], recibir)
        if sin_huecos is None:
            sin_huecos = tope            # lo que falte lo trae completar(), desde la cabecera
        elif not completo:
            # falta el final del mes anterior: se lee hacia atrás desde el principio del actual
            if not enlace or not self.cargar(MAX_PAGINAS, parar_en=tope, url=enlace, recibir=recibir):
                raise OSError(f"faltan licitaciones de {anterior:%Y-%m}")
        self._guardar(list(vivas.values()))
        with self._lock:
            self.desde = min(ultima.values())
            self.hasta = max(self.hasta or "", max(ultima.values()))
            self.publicado = max(self.publicado or "", publicado)
            self._sin_huecos = sin_huecos

    def completar(self) -> None:
        """Lee las páginas publicadas después de los ficheros mensuales, sin dejar huecos."""
        if not self.cargar(MAX_PAGINAS, parar_en=self._sin_huecos):
            raise OSError(f"faltan licitaciones: {MAX_PAGINAS} páginas no bastan")
        self._sin_huecos = self.hasta
        self.comprobado = hoy().isoformat()

    def al_dia(self) -> bool:
        limite = (hoy() - timedelta(days=MAX_DIAS_SIN_COMPROBAR)).isoformat()
        return (self.comprobado or "") >= limite

    def exportar(self, fichero: str | Path) -> None:
        with self._lock:
            datos = {"desde": self.desde, "hasta": self.hasta, "publicado": self.publicado,
                     "comprobado": self.comprobado, "sin_huecos": self._sin_huecos,
                     "licitaciones": list(self.datos.values())}
        with gzip.open(fichero, "wt", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False)

    def importar(self, fichero) -> None:
        """Sustituye el índice por el de un fichero (ruta u objeto abierto) hecho con exportar()."""
        with gzip.open(fichero, "rt", encoding="utf-8") as f:
            datos = json.load(f)
        with self._lock:
            self.datos = {d["id"]: d for d in datos["licitaciones"]}
            self.desde, self.hasta, self.publicado = datos["desde"], datos["hasta"], datos["publicado"]
            self.comprobado, self._sin_huecos = datos["comprobado"], datos["sin_huecos"]

    def importar_publicado(self) -> None:
        r = http().get(INDICE_PUBLICADO)
        r.raise_for_status()
        nuevo = _Indice()
        nuevo.importar(io.BytesIO(r.content))
        if (nuevo.hasta or "", nuevo.comprobado or "") > (self.hasta or "", self.comprobado or ""):
            self.importar(io.BytesIO(r.content))

    def actualizar(self) -> None:
        """Pone el índice al día desde la fuente oficial; si está vacío, lo carga entero."""
        if not self._sin_huecos:
            self.cargar_meses()
        self.completar()
        self._purgar()

    def _guardar(self, entradas: list[dict]) -> None:
        with self._lock:
            for d in entradas:
                prev = self.datos.get(d["id"])
                if prev is None or (d["actualizado"] or "") >= (prev["actualizado"] or ""):
                    self.datos[d["id"]] = d
                u = d["actualizado"] or ""
                if u and (self.desde is None or u < self.desde):
                    self.desde = u
                if u and (self.hasta is None or u > self.hasta):
                    self.hasta = u
                self.publicado = max(self.publicado or "", d["publicado"] or "") or None

    def cargar(self, paginas: int, parar_en: str | None = None, url: str = FEED, recibir=None) -> bool:
        """Lee páginas de la más nueva a la más vieja. True si llegó hasta `parar_en` (o al final del feed)."""
        for n, (entradas, url) in enumerate(self._paginas(url), 1):
            if recibir:
                for d in entradas:
                    recibir(d)
            else:
                self._guardar(entradas)
            if not url or (parar_en and entradas and min(e["actualizado"] or "" for e in entradas) <= parar_en):
                return True
            if n >= paginas:
                return False
        return False

    def _bucle(self) -> None:
        while True:
            try:
                self.importar_publicado()
            except Exception as ex:  # noqa: BLE001
                self.error = f"{type(ex).__name__}: {ex}"
            try:
                if not self.al_dia():
                    self.cargando = not self._sin_huecos
                    if self.cargando:
                        self.cargar(1)   # para responder algo enseguida
                    self.actualizar()
                self.error = None
            except Exception as ex:  # noqa: BLE001
                self.error = f"{type(ex).__name__}: {ex}"
            self.cargando = False
            self._purgar()
            time.sleep(self.refresco)

    def _purgar(self) -> None:
        """Deja lo que sigue en plazo y lo publicado en los últimos 7 días, para no crecer sin fin."""
        limite = date.fromordinal(hoy().toordinal() - 7).isoformat()
        with self._lock:
            self.datos = {k: v for k, v in self.datos.items()
                          if _en_plazo(v) or (v["publicado"] or "")[:10] >= limite}

    def arrancar(self) -> None:
        if self._hilo is None:
            self._hilo = threading.Thread(target=self._bucle, daemon=True, name="placsp-indice")
            self._hilo.start()

    def todas(self) -> list[dict]:
        if not self.datos and not self.cargando:
            self.cargar(1)  # primera consulta sin índice: al menos la página más reciente
        with self._lock:
            return list(self.datos.values())

    def cobertura(self) -> dict:
        return {"licitaciones_en_indice": len(self.datos), "actualizadas_desde": self.desde,
                "actualizadas_hasta": self.hasta, "ultima_publicacion": self.publicado,
                "comprobado": self.comprobado, "cargando_en_segundo_plano": self.cargando,
                "ultimo_error": self.error}


INDICE = _Indice()


def buscar_licitaciones(
    texto: str = "",
    comunidad: str | None = None,
    cpv: str | None = None,
    tipo_contrato: str | None = None,
    importe_min: float | None = None,
    importe_max: float | None = None,
    solo_en_plazo: bool = True,
    max_resultados: int = 20,
) -> dict:
    comunidad = clave_comunidad(comunidad)
    nuts = nuts_de(comunidad)
    h = hoy()
    datos = INDICE.todas()
    res = []
    for d in datos:
        if solo_en_plazo:
            if d["_estado"] != "PUB" or not d["fin_presentacion"]:
                continue
            if date.fromisoformat(d["fin_presentacion"]) < h:
                continue
        if texto and not contiene_palabras(d["titulo"] + " " + (d["organo"] or ""), texto):
            continue
        if nuts and not (d["nuts"] or "").startswith(nuts):
            continue
        if cpv:
            pref = "".join(ch for ch in cpv if ch.isdigit())
            if not any(c.startswith(pref) for c in d["cpv"]):
                continue
        if tipo_contrato and (d["tipo_contrato"] or "").lower() != tipo_contrato.strip().lower():
            continue
        if importe_min and (d["importe_sin_iva_eur"] or 0) < float(importe_min):
            continue
        if importe_max and (d["importe_sin_iva_eur"] or 0) > float(importe_max):
            continue
        x = {k: v for k, v in d.items() if not k.startswith("_")}
        if d["fin_presentacion"]:
            x["dias_naturales_restantes"] = (date.fromisoformat(d["fin_presentacion"]) - h).days
        res.append(x)
    res.sort(key=lambda x: x["fin_presentacion"] or "9999")
    return {
        "revisadas": len(datos),
        "cobertura": INDICE.cobertura(),
        "encontradas": len(res),
        "resultados": res[: int(max_resultados)],
        "filtros": {"texto": texto, "comunidad": comunidad, "cpv": cpv, "tipo_contrato": tipo_contrato,
                    "importe_min": importe_min, "importe_max": importe_max, "solo_en_plazo": solo_en_plazo},
        "fuente": FUENTE,
        "aviso": "Se revisan las licitaciones publicadas o actualizadas en los últimos días en la Plataforma de "
                 "Contratación del Sector Público. Algunas comunidades (p. ej. Cataluña, País Vasco, Madrid, "
                 "Andalucía, Galicia, Navarra, La Rioja) tienen además plataformas propias que se agregan con retraso.",
    }


if __name__ == "__main__":  # python -m radar.placsp licitaciones.json.gz
    if Path(sys.argv[1]).exists():
        INDICE.importar(sys.argv[1])
        print("Índice anterior:", INDICE.cobertura(), flush=True)
    INDICE.actualizar()
    INDICE.exportar(sys.argv[1])
    print(INDICE.cobertura())
