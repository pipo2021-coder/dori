import json
from pathlib import Path

import pytest
from dori_portal.agent.tools import schema, weather

FIX = Path(__file__).parent / "fixtures"


class Resp:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


def fake_get(routes):
    calls = []

    def get(url, *, params, timeout):
        calls.append((url, params, timeout))
        status, payload = routes[url]
        return Resp(status, payload)

    get.calls = calls
    return get


def test_lookup_geocodes_then_forecasts_and_translates():
    geo = json.loads((FIX / "open_meteo_geocoding_la_paz.json").read_text())
    fc = json.loads((FIX / "open_meteo_forecast_la_paz.json").read_text())
    get = fake_get({weather.GEOCODING_URL: (200, geo), weather.FORECAST_URL: (200, fc)})
    out = weather.lookup("La Paz", get=get, timeout_s=3)
    # El fixture trae 5 "La Paz" (México, Bolivia, Honduras, Filipinas, Argentina); el de
    # mayor población (Bolivia) es el que se usa.
    assert out["lugar"] == "La Paz, Bolivia" and out["fuente"] == "Open-Meteo"
    bolivia = next(r for r in geo["results"] if r["country"] == "Bolivia")
    assert out["temperatura_c"] == fc["current"]["temperature_2m"]
    assert out["max_c"] == fc["daily"]["temperature_2m_max"][0]
    assert isinstance(out["estado"], str) and out["estado"] != "sin dato"
    geo_call, fc_call = get.calls
    assert geo_call[1] == {"name": "La Paz", "count": 5, "language": "es"} and geo_call[2] == 3
    assert fc_call[1]["latitude"] == bolivia["latitude"]
    assert "temperature_2m,weather_code,wind_speed_10m" == fc_call[1]["current"]


def test_lookup_picks_the_most_populous_match_by_name():
    # Si el lugar pedido no tiene ningún resultado cuyo `name` coincida (sin acentos, sin
    # mayúsculas), se usa el primero que devuelve la API (más relevante según Open-Meteo).
    results = [
        {
            "name": "Otra Cosa",
            "country": "País A",
            "population": 999999,
            "latitude": 1,
            "longitude": 1,
        },
        {"name": "Córdoba", "country": "País B", "population": 10, "latitude": 2, "longitude": 2},
    ]
    fc = json.loads((FIX / "open_meteo_forecast_la_paz.json").read_text())
    get = fake_get(
        {weather.GEOCODING_URL: (200, {"results": results}), weather.FORECAST_URL: (200, fc)}
    )
    out = weather.lookup("CORDOBA", get=get, timeout_s=3)
    # "CORDOBA" (sin acento, mayúsculas) coincide con "Córdoba" normalizado: se usa ese,
    # no el primero de la lista.
    assert out["lugar"] == "Córdoba, País B"


def test_unknown_place_and_http_errors():
    get = fake_get({weather.GEOCODING_URL: (200, {"generationtime_ms": 0.1})})
    with pytest.raises(schema.ToolError, match="no encontré") as not_found:
        weather.lookup("Xyzzyville", get=get, timeout_s=3)
    # Finding 4: la geocodificación respondió 2xx (llegamos hasta ver que no había
    # resultados) — se cobró igual, aunque el lugar no se haya encontrado.
    assert not_found.value.billed is True
    get = fake_get({weather.GEOCODING_URL: (503, {})})
    with pytest.raises(schema.ToolError, match="no respondió") as transport_down:
        weather.lookup("La Paz", get=get, timeout_s=3)
    assert transport_down.value.billed is False


@pytest.mark.parametrize(
    "code, text",
    [(0, "despejado"), (3, "nublado"), (61, "lluvia"), (95, "tormenta"), (42, "sin dato")],
)
def test_wmo_codes(code, text):
    assert weather.describe(code) == text
