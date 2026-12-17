import { MAX_WORDS } from "./states.js";

// Caracteres por línea a escala de referencia (panel de 640 px, cuerpo de 33 px).
export const LINE_CHARS = 26;
export const MAX_LINES = 2;

// Parte las palabras en líneas sin superar maxChars. Un token más largo que la
// línea (una URL, un hashtag) se parte en trozos de maxChars: la línea es nowrap,
// así que si no se cortara acá se saldría del panel por los dos lados. Todos los
// trozos conservan el índice del token original.
export function breakLines(words, maxChars = LINE_CHARS) {
  const lines = [];
  let line = [];
  let length = 0;
  const flush = () => {
    if (line.length) lines.push(line);
    line = [];
    length = 0;
  };
  words.forEach((text, index) => {
    if (text.length > maxChars) {
      flush();
      for (let at = 0; at < text.length; at += maxChars) {
        lines.push([{ text: text.slice(at, at + maxChars), index }]);
      }
      return;
    }
    if (line.length && length + 1 + text.length > maxChars) flush();
    length += (line.length ? 1 : 0) + text.length;
    line.push({ text, index });
  });
  flush();
  return lines;
}

// Qué hacer con el subtítulo después de un apply(). Criterio de aceptación 3:
// "paint" repinta, "clear" lo borra en este mismo frame (corte) y "fade" lo
// desvanece. Es pura: main.js se queda solo con las llamadas al DOM.
export function subtitleEffect(previous, current, msg) {
  if (current === previous) return null;
  // El corte borra siempre, aunque no se estuviera hablando: es el kill switch. Y el
  // "clear" del puente (escucha continua) borra igual de directo, aun si el estado
  // se quedó en "speaking" (ver states.js): antes de la rama de abajo, que si no lo
  // repintaría como "paint" con una frase vacía en vez de disparar el borrado.
  if (msg && (msg.type === "cut" || msg.type === "clear")) return "clear";
  if (current.state === "speaking") {
    const changed = current.words !== previous.words || current.wordIndex !== previous.wordIndex;
    return changed ? "paint" : null;
  }
  return previous.state === "speaking" ? "fade" : null;
}

// Líneas que van en pantalla: el bloque de MAX_LINES que contiene la palabra
// actual. Avanza por bloques enteros, no palabra a palabra, para que el texto no
// baile. Las pendientes se devuelven igual: el DOM les reserva el lugar pero las
// deja invisibles, porque una palabra que no se dijo no sale al aire.
export function visibleLines(words, wordIndex, maxChars = LINE_CHARS) {
  const capped = words.slice(0, MAX_WORDS);
  if (capped.length === 0) return [];
  const lines = breakLines(capped, maxChars);
  const current = Math.max(0, lines.findIndex((line) => line.some((w) => w.index === wordIndex)));
  const first = Math.floor(current / MAX_LINES) * MAX_LINES;
  return lines.slice(first, first + MAX_LINES).map((line) =>
    line.map(({ text, index }) => ({
      text,
      index,
      status: index < wordIndex ? "said" : index === wordIndex ? "current" : "pending",
    })),
  );
}
