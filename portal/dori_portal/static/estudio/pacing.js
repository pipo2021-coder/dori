// Ritmo de los subtítulos (2026-09-24). OpenAI manda el texto de lo que DORI va a decir
// mucho antes de que suene (lo genera más rápido que el tiempo real y el audio llega
// pautado por WebRTC): pintarlo al llegar adelantaba el subtítulo segundos a la voz.
// Acá las palabras salen cuando la voz llega a su inicio, a la velocidad medida de
// DORI en caracteres por segundo (DORI_SUBTITULOS_CPS). Pura: estudio.js pone el reloj.

// Cuántas palabras de `words` ya se dijeron: las `fromIndex` de tramos anteriores más
// las de este tramo cuyo inicio (en caracteres, contando el espacio) ya alcanzó la voz
// tras `elapsedMs` de audio. Una velocidad inválida no traba el subtítulo: lo muestra
// entero, como antes.
export function revealCount(words, fromIndex, elapsedMs, charsPerSecond) {
  const start = Math.min(Math.max(0, fromIndex), words.length);
  if (!(charsPerSecond > 0)) return words.length;
  if (!(elapsedMs > 0)) return start;
  const reached = (elapsedMs / 1000) * charsPerSecond;
  let count = start;
  let offset = 0;
  for (let i = start; i < words.length; i++) {
    if (offset > reached) break;
    count = i + 1;
    offset += words[i].length + 1;
  }
  return count;
}
