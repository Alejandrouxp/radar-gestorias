"""Aviso semanal por email: novedades y plazos que vencen, para cada cliente de cada gestoría.

Uso:
    python -m radar.avisos                 # prueba: no envía nada, solo resume lo que enviaría
    python -m radar.avisos --html salida/  # prueba: además guarda cada email como HTML
    python -m radar.avisos --demo          # prueba con un suscriptor inventado y datos reales
    python -m radar.avisos --a-mi          # envía ese ejemplo solo a SMTP_USUARIO, para probar el correo
    python -m radar.avisos --enviar        # envía los emails

Variables de entorno (en GitHub: Settings → Secrets and variables → Actions):
- RADAR_SUSCRIPTORES: lista JSON de suscriptores (formato en el README). Lleva emails: nunca va en el repositorio.
- SMTP_USUARIO, SMTP_CLAVE: cuenta que envía (en Gmail, una "contraseña de aplicación").
- SMTP_SERVIDOR (smtp.gmail.com), SMTP_PUERTO (465): opcionales.

No guarda estado: "nuevo" es lo registrado en los últimos 7 días, así que debe ejecutarse una vez por semana.
Los registros de GitHub Actions son públicos en un repositorio público: aquí nunca se imprimen emails ni nombres.
"""
from __future__ import annotations

import argparse
import json
import os
import smtplib
import ssl
import sys
import time
from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape
from pathlib import Path
from urllib.parse import quote

import httpx

from . import bdns, placsp
from .comunidades import COMUNIDADES, clave_comunidad
from .perfil import TIPOS_CLIENTE
from .plazos import contar_dias_habiles
from .util import hoy, parse_fecha


class FuenteNoDisponible(RuntimeError):
    """Una fuente oficial no responde bien. Su mensaje nunca lleva datos de suscriptores."""


DIAS_NUEVO = 7
DIAS_VENCE = 10          # días naturales para "cierran pronto"
MAX_POR_BLOQUE = 10
MAX_ABIERTAS = 5
OTRAS = "Ayudas nuevas de otros sectores, por si alguna encaja"
ABIERTAS = "Ayudas de su sector que siguen abiertas"
NO_SON_NOVEDAD = (OTRAS, ABIERTAS)   # no cuentan en el total ni en el asunto
MAX_RETRASO_LICITACIONES = 4   # días; con datos más viejos el email dice que faltan
LIMITE_CLIENTES = {"pro": 5, "despacho": 25}

DEMO = [{"email": "demo@example.com", "plan": "pro", "clientes": [
    {"nombre": "Bar en Madrid", "tipo": "autonomo", "comunidad": "madrid", "cnae": "56"},
    {"nombre": "Productora cultural", "tipo": "pyme", "comunidad": "madrid", "cnae": "90"},
    {"nombre": "Empresa de limpieza", "tipo": "pyme", "comunidad": "madrid", "cnae": "81", "cpv": "909"},
]}]


# ---------------------------------------------------------------- suscriptores

def leer_suscriptores(texto: str) -> list[dict]:
    """Valida la lista y descarta a quien está de baja o con la prueba terminada."""
    if not (texto or "").strip():
        return []
    try:
        datos = json.loads(texto)
    except json.JSONDecodeError as e:
        # sin mostrar el contenido: puede llevar emails
        raise ValueError(f"RADAR_SUSCRIPTORES no es JSON válido (línea {e.lineno}, columna {e.colno}).") from None
    if not isinstance(datos, list):
        raise ValueError("RADAR_SUSCRIPTORES debe ser una lista: [ {...}, {...} ]")
    activos = []
    for i, s in enumerate(datos, 1):
        if not isinstance(s, dict) or "@" not in str(s.get("email", "")):
            raise ValueError(f"Suscriptor {i}: falta un email válido.")
        if s.get("activo", True) is False:
            continue
        hasta = parse_fecha(s.get("hasta"))
        if hasta and hasta < hoy():
            continue
        plan = s.get("plan", "pro")
        if plan not in LIMITE_CLIENTES:
            raise ValueError(f"Suscriptor {i}: plan no reconocido. Opciones: {', '.join(LIMITE_CLIENTES)}")
        clientes = s.get("clientes") or []
        if not clientes:
            raise ValueError(f"Suscriptor {i}: no tiene clientes.")
        if len(clientes) > LIMITE_CLIENTES[plan]:
            raise ValueError(f"Suscriptor {i}: {len(clientes)} clientes; el plan {plan} admite {LIMITE_CLIENTES[plan]}.")
        for c in clientes:
            if c.get("tipo") not in TIPOS_CLIENTE:
                raise ValueError(f"Suscriptor {i}: tipo de cliente no reconocido. Opciones: {', '.join(TIPOS_CLIENTE)}")
            clave_comunidad(c.get("comunidad"))
        activos.append(s)
    return activos


