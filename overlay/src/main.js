import { THEMES, DEFAULT_THEME, resolveTheme } from "./themes.js";
import { initialState, reduce } from "./states.js";
import { visibleLines, subtitleEffect } from "./subtitles.js";
import { createFpsMeter } from "./fps.js";
import { createConstellation, unitScale } from "./constellation.js";
import { createDriver } from "./keyboard.js";
import { createImagePoller, createImageApplier } from "./imagen.js";
import { createBridge } from "./bridge.js";

// Arma el overlay. Todo lo que cambia el estado entra por apply(): hoy lo llama
// el driver de teclado, en la etapa 2 lo llamará el WebSocket.

const LABELS = {
  idle: "en espera",
  listening: "escuchando",
  thinking: "pensando",
  ready: "tiene algo",
  speaking: "al aire",
  offline: "sin conexión",
};
const FADE_MS = 400;
const MAX_FRAME_MS = 50;

const root = document.documentElement;
const els = {
  sky: document.getElementById("sky"),
  imagen: document.getElementById("imagen"),
  name: document.getElementById("name"),
  label: document.getElementById("label"),
  sub: document.getElementById("sub"),
  hud: document.getElementById("hud"),
};
// Ritmo de sondeo de /overlay/imagen cuando el puente (Task 3, escucha continua) no
// está activo: demo, o una carga de /overlay sin ?poll= y sin estar embebida (por
// ejemplo una fuente de OBS vieja que todavía apunta a la URL de antes). No es
// política de aire (eso son los presupuestos de latencia de DORI_BUDGET_*, que ni
// siquiera pasan por el overlay) — es compatibilidad, ver overlay/README.md.
const IMAGE_POLL_MS = 2000;
const params = new URLSearchParams(window.location.search);

let current = initialState(resolveTheme(params.get("tema")) ?? DEFAULT_THEME);
let fadeTimer = null;
let lastError = null;
let frameErrors = 0;
// Asignado más abajo, solo bajo http(s): el driver de teclado nunca manda mensajes de
// tipo "image", así que en file:// (nunca queda asignado) apply() ni lo necesita.
let imageApplier = null;
let bridge = null;

// Al aire nadie mira la consola: el error se guarda y el HUD lo muestra.
function noteError(error) {
  frameErrors += 1;
  lastError = String(error?.message ?? error);
}

function paintTheme() {
  const theme = THEMES[current.theme];
  for (const token of ["bg", "fg", "dim", "accent"]) root.style.setProperty(`--${token}`, theme[token]);
  root.style.setProperty("--font", `"${theme.font}"`);
  root.dataset.nameStyle = theme.nameStyle;
  els.name.textContent = theme.nameStyle === "italic" ? "Dori" : "DORI";
}

function paintState() {
  root.dataset.state = current.state;
  els.label.textContent = LABELS[current.state];
}

function stopFade() {
  if (fadeTimer !== null) clearTimeout(fadeTimer);
  fadeTimer = null;
  els.sub.classList.remove("fading");
}

function clearSubtitle() {
  stopFade();
  els.sub.replaceChildren();
}

// textContent siempre: las palabras van a venir de un LLM.
function paintSubtitle() {
  stopFade();
  const lines = visibleLines(current.words, current.wordIndex).map((line) => {
    const row = document.createElement("div");
    row.className = "line";
    line.forEach((word, n) => {
      if (n > 0) row.append(" ");
      const span = document.createElement("span");
      span.className = word.status;
      span.textContent = word.text;
      row.append(span);
    });
    return row;
  });
  els.sub.replaceChildren(...lines);
}

function fadeSubtitle() {
  stopFade();
  els.sub.classList.add("fading");
  fadeTimer = setTimeout(clearSubtitle, FADE_MS);
}

function apply(msg) {
  // Escucha continua (Task 3): la imagen no vive en el reductor de states.js (no es
  // parte de `current`, es un <img> aparte) — bridge.js la manda igual por acá, este
  // sigue siendo el único punto de entrada, pero se resuelve directo contra
  // imagen.js en vez de pasar por reduce().
  if (msg && msg.type === "image") {
    if (imageApplier) imageApplier.applyImage(msg.url ?? null);
    return;
  }
  const previous = current;
  current = reduce(current, msg, performance.now());
  if (current === previous) return;
  if (current.theme !== previous.theme) paintTheme();
  if (current.state !== previous.state) paintState();
  const effect = subtitleEffect(previous, current, msg);
  if (effect === "paint") paintSubtitle();
  // Regla de aire 3: el texto desaparece en este mismo frame, sin transición.
  else if (effect === "clear") clearSubtitle();
  else if (effect === "fade") fadeSubtitle();
}

window.overlay = {
  apply,
  get state() {
    return current;
  },
  get lastError() {
    return lastError;
  },
};

function resize() {
  root.style.setProperty("--u", String(unitScale(window.innerWidth, window.innerHeight)));
}

