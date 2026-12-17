// Glue de la pantalla única del operador (conversación por botón, spec
// docs/superpowers/specs/2026-09-20-conversacion-por-boton-design.md): DOM ↔ program.js
// (el programa: Iniciar → escuchando → Hablar → conversando → Detener) ↔ turn.js (una
// respuesta puntual, dentro de una conversación) ↔ servidor ↔ OpenAI. Dos reductores
// puros, dos dispatch() separados — programDispatch() para el ciclo del programa,
// turnDispatch() para el ciclo de una respuesta. Acá solo se ejecutan sus acciones y se
// dibuja.
//
// Regla 1 de aire (ADR 2026-09-20): el nombre ya no dispara nada. DORI oye todo el
// programa por la sesión barata de transcripción, pero solo habla dentro de una
// conversación que abre el operador; ahí OpenAI crea las respuestas solo (VAD) y cada
// `response.created` abre un turno acá.
import { attachOutput, levelMeter, listDevices, openMic, recall, remember } from "./audio.js";
import { connect } from "./realtime.js";
import { STATES as PROGRAM_STATES, initialProgram, reduceProgram } from "./program.js";
import { STATES as TURN_STATES, initial as initialTurn, reduce as reduceTurn } from "./turn.js";
import { detect, onlyWakeWords } from "./wake.js";
import { revealCount } from "./pacing.js";

const root = document.getElementById("estudio");
const $ = (id) => document.getElementById(id);
const ui = {
  estado: $("estado"), aviso: $("aviso"), avisoBloqueante: $("aviso-bloqueante"),
  iniciar: $("iniciar"), retomar: $("retomar"), detener: $("detener"), silenciar: $("silenciar"),
  hablar: $("hablar"),
  latencias: $("latencias"),
  respuesta: $("respuesta"), palabras: $("palabras"),
  entrada: $("entrada"), salida: $("salida"), nivel: $("nivel"), nivelSalida: $("nivel-salida"), probar: $("probar"),
  voz: $("voz"), activarAudio: $("activar-audio"),
  herramienta: $("herramienta"), imagenPanel: $("imagen-panel"), miniatura: $("miniatura"),
  quitar: $("quitar"), pantalla: $("pantalla"),
  turnos: $("turnos"), tema: $("tema"), overlay: $("overlay"),
  // La escena (barra + cajón lateral): solo estado de pantalla, ver el final del módulo.
  panel: $("panel-lateral"), panelToggle: $("panel-toggle"), pantallaCompleta: $("pantalla-completa"),
};
const PROGRAM_LABELS = {
  [PROGRAM_STATES.OFF]: "En espera",
  [PROGRAM_STATES.CONNECTING]: "Conectando…",
  [PROGRAM_STATES.LISTENING]: "Escuchando",
  [PROGRAM_STATES.CONVERSING]: "Conversando",
  [PROGRAM_STATES.OFFLINE]: "Sin conexión",
  [PROGRAM_STATES.STOPPED]: "Detenido",
};
const avisoBase = ui.aviso.textContent;
const csrf = root.dataset.csrf;
// Escucha continua §7: la palabra de disparo y sus variantes, servidas por la
// plantilla (data-wake-variants="dori,dory,doris") — wake.js no trae ningún valor
// por defecto a propósito, es política de aire, no del módulo puro.
// Conversación por botón (spec §2): el nombre ya NO dispara turnos — estas variantes
// sobreviven para dos cosas visuales/defensivas: resaltar "Dori" en la transcripción de
// la consola y el filtro de alucinación del transcriptor (`onlyWakeWords`).
const wakeVariants = root.dataset.wakeVariants
  ? root.dataset.wakeVariants.split(",").map((v) => v.trim()).filter(Boolean)
  : [];
// I2: el modelo de transcripción y la voz que el servidor ya pinó dentro de la clave
// efímera. El navegador no los elige — los repite tal cual en cada `session.update`
// para que un update de `turn_detection` no pueda perderlos (ver voiceAudioConfig).
const transcribeModel = root.dataset.transcribeModel || "";
const realtimeVoice = root.dataset.voice || "";

// Presupuestos ausentes (data-* vacío) nunca caen a 0 (mismo criterio que la etapa 1):
// 0 dispararía temporizadores al instante y comparaciones sin sentido. Si falta
// alguno, budgets queda en null e Iniciar/Retomar se mantienen deshabilitados.
const REQUIRED_BUDGET_DATASET_KEYS = {
  budgetFirstAudio: "firstAudioMs",
  budgetCut: "cutMs",
  responseMaxS: "responseMaxS",
  turnTimeoutS: "turnTimeoutS",
  reconnectMax: "reconnectMax",
  toolMaxPerResponse: "toolMaxPerResponse",
  costMaxProgramUsd: "costMaxProgramUsd",
  // Escucha barata (spec §4): la tarifa de la sesión que oye (por minuto conectado) y
  // lo que cuesta cada respuesta de la sesión de voz. Reemplazan a la tarifa vieja por
  // minuto de audio de entrada, que ya no existe.
  costListenMinUsd: "costListenMinUsd",
  costResponseUsd: "costResponseUsd",
  costSearchUsd: "costSearchUsd",
  costImageUsd: "costImageUsd",
  // Conversación por botón (spec §5): cuántos segundos sin que nadie hable cierran la
  // conversación sola, y la tarifa del audio que sí entra mientras está abierta (vuelve
  // DORI_COSTO_AUDIO_MIN_USD, que la escucha barata había sacado).
  conversationTimeoutS: "conversationTimeoutS",
  imageScreenS: "imageScreenS",
  subtitlesCps: "subtitlesCps",
  costAudioMinUsd: "costAudioMinUsd",
};
function readBudgets() {
  const values = {};
  for (const [datasetKey, name] of Object.entries(REQUIRED_BUDGET_DATASET_KEYS)) {
    const raw = root.dataset[datasetKey];
    if (!raw) return null;
    values[name] = Number(raw);
  }
  return values;
}
const budgets = readBudgets();
const maxWords = root.dataset.maxWords ? Number(root.dataset.maxWords) : null;
const RECONNECT_DELAYS_MS = [1000, 2000, 4000];
const OVERLAY_POST_DEBOUNCE_MS = 100; // spec §4: latencia estudio → OBS < 400 ms.
const MAX_TOOL_REJECTIONS = 2; // igual criterio que la etapa 1: no es presupuesto de
// aire, es la salvaguarda de "esto ya no es una conversación normal".
const TOOL_TIMEOUT_DATASET_KEY = {
  clima: "toolTimeoutWeather",
  buscar_web: "toolTimeoutSearch",
  generar_imagen: "toolTimeoutImage",
};

// ---- estado del programa -----------------------------------------------------------
let program = initialProgram();
// Escucha continua §3 (Retomar): si la página carga con un programa ya activo (otra
// pestaña, un reload), el servidor lo manda en el contexto — `resumable` gobierna qué
// botón se ve mientras `program.state` sigue en "apagado" localmente (acá nunca se
// abrió sesión). Se apaga apenas se usa Retomar (con éxito o no): un reintento
// después de una falla es "recargar la página", no un segundo click en el mismo botón
// (evita reintentar contra un `client_secret` que ya se gastó).
let resumable = root.dataset.programId !== "";
let programId = root.dataset.programId ? Number(root.dataset.programId) : null;
// Minor 6: el 409 de POST /estudio/programas trae el program_id del programa que ya
// estaba activo (otra pestaña, otra máquina, uno que quedó abierto tras un cierre
// sucio). Se guarda aparte de `programId` a propósito: ese programa NO es nuestro y el
// `stop` automático que sigue a un Iniciar fallido no puede cerrarlo por su cuenta
// (podría estar al aire en otra máquina). Solo deja Detener disponible para que el
// operador lo cierre a mano, en vez del callejón sin salida de antes (recargar la
// página era la única forma de volver a ver el botón).
let conflictingProgramId = null;
// Escucha barata (spec §2): un programa son DOS sesiones —la que oye y la que habla— y
// cada una tiene su clave efímera. Se mintean juntas (una llamada al servidor, un cupo
// de reconexión) y se usan juntas: nunca se abre una sin la otra.
let secrets = null;
// Ronda 2 (Important 4): calls_url/model son constantes de despliegue (nunca cambian
// por sesión — realtime.CALLS_URL y DORI_REALTIME_MODEL), así que el servidor los
// manda de entrada en el contexto de /estudio cuando hay un programa activo
// (data-calls-url/data-model) — sin esto Retomar dependía de haberlos cacheado en
// localStorage en ESTE navegador durante un Iniciar reciente, y no servía ni para
// otra pestaña ni para otra máquina. POST …/programas y …/clave los siguen
// devolviendo también (se refrescan desde ahí cuando están disponibles), pero ya no
// son la única fuente.
let callsUrl = root.dataset.callsUrl || null;
let model = root.dataset.model || null;
// El par de sesiones, visto como una sola cosa: `send()` va SIEMPRE a la de voz (es la
// única que escucha eventos de control) y `close()` cierra las dos. Todo el resto del
// módulo sigue hablando con `session` como antes.
let session = null;
// Cada apertura del par tiene su generación: la caída de una sesión cierra las dos y
// reconecta, así que la notificación de la otra (o la del close() que provoca) llega
// después y hay que ignorarla — si no, contaría como una segunda caída.
let sessionGeneration = 0;
let programCreated = null; // promesa de create_program: "connect" la espera antes de
// abrir la sesión (mismo patrón que pendingCreate en la etapa 1).
let currentTheme = ui.tema ? ui.tema.value : "noche";
let currentOverlayImageId = null;
let toolsCostUsd = 0;
// Escucha barata (spec §4): lo que se le cobra a la sesión de voz son las RESPUESTAS,
// no los minutos. Cuenta cada response.create que se manda (incluidas las vueltas de
// herramienta, que son otra respuesta más).
let responsesThisProgram = 0;
let turnsClosed = 0;
let accumulatedConnectedMs = 0;
let connectedSince = null;
// Conversación por botón (spec §2, "Costo"): el audio de entrada de la sesión de voz
// solo se cobra mientras la conversación está abierta. Se acumula por tramos, igual que
// el tiempo conectado — una caída, un Detener o un corte cierran el tramo en curso.
let accumulatedConversationMs = 0;
let conversationSince = null;
let lastPushedState = "idle";
let lastPushedWords = [];
let overlayPostTimer = null;

