import hashlib

from dori_portal import sessions

NOW = 1_000_000


def make(conn, settings, user_id, now=NOW, mfa=True):
    return sessions.create(
        conn,
        user_id,
        now=now,
        settings=settings,
        ip="10.0.0.1",
        user_agent="pytest",
        mfa_passed=mfa,
    )


def test_create_and_lookup(conn, settings, user_id):
    token = make(conn, settings, user_id)
    row = sessions.lookup(conn, token, now=NOW + 10, settings=settings)
    assert row["user_id"] == user_id
    assert row["mfa_passed"] == 1
    assert len(row["csrf_token"]) >= 32


def test_token_has_256_bits_and_is_never_stored_in_clear(conn, settings, user_id):
    token = make(conn, settings, user_id)
    assert len(token) >= 43  # 32 bytes en base64 url-safe
    stored = conn.execute("SELECT token_hash FROM sessions").fetchone()[0]
    assert stored == hashlib.sha256(token.encode()).hexdigest()
    dump = "\n".join(str(tuple(row)) for row in conn.execute("SELECT * FROM sessions"))
    assert token not in dump


def test_unknown_empty_or_missing_token(conn, settings, user_id):
    make(conn, settings, user_id)
    for token in (None, "", "no-existe"):
        assert sessions.lookup(conn, token, now=NOW, settings=settings) is None


def test_idle_expiry_deletes_the_session(conn, settings, user_id):
    token = make(conn, settings, user_id)
    late = NOW + settings.session_idle_s
    assert sessions.lookup(conn, token, now=late, settings=settings) is None
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


def test_activity_keeps_it_alive_until_the_absolute_limit(conn, settings, user_id):
    token = make(conn, settings, user_id)
    step = settings.session_idle_s - 60
    now = NOW
    while now + step < NOW + settings.session_absolute_s:
        now += step
        assert sessions.lookup(conn, token, now=now, settings=settings) is not None
    at_limit = NOW + settings.session_absolute_s
    assert sessions.lookup(conn, token, now=at_limit, settings=settings) is None


def test_rotate_changes_token_and_csrf_and_kills_the_old_one(conn, settings, user_id):
    old = make(conn, settings, user_id, mfa=False)
    before = sessions.lookup(conn, old, now=NOW, settings=settings)
    new = sessions.rotate(conn, before["id"], mfa_passed=True)
    assert new != old
    assert sessions.lookup(conn, old, now=NOW, settings=settings) is None
    after = sessions.lookup(conn, new, now=NOW, settings=settings)
    assert after["id"] == before["id"]
    assert after["mfa_passed"] == 1
    assert after["csrf_token"] != before["csrf_token"]


def test_revoke_and_revoke_all(conn, settings, user_id):
    first, second, third = (make(conn, settings, user_id) for _ in range(3))
    keep = sessions.lookup(conn, first, now=NOW, settings=settings)
    sessions.revoke_all(conn, user_id, except_session_id=keep["id"])
    assert sessions.lookup(conn, first, now=NOW, settings=settings) is not None
    assert sessions.lookup(conn, second, now=NOW, settings=settings) is None
    assert sessions.lookup(conn, third, now=NOW, settings=settings) is None
    sessions.revoke(conn, keep["id"])
    assert sessions.lookup(conn, first, now=NOW, settings=settings) is None


def test_revoke_all_without_exception_clears_only_that_user(conn, settings, user_id):
    other_user_id = conn.execute(
        "INSERT INTO users (email, password_hash, role, created_at)"
        " VALUES ('otro@ejemplo.com', 'x', 'viewer', 1000)"
    ).lastrowid
    mine = make(conn, settings, user_id)
    make(conn, settings, user_id)
    other = make(conn, settings, other_user_id)
    sessions.revoke_all(conn, user_id)
    assert sessions.lookup(conn, mine, now=NOW, settings=settings) is None
    assert (
        conn.execute("SELECT COUNT(*) FROM sessions WHERE user_id = ?", (user_id,)).fetchone()[0]
        == 0
    )
    assert sessions.lookup(conn, other, now=NOW, settings=settings) is not None


def test_purge_expired_removes_only_the_dead(conn, settings, user_id):
    make(conn, settings, user_id, now=NOW)
    alive = make(conn, settings, user_id, now=NOW + settings.session_idle_s)
    sessions.purge_expired(conn, now=NOW + settings.session_idle_s + 1, settings=settings)
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    assert sessions.lookup(conn, alive, now=NOW + settings.session_idle_s + 1, settings=settings)


def test_long_client_strings_are_truncated(conn, settings, user_id):
    sessions.create(
        conn,
        user_id,
        now=NOW,
        settings=settings,
        ip="1" * 500,
        user_agent="u" * 5000,
        mfa_passed=True,
    )
    row = conn.execute("SELECT ip, user_agent FROM sessions").fetchone()
    assert len(row["ip"]) <= 64 and len(row["user_agent"]) <= 256
