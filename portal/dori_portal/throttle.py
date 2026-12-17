"""Freno a la fuerza bruta: bloqueo por cuenta y límite de intentos por IP."""

from __future__ import annotations


def is_locked(user, now: int) -> bool:
    return now < user["locked_until"]


def register_failure(conn, user_id: int, *, now: int, settings) -> None:
    conn.execute("UPDATE users SET failed_count = failed_count + 1 WHERE id = ?", (user_id,))
    # Al llegar al umbral se bloquea y el contador vuelve a cero: después del bloqueo
    # la cuenta empieza de nuevo.
    conn.execute(
        "UPDATE users SET locked_until = ?, failed_count = 0 WHERE id = ? AND failed_count >= ?",
        (now + settings.lock_s, user_id, settings.lock_threshold),
    )


def register_success(conn, user_id: int) -> None:
    conn.execute("UPDATE users SET failed_count = 0 WHERE id = ?", (user_id,))


def _key(ip: str) -> str:
    # La columna ip_attempts.ip guarda como máximo 64 caracteres: toda lectura y
    # escritura tiene que truncar igual, o una IP larga nunca encuentra su fila.
    return ip[:64]


def ip_allowed(conn, ip: str, *, now: int, settings) -> bool:
    row = conn.execute("SELECT * FROM ip_attempts WHERE ip = ?", (_key(ip),)).fetchone()
    if row is None or now - row["window_start"] >= settings.ip_window_s:
        return True
    return row["count"] < settings.ip_max_attempts


def register_ip_attempt(conn, ip: str, *, now: int, settings) -> None:
    # Ventana fija: si la anterior venció se empieza una nueva con este intento (y con
    # ella, un cupo nuevo de auditoría: blocked_logged vuelve a 0).
    conn.execute(
        "INSERT INTO ip_attempts (ip, window_start, count) VALUES (?, ?, 1)"
        " ON CONFLICT (ip) DO UPDATE SET"
        " count = CASE WHEN ? - window_start >= ? THEN 1 ELSE count + 1 END,"
        " window_start = CASE WHEN ? - window_start >= ? THEN ? ELSE window_start END,"
        " blocked_logged = CASE WHEN ? - window_start >= ? THEN 0 ELSE blocked_logged END",
        (
            _key(ip),
            now,
            now,
            settings.ip_window_s,
            now,
            settings.ip_window_s,
            now,
            now,
            settings.ip_window_s,
        ),
    )


def mark_ip_blocked(conn, ip: str, *, now: int, settings) -> bool:
    """Marca la transición a bloqueado de esta ventana. Devuelve True solo la primera
    vez: las llamadas siguientes de la misma IP bloqueada, en la misma ventana, no
    tienen que generar una fila de auditoría cada una (M6) — un anónimo con la cuenta
    o la IP bloqueada podría hacer crecer la auditoría sin tope."""
    cursor = conn.execute(
        "UPDATE ip_attempts SET blocked_logged = 1"
        " WHERE ip = ? AND blocked_logged = 0 AND ? - window_start < ?",
        (_key(ip), now, settings.ip_window_s),
    )
    return cursor.rowcount == 1
