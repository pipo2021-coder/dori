"""El programa: el ciclo Iniciar/Detener de la escucha continua (spec de escucha
continua §2), las transcripciones que guarda mientras está activo (regla de retención
de CLAUDE.md §11: solo se graba con el programa al aire), y el estado compartido con el
overlay. Una sola fila de `programas` puede estar activa (`ended_at IS NULL`) a la vez."""

from __future__ import annotations

import json

from dori_portal import db
from dori_portal.agent.tools import registry

# Los mismos que consume el overlay (spec §4): "offline" es "sin conexión", el resto son
# los pasos normales de un turno (escuchando, pensando, lista para hablar, hablando).
STATES = ("idle", "listening", "thinking", "ready", "speaking", "offline")
DEFAULT_THEME = "noche"
# Largo máximo de una transcripción. No es política de aire: evita que un cliente roto
# (o una frase mal cortada por el STT) llene la base con una fila descomunal.
_MAX_TRANSCRIPT_CHARS = 2000
_ESTADO_KEY = "estado"
_IMAGEN_KEY = "imagen"  # misma clave que registry._OVERLAY_IMAGE_KEY: una sola fuente.


class RuleError(Exception):
    """Una regla del programa impide la operación. El mensaje se le muestra al operador."""


def start(conn, *, now: int, operator_email: str, theme: str) -> int:
    # BEGIN IMMEDIATE ANTES de leer: sin el lock de escritura tomado primero, dos
    # pedidos de Iniciar concurrentes podrían los dos leer "no hay programa activo" y
    # los dos crear uno.
    with db.transaction(conn):
        if active(conn) is not None:
            raise RuleError("ya hay un programa en curso")
        cursor = conn.execute(
            "INSERT INTO programas (started_at, operator_email, theme) VALUES (?, ?, ?)",
            (now, operator_email, theme),
        )
        return cursor.lastrowid


