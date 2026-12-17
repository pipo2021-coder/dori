"""Búsqueda web para buscar_web. Devuelve un resumen corto y hasta tres fuentes; el modelo
de voz lo dice citando el medio.

Dos proveedores (DORI_SEARCH_PROVIDER, ADR 2026-09-24 en CLAUDE.md §2): la Agent API de
Perplexity (por defecto en producción: en 15 preguntas reales acertó todas, ~7,7 s típico
y ~US$0,005 por búsqueda) y la Responses API de OpenAI con web_search (la de antes: se
cortó 2 veces a los 20 s y cuesta ~4 veces más)."""

from __future__ import annotations

import re

from dori_portal.agent.tools.schema import ToolError

RESPONSES_URL = "https://api.openai.com/v1/responses"
PERPLEXITY_URL = "https://api.perplexity.ai/v1/responses"
# El resumen se dice en voz alta: sin links markdown ni el "(dominio)" que agregan los
# proveedores, y sin negritas.
_INLINE_LINK = re.compile(r"\s*\(\[[^\]]*\]\([^)]*\)\)|\[([^\]]*)\]\([^)]*\)")
_MAX_SOURCES = 3  # cuántas fuentes se le pasan al modelo de voz: más no las va a decir
_TITLE_MAX_CHARS = 120  # finding 5: un título sin tope puede tirar abajo el recorte de
# wrap_output más adelante (ver schema.wrap_output) — un título largo no puede costarle
# el resumen a DORI.


def _instruction(*, max_words: int, today: str) -> str:
    return (
        f"Hoy es {today}. Busca en la web y responde en español, en {max_words} palabras o "
        "menos, solo con hechos verificables y actuales. Nombra el medio de cada dato. "
        # "Últimas noticias de Santa Cruz" salía con Santa Cruz de Argentina.
        "El programa es de Bolivia: ante un lugar o un nombre ambiguo, asume Bolivia."
    )


def _cap_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) <= max_words:
        return text.strip()
    return " ".join(words[:max_words]) + "…"


def _speakable(text: str) -> str:
    def keep_text(match):
        return match.group(1) or ""

    text = _INLINE_LINK.sub(keep_text, text).replace("**", "")
    return re.sub(r"\s+([.,;:])", r"\1", " ".join(text.split())).strip()


def _result(summary: str, sources: list, *, settings) -> dict:
    summary = _speakable(summary)
    if not summary:
        # billed=True: el transporte respondió 2xx (llegamos hasta acá), solo que sin
        # texto útil — la llamada se cobró igual (finding 4).
        raise ToolError("la búsqueda no devolvió nada", billed=True)
    return {
        "resumen": _cap_words(summary, settings.search_max_words),
        "fuentes": sources,
        "fuente": "búsqueda web",
    }


def run(query: str, *, settings, post, today: str) -> dict:
    if settings.search_provider == "perplexity":
        return _run_perplexity(query, settings=settings, post=post, today=today)
    return _run_openai(query, settings=settings, post=post, today=today)


def _run_perplexity(query: str, *, settings, post, today: str) -> dict:
    response = post(
        PERPLEXITY_URL,
        headers={
            "Authorization": f"Bearer {settings.perplexity_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "preset": settings.search_preset,
            # La consulta va aparte de las instrucciones, igual que con OpenAI: el texto
            # de terceros nunca se mezcla con lo que manda el desarrollador.
            "instructions": _instruction(max_words=settings.search_max_words, today=today),
            "input": query,
        },
        timeout=settings.tool_timeout_search_s,
    )
    if response.status_code != 200:
        raise ToolError("la búsqueda no respondió")
    texts, sources, seen = [], [], set()
    for item in response.json().get("output", []):
        if item.get("type") == "search_results":
            for hit in item.get("results", []):
                url = hit.get("url")
                if not url or url in seen:
                    continue
                seen.add(url)
                if len(sources) < _MAX_SOURCES:
                    sources.append(
                        {"titulo": (hit.get("title") or "")[:_TITLE_MAX_CHARS], "url": url}
                    )
        elif item.get("type") == "message":
            texts += [
                part.get("text", "")
                for part in item.get("content", [])
                if part.get("type") == "output_text"
            ]
    return _result(" ".join(t for t in texts if t), sources, settings=settings)


def _run_openai(query: str, *, settings, post, today: str) -> dict:
    response = post(
        RESPONSES_URL,
        headers={
            "Authorization": f"Bearer {settings.openai_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": settings.search_model,
            # Medido al aire (2026-09-24): con el razonamiento por defecto gpt-5.5
            # tardaba ~10 s y 7 de 8 búsquedas se cortaban en el tope; con esfuerzo
            # bajo y pocas páginas leídas, ~6 s con noticias igual de actuales.
            "reasoning": {"effort": settings.search_effort},
            "tools": [{"type": "web_search", "search_context_size": "low"}],
            # La consulta va como turno de usuario aparte, no concatenada a mano dentro
            # de la instrucción: el texto de un tercero (lo que alguien pida buscar)
            # nunca se mezcla con las instrucciones del desarrollador en el mismo string.
            "input": [
                {
                    "role": "developer",
                    "content": _instruction(max_words=settings.search_max_words, today=today),
                },
                {"role": "user", "content": query},
            ],
        },
        timeout=settings.tool_timeout_search_s,
    )
    if response.status_code != 200:
        # El cuerpo de error puede repetir la clave: no se propaga.
        raise ToolError("la búsqueda no respondió")
    texts, sources, seen = [], [], set()
    for item in response.json().get("output", []):
        if item.get("type") != "message":
            continue
        for part in item.get("content", []):
            if part.get("type") != "output_text":
                continue
            texts.append(part.get("text", ""))
            for note in part.get("annotations", []):
                url = note.get("url")
                # Minor: el dedupe (`seen`) es independiente del tope de fuentes que se
                # le pasan al modelo de voz (_MAX_SOURCES) — antes, `seen.add(url)`
                # solo corría si TAMBIÉN entraba bajo el tope, así que una URL vista
                # mientras el cupo ya estaba lleno nunca quedaba marcada como vista.
                # Sin efecto práctico hoy (una URL de más, con el cupo lleno, tampoco
                # se agregaría la próxima vez), pero mezclar las dos condiciones en un
                # solo `if` es frágil: separarlas deja cada una clara por sí sola.
                if note.get("type") != "url_citation" or not url or url in seen:
                    continue
                seen.add(url)
                if len(sources) < _MAX_SOURCES:
                    # _TITLE_MAX_CHARS: un título sin límite puede, por sí solo, tirar
                    # abajo el recorte de wrap_output más adelante (finding 5) — un
                    # título de una fuente no puede costarle el resumen entero a DORI.
                    sources.append({"titulo": note.get("title", "")[:_TITLE_MAX_CHARS], "url": url})
    return _result(" ".join(text for text in texts if text), sources, settings=settings)
