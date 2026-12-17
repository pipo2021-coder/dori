"""Logs estructurados: un objeto JSON por línea, con el tiempo en epoch (CLAUDE.md §8)."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

# Red de seguridad: un campo cuyo nombre CONTIENE alguna de estas palabras casi seguro
# lleva algo que no puede quedar escrito en un log (coincidencia por subcadena, no
# exacta: así "session_token" o "new_password" también quedan afuera).
_SENSITIVE = {"password", "token", "code", "secret", "csrf"}


def formatEpoch(epoch: float) -> str:  # el nombre lo fija CLAUDE.md §8
    return datetime.fromtimestamp(int(epoch), tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def log(event: str, *, ts: float, stream=None, **fields) -> None:
    bad = sorted(key for key in fields if any(word in key.lower() for word in _SENSITIVE))
    if bad:
        raise ValueError("campo sensible en un log: " + ", ".join(bad))
    line = json.dumps({"ts": int(ts), "event": event, **fields}, ensure_ascii=False)
    (stream or sys.stdout).write(line + "\n")