def active(conn):
    return conn.execute(
        "SELECT * FROM programas WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()


def get(conn, program_id: int):
    return conn.execute("SELECT * FROM programas WHERE id = ?", (program_id,)).fetchone()


def stop(conn, program_id: int, *, now: int, audio_seconds: int, cost_usd: str) -> None:
    cursor = conn.execute(
        "UPDATE programas SET ended_at = ?, audio_seconds = ?, cost_usd = ?"
        " WHERE id = ? AND ended_at IS NULL",
        (now, audio_seconds, cost_usd, program_id),
    )
    if cursor.rowcount != 1:
        raise ValueError(f"el programa {program_id} no existe o ya está detenido")


def stop_and_reset(conn, program_id: int, *, now: int, audio_seconds: int, cost_usd: str) -> None:
    """Detener el programa y devolver el overlay a "en espera" (sin palabras, sin
    imagen) en UNA sola transacción (minor, ronda 2) — el overlay nunca puede quedar
    congelado mostrando el último estado del programa que se acaba de cerrar, y esa
    garantía no puede depender de dos o tres escrituras separadas que un crash a
    mitad de camino deje a medio aplicar. Conserva el TEMA DEL PROGRAMA
    (`programas.theme`, la fila que se está cerrando) — no el que `overlay_estado`
    tuviera puesto en ese instante: POST /estudio/estado es independiente y puede
    haber quedado con un tema distinto al que el operador eligió para el programa.
    No reusa `stop()` ni `registry.set_overlay_image()` (cada una abre su propia
    transacción; SQLite no admite un BEGIN IMMEDIATE anidado sobre la misma
    conexión) — `registry.set_overlay_image_locked` sí está pensada para esto."""
    with db.transaction(conn):
        cursor = conn.execute(
            "UPDATE programas SET ended_at = ?, audio_seconds = ?, cost_usd = ?"
            " WHERE id = ? AND ended_at IS NULL",
            (now, audio_seconds, cost_usd, program_id),
        )
        if cursor.rowcount != 1:
            raise ValueError(f"el programa {program_id} no existe o ya está detenido")
        theme_row = conn.execute(
            "SELECT theme FROM programas WHERE id = ?", (program_id,)
        ).fetchone()
        theme = theme_row["theme"] if theme_row else DEFAULT_THEME
        payload = json.dumps({"state": "idle", "words": [], "theme": theme})
        conn.execute(
            "INSERT INTO overlay_estado (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (_ESTADO_KEY, payload, now),
        )
        registry.set_overlay_image_locked(conn, None, now=now)


def increment_reconnects(conn, program_id: int, *, max_reconnects: int) -> bool:
    """Tope de reconexiones por programa — cada POST /estudio/programas/{id}/clave
    mintea una clave efímera nueva; sin límite, un bug del lado del navegador (o un
    cliente malicioso con sesión de operador) podría mintear claves sin parar.

    Hallazgo importante 2 (ronda 2): quien llama tiene que sumar el intento SOLO
    DESPUÉS de mintear la clave con éxito — un 502 de OpenAI no puede gastar cupo de
    reconexión (el cliente ni llegó a reconectarse). estudio.program_key hace un
    pre-chequeo barato (sin incrementar, leyendo `programas.reconnects` directo) ANTES
    de llamar a OpenAI, para no pagar esa llamada si ya se sabe que está en el tope; el
    UPDATE condicional de acá es la autoridad real y cierra la carrera contra ese
    pre-chequeo (dos reconexiones concurrentes que lo pasan las dos no pueden las dos
    sumar más allá del tope). Devuelve True si sumó (había cupo); False si no (la
    clave YA se minteó en ese caso — no hay forma de devolverla, solo de no seguir
    contando)."""
    with db.transaction(conn):
        cursor = conn.execute(
            "UPDATE programas SET reconnects = reconnects + 1 WHERE id = ? AND reconnects < ?",
            (program_id, max_reconnects),
        )
        return cursor.rowcount == 1


def add_transcript(conn, program_id: int, *, t_s: int, text: str, triggered: bool) -> int:
    if len(text) > _MAX_TRANSCRIPT_CHARS:
        raise ValueError("la transcripción es demasiado larga")
    current = active(conn)
    if current is None or current["id"] != program_id:
        raise ValueError("el programa no está activo")
    cursor = conn.execute(
        "INSERT INTO transcripciones (programa_id, t_s, text, triggered) VALUES (?, ?, ?, ?)",
        (program_id, t_s, text, int(triggered)),
    )
    return cursor.lastrowid


def recent_transcripts(conn, program_id: int, *, limit: int) -> list:
    return list(
        conn.execute(
            "SELECT * FROM transcripciones WHERE programa_id = ? ORDER BY id DESC LIMIT ?",
            (program_id, limit),
        )
    )


def set_state(conn, *, state: str, words, theme: str, now: int) -> None:
    # Hallazgo importante 2 (ronda 1): este método NO toca la imagen. La imagen solo
    # cambia por auto-show (registry.run al generar una), /estudio/imagenes/{id}/mostrar
    # y /quitar — antes, un POST /estudio/estado con imagen_id=null (el valor que
    # manda el navegador cuando no hay ninguna en su propio estado local) apagaba a
    # ciegas la que ya se estaba mostrando sola. `state()`, abajo, sigue leyendo la
    # imagen actual de registry.overlay_image: quien la puso decide, esto no.
    if state not in STATES:
        raise ValueError(f"estado desconocido: {state}")
    with db.transaction(conn):
        payload = json.dumps({"state": state, "words": list(words), "theme": theme})
        conn.execute(
            "INSERT INTO overlay_estado (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (_ESTADO_KEY, payload, now),
        )


def state(conn) -> dict:
    row = conn.execute(
        "SELECT value, updated_at FROM overlay_estado WHERE key = ?", (_ESTADO_KEY,)
    ).fetchone()
    if row and row["value"]:
        data = json.loads(row["value"])
        result = {"state": data["state"], "words": data["words"], "theme": data["theme"]}
        updated_at = row["updated_at"]
    else:
        # Nunca se guardó un estado (el programa todavía no arrancó, o arrancó pero el
        # navegador no mandó nada todavía): el overlay parte de "en espera".
        result = {"state": "idle", "words": [], "theme": DEFAULT_THEME}
        updated_at = 0
    # La imagen es siempre la de registry (ver comentario en set_state): puede haberse
    # mostrado sola (herramienta auto-aprobada) sin que ningún POST /estudio/estado
    # todavía haya pasado por acá.
    result["imagen"] = registry.overlay_image(conn)
    image_row = conn.execute(
        "SELECT updated_at FROM overlay_estado WHERE key = ?", (_IMAGEN_KEY,)
    ).fetchone()
    if image_row:
        updated_at = max(updated_at, image_row["updated_at"])
    result["updated_at"] = updated_at
    return result
