#!/usr/bin/env python3
"""
verificador.py
----------------
Verificador de vigencia normativa para el sector salud colombiano (SGSSS).

Hace UNA sola llamada bien diseñada a un modelo con búsqueda web activada,
y reglas estrictas anti-alucinación: si no encuentra una fuente verificable,
lo dice explícitamente en vez de inventar una resolución, fecha o estado
de vigencia.

Soporta dos proveedores intercambiables (misma lógica de negocio, distinto
backend de LLM):

  - "vertex" (por defecto): Gemini vía Vertex AI, con Google Search
    grounding nativo. Gratis con créditos de GCP. Requiere `gcloud auth
    application-default login` ya configurado.
  - "claude": Claude API con la herramienta web_search. Requiere
    ANTHROPIC_API_KEY (de pago).

Uso:
    python verificador.py "¿Sigue vigente la Resolución 3100 de 2019?"
    python verificador.py "Circular 016 de 2024" --provider claude
    python verificador.py "Circular 016 de 2024" --demo

Requiere: pip install -r requirements.txt
"""

import argparse
import hashlib
import json
import os
import sys
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass  # python-dotenv es opcional si ya exportaste las variables manualmente

CACHE_DIR = Path(__file__).parent / "cache"
CACHE_TTL_HORAS = 24  # una norma no cambia de un minuto a otro; cachear 1 día basta

# Sufijos de dominio que consideramos fuente oficial del Estado colombiano.
# La verificación es programática (no confiamos en que el modelo lo declare
# correctamente) — igual filosofía que extraer la URL del grounding real.
SUFIJOS_DOMINIO_OFICIAL = (".gov.co",)


def _es_fuente_oficial(url: str | None) -> bool:
    """Determina por el dominio real de la URL si es una fuente oficial
    del Estado colombiano. No depende de lo que el modelo afirme."""
    if not url:
        return False
    dominio = urlparse(url).netloc.lower()
    return dominio.endswith(SUFIJOS_DOMINIO_OFICIAL)


MODELO_CLAUDE = "claude-sonnet-5"
MODELO_GEMINI = "gemini-2.5-flash"
PROVEEDOR_POR_DEFECTO = "vertex"

# Precios oficiales verificados en cloud.google.com y en la documentación de
# Anthropic (agosto 2026). Verificar de nuevo si pasa mucho tiempo — estas
# tarifas cambian. USD por millón de tokens salvo que se indique otra unidad.
PRECIOS = {
    "vertex": {
        "input_por_millon": 0.30,
        "output_por_millon": 2.50,
        "grounding_gratis_dia": 1500,  # compartido entre 2.0/2.5 Flash y 2.5 Flash-Lite
        "grounding_precio_por_1000": 35.00,
    },
    "claude": {
        "input_por_millon": 3.00,
        "output_por_millon": 15.00,
        "web_search_precio_por_1000": 10.00,  # $10 por 1000 búsquedas, sin cuota gratis
    },
}


@dataclass
class InfoCosto:
    proveedor: str
    tokens_entrada: int
    tokens_salida: int
    costo_tokens_usd: float
    uso_grounding: bool
    costo_grounding_usd: float
    costo_total_usd: float
    nota: str | None = None

