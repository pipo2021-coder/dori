import pyotp
import pytest
from cryptography.fernet import InvalidToken
from dori_portal import totp

NOW = 1_789_654_400  # múltiplo de 30


def code_at(secret, when):
    return pyotp.TOTP(secret).at(when)


def test_secret_is_base32_and_random():
    first, second = totp.new_secret(), totp.new_secret()
    assert first != second and len(first) >= 32
    assert set(first) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


def test_secret_is_encrypted_at_rest(settings):
    secret = totp.new_secret()
    stored = totp.encrypt(secret, settings.secret_key)
    assert secret not in stored
    assert totp.decrypt(stored, settings.secret_key) == secret


def test_decrypt_with_another_key_fails(settings, env):
    from cryptography.fernet import Fernet

    stored = totp.encrypt(totp.new_secret(), settings.secret_key)
    with pytest.raises(InvalidToken):
        totp.decrypt(stored, Fernet.generate_key().decode())


def test_provisioning_uri_names_issuer_and_account():
    uri = totp.provisioning_uri("JBSWY3DPEHPK3PXP", "ana@ejemplo.com")
    assert uri.startswith("otpauth://totp/")
    assert "issuer=DORI" in uri and "ana%40ejemplo.com" in uri


def test_qr_is_inline_svg_without_inline_styles():
    svg = totp.qr_svg(totp.provisioning_uri("JBSWY3DPEHPK3PXP", "ana@ejemplo.com"))
    assert svg.lstrip().startswith("<svg") and "<?xml" not in svg
    assert "style=" not in svg and "<script" not in svg


def test_current_code_is_accepted_and_returns_its_counter():
    secret = totp.new_secret()
    counter = totp.verify_code(secret, code_at(secret, NOW), now=NOW, last_counter=0)
    assert counter == NOW // 30


def test_spaces_in_the_code_are_tolerated():
    secret = totp.new_secret()
    code = code_at(secret, NOW)
    assert totp.verify_code(secret, f" {code[:3]} {code[3:]} ", now=NOW, last_counter=0)


def test_one_window_of_clock_drift_each_way():
    secret = totp.new_secret()
    assert totp.verify_code(secret, code_at(secret, NOW - 30), now=NOW, last_counter=0)
    assert totp.verify_code(secret, code_at(secret, NOW + 30), now=NOW, last_counter=0)
    assert totp.verify_code(secret, code_at(secret, NOW - 60), now=NOW, last_counter=0) is None
    assert totp.verify_code(secret, code_at(secret, NOW + 60), now=NOW, last_counter=0) is None


def test_a_code_is_never_accepted_twice():
    secret = totp.new_secret()
    code = code_at(secret, NOW)
    counter = totp.verify_code(secret, code, now=NOW, last_counter=0)
    assert totp.verify_code(secret, code, now=NOW + 5, last_counter=counter) is None
    # Tampoco uno anterior al último aceptado.
    assert (
        totp.verify_code(secret, code_at(secret, NOW - 30), now=NOW, last_counter=counter) is None
    )


@pytest.mark.parametrize("code", ["", "12345", "1234567", "abcdef", "12 34", "١٢٣٤٥٦"])
def test_malformed_codes_are_rejected(code):
    assert totp.verify_code(totp.new_secret(), code, now=NOW, last_counter=0) is None


def test_recovery_codes_shape():
    codes = totp.generate_recovery_codes()
    assert len(codes) == totp.RECOVERY_CODES == len(set(codes))
    for code in codes:
        groups = code.split("-")
        assert len(groups) == 4
        assert all(len(group) == 5 for group in groups)
        digits = code.replace("-", "")
        assert len(digits) == 20
        assert set(digits) <= set("0123456789abcdef")


def test_recovery_codes_are_hashed_and_single_use(conn, user_id):
    codes = totp.generate_recovery_codes()
    totp.store_recovery_codes(conn, user_id, codes)
    dump = " ".join(row["code_hash"] for row in conn.execute("SELECT * FROM recovery_codes"))
    assert all(code not in dump and code.replace("-", "") not in dump for code in codes)
    assert totp.remaining_recovery_codes(conn, user_id) == 8
    assert totp.use_recovery_code(conn, user_id, codes[0].upper().replace("-", " "), now=NOW)
    assert totp.use_recovery_code(conn, user_id, codes[0], now=NOW) is False
    assert totp.use_recovery_code(conn, user_id, "aaaaa-bbbbb-ccccc-ddddd", now=NOW) is False
    assert totp.remaining_recovery_codes(conn, user_id) == 7


def test_storing_new_codes_invalidates_the_old_ones(conn, user_id):
    old = totp.generate_recovery_codes()
    totp.store_recovery_codes(conn, user_id, old)
    totp.store_recovery_codes(conn, user_id, totp.generate_recovery_codes())
    assert totp.use_recovery_code(conn, user_id, old[0], now=NOW) is False
    assert totp.remaining_recovery_codes(conn, user_id) == 8