// ---- estado del turno en curso (puede no haber ninguno) ----------------------------
let turn = null;
let turnId = null;
// Conversación por botón (spec §2): el turno nace SÍNCRONO con el `response.created`
// que manda OpenAI (es él quien decide cuándo responde, no nosotros), y el POST
// …/turnos viaja en segundo plano. Así que durante un rato hay un turno vivo con
// `turnId` todavía en null: `turnCreate` es la promesa de ese POST, resuelta al id del
// turno (o a null si falló), y todo cierre la espera antes de mandar el /cierre.
let turnCreate = null;
// Cada turno abre su propia época: una época superada no puede tocar nada (ni pisar el
// `turnId` del turno que manda ahora, ni completar su pregunta tardía).
let turnEpoch = 0;
let turnCreatedAt = null; // performance.now() al abrir el turno: "Fin de la frase → primer audio".
let answer = "";
let question = "";
// La transcripción de entrada de la SESIÓN DE VOZ (la que oye durante la conversación):
// es la pregunta del turno. Puede llegar antes del `response.created` —y entonces
// espera acá, con su instante— o después, y ahí completa el turno ya abierto.
//
// M4 (revisión de conversación por botón): una transcripción que llega DESPUÉS de que
// el turno se cerró es del turno que se fue, no del que viene; colgarla del siguiente
// era un off-by-one en el archivo (regla 6 de aire: el registro tiene que ser fiel).
// Dos guardas, las dos con la misma ventana: la de abajo descarta la cola de un turno
// recién cerrado que se quedó sin pregunta, y openAutoTurn ignora una pregunta
// pendiente rancia (nadie contesta 20 segundos después de que le hablaron).
let pendingVoiceQuestion = null; // { text, at } | null
const LATE_QUESTION_GRACE_MS = 5000;
let lastTurnClosedAt = null;
let lastClosedTurnHadQuestion = false;
function noteTurnClosedLocally() {
  lastTurnClosedAt = performance.now();
  lastClosedTurnHadQuestion = !!question;
}
let timers = [];
let stopMeter = null;
// El micrófono se apaga mientras DORI habla (half-duplex): con parlantes su propia
// voz volvía por el micrófono, aparecía en la transcripción y el VAD del servidor la
// tomaba como alguien hablando encima — y le cortaba la respuesta. Se apaga el track
// (WebRTC manda silencio), no la sesión; se vuelve a encender al cerrar el turno.
//
// Conversación por botón (spec §2, "Micrófono"): hay UN solo getUserMedia, pero dos
// peers que necesitan su propia pista — la de transcripción lleva la original y la de
// voz un clon. Half-duplex apaga las dos: si la de la voz siguiera viva, DORI se oiría
// a sí misma y el VAD del servidor le cortaría la respuesta.
let micStream = null;
let voiceMicTrack = null;
function setMicEnabled(enabled) {
  if (micStream) micStream.getAudioTracks().forEach((track) => { track.enabled = enabled; });
  if (voiceMicTrack) voiceMicTrack.enabled = enabled;
}
// El clon no pertenece a ningún MediaStream: nadie lo cierra por su cuenta (realtime.js
// solo para el stream que le pasaron). Si queda vivo, la luz del micrófono se queda
// encendida después de Detener.
function stopVoiceMicTrack() {
  if (voiceMicTrack) { try { voiceMicTrack.stop(); } catch { /* ya detenido */ } voiceMicTrack = null; }
}
// Ronda 2 (minor): si un turno auto no da NINGUNA señal de vida (ni audio_started ni
// una llamada a herramienta) el turno queda abierto para siempre —y el overlay pegado
// en "thinking"— se limpia solo apenas llega cualquiera de las dos (ver
// output_audio_buffer.started y handleFunctionCall, más abajo) o al cerrar el turno
// por cualquier otro camino ("close", en runTurnAction).
let responseWatchdogId = null;

// ---- herramientas (igual política que la etapa 1, con el tope dinámico de §2) ------
let toolAbort = null;
let toolTimeoutId = null;
let lastToolResult = null;
let toolCallsThisTurn = 0;
let lastSeenCallId = null;
let autoCutArmed = false;
let autoCutTimerId = null;
let rejectedCalls = 0;
let postToolWatchdogId = null;
let graceTimerId = null;

// ---- servidor -----------------------------------------------------------------------
async function api(path, body, { signal } = {}) {
  const response = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRF": csrf }, body: JSON.stringify(body || {}), signal,
  });
  if (!response.ok) {
    let message = `${path} → ${response.status}`;
    let parsed = null;
    try {
      parsed = await response.json();
      if (parsed && parsed.error) message = parsed.error;
    } catch { /* el cuerpo no era JSON: se queda con el mensaje por omisión */ }
    const error = new Error(message);
    error.status = response.status;
    // Minor 6: el cuerpo de error puede traer datos que quien llama necesita (el 409 de
    // POST /estudio/programas devuelve el program_id del programa que YA está activo).
    // Se adjunta tal cual: `message` sigue siendo lo único que se muestra.
    error.body = parsed;
    throw error;
  }
  return response.json();
}
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const closedTurnIds = new Set();
const CLOSE_RETRY_DELAYS_MS = [500, 1000, 2000];
const NON_RETRIABLE_STATUSES = new Set([400, 403, 404]);

// Conversación por botón (spec §2): el turno se abre síncrono y su POST …/turnos viaja
// en segundo plano, así que el cierre puede llegar con `turnId` todavía en null. Espera
// a la promesa de creación de ESE turno (capturada por quien cierra, no la global: para
// entonces `turnCreate` puede ser la de un turno más nuevo) y devuelve el id, o null si
// el POST falló — ahí no hay fila que cerrar y el error ya se avisó.
async function turnIdFor(id, pending) {
  if (id !== null && id !== undefined) return id;
  if (!pending) return null;
  const created = await pending;
  return created ?? null;
}

async function closeTurnById(id, body) {
  for (let attempt = 0; ; attempt++) {
    if (closedTurnIds.has(id)) return;
    try {
      await api(`/estudio/turnos/${id}/cierre`, body);
      closedTurnIds.add(id);
      return;
    } catch (error) {
      // Ronda 2 (finding 4): turns.close solo tiene un ValueError propio ("el turno
      // ya está cerrado", estudio.py) y esta ruta lo traduce a 400, no a 409 — antes
      // este caso caía en NON_RETRIABLE_STATUSES y se mostraba como un error real
      // (sayBlocking nunca, pero say(error.message) sí, un susto para nada: el turno
      // YA está cerrado del lado que importa). Comparación de texto exacto: un 400
      // genérico de pydantic (cuerpo mal armado) trae otro mensaje.
      if (error.status === 409 || (error.status === 400 && error.message === "el turno ya está cerrado")) {
        closedTurnIds.add(id);
        return;
      }
      if (NON_RETRIABLE_STATUSES.has(error.status)) throw error;
      if (attempt >= CLOSE_RETRY_DELAYS_MS.length) {
        sayBlocking(`Turno ${id} sin registrar — revisar el servidor`);
        throw error;
      }
      await wait(CLOSE_RETRY_DELAYS_MS[attempt]);
    }
  }
}

// ---- costo ----------------------------------------------------------------------
// audio_seconds cuenta solo el tiempo REALMENTE conectado (excluye los huecos de
// sin_conexion): markConnected/markDisconnected acumulan por tramos.
function markConnected() { if (connectedSince === null) connectedSince = performance.now(); }
function markDisconnected() {
  if (connectedSince !== null) { accumulatedConnectedMs += performance.now() - connectedSince; connectedSince = null; }
}
function connectedSeconds() {
  const extra = connectedSince !== null ? performance.now() - connectedSince : 0;
  return Math.round((accumulatedConnectedMs + extra) / 1000);
}
// Lo mismo para la conversación: solo cuentan los tramos realmente abiertos.
function markConversationStart() { if (conversationSince === null) conversationSince = performance.now(); }
function markConversationEnd() {
  if (conversationSince !== null) {
    accumulatedConversationMs += performance.now() - conversationSince;
    conversationSince = null;
  }
}
function conversationSeconds() {
  const extra = conversationSince !== null ? performance.now() - conversationSince : 0;
  return Math.round((accumulatedConversationMs + extra) / 1000);
}
function estimatedCostUsd() {
  if (!budgets) return 0;
  return (connectedSeconds() / 60) * budgets.costListenMinUsd
    // Conversación por botón (spec §2, "Costo"): los minutos con el micrófono dentro de
    // la sesión de voz son los únicos que pagan audio de entrada.
    + (conversationSeconds() / 60) * budgets.costAudioMinUsd
    + responsesThisProgram * budgets.costResponseUsd
    + toolsCostUsd;
}
function addToolCost(name) {
  if (!budgets) return;
  if (name === "buscar_web") toolsCostUsd += budgets.costSearchUsd;
  else if (name === "generar_imagen") toolsCostUsd += budgets.costImageUsd;
}
// Ronda 2 (minor): antes era un setInterval eterno arrancado al cargar el módulo —
// seguía corriendo después de Detener, y sobre todo nunca reseteaba toolsCostUsd/
// accumulatedConnectedMs: un segundo Iniciar en la misma pestaña heredaba el costo
// del programa anterior. Ahora vive con el programa: arranca en cada Iniciar/Retomar
// (con los contadores en cero) y se apaga en doCloseSession (Detener, tope de gasto,
// reintentos de reconexión agotados — todos pasan por ahí).
let costIntervalId = null;
function startCostTracking() {
  toolsCostUsd = 0; responsesThisProgram = 0; turnsClosed = 0;
  accumulatedConnectedMs = 0; connectedSince = null;
  accumulatedConversationMs = 0; conversationSince = null;
  if (costIntervalId !== null) return;
  // Sin cifra en pantalla (pedido del usuario, 2026-09-24): el reloj solo vigila el tope
  // de gasto del programa. El costo estimado sigue viajando en /detener.
  costIntervalId = setInterval(() => {
    if (!budgets) return;
    const activo = program.state !== PROGRAM_STATES.OFF && program.state !== PROGRAM_STATES.STOPPED;
    if (activo && estimatedCostUsd() > budgets.costMaxProgramUsd) programDispatch("budget_exceeded");
  }, 1000);
}
function stopCostTracking() {
  if (costIntervalId !== null) { clearInterval(costIntervalId); costIntervalId = null; }
}

// ---- dibujar ------------------------------------------------------------------------
function say(text) { ui.aviso.textContent = text; }
function sayBlocking(text) { ui.avisoBloqueante.textContent = text; }

// Ronda 2 (minor): data-budget-cut se leía en budgets.cutMs pero no se usaba en
// ningún lado — el operador se quedaba sin ver el presupuesto del kill switch
// (spec §4: Silenciar < 200 ms). Medirlo en JS contra JS daría ~0 (no dice nada de
// la latencia real, la consola, el driver de audio): esto solo muestra el
// presupuesto fijo, igual que en la etapa 1.
function corteBudgetText() {
  return budgets ? `Corte: local, presupuesto ${budgets.cutMs} ms` : "Corte: —";
}
function resetLatencias() {
  // M6: ya no hay "disparo" ni "pase" — el reloj arranca cuando OpenAI decide que
  // contesta (fin de la frase de quien le habló) y para en el primer audio.
  ui.latencias.textContent = `Fin de la frase → primer audio: — · ${corteBudgetText()}`;
}

function currentWords() {
  return answer.trim() ? answer.trim().split(/\s+/) : [];
}

