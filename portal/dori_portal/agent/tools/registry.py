"""Ejecuta una herramienta pedida por el modelo, con topes, medición y registro (regla 6)."""

from __future__ import annotations

import time
from pathlib import Path

import httpx

from dori_portal import db, jsonlog
from dori_portal.agent.tools import images, schema, search, weather
from dori_portal.agent.tools.schema import ToolError

_OVERLAY_IMAGE_KEY = "imagen"
# Mensaje genérico para cualquier excepción que no sea un ToolError propio (timeout de
# httpx, un 200 que no es JSON, un KeyError de un payload incompleto de Open-Meteo, etc.):
# nunca se le muestra al modelo el texto de una excepción de terceros, solo esto.
_GENERIC_FAILURE = "la herramienta falló"
_TIMEOUT_FAILURE = "la herramienta tardó demasiado"


def count_for_program(conn, program_id: int) -> tuple[int, int]:
    # Finding 4: los dos topes son de costo, así que cuentan las llamadas FACTURADAS
    # (billed = 1) — no las que "tuvieron éxito" (error IS NULL). Un 200 sin texto/
    # imagen usable, o un base64 roto, se cobró igual y tiene que gastar margen del
    # programa; un fallo que nunca llegó a tocar el transporte (argumentos inválidos,
    # tope ya alcanzado, la API caída) no. Escucha continua: los topes se cuentan por
    # programa (turnos.programa_id), no por ventana de tiempo — adiós a la ventana de
    # 24 h que hacía de "programa" antes de que el concepto existiera.
    calls = conn.execute(
        "SELECT count(*) FROM herramientas h JOIN turnos t ON t.id = h.turno_id"
        " WHERE t.programa_id = ? AND h.billed = 1",
        (program_id,),
    ).fetchone()[0]
    pictures = conn.execute(
        "SELECT count(*) FROM imagenes i JOIN turnos t ON t.id = i.turno_id"
        " WHERE t.programa_id = ?",
        (program_id,),
    ).fetchone()[0]
    return calls, pictures


def _cap_reached(conn, *, settings, name, program_id: int) -> str | None:
    """Lectura simple, sin lock: si el programa ya está en el tope, se usa para
    rechazar ANTES de gastar la llamada HTTP de la herramienta. No es autoritativa —
    el chequeo de abajo, ya con el lock de escritura tomado dentro de la transacción,
    es el que de verdad decide."""
    calls, pictures = count_for_program(conn, program_id)
    if calls >= settings.tools_max_program:
        return "tope de herramientas del programa"
    if name == "generar_imagen" and pictures >= settings.images_max_program:
        return "tope de imágenes del programa"
    return None


