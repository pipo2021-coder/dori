// Arnés para correr `estudio.js` REAL bajo node. No es un test: lo cargan los
// *.test.js que necesitan el glue entero (DOM + red + WebRTC + relojes), no solo los
// reductores puros (program.js/turn.js/wake.js ya tienen sus tests aislados).
//
// Por qué existe: los bugs que importan del estudio viven en las CARRERAS entre el
// reductor síncrono y los `await` del glue —Silenciar mientras el POST de creación del
// turno está en vuelo, por ejemplo— y ahí un test del reductor no ve nada: el reductor
// hace lo correcto, el problema es lo que pasa cuando el await resuelve. Las rondas
// anteriores de revisión armaron arneses parecidos a mano y los tiraron; este queda
// commiteado para que la próxima regresión la agarre `node --test`.
//
// Todo lo que estudio.js toca del navegador está acá: nada de jsdom (el overlay y el
// resto del portal no traen dependencias externas, esto tampoco). Los dobles son
// mínimos a propósito — solo lo que el módulo llama de verdad.

export const CALLS_URL = "https://openai.test/v1/realtime/calls";
const MODULE_URL = new URL("../../dori_portal/static/estudio/estudio.js", import.meta.url).href;

// Ids reales de templates/estudio.html: si la plantilla suma uno, se agrega acá.
const ELEMENT_IDS = [
  "estudio", "estado", "aviso", "aviso-bloqueante", "iniciar", "retomar", "detener",
  "silenciar", "hablar", "latencias", "respuesta", "palabras",
  "entrada", "salida", "nivel", "nivel-salida", "probar", "voz", "activar-audio", "herramienta",
  "imagen-panel", "miniatura", "quitar", "pantalla", "turnos", "tema", "overlay",
  // La escena: el cajón lateral y sus dos botones de la barra.
  "panel-lateral", "panel-toggle", "pantalla-completa",
];

const DEFAULT_DATASET = {
  configured: "si",
  csrf: "csrf-de-prueba",
  programId: "",
  callsUrl: "",
  model: "",
  wakeVariants: "dori,dory,doris",
  budgetFirstAudio: "900",
  budgetCut: "200",
  responseMaxS: "12",
  turnTimeoutS: "60",
  maxWords: "40",
  toolTimeoutSearch: "20",
  toolTimeoutWeather: "8",
  toolTimeoutImage: "30",
  toolWatchdogMarginS: "3",
  reconnectMax: "3",
  toolMaxPerResponse: "3",
  costMaxProgramUsd: "12",
  costListenMinUsd: "0.003",
  costResponseUsd: "0.02",
  costSearchUsd: "0.02",
  costImageUsd: "0.04",
  // Conversación por botón (spec §5).
  conversationTimeoutS: "90",
  imageScreenS: "45",
  subtitlesCps: "15",
  costAudioMinUsd: "0.06",
  // I2: el navegador repite estos dos en cada session.update.
  transcribeModel: "gpt-4o-mini-transcribe",
  voice: "marin",
};

class FakeElement {
  constructor(id = "") {
    this.id = id;
    this.dataset = {};
    this.textContent = "";
    this.className = "";
    this.style = {};
    this.hidden = false;
    this.disabled = false;
    this.value = "";
    this.muted = false;
    this.src = "";
    this.srcObject = null;
    this.children = [];
    this.attributes = {};
    this.contentWindow = null; // el iframe del overlay: sin ventana, no hay postMessage.
    this.listeners = new Map();
    const classes = new Set();
    this.classList = {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      contains: (name) => classes.has(name),
      toggle: (name, force) => {
        const on = force === undefined ? !classes.has(name) : !!force;
        if (on) classes.add(name);
        else classes.delete(name);
        return on;
      },
    };
  }

  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }

  dispatch(type, event = {}) {
    for (const handler of this.listeners.get(type) || []) {
      handler({ preventDefault() {}, ...event });
    }
  }

  setAttribute(name, value) { this.attributes[name] = value; }
  getAttribute(name) { return this.attributes[name]; }
  prepend(node) { this.children.unshift(node); }
  appendChild(node) { this.children.push(node); }
  replaceChildren(...nodes) { this.children = nodes; }
  removeChild(node) {
    const index = this.children.indexOf(node);
    if (index >= 0) this.children.splice(index, 1);
  }
  get lastChild() { return this.children[this.children.length - 1] ?? null; }
}