// ---- subtítulos al ritmo de la voz (pacing.js) --------------------------------------
// El texto llega antes que el audio: al overlay solo van las palabras que la voz ya
// alcanzó. Cada tramo de audio (started → stopped; una respuesta con herramienta tiene
// dos) arranca desde lo ya dicho. La consola sigue mostrando el texto completo.
const SUBTITLE_TICK_MS = 100;
let shownWords = 0;
let segmentFromWord = 0;
let playingSince = null;
let pacerId = null;
function paceSubtitles() {
  // Sin turno (Silenciar lo cierra síncrono) o sin audio sonando, el reloj no pinta:
  // un tic rezagado nunca puede reabrir "speaking" después de un corte.
  if (!turn || playingSince === null || !budgets) return;
  const words = currentWords();
  const count = revealCount(words, segmentFromWord, performance.now() - playingSince, budgets.subtitlesCps);
  if (count === shownWords) return;
  shownWords = count;
  pushOverlayState("speaking", words.slice(0, count));
}
function startSubtitleSegment() {
  segmentFromWord = shownWords;
  playingSince = performance.now();
  if (pacerId === null) pacerId = setInterval(paceSubtitles, SUBTITLE_TICK_MS);
  // El overlay pasa a "speaking" apenas suena, aunque todavía no haya texto: la
  // constelación anima la voz, no las palabras.
  pushOverlayState("speaking", currentWords().slice(0, shownWords));
  paceSubtitles();
}
function endSubtitleSegment() {
  // Terminó un tramo de audio: todo lo que había llegado ya se dijo.
  if (playingSince !== null) shownWords = currentWords().length;
  playingSince = null;
  if (pacerId !== null) { clearInterval(pacerId); pacerId = null; }
}
function resetSubtitles() {
  endSubtitleSegment();
  shownWords = 0;
  segmentFromWord = 0;
}

function paintPantalla() {
  ui.pantalla.textContent = currentOverlayImageId ? `En pantalla: imagen ${currentOverlayImageId}` : "Pantalla limpia";
  // Ronda 2 (minor): Quitar de pantalla dejaba la miniatura vieja visible en el panel
  // — única fuente de verdad para "qué se ve" (currentOverlayImageId), así que el
  // panel se oculta acá, en el único lugar que lo actualiza, en vez de en cada botón.
  if (!currentOverlayImageId) ui.imagenPanel.hidden = true;
}

// mm:ss del tiempo que lleva abierta la conversación (spec §4: el chip de estado lo
// muestra al lado de "Conversando").
function conversationClock() {
  const total = conversationSince === null ? 0 : Math.floor((performance.now() - conversationSince) / 1000);
  const minutes = String(Math.floor(total / 60)).padStart(2, "0");
  const seconds = String(total % 60).padStart(2, "0");
  return `${minutes}:${seconds}`;
}

function drawProgram() {
  const s = program.state;
  root.dataset.state = s;
  const conversing = s === PROGRAM_STATES.CONVERSING;
  ui.estado.textContent = conversing
    ? `${PROGRAM_LABELS[s]} ${conversationClock()}`
    : PROGRAM_LABELS[s] || s;
  // Hablar abre la conversación; el mismo botón la cierra mientras está abierta (spec
  // §4). Fuera de escuchando/conversando no hay nada que abrir ni cerrar.
  if (ui.hablar) {
    ui.hablar.textContent = conversing ? "Terminar" : "Hablar";
    ui.hablar.disabled = !(conversing || s === PROGRAM_STATES.LISTENING);
    // El data-state vive en la cabecera, que no es antecesor de este botón: el verde
    // de "conversando" se aplica por clase.
    ui.hablar.classList.toggle("conversando", conversing);
  }
  const off = s === PROGRAM_STATES.OFF;
  const stopped = s === PROGRAM_STATES.STOPPED;
  ui.iniciar.hidden = !((off && !resumable) || stopped);
  ui.iniciar.disabled = budgets === null || root.dataset.configured !== "si";
  ui.retomar.hidden = !(off && resumable);
  ui.retomar.disabled = budgets === null || root.dataset.configured !== "si";
  // Ronda 2, Important 7: con un programa activo esperando Retomar (off && resumable)
  // Detener tiene que verse igual — apagarlo no necesita reconectar audio primero,
  // POST …/detener no depende de la sesión WebRTC (doStopProgram solo usa programId).
  // Antes quedaba oculto hasta que se apretaba Retomar, sin forma de matar un
  // programa activo desde una carga fresca de la página.
  //
  // Ronda 2, finding 5: un Retomar fallido (clave rechazada, WebRTC no abrió, o
  // falta calls_url/model) deja el estado local en "detenido" pero el programa del
  // SERVIDOR sigue activo — nadie llamó a /detener, solo se rindió el navegador.
  // `programId` sigue apuntando a ese programa huérfano; Detener tiene que seguir
  // disponible para poder cerrarlo. Un Detener EXITOSO sí limpia programId
  // (doStopProgram), así que ese caso (nada que cerrar) sigue ocultando el botón.
  // Minor 6: `conflictingProgramId` cuenta igual que `programId` para mostrar Detener —
  // es un programa activo en el servidor que alguien tiene que cerrar.
  ui.detener.hidden = (off && !resumable) || (stopped && programId == null && conflictingProgramId == null);
  ui.turnos.textContent = `Turnos: ${turnsClosed}`;
}

function drawTurn() {
  ui.respuesta.textContent = answer;
  const wordCount = answer.trim() ? answer.trim().split(/\s+/).length : 0;
  ui.palabras.textContent = `${wordCount} palabras`;
  ui.palabras.classList.toggle("over", maxWords !== null && wordCount > maxWords);
}

function draw() { drawProgram(); drawTurn(); }

// ---- overlay: postMessage al iframe embebido + POST /estudio/estado con throttle ---
function postMessageToOverlay(payload) {
  const win = ui.overlay && ui.overlay.contentWindow;
  if (win) win.postMessage({ type: "dori:estado", ...payload }, window.location.origin);
}
// Ronda 2, Important 4: el debounce viejo era solo "trailing" (reinicia el reloj en
// CADA llamada) — mientras DORI habla, los deltas de subtítulo llegan más rápido que
// los 100 ms del reloj y lo matan de hambre para siempre: OBS no veía NADA hasta que
// la respuesta terminaba. Throttle leading+trailing: el primer estado de una ráfaga
// sale YA (leading edge, latencia real ~0), y mientras la ráfaga sigue, se manda como
// mucho una vez cada OVERLAY_POST_DEBOUNCE_MS (10/s) con el ÚLTIMO estado conocido —
// nunca uno más viejo que eso, nunca más seguido.
let lastOverlayPostAt = 0;
let pendingOverlayPost = null;
function sendOverlayPost() {
  const payload = pendingOverlayPost;
  pendingOverlayPost = null;
  lastOverlayPostAt = performance.now();
  // Ronda 2 (minor): EstadoRequest.words tiene tope de 60 (anti-abuso de transporte,
  // no política de aire — DORI ya corta a las 40 palabras del lado del TTS/overlay).
  // Se manda la VENTANA final (las últimas 60), no las primeras: lo que importa para
  // OBS es lo último que se dijo, no el principio de una frase vieja truncada.
  const words = payload.words.length > 60 ? payload.words.slice(-60) : payload.words;
  api("/estudio/estado", { ...payload, words }).catch((error) => {
    if (error.status === 400) say(error.message);
  });
}
function scheduleOverlayPost(state, words) {
  pendingOverlayPost = { state, words, theme: currentTheme };
  if (overlayPostTimer !== null) return; // ya hay un flush programado: usará este payload (el más nuevo).
  const elapsed = performance.now() - lastOverlayPostAt;
  if (elapsed >= OVERLAY_POST_DEBOUNCE_MS) {
    sendOverlayPost(); // leading edge: nada esperando, sale ya.
    return;
  }
  overlayPostTimer = setTimeout(() => {
    overlayPostTimer = null;
    sendOverlayPost();
  }, OVERLAY_POST_DEBOUNCE_MS - elapsed);
}
function pushOverlayState(state, words = []) {
  lastPushedState = state;
  lastPushedWords = words;
  const url = currentOverlayImageId ? `/overlay/imagenes/${currentOverlayImageId}.webp` : null;
  postMessageToOverlay({ state, words, theme: currentTheme, imagen_id: currentOverlayImageId, url });
  scheduleOverlayPost(state, words);
}
function refreshOverlayImage() {
  paintPantalla();
  pushOverlayState(lastPushedState, lastPushedWords);
}

async function fetchInitialOverlayState() {
  try {
    const response = await fetch("/overlay/estado", { credentials: "same-origin", cache: "no-store" });
    if (!response.ok) return;
    const body = await response.json();
    currentOverlayImageId = body.imagen_id;
    // Ronda 2 (finding 2): `currentTheme` arranca del `<select>` renderizado por SSR
    // (`program.theme`, el tema con el que se CREÓ el programa) — pero el tema real
    // en pantalla es el de `overlay_estado` (lo último que se posteó a
    // /estudio/estado, que puede haber cambiado mid-programa con el selector). Sin
    // este ajuste, el push de acá abajo (pushOverlayState usa `currentTheme`) le
    // mandaba de vuelta al servidor el tema VIEJO y lo pisaba — "cargar /estudio
    // pisa el tema guardado del overlay". body.theme es la fuente de verdad siempre
    // (GET /overlay/estado), con o sin programa activo.
    currentTheme = body.theme;
    if (ui.tema) ui.tema.value = body.theme;
    paintPantalla();
    // Ronda 2 (minor de la ronda 1): empuja el estado REAL del servidor al iframe
    // apenas se conoce — antes, si el iframe terminaba de cargar (evento "load")
    // ANTES de que este fetch resolviera, el primer postMessage llevaba el "idle" con
    // el que arrancan lastPushedState/lastPushedWords, no el estado real (el caso
    // típico: Retomar, con un programa que ya venía hablando o escuchando desde antes
    // de esta carga). El overlay embebido recolorea solo con el postMessage (bridge.js
    // aplica "theme" sin recargar el iframe) — no hace falta tocar `ui.overlay.src`.
    pushOverlayState(body.state, body.words || []);
  } catch { /* sin conexión al cargar: se queda con los valores iniciales */ }
}

// ---- programa: dispatch + acciones (program.js) --------------------------------------
function programDispatch(type, extra) {
  const event = { type, ...extra };
  const result = reduceProgram(program, event);
  program = result.program;
  for (const action of result.actions) runProgramAction(action, event);
  drawProgram();
}

