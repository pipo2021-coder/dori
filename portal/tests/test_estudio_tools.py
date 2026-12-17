import base64
import json
from pathlib import Path

import pytest
from dori_portal import db
from dori_portal.agent.tools import search, weather

from .test_estudio import FakeResponse, csrf_of
from .test_flows import login, login_admin, seed

GEO = {
    "results": [{"name": "La Paz", "country": "Bolivia", "latitude": -16.5, "longitude": -68.15}]
}
FC = {
    "current": {"temperature_2m": 14.2, "weather_code": 0, "wind_speed_10m": 9.0},
    "daily": {"temperature_2m_max": [18.0], "temperature_2m_min": [4.0]},
}
WEBP = base64.b64encode(b"RIFFxxxxWEBPfake").decode()


def get_ok(url, *, params, timeout):
    return FakeResponse(200, GEO if url == weather.GEOCODING_URL else FC)


def post_ok(url, *, headers, json, timeout):
    if url.endswith("/client_secrets"):
        return FakeResponse(200, {"value": "ek_test", "expires_at": 1, "session": {}})
    if url.endswith("/images/generations"):
        return FakeResponse(200, {"data": [{"b64_json": WEBP}]})
    return FakeResponse(
        200,
        {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "Hoy llovió en La Paz, según La Razón.",
                            "annotations": [
                                {
                                    "type": "url_citation",
                                    "url": "https://la-razon.com/a",
                                    "title": "La Razón",
                                }
                            ],
                        }
                    ],
                }
            ]
        },
    )


@pytest.fixture
def tools(studio_factory):
    return studio_factory(post=post_ok, get=get_ok)


def open_turn(client):
    headers = {"X-CSRF": csrf_of(client)}
    program_id = client.post("/estudio/programas", json={"theme": "noche"}, headers=headers).json()[
        "program_id"
    ]
    turn_id = client.post(
        f"/estudio/programas/{program_id}/turnos", json={}, headers=headers
    ).json()["turn_id"]
    return turn_id, headers


def test_weather_call_returns_wrapped_data_and_records(tools):
    client, _ = login_admin(tools)
    turn_id, headers = open_turn(client)
    r = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c1", "name": "clima", "arguments": '{"lugar": "La Paz"}'},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["call_id"] == "c1" and body["error"] is None and body["imagen_id"] is None
    assert json.loads(body["output"].split(": ", 1)[1])["fuente"] == "Open-Meteo"
    conn = db.connect(tools.settings.db_path)
    assert conn.execute("SELECT count(*) FROM herramientas").fetchone()[0] == 1
    conn.close()


def test_today_uses_the_studio_timezone_not_utc(tools):
    # Important 1: a las 23:30 en La Paz (UTC-4) ya es 2026-09-19 en UTC. Si today()
    # siguiera calculando en UTC, buscar_web le diría a DORI que hoy es el día
    # siguiente al real en Bolivia.
    client, _ = login_admin(tools)
    turn_id, headers = open_turn(client)
    tools.clock.moment = 1789689600  # 2026-09-17 20:00:00 America/La_Paz == 2026-09-18 00:00:00 UTC
    r = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c-today", "name": "buscar_web", "arguments": '{"consulta": "algo"}'},
        headers=headers,
    )
    assert r.json()["error"] is None
    search_call = next(c for c in tools.calls if c["url"] == search.RESPONSES_URL)
    developer_text = search_call["json"]["input"][0]["content"]
    assert "2026-09-17" in developer_text and "2026-09-18" not in developer_text


