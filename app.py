"""Radar Gestorías — servidor MCP + API + web con datos oficiales de España.

Ejecuta:  python app.py
- Web:  http://localhost:7860
- MCP:  http://localhost:7860/gradio_api/mcp/sse   (o /gradio_api/mcp/ para streamable HTTP)
"""
from __future__ import annotations

import json
import os

os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

import gradio as gr  # noqa: E402

from radar import acceso, boe, bdns, placsp, plazos  # noqa: E402
from radar.comunidades import COMUNIDADES  # noqa: E402
from radar.perfil import TIPOS_CLIENTE, radar_cliente  # noqa: E402

# Hugging Face Spaces gratuitos usan hardware "ZeroGPU", que exige al menos una función
# marcada con @spaces.GPU al arrancar. Esta app no usa GPU: es una función vacía.
try:
    import spaces  # type: ignore

    @spaces.GPU
    def _zerogpu_requisito():
        return None
except ImportError:  # fuera de Hugging Face no hace falta
    pass

CCAA = [""] + list(COMUNIDADES)
SECCIONES_BOE = list(boe.SECCIONES)


def _lista(texto: str | None) -> list[str]:
    return [x.strip() for x in (texto or "").replace(";", ",").split(",") if x.strip()]


def _num(x, defecto=None):
    try:
        return defecto if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return defecto


def _seguro(request: gr.Request | None, fn, *a, **k):
    try:
        acceso.comprobar(getattr(request, "headers", None), getattr(getattr(request, "client", None), "host", None))
    except acceso.LimiteSuperado as e:
        raise gr.Error(str(e)) from e
    try:
        return json.dumps(fn(*a, **k), ensure_ascii=False, default=str)
    except ValueError as e:
        raise gr.Error(str(e)) from e


# ------------------------------------------------------------------ herramientas

def radar_de_cliente(tipo_cliente: str, comunidad: str, palabras_clave: str = "", cnae: str = "",
                     cpv: str = "", incluir_licitaciones: bool = True, request: gr.Request = None) -> str:
    """Busca ayudas/subvenciones abiertas y licitaciones públicas en plazo que encajan con un cliente de una gestoría.

    Cruza la Base de Datos Nacional de Subvenciones (BDNS) y la Plataforma de Contratación del Sector Público.
    Devuelve cada oportunidad con su fecha de fin de plazo y los días hábiles que quedan.

    Args:
        tipo_cliente: Tipo de cliente: autonomo, pyme, gran_empresa, asociacion, fundacion, entidad_sin_animo o particular.
        comunidad: Comunidad autónoma del cliente (clave como madrid, cataluna, andalucia, valencia, pais_vasco...). Se incluyen también las ayudas estatales.
        palabras_clave: Palabras que deben aparecer en el título (ej. "digitalizacion", "contratacion", "eficiencia energetica"). Opcional.
        cnae: Código CNAE de la actividad del cliente (2 primeros dígitos bastan, ej. "56" hostelería). Opcional.
        cpv: Código CPV (o prefijo) de lo que vende el cliente, para filtrar licitaciones (ej. "7231" servicios informáticos). Opcional.
        incluir_licitaciones: Si también se buscan licitaciones públicas en plazo.
    """
    return _seguro(request, radar_cliente, tipo_cliente, comunidad, palabras_clave or "", cnae or None, cpv or None,
                   bool(incluir_licitaciones))


