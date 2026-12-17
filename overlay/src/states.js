import { DEFAULT_THEME, resolveTheme } from "./themes.js";

// El orden importa: las teclas 1 a 6 del driver de la etapa 1 lo usan.
export const STATES = ["idle", "listening", "thinking", "ready", "speaking", "offline"];

// Regla de aire 2: tope duro. Se aplica en el TTS; el overlay lo repite como defensa.
// 150, no 40 (2026-09-24): una lectura a pedido llega a 120 palabras y con 40 el
// subtítulo se congelaba a mitad de la lectura mientras DORI seguía hablando.
export const MAX_WORDS = 150;

export function clamp(value, low, high) {
  return Math.min(high, Math.max(low, value));
}

export function initialState(theme = DEFAULT_THEME) {
  return { state: "idle", theme, words: [], wordIndex: -1, level: 0, cutAt: 0 };
}

// Reducer puro. El overlay es un renderer tonto: no valida transiciones, la
// autoridad es quien manda los mensajes. Si nada cambia devuelve el mismo objeto,
// así quien llama puede comparar por identidad.
export function reduce(current, msg, now) {
  if (!msg || typeof msg !== "object") return current;
  switch (msg.type) {
    case "state": {
      if (!STATES.includes(msg.state) || msg.state === current.state) return current;
      // Todo cambio de estado descarta la frase: salir de speaking la tira, y
      // entrar a speaking por esta vía es entrar sin subtítulo.
      return { ...current, state: msg.state, words: [], wordIndex: -1, level: 0 };
    }
    case "speak": {
      if (!Array.isArray(msg.words)) return current;
      // Un miembro puede traer varias palabras ("uno\ndos"): se parte por espacios
      // en blanco ANTES del tope, si no una frase entera contaría como una palabra
      // y se saltearía la regla de aire 2.
      const words = msg.words
        .filter((word) => typeof word === "string")
        .flatMap((word) => word.split(/\s+/u))
        .filter((word) => word.length > 0)
        .slice(0, MAX_WORDS);
      // Ronda 1 de revisión (Important 1, escucha continua): el driver de teclado
      // sigue entrando en -1 (nada dicho todavía, "word" la avanza aparte, palabra a
      // palabra). El puente no tiene esa temporización — manda la frase entera ya
      // dicha de una — así que msg.wordIndex es opcional: sin él, -1 de siempre; con
      // él, se acota al rango real de `words` (por si words se truncó por MAX_WORDS
      // o vino vacío después de filtrar).
      const wordIndex = Number.isFinite(msg.wordIndex)
        ? clamp(Math.trunc(msg.wordIndex), -1, words.length - 1)
        : -1;
      // Important 4 (revisión final, escucha continua): "speak" ya no fuerza
      // "speaking". Mientras DORI busca con una herramienta, el estudio manda
      // `thinking` CON la frase puente ya dicha ("dame un segundo, lo busco") — con el
      // estado hardcodeado acá, el overlay volvía a "al aire" enseguida y en pantalla
      // decía que DORI estaba hablando mientras en realidad esperaba a la búsqueda. El
      // mensaje trae su propio estado; sin él (driver de teclado de `?demo=1`, que
      // manda "speak" a secas) sigue siendo "speaking", como siempre. Un estado
      // desconocido no se acepta: mismo criterio que el case "state".
      const state = STATES.includes(msg.state) ? msg.state : "speaking";
      return { ...current, state, words, wordIndex, level: 0 };
    }
    case "word": {
      if (current.state !== "speaking" || current.words.length === 0) return current;
      if (!Number.isFinite(msg.i)) return current;
      const wordIndex = clamp(Math.trunc(msg.i), 0, current.words.length - 1);
      return wordIndex === current.wordIndex ? current : { ...current, wordIndex };
    }
    case "level": {
      if (current.state !== "speaking" || !Number.isFinite(msg.v)) return current;
      return { ...current, level: clamp(msg.v, 0, 1) };
    }
    case "clear": {
      // Escucha continua (bridge.js): borra el subtítulo sin tocar el estado ni
      // cortar audio — a diferencia de "cut" (kill switch), que siempre fuerza idle.
      // Se usa cuando el payload de /overlay/estado trae `words: []` sin que el
      // `state` haya cambiado (el cambio de estado ya limpia la frase por su cuenta,
      // ver el case "state" de arriba).
      if (current.words.length === 0 && current.wordIndex === -1 && current.level === 0) return current;
      return { ...current, words: [], wordIndex: -1, level: 0 };
    }
    case "cut":
      // Kill switch (regla de aire 3). cutAt le avisa al render que dispare el impulso.
      return { ...current, state: "idle", words: [], wordIndex: -1, level: 0, cutAt: now };
    case "theme": {
      const theme = resolveTheme(msg.theme);
      return theme && theme !== current.theme ? { ...current, theme } : current;
    }
    default:
      return current;
  }
}