function runProgramAction(action, event) {
  switch (action) {
    case "create_program": return doCreateProgram();
    case "connect": return doConnectProgram();
    case "overlay:listening": return pushOverlayState("listening", []);
    case "overlay:thinking": return pushOverlayState("thinking", []);
    case "overlay:ready": return pushOverlayState("ready", []);
    case "overlay:offline": return pushOverlayState("offline", []);
    case "overlay:idle": return pushOverlayState("idle", []);
    case "record_transcript": return doRecordTranscript(event);
    case "forward_transcript": return doForwardTranscript(event);
    case "voice:mic_on": return doVoiceMicOn();
    case "voice:mic_off": return doVoiceMicOff();
    case "voice:vad_on": return doVoiceVad(true);
    case "voice:vad_off": return doVoiceVad(false);
    case "send_clock": return doSendClock();
    case "turn:cut": return doTurnCut();
    case "reconnect": return doReconnect();
    case "stop_program": return doStopProgram();
    case "close_session": return doCloseSession();
    case "warn_budget": return doWarnBudget();
    default: return undefined;
  }
}

async function doCreateProgram() {
  startCostTracking();
  conflictingProgramId = null;
  programCreated = (async () => {
    try {
      const body = await api("/estudio/programas", { theme: currentTheme });
      programId = body.program_id;
      secrets = readSecrets(body);
      callsUrl = body.calls_url;
      model = body.model;
      if (!secrets) { say(MISSING_SECRETS_MESSAGE); return false; }
      return true;
    } catch (error) {
      say(error.message);
      programId = null;
      // Minor 6: un 409 ("ya hay un programa en curso") viene con el id de ese programa
      // — se guarda para que Detener pueda cerrarlo a mano (ver el handler del botón).
      const active = error.body && error.body.program_id;
      conflictingProgramId = error.status === 409 && Number.isInteger(active) ? active : null;
      return false;
    }
  })();
  return programCreated;
}

async function doConnectProgram() {
  const ok = await programCreated;
  if (!ok) { programDispatch("stop"); return; }
  const opened = await openRealtimeSession();
  if (!opened) { programDispatch("stop"); return; }
  markConnected();
  programDispatch("connected");
}

// Las dos claves de /clave (o de POST /estudio/programas) o null si el servidor no
// mandó las dos: con media sesión no se puede operar (sin oído no hay disparo; sin voz
// no hay respuesta), así que es un error, no algo que se intente igual.
const MISSING_SECRETS_MESSAGE = "El servidor no devolvió las dos claves de la sesión.";
function readSecrets(body) {
  const voice = body && body.voice && body.voice.client_secret;
  const transcription = body && body.transcription && body.transcription.client_secret;
  return voice && transcription ? { voice, transcription } : null;
}

// La caída del par vivo, vista desde afuera de openRealtimeSession: la usa el handler
// de errores de OpenAI (una sesión vencida es una caída, I1). Se reemplaza en cada
// apertura; entre programas no apunta a nada.
let notifyDrop = null;

async function openRealtimeSession() {
  const generation = ++sessionGeneration;
  // Una sola caída por apertura: la primera notificación cierra el par y reconecta;
  // la de la otra sesión (y la que dispara ese cierre) llega después y no cuenta.
  let dropped = false;
  const onDrop = (state) => {
    if (state !== "disconnected" && state !== "failed") return;
    if (dropped || generation !== sessionGeneration) return;
    dropped = true;
    // C1 (revisión de escucha barata): si el par TODAVÍA se está abriendo (`session`
    // sin asignar), acá no hay nada que cerrar ni ningún estado que mover — la
    // apertura se entera de esta marca antes de asignar `session` y se cae sola, y
    // quien la pidió (Iniciar, Retomar o el bucle de doReconnect) decide qué hacer
    // con ese `false`. Sin esto, la caída de la primera conexión mientras la segunda
    // negociaba dejaba el par medio muerto: `session` se asignaba igual con una voz
    // que ya no existía, el programa decía "Escuchando" y ningún response.create
    // volvía a salir nunca (el canal cerrado los descarta en silencio).
    if (!session) return;
    // Ronda 2, Important 6: si había una respuesta en curso, no puede quedar
    // colgada — se cierra como "error" (no se sabe si el aire llegó a oírla
    // completa) ANTES de tocar el estado del programa, para no dejar relojes
    // de un turno viejo corriendo sobre el que viene después de reconectar.
    abandonOpenTurn("error");
    markDisconnected();
    // La conversación no sobrevive a la caída: el par se cierra entero y el micrófono
    // se va con él (spec §2, "Reconexión" — el operador vuelve a apretar Hablar).
    endConversationClocks();
    // M5 (revisión): el clon no se va con el par — `close()` solo para el stream de la
    // sesión que oye. Sin esto, cada caída dejaba una pista viva más (y el micrófono
    // del sistema encendido) hasta cerrar la pestaña; si además los reintentos se
    // agotaban, quedaba encendido para siempre.
    stopVoiceMicTrack();
    // Escucha barata (spec §2): las dos sesiones son una unidad — si una se cae, se
    // cierran las dos y se reconecta el par entero.
    if (session) { try { session.close(); } catch { /* ya cerrada */ } session = null; }
    programDispatch("disconnected");
  };
  notifyDrop = onDrop;
  let voice = null;
  let transcription = null;
  try {
    if (session) { try { session.close(); } catch { /* ya cerrada */ } session = null; }
    stopVoiceMicTrack(); // el clon del par anterior, si lo hubo (reconexión, Retomar).
    if (!secrets) throw new Error(MISSING_SECRETS_MESSAGE);
    const mic = await openMic(ui.entrada.value);
    micStream = mic;
    // Spec §2 ("Micrófono"): un solo getUserMedia, dos peers. El clon es la pista que
    // la sesión de voz recibe recién cuando se abre una conversación; hasta entonces su
    // `sender` va sin pista y no sale un byte de audio.
    const micTrack = mic.getAudioTracks()[0];
    voiceMicTrack = micTrack && typeof micTrack.clone === "function" ? micTrack.clone() : micTrack || null;
    if (stopMeter) { stopMeter(); stopMeter = null; }
    stopMeter = levelMeter(mic, (level) => { ui.nivel.style.width = `${Math.round(level * 100)}%`; });
    // La voz primero: así, cuando el micrófono empiece a mandar audio a la sesión de
    // transcripción, ya hay a quién mandarle la frase que dispare a DORI.
    //
    // Ronda 2 (Important 6): connectionstatechange real (pc.connectionState) en
    // vez de track.onended — la sesión persiste todo el programa (no hay "cerrar
    // por turno"), así que "disconnected"/"failed" es la señal correcta de una
    // caída; "connected"/"connecting"/"new" no importan acá, y "closed" es
    // nuestro propio close() (doCloseSession/doStopProgram/Retomar), no una falla.
    voice = await connect({
      clientSecret: secrets.voice, callsUrl, model,
      micStream: null, audioElement: ui.voz, onEvent: onVoiceEvent, onTrack: attachVoice,
      onConnectionState: onDrop,
      timeoutMs: budgets.turnTimeoutS * 1000,
    });
    transcription = await connect({
      // Sin `model`: el de la transcripción ya viaja dentro de su propia clave.
      clientSecret: secrets.transcription, callsUrl, model: null,
      micStream: mic, audioElement: null, onEvent: onTranscriptionEvent,
      onConnectionState: onDrop,
      timeoutMs: budgets.turnTimeoutS * 1000,
    });
    // C1: última puerta antes de dar el par por bueno. Si alguna de las dos se cayó
    // mientras la otra negociaba —o si otra apertura más nueva ya tomó el relevo—,
    // esto NO es una sesión usable: se cae por el catch de abajo, que cierra las dos
    // conexiones y el micrófono.
    if (dropped || generation !== sessionGeneration) {
      throw new Error("la sesión se cayó mientras abría");
    }
    session = {
      send(event) {
        // El contador de costo vive acá: todo response.create que MANDE el navegador
        // pasa por este camino (la vuelta de una herramienta, el rechazo de una
        // llamada). Las que crea el VAD del servidor dentro de una conversación no
        // pasan por acá: las cuenta openAutoTurn.
        if (event && event.type === "response.create") responsesThisProgram += 1;
        voice.send(event);
      },
      // Conversación por botón (spec §2): mete o saca el micrófono de la sesión de voz
      // en caliente, sin renegociar. Solo la voz tiene `sender`.
      replaceTrack(track) { voice.replaceTrack(track); },
      close() {
        try { voice.close(); } catch { /* ya cerrada */ }
        try { transcription.close(); } catch { /* ya cerrada */ }
      },
    };
    ui.voz.muted = false; // spec §3: el audio arranca sin mute, no hay pase.
    return true;
  } catch (error) {
    // Media sesión abierta no sirve para nada y sigue costando: si la segunda falla,
    // la primera se cierra acá mismo.
    if (voice) { try { voice.close(); } catch { /* ya cerrada */ } }
    if (transcription) { try { transcription.close(); } catch { /* ya cerrada */ } }
    // El micrófono lo cierra `connect` solo cuando falla la sesión que lo lleva (la de
    // transcripción): si la que falló fue la de voz, queda abierto y hay que cerrarlo
    // acá — un micrófono vivo sin sesión es la luz roja encendida para nada.
    if (stopMeter) { stopMeter(); stopMeter = null; }
    if (micStream) { micStream.getTracks().forEach((track) => track.stop()); micStream = null; }
    stopVoiceMicTrack();
    ui.nivel.style.width = "0%";
    say(error.message);
    return false;
  }
}

async function doReconnect() {
  const max = budgets ? budgets.reconnectMax : 0;
  for (let attempt = 0; attempt < max; attempt++) {
    await wait(RECONNECT_DELAYS_MS[Math.min(attempt, RECONNECT_DELAYS_MS.length - 1)]);
    if (program.state !== PROGRAM_STATES.OFFLINE) return; // Detener (u otra cosa) ganó la carrera.
    try {
      const body = await api(`/estudio/programas/${programId}/clave`);
      // Una sola llamada trae las dos claves: el par se reconecta entero (spec §2).
      secrets = readSecrets(body);
      if (body.calls_url) callsUrl = body.calls_url;
      if (body.model) model = body.model;
      if (!secrets) { say(MISSING_SECRETS_MESSAGE); continue; }
    } catch (error) {
      if (error.status === 429) { programDispatch("reconnect_failed"); return; }
      continue;
    }
    if (program.state !== PROGRAM_STATES.OFFLINE) return;
    const opened = await openRealtimeSession();
    if (opened) { markConnected(); programDispatch("connected"); return; }
  }
  programDispatch("reconnect_failed");
}

async function doRecordTranscript(event) {
  if (!programId) return;
  try {
    await api(`/estudio/programas/${programId}/transcripcion`, {
      t_s: event.tS ?? connectedSeconds(), text: event.text, triggered: !!event.triggered,
    });
  } catch (error) { say(error.message); }
}

// La frase transcrita por la sesión barata, reenviada escrita a la de voz: es la
// memoria de DORI de lo que se dijo en el programa. Solo fuera de la conversación
// (spec §2, "Contexto"): adentro la voz oye el mismo audio y se le duplicaría.
function doForwardTranscript(event) {
  const text = event.text || "";
  if (!session || !text.trim()) return;
  session.send({
    type: "conversation.item.create",
    item: { type: "message", role: "user", content: [{ type: "input_text", text }] },
  });
}