def buscar_ayudas(texto: str = "", comunidad: str = "", beneficiario: str = "", finalidad: str = "",
                  cnae: str = "", dias_atras: float = 90, solo_abiertas: bool = True,
                  max_resultados: float = 20, request: gr.Request = None) -> str:
    """Busca convocatorias de ayudas y subvenciones públicas en la Base de Datos Nacional de Subvenciones (BDNS).

    Calcula si el plazo de solicitud está abierto, próximo o cerrado, y estima la fecha de fin cuando
    la convocatoria la expresa en texto (ej. "quince días hábiles desde la publicación del extracto").

    Args:
        texto: Palabras que deben aparecer en el título de la convocatoria. Opcional.
        comunidad: Comunidad autónoma (madrid, cataluna, andalucia, ...). Incluye también las estatales. Vacío = toda España.
        beneficiario: autonomo, pyme, gran_empresa, entidad_sin_animo o persona_fisica. Opcional.
        finalidad: vivienda, agricultura, comercio_turismo_pymes, cultura, empleo, educacion, industria_energia, i+d+i, servicios_sociales, transporte... Opcional.
        cnae: Código CNAE (2 dígitos) para filtrar por sector. Las convocatorias sin sector se incluyen. Opcional.
        dias_atras: Cuántos días hacia atrás buscar convocatorias registradas (por defecto 90).
        solo_abiertas: Si solo se devuelven las abiertas o próximas a abrir.
        max_resultados: Número máximo de resultados.
    """
    return _seguro(request, bdns.buscar_ayudas, texto or "", comunidad or None, beneficiario or None, finalidad or None,
                   cnae or None, int(_num(dias_atras, 90)), bool(solo_abiertas), int(_num(max_resultados, 20)))


def ficha_ayuda(codigo_bdns: str, request: gr.Request = None) -> str:
    """Devuelve la ficha completa de una convocatoria de ayudas por su código BDNS, con el estado de su plazo.

    Args:
        codigo_bdns: Código BDNS de la convocatoria (número, ej. "945340").
    """
    def _ficha(codigo):
        d = {k: v for k, v in bdns.detalle(codigo).items() if k != "advertencia"}
        d["estado_plazo"] = bdns.calcular_estado(d)
        d["enlace"] = bdns.WEB + str(d.get("codigoBDNS"))
        d["fuente"] = bdns.FUENTE
        return d

    return _seguro(request, _ficha, codigo_bdns)


def buscar_licitaciones(texto: str = "", comunidad: str = "", cpv: str = "", tipo_contrato: str = "",
                        importe_min: float | None = None, importe_max: float | None = None,
                        max_resultados: float = 20, request: gr.Request = None) -> str:
    """Busca licitaciones públicas en plazo de presentación de ofertas en la Plataforma de Contratación del Sector Público.

    Args:
        texto: Palabras que deben aparecer en el título o el órgano de contratación. Opcional.
        comunidad: Comunidad autónoma donde se ejecuta el contrato (madrid, cataluna, ...). Opcional.
        cpv: Código CPV o prefijo (ej. "79" servicios a empresas, "7231" desarrollo de software). Opcional.
        tipo_contrato: suministros, servicios, obras, concesión de servicios... Opcional.
        importe_min: Importe mínimo sin IVA en euros. Opcional.
        importe_max: Importe máximo sin IVA en euros. Opcional.
        max_resultados: Número máximo de resultados.
    """
    return _seguro(request, placsp.buscar_licitaciones, texto or "", comunidad or None, cpv or None, tipo_contrato or None,
                   _num(importe_min), _num(importe_max), True, int(_num(max_resultados, 20)))


def calcular_plazo(fecha_notificacion: str, cantidad: float, unidad: str = "dias_habiles",
                   comunidades: str = "", festivos_locales: str = "", request: gr.Request = None) -> str:
    """Calcula el último día de un plazo administrativo según el artículo 30 de la Ley 39/2015.

    Usa el calendario oficial de días inhábiles publicado en el BOE (sábados, domingos, festivos nacionales y autonómicos).

    Args:
        fecha_notificacion: Fecha de la notificación o publicación (AAAA-MM-DD o DD/MM/AAAA). El plazo empieza a contar al día siguiente.
        cantidad: Número de días, meses o años del plazo.
        unidad: dias_habiles (por defecto), dias_naturales, meses o anios.
        comunidades: Comunidades autónomas a considerar, separadas por comas (la del interesado y la del órgano). Ej. "madrid" o "madrid, cataluna".
        festivos_locales: Festivos locales del municipio, separados por comas (AAAA-MM-DD). Opcional.
    """
    return _seguro(request, plazos.calcular_vencimiento, fecha_notificacion, int(_num(cantidad, 0)), unidad or "dias_habiles",
                   _lista(comunidades), _lista(festivos_locales))


