"""Rutas de /estudio: la consola del operador y el contrato JSON que usa estudio.js.
Solo enruta, valida y delega: la política vive en dori_portal.agent."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Path, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from dori_portal import db, jsonlog, security
from dori_portal.agent import daily, programs, prompt, realtime, turns
from dori_portal.agent.config import EstudioSettings, parse_nonnegative_decimal
from dori_portal.agent.tools import registry

# I3: un turn_id (o program_id, image_id) fuera del rango de INTEGER de SQLite (64 bits
# con signo) nunca puede existir en la base; sin este tope, sqlite3 revienta con
# OverflowError (500 crudo) en vez de simplemente no encontrarlo (404). Mismo criterio
# que app.py usa para user_id. Públicos (sin guion bajo): app.py los reusa para sus
# propias rutas de imagen (/overlay/imagen*), que comparten este mismo rango de validación.
# Nota: FastAPI muta el FieldInfo de Path() al asociarlo a un nombre de parámetro (fija
# su alias) — un objeto separado por nombre de parámetro, aunque compartan el mismo
# rango. Reusar el mismo objeto bajo dos nombres distintos corrompe el ruteo del primero
# (bug real: ver git blame de este comentario).
TURN_ID = Path(ge=1, le=db.SQLITE_INT_MAX)
IMAGE_ID = Path(ge=1, le=db.SQLITE_INT_MAX)
PROGRAM_ID = Path(ge=1, le=db.SQLITE_INT_MAX)

# Los temas del overlay (spec de escucha continua §3/§4): fijos, no vienen de config —
# cambiarlos es una decisión de diseño visual, no de despliegue.
THEMES = ("noche", "papel", "senal")

NOT_CONFIGURED = "El estudio no está configurado en este servidor."
# Largo máximo de texto libre que el navegador manda al registro (pregunta, respuesta,
# transcripción). No es política de aire (eso son las 40 palabras): evita que un cliente
# roto llene la base.
_MAX_TEXT = 4000
# Mismo límite que agent.programs._MAX_TRANSCRIPT_CHARS: se repite acá (en vez de
# importar el nombre privado de otro módulo) para que el 400 de pydantic explique el
# problema en el momento, sin tener que llegar al ValueError de programs.add_transcript.
_MAX_TRANSCRIPT_CHARS = 2000
# Cuántas palabras trae como máximo un estado del overlay. No es política de aire: DORI
# corta a las 40 palabras en el TTS — esto es solo un tope anti-abuso del transporte.
_MAX_WORDS_IN_STATE = 60
_ALREADY_CLOSED = "el turno ya está cerrado"
_IMAGE_NOT_FOUND = "La imagen no existe."
_PROGRAM_NOT_FOUND = "El programa no existe."
_PROGRAM_NOT_ACTIVE = "el programa no está activo"
_PROGRAM_ALREADY_STOPPED = "el programa ya está detenido"
_TURN_WITHOUT_PROGRAM = "el turno no pertenece a un programa"
_RECONNECT_LIMIT_REACHED = "se alcanzó el máximo de reconexiones para este programa"
# Nunca el texto de una excepción de transporte (puede traer la URL o las cabeceras del
# pedido): un mensaje fijo alcanza para el navegador. El detalle real va solo al log, y
# ahí solo como nombre de clase (ver start_program).
_TRANSPORT_ERROR = "No se pudo completar el pedido a OpenAI."
# Los únicos mensajes que este módulo arma a propósito para mostrarse tal cual (nunca a
# partir de lo que mandó el cliente): el resto cae en el mensaje fijo por código de abajo.
# Lista blanca de mensajes, no de códigos de estado: `HTTPException(status_code=...)` sin
# `detail` explícito no queda en None — Starlette lo rellena solo con la frase HTTP
# genérica ("Not Found", "Bad Request", etc.), que por status-code sola sería indistinguible
# de un detail nuestro. Comparar contra el texto exacto evita ese falso positivo.
_TRUSTED_DETAILS = {
    _ALREADY_CLOSED,
    NOT_CONFIGURED,
    _IMAGE_NOT_FOUND,
    _PROGRAM_NOT_FOUND,
    _PROGRAM_NOT_ACTIVE,
    _PROGRAM_ALREADY_STOPPED,
    _TURN_WITHOUT_PROGRAM,
    _RECONNECT_LIMIT_REACHED,
}
_GENERIC_ERRORS = {
    401: "Hace falta iniciar sesión.",
    403: "No autorizado.",
    404: "El turno no existe.",
    400: "Pedido inválido.",
}


def error_body(status_code: int, detail: object) -> dict:
    """El cuerpo JSON de un error de /estudio/*, para el manejador de excepciones global
    de app.py. `detail` es el de la excepción; se devuelve tal cual solo si es uno de los
    mensajes fijos que este módulo arma a propósito (_TRUSTED_DETAILS). Para el resto, un
    mensaje fijo por código, nunca el eco de la entrada del cliente ni la frase genérica
    que Starlette rellena sola cuando no se pasó `detail`."""
    if isinstance(detail, str) and detail in _TRUSTED_DETAILS:
        return {"error": detail}
    return {"error": _GENERIC_ERRORS.get(status_code, "Ocurrió un error.")}


@dataclass
class Deps:
    settings: EstudioSettings | None
    now: Callable[[], int]
    today: Callable[[], str]
    conn_dep: object
    require_admin: Callable
    check_csrf: Callable
    render: Callable
    post: Callable
    get: Callable
    redirect_type: type


class TurnRequest(BaseModel):
    question: str = Field(default="", max_length=_MAX_TEXT)


class ToolCallRequest(BaseModel):
    call_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=40)
    arguments: str = Field(default="{}", max_length=2000)


class CloseRequest(BaseModel):
    # Los mismos valores que turns.RESULTS, a mano: un Literal no se puede construir
    # dinámicamente desde la tupla (`Literal[turns.RESULTS]` no es válido). Que no se
    # desalineen lo cubre test_close_request_result_type_matches_turns_results. Con esto,
    # un `result` inválido es un error de validación de pydantic (400 genérico, sin eco
    # de lo que mandó el cliente), no un ValueError de turns.close con el valor adentro.
    result: Literal["aire", "corte", "corte_auto", "descartado", "error", "silenciado"]
    answer: str = Field(default="", max_length=_MAX_TEXT)
    question: str = Field(default="", max_length=_MAX_TEXT)
    first_audio_ms: int | None = Field(default=None, ge=0)
    audio_ms: int | None = Field(default=None, ge=0)


class ProgramRequest(BaseModel):
    # Los mismos valores que THEMES, a mano — igual criterio que CloseRequest.result
    # (ver test_program_request_theme_type_matches_themes).
    theme: Literal["noche", "papel", "senal"] = "noche"


class ProgramStopRequest(BaseModel):
    audio_seconds: int = Field(ge=0)
    cost_usd: str = Field(min_length=1, max_length=32)

    @field_validator("cost_usd")
    @classmethod
    def _cost_usd_is_a_nonnegative_decimal(cls, value: str) -> str:
        # Minor (ronda 1): misma regla que agent.config usa para DORI_COSTO_*
        # (Decimal como texto, nunca NaN/Infinity/negativo) — un ValueError acá se
        # traduce en un 400 genérico (on_validation_error, app.py), nunca el eco de
        # lo que mandó el cliente.
        try:
            return str(parse_nonnegative_decimal(value))
        except ValueError as error:
            raise ValueError(f"cost_usd {error}") from error


class TranscriptRequest(BaseModel):
    t_s: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=_MAX_TRANSCRIPT_CHARS)
    triggered: bool = False


class EstadoRequest(BaseModel):
    # Los mismos valores que programs.STATES, a mano — igual criterio que
    # CloseRequest.result (ver test_estado_request_state_type_matches_program_states).
    # Hallazgo importante 2 (ronda 1): sin `imagen_id` — este POST no toca la imagen
    # (ver programs.set_state). La imagen solo cambia por auto-show, /mostrar y
    # /quitar; si un cliente viejo todavía manda `imagen_id`, pydantic lo descarta
    # como campo extra (mismo comportamiento que el resto de los DTOs de este módulo).
    state: Literal["idle", "listening", "thinking", "ready", "speaking", "offline"]
    words: list[str] = Field(default_factory=list, max_length=_MAX_WORDS_IN_STATE)
    theme: Literal["noche", "papel", "senal"]


def register(app: FastAPI, deps: Deps) -> None:
    settings = deps.settings
    persona = prompt.load_persona(settings.persona_path) if settings else ""

    def log_source_error(source: str, detail: str) -> None:
        # Una fuente de datos del día que falla (clave mal, servicio caído): queda en el
        # log para el operador. Nunca la clave ni el cuerpo — solo fuente y estado.
        jsonlog.log("datos_fuente_error", ts=deps.now(), source=source, detail=detail)

    day_data = (
        daily.build(settings, get=deps.get, now=deps.now, on_error=log_source_error)
        if settings
        else None
    )

    def require_admin_or_401(request: Request, conn):
        # Sin sesión (o incompleta) nunca puede redirigir a /login acá: ni un POST JSON
        # (el navegador no sigue redirecciones de fetch() como si fueran HTML) ni un
        # GET que se usa como src de <img> (image_thumbnail — una redirección ahí no
        # muestra nada, el navegador solo ve la imagen rota). deps.redirect_type es la
        # excepción Redirect de app.py.
        try:
            return deps.require_admin(request, conn)
        except deps.redirect_type as error:
            raise HTTPException(status_code=401) from error

    def admin_json(request: Request, conn):
        auth = require_admin_or_401(request, conn)
        deps.check_csrf(request, conn, auth, request.headers.get("x-csrf", ""))
        return auth

    def require_configured() -> EstudioSettings:
        if settings is None:
            raise HTTPException(status_code=503, detail=NOT_CONFIGURED)
        return settings

    def base_instructions(
        cfg: EstudioSettings, *, question: str = "", refresh: bool = False
    ) -> str:
        # El bloque de instrucciones de la sesión persistente (spec §2): siempre el
        # mismo bloque fijo + herramientas; `question` solo se usa para calcular el
        # hash que queda en turnos.instructions_hash cuando un disparo crea un turno
        # (agent.turns.create), nunca para reconfigurar la sesión ya abierta. Los datos
        # del día (tipo de cambio, portadas, temas de trends) se consultan solo al
        # mintear (`refresh`); el hash de un turno usa el valor en caché, el mismo que
        # ya lleva la sesión.
        return prompt.build_instructions(
            persona,
            max_words=cfg.max_words,
            max_words_long=cfg.max_words_long,
            tool_max_per_response=cfg.tool_max_per_response,
            data=day_data.current() if refresh else day_data.peek(),
            question=question,
        )

    def mint_session_pair(cfg: EstudioSettings) -> dict:
        """Las dos claves efímeras de un programa (escucha barata, spec §3): la de voz
        primero y después la de transcripción. Si la segunda falla, la de voz se pierde
        —no hay forma de devolverla— y el error sube igual que cuando había una sola: el
        navegador no puede operar con media sesión (sin oído no hay disparo)."""
        voice = realtime.create_client_secret(
            cfg, base_instructions(cfg, refresh=True), post=deps.post
        )
        transcription = realtime.create_transcription_secret(cfg, post=deps.post)
        return {
            "voice": {"client_secret": voice.value, "expires_at": voice.expires_at},
            "transcription": {
                "client_secret": transcription.value,
                "expires_at": transcription.expires_at,
            },
            # Hallazgo importante 4 (ronda 2): calls_url/model para que Retomar (y una
            # reconexión) no dependan de haberlos cacheado en el navegador — son
            # constantes de despliegue, no algo ligado a estas claves en particular.
            # `model` es el de la sesión de VOZ: la de transcripción negocia sin
            # `?model=` (el suyo ya viaja dentro de su clave).
            "calls_url": realtime.CALLS_URL,
            "model": cfg.realtime_model,
        }

    def openai_failure_response(error: Exception, *, moment: int, program_id: int) -> JSONResponse:
        if isinstance(error, realtime.RealtimeError):
            # Ya viene pensado para mostrarse: realtime.py lo arma sin la clave.
            message, detail = str(error), str(error)
        else:
            # httpx.RequestError (falla de red/timeout) o el ValueError de un cuerpo que
            # no es JSON: pueden traer la URL o las cabeceras del pedido. Al navegador,
            # un mensaje fijo; al log, solo el nombre de la clase.
            message, detail = _TRANSPORT_ERROR, type(error).__name__
        jsonlog.log("estudio_openai_error", ts=moment, program_id=program_id, detail=detail)
        return JSONResponse({"error": message}, status_code=502)

    @app.get("/estudio")
    def page(request: Request, conn=deps.conn_dep):
        auth = deps.require_admin(request, conn)
        program = programs.active(conn)
        context = {
            "configured": settings is not None,
            "not_configured": NOT_CONFIGURED,
            # Minor 7 (revisión final): las reglas se arman con el tope de palabras real
            # (DORI_LLM_MAX_WORDS), el mismo que viaja en las instrucciones de la sesión.
            # Sin estudio configurado no hay tope que mostrar (ni sesión): la pantalla ya
            # dice que no está configurado, y la lista va vacía.
            "rules": prompt.fixed_rules(settings.max_words) if settings else (),
            "budgets": _budgets(settings) if settings else None,
            "program": program,
            "wake": (
                {"word": settings.wake_word, "variants": list(settings.wake_variants)}
                if settings
                else None
            ),
            "themes": THEMES,
            # I2 (revisión de conversación por botón): el navegador tiene que repetir el
            # bloque `audio` completo en cada `session.update` (si el servidor de OpenAI
            # reemplazara en vez de fusionar, un update de turn_detection se llevaría
            # puesta la transcripción de entrada o la voz). Los valores son los mismos
            # que ya viajan pinados dentro de la clave efímera: acá solo se los repite.
            "transcribe_model": settings.transcribe_model if settings else None,
            "voice": settings.realtime_voice if settings else None,
            # Hallazgo importante 4 (ronda 2): calls_url/model son constantes de
            # despliegue (nunca cambian por sesión), así que el servidor se las manda
            # de entrada a Retomar (spec §3) en vez de que estudio.js dependa de
            # haberlas cacheado en localStorage durante un Iniciar anterior EN ESE
            # navegador — /clave (arriba) también las devuelve, para refrescarlas.
            "calls_url": realtime.CALLS_URL if program and settings else None,
            "model": settings.realtime_model if program and settings else None,
        }
        response = deps.render(request, "estudio.html", context, auth=auth)
        response.headers["Content-Security-Policy"] = security.ESTUDIO_CSP
        # C1: sin esto, BASE_HEADERS (microphone=()) rechaza getUserMedia acá también.
        response.headers["Permissions-Policy"] = security.ESTUDIO_PERMISSIONS
        return response

    @app.post("/estudio/programas", status_code=201)
    def start_program(request: Request, body: ProgramRequest, conn=deps.conn_dep):
        auth = admin_json(request, conn)
        cfg = require_configured()
        moment = deps.now()
        try:
            program_id = programs.start(
                conn, now=moment, operator_email=auth.user["email"], theme=body.theme
            )
        except programs.RuleError as error:
            current = programs.active(conn)
            return JSONResponse(
                {"error": str(error), "program_id": current["id"] if current else None},
                status_code=409,
            )
        try:
            pair = mint_session_pair(cfg)
        except (realtime.RealtimeError, httpx.RequestError, ValueError) as error:
            # Sin una sesión de voz de verdad, "programa en curso" no sirve de nada — y
            # además dejaría el cupo de "una sola vez activa" bloqueado para siempre
            # ante una falla transitoria de OpenAI. Se cierra acá mismo, sin audio ni
            # costo (nunca llegó a arrancar).
            programs.stop(conn, program_id, now=moment, audio_seconds=0, cost_usd="0")
            return openai_failure_response(error, moment=moment, program_id=program_id)
        return JSONResponse(
            {
                "program_id": program_id,
                **pair,
                "budgets": _budgets(cfg),
                "wake": {"word": cfg.wake_word, "variants": list(cfg.wake_variants)},
            },
            status_code=201,
        )

    @app.post("/estudio/programas/{program_id}/clave")
    def program_key(request: Request, program_id: int = PROGRAM_ID, conn=deps.conn_dep):
        admin_json(request, conn)
        cfg = require_configured()
        program = programs.get(conn, program_id)
        if program is None:
            raise HTTPException(status_code=404, detail=_PROGRAM_NOT_FOUND)
        if program["ended_at"] is not None:
            raise HTTPException(status_code=409, detail=_PROGRAM_NOT_ACTIVE)
        # Pre-chequeo barato (hallazgo importante 2, ronda 2): sin lock, antes de
        # gastar la llamada a OpenAI — si ya se sabe que está en el tope, ni se
        # intenta mintear. No es autoritativo: programs.increment_reconnects, DESPUÉS
        # de mintear con éxito, es el que de verdad decide (un 502 de OpenAI no puede
        # gastar cupo de reconexión — el cliente ni llegó a reconectarse).
        if program["reconnects"] >= cfg.reconnect_max:
            raise HTTPException(status_code=429, detail=_RECONNECT_LIMIT_REACHED)
        moment = deps.now()
        try:
            pair = mint_session_pair(cfg)
        except (realtime.RealtimeError, httpx.RequestError, ValueError) as error:
            return openai_failure_response(error, moment=moment, program_id=program_id)
        # Las claves ya se mintearon: si perdieron la carrera contra el pre-chequeo (otra
        # reconexión concurrente agotó el cupo justo entre medio), no hay forma de
        # devolverlas — se entregan igual, simplemente no quedan contadas de más.
        # Escucha barata (spec §2): las dos sesiones son UNA unidad, así que el cupo se
        # consume una sola vez por par, después de mintear las dos.
        programs.increment_reconnects(conn, program_id, max_reconnects=cfg.reconnect_max)
        return pair

    @app.post("/estudio/programas/{program_id}/detener")
    def stop_program(
        request: Request,
        body: ProgramStopRequest,
        program_id: int = PROGRAM_ID,
        conn=deps.conn_dep,
    ):
        admin_json(request, conn)
        require_configured()
        if programs.get(conn, program_id) is None:
            raise HTTPException(status_code=404, detail=_PROGRAM_NOT_FOUND)
        moment = deps.now()
        try:
            # Minor (ronda 2): parar el programa y resetear el overlay ("en espera",
            # sin palabras, sin imagen) en UNA transacción — antes eran tres
            # escrituras separadas (stop + set_overlay_image + set_state); un crash
            # entre medio podía dejar el programa detenido con el overlay todavía
            # mostrando el último estado. Conserva el tema DEL PROGRAMA
            # (programas.theme), no el que overlay_estado tuviera puesto.
            programs.stop_and_reset(
                conn,
                program_id,
                now=moment,
                audio_seconds=body.audio_seconds,
                cost_usd=body.cost_usd,
            )
        except ValueError as error:
            raise HTTPException(status_code=409, detail=_PROGRAM_ALREADY_STOPPED) from error
        return {"ok": True}

    @app.post("/estudio/programas/{program_id}/transcripcion")
    def post_transcript(
        request: Request,
        body: TranscriptRequest,
        program_id: int = PROGRAM_ID,
        conn=deps.conn_dep,
    ):
        admin_json(request, conn)
        require_configured()
        try:
            programs.add_transcript(
                conn, program_id, t_s=body.t_s, text=body.text, triggered=body.triggered
            )
        except ValueError as error:
            raise HTTPException(status_code=409, detail=_PROGRAM_NOT_ACTIVE) from error
        return {"ok": True}

    @app.post("/estudio/programas/{program_id}/turnos", status_code=201)
    def create_program_turn(
        request: Request, body: TurnRequest, program_id: int = PROGRAM_ID, conn=deps.conn_dep
    ):
        auth = admin_json(request, conn)
        cfg = require_configured()
        current = programs.active(conn)
        if current is None or current["id"] != program_id:
            raise HTTPException(status_code=409, detail=_PROGRAM_NOT_ACTIVE)
        turn_id = turns.create(
            conn,
            now=deps.now(),
            operator_email=auth.user["email"],
            instructions=base_instructions(cfg, question=body.question),
            question=body.question,
            program_id=program_id,
        )
        return JSONResponse({"turn_id": turn_id}, status_code=201)

    @app.post("/estudio/estado")
    def post_estado(request: Request, body: EstadoRequest, conn=deps.conn_dep):
        admin_json(request, conn)
        require_configured()
        programs.set_state(
            conn,
            state=body.state,
            words=body.words,
            theme=body.theme,
            now=deps.now(),
        )
        return {"ok": True}

    @app.post("/estudio/turnos/{turn_id}/cierre")
    def close_turn(
        request: Request, body: CloseRequest, turn_id: int = TURN_ID, conn=deps.conn_dep
    ):
        admin_json(request, conn)
        cfg = require_configured()
        if turns.get(conn, turn_id) is None:
            raise HTTPException(status_code=404)
        try:
            turns.close(
                conn,
                turn_id,
                now=deps.now(),
                result=body.result,
                answer=body.answer,
                question=body.question,
                first_audio_ms=body.first_audio_ms,
                audio_ms=body.audio_ms,
                log_path=cfg.log_path,
            )
        except ValueError as error:
            # `result` ya lo validó pydantic (Literal, arriba): el único ValueError que
            # turns.close puede levantar acá es el turno ya cerrado. Mensaje fijo
            # nuestro, no el de turns.close (que arma el suyo con el id del turno).
            raise HTTPException(status_code=400, detail=_ALREADY_CLOSED) from error
        return {"ok": True}

    @app.post("/estudio/turnos/{turn_id}/herramienta")
    def run_tool(
        request: Request, body: ToolCallRequest, turn_id: int = TURN_ID, conn=deps.conn_dep
    ):
        admin_json(request, conn)
        cfg = require_configured()
        turn = turns.get(conn, turn_id)
        if turn is None:
            raise HTTPException(status_code=404)
        if turn["closed_at"] is not None:
            raise HTTPException(status_code=409, detail=_ALREADY_CLOSED)
        # Minor (ronda 1): antes de llamar a registry.run (que ahora rechaza
        # program_id=None con un ValueError sin traducir a HTTP), un turno sin
        # programa (fila vieja, o creada fuera del flujo de /estudio/programas) da un
        # 409 claro en vez de un 500.
        if turn["programa_id"] is None:
            raise HTTPException(status_code=409, detail=_TURN_WITHOUT_PROGRAM)
        moment = deps.now()
        result = registry.run(
            conn,
            settings=cfg,
            turn_id=turn_id,
            name=body.name,
            arguments=body.arguments,
            now=moment,
            today=deps.today(),
            post=deps.post,
            get=deps.get,
            log_path=cfg.log_path,
            program_id=turn["programa_id"],
        )
        return {"call_id": body.call_id, **result}

    @app.get("/estudio/imagenes/{image_id}")
    def image_thumbnail(request: Request, image_id: int = IMAGE_ID, conn=deps.conn_dep):
        require_admin_or_401(request, conn)
        cfg = require_configured()
        row = registry.image(conn, image_id)
        path = registry.image_path(cfg, row) if row is not None else None
        # También 404 si la fila existe pero el archivo ya no está en disco (huérfano
        # borrado a mano, etc.): nunca un 500 por un FileResponse contra un path que
        # no existe.
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail=_IMAGE_NOT_FOUND)
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "no-store"})

    @app.post("/estudio/imagenes/{image_id}/mostrar")
    def image_show(request: Request, image_id: int = IMAGE_ID, conn=deps.conn_dep):
        admin_json(request, conn)
        require_configured()
        if registry.image(conn, image_id) is None:
            raise HTTPException(status_code=404, detail=_IMAGE_NOT_FOUND)
        registry.set_overlay_image(conn, image_id, now=deps.now())
        return {"imagen_id": image_id}

    @app.post("/estudio/imagenes/{image_id}/quitar")
    def image_hide(request: Request, image_id: int = IMAGE_ID, conn=deps.conn_dep):
        admin_json(request, conn)
        require_configured()
        if registry.image(conn, image_id) is None:
            raise HTTPException(status_code=404, detail=_IMAGE_NOT_FOUND)
        current = registry.overlay_image(conn)
        # Solo tiene efecto sobre la imagen que de verdad está mostrándose: pedir
        # "quitar" sobre cualquier otro id es un no-op que devuelve el estado actual,
        # no un vaciado a ciegas del overlay.
        if current == image_id:
            registry.set_overlay_image(conn, None, now=deps.now())
            current = None
        return {"imagen_id": current}


def _budgets(settings: EstudioSettings) -> dict:
    return {
        "first_audio_ms": settings.budget_first_audio_ms,
        "cut_ms": settings.budget_cut_ms,
        "response_max_s": settings.response_max_s,
        "turn_timeout_s": settings.turn_timeout_s,
        "max_words": settings.max_words,
        # Los tres topes de herramienta (Task 8): la plantilla los vuelca en
        # data-tool-timeout-* para que estudio.js arme el reloj de cada llamada sin un
        # umbral de política hardcodeado en JS.
        "tool_timeout_search_s": settings.tool_timeout_search_s,
        "tool_timeout_weather_s": settings.tool_timeout_weather_s,
        "tool_timeout_image_s": settings.tool_timeout_image_s,
        # Important 2: el margen que estudio.js le suma al timeout de CADA herramienta
        # para armar su propio reloj — si el reloj del navegador fuera igual al timeout
        # HTTP del servidor, siempre gana el navegador (llega primero, por la latencia
        # de red) y el turno se cierra como corte_auto en vez de dejar que el servidor
        # responda "la herramienta tardó demasiado" y DORI lo diga al aire.
        "tool_watchdog_margin_s": settings.tool_watchdog_margin_s,
        # Escucha continua (spec §7): reconexión automática, sondeo del overlay cuando
        # no está embebido, tope de herramientas por respuesta y los dos costos que el
        # navegador usa para estimar el gasto del programa en vivo.
        "reconnect_max": settings.reconnect_max,
        "overlay_poll_ms": settings.overlay_poll_ms,
        "tool_max_per_response": settings.tool_max_per_response,
        "cost_max_program_usd": settings.cost_max_program_usd,
        # Escucha barata (spec §3/§4): el navegador estima el gasto como minutos
        # conectados × la tarifa de la sesión que oye + respuestas × lo que cuesta
        # cada una. La tarifa vieja por minuto de audio de entrada ya no existe.
        "cost_listen_min_usd": settings.cost_listen_min_usd,
        "cost_response_usd": settings.cost_response_usd,
        "cost_search_usd": settings.cost_search_usd,
        "cost_image_usd": settings.cost_image_usd,
        # Conversación por botón (spec 2026-09-20 §5): cuánto silencio cierra la
        # conversación sola y la tarifa del audio de entrada que sí se paga mientras
        # está abierta (fuera de ella la sesión de voz no manda audio).
        "conversation_timeout_s": settings.conversation_timeout_s,
        "image_screen_s": settings.image_screen_s,
        "subtitles_cps": settings.subtitles_cps,
        "cost_audio_min_usd": settings.cost_audio_min_usd,
    }
