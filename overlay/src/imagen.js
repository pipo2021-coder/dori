// Capa de imagen del overlay: muestra la imagen que el operador aprobó en /estudio.
// Etapa de escucha continua: la fuente normal es el mismo payload que trae el estado
// (bridge.js, /overlay/estado) — createImageApplier es el mínimo compartido
// (mostrar/ocultar con fundido) que usa el puente. createImagePoller sigue existiendo
// para cuando el puente no está activo (compatibilidad, ver overlay/README.md):
// sondea /overlay/imagen sola, como en la etapa anterior.

export function nextImage(previous, payload) {
  if (!payload || typeof payload !== "object") return { ...previous, changed: false };
  const id = payload.imagen_id ?? null;
  const url = id === null ? null : payload.url;
  const changed = id !== previous.id;
  return { id, url, changed };
}

// Respaldo si transitionend no llega nunca (reduced motion, un navegador raro, la
// pestaña estaba en segundo plano y el navegador pausó los timers de animación): sin
// esto una imagen retirada podía quedar con hidden=false para siempre (ronda 1, minor).
const HIDE_FALLBACK_MS = 500;

// Doble mínimo compartido por createImagePoller y createImageApplier: mostrar/ocultar
// con la misma coreografía de fundido en los dos casos, sin duplicar el manejo de
// transitionend/respaldo/cancelación.
function createShowHide({
  el,
  requestAnimationFrame: raf = typeof requestAnimationFrame === "function" ? requestAnimationFrame : (fn) => setTimeout(fn, 0),
  setTimeout: after = setTimeout,
  clearTimeout: cancelTimeout = clearTimeout,
}) {
  let hideTimeoutId = null;
  let hideFinish = null; // la función `finish` del hide EN CURSO, si hay uno (ronda 2,
  // minor E): showNow() la cancela antes de mostrar la imagen nueva — si no, ese hide
  // viejo podía completarse más tarde y poner hidden=true sobre la imagen que se
  // acaba de mostrar.

  function cancelPendingHide() {
    if (hideTimeoutId !== null) { cancelTimeout(hideTimeoutId); hideTimeoutId = null; }
    if (hideFinish !== null) {
      if (el.removeEventListener) el.removeEventListener("transitionend", hideFinish);
      hideFinish = null;
    }
  }

  function showNow(url) {
    cancelPendingHide(); // ronda 2, minor E.
    el.src = url;
    el.hidden = false;
    // Ronda 1, minor: hidden→visible y la clase "visible" no pueden aplicarse en el
    // mismo tick — el navegador colapsa los dos cambios en un solo frame y la
    // transición de opacity nunca se ve. Un frame de diferencia alcanza.
    raf(() => el.classList.add("visible"));
  }

  function hideNow() {
    el.classList.remove("visible"); // arranca el fundido: sigue visible mientras dura.
    let done = false;
    function finish() {
      if (done) return;
      done = true;
      cancelPendingHide();
      el.hidden = true;
    }
    hideFinish = finish;
    if (el.addEventListener) el.addEventListener("transitionend", finish);
    hideTimeoutId = after(finish, HIDE_FALLBACK_MS);
  }

  return { showNow, hideNow, cancelPendingHide };
}

// Puente (bridge.js): ya tiene la url resuelta en cada payload de /overlay/estado, sin
// necesidad de sondear /overlay/imagen aparte. Dedupe por url — más simple que por
// imagen_id porque acá no hay otro campo: quien llama ya resolvió cuál es la imagen.
export function createImageApplier({ el, requestAnimationFrame, setTimeout, clearTimeout, onChange }) {
  const { showNow, hideNow, cancelPendingHide } = createShowHide({ el, requestAnimationFrame, setTimeout, clearTimeout });
  let currentUrl = null;

  return {
    applyImage(url) {
      const next = url ?? null;
      if (next === currentUrl) return false;
      currentUrl = next;
      if (next) showNow(next); else hideNow();
      if (onChange) onChange(next);
      return true;
    },
    stop() {
      cancelPendingHide(); // ronda 2, minor E: no dejar un respaldo suelto.
    },
  };
}

export function createImagePoller({
  el,
  fetchJson,
  intervalMs,
  setInterval: schedule = setInterval,
  clearInterval: cancel = clearInterval,
  requestAnimationFrame,
  setTimeout,
  clearTimeout,
  onChange, // Ronda 2, minor B: opcional — main.js lo usa para correr la constelación
  // de fondo cuando hay imagen (ver overlay.css, html.con-imagen #sky). Recibe la url
  // (o null al ocultar); createImagePoller no sabe nada de #sky, solo avisa.
}) {
  const { showNow, hideNow, cancelPendingHide } = createShowHide({ el, requestAnimationFrame, setTimeout, clearTimeout });
  let current = { id: null, url: null };
  let timer = null;
  // Ronda 1, minor: un tick que tarda más que intervalMs (portal lento, red del
  // estudio con un pestañeo) no puede solaparse con el siguiente — dos tick() en
  // simultáneo podrían aplicar payloads fuera de orden.
  let inFlight = false;

  async function tick() {
    if (inFlight) return;
    inFlight = true;
    try {
      let payload = null;
      try { payload = await fetchJson("/overlay/imagen"); } catch { payload = null; }
      const next = nextImage(current, payload);
      if (!next.changed) return;
      current = next;
      if (next.url) showNow(next.url);
      else hideNow();
      if (onChange) onChange(next.url);
    } finally {
      inFlight = false;
    }
  }

  return {
    start() {
      if (timer !== null) return;
      tick(); // Ronda 1, minor: la primera imagen no espera un intervalo entero.
      timer = schedule(tick, intervalMs);
    },
    stop() {
      if (timer !== null) { cancel(timer); timer = null; }
      cancelPendingHide(); // ronda 2, minor E: no dejar un respaldo suelto.
    },
  };
}
