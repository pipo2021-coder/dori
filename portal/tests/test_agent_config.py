import pytest
from dori_portal.agent.config import EstudioConfigError, load_estudio_settings

REQUIRED = [
    "OPENAI_API_KEY",
    "DORI_REALTIME_MODEL",
    "DORI_REALTIME_VOICE",
    "DORI_TRANSCRIBE_MODEL",
    "DORI_LLM_MAX_WORDS",
    "DORI_MAX_OUTPUT_TOKENS",
    "DORI_RESPUESTA_MAX_S",
    "DORI_TURNO_TIMEOUT_S",
    "DORI_PERSONA_PATH",
    "DORI_LOG_PATH",
    "DORI_BUDGET_FIRST_AUDIO",
    "DORI_BUDGET_CUT",
    "DORI_CLIENT_SECRET_TTL_S",
    "DORI_TIMEZONE",
]


def test_loads_every_field(estudio_env):
    s = load_estudio_settings(estudio_env)
    assert s.realtime_model == "gpt-realtime-2.1" and s.realtime_voice == "marin"
    assert (s.max_words, s.max_output_tokens, s.response_max_s, s.turn_timeout_s) == (
        40,
        300,
        12,
        60,
    )
    assert (
        s.budget_first_audio_ms == 900 and s.budget_cut_ms == 200 and s.client_secret_ttl_s == 120
    )
    assert s.openai_api_key == "sk-test-no-es-real"


@pytest.mark.parametrize("name", REQUIRED)
def test_every_variable_is_required_and_named_without_its_value(estudio_env, name):
    broken = {k: v for k, v in estudio_env.items() if k != name}
    with pytest.raises(EstudioConfigError) as error:
        load_estudio_settings(broken)
    assert name in str(error.value) and "sk-test" not in str(error.value)


@pytest.mark.parametrize("name", ["DORI_LLM_MAX_WORDS", "DORI_TURNO_TIMEOUT_S", "DORI_BUDGET_CUT"])
def test_numbers_must_be_positive_ascii_integers(estudio_env, name):
    for bad in ("0", "-5", "abc", "１２"):
        with pytest.raises(EstudioConfigError, match=name):
            load_estudio_settings({**estudio_env, name: bad})


def test_client_secret_ttl_within_openai_limits(estudio_env):
    for bad in ("5", "7201"):
        with pytest.raises(EstudioConfigError, match="DORI_CLIENT_SECRET_TTL_S"):
            load_estudio_settings({**estudio_env, "DORI_CLIENT_SECRET_TTL_S": bad})


def test_timezone_loads_and_is_validated_as_a_real_zoneinfo_name(estudio_env):
    s = load_estudio_settings(estudio_env)
    assert s.timezone == "America/La_Paz"
    with pytest.raises(EstudioConfigError, match="DORI_TIMEZONE"):
        load_estudio_settings({**estudio_env, "DORI_TIMEZONE": "no/existe"})


def test_a_missing_persona_file_does_not_take_down_the_whole_portal(estudio_env, tmp_path):
    # I1: antes, load_persona corría dentro de estudio.register() y un archivo
    # inexistente tiraba abajo create_app entero (FileNotFoundError sin capturar).
    # load_estudio_settings tiene que fallar acá, temprano, para que create_app caiga
    # en "estudio no configurado" en vez de no arrancar.
    missing = str(tmp_path / "no-existe.md")
    with pytest.raises(EstudioConfigError) as error:
        load_estudio_settings({**estudio_env, "DORI_PERSONA_PATH": missing})
    assert "DORI_PERSONA_PATH" in str(error.value)
    # El mensaje nombra la variable, nunca el valor (que podría llevar una ruta interna
    # del servidor).
    assert missing not in str(error.value)


def test_a_persona_path_that_is_a_directory_is_also_rejected(estudio_env, tmp_path):
    directory = tmp_path / "una-carpeta"
    directory.mkdir()
    with pytest.raises(EstudioConfigError, match="DORI_PERSONA_PATH"):
        load_estudio_settings({**estudio_env, "DORI_PERSONA_PATH": str(directory)})


def test_a_log_directory_that_does_not_exist_is_rejected_up_front(estudio_env, tmp_path):
    # I5: si el directorio de DORI_LOG_PATH no existe (o no se puede escribir), mejor
    # que el estudio no arranque a que el primer cierre de turno falle a mitad de
    # camino con la fila ya cerrada en SQLite pero sin espejo en el log.
    missing_dir = str(tmp_path / "no-existe" / "intervenciones.jsonl")
    with pytest.raises(EstudioConfigError) as error:
        load_estudio_settings({**estudio_env, "DORI_LOG_PATH": missing_dir})
    assert "DORI_LOG_PATH" in str(error.value)
    assert missing_dir not in str(error.value)


