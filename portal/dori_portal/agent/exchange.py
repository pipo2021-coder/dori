"""Tipo de cambio oficial del dólar y UFV del Banco Central de Bolivia, ya cargados en
las instrucciones de la sesión de voz: DORI los tiene sin buscar (regla 7: el dato va
con su fuente). El servicio es un intermediario (api.factura.bo) que republica lo que
publica el BCB una vez por día; se consulta al mintear la sesión con la caché de
`sources.CachedSource` (último valor bueno si falla — o no se dice nada y DORI admite que
no lo tiene).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from dori_portal.agent.sources import CachedSource

_FUENTE = "Banco Central de Bolivia"
# Lo que viene del servicio es texto de terceros que termina dentro del prompt: solo
# letras, dígitos y espacios, y corto. Nada que se pueda leer como instrucción.
_SAFE_TEXT = re.compile(r"[^0-9A-Za-zÁÉÍÓÚÜÑáéíóúüñ ]")
_MAX_TEXT = 60


@dataclass(frozen=True)
class Rates:
    usd_bob: float | None
    usd_vigencia: str
    ufv_bob: float | None
    ufv_fecha: str


def _positive(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 < value < 1_000_000 else None


def _clean(value, *, prefix: str = "") -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if prefix and text.upper().startswith(prefix):
        text = text[len(prefix) :]
    text = re.sub(r"\s+", " ", _SAFE_TEXT.sub(" ", text)).strip()
    return text[:_MAX_TEXT].lower()


def parse(payload) -> Rates | None:
    """La respuesta del servicio → Rates, o None si no trae ni un dato usable."""
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return None
    data = payload.get("datos")
    if not isinstance(data, dict):
        return None
    rates = Rates(
        usd_bob=_positive(data.get("usd_bob")),
        usd_vigencia=_clean(data.get("vigencia_usd"), prefix="VIGENCIA:"),
        ufv_bob=_positive(data.get("ufv_bob")),
        ufv_fecha=_clean(data.get("fecha_ufv")),
    )
    if rates.usd_bob is None and rates.ufv_bob is None:
        return None
    return rates


def _decimal_comma(value: float, places: int) -> str:
    return f"{value:.{places}f}".replace(".", ",")


def render(rates: Rates | None) -> str:
    """El bloque de datos para las instrucciones. Vacío si no hay nada que decir."""
    if rates is None:
        return ""
    lines = []
    if rates.usd_bob is not None:
        when = f", vigente el {rates.usd_vigencia}" if rates.usd_vigencia else ""
        lines.append(
            f"- Tipo de cambio oficial del dólar: {_decimal_comma(rates.usd_bob, 2)} "
            f"bolivianos por dólar{when}. Fuente: {_FUENTE}."
        )
    if rates.ufv_bob is not None:
        when = f", del {rates.ufv_fecha}" if rates.ufv_fecha else ""
        lines.append(
            f"- UFV (Unidad de Fomento de Vivienda): {_decimal_comma(rates.ufv_bob, 5)} "
            f"bolivianos{when}. Fuente: {_FUENTE}."
        )
    return "\n".join(
        [
            *lines,
            (
                "- Si te preguntan por el dólar, el tipo de cambio o la UFV, usa estos "
                "datos, di la fuente y no uses buscar_web para eso."
            ),
        ]
    )


def source(*, get, url: str, timeout_s: int, ttl_s: int, now, on_error=None) -> CachedSource:
    """La fuente del tipo de cambio: sin clave (el servicio es público)."""
    return CachedSource(
        name="tipo_de_cambio",
        get=get,
        url=url,
        timeout_s=timeout_s,
        ttl_s=ttl_s,
        now=now,
        parse=parse,
        on_error=on_error,
    )
