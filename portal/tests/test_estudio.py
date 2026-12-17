import json
from typing import get_args

import httpx
import pytest
from dori_portal import db, estudio, security
from dori_portal.agent import programs, turns
from dori_portal.app import create_app
from fastapi.testclient import TestClient

from .test_flows import NOW, Clock, csrf_in, login, login_admin, seed


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code, self._payload, self.text = status_code, payload, str(payload)

    def json(self):
        return self._payload


class BadJsonResponse:
    """Un 200 cuyo cuerpo no es JSON: `.json()` explota como lo haría el de verdad."""

    status_code = 200
    text = "no-es-json"

    def json(self):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


@pytest.fixture
def studio(studio_factory):
    return studio_factory()


def csrf_of(client):
    return csrf_in(client.get("/").text)


def _stripped_env(env):
    """`env` sin las variables del estudio: `load_estudio_settings` las exige todas, así
    que sacar cualquiera alcanza para simular un servidor sin el estudio configurado."""
    return {
        k: v
        for k, v in env.items()
        if not k.startswith(
            (
                "OPENAI_",
                "DORI_REALTIME",
                "DORI_TRANSCRIBE",
                "DORI_LLM",
                "DORI_MAX",
                "DORI_RESPUESTA",
                "DORI_TURNO",
                "DORI_PERSONA",
                "DORI_LOG",
                "DORI_BUDGET",
                "DORI_CLIENT",
                "DORI_WAKE",
                "DORI_COSTO_MAX_PROGRAMA",
                "DORI_COSTO_ESCUCHA",
                "DORI_COSTO_RESPUESTA",
                "DORI_RECONNECT",
                "DORI_OVERLAY_POLL",
                "DORI_TOOL_MAX_PER_RESPONSE",
            )
        )
    }


def start_program(client, headers, *, theme="noche"):
    return client.post("/estudio/programas", json={"theme": theme}, headers=headers).json()[
        "program_id"
    ]


def open_turn(client, headers):
    program_id = start_program(client, headers)
    turn_id = client.post(
        f"/estudio/programas/{program_id}/turnos", json={}, headers=headers
    ).json()["turn_id"]
    return turn_id


def test_estudio_needs_a_full_admin_session(studio):
    anonymous = studio.client()
    assert anonymous.get("/estudio").headers["location"] == "/login"
    assert anonymous.post("/estudio/programas", json={}).status_code == 401
    seed(studio.settings, "vista@ejemplo.com")
    viewer = studio.client()
    login(viewer, "vista@ejemplo.com")
    assert viewer.get("/estudio").status_code == 403
    assert viewer.post("/estudio/programas", json={}, headers={"X-CSRF": "x"}).status_code == 403
    # La barra de navegación tampoco ofrece el enlace a quien no es admin.
    assert 'href="/estudio"' not in viewer.get("/").text


def test_estudio_page_has_its_own_csp_and_only_one_external_module_script(studio):
    client, _ = login_admin(studio)
    page = client.get("/estudio")
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == security.ESTUDIO_CSP
    assert page.text.count("<script") == 1
    assert 'type="module" src="/static/estudio/estudio.js"' in page.text
    assert "style=" not in page.text
    # El resto del portal no cambia.
    assert client.get("/").headers["content-security-policy"] == security.PORTAL_CSP


