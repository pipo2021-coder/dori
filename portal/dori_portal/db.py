"""Acceso a SQLite: una conexión por request, en autocommit."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_SCHEMA = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")

# SQLite guarda INTEGER en 64 bits con signo: un id (o un turn_id, o una página) fuera
# de este rango nunca puede existir en la base, y consultarlo con sqlite3 revienta con
# OverflowError en vez de simplemente no encontrar nada. Compartida entre app.py y
# estudio.py para no importar uno desde el otro (I3).
SQLITE_INT_MIN = -(2**63)
SQLITE_INT_MAX = 2**63 - 1


def connect(path: str) -> sqlite3.Connection:
    # check_same_thread=False: FastAPI puede crear la conexión en un hilo del pool y
    # usarla en otro. Cada conexión la usa un solo request, de a una operación por vez.
    conn = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    # ANTES del executescript: si `turnos` ya existe con el CHECK viejo de `result`
    # (cualquier base desplegada de antes de la escucha continua), lo reconstruye sin
    # CHECK. Tiene que ir primero: una vez que executescript corrió, `programas` ya
    # existe, y para una base recién creada la tabla ni existe todavía (no hay nada
    # que reconstruir — se detecta y se sale al toque).
    _rebuild_turnos_without_check(conn)
    conn.executescript(_SCHEMA)
    # Aditivo: una base que ya tenía `turnos` de antes de la escucha continua no tiene
    # `programa_id`. `executescript` de arriba no la agrega (CREATE TABLE IF NOT EXISTS
    # no toca una tabla existente) — sin este ALTER a mano, esas bases quedan sin la
    # columna para siempre.
    add_column_if_missing(conn, "turnos", "programa_id", "INTEGER REFERENCES programas (id)")
    # Hallazgo importante 1 (ronda 1): había una base desplegada de `herramientas` sin
    # `billed` (el comentario original de schema.sql — "nunca hubo un DB desplegado
    # con esta tabla todavía" — no era cierto). Aditivo, igual que arriba.
    add_column_if_missing(conn, "herramientas", "billed", "INTEGER NOT NULL DEFAULT 0")
    # Minor (ronda 1): tope de reconexiones por programa (ver estudio.program_key).
    # `reconnects` ya está en el CREATE de schema.sql (ronda 2) para una base nueva;
    # esto cubre una base que ya tenía `programas` sin esa columna.
    add_column_if_missing(conn, "programas", "reconnects", "INTEGER NOT NULL DEFAULT 0")


# sqlite_master.sql guarda el CREATE TABLE tal cual se escribió, COMENTARIOS
# incluidos. Hallazgo importante 1 (ronda 2): un "CHECK" in sql ingenuo (la versión
# original de esta función) matchea también el comentario de schema.sql que EXPLICA
# por qué `turnos.result` no tiene CHECK — esa palabra aparece varias veces ahí. El
# resultado era una reconstrucción espuria en cada segundo arranque de CUALQUIER base
# (nueva o vieja), con una lista de columnas hardcodeada que iba a perder en silencio
# cualquier columna que `turnos` tuviera y esa lista no conociera. Se quitan los
# comentarios de línea antes de buscar la constraint real, con `\b` para no matchear
# "CHECKEAR" o similar y exigir el paréntesis que abre la lista de valores.
_SQL_LINE_COMMENT = re.compile(r"--[^\n]*")
_CHECK_CONSTRAINT = re.compile(r"\bCHECK\s*\(", re.IGNORECASE)


def _rebuild_turnos_without_check(conn: sqlite3.Connection) -> None:
    """Hallazgo importante 1 (ronda 1): `turnos.result` tenía un CHECK en `schema.sql`
    que una base ya desplegada conserva tal cual la creó. La validación real de qué
    resultados existen vive en `turns.close()` contra `turns.RESULTS` — el CHECK de la
    tabla es una segunda fuente de verdad que se desincroniza (agregar 'silenciado' a
    RESULTS sin tocar este CHECK deja `turns.close()` cerrando un turno con
    result='silenciado' contra una base vieja: IntegrityError, 500, el turno no queda
    registrado — justo la regla 6 de aire que esto tiene que garantizar).

    Reconstruye la tabla sin ningún CHECK si la que ya existe todavía tiene uno de
    verdad (ver _CHECK_CONSTRAINT), copiando las columnas REALES de la tabla actual
    (PRAGMA table_info) — nunca una lista fija: cualquier columna que `turnos` ya
    tenga (agregada por una versión anterior de esta migración, o a mano) sobrevive
    sin que este código necesite conocerla de antemano. No hace nada si la tabla no
    existe (base nueva: `executescript`, más abajo en `migrate`, la crea ya sin CHECK)
    o si ya se reconstruyó antes (migrate() es idempotente: sin CHECK real, no hay
    nada que hacer, y el 2.º/3.º arranque lo confirman en un paso barato)."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'turnos'"
    ).fetchone()
    if row is None or row["sql"] is None:
        return
    without_comments = _SQL_LINE_COMMENT.sub("", row["sql"])
    if not _CHECK_CONSTRAINT.search(without_comments):
        return
    columns_info = list(conn.execute("PRAGMA table_info(turnos)"))
    if not columns_info:
        return
    column_names = [col["name"] for col in columns_info]
    # Minor 11 (revisión final): `PRAGMA table_info` NO reporta las claves foráneas (eso
    # es `PRAGMA foreign_key_list`), así que la tabla reconstruida sale sin el
    # `REFERENCES programas (id)` de `turnos.programa_id`. Inocuo hoy: nada del portal
    # depende de esa constraint (la integridad la garantiza `turns.create`, que solo
    # inserta contra un programa que acaba de leer, y `add_column_if_missing` vuelve a
    # declararla en una base que todavía no tenía la columna). Si algún día `turnos`
    # gana una FK que SÍ importe —o se activa `PRAGMA foreign_keys` de forma
    # permanente— esta función tiene que leer también `foreign_key_list` y reponer las
    # cláusulas, si no la migración las pierde en silencio.
    column_defs = []
    for col in columns_info:
        definition = f"{col['name']} {col['type']}"
        if col["pk"]:
            definition += " PRIMARY KEY"
        if col["notnull"]:
            definition += " NOT NULL"
        if col["dflt_value"] is not None:
            definition += f" DEFAULT {col['dflt_value']}"
        column_defs.append(definition)
    columns = ", ".join(column_names)
    # Receta de la propia documentación de SQLite para cambios de esquema que un ALTER
    # TABLE no puede hacer solo (sqlite.org/lang_altertable.html, "Making Other Kinds
    # Of Table Schema Changes"): PRAGMA foreign_keys=OFF ANTES de la transacción — no
    # tiene efecto si se pide adentro de una — porque herramientas/imagenes tienen
    # `turno_id REFERENCES turnos (id)`, y con foreign_keys=ON, SQLite valida esas
    # referencias también contra el propio DROP TABLE de la tabla padre (bug real:
    # con filas hijas de verdad, revienta con "FOREIGN KEY constraint failed" aunque
    # el rename de abajo vaya a dejar el mismo contenido bajo el mismo nombre un
    # instante después). PRAGMA foreign_key_check adentro de la transacción, antes del
    # COMMIT, confirma que la reconstrucción no rompió ninguna referencia de verdad.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        with transaction(conn):
            conn.execute(f"CREATE TABLE turnos_new ({', '.join(column_defs)})")
            conn.execute(f"INSERT INTO turnos_new ({columns}) SELECT {columns} FROM turnos")
            conn.execute("DROP TABLE turnos")
            conn.execute("ALTER TABLE turnos_new RENAME TO turnos")
            # `turnos` no tiene ningún CREATE INDEX en schema.sql (a diferencia de
            # herramientas_at o transcripciones_programa): no hay nada que recrear.
            broken = conn.execute("PRAGMA foreign_key_check").fetchall()
            if broken:
                # Minor (ronda 1): el mensaje nombra la tabla y cuántas filas quedaron
                # huérfanas por tabla, y sugiere el comando de limpieza — la app no
                # arranca (correcto: no hay forma segura de seguir con referencias
                # rotas), pero el log dice exactamente qué mirar.
                by_table: dict[str, int] = {}
                for violation in broken:
                    by_table[violation["table"]] = by_table.get(violation["table"], 0) + 1
                detail = ", ".join(
                    f"{count} en {table}" for table, count in sorted(by_table.items())
                )
                raise sqlite3.IntegrityError(
                    f"la reconstrucción de turnos (sin CHECK) dejó referencias rotas: "
                    f"{detail}. Revisar con PRAGMA foreign_key_check(turnos) y borrar "
                    "las filas huérfanas (DELETE FROM <tabla> WHERE rowid = <rowid>, "
                    "con los rowid que devuelve ese PRAGMA) antes de reintentar."
                )
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> bool:
    """Agrega `column` a `table` si todavía no existe (migración aditiva, sin tocar filas
    existentes). Devuelve True si la agregó, False si ya estaba. `table`/`column` nunca
    vienen de entrada externa (siempre literales del propio código), así que no hace
    falta escaparlos: sqlite3 no admite parámetros ligados en DDL."""
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column in columns:
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    return True


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Toma el lock de escritura ANTES de leer: sin esto, un "leer, decidir, escribir"
    hecho de a pasos sueltos deja una ventana para que dos requests concurrentes lean
    el mismo estado y las dos decidan que su cambio es válido. La conexión está en
    autocommit (isolation_level=None), así que BEGIN/COMMIT/ROLLBACK son explícitos."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        # Igual que en el COMMIT de abajo: si SQLite ya deshizo la transacción por su
        # cuenta, el propio ROLLBACK puede fallar. Ese fallo no puede tapar la excepción
        # original, que es la que explica qué pasó.
        try:
            conn.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass
        raise
    else:
        try:
            conn.execute("COMMIT")
        except BaseException:
            # Si el COMMIT en sí falla, la conexión no puede quedar con una
            # transacción abierta. El ROLLBACK puede a su vez fallar (por ejemplo si
            # SQLite ya no considera que hay una transacción activa); eso no debe
            # tapar el error original del COMMIT.
            try:
                conn.execute("ROLLBACK")
            except sqlite3.OperationalError:
                pass
            raise
