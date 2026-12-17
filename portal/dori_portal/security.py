"""Cabeceras de seguridad, políticas de contenido y comparación de tokens CSRF."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets

BASE_HEADERS = {
    # Sin includeSubDomains: los otros subdominios del dominio son de otros proyectos.
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}

# C1: una de las dos excepciones que apply_headers (app.py) deja pisar por ruta — la
# otra es X-Frame-Options, que /overlay pone en SAMEORIGIN (hallazgo importante 3,
# ronda 1) para poder embeberse en /estudio. Esta es la de /estudio: necesita
# getUserMedia — con microphone=() (BASE_HEADERS) el navegador lo rechaza por
# política, sin ni siquiera preguntar, y la página no puede funcionar. `self` alcanza:
# /estudio sigue con X-Frame-Options: DENY (nadie lo embebe a ÉL) y no necesita el
# micrófono en un iframe de otro origen — /overlay, que si se embebe, no pide micrófono.
ESTUDIO_PERMISSIONS = "camera=(), microphone=(self), geolocation=(), payment=(), usb=()"

# Las páginas del portal no tienen JavaScript ni estilos en línea.
PORTAL_CSP = (
    "default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)

# /estudio es la única página con JavaScript: solo el módulo propio, y solo habla con el
# propio origen (turnos, registro) y con OpenAI (WebRTC). blob: y mediastream: son el
# audio de salida (el <audio> de la sesión de voz y el de "Probar salida"). Escucha
# continua: frame-src 'self' habilita el <iframe src="/overlay"> embebido en la propia
# pantalla del estudio (spec de escucha continua §3) — nunca contenido de otro origen.
ESTUDIO_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self' data:; connect-src 'self' https://api.openai.com; "
    "media-src 'self' blob: mediastream:; form-action 'self'; base-uri 'none'; "
    "frame-ancestors 'none'; frame-src 'self'"
)


def _hashes(html: str, tag: str) -> list[str]:
    found = []
    for match in re.finditer(rf"<{tag}>([\s\S]*?)</{tag}>", html):
        digest = hashlib.sha256(match.group(1).encode()).digest()
        found.append(f"'sha256-{base64.b64encode(digest).decode()}'")
    # La regex de arriba solo reconoce <script>/<style> sin atributos: un bloque como
    # <script defer> o <style media="print"> no matchea y queda afuera en silencio, sin
    # hashear. Si eso pasara, la CSP resultante lo bloquearía en el navegador sin que
    # nadie se entere hasta que se rompe en producción — mejor no arrancar.
    opened = len(re.findall(rf"<{tag}[\s>]", html))
    if opened != len(found):
        raise ValueError(
            f"el overlay tiene {opened} bloque(s) <{tag}> pero solo se pudieron hashear"
            f" {len(found)}: revisar si alguno lleva atributos"
        )
    return found


def overlay_csp(html: str) -> str:
    """El overlay es un solo archivo con script y estilos en línea. En vez de
    'unsafe-inline' se autoriza cada bloque por su hash: si alguien altera el archivo,
    el navegador no lo ejecuta."""
    scripts, styles = _hashes(html, "script"), _hashes(html, "style")
    if not scripts or not styles:
        raise ValueError("el overlay no tiene los bloques <script> y <style> esperados")
    return (
        f"default-src 'none'; script-src {' '.join(scripts)}; style-src {' '.join(styles)}; "
        # El overlay sondea /overlay/estado (y /overlay/imagen, por compatibilidad) y
        # carga la imagen aprobada, siempre del propio origen: nunca contenido de otro
        # servidor.
        "connect-src 'self'; img-src 'self'; "
        "font-src data:; form-action 'none'; base-uri 'none'; "
        # Escucha continua: el propio /estudio embebe este documento en un <iframe>
        # (mismo origen). Sigue sin poder embeberlo nadie más.
        "frame-ancestors 'self'"
    )


def new_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_ok(expected: str | None, provided: str | None) -> bool:
    if not expected or not provided:
        return False
    return hmac.compare_digest(expected.encode(), provided.encode())