class FakeDataChannel {
  constructor() {
    this.readyState = "open";
    this.sent = [];
    this.listeners = new Map();
  }
  addEventListener(type, handler) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(handler);
  }
  emit(type, event) { for (const handler of this.listeners.get(type) || []) handler(event); }
  send(data) { this.sent.push(JSON.parse(data)); }
  // Como el canal real: cerrarlo avisa. realtime.js distingue su propio cierre del que
  // manda OpenAI cuando la sesión vence a los 60 minutos (I1).
  close() {
    if (this.readyState === "closed") return;
    this.readyState = "closed";
    this.emit("close", {});
  }
}

// Se abre sola apenas alguien escucha "open": realtime.js registra el listener de forma
// síncrona, justo después de createDataChannel(), así que un setTimeout(0) llega después.
//
// Escucha barata: un programa abre DOS conexiones (la de voz, recvonly, y la de
// transcripción, con el micrófono). Se guardan todas en `state.peers`, en orden de
// creación, y cada una recuerda si le agregaron una pista de micrófono o un
// transceiver recvonly — es lo que distingue una de la otra en los tests.
function fakePeerConnectionClass(state) {
  return class FakeRTCPeerConnection {
    constructor() {
      this.connectionState = "new";
      this.listeners = new Map();
      this.tracks = [];
      this.transceivers = [];
      this.url = null; // la URL del handshake: la de transcripción va sin ?model=.
      state.peers.push(this);
      state.peer = this;
    }
    addEventListener(type, handler) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(handler);
    }
    createDataChannel() {
      this.channel = new FakeDataChannel();
      state.channel = this.channel;
      // `holdChannelOpen` (índices de conexión) deja el canal negociando hasta que el
      // test llame a `peer.openChannel()`: es la ventana en la que una conexión ya
      // está viva y la otra todavía no (C1).
      if (state.holdOpen.has(state.peers.indexOf(this))) {
        this.openChannel = () => this.channel.emit("open", {});
      } else {
        setTimeout(() => this.channel.emit("open", {}), 0);
      }
      return this.channel;
    }
    addTrack(track) { this.tracks.push(track); }
    // Conversación por botón (spec §2): la sesión de voz negocia un transceiver
    // `sendrecv` SIN pista y el estudio le mete el micrófono en caliente con
    // `sender.replaceTrack`. El doble recuerda cada pista que le pasaron (incluido el
    // null inicial y el null del corte): es lo que los tests miran.
    addTransceiver(kind, init) {
      const sender = {
        track: null,
        replaced: [],
        replaceTrack(track) {
          sender.track = track;
          sender.replaced.push(track);
          return Promise.resolve();
        },
      };
      const transceiver = { kind, ...init, sender };
      this.transceivers.push(transceiver);
      return transceiver;
    }
    async createOffer() { return { type: "offer", sdp: "v=0 offer" }; }
    async setLocalDescription() {}
    async setRemoteDescription() {}
    close() { this.connectionState = "closed"; }
    /** Una caída real de WebRTC, como la ve estudio.js. */
    drop(next = "disconnected") {
      this.connectionState = next;
      for (const handler of this.listeners.get("connectionstatechange") || []) handler({});
    }
  };
}

let lastMicTrack = null;
let lastVoiceMicTrack = null;
// Conversación por botón (spec §2, "Micrófono"): un solo getUserMedia y un clon para la
// sesión de voz. El clon es una pista aparte —half-duplex tiene que apagar las dos— y
// nadie lo cierra por su cuenta: el test comprueba que el estudio lo detenga.
function fakeTrack(label) {
  const track = {
    label, kind: "audio", enabled: true, stopped: false,
    stop() { track.stopped = true; },
    clone() {
      lastVoiceMicTrack = fakeTrack(`${label}-clon`);
      return lastVoiceMicTrack;
    },
  };
  return track;
}
function fakeStream() {
  const track = fakeTrack("mic");
  lastMicTrack = track;
  return { getTracks: () => [track], getAudioTracks: () => [track] };
}