TOOL_REQUIRED = [
    "DORI_SEARCH_MODEL",
    "DORI_IMAGE_MODEL",
    "DORI_IMAGES_DIR",
    "DORI_TOOL_TIMEOUT_SEARCH_S",
    "DORI_TOOL_TIMEOUT_WEATHER_S",
    "DORI_TOOL_TIMEOUT_IMAGE_S",
    "DORI_TOOL_WATCHDOG_MARGIN_S",
    "DORI_HERRAMIENTAS_MAX_PROGRAMA",
    "DORI_IMAGENES_MAX_PROGRAMA",
    "DORI_TOOL_OUTPUT_MAX_CHARS",
    "DORI_SEARCH_MAX_WORDS",
    "DORI_COSTO_BUSQUEDA_USD",
    "DORI_COSTO_IMAGEN_USD",
    "DORI_TIPO_CAMBIO_URL",
    "DORI_TIPO_CAMBIO_TIMEOUT_S",
    "DORI_TIPO_CAMBIO_CACHE_S",
    "DORI_PORTADAS_URL",
    "DORI_PORTADAS_API_KEY",
    "DORI_TRENDS_URL",
    "DORI_TRENDS_API_KEY",
    "DORI_DATOS_TIMEOUT_S",
    "DORI_DATOS_CACHE_S",
]


def test_tool_settings_load(estudio_env):
    s = load_estudio_settings(estudio_env)
    assert s.search_model == "gpt-5.5" and s.image_model == "gpt-image-1.5"
    assert (s.tool_timeout_search_s, s.tool_timeout_weather_s, s.tool_timeout_image_s) == (8, 3, 40)
    assert s.tool_watchdog_margin_s == 5
    assert (s.tools_max_program, s.images_max_program) == (60, 10)
    assert (s.tool_output_max_chars, s.search_max_words) == (900, 60)
    assert (s.cost_search_usd, s.cost_image_usd) == ("0.02", "0.03")


@pytest.mark.parametrize("name", TOOL_REQUIRED)
def test_tool_variables_are_required(estudio_env, name):
    with pytest.raises(EstudioConfigError, match=name):
        load_estudio_settings({k: v for k, v in estudio_env.items() if k != name})


def test_images_dir_must_be_writable_and_costs_decimal(estudio_env, tmp_path):
    with pytest.raises(EstudioConfigError, match="DORI_IMAGES_DIR"):
        load_estudio_settings({**estudio_env, "DORI_IMAGES_DIR": str(tmp_path / "no" / "existe")})
    for bad in ("abc", "-1", "0,03", "NaN", "Infinity", "-Infinity"):
        with pytest.raises(EstudioConfigError, match="DORI_COSTO_IMAGEN_USD"):
            load_estudio_settings({**estudio_env, "DORI_COSTO_IMAGEN_USD": bad})


# Escucha continua (spec 2026-09-18-escucha-continua-design.md §7): las variables
# nuevas de la sesión persistente y el disparador por voz. Escucha barata (spec §3)
# parte el costo del audio en dos: la sesión que oye cobra por minuto conectado y la
# que habla cobra por respuesta — DORI_COSTO_AUDIO_MIN_USD ya no existe.
CONTINUOUS_REQUIRED = [
    "DORI_WAKE_WORD",
    "DORI_WAKE_VARIANTS",
    "DORI_COSTO_MAX_PROGRAMA_USD",
    "DORI_COSTO_ESCUCHA_MIN_USD",
    "DORI_COSTO_RESPUESTA_USD",
    "DORI_RECONNECT_MAX",
    "DORI_OVERLAY_POLL_MS",
    "DORI_TOOL_MAX_PER_RESPONSE",
]


@pytest.mark.parametrize("name", CONTINUOUS_REQUIRED)
def test_continuous_listening_variables_are_required(estudio_env, name):
    with pytest.raises(EstudioConfigError, match=name):
        load_estudio_settings({k: v for k, v in estudio_env.items() if k != name})


def test_continuous_listening_settings_load(estudio_env):
    s = load_estudio_settings(estudio_env)
    assert s.wake_word == "dori"
    assert s.wake_variants == ("dori", "dory", "doris")
    assert (s.cost_max_program_usd, s.cost_listen_min_usd, s.cost_response_usd) == (
        "12",
        "0.003",
        "0.02",
    )
    assert (s.reconnect_max, s.overlay_poll_ms, s.tool_max_per_response) == (3, 300, 3)


