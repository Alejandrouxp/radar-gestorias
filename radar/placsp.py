"""Licitaciones públicas: Plataforma de Contratación del Sector Público (PLACSP).

Se lee el feed oficial de "licitaciones publicadas en los perfiles del contratante"
(formato CODICE), que se publica de dos maneras con los mismos datos:

- Ficheros mensuales ZIP, regenerados cada madrugada: cubren todo el mes. Son la base del índice.
- Páginas ATOM de ~9 MB con unos cientos de actualizaciones. En día laborable una página cubre
  alrededor de UNA HORA, así que solo sirven para completar lo más reciente.

Se publica por tandas, normalmente una cada noche, pero a veces tarda más de una semana (la del
22/12/2026 traía desde el día 15). Por eso cada licitación lleva dos fechas: `actualizado` (cuándo
cambió) y `publicado` (la tanda en la que salió). Para saber qué es nuevo hay que usar la segunda.

Más información: https://www.hacienda.gob.es/es-ES/GobiernoAbierto/Datos%20Abiertos/Paginas/licitaciones_plataforma_contratacion.aspx
"""
from __future__ import annotations

import gzip
import io
import json
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta
from pathlib import Path

import httpx

from .comunidades import COMUNIDADES, clave_comunidad, comunidad_de_nuts, nuts_de
from .util import contiene_palabras, hoy, http

SERVIDORES = ("https://contrataciondelestado.es", "https://contrataciondelsectorpublico.gob.es")  # mismos datos
FEED = SERVIDORES[0] + "/sindicacion/sindicacion_643/licitacionesPerfilesContratanteCompleto3.atom"
FEED_MES = FEED.removesuffix(".atom") + "_{:%Y%m}.zip"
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
    """Baja el ZIP de un mes. False si no está publicado."""
    def bajar(url):
        with http().stream("GET", url) as r:
            r.raise_for_status()
            with destino.open("wb") as f:
                for trozo in r.iter_bytes(1 << 20):
                    f.write(trozo)
        if not zipfile.is_zipfile(destino):  # descarga cortada o página de error
            raise OSError("fichero mensual incompleto")
    try:
        _con_reintentos(FEED_MES.format(mes), bajar)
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


def leer_zip(fichero: Path):
    with zipfile.ZipFile(fichero) as z:
        for nombre in z.namelist():
            if nombre.endswith(".atom"):
                with z.open(nombre) as f:
                    yield from _leer_feed(f)