def test_search_and_invalid_name_and_closed_turn(tools):
    client, _ = login_admin(tools)
    turn_id, headers = open_turn(client)
    r = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c2", "name": "buscar_web", "arguments": '{"consulta": "qué pasó hoy"}'},
        headers=headers,
    )
    assert r.json()["error"] is None and "La Razón" in r.json()["output"]
    r = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c3", "name": "volar", "arguments": "{}"},
        headers=headers,
    )
    assert r.status_code == 200 and "desconocida" in r.json()["error"]
    assert (
        client.post(
            "/estudio/turnos/999999/herramienta",
            json={"call_id": "c", "name": "clima", "arguments": "{}"},
            headers=headers,
        ).status_code
        == 404
    )
    client.post(f"/estudio/turnos/{turn_id}/cierre", json={"result": "descartado"}, headers=headers)
    assert (
        client.post(
            f"/estudio/turnos/{turn_id}/herramienta",
            json={"call_id": "c4", "name": "clima", "arguments": '{"lugar": "x"}'},
            headers=headers,
        ).status_code
        == 409
    )


def test_image_flow_shows_on_the_overlay_by_itself_and_quitar_still_works(tools):
    # Escucha continua (spec §1): la imagen generada aparece directo en pantalla, sin
    # que el operador la apruebe — al revés de la etapa 1 ("el operador decide").
    client, _ = login_admin(tools)
    turn_id, headers = open_turn(client)
    r = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={
            "call_id": "c5",
            "name": "generar_imagen",
            "arguments": '{"descripcion": "un cóndor"}',
        },
        headers=headers,
    )
    image_id = r.json()["imagen_id"]
    assert image_id and "mostrando en pantalla" in r.json()["output"]
    # El admin ve la miniatura, y el overlay YA la tiene: nadie tuvo que aprobarla.
    thumb = client.get(f"/estudio/imagenes/{image_id}")
    assert (
        thumb.status_code == 200
        and thumb.headers["content-type"] == "image/webp"
        and thumb.headers["cache-control"] == "no-store"
    )
    assert client.get("/overlay/imagen").json() == {
        "imagen_id": image_id,
        "url": f"/overlay/imagenes/{image_id}.webp",
    }
    shown = client.get(f"/overlay/imagenes/{image_id}.webp")
    assert shown.status_code == 200 and shown.content == base64.b64decode(WEBP)
    # "Quitar de pantalla" (spec §1) sigue existiendo, y todavía saca la imagen.
    assert client.post(f"/estudio/imagenes/{image_id}/quitar", headers=headers).json() == {
        "imagen_id": None
    }
    assert client.get("/overlay/imagen").json()["imagen_id"] is None
    assert client.post("/estudio/imagenes/999/mostrar", headers=headers).status_code == 404


def test_overlay_image_endpoints_need_a_full_session_and_viewer_can_read_them(tools):
    anonymous = tools.client()
    assert anonymous.get("/overlay/imagen").headers["location"] == "/login"
    seed(tools.settings, "vista@ejemplo.com")
    viewer = tools.client()
    login(viewer, "vista@ejemplo.com")
    assert viewer.get("/overlay/imagen").status_code == 200
    assert viewer.post("/estudio/imagenes/1/mostrar", headers={"X-CSRF": "x"}).status_code == 403


def test_a_file_missing_from_disk_is_404_not_500(tools):
    # M2: la fila puede sobrevivir a un archivo borrado a mano; FileResponse contra un
    # path inexistente tiraría 500 sin este chequeo, en las dos rutas que sirven webp.
    client, _ = login_admin(tools)
    turn_id, headers = open_turn(client)
    image_id = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "c6", "name": "generar_imagen", "arguments": '{"descripcion": "a"}'},
        headers=headers,
    ).json()["imagen_id"]
    client.post(f"/estudio/imagenes/{image_id}/mostrar", headers=headers)
    (Path(tools.app.state.estudio.images_dir) / f"{turn_id}-1.webp").unlink()
    assert client.get(f"/estudio/imagenes/{image_id}").status_code == 404
    assert client.get(f"/overlay/imagenes/{image_id}.webp").status_code == 404