# ---------------------------------------------------------------- búsqueda

def cargar_licitaciones(fichero: str | None = None) -> None:
    """Usa el índice ya preparado (`python -m radar.placsp fichero`) o, sin él, lo descarga."""
    if fichero:
        placsp.INDICE.importar(fichero)
    else:
        placsp.INDICE.cargar_meses()
        placsp.INDICE.completar()
    limite = (hoy() - timedelta(days=MAX_RETRASO_LICITACIONES)).isoformat()
    if (placsp.INDICE.publicado or "") < limite:
        raise FuenteNoDisponible("licitaciones atrasadas")


def _habiles(fin: str | None, ccaa: str | None) -> int | None:
    if not fin or date.fromisoformat(fin) < hoy():
        return None
    return contar_dias_habiles(hoy(), fin, [ccaa] if ccaa else [])["dias_habiles"]


def _buscar_ayudas(intentos: int = 5, espera: float = 30, **k) -> dict:
    """Repite la búsqueda si faltan fichas. Las ya leídas están en caché: solo se piden las que faltan."""
    for n in range(1, intentos + 1):
        try:
            r = bdns.buscar_ayudas(**k)
            if not r["fichas_no_leidas"]:
                return r
            fallo = f"{r['fichas_no_leidas']} de {r['revisadas']} fichas sin leer"
        except httpx.HTTPError as e:
            r, fallo = None, type(e).__name__
        print(f"  BDNS, intento {n}: {fallo}")
        if n < intentos:
            time.sleep(espera * n)
    if r is None or r["fichas_no_leidas"] > max(2, r["revisadas"] * 0.05):
        raise FuenteNoDisponible(f"BDNS incompleta: {fallo}")
    return r


def _es_del_sector(a: dict, cnae: str | None) -> bool:
    return bdns._encaja_sector({"sectores": [{"codigo": s.split()[0]} for s in a.get("sectores") or [] if s.split()]}, cnae)


