import base64
from pathlib import Path

import pytest
from dori_portal.agent.config import load_estudio_settings
from dori_portal.agent.tools import images, schema

WEBP = b"RIFF\x00\x00\x00\x00WEBPVP8 "


class Resp:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


def test_generate_writes_webp_and_returns_the_file(estudio_env):
    s = load_estudio_settings(estudio_env)
    calls = []

    def post(url, *, headers, json, timeout):
        calls.append((url, headers, json, timeout))
        return Resp(200, {"data": [{"b64_json": base64.b64encode(WEBP).decode()}]})

    out = images.generate("un cóndor", settings=s, post=post, turn_id=7, sequence=1)
    assert out == {"archivo": "7-1.webp", "descripcion": "un cóndor"}
    assert (Path(s.images_dir) / "7-1.webp").read_bytes() == WEBP
    url, headers, body, timeout = calls[0]
    assert url == images.IMAGES_URL and headers["Authorization"].startswith("Bearer ")
    assert body == {
        "model": "gpt-image-1.5",
        "prompt": "un cóndor",
        "size": "1024x1024",
        "quality": "medium",
        "output_format": "webp",
        "n": 1,
    }
    assert timeout == 40


def test_moderation_and_other_errors(estudio_env):
    s = load_estudio_settings(estudio_env)
    blocked = Resp(400, {"error": {"code": "moderation_blocked", "message": "sk-test-no-es-real"}})
    with pytest.raises(schema.ToolError, match="no puedo generar") as error:
        images.generate("x", settings=s, post=lambda *a, **k: blocked, turn_id=1, sequence=1)
    assert "sk-test" not in str(error.value)
    # Finding 4: rechazada por moderación (400, nunca 2xx) — no se cobró.
    assert error.value.billed is False
    with pytest.raises(schema.ToolError, match="no respondió") as down:
        images.generate("x", settings=s, post=lambda *a, **k: Resp(500, {}), turn_id=1, sequence=1)
    assert down.value.billed is False
    with pytest.raises(schema.ToolError, match="no devolvió") as empty:
        images.generate(
            "x", settings=s, post=lambda *a, **k: Resp(200, {"data": [{}]}), turn_id=1, sequence=1
        )
    # 200 sin b64_json: el transporte respondió, se cobró igual.
    assert empty.value.billed is True


def test_malformed_base64_is_a_tool_error_not_a_crash(estudio_env):
    s = load_estudio_settings(estudio_env)
    bad = Resp(200, {"data": [{"b64_json": "no-es-base64!!"}]})
    with pytest.raises(schema.ToolError, match="no devolvió") as broken:
        images.generate("x", settings=s, post=lambda *a, **k: bad, turn_id=1, sequence=1)
    # 200 con un base64 roto: también se cobró (finding 4).
    assert broken.value.billed is True
    # No queda ningún archivo huérfano de un decode que reventó a mitad de camino.
    assert list(Path(s.images_dir).iterdir()) == []
