"""Pruebas del cliente de Gemini con los tipos reales del SDK (sin red ni clave)."""
from types import SimpleNamespace

import pytest
from google.genai import types

import core.llm as llm_mod
from core.llm import GeminiLLM, LLMError, list_models


def respuesta(texto="hola", prompt=120, salida=30, pensamiento=500):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=texto)]))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt, candidates_token_count=salida, thoughts_token_count=pensamiento,
            total_token_count=prompt + salida + pensamiento))


class FakeModels:
    def __init__(self, *respuestas):
        self.respuestas, self.modelos = list(respuestas), []

    def generate_content(self, model, contents, config):
        self.modelos.append(model)
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def cliente(*respuestas):
    llm = GeminiLLM("clave", "modelo-base", min_interval=0)
    llm._client = SimpleNamespace(models=FakeModels(*respuestas))
    llm._vigentes = []          # sin red: no se consultan los modelos de la clave
    return llm


@pytest.fixture(autouse=True)
def sin_esperas(monkeypatch):
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)


def test_cuenta_tokens_incluyendo_el_pensamiento():
    llm = cliente(respuesta())
    assert llm("pregunta") == "hola"
    u = llm.last_usage
    assert (u.calls, u.prompt_tokens, u.output_tokens) == (1, 120, 530)   # 30 de respuesta + 500 de pensamiento


def test_sin_metadatos_cuenta_la_llamada_con_cero_tokens():
    r = types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text="x")]))])
    llm = cliente(r)
    llm("p")
    assert (llm.last_usage.calls, llm.last_usage.total_tokens) == (1, 0)


def test_usa_el_modelo_pedido_o_el_base():
    llm = cliente(respuesta(), respuesta())
    llm("a")
    llm("b", model="otro-modelo")
    assert llm._client.models.modelos == ["modelo-base", "otro-modelo"]


def test_reintenta_ante_429_transitorio_y_cuenta_una_sola_llamada():
    llm = cliente(Exception("429 RESOURCE_EXHAUSTED: rate limit"), respuesta())
    assert llm("p") == "hola"
    assert llm._client.models.modelos == ["modelo-base"] * 2
    assert llm.last_usage.calls == 1


def test_modelo_sin_cuota_gratuita_falla_sin_reintentar_y_explica():
    llm = cliente(Exception("429 RESOURCE_EXHAUSTED: Quota exceeded ... limit: 0, model: x"), respuesta())
    with pytest.raises(LLMError, match="no tiene cuota gratuita"):
        llm("p")
    assert len(llm._client.models.modelos) == 1


def test_errores_de_clave_y_de_modelo_se_explican():
    with pytest.raises(LLMError, match="rechazó la clave"):
        cliente(Exception("403 PERMISSION_DENIED: API key not valid"))("p")
    with pytest.raises(LLMError, match="no encontró el modelo"):
        cliente(Exception("404 NOT_FOUND: models/xyz is not found"))("p")


def test_un_error_no_arrastra_el_uso_de_la_llamada_anterior():
    llm = cliente(respuesta(), Exception("403 PERMISSION_DENIED"))
    llm("a")
    with pytest.raises(LLMError):
        llm("b")
    assert llm.last_usage is None


def test_si_el_modelo_esta_saturado_pasa_al_respaldo():
    saturado = Exception("503 UNAVAILABLE: This model is currently experiencing high demand.")
    llm = cliente(saturado, saturado, respuesta("del respaldo"))
    llm.respaldos = ["modelo-respaldo"]
    assert llm("p") == "del respaldo"
    assert llm._client.models.modelos == ["modelo-base", "modelo-base", "modelo-respaldo"]
    assert llm.last_model == "modelo-respaldo" and llm.last_usage.calls == 1


def test_si_todos_estan_saturados_lo_dice_claro():
    saturado = Exception("503 UNAVAILABLE: high demand")
    llm = GeminiLLM("clave", "modelo-base", min_interval=0, max_retries=2, respaldos=["otro"])
    llm._client = SimpleNamespace(models=FakeModels(*[saturado] * 6))
    with pytest.raises(LLMError, match="saturado"):
        llm("p")
    assert llm._client.models.modelos == ["modelo-base", "modelo-base", "otro", "otro"]


