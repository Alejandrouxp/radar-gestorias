"""Comunidades autónomas: claves, nombres y códigos NUTS."""
from __future__ import annotations

from .util import normaliza

# clave -> (nombre oficial corto, código NUTS-2)
COMUNIDADES: dict[str, tuple[str, str]] = {
    "andalucia": ("Andalucía", "ES61"),
    "aragon": ("Aragón", "ES24"),
    "asturias": ("Principado de Asturias", "ES12"),
    "baleares": ("Illes Balears", "ES53"),
    "canarias": ("Canarias", "ES70"),
    "cantabria": ("Cantabria", "ES13"),
    "castilla_la_mancha": ("Castilla-La Mancha", "ES42"),
    "castilla_y_leon": ("Castilla y León", "ES41"),
    "cataluna": ("Cataluña", "ES51"),
    "valencia": ("Comunitat Valenciana", "ES52"),
    "extremadura": ("Extremadura", "ES43"),
    "galicia": ("Galicia", "ES11"),
    "madrid": ("Comunidad de Madrid", "ES30"),
    "murcia": ("Región de Murcia", "ES62"),
    "navarra": ("Comunidad Foral de Navarra", "ES22"),
    "pais_vasco": ("País Vasco", "ES21"),
    "la_rioja": ("La Rioja", "ES23"),
    "ceuta": ("Ceuta", "ES63"),
    "melilla": ("Melilla", "ES64"),
}

# Patrones (sin tildes, minúsculas) para reconocer cada comunidad en un texto.
_PATRONES: list[tuple[str, str]] = [
    ("castilla_la_mancha", "castilla-la mancha"),
    ("castilla_la_mancha", "castilla la mancha"),
    ("castilla_y_leon", "castilla y leon"),
    ("andalucia", "andalucia"),
    ("aragon", "aragon"),
    ("asturias", "asturias"),
    ("baleares", "balears"),
    ("baleares", "baleares"),
    ("canarias", "canarias"),
    ("cantabria", "cantabria"),
    ("cataluna", "cataluna"),
    ("cataluna", "catalunya"),
    ("valencia", "valenciana"),
    ("valencia", "valencia"),
    ("extremadura", "extremadura"),
    ("galicia", "galicia"),
    ("madrid", "madrid"),
    ("murcia", "murcia"),
    ("navarra", "navarra"),
    ("pais_vasco", "pais vasco"),
    ("pais_vasco", "euskadi"),
    ("la_rioja", "rioja"),
    ("ceuta", "ceuta"),
    ("melilla", "melilla"),
]


def comunidades_en_texto(texto: str) -> list[str]:
    """Devuelve las claves de comunidades mencionadas en un texto."""
    t = normaliza(texto)
    encontradas: list[str] = []
    for clave, patron in _PATRONES:
        if patron in t and clave not in encontradas:
            encontradas.append(clave)
    return encontradas


def clave_comunidad(valor: str | None) -> str | None:
    """Convierte lo que escriba el usuario ('Madrid', 'Cataluña', 'pais_vasco'...) a la clave interna."""
    if not valor or not str(valor).strip():
        return None
    v = normaliza(str(valor)).replace("_", " ")
    if v in ("", "espana", "nacional", "toda espana", "estatal", "ninguna"):
        return None
    for clave in COMUNIDADES:
        if v == clave.replace("_", " "):
            return clave
    encontradas = comunidades_en_texto(v)
    if encontradas:
        return encontradas[0]
    raise ValueError(
        f"Comunidad autónoma no reconocida: {valor!r}. Opciones: {', '.join(COMUNIDADES)}"
    )


def nuts_de(clave: str | None) -> str | None:
    return COMUNIDADES[clave][1] if clave else None


def comunidad_de_nuts(codigo: str | None) -> str | None:
    if not codigo:
        return None
    for clave, (_, nuts) in COMUNIDADES.items():
        if codigo.upper().startswith(nuts):
            return clave
    return None
