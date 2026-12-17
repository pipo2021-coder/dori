import sqlite3

import pytest
from dori_portal import db
from dori_portal.agent import turns

# DDL real de `turnos` tal como está desplegada hoy (antes de la escucha continua):
# `git show fcd41d4:portal/dori_portal/schema.sql`. CHECK viejo (sin 'silenciado'),
# sin `programa_id`. Hallazgo importante 1 (ronda 1): agregar 'silenciado' a
# turns.RESULTS sin tocar este CHECK hacía que turns.close() reventara con
# IntegrityError (500) contra cualquier base real.
_OLD_TURNOS_DDL = (
    "CREATE TABLE turnos ("
    "  id INTEGER PRIMARY KEY,"
    "  created_at INTEGER NOT NULL,"
    "  operator_email TEXT NOT NULL,"
    "  instructions_hash TEXT NOT NULL,"
    "  question TEXT NOT NULL DEFAULT '',"
    "  pass_at INTEGER,"
    "  closed_at INTEGER,"
    "  result TEXT CHECK (result IN ('aire', 'corte', 'corte_auto', 'descartado', 'error')),"
    "  answer TEXT NOT NULL DEFAULT '',"
    "  first_audio_ms INTEGER,"
    "  audio_ms INTEGER"
    ")"
)

# DDL real de `herramientas` de antes de que existiera `billed`:
# `git show 9e024a6:portal/dori_portal/schema.sql` (el commit justo anterior al que
# agregó la columna, a01d4f6). Hallazgo importante 1 (ronda 1): sí había una base
# desplegada en este estado — el comentario original de schema.sql ("nunca hubo un DB
# desplegado con esta tabla todavía") no era cierto.
_OLD_HERRAMIENTAS_DDL = (
    "CREATE TABLE herramientas ("
    "  id INTEGER PRIMARY KEY,"
    "  turno_id INTEGER NOT NULL REFERENCES turnos (id),"
    "  at INTEGER NOT NULL,"
    "  name TEXT NOT NULL,"
    "  arguments TEXT NOT NULL,"
    "  result_summary TEXT NOT NULL DEFAULT '',"
    "  ms INTEGER NOT NULL,"
    "  cost_usd TEXT NOT NULL DEFAULT '0',"
    "  error TEXT"
    ")"
)

TABLES = {
    "users",
    "recovery_codes",
    "sessions",
    "audit",
    "ip_attempts",
    "programas",
    "transcripciones",
    "turnos",
}


def test_migrate_creates_every_table_and_is_idempotent(conn):
    db.migrate(conn)
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    assert TABLES <= {row["name"] for row in rows}


