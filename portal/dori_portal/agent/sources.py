"""Fuentes de datos del día (tipo de cambio, portadas, temas de trends): saneo del texto
de terceros que termina en el prompt y una caché en memoria por fuente. Ninguna fuente
puede frenar un Iniciar ni una reconexión: si falla, se usa su último valor bueno."""

from __future__ import annotations

import re
from collections.abc import Callable

# Tras una consulta fallida, cuánto esperar antes de volver a intentar.
_RETRY_S = 60
# Texto de terceros que entra al prompt: letras, dígitos, espacios y puntuación de
# oración. Sin "#", ":", saltos de línea ni markdown — nada que se lea como un
# encabezado o una instrucción.
_DISALLOWED = re.compile(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ ,.;¿?¡!()%$/-]")


def clean(value, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"\s+", " ", _DISALLOWED.sub(" ", value)).strip()
    return text[:max_len].rstrip()


def count(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


class CachedSource:
    """Una fuente HTTP con caché: `current()` consulta si el valor venció (y si falla
    devuelve el último bueno); `peek()` nunca toca la red. `parse` recibe el JSON y
    devuelve el valor o None si no trae nada usable. No es thread-safe a propósito: dos
    mints simultáneos a lo sumo consultan dos veces, y gana la última escritura."""

    def __init__(
        self,
        *,
        name: str,
        get: Callable,
        url: str,
        timeout_s: int,
        ttl_s: int,
        now: Callable[[], int],
        parse: Callable,
        headers: dict | None = None,
        on_error: Callable[[str, str], None] | None = None,
    ):
        self.name = name
        self._get, self._url, self._headers = get, url, headers
        self._timeout_s, self._ttl_s, self._now = timeout_s, ttl_s, now
        self._parse, self._on_error = parse, on_error
        self._value = None
        self._fetched_at: int | None = None

    def peek(self):
        return self._value

    def current(self):
        moment = self._now()
        if self._fetched_at is not None and moment - self._fetched_at < self._ttl_s:
            return self._value
        fresh = None
        kwargs = {"params": {}, "timeout": self._timeout_s}
        # Solo si hay: los dobles de test de las herramientas (y el tipo de cambio, que
        # no lleva clave) no aceptan `headers`.
        if self._headers:
            kwargs["headers"] = self._headers
        try:
            response = self._get(self._url, **kwargs)
            if response.status_code != 200:
                self._report(f"HTTP {response.status_code}")
            else:
                fresh = self._parse(response.json())
                if fresh is None:
                    self._report("respuesta sin datos usables")
        except Exception as failure:  # noqa: BLE001 — red de seguridad: una fuente de
            # datos nunca puede tirar abajo un mint. Solo el nombre de la clase: el
            # texto de una excepción de httpx puede traer la URL o las cabeceras.
            self._report(type(failure).__name__)
        if fresh is not None:
            self._value, self._fetched_at = fresh, moment
        else:
            # Falló: se reintenta recién pasado _RETRY_S, no en cada reconexión seguida
            # mientras la fuente está caída (cada intento puede costar timeout_s).
            self._fetched_at = moment - self._ttl_s + min(_RETRY_S, self._ttl_s)
        return self._value

    def _report(self, detail: str) -> None:
        if self._on_error is not None:
            self._on_error(self.name, detail)