def test_quitar_is_a_no_op_for_any_id_other_than_the_current_overlay_image(tools):
    # M4: "quitar" solo puede afectar la imagen que de verdad está mostrándose; pedirlo
    # sobre cualquier otro id (incluso uno real) no puede vaciar el overlay a ciegas.
    client, _ = login_admin(tools)
    turn_id, headers = open_turn(client)
    first = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "i1", "name": "generar_imagen", "arguments": '{"descripcion": "a"}'},
        headers=headers,
    ).json()["imagen_id"]
    second = client.post(
        f"/estudio/turnos/{turn_id}/herramienta",
        json={"call_id": "i2", "name": "generar_imagen", "arguments": '{"descripcion": "b"}'},
        headers=headers,
    ).json()["imagen_id"]
    client.post(f"/estudio/imagenes/{first}/mostrar", headers=headers)

    noop = client.post(f"/estudio/imagenes/{second}/quitar", headers=headers)
    assert noop.status_code == 200 and noop.json() == {"imagen_id": first}
    assert client.get("/overlay/imagen").json()["imagen_id"] == first

    assert client.post("/estudio/imagenes/999/quitar", headers=headers).status_code == 404

    real = client.post(f"/estudio/imagenes/{first}/quitar", headers=headers)
    assert real.status_code == 200 and real.json() == {"imagen_id": None}


def test_anonymous_401_viewer_403_and_csrf_is_checked_independently_of_role(tools):
    # M7: los tres POST nuevos exigen sesión (401 anónimo); la miniatura exige rol
    # admin (403 viewer); y el chequeo de rol y el de CSRF son pasos separados — un
    # viewer con su propio CSRF real sigue cayendo por rol, y un admin sin cabecera
    # sigue cayendo por CSRF, no al revés.
    anonymous = tools.client()
    assert (
        anonymous.post(
            "/estudio/turnos/1/herramienta",
            json={"call_id": "c", "name": "clima", "arguments": "{}"},
        ).status_code
        == 401
    )
    assert anonymous.post("/estudio/imagenes/1/mostrar").status_code == 401
    assert anonymous.post("/estudio/imagenes/1/quitar").status_code == 401
    # Minor (revisión final): la miniatura es un GET usado como src de <img> — sin
    # sesión tiene que dar 401 JSON, no un 303 a /login (una redirección ahí no sirve
    # de nada: el navegador no va a mostrar la página de login dentro de un <img>).
    thumb_anon = anonymous.get("/estudio/imagenes/1")
    assert thumb_anon.status_code == 401 and thumb_anon.json() == {
        "error": "Hace falta iniciar sesión."
    }

    seed(tools.settings, "vista@ejemplo.com")
    viewer = tools.client()
    login(viewer, "vista@ejemplo.com")
    assert viewer.get("/estudio/imagenes/1").status_code == 403
    viewer_csrf = csrf_of(viewer)
    assert (
        viewer.post("/estudio/imagenes/1/mostrar", headers={"X-CSRF": viewer_csrf}).status_code
        == 403
    )

    client, _ = login_admin(tools)
    assert client.post("/estudio/imagenes/1/mostrar").status_code == 403


def test_overlay_csp_allows_polling_and_images(tools):
    client, _ = login_admin(tools)
    csp = client.get("/overlay").headers["content-security-policy"]
    assert "connect-src 'self'" in csp and "img-src 'self'" in csp and "'unsafe" not in csp


def test_estudio_page_has_the_tools_panel_and_timeouts(tools):
    client, _ = login_admin(tools)
    html = client.get("/estudio").text
    for control in (
        'id="herramienta"',
        'id="imagen-panel"',
        # Escucha continua (Task 5): ya no hay botón "Mostrar" — la imagen se muestra
        # sola (auto-show, spec §1); "Quitar de pantalla" sigue siendo manual.
        'id="quitar"',
        'id="pantalla"',
    ):
        assert control in html
    assert (
        'data-tool-timeout-search="8"' in html
        and 'data-tool-timeout-weather="3"' in html
        and 'data-tool-timeout-image="40"' in html
        and 'data-tool-watchdog-margin-s="5"' in html
    )