// ---- conversación (spec §2/§4): abrir, cerrar y sus relojes -------------------------
// El reloj de silencio: si en DORI_CONVERSACION_TIMEOUT_S no habló nadie ni DORI
// empezó una respuesta, la conversación se cierra sola (el micrófono no puede quedar
// dentro de la sesión de voz toda la noche, ni costando ni escuchando).
let conversationSilenceTimerId = null;
let conversationTickId = null;
function clearConversationTimers() {
  if (conversationSilenceTimerId !== null) { clearTimeout(conversationSilenceTimerId); conversationSilenceTimerId = null; }
  if (conversationTickId !== null) { clearInterval(conversationTickId); conversationTickId = null; }
}
function armConversationSilence() {
  if (!budgets) return;
  if (conversationSilenceTimerId !== null) clearTimeout(conversationSilenceTimerId);
  conversationSilenceTimerId = setTimeout(() => {
    conversationSilenceTimerId = null;
    if (program.state !== PROGRAM_STATES.CONVERSING) return;
    say("Conversación cerrada por silencio.");
    programDispatch("cut");
  }, budgets.conversationTimeoutS * 1000);
}

function doVoiceMicOn() {
  // Nada de una conversación anterior se cuela en esta.
  pendingVoiceQuestion = null;
  lastTurnClosedAt = null;
  lastClosedTurnHadQuestion = false;
  markConversationStart();
  if (session && voiceMicTrack) session.replaceTrack(voiceMicTrack);
  armConversationSilence();
  // El chip de estado cuenta el tiempo abierto (mm:ss) mientras dure.
  if (conversationTickId === null) conversationTickId = setInterval(drawProgram, 1000);
}

function doVoiceMicOff() {
  if (session) session.replaceTrack(null);
  endConversationClocks();
}

// Cierra el tramo de conversación y apaga sus relojes. Idempotente: lo llaman el corte
// (acción del reductor), una caída de la sesión y el cierre del programa.
function endConversationClocks() {
  markConversationEnd();
  clearConversationTimers();
}

// El VAD del servidor: `create_response: true` es lo único que hace que DORI conteste
// sola a lo que oye. Fuera de la conversación vuelve a false — regla 1 de aire: sin
// conversación abierta, DORI no habla digan lo que digan.
//
// I2 (revisión de conversación por botón): el update manda el bloque `audio` COMPLETO,
// no solo `turn_detection`. La documentación de Realtime no promete que el servidor
// fusione campo por campo; si reemplaza el objeto que le mandan, un update con solo
// `turn_detection` se llevaría puesta la transcripción de entrada (la pregunta de cada
// turno quedaría vacía) o la voz de salida (cambio de voz al aire, que es de las peores
// cosas que pueden pasar en vivo). Los valores son los mismos que el servidor pinó en
// la clave efímera: viajan a la página en data-transcribe-model / data-voice.
function voiceAudioConfig(createResponse) {
  const input = {
    turn_detection: {
      type: "server_vad",
      create_response: createResponse,
      // Nunca: DORI no se pisa a sí misma. Hablándole encima no se la interrumpe;
      // para eso está Silenciar.
      interrupt_response: false,
    },
  };
  if (transcribeModel) input.transcription = { model: transcribeModel, language: "es" };
  const audio = { input };
  if (realtimeVoice) audio.output = { voice: realtimeVoice };
  return audio;
}
function doVoiceVad(createResponse) {
  if (!session) return;
  session.send({
    type: "session.update",
    session: { type: "realtime", audio: voiceAudioConfig(createResponse) },
  });
}

// DORI no tiene reloj: la hora y la fecha reales del estudio entran como mensaje del
// sistema al abrir la conversación (una sola vez, no por respuesta: dentro de una
// conversación las respuestas las crea OpenAI y no hay dónde colgarlo).
function doSendClock() {
  if (!session) return;
  session.send({
    type: "conversation.item.create",
    item: { type: "message", role: "system", content: [{ type: "input_text", text: clockLine(new Date()) }] },
  });
}

// Un `response.created` de OpenAI sin turno vivo: DORI acaba de decidir que contesta.
// El turno se abre SÍNCRONO (el audio puede empezar en el próximo evento; esperar el
// POST dejaría los primeros milisegundos sin turno al que colgarles el corte automático
// o el kill switch) y el POST …/turnos viaja en segundo plano — `turnCreate` lo espera
// quien tenga que cerrar.
function openAutoTurn() {
  // Defensivo: si algún camino de limpieza (desconexión, Detener) dejó un reloj
  // corriendo, no puede colarse en el turno que arranca ahora y mutearlo o cortarlo
  // antes de tiempo.
  clearTurnTimers();
  autoCutTimerId = null; postToolWatchdogId = null; graceTimerId = null; responseWatchdogId = null;
  const epoch = ++turnEpoch;
  turn = initialTurn({ auto: true });
  turnId = null;
  turnCreatedAt = performance.now();
  answer = "";
  resetSubtitles();
  // La pregunta es lo que la sesión de voz transcribió de quien habló. Suele llegar
  // antes que el response.created; si llega después, se completa al cerrar (spec §2).
  // M4: solo se usa la pregunta pendiente si es reciente. Una vieja es de otro momento
  // de la conversación (o quedó huérfana de un turno que ya cerró) y mentiría en el
  // registro; mejor vacía y que la complete la transcripción que esté por llegar.
  question = pendingVoiceQuestion && performance.now() - pendingVoiceQuestion.at <= LATE_QUESTION_GRACE_MS
    ? pendingVoiceQuestion.text
    : "";
  pendingVoiceQuestion = null;
  toolCallsThisTurn = 0; lastSeenCallId = null; lastToolResult = null; rejectedCalls = 0; autoCutArmed = false;
  ui.herramienta.textContent = "";
  resetLatencias();
  ui.voz.muted = false;
  // Cada respuesta de la sesión de voz se cobra igual la haya pedido el navegador o
  // el VAD del servidor: el contador de `session.send` no la ve, así que se suma acá.
  responsesThisProgram += 1;
  const asked = question;
  turnCreate = api(`/estudio/programas/${programId}/turnos`, { question: asked })
    .then((created) => {
      // Un turno más nuevo (o el cierre del programa) ya tomó el relevo: este id es de
      // un turno superado y no puede pisar el del que manda ahora. Igual se devuelve,
      // para que su propio cierre lo use.
      if (epoch === turnEpoch) turnId = created.turn_id;
      return created.turn_id;
    })
    .catch((error) => { say(error.message); return null; });
  // Si no llega ni audio_started ni una llamada a herramienta, el modelo se quedó mudo:
  // cierra como error en vez de dejar un turno colgado para siempre. Se cancela apenas
  // llega cualquiera de las dos señales de vida (ver output_audio_buffer.started y
  // handleFunctionCall) o al cerrar el turno por cualquier otro camino.
  responseWatchdogId = after(budgets.responseMaxS + maxToolTimeoutS(), () => {
    responseWatchdogId = null;
    turnDispatch("error");
  });
  drawTurn();
}

// Silenciar/Terminar con un turno vivo es el camino de siempre (turn.js mutea, cancela
// y cierra, y el cierre espera al POST en vuelo si hace falta). Sin turno vivo no hay
// nada que callar: el `voice:vad_off` que viene detrás es lo que evita que OpenAI
// arranque una respuesta nueva.
function doTurnCut() {
  if (!turn) return;
  turnDispatch("cut");
}

// Minor 5: el POST puede fallar (red, 500). `programId` se limpia solo si funcionó —
// antes se borraba antes de saberlo y un /detener fallido dejaba el programa activo en
// el servidor sin forma de volver a cerrarlo desde esta pestaña (Detener quedaba
// oculto, ver drawProgram).
async function stopProgramOnServer(id) {
  try {
    await api(`/estudio/programas/${id}/detener`, {
      audio_seconds: connectedSeconds(), cost_usd: estimatedCostUsd().toFixed(4),
    });
    return true;
  } catch (error) { say(error.message); return false; }
}

async function doStopProgram() {
  markDisconnected();
  const id = programId;
  if (id == null) return; // "stop" desde "apagado" (ver nota de turn.js/program.js
  // que trae el brief): no hay nada que cerrar del lado del servidor.
  if (await stopProgramOnServer(id)) { programId = null; drawProgram(); }
}

// Minor 6: el botón Detener en "detenido". El reductor no emite acciones ahí ("stop"
// desde detenido es no-op en program.js), pero puede quedar un programa ACTIVO en el
// servidor que nadie cerró: el que devolvió el 409 de un Iniciar que chocó, el de un
// Retomar que se rindió antes de conectar, o el de un /detener que falló. Este camino
// lo cierra a mano, sin pasar por el reductor.
async function doStopLeftoverProgram() {
  const id = programId ?? conflictingProgramId;
  if (id == null) return;
  if (await stopProgramOnServer(id)) {
    programId = null; conflictingProgramId = null; drawProgram();
  }
}

function doCloseSession() {
  // Ronda 2, Important 6: cierra el turno abierto (si hay uno) ANTES de tirar la
  // sesión — closeTurnById todavía puede necesitar mandar el POST de cierre; el
  // resultado es "silenciado" (Detener/tope de gasto/reintentos agotados cortan una
  // respuesta en curso igual que Silenciar la corta a mano).
  abandonOpenTurn("silenciado"); // no-op si no había turno vivo — igual limpia abajo.
  markDisconnected();
  // Cierra el tramo de conversación ANTES de parar el contador de costo: si no, los
  // minutos de la conversación abierta al Detener no entrarían en el total.
  endConversationClocks();
  stopCostTracking(); // el chip de costo se queda mostrando el total final del programa.
  if (session) { try { session.close(); } catch { /* ya cerrada */ } session = null; }
  stopVoiceMicTrack();
  if (stopMeter) { stopMeter(); stopMeter = null; }
  ui.nivel.style.width = "0%";
  if (stopOutMeter) { stopOutMeter(); stopOutMeter = null; }
  ui.nivelSalida.style.width = "0%";
  answer = ""; question = "";
  resetSubtitles();
  drawTurn();
}

function doWarnBudget() {
  sayBlocking(`Tope de gasto del programa superado (US$ ${budgets.costMaxProgramUsd.toFixed(2)}) — programa detenido.`);
}

// ---- turno: dispatch + acciones (turn.js) --------------------------------------------
function clearTurnTimers() { timers.forEach(clearTimeout); timers = []; }
function after(seconds, fn) {
  const id = setTimeout(fn, seconds * 1000);
  timers.push(id);
  return id;
}

function turnDispatch(type, extra) {
  if (!turn) return; // nada que silenciar/cortar entre turnos (Escape nunca se deshabilita).
  const at = performance.now();
  const result = reduceTurn(turn, { type, at, ...extra });
  turn = result.turn;
  for (const action of result.actions) runTurnAction(action, at);
  if (type === "tool_done" && turn.state === TURN_STATES.SPEAKING) {
    postToolWatchdogId = after(budgets.responseMaxS, () => { postToolWatchdogId = null; turnDispatch("timeout"); });
  }
  drawTurn();
}

