import json

from dori_portal import audit


def test_record_stores_and_logs(conn, capsys):
    audit.record(
        conn,
        now=1000,
        action="user_created",
        actor_email="admin@ejemplo.com",
        target_email="ana@ejemplo.com",
        ip="10.0.0.1",
        detail="rol viewer",
    )
    row = conn.execute("SELECT * FROM audit").fetchone()
    assert (row["at"], row["action"], row["actor_email"]) == (
        1000,
        "user_created",
        "admin@ejemplo.com",
    )
    assert (row["target_email"], row["ip"], row["detail"]) == (
        "ana@ejemplo.com",
        "10.0.0.1",
        "rol viewer",
    )
    logged = json.loads(capsys.readouterr().out.strip())
    assert logged["event"] == "user_created" and logged["ts"] == 1000
    assert logged["target"] == "ana@ejemplo.com"


def test_optional_fields_default_to_empty(conn):
    audit.record(conn, now=5, action="login_fail")
    row = conn.execute("SELECT * FROM audit").fetchone()
    assert (row["actor_email"], row["target_email"], row["ip"], row["detail"]) == ("", "", "", "")


def test_page_is_newest_first_and_paginated(conn):
    for second in range(1, 8):
        audit.record(conn, now=second, action=f"a{second}")
    assert audit.count(conn) == 7
    assert [row["action"] for row in audit.page(conn, limit=3, offset=0)] == ["a7", "a6", "a5"]
    assert [row["action"] for row in audit.page(conn, limit=3, offset=6)] == ["a1"]


def test_long_values_are_truncated(conn):
    audit.record(conn, now=1, action="x", target_email="e" * 1000, detail="d" * 5000)
    row = conn.execute("SELECT * FROM audit").fetchone()
    assert len(row["target_email"]) <= 254 and len(row["detail"]) <= 500
