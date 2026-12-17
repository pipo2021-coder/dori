"""Rutas de escucha continua: programas, transcripción, estado del overlay y turnos
automáticos (spec docs/superpowers/specs/2026-09-18-escucha-continua-design.md)."""

import httpx
import pytest
from dori_portal import db, security
from dori_portal.agent import programs, realtime, turns

from .test_estudio import FakeResponse, csrf_of, start_program
from .test_flows import NOW, Clock, login, login_admin, seed


@pytest.fixture
def studio(studio_factory):
    return studio_factory()


def test_starting_a_program_mints_a_key_and_pins_the_continuous_session(studio):
    client, _ = login_admin(studio)
    started = client.post(
        "/estudio/programas", json={"theme": "papel"}, headers={"X-CSRF": csrf_of(client)}
    )
    assert started.status_code == 201, started.text
    # Escucha barata (spec §3): un Iniciar mintea DOS claves —la de voz y la de
    # transcripción—, una llamada HTTP cada una. Ni una más (M: default_post no puede
    # registrar su propia llamada además de wrapped_post).
    assert len(studio.calls) == 2
    body = started.json()
    assert body["voice"] == {"client_secret": "ek_test", "expires_at": NOW + 120}
    assert body["transcription"] == {"client_secret": "ek_test", "expires_at": NOW + 120}
    assert "client_secret" not in body, "la clave suelta ya no existe: son dos sesiones"
    assert body["calls_url"] == realtime.CALLS_URL and body["model"] == "gpt-realtime-2.1"
    assert body["wake"] == {
        "word": "dori",
        "variants": ["dori", "dory", "doris"],
    }
    assert body["budgets"] == {
        "first_audio_ms": 900,
        "cut_ms": 200,
        "response_max_s": 12,
        "turn_timeout_s": 60,
        "max_words": 40,
        "tool_timeout_search_s": 8,
        "tool_timeout_weather_s": 3,
        "tool_timeout_image_s": 40,
        "tool_watchdog_margin_s": 5,
        "reconnect_max": 3,
        "overlay_poll_ms": 300,
        "tool_max_per_response": 3,
        "cost_max_program_usd": "12",
        "cost_listen_min_usd": "0.003",
        "cost_response_usd": "0.02",
        "cost_search_usd": "0.02",
        "cost_image_usd": "0.03",
        # Conversación por botón (spec 2026-09-20 §5): el silencio que la cierra sola y
        # la tarifa del audio de entrada, que solo se paga con la conversación abierta.
        "conversation_timeout_s": 90,
        "image_screen_s": 45,
        "subtitles_cps": 15,
        "cost_audio_min_usd": "0.06",
    }
    sent = studio.calls[0]["json"]["session"]  # la de voz se mintea primero
    assert sent["type"] == "realtime"
    assert sent["instructions"].startswith("# DORI")
    assert "escuchando el programa todo el tiempo" in sent["instructions"]
    assert "hasta 3 herramientas por respuesta" in sent["instructions"]
    assert "puedes llegar a 120 palabras" in sent["instructions"]
    # Tipo de cambio y UFV del BCB ya cargados: DORI no tiene que buscarlos.
    assert "12,06 bolivianos por dólar" in sent["instructions"]
    assert "3,34819 bolivianos" in sent["instructions"]
    # Portadas de Automatizacion y temas de trends, ya cargados (spec datos del día).
    assert "Portadas de hoy (17/09, 20 medios)" in sent["instructions"]
    assert "El Alto: Bloqueo en la Ceja" in sent["instructions"]
    assert sent["audio"]["input"]["turn_detection"]["create_response"] is False
    assert sent["truncation"] == "auto"
    # La segunda llamada es la sesión que oye: solo transcribe (spec §3).
    oido = studio.calls[1]["json"]["session"]
    assert oido["type"] == "transcription"
    assert oido["audio"]["input"]["transcription"]["model"] == "gpt-4o-mini-transcribe"
    assert studio.calls[0]["headers"]["Authorization"] == "Bearer sk-test-no-es-real"
    conn = db.connect(studio.settings.db_path)
    row = programs.get(conn, body["program_id"])
    conn.close()
    assert row["operator_email"] == "jefa@ejemplo.com" and row["theme"] == "papel"
    assert row["ended_at"] is None


