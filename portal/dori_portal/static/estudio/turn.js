// Máquina de estados de un turno de DORI. Pura: sin DOM, sin red, sin temporizadores.
// estudio.js la alimenta con eventos y ejecuta las acciones que devuelve, en orden.
// Regla 1 de aire: la única transición que manda "send:response.create" es el pase
// y la vuelta de una herramienta dentro de un turno ya pasado.

export const STATES = Object.freeze({
  IDLE: "en_espera",
  CONNECTING: "conectando",
  READY: "tiene_algo",
  SPEAKING: "hablando",
  TOOL: "herramienta",
  DONE: "cerrado",
});

// Congeladas: son compartidas entre llamadas a reduce(). Nunca se devuelven tal cual (ver
// actionsOf) para que quien reciba `actions` pueda hacer lo que quiera con el array sin
// arriesgar la próxima llamada.
const SILENT_CLOSE = Object.freeze(["mute", "close", "close_turn"]);
// El mute va primero: es lo único que se oye. Lo demás es limpieza.
const CANCEL_CLOSE = Object.freeze(["mute", "send:response.cancel", "send:output_audio_buffer.clear", "close", "close_turn"]);
// Ronda 2: sin "mark_pass" — la ruta /estudio/turnos/{id}/pase no existe más (la
// escucha continua no tiene pase del operador, spec §1/§5). estudio.js nunca manejó
// esta acción (no había ningún case para ella en runTurnAction): quedaba muda.
const SPEAK = Object.freeze(["send:response.create", "unmute"]);
// La vuelta de la herramienta: el pase ya fue dado (SPEAK ya corrió para este turno), así
// que esta segunda respuesta NO manda mark_pass de nuevo — es la continuación del mismo
// turno pasado, no un pase nuevo.
const TOOL_REPLY = Object.freeze(["send:function_call_output", "send:response.create"]);

function actionsOf(list) {
  return [...list];
}

// auto: true (escucha continua, spec 2026-09-18 §2/§5 regla 1) — DORI responde sola
// al oír "Dori", no hay pase humano. El turno nace ya en hablando; passAt en 0 marca
// que "el pase" ocurrió al instante del turno, no en un click real, y sin passQueued
// (no hay nada encolado: no hubo pase que encolar). El resto del reductor no cambia
// — desde acá en adelante un turno automático es indistinguible de uno que llegó a
// hablando por el camino de siempre.
export function initial({ auto = false } = {}) {
  if (auto) {
    return { state: STATES.SPEAKING, passQueued: false, firstAudioAt: null, passAt: 0, result: null, pendingCall: null };
  }
  return { state: STATES.IDLE, passQueued: false, firstAudioAt: null, passAt: null, result: null, pendingCall: null };
}

function done(turn, result, actions) {
  return { turn: { ...turn, state: STATES.DONE, result }, actions: actionsOf(actions) };
}

export function reduce(turn, event) {
  const { state } = turn;
  const same = { turn: { ...turn }, actions: [] };
  if (state === STATES.DONE) return same;
  if (event.type === "error") return done(turn, "error", SILENT_CLOSE);

  switch (state) {
    case STATES.IDLE:
      if (event.type === "prepare") return { turn: { ...turn, state: STATES.CONNECTING }, actions: ["connect"] };
      return same;
    case STATES.CONNECTING:
      if (event.type === "pass") return { turn: { ...turn, passQueued: true }, actions: [] };
      if (event.type === "connected") {
        if (turn.passQueued) return { turn: { ...turn, state: STATES.SPEAKING, passQueued: false, passAt: event.at }, actions: actionsOf(SPEAK) };
        return { turn: { ...turn, state: STATES.READY }, actions: [] };
      }
      if (["cut", "discard", "timeout"].includes(event.type)) return done(turn, "descartado", SILENT_CLOSE);
      return same;
    case STATES.READY:
      if (event.type === "pass") return { turn: { ...turn, state: STATES.SPEAKING, passAt: event.at }, actions: actionsOf(SPEAK) };
      if (["cut", "discard", "timeout"].includes(event.type)) return done(turn, "descartado", SILENT_CLOSE);
      return same;
    case STATES.SPEAKING:
      if (event.type === "audio_started") {
        // Repetido (OpenAI puede volver a abrir el buffer de salida): no pisa el primer
        // instante ni genera acciones de nuevo.
        if (turn.firstAudioAt !== null) return same;
        return { turn: { ...turn, firstAudioAt: event.at }, actions: [] };
      }
      // Un pedido de herramienta del modelo: el pase ya fue dado (estamos en hablando),
      // así que run_tool no vuelve a pedirlo. Fuera de hablando (READY, TOOL, etc.) una
      // llamada está fuera de lugar y se ignora — el `case` de cada estado no la maneja.
      if (event.type === "tool_call" && event.call) {
        return { turn: { ...turn, state: STATES.TOOL, pendingCall: event.call }, actions: ["run_tool"] };
      }
      // response.done llega ANTES que output_audio_buffer.stopped en el orden real de
      // OpenAI (Critical 1, revisión ronda 1): cerrar acá cortaría a DORI a mitad de
      // frase. Solo audio_stopped cierra como "aire"; response_done se ignora (el
      // temporizador de gracia que lo respalda vive en estudio.js, no acá).
      if (event.type === "audio_stopped") return done(turn, "aire", SILENT_CLOSE);
      if (event.type === "cut") return done(turn, "corte", CANCEL_CLOSE);
      if (event.type === "timeout") return done(turn, "corte_auto", CANCEL_CLOSE);
      return same;
    case STATES.TOOL:
      // Important 2 (ronda 1): la frase puente puede arrancar DESPUÉS del function_call
      // (el modelo pide la herramienta antes de decir nada). Se guarda el instante —
      // first_audio_ms no puede quedar en null solo porque el audio llegó mientras se
      // buscaba— pero SIN cambiar de estado ni armar nada: el corte automático de audio
      // es cosa de `hablando` (ver estudio.js), acá el único reloj que corre es el tope
      // propio de la herramienta.
      if (event.type === "audio_started") {
        if (turn.firstAudioAt !== null) return same;
        return { turn: { ...turn, firstAudioAt: event.at }, actions: [] };
      }
      // audio_stopped/response_done: la frase puente ("dame un segundo que busco...")
      // termina de sonar mientras la herramienta todavía corre. No es el fin del turno.
      if (event.type === "audio_stopped" || event.type === "response_done") return same;
      if (event.type === "tool_done") {
        return {
          turn: { ...turn, state: STATES.SPEAKING, pendingCall: null },
          actions: actionsOf(TOOL_REPLY),
        };
      }
      // No se pudo ni ejecutar ni devolver (red caída): no hay nada que cancelar en
      // OpenAI (no hay respuesta en curso, es la búsqueda la que falló), así que cierra
      // en silencio, no con CANCEL_CLOSE.
      if (event.type === "tool_failed") return done(turn, "error", SILENT_CLOSE);
      if (event.type === "cut") return done(turn, "corte", CANCEL_CLOSE);
      if (event.type === "timeout") return done(turn, "corte_auto", CANCEL_CLOSE);
      return same;
    default:
      return same;
  }
}
