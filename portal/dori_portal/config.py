"""Configuración del portal. Todo sale del entorno, sin valores por defecto (CLAUDE.md §8)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from cryptography.fernet import Fernet


class ConfigError(Exception):
    """El entorno no alcanza para arrancar. El mensaje nunca incluye valores."""


_TEXT_VARS = {
    "secret_key": "DORI_PORTAL_SECRET_KEY",
    "db_path": "DORI_PORTAL_DB",
    "overlay_path": "DORI_PORTAL_OVERLAY_PATH",
}
_INT_VARS = {
    "session_idle_s": "DORI_PORTAL_SESSION_IDLE_S",
    "session_absolute_s": "DORI_PORTAL_SESSION_ABSOLUTE_S",
    "lock_threshold": "DORI_PORTAL_LOCK_THRESHOLD",
    "lock_s": "DORI_PORTAL_LOCK_S",
    "ip_max_attempts": "DORI_PORTAL_IP_MAX_ATTEMPTS",
    "ip_window_s": "DORI_PORTAL_IP_WINDOW_S",
    "password_min": "DORI_PORTAL_PASSWORD_MIN",
    "hash_concurrency": "DORI_PORTAL_HASH_CONCURRENCY",
}
_COOKIE_SECURE = "DORI_PORTAL_COOKIE_SECURE"
# Si es false, el segundo factor queda apagado: no se pide al ingresar (aunque el
# usuario lo tenga activado) ni se obliga a los admins (pedido de dirección, 2026-09-18).
_REQUIRE_2FA = "DORI_PORTAL_REQUIRE_2FA"


@dataclass(frozen=True)
class Settings:
    secret_key: str
    db_path: str
    overlay_path: str
    cookie_secure: bool
    require_2fa: bool
    session_idle_s: int
    session_absolute_s: int
    lock_threshold: int
    lock_s: int
    ip_max_attempts: int
    ip_window_s: int
    password_min: int
    hash_concurrency: int

    @property
    def session_cookie(self) -> str:
        # El prefijo __Host- exige Secure; sin HTTPS (tests, desarrollo) no se puede usar.
        return "__Host-dori_session" if self.cookie_secure else "dori_session"

    @property
    def csrf_cookie(self) -> str:
        return "__Host-dori_csrf" if self.cookie_secure else "dori_csrf"


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if env is None else env
    names = [*_TEXT_VARS.values(), *_INT_VARS.values(), _COOKIE_SECURE, _REQUIRE_2FA]
    missing = [name for name in names if not env.get(name, "").strip()]
    if missing:
        raise ConfigError("faltan variables de entorno: " + ", ".join(missing))

    try:
        Fernet(env[_TEXT_VARS["secret_key"]].strip().encode())
    except (ValueError, TypeError) as error:
        raise ConfigError("DORI_PORTAL_SECRET_KEY no es una clave Fernet válida") from error

    numbers = {}
    for field, name in _INT_VARS.items():
        raw = env[name].strip()
        if not (raw.isascii() and raw.isdecimal()) or int(raw) <= 0:
            raise ConfigError(f"{name} tiene que ser un entero mayor que cero")
        numbers[field] = int(raw)

    secure = env[_COOKIE_SECURE].strip().lower()
    if secure not in ("true", "false"):
        raise ConfigError(f"{_COOKIE_SECURE} tiene que ser true o false")

    require_2fa = env[_REQUIRE_2FA].strip().lower()
    if require_2fa not in ("true", "false"):
        raise ConfigError(f"{_REQUIRE_2FA} tiene que ser true o false")

    texts = {field: env[name].strip() for field, name in _TEXT_VARS.items()}
    return Settings(
        cookie_secure=secure == "true", require_2fa=require_2fa == "true", **texts, **numbers
    )