def test_estudio_renders_the_scene_and_nothing_else_does(studio):
    # El rediseño: /estudio es una pantalla de operación, no una página del portal.
    # `body.escena` es lo que apaga cabecera/hero/pie (portal.css) — sin esa clase, el
    # CSS de la escena no se aplica y la consola vuelve a ser una página con scroll.
    client, _ = login_admin(studio)
    html = client.get("/estudio").text
    assert '<body class="escena">' in html
    for element_id in (
        "overlay",  # la constelación a pantalla completa, detrás de todo
        "hablar",
        "silenciar",
        "estado",
        "panel-lateral",  # el cajón de la derecha
        "panel-toggle",
        "pantalla-completa",
    ):
        assert f'id="{element_id}"' in html, element_id
    # El cajón arranca oculto en el HTML: lo abre estudio.js según lo recordado.
    cajon = html[html.index('id="panel-lateral"') : html.index('id="panel-lateral"') + 80]
    assert "hidden" in cajon
    # Lo que se mudó al cajón sigue estando, con los mismos ids que lee estudio.js.
    for element_id in ("respuesta", "herramienta", "entrada", "voz"):
        assert f'id="{element_id}"' in html, element_id
    # La transcripción ya no se muestra (2026-09-23): se registra, no se ve.
    assert 'id="transcripcion"' not in html and 'id="pregunta"' not in html
    assert "Reglas de aire" in html
    # Ninguna otra página se lleva la escena puesta.
    assert '<body class="">' in client.get("/").text


def test_only_estudio_relaxes_the_microphone_permission(studio):
    # C1: BASE_HEADERS manda microphone=() a TODAS las respuestas; sin una excepción
    # para /estudio, getUserMedia queda rechazado por política y la página no puede
    # funcionar en ningún navegador.
    client, _ = login_admin(studio)
    page = client.get("/estudio")
    assert page.headers["permissions-policy"] == security.ESTUDIO_PERMISSIONS
    assert "microphone=(self)" in page.headers["permissions-policy"]
    home = client.get("/")
    assert home.headers["permissions-policy"] == security.BASE_HEADERS["Permissions-Policy"]
    assert "microphone=()" in home.headers["permissions-policy"]
    login_page = client.get("/login")
    assert "microphone=()" in login_page.headers["permissions-policy"]


def test_json_posts_need_the_session_csrf_header(studio):
    client, _ = login_admin(studio)
    assert client.post("/estudio/programas", json={}).status_code == 403
    assert (
        client.post("/estudio/programas", json={}, headers={"X-CSRF": "inventado"}).status_code
        == 403
    )


