"""Boletín Oficial del Estado: sumario diario mediante la API de datos abiertos del BOE.

API: https://www.boe.es/datosabiertos/api/api.php  — Reutilización: https://www.boe.es/informacion/aviso_legal/
"""
from __future__ import annotations

from datetime import timedelta

from .util import Cache, contiene_palabras, hoy, http, parse_fecha

API = "https://www.boe.es/datosabiertos/api"
FUENTE = "Agencia Estatal Boletín Oficial del Estado (www.boe.es)"
_cache = Cache()

SECCIONES = {
    "1": "Disposiciones generales",
    "2A": "Autoridades y personal: nombramientos",
    "2B": "Autoridades y personal: oposiciones y concursos",
    "3": "Otras disposiciones",
    "4": "Administración de Justicia",
    "5A": "Anuncios: contratación del sector público",
    "5B": "Anuncios: otros anuncios oficiales (incluye extractos de convocatorias de ayudas)",
    "5C": "Anuncios particulares",
    "T": "Tribunal Constitucional",
}


def _lista(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def _sumario_crudo(fecha_txt: str) -> dict | None:
    v = _cache.get(fecha_txt)
    if v is not None:
        return v or None
    r = http().get(f"{API}/boe/sumario/{fecha_txt}", headers={"Accept": "application/json"})
    if r.status_code == 404:
        _cache.set(fecha_txt, {}, 3600)
        return None
    r.raise_for_status()
    v = r.json().get("data", {}).get("sumario")
    _cache.set(fecha_txt, v or {}, 6 * 3600)
    return v


def _items(sumario: dict):
    for diario in _lista(sumario.get("diario")):
        for sec in _lista(diario.get("seccion")):
            for dep in _lista(sec.get("departamento")):
                bloques = [(None, dep)] + [(ep.get("nombre"), ep) for ep in _lista(dep.get("epigrafe"))]
                for epigrafe, bloque in bloques:
                    for it in _lista(bloque.get("item")):
                        pdf = it.get("url_pdf")
                        yield {
                            "id": it.get("identificador"),
                            "titulo": it.get("titulo"),
                            "seccion": sec.get("codigo"),
                            "seccion_nombre": sec.get("nombre"),
                            "departamento": dep.get("nombre"),
                            "epigrafe": epigrafe,
                            "url_html": it.get("url_html"),
                            "url_pdf": pdf.get("texto") if isinstance(pdf, dict) else pdf,
                        }


def sumario(fecha: str | None = None, texto: str = "", secciones: list[str] | None = None,
            max_resultados: int = 50) -> dict:
    """Disposiciones y anuncios del BOE de un día, filtrables por texto y sección."""
    d = parse_fecha(fecha) or hoy()
    s = _sumario_crudo(d.strftime("%Y%m%d"))
    if not s:
        return {"fecha": d.isoformat(), "publicado": False, "resultados": [],
                "aviso": "No hay BOE para esa fecha (domingo/festivo) o aún no está publicado.", "fuente": FUENTE}
    secs = {x.strip().upper() for x in (secciones or []) if x and x.strip()}
    res = []
    for it in _items(s):
        if secs and (it["seccion"] or "").upper() not in secs:
            continue
        if texto and not contiene_palabras(f'{it["titulo"]} {it["departamento"]} {it["epigrafe"] or ""}', texto):
            continue
        res.append(it)
    return {"fecha": d.isoformat(), "publicado": True, "encontrados": len(res),
            "resultados": res[: int(max_resultados)], "fuente": FUENTE}


def buscar_en_boe(texto: str, dias: int = 7, secciones: list[str] | None = None, max_resultados: int = 50) -> dict:
    """Busca un texto en los sumarios del BOE de los últimos `dias` días."""
    dias = max(1, min(int(dias), 31))
    res = []
    for i in range(dias):
        f = hoy() - timedelta(days=i)
        r = sumario(f.isoformat(), texto, secciones, max_resultados=500)
        for it in r["resultados"]:
            res.append({"fecha": f.isoformat(), **it})
    return {"texto": texto, "dias": dias, "encontrados": len(res), "resultados": res[: int(max_resultados)],
            "fuente": FUENTE}
