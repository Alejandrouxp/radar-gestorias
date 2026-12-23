"""Ayudas y subvenciones: Base de Datos Nacional de Subvenciones (BDNS / SNPSAP).

API pública: https://www.infosubvenciones.es/bdnstrans/api
Aviso legal de reutilización: https://www.infosubvenciones.es/bdnstrans/GE/es/avisolegal
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import httpx

from .comunidades import COMUNIDADES, clave_comunidad, comunidades_en_texto, nuts_de
from .plazos import calcular_vencimiento
from .util import MESES, Cache, hoy, http, normaliza

API = "https://www.infosubvenciones.es/bdnstrans/api"
WEB = "https://www.infosubvenciones.es/bdnstrans/GE/es/convocatorias/"
FUENTE = "Base de Datos Nacional de Subvenciones (SNPSAP), Ministerio de Hacienda"
_cache = Cache()

TIPOS_BENEFICIARIO = {
    "persona_fisica": 1,       # personas físicas que no desarrollan actividad económica
    "entidad_sin_animo": 2,    # personas jurídicas que no desarrollan actividad económica
    "pyme": 3,                 # pyme y personas físicas que desarrollan actividad económica
    "autonomo": 3,
    "gran_empresa": 4,
}

FINALIDADES = {
    "vivienda": 8, "agricultura": 12, "comercio_turismo_pymes": 14, "cooperacion": 20,
    "cultura": 11, "empleo": 6, "desempleo": 7, "educacion": 10, "industria_energia": 13,
    "infraestructuras": 16, "i+d+i": 17, "otras_economicas": 18, "sanidad": 9,
    "servicios_sociales": 5, "transporte": 15,
}

SIN_SOLICITUD = ("sin plazo de solicitud", "no aplica", "no se requiere solicitud")

_NUMEROS = {
    "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
    "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13,
    "catorce": 14, "quince": 15, "dieciseis": 16, "diecisiete": 17, "dieciocho": 18,
    "diecinueve": 19, "veinte": 20, "veintiun": 21, "veintiuno": 21, "veintidos": 22,
    "veinticinco": 25, "treinta": 30, "cuarenta": 40, "cuarenta y cinco": 45,
    "cincuenta": 50, "sesenta": 60, "noventa": 90,
}


def _get(ruta: str, params: dict | None = None, ttl: float = 1800):
    clave = (ruta, tuple(sorted((params or {}).items())))
    v = _cache.get(clave)
    if v is not None:
        return v
    p = {"vpd": "GE", **(params or {})}
    for espera in (1, 3, 8, 20, None):
        try:
            r = http().get(f"{API}/{ruta}", params=p)
            # 429 = demasiadas peticiones; 5xx = fallo pasajero del servidor
            if espera is None or (r.status_code != 429 and r.status_code < 500):
                break
        except httpx.TransportError:
            if espera is None or espera > 3:  # sin conexión: no alargar la espera
                raise
        time.sleep(espera)
    r.raise_for_status()
    v = r.json()
    _cache.set(clave, v, ttl)
    return v


def _ids_regiones(comunidad: str | None) -> list[int]:
    """IDs BDNS de: España (ámbito estatal) + la comunidad + sus provincias."""
    arbol = _get("regiones", ttl=86400)
    ids: list[int] = []

    def buscar(nodos, dentro=False):
        for n in nodos:
            cod = n["descripcion"].split(" - ")[0].strip()
            es_ccaa = nuts is not None and cod == nuts
            if cod == "ES":
                ids.append(n["id"])
            if dentro or es_ccaa:
                ids.append(n["id"])
            buscar(n.get("children", []), dentro or es_ccaa)

    nuts = nuts_de(comunidad)
    buscar(arbol)
    return sorted(set(ids))


# ---------------------------------------------------------------- plazos

def _fecha_en_texto(texto: str) -> date | None:
    t = normaliza(texto)
    m = re.search(r"(\d{1,2}) de ([a-z]+) de (\d{4})", t)
    if m and m.group(2) in MESES:
        try:
            return date(int(m.group(3)), MESES[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", t)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def _plazo_relativo(texto: str) -> tuple[int, str] | None:
    """'Quince días hábiles…' -> (15, 'dias_habiles'); 'un mes…' -> (1, 'meses')."""
    t = normaliza(texto)
    m = re.search(r"(\d+|[a-z]+(?: y [a-z]+)?)\s*(?:\(\d+\)\s*)?(dias? habiles|dias? naturales|dias?|mes(?:es)?|anos?)\b", t)
    if not m:
        return None
    num = m.group(1)
    n = int(num) if num.isdigit() else _NUMEROS.get(num) or _NUMEROS.get(num.split(" y ")[-1] if " y " in num else "")
    if not n:
        return None
    u = m.group(2)
    if "natural" in u:
        unidad = "dias_naturales"
    elif u.startswith("mes"):
        unidad = "meses"
    elif u.startswith("ano"):
        unidad = "anios"
    else:
        unidad = "dias_habiles"  # Ley 39/2015: si no se dice otra cosa, los días son hábiles
    return n, unidad


def calcular_estado(det: dict, comunidad: str | None = None) -> dict:
    """Estado del plazo de solicitud: abierta, proxima, cerrada o sin_fecha (con fin estimado si se puede)."""
    h = hoy()
    ini = date.fromisoformat(det["fechaInicioSolicitud"]) if det.get("fechaInicioSolicitud") else None
    fin = date.fromisoformat(det["fechaFinSolicitud"]) if det.get("fechaFinSolicitud") else None
    texto_ini = (det.get("textInicio") or "").strip()
    texto_fin = (det.get("textFin") or "").strip()
    estimado = False
    explicacion = None

    if normaliza(texto_fin).startswith(SIN_SOLICITUD) or normaliza(texto_ini).startswith(SIN_SOLICITUD):
        return {"estado": "sin_solicitud", "inicio": None, "fin": None, "fin_estimado": False,
                "texto_plazo": texto_fin or texto_ini, "dias_naturales_restantes": None}

    if fin is None and texto_fin:
        fin = _fecha_en_texto(texto_fin)
        if fin:
            estimado = True
            explicacion = "Fecha leída del texto del plazo."
        else:
            rel = _plazo_relativo(texto_fin)
            pub = None
            for a in det.get("anuncios") or []:
                if a.get("datPublicacion"):
                    pub = date.fromisoformat(a["datPublicacion"][:10])
                    break
            menciona_pub = "publicacion" in normaliza(texto_fin + " " + texto_ini)
            if rel and pub and menciona_pub:
                ccaa = [comunidad] if comunidad else []
                v = calcular_vencimiento(pub, rel[0], rel[1], ccaa)
                fin = date.fromisoformat(v["fecha_fin"])
                if ini is None:
                    ini = pub + timedelta(days=1)
                estimado = True
                explicacion = (f"Estimado: {rel[0]} {rel[1].replace('_', ' ')} desde la publicación del extracto "
                               f"({pub.isoformat()}), con festivos nacionales"
                               + (f" y de {COMUNIDADES[comunidad][0]}" if comunidad else "") + ".")

    if fin is None:
        estado = "proxima" if ini and ini > h else "sin_fecha"
    elif ini and ini > h:
        estado = "proxima"
    elif fin >= h:
        estado = "abierta"
    else:
        estado = "cerrada"
    return {
        "estado": estado,
        "inicio": ini.isoformat() if ini else None,
        "fin": fin.isoformat() if fin else None,
        "fin_estimado": estimado,
        "explicacion_fin": explicacion,
        "texto_plazo": texto_fin or None,
        "dias_naturales_restantes": (fin - h).days if fin and fin >= h else None,
    }


# ---------------------------------------------------------------- consultas

def detalle(codigo_bdns: str) -> dict:
    """Ficha completa de una convocatoria por su código BDNS."""
    codigo = re.sub(r"\D", "", str(codigo_bdns))
    if not codigo:
        raise ValueError("Indica el código BDNS (número de la convocatoria).")
    d = _get("convocatorias", {"numConv": codigo}, ttl=6 * 3600)
    return d


def _resumen(d: dict, comunidad: str | None) -> dict:
    regiones = [r.get("descripcion") for r in d.get("regiones") or []]
    ccaa_conv = None
    for r in regiones:
        cs = comunidades_en_texto(r or "")
        if cs:
            ccaa_conv = cs[0]
            break
    estado = calcular_estado(d, ccaa_conv or comunidad)
    organo = d.get("organo") or {}
    return {
        "codigo_bdns": d.get("codigoBDNS"),
        "titulo": (d.get("descripcion") or "").strip(),
        "organo": " / ".join(x for x in (organo.get("nivel1"), organo.get("nivel2"), organo.get("nivel3")) if x),
        "tipo": d.get("tipoConvocatoria"),
        "presupuesto_total_eur": d.get("presupuestoTotal"),
        "beneficiarios": [b.get("descripcion") for b in d.get("tiposBeneficiarios") or []],
        "sectores": [f"{s.get('codigo')} {s.get('descripcion')}" for s in d.get("sectores") or []],
        "regiones": regiones,
        "finalidad": d.get("descripcionFinalidad"),
        "plazo": estado,
        "bases_reguladoras": d.get("urlBasesReguladoras"),
        "sede_electronica": d.get("sedeElectronica"),
        "enlace": WEB + str(d.get("codigoBDNS")),
        "fecha_registro": d.get("fechaRecepcion"),
    }


# Secciones de la CNAE-2025 (la que usa la BDNS) y sus divisiones de dos dígitos.
_SECCIONES_CNAE = {
    "A": (1, 3), "B": (5, 9), "C": (10, 33), "D": (35, 35), "E": (36, 39), "F": (41, 43), "G": (46, 47),
    "H": (49, 53), "I": (55, 56), "J": (58, 60), "K": (61, 63), "L": (64, 66), "M": (68, 68), "N": (69, 75),
    "O": (77, 82), "P": (84, 84), "Q": (85, 85), "R": (86, 88), "S": (90, 93), "T": (94, 96), "U": (97, 98),
    "V": (99, 99),
}


def _seccion_cnae(division: str) -> str | None:
    n = int(division)
    return next((s for s, (a, b) in _SECCIONES_CNAE.items() if a <= n <= b), None)


def _encaja_sector(d: dict, cnae: str | None) -> bool:
    if not cnae:
        return True
    sectores = d.get("sectores") or []
    if not sectores:
        return True  # sin sector indicado = abierta a cualquier sector
    cnae = re.sub(r"\D", "", cnae)[:2]
    if not cnae:
        return True
    # La convocatoria puede indicar la división ("56", "56.1") o la sección entera ("I" = hostelería)
    seccion = _seccion_cnae(cnae)
    codigos = [str(s.get("codigo") or "").strip().upper() for s in sectores]
    return any(c == seccion or c.startswith(cnae) for c in codigos)


def buscar_ayudas(
    texto: str = "",
    comunidad: str | None = None,
    beneficiario: str | None = None,
    finalidad: str | None = None,
    cnae: str | None = None,
    dias_atras: int = 90,
    solo_abiertas: bool = True,
    max_resultados: int = 20,
    max_revisadas: int = 120,
    incluir_instrumentales: bool = True,
    solo_estatales: bool = False,
) -> dict:
    """Busca convocatorias registradas en los últimos `dias_atras` días y calcula su plazo.

    Sin comunidad se busca en todas, ayuntamientos incluidos; con `solo_estatales`, solo las de ámbito nacional.
    """
    comunidad = clave_comunidad(comunidad)
    params: dict = {
        "fechaDesde": (hoy() - timedelta(days=int(dias_atras))).strftime("%d/%m/%Y"),
        "fechaHasta": hoy().strftime("%d/%m/%Y"),
        "order": "numeroConvocatoria",
        "direccion": "desc",
        "pageSize": 50,
    }
    if texto and texto.strip():
        params["descripcion"] = texto.strip()
        params["descripcionTipoBusqueda"] = 1  # todas las palabras
    if comunidad or solo_estatales:
        params["regiones"] = ",".join(str(i) for i in _ids_regiones(comunidad))
    if beneficiario:
        b = normaliza(beneficiario).replace(" ", "_")
        if b not in TIPOS_BENEFICIARIO:
            raise ValueError(f"Beneficiario no reconocido. Opciones: {', '.join(TIPOS_BENEFICIARIO)}")
        params["tiposBeneficiario"] = TIPOS_BENEFICIARIO[b]
    if finalidad:
        f = normaliza(finalidad).replace(" ", "_")
        if f not in FINALIDADES:
            raise ValueError(f"Finalidad no reconocida. Opciones: {', '.join(FINALIDADES)}")
        params["finalidad"] = FINALIDADES[f]

    listado: list[dict] = []
    total = None
    pagina = 0
    while len(listado) < max_revisadas:
        r = _get("convocatorias/busqueda", {**params, "page": pagina})
        total = r.get("totalElements", 0)
        listado.extend(r.get("content") or [])
        if r.get("last", True):
            break
        pagina += 1
    listado = listado[:max_revisadas]

    with ThreadPoolExecutor(max_workers=2) as ex:
        detalles = list(ex.map(lambda c: _safe_detalle(c["numeroConvocatoria"]), listado))

    resultados = []
    for d in detalles:
        if not d or not _encaja_sector(d, cnae):
            continue
        # Concesiones directas "instrumentales": ayudas ya asignadas o rebajas fiscales, no se solicitan
        if not incluir_instrumentales and "instrumental" in normaliza(d.get("tipoConvocatoria")):
            continue
        res = _resumen(d, comunidad)
        if solo_abiertas and res["plazo"]["estado"] not in ("abierta", "proxima"):
            continue
        resultados.append(res)

    orden = {"abierta": 0, "proxima": 1, "sin_fecha": 2, "sin_solicitud": 3, "cerrada": 4}
    resultados.sort(key=lambda x: (orden.get(x["plazo"]["estado"], 9), x["plazo"]["fin"] or "9999"))
    return {
        "total_registradas_en_periodo": total,
        "revisadas": len(listado),
        "fichas_no_leidas": sum(1 for d in detalles if not d),
        "encontradas": len(resultados),
        "resultados": resultados[: int(max_resultados)],
        "filtros": {"texto": texto, "comunidad": comunidad, "beneficiario": beneficiario,
                    "finalidad": finalidad, "cnae": cnae, "dias_atras": dias_atras, "solo_abiertas": solo_abiertas},
        "fuente": FUENTE,
        "aviso": "Datos dinámicos de la BDNS. Las fechas marcadas como estimadas se calculan a partir del texto "
                 "del plazo: compruébalas en las bases y el extracto oficial.",
    }


def _safe_detalle(codigo: str) -> dict | None:
    try:
        return detalle(codigo)
    except Exception:
        return None
