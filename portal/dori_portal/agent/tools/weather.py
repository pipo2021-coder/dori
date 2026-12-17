"""Clima por Open-Meteo: geocodificación + pronóstico. Sin clave, sin cuenta."""

from __future__ import annotations

import unicodedata

from dori_portal.agent.tools.schema import ToolError

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
# "La Paz" solo trae "La Paz" (México) con count=1: Open-Meteo la ordena por relevancia,
# no por población, y la mexicana viene primero. Con más candidatos se puede elegir.
_GEOCODING_RESULTS = 5
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
# Códigos WMO de estado del tiempo, en español. Tabla de referencia, no política.
_WMO = {
    0: "despejado",
    1: "mayormente despejado",
    2: "parcialmente nublado",
    3: "nublado",
    45: "niebla",
    48: "niebla",
    51: "llovizna",
    53: "llovizna",
    55: "llovizna",
    61: "lluvia",
    63: "lluvia",
    65: "lluvia",
    71: "nieve",
    73: "nieve",
    75: "nieve",
    80: "chubascos",
    81: "chubascos",
    82: "chubascos",
    95: "tormenta",
    96: "tormenta con granizo",
    99: "tormenta con granizo",
}


def describe(code) -> str:
    return _WMO.get(code, "sin dato")


def _normalize(text: str) -> str:
    # Sin acentos, sin mayúsculas: "CORDOBA" tiene que emparejar con "Córdoba".
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


def _pick(results: list[dict], place: str) -> dict:
    # Open-Meteo ordena por relevancia, no por población: "La Paz" (México, ~250 mil
    # habitantes) viene antes que La Paz, Bolivia (~2 millones). Entre los resultados
    # cuyo nombre coincide con lo pedido, el de mayor población es casi siempre el que
    # alguien quiso decir. Sin ningún nombre que coincida, se usa el primero (más
    # relevante según la propia API).
    target = _normalize(place)
    matches = [r for r in results if _normalize(r.get("name", "")) == target]
    if not matches:
        return results[0]
    return max(matches, key=lambda r: r.get("population") or 0)


def lookup(place: str, *, get, timeout_s: int) -> dict:
    geo = get(
        GEOCODING_URL,
        params={"name": place, "count": _GEOCODING_RESULTS, "language": "es"},
        timeout=timeout_s,
    )
    if geo.status_code != 200:
        raise ToolError("el servicio de clima no respondió")
    results = geo.json().get("results") or []
    if not results:
        # billed=True: la geocodificación respondió 2xx (llegamos hasta acá), solo que
        # sin ningún resultado — la llamada se cobró igual (finding 4).
        raise ToolError("no encontré ese lugar", billed=True)
    hit = _pick(results, place)
    forecast = get(
        FORECAST_URL,
        params={
            "latitude": hit["latitude"],
            "longitude": hit["longitude"],
            "current": "temperature_2m,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min",
            "timezone": "auto",
            "forecast_days": 1,
        },
        timeout=timeout_s,
    )
    if forecast.status_code != 200:
        raise ToolError("el servicio de clima no respondió")
    data = forecast.json()
    current, daily = data["current"], data["daily"]
    name = ", ".join(part for part in (hit.get("name"), hit.get("country")) if part)
    return {
        "lugar": name,
        "temperatura_c": current["temperature_2m"],
        "estado": describe(current.get("weather_code")),
        "viento_kmh": current.get("wind_speed_10m"),
        "max_c": daily["temperature_2m_max"][0],
        "min_c": daily["temperature_2m_min"][0],
        "fuente": "Open-Meteo",
    }