const driver = createDriver({
  apply,
  getTheme: () => current.theme,
  toggleHud: () => {
    els.hud.hidden = !els.hud.hidden;
  },
});

const constellation = createConstellation(els.sky);
const meter = createFpsMeter();
let lastFrame = performance.now();
let lastHud = 0;

function frame(now) {
  // El próximo frame se pide PRIMERO: una excepción no puede matar el bucle y
  // dejar la constelación congelada al aire.
  requestAnimationFrame(frame);
  // Al volver de una pestaña en segundo plano el salto de tiempo se acota.
  const dt = Math.max(0, Math.min(MAX_FRAME_MS, now - lastFrame));
  lastFrame = now;
  try {
    constellation.render(now, dt, current, current.theme, THEMES[current.theme]);
  } catch (error) {
    noteError(error);
  }
  // El HUD va en su propio try: si el render viene fallando, es lo que lo cuenta.
  try {
    const reading = meter.tick(now);
    if (!els.hud.hidden && now - lastHud > 250) {
      lastHud = now;
      const errors = frameErrors > 0 ? ` · err ${frameErrors}` : "";
      // Escucha continua (Task 3): con el puente activo, de qué vía viene el estado y
      // hace cuánto llegó el último — así se ve en el HUD si /overlay/estado quedó
      // mudo (sondeo que dejó de responder, o un postMessage que dejó de llegar).
      const bridgeInfo = bridge
        ? ` · puente: ${bridge.mode} · hace ${bridge.lastAt === null ? "—" : `${Date.now() - bridge.lastAt}ms`}`
        : "";
      els.hud.textContent =
        `${reading.fps} fps · mín ${reading.min} · ${current.state} · ${current.theme}${errors}${bridgeInfo}`;
    }
  } catch (error) {
    noteError(error);
  }
}

window.addEventListener("resize", resize);
window.addEventListener("keydown", (event) => {
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  if (driver.handleKey(event.key)) event.preventDefault();
});

resize();
paintTheme();
paintState();
if (params.get("hud") === "1") els.hud.hidden = false;
if (params.get("demo") === "1") driver.startDemo();
else if (params.has("estado")) apply({ type: "state", state: params.get("estado") });
requestAnimationFrame(frame);

// Puente (Task 3, escucha continua) + capa de imagen: solo tienen sentido cuando el
// overlay lo sirve el portal (http/https) — por file:// (OBS con "Archivo local") no
// hay servidor del otro lado que consultar, y no hace falta: no hay sesión en vivo.
if (window.location.protocol.startsWith("http")) {
  // `options` es opcional y solo lo usa bridge.js hoy (ronda 1, minor: manda
  // { signal } con un AbortSignal.timeout cuando el runtime lo tiene, para que un
  // sondeo colgado no deje inFlight trabado para siempre). createImagePoller lo
  // llama con un solo argumento, como siempre — el spread de `options` cuando es
  // undefined no agrega nada.
  const fetchJson = (url, options) =>
    fetch(url, { credentials: "same-origin", cache: "no-store", ...options }).then((response) => (response.ok ? response.json() : null));
  // Ronda 2, minor B: con imagen en pantalla, la constelación se corre para abajo
  // (ver overlay.css, html.con-imagen #sky) — si no, queda tapada detrás de la
  // imagen (que está encima en el orden del DOM/stacking). Lo usan tanto el puente
  // (imageApplier) como el sondeo viejo de compatibilidad (createImagePoller).
  const onImageChange = (url) => root.classList.toggle("con-imagen", Boolean(url));

  if (params.get("demo") === "1") {
    // La demo no arranca el puente (driver de teclado, no hay sesión real detrás) pero
    // sigue mostrando la imagen aprobada de verdad, como en la etapa anterior.
    createImagePoller({ el: els.imagen, fetchJson, intervalMs: IMAGE_POLL_MS, onChange: onImageChange }).start();
  } else {
    imageApplier = createImageApplier({ el: els.imagen, onChange: onImageChange });
    const embedded = window.parent !== window;
    const pollParam = Number(params.get("poll"));
    const intervalMs = Number.isFinite(pollParam) ? pollParam : 0;
    if (embedded || intervalMs > 0) {
      // Puente activo: la imagen viaja en el mismo payload de /overlay/estado (apply
      // con type "image", ver arriba) — no hace falta sondear /overlay/imagen aparte.
      bridge = createBridge({ apply, fetchJson, intervalMs, embedded });
      bridge.start();
    } else {
      // Ni embebido ni ?poll=: sin puente. Para no perder la imagen aprobada en ese
      // caso (compatibilidad con una fuente de OBS vieja apuntando solo a /overlay),
      // sigue el sondeo de antes.
      createImagePoller({ el: els.imagen, fetchJson, intervalMs: IMAGE_POLL_MS, onChange: onImageChange }).start();
    }
  }
}
