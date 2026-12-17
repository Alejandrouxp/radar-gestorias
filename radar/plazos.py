"""Cómputo de plazos administrativos según el art. 30 de la Ley 39/2015.

Reglas que aplica:
- Plazos en días: por defecto son días hábiles (excluye sábados, domingos y festivos).
  Se cuentan desde el día siguiente a la notificación o publicación (art. 30.2 y 30.3).
- Días naturales: se cuentan todos, pero si el último es inhábil pasa al siguiente hábil (art. 30.2 y 30.5).
- Meses o años: terminan el mismo día del mes de vencimiento en que se produjo la
  notificación o publicación; si ese día no existe, el último día del mes (art. 30.4).
  Si el último día es inhábil, pasa al siguiente hábil (art. 30.5).
- Si un día es inhábil en la comunidad del interesado o en la del órgano, es inhábil (art. 30.6).

Los festivos salen del calendario oficial de días inhábiles publicado cada año en el BOE.
No incluye plazos judiciales (agosto inhábil, etc.), que siguen otras reglas.
"""
from __future__ import annotations

import calendar
import json
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from .comunidades import COMUNIDADES, clave_comunidad
from .util import parse_fecha

DATA = Path(__file__).resolve().parent / "data"
UNIDADES = ("dias_habiles", "dias_naturales", "meses", "anios")


@lru_cache(maxsize=None)
def _calendario(anio: int) -> dict | None:
    f = DATA / f"inhabiles_{anio}.json"
    if not f.exists():
        return None
    return json.loads(f.read_text(encoding="utf-8"))


def anios_disponibles() -> list[int]:
    return sorted(int(p.stem.split("_")[1]) for p in DATA.glob("inhabiles_*.json"))


def _festivos(anio: int, comunidades: tuple[str, ...]) -> dict[date, str] | None:
    cal = _calendario(anio)
    if cal is None:
        return None
    out: dict[date, str] = {}
    for f in cal["nacional"]:
        out[date.fromisoformat(f)] = "festivo nacional"
    for c in comunidades:
        for f in cal["autonomicos"].get(c, []):
            out.setdefault(date.fromisoformat(f), f"festivo en {COMUNIDADES[c][0]}")
    return out


class Calendario:
    """Decide si un día es hábil para unas comunidades y unos festivos locales dados."""

    def __init__(self, comunidades: list[str] | None = None, festivos_locales: list[str] | None = None):
        claves = []
        for c in comunidades or []:
            k = clave_comunidad(c)
            if k and k not in claves:
                claves.append(k)
        self.comunidades = tuple(claves)
        self.locales = {parse_fecha(f) for f in (festivos_locales or []) if str(f).strip()}
        self.avisos: set[str] = set()

    def motivo_inhabil(self, d: date) -> str | None:
        if d.weekday() == 5:
            return "sábado"
        if d.weekday() == 6:
            return "domingo"
        if d in self.locales:
            return "festivo local indicado"
        fest = _festivos(d.year, self.comunidades)
        if fest is None:
            self.avisos.add(
                f"No hay calendario oficial de días inhábiles cargado para {d.year}: "
                "en ese año solo se han excluido sábados, domingos y los festivos locales indicados."
            )
            return None
        return fest.get(d)

    def es_habil(self, d: date) -> bool:
        return self.motivo_inhabil(d) is None


def _sumar_meses(d: date, meses: int) -> date:
    total = d.month - 1 + meses
    anio, mes = d.year + total // 12, total % 12 + 1
    dia = min(d.day, calendar.monthrange(anio, mes)[1])
    return date(anio, mes, dia)


