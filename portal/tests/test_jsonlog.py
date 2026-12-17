import io
import json

import pytest
from dori_portal.jsonlog import formatEpoch, log


def test_format_epoch_is_utc_and_labelled():
    assert formatEpoch(0) == "1970-01-01 00:00:00 UTC"
    assert formatEpoch(1789654400) == "2026-09-17 14:13:20 UTC"


def test_log_writes_one_json_line_with_epoch():
    out = io.StringIO()
    log("login_ok", ts=1789654400.9, stream=out, email="ana@ejemplo.com", ip="10.0.0.1")
    line = out.getvalue()
    assert line.endswith("\n") and line.count("\n") == 1
    assert json.loads(line) == {
        "ts": 1789654400,
        "event": "login_ok",
        "email": "ana@ejemplo.com",
        "ip": "10.0.0.1",
    }


def test_log_keeps_accents_readable():
    out = io.StringIO()
    log("nota", ts=0, stream=out, detail="sesión cerrada")
    assert "sesión cerrada" in out.getvalue()


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "token",
        "code",
        "secret",
        "csrf",
        "Password",
        "session_token",
        "recovery_code",
        "totp_secret",
        "csrf_token",
        "new_password",
        "SESSION_TOKEN",
    ],
)
def test_log_refuses_sensitive_field_names(key):
    with pytest.raises(ValueError, match="sensible"):
        log("x", ts=0, stream=io.StringIO(), **{key: "valor"})


@pytest.mark.parametrize("key", ["email", "ip", "actor", "target", "detail", "path", "error"])
def test_log_allows_ordinary_field_names(key):
    out = io.StringIO()
    log("x", ts=0, stream=out, **{key: "valor"})
    assert "valor" in out.getvalue()