def test_connection_uses_wal_and_foreign_keys(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_role_is_constrained(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO users (email, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
            ("a@b.co", "x", "root", 0),
        )


def test_email_is_unique(conn):
    insert = (
        "INSERT INTO users (email, password_hash, role, created_at) VALUES (?, 'x', 'viewer', 0)"
    )
    conn.execute(insert, ("a@b.co",))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("a@b.co",))


def test_sessions_require_an_existing_user(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO sessions (user_id, token_hash, csrf_token, mfa_passed, created_at,"
            " last_seen_at, expires_at, ip, user_agent) VALUES (999, 'h', 'c', 1, 0, 0, 1, '', '')"
        )


def test_writes_are_visible_from_a_second_connection(conn, settings):
    conn.execute(
        "INSERT INTO users (email, password_hash, role, created_at) VALUES ('a@b.co','x','admin',0)"
    )
    other = db.connect(settings.db_path)
    assert other.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
    other.close()


def test_transaction_commits_on_success(conn):
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO users (email, password_hash, role, created_at) VALUES ('a@b.co','x','admin',0)"
        )
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


def test_transaction_rolls_back_on_exception(conn):
    with pytest.raises(ValueError, match="boom"), db.transaction(conn):
        conn.execute(
            "INSERT INTO users (email, password_hash, role, created_at) VALUES ('a@b.co','x','admin',0)"
        )
        raise ValueError("boom")
    assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


def test_transaction_holds_the_write_lock_until_it_ends(conn, settings):
    # Otra conexión no puede tomar el lock de escritura mientras la primera lo tiene:
    # así se evita la carrera de "leer, decidir, escribir" entre dos requests.
    other = sqlite3.connect(settings.db_path, timeout=0.1, isolation_level=None)
    try:
        with db.transaction(conn), pytest.raises(sqlite3.OperationalError):
            other.execute("BEGIN IMMEDIATE")
    finally:
        other.close()


def test_transaction_rolls_back_when_commit_itself_fails():
    # Si el COMMIT falla, la conexión no puede quedar con una transacción abierta:
    # eso bloquearía cualquier escritura posterior. Un doble falso que registra las
    # sentencias que recibe alcanza para probarlo sin depender de cómo SQLite decida
    # fallar un COMMIT real.
    class FakeConn:
        def __init__(self):
            self.statements = []

        def execute(self, sql):
            self.statements.append(sql)
            if sql == "COMMIT":
                raise sqlite3.OperationalError("disco lleno")

    fake = FakeConn()
    with pytest.raises(sqlite3.OperationalError), db.transaction(fake):
        pass
    assert fake.statements == ["BEGIN IMMEDIATE", "COMMIT", "ROLLBACK"]


def test_transaction_preserves_the_original_exception_when_rollback_also_fails():
    # Si el bloque protegido lanza y SQLite ya deshizo la transacción por su cuenta (por
    # ejemplo, se cerró la conexión), el propio ROLLBACK puede fallar. Ese fallo del
    # ROLLBACK no puede tapar la excepción original: es la que explica qué pasó.
    class FakeConn:
        def __init__(self):
            self.statements = []

        def execute(self, sql):
            self.statements.append(sql)
            if sql == "ROLLBACK":
                raise sqlite3.OperationalError("no hay transacción activa")

    fake = FakeConn()
    with pytest.raises(ValueError, match="boom"), db.transaction(fake):
        raise ValueError("boom")
    assert fake.statements == ["BEGIN IMMEDIATE", "ROLLBACK"]


def test_migrate_on_a_fresh_database_never_spuriously_rebuilds_turnos(conn):
    # Hallazgo importante 1 (ronda 2): la detección vieja ("CHECK" in sql) matcheaba
    # el propio COMENTARIO de schema.sql que explica por qué turnos.result no tiene
    # CHECK — eso reconstruía la tabla en cada segundo arranque de CUALQUIER base,
    # nueva incluida, con una lista de columnas hardcodeada que iba a perder en
    # silencio cualquier columna futura. rootpage cambia cuando SQLite dropea y
    # recrea una tabla — si no cambia entre llamadas, no hubo reconstrucción.
    db.migrate(conn)  # ya corrió una vez en el fixture `conn`; explícito acá también
    first = conn.execute(
        "SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = 'turnos'"
    ).fetchone()["rootpage"]
    db.migrate(conn)
    db.migrate(conn)
    third = conn.execute(
        "SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = 'turnos'"
    ).fetchone()["rootpage"]
    assert third == first, "turnos se reconstruyó sin haber un CHECK real"


def test_migrate_rebuild_preserves_columns_it_does_not_know_about(settings):
    # Hallazgo importante 1 (ronda 2): turnos_new se arma copiando las columnas REALES
    # de la tabla vieja (PRAGMA table_info), no una lista fija — una columna que este
    # código nunca vio (ni siquiera programa_id) tiene que sobrevivir igual.
    old = sqlite3.connect(settings.db_path)
    old.execute(_OLD_TURNOS_DDL)  # con el CHECK real: dispara la reconstrucción
    old.execute("ALTER TABLE turnos ADD COLUMN nota_futura TEXT DEFAULT 'x'")
    old.execute(
        "INSERT INTO turnos (id, created_at, operator_email, instructions_hash, nota_futura)"
        " VALUES (1, 1000, 'a@b.c', 'x', 'sobrevivo')"
    )
    old.commit()
    old.close()

    conn = db.connect(settings.db_path)
    db.migrate(conn)
    row = conn.execute("SELECT * FROM turnos WHERE id = 1").fetchone()
    assert row["nota_futura"] == "sobrevivo"
    columns = {col["name"] for col in conn.execute("PRAGMA table_info(turnos)")}
    assert "nota_futura" in columns
    conn.close()


def test_migrate_rebuilds_the_old_turnos_check_adds_programa_id_and_is_idempotent(settings):
    old = sqlite3.connect(settings.db_path)
    old.execute(_OLD_TURNOS_DDL)
    old.execute(
        "INSERT INTO turnos (id, created_at, operator_email, instructions_hash, result)"
        " VALUES (1, 1000, 'a@b.c', 'x', 'aire')"
    )
    old.commit()
    old.close()

    conn = db.connect(settings.db_path)
    db.migrate(conn)  # primera vez: reconstruye sin CHECK, agrega programa_id
    db.migrate(conn)  # segunda vez: no revienta (ya no hay CHECK, la columna ya está)

    row = conn.execute("SELECT * FROM turnos WHERE id = 1").fetchone()
    assert row["operator_email"] == "a@b.c" and row["result"] == "aire"
    assert row["programa_id"] is None  # preservada, aunque la columna no existía

    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'turnos'"
    ).fetchone()["sql"]
    assert "CHECK" not in sql
    conn.close()


