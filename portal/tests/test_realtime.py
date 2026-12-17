import pytest
from dori_portal.agent import realtime
from dori_portal.agent.config import load_estudio_settings
from dori_portal.agent.tools import schema


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


def test_session_config_pins_everything_server_side(estudio_env):
    s = load_estudio_settings(estudio_env)
    body = realtime.session_config(s, "INSTRUCCIONES")
    session = body["session"]
    assert session["type"] == "realtime" and session["model"] == "gpt-realtime-2.1"
    assert session["instructions"] == "INSTRUCCIONES"
    assert session["output_modalities"] == ["audio"]
    assert session["max_output_tokens"] == 300
    assert session["audio"]["output"]["voice"] == "marin"
    # Conversación por botón (spec 2026-09-20 §5): la sesión de voz vuelve a configurar
    # transcripción — dentro de una conversación SÍ recibe audio (el navegador le mete
    # el micrófono en caliente) y de ahí sale la pregunta de cada turno. Fuera de la
    # conversación su transceiver va sin pista: no entra audio y no se cobra.
    assert session["audio"]["input"]["transcription"] == {
        "model": "gpt-4o-mini-transcribe",
        "language": "es",
    }
    # Regla 1 de aire (ADR 2026-09-20): en reposo el VAD no crea respuestas — DORI no
    # habla fuera de una conversación. Hablar lo pasa a True con un session.update del
    # navegador; interrupt_response nunca cambia.
    vad = session["audio"]["input"]["turn_detection"]
    assert vad["type"] == "server_vad"
    assert vad["create_response"] is False and vad["interrupt_response"] is False
    assert body["expires_after"] == {"anchor": "created_at", "seconds": 120}
    assert session["tools"] == schema.TOOLS and session["tool_choice"] == "auto"
    # Escucha continua (spec §2): una sesión de horas no entra en la ventana del
    # modelo; "auto" deja que el servidor recorte el contexto más viejo solo.
    assert session["truncation"] == "auto"


def test_create_client_secret_posts_with_the_api_key_and_returns_value_and_expiry(estudio_env):
    s = load_estudio_settings(estudio_env)
    calls = []

    def post(url, *, headers, json, timeout):
        calls.append((url, headers, json, timeout))
        return FakeResponse(200, {"value": "ek_abc", "expires_at": 1_789_000_120, "session": {}})

    secret = realtime.create_client_secret(s, "INSTRUCCIONES", post=post)
    assert secret == realtime.ClientSecret(value="ek_abc", expires_at=1_789_000_120)
    url, headers, json, timeout = calls[0]
    assert url == realtime.CLIENT_SECRETS_URL
    assert headers["Authorization"] == "Bearer sk-test-no-es-real"
    assert headers["Content-Type"] == "application/json"
    assert json == realtime.session_config(s, "INSTRUCCIONES")
    assert timeout > 0


def test_transcription_session_only_transcribes_and_carries_no_voice_model(estudio_env):
    # Escucha barata (spec §3): la sesión que oye es de tipo "transcription" — sin
    # modelo de voz, sin instrucciones, sin herramientas. Eso es lo que la hace costar
    # centavos por hora en vez de dólares.
    s = load_estudio_settings(estudio_env)
    body = realtime.transcription_session_config(s)
    session = body["session"]
    assert session["type"] == "transcription"
    assert "model" not in session and "instructions" not in session
    assert "tools" not in session and "output_modalities" not in session
    assert "output" not in session["audio"]
    transcription = session["audio"]["input"]["transcription"]
    assert transcription["model"] == "gpt-4o-mini-transcribe"
    assert transcription["language"] == "es"
    assert "prompt" not in transcription, "el prompt de vocabulario alucinaba con silencio"
    assert session["audio"]["input"]["turn_detection"] == {"type": "server_vad"}
    assert body["expires_after"] == {"anchor": "created_at", "seconds": 120}


def test_create_transcription_secret_uses_the_same_endpoint_and_key(estudio_env):
    s = load_estudio_settings(estudio_env)
    calls = []

    def post(url, *, headers, json, timeout):
        calls.append((url, headers, json, timeout))
        return FakeResponse(200, {"value": "ek_oido", "expires_at": 1_789_000_120, "session": {}})

    secret = realtime.create_transcription_secret(s, post=post)
    assert secret == realtime.ClientSecret(value="ek_oido", expires_at=1_789_000_120)
    url, headers, json, timeout = calls[0]
    assert url == realtime.CLIENT_SECRETS_URL
    assert headers["Authorization"] == "Bearer sk-test-no-es-real"
    assert json == realtime.transcription_session_config(s)
    assert timeout > 0


def test_transcription_secret_errors_look_like_the_voice_ones(estudio_env):
    s = load_estudio_settings(estudio_env)

    def post(url, *, headers, json, timeout):
        return FakeResponse(
            401, {"error": {"message": "Incorrect API key provided: sk-test-no-es-real"}}
        )

    with pytest.raises(realtime.RealtimeError, match="401") as error:
        realtime.create_transcription_secret(s, post=post)
    assert "sk-test" not in str(error.value)


def test_openai_errors_surface_the_status_but_never_the_body(estudio_env):
    s = load_estudio_settings(estudio_env)

    def post(url, *, headers, json, timeout):
        return FakeResponse(
            401, {"error": {"message": "Incorrect API key provided: sk-test-no-es-real"}}
        )

    with pytest.raises(realtime.RealtimeError, match="401") as error:
        realtime.create_client_secret(s, "x", post=post)
    assert "sk-test" not in str(error.value)


def test_malformed_success_is_an_error_too(estudio_env):
    s = load_estudio_settings(estudio_env)

    def post(url, *, headers, json, timeout):
        return FakeResponse(200, {"session": {}})

    with pytest.raises(realtime.RealtimeError, match="sin value"):
        realtime.create_client_secret(s, "x", post=post)
