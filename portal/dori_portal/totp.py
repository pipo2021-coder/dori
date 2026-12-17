"""Segundo factor: TOTP (RFC 6238) y códigos de recuperación de un solo uso."""

from __future__ import annotations

import hashlib
import hmac
import secrets

import pyotp
import segno
from cryptography.fernet import Fernet

STEP_S = 30
RECOVERY_CODES = 8
_ISSUER = "DORI"


def new_secret() -> str:
    return pyotp.random_base32()


def encrypt(secret: str, key: str) -> str:
    return Fernet(key.encode()).encrypt(secret.encode()).decode()


def decrypt(token: str, key: str) -> str:
    return Fernet(key.encode()).decrypt(token.encode()).decode()


def provisioning_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=_ISSUER)


def qr_svg(uri: str) -> str:
    # SVG en línea y sin estilos: la CSP del portal no deja cargar imágenes externas ni
    # estilos en línea.
    return segno.make(uri, error="m").svg_inline(scale=5, border=2, dark="#0e0c12", light="#ffffff")


def verify_code(secret: str, code: str, *, now: int, last_counter: int) -> int | None:
    """Devuelve el contador aceptado, para guardarlo: un código no vale dos veces."""
    digits = code.replace(" ", "")
    if len(digits) != 6 or not digits.isascii() or not digits.isdigit():
        return None
    generator = pyotp.TOTP(secret)
    current = now // STEP_S
    for counter in (current - 1, current, current + 1):
        if counter <= last_counter:
            continue
        if hmac.compare_digest(generator.at(counter * STEP_S), digits):
            return counter
    return None


def generate_recovery_codes() -> list[str]:
    # 80 bits de entropía (20 hex = 10 bytes): a ese tamaño un hash rápido sin sal no es
    # atacable por fuerza bruta aunque se filtre la tabla. Con un código más corto haría
    # falta un hash lento y con sal (p. ej. argon2, como las contraseñas).
    raw = [secrets.token_hex(10) for _ in range(RECOVERY_CODES)]
    return ["-".join(value[i : i + 5] for i in range(0, 20, 5)) for value in raw]


def _digest(code: str) -> str:
    normalized = "".join(ch for ch in code.lower() if ch.isalnum())
    return hashlib.sha256(normalized.encode()).hexdigest()


def store_recovery_codes(conn, user_id: int, codes: list[str]) -> None:
    conn.execute("DELETE FROM recovery_codes WHERE user_id = ?", (user_id,))
    conn.executemany(
        "INSERT INTO recovery_codes (user_id, code_hash) VALUES (?, ?)",
        [(user_id, _digest(code)) for code in codes],
    )


def use_recovery_code(conn, user_id: int, code: str, *, now: int) -> bool:
    cursor = conn.execute(
        "UPDATE recovery_codes SET used_at = ?"
        " WHERE user_id = ? AND code_hash = ? AND used_at IS NULL",
        (now, user_id, _digest(code)),
    )
    return cursor.rowcount == 1


def remaining_recovery_codes(conn, user_id: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM recovery_codes WHERE user_id = ? AND used_at IS NULL", (user_id,)
    ).fetchone()
    return row[0]
