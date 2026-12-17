"""Contraseñas: argon2id, política y claves temporales."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from typing import TypeVar

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MAX_LENGTH = 128
# Defensa en profundidad: ni argon2 debería procesar un candidato descomunal.
MAX_INPUT = 1024
_MIN_LOCAL_PART = 3
# Sin 0/O, 1/l/I: una clave temporal se dicta o se copia a mano.
_TEMP_ALPHABET = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_TEMP_LENGTH = 20

_hasher = PasswordHasher()
_T = TypeVar("_T")

# Límite a nivel de módulo de cuántos hash_password/verify_password corren a la vez
# (C1): argon2id usa ~64 MiB por hash en curso, y sin tope un anónimo mandando POSTs
# concurrentes a /login hace que el kernel mate el proceso por memoria. El tamaño sale
# de Settings (DORI_PORTAL_HASH_CONCURRENCY) y se fija una sola vez, al armar la app
# (create_app) o en la CLI — nunca queda un valor por defecto silencioso acá.
_semaphore: threading.Semaphore | None = None


class NotConfiguredError(RuntimeError):
    """hash_password/verify_password se niegan a correr sin límite de concurrencia
    configurado: correr sin tope es exactamente el problema que exige resolver C1."""


def configure_concurrency(limit: int) -> None:
    global _semaphore
    if limit < 1:
        raise ValueError("el límite de hashes concurrentes tiene que ser un entero mayor que cero")
    _semaphore = threading.Semaphore(limit)


def _run_limited(fn: Callable[[], _T]) -> _T:
    if _semaphore is None:
        raise NotConfiguredError(
            "el límite de hashes concurrentes no está configurado: llamar a"
            " passwords.configure_concurrency() antes de hashear o verificar contraseñas"
        )
    # Bloquea hasta que haya un cupo libre: los que no entran esperan, no fallan.
    with _semaphore:
        return fn()


# Cuando el correo no existe igual se verifica contra este hash, para que el tiempo de
# respuesta no delate qué correos están registrados. Nadie conoce su contraseña. Se
# calcula una sola vez al importar el módulo, no en cada request: no pasa por el
# limitador (no es concurrencia controlada por un atacante).
DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    if len(password) > MAX_INPUT:
        raise ValueError(f"la contraseña no puede tener más de {MAX_INPUT} caracteres")
    return _run_limited(lambda: _hasher.hash(password))


def verify_password(stored_hash: str, password: str) -> bool:
    # Un candidato descomunal nunca llega a argon2: se reemplaza por vacío antes de
    # verificar, y el trabajo hecho es el mismo que el de cualquier intento fallido.
    if len(password) > MAX_INPUT:
        password = ""

    def _verify() -> bool:
        try:
            return _hasher.verify(stored_hash, password)
        except (VerificationError, InvalidHashError):
            return False

    return _run_limited(_verify)


def needs_rehash(stored_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(stored_hash)
    except InvalidHashError:
        return True


def policy_error(password: str, email: str, min_length: int) -> str | None:
    """Largo antes que complejidad: sin reglas de mayúsculas ni símbolos."""
    if len(password) < min_length:
        return f"La contraseña tiene que tener al menos {min_length} caracteres."
    if len(password) > MAX_LENGTH:
        return f"La contraseña no puede tener más de {MAX_LENGTH} caracteres."
    local_part = email.split("@", 1)[0].lower()
    if len(local_part) >= _MIN_LOCAL_PART and local_part in password.lower():
        return "La contraseña no puede contener tu correo."
    return None


def generate_temp_password() -> str:
    return "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(_TEMP_LENGTH))