function runTurnAction(action, at) {
  switch (action) {
    case "send:response.create": return session && session.send({ type: "response.create" });
    case "send:response.cancel": return session && session.send({ type: "response.cancel" });
    case "send:output_audio_buffer.clear": return session && session.send({ type: "output_audio_buffer.clear" });
    case "send:function_call_output":
      return session && lastToolResult && session.send({
        type: "conversation.item.create",
        item: { type: "function_call_output", call_id: lastToolResult.call_id, output: lastToolResult.output },
      });
    case "unmute": ui.voz.muted = false; return;
    case "mute": ui.voz.muted = true; return;
    case "close": {
      setMicEnabled(true);
      // M4: queda anotado cuándo se cerró y si llegó a tener pregunta, para saber si
      // una transcripción que llegue enseguida es su cola o ya es del turno siguiente.
      noteTurnClosedLocally();
      // A diferencia de la etapa 1: acá "close" es solo limpieza LOCAL del turno — la
      // sesión de OpenAI (y el micrófono) viven en el programa, no en el turno, y
      // siguen abiertos (Silenciar no cuelga la llamada, spec §2).
      clearTurnTimers();
      if (toolAbort) { toolAbort.abort(); toolAbort = null; }
      if (toolTimeoutId !== null) { clearTimeout(toolTimeoutId); toolTimeoutId = null; }
      autoCutTimerId = null;
      postToolWatchdogId = null;
      graceTimerId = null;
      responseWatchdogId = null;
      return;
    }
    case "run_tool": return runTool();
    case "close_turn": return closeTurn(at);
    default: return undefined;
  }
}

// Ronda 2, Important 6: una desconexión o un Detener a mitad de una respuesta no
// pueden dejar el turno vivo — sus relojes (corte automático, watchdog de
// herramienta) seguirían corriendo y podrían mutear/cortar la respuesta SIGUIENTE
// (de un programa reconectado, o de uno nuevo tras un Iniciar posterior), y la fila
// del turno quedaba sin /cierre para siempre. No pasa por turnDispatch/reduceTurn
// (ninguno de sus eventos representa "se cayó la conexión" ni "el operador detuvo
// todo") — hace la misma limpieza que la acción "close" de turn.js más el POST de
// cierre, con el resultado que corresponda según por qué se abandona.
function abandonOpenTurn(result) {
  if (!turn) return;
  const at = performance.now();
  clearTurnTimers();
  if (toolAbort) { toolAbort.abort(); toolAbort = null; }
  if (toolTimeoutId !== null) { clearTimeout(toolTimeoutId); toolTimeoutId = null; }
  autoCutTimerId = null; postToolWatchdogId = null; graceTimerId = null; responseWatchdogId = null;
  ui.voz.muted = true;
  setMicEnabled(true);
  noteTurnClosedLocally(); // M4, igual que la acción "close" del camino normal.
  const id = turnId; turnId = null;
  const pending = turnCreate; turnCreate = null;
  const closing = turn; turn = null;
  const firstAudio = turnCreatedAt !== null && closing.firstAudioAt !== null
    ? Math.round(closing.firstAudioAt - turnCreatedAt) : null;
  const audioMs = closing.firstAudioAt !== null ? Math.round(at - closing.firstAudioAt) : null;
  const body = { result, answer, question, first_audio_ms: firstAudio, audio_ms: audioMs };
  turnIdFor(id, pending)
    .then((realId) => (realId === null ? null : closeTurnById(realId, body).then(() => {
      turnsClosed += 1; drawProgram();
    })))
    .catch((error) => say(error.message));
  answer = ""; question = "";
  resetSubtitles();
  drawTurn();
}

async function closeTurn(at) {
  if (!turn) { turnId = null; programDispatch("turn_done"); return; }
  // Ronda 2 (finding 3): NO se limpia `turnId` acá — un /cierre lento puede seguir en
  // vuelo cuando otro `response.created` ya abrió OTRO turno. Si para cuando este
  // /cierre termina `turnId` ya es el del turno NUEVO, este `turn_done` es de un turno
  // viejo y superado y no puede tocar nada. `turn` (el objeto) sí se limpia síncrono
  // como siempre: nada de esto cambia las guardas de turnDispatch durante la espera.
  const epoch = turnEpoch;
  const pending = turnCreate;
  const closing = turn;
  const firstAudio = turnCreatedAt !== null && closing.firstAudioAt !== null
    ? Math.round(closing.firstAudioAt - turnCreatedAt) : null;
  const audioMs = closing.firstAudioAt !== null ? Math.round(at - closing.firstAudioAt) : null;
  const closingAnswer = answer;
  const askedAtEntry = question;
  // "corte" es el resultado que turn.js escribe para el evento "cut" — en escucha
  // continua ese evento solo lo dispara Silenciar (no existe más el botón Corte de
  // la etapa 1), así que se traduce al resultado real que pide la spec §5/§2:
  // "silenciado" (agregado a turns.RESULTS en la Task 1). "corte_auto" (el tope de
  // 40 palabras/12 s) es un resultado propio, no se toca.
  const result = closing.result === "corte" ? "silenciado" : closing.result;
  turn = null;
  const id = await turnIdFor(turnId, pending);
  // El POST …/turnos falló: no hay fila que cerrar (el error ya se avisó al abrirlo).
  // Igual hay que avisarle al programa, o el overlay se queda en "speaking".
  if (id === null) {
    if (epoch === turnEpoch) turnId = null;
    programDispatch("turn_done");
    return;
  }
  // La transcripción de entrada de la voz puede haber llegado DESPUÉS de abrirse el
  // turno (spec §2: "si llega después, se completa al cierre"). Solo se toma la de
  // ESTA época: la de un turno más nuevo no es la pregunta de este.
  const closingQuestion = epoch === turnEpoch && question ? question : askedAtEntry;
  try {
    await closeTurnById(id, {
      result, answer: closingAnswer, question: closingQuestion,
      first_audio_ms: firstAudio, audio_ms: audioMs,
    });
    turnsClosed += 1;
  } catch (error) { say(error.message); }
  // Solo el cierre que SIGUE siendo el actual limpia turnId y avisa al programa —
  // uno superado por un turno más nuevo no toca ninguno de los dos.
  if (turnId === id) {
    turnId = null;
    programDispatch("turn_done");
  }
}

function toolTimeoutS(name) {
  return Number(root.dataset[TOOL_TIMEOUT_DATASET_KEY[name]]) + Number(root.dataset.toolWatchdogMarginS);
}
// El más largo de los tres, para el watchdog de respuesta de abajo: no importa qué
// herramienta termine llamando el modelo (si llama alguna), el turno no puede
// considerarse colgado antes de que la más lenta de las tres llegue a su propio tope.
function maxToolTimeoutS() {
  return Math.max(...Object.keys(TOOL_TIMEOUT_DATASET_KEY).map(toolTimeoutS));
}
function toolArgSummary(argumentsJson) {
  try {
    const value = Object.values(JSON.parse(argumentsJson))[0];
    return value === undefined || value === null ? "" : String(value);
  } catch { return ""; }
}
function drawToolResult(call, body) {
  ui.herramienta.textContent = body.error ? `${call.name} · ${body.error}` : `${call.name} · ${body.ms} ms`;
  if (body.imagen_id != null) {
    ui.miniatura.src = `/estudio/imagenes/${body.imagen_id}`;
    ui.imagenPanel.hidden = false;
    // Escucha continua §1: la imagen ya se mostró SOLA en el servidor (auto-show, sin
    // aprobación del operador) — acá solo se refleja lo que ya es verdad, y se manda
    // al overlay embebido de una (no hace falta ningún botón "Mostrar").
    if (currentOverlayImageId !== body.imagen_id) { currentOverlayImageId = body.imagen_id; refreshOverlayImage(); }
    // Una imagen no se queda al aire para siempre: pasado DORI_IMAGEN_PANTALLA_S se
    // quita sola (el operador puede quitarla antes). Una imagen nueva reinicia el reloj.
    if (imageTimerId !== null) clearTimeout(imageTimerId);
    imageTimerId = setTimeout(() => { imageTimerId = null; removeOverlayImage(); }, budgets.imageScreenS * 1000);
  }
}
let imageTimerId = null;

async function runTool() {
  const call = turn.pendingCall;
  if (!call) return;
  if (autoCutTimerId !== null) { clearTimeout(autoCutTimerId); autoCutTimerId = null; }
  if (graceTimerId !== null) { clearTimeout(graceTimerId); graceTimerId = null; }
  autoCutArmed = false;
  ui.herramienta.textContent = `Llamando ${call.name}(${toolArgSummary(call.arguments)})…`;
  pushOverlayState("thinking", currentWords());
  toolTimeoutId = after(toolTimeoutS(call.name), () => turnDispatch("timeout"));
  toolAbort = new AbortController();
  // I1 (revisión de conversación por botón): el turno nace síncrono con el
  // `response.created` y su POST …/turnos puede seguir en vuelo cuando el modelo ya
  // pidió una herramienta — `turnId` todavía es null. Sin esperarlo, la URL salía
  // /estudio/turnos/null/herramienta: 422 → tool_failed → turno cerrado como error y
  // muteado justo después de la frase puente ("dame un segundo que busco"), o sea aire
  // muerto. Se espera al mismo POST que esperan los cierres.
  const pending = turnCreate;
  const epoch = turnEpoch;
  const id = await turnIdFor(turnId, pending);
  // Época superada PRIMERO y sin tocar nada: si mientras se esperaba el id hubo un
  // corte y una conversación nueva, `toolAbort`/`toolTimeoutId` ya son del turno que
  // manda ahora — limpiarlos acá lo cerraría como error y lo mutearía (aire muerto).
  if (epoch !== turnEpoch) return;
  if (toolAbort === null) return; // Silenciar/corte ganó la carrera: ya se limpió todo.
  if (id === null) {
    // Sin fila del turno no hay dónde registrar la llamada (y el servidor la rechazaría
    // igual): se corta la herramienta en vez de mandar una URL inválida. El error de
    // creación ya se avisó al abrir el turno.
    toolAbort = null;
    if (toolTimeoutId !== null) { clearTimeout(toolTimeoutId); toolTimeoutId = null; }
    say("No se pudo registrar el turno: la herramienta no se llamó.");
    turnDispatch("tool_failed");
    return;
  }
  try {
    const body = await api(
      `/estudio/turnos/${id}/herramienta`,
      { call_id: call.call_id, name: call.name, arguments: call.arguments },
      { signal: toolAbort.signal },
    );
    toolAbort = null;
    if (toolTimeoutId !== null) { clearTimeout(toolTimeoutId); toolTimeoutId = null; }
    lastToolResult = body;
    if (!body.error) addToolCost(call.name);
    drawToolResult(call, body);
    turnDispatch("tool_done");
  } catch (error) {
    toolAbort = null;
    if (toolTimeoutId !== null) { clearTimeout(toolTimeoutId); toolTimeoutId = null; }
    if (error.name === "AbortError") return;
    turnDispatch("tool_failed");
  }
}

