import test from "node:test";
import assert from "node:assert/strict";
import {
  SAMPLE_PHRASES, WORD_MS, HOLD_MS, DEMO_GAP_MS, CYCLE_STEPS, fakeLevel, createDriver,
} from "../src/keyboard.js";
import { MAX_WORDS } from "../src/states.js";

const LEAD_MS = CYCLE_STEPS.reduce((sum, [, ms]) => sum + ms, 0);

function setup(t) {
  t.mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const sent = [];
  let theme = "noche";
  let hud = 0;
  const driver = createDriver({
    apply: (msg) => {
      sent.push(msg);
      if (msg.type === "theme") theme = msg.theme;
    },
    getTheme: () => theme,
    toggleHud: () => { hud += 1; },
  });
  // Avanza de a poco para que timeouts e intervalos se intercalen como en el navegador.
  const advance = (ms) => { for (let done = 0; done < ms; done += 5) t.mock.timers.tick(5); };
  const script = () => sent.filter((msg) => msg.type !== "level");
  return { driver, sent, advance, script, hudCount: () => hud };
}

test("las frases de ejemplo: tres, y la última supera las 40 palabras", () => {
  assert.equal(SAMPLE_PHRASES.length, 3);
  assert.ok(SAMPLE_PHRASES[2].split(" ").length > 40);
  assert.ok(SAMPLE_PHRASES[0].split(" ").length <= 40);
});

test("fakeLevel queda entre 0.2 y 1", () => {
  for (let t = 0; t < 5000; t += 37) {
    const v = fakeLevel(t);
    assert.ok(v >= 0.2 && v <= 1, `fakeLevel(${t}) = ${v}`);
  }
});

test("las teclas 1 a 6 mandan cada estado", (t) => {
  const { driver, sent } = setup(t);
  for (const key of ["1", "2", "3", "4", "5", "6"]) assert.equal(driver.handleKey(key), true);
  assert.deepEqual(sent.map((msg) => msg.state),
    ["idle", "listening", "thinking", "ready", "speaking", "offline"]);
});

test("K manda corte, T rota el tema, D alterna el HUD, otra tecla no hace nada", (t) => {
  const { driver, sent, hudCount } = setup(t);
  driver.handleKey("K");
  driver.handleKey("t");
  driver.handleKey("t");
  driver.handleKey("t");
  driver.handleKey("d");
  assert.equal(driver.handleKey("x"), false);
  assert.equal(driver.handleKey("Shift"), false);
  assert.deepEqual(sent, [
    { type: "cut" },
    { type: "theme", theme: "papel" },
    { type: "theme", theme: "senal" },
    { type: "theme", theme: "noche" },
  ]);
  assert.equal(hudCount(), 1);
});

test("espacio corre el ciclo completo en orden y termina en idle", (t) => {
  const { driver, sent, advance, script } = setup(t);
  const words = SAMPLE_PHRASES[0].split(" ");
  driver.handleKey(" ");
  advance(LEAD_MS + (words.length - 1) * WORD_MS + HOLD_MS + 10);
  assert.deepEqual(script(), [
    { type: "state", state: "listening" },
    { type: "state", state: "thinking" },
    { type: "state", state: "ready" },
    { type: "speak", words },
    ...words.map((_, i) => ({ type: "word", i })),
    { type: "state", state: "idle" },
  ]);
  const levels = sent.filter((msg) => msg.type === "level");
  assert.ok(levels.length > 20, "debería simular el nivel de voz mientras habla");
  const count = sent.length;
  advance(3000);
  assert.equal(sent.length, count, "después de idle no manda nada más");
});

test("con la frase larga nunca avanza más allá del tope de palabras", (t) => {
  const { driver, advance, script } = setup(t);
  driver.handleKey(" ");
  advance(60000);
  driver.handleKey(" ");
  advance(60000);
  driver.handleKey(" ");
  advance(60000);
  const indices = script().filter((msg) => msg.type === "word").map((msg) => msg.i);
  const longest = Math.max(...SAMPLE_PHRASES.map((phrase) => phrase.split(" ").length));
  assert.equal(Math.max(...indices), Math.min(longest, MAX_WORDS) - 1);
});

test("el corte cancela el ciclo en curso", (t) => {
  const { driver, sent, advance } = setup(t);
  driver.handleKey(" ");
  advance(LEAD_MS + 600);
  driver.handleKey("k");
  const count = sent.length;
  assert.deepEqual(sent.at(-1), { type: "cut" });
  advance(20000);
  assert.equal(sent.length, count);
});

test("el modo demo repite el ciclo con la frase siguiente", (t) => {
  const { driver, advance, script } = setup(t);
  const first = SAMPLE_PHRASES[0].split(" ");
  driver.startDemo();
  advance(LEAD_MS + (first.length - 1) * WORD_MS + HOLD_MS + DEMO_GAP_MS + LEAD_MS + 50);
  const spoken = script().filter((msg) => msg.type === "speak");
  assert.equal(spoken.length, 2);
  assert.deepEqual(spoken[1].words, SAMPLE_PHRASES[1].split(" "));
});