/**
 * Las dos claves efímeras que devuelven POST /estudio/programas y …/clave desde
 * escucha barata (spec §3): una por sesión, más las constantes de despliegue.
 */
export function sessionKeys() {
  return {
    voice: { client_secret: "ek_voz_de_prueba", expires_at: 0 },
    transcription: { client_secret: "ek_oido_de_prueba", expires_at: 0 },
    calls_url: CALLS_URL,
    model: "gpt-realtime-de-prueba",
  };
}

/** Un cuerpo de error para `onRequest`: la ruta responde con ese estado y ese JSON. */
export function httpError(status, body = {}) {
  return { __httpError: true, status, body };
}

/**
 * Carga una instancia fresca de estudio.js con todo el navegador simulado.
 *
 * `onRequest(path, body)` puede devolver el cuerpo de la respuesta, una promesa (para
 * dejar un pedido EN VUELO todo lo que el test quiera: es la ventana donde viven las
 * carreras), `httpError(...)`, o `undefined` para caer al comportamiento por omisión.
 */
export async function loadEstudio({ dataset = {}, onRequest, holdChannelOpen = [] } = {}) {
  const elements = new Map(ELEMENT_IDS.map((id) => [id, new FakeElement(id)]));
  const root = elements.get("estudio");
  Object.assign(root.dataset, DEFAULT_DATASET, dataset);
  elements.get("tema").value = "noche";

  const documentListeners = new Map();
  const calls = [];
  const rtc = { peer: null, channel: null, peers: [], holdOpen: new Set(holdChannelOpen) };
  let nextTurnId = 1;

  function defaultResponse(path) {
    if (path === "/overlay/estado") {
      return { state: "idle", words: [], theme: "noche", imagen_id: null };
    }
    if (path === "/estudio/programas") {
      return { program_id: 1, ...sessionKeys() };
    }
    if (path.endsWith("/clave")) {
      return sessionKeys();
    }
    if (path.endsWith("/turnos")) return { turn_id: nextTurnId++ };
    return {};
  }

  async function fakeFetch(url, options = {}) {
    const path = String(url);
    // El handshake con OpenAI: devuelve SDP como texto, no JSON. La URL queda anotada
    // en la conexión que lo pidió (la última creada: connect() es secuencial), para
    // poder comprobar que la sesión de transcripción va SIN ?model=.
    if (path.startsWith(CALLS_URL)) {
      const peer = rtc.peers[rtc.peers.length - 1];
      if (peer) peer.url = path;
      return { ok: true, status: 200, async text() { return "v=0 answer"; } };
    }
    let body = null;
    if (options.body) { try { body = JSON.parse(options.body); } catch { body = options.body; } }
    calls.push({ path, body });
    let result = onRequest ? onRequest(path, body) : undefined;
    if (result === undefined) result = defaultResponse(path);
    const resolved = await result;
    if (resolved && resolved.__httpError) {
      return {
        ok: false,
        status: resolved.status,
        async json() { return resolved.body; },
      };
    }
    return { ok: true, status: 200, async json() { return resolved; } };
  }

  // Relojes: se envuelven los globales para (a) que ningún temporizador del módulo
  // mantenga vivo al proceso cuando el test termina (unref) y (b) poder limpiarlos
  // todos en cleanup(). Se delega en los originales, no se falsea el tiempo.
  const original = {
    setTimeout: globalThis.setTimeout,
    setInterval: globalThis.setInterval,
    clearTimeout: globalThis.clearTimeout,
    clearInterval: globalThis.clearInterval,
  };
  // `navigator` (y en algunas versiones de node, `window`) es un getter de solo
  // lectura en globalThis: se define con defineProperty y se repone el descriptor
  // original —o se borra, si no existía— en cleanup().
  const descriptors = new Map();
  const define = (name, value) => {
    if (!descriptors.has(name)) {
      descriptors.set(name, Object.getOwnPropertyDescriptor(globalThis, name) ?? null);
    }
    Object.defineProperty(globalThis, name, { value, writable: true, configurable: true });
  };
  // Reloj de `performance.now()` que el test puede adelantar (`advanceClock`): el costo
  // de la conversación se mide en minutos y ningún test va a esperar dos de verdad. Los
  // setTimeout siguen corriendo con el reloj real.
  let clockOffsetMs = 0;
  const realPerformance = globalThis.performance;
  define("performance", { now: () => realPerformance.now() + clockOffsetMs });
  const pendingTimeouts = new Set();
  const pendingIntervals = new Set();
  const track = (set, handle) => {
    set.add(handle);
    if (handle && typeof handle.unref === "function") handle.unref();
    return handle;
  };

  define("setTimeout", (fn, ms, ...rest) =>
    track(pendingTimeouts, original.setTimeout(fn, ms, ...rest)));
  define("setInterval", (fn, ms, ...rest) =>
    track(pendingIntervals, original.setInterval(fn, ms, ...rest)));
  define("clearTimeout", (handle) => { pendingTimeouts.delete(handle); original.clearTimeout(handle); });
  define("clearInterval", (handle) => { pendingIntervals.delete(handle); original.clearInterval(handle); });

  // `document.body` existe de verdad: la escena le pone y le saca clases (escena-full,
  // peek) para el modo pantalla completa.
  const body = new FakeElement("body");
  define("document", {
    body,
    getElementById: (id) => elements.get(id) ?? null,
    createElement: () => new FakeElement(),
    addEventListener: (type, handler) => {
      if (!documentListeners.has(type)) documentListeners.set(type, []);
      documentListeners.get(type).push(handler);
    },
  });
  define("window", { location: { origin: "https://dori.test" } });
  define("navigator", {
    mediaDevices: {
      async getUserMedia() { return fakeStream(); },
      async enumerateDevices() {
        return [
          { kind: "audioinput", deviceId: "mic-1", label: "Mix-minus" },
          { kind: "audiooutput", deviceId: "out-1", label: "Canal DORI" },
        ];
      },
    },
  });
  define("fetch", fakeFetch);
  // audio.js recuerda los dispositivos elegidos acá. Sin este doble, node avisa por su
  // localStorage experimental y audio.js se come el error en silencio (try/catch): un
  // stub de dos métodos deja la salida del test limpia y el camino real ejercitado.
  const storage = new Map();
  define("localStorage", {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)),
  });
  define("AudioContext", class {
    createAnalyser() { return { fftSize: 512, getByteTimeDomainData() {} }; }
    createMediaStreamSource() { return { connect() {} }; }
    close() {}
  });
  define("RTCPeerConnection", fakePeerConnectionClass(rtc));

  // Query distinta en cada carga: node cachea los módulos por URL y cada test necesita
  // su propio estado de módulo (program, turn, epochs…). Los imports internos de
  // estudio.js (program.js, turn.js, wake.js) se comparten: son puros.
  await import(`${MODULE_URL}?instancia=${loadEstudio.counter++}`);

  // Un turno del bucle de eventos con el reloj REAL (no el envuelto): deja resolver las
  // promesas encadenadas del módulo antes de mirar el resultado.
  const settle = async (rondas = 6) => {
    for (let i = 0; i < rondas; i++) {
      await new Promise((resolve) => original.setTimeout(resolve, 0));
    }
  };

  // Las dos sesiones del par vivo: la de voz es la que negoció un transceiver
  // recvonly; la de transcripción, la que lleva la pista del micrófono. Se busca
  // desde el final para que, después de una reconexión, sean las del par actual.
  const lastPeer = (match) => [...rtc.peers].reverse().find(match) ?? null;
  const voicePeer = () => lastPeer((peer) => peer.transceivers.length > 0);
  const earPeer = () => lastPeer((peer) => peer.tracks.length > 0);

  const harness = {
    root,
    calls,
    /** El `<body>`, donde vive la clase del modo pantalla completa. */
    body,
    el: (id) => elements.get(id),
    settle,
    /** Pedidos (POST/GET) cuya ruta termina en `suffix`. */
    callsTo: (suffix) => calls.filter((call) => call.path.endsWith(suffix)),
    /** Eventos que estudio.js mandó por el canal de datos de la sesión de VOZ. */
    get sent() {
      const peer = voicePeer();
      return peer && peer.channel ? peer.channel.sent : [];
    },
    get micTrack() { return lastMicTrack; },
    /** El clon del micrófono que entra a la sesión de voz al abrir una conversación. */
    get voiceMicTrack() { return lastVoiceMicTrack; },
    /** El `sender` de la sesión de voz: por ahí entra y sale el micrófono. */
    get voiceSender() {
      const peer = voicePeer();
      const transceiver = peer && peer.transceivers[0];
      return transceiver ? transceiver.sender : null;
    },
    /** Abrir la conversación (botón Hablar) y esperar a que quede abierta. */
    async talk() {
      elements.get("hablar").dispatch("click");
      await settle(1);
    },
    /** Adelanta `performance.now()` (no los temporizadores): para medir costos. */
    advanceClock(ms) { clockOffsetMs += ms; },
    /**
     * El último estado que llegó al overlay por POST /estudio/estado, ya pasado el
     * throttle de 100 ms (si no, el trailing todavía no salió y se lee uno viejo).
     */
    async overlayState() {
      await new Promise((resolve) => original.setTimeout(resolve, 150));
      const posts = calls.filter((call) => call.path === "/estudio/estado");
      return posts.length ? posts[posts.length - 1].body.state : null;
    },
    /** Las palabras del último estado que llegó al overlay (mismo criterio que overlayState). */
    async overlayWords() {
      await new Promise((resolve) => original.setTimeout(resolve, 250));
      const posts = calls.filter((call) => call.path === "/estudio/estado");
      return posts.length ? posts[posts.length - 1].body.words : [];
    },
    /** Los `session.update` que estudio.js le mandó a la sesión de voz. */
    get sessionUpdates() {
      return harness.sent.filter((event) => event.type === "session.update");
    },
    /** Las conexiones WebRTC abiertas, en orden de creación. */
    get peers() { return rtc.peers; },
    /** La sesión de voz (recvonly) y la de transcripción (micrófono) del par vivo. */
    get voice() { return voicePeer(); },
    get ear() { return earPeer(); },
    /** Un evento de OpenAI de la sesión de voz, como llega por su canal de datos. */
    emit(event) {
      voicePeer().channel.emit("message", { data: JSON.stringify(event) });
    },
    /**
     * Una frase transcrita del programa (lo que dispara —o no— a DORI). Llega por la
     * sesión de transcripción: es la única que oye.
     */
    async transcript(text) {
      earPeer().channel.emit("message", {
        data: JSON.stringify({
          type: "conversation.item.input_audio_transcription.completed",
          transcript: text,
        }),
      });
      await settle(1);
    },
    /** Un movimiento del mouse: en pantalla completa devuelve la barra por unos segundos. */
    mouseMove() {
      for (const handler of documentListeners.get("mousemove") || []) handler({});
    },
    /** El kill switch, por teclado (mismo camino que el botón Silenciar). */
    escape() {
      for (const handler of documentListeners.get("keydown") || []) {
        handler({ key: "Escape", preventDefault() {} });
      }
    },
    /** Iniciar → sesión abierta → "escuchando". */
    async start() {
      elements.get("iniciar").dispatch("click");
      for (let i = 0; i < 50 && root.dataset.state !== "escuchando"; i++) await settle(1);
      if (root.dataset.state !== "escuchando") {
        throw new Error(`el programa no llegó a escuchando (quedó en ${root.dataset.state})`);
      }
      calls.length = 0;
    },
    cleanup() {
      for (const handle of pendingTimeouts) original.clearTimeout(handle);
      for (const handle of pendingIntervals) original.clearInterval(handle);
      pendingTimeouts.clear();
      pendingIntervals.clear();
      for (const [name, descriptor] of descriptors) {
        if (descriptor === null) delete globalThis[name];
        else Object.defineProperty(globalThis, name, descriptor);
      }
      descriptors.clear();
    },
  };
  return harness;
}
loadEstudio.counter = 0;

/** Una promesa que el test resuelve cuando quiere: la ventana de una carrera. */
export function deferred() {
  let resolve;
  const promise = new Promise((r) => { resolve = r; });
  return { promise, resolve };
}
