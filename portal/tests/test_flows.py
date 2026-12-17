import re
from types import SimpleNamespace

import pyotp
import pytest
from dori_portal import db, security, sessions, totp, users
from dori_portal.app import BAD_LOGIN, create_app
from dori_portal.config import load_settings
from fastapi.testclient import TestClient

NOW = 1_789_654_400
PASSWORD = "una clave de prueba larga"
RECOVERY_CODE = r"(?:[0-9a-f]{5}-){3}[0-9a-f]{5}"


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


@pytest.fixture
def portal(settings):
    clock = Clock(NOW)
    app = create_app(settings, clock=clock)

    def client():
        return TestClient(app, follow_redirects=False)

    return SimpleNamespace(app=app, clock=clock, settings=settings, client=client)


def seed(settings, email, role="viewer", *, must_change=False, with_totp=False, active=True):
    """Crea un usuario directo en la base. Devuelve (id, secreto TOTP o None)."""
    conn = db.connect(settings.db_path)
    user_id, _ = users.create_user(
        conn, email, role, now=NOW, password=PASSWORD, must_change=must_change
    )
    secret = None
    if with_totp:
        secret = totp.new_secret()
        users.set_pending_totp(conn, user_id, totp.encrypt(secret, settings.secret_key))
        # enable_totp ahora es condicional (M4): el contador nuevo tiene que ser
        # estrictamente mayor al que la fila ya tenía (0 por defecto), o el UPDATE no
        # escribe nada. 1 alcanza: ningún código real usado en los tests cae tan
        # temprano como para chocar contra este valor de siembra.
        users.enable_totp(conn, user_id, 1)
    if not active:
        conn.execute("UPDATE users SET active = 0 WHERE id = ?", (user_id,))
    conn.close()
    return user_id, secret


def csrf_in(html):
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def login(client, email, password=PASSWORD):
    page = client.get("/login")
    return client.post(
        "/login", data={"email": email, "password": password, "csrf": csrf_in(page.text)}
    )


def login_admin(portal, email="jefa@ejemplo.com"):
    """Administradora con 2FA, con la sesión completa. Devuelve (cliente, secreto)."""
    _, secret = seed(portal.settings, email, "admin", with_totp=True)
    client = portal.client()
    assert login(client, email).headers["location"] == "/login/2fa"
    page = client.get("/login/2fa")
    code = pyotp.TOTP(secret).at(portal.clock())
    done = client.post("/login/2fa", data={"code": code, "csrf": csrf_in(page.text)})
    assert done.headers["location"] == "/"
    return client, secret


def post(client, path, page_path, **data):
    """POST con el token CSRF que trae la página page_path."""
    token = csrf_in(client.get(page_path).text)
    return client.post(path, data={**data, "csrf": token})


def audit_actions(settings):
    conn = db.connect(settings.db_path)
    rows = [row["action"] for row in conn.execute("SELECT action FROM audit ORDER BY id")]
    conn.close()
    return rows


def user_exists(settings, email):
    conn = db.connect(settings.db_path)
    row = users.get_by_email(conn, email)
    conn.close()
    return row is not None


# ---- sin sesión ------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["/", "/overlay", "/admin", "/admin/registro", "/cuenta/clave", "/cuenta/2fa", "/login/2fa"],
)
def test_anonymous_is_sent_to_login(portal, path):
    response = portal.client().get(path)
    assert (response.status_code, response.headers["location"]) == (303, "/login")


def test_public_endpoints(portal):
    client = portal.client()
    assert client.get("/healthz").text == "ok"
    assert "Disallow: /" in client.get("/robots.txt").text
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_every_response_carries_the_security_headers(portal):
    client = portal.client()
    for path in ("/login", "/healthz", "/static/portal.css", "/no-existe", "/"):
        response = client.get(path)
        for name, value in security.BASE_HEADERS.items():
            assert response.headers[name] == value, (path, name)
    assert client.get("/login").headers["content-security-policy"] == security.PORTAL_CSP


