"""
Tests del verificador normativo. Usan mocks: no requieren credenciales
reales de Vertex AI ni de Anthropic, ni hacen llamadas a ninguna API.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent))

import verificador  # noqa: E402


def test_modo_demo_no_requiere_credenciales(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    resultado = verificador.verificar_norma("Resolución de prueba", demo=True)
    assert resultado.vigente == "parcial"
    assert "DEMO" in resultado.resumen


def test_proveedor_invalido_lanza_value_error(tmp_path, monkeypatch):
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)
    try:
        verificador.verificar_norma("Norma X", proveedor="inventado", usar_cache=False)
        assert False, "Debió lanzar ValueError"
    except ValueError as e:
        assert "inventado" in str(e)


def test_vertex_toma_url_del_grounding_no_del_modelo(tmp_path, monkeypatch):
    """La URL debe salir de grounding_metadata, nunca del JSON que redacta el modelo."""
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)

    payload_modelo = {
        "norma": "Resolución 3100 de 2019",
        "vigente": "si",
        "resumen": "Sigue vigente, con modificaciones menores.",
        "advertencia": None,
    }
    costo_falso = verificador.InfoCosto(
        proveedor="vertex", tokens_entrada=100, tokens_salida=50,
        costo_tokens_usd=0.0001, uso_grounding=True,
        costo_grounding_usd=0.035, costo_total_usd=0.0351,
    )

    def _vertex_falso(consulta):
        return payload_modelo, "https://www.minsalud.gov.co/fuente-real", costo_falso

    with patch.dict(verificador.PROVEEDORES, {"vertex": _vertex_falso}):
        resultado = verificador.verificar_norma(
            "¿Sigue vigente la Resolución 3100 de 2019?", usar_cache=False, proveedor="vertex"
        )

    assert resultado.vigente == "si"
    assert resultado.fuente_url == "https://www.minsalud.gov.co/fuente-real"
    assert resultado.norma == "Resolución 3100 de 2019"
    assert resultado.costo.tokens_entrada == 100
    assert resultado.fuente_oficial is True


def test_fuente_no_oficial_se_marca_correctamente(tmp_path, monkeypatch):
    """Una fuente que no es .gov.co debe marcarse como NO oficial, sin importar
    lo que el modelo haya dicho en su resumen."""
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)

    payload_modelo = {
        "norma": "Resolución 3100 de 2019",
        "vigente": "si",
        "resumen": "Texto que suena confiable pero la fuente es un blog privado.",
        "advertencia": None,
    }
    costo_falso = verificador.InfoCosto(
        proveedor="vertex", tokens_entrada=100, tokens_salida=50,
        costo_tokens_usd=0.0001, uso_grounding=True,
        costo_grounding_usd=0.035, costo_total_usd=0.0351,
    )

    def _vertex_falso(consulta):
        return payload_modelo, "https://medifolios.net/articulos/algo.php", costo_falso

    with patch.dict(verificador.PROVEEDORES, {"vertex": _vertex_falso}):
        resultado = verificador.verificar_norma(
            "¿Sigue vigente la Resolución 3100 de 2019?", usar_cache=False, proveedor="vertex"
        )

    assert resultado.fuente_oficial is False


def test_es_fuente_oficial_reconoce_gov_co():
    assert verificador._es_fuente_oficial("https://www.minsalud.gov.co/algo") is True
    assert verificador._es_fuente_oficial("https://supersalud.gov.co/norma") is True
    assert verificador._es_fuente_oficial("https://medifolios.net/algo.php") is False
    assert verificador._es_fuente_oficial("https://gov.co.medifolios.net/falso") is False
    assert verificador._es_fuente_oficial(None) is False


def test_reintento_encuentra_fuente_oficial_en_segundo_intento(tmp_path, monkeypatch):
    """Si la primera búsqueda no es oficial, debe reintentar UNA vez con
    site: dirigido, y usar ese resultado si sí es oficial."""
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)

    payload_no_oficial = {"norma": "Norma X", "vigente": "si", "resumen": "de un blog", "advertencia": None}
    payload_oficial = {"norma": "Norma X", "vigente": "parcial", "resumen": "de minsalud", "advertencia": None}
    costo = verificador.InfoCosto(
        proveedor="vertex", tokens_entrada=100, tokens_salida=50,
        costo_tokens_usd=0.0001, uso_grounding=True,
        costo_grounding_usd=0.035, costo_total_usd=0.0351,
    )

    llamadas = []

    def _vertex_falso(consulta):
        llamadas.append(consulta)
        if len(llamadas) == 1:
            return payload_no_oficial, "https://blog-privado.com/norma", costo
        return payload_oficial, "https://www.minsalud.gov.co/norma", costo

    with patch.dict(verificador.PROVEEDORES, {"vertex": _vertex_falso}):
        resultado = verificador.verificar_norma("Norma X", usar_cache=False, proveedor="vertex")

    assert len(llamadas) == 2  # se reintentó exactamente una vez
    assert "site:minsalud.gov.co" in llamadas[1]  # el reintento pide dominios oficiales
    assert resultado.fuente_oficial is True
    assert resultado.fuente_url == "https://www.minsalud.gov.co/norma"
    assert resultado.resumen == "de minsalud"  # usó los datos del reintento exitoso
    assert resultado.costo.tokens_entrada == 200  # sumó el costo de ambas llamadas


def test_reintento_falla_mantiene_resultado_original_con_advertencia(tmp_path, monkeypatch):
    """Si ni la búsqueda inicial ni el reintento encuentran fuente oficial,
    se mantiene el resultado original pero con advertencia explícita."""
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)

    payload = {"norma": "Norma Y", "vigente": "si", "resumen": "de un blog", "advertencia": None}
    costo = verificador.InfoCosto(
        proveedor="vertex", tokens_entrada=100, tokens_salida=50,
        costo_tokens_usd=0.0001, uso_grounding=True,
        costo_grounding_usd=0.035, costo_total_usd=0.0351,
    )

    def _vertex_falso(consulta):
        return dict(payload), "https://blog-privado.com/norma", costo

    with patch.dict(verificador.PROVEEDORES, {"vertex": _vertex_falso}):
        resultado = verificador.verificar_norma("Norma Y", usar_cache=False, proveedor="vertex")

    assert resultado.fuente_oficial is False
    assert resultado.fuente_url == "https://blog-privado.com/norma"
    assert "segundo intento" in resultado.advertencia
    assert resultado.costo.tokens_entrada == 200  # se pagó por ambos intentos


def test_no_reintenta_si_primera_fuente_ya_es_oficial(tmp_path, monkeypatch):
    """No debe gastar una segunda llamada si la primera ya trajo fuente oficial."""
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)

    payload = {"norma": "Norma Z", "vigente": "si", "resumen": "ok", "advertencia": None}
    costo = verificador.InfoCosto(
        proveedor="vertex", tokens_entrada=100, tokens_salida=50,
        costo_tokens_usd=0.0001, uso_grounding=True,
        costo_grounding_usd=0.035, costo_total_usd=0.0351,
    )

    llamadas = []

    def _vertex_falso(consulta):
        llamadas.append(consulta)
        return payload, "https://minsalud.gov.co/norma", costo

    with patch.dict(verificador.PROVEEDORES, {"vertex": _vertex_falso}):
        verificador.verificar_norma("Norma Z", usar_cache=False, proveedor="vertex")

    assert len(llamadas) == 1  # ni un intento de más


def test_sin_grounding_fuente_url_es_none_no_inventada(tmp_path, monkeypatch):
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)

    payload_modelo = {
        "norma": "Norma inexistente",
        "vigente": "no_verificable",
        "resumen": "No se encontró una fuente oficial verificable.",
        "advertencia": None,
    }
    costo_falso = verificador.InfoCosto(
        proveedor="vertex", tokens_entrada=80, tokens_salida=40,
        costo_tokens_usd=0.0001, uso_grounding=True,
        costo_grounding_usd=0.035, costo_total_usd=0.0351,
    )

    def _vertex_falso(consulta):
        return payload_modelo, None, costo_falso  # sin grounding real

    with patch.dict(verificador.PROVEEDORES, {"vertex": _vertex_falso}):
        resultado = verificador.verificar_norma(
            "Norma que no existe", usar_cache=False, proveedor="vertex"
        )

    assert resultado.fuente_url is None
    assert resultado.vigente == "no_verificable"


def test_calculo_costo_vertex_usa_tokens_reales():
    uso_falso = type("Uso", (), {"prompt_token_count": 1000, "candidates_token_count": 200})()
    costo = verificador._calcular_costo_vertex(uso_falso)
    # 1000/1e6 * 0.30 + 200/1e6 * 2.50 = 0.0003 + 0.0005 = 0.0008
    assert abs(costo.costo_tokens_usd - 0.0008) < 1e-6
    assert costo.tokens_entrada == 1000
    assert costo.tokens_salida == 200


def test_calculo_costo_claude_usa_tokens_reales():
    uso_falso = type("Uso", (), {"input_tokens": 500, "output_tokens": 300})()
    costo = verificador._calcular_costo_claude(uso_falso)
    # 500/1e6 * 3.00 + 300/1e6 * 15.00 = 0.0015 + 0.0045 = 0.006
    assert abs(costo.costo_tokens_usd - 0.006) < 1e-6


def test_resolver_url_sigue_el_redirect(monkeypatch):
    class RespuestaFalsa:
        url = "https://www.minsalud.gov.co/destino-real"
        def close(self):
            pass

    def get_falso(url, allow_redirects=True, timeout=5.0, stream=True, headers=None):
        return RespuestaFalsa()

    monkeypatch.setattr("requests.get", get_falso)
    resultado = verificador._resolver_url_directa("https://vertexaisearch.cloud.google.com/redirect/abc")
    assert resultado == "https://www.minsalud.gov.co/destino-real"


def test_resolver_url_si_falla_devuelve_el_original(monkeypatch):
    def get_falso(*args, **kwargs):
        raise ConnectionError("sin red")

    monkeypatch.setattr("requests.get", get_falso)
    original = "https://vertexaisearch.cloud.google.com/redirect/abc"
    assert verificador._resolver_url_directa(original) == original


def test_parsear_json_con_fences_markdown():
    texto = '```json\n{"norma": "X", "vigente": "si", "resumen": "ok", "advertencia": null}\n```'
    datos = verificador._parsear_json_respuesta(texto)
    assert datos["norma"] == "X"


def test_json_invalido_lanza_error_en_vez_de_inventar():
    try:
        verificador._parsear_json_respuesta("esto no es JSON")
        assert False, "Debió lanzar RuntimeError"
    except RuntimeError as e:
        assert "JSON" in str(e)


def test_cache_expira_despues_de_ttl(tmp_path, monkeypatch):
    monkeypatch.setattr(verificador, "CACHE_DIR", tmp_path)
    consulta = "Norma con cache vieja"

    resultado_viejo = verificador.ResultadoVerificacion(
        norma=consulta,
        vigente="si",
        resumen="resultado viejo",
        fuente_url="https://ejemplo.co",
        advertencia=None,
        consultado_en=(datetime.now(timezone.utc) - timedelta(hours=48)).isoformat(),
    )
    verificador._guardar_cache(consulta, resultado_viejo)

    archivo = tmp_path / f"{verificador._clave_cache(consulta)}.json"
    datos = json.loads(archivo.read_text())
    datos["consultado_en"] = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    archivo.write_text(json.dumps(datos))

    assert verificador._leer_cache(consulta) is None  # debe considerarse expirado