function rejectToolCall(call, message) {
  if (!session) return;
  session.send({
    type: "conversation.item.create",
    item: { type: "function_call_output", call_id: call.call_id, output: JSON.stringify({ error: message }) },
  });
  rejectedCalls += 1;
  if (rejectedCalls >= MAX_TOOL_REJECTIONS) {
    ui.herramienta.textContent = "el modelo insistió con herramientas";
    turnDispatch("timeout");
  } else {
    session.send({ type: "response.create" });
    ui.herramienta.textContent = `${call.name} · ${message}`;
  }
}

function handleFunctionCall(item) {
  if (!turn || !item || item.type !== "function_call" || !item.call_id) return;
  if (item.call_id === lastSeenCallId) return;
  lastSeenCallId = item.call_id;
  // Señal de vida: el modelo respondió con algo, aunque termine siendo una llamada
  // rechazada más abajo (tope, nombre desconocido) — el watchdog de respuesta ya no
  // tiene sentido.
  if (responseWatchdogId !== null) { clearTimeout(responseWatchdogId); responseWatchdogId = null; }
  const call = { call_id: item.call_id, name: item.name, arguments: item.arguments };
  // Escucha continua §2: ya no es "una por turno" — hasta tool_max_per_response por
  // RESPUESTA (el reductor no distingue turno/respuesta, así que se cuenta igual por
  // turno: un turno auto es una sola respuesta más sus reintentos de herramienta).
  const cap = budgets ? budgets.toolMaxPerResponse : 1;
  if (toolCallsThisTurn >= cap) { rejectToolCall(call, `tope de ${cap} herramientas por respuesta`); return; }
  if (!Object.hasOwn(TOOL_TIMEOUT_DATASET_KEY, call.name)) { rejectToolCall(call, "herramienta desconocida"); return; }
  turnDispatch("tool_call", { call });
  if (turn && turn.state === TURN_STATES.TOOL) toolCallsThisTurn += 1;
}

// Un `error` de OpenAI, venga de la sesión que oye o de la que habla. La mayoría son
// avisos; `session_expired` no: es OpenAI cerrando la sesión a los 60 minutos (I1), y
// eso es una caída — el par se reconecta solo, como con cualquier otra.
function handleOpenAIError(event) {
  const error = (event && event.error) || {};
  say(error.message ? error.message : "error de OpenAI");
  if (error.code === "session_expired" && notifyDrop) notifyDrop("failed");
}

// Los eventos de la sesión que OYE (escucha barata, spec §4). Es la única que recibe
// audio, así que las transcripciones del programa llegan por acá.
function onTranscriptionEvent(event) {
  switch (event.type) {
    case "conversation.item.input_audio_transcription.completed": {
      // M1: mientras el par se está abriendo (o ya se cayó) no hay sesión de voz a la
      // que mandarle la frase — abrir un turno acá daría uno que nace mudo y muere
      // por watchdog. La frase se ignora: son milisegundos de la apertura.
      if (!session) break;
      const text = event.transcript || "";
      // Alucinación del transcriptor (silencio o ruido): "dori dori dori" sin que
      // nadie hable — ni se registra ni le llega a DORI.
      if (onlyWakeWords(text, wakeVariants)) break;
      // Conversación por botón (spec §2): `triggered` ya no abre nada — es solo el
      // resaltado de "Dori" en la transcripción de la consola.
      const { triggered } = detect(text, wakeVariants);
      // El reductor decide qué hacer con la frase: registrarla siempre, y reenviarla
      // escrita a la sesión de voz SOLO fuera de la conversación (adentro la voz oye
      // el mismo audio y se le duplicaría).
      programDispatch("transcript", { text, triggered, tS: connectedSeconds() });
      break;
    }
    case "error": handleOpenAIError(event); break;
    default: break;
  }
}

// Los eventos de la sesión que HABLA: todo lo demás (respuestas, audio, herramientas).
function onVoiceEvent(event) {
  switch (event.type) {
    case "conversation.item.input_audio_transcription.completed": {
      // La sesión de VOZ transcribiendo lo que oye durante la conversación: es la
      // pregunta del turno (spec §2). No se registra en `transcripciones` — de eso se
      // encarga la sesión barata, que oye lo mismo; acá duplicaría cada frase.
      const asked = event.transcript || "";
      if (!asked.trim()) break;
      // Si el turno vivo todavía no tiene pregunta, esta es la suya (llegó tarde). Si
      // ya la tiene, alguien volvió a hablar: es la del turno que viene.
      if (turn && !question) { question = asked; drawTurn(); break; }
      // M4: sin turno vivo, si el último se acaba de cerrar SIN pregunta, esto es su
      // cola — ya no hay dónde ponerla (el /cierre salió) y colgarla del turno
      // siguiente sería registrar la pregunta equivocada. Se descarta.
      if (
        !turn
        && lastTurnClosedAt !== null
        && !lastClosedTurnHadQuestion
        && performance.now() - lastTurnClosedAt <= LATE_QUESTION_GRACE_MS
      ) {
        break;
      }
      pendingVoiceQuestion = { text: asked, at: performance.now() };
      break;
    }
    case "session.updated":
      // I2: la sesión tal cual quedó DESPUÉS de nuestro update. Se registra en la
      // consola del navegador para poder comprobar en la prueba real del estudio que
      // la transcripción de entrada y la voz siguen ahí (si OpenAI reemplazara el
      // bloque en vez de fusionarlo, se vería acá antes de que se note al aire).
      console.info("session.updated", event.session && event.session.audio);
      break;
    case "input_audio_buffer.speech_started":
      // Alguien está hablando: la conversación sigue viva (spec §2, cierre por silencio).
      if (program.state === PROGRAM_STATES.CONVERSING) armConversationSilence();
      break;
    case "response.created":
      // M3: cualquier respuesta —la primera del turno o la vuelta después de una
      // herramienta— es señal de que la conversación está viva. Antes solo rearmaba el
      // reloj la que abría turno, así que una búsqueda larga podía dejar que el cierre
      // por silencio saltara con DORI hablando.
      if (program.state === PROGRAM_STATES.CONVERSING) armConversationSilence();
      // Dentro de una conversación, las respuestas las crea OpenAI (VAD): un
      // response.created sin turno vivo ES el turno nuevo (spec §2).
      if (!turn) {
        // Regla 1 de aire: fuera de una conversación abierta, nada de lo que llegue
        // puede hacer hablar a DORI. Una respuesta rezagada (la que el VAD alcanzó a
        // crear justo antes del corte) se calla acá mismo.
        if (program.state !== PROGRAM_STATES.CONVERSING) {
          if (session) {
            session.send({ type: "response.cancel" });
            session.send({ type: "output_audio_buffer.clear" });
          }
          ui.voz.muted = true;
          break;
        }
        openAutoTurn();
        pushOverlayState("thinking", []);
        break;
      }
      // Vuelve a des-mutear después de un Silenciar a mitad de frase (spec §2): "el
      // audio element solo se silencia durante un silenciado". Cubre el
      // response.created de la segunda respuesta tras una herramienta.
      //
      // Ronda 2, Critical 1: sin esta guarda, un response.created que llega justo en
      // la ventana en que Silenciar ya mutó de verdad (mute síncrono, ver CANCEL_CLOSE
      // en turn.js) pero el cierre asíncrono del turno todavía no terminó deshacía el
      // propio Silenciar: el operador apretaba el botón y DORI seguía sonando.
      if (turn.state === TURN_STATES.DONE) break;
      ui.voz.muted = false;
      break;
    case "output_audio_buffer.started": {
      // M3: DORI sonando también cuenta como conversación viva — una respuesta de 12 s
      // no puede acercar el cierre por silencio.
      if (program.state === PROGRAM_STATES.CONVERSING) armConversationSilence();
      if (!turn) break;
      const firstTime = turn.firstAudioAt === null;
      if (graceTimerId !== null) { clearTimeout(graceTimerId); graceTimerId = null; }
      // Señal de vida: ya hay audio sonando — el watchdog de respuesta ya no tiene sentido.
      if (responseWatchdogId !== null) { clearTimeout(responseWatchdogId); responseWatchdogId = null; }
      setMicEnabled(false);
      turnDispatch("audio_started");
      if (firstTime && turnCreatedAt !== null && turn.firstAudioAt !== null) {
        const ms = Math.round(turn.firstAudioAt - turnCreatedAt);
        ui.latencias.textContent = `Fin de la frase → primer audio: ${ms} ms${budgets && ms > budgets.firstAudioMs ? " ⚠" : ""} · ${corteBudgetText()}`;
      }
      if (turn.state === TURN_STATES.SPEAKING) {
        if (postToolWatchdogId !== null) { clearTimeout(postToolWatchdogId); postToolWatchdogId = null; }
        if (!autoCutArmed) {
          autoCutArmed = true;
          autoCutTimerId = after(budgets.responseMaxS, () => { autoCutTimerId = null; turnDispatch("timeout"); });
        }
        startSubtitleSegment();
      }
      break;
    }
    case "output_audio_buffer.stopped": endSubtitleSegment(); turnDispatch("audio_stopped"); break;
    case "output_audio_buffer.cleared":
      // OpenAI vació el buffer de salida por su cuenta (no fue Silenciar: ese cierra
      // el turno síncrono antes de que llegue este evento). Sin esto el turno quedaba
      // abierto hasta el corte automático de 12 s y el operador no veía por qué se
      // cortó la voz.
      if (turn && turn.state !== TURN_STATES.DONE) {
        say("OpenAI cortó el audio de DORI antes de terminar (buffer de salida vaciado)");
        endSubtitleSegment();
        turnDispatch("audio_stopped");
      }
      break;
    case "response.done": {
      const item = ((event.response && event.response.output) || []).find((o) => o.type === "function_call");
      if (item) { handleFunctionCall(item); break; }
      const status = event.response && event.response.status;
      if (status && status !== "completed") {
        const details = (event.response && event.response.status_details) || {};
        const why = details.reason || (details.error && details.error.message) || details.type || status;
        say(`La respuesta de DORI no terminó: ${status} (${why})`);
      }
      if (turn && turn.firstAudioAt === null) {
        graceTimerId = after(budgets.responseMaxS, () => { graceTimerId = null; turnDispatch("audio_stopped"); });
      }
      break;
    }
    case "response.output_item.done":
      if (event.item && event.item.type === "function_call") handleFunctionCall(event.item);
      break;
    case "response.output_audio_transcript.delta":
      // Ronda 2, Important 8: sin esta guarda, un delta rezagado que llega DESPUÉS de
      // un response.cancel (Silenciar, o el corte automático) reabría "speaking" en el
      // overlay con la frase vieja — turn ya es null en ese momento (turnDispatch("cut")
      // lo cerró síncrono), pero nada acá lo chequeaba.
      if (!turn) break;
      answer += event.delta || "";
      // Al overlay no va directo: sale al ritmo de la voz (paceSubtitles). Si el texto
      // llega tarde respecto del audio, este tic lo pinta apenas llega.
      paceSubtitles();
      drawTurn();
      break;
    case "response.output_audio_transcript.done":
      if (!turn) break;
      answer = event.transcript || answer;
      drawTurn();
      break;
    case "error": handleOpenAIError(event); break;
    default: break;
  }
}

