import { STATES } from "./states.js";

// Puente del overlay (escucha continua): recibe el estado en vivo por postMessage
// cuando el overlay está embebido en /estudio (mismo origen, con el CSP de
// frame-ancestors/frame-src ya resuelto en el servidor), o por sondeo de
// GET /overlay/estado cuando no (OBS, con ?poll= en la URL). main.js decide cuál usar
// (embedded = window.parent !== window) y arma apply/fetchJson; acá no hay DOM.
//
// Normaliza y aplica exactamente el mismo payload en los dos casos: es la única forma
// de que el overlay se vea igual saliendo por postMessage o por sondeo.

// Puro: valida `state` contra los seis conocidos (si no, el payload es inválido —
// null, y createBridge lo trata como totalmente inerte, ver applyPayload) y `words`
// contra ser una lista de strings (lo que no es string se filtra, no revienta el
// resto). El resto del payload (imagen_id/url, timestamps de servidor, etc.) se
// ignora acá: la imagen se resuelve aparte en createBridge, directo desde el payload
// crudo — `imageId` va en el resultado solo para que el puente dedupe la imagen por
// id, no para reconstruir la url (esa siempre es la que trae el propio payload).
export function normalizeState(payload) {
  if (!payload || typeof payload !== "object") return null;
  if (!STATES.includes(payload.state)) return null;
  return {
    state: payload.state,
    words: Array.isArray(payload.words) ? payload.words.filter((word) => typeof word === "string") : [],
    theme: payload.theme,
    imageId: payload.imagen_id ?? null,
  };
}

// Compara por contenido (no por referencia ni solo por longitud): dos arrays de
// palabras distintos con la misma longitud no pueden leerse como "sin cambios".
function sameWords(a, b) {
  if (a.length !== b.length) return false;
  return a.every((word, index) => word === b[index]);
}