def calcular_vencimiento(
    fecha_inicio: str | date,
    cantidad: int,
    unidad: str = "dias_habiles",
    comunidades: list[str] | None = None,
    festivos_locales: list[str] | None = None,
) -> dict:
    """Calcula el último día de un plazo. fecha_inicio = día de la notificación o publicación."""
    inicio = parse_fecha(fecha_inicio)
    if inicio is None:
        raise ValueError("Falta la fecha de notificación o publicación.")
    cantidad = int(cantidad)
    if cantidad <= 0:
        raise ValueError("La cantidad debe ser un número positivo.")
    unidad = unidad.strip().lower().replace(" ", "_").replace("á", "a").replace("ñ", "n")
    if unidad in ("dias", "habiles"):
        unidad = "dias_habiles"
    if unidad in ("naturales", "dias_naturales"):
        unidad = "dias_naturales"
    if unidad in ("mes",):
        unidad = "meses"
    if unidad in ("ano", "anos", "anio"):
        unidad = "anios"
    if unidad not in UNIDADES:
        raise ValueError(f"Unidad no válida. Usa una de: {', '.join(UNIDADES)}")

    cal = Calendario(comunidades, festivos_locales)
    saltados: list[dict] = []

    if unidad == "dias_habiles":
        d, contados = inicio, 0
        while contados < cantidad:
            d += timedelta(days=1)
            motivo = cal.motivo_inhabil(d)
            if motivo:
                if motivo not in ("sábado", "domingo"):
                    saltados.append({"fecha": d.isoformat(), "motivo": motivo})
            else:
                contados += 1
        fin = d
        regla = "Días hábiles contados desde el día siguiente (art. 30.2 y 30.3 Ley 39/2015)."
    else:
        if unidad == "dias_naturales":
            fin = inicio + timedelta(days=cantidad)
            regla = "Días naturales desde el día siguiente (art. 30.2 Ley 39/2015)."
        else:
            meses = cantidad * (12 if unidad == "anios" else 1)
            fin = _sumar_meses(inicio, meses)
            regla = "Plazo de fecha a fecha (art. 30.4 Ley 39/2015)."
        while True:
            motivo = cal.motivo_inhabil(fin)
            if not motivo:
                break
            saltados.append({"fecha": fin.isoformat(), "motivo": f"{motivo} (último día inhábil, pasa al siguiente hábil)"})
            fin += timedelta(days=1)
        regla += " Si el último día es inhábil, se prorroga al primer día hábil siguiente (art. 30.5)."

    return {
        "fecha_inicio_computo": (inicio + timedelta(days=1)).isoformat(),
        "fecha_fin": fin.isoformat(),
        "dia_semana_fin": ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"][fin.weekday()],
        "cantidad": cantidad,
        "unidad": unidad,
        "comunidades_consideradas": [COMUNIDADES[c][0] for c in cal.comunidades] or ["solo festivos nacionales"],
        "festivos_saltados": saltados,
        "regla_aplicada": regla,
        "avisos": sorted(cal.avisos),
        "fuente_calendario": [(_calendario(y) or {}).get("fuente") for y in sorted({inicio.year, fin.year}) if _calendario(y)],
        "nota": "Cálculo orientativo. Revisa siempre la norma o convocatoria concreta y los festivos locales del municipio.",
    }


def contar_dias_habiles(
    desde: str | date,
    hasta: str | date,
    comunidades: list[str] | None = None,
    festivos_locales: list[str] | None = None,
) -> dict:
    """Cuenta los días hábiles entre dos fechas (excluye 'desde', incluye 'hasta')."""
    a, b = parse_fecha(desde), parse_fecha(hasta)
    if a is None or b is None:
        raise ValueError("Faltan fechas.")
    signo = 1
    if b < a:
        a, b, signo = b, a, -1
    cal = Calendario(comunidades, festivos_locales)
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if cal.es_habil(d):
            n += 1
    return {
        "desde": a.isoformat() if signo == 1 else b.isoformat(),
        "hasta": b.isoformat() if signo == 1 else a.isoformat(),
        "dias_habiles": n * signo,
        "dias_naturales": (b - a).days * signo,
        "comunidades_consideradas": [COMUNIDADES[c][0] for c in cal.comunidades] or ["solo festivos nacionales"],
        "avisos": sorted(cal.avisos),
    }
