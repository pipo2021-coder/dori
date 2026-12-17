"""Registro de auditoría: quién hizo qué, a quién, desde dónde y cuándo."""

from __future__ import annotations

from dori_portal import jsonlog


def record(
    conn,
    *,
    now: int,
    action: str,
    actor_email: str = "",
    target_email: str = "",
    ip: str = "",
    detail: str = "",
) -> None:
    values = (now, actor_email[:254], action, target_email[:254], ip[:64], detail[:500])
    conn.execute(
        "INSERT INTO audit (at, actor_email, action, target_email, ip, detail)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        values,
    )
    jsonlog.log(action, ts=now, actor=values[1], target=values[3], ip=values[4], detail=values[5])


def page(conn, *, limit: int, offset: int) -> list:
    return conn.execute(
        "SELECT * FROM audit ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset)
    ).fetchall()


def count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