def test_starting_a_program_never_sends_a_te_acaban_de_decir_block(studio):
    # Test negativo (ronda 1): las instrucciones de la sesión persistente se arman sin
    # `question` (no hay un disparo todavía al Iniciar) — el bloque variable
    # "## Te acaban de decir" no puede aparecer.
    client, _ = login_admin(studio)
    client.post("/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)})
    sent = studio.calls[0]["json"]["session"]
    assert "Te acaban de decir" not in sent["instructions"]


def test_the_real_openai_key_never_leaks_on_program_start(studio):
    # La clave real de OpenAI no puede aparecer en ninguna respuesta HTTP ni en el HTML
    # de /estudio: client_secret es la clave EFÍMERA que sí es correcto devolver — la
    # que no puede salir es settings.openai_api_key.
    client, _ = login_admin(studio)
    started = client.post(
        "/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)}
    )
    assert started.status_code == 201
    assert "sk-test-no-es-real" not in started.text
    page = client.get("/estudio")
    assert "sk-test-no-es-real" not in page.text


def test_a_second_program_cannot_start_while_one_is_active_and_returns_its_id(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    first_id = start_program(client, headers)

    again = client.post("/estudio/programas", json={"theme": "papel"}, headers=headers)
    assert again.status_code == 409
    assert again.json() == {"error": "ya hay un programa en curso", "program_id": first_id}
    # No se minteó ningún par nuevo: las dos llamadas a OpenAI son las del primer
    # Iniciar; el segundo ni las intentó.
    assert len(studio.calls) == 2


def test_a_program_can_start_again_after_the_previous_one_is_stopped(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    first_id = start_program(client, headers)
    stopped = client.post(
        f"/estudio/programas/{first_id}/detener",
        json={"audio_seconds": 120, "cost_usd": "0.10"},
        headers=headers,
    )
    assert stopped.status_code == 200 and stopped.json() == {"ok": True}

    again = client.post("/estudio/programas", json={"theme": "senal"}, headers=headers)
    assert again.status_code == 201
    assert again.json()["program_id"] != first_id


def test_stopping_a_program_resets_the_overlay_to_idle_with_no_words_and_no_image(studio):
    # Minor (ronda 1): el overlay nunca queda congelado en el último estado del
    # programa que se acaba de cerrar.
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers, theme="papel")
    client.post(
        "/estudio/estado",
        json={"state": "speaking", "words": ["hola"], "theme": "papel"},
        headers=headers,
    )
    conn = db.connect(studio.settings.db_path)
    from dori_portal.agent.tools import registry

    registry.set_overlay_image(conn, None, now=1)  # nada que mostrar todavía en este test
    conn.close()

    stopped = client.post(
        f"/estudio/programas/{program_id}/detener",
        json={"audio_seconds": 1, "cost_usd": "0"},
        headers=headers,
    )
    assert stopped.status_code == 200

    overlay = client.get("/overlay/estado").json()
    assert overlay["state"] == "idle"
    assert overlay["words"] == []
    assert overlay["imagen_id"] is None
    assert overlay["theme"] == "papel"  # el tema elegido se conserva


def test_stopping_a_program_hides_the_image_that_was_showing(studio_factory):
    from .test_estudio_tools import get_ok, post_ok

    studio = studio_factory(post=post_ok, get=get_ok)
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    turn_id = client.post(
        f"/estudio/programas/{program_id}/turnos", json={}, headers=headers
    ).json()["turn_id"]
    result = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c", "name": "generar_imagen", "arguments": '{"descripcion": "a"}'},
        headers=headers,
    )
    image_id = result.json()["imagen_id"]
    assert client.get("/overlay/estado").json()["imagen_id"] == image_id

    client.post(
        f"/estudio/programas/{program_id}/detener",
        json={"audio_seconds": 1, "cost_usd": "0"},
        headers=headers,
    )
    assert client.get("/overlay/estado").json()["imagen_id"] is None


def test_an_image_expires_on_the_server_after_image_screen_s(studio_factory):
    """El reloj de la imagen vive en el servidor: aunque la pestaña de /estudio se
    haya cerrado, OBS (o el celular) deja de verla pasados DORI_IMAGEN_PANTALLA_S."""
    from .test_estudio_tools import get_ok, post_ok

    studio = studio_factory(post=post_ok, get=get_ok)
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    turn_id = client.post(
        f"/estudio/programas/{program_id}/turnos", json={}, headers=headers
    ).json()["turn_id"]
    image_id = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c", "name": "generar_imagen", "arguments": '{"descripcion": "a"}'},
        headers=headers,
    ).json()["imagen_id"]
    studio.clock.moment += 44
    assert client.get("/overlay/estado").json()["imagen_id"] == image_id
    assert client.get("/overlay/imagen").json()["imagen_id"] == image_id
    studio.clock.moment += 1  # 45 s (DORI_IMAGEN_PANTALLA_S del conftest)
    assert client.get("/overlay/estado").json()["imagen_id"] is None
    assert client.get("/overlay/imagen").json()["imagen_id"] is None


