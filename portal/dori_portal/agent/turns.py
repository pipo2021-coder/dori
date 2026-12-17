"""Registro de turnos (regla 6 de aire: todo queda registrado). La fila en SQLite es la
fuente; la línea JSON en DORI_LOG_PATH es el espejo que lee post-programa."""

from __future__ import annotations

import hashlib
from pathlib import Path

from dori_portal import jsonlog

RESULTS = ("aire", "corte", "corte_auto", "descartado", "error", "silenciado")


def create(
    conn,
    *,
    now: int,
    operator_email: str,
    instructions: str,
    question: str = "",
    program_id: int | None = None,
) -> int:
    digest = hashlib.sha256(instructions.encode("utf-8")).hexdigest()
    cursor = conn.execute(
        "INSERT INTO turnos (created_at, operator_email, instructions_hash, question,"
        " programa_id) VALUES (?, ?, ?, ?, ?)",
        (now, operator_email, digest, question, program_id),
    )
    return cursor.lastrowid


def close(
    conn,
    turn_id: int,
    *,
    now: int,
    result: str,
    answer: str,
    question: str,
    first_audio_ms: int | None,
    audio_ms: int | None,
    log_path: str,
) -> None:
    if result not in RESULTS:
        raise ValueError(f"resultado desconocido: {result}")
    cursor = conn.execute(
        "UPDATE turnos SET closed_at = ?, result = ?, answer = ?, question = ?,"
        " first_audio_ms = ?, audio_ms = ? WHERE id = ? AND closed_at IS NULL",
        (now, result, answer, question, first_audio_ms, audio_ms, turn_id),
    )
    if cursor.rowcount != 1:
        raise ValueError(f"el turno {turn_id} no existe o ya está cerrado")
    row = get(conn, turn_id)
    # I5: el UPDATE de arriba ya cerró la fila — eso es lo que importa para el resto del
    # sistema (el turno terminó). Si el espejo JSONL no se puede escribir (el directorio
    # de DORI_LOG_PATH desapareció, se quedó sin disco, cambiaron los permisos en
    # caliente), no puede devolver un 500 con la fila ya cerrada del otro lado: se
    # registra el fallo y se sigue. load_estudio_settings ya comprueba el directorio al
    # arrancar; esto cubre lo que pase después.
    try:
        with Path(log_path).open("a", encoding="utf-8") as stream:
            # jsonlog.log(event, *, ts, stream, **fields): rechaza campos sensibles.
            jsonlog.log(
                "turno",
                ts=now,
                stream=stream,
                turn_id=turn_id,
                operator_email=row["operator_email"],
                created_at=row["created_at"],
                result=result,
                question=question,
                answer=answer,
                first_audio_ms=first_audio_ms,
                audio_ms=audio_ms,
            )
    except OSError as error:
        jsonlog.log("turno_sin_espejo", ts=now, turn_id=turn_id, error=type(error).__name__)


def get(conn, turn_id: int):
    return conn.execute("SELECT * FROM turnos WHERE id = ?", (turn_id,)).fetchone()


def recent(conn, *, limit: int) -> list:
    return list(conn.execute("SELECT * FROM turnos ORDER BY id DESC LIMIT ?", (limit,)))
