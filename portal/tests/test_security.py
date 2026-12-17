import base64
import hashlib
import re

import pytest
from dori_portal import security

from .conftest import OVERLAY


def test_base_headers_cover_the_spec():
    h = security.BASE_HEADERS
    assert h["Strict-Transport-Security"] == "max-age=31536000"
    assert "includeSubDomains" not in h["Strict-Transport-Security"]
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["Referrer-Policy"] == "no-referrer"
    assert h["X-Frame-Options"] == "DENY"
    assert h["Cache-Control"] == "no-store"
    assert h["X-Robots-Tag"] == "noindex, nofollow"
    assert "camera=()" in h["Permissions-Policy"] and "microphone=()" in h["Permissions-Policy"]


def test_portal_csp_allows_no_scripts_and_no_inline_styles():
    csp = security.PORTAL_CSP
    assert "default-src 'none'" in csp and "style-src 'self'" in csp
    assert "form-action 'self'" in csp and "base-uri 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "script-src" not in csp and "unsafe" not in csp
    # La tipografía del portal se sirve desde /static/fonts: solo del propio origen.
    assert "font-src 'self'" in csp


def test_overlay_csp_authorizes_the_real_file_by_hash():
    html = OVERLAY.read_text(encoding="utf-8")
    csp = security.overlay_csp(html)
    assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
    for tag, directive in (("script", "script-src"), ("style", "style-src")):
        body = re.search(rf"<{tag}>([\s\S]*?)</{tag}>", html).group(1)
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"{directive} 'sha256-{digest}'" in csp
    assert "font-src data:" in csp and "default-src 'none'" in csp
    # El overlay sondea /overlay/estado y carga la imagen aprobada, siempre del propio origen.
    assert "connect-src 'self'" in csp
    assert "img-src 'self'" in csp
    # Escucha continua: /estudio lo embebe en un <iframe> del mismo origen.
    assert "frame-ancestors 'self'" in csp


def test_a_tampered_overlay_gets_a_different_policy():
    html = OVERLAY.read_text(encoding="utf-8")
    assert security.overlay_csp(html) != security.overlay_csp(
        html.replace("</script>", ";1</script>")
    )


def test_overlay_without_inline_blocks_is_rejected():
    with pytest.raises(ValueError):
        security.overlay_csp("<html><body>nada</body></html>")


def test_a_script_with_attributes_is_not_silently_skipped():
    # La regex sin atributos (<script>) no ve <script defer>: sin este chequeo, ese
    # bloque queda sin hashear y la CSP lo bloquea en el navegador sin que nadie se
    # entere hasta que se rompe en producción.
    html = (
        "<html><body>"
        "<script defer>console.log(1);</script>"
        "<style>body{color:red}</style>"
        "</body></html>"
    )
    with pytest.raises(ValueError):
        security.overlay_csp(html)


def test_a_second_style_block_with_attributes_is_not_silently_skipped():
    html = (
        "<html><body>"
        "<script>console.log(1);</script>"
        "<style>body{color:red}</style>"
        '<style media="print">body{color:blue}</style>'
        "</body></html>"
    )
    with pytest.raises(ValueError):
        security.overlay_csp(html)


def test_the_real_overlay_still_passes_the_stricter_check():
    html = OVERLAY.read_text(encoding="utf-8")
    # No debe lanzar: el archivo real no tiene bloques con atributos sin hashear.
    security.overlay_csp(html)


def test_tokens_are_long_and_unique():
    assert len({security.new_token() for _ in range(100)}) == 100
    assert len(security.new_token()) >= 43


@pytest.mark.parametrize(
    ("expected", "provided", "ok"),
    [
        ("abc", "abc", True),
        ("abc", "abd", False),
        ("abc", "", False),
        ("", "", False),
        (None, None, False),
        ("abc", None, False),
        (None, "abc", False),
        ("ñandú", "ñandú", True),
    ],
)
def test_csrf_ok(expected, provided, ok):
    assert security.csrf_ok(expected, provided) is ok


def test_estudio_csp_allows_own_scripts_and_openai_only():
    csp = security.ESTUDIO_CSP
    assert "script-src 'self'" in csp and "connect-src 'self' https://api.openai.com" in csp
    assert "media-src 'self' blob: mediastream:" in csp and "unsafe" not in csp
    assert "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
    # Escucha continua: /estudio embebe /overlay en un <iframe> del propio origen.
    assert "frame-src 'self'" in csp


def test_estudio_permissions_policy_allows_the_own_origin_microphone_only():
    # C1: BASE_HEADERS manda microphone=() a todo el portal, pero /estudio necesita
    # getUserMedia — sin esto, el navegador rechaza el micrófono en cualquier browser.
    policy = security.ESTUDIO_PERMISSIONS
    assert "microphone=(self)" in policy
    assert "camera=()" in policy and "geolocation=()" in policy
    assert "payment=()" in policy and "usb=()" in policy
