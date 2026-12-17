"""Configuración del estudio. Igual que la del portal: todo del entorno, sin defaults."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class EstudioConfigError(Exception):
    """El entorno no alcanza para el estudio. El mensaje nunca incluye valores."""


_TEXT_VARS = {
    "openai_api_key": "OPENAI_API_KEY",
    "realtime_model": "DORI_REALTIME_MODEL",
    "realtime_voice": "DORI_REALTIME_VOICE",
    "transcribe_model": "DORI_TRANSCRIBE_MODEL",
    "persona_path": "DORI_PERSONA_PATH",
    "log_path": "DORI_LOG_PATH",
    "timezone": "DORI_TIMEZONE",
    "search_model": "DORI_SEARCH_MODEL",
    # Esfuerzo de razonamiento de la búsqueda (2026-09-24): con el de por defecto gpt-5.5
    # tardaba ~10 s y se cortaba en el tope; con "low", ~6 s y noticias igual de actuales.
    "search_effort": "DORI_SEARCH_EFFORT",
    # Quién hace buscar_web (ADR 2026-09-24, CLAUDE.md §2): "perplexity" u "openai".
    "search_provider": "DORI_SEARCH_PROVIDER",
    "image_model": "DORI_IMAGE_MODEL",
    "images_dir": "DORI_IMAGES_DIR",
    "cost_search_usd": "DORI_COSTO_BUSQUEDA_USD",
    "cost_image_usd": "DORI_COSTO_IMAGEN_USD",
    "wake_word": "DORI_WAKE_WORD",
    "cost_max_program_usd": "DORI_COSTO_MAX_PROGRAMA_USD",
    # Escucha barata (spec §3): el costo ya no es "un minuto de audio" — la sesión que
    # oye cobra por minuto conectado (barata) y la que habla cobra por respuesta.
    "cost_listen_min_usd": "DORI_COSTO_ESCUCHA_MIN_USD",
    "cost_response_usd": "DORI_COSTO_RESPUESTA_USD",
    # Conversación por botón (spec 2026-09-20 §2/§5): vuelve la tarifa por minuto de
    # audio de entrada, porque dentro de una conversación el micrófono SÍ entra a la
    # sesión de voz. Fuera de ella no se cobra: no hay pista, no hay RTP.
    "cost_audio_min_usd": "DORI_COSTO_AUDIO_MIN_USD",
    # Tipo de cambio oficial y UFV del BCB, cargados en las instrucciones de la sesión
    # (agent/exchange.py): DORI los tiene sin tener que buscarlos.
    "exchange_url": "DORI_TIPO_CAMBIO_URL",
    # Portadas de Automatizacion y temas de trends (spec 2026-09-23-datos-del-dia):
    # endpoints de solo lectura con API key propia, precargados en las instrucciones.
    "portadas_url": "DORI_PORTADAS_URL",
    "portadas_api_key": "DORI_PORTADAS_API_KEY",
    "trends_url": "DORI_TRENDS_URL",
    "trends_api_key": "DORI_TRENDS_API_KEY",
}
_INT_VARS = {
    "max_words": "DORI_LLM_MAX_WORDS",
    # Tope cuando le piden leer, detallar o enumerar (la portada, los temas de un lugar):
    # la charla sigue en max_words (pedido del usuario, 2026-09-24).
    "max_words_long": "DORI_LLM_MAX_WORDS_LARGO",
    "max_output_tokens": "DORI_MAX_OUTPUT_TOKENS",
    "response_max_s": "DORI_RESPUESTA_MAX_S",
    "turn_timeout_s": "DORI_TURNO_TIMEOUT_S",
    "budget_first_audio_ms": "DORI_BUDGET_FIRST_AUDIO",
    "budget_cut_ms": "DORI_BUDGET_CUT",
    "client_secret_ttl_s": "DORI_CLIENT_SECRET_TTL_S",
    "tool_timeout_search_s": "DORI_TOOL_TIMEOUT_SEARCH_S",
    "tool_timeout_weather_s": "DORI_TOOL_TIMEOUT_WEATHER_S",
    "tool_timeout_image_s": "DORI_TOOL_TIMEOUT_IMAGE_S",
    "tool_watchdog_margin_s": "DORI_TOOL_WATCHDOG_MARGIN_S",
    "tools_max_program": "DORI_HERRAMIENTAS_MAX_PROGRAMA",
    "images_max_program": "DORI_IMAGENES_MAX_PROGRAMA",
    "tool_output_max_chars": "DORI_TOOL_OUTPUT_MAX_CHARS",
    "search_max_words": "DORI_SEARCH_MAX_WORDS",
    "reconnect_max": "DORI_RECONNECT_MAX",
    "overlay_poll_ms": "DORI_OVERLAY_POLL_MS",
    "tool_max_per_response": "DORI_TOOL_MAX_PER_RESPONSE",
    # Conversación por botón (spec §2): segundos sin que hable nadie tras los cuales la
    # conversación se cierra sola. No es política de aire (el kill switch es Silenciar):
    # es que el micrófono no puede quedarse dentro de la sesión de voz toda la noche.
    "conversation_timeout_s": "DORI_CONVERSACION_TIMEOUT_S",
    # Cuántos segundos queda una imagen generada en pantalla antes de quitarse sola
    # (el operador puede quitarla antes con "Quitar de pantalla").
    "image_screen_s": "DORI_IMAGEN_PANTALLA_S",
    # Velocidad de la voz de DORI en caracteres por segundo: los subtítulos salen a este
    # ritmo desde que empieza a sonar (medido al aire 2026-09-24: mediana 14,6).
    "subtitles_cps": "DORI_SUBTITULOS_CPS",
    # Tope de la consulta del tipo de cambio (corre al mintear la sesión: un Iniciar o
    # una reconexión nunca espera más que esto) y cada cuánto se vuelve a consultar.
    "exchange_timeout_s": "DORI_TIPO_CAMBIO_TIMEOUT_S",
    "exchange_cache_s": "DORI_TIPO_CAMBIO_CACHE_S",
    # Tope por fuente (las dos se consultan en paralelo con el tipo de cambio) y cada
    # cuánto se vuelven a consultar.
    "datos_timeout_s": "DORI_DATOS_TIMEOUT_S",
    "datos_cache_s": "DORI_DATOS_CACHE_S",
}
_WAKE_VARIANTS = "DORI_WAKE_VARIANTS"
# Costos en dólares por llamada (o por programa/minuto), guardados como texto (Decimal)
# para no perder precisión con floats. No son política de aire: son la referencia para
# sumar el gasto del programa (CLAUDE.md §2, spec de escucha continua §6).
_COST_VARS = (
    "cost_search_usd",
    "cost_image_usd",
    "cost_max_program_usd",
    "cost_listen_min_usd",
    "cost_response_usd",
    "cost_audio_min_usd",
)
# Niveles de razonamiento que acepta la Responses API junto con web_search ("minimal" no
# admite herramientas).
_SEARCH_EFFORTS = ("low", "medium", "high")
_SEARCH_PROVIDERS = ("perplexity", "openai")
# Presets de la Agent API de Perplexity (fast ≈ el Sonar de antes, low ≈ Sonar Pro).
_SEARCH_PRESETS = ("fast", "low", "medium", "high")
_PERPLEXITY_KEY, _SEARCH_PRESET = "PERPLEXITY_API_KEY", "DORI_SEARCH_PRESET"
# Límites de expires_after.seconds que acepta OpenAI para una clave efímera.
_SECRET_TTL_MIN_S, _SECRET_TTL_MAX_S = 10, 7200


def parse_nonnegative_decimal(raw: str) -> Decimal:
    """Un costo en dólares, como texto (nunca float: perdería precisión). Nunca NaN,
    nunca Infinity, nunca negativo. Minor (ronda 1): compartida entre esta función (al
    cargar DORI_COSTO_*) y estudio.ProgramStopRequest.cost_usd (lo que manda el
    navegador al Detener) — misma regla, un solo lugar."""
    try:
        value = Decimal(raw)
        if not value.is_finite():
            # Decimal("NaN")/"Infinity" parsean bien pero no son un costo válido; y
            # comparar un NaN con `<` más abajo (fuera del try) vuelve a levantar
            # InvalidOperation sin capturar. Se corta acá, adentro del try.
            raise InvalidOperation
    except InvalidOperation as error:
        raise ValueError("tiene que ser un número decimal") from error
    if value < 0:
        raise ValueError("no puede ser negativo")
    return value


@dataclass(frozen=True)
class EstudioSettings:
    openai_api_key: str
    realtime_model: str
    realtime_voice: str
    transcribe_model: str
    persona_path: str
    log_path: str
    timezone: str
    max_words: int
    max_words_long: int
    max_output_tokens: int
    response_max_s: int
    turn_timeout_s: int
    budget_first_audio_ms: int
    budget_cut_ms: int
    client_secret_ttl_s: int
    search_model: str
    search_effort: str
    search_provider: str
    # Solo con DORI_SEARCH_PROVIDER=perplexity; con openai quedan vacías.
    perplexity_api_key: str
    search_preset: str
    image_model: str
    images_dir: str
    tool_timeout_search_s: int
    tool_timeout_weather_s: int
    tool_timeout_image_s: int
    tool_watchdog_margin_s: int
    tools_max_program: int
    images_max_program: int
    tool_output_max_chars: int
    search_max_words: int
    cost_search_usd: str
    cost_image_usd: str
    wake_word: str
    wake_variants: tuple[str, ...]
    cost_max_program_usd: str
    cost_listen_min_usd: str
    cost_response_usd: str
    cost_audio_min_usd: str
    reconnect_max: int
    overlay_poll_ms: int
    tool_max_per_response: int
    conversation_timeout_s: int
    image_screen_s: int
    subtitles_cps: int
    exchange_url: str
    exchange_timeout_s: int
    exchange_cache_s: int
    portadas_url: str
    portadas_api_key: str
    trends_url: str
    trends_api_key: str
    datos_timeout_s: int
    datos_cache_s: int


def load_estudio_settings(env: Mapping[str, str] | None = None) -> EstudioSettings:
    env = os.environ if env is None else env
    names = [*_TEXT_VARS.values(), *_INT_VARS.values(), _WAKE_VARIANTS]
    missing = [name for name in names if not env.get(name, "").strip()]
    if missing:
        raise EstudioConfigError("faltan variables de entorno: " + ", ".join(missing))

    numbers = {}
    for field, name in _INT_VARS.items():
        raw = env[name].strip()
        if not (raw.isascii() and raw.isdecimal()) or int(raw) <= 0:
            raise EstudioConfigError(f"{name} tiene que ser un entero mayor que cero")
        numbers[field] = int(raw)
    if numbers["max_words_long"] < numbers["max_words"]:
        raise EstudioConfigError(
            "DORI_LLM_MAX_WORDS_LARGO no puede ser menor que DORI_LLM_MAX_WORDS"
        )
    if not _SECRET_TTL_MIN_S <= numbers["client_secret_ttl_s"] <= _SECRET_TTL_MAX_S:
        raise EstudioConfigError(
            f"DORI_CLIENT_SECRET_TTL_S tiene que estar entre "
            f"{_SECRET_TTL_MIN_S} y {_SECRET_TTL_MAX_S}"
        )

    texts = {field: env[name].strip() for field, name in _TEXT_VARS.items()}
    # Minor (ronda 1): en minúsculas, igual que wake_variants — el navegador compara
    # contra la transcripción tal cual la devuelve OpenAI, sin normalizar de su lado.
    texts["wake_word"] = texts["wake_word"].lower()

    # I1: sin esto, un DORI_PERSONA_PATH roto solo se nota cuando estudio.register()
    # llama a prompt.load_persona() — y eso corre dentro de create_app(), así que un
    # FileNotFoundError ahí tira abajo TODO el portal, no solo /estudio. Falla acá para
    # que create_app pueda capturar EstudioConfigError y arrancar con el estudio
    # desactivado. El mensaje nombra la variable, nunca la ruta (puede ser interna del
    # servidor).
    persona_file = Path(texts["persona_path"])
    if not persona_file.is_file() or not os.access(persona_file, os.R_OK):
        raise EstudioConfigError(f"{_TEXT_VARS['persona_path']} no existe o no se puede leer")

    # I5: si el directorio del espejo JSONL no existe o no se puede escribir, mejor que
    # el estudio no arranque a que el primer cierre de turno falle a mitad de camino
    # (la fila ya cerrada en SQLite, sin línea de espejo). Mismo criterio: se nombra la
    # variable, nunca la ruta.
    log_dir = Path(texts["log_path"]).parent
    if not log_dir.is_dir() or not os.access(log_dir, os.W_OK):
        raise EstudioConfigError(
            f"el directorio de {_TEXT_VARS['log_path']} no existe o no se puede escribir"
        )

    # Misma comprobación que DORI_LOG_PATH: las imágenes generadas se escriben ahí, y
    # es mejor que el estudio no arranque a que la primera generación falle a mitad de
    # camino con la llamada ya registrada.
    images_dir = Path(texts["images_dir"])
    if not images_dir.is_dir() or not os.access(images_dir, os.W_OK):
        raise EstudioConfigError(f"{_TEXT_VARS['images_dir']} no existe o no se puede escribir")

    # I6 (finding importante 1): today() usa esta zona para decidir la fecha de "hoy"
    # que se le pasa a buscar_web. Sin esto, today() quedaba fijo en UTC — a las 20:00
    # en La Paz (UTC-4) ya es "mañana" en UTC, y la búsqueda de "noticias de hoy" se
    # armaba con la fecha equivocada. Se valida acá, contra la base de datos real de
    # zonas horarias (zoneinfo), para fallar en el arranque y no en el primer turno.
    try:
        ZoneInfo(texts["timezone"])
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise EstudioConfigError(
            f"{_TEXT_VARS['timezone']} tiene que ser una zona horaria válida"
        ) from error

    if texts["search_effort"] not in _SEARCH_EFFORTS:
        raise EstudioConfigError(
            f"{_TEXT_VARS['search_effort']} tiene que ser uno de: " + ", ".join(_SEARCH_EFFORTS)
        )

    if texts["search_provider"] not in _SEARCH_PROVIDERS:
        raise EstudioConfigError(
            f"{_TEXT_VARS['search_provider']} tiene que ser uno de: " + ", ".join(_SEARCH_PROVIDERS)
        )
    texts["perplexity_api_key"] = env.get(_PERPLEXITY_KEY, "").strip()
    texts["search_preset"] = env.get(_SEARCH_PRESET, "").strip()
    if texts["search_provider"] == "perplexity":
        # Obligatorias solo con Perplexity. El mensaje nombra la variable, nunca la clave.
        for name, field in (
            (_PERPLEXITY_KEY, "perplexity_api_key"),
            (_SEARCH_PRESET, "search_preset"),
        ):
            if not texts[field]:
                raise EstudioConfigError(f"falta la variable de entorno {name}")
        if texts["search_preset"] not in _SEARCH_PRESETS:
            raise EstudioConfigError(
                f"{_SEARCH_PRESET} tiene que ser uno de: " + ", ".join(_SEARCH_PRESETS)
            )

    # Todo lo que se consulta al mintear termina en el prompt: solo por HTTPS.
    for field in ("exchange_url", "portadas_url", "trends_url"):
        if not texts[field].startswith("https://"):
            raise EstudioConfigError(f"{_TEXT_VARS[field]} tiene que ser una URL https")

    # Los costos viajan como texto (Decimal) para no perder precisión con floats. Se
    # normalizan acá para que el resto del código siempre vea la misma forma.
    for field in _COST_VARS:
        name = _TEXT_VARS[field]
        try:
            texts[field] = str(parse_nonnegative_decimal(texts[field]))
        except ValueError as error:
            raise EstudioConfigError(f"{name} {error}") from error

    # La palabra de disparo y sus variantes viajan en minúsculas: el navegador compara
    # contra la transcripción tal cual la devuelve OpenAI, sin normalizar mayúsculas de
    # su lado (spec de escucha continua §7).
    variants = tuple(
        piece.strip().lower() for piece in env[_WAKE_VARIANTS].split(",") if piece.strip()
    )
    if not variants:
        raise EstudioConfigError(f"{_WAKE_VARIANTS} tiene que traer al menos una palabra")

    # Hallazgo importante 2 (revisión final): la palabra "oficial" (DORI_WAKE_WORD) no
    # disparaba NADA por su cuenta — la plantilla solo vuelca `data-wake-variants` y
    # wake.js compara contra esa lista, así que un DORI_WAKE_VARIANTS="dory,doris"
    # dejaba a DORI sorda a "dori". Se fusiona acá, una sola vez, para que todo lo que
    # lea `wake_variants` (la página, POST /estudio/programas) vea la misma lista: la
    # palabra oficial primero, sin repetirla si ya venía entre las variantes.
    variants = tuple(dict.fromkeys((texts["wake_word"], *variants)))

    return EstudioSettings(**texts, **numbers, wake_variants=variants)