def test_stopping_a_program_twice_is_a_409(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    body = {"audio_seconds": 60, "cost_usd": "0.05"}
    first = client.post(f"/estudio/programas/{program_id}/detener", json=body, headers=headers)
    assert first.status_code == 200
    second = client.post(f"/estudio/programas/{program_id}/detener", json=body, headers=headers)
    assert second.status_code == 409

    conn = db.connect(studio.settings.db_path)
    row = programs.get(conn, program_id)
    conn.close()
    assert (row["ended_at"] is not None, row["audio_seconds"], row["cost_usd"]) == (
        True,
        60,
        "0.05",
    )


def test_stopping_an_unknown_program_is_a_404(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    missing = client.post(
        "/estudio/programas/999999/detener",
        json={"audio_seconds": 1, "cost_usd": "0"},
        headers=headers,
    )
    assert missing.status_code == 404
    assert missing.json() == {"error": "El programa no existe."}


def test_stopping_a_program_rejects_a_malformed_or_negative_cost(studio):
    # Minor (ronda 1): cost_usd valida igual que los DORI_COSTO_* de config.py.
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    for bad in ("abc", "-1", "NaN", "Infinity", "0,03"):
        rejected = client.post(
            f"/estudio/programas/{program_id}/detener",
            json={"audio_seconds": 1, "cost_usd": bad},
            headers=headers,
        )
        assert rejected.status_code == 400, (bad, rejected.text)
        assert rejected.json() == {"error": "Pedido inválido."}
    # El programa sigue activo: ningún intento inválido lo detuvo.
    conn = db.connect(studio.settings.db_path)
    assert programs.active(conn)["id"] == program_id
    conn.close()


def test_reconnection_key_only_works_for_an_active_program(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    studio.calls.clear()

    reconnected = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
    assert reconnected.status_code == 200
    body = reconnected.json()
    # Escucha barata (spec §2/§3): el par entero se renueva en UNA llamada al portal.
    assert body["voice"] == {"client_secret": "ek_test", "expires_at": NOW + 120}
    assert body["transcription"] == {"client_secret": "ek_test", "expires_at": NOW + 120}
    assert body["calls_url"] == realtime.CALLS_URL and body["model"] == "gpt-realtime-2.1"
    assert len(studio.calls) == 2  # dos claves efímeras nuevas, una por sesión

    unknown = client.post("/estudio/programas/999999/clave", headers=headers)
    assert unknown.status_code == 404
    assert unknown.json() == {"error": "El programa no existe."}

    client.post(
        f"/estudio/programas/{program_id}/detener",
        json={"audio_seconds": 1, "cost_usd": "0"},
        headers=headers,
    )
    ended = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
    assert ended.status_code == 409
    assert ended.json() == {"error": "el programa no está activo"}


def test_reconnection_key_is_capped_and_returns_429_when_exceeded(settings, estudio_env):
    # Minor (ronda 1): tope de reconexiones por programa — la primera clave (al
    # Iniciar) no cuenta, solo las que pasan por /clave.
    from types import SimpleNamespace

    from dori_portal.app import create_app
    from fastapi.testclient import TestClient

    def post(url, *, headers, json, timeout):
        return FakeResponse(200, {"value": "ek_test", "expires_at": NOW + 120, "session": {}})

    app = create_app(
        settings,
        clock=Clock(NOW),
        post=post,
        estudio_env={**estudio_env, "DORI_RECONNECT_MAX": "1"},
    )
    client = TestClient(app, follow_redirects=False)
    fake = SimpleNamespace(app=app, clock=Clock(NOW), settings=settings, client=lambda: client)
    client, _ = login_admin(fake)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)

    first = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
    assert first.status_code == 200

    second = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
    assert second.status_code == 429
    assert second.json() == {"error": "se alcanzó el máximo de reconexiones para este programa"}

    conn = db.connect(settings.db_path)
    assert programs.get(conn, program_id)["reconnects"] == 1
    conn.close()


def test_a_502_from_openai_on_clave_does_not_spend_reconnect_budget(settings, estudio_env):
    # Hallazgo importante 2 (ronda 2): antes, el cupo se gastaba ANTES de mintear —
    # un 502 de OpenAI (la reconexión ni llegó a pasar) igual contaba como una
    # reconexión usada. Con DORI_RECONNECT_MAX=1, una falla seguida de un éxito
    # tienen que caber las dos.
    from types import SimpleNamespace

    from dori_portal.app import create_app
    from fastapi.testclient import TestClient

    calls = {"n": 0}

    def post(url, *, headers, json, timeout):
        if url.endswith("/client_secrets"):
            calls["n"] += 1
            # Las dos primeras son el par de Iniciar (/estudio/programas): esas pasan.
            # La 3ª es la de voz de la reconexión: esa falla.
            if calls["n"] == 3:
                return FakeResponse(502, {"error": {"message": "bad gateway"}})
        return FakeResponse(200, {"value": "ek_test", "expires_at": NOW + 120, "session": {}})

    app = create_app(
        settings,
        clock=Clock(NOW),
        post=post,
        estudio_env={**estudio_env, "DORI_RECONNECT_MAX": "1"},
    )
    client = TestClient(app, follow_redirects=False)
    fake = SimpleNamespace(app=app, clock=Clock(NOW), settings=settings, client=lambda: client)
    client, _ = login_admin(fake)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)

    failed = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
    assert failed.status_code == 502

    conn = db.connect(settings.db_path)
    assert programs.get(conn, program_id)["reconnects"] == 0, "un 502 no puede gastar cupo"
    conn.close()

    # El cupo (1) sigue entero: esta reconexión, la primera de verdad, tiene que pasar.
    ok = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
    assert ok.status_code == 200
    assert ok.json()["calls_url"] == realtime.CALLS_URL
    assert ok.json()["model"] == "gpt-realtime-2.1"

    conn = db.connect(settings.db_path)
    assert programs.get(conn, program_id)["reconnects"] == 1
    conn.close()


def test_the_pair_of_keys_spends_a_single_reconnect_slot(studio):
    # Escucha barata (spec §2/§3): las dos sesiones son UNA unidad. Dos llamadas a
    # OpenAI, un solo cupo de reconexión consumido — si contara una por clave, el tope
    # se agotaría a la mitad de las reconexiones reales.
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    studio.calls.clear()

    assert client.post(f"/estudio/programas/{program_id}/clave", headers=headers).status_code == 200
    assert len(studio.calls) == 2

    conn = db.connect(studio.settings.db_path)
    assert programs.get(conn, program_id)["reconnects"] == 1
    conn.close()


def test_a_failed_transcription_key_fails_the_whole_call(studio_factory):
    # Escucha barata (spec §3): si la segunda clave falla, la de voz se pierde (no hay
    # forma de devolverla) y el error sube igual que cuando había una sola — con media
    # sesión no se puede operar. Al Iniciar, además, el programa se cierra solo: nunca
    # llegó a haber audio.
    def post(url, *, headers, json, timeout):
        if json["session"]["type"] == "transcription":
            return FakeResponse(500, {"error": {"message": "boom"}})
        return FakeResponse(200, {"value": "ek_test", "expires_at": NOW + 120, "session": {}})

    studio = studio_factory(post=post)
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}

    started = client.post("/estudio/programas", json={"theme": "noche"}, headers=headers)
    assert started.status_code == 502
    assert "500" in started.json()["error"]
    conn = db.connect(studio.settings.db_path)
    assert programs.active(conn) is None, "un Iniciar a medias no deja el programa en curso"
    conn.close()