def test_wake_variants_are_split_stripped_and_lowercased(estudio_env):
    s = load_estudio_settings({**estudio_env, "DORI_WAKE_VARIANTS": "Dori, DORY ,doris"})
    assert s.wake_variants == ("dori", "dory", "doris")


def test_wake_word_is_lowercased(estudio_env):
    s = load_estudio_settings({**estudio_env, "DORI_WAKE_WORD": "Dori"})
    assert s.wake_word == "dori"


def test_wake_word_is_always_one_of_the_variants(estudio_env):
    # Hallazgo importante 2 (revisión final): la plantilla solo vuelca las VARIANTES y
    # wake.js compara contra esa lista — con la palabra oficial afuera, DORI se quedaba
    # sorda justo a su propio nombre. Va primera y no se duplica si ya venía en la lista.
    s = load_estudio_settings({**estudio_env, "DORI_WAKE_VARIANTS": "dory,doris"})
    assert s.wake_variants == ("dori", "dory", "doris")

    repeated = load_estudio_settings({**estudio_env, "DORI_WAKE_VARIANTS": "doris,Dori,dory"})
    assert repeated.wake_variants == ("dori", "doris", "dory")

    other = load_estudio_settings(
        {**estudio_env, "DORI_WAKE_WORD": "Nora", "DORI_WAKE_VARIANTS": "nori"}
    )
    assert other.wake_variants == ("nora", "nori")


def test_wake_variants_cannot_be_blank_entries_only(estudio_env):
    with pytest.raises(EstudioConfigError, match="DORI_WAKE_VARIANTS"):
        load_estudio_settings({**estudio_env, "DORI_WAKE_VARIANTS": " , , "})


@pytest.mark.parametrize(
    "name", ["DORI_RECONNECT_MAX", "DORI_OVERLAY_POLL_MS", "DORI_TOOL_MAX_PER_RESPONSE"]
)
def test_continuous_listening_numbers_must_be_positive_ascii_integers(estudio_env, name):
    for bad in ("0", "-5", "abc"):
        with pytest.raises(EstudioConfigError, match=name):
            load_estudio_settings({**estudio_env, name: bad})


def test_continuous_listening_costs_are_decimal(estudio_env):
    for bad in ("abc", "-1", "NaN"):
        with pytest.raises(EstudioConfigError, match="DORI_COSTO_MAX_PROGRAMA_USD"):
            load_estudio_settings({**estudio_env, "DORI_COSTO_MAX_PROGRAMA_USD": bad})
        with pytest.raises(EstudioConfigError, match="DORI_COSTO_ESCUCHA_MIN_USD"):
            load_estudio_settings({**estudio_env, "DORI_COSTO_ESCUCHA_MIN_USD": bad})
        with pytest.raises(EstudioConfigError, match="DORI_COSTO_RESPUESTA_USD"):
            load_estudio_settings({**estudio_env, "DORI_COSTO_RESPUESTA_USD": bad})


# Conversación por botón (spec 2026-09-20 §5): el silencio que cierra la conversación
# sola y la tarifa del audio de entrada, que vuelve porque dentro de una conversación el
# micrófono SÍ entra a la sesión de voz.
CONVERSATION_REQUIRED = [
    "DORI_CONVERSACION_TIMEOUT_S",
    "DORI_COSTO_AUDIO_MIN_USD",
    "DORI_IMAGEN_PANTALLA_S",
]


@pytest.mark.parametrize("name", CONVERSATION_REQUIRED)
def test_conversation_variables_are_required(estudio_env, name):
    with pytest.raises(EstudioConfigError, match=name):
        load_estudio_settings({k: v for k, v in estudio_env.items() if k != name})


def test_conversation_settings_load(estudio_env):
    s = load_estudio_settings(estudio_env)
    assert s.conversation_timeout_s == 90
    assert s.cost_audio_min_usd == "0.06"


def test_conversation_timeout_must_be_a_positive_integer_and_the_rate_a_decimal(estudio_env):
    for bad in ("0", "-5", "abc", "90.5"):
        with pytest.raises(EstudioConfigError, match="DORI_CONVERSACION_TIMEOUT_S"):
            load_estudio_settings({**estudio_env, "DORI_CONVERSACION_TIMEOUT_S": bad})
    for bad in ("abc", "-1", "NaN", "Infinity"):
        with pytest.raises(EstudioConfigError, match="DORI_COSTO_AUDIO_MIN_USD"):
            load_estudio_settings({**estudio_env, "DORI_COSTO_AUDIO_MIN_USD": bad})