def test_a_turn_created_under_a_program_can_be_closed_and_never_twice(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    turn_id = open_turn(client, headers)
    studio.clock.moment = NOW + 9
    closing = {
        "result": "aire",
        "answer": "Creo que sí.",
        "question": "¿Sí?",
        "first_audio_ms": 700,
        "audio_ms": 4000,
    }
    assert (
        client.post(f"/estudio/turnos/{turn_id}/cierre", json=closing, headers=headers).status_code
        == 200
    )
    assert (
        client.post(f"/estudio/turnos/{turn_id}/cierre", json=closing, headers=headers).status_code
        == 400
    )
    assert (
        client.post(
            f"/estudio/turnos/{turn_id}/cierre",
            json={**closing, "result": "magia"},
            headers=headers,
        ).status_code
        == 400
    )
    assert (
        client.post("/estudio/turnos/999999/cierre", json=closing, headers=headers).status_code
        == 404
    )
    conn = db.connect(studio.settings.db_path)
    row = turns.get(conn, turn_id)
    conn.close()
    assert (row["closed_at"], row["result"], row["first_audio_ms"]) == (NOW + 9, "aire", 700)
    with open(studio.app.state.estudio.log_path, encoding="utf-8") as stream:
        lines = stream.read().splitlines()
    assert json.loads(lines[-1])["turn_id"] == turn_id


def test_a_turn_can_be_closed_with_the_silenciado_result(studio):
    # Escucha continua (spec §5): Silenciar corta a mitad de frase; el turno se
    # registra igual, con este resultado nuevo.
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    turn_id = open_turn(client, headers)
    closed = client.post(
        f"/estudio/turnos/{turn_id}/cierre", json={"result": "silenciado"}, headers=headers
    )
    assert closed.status_code == 200
    conn = db.connect(studio.settings.db_path)
    assert turns.get(conn, turn_id)["result"] == "silenciado"
    conn.close()


def test_a_turn_id_outside_sqlites_64_bit_range_is_a_clean_400_not_a_500(studio):
    # I3: sqlite3 no acepta un INTEGER fuera de -2**63..2**63-1 en un WHERE — antes,
    # turns.get(conn, turn_id) tiraba OverflowError sin capturar (500 genérico, y en
    # HTML porque en ese momento la excepción no pasaba por on_http_error). El límite
    # ahora lo pone el propio Path() de FastAPI (turn_id nunca puede ser negativo ni
    # ID de turno: 0 tampoco es un id válido), así que ni sale de la validación de
    # entrada — mismo 400 genérico que cualquier otro cuerpo mal formado en /estudio/*.
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    for turn_id in (2**63, -(2**63) - 1, 0, -1):
        cierre = client.post(
            f"/estudio/turnos/{turn_id}/cierre", json={"result": "aire"}, headers=headers
        )
        assert cierre.status_code == 400, cierre.text
        assert cierre.headers["content-type"].startswith("application/json")
        assert cierre.json() == {"error": "Pedido inválido."}


def test_a_crash_inside_estudio_api_is_json_never_html(studio):
    # I3: on_crash devolvía siempre error.html, aunque la ruta fuera /estudio/*: un
    # navegador que hace fetch() a una API JSON y recibe HTML de vuelta no puede
    # mostrar nada útil. Ruta ad hoc bajo /estudio/ que revienta, igual que
    # test_unhandled_errors_show_a_generic_page (test_flows.py) prueba el caso HTML.
    @studio.app.post("/estudio/boom")
    def boom():
        raise RuntimeError("detalle interno secreto")

    from fastapi.testclient import TestClient as RawTestClient

    client, _ = login_admin(studio)
    csrf = csrf_of(client)
    raw = RawTestClient(studio.app, raise_server_exceptions=False)
    raw.cookies = client.cookies
    crashed = raw.post("/estudio/boom", headers={"X-CSRF": csrf})
    assert crashed.status_code == 500
    assert crashed.headers["content-type"].startswith("application/json")
    assert crashed.json() == {"error": "Ocurrió un error."}
    assert "detalle interno" not in crashed.text
    for name, value in security.BASE_HEADERS.items():
        assert crashed.headers[name] == value


def test_json_endpoint_errors_are_json_with_security_headers_never_html(studio):
    anonymous = studio.client()
    unauthenticated = anonymous.post("/estudio/programas", json={})
    assert unauthenticated.status_code == 401
    assert unauthenticated.headers["content-type"].startswith("application/json")
    assert unauthenticated.json() == {"error": "Hace falta iniciar sesión."}
    for name, value in security.BASE_HEADERS.items():
        assert unauthenticated.headers[name] == value

    seed(studio.settings, "vista@ejemplo.com")
    viewer = studio.client()
    login(viewer, "vista@ejemplo.com")
    forbidden = viewer.post("/estudio/programas", json={}, headers={"X-CSRF": "x"})
    assert forbidden.status_code == 403
    assert forbidden.headers["content-type"].startswith("application/json")
    assert forbidden.json() == {"error": "No autorizado."}

    client, _ = login_admin(studio)
    no_csrf = client.post("/estudio/programas", json={})
    assert no_csrf.status_code == 403
    assert no_csrf.json() == {"error": "No autorizado."}

    headers = {"X-CSRF": csrf_of(client)}
    missing = client.post("/estudio/programas/999999/clave", headers=headers)
    assert missing.status_code == 404
    assert missing.json() == {"error": "El programa no existe."}

    turn_id = open_turn(client, headers)
    closing = {"result": "aire"}
    client.post(f"/estudio/turnos/{turn_id}/cierre", json=closing, headers=headers)
    already_closed = client.post(f"/estudio/turnos/{turn_id}/cierre", json=closing, headers=headers)
    assert already_closed.status_code == 400
    # Mensaje fijo nuestro, no el de turns.close (que llevaba el id del turno).
    assert already_closed.json() == {"error": "el turno ya está cerrado"}


def test_close_request_result_type_matches_turns_results():
    # El Literal de CloseRequest.result y turns.RESULTS nunca se pueden desalinear sin
    # que este test lo note: si alguien agrega un resultado nuevo en un lado y se
    # olvida del otro, esto falla antes que cualquier cosa en producción.
    literal_type = estudio.CloseRequest.model_fields["result"].annotation
    assert set(get_args(literal_type)) == set(turns.RESULTS)


def test_program_request_theme_type_matches_themes():
    literal_type = estudio.ProgramRequest.model_fields["theme"].annotation
    assert set(get_args(literal_type)) == set(estudio.THEMES)


def test_estado_request_state_type_matches_program_states():
    literal_type = estudio.EstadoRequest.model_fields["state"].annotation
    assert set(get_args(literal_type)) == set(programs.STATES)


def test_close_never_reflects_an_invalid_result_and_the_double_close_message_is_fixed(studio):
    client, _ = login_admin(studio)
    headers = {"X-CSRF": csrf_of(client)}
    turn_id = open_turn(client, headers)

    poisoned = client.post(
        f"/estudio/turnos/{turn_id}/cierre",
        json={"result": "<script>evil</script> algo largo"},
        headers=headers,
    )
    assert poisoned.status_code == 400
    assert poisoned.headers["content-type"].startswith("application/json")
    assert "evil" not in poisoned.text and "script" not in poisoned.text
    assert poisoned.json() == {"error": "Pedido inválido."}
    # El turno sigue abierto: un `result` inválido no lo cerró a la fuerza.
    conn = db.connect(studio.settings.db_path)
    assert turns.get(conn, turn_id)["closed_at"] is None
    conn.close()

    client.post(f"/estudio/turnos/{turn_id}/cierre", json={"result": "aire"}, headers=headers)
    twice = client.post(
        f"/estudio/turnos/{turn_id}/cierre", json={"result": "aire"}, headers=headers
    )
    assert twice.status_code == 400
    assert twice.json() == {"error": "el turno ya está cerrado"}


def test_json_error_when_the_estudio_is_not_configured(env):
    from dori_portal.config import load_settings

    stripped = _stripped_env(env)
    settings = load_settings(stripped)
    from types import SimpleNamespace

    app = create_app(settings, clock=Clock(NOW), estudio_env=stripped)
    fake = SimpleNamespace(
        app=app,
        clock=Clock(NOW),
        settings=settings,
        client=lambda: TestClient(app, follow_redirects=False),
    )
    client, _ = login_admin(fake)
    failed = client.post(
        "/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)}
    )
    assert failed.status_code == 503
    assert failed.headers["content-type"].startswith("application/json")
    assert failed.json() == {"error": estudio.NOT_CONFIGURED}


def test_estudio_page_has_the_air_controls_and_the_rules(studio):
    # Hallazgo importante 3 (ronda 2): la pantalla nueva de Task 5 (escucha continua)
    # ya no tiene #preparar/#pase/#corte/#descartar — esos eran botones de la etapa 1
    # (pase manual por turno). Ids reales de estudio.html: iniciar/retomar/detener/
    # silenciar, y "respuesta" en vez de "subtitulos".
    client, _ = login_admin(studio)
    html = client.get("/estudio").text
    for control in (
        'id="iniciar"',
        'id="retomar"',
        'id="detener"',
        'id="silenciar"',
        'id="hablar"',  # conversación por botón (spec §4): abre y cierra la conversación
        'id="entrada"',
        'id="salida"',
        'id="estado"',
        'id="respuesta"',
        'id="aviso-bloqueante"',  # I4/minor: slot aparte para avisos bloqueantes
        'id="activar-audio"',  # minor: getUserMedia recién al primer gesto
    ):
        assert control in html
    assert "Nunca inventas cifras" in html
    assert 'data-budget-first-audio="900"' in html and 'data-budget-cut="200"' in html
    assert 'data-max-words="40"' in html
    # Conversación por botón (spec §5): los dos presupuestos nuevos viajan en la página
    # — sin ellos estudio.js deja Iniciar deshabilitado (budgets === null).
    assert 'data-conversation-timeout-s="90"' in html
    assert 'data-cost-audio-min-usd="0.06"' in html
    # I2 (revisión): el navegador repite el bloque `audio` completo en cada
    # session.update — necesita el modelo de transcripción y la voz que el servidor ya
    # pinó en la clave, o un update de turn_detection podría perderlos.
    assert 'data-transcribe-model="gpt-4o-mini-transcribe"' in html
    assert 'data-voice="marin"' in html
    # I2 (etapa 1, sigue vigente): Silenciar (el kill switch) nunca lleva el atributo
    # disabled en el HTML — nunca se deshabilita, ni siquiera antes de que cargue el
    # JavaScript.
    silenciar_tag = html[html.index('id="silenciar"') - 40 : html.index('id="silenciar"') + 80]
    assert "disabled" not in silenciar_tag


def test_without_estudio_variables_the_page_says_not_configured_and_the_rest_works(env):
    from dori_portal.config import load_settings

    stripped = _stripped_env(env)
    settings = load_settings(stripped)
    from types import SimpleNamespace

    app = create_app(settings, clock=Clock(NOW), estudio_env=stripped)
    fake = SimpleNamespace(
        app=app,
        clock=Clock(NOW),
        settings=settings,
        client=lambda: TestClient(app, follow_redirects=False),
    )
    client, _ = login_admin(fake)
    page = client.get("/estudio")
    assert page.status_code == 200 and "no está configurado" in page.text
    assert (
        client.post(
            "/estudio/programas", json={"theme": "noche"}, headers={"X-CSRF": csrf_of(client)}
        ).status_code
        == 503
    )


def test_overlay_estado_without_the_estudio_configured_is_offline_not_a_500(env):
    # Minor (ronda 1): mismo guard que /overlay/imagen (app.state.estudio) — sin el
    # estudio configurado no hay nada que leer, y programs.state() ni se llama.
    from dori_portal.config import load_settings

    stripped = _stripped_env(env)
    settings = load_settings(stripped)
    from types import SimpleNamespace

    app = create_app(settings, clock=Clock(NOW), estudio_env=stripped)
    fake = SimpleNamespace(
        app=app,
        clock=Clock(NOW),
        settings=settings,
        client=lambda: TestClient(app, follow_redirects=False),
    )
    client, _ = login_admin(fake)
    overlay = client.get("/overlay/estado")
    assert overlay.status_code == 200
    assert overlay.json() == {
        "state": "offline",
        "words": [],
        "theme": "noche",
        "imagen_id": None,
        "url": None,
        "updated_at": 0,
    }


def test_transport_and_malformed_openai_errors_still_close_out_the_open_turn_flow(
    settings, estudio_env
):
    # httpx.ConnectError/una respuesta que no es JSON en /herramienta (a diferencia de
    # /estudio/programas, ver test_estudio_program.py) no tienen nada que "cerrar":
    # registry.run() ya captura y registra cualquier excepción de terceros (regla 6).
    # Este test deja constancia de que el turno sigue abierto y usable después de un
    # fallo de herramienta transitorio.
    def post(url, *, headers, json, timeout):
        if url.endswith("/client_secrets"):
            return FakeResponse(200, {"value": "ek_test", "expires_at": NOW + 120, "session": {}})
        raise httpx.ConnectError("no se pudo conectar")

    app = create_app(settings, clock=Clock(NOW), post=post, estudio_env=estudio_env)
    client = TestClient(app, follow_redirects=False)
    from types import SimpleNamespace

    fake = SimpleNamespace(app=app, clock=Clock(NOW), settings=settings, client=lambda: client)
    client, _ = login_admin(fake)
    headers = {"X-CSRF": csrf_of(client)}
    turn_id = open_turn(client, headers)
    result = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c", "name": "buscar_web", "arguments": '{"consulta": "algo"}'},
        headers=headers,
    )
    assert result.status_code == 200
    assert result.json()["error"] == "la herramienta falló"
    conn = db.connect(settings.db_path)
    assert turns.get(conn, turn_id)["closed_at"] is None
    conn.close()
