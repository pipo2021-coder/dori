import { STATES, MAX_WORDS } from "./states.js";
import { THEMES } from "./themes.js";

// Driver falso de la etapa 1. Manda los mismos mensajes que en la etapa 2 va a
// mandar el WebSocket; el overlay no distingue quién le habla.

export const WORD_MS = 385; // ~2,6 palabras por segundo
export const HOLD_MS = 1500; // cuánto queda el subtítulo después de la última palabra
export const LEVEL_MS = 50;
export const DEMO_GAP_MS = 2500;
export const CYCLE_STEPS = [["listening", 1800], ["thinking", 1500], ["ready", 2600]];

// Salen del carácter de CLAUDE.md §1. La tercera supera las 40 palabras a
// propósito: sirve para ver el tope funcionando.
export const SAMPLE_PHRASES = [
  "Me perdí los últimos diez minutos, ¿en qué quedamos?",
  "Yo le veo el lado bueno: si nadie entendió nada, por lo menos estamos todos igual. ¿Arrancamos de nuevo?",
  "Esperen, esperen, que tengo algo, era importante, lo tenía recién, tenía que ver con lo que dijo él, o ella, no, era antes, cuando hablaban de eso otro, que estaba buenísimo, y yo pensé ahí hay algo, y ahora que lo digo en voz alta me doy cuenta de que se me fue por completo, sigan ustedes.",
];

// Nivel de voz simulado: dos senos multiplicados dan algo parecido a sílabas.
export function fakeLevel(t) {
  return 0.2 + 0.8 * Math.abs(Math.sin(t * 0.011) * Math.sin(t * 0.0037 + 1));
}

export function createDriver({ apply, getTheme, toggleHud }) {
  let timers = [];
  let levelTimer = null;
  let phraseIndex = 0;
  let demo = false;

  function stopLevel() {
    if (levelTimer !== null) clearInterval(levelTimer);
    levelTimer = null;
  }

  function cancel() {
    timers.forEach(clearTimeout);
    timers = [];
    stopLevel();
  }

  function at(ms, fn) {
    timers.push(setTimeout(fn, ms));
  }

  function runCycle() {
    cancel();
    const words = SAMPLE_PHRASES[phraseIndex % SAMPLE_PHRASES.length].split(" ");
    phraseIndex += 1;
    const spoken = Math.min(words.length, MAX_WORDS);
    let t = 0;
    for (const [state, ms] of CYCLE_STEPS) {
      at(t, () => apply({ type: "state", state }));
      t += ms;
    }
    at(t, () => {
      apply({ type: "speak", words });
      apply({ type: "word", i: 0 });
      let elapsed = 0;
      levelTimer = setInterval(() => {
        elapsed += LEVEL_MS;
        apply({ type: "level", v: fakeLevel(elapsed) });
      }, LEVEL_MS);
    });
    for (let i = 1; i < spoken; i += 1) {
      at(t + i * WORD_MS, () => apply({ type: "word", i }));
    }
    at(t + (spoken - 1) * WORD_MS + HOLD_MS, () => {
      stopLevel();
      apply({ type: "state", state: "idle" });
      if (demo) at(DEMO_GAP_MS, runCycle);
    });
  }

  function startDemo() {
    demo = true;
    runCycle();
  }

  function handleKey(key) {
    const k = key.length === 1 ? key.toLowerCase() : key;
    if (k.length === 1 && k >= "1" && k <= "6") {
      demo = false;
      cancel();
      apply({ type: "state", state: STATES[Number(k) - 1] });
      return true;
    }
    if (k === " ") {
      demo = false;
      runCycle();
      return true;
    }
    if (k === "k") {
      demo = false;
      cancel();
      apply({ type: "cut" });
      return true;
    }
    if (k === "t") {
      const ids = Object.keys(THEMES);
      apply({ type: "theme", theme: ids[(ids.indexOf(getTheme()) + 1) % ids.length] });
      return true;
    }
    if (k === "d") {
      toggleHud();
      return true;
    }
    return false;
  }

  return { handleKey, runCycle, startDemo, cancel };
}
