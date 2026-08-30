# Verificador Normativo — Salud (SGSSS Colombia)

Herramienta pequeña que verifica si una norma del sector salud colombiano
(ley, decreto, resolución, circular) sigue vigente, usando búsqueda web
real y citando la fuente exacta — o admitiendo explícitamente cuando no
puede verificarlo, en vez de inventar una respuesta.

## Por qué existe

Nace de un proyecto anterior (un asistente multiagente de auditoría
médica) que terminó siendo más complejo de lo necesario para este
problema puntual. Este verificador es la versión mínima y correcta:
**una sola llamada bien diseñada**, con reglas anti-alucinación
explícitas, en vez de una arquitectura multiagente innecesaria.

## Qué hace

- Recibe una pregunta o nombre de norma por línea de comandos.
- Consulta un modelo con búsqueda web real activada (Gemini/Vertex AI o
  Claude, intercambiables).
- Devuelve un resultado **estructurado** (JSON): estado de vigencia,
  resumen, URL fuente, advertencias.
- La **URL de la fuente se toma del resultado real de la búsqueda**
  (grounding de Google / resultado de la herramienta web_search de
  Claude), nunca de lo que el modelo escriba de memoria — así se elimina
  una vía completa de alucinación. **Nota sobre Vertex/Gemini**: Google
  entrega estas URLs como links de redirect propios
  (`vertexaisearch.cloud.google.com/...`), no la URL directa del sitio.
  El script intenta resolver el destino real, pero esto es una
  [limitación conocida y sin solución oficial](https://github.com/googleapis/python-genai/issues/1322)
  de la API de Google — a veces resuelve, a veces no. Cuando no resuelve,
  el link de redirect sigue siendo válido y funcional (te lleva al sitio
  real si lo abres), solo menos legible a simple vista.
- **Prioriza fuentes oficiales activamente**: si la primera búsqueda no
  encuentra un dominio `.gov.co`, el script reintenta automáticamente
  **una vez más** con la búsqueda dirigida explícitamente a Minsalud,
  Supersalud, Función Pública y SUIN-Juriscol. Si aun así no encuentra
  fuente oficial, te lo advierte con claridad — nunca presenta un blog
  privado con la misma confianza que una fuente del Estado.
- Si no encuentra una fuente verificable, lo dice explícitamente — nunca
  inventa una resolución, fecha o estado.
- Cachea resultados 24h para no repetir consultas idénticas.

## Proveedores soportados

| Proveedor | Motor | Costo | Requiere |
|---|---|---|---|
| `vertex` (default) | Gemini 2.5 Flash + Google Search grounding | Gratis con créditos GCP | `gcloud auth application-default login` |
| `claude` | Claude Sonnet 5 + web_search | De pago | `ANTHROPIC_API_KEY` |

La lógica de negocio (caché, formato de salida, reglas anti-alucinación)
es idéntica sin importar el proveedor — solo cambia qué función hace la
llamada real al modelo. Cambiar de proveedor es una sola bandera:
`--provider claude`.

## ¿Cuánto cuesta cada consulta?

El script te muestra el costo **exacto** de cada llamada real (no una estimación), calculado a partir de los tokens que la propia API reporta haber usado — no de una suposición.

```
💰 Costo de esta consulta (vertex):
   Tokens: 850 entrada + 210 salida
   Tokens:  $0.000778
   Búsqueda: $0.035000 (si aplica, ver nota)
   TOTAL:    $0.035778 USD
   ℹ️  El costo de grounding ($0.0350) solo aplica si ya superaste las
      1500 consultas gratis de HOY en tu proyecto de GCP...
```

**Precios oficiales (verificados agosto 2026, pueden cambiar — confirmar en
[cloud.google.com/vertex-ai/pricing](https://cloud.google.com/vertex-ai/generative-ai/pricing) y [anthropic.com/pricing](https://www.anthropic.com/pricing)):**

| Proveedor | Input | Output | Búsqueda web |
|---|---|---|---|
| Vertex (Gemini 2.5 Flash) | $0.30 / millón de tokens | $2.50 / millón de tokens | **1,500 gratis/día**, luego $35/1,000 |
| Claude (Sonnet 5) | $3.00 / millón de tokens | $15.00 / millón de tokens | $10/1,000, sin cuota gratis |

**Lo importante:** con Vertex, mientras no superes 1,500 consultas de
búsqueda por día en tu proyecto de GCP, **el único costo real es el de
tokens** — normalmente menos de medio centavo de dólar por consulta. El
script siempre muestra el costo de búsqueda por si acaso, pero en uso
personal casi nunca aplica.

## Instalación

```bash
python -m venv .venv
```

**Importante en Windows con Python de Microsoft Store**: activar el venv
(`.venv\Scripts\activate`) no siempre basta — los "App execution aliases"
de Windows a veces interceptan el comando `python`/`pip` por encima del
venv activado, y los paquetes terminan instalándose fuera del venv sin
avisar claramente. Para evitarlo, usa siempre la ruta completa al Python
del venv:

```powershell
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

En Linux/Mac, el `source .venv/bin/activate` normal no tiene este problema.

```bash
cp .env.example .env
```

**Para usar Vertex AI (gratis, por defecto):**
```bash
gcloud auth application-default login
```
Luego edita `.env` y coloca tu `GOOGLE_CLOUD_PROJECT`.

**Para usar Claude (de pago, opcional):**
Coloca tu API key en `.env`
([console.anthropic.com](https://console.anthropic.com)).

## Uso

### Opción fácil: doble clic (Windows)

Después de la instalación inicial (ver abajo), simplemente haz **doble clic
en `verificar.bat`**. Se abre una ventana que:

- La primera vez, crea el entorno virtual e instala todo automáticamente.
- Verifica que tengas `.env` configurado y credenciales de Google Cloud.
- Te deja escribir consultas una tras otra, sin volver a escribir comandos.
- Escribe `salir` para cerrar.

Sigue necesitando que hayas hecho `gcloud auth application-default login`
una vez y que `.env` tenga tu `GOOGLE_CLOUD_PROJECT` — el `.bat` no
configura eso por ti, solo automatiza lo demás.

### Línea de comandos

```bash
python verificador.py "¿Sigue vigente la Resolución 3100 de 2019?"
```

Para usar Claude en vez de Vertex:
```bash
python verificador.py "¿Sigue vigente la Resolución 3100 de 2019?" --provider claude
```

Salida:
```
Norma consultada: Resolución 3100 de 2019
Estado: ✅ VIGENTE

Resumen: ...
Fuente: https://...
```

### Modo demo (sin gastar API real)

```bash
python verificador.py "Circular 016 de 2024" --demo
```

### Salida en JSON (para integrar con otro script)

```bash
python verificador.py "Decreto 780 de 2016" --json
```

### Forzar consulta nueva, ignorando caché

```bash
python verificador.py "Resolución X" --no-cache
```

## Tests

```bash
pytest tests/
```

Los tests usan mocks — no requieren `ANTHROPIC_API_KEY` ni hacen llamadas
reales a la API.

## Diseño

- **Una función, una responsabilidad**: `verificar_norma()` orquesta;
  cada proveedor tiene su propia función de llamada aislada
  (`_consultar_vertex`, `_consultar_claude`); el resto son detalles de
  presentación (CLI, caché).
- **La fuente nunca sale del modelo**: se le pide al modelo el análisis
  (vigente sí/no/parcial + resumen), pero la URL se extrae por separado
  del resultado real de la herramienta de búsqueda. Es una capa extra de
  protección contra alucinación de URLs, más allá de instruirlo por prompt.
- **Salida estructurada, no texto libre**: el prompt fuerza JSON, así el
  resultado es predecible y fácil de integrar en otra herramienta.
- **Falla explícita, no silenciosa**: si falta configuración, si la API
  devuelve algo inesperado, o si no hay fuente verificable, el programa
  lo dice claramente en vez de disfrazarlo.
- **Caché simple**: JSON en disco con TTL de 24h — suficiente para este
  caso de uso, sin necesitar una base de datos.

## Limitaciones (a propósito)

- No lee normativa interna de una organización — solo lo que hay
  públicamente en la web. Para eso, la extensión natural sería agregar
  documentos propios vía la API de Documentos de Anthropic (RAG simple).
- Una sola consulta por ejecución. No es un pipeline ni un agente.