def run(
    conn, *, settings, turn_id, name, arguments, now, today, post, get, log_path, program_id
) -> dict:
    # Minor (ronda 1): sin este chequeo, un turno sin programa (programa_id NULL)
    # pasaba `program_id=None` acá, y `count_for_program` comparaba
    # "t.programa_id = NULL" — que en SQL nunca es verdadero, así que SIEMPRE contaba
    # (0, 0) y el tope quedaba sin efecto (llamadas ilimitadas). Se rechaza acá, alto y
    # explícito, en vez de dejar que el SQL lo trague en silencio. `estudio.run_tool`
    # (la única llamadora real) lo comprueba antes de siquiera llegar hasta acá y
    # responde 409 — este ValueError es la red de seguridad para cualquier otro caller.
    if program_id is None:
        raise ValueError("program_id no puede ser None")
    # time.perf_counter() mide una duración (cuánto tardó la llamada), no una fecha: no
    # viola la regla del reloj inyectado. El `at` de la fila insertada es `now`, el
    # tiempo inyectado que llegó como parámetro.
    started = time.perf_counter()
    result, error, image_id, cost, summary_override = None, None, None, "0", None
    generated = None
    # Finding 4: True cuando el transporte HTTP de verdad respondió 2xx — se usa para
    # la columna `billed` de la fila, que es lo que cuentan los topes (ver
    # count_for_program). Un éxito siempre la deja en True; un ToolError la copia de
    # `failure.billed` (los módulos de herramienta la marcan en True cuando el fallo es
    # posterior a un 2xx — un 200 sin texto/imagen usable, por ejemplo); un timeout o
    # una excepción genérica se quedan en False, por defecto: no hay forma de saber, a
    # ese nivel, si el transporte había llegado a responder.
    billed = False
    # Chequeo barato antes de gastar un centavo: si el programa ya está en el tope, ni
    # se valida ni se ejecuta la herramienta (get/post no se llaman). Corre ANTES que
    # schema.validate_call: a tope, incluso un `name` desconocido responde "tope…" y no
    # "nombre de herramienta desconocida" — el tope no espera a que el pedido sea válido
    # para rechazarlo. Ver _cap_reached.
    error = _cap_reached(conn, settings=settings, name=name, program_id=program_id)
    if error is None:
        try:
            args = schema.validate_call(name, arguments)
            if name == "clima":
                result = weather.lookup(
                    args["lugar"], get=get, timeout_s=settings.tool_timeout_weather_s
                )
                billed = True
            elif name == "buscar_web":
                result = search.run(args["consulta"], settings=settings, post=post, today=today)
                cost = settings.cost_search_usd
                billed = True
            else:
                sequence = len(images_for_turn(conn, turn_id)) + 1
                generated = images.generate(
                    args["descripcion"],
                    settings=settings,
                    post=post,
                    turn_id=turn_id,
                    sequence=sequence,
                )
                cost = settings.cost_image_usd
                billed = True
        except ToolError as failure:
            error = str(failure)
            billed = failure.billed
        except httpx.TimeoutException as failure:
            error = _TIMEOUT_FAILURE
            summary_override = type(failure).__name__
        except Exception as failure:  # noqa: BLE001 — red de seguridad de la regla 6:
            # cualquier excepción de terceros (un 200 que no es JSON, un KeyError de un
            # payload incompleto de Open-Meteo, etc.) tiene que dejar fila y log, nunca
            # escapar sin registro. Nunca se relanza; nunca se guarda str(failure), solo
            # el nombre de la clase (ver _GENERIC_FAILURE arriba).
            error = _GENERIC_FAILURE
            summary_override = type(failure).__name__
    ms = int((time.perf_counter() - started) * 1000)

    # Todo lo caro (la llamada de red, si hubo) ya terminó: recién acá se abre la
    # transacción y se toma el lock de escritura, para no bloquear otras escrituras
    # durante una búsqueda de hasta 8 s. db.transaction toma el lock ANTES de leer, así
    # que el chequeo de tope de acá abajo usa la cuenta fresca: si dos turnos concurrentes
    # llegaron los dos hasta acá, SQLite serializa sus dos INSERT y el segundo ve lo que
    # dejó el primero. Si el tope se superó justo entre medio (la llamada ya se hizo, ya
    # se pagó), el intento se registra igual con error de tope — no hay forma de
    # "devolver" un gasto que ya se hizo, pero tampoco se cuenta como éxito. Este es el
    # chequeo AUTORITATIVO: el de arriba (_cap_reached, sin lock) es solo una
    # optimización para no llamar a get/post cuando ya se sabe que va a fallar. `billed`
    # NO se toca acá: si la llamada ya se hizo y se cobró (billed ya quedó en True más
    # arriba) pero pierde esta carrera contra el tope, sigue habiendo sido una llamada
    # facturada — billed cuenta lo que costó, no lo que el operador terminó viendo.
    with db.transaction(conn):
        if error is None:
            authoritative = _cap_reached(conn, settings=settings, name=name, program_id=program_id)
            if authoritative is not None:
                error = authoritative
            elif name == "generar_imagen":
                image_id = conn.execute(
                    "INSERT INTO imagenes (turno_id, created_at, file, description)"
                    " VALUES (?, ?, ?, ?)",
                    (turn_id, now, generated["archivo"], generated["descripcion"]),
                ).lastrowid
                result = {
                    "imagen_id": image_id,
                    "descripcion": generated["descripcion"],
                    "nota": "ya se está mostrando en pantalla",
                }
        summary = (
            summary_override
            if summary_override is not None
            else (
                error
                or str(
                    (result or {}).get("resumen")
                    or (result or {}).get("estado")
                    or (result or {}).get("descripcion")
                    or ""
                )
            )
        )[:200]
        conn.execute(
            "INSERT INTO herramientas (turno_id, at, name, arguments, result_summary, ms,"
            " cost_usd, error, billed) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                turn_id,
                now,
                name[:40],
                arguments[:400],
                summary,
                ms,
                cost if error is None else "0",
                error,
                int(billed),
            ),
        )

    with Path(log_path).open("a", encoding="utf-8") as stream:
        jsonlog.log(
            "herramienta",
            ts=now,
            stream=stream,
            turn_id=turn_id,
            name=name[:40],
            ms=ms,
            error=error,
            cost_usd=cost if error is None else "0",
        )
    # Escucha continua (spec §1): la imagen generada aparece sola en pantalla, sin que
    # el operador la apruebe. Va DESPUÉS de la transacción de arriba (ya comprometida):
    # set_overlay_image abre la suya propia, y no se puede anidar un BEGIN IMMEDIATE
    # dentro de otro sobre la misma conexión.
    if name == "generar_imagen" and image_id is not None:
        set_overlay_image(conn, image_id, now=now)
    payload = {"error": error} if error else result
    return {
        "output": schema.wrap_output(payload, max_chars=settings.tool_output_max_chars),
        "imagen_id": image_id,
        "ms": ms,
        "error": error,
    }