SYSTEM_PROMPT = """Eres un asistente de verificación normativa para el sector \
salud en Colombia (SGSSS). Tu única función es confirmar si una norma \
(ley, decreto, resolución, circular) sigue vigente y qué dice, usando \
búsqueda web real.

REGLAS ABSOLUTAS:
1. NUNCA afirmes que una norma existe, está vigente o fue derogada sin \
   haber encontrado una fuente verificable en la búsqueda. Si no la \
   encuentras, dilo explícitamente: "No se encontró una fuente oficial \
   verificable para esta norma."
2. Si la norma fue modificada o derogada parcialmente, dilo con precisión \
   (no digas "vigente" a secas si solo lo está en parte).
3. Nunca infieras el nombre de una entidad a partir de un dominio o sigla \
   sin que la fuente lo confirme explícitamente.
4. PRIORIZA SIEMPRE fuentes oficiales del Estado colombiano sobre blogs, \
   agregadores o sitios privados: dominios .gov.co (minsalud.gov.co, \
   supersalud.gov.co, funcionpublica.gov.co, suin-juriscol.gov.co, \
   secretariasenado.gov.co). Si tu primera búsqueda solo encuentra sitios \
   no oficiales, busca de nuevo específicamente en esos dominios antes de \
   responder. Usa una fuente no oficial solo si después de intentarlo no \
   encuentras ninguna fuente .gov.co, y dilo explícitamente en el campo \
   "advertencia".

Responde SIEMPRE en este formato JSON, sin texto adicional antes o después \
y SIN incluir el campo fuente_url (la URL se obtiene aparte, de la \
búsqueda real, nunca de tu propia memoria):
{
  "norma": "nombre/número de la norma consultada",
  "vigente": "si" | "no" | "parcial" | "no_verificable",
  "resumen": "resumen breve y preciso de lo encontrado",
  "advertencia": "cualquier matiz importante, o null"
}"""


@dataclass
class ResultadoVerificacion:
    norma: str
    vigente: str
    resumen: str
    fuente_url: str | None
    advertencia: str | None
    consultado_en: str
    desde_cache: bool = False
    costo: InfoCosto | None = None
    fuente_oficial: bool = False


def _clave_cache(consulta: str) -> str:
    return hashlib.sha256(consulta.strip().lower().encode("utf-8")).hexdigest()[:16]


def _leer_cache(consulta: str) -> ResultadoVerificacion | None:
    CACHE_DIR.mkdir(exist_ok=True)
    archivo = CACHE_DIR / f"{_clave_cache(consulta)}.json"
    if not archivo.exists():
        return None

    datos = json.loads(archivo.read_text(encoding="utf-8"))
    consultado_en = datetime.fromisoformat(datos["consultado_en"])
    edad_horas = (datetime.now(timezone.utc) - consultado_en).total_seconds() / 3600

    if edad_horas > CACHE_TTL_HORAS:
        return None  # expiró, se vuelve a consultar

    if datos.get("costo"):
        datos["costo"] = InfoCosto(**datos["costo"])
    datos["desde_cache"] = True
    return ResultadoVerificacion(**datos)


def _guardar_cache(consulta: str, resultado: ResultadoVerificacion) -> None:
    CACHE_DIR.mkdir(exist_ok=True)
    archivo = CACHE_DIR / f"{_clave_cache(consulta)}.json"
    datos = asdict(resultado)
    datos["desde_cache"] = False
    archivo.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")


def _respuesta_demo(consulta: str) -> ResultadoVerificacion:
    """Respuesta simulada para mostrar el flujo sin gastar API real."""
    return ResultadoVerificacion(
        norma=consulta,
        vigente="parcial",
        resumen=(
            "[DEMO] Esta es una respuesta simulada. En modo real, aquí "
            "aparecería el resultado verificado con fuente exacta."
        ),
        fuente_url="https://ejemplo.gov.co/norma-simulada",
        advertencia="Este resultado es de demostración, no una verificación real.",
        consultado_en=datetime.now(timezone.utc).isoformat(),
        costo=InfoCosto(
            proveedor="demo",
            tokens_entrada=0,
            tokens_salida=0,
            costo_tokens_usd=0.0,
            uso_grounding=False,
            costo_grounding_usd=0.0,
            costo_total_usd=0.0,
            nota="Modo demo: no se hizo ninguna llamada real, costo real es $0.",
        ),
        fuente_oficial=_es_fuente_oficial("https://ejemplo.gov.co/norma-simulada"),
    )