def test_migrate_lets_a_turn_close_as_silenciado_against_a_database_created_before_it_existed(
    settings, tmp_path
):
    # Antes del fix (hallazgo importante 1, ronda 1): turns.close(result="silenciado")
    # contra una base creada con el CHECK viejo tiraba sqlite3.IntegrityError — 500, el
    # kill switch no quedaba registrado (regla 6 de aire).
    old = sqlite3.connect(settings.db_path)
    old.execute(_OLD_TURNOS_DDL)
    old.execute(
        "INSERT INTO turnos (id, created_at, operator_email, instructions_hash)"
        " VALUES (1, 1000, 'a@b.c', 'x')"
    )
    old.commit()
    old.close()

    conn = db.connect(settings.db_path)
    db.migrate(conn)
    turns.close(
        conn,
        1,
        now=2000,
        result="silenciado",
        answer="",
        question="",
        first_audio_ms=None,
        audio_ms=None,
        log_path=str(tmp_path / "t.jsonl"),
    )
    assert turns.get(conn, 1)["result"] == "silenciado"
    conn.close()


def test_migrate_adds_billed_to_an_old_herramientas_table_and_is_idempotent(settings):
    old = sqlite3.connect(settings.db_path)
    old.execute(_OLD_TURNOS_DDL)
    old.execute(_OLD_HERRAMIENTAS_DDL)
    old.execute(
        "INSERT INTO turnos (id, created_at, operator_email, instructions_hash)"
        " VALUES (1, 1000, 'a@b.c', 'x')"
    )
    old.execute(
        "INSERT INTO herramientas (id, turno_id, at, name, arguments, ms)"
        " VALUES (1, 1, 1000, 'clima', '{}', 42)"
    )
    old.commit()
    old.close()

    conn = db.connect(settings.db_path)
    db.migrate(conn)
    db.migrate(conn)  # idempotente
    row = conn.execute("SELECT * FROM herramientas WHERE id = 1").fetchone()
    assert row["name"] == "clima" and row["billed"] == 0
    conn.close()


def test_migrate_adds_reconnects_to_programas(conn):
    db.migrate(conn)
    db.migrate(conn)  # idempotente
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(programas)")}
    assert "reconnects" in columns


def test_add_column_if_missing_is_reported_only_on_the_first_call(conn):
    db.migrate(conn)
    assert db.add_column_if_missing(conn, "turnos", "nueva_columna", "TEXT") is True
    assert db.add_column_if_missing(conn, "turnos", "nueva_columna", "TEXT") is False
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(turnos)")}
    assert "nueva_columna" in columns