def images_for_turn(conn, turn_id: int) -> list:
    return list(conn.execute("SELECT * FROM imagenes WHERE turno_id = ? ORDER BY id", (turn_id,)))


def image(conn, image_id: int):
    return conn.execute("SELECT * FROM imagenes WHERE id = ?", (image_id,)).fetchone()


def approved_image(conn, image_id: int):
    """La fila de la imagen, pero solo si el operador la aprobó alguna vez
    (`shown_at IS NOT NULL`): la única que puede llegar al overlay. Un `image_id`
    inexistente y uno que nunca se mostró dan el mismo `None` — desde el overlay no se
    puede distinguir "no existe" de "todavía no aprobada" (regla 6: ninguna imagen
    llega al overlay sin `mostrar`)."""
    return conn.execute(
        "SELECT * FROM imagenes WHERE id = ? AND shown_at IS NOT NULL", (image_id,)
    ).fetchone()


def image_path(settings, row) -> Path:
    """La ruta en disco de una fila de `imagenes`. No garantiza que el archivo exista
    todavía — quien llama decide qué hacer si `.is_file()` da falso (huérfano borrado a
    mano, por ejemplo)."""
    return Path(settings.images_dir) / row["file"]


def expire_overlay_image(conn, *, now: int, max_age_s: int) -> None:
    """Retira sola la imagen en pantalla cuando lleva más de `max_age_s` segundos
    mostrada. Vive en el servidor (no solo en el reloj del navegador de /estudio)
    para que una imagen no quede pegada al aire si esa pestaña se cerró o se recargó:
    cada lectura del estado del overlay (OBS, el embebido, el celular) la vence.
    Idempotente y barata: una consulta; escribe solo si de verdad venció."""
    image_id = overlay_image(conn)
    if image_id is None:
        return
    row = conn.execute("SELECT shown_at FROM imagenes WHERE id = ?", (image_id,)).fetchone()
    shown_at = row["shown_at"] if row else None
    if shown_at is None or shown_at + max_age_s <= now:
        set_overlay_image(conn, None, now=now)


def overlay_image(conn) -> int | None:
    row = conn.execute(
        "SELECT value FROM overlay_estado WHERE key = ?", (_OVERLAY_IMAGE_KEY,)
    ).fetchone()
    return int(row["value"]) if row and row["value"] else None


def set_overlay_image(conn, image_id: int | None, *, now: int) -> None:
    # Tres escrituras (imagen previa oculta, imagen nueva mostrada, estado del
    # overlay) que tienen que quedar todas o ninguna: sin transacción, un crash a
    # mitad de camino podía dejar, por ejemplo, la imagen anterior marcada oculta sin
    # que overlay_estado todavía apuntara a la nueva.
    with db.transaction(conn):
        set_overlay_image_locked(conn, image_id, now=now)


def set_overlay_image_locked(conn, image_id: int | None, *, now: int) -> None:
    """La misma escritura que `set_overlay_image`, pero SIN abrir su propia
    transacción — para cuando quien llama ya tiene el lock de escritura tomado (minor,
    ronda 2: programs.stop_and_reset combina esto con el UPDATE de `programas` y el
    reset de `overlay_estado["estado"]` en una sola transacción; SQLite no admite un
    BEGIN IMMEDIATE anidado sobre la misma conexión, así que no se puede llamar a
    `set_overlay_image` desde adentro de otra transacción ya abierta). Nunca se llama
    fuera de un `with db.transaction(conn):` ya abierto — sin eso, estas tres
    escrituras no son atómicas entre sí."""
    previous = overlay_image(conn)
    if previous is not None and previous != image_id:
        conn.execute("UPDATE imagenes SET hidden_at = ? WHERE id = ?", (now, previous))
    if image_id is not None:
        conn.execute(
            "UPDATE imagenes SET shown_at = ?, hidden_at = NULL WHERE id = ?",
            (now, image_id),
        )
    conn.execute(
        "INSERT INTO overlay_estado (key, value, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value,"
        " updated_at = excluded.updated_at",
        (_OVERLAY_IMAGE_KEY, str(image_id) if image_id is not None else None, now),
    )
