import json
from pathlib import Path

import pytest
from dori_portal.agent.config import load_estudio_settings
from dori_portal.agent.tools import schema, search

FIX = Path(__file__).parent / "fixtures"


class Resp:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload

    def json(self):
        return self._payload


def test_run_posts_web_search_and_parses_text_and_sources(estudio_env):
    s = load_estudio_settings(estudio_env)
    fixture = json.loads((FIX / "responses_web_search.json").read_text())
    calls = []

    def post(url, *, headers, json, timeout):
        calls.append((url, headers, json, timeout))
        return Resp(200, fixture)

    out = search.run("qué pasó hoy en La Paz", settings=s, post=post, today="2026-09-18")
    url, headers, body, timeout = calls[0]
    assert url == search.RESPONSES_URL and headers["Authorization"] == "Bearer sk-test-no-es-real"
    # Medido al aire (2026-09-24): con el razonamiento por defecto gpt-5.5 tardaba ~10 s
    # y 7 de 8 búsquedas se cortaban; con esfuerzo bajo y contexto chico, ~6 s.
    assert body["model"] == "gpt-5.5"
    assert body["tools"] == [{"type": "web_search", "search_context_size": "low"}]
    assert body["reasoning"] == {"effort": "low"}
    # La consulta va como turno de usuario aparte, no concatenada a mano dentro de la
    # instrucción: así el texto de terceros (lo que alguien le pida buscar) nunca se
    # mezcla con las instrucciones del desarrollador en el mismo string.
    assert body["input"] == [
        {"role": "developer", "content": body["input"][0]["content"]},
        {"role": "user", "content": "qué pasó hoy en La Paz"},
    ]
    developer_text = body["input"][0]["content"]
    assert "2026-09-18" in developer_text and "60 palabras" in developer_text
    assert "qué pasó hoy en La Paz" not in developer_text
    assert timeout == 8
    assert out["fuente"] == "búsqueda web" and out["resumen"].startswith("El Gobierno")
    assert [f["url"] for f in out["fuentes"]] == [
        "https://www.la-razon.com/x",
        "https://www.paginasiete.bo/y",
    ]


def test_summary_is_capped_at_max_words(estudio_env):
    s = load_estudio_settings({**estudio_env, "DORI_SEARCH_MAX_WORDS": "5"})
    payload = {
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "uno dos tres cuatro cinco seis siete",
                        "annotations": [],
                    }
                ],
            }
        ]
    }
    out = search.run("x", settings=s, post=lambda *a, **k: Resp(200, payload), today="2026-09-18")
    assert out["resumen"] == "uno dos tres cuatro cinco…" and out["fuentes"] == []


def test_errors_never_carry_the_body(estudio_env):
    s = load_estudio_settings(estudio_env)
    with pytest.raises(schema.ToolError, match="no respondió") as error:
        search.run(
            "x",
            settings=s,
            post=lambda *a, **k: Resp(401, {"error": {"message": "sk-test-no-es-real"}}),
            today="2026-09-18",
        )
    assert "sk-test" not in str(error.value)
    # Finding 4: un 401 (transporte que ni respondió 2xx) no se cobró.
    assert error.value.billed is False
    with pytest.raises(schema.ToolError, match="no devolvió") as empty:
        search.run(
            "x", settings=s, post=lambda *a, **k: Resp(200, {"output": []}), today="2026-09-18"
        )
    # Un 200 sin texto SÍ se cobró: el transporte respondió, solo que sin nada útil.
    assert empty.value.billed is True


def test_source_titles_are_capped_at_120_chars(estudio_env):
    # Finding 5: un título largo de una fuente no puede tirar abajo el recorte del
    # resumen entero cuando wrap_output entra en juego más adelante.
    s = load_estudio_settings(estudio_env)
    payload = {
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "resumen",
                        "annotations": [
                            {
                                "type": "url_citation",
                                "url": "https://ejemplo.com/a",
                                "title": "T" * 200,
                            }
                        ],
                    }
                ],
            }
        ]
    }
    out = search.run("x", settings=s, post=lambda *a, **k: Resp(200, payload), today="2026-09-18")
    assert len(out["fuentes"][0]["titulo"]) == 120


def test_duplicate_urls_are_deduped_independently_of_the_source_cap(estudio_env):
    # Minor: separar el dedupe (`seen`) del tope de fuentes (_MAX_SOURCES) — antes, una
    # URL repetida que aparecía después de llenarse el cupo de fuentes visibles nunca
    # se marcaba como "vista", aunque el resultado final (menos de 3 fuentes útiles) no
    # cambiara. Acá se comprueba el caso visible: una URL duplicada nunca aparece dos
    # veces entre las fuentes devueltas, incluso mezclada con más URLs que el tope.
    s = load_estudio_settings(estudio_env)
    annotations = [
        {"type": "url_citation", "url": "https://ejemplo.com/a", "title": "A"},
        {"type": "url_citation", "url": "https://ejemplo.com/a", "title": "A otra vez"},
        {"type": "url_citation", "url": "https://ejemplo.com/b", "title": "B"},
        {"type": "url_citation", "url": "https://ejemplo.com/c", "title": "C"},
        {"type": "url_citation", "url": "https://ejemplo.com/d", "title": "D"},
    ]
    payload = {
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "resumen", "annotations": annotations}],
            }
        ]
    }
    out = search.run("x", settings=s, post=lambda *a, **k: Resp(200, payload), today="2026-09-18")
    urls = [f["url"] for f in out["fuentes"]]
    assert len(urls) == len(set(urls)) == 3
    assert urls == ["https://ejemplo.com/a", "https://ejemplo.com/b", "https://ejemplo.com/c"]


