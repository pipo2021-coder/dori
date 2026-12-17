from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from dori_portal import passwords
from dori_portal.app import create_app
from dori_portal.config import load_settings
from fastapi.testclient import TestClient

from .test_flows import NOW, Clock

OVERLAY = Path(__file__).resolve().parents[2] / "overlay" / "index.html"

ESTUDIO_ENV = {
    "OPENAI_API_KEY": "sk-test-no-es-real",
    "DORI_REALTIME_MODEL": "gpt-realtime-2.1",
    "DORI_REALTIME_VOICE": "marin",
    "DORI_TRANSCRIBE_MODEL": "gpt-4o-mini-transcribe",
    "DORI_LLM_MAX_WORDS": "40",
    "DORI_LLM_MAX_WORDS_LARGO": "120",
    "DORI_MAX_OUTPUT_TOKENS": "300",
    "DORI_RESPUESTA_MAX_S": "12",
    "DORI_TURNO_TIMEOUT_S": "60",
    "DORI_PERSONA_PATH": str(Path(__file__).resolve().parents[2] / "personas" / "dori.md"),
    "DORI_LOG_PATH": "",  # cada test que lo necesite lo apunta a su tmp_path
    "DORI_BUDGET_FIRST_AUDIO": "900",
    "DORI_BUDGET_CUT": "200",
    "DORI_CLIENT_SECRET_TTL_S": "120",
    "DORI_TIMEZONE": "America/La_Paz",
    "DORI_SEARCH_MODEL": "gpt-5.5",
    "DORI_SEARCH_EFFORT": "low",
    # Proveedor de buscar_web (2026-09-24): los tests de OpenAI siguen siendo el caso
    # base; los de Perplexity lo sobrescriben.
    "DORI_SEARCH_PROVIDER": "openai",
    "PERPLEXITY_API_KEY": "pplx-test-no-es-real",
    "DORI_SEARCH_PRESET": "low",
    "DORI_IMAGE_MODEL": "gpt-image-1.5",
    "DORI_IMAGES_DIR": "",  # cada test lo apunta a su tmp_path
    "DORI_TOOL_TIMEOUT_SEARCH_S": "8",
    "DORI_TOOL_TIMEOUT_WEATHER_S": "3",
    "DORI_TOOL_TIMEOUT_IMAGE_S": "40",
    "DORI_TOOL_WATCHDOG_MARGIN_S": "5",
    "DORI_HERRAMIENTAS_MAX_PROGRAMA": "60",
    "DORI_IMAGENES_MAX_PROGRAMA": "10",
    "DORI_TOOL_OUTPUT_MAX_CHARS": "900",
    "DORI_SEARCH_MAX_WORDS": "60",
    "DORI_COSTO_BUSQUEDA_USD": "0.02",
    "DORI_COSTO_IMAGEN_USD": "0.03",
    "DORI_WAKE_WORD": "dori",
    "DORI_WAKE_VARIANTS": "dori,dory,doris",
    "DORI_COSTO_MAX_PROGRAMA_USD": "12",
    "DORI_COSTO_ESCUCHA_MIN_USD": "0.003",
    "DORI_COSTO_RESPUESTA_USD": "0.02",
    "DORI_COSTO_AUDIO_MIN_USD": "0.06",
    "DORI_CONVERSACION_TIMEOUT_S": "90",
    "DORI_IMAGEN_PANTALLA_S": "45",
    "DORI_SUBTITULOS_CPS": "15",
    "DORI_RECONNECT_MAX": "3",
    "DORI_OVERLAY_POLL_MS": "300",
    "DORI_TOOL_MAX_PER_RESPONSE": "3",
    # .invalid nunca resuelve (RFC 2606): un test que mintee sin inyectar `get` no
    # sale a internet, solo falla rápido y la sesión se abre sin datos del día.
    "DORI_TIPO_CAMBIO_URL": "https://tipo-de-cambio.invalid/ExchangeRate",
    "DORI_TIPO_CAMBIO_TIMEOUT_S": "3",
    "DORI_TIPO_CAMBIO_CACHE_S": "1800",
    # .invalid nunca resuelve: sin `get` inyectado, un mint no sale a internet.
    "DORI_PORTADAS_URL": "https://portadas.invalid/dori/portadas-hoy",
    "DORI_PORTADAS_API_KEY": "clave-portadas-de-prueba",
    "DORI_TRENDS_URL": "https://trends.invalid/trendsapi/dori/temas-hoy",
    "DORI_TRENDS_API_KEY": "clave-trends-de-prueba",
    "DORI_DATOS_TIMEOUT_S": "3",
    "DORI_DATOS_CACHE_S": "1800",
}

# Respuesta real de api.factura.bo del 2026-09-23 (recortada a lo que se usa).
EXCHANGE_PAYLOAD = {
    "ok": True,
    "datos": {
        "moneda_base": "BOB",
        "fuente": "Banco Central de Bolivia",
        "usd_bob": 12.06,
        "vigencia_usd": "VIGENCIA: MIÉRCOLES 23 DE SEPTIEMBRE DE 2026",
        "ufv_bob": 3.34819,
        "fecha_ufv": "23 de Septiembre 2026",
    },
    "error": None,
}

# Contratos de la spec 2026-09-23-datos-del-dia §4/§5, fechados en el NOW de los tests
# (2026-09-17 10:13 en La Paz).
PORTADAS_PAYLOAD = {
    "fecha": "2026-09-17",
    "medios": 20,
    "notas": [
        {
            "titulo": "Suben los pasajes en El Alto",
            "extracto": "Los choferes aplican la tarifa nueva desde el lunes.",
            "en_portadas": 7,
            "medios": ["Radar Illimani"],
        }
    ],
}
TRENDS_PAYLOAD = {
    "lugares": [
        {
            "lugar": "El Alto",
            "actualizado": "2026-09-17T09:00:00-04:00",
            "temas": [
                {
                    "titulo": "Bloqueo en la Ceja",
                    "resumen": "Vecinos bloquean desde la mañana.",
                    "sentimiento": "PREOCUPACION",
                    "videos": 42,
                }
            ],
        }
    ]
}


