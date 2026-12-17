"""Generación de imágenes con la Images API. El archivo queda en images_dir; mostrarlo en
el overlay es una decisión del operador, no de esta función."""

from __future__ import annotations

import base64
import binascii
from pathlib import Path

from dori_portal.agent.tools.schema import ToolError

IMAGES_URL = "https://api.openai.com/v1/images/generations"


def generate(description: str, *, settings, post, turn_id: int, sequence: int) -> dict:
    response = post(
        IMAGES_URL,
        headers={
            "Authorization": f"Bearer {settings.openai_api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": settings.image_model,
            "prompt": description,
            "size": "1024x1024",
            "quality": "medium",
            "output_format": "webp",
            "n": 1,
        },
        timeout=settings.tool_timeout_image_s,
    )
    if response.status_code != 200:
        code = ""
        try:
            code = str(response.json().get("error", {}).get("code", ""))
        except (ValueError, AttributeError):
            pass
        if code == "moderation_blocked":
            raise ToolError("no puedo generar esa imagen")
        raise ToolError("el generador de imágenes no respondió")
    data = response.json().get("data") or [{}]
    encoded = data[0].get("b64_json")
    # billed=True en las dos ramas de abajo: el transporte ya respondió 2xx (llegamos
    # hasta acá), solo que sin una imagen usable — la llamada se cobró igual (finding 4).
    if not encoded:
        raise ToolError("el generador no devolvió imagen", billed=True)
    try:
        content = base64.b64decode(encoded, validate=True)
    except binascii.Error as error:
        raise ToolError("el generador no devolvió imagen", billed=True) from error
    name = f"{turn_id}-{sequence}.webp"
    # Escritura no atómica: el archivo se crea acá, pero la fila que lo referencia en
    # `imagenes` recién se inserta después, en registry.run (dentro de una transacción
    # que puede rechazar la llamada por tope). Si eso pasa, el .webp queda huérfano en
    # disco — aceptable: es un archivo suelto, no un estado inconsistente que alguien lea.
    (Path(settings.images_dir) / name).write_bytes(content)
    return {"archivo": name, "descripcion": description}
