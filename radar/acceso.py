"""Control de acceso: plan gratuito con límite diario y claves de pago.

Se configura con variables de entorno (en Hugging Face: Settings → Variables and secrets):

- RADAR_LIMITE_GRATIS: consultas al día por dirección IP sin clave. 0 o vacío = sin límite (por defecto).
- RADAR_CLAVES (secreto): claves de pago separadas por comas, con su plan: "clave1:pro,clave2:despacho".
- RADAR_URL_PLANES: enlace a la página de planes/pago que se muestra al llegar al límite.

La clave se envía en la cabecera "X-API-Key: <clave>" o "Authorization: Bearer <clave>".
"""
from __future__ import annotations

import os
import threading
from collections import defaultdict

from .util import hoy

_lock = threading.Lock()
_uso: dict[tuple[str, str], int] = defaultdict(int)


class LimiteSuperado(Exception):
    pass


def _claves() -> dict[str, str]:
    out = {}
    for trozo in os.environ.get("RADAR_CLAVES", "").split(","):
        trozo = trozo.strip()
        if not trozo:
            continue
        clave, _, plan = trozo.partition(":")
        out[clave.strip()] = (plan.strip() or "pro")
    return out


def _cabecera(headers, nombre: str) -> str:
    if headers is None:
        return ""
    try:
        return headers.get(nombre) or headers.get(nombre.lower()) or ""
    except AttributeError:
        return ""


def clave_de(headers) -> str:
    k = _cabecera(headers, "x-api-key").strip()
    if not k:
        auth = _cabecera(headers, "authorization").strip()
        if auth.lower().startswith("bearer "):
            k = auth[7:].strip()
    return k


def comprobar(headers, ip: str | None) -> str:
    """Devuelve el plan ('gratis', 'pro', ...) o lanza LimiteSuperado."""
    k = clave_de(headers)
    claves = _claves()
    if k:
        if k in claves:
            return claves[k]
        raise LimiteSuperado("La clave de acceso no es válida.")
    try:
        limite = int(os.environ.get("RADAR_LIMITE_GRATIS", "0") or 0)
    except ValueError:
        limite = 0
    if limite <= 0:
        return "gratis"
    reenviada = _cabecera(headers, "x-forwarded-for")
    quien = (reenviada.split(",")[0].strip() if reenviada else "") or ip or "desconocido"
    dia = hoy().isoformat()
    with _lock:
        if len(_uso) > 50000:
            for c in [c for c in _uso if c[0] != dia]:
                del _uso[c]
        _uso[(dia, quien)] += 1
        n = _uso[(dia, quien)]
    if n > limite:
        url = os.environ.get("RADAR_URL_PLANES", "")
        raise LimiteSuperado(
            f"Has usado las {limite} consultas gratuitas de hoy. Para seguir, consigue una clave de acceso"
            + (f" en {url}" if url else "") + " y envíala en la cabecera X-API-Key."
        )
    return "gratis"