def test_operator_pass_variable_is_gone(estudio_env):
    # La regla de que nada sale sola sin dirección era la decisión vieja (etapa 1); la
    # spec de escucha continua la reemplaza (DORI responde sola al oír "Dori") — la
    # variable ya no existe ni se exige.
    assert "DORI_REQUIRE_OPERATOR_PASS" not in estudio_env
    load_estudio_settings(estudio_env)  # no revienta sin ella


def test_exchange_url_must_be_https(estudio_env):
    with pytest.raises(EstudioConfigError, match="DORI_TIPO_CAMBIO_URL"):
        load_estudio_settings({**estudio_env, "DORI_TIPO_CAMBIO_URL": "http://x.test/tc"})


@pytest.mark.parametrize("name", ["DORI_PORTADAS_URL", "DORI_TRENDS_URL"])
def test_daily_data_urls_must_be_https(estudio_env, name):
    with pytest.raises(EstudioConfigError, match=name):
        load_estudio_settings({**estudio_env, name: "http://x.test/datos"})


def test_missing_api_key_error_names_the_variable_not_the_value(estudio_env):
    env = {k: v for k, v in estudio_env.items() if k != "DORI_TRENDS_API_KEY"}
    with pytest.raises(EstudioConfigError) as error:
        load_estudio_settings(env)
    assert "DORI_TRENDS_API_KEY" in str(error.value)
    assert "clave-portadas-de-prueba" not in str(error.value)


def test_long_word_cap_is_required_and_not_below_the_normal_one(estudio_env):
    assert load_estudio_settings(estudio_env).max_words_long == 120
    with pytest.raises(EstudioConfigError, match="DORI_LLM_MAX_WORDS_LARGO"):
        load_estudio_settings(
            {k: v for k, v in estudio_env.items() if k != "DORI_LLM_MAX_WORDS_LARGO"}
        )
    with pytest.raises(EstudioConfigError, match="DORI_LLM_MAX_WORDS_LARGO"):
        load_estudio_settings({**estudio_env, "DORI_LLM_MAX_WORDS_LARGO": "30"})


def test_subtitle_pace_is_required(estudio_env):
    assert load_estudio_settings(estudio_env).subtitles_cps == 15
    with pytest.raises(EstudioConfigError, match="DORI_SUBTITULOS_CPS"):
        load_estudio_settings({k: v for k, v in estudio_env.items() if k != "DORI_SUBTITULOS_CPS"})


def test_search_effort_is_required_and_a_known_level(estudio_env):
    assert load_estudio_settings(estudio_env).search_effort == "low"
    with pytest.raises(EstudioConfigError, match="DORI_SEARCH_EFFORT"):
        load_estudio_settings({k: v for k, v in estudio_env.items() if k != "DORI_SEARCH_EFFORT"})
    with pytest.raises(EstudioConfigError, match="DORI_SEARCH_EFFORT"):
        load_estudio_settings({**estudio_env, "DORI_SEARCH_EFFORT": "rapidito"})


def test_search_provider_is_required_and_perplexity_needs_its_key_and_preset(estudio_env):
    assert load_estudio_settings(estudio_env).search_provider == "openai"
    with pytest.raises(EstudioConfigError, match="DORI_SEARCH_PROVIDER"):
        load_estudio_settings({**estudio_env, "DORI_SEARCH_PROVIDER": "google"})
    with pytest.raises(EstudioConfigError, match="DORI_SEARCH_PROVIDER"):
        load_estudio_settings({k: v for k, v in estudio_env.items() if k != "DORI_SEARCH_PROVIDER"})
    pplx = {**estudio_env, "DORI_SEARCH_PROVIDER": "perplexity"}
    s = load_estudio_settings(pplx)
    assert (s.search_preset, s.perplexity_api_key) == ("low", "pplx-test-no-es-real")
    for name in ("PERPLEXITY_API_KEY", "DORI_SEARCH_PRESET"):
        with pytest.raises(EstudioConfigError, match=name) as error:
            load_estudio_settings({k: v for k, v in pplx.items() if k != name})
        assert "pplx-test" not in str(error.value)
    with pytest.raises(EstudioConfigError, match="DORI_SEARCH_PRESET"):
        load_estudio_settings({**pplx, "DORI_SEARCH_PRESET": "turbo"})
    # Con OpenAI, la clave de Perplexity no hace falta.
    base = {
        k: v
        for k, v in estudio_env.items()
        if k not in ("PERPLEXITY_API_KEY", "DORI_SEARCH_PRESET")
    }
    assert load_estudio_settings(base).search_provider == "openai"
