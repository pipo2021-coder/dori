import threading
import time

import pytest
from dori_portal import passwords

# El límite de hashes concurrentes (C1) ya lo configura la fixture autouse
# _hash_concurrency de conftest.py antes de cada test. Acá solo se reconfigura de forma
# explícita en los tests que ejercitan el límite en sí.


def test_hash_is_argon2id_and_verifies():
    stored = passwords.hash_password("una clave bien larga")
    assert stored.startswith("$argon2id$")
    assert passwords.verify_password(stored, "una clave bien larga") is True
    assert passwords.verify_password(stored, "otra clave distinta") is False


def test_same_password_hashes_differently():
    assert passwords.hash_password("una clave bien larga") != passwords.hash_password(
        "una clave bien larga"
    )


def test_verify_never_raises_on_garbage():
    assert passwords.verify_password("esto-no-es-un-hash", "x") is False
    assert passwords.verify_password("", "x") is False


def test_dummy_hash_is_a_real_hash_nobody_knows():
    assert passwords.DUMMY_HASH.startswith("$argon2id$")
    assert passwords.verify_password(passwords.DUMMY_HASH, "") is False


def test_fresh_hash_does_not_need_rehash():
    assert passwords.needs_rehash(passwords.hash_password("una clave bien larga")) is False
    assert passwords.needs_rehash("$argon2id$v=19$m=8,t=1,p=1$c29tZXNhbHQ$aGFzaA") is True


def test_policy_accepts_a_long_passphrase():
    assert passwords.policy_error("caballo correcto bateria", "ana@ejemplo.com", 12) is None


def test_policy_has_no_composition_rules():
    assert passwords.policy_error("aaaaaaaaaaaaaaaaaaaa", "ana@ejemplo.com", 12) is None


def test_policy_rejects_short_and_too_long():
    assert "12" in passwords.policy_error("corta", "ana@ejemplo.com", 12)
    assert "128" in passwords.policy_error("x" * 129, "ana@ejemplo.com", 12)


def test_policy_rejects_the_email_local_part():
    assert passwords.policy_error("Mariana.Lopez-2026!", "mariana.lopez@ejemplo.com", 12)
    # Una parte local muy corta no cuenta: bloquearía demasiadas claves legítimas.
    assert passwords.policy_error("al principio fue", "al@ejemplo.com", 12) is None


def test_verify_rejects_oversized_candidates_without_hashing_them():
    stored = passwords.hash_password("una clave bien larga")
    assert passwords.verify_password(stored, "x" * 5000) is False


def test_hash_password_refuses_oversized_input():
    with pytest.raises(ValueError):
        passwords.hash_password("x" * 2000)


def test_hashing_refuses_to_run_before_concurrency_is_configured(monkeypatch):
    # C1: si nadie configuró el límite (proceso recién arrancado, o un bug que se
    # olvidó de llamar a configure_concurrency), hash_password y verify_password no
    # corren sin tope — exigen configuración explícita en vez de un default silencioso.
    monkeypatch.setattr(passwords, "_semaphore", None)
    with pytest.raises(passwords.NotConfiguredError):
        passwords.hash_password("una clave bien larga")
    with pytest.raises(passwords.NotConfiguredError):
        passwords.verify_password(passwords.DUMMY_HASH, "x")


def test_configure_concurrency_rejects_non_positive_limits():
    with pytest.raises(ValueError):
        passwords.configure_concurrency(0)
    with pytest.raises(ValueError):
        passwords.configure_concurrency(-1)


def test_concurrent_hashes_never_exceed_the_configured_limit(monkeypatch):
    # C1(a): con tamaño N, nunca hay más de N hashes en vuelo. Se instrumenta el hasher
    # real con hilos reales: un contador protegido por lock registra el pico de
    # llamadas simultáneas dentro de _hasher.hash mientras 10 hilos compiten por un
    # cupo de 3.
    limit = 3
    passwords.configure_concurrency(limit)
    lock = threading.Lock()
    state = {"in_flight": 0, "peak": 0}
    original_hasher = passwords._hasher

    class InstrumentedHasher:
        def hash(self, password):
            with lock:
                state["in_flight"] += 1
                state["peak"] = max(state["peak"], state["in_flight"])
            try:
                time.sleep(0.05)
                return original_hasher.hash(password)
            finally:
                with lock:
                    state["in_flight"] -= 1

    monkeypatch.setattr(passwords, "_hasher", InstrumentedHasher())
    threads = [
        threading.Thread(target=passwords.hash_password, args=("una clave bien larga",))
        for _ in range(10)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert state["peak"] <= limit
    # No solo "nunca se pasó": el límite realmente se usó a fondo, o el test pasaría
    # igual con un límite roto que no limitara nada.
    assert state["peak"] == limit


def test_temp_passwords_are_long_random_and_pass_the_policy():
    seen = {passwords.generate_temp_password() for _ in range(50)}
    assert len(seen) == 50
    # "0" no está en el alfabeto de la clave temporal (ver el assert de abajo): la parte
    # local de este correo no puede aparecer nunca por azar en la clave generada. Un
    # correo real como "ana@ejemplo.com" comparte letras con ese alfabeto y hace del
    # assert un sorteo — falla con la probabilidad justa para ser intermitente (hallazgo
    # de revisión, ronda 1, minor g). Esto no debilita lo que se afirma: ejercita la
    # misma llamada a policy_error con la misma longitud mínima.
    email = "cero0@ejemplo.com"
    for value in seen:
        assert len(value) == 20
        assert passwords.policy_error(value, email, 12) is None
        # Sin caracteres que se confundan al dictarla o copiarla a mano.
        assert not set(value) & set("0O1lI")