// ---- botones y atajos -----------------------------------------------------------------
ui.iniciar.addEventListener("click", () => {
  say(avisoBase);
  if (!budgets) { sayBlocking("Faltan presupuestos de latencia: no se puede iniciar."); return; }
  activateDevices()
    .then(() => programDispatch("start"))
    .catch(() => {});
});

ui.retomar.addEventListener("click", () => {
  say(avisoBase);
  if (!budgets || programId == null) return;
  resumable = false; // un solo intento; si falla, recargar la página lo vuelve a ofrecer.
  activateDevices()
    .then(async () => {
      // Ronda 2: calls_url/model ya vienen del servidor (data-calls-url/data-model,
      // ver declaración de `callsUrl`/`model` arriba) — sin eso, no hay forma de
      // conectar (sería un servidor mal configurado, no "recargar la página").
      if (!model || !callsUrl) {
        sayBlocking("No se puede retomar: falta configuración del servidor.");
        // Ronda 2 (minor): sin esto, el botón Retomar se quedaba visible (el último
        // draw() fue al cargar la página, con resumable todavía en true) aunque ya
        // no sirviera para nada — resumable ya es false acá arriba.
        //
        // Ronda 2 (finding 5): mismo estado STOPPED que las otras dos fallas de
        // Retomar de acá abajo — sin esto, el programa se quedaba "apagado" y
        // Detener se ocultaba igual (la cláusula off&&!resumable de drawProgram),
        // aunque `programId` siga apuntando a un programa activo en el servidor que
        // nadie cerró (Retomar nunca llegó a intentar conectar nada).
        program = { ...program, state: PROGRAM_STATES.STOPPED };
        drawProgram();
        return;
      }
      startCostTracking();
      program = { ...program, state: PROGRAM_STATES.CONNECTING };
      drawProgram();
      try {
        const body = await api(`/estudio/programas/${programId}/clave`);
        secrets = readSecrets(body);
        // Refresco defensivo: /clave devuelve calls_url/model también (mismo
        // contrato que /estudio/programas), por si el valor servido en la página
        // quedó desactualizado.
        if (body.calls_url) callsUrl = body.calls_url;
        if (body.model) model = body.model;
        if (!secrets) throw new Error(MISSING_SECRETS_MESSAGE);
      } catch (error) {
        say(error.message);
        program = { ...program, state: PROGRAM_STATES.STOPPED };
        drawProgram();
        return;
      }
      const opened = await openRealtimeSession();
      if (!opened) {
        program = { ...program, state: PROGRAM_STATES.STOPPED };
        drawProgram();
        return;
      }
      markConnected();
      programDispatch("connected");
    })
    .catch(() => {});
});

ui.detener.addEventListener("click", () => {
  // Minor 6: ver doStopLeftoverProgram — en "detenido" el reductor ya no tiene nada que
  // hacer, pero el botón sigue sirviendo para cerrar un programa que quedó activo del
  // lado del servidor.
  if (program.state === PROGRAM_STATES.STOPPED) { doStopLeftoverProgram(); return; }
  programDispatch("stop");
});

function silenciar() { programDispatch("silence"); }
ui.silenciar.addEventListener("click", silenciar);

// Hablar abre la conversación; el mismo botón, ya como "Terminar", la cierra (spec §4).
if (ui.hablar) {
  ui.hablar.addEventListener("click", () => {
    if (program.state === PROGRAM_STATES.CONVERSING) programDispatch("cut");
    else programDispatch("talk");
  });
}

function removeOverlayImage() {
  const id = currentOverlayImageId;
  if (!id) return;
  if (imageTimerId !== null) { clearTimeout(imageTimerId); imageTimerId = null; }
  api(`/estudio/imagenes/${id}/quitar`)
    .then((body) => { currentOverlayImageId = body.imagen_id; refreshOverlayImage(); })
    .catch((error) => say(error.message));
}
ui.quitar.addEventListener("click", removeOverlayImage);

document.addEventListener("keydown", (event) => {
  // Regla 3 de aire (kill switch): tiene que funcionar aunque el foco esté en un
  // campo (un select de audio, por ejemplo) — por eso no hay ninguna guarda de
  // foco acá (ronda 2, minor: la de INPUT/SELECT/TEXTAREA que había era resto muerto
  // de la etapa 1, donde otros atajos —Enter, Espacio— sí la necesitaban).
  if (event.key === "Escape") { event.preventDefault(); silenciar(); }
});

if (ui.tema) {
  ui.tema.addEventListener("change", () => {
    currentTheme = ui.tema.value;
    ui.overlay.src = `/overlay?tema=${encodeURIComponent(currentTheme)}&poll=0`;
    pushOverlayState(lastPushedState, lastPushedWords);
  });
}
if (ui.overlay) {
  // El iframe recarga entero al cambiar de tema (nuevo `src`): su script vuelve a
  // arrancar en "idle" hasta que le llegue el primer postMessage — reenviar el
  // último estado conocido apenas termina de cargar evita ese parpadeo.
  ui.overlay.addEventListener("load", () => pushOverlayState(lastPushedState, lastPushedWords));
}

// ---- escena: cajón lateral y pantalla completa ---------------------------------------
// Nada de esto toca el programa ni el turno: es puro estado de pantalla. El cajón
// arranca siempre cerrado y no recuerda nada entre cargas (pedido del usuario,
// 2026-09-24: la constelación tiene que verse entera; el panel se abre a mano), y
// pantalla completa esconde barra y cajón hasta que alguien mueva el mouse. No se usa la Fullscreen API a propósito: ahí Chrome se come el
// Escape y Escape es el kill switch (regla 3 de aire) — para tapar el navegador, F11.
const PEEK_MS = 3000;
if (ui.panel && ui.panelToggle) {
  let panelOpen = false;
  const drawPanel = () => {
    ui.panel.hidden = !panelOpen;
    ui.panelToggle.setAttribute("aria-expanded", panelOpen ? "true" : "false");
  };
  drawPanel();
  ui.panelToggle.addEventListener("click", () => {
    panelOpen = !panelOpen;
    drawPanel();
  });
}
if (ui.pantallaCompleta && document.body) {
  const body = document.body;
  let peekTimerId = null;
  const clearPeek = () => {
    if (peekTimerId !== null) { clearTimeout(peekTimerId); peekTimerId = null; }
    body.classList.remove("peek");
  };
  ui.pantallaCompleta.addEventListener("click", () => {
    const full = body.classList.toggle("escena-full");
    ui.pantallaCompleta.textContent = full ? "Salir de pantalla completa" : "Pantalla completa";
    ui.pantallaCompleta.setAttribute("aria-pressed", full ? "true" : "false");
    clearPeek();
  });
  document.addEventListener("mousemove", () => {
    if (!body.classList.contains("escena-full")) return;
    body.classList.add("peek");
    if (peekTimerId !== null) clearTimeout(peekTimerId);
    peekTimerId = setTimeout(() => { peekTimerId = null; body.classList.remove("peek"); }, PEEK_MS);
  });
}

// ---- audio ---------------------------------------------------------------------------
export function clockLine(date) {
  const day = new Intl.DateTimeFormat("es", { weekday: "long", day: "numeric", month: "long", year: "numeric" }).format(date);
  const time = new Intl.DateTimeFormat("es", { hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
  return `Hora y fecha actuales del estudio: ${time} del ${day}. Si te preguntan la hora o el día, este es el dato.`;
}
// El audio de DORI que llega por WebRTC: se reproduce explícitamente (si el navegador
// lo bloquea, el operador lo ve en vez de un silencio sin explicación) y se mide su
// nivel aparte del micrófono, para distinguir "no llegó audio" de "llegó y no suena".
let stopOutMeter = null;
function attachVoice(stream) {
  if (stopOutMeter) { stopOutMeter(); stopOutMeter = null; }
  stopOutMeter = levelMeter(stream, (level) => { ui.nivelSalida.style.width = `${Math.round(level * 100)}%`; });
  const playing = ui.voz.play();
  if (playing && typeof playing.catch === "function") {
    playing.catch((error) => say(`El navegador bloqueó el audio de DORI (${error.name}): hacé clic en la página y volvé a Iniciar`));
  }
}
async function setOutput(sinkId) {
  try {
    const ok = await attachOutput(ui.voz, sinkId);
    ui.salida.setAttribute("aria-invalid", ok ? "false" : "true");
    if (!ok) say("La salida elegida no se pudo asignar: DORI sonaría por el dispositivo por defecto");
  } catch (error) {
    ui.salida.setAttribute("aria-invalid", "true");
    say(`La salida elegida no se pudo asignar: ${error.message}`);
  }
}
async function fillDevices() {
  const { inputs, outputs } = await listDevices();
  const fill = (select, list, remembered) => {
    select.replaceChildren(...list.map((d) => Object.assign(document.createElement("option"), { value: d.deviceId, textContent: d.label })));
    if (remembered && list.some((d) => d.deviceId === remembered)) select.value = remembered;
  };
  fill(ui.entrada, inputs, recall("entrada"));
  fill(ui.salida, outputs, recall("salida"));
  await setOutput(ui.salida.value);
}
let devicesActivated = false;
async function activateDevices() {
  if (devicesActivated) return;
  try {
    await fillDevices();
    devicesActivated = true;
  } catch (error) {
    const message = `Sin acceso al micrófono: ${error.message}`;
    say(message);
    throw new Error(message);
  }
}
ui.activarAudio.addEventListener("click", () => { activateDevices().catch(() => {}); });
ui.entrada.addEventListener("change", () => remember("entrada", ui.entrada.value));
ui.salida.addEventListener("change", async () => { remember("salida", ui.salida.value); await setOutput(ui.salida.value); });
ui.probar.addEventListener("click", () => {
  const context = new AudioContext();
  const osc = context.createOscillator(); const gain = context.createGain(); gain.gain.value = 0.2;
  const dest = context.createMediaStreamDestination();
  osc.connect(gain).connect(dest);
  const probe = new Audio(); probe.srcObject = dest.stream;
  attachOutput(probe, ui.salida.value).catch(() => {}).finally(() => {
    probe.play().catch(() => {});
    osc.start();
    setTimeout(() => { osc.stop(); context.close(); }, 1000);
  });
});
// ---- arranque -------------------------------------------------------------------------
if (root.dataset.configured === "si" && budgets === null) {
  sayBlocking("Faltan presupuestos de latencia en el servidor: no se puede operar con seguridad.");
}
resetLatencias();
draw();
if (root.dataset.configured === "si") fetchInitialOverlayState().then(draw);
