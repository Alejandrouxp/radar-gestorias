"""Utilidades comunes: fechas, texto, caché en memoria y cliente HTTP."""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx

MADRID = ZoneInfo("Europe/Madrid")
USER_AGENT = "radar-gestorias/0.1 (open data client)"

MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7,
    "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}


def hoy() -> date:
    """Fecha de hoy en hora peninsular española."""
    return datetime.now(MADRID).date()


def parse_fecha(valor: str | date | None) -> date | None:
    """Acepta 'AAAA-MM-DD', 'DD/MM/AAAA', 'DD-MM-AAAA' o un objeto date."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, date):
        return valor
    s = str(valor).strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ].*)?", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
    if m:
        return date(int(m[3]), int(m[2]), int(m[1]))
    raise ValueError(f"Fecha no válida: {valor!r}. Usa AAAA-MM-DD o DD/MM/AAAA.")


def normaliza(texto: str | None) -> str:
    """Minúsculas y sin tildes, para comparar textos."""
    if not texto:
        return ""
    t = unicodedata.normalize("NFKD", texto)
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t.lower()).strip()


def contiene_palabras(texto: str, consulta: str) -> bool:
    """True si todas las palabras de la consulta aparecen en el texto (sin tildes)."""
    t = normaliza(texto)
    return all(p in t for p in normaliza(consulta).split())


class Cache:
    """Caché en memoria muy simple con caducidad (segundos)."""

    def __init__(self) -> None:
        self._datos: dict = {}
        self._lock = threading.Lock()

    def get(self, clave):
        with self._lock:
            v = self._datos.get(clave)
            if v and v[0] > time.time():
                return v[1]
            return None

    def set(self, clave, valor, ttl: float) -> None:
        with self._lock:
            self._datos[clave] = (time.time() + ttl, valor)
            if len(self._datos) > 5000:  # limpieza básica
                ahora = time.time()
                self._datos = {k: v for k, v in self._datos.items() if v[0] > ahora}


_cliente: httpx.Client | None = None


def http() -> httpx.Client:
    global _cliente
    if _cliente is None:
        _cliente = httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=httpx.Timeout(60.0, connect=15.0),
            follow_redirects=True,
        )
    return _cliente
