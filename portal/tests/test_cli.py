import io

from dori_portal import db, passwords, users
from dori_portal.__main__ import main

GOOD = "clave de administradora larga"


def run(env, argv, answers=()):
    replies = iter(answers)
    out = io.StringIO()
    code = main(argv, ask=lambda _prompt: next(replies), out=out, clock=lambda: 5000, env=env)
    return code, out.getvalue()


def fetch(env, email):
    conn = db.connect(env["DORI_PORTAL_DB"])
    row = users.get_by_email(conn, email)
    conn.close()
    return row


def test_create_admin(env):
    code, output = run(env, ["create-admin", "Jefa@Ejemplo.com"], [GOOD, GOOD])
    assert code == 0 and GOOD not in output
    row = fetch(env, "jefa@ejemplo.com")
    assert (row["role"], row["active"], row["must_change_password"], row["totp_enabled"]) == (
        "admin",
        1,
        0,
        0,
    )
    assert passwords.verify_password(row["password_hash"], GOOD)


def test_create_admin_rejects_mismatch_weak_and_duplicates(env):
    assert run(env, ["create-admin", "jefa@ejemplo.com"], [GOOD, "otra distinta larga"])[0] == 1
    code, output = run(env, ["create-admin", "jefa@ejemplo.com"], ["corta", "corta"])
    assert code == 1 and "12" in output
    assert fetch(env, "jefa@ejemplo.com") is None
    assert run(env, ["create-admin", "jefa@ejemplo.com"], [GOOD, GOOD])[0] == 0
    code, output = run(env, ["create-admin", "jefa@ejemplo.com"], [GOOD, GOOD])
    assert code == 1 and "existe" in output


def test_reset_password_prints_the_temp_once(env):
    run(env, ["create-admin", "jefa@ejemplo.com"], [GOOD, GOOD])
    code, output = run(env, ["reset-password", "jefa@ejemplo.com"])
    assert code == 0
    row = fetch(env, "jefa@ejemplo.com")
    assert row["must_change_password"] == 1
    matches = [
        word for word in output.split() if passwords.verify_password(row["password_hash"], word)
    ]
    assert len(matches) == 1
    assert len(matches[0]) == 20


def test_reset_2fa(env):
    run(env, ["create-admin", "jefa@ejemplo.com"], [GOOD, GOOD])
    conn = db.connect(env["DORI_PORTAL_DB"])
    conn.execute("UPDATE users SET totp_secret_enc = 'x', totp_enabled = 1")
    conn.close()
    assert run(env, ["reset-2fa", "jefa@ejemplo.com"])[0] == 0
    assert fetch(env, "jefa@ejemplo.com")["totp_enabled"] == 0


def test_unknown_user_and_bad_config(env):
    code, output = run(env, ["reset-2fa", "nadie@ejemplo.com"])
    assert code == 1 and "no existe" in output
    broken = {key: value for key, value in env.items() if key != "DORI_PORTAL_LOCK_S"}
    code, output = run(broken, ["reset-2fa", "nadie@ejemplo.com"])
    assert code == 1 and "DORI_PORTAL_LOCK_S" in output


def test_actions_are_audited_as_cli(env):
    run(env, ["create-admin", "jefa@ejemplo.com"], [GOOD, GOOD])
    run(env, ["reset-password", "jefa@ejemplo.com"])
    run(env, ["reset-2fa", "jefa@ejemplo.com"])
    conn = db.connect(env["DORI_PORTAL_DB"])
    rows = [(row["actor_email"], row["action"]) for row in conn.execute("SELECT * FROM audit")]
    conn.close()
    assert rows == [
        ("cli", "cli_create-admin"),
        ("cli", "cli_reset-password"),
        ("cli", "cli_reset-2fa"),
    ]


def test_database_error_is_a_clean_message_not_a_crash(env, tmp_path):
    # Directorio padre inexistente: sqlite3 recién falla al primer PRAGMA/execute, no
    # al conectar. db.connect/db.migrate tienen que estar adentro del manejo de
    # errores del CLI, no antes.
    broken = dict(env)
    broken["DORI_PORTAL_DB"] = str(tmp_path / "no-existe" / "portal.db")
    code, output = run(broken, ["reset-2fa", "nadie@ejemplo.com"])
    assert code == 1
    assert "base de datos" in output.lower()
    # El mensaje no repite la ruta del sistema de archivos ni ningún dato sensible del
    # entorno, solo un aviso genérico.
    assert broken["DORI_PORTAL_DB"] not in output
