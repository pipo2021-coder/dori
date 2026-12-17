"""Rutas del portal. Acá no hay reglas de negocio: se delegan en los módulos."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from cryptography.fernet import InvalidToken
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from dori_portal import (
    audit,
    db,
    estudio,
    jsonlog,
    passwords,
    security,
    sessions,
    throttle,
    totp,
    users,
)
from dori_portal.agent import programs
from dori_portal.agent.config import EstudioConfigError, load_estudio_settings
from dori_portal.agent.tools import registry
from dori_portal.config import Settings, load_settings

_BASE = Path(__file__).parent
_AUDIT_PAGE = 50
_MAX_PASSWORD_INPUT = 256  # más que esto ni se le pasa a argon2
# Reexportadas desde db.py (I3): estudio.py las usa igual para turn_id, sin tener que
# importar este módulo.
_SQLITE_INT_MIN = db.SQLITE_INT_MIN
_SQLITE_INT_MAX = db.SQLITE_INT_MAX

BAD_LOGIN = "Correo o contraseña incorrectos."
TOO_MANY = "Demasiados intentos. Vuelve a intentarlo en unos minutos."
BAD_CODE = "El código no es válido."
ROLE_LABELS = {"admin": "Administrador", "viewer": "Espectador"}


def _is_estudio_api(request: Request) -> bool:
    # Solo el contrato JSON (/estudio/turnos*), nunca /estudio en sí: esa es la página,
    # y sus errores (por ejemplo, un 403 de rol) siguen siendo error.html.
    return request.url.path.startswith("/estudio/")


class Redirect(Exception):
    def __init__(self, path: str) -> None:
        self.path = path


@dataclass
class Auth:
    session: object
    user: object


def build() -> FastAPI:
    return create_app(load_settings())


def create_app(
    settings: Settings, clock=time.time, *, post=None, get=None, estudio_env=None
) -> FastAPI:
    # C1: acota cuántos hash_password/verify_password (argon2id, ~64 MiB cada uno)
    # corren a la vez. Se configura acá, una sola vez al armar la app, no en cada
    # request.
    passwords.configure_concurrency(settings.hash_concurrency)
    post = httpx.post if post is None else post
    get = httpx.get if get is None else get
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(_BASE / "templates"))
    templates.env.filters["epoch"] = lambda value: jsonlog.formatEpoch(value) if value else "nunca"
    app.mount("/static", StaticFiles(directory=str(_BASE / "static")), name="static")

    overlay_html = Path(settings.overlay_path).read_text(encoding="utf-8")
    overlay_policy = security.overlay_csp(overlay_html)

    boot = db.connect(settings.db_path)
    db.migrate(boot)
    sessions.purge_expired(boot, now=int(clock()), settings=settings)
    boot.close()

    # ---- utilidades -------------------------------------------------------------

    def now() -> int:
        return int(clock())

    def today() -> str:
        # Important 1: en la zona del estudio (DORI_TIMEZONE), no en UTC — a las 20:00
        # en La Paz (UTC-4) ya es "mañana" en UTC, y buscar_web armaría su instrucción
        # de "hoy es <fecha>" con el día equivocado. estudio_settings se resuelve
        # recién más abajo en esta misma función (closure, se referencia por nombre;
        # today() solo se llama a través de deps.today() en rutas de /estudio ya
        # protegidas por require_configured(), así que acá nunca es None).
        return (
            datetime.fromtimestamp(now(), tz=ZoneInfo(estudio_settings.timezone)).date().isoformat()
        )

    def get_conn():
        conn = db.connect(settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    # El objeto Depends se arma una sola vez y se reusa como valor por omisión: llamarlo
    # dentro de cada firma sería una llamada en un argumento por defecto (ruff B008).
    conn_dep = Depends(get_conn)

    def client_ip(request: Request) -> str:
        # El puerto del contenedor solo se publica en el loopback del host: la única
        # entrada es nginx, que fija X-Real-IP. Por eso se puede confiar en la cabecera.
        forwarded = request.headers.get("x-real-ip")
        return (forwarded or (request.client.host if request.client else ""))[:64]

    def render(request, name, context=None, status=200, auth=None):
        data = {"auth": auth, "role_labels": ROLE_LABELS, **(context or {})}
        return templates.TemplateResponse(request, name, data, status_code=status)

    def go(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    def set_session_cookie(response, token: str) -> None:
        response.set_cookie(
            settings.session_cookie,
            token,
            max_age=settings.session_absolute_s,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
            path="/",
        )

    def clear_session_cookie(response) -> None:
        # Con cookie_secure=true el nombre lleva el prefijo __Host-, que el navegador
        # solo acepta borrar si el Set-Cookie trae los mismos atributos con los que se
        # creó (Secure, Path=/): un delete_cookie sin ellos no borra nada.
        response.delete_cookie(
            settings.session_cookie,
            httponly=True,
            secure=settings.cookie_secure,
            samesite="lax",
            path="/",
        )

    # Cabeceras de BASE_HEADERS que una ruta puede fijar antes de que apply_headers
    # corra, y que por lo tanto no hay que pisar — incluye Permissions-Policy (C1,
    # /estudio necesita microphone=(self)) y X-Frame-Options (hallazgo importante 3,
    # ronda 1: /overlay necesita SAMEORIGIN en vez de DENY para poder embeberse en
    # /estudio; sin este chequeo, security_headers, el middleware que llama a
    # apply_headers en cada respuesta, lo pisaba con DENY sin que nadie se enterara
    # hasta que un navegador que no mira frame-ancestors rechazaba el iframe igual).
    _OVERRIDABLE_HEADERS = {"Permissions-Policy", "X-Frame-Options"}

    def apply_headers(response) -> None:
        for name, value in security.BASE_HEADERS.items():
            if name in _OVERRIDABLE_HEADERS and name.lower() in response.headers:
                continue
            response.headers[name] = value
        if "content-security-policy" not in response.headers:
            response.headers["Content-Security-Policy"] = security.PORTAL_CSP

    # ---- quién es y qué le falta ------------------------------------------------

    def load_auth(conn, token) -> Auth | None:
        row = sessions.lookup(conn, token, now=now(), settings=settings)
        if row is None:
            return None
        user = users.get_by_id(conn, row["user_id"])
        if user is None or not user["active"]:
            sessions.revoke(conn, row["id"])
            return None
        return Auth(row, user)

    def authenticate(request: Request, conn) -> Auth:
        auth = load_auth(conn, request.cookies.get(settings.session_cookie))
        if auth is None:
            raise Redirect("/login")
        return auth

    def pending_step(auth: Auth) -> str | None:
        # Con DORI_PORTAL_REQUIRE_2FA=false el segundo factor queda apagado del todo: no
        # se pide al ingresar aunque el usuario lo tenga activado, ni se obliga al admin.
        if settings.require_2fa and auth.user["totp_enabled"] and not auth.session["mfa_passed"]:
            return "/login/2fa"
        if auth.user["must_change_password"]:
            return "/cuenta/clave"
        if settings.require_2fa and auth.user["role"] == "admin" and not auth.user["totp_enabled"]:
            return "/cuenta/2fa"
        return None

    def require_step(request: Request, conn, path: str) -> Auth:
        """Sesión completa, o justo en el paso pendiente que esta ruta resuelve. Cualquier
        otro paso pendiente redirige a él: una sesión a medias solo puede ver la pantalla
        que le falta resolver (y cerrar sesión)."""
        auth = authenticate(request, conn)
        step = pending_step(auth)
        if step not in (None, path):
            raise Redirect(step)
        return auth

    def require_full(request: Request, conn) -> Auth:
        auth = authenticate(request, conn)
        step = pending_step(auth)
        if step:
            raise Redirect(step)
        return auth

    def require_admin(request: Request, conn) -> Auth:
        auth = require_full(request, conn)
        if auth.user["role"] != "admin":
            raise HTTPException(status_code=403)
        return auth

    def check_csrf(request: Request, conn, auth: Auth, provided: str) -> None:
        if not security.csrf_ok(auth.session["csrf_token"], provided):
            audit.record(
                conn,
                now=now(),
                action="csrf_rejected",
                actor_email=auth.user["email"],
                ip=client_ip(request),
                detail=request.url.path,
            )
            raise HTTPException(status_code=403)

    def read_secret(user) -> str | None:
        """El secreto TOTP en claro, o None si no se puede descifrar: si se rotó la clave
        del portal o el dato se corrompió, el guardado deja de servir, pero eso no puede
        voltear la aplicación. Quien llama lo trata como "no hay segundo factor por app":
        quedan los códigos de recuperación y el reseteo del 2FA."""
        stored = user["totp_secret_enc"]
        if not stored:
            return None
        try:
            return totp.decrypt(stored, settings.secret_key)
        except (InvalidToken, TypeError, ValueError):
            jsonlog.log("totp_secret_unreadable", ts=now(), user=user["id"])
            return None

    def second_factor_ok(conn, user, code: str, moment: int) -> bool:
        secret = read_secret(user)
        if secret is not None:
            counter = totp.verify_code(
                secret, code, now=moment, last_counter=user["totp_last_counter"]
            )
            if counter is not None:
                # set_totp_counter es condicional: si otro request concurrente ya
                # reclamó este mismo contador (mismo código, misma carrera), acá
                # devuelve False en vez de aceptar el código una segunda vez (M4).
                return users.set_totp_counter(conn, user["id"], counter)
        return totp.use_recovery_code(conn, user["id"], code, now=moment)

    # ---- errores y cabeceras ----------------------------------------------------

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        apply_headers(response)
        return response

    @app.exception_handler(Redirect)
    async def on_redirect(request: Request, exc: Redirect):
        return go(exc.path)

    @app.exception_handler(StarletteHTTPException)
    async def on_http_error(request: Request, exc: StarletteHTTPException):
        if _is_estudio_api(request):
            body = estudio.error_body(exc.status_code, exc.detail)
            return JSONResponse(body, status_code=exc.status_code)
        return render(request, "error.html", {"status": exc.status_code}, status=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError):
        # Sin esto, FastAPI devuelve su JSON anónimo de siempre (y refleja la entrada).
        # Acá, la misma página de error genérica que cualquier otro 4xx, sin reflejar nada
        # (o su equivalente JSON en /estudio/*: tampoco refleja lo que mandó el cliente).
        if _is_estudio_api(request):
            return JSONResponse(estudio.error_body(400, None), status_code=400)
        return render(request, "error.html", {"status": 400}, status=400)

    @app.exception_handler(Exception)
    async def on_crash(request: Request, exc: Exception):
        # La traza queda en el log del servidor; al usuario, una página genérica — o,
        # si la ruta es del contrato JSON de /estudio/*, el mismo JSON genérico que
        # ya usan sus errores 4xx (I3): un fetch() de estudio.js no puede mostrar HTML.
        jsonlog.log("unhandled_error", ts=now(), path=request.url.path, error=type(exc).__name__)
        if _is_estudio_api(request):
            response = JSONResponse(estudio.error_body(500, None), status_code=500)
        else:
            response = render(request, "error.html", {"status": 500}, status=500)
        apply_headers(response)
        return response

    # ---- públicas ---------------------------------------------------------------

    @app.get("/healthz")
    def healthz():
        return PlainTextResponse("ok")

    @app.get("/robots.txt")
    def robots():
        return PlainTextResponse("User-agent: *\nDisallow: /\n")

    def login_page(request: Request, context: dict, status: int = 200):
        """El formulario de login con su cookie CSRF. Si ya había una cookie, se
        conserva (no hay que rotarla en cada render); si falta — primera visita, o se
        perdió, como en la página de error de un límite ya superado antes de que el
        navegador la guardara — se genera una nueva y se fija. Sin esto, un formulario
        re-renderizado con el campo vacío deja el próximo POST en un 403 sin salida
        (M7). La usan tanto GET /login como los caminos de error de POST /login."""
        existing = request.cookies.get(settings.csrf_cookie)
        token = existing or security.new_token()
        response = render(request, "login.html", {**context, "csrf": token}, status=status)
        if not existing:
            response.set_cookie(
                settings.csrf_cookie,
                token,
                httponly=True,
                secure=settings.cookie_secure,
                samesite="strict",
                path="/",
            )
        return response

    @app.get("/login")
    def login_form(request: Request):
        return login_page(request, {})

    @app.post("/login")
    def login_submit(
        request: Request,
        email: str = Form(""),
        password: str = Form(""),
        csrf: str = Form(""),
        conn=conn_dep,
    ):
        moment, ip = now(), client_ip(request)
        cookie = request.cookies.get(settings.csrf_cookie, "")
        # El límite por IP se evalúa antes que el CSRF a propósito: un atacante que manda
        # intentos con CSRF inválido (o robado de otra pestaña) también tiene que gastar
        # su cupo, o el límite por IP no sirve de nada contra ese caso.
        if not throttle.ip_allowed(conn, ip, now=moment, settings=settings):
            # Solo la transición a bloqueado va a la auditoría (M6): con la IP ya
            # bloqueada, cada intento siguiente de un anónimo no debe escribir su
            # propia fila — la auditoría no puede crecer sin tope por eso.
            if throttle.mark_ip_blocked(conn, ip, now=moment, settings=settings):
                audit.record(conn, now=moment, action="login_ip_blocked", ip=ip)
            return login_page(request, {"error": TOO_MANY}, status=429)
        throttle.register_ip_attempt(conn, ip, now=moment, settings=settings)
        if not security.csrf_ok(cookie, csrf):
            audit.record(conn, now=moment, action="csrf_rejected", ip=ip, detail="/login")
            raise HTTPException(status_code=403)

        address = users.normalize_email(email)
        user = users.get_by_email(conn, address)
        # Siempre se verifica un hash, exista o no el correo: el tiempo no delata nada.
        stored = user["password_hash"] if user else passwords.DUMMY_HASH
        candidate = password if len(password) <= _MAX_PASSWORD_INPUT else ""
        verified = passwords.verify_password(stored, candidate)
        locked = bool(user) and throttle.is_locked(user, moment)

        if not (user and verified and user["active"] and not locked):
            if user and not locked:
                throttle.register_failure(conn, user["id"], now=moment, settings=settings)
            audit.record(conn, now=moment, action="login_fail", target_email=address, ip=ip)
            # Misma respuesta para correo inexistente, clave mala, desactivado y bloqueado.
            return login_page(request, {"error": BAD_LOGIN}, status=401)

        if passwords.needs_rehash(user["password_hash"]):
            users.update_password_hash(conn, user["id"], passwords.hash_password(password))
        needs_code = settings.require_2fa and bool(user["totp_enabled"])
        token = sessions.create(
            conn,
            user["id"],
            now=moment,
            settings=settings,
            ip=ip,
            user_agent=request.headers.get("user-agent", ""),
            mfa_passed=not needs_code,
        )
        if needs_code:
            audit.record(conn, now=moment, action="login_password_ok", actor_email=address, ip=ip)
        else:
            throttle.register_success(conn, user["id"])
            users.mark_login(conn, user["id"], moment)
            audit.record(conn, now=moment, action="login_ok", actor_email=address, ip=ip)
        response = go("/login/2fa" if needs_code else "/")
        set_session_cookie(response, token)
        return response

    @app.get("/login/2fa")
    def second_factor_form(request: Request, conn=conn_dep):
        auth = authenticate(request, conn)
        if pending_step(auth) != "/login/2fa":
            raise Redirect("/")
        return render(request, "login_2fa.html", auth=auth)

    @app.post("/login/2fa")
    def second_factor_submit(
        request: Request, code: str = Form(""), csrf: str = Form(""), conn=conn_dep
    ):
        auth = authenticate(request, conn)
        if pending_step(auth) != "/login/2fa":
            raise Redirect("/")
        check_csrf(request, conn, auth, csrf)
        moment, ip, user = now(), client_ip(request), auth.user
        if throttle.is_locked(user, moment) or not second_factor_ok(conn, user, code, moment):
            throttle.register_failure(conn, user["id"], now=moment, settings=settings)
            audit.record(conn, now=moment, action="mfa_fail", actor_email=user["email"], ip=ip)
            if throttle.is_locked(users.get_by_id(conn, user["id"]), moment):
                sessions.revoke(conn, auth.session["id"])
                response = go("/login")
                clear_session_cookie(response)
                return response
            return render(request, "login_2fa.html", {"error": BAD_CODE}, status=401, auth=auth)
        token = sessions.rotate(conn, auth.session["id"], mfa_passed=True)
        throttle.register_success(conn, user["id"])
        users.mark_login(conn, user["id"], moment)
        audit.record(conn, now=moment, action="mfa_ok", actor_email=user["email"], ip=ip)
        response = go("/")
        set_session_cookie(response, token)
        return response

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form(""), conn=conn_dep):
        auth = authenticate(request, conn)
        check_csrf(request, conn, auth, csrf)
        sessions.revoke(conn, auth.session["id"])
        audit.record(
            conn, now=now(), action="logout", actor_email=auth.user["email"], ip=client_ip(request)
        )
        response = go("/login")
        clear_session_cookie(response)
        return response

    # ---- con sesión completa ----------------------------------------------------

    @app.get("/")
    def home(request: Request, conn=conn_dep):
        return render(request, "home.html", auth=require_full(request, conn))

    @app.get("/overlay")
    def overlay(request: Request, conn=conn_dep):
        require_full(request, conn)
        # Hallazgo importante 3 (ronda 1): la CSP de este documento ya dice
        # frame-ancestors 'self' (se embebe en /estudio, spec de escucha continua §3)
        # — sin este SAMEORIGIN explícito, apply_headers (más abajo) le pone encima
        # X-Frame-Options: DENY de BASE_HEADERS, y un navegador que todavía mira esa
        # cabecera (no la CSP) rechaza igual el <iframe>. SAMEORIGIN es el equivalente
        # de X-Frame-Options a 'self': mismo origen sí, cualquier otro no.
        return HTMLResponse(
            overlay_html,
            headers={
                "Content-Security-Policy": overlay_policy,
                "X-Frame-Options": "SAMEORIGIN",
            },
        )

    # Estas dos rutas viven acá (no en estudio.py) porque comparten require_full y la
    # sesión de /overlay: siguen siendo routing + delegación en registry, no lógica de
    # negocio. `estudio.IMAGE_ID` se reusa como validador de ids: mismo rango.
    @app.get("/overlay/imagen")
    def overlay_image(request: Request, conn=conn_dep):
        require_full(request, conn)
        if app.state.estudio:
            registry.expire_overlay_image(
                conn, now=now(), max_age_s=app.state.estudio.image_screen_s
            )
        image_id = registry.overlay_image(conn) if app.state.estudio else None
        url = f"/overlay/imagenes/{image_id}.webp" if image_id else None
        return JSONResponse(
            {"imagen_id": image_id, "url": url}, headers={"Cache-Control": "no-store"}
        )

    @app.get("/overlay/estado")
    def overlay_estado(request: Request, conn=conn_dep):
        # También el viewer (spec de escucha continua §3/§4): el overlay embebido en
        # /estudio y el que sondea OBS son sesión completa, no admin — mismo criterio
        # que /overlay/imagen, arriba.
        require_full(request, conn)
        # Minor (ronda 1): mismo guard que /overlay/imagen — sin el estudio
        # configurado, no hay estado que leer (nada pudo haberlo escrito nunca);
        # "offline" es la lectura correcta de "sin conexión" para este caso, a
        # diferencia del "idle" con el que arranca programs.state() cuando el estudio
        # sí está configurado pero todavía no corrió ningún programa.
        if app.state.estudio:
            registry.expire_overlay_image(
                conn, now=now(), max_age_s=app.state.estudio.image_screen_s
            )
        data = programs.state(conn) if app.state.estudio else None
        image_id = data["imagen"] if data else None
        url = f"/overlay/imagenes/{image_id}.webp" if image_id else None
        return JSONResponse(
            {
                "state": data["state"] if data else "offline",
                "words": data["words"] if data else [],
                "theme": data["theme"] if data else programs.DEFAULT_THEME,
                "imagen_id": image_id,
                "url": url,
                "updated_at": data["updated_at"] if data else 0,
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/overlay/imagenes/{image_id}.webp")
    def overlay_image_file(request: Request, image_id: int = estudio.IMAGE_ID, conn=conn_dep):
        require_full(request, conn)
        row = registry.approved_image(conn, image_id) if app.state.estudio else None
        path = registry.image_path(app.state.estudio, row) if row is not None else None
        # Una imagen que el operador nunca aprobó no sale del servidor hacia el
        # overlay ("mostrada alguna vez" alcanza para seguir sirviéndola incluso
        # después de retirarla). Tampoco si el archivo ya no está en disco.
        if path is None or not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "no-store"})

    # ---- la propia cuenta -------------------------------------------------------

    @app.get("/cuenta/clave")
    def password_form(request: Request, conn=conn_dep):
        return render(request, "account.html", auth=require_step(request, conn, "/cuenta/clave"))

    @app.post("/cuenta/clave")
    def password_submit(
        request: Request,
        current: str = Form(""),
        new: str = Form(""),
        repeat: str = Form(""),
        csrf: str = Form(""),
        conn=conn_dep,
    ):
        auth = require_step(request, conn, "/cuenta/clave")
        check_csrf(request, conn, auth, csrf)
        moment, ip, user = now(), client_ip(request), auth.user
        known = current if len(current) <= _MAX_PASSWORD_INPUT else ""
        if throttle.is_locked(user, moment) or not passwords.verify_password(
            user["password_hash"], known
        ):
            throttle.register_failure(conn, user["id"], now=moment, settings=settings)
            audit.record(
                conn, now=moment, action="password_change_fail", actor_email=user["email"], ip=ip
            )
            message = "La contraseña actual no es correcta."
            return render(request, "account.html", {"error": message}, status=400, auth=auth)
        # policy_error primero: rechaza cualquier largo fuera de la política, así una
        # contraseña descomunal nunca llega a users.set_password ni, por lo tanto, a argon2.
        error = passwords.policy_error(new, user["email"], settings.password_min)
        if error is None and new != repeat:
            error = "Las contraseñas nuevas no coinciden."
        if error is None and new == current:
            error = "La contraseña nueva tiene que ser distinta de la actual."
        if error:
            return render(request, "account.html", {"error": error}, status=400, auth=auth)
        users.set_password(conn, user["id"], new)
        throttle.register_success(conn, user["id"])
        sessions.revoke_all(conn, user["id"], except_session_id=auth.session["id"])
        token = sessions.rotate(
            conn, auth.session["id"], mfa_passed=bool(auth.session["mfa_passed"])
        )
        audit.record(conn, now=moment, action="password_changed", actor_email=user["email"], ip=ip)
        fresh = load_auth(conn, token)
        response = go(pending_step(fresh) or "/")
        set_session_cookie(response, token)
        return response

    def totp_view(request: Request, conn, auth: Auth, error=None, status=200):
        user = auth.user
        if user["totp_enabled"]:
            context = {
                "enabled": True,
                "remaining": totp.remaining_recovery_codes(conn, user["id"]),
                "error": error,
            }
            return render(request, "account_2fa.html", context, status=status, auth=auth)
        secret = read_secret(user)
        if secret is None:
            # Sin secreto pendiente, o con uno ilegible: se descarta y se empieza de nuevo.
            secret = totp.new_secret()
            users.set_pending_totp(conn, user["id"], totp.encrypt(secret, settings.secret_key))
        context = {
            "enabled": False,
            "qr": totp.qr_svg(totp.provisioning_uri(secret, user["email"])),
            "secret": secret,
            "error": error,
        }
        return render(request, "account_2fa.html", context, status=status, auth=auth)

    def totp_gate(request: Request, conn) -> Auth:
        return require_step(request, conn, "/cuenta/2fa")

    @app.get("/cuenta/2fa")
    def totp_page(request: Request, conn=conn_dep):
        return totp_view(request, conn, totp_gate(request, conn))

    @app.post("/cuenta/2fa")
    def totp_activate(request: Request, code: str = Form(""), csrf: str = Form(""), conn=conn_dep):
        auth = totp_gate(request, conn)
        check_csrf(request, conn, auth, csrf)
        user, moment = auth.user, now()
        secret = None if user["totp_enabled"] else read_secret(user)
        if secret is None:
            # Ya estaba activado, o no hay secreto pendiente legible: la pantalla genera uno.
            raise Redirect("/cuenta/2fa")
        counter = totp.verify_code(secret, code, now=moment, last_counter=user["totp_last_counter"])
        if counter is None:
            return totp_view(request, conn, auth, error=BAD_CODE, status=400)
        codes = totp.generate_recovery_codes()
        # Activar el 2FA, guardar los códigos de recuperación y rotar la sesión son un
        # solo paso: si algo falla a mitad de camino, no puede quedar el 2FA activo sin
        # sus códigos. Nada acá es caro (sin argon2): no hace falta calcular nada fuera
        # del lock. enable_totp es condicional (M4): si otra activación concurrente con
        # el mismo código ya ganó la carrera, claimed da False y no se toca nada más.
        with db.transaction(conn):
            claimed = users.enable_totp(conn, user["id"], counter)
            if claimed:
                totp.store_recovery_codes(conn, user["id"], codes)
                sessions.revoke_all(conn, user["id"], except_session_id=auth.session["id"])
                token = sessions.rotate(conn, auth.session["id"], mfa_passed=True)
        if not claimed:
            return totp_view(request, conn, auth, error=BAD_CODE, status=400)
        audit.record(
            conn,
            now=moment,
            action="totp_enabled",
            actor_email=user["email"],
            ip=client_ip(request),
        )
        response = render(
            request, "recovery_codes.html", {"codes": codes}, auth=load_auth(conn, token)
        )
        set_session_cookie(response, token)
        return response

    @app.post("/cuenta/2fa/codigos")
    def recovery_regenerate(
        request: Request, code: str = Form(""), csrf: str = Form(""), conn=conn_dep
    ):
        auth = require_full(request, conn)
        check_csrf(request, conn, auth, csrf)
        user, moment = auth.user, now()
        if not user["totp_enabled"]:
            raise Redirect("/cuenta/2fa")
        secret = read_secret(user)
        counter = (
            None
            if secret is None
            else totp.verify_code(secret, code, now=moment, last_counter=user["totp_last_counter"])
        )
        if counter is None:
            # Con una sesión robada se podría probar códigos acá: cuenta como fallo.
            throttle.register_failure(conn, user["id"], now=moment, settings=settings)
            return totp_view(request, conn, auth, error=BAD_CODE, status=400)
        # set_totp_counter + store_recovery_codes en un solo paso (mismo arreglo que
        # totp_activate, M5): si algo falla a mitad de camino no puede quedar el
        # contador avanzado sin los códigos nuevos guardados. set_totp_counter es
        # condicional (M4): si otro request concurrente con el mismo código ya ganó la
        # carrera, claimed da False y no se generan códigos nuevos de más.
        codes = totp.generate_recovery_codes()
        with db.transaction(conn):
            claimed = users.set_totp_counter(conn, user["id"], counter)
            if claimed:
                totp.store_recovery_codes(conn, user["id"], codes)
        if not claimed:
            throttle.register_failure(conn, user["id"], now=moment, settings=settings)
            return totp_view(request, conn, auth, error=BAD_CODE, status=400)
        audit.record(
            conn,
            now=moment,
            action="recovery_codes_regenerated",
            actor_email=user["email"],
            ip=client_ip(request),
        )
        return render(request, "recovery_codes.html", {"codes": codes}, auth=auth)

    # ---- administración ---------------------------------------------------------

    def admin_view(request: Request, conn, auth: Auth, error=None, status=200):
        context = {"users": users.list_users(conn), "error": error, "roles": users.ROLES}
        return render(request, "admin_users.html", context, status=status, auth=auth)

    @app.get("/admin")
    def admin_home(request: Request, conn=conn_dep):
        return admin_view(request, conn, require_admin(request, conn))

    @app.post("/admin/usuarios")
    def admin_create(
        request: Request,
        email: str = Form(""),
        role: str = Form(""),
        csrf: str = Form(""),
        conn=conn_dep,
    ):
        auth = require_admin(request, conn)
        check_csrf(request, conn, auth, csrf)
        try:
            user_id, temp = users.create_user(conn, email, role, now=now())
        except users.RuleError as error:
            return admin_view(request, conn, auth, error=str(error), status=400)
        created = users.get_by_id(conn, user_id)
        audit.record(
            conn,
            now=now(),
            action="user_created",
            actor_email=auth.user["email"],
            target_email=created["email"],
            ip=client_ip(request),
            detail=f"rol {role}",
        )
        context = {"email": created["email"], "secret": temp, "created": True}
        return render(request, "admin_secret.html", context, auth=auth)

    @app.post("/admin/usuarios/{user_id}/{action}")
    def admin_action(
        request: Request,
        user_id: int,
        action: str,
        role: str = Form(""),
        csrf: str = Form(""),
        conn=conn_dep,
    ):
        auth = require_admin(request, conn)
        check_csrf(request, conn, auth, csrf)
        # Un id fuera del rango de 64 bits con signo de SQLite nunca puede existir: ni
        # vale la pena consultarlo (evita el OverflowError de sqlite3, que devolvería 500).
        if not (_SQLITE_INT_MIN <= user_id <= _SQLITE_INT_MAX):
            raise HTTPException(status_code=404)
        target = users.get_by_id(conn, user_id)
        if target is None:
            raise HTTPException(status_code=404)
        actor, temp, detail = auth.user["id"], None, ""
        try:
            if action == "rol":
                users.set_role(conn, actor_id=actor, user_id=user_id, role=role)
                detail = f"rol {role}"
            elif action == "activar":
                users.set_active(conn, actor_id=actor, user_id=user_id, active=True)
            elif action == "desactivar":
                users.set_active(conn, actor_id=actor, user_id=user_id, active=False)
            elif action == "reset-clave":
                temp = users.reset_password(conn, actor_id=actor, user_id=user_id)
            elif action == "reset-2fa":
                users.reset_totp(conn, actor_id=actor, user_id=user_id)
            elif action == "cerrar-sesiones":
                # Sobre la propia cuenta, conservar la sesión actual: cerrar todas se
                # sentiría como autoexpulsarse, y ninguna regla del panel lo exige.
                keep = auth.session["id"] if user_id == actor else None
                sessions.revoke_all(conn, user_id, except_session_id=keep)
            else:
                raise HTTPException(status_code=404)
        except users.RuleError as error:
            return admin_view(request, conn, auth, error=str(error), status=400)
        audit.record(
            conn,
            now=now(),
            action=f"admin_{action}",
            actor_email=auth.user["email"],
            target_email=target["email"],
            ip=client_ip(request),
            detail=detail,
        )
        if temp is not None:
            context = {"email": target["email"], "secret": temp, "created": False}
            return render(request, "admin_secret.html", context, auth=auth)
        return go("/admin")

    @app.get("/admin/registro")
    def admin_audit(request: Request, pagina: int = 1, conn=conn_dep):
        auth = require_admin(request, conn)
        total = audit.count(conn)
        pages = max(1, -(-total // _AUDIT_PAGE))
        # Una página fuera de rango (negativa, cero, o un entero que ni entra en 64 bits)
        # se acota a la más cercana válida: nunca un OverflowError contra SQLite.
        page = min(max(1, pagina), pages)
        context = {
            "rows": audit.page(conn, limit=_AUDIT_PAGE, offset=(page - 1) * _AUDIT_PAGE),
            "page": page,
            "pages": pages,
        }
        return render(request, "admin_audit.html", context, auth=auth)

    # ---- estudio ------------------------------------------------------------------

    try:
        estudio_settings = load_estudio_settings(estudio_env)
    except EstudioConfigError as error:
        # El estudio es opcional: el portal arranca igual y /estudio avisa que falta.
        jsonlog.log("estudio_no_configurado", ts=now(), detail=str(error))
        estudio_settings = None
    app.state.estudio = estudio_settings
    estudio.register(
        app,
        estudio.Deps(
            settings=estudio_settings,
            now=now,
            today=today,
            conn_dep=conn_dep,
            require_admin=require_admin,
            check_csrf=check_csrf,
            render=render,
            post=post,
            get=get,
            redirect_type=Redirect,
        ),
    )

    return app
