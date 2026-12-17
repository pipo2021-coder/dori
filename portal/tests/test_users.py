import pytest
from dori_portal import db, passwords, sessions, users

NOW = 3_000_000


def make(conn, email, role="viewer"):
    return users.create_user(conn, email, role, now=NOW)[0]


def test_create_generates_a_temp_password_that_must_be_changed(conn):
    user_id, temp = users.create_user(conn, "  Ana@Ejemplo.COM ", "viewer", now=NOW)
    row = users.get_by_id(conn, user_id)
    assert row["email"] == "ana@ejemplo.com"
    assert (row["role"], row["active"], row["must_change_password"]) == ("viewer", 1, 1)
    assert row["created_at"] == NOW and row["totp_enabled"] == 0
    assert passwords.verify_password(row["password_hash"], temp)
    assert temp not in row["password_hash"]


def test_create_with_explicit_password_for_the_cli(conn):
    user_id, used = users.create_user(
        conn,
        "jefa@ejemplo.com",
        "admin",
        now=NOW,
        password="clave elegida larga",
        must_change=False,
    )
    assert used == "clave elegida larga"
    assert users.get_by_id(conn, user_id)["must_change_password"] == 0


@pytest.mark.parametrize(
    "email", ["", "sin-arroba", "a@b", "a b@c.de", "a@@b.co", "x" * 250 + "@b.co"]
)
def test_create_rejects_bad_emails(conn, email):
    with pytest.raises(users.RuleError, match="correo"):
        users.create_user(conn, email, "viewer", now=NOW)


def test_create_rejects_unknown_roles_and_duplicates(conn):
    with pytest.raises(users.RuleError, match="rol"):
        users.create_user(conn, "a@ejemplo.com", "root", now=NOW)
    make(conn, "a@ejemplo.com")
    with pytest.raises(users.RuleError, match="existe"):
        users.create_user(conn, "A@EJEMPLO.com", "viewer", now=NOW)


def test_lookup_and_listing(conn):
    make(conn, "b@ejemplo.com")
    make(conn, "a@ejemplo.com", "admin")
    assert users.get_by_email(conn, "a@ejemplo.com")["role"] == "admin"
    assert users.get_by_email(conn, "nadie@ejemplo.com") is None
    assert users.get_by_id(conn, 999) is None
    assert [row["email"] for row in users.list_users(conn)] == ["a@ejemplo.com", "b@ejemplo.com"]


def test_nobody_acts_on_their_own_account_from_the_panel(conn):
    admin = make(conn, "a@ejemplo.com", "admin")
    make(conn, "otra@ejemplo.com", "admin")
    for action in (
        lambda: users.set_role(conn, actor_id=admin, user_id=admin, role="viewer"),
        lambda: users.set_active(conn, actor_id=admin, user_id=admin, active=False),
        lambda: users.reset_password(conn, actor_id=admin, user_id=admin),
        lambda: users.reset_totp(conn, actor_id=admin, user_id=admin),
    ):
        with pytest.raises(users.RuleError, match="propia cuenta"):
            action()


def test_the_last_active_admin_cannot_be_removed_even_from_the_cli(conn):
    admin = make(conn, "a@ejemplo.com", "admin")
    make(conn, "v@ejemplo.com")
    with pytest.raises(users.RuleError, match="administrador"):
        users.set_role(conn, actor_id=None, user_id=admin, role="viewer")
    with pytest.raises(users.RuleError, match="administrador"):
        users.set_active(conn, actor_id=None, user_id=admin, active=False)
    assert users.count_active_admins(conn) == 1


def test_the_cli_can_act_on_what_would_be_its_own_account(conn, settings):
    # La regla "no a la propia cuenta" es del panel (hay un actor humano distinguible
    # del objetivo). La CLI (actor_id=None) no tiene esa distinción y se la salta.
    admin = make(conn, "a@ejemplo.com", "admin")
    make(conn, "otra@ejemplo.com", "admin")

    def open_session():
        return sessions.create(
            conn, admin, now=NOW, settings=settings, ip="", user_agent="", mfa_passed=True
        )

    def alive(token):
        return sessions.lookup(conn, token, now=NOW, settings=settings) is not None

    token = open_session()
    users.set_role(conn, actor_id=None, user_id=admin, role="viewer")
    assert users.get_by_id(conn, admin)["role"] == "viewer"
    assert not alive(token)

    users.set_role(conn, actor_id=None, user_id=admin, role="admin")
    token = open_session()
    users.set_active(conn, actor_id=None, user_id=admin, active=False)
    assert users.get_by_id(conn, admin)["active"] == 0
    assert not alive(token)
    users.set_active(conn, actor_id=None, user_id=admin, active=True)

    token = open_session()
    temp = users.reset_password(conn, actor_id=None, user_id=admin)
    assert passwords.verify_password(users.get_by_id(conn, admin)["password_hash"], temp)
    assert not alive(token)

    token = open_session()
    users.reset_totp(conn, actor_id=None, user_id=admin)
    assert not alive(token)