def test_pages_have_no_scripts_or_inline_styles(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    # /estudio es la única excepción (un solo <script type="module"> propio): su CSP y
    # su contenido tienen su propia cobertura en test_estudio.py.
    for path in ("/login", "/", "/cuenta/clave", "/cuenta/2fa"):
        html = client.get(path).text
        assert "<script" not in html and "style=" not in html, path


def test_unhandled_errors_show_a_generic_page(portal, capsys):
    @portal.app.get("/boom")
    def boom():
        raise RuntimeError("detalle interno secreto")

    response = TestClient(portal.app, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 500
    assert "detalle interno" not in response.text and "Traceback" not in response.text
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "unhandled_error" in capsys.readouterr().out


# ---- ingreso ---------------------------------------------------------------------


def test_viewer_logs_in_and_sees_the_overlay(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    response = login(client, "  ANA@ejemplo.com ")
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert client.get("/").status_code == 200
    overlay = client.get("/overlay?demo=1")
    assert overlay.status_code == 200 and 'id="sky"' in overlay.text
    policy = overlay.headers["content-security-policy"]
    assert "script-src 'sha256-" in policy and "unsafe-inline" not in policy
    assert "login_ok" in audit_actions(portal.settings)


def test_session_cookie_flags(portal, env):
    seed(portal.settings, "ana@ejemplo.com")
    cookie = login(portal.client(), "ana@ejemplo.com").headers["set-cookie"]
    assert cookie.startswith("dori_session=")
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Path=/" in cookie
    secure_app = create_app(load_settings({**env, "DORI_PORTAL_COOKIE_SECURE": "true"}))
    issued = TestClient(secure_app).get("/login").headers["set-cookie"]
    assert issued.startswith("__Host-dori_csrf=") and "Secure" in issued and "HttpOnly" in issued


def test_the_four_failures_are_indistinguishable(portal):
    seed(portal.settings, "ana@ejemplo.com")
    seed(portal.settings, "baja@ejemplo.com", active=False)
    locked_id, _ = seed(portal.settings, "bloqueada@ejemplo.com")
    conn = db.connect(portal.settings.db_path)
    conn.execute("UPDATE users SET locked_until = ? WHERE id = ?", (NOW + 600, locked_id))
    conn.close()
    attempts = [
        ("nadie@ejemplo.com", PASSWORD),
        ("ana@ejemplo.com", "clave equivocada larga"),
        ("baja@ejemplo.com", PASSWORD),
        ("bloqueada@ejemplo.com", PASSWORD),
    ]
    seen = set()
    for email, password in attempts:
        response = login(portal.client(), email, password)
        assert response.status_code == 401 and "set-cookie" not in response.headers
        assert BAD_LOGIN in response.text
        seen.add(re.sub(r'value="[^"]+"', 'value=""', response.text))
    assert len(seen) == 1


def test_login_needs_the_csrf_token(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    client.get("/login")
    for token in ("", "inventado"):
        response = client.post(
            "/login", data={"email": "ana@ejemplo.com", "password": PASSWORD, "csrf": token}
        )
        assert response.status_code == 403
    assert "csrf_rejected" in audit_actions(portal.settings)


def test_account_locks_after_the_threshold_and_reopens(portal):
    seed(portal.settings, "ana@ejemplo.com")
    for _ in range(portal.settings.lock_threshold):
        assert (
            login(portal.client(), "ana@ejemplo.com", "clave equivocada larga").status_code == 401
        )
    assert login(portal.client(), "ana@ejemplo.com").status_code == 401
    portal.clock.moment += portal.settings.lock_s
    assert login(portal.client(), "ana@ejemplo.com").status_code == 303


def test_ip_limit(portal):
    client = portal.client()
    for _ in range(portal.settings.ip_max_attempts):
        assert login(client, "nadie@ejemplo.com").status_code == 401
    assert login(client, "nadie@ejemplo.com").status_code == 429
    assert "login_ip_blocked" in audit_actions(portal.settings)


def test_ip_blocked_is_audited_once_per_window_not_once_per_attempt(portal):
    # M6: con la IP ya bloqueada, un anónimo puede seguir mandando intentos para
    # siempre. Si cada uno escribiera su propia fila de auditoría, la haría crecer sin
    # tope. Solo la transición a bloqueado (el primer 429) cuenta.
    client = portal.client()
    for _ in range(portal.settings.ip_max_attempts):
        login(client, "nadie@ejemplo.com")
    for _ in range(5):
        assert login(client, "nadie@ejemplo.com").status_code == 429
    assert audit_actions(portal.settings).count("login_ip_blocked") == 1


def test_blocked_ip_login_page_restores_a_missing_csrf_cookie(portal):
    # M7: si la cookie CSRF falta (nunca se visitó GET /login antes de saturar el
    # límite por IP), la página de error se re-renderizaba con el campo vacío y sin
    # volver a fijar la cookie: el próximo POST caía en un 403 sin salida. Esta vez
    # tiene que salir con una cookie válida y el campo del formulario ya cargado con
    # ese mismo valor.
    client = portal.client()
    data = {"email": "nadie@ejemplo.com", "password": PASSWORD, "csrf": ""}
    for _ in range(portal.settings.ip_max_attempts):
        client.post("/login", data=data)
    blocked = client.post("/login", data=data)
    assert blocked.status_code == 429
    assert "set-cookie" in blocked.headers
    cookie = re.search(r"dori_csrf=([^;]+)", blocked.headers["set-cookie"]).group(1)
    assert cookie and cookie == csrf_in(blocked.text)


def test_x_real_ip_is_what_counts(portal):
    client = portal.client()
    page = client.get("/login")
    data = {"email": "nadie@ejemplo.com", "password": PASSWORD, "csrf": csrf_in(page.text)}
    for _ in range(portal.settings.ip_max_attempts):
        client.post("/login", data=data, headers={"X-Real-IP": "203.0.113.7"})
    assert client.post("/login", data=data, headers={"X-Real-IP": "203.0.113.7"}).status_code == 429
    assert client.post("/login", data=data, headers={"X-Real-IP": "203.0.113.8"}).status_code == 401


def test_idle_sessions_expire(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    portal.clock.moment += portal.settings.session_idle_s
    assert client.get("/").headers["location"] == "/login"


def test_logout_kills_the_session(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    stolen = client.cookies.get("dori_session")
    assert post(client, "/logout", "/").headers["location"] == "/login"
    thief = portal.client()
    thief.cookies.set("dori_session", stolen)
    assert thief.get("/").headers["location"] == "/login"


def test_session_posts_need_the_session_csrf(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    assert client.post("/logout", data={"csrf": "inventado"}).status_code == 403
    assert client.get("/").status_code == 200
    assert "csrf_rejected" in audit_actions(portal.settings)


# ---- contraseña ------------------------------------------------------------------


def test_temp_password_must_be_changed_first(portal):
    seed(portal.settings, "ana@ejemplo.com", must_change=True)
    client = portal.client()
    login(client, "ana@ejemplo.com")
    for path in ("/", "/overlay", "/cuenta/2fa"):
        assert client.get(path).headers["location"] == "/cuenta/clave"
    before = client.cookies.get("dori_session")
    new = "otra clave nueva bien larga"
    done = post(client, "/cuenta/clave", "/cuenta/clave", current=PASSWORD, new=new, repeat=new)
    assert done.headers["location"] == "/"
    assert client.cookies.get("dori_session") != before
    assert client.get("/").status_code == 200
    assert login(portal.client(), "ana@ejemplo.com", PASSWORD).status_code == 401
    assert login(portal.client(), "ana@ejemplo.com", new).status_code == 303


@pytest.mark.parametrize(
    ("current", "new", "repeat", "fragment"),
    [
        (
            "clave equivocada larga",
            "otra clave nueva bien larga",
            "otra clave nueva bien larga",
            "actual",
        ),
        (PASSWORD, "corta", "corta", "al menos 12"),
        (PASSWORD, "otra clave nueva bien larga", "no coincide para nada", "no coinciden"),
        (PASSWORD, PASSWORD, PASSWORD, "distinta"),
        (PASSWORD, "soy ana y esta es larga", "soy ana y esta es larga", "correo"),
    ],
)
def test_password_change_rejections(portal, current, new, repeat, fragment):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    response = post(
        client, "/cuenta/clave", "/cuenta/clave", current=current, new=new, repeat=repeat
    )
    assert response.status_code == 400 and fragment in response.text
    assert login(portal.client(), "ana@ejemplo.com").status_code == 303


def test_a_password_longer_than_the_policy_never_reaches_the_hasher(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    huge = "z" * 2000
    response = post(
        client, "/cuenta/clave", "/cuenta/clave", current=PASSWORD, new=huge, repeat=huge
    )
    assert response.status_code == 400 and "más de 128" in response.text
    assert login(portal.client(), "ana@ejemplo.com").status_code == 303


def test_changing_the_password_closes_the_other_sessions(portal):
    seed(portal.settings, "ana@ejemplo.com")
    here, elsewhere = portal.client(), portal.client()
    login(here, "ana@ejemplo.com")
    login(elsewhere, "ana@ejemplo.com")
    new = "otra clave nueva bien larga"
    post(here, "/cuenta/clave", "/cuenta/clave", current=PASSWORD, new=new, repeat=new)
    assert here.get("/").status_code == 200
    assert elsewhere.get("/").headers["location"] == "/login"


# ---- segundo factor --------------------------------------------------------------


def test_admin_is_not_forced_to_enrol_when_2fa_is_optional(env):
    settings = load_settings({**env, "DORI_PORTAL_REQUIRE_2FA": "false"})
    app = create_app(settings, clock=Clock(NOW))  # create_app migra la base
    seed(settings, "jefa@ejemplo.com", "admin")
    client = TestClient(app, follow_redirects=False)
    login(client, "jefa@ejemplo.com")
    assert client.get("/").status_code == 200
    assert client.get("/admin").status_code == 200
    # Y a quien ya lo tenía activado tampoco se le pide el código al ingresar.
    seed(settings, "ana@ejemplo.com", "admin", with_totp=True)
    other = TestClient(app, follow_redirects=False)
    assert login(other, "ana@ejemplo.com").headers["location"] == "/"
    assert other.get("/admin").status_code == 200


def test_admin_without_2fa_is_forced_to_enrol(portal):
    seed(portal.settings, "jefa@ejemplo.com", "admin")
    client = portal.client()
    login(client, "jefa@ejemplo.com")
    for path in ("/", "/admin", "/overlay"):
        assert client.get(path).headers["location"] == "/cuenta/2fa"
    page = client.get("/cuenta/2fa")
    secret = re.search(r"<code>([A-Z2-7]{32})</code>", page.text).group(1)
    assert "<svg" in page.text
    assert client.get("/cuenta/2fa").text.count(secret) == 1  # el secreto pendiente no cambia

    bad = client.post("/cuenta/2fa", data={"code": "000000", "csrf": csrf_in(page.text)})
    assert bad.status_code == 400

    code = pyotp.TOTP(secret).at(portal.clock())
    done = client.post("/cuenta/2fa", data={"code": code, "csrf": csrf_in(page.text)})
    assert done.status_code == 200
    codes = re.findall(rf"<code>({RECOVERY_CODE})</code>", done.text)
    assert len(codes) == 8
    assert client.get("/admin").status_code == 200

    conn = db.connect(portal.settings.db_path)
    stored = conn.execute("SELECT totp_secret_enc FROM users").fetchone()[0]
    conn.close()
    assert secret not in stored


def test_enrolment_discards_a_secret_it_cannot_decrypt(portal):
    user_id, _ = seed(portal.settings, "jefa@ejemplo.com", "admin")
    conn = db.connect(portal.settings.db_path)
    users.set_pending_totp(conn, user_id, "esto-no-es-un-token-de-fernet")
    conn.close()
    client = portal.client()
    login(client, "jefa@ejemplo.com")
    page = client.get("/cuenta/2fa")
    assert page.status_code == 200
    secret = re.search(r"<code>([A-Z2-7]{32})</code>", page.text).group(1)

    code = pyotp.TOTP(secret).at(portal.clock())
    done = client.post("/cuenta/2fa", data={"code": code, "csrf": csrf_in(page.text)})
    assert done.status_code == 200
    conn = db.connect(portal.settings.db_path)
    stored = conn.execute("SELECT totp_secret_enc FROM users WHERE id = ?", (user_id,)).fetchone()[
        0
    ]
    conn.close()
    assert totp.decrypt(stored, portal.settings.secret_key) == secret


def test_a_secret_that_cannot_be_decrypted_is_just_a_failed_code(portal):
    user_id, _ = seed(portal.settings, "jefa@ejemplo.com", "admin", with_totp=True)
    conn = db.connect(portal.settings.db_path)
    conn.execute("UPDATE users SET totp_secret_enc = ? WHERE id = ?", ("clave-rotada", user_id))
    codes = totp.generate_recovery_codes()
    totp.store_recovery_codes(conn, user_id, codes)
    conn.close()
    client = portal.client()
    login(client, "jefa@ejemplo.com")
    assert post(client, "/login/2fa", "/login/2fa", code="000000").status_code == 401
    assert post(client, "/login/2fa", "/login/2fa", code=codes[0]).headers["location"] == "/"


def test_login_with_second_factor(portal):
    _, secret = seed(portal.settings, "jefa@ejemplo.com", "admin", with_totp=True)
    client = portal.client()
    assert login(client, "jefa@ejemplo.com").headers["location"] == "/login/2fa"
    half = client.cookies.get("dori_session")
    for path in ("/", "/admin", "/overlay", "/cuenta/clave", "/cuenta/2fa"):
        assert client.get(path).headers["location"] == "/login/2fa"

    page = client.get("/login/2fa")
    wrong = client.post("/login/2fa", data={"code": "000000", "csrf": csrf_in(page.text)})
    assert wrong.status_code == 401

    code = pyotp.TOTP(secret).at(portal.clock())
    done = client.post("/login/2fa", data={"code": code, "csrf": csrf_in(page.text)})
    assert done.headers["location"] == "/"
    assert client.cookies.get("dori_session") != half  # rotación al pasar el 2FA
    assert client.get("/admin").status_code == 200

    # El mismo código no sirve para un segundo ingreso.
    other = portal.client()
    login(other, "jefa@ejemplo.com")
    again = post(other, "/login/2fa", "/login/2fa", code=code)
    assert again.status_code == 401
    assert {"login_password_ok", "mfa_ok", "mfa_fail"} <= set(audit_actions(portal.settings))


def test_second_factor_failures_lock_the_account(portal):
    seed(portal.settings, "jefa@ejemplo.com", "admin", with_totp=True)
    client = portal.client()
    login(client, "jefa@ejemplo.com")
    page = client.get("/login/2fa")
    data = {"code": "000000", "csrf": csrf_in(page.text)}
    for _ in range(portal.settings.lock_threshold - 1):
        assert client.post("/login/2fa", data=data).status_code == 401
    locked = client.post("/login/2fa", data=data)
    assert locked.headers["location"] == "/login"
    # La sesión se revoca a mitad de camino, pero la cookie tiene que borrarse en la
    # misma respuesta: si queda, el navegador la sigue mandando (hallazgo, minor b).
    assert client.cookies.get("dori_session") is None
    assert client.get("/login/2fa").headers["location"] == "/login"
    assert login(portal.client(), "jefa@ejemplo.com").status_code == 401


def test_recovery_code_works_once(portal):
    user_id, _ = seed(portal.settings, "jefa@ejemplo.com", "admin", with_totp=True)
    conn = db.connect(portal.settings.db_path)
    codes = totp.generate_recovery_codes()
    totp.store_recovery_codes(conn, user_id, codes)
    conn.close()
    first = portal.client()
    login(first, "jefa@ejemplo.com")
    assert post(first, "/login/2fa", "/login/2fa", code=codes[0]).headers["location"] == "/"
    second = portal.client()
    login(second, "jefa@ejemplo.com")
    assert post(second, "/login/2fa", "/login/2fa", code=codes[0]).status_code == 401


def test_regenerating_recovery_codes_needs_a_code(portal):
    client, secret = login_admin(portal)
    assert post(client, "/cuenta/2fa/codigos", "/cuenta/2fa", code="000000").status_code == 400
    portal.clock.moment += 30
    code = pyotp.TOTP(secret).at(portal.clock())
    done = post(client, "/cuenta/2fa/codigos", "/cuenta/2fa", code=code)
    assert len(re.findall(rf"<code>{RECOVERY_CODE}</code>", done.text)) == 8


def test_regenerating_recovery_codes_is_atomic_with_the_counter_update(portal, monkeypatch):
    # M5: set_totp_counter y store_recovery_codes tienen que ir en la misma transacción
    # (mismo arreglo que ya tiene totp_activate). Si guardar los códigos nuevos falla a
    # mitad de camino, el contador TOTP no puede quedar avanzado sin códigos nuevos que
    # lo respalden — eso dejaría el código ya usado sin que los códigos de recuperación
    # cambiaran.
    _, secret = seed(portal.settings, "jefa@ejemplo.com", "admin", with_totp=True)
    client = TestClient(portal.app, follow_redirects=False, raise_server_exceptions=False)
    login(client, "jefa@ejemplo.com")
    page = client.get("/login/2fa")
    code = pyotp.TOTP(secret).at(portal.clock())
    client.post("/login/2fa", data={"code": code, "csrf": csrf_in(page.text)})

    conn = db.connect(portal.settings.db_path)
    user_id = users.get_by_email(conn, "jefa@ejemplo.com")["id"]
    before = users.get_by_id(conn, user_id)["totp_last_counter"]
    conn.close()

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(totp, "store_recovery_codes", boom)
    portal.clock.moment += 30
    next_code = pyotp.TOTP(secret).at(portal.clock())
    response = post(client, "/cuenta/2fa/codigos", "/cuenta/2fa", code=next_code)
    assert response.status_code == 500

    conn = db.connect(portal.settings.db_path)
    after = users.get_by_id(conn, user_id)["totp_last_counter"]
    conn.close()
    assert after == before


# ---- administración --------------------------------------------------------------


def test_viewers_cannot_reach_the_admin_area(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    assert client.get("/admin").status_code == 403
    assert client.get("/admin/registro").status_code == 403
    created = post(client, "/admin/usuarios", "/", email="x@ejemplo.com", role="admin")
    assert created.status_code == 403
    assert post(client, "/admin/usuarios/1/desactivar", "/").status_code == 403


def test_admin_creates_a_user_and_the_temp_password_is_shown_once(portal, capsys):
    client, _ = login_admin(portal)
    created = post(client, "/admin/usuarios", "/admin", email="Nueva@Ejemplo.com", role="viewer")
    assert created.status_code == 200 and "nueva@ejemplo.com" in created.text
    temp = re.search(r'class="secret"><code>([^<]+)</code>', created.text).group(1)
    assert len(temp) == 20
    assert temp not in client.get("/admin").text

    newcomer = portal.client()
    assert login(newcomer, "nueva@ejemplo.com", temp).headers["location"] == "/"
    assert newcomer.get("/").headers["location"] == "/cuenta/clave"

    conn = db.connect(portal.settings.db_path)
    dump = " ".join(str(tuple(row)) for row in conn.execute("SELECT * FROM audit"))
    conn.close()
    logs = capsys.readouterr().out
    for secret_value in (temp, PASSWORD):
        assert secret_value not in dump and secret_value not in logs
    assert "user_created" in dump


def test_admin_create_rejections(portal):
    client, _ = login_admin(portal)
    for email, role, fragment in (
        ("sin-arroba", "viewer", "correo"),
        ("jefa@ejemplo.com", "viewer", "existe"),
        ("x@ejemplo.com", "root", "rol"),
    ):
        response = post(client, "/admin/usuarios", "/admin", email=email, role=role)
        assert response.status_code == 400 and fragment in response.text


def test_deactivating_a_user_cuts_the_session_at_once(portal):
    user_id, _ = seed(portal.settings, "ana@ejemplo.com")
    viewer = portal.client()
    login(viewer, "ana@ejemplo.com")
    assert viewer.get("/").status_code == 200
    admin, _ = login_admin(portal)
    done = post(admin, f"/admin/usuarios/{user_id}/desactivar", "/admin")
    assert done.headers["location"] == "/admin"
    assert viewer.get("/").headers["location"] == "/login"
    assert login(portal.client(), "ana@ejemplo.com").status_code == 401
    post(admin, f"/admin/usuarios/{user_id}/activar", "/admin")
    assert login(portal.client(), "ana@ejemplo.com").status_code == 303


def test_admin_actions(portal):
    user_id, _ = seed(portal.settings, "ana@ejemplo.com")
    admin, _ = login_admin(portal)
    assert post(admin, f"/admin/usuarios/{user_id}/rol", "/admin", role="admin").status_code == 303
    reset = post(admin, f"/admin/usuarios/{user_id}/reset-clave", "/admin")
    temp = re.search(r'class="secret"><code>([^<]+)</code>', reset.text).group(1)
    assert login(portal.client(), "ana@ejemplo.com", temp).status_code == 303
    assert post(admin, f"/admin/usuarios/{user_id}/reset-2fa", "/admin").status_code == 303
    assert post(admin, f"/admin/usuarios/{user_id}/cerrar-sesiones", "/admin").status_code == 303
    assert post(admin, f"/admin/usuarios/{user_id}/inventada", "/admin").status_code == 404
    assert post(admin, "/admin/usuarios/999/activar", "/admin").status_code == 404
    expected = {"admin_rol", "admin_reset-clave", "admin_reset-2fa", "admin_cerrar-sesiones"}
    assert expected <= set(audit_actions(portal.settings))


def test_admin_cannot_remove_themselves(portal):
    admin, _ = login_admin(portal)
    conn = db.connect(portal.settings.db_path)
    own_id = users.get_by_email(conn, "jefa@ejemplo.com")["id"]
    conn.close()
    for action in ("desactivar", "rol", "reset-clave", "reset-2fa"):
        response = post(admin, f"/admin/usuarios/{own_id}/{action}", "/admin", role="viewer")
        assert response.status_code == 400 and "propia cuenta" in response.text
    assert admin.get("/admin").status_code == 200


def test_audit_page_lists_and_paginates(portal):
    admin, _ = login_admin(portal)
    for index in range(60):
        post(admin, "/admin/usuarios", "/admin", email=f"u{index}@ejemplo.com", role="viewer")
    first = admin.get("/admin/registro")
    assert first.status_code == 200 and "user_created" in first.text
    assert "Página 1 de 2" in first.text
    assert "Página 2 de 2" in admin.get("/admin/registro?pagina=2").text
    assert admin.get("/admin/registro?pagina=-3").status_code == 200


# ---- ronda de arreglo 1 (hallazgos de la revisión) --------------------------------


def test_secure_cookie_is_deleted_with_the_right_attributes(portal, env):
    # __Host- exige Secure y Path=/ en el propio Set-Cookie que la borra, o el
    # navegador no la borra: logout (y cualquier otro borrado) tiene que salir con los
    # mismos atributos con los que se creó.
    secure_settings = load_settings({**env, "DORI_PORTAL_COOKIE_SECURE": "true"})
    secure_app = create_app(secure_settings, clock=portal.clock)
    seed(secure_settings, "ana@ejemplo.com")
    # base_url https: una cookie Secure no la guarda el cliente sobre una conexión http,
    # y el login (POST) necesita que el CSRF de la cookie de la página anterior siga ahí.
    client = TestClient(secure_app, base_url="https://testserver", follow_redirects=False)
    issued = login(client, "ana@ejemplo.com").headers["set-cookie"]
    assert issued.startswith("__Host-dori_session=")
    assert all(flag in issued for flag in ("Secure", "HttpOnly", "SameSite=lax", "Path=/"))

    deleted = post(client, "/logout", "/").headers["set-cookie"]
    assert deleted.startswith("__Host-dori_session=")
    assert all(flag in deleted for flag in ("Secure", "HttpOnly", "SameSite=lax", "Path=/"))


def test_account_password_route_is_blocked_once_2fa_enrolment_is_pending(portal):
    # Ruling del hallazgo 2: /cuenta/clave se permite si el paso pendiente es None o
    # justo ese; con cualquier otro paso pendiente (acá, el alta de 2FA de admin) tiene
    # que redirigir, no dejar pasar.
    seed(portal.settings, "jefa@ejemplo.com", "admin", must_change=True)
    client = portal.client()
    login(client, "jefa@ejemplo.com")
    assert client.get("/cuenta/clave").status_code == 200  # el paso pendiente es justo este

    new = "otra clave nueva bien larga"
    done = post(client, "/cuenta/clave", "/cuenta/clave", current=PASSWORD, new=new, repeat=new)
    assert done.headers["location"] == "/cuenta/2fa"  # ahora falta el alta de 2FA

    assert client.get("/cuenta/clave").headers["location"] == "/cuenta/2fa"
    blocked = post(client, "/cuenta/clave", "/cuenta/2fa", current=new, new=new, repeat=new)
    assert blocked.headers["location"] == "/cuenta/2fa"
    # Y no se ejecutó nada: la contraseña sigue siendo la del primer cambio (sin 2FA
    # activado todavía, el ingreso va directo a "/").
    assert login(portal.client(), "jefa@ejemplo.com", new).status_code == 303


def test_admin_registro_with_an_out_of_range_page_never_500s(portal):
    admin, _ = login_admin(portal)
    huge = admin.get("/admin/registro?pagina=99999999999999999999")
    assert huge.status_code == 200
    negative_huge = admin.get("/admin/registro?pagina=-99999999999999999999")
    assert negative_huge.status_code == 200


def test_admin_action_with_an_out_of_range_user_id_is_404_not_500(portal):
    admin, _ = login_admin(portal)
    response = post(admin, "/admin/usuarios/99999999999999999999/rol", "/admin", role="admin")
    assert response.status_code == 404


def test_bad_query_params_render_the_generic_error_page(portal):
    response = portal.client().get("/admin/registro?pagina=abc")
    assert response.status_code == 400
    assert "abc" not in response.text
    assert "<html" in response.text.lower()
    for name, value in security.BASE_HEADERS.items():
        assert response.headers[name] == value


def test_login_pending_session_cannot_post_to_protected_routes(portal):
    seed(portal.settings, "jefa@ejemplo.com", "admin", with_totp=True)
    client = portal.client()
    login(client, "jefa@ejemplo.com")
    created = post(client, "/admin/usuarios", "/login/2fa", email="x@ejemplo.com", role="admin")
    assert created.headers["location"] == "/login/2fa"
    codes = post(client, "/cuenta/2fa/codigos", "/login/2fa", code="000000")
    assert codes.headers["location"] == "/login/2fa"
    assert not user_exists(portal.settings, "x@ejemplo.com")
    assert "user_created" not in audit_actions(portal.settings)
    assert "recovery_codes_regenerated" not in audit_actions(portal.settings)


def test_temp_password_pending_session_cannot_post_to_protected_routes(portal):
    seed(portal.settings, "ana@ejemplo.com", must_change=True)
    client = portal.client()
    login(client, "ana@ejemplo.com")
    created = post(client, "/admin/usuarios", "/cuenta/clave", email="x@ejemplo.com", role="admin")
    assert created.headers["location"] == "/cuenta/clave"
    codes = post(client, "/cuenta/2fa/codigos", "/cuenta/clave", code="000000")
    assert codes.headers["location"] == "/cuenta/clave"
    assert not user_exists(portal.settings, "x@ejemplo.com")
    assert "user_created" not in audit_actions(portal.settings)
    assert "recovery_codes_regenerated" not in audit_actions(portal.settings)


def test_admin_without_2fa_pending_session_cannot_post_to_protected_routes(portal):
    seed(portal.settings, "jefa@ejemplo.com", "admin")
    client = portal.client()
    login(client, "jefa@ejemplo.com")
    created = post(client, "/admin/usuarios", "/cuenta/2fa", email="x@ejemplo.com", role="admin")
    assert created.headers["location"] == "/cuenta/2fa"
    codes = post(client, "/cuenta/2fa/codigos", "/cuenta/2fa", code="000000")
    assert codes.headers["location"] == "/cuenta/2fa"
    assert not user_exists(portal.settings, "x@ejemplo.com")
    assert "user_created" not in audit_actions(portal.settings)
    assert "recovery_codes_regenerated" not in audit_actions(portal.settings)


def test_changing_a_role_revokes_the_targets_live_sessions(portal):
    user_id, _ = seed(portal.settings, "ana@ejemplo.com")
    viewer = portal.client()
    login(viewer, "ana@ejemplo.com")
    assert viewer.get("/").status_code == 200
    admin, _ = login_admin(portal)
    done = post(admin, f"/admin/usuarios/{user_id}/rol", "/admin", role="admin")
    assert done.status_code == 303
    assert viewer.get("/").headers["location"] == "/login"


def test_closing_own_sessions_from_the_panel_keeps_the_current_one(portal):
    admin, _ = login_admin(portal)
    conn = db.connect(portal.settings.db_path)
    own_id = users.get_by_email(conn, "jefa@ejemplo.com")["id"]
    conn.close()
    done = post(admin, f"/admin/usuarios/{own_id}/cerrar-sesiones", "/admin")
    assert done.status_code == 303
    # La propia sesión sigue viva: no se autoexpulsó.
    assert admin.get("/admin").status_code == 200


def test_totp_activation_is_all_or_nothing(portal, monkeypatch):
    seed(portal.settings, "jefa@ejemplo.com", "admin")
    client = TestClient(portal.app, follow_redirects=False, raise_server_exceptions=False)
    login(client, "jefa@ejemplo.com")
    page = client.get("/cuenta/2fa")
    secret = re.search(r"<code>([A-Z2-7]{32})</code>", page.text).group(1)
    code = pyotp.TOTP(secret).at(portal.clock())

    def boom(*args, **kwargs):
        raise RuntimeError("fallo simulado a mitad de la transacción")

    monkeypatch.setattr(sessions, "rotate", boom)
    response = client.post("/cuenta/2fa", data={"code": code, "csrf": csrf_in(page.text)})
    assert response.status_code == 500

    conn = db.connect(portal.settings.db_path)
    row = conn.execute("SELECT totp_enabled FROM users WHERE email = 'jefa@ejemplo.com'").fetchone()
    codes_stored = conn.execute("SELECT COUNT(*) FROM recovery_codes").fetchone()[0]
    conn.close()
    assert row["totp_enabled"] == 0
    assert codes_stored == 0


def test_csrf_failures_count_against_the_ip_limit(portal):
    client = portal.client()
    client.get("/login")
    for _ in range(portal.settings.ip_max_attempts):
        response = client.post(
            "/login",
            data={"email": "nadie@ejemplo.com", "password": PASSWORD, "csrf": "inventado"},
        )
        assert response.status_code == 403
    blocked = login(client, "nadie@ejemplo.com")
    assert blocked.status_code == 429
    assert "login_ip_blocked" in audit_actions(portal.settings)


def test_home_page_title_is_specific(portal):
    seed(portal.settings, "ana@ejemplo.com")
    client = portal.client()
    login(client, "ana@ejemplo.com")
    assert "<title>DORI — inicio</title>" in client.get("/").text
