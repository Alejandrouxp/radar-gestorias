---
title: Radar Gestorías
emoji: 📡
colorFrom: red
colorTo: yellow
sdk: gradio
sdk_version: 6.33.1
python_version: "3.11"
app_file: app.py
pinned: false
license: mit
short_description: Ayudas, licitaciones y plazos de España para agentes IA
tags:
  - mcp
  - mcp-server
  - spain
  - government-data
  - grants
  - public-procurement
---

# 📡 Radar Gestorías

**Ayudas y subvenciones abiertas, licitaciones públicas en plazo, BOE diario y cálculo de plazos en días hábiles — para gestorías, despachos y consultoras, y para sus agentes de IA.**

Servidor **MCP** + **API** + **web** sobre datos oficiales de España:

| Fuente | Qué aporta |
|---|---|
| [BDNS / SNPSAP](https://www.infosubvenciones.es/bdnstrans/GE/es/index) | Convocatorias de ayudas y subvenciones (estatales, autonómicas y locales) |
| [Plataforma de Contratación del Sector Público](https://contrataciondelestado.es) | Licitaciones en plazo de presentación de ofertas |
| [BOE – datos abiertos](https://www.boe.es/datosabiertos/) | Sumario diario y calendario oficial de días inhábiles |

## ¿Qué lo hace distinto?

- **Radar por cliente**: dices "pyme de hostelería en Madrid" y devuelve las ayudas abiertas y licitaciones en plazo que le encajan, ordenadas por fecha de fin.
- **Estado real del plazo**: muchas convocatorias no traen fecha de fin, solo un texto ("quince días hábiles desde la publicación del extracto"). El radar lo lee y **calcula la fecha estimada** con el calendario oficial.
- **Calculadora de plazos (Ley 39/2015, art. 30)**: días hábiles, naturales, meses y años; festivos nacionales y autonómicos del calendario oficial publicado en el BOE; festivos locales opcionales.

## Herramientas MCP

| Herramienta | Para qué |
|---|---|
| `radar_de_cliente` | Ayudas + licitaciones para un perfil de cliente (tipo, comunidad, CNAE, CPV, palabras clave) |
| `buscar_ayudas` | Buscar convocatorias en la BDNS con estado del plazo |
| `ficha_ayuda` | Ficha completa de una convocatoria por código BDNS |
| `buscar_licitaciones` | Licitaciones en plazo por texto, comunidad, CPV, tipo e importe |
| `calcular_plazo` | Último día de un plazo administrativo |
| `contar_dias_habiles` | Días hábiles entre dos fechas |
| `boe_del_dia` | Sumario del BOE de un día, filtrable |
| `buscar_en_boe` | Buscar en los sumarios del BOE de los últimos días |

### Conectar desde Claude, Cursor, VS Code…

Versión pública en Hugging Face Spaces ([abrir la web](https://huggingface.co/spaces/Andruxp/radar-gestorias)):

```json
{
  "mcpServers": {
    "radar-gestorias": {
      "url": "https://andruxp-radar-gestorias.hf.space/gradio_api/mcp/"
    }
  }
}
```

Para clientes que solo admiten stdio:

```json
{
  "mcpServers": {
    "radar-gestorias": {
      "command": "npx",
      "args": ["mcp-remote", "https://andruxp-radar-gestorias.hf.space/gradio_api/mcp/sse"]
    }
  }
}
```

## Ejecutar en tu ordenador

```bash
pip install -r requirements.txt
python app.py
# Web: http://localhost:7860   ·   MCP: http://localhost:7860/gradio_api/mcp/
```

Pruebas: `pip install pytest && pytest`

### Actualizar el calendario de días inhábiles

Cada noviembre el BOE publica el calendario del año siguiente ("Resolución … de la Secretaría de Estado de Función Pública, por la que se establece a efectos de cómputo de plazos, el calendario de días inhábiles…"). Con su identificador:

```bash
python scripts/actualizar_inhabiles.py BOE-A-2026-23826
```

## Planes y claves de acceso

Por defecto el servidor es libre. Quien lo despliegue puede activar un límite gratuito y claves de pago con variables de entorno (en Hugging Face: *Settings → Variables and secrets*):

| Variable | Qué hace |
|---|---|
| `RADAR_LIMITE_GRATIS` | Consultas al día por IP sin clave (0 = sin límite) |
| `RADAR_CLAVES` (secreto) | Claves de pago: `clave1:pro,clave2:despacho` |
| `RADAR_URL_PLANES` | Enlace a la página de planes que se muestra al llegar al límite |
| `RADAR_ENLACE_PRO`, `RADAR_ENLACE_DESPACHO` | Enlaces de pago (Stripe) que se muestran en la web |

Los clientes envían su clave en la cabecera `X-API-Key` (o `Authorization: Bearer …`):

```json
{"mcpServers": {"radar-gestorias": {"url": "https://andruxp-radar-gestorias.hf.space/gradio_api/mcp/", "headers": {"X-API-Key": "TU_CLAVE"}}}}
```

## Aviso semanal por email

Cada lunes, `.github/workflows/aviso-semanal.yml` busca lo nuevo y lo que cierra pronto para cada cliente de cada suscriptor y se lo envía por email. Se configura en GitHub (*Settings → Secrets and variables → Actions → New repository secret*):

| Secreto | Qué es |
|---|---|
| `SMTP_USUARIO` | Cuenta que envía (ej. tu Gmail) |
| `SMTP_CLAVE` | Contraseña de aplicación de esa cuenta, no la contraseña normal |
| `RADAR_SUSCRIPTORES` | Lista JSON de suscriptores, como la de abajo |

```json
[
  {
    "email": "gestoria@example.com",
    "plan": "pro",
    "hasta": "2027-01-31",
    "clientes": [
      {"nombre": "Hostelería Madrid", "tipo": "autonomo", "comunidad": "madrid", "cnae": "56"},
      {"nombre": "Limpieza Madrid", "tipo": "pyme", "comunidad": "madrid", "cnae": "81", "cpv": "909"}
    ]
  }
]
```

- `plan`: `pro` (5 perfiles) o `despacho` (25). `hasta`: último día de una prueba; quítalo para quien paga. `"activo": false`: baja.
- `palabras` filtra las ayudas por título. Las licitaciones solo se incluyen si hay `cpv` o `palabras_licitaciones`.
- Usa nombres genéricos de perfil, no datos personales de los clientes.
- Probar: *Actions → Aviso semanal → Run workflow*. Deja elegir entre no enviar nada, enviarte un ejemplo solo a ti (basta con `SMTP_USUARIO` y `SMTP_CLAVE`) o enviar a todos. En tu ordenador: `python -m radar.avisos --demo --html salida/`.
- Las licitaciones salen del índice que `.github/workflows/licitaciones.yml` actualiza cada madrugada en la rama `datos`. Si lleva más de dos días sin poder actualizarse, el email sale con las ayudas y avisa de que faltan las licitaciones.
- GitHub pausa las tareas programadas de un repositorio público tras 60 días sin actividad: si llega ese aviso, reactívala en *Actions*.

## Límites y avisos

- Resultados **orientativos**: verifica siempre en la convocatoria, el pliego o la norma oficial.
- Licitaciones: se indexan las publicadas o actualizadas este mes y el anterior en el feed oficial de la PLACSP. El índice se actualiza cada madrugada en la rama `datos`, y la fuente a veces publica con varios días de retraso. Algunas comunidades tienen plataformas propias que se agregan con retraso.
- Plazos: solo procedimiento administrativo (Ley 39/2015). No calcula plazos procesales/judiciales. Los festivos locales hay que indicarlos.
- Uso responsable de las APIs públicas: el servidor usa caché y pocas peticiones simultáneas.

## Licencia y fuentes

Código: MIT. Datos: reutilización de información del sector público (Ley 37/2007). Fuentes: Base de Datos Nacional de Subvenciones — Ministerio de Hacienda ([aviso legal](https://www.infosubvenciones.es/bdnstrans/GE/es/avisolegal)); Plataforma de Contratación del Sector Público — Ministerio de Hacienda; Agencia Estatal Boletín Oficial del Estado ([aviso legal](https://www.boe.es/informacion/aviso_legal/index.php)). Este proyecto no está afiliado a ninguna administración pública.

---

## English

**Radar Gestorías** is an MCP server (plus web UI and API) that gives AI agents access to official Spanish public data: open grants and subsidies (BDNS), public tenders open for bids (PLACSP), the daily BOE gazette, and an administrative deadline calculator (business days under Law 39/2015, using the official holiday calendar for each region). Built with Gradio (`mcp_server=True`); deployable as a Hugging Face Space. MIT license.
