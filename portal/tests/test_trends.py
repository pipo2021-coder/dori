from dori_portal.agent import trends

from .test_flows import NOW  # 2026-09-17 10:13:20 en La Paz

PAYLOAD = {
    "lugares": [
        {
            "lugar": "El Alto",
            "actualizado": "2026-09-17T09:00:00-04:00",
            "temas": [
                {
                    "titulo": "Bloqueo en la Ceja",
                    "resumen": "Vecinos bloquean desde la mañana. Piden obras.",
                    "sentimiento": "PREOCUPACION",
                    "videos": 42,
                },
                {"titulo": "Feria 16 de Julio", "resumen": "", "sentimiento": "RARO", "videos": 9},
            ],
        },
        {
            "lugar": "La Paz",
            "actualizado": "2026-09-15T14:00:00-04:00",  # más de 24 h
            "temas": [{"titulo": "Viejo", "resumen": "", "sentimiento": "HUMOR", "videos": 1}],
        },
    ]
}


def test_render_places_and_topics():
    text = trends.render(trends.parse(PAYLOAD), now=NOW)
    # Sin "trends", sin "últimas 24 horas", sin hora de actualización: al aire DORI lo
    # repetía todo antes del dato (pedido del usuario, 2026-09-24). El filtro de 24 h
    # sigue, pero es interno.
    assert text.splitlines()[0] == "- Lo que se habla en redes sociales, por lugar:"
    assert "actualizado" not in text and "trends" not in text and "24 horas" not in text
    assert text.splitlines()[1] == (
        "  El Alto: Bloqueo en la Ceja (preocupación): "
        "Vecinos bloquean desde la mañana. Piden obras; Feria 16 de Julio."
    )


def test_places_older_than_24_hours_are_left_out_at_render_time():
    text = trends.render(trends.parse(PAYLOAD), now=NOW)
    assert "La Paz" not in text
    # El mismo valor en caché, 24 h después: ya no queda nada que decir.
    assert trends.render(trends.parse(PAYLOAD), now=NOW + 86_400) == ""


def test_bad_timestamps_drop_only_that_place():
    places = [
        {**PAYLOAD["lugares"][0], "lugar": "Sin zona", "actualizado": "2026-09-17T09:00:00"},
        {**PAYLOAD["lugares"][0], "lugar": "Basura", "actualizado": "ayer"},
        {**PAYLOAD["lugares"][0], "lugar": "Futuro", "actualizado": "2026-09-20T09:00:00-04:00"},
        PAYLOAD["lugares"][0],
    ]
    text = trends.render(trends.parse({"lugares": places}), now=NOW)
    assert "Sin zona" not in text and "Basura" not in text and "Futuro" not in text
    assert "El Alto" in text


def test_caps_and_cleaning():
    topic = {
        "titulo": "## t" + "x" * 300,
        "resumen": "r" * 500,
        "sentimiento": "HUMOR",
        "videos": 3,
    }
    place = {**PAYLOAD["lugares"][0], "temas": [topic] * 9}
    value = trends.parse({"lugares": [place] * 40})
    assert len(value) == 30 and len(value[0].temas) == 5
    assert "#" not in value[0].temas[0].titulo and len(value[0].temas[0].titulo) <= 150
    assert len(value[0].temas[0].resumen) <= 200


def test_unknown_sentiment_is_omitted_and_empty_payloads_give_nothing():
    value = trends.parse(PAYLOAD)
    assert value[0].temas[1].sentimiento is None
    for bad in (None, {}, {"lugares": []}, {"lugares": [{"lugar": "X", "temas": []}]}):
        assert trends.parse(bad) is None
    assert trends.render(None, now=NOW) == ""
