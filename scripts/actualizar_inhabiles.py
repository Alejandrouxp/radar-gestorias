"""Genera radar/data/inhabiles_AAAA.json a partir de la resolución oficial del BOE.

Cada año la Secretaría de Estado de Función Pública publica en el BOE el
"calendario de días inhábiles a efectos de cómputo de plazos" (art. 30.7 Ley 39/2015).

Uso:  python scripts/actualizar_inhabiles.py BOE-A-2026-23826
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from radar.comunidades import COMUNIDADES, comunidades_en_texto  # noqa: E402
from radar.util import MESES, http, normaliza  # noqa: E402


def descargar_texto(boe_id: str) -> str:
    r = http().get("https://www.boe.es/diario_boe/txt.php", params={"id": boe_id})
    r.raise_for_status()
    s = r.text
    i = s.find('id="textoxslt"')
    t = re.sub(r"<[^>]+>", "|", s[i:])
    t = html.unescape(re.sub(r"\s+", " ", t))
    return re.sub(r"(\|\s*)+", "|", t)


def parsear(boe_id: str, texto: str) -> dict:
    m = re.search(r"(\d{4}) Calendario de días inhábiles", texto)
    if not m:
        raise SystemExit("No encuentro el anexo 'AAAA Calendario de días inhábiles' en el texto.")
    anio = int(m.group(1))
    anexo = texto[m.end():]
    fin = anexo.find("Análisis|")
    anexo = anexo[:fin] if fin > 0 else anexo
    notas_ini = anexo.find("1. En la")
    notas = anexo[notas_ini:].strip("|") if notas_ini > 0 else ""
    cuerpo = anexo[:notas_ini] if notas_ini > 0 else anexo

    nacional: list[str] = []
    autonomicos: dict[str, list[str]] = {k: [] for k in COMUNIDADES}
    mes = None
    for trozo in cuerpo.split("|"):
        trozo = trozo.strip()
        mm = re.match(r"(\w+): Todos los sábados", trozo)
        if mm and normaliza(mm.group(1)) in MESES:
            mes = MESES[normaliza(mm.group(1))]
            continue
        md = re.match(r"Día (\d+): Inhábil en (.*)", trozo)
        if md and mes:
            fecha = f"{anio}-{mes:02d}-{int(md.group(1)):02d}"
            donde = md.group(2)
            if "todo el territorio nacional" in donde:
                nacional.append(fecha)
            else:
                ccaa = comunidades_en_texto(donde)
                if not ccaa:
                    raise SystemExit(f"No reconozco las comunidades de: {trozo}")
                for c in ccaa:
                    autonomicos[c].append(fecha)
    return {
        "anio": anio,
        "fuente": f"https://www.boe.es/buscar/doc.php?id={boe_id}",
        "boe_id": boe_id,
        "descripcion": "Calendario de días inhábiles a efectos de cómputo de plazos (art. 30.7 Ley 39/2015). "
        "Además, todos los sábados y domingos son inhábiles.",
        "nacional": nacional,
        "autonomicos": autonomicos,
        "notas": notas,
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    boe_id = sys.argv[1]
    datos = parsear(boe_id, descargar_texto(boe_id))
    destino = Path(__file__).resolve().parents[1] / "radar" / "data" / f"inhabiles_{datos['anio']}.json"
    destino.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Guardado {destino} ({len(datos['nacional'])} festivos nacionales)")


if __name__ == "__main__":
    main()