def _calcular_costo_vertex(uso) -> InfoCosto:
    """
    Calcula el costo real de una llamada a Vertex AI (Gemini 2.5 Flash).
    `uso` es el usage_metadata devuelto por la API (tokens reales, no estimados).
    """
    precios = PRECIOS["vertex"]
    tokens_in = getattr(uso, "prompt_token_count", 0) or 0
    tokens_out = getattr(uso, "candidates_token_count", 0) or 0

    costo_tokens = (
        tokens_in / 1_000_000 * precios["input_por_millon"]
        + tokens_out / 1_000_000 * precios["output_por_millon"]
    )

    # El grounding solo se cobra si Google realmente devolvió fuentes web, y
    # solo después de agotar la cuota gratis diaria (1,500/día). No podemos
    # saber desde una sola llamada cuántas ya usaste hoy, así que avisamos
    # el costo POR SI acaso ya superaste la cuota gratis.
    costo_grounding_si_excede_cuota = precios["grounding_precio_por_1000"] / 1000

    return InfoCosto(
        proveedor="vertex",
        tokens_entrada=tokens_in,
        tokens_salida=tokens_out,
        costo_tokens_usd=round(costo_tokens, 6),
        uso_grounding=True,  # siempre activamos la herramienta en este script
        costo_grounding_usd=round(costo_grounding_si_excede_cuota, 6),
        costo_total_usd=round(costo_tokens + costo_grounding_si_excede_cuota, 6),
        nota=(
            f"El costo de grounding (${costo_grounding_si_excede_cuota:.4f}) solo "
            f"aplica si ya superaste las {precios['grounding_gratis_dia']} consultas "
            "gratis de HOY en tu proyecto de GCP. Si no las has superado, el costo "
            "real es solo el de tokens."
        ),
    )


def _calcular_costo_claude(uso) -> InfoCosto:
    """
    Calcula el costo real de una llamada a Claude. `uso` es el objeto
    `usage` devuelto por la API (tokens reales de esa llamada específica).
    """
    precios = PRECIOS["claude"]
    tokens_in = getattr(uso, "input_tokens", 0) or 0
    tokens_out = getattr(uso, "output_tokens", 0) or 0

    costo_tokens = (
        tokens_in / 1_000_000 * precios["input_por_millon"]
        + tokens_out / 1_000_000 * precios["output_por_millon"]
    )
    costo_busqueda = precios["web_search_precio_por_1000"] / 1000  # Claude no tiene cuota gratis

    return InfoCosto(
        proveedor="claude",
        tokens_entrada=tokens_in,
        tokens_salida=tokens_out,
        costo_tokens_usd=round(costo_tokens, 6),
        uso_grounding=True,
        costo_grounding_usd=round(costo_busqueda, 6),
        costo_total_usd=round(costo_tokens + costo_busqueda, 6),
        nota="Claude no tiene cuota gratis de búsqueda; este costo siempre aplica.",
    )


def _resolver_url_directa(url_redirect: str, timeout: float = 5.0) -> str:
    """
    Vertex AI devuelve las URLs de grounding como redirects de Google
    (vertexaisearch.cloud.google.com/...), no la URL real del sitio.
    Aquí seguimos el redirect para obtener el destino final.

    LIMITACIÓN CONOCIDA: esto no siempre funciona. Es un problema
    documentado de la API de Google (ver github.com/googleapis/
    python-genai/issues/1322 y /1512) — el servicio de redirect a veces
    no resuelve sin comportarse como un navegador real, y en algunos
    casos no resuelve en absoluto vía petición HTTP directa. Si falla,
    devolvemos el link de redirect original — sigue siendo un enlace
    válido y funcional, solo menos legible.
    """
    try:
        import requests
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            )
        }
        respuesta = requests.get(
            url_redirect, allow_redirects=True, timeout=timeout,
            stream=True, headers=headers,
        )
        respuesta.close()
        if respuesta.url and respuesta.url != url_redirect:
            return respuesta.url
    except Exception:
        pass
    return url_redirect


