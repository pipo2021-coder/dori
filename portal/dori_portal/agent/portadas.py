"""Portadas de hoy de Automatizacion (Módulo E): las notas que más medios llevan en tapa,
ya contadas por el endpoint `portadas-hoy` (spec 2026-09-23-datos-del-dia §4). DORI
sintetiza "la portada de hoy" / "los 3 temas principales" a partir de las primeras.

`regiones` (opcional, 2026-09-24): las portadas de los medios de cada región
(`Pagina.region` en Automatizacion), ordenadas por la posición en tapa — para "¿qué dicen
las portadas de Santa Cruz?". Si el endpoint todavía no lo manda, todo sigue igual."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from dori_portal.agent.sources import clean, count

MAX_NOTAS = 10
_MAX_TITULO, _MAX_EXTRACTO = 200, 300
# Pasados estos días, una portada vieja (Automatizacion caído varios días) ya no es
# material de aire; una con fecha futura es un dato roto. En los dos casos no se dice.
MAX_AGE_DAYS = 2
MAX_REGIONES, MAX_NOTAS_REGION = 12, 5
_MAX_REGION = 60


@dataclass(frozen=True)
class Nota:
    titulo: str
    extracto: str
    en_portadas: int


@dataclass(frozen=True)
class Region:
    region: str
    medios: int
    titulos: tuple[str, ...]


@dataclass(frozen=True)
class Portadas:
    fecha: str
    medios: int
    notas: tuple[Nota, ...]
    regiones: tuple[Region, ...] = ()


def _valid_date(value) -> str | None:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def parse(payload) -> Portadas | None:
    if not isinstance(payload, dict):
        return None
    fecha = _valid_date(payload.get("fecha"))
    raw = payload.get("notas")
    if fecha is None or not isinstance(raw, list):
        return None
    notas = []
    for item in raw:
        if len(notas) == MAX_NOTAS:
            break
        if not isinstance(item, dict):
            continue
        titulo = clean(item.get("titulo"), _MAX_TITULO)
        veces = count(item.get("en_portadas"))
        if not titulo or not veces:
            continue
        notas.append(Nota(titulo, clean(item.get("extracto"), _MAX_EXTRACTO), veces))
    if not notas:
        return None
    return Portadas(
        fecha, count(payload.get("medios")) or 0, tuple(notas), _regions(payload.get("regiones"))
    )


def _region(item) -> Region | None:
    if not isinstance(item, dict):
        return None
    name = clean(item.get("region"), _MAX_REGION)
    raw = item.get("notas")
    if not name or not isinstance(raw, list):
        return None
    titles = tuple(
        title
        for title in (
            clean(nota.get("titulo"), _MAX_TITULO) for nota in raw if isinstance(nota, dict)
        )
        if title
    )[:MAX_NOTAS_REGION]
    return Region(name, count(item.get("medios")) or 0, titles) if titles else None


def _regions(raw) -> tuple[Region, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(r for r in (_region(item) for item in raw) if r is not None)[:MAX_REGIONES]


def render(value: Portadas | None, *, today: str) -> str:
    if value is None:
        return ""
    age = (date.fromisoformat(today) - date.fromisoformat(value.fecha)).days
    if not 0 <= age <= MAX_AGE_DAYS:
        return ""
    day = date.fromisoformat(value.fecha).strftime("%d/%m")
    media = f", {value.medios} medios" if value.medios else ""
    tail = ": lo que más medios llevan en tapa, en orden:"
    if value.fecha == today:
        lines = [f"- Portadas de hoy ({day}{media}){tail}"]
    else:
        lines = [f"- Portadas del {day}{media} (hoy todavía no hay; son las más recientes){tail}"]
    for position, nota in enumerate(value.notas, start=1):
        times = "en 1 portada" if nota.en_portadas == 1 else f"en {nota.en_portadas} portadas"
        summary = f" {nota.extracto}" if nota.extracto else ""
        lines.append(f"  {position}. {nota.titulo} — {times}.{summary}")
    if value.regiones:
        when = "hoy" if value.fecha == today else f"del {day}"
        lines.append(f"- Portadas por región ({when}), la nota principal primero:")
        for region in value.regiones:
            media = "1 medio" if region.medios == 1 else f"{region.medios} medios"
            lines.append(f"  {region.region} ({media}): {'; '.join(region.titulos)}.")
    return "\n".join(lines)
