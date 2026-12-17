"""Licitaciones públicas: Plataforma de Contratación del Sector Público (PLACSP).

Se leen las últimas páginas del feed ATOM oficial de "licitaciones publicadas en los
perfiles del contratante" (formato CODICE). Cada página tiene unos cientos de
actualizaciones (≈ 1-2 días). Un hilo en segundo plano construye un índice en memoria.
Más información: https://www.hacienda.gob.es/es-ES/GobiernoAbierto/Datos%20Abiertos/Paginas/licitaciones_plataforma_contratacion.aspx
"""
from __future__ import annotations

import threading
import xml.etree.ElementTree as ET
from datetime import date

from .comunidades import COMUNIDADES, clave_comunidad, comunidad_de_nuts, nuts_de
from .util import contiene_palabras, hoy, http

FEED = "https://contrataciondelestado.es/sindicacion/sindicacion_643/licitacionesPerfilesContratanteCompleto3.atom"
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


class _Indice:
    """Índice en memoria de licitaciones, alimentado en segundo plano desde el feed oficial.

    Al arrancar lee hacia atrás `paginas_iniciales` páginas (≈ 2 días cada una) para
    cubrir las licitaciones que siguen en plazo, y luego refresca la cabeza del feed
    cada `refresco` segundos.
    """

    def __init__(self, paginas_iniciales: int = 15, refresco: int = 1800):
        self.paginas_iniciales = paginas_iniciales
        self.refresco = refresco
        self.datos: dict[str, dict] = {}
        self.desde: str | None = None      # fecha de actualización más antigua cubierta
        self.hasta: str | None = None      # más reciente
        self.cargando = False
        self.error: str | None = None
        self._lock = threading.Lock()
        self._hilo: threading.Thread | None = None

    def _pagina(self, url: str):
        r = http().get(url)
        r.raise_for_status()
        raiz = ET.fromstring(r.content)
        entradas = [d for e in raiz.findall("a:entry", NS) if (d := _parse_entry(e))]
        sig = next((l.get("href") for l in raiz.findall("a:link", NS) if l.get("rel") == "next"), None)
        return entradas, sig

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

    def cargar(self, paginas: int, parar_en: str | None = None) -> None:
        url = FEED
        for _ in range(paginas):
            entradas, url = self._pagina(url)
            self._guardar(entradas)
            if parar_en and entradas and min(e["actualizado"] or "" for e in entradas) <= parar_en:
                break
            if not url:
                break

    def _bucle(self) -> None:
        import time
        self.cargando = True
        try:
            self.cargar(self.paginas_iniciales)
        except Exception as ex:  # noqa: BLE001
            self.error = f"{type(ex).__name__}: {ex}"
        self.cargando = False
        while True:
            time.sleep(self.refresco)
            try:
                self.cargar(10, parar_en=self.hasta)
                self.error = None
            except Exception as ex:  # noqa: BLE001
                self.error = f"{type(ex).__name__}: {ex}"
            self._purgar()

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
                "actualizadas_hasta": self.hasta, "cargando_en_segundo_plano": self.cargando,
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