def _parsear_json_respuesta(texto: str) -> dict:
    """Parsea el JSON de la respuesta del modelo. No inventa estructura si falla."""
    texto = texto.strip()
    # Algunos modelos envuelven el JSON en ```json ... ``` a pesar de la instrucción
    if texto.startswith("```"):
        texto = texto.strip("`")
        if texto.startswith("json"):
            texto = texto[4:]
    try:
        return json.loads(texto.strip())
    except json.JSONDecodeError:
        raise RuntimeError(
            "El modelo no devolvió un JSON válido. Respuesta cruda:\n" + texto
        )


def _consultar_vertex(consulta: str) -> tuple[dict, str | None, InfoCosto]:
    """
    Consulta Gemini vía Vertex AI con Google Search grounding activado.
    La URL de la fuente se toma de los resultados reales de búsqueda
    (grounding_metadata), NUNCA de lo que el modelo escriba de memoria.
    """
    try:
        from google import genai
        from google.genai import types
    except ImportError as e:
        raise RuntimeError(
            "Falta instalar el SDK de Google GenAI: pip install -r requirements.txt"
        ) from e

    project = os.getenv("GOOGLE_CLOUD_PROJECT")
    location = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    if not project:
        raise RuntimeError(
            "Falta GOOGLE_CLOUD_PROJECT en el entorno (ver .env.example). "
            "Requiere además `gcloud auth application-default login` ya hecho."
        )

    cliente = genai.Client(vertexai=True, project=project, location=location)

    try:
        respuesta = cliente.models.generate_content(
            model=MODELO_GEMINI,
            contents=consulta,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                tools=[types.Tool(google_search=types.GoogleSearch())],
                # El google_search es una herramienta nativa, no una función
                # nuestra — desactivamos AFC (automatic function calling)
                # para que el SDK no muestre su advertencia sobre esto.
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )
    except Exception as e:  # el SDK de google-genai no tiene una excepción base única y estable
        raise RuntimeError(f"Error al consultar Vertex AI (Gemini): {e}") from e

    datos = _parsear_json_respuesta(respuesta.text)

    fuente_url = None
    try:
        candidato = respuesta.candidates[0]
        chunks = candidato.grounding_metadata.grounding_chunks
        if chunks:
            fuente_url = _resolver_url_directa(chunks[0].web.uri)
    except (AttributeError, IndexError, TypeError):
        pass  # no hubo grounding real; fuente_url queda None, no se inventa

    costo = _calcular_costo_vertex(getattr(respuesta, "usage_metadata", None))

    return datos, fuente_url, costo


def _consultar_claude(consulta: str) -> tuple[dict, str | None, InfoCosto]:
    """
    Consulta Claude con la herramienta web_search. La URL de la fuente se
    toma del resultado real de la herramienta, no del texto del modelo.
    """
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError(
            "Falta ANTHROPIC_API_KEY. Expórtala como variable de entorno o "
            "colócala en un archivo .env (ver .env.example)."
        )

    try:
        import anthropic
    except ImportError as e:
        raise RuntimeError(
            "Falta instalar el SDK de Anthropic: pip install -r requirements.txt"
        ) from e

    cliente = anthropic.Anthropic(api_key=api_key)

    try:
        respuesta = cliente.messages.create(
            model=MODELO_CLAUDE,
            max_tokens=1024,
            system=SYSTEM_PROMPT,
            tools=[{"type": "web_search_20250305", "name": "web_search"}],
            messages=[{"role": "user", "content": consulta}],
        )
    except anthropic.APIError as e:
        raise RuntimeError(f"Error al consultar la API de Claude: {e}") from e

    texto = "".join(
        bloque.text for bloque in respuesta.content if getattr(bloque, "type", None) == "text"
    )
    datos = _parsear_json_respuesta(texto)

    fuente_url = None
    for bloque in respuesta.content:
        if getattr(bloque, "type", None) == "web_search_tool_result":
            resultados = getattr(bloque, "content", None) or []
            for r in resultados:
                url = getattr(r, "url", None)
                if url:
                    fuente_url = url
                    break
        if fuente_url:
            break

    costo = _calcular_costo_claude(getattr(respuesta, "usage", None))

    return datos, fuente_url, costo