def contar_dias_habiles(desde: str, hasta: str, comunidades: str = "", festivos_locales: str = "", request: gr.Request = None) -> str:
    """Cuenta los días hábiles (Ley 39/2015) entre dos fechas: excluye la primera e incluye la última.

    Args:
        desde: Fecha inicial (AAAA-MM-DD o DD/MM/AAAA).
        hasta: Fecha final (AAAA-MM-DD o DD/MM/AAAA).
        comunidades: Comunidades autónomas a considerar, separadas por comas. Opcional.
        festivos_locales: Festivos locales, separados por comas (AAAA-MM-DD). Opcional.
    """
    return _seguro(request, plazos.contar_dias_habiles, desde, hasta, _lista(comunidades), _lista(festivos_locales))


def boe_del_dia(fecha: str = "", texto: str = "", secciones: str = "", request: gr.Request = None) -> str:
    """Lista las disposiciones y anuncios del Boletín Oficial del Estado (BOE) de un día.

    Args:
        fecha: Fecha del BOE (AAAA-MM-DD). Vacío = hoy.
        texto: Palabras que deben aparecer en el título o el departamento. Opcional.
        secciones: Secciones separadas por comas: 1 (disposiciones generales), 2A, 2B (oposiciones), 3 (otras disposiciones), 4, 5A (contratación), 5B (otros anuncios, extractos de ayudas), 5C, T. Opcional.
    """
    return _seguro(request, boe.sumario, fecha or None, texto or "", _lista(secciones))


def buscar_en_boe(texto: str, dias: float = 7, secciones: str = "", request: gr.Request = None) -> str:
    """Busca un texto en los sumarios del BOE de los últimos días (máximo 31).

    Args:
        texto: Palabras que deben aparecer en el título o el departamento.
        dias: Número de días hacia atrás (1-31).
        secciones: Secciones separadas por comas (1, 2A, 2B, 3, 4, 5A, 5B, 5C, T). Opcional.
    """
    return _seguro(request, boe.buscar_en_boe, texto, int(_num(dias, 7)), _lista(secciones))


# ------------------------------------------------------------------ interfaz

def _texto_planes() -> str:
    """Bloque de planes de pago, si están configurados (RADAR_ENLACE_PRO / RADAR_ENLACE_DESPACHO)."""
    pro, despacho = os.environ.get("RADAR_ENLACE_PRO"), os.environ.get("RADAR_ENLACE_DESPACHO")
    if not (pro or despacho):
        return ""
    limite = os.environ.get("RADAR_LIMITE_GRATIS", "0")
    partes = ["\n\n## Planes\n"]
    if limite and limite != "0":
        partes.append(f"- **Gratis**: {limite} consultas al día, sin registro.\n")
    if pro:
        partes.append(f"- **Pro — 19 €/mes**: sin límite diario, aviso semanal por email (5 perfiles) y 1 clave de acceso. [Suscribirme]({pro})\n")
    if despacho:
        partes.append(f"- **Despacho — 49 €/mes**: sin límite, aviso semanal por email (25 perfiles) y hasta 5 claves. [Suscribirme]({despacho})\n")
    partes.append("\nTras el pago recibirás tu clave por email. Envíala en la cabecera `X-API-Key`.")
    return "".join(partes)


def _iface(fn, inputs, titulo, ejemplos=None):
    return gr.Interface(fn=fn, inputs=inputs, outputs=gr.JSON(label="Resultado"), title=None,
                        description=None, examples=ejemplos, api_name=fn.__name__, flagging_mode="never",
                        cache_examples=False)


