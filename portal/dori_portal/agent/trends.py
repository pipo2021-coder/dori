"""Temas del día por lugar de trends (un lugar = un scraper, p. ej. "El Alto"), del
endpoint `temas-hoy` (spec 2026-09-23-datos-del-dia §5). El filtro de 24 h corre al
renderizar, no al parsear: un valor viejo que quedó en caché por una caída larga deja
de decirse solo."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from dori_portal.agent.sources import clean, count

MAX_LUGARES, MAX_TEMAS = 30, 5
MAX_AGE_S = 86_400
# Tolerancia para relojes desparejos entre servidores: un `actualizado` apenas en el
# futuro vale; uno de días adelante es un dato roto.
_FUTURE_SLACK_S = 3_600
_MAX_LUGAR, _MAX_TITULO, _MAX_RESUMEN = 60, 150, 200
_SENTIMIENTOS = {
    "ENOJO": "enojo",
    "ALEGRIA": "alegría",
    "PREOCUPACION": "preocupación",
    "HUMOR": "humor",
    "INFORMATIVO": "informativo",
}


@dataclass(frozen=True)
class Tema:
    titulo: str
    resumen: str
    sentimiento: str | None
    videos: int


@dataclass(frozen=True)
class Lugar:
    lugar: str
    actualizado: int
    temas: tuple[Tema, ...]


def _epoch(value) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return int(moment.timestamp())


def _topic(item) -> Tema | None:
    if not isinstance(item, dict):
        return None
    titulo = clean(item.get("titulo"), _MAX_TITULO)
    if not titulo:
        return None
    sentiment = item.get("sentimiento")
    return Tema(
        titulo=titulo,
        resumen=clean(item.get("resumen"), _MAX_RESUMEN),
        sentimiento=_SENTIMIENTOS.get(sentiment) if isinstance(sentiment, str) else None,
        videos=count(item.get("videos")) or 0,
    )


def _place(item) -> Lugar | None:
    if not isinstance(item, dict):
        return None
    name = clean(item.get("lugar"), _MAX_LUGAR)
    updated = _epoch(item.get("actualizado"))
    raw = item.get("temas")
    if not name or updated is None or not isinstance(raw, list):
        return None
    topics = tuple(t for t in (_topic(x) for x in raw) if t is not None)[:MAX_TEMAS]
    return Lugar(name, updated, topics) if topics else None


def parse(payload) -> tuple[Lugar, ...] | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("lugares"), list):
        return None
    places = tuple(p for p in (_place(x) for x in payload["lugares"]) if p is not None)
    return places[:MAX_LUGARES] or None


def _say(topic: Tema) -> str:
    text = topic.titulo
    if topic.sentimiento:
        text += f" ({topic.sentimiento})"
    if topic.resumen:
        text += f": {topic.resumen.rstrip(' .')}"
    return text


def render(value: tuple[Lugar, ...] | None, *, now: int) -> str:
    fresh = [
        place for place in value or () if -_FUTURE_SLACK_S <= now - place.actualizado <= MAX_AGE_S
    ]
    if not fresh:
        return ""
    # Sin "trends", sin "últimas 24 horas" y sin hora de actualización: al aire DORI
    # repetía todo eso antes del dato (pedido del usuario, 2026-09-24). El filtro de
    # 24 h de arriba sigue siendo la garantía de que no se dice nada viejo.
    lines = ["- Lo que se habla en redes sociales, por lugar:"]
    for place in fresh:
        topics = "; ".join(_say(topic) for topic in place.temas)
        lines.append(f"  {place.lugar}: {topics}.")
    return "\n".join(lines)
