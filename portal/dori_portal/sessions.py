"""Sesiones del lado del servidor. En la base va el SHA-256 del token, nunca el token."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3

# Cada cuánto se reescribe last_seen_at. No es una política: solo evita una escritura
# por request.
_TOUCH_EVERY_S = 60
_TOKEN_BYTES = 32  # 256 bits


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(conn, user_id: int, *, now: int, settings, ip: str, user_agent: str, mfa_passed: bool):
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    conn.execute(
        "INSERT INTO sessions (user_id, token_hash, csrf_token, mfa_passed, created_at,"
        " last_seen_at, expires_at, ip, user_agent) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            user_id,
            _digest(token),
            secrets.token_urlsafe(_TOKEN_BYTES),
            int(mfa_passed),
            now,
            now,
            now + settings.session_absolute_s,
            ip[:64],
            user_agent[:256],
        ),
    )
    return token


def lookup(conn, token: str | None, *, now: int, settings) -> sqlite3.Row | None:
    if not token:
        return None
    row = conn.execute("SELECT * FROM sessions WHERE token_hash = ?", (_digest(token),)).fetchone()
    if row is None:
        return None
    if now >= row["expires_at"] or now - row["last_seen_at"] >= settings.session_idle_s:
        revoke(conn, row["id"])
        return None
    if now - row["last_seen_at"] >= _TOUCH_EVERY_S:
        conn.execute("UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
    return row


def rotate(conn, session_id: int, *, mfa_passed: bool) -> str:
    """Token y CSRF nuevos para la misma sesión: contra la fijación de sesión."""
    token = secrets.token_urlsafe(_TOKEN_BYTES)
    conn.execute(
        "UPDATE sessions SET token_hash = ?, csrf_token = ?, mfa_passed = ? WHERE id = ?",
        (_digest(token), secrets.token_urlsafe(_TOKEN_BYTES), int(mfa_passed), session_id),
    )
    return token


def revoke(conn, session_id: int) -> None:
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def revoke_all(conn, user_id: int, *, except_session_id: int | None = None) -> None:
    conn.execute(
        "DELETE FROM sessions WHERE user_id = ? AND id IS NOT ?", (user_id, except_session_id)
    )


def purge_expired(conn, *, now: int, settings) -> None:
    conn.execute(
        "DELETE FROM sessions WHERE expires_at <= ? OR last_seen_at <= ?",
        (now, now - settings.session_idle_s),
    )
