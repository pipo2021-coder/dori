// Máquina de estados del programa (conversación por botón, spec 2026-09-20 §3, que
// extiende la de escucha continua 2026-09-18 §2). Pura: sin DOM, sin red, sin
// temporizadores. estudio.js la alimenta con eventos y ejecuta las acciones que
// devuelve, en orden — mismo contrato que turn.js, un nivel arriba: acá el turno es un
// detalle (un programa tiene, a lo sumo, un turno abierto a la vez, gobernado por
// turn.js) y esto es el pase Iniciar → escuchando → Hablar → conversando → Detener.
//
// El cambio de fondo respecto de escucha continua: el nombre ya no dispara nada. DORI
// oye todo el programa (memoria) pero solo habla dentro de una CONVERSACIÓN que abre el
// operador con el botón Hablar; ahí OpenAI crea las respuestas solas por VAD y el
// programa se queda en "conversando" hasta que alguien corta. Por eso el estado
// "respondiendo" desaparece: ningún turno mueve el estado del programa.

export const STATES = Object.freeze({
  OFF: "apagado",
  CONNECTING: "conectando",
  LISTENING: "escuchando",
  CONVERSING: "conversando",
  OFFLINE: "sin_conexion",
  STOPPED: "detenido",
});

// Congeladas: compartidas entre llamadas a reduceProgram(). Nunca se devuelven tal
// cual (ver actionsOf) para que quien reciba `actions` pueda mutar el array sin
// arriesgar la próxima llamada (mismo criterio que turn.js).
const START = Object.freeze(["create_program", "connect"]);
const LISTENING_ACTIONS = Object.freeze(["overlay:listening"]);
// Fuera de la conversación, cada frase transcrita se registra Y se le reenvía escrita a
// la sesión de voz: es la memoria de DORI del programa (spec §2, "Contexto").
const RECORD_AND_FORWARD = Object.freeze(["record_transcript", "forward_transcript"]);
// Dentro de la conversación la voz OYE directo: reenviarle la transcripción de la
// sesión barata le duplicaría cada frase.
const RECORD_ONLY = Object.freeze(["record_transcript"]);
// Hablar: el micrófono entra a la sesión de voz, el VAD pasa a crear respuestas solo, la
// hora del estudio entra una vez como mensaje del sistema y el overlay avisa que DORI
// está a la escucha de quien le habla.
const TALK = Object.freeze(["voice:mic_on", "voice:vad_on", "send_clock", "overlay:ready"]);
// Cortar (botón Terminar, Silenciar/Escape o los 90 s de silencio): primero callar lo que
// suena (turn:cut), después sacarle el oído y la voz a la sesión, y recién ahí el overlay
// — sin el "overlay:listening" el subtítulo de la frase cortada quedaba pegado en pantalla
// hasta que el cierre asíncrono del turno terminara.
const CUT = Object.freeze(["turn:cut", "voice:vad_off", "voice:mic_off", "overlay:listening"]);
// Un turno terminado dentro de la conversación no la cierra: DORI vuelve a esperar la
// próxima cosa que le digan, sin que nadie apriete nada.
const TURN_DONE = Object.freeze(["overlay:ready"]);
const OFFLINE_RECONNECT = Object.freeze(["overlay:offline", "reconnect"]);
// Ronda 2 (Critical 2): "close_session" primero — agotar los reintentos de
// reconexión detenía el programa en el servidor pero dejaba la sesión WebRTC y el
// micrófono abiertos en el navegador para siempre (nadie los cerraba: stop_program
// solo habla con el servidor). Mismo criterio que STOP/BUDGET_EXCEEDED, que ya
// cierran la sesión antes de avisarle al servidor.
const RECONNECT_FAILED = Object.freeze(["close_session", "stop_program", "overlay:offline"]);
const STOP = Object.freeze(["close_session", "stop_program", "overlay:idle"]);
const BUDGET_EXCEEDED = Object.freeze(["close_session", "stop_program", "overlay:idle", "warn_budget"]);