def test_demoting_the_last_two_admins_from_different_connections_keeps_one_active(conn, settings):
    # Sin la conexión abriendo su propia transacción de escritura antes de leer, dos
    # requests que demueven a DOS administradores DISTINTOS podrían pasar el chequeo
    # cada una con su propia foto del mundo y dejar cero administradores activos. La
    # API pública no permite pausar una transacción a mitad de camino para forzar la
    # carrera desde el test, así que se verifica la invariante en pasos: una conexión
    # degrada al primer admin, después la otra intenta degradar al segundo y choca con
    # la regla del último administrador.
    admin_a = make(conn, "a@ejemplo.com", "admin")
    admin_b = make(conn, "b@ejemplo.com", "admin")
    other = db.connect(settings.db_path)
    try:
        users.set_role(conn, actor_id=None, user_id=admin_a, role="viewer")
        with pytest.raises(users.RuleError, match="administrador"):
            users.set_role(other, actor_id=None, user_id=admin_b, role="viewer")
        assert users.count_active_admins(conn) == 1
        assert users.count_active_admins(other) == 1
    finally:
        other.close()


def test_a_rule_error_leaves_no_partial_change(conn, settings):
    admin = make(conn, "a@ejemplo.com", "admin")
    target = make(conn, "b@ejemplo.com", "admin")
    users.set_active(conn, actor_id=admin, user_id=target, active=False)
    # Ahora "admin" es el único administrador activo: desactivarlo choca con la regla.
    token = sessions.create(
        conn, admin, now=NOW, settings=settings, ip="", user_agent="", mfa_passed=True
    )
    before = dict(users.get_by_id(conn, admin))
    with pytest.raises(users.RuleError, match="administrador"):
        users.set_active(conn, actor_id=None, user_id=admin, active=False)
    assert dict(users.get_by_id(conn, admin)) == before
    assert sessions.lookup(conn, token, now=NOW, settings=settings) is not None


def test_an_inactive_admin_does_not_count(conn):
    first = make(conn, "a@ejemplo.com", "admin")
    second = make(conn, "b@ejemplo.com", "admin")
    users.set_active(conn, actor_id=first, user_id=second, active=False)
    assert users.count_active_admins(conn) == 1
    with pytest.raises(users.RuleError, match="administrador"):
        users.set_role(conn, actor_id=None, user_id=first, role="viewer")
    users.set_active(conn, actor_id=first, user_id=second, active=True)
    users.set_role(conn, actor_id=second, user_id=first, role="viewer")
    assert users.get_by_id(conn, first)["role"] == "viewer"


def test_unknown_user_or_role(conn):
    admin = make(conn, "a@ejemplo.com", "admin")
    with pytest.raises(users.RuleError, match="usuario"):
        users.set_active(conn, actor_id=admin, user_id=999, active=False)
    other = make(conn, "b@ejemplo.com")
    with pytest.raises(users.RuleError, match="rol"):
        users.set_role(conn, actor_id=admin, user_id=other, role="root")


def test_sensitive_changes_revoke_every_session(conn, settings):
    admin = make(conn, "a@ejemplo.com", "admin")
    target = make(conn, "b@ejemplo.com")

    def open_session():
        return sessions.create(
            conn, target, now=NOW, settings=settings, ip="", user_agent="", mfa_passed=True
        )

    def alive(token):
        return sessions.lookup(conn, token, now=NOW, settings=settings) is not None

    for change in (
        lambda: users.set_role(conn, actor_id=admin, user_id=target, role="admin"),
        lambda: users.set_active(conn, actor_id=admin, user_id=target, active=False),
        lambda: users.reset_password(conn, actor_id=admin, user_id=target),
        lambda: users.reset_totp(conn, actor_id=admin, user_id=target),
    ):
        token = open_session()
        change()
        assert not alive(token)


def test_reset_password_gives_a_new_temp_and_forces_change(conn):
    admin = make(conn, "a@ejemplo.com", "admin")
    target, first = users.create_user(conn, "b@ejemplo.com", "viewer", now=NOW)
    users.set_password(conn, target, "la clave que eligio ella")
    assert users.get_by_id(conn, target)["must_change_password"] == 0
    temp = users.reset_password(conn, actor_id=admin, user_id=target)
    row = users.get_by_id(conn, target)
    assert temp != first and row["must_change_password"] == 1
    assert passwords.verify_password(row["password_hash"], temp)
    assert (row["failed_count"], row["locked_until"]) == (0, 0)


