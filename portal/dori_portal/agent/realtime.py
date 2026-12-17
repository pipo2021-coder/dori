"""Claves efímeras de OpenAI Realtime. Referencia: POST /v1/realtime/client_secrets; el
navegador después negocia WebRTC contra /v1/realtime/calls con esa clave. La configuración
de la sesión viaja dentro de la clave: el navegador no puede cambiarla.

Escucha barata (spec 2026-09-18-escucha-barata-design.md): son DOS sesiones por programa,
con una clave cada una. La de **transcripción** es la que oye todo el programa (el
micrófono entra ahí y cuesta ~US$0,003 el minuto); la de **voz** habla.

Conversación por botón (spec 2026-09-20-conversacion-por-boton-design.md): la de voz
recibe audio SOLO mientras el operador tiene una conversación abierta —ahí el navegador
le mete el micrófono en caliente— así que vuelve a configurar
`audio.input.transcription`: es de donde sale la pregunta de cada turno."""

from __future__ import annotations

from dataclasses import dataclass

from dori_portal.agent.config import EstudioSettings
from dori_portal.agent.tools import schema

CLIENT_SECRETS_URL = "https://api.openai.com/v1/realtime/client_secrets"
CALLS_URL = "https://api.openai.com/v1/realtime/calls"
# Segundos de espera a OpenAI al pedir la clave. No es política de aire: es red.
_HTTP_TIMEOUT_S = 10


class RealtimeError(Exception):
    """OpenAI no entregó una clave. El mensaje lleva el estado HTTP, nunca el cuerpo."""


@dataclass(frozen=True)
class ClientSecret:
    value: str
    expires_at: int


def session_config(settings: EstudioSettings, instructions: str) -> dict:
    return {
        "expires_after": {"anchor": "created_at", "seconds": settings.client_secret_ttl_s},
        "session": {
            "type": "realtime",
            "model": settings.realtime_model,
            "instructions": instructions,
            "output_modalities": ["audio"],
            "max_output_tokens": settings.max_output_tokens,
            # Escucha continua (spec §2): el contexto de una sesión de horas no entra
            # en la ventana del modelo. "auto" deja que el servidor de OpenAI recorte
            # lo más viejo cuando hace falta, en vez de que la sesión se corte sola.
            "truncation": "auto",
            "audio": {
                "input": {
                    # Conversación por botón (spec 2026-09-20 §5): mientras nadie abre
                    # una conversación, esta sesión no recibe audio (su transceiver va
                    # sin pista) y las frases del programa le entran escritas. Cuando el
                    # operador aprieta Hablar, el navegador le mete el micrófono en
                    # caliente y ESTO es lo que transcribe lo que oye: es la pregunta de
                    # cada turno. Se configura acá, en la clave, porque el navegador no
                    # puede cambiar la sesión a su antojo — y no cuesta nada hasta que
                    # entra audio de verdad.
                    "transcription": {
                        "model": settings.transcribe_model,
                        "language": "es",
                    },
                    # Regla 1 de aire (ADR 2026-09-20): DORI no habla fuera de una
                    # conversación. `create_response: False` es el estado de reposo de
                    # la sesión; Hablar lo pasa a True con un `session.update` y Cortar
                    # lo devuelve a False. `interrupt_response` nunca cambia: a DORI no
                    # se la interrumpe hablándole encima, se la corta con Silenciar.
                    "turn_detection": {
                        "type": "server_vad",
                        "create_response": False,
                        "interrupt_response": False,
                    },
                },
                "output": {"voice": settings.realtime_voice},
            },
            "tools": schema.TOOLS,
            "tool_choice": "auto",
        },
    }


def transcription_session_config(settings: EstudioSettings) -> dict:
    """La sesión que oye (escucha barata, spec §3). Solo transcribe: no tiene modelo de
    voz, ni instrucciones, ni herramientas — es lo que la hace barata. El VAD del
    servidor marca dónde termina cada frase; el navegador compara lo transcrito contra
    la palabra de disparo."""
    return {
        "expires_after": {"anchor": "created_at", "seconds": settings.client_secret_ttl_s},
        "session": {
            "type": "transcription",
            "audio": {
                "input": {
                    # Sin idioma fijo el transcriptor adivinaba turco o japonés en frases
                    # cortas: el idioma es español siempre. Y SIN prompt de vocabulario:
                    # con silencio o ruido lo devolvía como si alguien lo hubiera dicho
                    # ("Dori, Dory, Doris.") y DORI hablaba sola. Las variantes de
                    # DORI_WAKE_VARIANTS cubren las grafías del nombre.
                    "transcription": {"model": settings.transcribe_model, "language": "es"},
                    "turn_detection": {"type": "server_vad"},
                },
            },
        },
    }


def _mint(settings: EstudioSettings, body: dict, *, post) -> ClientSecret:
    """El transporte compartido por las dos claves: mismo endpoint, mismos errores."""
    response = post(
        CLIENT_SECRETS_URL,
        headers={
            "Authorization": f"Bearer {settings.openai_api_key}",
            "Content-Type": "application/json",
        },
        json=body,
        timeout=_HTTP_TIMEOUT_S,
    )
    if response.status_code != 200:
        # El cuerpo de error de OpenAI puede repetir la clave: no se propaga.
        raise RealtimeError(f"OpenAI respondió {response.status_code} al pedir la clave efímera")
    payload = response.json()
    value, expires_at = payload.get("value"), payload.get("expires_at")
    if not isinstance(value, str) or not value or not isinstance(expires_at, int):
        raise RealtimeError("OpenAI respondió sin value o sin expires_at")
    return ClientSecret(value=value, expires_at=expires_at)


def create_client_secret(settings: EstudioSettings, instructions: str, *, post) -> ClientSecret:
    """La clave de la sesión de voz: la que habla."""
    return _mint(settings, session_config(settings, instructions), post=post)


def create_transcription_secret(settings: EstudioSettings, *, post) -> ClientSecret:
    """La clave de la sesión de transcripción: la que oye."""
    return _mint(settings, transcription_session_config(settings), post=post)