def test_a_failed_transcription_key_on_clave_does_not_spend_reconnect_budget(studio_factory):
    fails = {"on": False}

    def post(url, *, headers, json, timeout):
        if fails["on"] and json["session"]["type"] == "transcription":
            return FakeResponse(500, {"error": {"message": "boom"}})
        return FakeResponse(200, {"value": "ek_test", "expires_at": NOW + 120, "session": {}})

    studio = studio_factory(post=post)
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)

    fails["on"] = True
    failed = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
    assert failed.status_code == 502
    conn = db.connect(studio.settings.db_path)
    assert programs.get(conn, program_id)["reconnects"] == 0, "un par a medias no gasta cupo"
    conn.close()


def test_transcript_is_saved_only_while_the_program_is_active(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    saved = client.post(
        f"/estudio/programas/{program_id}/transcripcion",
        json={"t_s": 42, "text": "hablaban de fútbol", "triggered": False},
        headers=headers,
    )
    assert saved.status_code == 200 and saved.json() == {"ok": True}

    conn = db.connect(studio.settings.db_path)
    rows = programs.recent_transcripts(conn, program_id, limit=10)
    conn.close()
    assert rows[0]["text"] == "hablaban de fútbol" and rows[0]["t_s"] == 42

    client.post(
        f"/estudio/programas/{program_id}/detener",
        json={"audio_seconds": 1, "cost_usd": "0"},
        headers=headers,
    )
    rejected = client.post(
        f"/estudio/programas/{program_id}/transcripcion",
        json={"t_s": 50, "text": "ya no se graba", "triggered": False},
        headers=headers,
    )
    assert rejected.status_code == 409
    assert rejected.json() == {"error": "el programa no está activo"}


def test_estado_is_saved_and_read_back_through_overlay_estado_even_for_a_viewer(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    posted = client.post(
        "/estudio/estado",
        json={"state": "speaking", "words": ["hola", "gente"], "theme": "papel"},
        headers=headers,
    )
    assert posted.status_code == 200 and posted.json() == {"ok": True}

    seed(studio.settings, "vista@ejemplo.com")
    viewer = studio.client()
    login(viewer, "vista@ejemplo.com")
    seen = viewer.get("/overlay/estado")
    assert seen.status_code == 200
    assert seen.headers["cache-control"] == "no-store"
    body = seen.json()
    assert body["state"] == "speaking"
    assert body["words"] == ["hola", "gente"]
    assert body["theme"] == "papel"
    assert body["imagen_id"] is None
    assert body["url"] is None
    assert body["updated_at"] == NOW


def test_estado_does_not_touch_the_image_even_if_a_stale_client_sends_imagen_id(studio):
    # Hallazgo importante 2 (ronda 1): un POST /estudio/estado con imagen_id: null
    # (lo que mandaba un cliente viejo cuando no sabía de ninguna imagen) apagaba a
    # ciegas la que ya se estaba mostrando sola (auto-show de generar_imagen).
    from dori_portal.agent.tools import registry

    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    client.post(f"/estudio/programas/{program_id}/turnos", json={}, headers=headers)

    conn = db.connect(studio.settings.db_path)
    turn_id = turns.recent(conn, limit=1)[0]["id"]
    # Mostrada "ahora" (el reloj del studio): una imagen vieja vencería sola por
    # DORI_IMAGEN_PANTALLA_S y el test dejaría de probar lo que prueba.
    image_id = conn.execute(
        "INSERT INTO imagenes (turno_id, created_at, file, description)"
        " VALUES (?, ?, 'a.webp', 'x')",
        (turn_id, studio.clock.moment),
    ).lastrowid
    conn.commit()
    registry.set_overlay_image(conn, image_id, now=studio.clock.moment)
    conn.close()

    # El cliente manda un estado con imagen_id (contrato viejo): el campo extra se
    # ignora, la ruta ni lo mira.
    posted = client.post(
        "/estudio/estado",
        json={"state": "idle", "words": [], "theme": "noche", "imagen_id": None},
        headers=headers,
    )
    assert posted.status_code == 200

    overlay = client.get("/overlay/estado")
    assert overlay.json()["imagen_id"] == image_id, "la imagen no se apagó sola"


def test_overlay_estado_defaults_before_anything_was_ever_posted(studio):
    client, _ = login_admin(studio)
    default = client.get("/overlay/estado")
    assert default.status_code == 200
    assert default.json()["state"] == "idle"
    assert default.json()["words"] == []
    assert default.json()["imagen_id"] is None


def test_turn_created_under_a_program_stores_its_programa_id(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    created = client.post(
        f"/estudio/programas/{program_id}/turnos",
        json={"question": "Dori, ¿qué opinas?"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    turn_id = created.json()["turn_id"]
    # No emite claves nuevas: las sesiones ya existen (solo se minteó el par al Iniciar).
    assert len(studio.calls) == 2

    conn = db.connect(studio.settings.db_path)
    row = turns.get(conn, turn_id)
    conn.close()
    assert row["programa_id"] == program_id
    assert row["question"] == "Dori, ¿qué opinas?"


def test_herramienta_on_a_turn_without_a_program_is_a_409_not_a_500(studio):
    # Minor (ronda 1): un turno sin programa (fila vieja, o creada fuera del flujo de
    # /estudio/programas/{id}/turnos — acá se simula insertando directo, ya que la
    # ruta HTTP siempre pone programa_id) tiene que dar 409, no un 500 desde el
    # ValueError que registry.run ahora tira para program_id=None.
    from dori_portal.agent import turns as turns_module

    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    conn = db.connect(studio.settings.db_path)
    turn_id = turns_module.create(conn, now=1000, operator_email="a@b.c", instructions="x")
    conn.close()

    result = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c", "name": "clima", "arguments": '{"lugar": "La Paz"}'},
        headers=headers,
    )
    assert result.status_code == 409
    assert result.json() == {"error": "el turno no pertenece a un programa"}


def test_a_turn_cannot_be_created_under_a_program_that_is_not_the_active_one(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    first_id = start_program(client, headers)
    client.post(
        f"/estudio/programas/{first_id}/detener",
        json={"audio_seconds": 1, "cost_usd": "0"},
        headers=headers,
    )
    rejected = client.post(f"/estudio/programas/{first_id}/turnos", json={}, headers=headers)
    assert rejected.status_code == 409
    assert rejected.json() == {"error": "el programa no está activo"}

    unknown = client.post("/estudio/programas/999999/turnos", json={}, headers=headers)
    assert unknown.status_code == 409


def test_tool_calls_are_capped_per_program_not_globally(studio_factory):
    from .test_estudio_tools import get_ok, post_ok

    studio = studio_factory(post=post_ok, get=get_ok)
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    turn_id = client.post(
        f"/estudio/programas/{program_id}/turnos", json={}, headers=headers
    ).json()["turn_id"]

    first = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c1", "name": "clima", "arguments": '{"lugar": "La Paz"}'},
        headers=headers,
    )
    assert first.json()["error"] is None

    conn = db.connect(studio.settings.db_path)
    from dori_portal.agent.tools import registry

    assert registry.count_for_program(conn, program_id) == (1, 0)
    conn.close()

    client.post(
        f"/estudio/programas/{program_id}/detener",
        json={"audio_seconds": 1, "cost_usd": "0"},
        headers=headers,
    )
    second_program = start_program(client, headers)
    second_turn = client.post(
        f"/estudio/programas/{second_program}/turnos", json={}, headers=headers
    ).json()["turn_id"]
    client.post(
        f"/estudio/turnos/{second_turn}/herramienta",
        json={"call_id": "c2", "name": "clima", "arguments": '{"lugar": "La Paz"}'},
        headers=headers,
    )
    conn = db.connect(studio.settings.db_path)
    assert registry.count_for_program(conn, program_id) == (1, 0)
    assert registry.count_for_program(conn, second_program) == (1, 0)
    conn.close()


def test_a_generated_image_auto_shows_and_is_visible_on_overlay_estado(studio_factory):
    from .test_estudio_tools import get_ok, post_ok

    studio = studio_factory(post=post_ok, get=get_ok)
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers)
    turn_id = client.post(
        f"/estudio/programas/{program_id}/turnos", json={}, headers=headers
    ).json()["turn_id"]

    result = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c", "name": "generar_imagen", "arguments": '{"descripcion": "a"}'},
        headers=headers,
    )
    image_id = result.json()["imagen_id"]
    assert image_id

    overlay = client.get("/overlay/estado")
    assert overlay.json()["imagen_id"] == image_id
    assert overlay.json()["url"] == f"/overlay/imagenes/{image_id}.webp"


def test_openai_transport_failure_during_program_start_frees_the_active_slot(
    settings, estudio_env, capsys
):
    from types import SimpleNamespace

    from dori_portal.app import create_app
    from fastapi.testclient import TestClient

    def post(url, *, headers, json, timeout):
        raise httpx.ConnectError("no se pudo conectar a 203.0.113.7:443 con la clave sk-test-real")

    app = create_app(settings, clock=Clock(NOW), post=post, estudio_env=estudio_env)
    client = TestClient(app, follow_redirects=False)
    fake = SimpleNamespace(app=app, clock=Clock(NOW), settings=settings, client=lambda: client)
    client, _ = login_admin(fake)
    failed = client.post(
        "/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)}
    )
    assert failed.status_code == 502
    assert failed.json() == {"error": "No se pudo completar el pedido a OpenAI."}
    conn = db.connect(settings.db_path)
    assert programs.active(conn) is None, "el cupo de programa activo tiene que quedar libre"
    conn.close()
    logs = capsys.readouterr().out
    assert "ConnectError" in logs
    assert "sk-test" not in logs and "203.0.113.7" not in logs


def test_openai_response_that_is_not_json_during_program_start_is_a_502(settings, estudio_env):
    from types import SimpleNamespace

    from dori_portal.app import create_app
    from fastapi.testclient import TestClient

    class BadJsonResponse:
        status_code = 200
        text = "no-es-json"

        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    def post(url, *, headers, json, timeout):
        return BadJsonResponse()

    app = create_app(settings, clock=Clock(NOW), post=post, estudio_env=estudio_env)
    client = TestClient(app, follow_redirects=False)
    fake = SimpleNamespace(app=app, clock=Clock(NOW), settings=settings, client=lambda: client)
    client, _ = login_admin(fake)
    failed = client.post(
        "/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)}
    )
    assert failed.status_code == 502
    assert failed.json() == {"error": "No se pudo completar el pedido a OpenAI."}
    conn = db.connect(settings.db_path)
    assert programs.active(conn) is None
    conn.close()


def test_openai_failure_is_a_502_without_the_key_during_program_start(settings, estudio_env):
    from types import SimpleNamespace

    from dori_portal.app import create_app
    from fastapi.testclient import TestClient

    def post(url, *, headers, json, timeout):
        return FakeResponse(
            401, {"error": {"message": "Incorrect API key provided: sk-test-no-es-real"}}
        )

    app = create_app(settings, clock=Clock(NOW), post=post, estudio_env=estudio_env)
    client = TestClient(app, follow_redirects=False)
    fake = SimpleNamespace(app=app, clock=Clock(NOW), settings=settings, client=lambda: client)
    client, _ = login_admin(fake)
    failed = client.post(
        "/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)}
    )
    assert failed.status_code == 502 and "sk-test" not in failed.text
    conn = db.connect(settings.db_path)
    assert programs.active(conn) is None
    conn.close()


def test_a_program_id_outside_sqlites_64_bit_range_is_a_clean_400_not_a_500(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    for program_id in (2**63, -(2**63) - 1, 0, -1):
        clave = client.post(f"/estudio/programas/{program_id}/clave", headers=headers)
        assert clave.status_code == 400, clave.text
        assert clave.json() == {"error": "Pedido inválido."}
        detener = client.post(
            f"/estudio/programas/{program_id}/detener",
            json={"audio_seconds": 1, "cost_usd": "0"},
            headers=headers,
        )
        assert detener.status_code == 400


def test_program_routes_need_a_full_admin_session(studio):
    # Cuerpos siempre válidos: la pregunta acá es autenticación/autorización, no
    # validación de entrada — con un cuerpo inválido, pydantic responde 400 antes de
    # que la ruta llegue a mirar la sesión (mismo orden que el resto del contrato de
    # FastAPI en este proyecto).
    detener_body = {"audio_seconds": 1, "cost_usd": "0"}
    transcripcion_body = {"t_s": 1, "text": "x", "triggered": False}
    estado_body = {"state": "idle", "words": [], "theme": "noche"}

    anonymous = studio.client()
    assert anonymous.post("/estudio/programas/1/clave").status_code == 401
    assert anonymous.post("/estudio/programas/1/detener", json=detener_body).status_code == 401
    assert (
        anonymous.post("/estudio/programas/1/transcripcion", json=transcripcion_body).status_code
        == 401
    )
    assert anonymous.post("/estudio/programas/1/turnos", json={}).status_code == 401
    assert anonymous.post("/estudio/estado", json=estado_body).status_code == 401
    assert anonymous.get("/overlay/estado").headers["location"] == "/login"

    seed(studio.settings, "vista@ejemplo.com")
    viewer = studio.client()
    login(viewer, "vista@ejemplo.com")
    viewer_csrf = csrf_of(viewer)
    headers = {"X-CSRF": viewer_csrf}
    assert viewer.post("/estudio/programas/1/clave", headers=headers).status_code == 403
    assert (
        viewer.post("/estudio/programas/1/detener", json=detener_body, headers=headers).status_code
        == 403
    )
    assert (
        viewer.post(
            "/estudio/programas/1/transcripcion", json=transcripcion_body, headers=headers
        ).status_code
        == 403
    )
    assert viewer.post("/estudio/programas/1/turnos", json={}, headers=headers).status_code == 403
    assert viewer.post("/estudio/estado", json=estado_body, headers=headers).status_code == 403
    # /overlay/estado sí es de sesión completa (viewer incluido, no solo admin).
    assert viewer.get("/overlay/estado").status_code == 200


def test_overlay_and_estudio_csp_allow_the_embedded_iframe(studio):
    client, _ = login_admin(studio)
    overlay_csp = client.get("/overlay").headers["content-security-policy"]
    assert "frame-ancestors 'self'" in overlay_csp
    estudio_csp = client.get("/estudio").headers["content-security-policy"]
    assert "frame-src 'self'" in estudio_csp
    assert estudio_csp == security.ESTUDIO_CSP


def test_overlay_x_frame_options_does_not_fight_its_own_csp(studio):
    # Hallazgo importante 3 (ronda 1): /overlay mandaba frame-ancestors 'self' (CSP) Y
    # X-Frame-Options: DENY (BASE_HEADERS) a la vez — un navegador que no mira la CSP
    # rechazaba igual el <iframe> embebido en /estudio. SAMEORIGIN es el equivalente
    # de X-Frame-Options a 'self'.
    client, _ = login_admin(studio)
    overlay = client.get("/overlay")
    assert overlay.headers["x-frame-options"] == "SAMEORIGIN"
    # El resto del portal no cambia: DENY sigue siendo la cabecera real, no solo la CSP.
    home = client.get("/")
    assert home.headers["x-frame-options"] == "DENY"
    estudio_page = client.get("/estudio")
    assert estudio_page.headers["x-frame-options"] == "DENY"


# ---- Task 5: la pantalla única (plantilla) -----------------------------------------
# RED antes de reescribir estudio.html: fallaba por completo (ninguno de estos ids
# existía todavía — la plantilla era la de "Preparar → Pase" de la etapa 1). GREEN
# después de reescribir templates/estudio.html + estudio.js (ver el reporte de esta
# tarea para el detalle de la corrida).


def test_estudio_page_has_the_continuous_listening_controls(studio):
    client, _ = login_admin(studio)
    html = client.get("/estudio").text
    for control in (
        'id="iniciar"',
        'id="retomar"',
        'id="detener"',
        'id="silenciar"',
        'id="respuesta"',
        'id="turnos"',
        'id="tema"',
        'id="overlay"',
        'id="entrada"',
        'id="salida"',
        'id="estado"',
        'id="aviso-bloqueante"',
        'id="activar-audio"',
        'id="herramienta"',
        'id="imagen-panel"',
        'id="quitar"',
        'id="pantalla"',
    ):
        assert control in html, control
    # Se eliminan el flujo de pase humano de la etapa 1 (spec §1: DORI responde sola)
    # y "Mostrar en pantalla" (la imagen generada ya se muestra sola, sin aprobación).
    for removed in (
        'id="preparar"',
        'id="pase"',
        'id="corte"',
        'id="descartar"',
        'id="mostrar"',
        'id="subtitulos"',
    ):
        assert removed not in html, removed
    assert 'data-wake-variants="dori,dory,doris"' in html
    assert 'data-program-id=""' in html  # sin programa activo: nada que retomar
    assert 'data-reconnect-max="3"' in html
    assert 'data-tool-max-per-response="3"' in html
    assert 'data-cost-max-program-usd="12"' in html
    assert 'data-cost-listen-min-usd="0.003"' in html
    assert 'data-cost-response-usd="0.02"' in html
    assert 'data-cost-search-usd="0.02"' in html
    assert 'data-cost-image-usd="0.03"' in html
    # Ronda 2 (minor): & literal en la plantilla (fuera de un {{ }}, Jinja no lo
    # escapa solo) tiene que salir &amp; en el HTML — el navegador lo tolera igual,
    # pero &amp; es lo válido en un atributo.
    assert "/overlay?tema=noche&amp;poll=0" in html
    # Kill switch (spec §4): Silenciar nunca lleva `disabled` en el HTML.
    silenciar_tag = html[html.index('id="silenciar"') - 60 : html.index('id="silenciar"') + 80]
    assert "disabled" not in silenciar_tag
    # Sin programa activo: Iniciar visible, Retomar y Detener no.
    iniciar_tag = html[html.index('id="iniciar"') - 10 : html.index('id="iniciar"') + 80]
    assert "hidden" not in iniciar_tag
    retomar_tag = html[html.index('id="retomar"') - 10 : html.index('id="retomar"') + 80]
    assert "hidden" in retomar_tag
    detener_tag = html[html.index('id="detener"') - 10 : html.index('id="detener"') + 80]
    assert "hidden" in detener_tag


def test_estudio_page_shows_retomar_instead_of_iniciar_when_a_program_is_active(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    program_id = start_program(client, headers, theme="papel")

    html = client.get("/estudio").text
    assert f'data-program-id="{program_id}"' in html
    assert "/overlay?tema=papel&amp;poll=0" in html
    iniciar_tag = html[html.index('id="iniciar"') - 10 : html.index('id="iniciar"') + 80]
    assert "hidden" in iniciar_tag
    retomar_tag = html[html.index('id="retomar"') - 10 : html.index('id="retomar"') + 80]
    assert "hidden" not in retomar_tag
    detener_tag = html[html.index('id="detener"') - 10 : html.index('id="detener"') + 80]
    assert "hidden" not in detener_tag


def test_estudio_page_module_script_is_still_the_only_one_and_csp_holds(studio):
    # No basta con que el módulo cargue: la reescritura de Task 5 no puede haber
    # colado un segundo <script> ni estilos en línea (la CSP del estudio no los
    # permite — mismo criterio que test_estudio_page_has_its_own_csp_and_only_one_
    # external_module_script de test_estudio.py, repetido acá porque ese test no
    # cubre el contenido nuevo de esta plantilla).
    client, _ = login_admin(studio)
    html = client.get("/estudio").text
    assert html.count("<script") == 1
    assert 'type="module" src="/static/estudio/estudio.js"' in html
    assert "style=" not in html


def test_a_wrong_api_key_is_logged_without_the_key(studio_factory, capsys):
    def get(url, *, params, timeout, headers=None):
        return FakeResponse(401 if headers else 503, {"detalle": "no"})

    studio = studio_factory(get=get)
    client, _ = login_admin(studio)
    started = client.post(
        "/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)}
    )
    assert started.status_code == 201, "una fuente caída nunca frena un Iniciar"
    out = capsys.readouterr().out
    assert '"event": "datos_fuente_error"' in out
    assert '"source": "portadas", "detail": "HTTP 401"' in out
    assert "clave-portadas-de-prueba" not in out and "clave-trends-de-prueba" not in out
    assert "Portadas" not in studio.calls[0]["json"]["session"]["instructions"]


def test_the_cost_is_not_shown_on_screen(studio):
    # Pedido del usuario (2026-09-24): la cifra en vivo asustaba más de lo que ayudaba.
    # El tope de gasto del programa sigue vigente en estudio.js; solo no se pinta.
    client, _ = login_admin(studio)
    html = client.get("/estudio").text
    assert 'id="costo"' not in html
    assert 'data-cost-max-program-usd="12"' in html