DOMINIOS_OFICIALES_BUSQUEDA = (
    "minsalud.gov.co",
    "supersalud.gov.co",
    "funcionpublica.gov.co",
    "suin-juriscol.gov.co",
    "secretariasenado.gov.co",
)


def _construir_consulta_oficial(consulta: str) -> str:
    """Reformula la consulta para forzar la búsqueda dentro de dominios
    oficiales del Estado colombiano usando el operador site: de Google."""
    filtro_sitios = " OR ".join(f"site:{d}" for d in DOMINIOS_OFICIALES_BUSQUEDA)
    return f"{consulta} ({filtro_sitios})"


def _sumar_costos(c1: InfoCosto, c2: InfoCosto) -> InfoCosto:
    """Combina el costo de dos llamadas (la original + el reintento dirigido
    a fuentes oficiales) en un solo InfoCosto, para que el usuario vea el
    gasto real total, no solo el de la última llamada."""
    return InfoCosto(
        proveedor=c1.proveedor,
        tokens_entrada=c1.tokens_entrada + c2.tokens_entrada,
        tokens_salida=c1.tokens_salida + c2.tokens_salida,
        costo_tokens_usd=round(c1.costo_tokens_usd + c2.costo_tokens_usd, 6),
        uso_grounding=c1.uso_grounding or c2.uso_grounding,
        costo_grounding_usd=round(c1.costo_grounding_usd + c2.costo_grounding_usd, 6),
        costo_total_usd=round(c1.costo_total_usd + c2.costo_total_usd, 6),
        nota=(
            (c1.nota or "") + " [Incluye una segunda búsqueda dirigida a "
            "fuentes oficiales .gov.co, porque la primera no encontró una.]"
        ),
    )


PROVEEDORES = {
    "vertex": _consultar_vertex,
    "claude": _consultar_claude,
}


def verificar_norma(
    consulta: str,
    demo: bool = False,
    usar_cache: bool = True,
    proveedor: str = PROVEEDOR_POR_DEFECTO,
) -> ResultadoVerificacion:
    """
    Verifica la vigencia de una norma usando búsqueda web real. Devuelve
    un resultado estructurado, nunca texto libre.

    Si la primera búsqueda no encuentra una fuente oficial (.gov.co),
    intenta UNA vez más con la búsqueda dirigida explícitamente a
    dominios oficiales, antes de rendirse y advertir al usuario.

    Args:
        consulta: pregunta o nombre de la norma a verificar.
        demo: si True, no llama a ninguna API real (para pruebas sin costo).
        usar_cache: si True, reutiliza resultados de las últimas 24h.
        proveedor: "vertex" (Gemini, gratis con créditos GCP) o "claude"
            (de pago, mejor calidad de redacción).

    Raises:
        RuntimeError: si falta configuración o la llamada a la API falla.
        ValueError: si el proveedor no existe.
    """
    if demo:
        return _respuesta_demo(consulta)

    if proveedor not in PROVEEDORES:
        raise ValueError(f"Proveedor no soportado: {proveedor}. Usa uno de {list(PROVEEDORES)}")

    if usar_cache:
        cacheado = _leer_cache(consulta)
        if cacheado:
            return cacheado

    consultar = PROVEEDORES[proveedor]
    datos, fuente_url, costo = consultar(consulta)
    fuente_oficial = _es_fuente_oficial(fuente_url)

    if not fuente_oficial:
        try:
            datos_reintento, url_reintento, costo_reintento = consultar(
                _construir_consulta_oficial(consulta)
            )
        except RuntimeError:
            datos_reintento, url_reintento, costo_reintento = None, None, None

        if costo_reintento is not None:
            costo = _sumar_costos(costo, costo_reintento)

        if url_reintento and _es_fuente_oficial(url_reintento):
            datos, fuente_url, fuente_oficial = datos_reintento, url_reintento, True
        elif datos.get("advertencia"):
            datos["advertencia"] += (
                " (Se intentó una búsqueda dirigida a fuentes oficiales .gov.co "
                "y tampoco se encontró una.)"
            )
        else:
            datos["advertencia"] = (
                "No se encontró una fuente oficial (.gov.co) ni en la búsqueda "
                "inicial ni en un segundo intento dirigido. Verifica manualmente."
            )

    resultado = ResultadoVerificacion(
        norma=datos.get("norma", consulta),
        vigente=datos.get("vigente", "no_verificable"),
        resumen=datos.get("resumen", ""),
        fuente_url=fuente_url,
        advertencia=datos.get("advertencia"),
        consultado_en=datetime.now(timezone.utc).isoformat(),
        costo=costo,
        fuente_oficial=fuente_oficial,
    )

    if usar_cache:
        _guardar_cache(consulta, resultado)

    return resultado