tipos = list(TIPOS_CLIENTE)
pestanas = [
    _iface(radar_de_cliente, [
        gr.Dropdown(tipos, value="pyme", label="Tipo de cliente"),
        gr.Dropdown(CCAA, value="madrid", label="Comunidad autónoma"),
        gr.Textbox(value="", label="Palabras clave (opcional)"),
        gr.Textbox(value="", label="CNAE (opcional)"),
        gr.Textbox(value="", label="CPV para licitaciones (opcional)"),
        gr.Checkbox(value=True, label="Incluir licitaciones"),
    ], "Radar de cliente", [["autonomo", "cataluna", "digitalizacion", "", "", False]]),
    _iface(buscar_ayudas, [
        gr.Textbox(value="", label="Texto"), gr.Dropdown(CCAA, value="", label="Comunidad"),
        gr.Dropdown([""] + list(bdns.TIPOS_BENEFICIARIO), value="", label="Beneficiario"),
        gr.Dropdown([""] + list(bdns.FINALIDADES), value="", label="Finalidad"),
        gr.Textbox(value="", label="CNAE"), gr.Number(value=90, label="Días hacia atrás"),
        gr.Checkbox(value=True, label="Solo abiertas o próximas"), gr.Number(value=20, label="Máx. resultados"),
    ], "Ayudas"),
    _iface(ficha_ayuda, [gr.Textbox(label="Código BDNS")], "Ficha de ayuda"),
    _iface(buscar_licitaciones, [
        gr.Textbox(value="", label="Texto"), gr.Dropdown(CCAA, value="", label="Comunidad"), gr.Textbox(value="", label="CPV"),
        gr.Dropdown(["", "suministros", "servicios", "obras", "concesión de servicios"], value="", label="Tipo de contrato"),
        gr.Number(value=0, label="Importe mínimo (€ sin IVA, 0 = sin límite)"), gr.Number(value=0, label="Importe máximo (€ sin IVA, 0 = sin límite)"),
        gr.Number(value=20, label="Máx. resultados"),
    ], "Licitaciones"),
    _iface(calcular_plazo, [
        gr.Textbox(label="Fecha de notificación/publicación", placeholder="2026-12-01"),
        gr.Number(value=10, label="Cantidad"),
        gr.Dropdown(list(plazos.UNIDADES), value="dias_habiles", label="Unidad"),
        gr.Textbox(value="", label="Comunidades (separadas por comas)", placeholder="madrid"),
        gr.Textbox(value="", label="Festivos locales (AAAA-MM-DD, separados por comas)"),
    ], "Calcular plazo", [["2026-12-01", 15, "dias_habiles", "madrid", ""]]),
    _iface(contar_dias_habiles, [
        gr.Textbox(label="Desde"), gr.Textbox(label="Hasta"),
        gr.Textbox(value="", label="Comunidades"), gr.Textbox(value="", label="Festivos locales"),
    ], "Días hábiles"),
    _iface(boe_del_dia, [gr.Textbox(value="", label="Fecha (vacío = hoy)"), gr.Textbox(value="", label="Texto"),
                         gr.Textbox(value="", label="Secciones")], "BOE del día"),
    _iface(buscar_en_boe, [gr.Textbox(label="Texto"), gr.Number(value=7, label="Días"),
                           gr.Textbox(value="", label="Secciones")], "Buscar en BOE"),
]
nombres = ["Radar de cliente", "Ayudas", "Ficha de ayuda", "Licitaciones", "Calcular plazo", "Días hábiles",
           "BOE del día", "Buscar en BOE"]

with gr.Blocks(title="Radar Gestorías · ayudas, licitaciones y plazos") as demo:
    gr.Markdown(
        "# Radar Gestorías\n"
        "Ayudas y subvenciones abiertas (BDNS), licitaciones en plazo (Plataforma de Contratación del Sector Público), "
        "BOE diario y cálculo de plazos en días hábiles (Ley 39/2015) — **para personas y para agentes de IA (MCP)**.\n\n"
        "Fuentes oficiales: BDNS/SNPSAP, PLACSP y BOE (Ministerio de Hacienda y AEBOE). Resultados orientativos: "
        "verifica siempre en la fuente oficial."
        + _texto_planes()
    )
    gr.TabbedInterface(pestanas, nombres)

if __name__ == "__main__":
    placsp.INDICE.arrancar()
    demo.launch(mcp_server=True, server_name="0.0.0.0")
