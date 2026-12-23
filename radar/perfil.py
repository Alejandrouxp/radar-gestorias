"""Radar por cliente: cruza ayudas y licitaciones abiertas con el perfil de un cliente."""
from __future__ import annotations

from datetime import date

from . import bdns, placsp
from .comunidades import clave_comunidad
from .plazos import contar_dias_habiles
from .util import hoy

TIPOS_CLIENTE = {
    "autonomo": "autonomo",
    "pyme": "pyme",
    "gran_empresa": "gran_empresa",
    "asociacion": "entidad_sin_animo",
    "fundacion": "entidad_sin_animo",
    "entidad_sin_animo": "entidad_sin_animo",
    "particular": "persona_fisica",
    "persona_fisica": "persona_fisica",
}


def radar_cliente(
    tipo_cliente: str,
    comunidad: str,
    palabras_clave: str = "",
    cnae: str | None = None,
    cpv: str | None = None,
    incluir_licitaciones: bool = True,
    dias_atras: int = 90,
    max_resultados: int = 15,
) -> dict:
    tipo = (tipo_cliente or "").strip().lower().replace(" ", "_")
    if tipo not in TIPOS_CLIENTE:
        raise ValueError(f"Tipo de cliente no reconocido. Opciones: {', '.join(TIPOS_CLIENTE)}")
    ccaa = clave_comunidad(comunidad)

    ayudas = bdns.buscar_ayudas(
        texto=palabras_clave, comunidad=ccaa, beneficiario=TIPOS_CLIENTE[tipo], cnae=cnae,
        dias_atras=dias_atras, solo_abiertas=True, max_resultados=max_resultados,
        incluir_instrumentales=False,
    )
    for a in ayudas["resultados"]:
        fin = a["plazo"]["fin"]
        if fin and date.fromisoformat(fin) >= hoy():
            a["plazo"]["dias_habiles_restantes"] = contar_dias_habiles(hoy(), fin, [ccaa] if ccaa else [])["dias_habiles"]

    lic = None
    if incluir_licitaciones and tipo not in ("persona_fisica",):
        lic = placsp.buscar_licitaciones(texto=palabras_clave, comunidad=ccaa, cpv=cpv, max_resultados=max_resultados)
        for x in lic["resultados"]:
            x["dias_habiles_restantes"] = contar_dias_habiles(hoy(), x["fin_presentacion"], [ccaa] if ccaa else [])["dias_habiles"]

    return {
        "cliente": {"tipo": tipo, "comunidad": ccaa, "palabras_clave": palabras_clave, "cnae": cnae, "cpv": cpv},
        "fecha_consulta": hoy().isoformat(),
        "ayudas": ayudas,
        "licitaciones": lic,
        "consejo": "Ordenado por fecha de fin de plazo. Revisa primero las que vencen antes y confirma requisitos en las bases.",
    }