def _ayudas(c: dict, ccaa: str | None) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Devuelve (nuevas de su sector, que cierran pronto, que siguen abiertas, nuevas de otros sectores).

    Las de otros sectores se enseñan aparte porque la BDNS a veces clasifica la ayuda por su finalidad
    (ej. contratación → "educación") y no por quién puede pedirla.
    """
    comun = dict(texto=c.get("palabras", ""), comunidad=ccaa, beneficiario=TIPOS_CLIENTE[c["tipo"]],
                 solo_abiertas=False, max_resultados=1000,
                 incluir_instrumentales=False, solo_estatales=not ccaa)
    recientes = _buscar_ayudas(dias_atras=DIAS_NUEVO, max_revisadas=1000, **comun)
    anteriores = _buscar_ayudas(dias_atras=90, max_revisadas=1500, **comun)

    def item(a):
        p = a["plazo"]
        return {"titulo": a["titulo"], "organo": a["organo"], "fin": p["fin"], "estimado": p["fin_estimado"],
                "inicio": p["inicio"] if p["estado"] == "proxima" else None,
                "texto_plazo": p["texto_plazo"], "habiles": _habiles(p["fin"], ccaa), "enlace": a["enlace"]}

    nuevas = [a for a in recientes["resultados"] if a["plazo"]["estado"] in ("abierta", "proxima", "sin_fecha")]
    vistas = {a["codigo_bdns"] for a in nuevas}
    limite = (hoy() + timedelta(days=DIAS_VENCE)).isoformat()
    propias = [a for a in nuevas if _es_del_sector(a, c.get("cnae"))]
    otras = [a for a in nuevas if not _es_del_sector(a, c.get("cnae"))]
    abiertas = [a for a in anteriores["resultados"] if a["plazo"]["estado"] == "abierta"
                and _es_del_sector(a, c.get("cnae")) and a["codigo_bdns"] not in vistas]
    vencen = [a for a in abiertas if a["plazo"]["fin"] <= limite]
    siguen = [a for a in abiertas if a["plazo"]["fin"] > limite]
    return tuple([item(a) for a in grupo] for grupo in (propias, vencen, siguen, otras))


def _licitaciones(c: dict, ccaa: str | None) -> tuple[list[dict], list[dict]]:
    r = placsp.buscar_licitaciones(texto=c.get("palabras_licitaciones", ""), comunidad=ccaa, cpv=c.get("cpv"),
                                   max_resultados=1000)
    desde = (hoy() - timedelta(days=DIAS_NUEVO)).isoformat()
    limite = (hoy() + timedelta(days=DIAS_VENCE)).isoformat()
    nuevas, vencen = [], []
    for x in r["resultados"]:
        it = {"titulo": x["titulo"], "organo": x["organo"], "fin": x["fin_presentacion"], "estimado": False,
              "inicio": None, "texto_plazo": None, "habiles": _habiles(x["fin_presentacion"], ccaa),
              "importe": x["importe_sin_iva_eur"], "enlace": x["enlace"]}
        # Por fecha de publicación, no de actualización: si la fuente se atrasa, no se pierde nada
        if (x["publicado"] or "")[:10] >= desde:
            nuevas.append(it)
        elif x["fin_presentacion"] <= limite:
            vencen.append(it)
    return nuevas, vencen


def preparar(suscriptor: dict, placsp_ok: bool = True) -> dict:
    """Busca las novedades de cada cliente. Si la BDNS falla, lanza: mejor no enviar que decir "no hay nada"."""
    clientes = []
    for c in suscriptor["clientes"]:
        ccaa = clave_comunidad(c.get("comunidad"))
        ay_n, ay_v, ay_s, ay_o = _ayudas(c, ccaa)
        # Sin CPV ni palabras saldrían todas las licitaciones de la comunidad: no aporta nada.
        pide_lic = bool(c.get("cpv") or c.get("palabras_licitaciones"))
        li_n, li_v = _licitaciones(c, ccaa) if pide_lic and placsp_ok else ([], [])
        clientes.append({
            "nombre": c.get("nombre") or "Cliente",
            "comunidad": COMUNIDADES[ccaa][0] if ccaa else "Toda España",
            "bloques": [("Ayudas nuevas", ay_n), ("Ayudas que cierran pronto", ay_v),
                        ("Licitaciones nuevas o actualizadas", li_n), ("Licitaciones que cierran pronto", li_v),
                        (ABIERTAS, ay_s), (OTRAS, ay_o)],
            "faltan_licitaciones": pide_lic and not placsp_ok,
        })
    return {"clientes": clientes, "total": sum(len(b) for c in clientes for t, b in c["bloques"] if t not in NO_SON_NOVEDAD)}


# ---------------------------------------------------------------- email

def _es(f: str) -> str:
    return date.fromisoformat(f).strftime("%d/%m/%Y")


def _plazo(x: dict) -> str:
    if x["fin"]:
        t = f"Hasta el {_es(x['fin'])}"
        if x["habiles"] is not None:
            t += " (cierra hoy)" if x["fin"] == hoy().isoformat() else \
                f" ({x['habiles']} {'día hábil' if x['habiles'] == 1 else 'días hábiles'})"
        if x["estimado"]:
            t += " · fecha estimada, compruébala"
    else:
        t = "Sin fecha de fin publicada" + (f": «{x['texto_plazo'][:160]}»" if x["texto_plazo"] else "")
    if x["inicio"]:
        t = f"Abre el {_es(x['inicio'])}. " + t
    if x.get("importe"):
        t += " · " + f"{x['importe']:,.0f}".replace(",", ".") + " € sin IVA"
    return t


def asunto(datos: dict) -> str:
    n = datos["total"]
    if not n:
        return "Radar Gestorías: esta semana no hay novedades para tus clientes"
    return f"Radar Gestorías: {n} {'oportunidad' if n == 1 else 'oportunidades'} para tus clientes esta semana"


PIE = ("Resultados orientativos: comprueba siempre la convocatoria o el pliego antes de presentar nada. "
       "Fuentes: BDNS y Plataforma de Contratación del Sector Público (Ministerio de Hacienda) y BOE. "
       "Servicio no afiliado a ninguna administración pública.")
SIN_NOVEDADES = "Sin novedades de su sector esta semana."
SIN_LIC = "Esta semana no hemos podido consultar las licitaciones. Revísalas en contrataciondelestado.es."


def a_html(datos: dict, contacto: str) -> str:
    h = ['<div style="font-family:Arial,sans-serif;max-width:640px;margin:0 auto;color:#1c1c1c;line-height:1.45">',
         '<h1 style="font-size:22px">Tu radar de la semana</h1>']
    for c in datos["clientes"]:
        h.append(f'<h2 style="font-size:18px;border-top:2px solid #ddd;padding-top:16px;margin-top:28px">'
                 f'{escape(c["nombre"])} <span style="color:#666;font-weight:normal">· {escape(c["comunidad"])}</span></h2>')
        if c["faltan_licitaciones"]:
            h.append(f'<p style="color:#a33">{SIN_LIC}</p>')
        elif not any(b for t_, b in c["bloques"] if t_ not in NO_SON_NOVEDAD):
            h.append(f'<p>{SIN_NOVEDADES}</p>')
        for titulo, items in c["bloques"]:
            if not items:
                continue
            tope = MAX_ABIERTAS if titulo == ABIERTAS else MAX_POR_BLOQUE
            h.append(f'<h3 style="font-size:15px;margin-bottom:6px">{titulo} ({len(items)})</h3>')
            for x in items[:tope]:
                h.append(f'<p style="margin:0 0 14px"><a href="{escape(x["enlace"] or "", quote=True)}" '
                         f'style="color:#0b57d0;font-weight:bold">{escape(x["titulo"])}</a><br>'
                         f'{escape(_plazo(x))}<br><span style="color:#666;font-size:13px">{escape(x["organo"] or "")}</span></p>')
            if len(items) > tope:
                h.append(f'<p style="color:#666">Y {len(items) - tope} más: búscalas en la web del Radar.</p>')
    baja = f"mailto:{contacto}?subject=" + quote("Baja del aviso semanal")
    h.append(f'<p style="color:#666;font-size:12px;border-top:1px solid #ddd;padding-top:12px;margin-top:28px">{PIE}<br>'
             f'¿No quieres recibirlo? <a href="{escape(baja, quote=True)}">Darme de baja</a>.</p></div>')
    return "".join(h)


def a_texto(datos: dict, contacto: str) -> str:
    t = ["Tu radar de la semana", ""]
    for c in datos["clientes"]:
        t += [f"== {c['nombre']} · {c['comunidad']} ==", ""]
        if c["faltan_licitaciones"]:
            t += [SIN_LIC, ""]
        elif not any(b for t_, b in c["bloques"] if t_ not in NO_SON_NOVEDAD):
            t += [SIN_NOVEDADES, ""]
        for titulo, items in c["bloques"]:
            tope = MAX_ABIERTAS if titulo == ABIERTAS else MAX_POR_BLOQUE
            if items:
                t.append(f"{titulo} ({len(items)})")
                for x in items[:tope]:
                    t += [f"- {x['titulo']}", f"  {_plazo(x)}", f"  {x['enlace']}"]
                if len(items) > tope:
                    t.append(f"  Y {len(items) - tope} más: búscalas en la web del Radar.")
                t.append("")
    return "\n".join(t + [PIE, f"Para darte de baja, escribe a {contacto} con el asunto «Baja del aviso semanal»."])


def crear_email(para: str, datos: dict, remitente: str) -> EmailMessage:
    m = EmailMessage()
    m["Subject"], m["To"] = asunto(datos), para
    m["From"] = f"Radar Gestorías <{remitente}>"
    m["List-Unsubscribe"] = f"<mailto:{remitente}?subject={quote('Baja del aviso semanal')}>"
    m["Date"], m["Message-ID"] = formatdate(localtime=False), make_msgid(domain=remitente.split("@")[-1])
    m.set_content(a_texto(datos, remitente))
    m.add_alternative(a_html(datos, remitente), subtype="html")
    return m


def enviar(m: EmailMessage, usuario: str, clave: str) -> None:
    servidor = os.environ.get("SMTP_SERVIDOR") or "smtp.gmail.com"
    if servidor == "smtp.gmail.com":
        clave = "".join(clave.split())   # Google la enseña en grupos de cuatro letras separados por espacios
    with smtplib.SMTP_SSL(servidor, int(os.environ.get("SMTP_PUERTO") or 465), timeout=60,
                          context=ssl.create_default_context()) as s:
        s.login(usuario, clave)
        s.send_message(m)


# ---------------------------------------------------------------- principal

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Aviso semanal de Radar Gestorías")
    ap.add_argument("--enviar", action="store_true", help="envía los emails (sin esto solo es una prueba)")
    ap.add_argument("--demo", action="store_true", help="usa un suscriptor inventado; nunca envía")
    ap.add_argument("--html", metavar="CARPETA", help="guarda cada email como HTML")
    ap.add_argument("--licitaciones", metavar="FICHERO", help="índice preparado con python -m radar.placsp")
    ap.add_argument("--a-mi", action="store_true", help="envía el ejemplo de --demo solo a SMTP_USUARIO, para probar el correo")
    a = ap.parse_args(argv)
    if a.enviar and (a.demo or a.a_mi):
        ap.error("--enviar no se puede combinar con --demo ni --a-mi")

    try:
        suscriptores = DEMO if a.demo or a.a_mi else leer_suscriptores(os.environ.get("RADAR_SUSCRIPTORES", ""))
    except ValueError as e:
        print(f"ERROR: {e}")
        return 1
    if not suscriptores:
        print("No hay suscriptores activos: nada que enviar.")
        return 0
    usuario, clave = os.environ.get("SMTP_USUARIO", ""), os.environ.get("SMTP_CLAVE", "")
    if (a.enviar or a.a_mi) and not (usuario and clave):
        print("ERROR: faltan SMTP_USUARIO o SMTP_CLAVE.")
        return 1

    if a.a_mi:
        suscriptores = [{**DEMO[0], "email": usuario}]

    placsp_ok = True
    if any(c.get("cpv") or c.get("palabras_licitaciones") for s in suscriptores for c in s["clientes"]):
        try:
            cargar_licitaciones(a.licitaciones)
            print("Licitaciones:", placsp.INDICE.cobertura())
        except Exception as e:  # noqa: BLE001
            placsp_ok = False
            print(f"AVISO: licitaciones no disponibles ({type(e).__name__}).")

    fallos = 0
    for i, s in enumerate(suscriptores, 1):
        try:
            datos = preparar(s, placsp_ok)
            m = crear_email(s["email"], datos, usuario or "contacto@example.com")
            if a.html:
                Path(a.html).mkdir(parents=True, exist_ok=True)
                Path(a.html, f"aviso-{i}.html").write_text(
                    '<!doctype html><meta charset="utf-8">' + a_html(datos, usuario or "contacto@example.com"), encoding="utf-8")
            if a.demo:
                print(a_texto(datos, "contacto@example.com"))
            if a.enviar or a.a_mi:
                enviar(m, usuario, clave)
            print(f"Suscriptor {i}: {datos['total']} resultados, "
                  f"{'enviado' if a.enviar or a.a_mi else 'prueba, no enviado'}.")
        except Exception as e:  # noqa: BLE001  — un fallo no debe dejar sin aviso a los demás
            fallos += 1
            if isinstance(e, smtplib.SMTPAuthenticationError):
                detalle = "el correo rechaza SMTP_USUARIO o SMTP_CLAVE"
            else:
                detalle = str(e) if isinstance(e, FuenteNoDisponible) else type(e).__name__
            print(f"Suscriptor {i}: ERROR, no enviado ({detalle}).")
    return 1 if fallos or not placsp_ok else 0


if __name__ == "__main__":
    sys.exit(main())
