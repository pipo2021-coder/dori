import pytest
from dori_portal.config import ConfigError, load_settings


def test_loads_every_value_from_env(env):
    s = load_settings(env)
    assert s.db_path == env["DORI_PORTAL_DB"]
    assert s.cookie_secure is False
    assert (s.session_idle_s, s.session_absolute_s) == (43200, 604800)
    assert (s.lock_threshold, s.lock_s) == (5, 900)
    assert (s.ip_max_attempts, s.ip_window_s) == (20, 600)
    assert s.password_min == 12
    assert s.hash_concurrency == 4


def test_hash_concurrency_must_be_a_positive_integer(env):
    with pytest.raises(ConfigError, match="DORI_PORTAL_HASH_CONCURRENCY"):
        load_settings({**env, "DORI_PORTAL_HASH_CONCURRENCY": "0"})


def test_cookie_names_depend_on_secure_flag(env):
    assert load_settings(env).session_cookie == "dori_session"
    assert load_settings(env).csrf_cookie == "dori_csrf"
    secure = load_settings({**env, "DORI_PORTAL_COOKIE_SECURE": "true"})
    assert secure.session_cookie == "__Host-dori_session"
    assert secure.csrf_cookie == "__Host-dori_csrf"


def test_missing_variables_are_all_named(env):
    del env["DORI_PORTAL_LOCK_S"]
    env["DORI_PORTAL_DB"] = "  "
    with pytest.raises(ConfigError) as error:
        load_settings(env)
    assert "DORI_PORTAL_LOCK_S" in str(error.value)
    assert "DORI_PORTAL_DB" in str(error.value)


def test_invalid_secret_key_refuses_to_start(env):
    with pytest.raises(ConfigError, match="Fernet"):
        load_settings({**env, "DORI_PORTAL_SECRET_KEY": "no-es-una-clave"})


@pytest.mark.parametrize("value", ["0", "-5", "doce", "1.5", "²³", "١٢"])
def test_thresholds_must_be_positive_integers(env, value):
    with pytest.raises(ConfigError, match="DORI_PORTAL_PASSWORD_MIN"):
        load_settings({**env, "DORI_PORTAL_PASSWORD_MIN": value})


@pytest.mark.parametrize("value", ["²³", "١٢"])
def test_non_ascii_digits_never_reach_the_error_message(env, value):
    with pytest.raises(ConfigError) as error:
        load_settings({**env, "DORI_PORTAL_PASSWORD_MIN": value})
    assert value not in str(error.value)


def test_cookie_secure_must_be_true_or_false(env):
    with pytest.raises(ConfigError, match="DORI_PORTAL_COOKIE_SECURE"):
        load_settings({**env, "DORI_PORTAL_COOKIE_SECURE": "si"})
    with pytest.raises(ConfigError, match="DORI_PORTAL_REQUIRE_2FA"):
        load_settings({**env, "DORI_PORTAL_REQUIRE_2FA": "no"})
    assert load_settings({**env, "DORI_PORTAL_REQUIRE_2FA": "False"}).require_2fa is False


def test_error_never_echoes_the_secret(env):
    env["DORI_PORTAL_SECRET_KEY"] = "clave-rota-que-no-debe-verse"
    with pytest.raises(ConfigError) as error:
        load_settings(env)
    assert "clave-rota" not in str(error.value)