PPLX_PAYLOAD = {
    "status": "completed",
    "output": [
        {
            "type": "search_results",
            "queries": ["precio diésel Bolivia hoy"],
            "results": [
                {"title": "Unitel", "url": "https://unitel.bo/a"},
                {"title": "Los Tiempos", "url": "https://lostiempos.com/b"},
                {"title": "Unitel otra vez", "url": "https://unitel.bo/a"},
                {"title": "Red Uno", "url": "https://reduno.com.bo/c"},
                {"title": "Erbol", "url": "https://erbol.com.bo/d"},
            ],
        },
        {
            "type": "message",
            "content": [
                {
                    "type": "output_text",
                    "text": "**Bs 17,95 por litro**, según **Unitel** ([unitel.bo](https://unitel.bo/a)).",
                }
            ],
        },
    ],
}


def test_perplexity_provider_posts_its_preset_and_parses_text_and_sources(estudio_env):
    # Medido al aire (2026-09-24, 15 preguntas): preset low acertó todas, ~7,7 s típico,
    # nunca pasó 17 s y cuesta ~US$0,005; OpenAI medio se cortó 2 veces a los 20 s.
    s = load_estudio_settings({**estudio_env, "DORI_SEARCH_PROVIDER": "perplexity"})
    calls = []

    def post(url, *, headers, json, timeout):
        calls.append((url, headers, json, timeout))
        return Resp(200, PPLX_PAYLOAD)

    out = search.run("precio del diésel", settings=s, post=post, today="2026-09-24")
    url, headers, body, timeout = calls[0]
    assert url == search.PERPLEXITY_URL
    assert headers["Authorization"] == "Bearer pplx-test-no-es-real"
    assert body["preset"] == "low" and body["input"] == "precio del diésel"
    assert "precio del diésel" not in body["instructions"]
    assert "2026-09-24" in body["instructions"] and "60 palabras" in body["instructions"]
    assert timeout == 8
    # Sin markdown ni links dentro del texto: DORI lo dice en voz alta.
    assert out["resumen"] == "Bs 17,95 por litro, según Unitel."
    assert [f["url"] for f in out["fuentes"]] == [
        "https://unitel.bo/a",
        "https://lostiempos.com/b",
        "https://reduno.com.bo/c",
    ]
    assert out["fuente"] == "búsqueda web"


def test_both_providers_are_told_the_show_is_in_bolivia(estudio_env):
    # Con "últimas noticias de Santa Cruz", Perplexity fast contestó sobre Santa Cruz
    # de Argentina.
    seen = []

    def post(url, *, headers, json, timeout):
        seen.append(json)
        return Resp(200, PPLX_PAYLOAD)

    for provider in ("perplexity", "openai"):
        s = load_estudio_settings({**estudio_env, "DORI_SEARCH_PROVIDER": provider})
        try:
            search.run("Santa Cruz", settings=s, post=post, today="2026-09-24")
        except schema.ToolError:
            pass  # el payload de Perplexity no es una respuesta válida de OpenAI
    perplexity_text = seen[0]["instructions"]
    openai_text = seen[1]["input"][0]["content"]
    for text in (perplexity_text, openai_text):
        assert "El programa es de Bolivia" in text and "asume Bolivia" in text


def test_perplexity_errors_never_carry_the_body(estudio_env):
    s = load_estudio_settings({**estudio_env, "DORI_SEARCH_PROVIDER": "perplexity"})
    bad = Resp(401, {"error": {"message": "pplx-test-no-es-real"}})
    with pytest.raises(schema.ToolError, match="no respondió") as error:
        search.run("x", settings=s, post=lambda *a, **k: bad, today="2026-09-24")
    assert "pplx" not in str(error.value) and error.value.billed is False
    with pytest.raises(schema.ToolError, match="no devolvió") as empty:
        search.run(
            "x", settings=s, post=lambda *a, **k: Resp(200, {"output": []}), today="2026-09-24"
        )
    assert empty.value.billed is True


def test_openai_summary_drops_inline_links_too(estudio_env):
    s = load_estudio_settings(estudio_env)
    payload = {
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": "Dólar a **Bs 12,26** ([notibol.com](https://notibol.com/x?utm_source=openai)).",
                        "annotations": [],
                    }
                ],
            }
        ]
    }
    out = search.run("x", settings=s, post=lambda *a, **k: Resp(200, payload), today="2026-09-24")
    assert out["resumen"] == "Dólar a Bs 12,26."
