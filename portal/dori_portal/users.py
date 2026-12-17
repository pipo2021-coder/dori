"""Usuarios y las reglas del panel. Nunca se borra un usuario: se desactiva."""

from __future__ import annotations

import re
import sqlite3

from dori_portal import db, passwords, sessions

ROLES = ("admin", "viewer")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_EMAIL_MAX = 254


class RuleError(Exception):
    """Una regla del panel impide la operación. El mensaje se le muestra al usuario."""


def normalize_email(raw: str) -> str:
    return raw.strip().lower()


def get_by_email(conn, email: str):
    return conn.execute("SELECT * FROM users WHERE email = ?", (normalize_email(email),)).fetchone()


def get_by_id(conn, user_id: int):
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def list_users(conn) -> list:
    return conn.execute("SELECT * FROM users ORDER BY email").fetchall()


def count_active_admins(conn) -> int:
    row = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1").fetchone()
    return row[0]


def create_user(
    conn,
    email: str,
    role: str,
    *,
    now: int,
    password: str | None = None,
    must_change: bool = True,
) -> tuple[int, str]:
    address = normalize_email(email)
    if len(address) > _EMAIL_MAX or not _EMAIL_RE.match(address):
        raise RuleError("El correo no es válido.")
    if role not in ROLES:
        raise RuleError("El rol no es válido.")
    secret = password if password is not None else passwords.generate_temp_password()
    try:
        cursor = conn.execute(
            "INSERT INTO users (email, password_hash, role, must_change_password, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (address, passwords.hash_password(secret), role, int(must_change), now),
        )
    except sqlite3.IntegrityError as error:
        raise RuleError("Ya existe un usuario con ese correo.") from error
    return cursor.lastrowid, secret


def _target(conn, actor_id: int | None, user_id: int, *, removes_admin):
    """Devuelve el usuario destino después de aplicar las reglas del panel."""
    target = get_by_id(conn, user_id)
    if target is None:
        raise RuleError("Ese usuario no existe.")
    if actor_id is not None and actor_id == user_id:
        raise RuleError("Esta acción no se puede aplicar a la propia cuenta.")
    is_active_admin = target["role"] == "admin" and target["active"]
    if removes_admin(target) and is_active_admin and count_active_admins(conn) <= 1:
        raise RuleError("Tiene que quedar al menos un administrador activo.")
    return target


def set_role(conn, *, actor_id: int | None, user_id: int, role: str) -> None:
    if role not in ROLES:
        raise RuleError("El rol no es válido.")
    # Todo el cuerpo bajo un mismo BEGIN IMMEDIATE: el chequeo del último administrador
    # y la escritura tienen que ser atómicos, o dos requests concurrentes pueden pasar
    # el chequeo cada una y dejar cero administradores activos.
    with db.transaction(conn):
        _target(conn, actor_id, user_id, removes_admin=lambda _: role != "admin")
        conn.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        sessions.revoke_all(conn, user_id)


def set_active(conn, *, actor_id: int | None, user_id: int, active: bool) -> None:
    with db.transaction(conn):
        _target(conn, actor_id, user_id, removes_admin=lambda _: not active)
        conn.execute("UPDATE users SET active = ? WHERE id = ?", (int(active), user_id))
        sessions.revoke_all(conn, user_id)


def reset_password(conn, *, actor_id: int | None, user_id: int) -> str:
    # generate_temp_password/hash_password (argon2id) no dependen de nada que se lea
    # dentro de la transacción: se calculan antes de tomar el lock de escritura, para
    # no tener a las demás escrituras de la aplicación esperando detrás de un hash de
    # contraseña. Si _target rechaza la operación, el hash calculado se descarta.
    temp = passwords.generate_temp_password()
    password_hash = passwords.hash_password(temp)
    with db.transaction(conn):
        _target(conn, actor_id, user_id, removes_admin=lambda _: False)
        conn.execute(
            "UPDATE users SET password_hash = ?, must_change_password = 1, failed_count = 0,"
            " locked_until = 0 WHERE id = ?",
            (password_hash, user_id),
        )
        sessions.revoke_all(conn, user_id)
    return temp


def reset_totp(conn, *, actor_id: int | None, user_id: int) -> None:
    with db.transaction(conn):
        _target(conn, actor_id, user_id, removes_admin=lambda _: False)
        conn.execute(
            "UPDATE users SET totp_secret_enc = NULL, totp_enabled = 0, totp_last_counter = 0"
            " WHERE id = ?",
            (user_id,),
        )
        conn.execute("DELETE FROM recovery_codes WHERE user_id = ?", (user_id,))
        sessions.revoke_all(conn, user_id)


def set_password(conn, user_id: int, password: str) -> None:
    conn.execute(
        "UPDATE users SET password_hash = ?, must_change_password = 0 WHERE id = ?",
        (passwords.hash_password(password), user_id),
    )


def update_password_hash(conn, user_id: int, password_hash: str) -> None:
    """Actualiza solo el hash guardado (p. ej. el rehash silencioso al ingresar), sin
    tocar must_change_password: a diferencia de set_password, esto no es un cambio de
    contraseña elegido por la persona."""
    conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))


def mark_login(conn, user_id: int, now: int) -> None:
    conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, user_id))


def set_pending_totp(conn, user_id: int, secret_enc: str) -> None:
    """Guarda el secreto (cifrado) mientras el usuario todavía no confirmó el alta."""
    conn.execute(
        "UPDATE users SET totp_secret_enc = ?, totp_enabled = 0 WHERE id = ?", (secret_enc, user_id)
    )


def enable_totp(conn, user_id: int, counter: int) -> bool:
    """Activa el 2FA con este contador, pero solo si sigue siendo más nuevo que el que
    ya tenía la fila. Condicional contra el propio UPDATE (no contra una lectura previa)
    para que dos activaciones concurrentes con el mismo código TOTP no se acepten las
    dos (TOCTOU, hallazgo M4). Devuelve si de verdad escribió."""
    cursor = conn.execute(
        "UPDATE users SET totp_enabled = 1, totp_last_counter = ? WHERE id = ?"
        " AND (totp_last_counter IS NULL OR totp_last_counter < ?)",
        (counter, user_id, counter),
    )
    return cursor.rowcount == 1


def set_totp_counter(conn, user_id: int, counter: int) -> bool:
    """Igual que enable_totp: condicional contra el contador que la fila todavía tenía,
    para que un código no se pueda aceptar dos veces por una carrera entre dos requests
    que leyeron el mismo estado viejo. Devuelve si de verdad escribió."""
    cursor = conn.execute(
        "UPDATE users SET totp_last_counter = ? WHERE id = ?"
        " AND (totp_last_counter IS NULL OR totp_last_counter < ?)",
        (counter, user_id, counter),
    )
    return cursor.rowcount == 1