def imprimir_resultado(r: ResultadoVerificacion) -> None:
    etiquetas = {
        "si": "✅ VIGENTE",
        "no": "❌ NO VIGENTE",
        "parcial": "⚠️  VIGENTE PARCIALMENTE",
        "no_verificable": "❓ NO VERIFICABLE",
    }
    print(f"\nNorma consultada: {r.norma}")
    print(f"Estado: {etiquetas.get(r.vigente, r.vigente)}")
    if r.desde_cache:
        print("(resultado desde caché, últimas 24h)")
    print(f"\nResumen: {r.resumen}")
    if r.fuente_url:
        marca_oficial = "🏛️  (fuente oficial .gov.co)" if r.fuente_oficial else "⚠️  (fuente NO oficial, verificar manualmente)"
        print(f"Fuente: {r.fuente_url}  {marca_oficial}")
    else:
        print("Fuente: No encontrada")
    if r.advertencia:
        print(f"⚠️  Nota: {r.advertencia}")
    if r.fuente_url and not r.fuente_oficial:
        print(
            "⚠️  IMPORTANTE: esta respuesta se basó en una fuente no oficial "
            "(no es .gov.co). No la uses para sustentar una decisión o glosa "
            "sin verificarla directamente en la fuente del Estado."
        )

    if r.costo and not r.desde_cache:
        c = r.costo
        print(f"\n💰 Costo de esta consulta ({c.proveedor}):")
        print(f"   Tokens: {c.tokens_entrada:,} entrada + {c.tokens_salida:,} salida")
        print(f"   Tokens:  ${c.costo_tokens_usd:.6f}")
        print(f"   Búsqueda: ${c.costo_grounding_usd:.6f} (si aplica, ver nota)")
        print(f"   TOTAL:    ${c.costo_total_usd:.6f} USD")
        if c.nota:
            print(f"   ℹ️  {c.nota}")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verifica la vigencia de una norma en salud (SGSSS Colombia)."
    )
    parser.add_argument("consulta", help="Norma o pregunta a verificar")
    parser.add_argument(
        "--demo", action="store_true",
        help="Ejecuta con respuesta simulada, sin llamar a la API real"
    )
    parser.add_argument(
        "--no-cache", action="store_true",
        help="Ignora el caché y fuerza una nueva consulta"
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Imprime el resultado como JSON crudo en vez de texto formateado"
    )
    parser.add_argument(
        "--provider", choices=list(PROVEEDORES), default=PROVEEDOR_POR_DEFECTO,
        help=f"Proveedor de LLM a usar (default: {PROVEEDOR_POR_DEFECTO})"
    )
    args = parser.parse_args()

    try:
        resultado = verificar_norma(
            args.consulta,
            demo=args.demo,
            usar_cache=not args.no_cache,
            proveedor=args.provider,
        )
    except (RuntimeError, ValueError) as e:
        print(f"❌ {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(asdict(resultado), ensure_ascii=False, indent=2))
    else:
        imprimir_resultado(resultado)

    return 0


if __name__ == "__main__":
    sys.exit(main())
