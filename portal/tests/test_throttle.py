from dori_portal import throttle

NOW = 2_000_000


def user(conn, user_id):
    return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def fail(conn, settings, user_id, times, now=NOW):
    for _ in range(times):
        throttle.register_failure(conn, user_id, now=now, settings=settings)


def test_below_the_threshold_the_account_stays_open(conn, settings, user_id):
    fail(conn, settings, user_id, settings.lock_threshold - 1)
    assert throttle.is_locked(user(conn, user_id), NOW) is False


def test_threshold_locks_for_the_configured_time(conn, settings, user_id):
    fail(conn, settings, user_id, settings.lock_threshold)
    assert throttle.is_locked(user(conn, user_id), NOW) is True
    assert throttle.is_locked(user(conn, user_id), NOW + settings.lock_s - 1) is True
    assert throttle.is_locked(user(conn, user_id), NOW + settings.lock_s) is False


def test_after_the_lock_the_count_starts_again(conn, settings, user_id):
    fail(conn, settings, user_id, settings.lock_threshold)
    later = NOW + settings.lock_s
    fail(conn, settings, user_id, settings.lock_threshold - 1, now=later)
    assert throttle.is_locked(user(conn, user_id), later) is False


def test_success_resets_the_counter(conn, settings, user_id):
    fail(conn, settings, user_id, settings.lock_threshold - 1)
    throttle.register_success(conn, user_id)
    fail(conn, settings, user_id, settings.lock_threshold - 1)
    assert throttle.is_locked(user(conn, user_id), NOW) is False


def test_ip_limit_within_a_window(conn, settings):
    for _ in range(settings.ip_max_attempts):
        assert throttle.ip_allowed(conn, "10.0.0.9", now=NOW, settings=settings) is True
        throttle.register_ip_attempt(conn, "10.0.0.9", now=NOW, settings=settings)
    assert throttle.ip_allowed(conn, "10.0.0.9", now=NOW, settings=settings) is False
    assert throttle.ip_allowed(conn, "10.0.0.10", now=NOW, settings=settings) is True


def test_ip_window_resets(conn, settings):
    for _ in range(settings.ip_max_attempts):
        throttle.register_ip_attempt(conn, "10.0.0.9", now=NOW, settings=settings)
    later = NOW + settings.ip_window_s
    assert throttle.ip_allowed(conn, "10.0.0.9", now=later, settings=settings) is True
    throttle.register_ip_attempt(conn, "10.0.0.9", now=later, settings=settings)
    row = conn.execute("SELECT * FROM ip_attempts WHERE ip = '10.0.0.9'").fetchone()
    assert (row["window_start"], row["count"]) == (later, 1)


def test_long_ip_is_still_rate_limited(conn, settings):
    long_ip = "9" * 100
    for _ in range(settings.ip_max_attempts):
        assert throttle.ip_allowed(conn, long_ip, now=NOW, settings=settings) is True
        throttle.register_ip_attempt(conn, long_ip, now=NOW, settings=settings)
    assert throttle.ip_allowed(conn, long_ip, now=NOW, settings=settings) is False


def test_long_ips_sharing_a_prefix_count_as_the_same_key(conn, settings):
    prefix = "8" * 64
    first = prefix + "aaaa"
    second = prefix + "bbbb"
    for _ in range(settings.ip_max_attempts):
        throttle.register_ip_attempt(conn, first, now=NOW, settings=settings)
    assert throttle.ip_allowed(conn, second, now=NOW, settings=settings) is False


def test_mark_ip_blocked_is_true_only_the_first_time_in_the_window(conn, settings):
    # M6: con la IP ya bloqueada, cada intento no puede escribir su propia fila de
    # auditoría — crecimiento sin tope provocado por un anónimo. Solo la transición a
    # bloqueado (el primer rechazo de la ventana) cuenta.
    for _ in range(settings.ip_max_attempts):
        throttle.register_ip_attempt(conn, "10.0.0.9", now=NOW, settings=settings)
    assert throttle.mark_ip_blocked(conn, "10.0.0.9", now=NOW, settings=settings) is True
    for _ in range(5):
        assert throttle.mark_ip_blocked(conn, "10.0.0.9", now=NOW, settings=settings) is False


def test_mark_ip_blocked_resets_with_a_new_window(conn, settings):
    for _ in range(settings.ip_max_attempts):
        throttle.register_ip_attempt(conn, "10.0.0.9", now=NOW, settings=settings)
    assert throttle.mark_ip_blocked(conn, "10.0.0.9", now=NOW, settings=settings) is True
    later = NOW + settings.ip_window_s
    throttle.register_ip_attempt(conn, "10.0.0.9", now=later, settings=settings)
    # Ventana nueva, cupo nuevo: la próxima vez que se bloquee cuenta como primera vez.
    for _ in range(settings.ip_max_attempts - 1):
        throttle.register_ip_attempt(conn, "10.0.0.9", now=later, settings=settings)
    assert throttle.mark_ip_blocked(conn, "10.0.0.9", now=later, settings=settings) is True