@pytest.fixture
def env(tmp_path):
    return {
        "DORI_PORTAL_SECRET_KEY": Fernet.generate_key().decode(),
        "DORI_PORTAL_DB": str(tmp_path / "portal.db"),
        "DORI_PORTAL_OVERLAY_PATH": str(OVERLAY),
        "DORI_PORTAL_COOKIE_SECURE": "false",
        "DORI_PORTAL_REQUIRE_2FA": "true",
        "DORI_PORTAL_SESSION_IDLE_S": "43200",
        "DORI_PORTAL_SESSION_ABSOLUTE_S": "604800",
        "DORI_PORTAL_LOCK_THRESHOLD": "5",
        "DORI_PORTAL_LOCK_S": "900",
        "DORI_PORTAL_IP_MAX_ATTEMPTS": "20",
        "DORI_PORTAL_IP_WINDOW_S": "600",
        "DORI_PORTAL_PASSWORD_MIN": "12",
        "DORI_PORTAL_HASH_CONCURRENCY": "4",
        **ESTUDIO_ENV,
        "DORI_LOG_PATH": str(tmp_path / "intervenciones.jsonl"),
        "DORI_IMAGES_DIR": str(_images_dir(tmp_path)),
    }


@pytest.fixture
def estudio_env(tmp_path):
    return {
        **ESTUDIO_ENV,
        "DORI_LOG_PATH": str(tmp_path / "intervenciones.jsonl"),
        "DORI_IMAGES_DIR": str(_images_dir(tmp_path)),
    }


def _images_dir(tmp_path):
    path = tmp_path / "imagenes"
    path.mkdir(exist_ok=True)
    return path


@pytest.fixture(autouse=True)
def _hash_concurrency():
    """La mayoría de los tests no ejercitan el límite de hashes concurrentes en sí
    (C1): create_app y la CLI lo configuran solos a partir de settings.hash_concurrency
    cuando arman una app real, pero muchos tests llaman a passwords.hash_password (vía
    users.create_user, por ejemplo) sin pasar por ninguno de los dos. Esta fixture les
    da un límite razonable por default; los tests que sí ejercitan el límite lo
    reconfiguran (o lo desconfiguran) explícitamente, y quedan protegidos igual, porque
    esta fixture vuelve a correr antes del próximo test."""
    passwords.configure_concurrency(8)
    yield


@pytest.fixture
def settings(env):
    return load_settings(env)


@pytest.fixture
def studio_factory(settings, estudio_env):
    """Arma un portal con el estudio configurado. `post` es siempre el simulado de
    OpenAI (guarda sus llamadas en `.calls`); `get` es inyectable para las tareas que
    lo necesitan (Task 6: clima). Vive acá (no en test_estudio.py) para que cualquier
    módulo de test lo use sin tener que reimportarlo — evita el shadowing de F811
    entre el fixture y el parámetro del mismo nombre en cada test que lo pide."""
    from types import SimpleNamespace

    from .test_estudio import FakeResponse

    def build(*, post=None, get=None):
        calls = []

        def default_post(url, *, headers, json, timeout):
            return FakeResponse(200, {"value": "ek_test", "expires_at": NOW + 120, "session": {}})

        def wrapped_post(url, *, headers, json, timeout):
            calls.append({"url": url, "headers": headers, "json": json})
            return (post or default_post)(url, headers=headers, json=json, timeout=timeout)

        def default_get(url, *, params, timeout, headers=None):
            # Los datos del día se consultan al mintear: sin `get` propio, el test ve los
            # contratos de referencia (con la clave correcta) en vez de salir a internet.
            routes = {
                ESTUDIO_ENV["DORI_TIPO_CAMBIO_URL"]: (None, EXCHANGE_PAYLOAD),
                ESTUDIO_ENV["DORI_PORTADAS_URL"]: (
                    ESTUDIO_ENV["DORI_PORTADAS_API_KEY"],
                    PORTADAS_PAYLOAD,
                ),
                ESTUDIO_ENV["DORI_TRENDS_URL"]: (
                    ESTUDIO_ENV["DORI_TRENDS_API_KEY"],
                    TRENDS_PAYLOAD,
                ),
            }
            if url not in routes:
                raise AssertionError(f"get inesperado: {url}")
            key, payload = routes[url]
            if key is not None and (headers or {}).get("X-Api-Key") != key:
                return FakeResponse(401, {})
            return FakeResponse(200, payload)

        clock = Clock(NOW)
        app = create_app(
            settings,
            clock=clock,
            post=wrapped_post,
            get=get or default_get,
            estudio_env=estudio_env,
        )
        return SimpleNamespace(
            app=app,
            clock=clock,
            settings=settings,
            calls=calls,
            client=lambda: TestClient(app, follow_redirects=False),
        )

    return build


@pytest.fixture
def conn(settings):
    from dori_portal import db

    connection = db.connect(settings.db_path)
    db.migrate(connection)
    yield connection
    connection.close()


@pytest.fixture
def user_id(conn):
    cursor = conn.execute(
        "INSERT INTO users (email, password_hash, role, created_at)"
        " VALUES ('ana@ejemplo.com', 'x', 'viewer', 1000)"
    )
    return cursor.lastrowid