export function createBridge({
  apply,
  fetchJson,
  intervalMs,
  embedded,
  addMessageListener = (handler) => {
    window.addEventListener("message", handler);
    return () => window.removeEventListener("message", handler);
  },
  // Solo hace falta de verdad cuando embedded=true: por sondeo (tests incluidos, sin
  // `window` global) nunca se evalúa el postMessage, así que un default perezoso evita
  // reventar ahí por evaluar `window` que no existe.
  origin = typeof window !== "undefined" ? window.location.origin : undefined,
  setInterval: schedule = setInterval,
  clearInterval: cancel = clearInterval,
}) {
  // undefined a propósito (no null): un payload real siempre trae `state` como uno de
  // los seis strings y `theme` como string — así el primer payload válido siempre se
  // aplica, aunque casualmente coincida con el valor inicial del overlay.
  let last = { state: undefined, words: [], theme: undefined, imageId: undefined };
  let unsubscribe = null;
  let timer = null;
  let inFlight = false;
  // Solo para el HUD (main.js, "puente: postMessage|sondeo · hace Nms"): no gobierna
  // nada del propio puente, así que no hace falta inyectar el reloj para testearlo.
  let lastAt = null;

  function applyPayload(payload) {
    const normalized = normalizeState(payload);
    // Minor (ronda 1): un payload inválido (state fuera de los seis conocidos, o no
    // es un objeto) es TOTALMENTE inerte — ni imagen ni lastAt. Aplicar la imagen
    // sola de un payload que ni siquiera trae un estado válido sería peor que no
    // aplicar nada: se vería una imagen sin saber si el resto del payload es de
    // fiar.
    if (!normalized) return;
    lastAt = Date.now();

    const stateChanged = normalized.state !== last.state;
    if (stateChanged) {
      apply({ type: "state", state: normalized.state });
      // Important 3 (ronda 1): states.js descarta `words` en CUALQUIER cambio de
      // estado (ver su case "state") — si el puente no refleja eso acá, un payload
      // futuro con las MISMAS palabras que ya tenía cacheadas nunca las volvería a
      // mandar (sameWords las ve iguales) y el subtítulo quedaba borrado para
      // siempre después de un rebote de estado (ej. speaking → sin_conexion →
      // speaking con la misma frase).
      last = { ...last, words: [] };
    }

    const wordsChanged = !sameWords(normalized.words, last.words);
    if (wordsChanged) {
      if (normalized.words.length > 0) {
        // Important 1 (ronda 1): sin wordIndex, states.js deja wordIndex en -1 y
        // TODAS las palabras quedan "pending" (invisibles, ver subtitles.js) — acá
        // no hay temporización palabra por palabra como en el driver de teclado, el
        // puente manda la frase entera ya dicha de una. Important 2: como wordsChanged
        // ya filtra "misma frase, no reenviar", esto no reinicia nada en cada
        // payload — solo cuando el contenido cambió de verdad.
        // Important 4 (revisión final): el estado normalizado viaja con la frase. Sin
        // esto, "speak" forzaba "speaking" en states.js y pisaba el `thinking` que el
        // case de arriba acababa de aplicar: mientras DORI buscaba con una herramienta,
        // el overlay decía "al aire" con la frase puente en pantalla.
        apply({
          type: "speak",
          words: normalized.words,
          wordIndex: normalized.words.length - 1,
          state: normalized.state,
        });
      } else if (!stateChanged) {
        // El estado no cambió: si hubiera cambiado, el case "state" del reductor ya
        // descartó la frase solo (ver arriba) y mandar "clear" sería redundante.
        apply({ type: "clear" });
      }
    }

    if (normalized.theme !== last.theme) apply({ type: "theme", theme: normalized.theme });

    last = { ...last, state: normalized.state, words: normalized.words, theme: normalized.theme };

    // La imagen es independiente del resto del estado (spec §4): se reusa el mismo
    // payload crudo en vez de sondear /overlay/imagen aparte. main.js la enruta a
    // imagen.js (createImageApplier) desde su propio apply(). Minor (ronda 1):
    // dedupe por `imageId` (no por url) — es la clave real del payload, la url es
    // solo lo que se manda a pintar.
    if (normalized.imageId !== last.imageId) {
      apply({ type: "image", url: payload.url ?? null });
      last = { ...last, imageId: normalized.imageId };
    }
  }

  function onMessage(event) {
    if (event.origin !== origin) return;
    if (!event.data || event.data.type !== "dori:estado") return;
    applyPayload(event.data);
  }

  async function tick() {
    if (inFlight) return;
    inFlight = true;
    try {
      let payload = null;
      try {
        // Minor (ronda 1): un sondeo que nunca resuelve (portal colgado) no puede
        // dejar inFlight trabado para siempre — con AbortSignal.timeout disponible,
        // se corta a los 3 intervalos y se trata como una falla más (se conserva lo
        // último). Sin AbortSignal.timeout (runtime vieja), sigue como antes.
        const signal = typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
          ? AbortSignal.timeout(intervalMs * 3)
          : undefined;
        payload = await fetchJson("/overlay/estado", signal ? { signal } : undefined);
      } catch {
        payload = null; // timeout, red caída o portal lento: se conserva el último estado aplicado.
      }
      if (payload) applyPayload(payload);
    } finally {
      inFlight = false;
    }
  }

  return {
    start() {
      if (embedded) {
        if (unsubscribe) return;
        unsubscribe = addMessageListener(onMessage);
        return;
      }
      // Sin ?poll= (intervalMs en 0/undefined) el sondeo de estado queda apagado: la
      // compatibilidad de imagen sola (createImagePoller) la arma main.js aparte.
      if (!intervalMs) return;
      if (timer !== null) return;
      tick(); // el primer estado no espera un intervalo entero.
      timer = schedule(tick, intervalMs);
    },
    stop() {
      if (unsubscribe) { unsubscribe(); unsubscribe = null; }
      if (timer !== null) { cancel(timer); timer = null; }
    },
    // Solo para el HUD de main.js (?hud=1): a qué vía está escuchando y cuándo llegó
    // el último estado aplicado (null: todavía ninguno).
    get mode() {
      return embedded ? "postMessage" : "sondeo";
    },
    get lastAt() {
      return lastAt;
    },
  };
}
