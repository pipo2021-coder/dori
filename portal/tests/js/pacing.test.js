// El ritmo de los subtítulos: el texto de OpenAI llega mucho antes que el audio que
// suena, así que las palabras salen al ritmo de la voz, no al de la llegada.
import { test } from "node:test";
import assert from "node:assert/strict";
import { revealCount } from "../../dori_portal/static/estudio/pacing.js";

const WORDS = "Hola mesa, hoy abre la portada con el diésel.".split(" ");
// Inicio de cada palabra en caracteres: Hola 0, mesa, 5, hoy 11, abre 15, la 20,
// portada 23, con 31, el 35, diésel. 38.

test("sin audio no sale nada, y la primera palabra sale apenas empieza a sonar", () => {
  assert.equal(revealCount(WORDS, 0, 0, 15), 0);
  assert.equal(revealCount(WORDS, 0, -50, 15), 0);
  assert.equal(revealCount(WORDS, 0, 1, 15), 1);
});

test("cada palabra sale cuando la voz llega a su inicio", () => {
  // 1 s a 15 c/s = 15 caracteres: Hola, mesa, hoy y abre (empieza en 15).
  assert.equal(revealCount(WORDS, 0, 1000, 15), 4);
  // 2 s = 30 caracteres: hasta portada (empieza en 23), no con (31).
  assert.equal(revealCount(WORDS, 0, 2000, 15), 6);
  assert.equal(revealCount(WORDS, 0, 60_000, 15), WORDS.length);
});

test("un tramo nuevo (después de una pausa) arranca desde lo ya dicho", () => {
  // Ya se dijeron 3 palabras; el tramo nuevo lleva 1 s: abre, la y portada.
  assert.equal(revealCount(WORDS, 3, 0, 15), 3);
  assert.equal(revealCount(WORDS, 3, 1000, 15), 6);
  assert.equal(revealCount(WORDS, 9, 1000, 15), 9, "no pasa del total");
});

test("una velocidad inválida no deja el subtítulo trabado ni adelantado", () => {
  assert.equal(revealCount(WORDS, 0, 1000, 0), WORDS.length);
  assert.equal(revealCount(WORDS, 0, 1000, Number.NaN), WORDS.length);
});
