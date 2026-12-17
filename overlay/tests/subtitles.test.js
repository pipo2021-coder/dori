import test from "node:test";
import assert from "node:assert/strict";
import {
  LINE_CHARS, MAX_LINES, breakLines, visibleLines, subtitleEffect,
} from "../src/subtitles.js";
import { MAX_WORDS, initialState, reduce } from "../src/states.js";

const text = (lines) => lines.map((line) => line.map((w) => w.text).join(" "));

test("constantes de la spec", () => {
  assert.equal(LINE_CHARS, 26);
  assert.equal(MAX_LINES, 2);
});

test("breakLines parte sin superar el ancho y conserva los índices", () => {
  const lines = breakLines("uno dos tres cuatro cinco".split(" "), 10);
  assert.deepEqual(text(lines), ["uno dos", "tres", "cuatro", "cinco"]);
  assert.deepEqual(lines.flat().map((w) => w.index), [0, 1, 2, 3, 4]);
});

test("una palabra más larga que la línea se parte en trozos", () => {
  assert.deepEqual(text(breakLines(["a", "larguisima", "b"], 5)), ["a", "largu", "isima", "b"]);
});

test("un token largo se parte en trozos de maxChars y todos comparten el índice", () => {
  const token = "x".repeat(60);
  const lines = breakLines([token], 26);
  assert.deepEqual(lines.map((line) => line[0].text.length), [26, 26, 8]);
  assert.deepEqual(lines.flat().map((w) => w.index), [0, 0, 0]);
  assert.equal(lines.flat().map((w) => w.text).join(""), token);
});

test("el bloque visible sigue siendo de 2 líneas con un token largo", () => {
  const lines = visibleLines(["x".repeat(60)], 0, 26);
  assert.equal(lines.length, MAX_LINES);
  assert.deepEqual(lines.flat().map((w) => w.status), ["current", "current"]);
});

test("una palabra corta después del token largo conserva su índice", () => {
  const lines = breakLines(["x".repeat(60), "hola"], 26);
  assert.deepEqual(text(lines), ["x".repeat(26), "x".repeat(26), "x".repeat(8), "hola"]);
  assert.deepEqual(lines.at(-1), [{ text: "hola", index: 1 }]);
});

test("frase vacía no da líneas", () => {
  assert.deepEqual(visibleLines([], -1), []);
});

test("antes de la primera palabra todo está pendiente", () => {
  const lines = visibleLines(["hola", "mesa"], -1);
  assert.deepEqual(lines.flat().map((w) => w.status), ["pending", "pending"]);
});

test("marca dichas, actual y pendientes", () => {
  const lines = visibleLines(["a", "b", "c", "d"], 2);
  assert.deepEqual(lines.flat().map((w) => w.status), ["said", "said", "current", "pending"]);
});

test("muestra solo el bloque de 2 líneas que contiene la palabra actual", () => {
  const words = "uno dos tres cuatro cinco".split(" ");
  assert.deepEqual(text(visibleLines(words, 0, 10)), ["uno dos", "tres"]);
  assert.deepEqual(text(visibleLines(words, 2, 10)), ["uno dos", "tres"]);
  assert.deepEqual(text(visibleLines(words, 3, 10)), ["cuatro", "cinco"]);
  assert.deepEqual(text(visibleLines(words, 4, 10)), ["cuatro", "cinco"]);
});

test("nunca considera más de MAX_WORDS palabras", () => {
  const words = Array.from({ length: MAX_WORDS + 20 }, (_, i) => `p${i}`);
  const last = visibleLines(words, MAX_WORDS + 19);
  const maxIndex = Math.max(...last.flat().map((w) => w.index));
  assert.ok(maxIndex <= MAX_WORDS - 1, `apareció el índice ${maxIndex}`);
});

// Criterio de aceptación 3: pintar / borrar ya (corte) / desvanecer. Los estados
// salen de reduce() de verdad, no a mano: lo que se prueba es la decisión real.
test("subtitleEffect decide pintar, borrar o desvanecer", () => {
  const idle = initialState();
  const hablando = reduce(idle, { type: "speak", words: ["uno", "dos", "tres"] }, 0);
  const enDos = reduce(hablando, { type: "word", i: 1 }, 0);

  const casos = [
    ["speak entra a hablar", idle, { type: "speak", words: ["uno", "dos", "tres"] }, "paint"],
    ["avanza una palabra", hablando, { type: "word", i: 1 }, "paint"],
    ["la misma palabra otra vez", enDos, { type: "word", i: 1 }, null],
    ["corte mientras habla", enDos, { type: "cut" }, "clear"],
    ["corte en espera", idle, { type: "cut" }, "clear"],
    ["clear del puente mientras habla", enDos, { type: "clear" }, "clear"],
    ["clear del puente en espera (ya estaba limpio, no cambia)", idle, { type: "clear" }, null],
    ["sale a idle por state", enDos, { type: "state", state: "idle" }, "fade"],
    ["sale a offline por state", enDos, { type: "state", state: "offline" }, "fade"],
    ["cambia de tema mientras habla", enDos, { type: "theme", theme: "papel" }, null],
    ["entra a speaking sin frase", idle, { type: "state", state: "speaking" }, "paint"],
  ];

  for (const [nombre, previous, msg, esperado] of casos) {
    const current = reduce(previous, msg, 1000);
    assert.equal(subtitleEffect(previous, current, msg), esperado, nombre);
  }
});