def test_el_cliente_tiene_tiempo_limite_y_sin_reintentos_internos(monkeypatch):
    from google import genai
    visto = {}
    monkeypatch.setattr(genai, "Client", lambda **kw: visto.update(kw) or SimpleNamespace(models=FakeModels(respuesta())))
    llm = GeminiLLM("clave", "m", min_interval=0, timeout_s=45)
    assert llm("p") == "hola"
    assert visto["http_options"].timeout == 45000 and visto["http_options"].retry_options.attempts == 1


def test_si_no_responde_a_tiempo_pasa_al_respaldo():
    lento = Exception("httpx.ReadTimeout: The read operation timed out")
    llm = cliente(lento, lento, respuesta("rápido"))
    llm.respaldos = ["modelo-rapido"]
    assert llm("p") == "rápido" and llm.last_model == "modelo-rapido"


def test_listar_modelos_deja_solo_los_de_texto(monkeypatch):
    def m(nombre, acciones):
        return SimpleNamespace(name=f"models/{nombre}", supported_actions=acciones)

    modelos = [m("gemini-3.5-flash", ["generateContent", "countTokens"]),
               m("gemini-3.1-flash-lite", ["generateContent"]),
               m("gemini-3.5-flash-image", ["generateContent"]),
               m("gemini-3.8-flash-tts", ["generateContent"]),
               m("gemini-3.1-flash-live-preview", ["bidiGenerateContent"]),
               m("text-embedding-9", ["embedContent"])]
    from google import genai
    monkeypatch.setattr(genai, "Client", lambda api_key: SimpleNamespace(models=SimpleNamespace(list=lambda: modelos)))
    assert list_models("clave") == ["gemini-3.1-flash-lite", "gemini-3.5-flash"]


def test_listar_modelos_con_clave_mala_da_un_mensaje_claro(monkeypatch):
    from google import genai

    def falla(api_key):
        raise Exception("400 API key not valid")

    monkeypatch.setattr(genai, "Client", falla)
    with pytest.raises(LLMError, match="rechazó la clave"):
        list_models("mala")


def test_si_el_modelo_ya_no_existe_pasa_al_respaldo_sin_esperar():
    llm = cliente(Exception("404 NOT_FOUND: models/gemini-flash-lite-latest is not found for API version v1"),
                  respuesta("ok"))
    llm.respaldos = ["respaldo-1"]
    assert llm("p") == "ok" and llm.last_model == "respaldo-1"
    assert llm._client.models.modelos == ["modelo-base", "respaldo-1"]


def test_si_ninguno_existe_usa_los_vigentes_de_la_clave():
    llm = cliente(Exception("404 NOT_FOUND"), Exception("404 NOT_FOUND"), respuesta("ok"))
    llm.respaldos = ["viejo"]
    llm._vigentes = None
    llm._descubrir = lambda: ["gemini-4.1-flash-lite"]
    assert llm("p") == "ok" and llm.last_model == "gemini-4.1-flash-lite"


def test_elegir_modelos_prefiere_flash_lite_nuevos_sin_previews():
    from core.llm import elegir_modelos
    nombres = ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-4.0-flash-lite", "gemini-4.1-flash-lite-preview-09",
               "gemini-4.0-pro", "gemini-4.0-flash"]
    assert elegir_modelos(nombres) == ["gemini-4.0-flash-lite", "gemini-3.5-flash-lite", "gemini-4.0-flash"]


def test_un_modelo_retirado_no_se_vuelve_a_intentar():
    llm = cliente(Exception("404 NOT_FOUND"), respuesta("a"), respuesta("b"))
    llm.respaldos = ["respaldo-1"]
    assert llm("p") == "a" and llm("q") == "b"
    assert llm._client.models.modelos == ["modelo-base", "respaldo-1", "respaldo-1"]