def test_reset_password_hashes_the_temp_password_outside_the_lock(conn, settings, monkeypatch):
    # generate_temp_password/hash_password (argon2id, decenas de milisegundos) no
    # dependen de nada que se lea dentro de la transacción: tienen que calcularse
    # ANTES de tomar el lock de escritura, para no tener a todas las demás escrituras
    # de la aplicación esperando detrás de un hash de contraseña.
    admin = make(conn, "a@ejemplo.com", "admin")
    target = make(conn, "b@ejemplo.com")
    token = sessions.create(
        conn, target, now=NOW, settings=settings, ip="", user_agent="", mfa_passed=True
    )

    seen_in_transaction = []
    real_hash_password = passwords.hash_password

    def spy(password):
        seen_in_transaction.append(conn.in_transaction)
        return real_hash_password(password)

    monkeypatch.setattr(passwords, "hash_password", spy)

    temp = users.reset_password(conn, actor_id=admin, user_id=target)

    assert seen_in_transaction == [False]
    row = users.get_by_id(conn, target)
    assert passwords.verify_password(row["password_hash"], temp)
    assert sessions.lookup(conn, token, now=NOW, settings=settings) is None


def test_reset_totp_clears_secret_and_codes(conn):
    from dori_portal import totp

    admin = make(conn, "a@ejemplo.com", "admin")
    target = make(conn, "b@ejemplo.com", "admin")
    conn.execute(
        "UPDATE users SET totp_secret_enc = 'x', totp_enabled = 1, totp_last_counter = 9 WHERE id = ?",
        (target,),
    )
    totp.store_recovery_codes(conn, target, totp.generate_recovery_codes())
    users.reset_totp(conn, actor_id=admin, user_id=target)
    row = users.get_by_id(conn, target)
    assert (row["totp_secret_enc"], row["totp_enabled"], row["totp_last_counter"]) == (None, 0, 0)
    assert totp.remaining_recovery_codes(conn, target) == 0


def test_mark_login(conn):
    user_id = make(conn, "a@ejemplo.com")
    users.mark_login(conn, user_id, NOW + 5)
    assert users.get_by_id(conn, user_id)["last_login_at"] == NOW + 5


def test_update_password_hash_replaces_the_hash_without_forcing_a_change(conn):
    user_id, temp = users.create_user(conn, "a@ejemplo.com", "viewer", now=NOW, must_change=False)
    before = users.get_by_id(conn, user_id)
    assert before["must_change_password"] == 0
    new_hash = passwords.hash_password(temp)
    users.update_password_hash(conn, user_id, new_hash)
    row = users.get_by_id(conn, user_id)
    assert row["password_hash"] == new_hash
    assert row["must_change_password"] == 0  # a diferencia de set_password


def test_totp_lifecycle_fields(conn):
    user_id = make(conn, "a@ejemplo.com", "admin")
    users.set_pending_totp(conn, user_id, "cifrado")
    row = users.get_by_id(conn, user_id)
    assert (row["totp_secret_enc"], row["totp_enabled"]) == ("cifrado", 0)
    assert users.enable_totp(conn, user_id, 77) is True
    row = users.get_by_id(conn, user_id)
    assert (row["totp_enabled"], row["totp_last_counter"]) == (1, 77)
    assert users.set_totp_counter(conn, user_id, 78) is True
    assert users.get_by_id(conn, user_id)["totp_last_counter"] == 78


def test_set_totp_counter_rejects_a_stale_or_repeated_value(conn):
    # TOCTOU (hallazgo M4): dos envíos concurrentes del mismo código TOTP leen el mismo
    # totp_last_counter viejo y los dos calculan el mismo contador nuevo. Solo el primero
    # que llega a escribir tiene que ganar: el UPDATE es condicional contra el valor que
    # todavía tenía la fila, no contra lo que el llamador cree que tenía.
    user_id = make(conn, "a@ejemplo.com", "admin")
    users.enable_totp(conn, user_id, 100)
    # El segundo "request" leyó el mismo estado (contador 100) antes de que el primero
    # escribiera: perdió la carrera, tanto si manda el mismo contador como uno anterior.
    assert users.set_totp_counter(conn, user_id, 101) is True
    assert users.set_totp_counter(conn, user_id, 101) is False
    assert users.set_totp_counter(conn, user_id, 100) is False
    assert users.get_by_id(conn, user_id)["totp_last_counter"] == 101
    assert users.set_totp_counter(conn, user_id, 102) is True


def test_enable_totp_rejects_a_stale_or_repeated_counter(conn):
    # Misma carrera que set_totp_counter, pero en el alta del 2FA (dos activaciones
    # concurrentes con el mismo código no pueden aceptarse las dos).
    user_id = make(conn, "a@ejemplo.com", "admin")
    assert users.enable_totp(conn, user_id, 5) is True
    assert users.enable_totp(conn, user_id, 5) is False
    assert users.enable_totp(conn, user_id, 4) is False
    row = users.get_by_id(conn, user_id)
    assert (row["totp_enabled"], row["totp_last_counter"]) == (1, 5)
    assert users.enable_totp(conn, user_id, 6) is True