function actionsOf(list) {
  return [...list];
}

export function initialProgram() {
  return { state: STATES.OFF };
}

// Sin cambio de estado ni acciones: mismo criterio que turn.js (una copia superficial,
// no el mismo objeto — reduceProgram nunca devuelve el `program` que recibió).
function same(program) {
  return { program: { ...program }, actions: [] };
}

function to(program, state, actions) {
  return { program: { ...program, state }, actions: actionsOf(actions) };
}

export function reduceProgram(program, event) {
  if (!event || typeof event !== "object") return same(program);
  const { state } = program;

  switch (event.type) {
    case "start":
      // Desde apagado o detenido: un programa a la vez, Iniciar no hace nada si ya
      // hay uno en curso (conectando/escuchando/conversando/sin_conexion).
      if (state === STATES.OFF || state === STATES.STOPPED) return to(program, STATES.CONNECTING, START);
      return same(program);

    case "connected":
      // Conectando (primera vez) o sin_conexion (reconexión): las dos van a
      // escuchando con la misma acción. La conversación NO se reabre sola después de
      // una caída (spec §2): el operador vuelve a apretar Hablar. Ya escuchando o
      // conversando es un "connected" repetido (o tardío) — no-op.
      if (state === STATES.CONNECTING || state === STATES.OFFLINE) return to(program, STATES.LISTENING, LISTENING_ACTIONS);
      return same(program);

    case "talk":
      // El botón Hablar. Solo desde escuchando: en conectando/sin_conexion no hay
      // sesión a la que meterle el micrófono, y en conversando ya está abierta (ese
      // click es "Terminar" y llega como "cut").
      if (state === STATES.LISTENING) return to(program, STATES.CONVERSING, TALK);
      return same(program);

    case "transcript":
      // Siempre se registra, esté conectado o no (spec §11 de CLAUDE.md: la
      // transcripción es el archivo del programa). El nombre ya no dispara nada:
      // `event.triggered` sobrevive solo para resaltar la línea en la consola.
      if (state === STATES.CONVERSING) return { program: { ...program }, actions: actionsOf(RECORD_ONLY) };
      return { program: { ...program }, actions: actionsOf(RECORD_AND_FORWARD) };

    case "turn_done":
      if (state === STATES.CONVERSING) return { program: { ...program }, actions: actionsOf(TURN_DONE) };
      return same(program);

    case "cut":
    case "silence":
      // El botón Terminar, Silenciar/Escape y el cierre por silencio son el mismo
      // camino. Fuera de conversando no hay nada que callar ni que cerrar (Escape
      // nunca se deshabilita en la UI, igual que "cut" en turn.js — por eso es un
      // no-op seguro, no un error).
      if (state === STATES.CONVERSING) return to(program, STATES.LISTENING, CUT);
      return same(program);

    case "disconnected":
      // Solo si había sesión viva. Ya en sin_conexion es un "disconnected" repetido
      // durante el propio reintento — no-op, no reinicia el conteo de reconexión.
      if ([STATES.CONNECTING, STATES.LISTENING, STATES.CONVERSING].includes(state)) {
        return to(program, STATES.OFFLINE, OFFLINE_RECONNECT);
      }
      return same(program);

    case "reconnect_failed":
      if (state === STATES.OFFLINE) return to(program, STATES.STOPPED, RECONNECT_FAILED);
      return same(program);

    case "stop":
      // Detener siempre lleva a detenido, desde cualquier estado con algo que cerrar.
      // Ya detenido es no-op (no repetir close_session/stop_program).
      if (state !== STATES.STOPPED) return to(program, STATES.STOPPED, STOP);
      return same(program);

    case "budget_exceeded":
      // Mismo criterio que stop, más el aviso — un solo evento, sin encadenar stop
      // aparte (spec §6 de escucha continua: al superar el tope, Detener automático y
      // aviso rojo).
      if (state !== STATES.STOPPED) return to(program, STATES.STOPPED, BUDGET_EXCEEDED);
      return same(program);

    default:
      return same(program);
  }
}