class _Indice:
    """Índice en memoria de licitaciones, alimentado en segundo plano desde el feed oficial.

    Al arrancar lee la página más reciente (para responder enseguida), después los ficheros
    del mes actual y el anterior, y luego refresca la cabeza del feed cada `refresco` segundos.
    """

    def __init__(self, refresco: int = 1800):
        self.refresco = refresco
        self.datos: dict[str, dict] = {}
        self.desde: str | None = None      # fecha de actualización más antigua cubierta
        self.hasta: str | None = None      # más reciente
        self.publicado: str | None = None    # última tanda oficial leída
        self._sin_huecos: str | None = None  # hasta aquí no falta nada: las páginas se leen de más nueva a más vieja
        self.cargando = False
        self.error: str | None = None
        self._lock = threading.Lock()
        self._hilo: threading.Thread | None = None

    def _pagina(self, url: str):
        def leer(u):
            r = http().get(u)
            r.raise_for_status()
            enlaces: dict = {}
            return list(_leer_feed(io.BytesIO(r.content), enlaces)), enlaces.get("next")
        return _con_reintentos(url, leer)

    def cargar_meses(self) -> None:
        """Lee el mes actual y el anterior. Solo conserva lo que sigue en plazo: el resto son cientos de miles."""
        primero = hoy().replace(day=1)
        ultima: dict[str, str] = {}      # id -> fecha de su actualización más reciente
        vivas: dict[str, dict] = {}
        publicado = ""
        with tempfile.TemporaryDirectory() as carpeta:
            zip_mes = Path(carpeta, "mes.zip")
            for mes in ((primero - timedelta(days=1)).replace(day=1), primero):
                if not descargar_mes(mes, zip_mes):
                    if mes == primero and hoy().day <= 2:
                        continue
                    raise OSError(f"no está el fichero de {mes:%Y-%m}")
                for d in leer_zip(zip_mes):
                    u = d["actualizado"] or ""
                    publicado = max(publicado, d["publicado"] or "")
                    if u < ultima.get(d["id"], ""):
                        continue
                    ultima[d["id"]] = u
                    if _en_plazo(d):
                        vivas[d["id"]] = d
                    else:
                        vivas.pop(d["id"], None)
        if not ultima:
            raise OSError("los ficheros mensuales no traen licitaciones")
        # Lo ya leído de la cabeza del feed que se haya cerrado o anulado se resuelve por fecha en _guardar
        self._guardar(list(vivas.values()))
        with self._lock:
            self.desde = min(ultima.values())
            self.hasta = max(self.hasta or "", max(ultima.values()))
            self.publicado = max(self.publicado or "", publicado)
            self._sin_huecos = max(ultima.values())

    def completar(self) -> None:
        """Lee las páginas publicadas después de los ficheros mensuales, sin dejar huecos."""
        paginas = 60   # una semana acumulada son ~25
        if not self.cargar(paginas, parar_en=self._sin_huecos):
            raise OSError(f"faltan licitaciones: {paginas} páginas no bastan")
        self._sin_huecos = self.hasta

    def exportar(self, fichero: str | Path) -> None:
        with self._lock:
            datos = {"desde": self.desde, "hasta": self.hasta, "publicado": self.publicado,
                     "licitaciones": list(self.datos.values())}
        with gzip.open(fichero, "wt", encoding="utf-8") as f:
            json.dump(datos, f, ensure_ascii=False)

    def importar(self, fichero: str | Path) -> None:
        with gzip.open(fichero, "rt", encoding="utf-8") as f:
            datos = json.load(f)
        self._guardar(datos["licitaciones"])
        self.desde, self.hasta, self.publicado = datos["desde"], datos["hasta"], datos["publicado"]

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

    def cargar(self, paginas: int, parar_en: str | None = None) -> bool:
        """Lee páginas de la más nueva a la más vieja. True si llegó hasta `parar_en` (o al final del feed)."""
        url = FEED
        for _ in range(paginas):
            entradas, url = self._pagina(url)
            self._guardar(entradas)
            if not url or (parar_en and entradas and min(e["actualizado"] or "" for e in entradas) <= parar_en):
                return True
        return False

    def _bucle(self) -> None:
        completo = False
        while True:
            self.cargando = not completo
            try:
                if not completo:
                    self.cargar(1)
                    self.cargar_meses()
                    completo = True
                self.completar()
                self.error = None
            except Exception as ex:  # noqa: BLE001
                self.error = f"{type(ex).__name__}: {ex}"
            self.cargando = False
            self._purgar()
            time.sleep(self.refresco)

    def _purgar(self) -> None:
        """Quita licitaciones cuyo plazo terminó hace más de 7 días, para no crecer sin fin."""
        limite = date.fromordinal(hoy().toordinal() - 7).isoformat()
        with self._lock:
            self.datos = {k: v for k, v in self.datos.items()
                          if (v["fin_presentacion"] or "9999") >= limite or (v["actualizado"] or "")[:10] >= limite}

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
                "actualizadas_hasta": self.hasta, "ultima_publicacion": self.publicado, "cargando_en_segundo_plano": self.cargando,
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
    INDICE.cargar_meses()
    print("Ficheros mensuales:", INDICE.cobertura(), flush=True)
    INDICE.completar()
    INDICE.exportar(sys.argv[1])
    print(INDICE.cobertura())
