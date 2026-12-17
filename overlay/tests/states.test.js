import test from "node:test";
import assert from "node:assert/strict";
import { STATES, MAX_WORDS, clamp, initialState, reduce } from "../src/states.js";

const speaking = (words = ["hola", "mesa", "linda"]) =>
  reduce(initialState(), { type: "speak", words }, 0);

test("estado inicial", () => {
  assert.deepEqual(initialState(), {
    state: "idle", theme: "noche", words: [], wordIndex: -1, level: 0, cutAt: 0,
  });
  assert.equal(initialState("papel").theme, "papel");
});

test("STATES tiene los seis estados en el orden de las teclas", () => {
  assert.deepEqual(STATES, ["idle", "listening", "thinking", "ready", "speaking", "offline"]);
});

test("clamp acota", () => {
  assert.equal(clamp(5, 0, 1), 1);
  assert.equal(clamp(-5, 0, 1), 0);
  assert.equal(clamp(0.5, 0, 1), 0.5);
});

test("state cambia a cualquier estado conocido, sin validar transiciones", () => {
  for (const state of STATES.filter((s) => s !== "idle")) {
    assert.equal(reduce(initialState(), { type: "state", state }, 0).state, state);
  }
  const ready = reduce(initialState(), { type: "state", state: "ready" }, 0);
  assert.equal(reduce(ready, { type: "state", state: "listening" }, 0).state, "listening");
});

test("state desconocido o repetido devuelve el mismo objeto", () => {
  const s = initialState();
  assert.equal(reduce(s, { type: "state", state: "bailando" }, 0), s);
  assert.equal(reduce(s, { type: "state", state: "idle" }, 0), s);
});

test("speak entra a speaking con la frase y sin palabra actual", () => {
  const s = speaking();
  assert.equal(s.state, "speaking");
  assert.deepEqual(s.words, ["hola", "mesa", "linda"]);
  assert.equal(s.wordIndex, -1);
});

test("speak con estado explícito lo respeta (Important 4, revisión final: 'thinking' con frase puente)", () => {
  // Mientras DORI busca con una herramienta, el estudio manda la frase ya dicha CON
  // estado "thinking": el overlay no puede volver a decir "al aire" por eso.
  const s = reduce(initialState(), { type: "speak", words: ["dame", "un", "segundo"], state: "thinking" }, 0);
  assert.equal(s.state, "thinking");
  assert.deepEqual(s.words, ["dame", "un", "segundo"]);
});

test("speak sin estado (driver de teclado) sigue entrando a speaking; uno desconocido no se acepta", () => {
  assert.equal(reduce(initialState(), { type: "speak", words: ["hola"] }, 0).state, "speaking");
  assert.equal(reduce(initialState(), { type: "speak", words: ["hola"], state: "volando" }, 0).state, "speaking");
  assert.equal(reduce(initialState(), { type: "speak", words: ["hola"], state: 7 }, 0).state, "speaking");
});

test("speak con wordIndex explícito lo usa (Important 1, ronda 1: el puente manda la frase ya dicha entera)", () => {
  const s = reduce(initialState(), { type: "speak", words: ["hola", "mesa", "linda"], wordIndex: 2 }, 0);
  assert.equal(s.wordIndex, 2);
});

test("speak con wordIndex se acota al rango real de las palabras (después de truncar/filtrar)", () => {
  const many = Array.from({ length: MAX_WORDS + 15 }, (_, i) => `p${i}`);
  const trunc = reduce(initialState(), { type: "speak", words: many, wordIndex: 999 }, 0);
  assert.equal(trunc.wordIndex, MAX_WORDS - 1);
  const negativo = reduce(initialState(), { type: "speak", words: ["a", "b"], wordIndex: -50 }, 0);
  assert.equal(negativo.wordIndex, -1);
  const vacio = reduce(initialState(), { type: "speak", words: ["   ", "\n"], wordIndex: 5 }, 0);
  assert.equal(vacio.wordIndex, -1, "sin palabras después de filtrar, el índice no puede quedar en 0");
});

test("speak sin wordIndex (o no numérico) sigue en -1, como el driver de teclado de siempre", () => {
  assert.equal(reduce(initialState(), { type: "speak", words: ["hola"] }, 0).wordIndex, -1);
  assert.equal(reduce(initialState(), { type: "speak", words: ["hola"], wordIndex: "x" }, 0).wordIndex, -1);
  assert.equal(reduce(initialState(), { type: "speak", words: ["hola"], wordIndex: NaN }, 0).wordIndex, -1);
});

test("speak trunca a MAX_WORDS palabras y descarta lo que no es texto", () => {
  const many = Array.from({ length: MAX_WORDS + 15 }, (_, i) => `p${i}`);
  assert.equal(reduce(initialState(), { type: "speak", words: many }, 0).words.length, MAX_WORDS);
  const dirty = reduce(initialState(), { type: "speak", words: ["a", "", 7, null, "b"] }, 0);
  assert.deepEqual(dirty.words, ["a", "b"]);
});

test("speak normaliza: un miembro con espacios en blanco son varias palabras", () => {
  const cases = [
    ["uno\ndos tres"],
    ["uno\tdos\ttres"],
    ["uno  dos   tres"],
    ["uno\u00a0dos\u00a0tres"],
    ["  uno ", "dos\ntres  "],
  ];
  for (const words of cases) {
    const s = reduce(initialState(), { type: "speak", words }, 0);
    assert.deepEqual(s.words, ["uno", "dos", "tres"], JSON.stringify(words));
  }
});

test("el tope de palabras cuenta palabras, no miembros del array", () => {
  const block = Array.from({ length: MAX_WORDS }, (_, i) => `p${i}`).join(" ");
  const s = reduce(initialState(), { type: "speak", words: [block, block, block] }, 0);
  assert.equal(s.words.length, MAX_WORDS);
  assert.ok(s.words.every((word) => !/\s/u.test(word)));
});

test("miembros de solo espacios no dejan palabras", () => {
  const s = reduce(initialState(), { type: "speak", words: ["   ", "\n\t", "\u00a0"] }, 0);
  assert.deepEqual(s.words, []);
});

test("speak sin array de palabras se ignora", () => {
  const s = initialState();
  assert.equal(reduce(s, { type: "speak", words: "hola" }, 0), s);
});

test("word avanza y se acota al rango de la frase", () => {
  const s = speaking();
  assert.equal(reduce(s, { type: "word", i: 1 }, 0).wordIndex, 1);
  assert.equal(reduce(s, { type: "word", i: 99 }, 0).wordIndex, 2);
  assert.equal(reduce(s, { type: "word", i: -4 }, 0).wordIndex, 0);
  assert.equal(reduce(s, { type: "word", i: "x" }, 0), s);
});

test("word fuera de speaking se ignora", () => {
  const s = initialState();
  assert.equal(reduce(s, { type: "word", i: 1 }, 0), s);
});

test("level se acota a 0-1 y fuera de speaking se ignora", () => {
  const s = speaking();
  assert.equal(reduce(s, { type: "level", v: 0.4 }, 0).level, 0.4);
  assert.equal(reduce(s, { type: "level", v: 7 }, 0).level, 1);
  assert.equal(reduce(s, { type: "level", v: -1 }, 0).level, 0);
  assert.equal(reduce(s, { type: "level", v: NaN }, 0), s);
  const idle = initialState();
  assert.equal(reduce(idle, { type: "level", v: 0.4 }, 0), idle);
});

test("salir de speaking por state descarta la frase y el nivel", () => {
  let s = reduce(speaking(), { type: "word", i: 1 }, 0);
  s = reduce(s, { type: "level", v: 0.8 }, 0);
  const out = reduce(s, { type: "state", state: "idle" }, 0);
  assert.deepEqual(out.words, []);
  assert.equal(out.wordIndex, -1);
  assert.equal(out.level, 0);
});

test("clear borra la frase sin tocar el estado (a diferencia de cut)", () => {
  const s = reduce(speaking(), { type: "word", i: 1 }, 0);
  const withLevel = reduce(s, { type: "level", v: 0.6 }, 0);
  const out = reduce(withLevel, { type: "clear" }, 0);
  assert.equal(out.state, "speaking");
  assert.deepEqual(out.words, []);
  assert.equal(out.wordIndex, -1);
  assert.equal(out.level, 0);
});

test("clear sobre un estado ya limpio devuelve el mismo objeto", () => {
  const idle = initialState();
  assert.equal(reduce(idle, { type: "clear" }, 0), idle);
});

test("cut desde cualquier estado deja idle limpio y registra el instante", () => {
  for (const state of STATES) {
    let s = reduce(initialState(), { type: "state", state }, 0);
    if (state === "speaking") s = reduce(speaking(), { type: "level", v: 0.9 }, 0);
    const out = reduce(s, { type: "cut" }, 1234);
    assert.equal(out.state, "idle");
    assert.deepEqual(out.words, []);
    assert.equal(out.wordIndex, -1);
    assert.equal(out.level, 0);
    assert.equal(out.cutAt, 1234);
  }
});

test("theme cambia solo a temas conocidos", () => {
  const s = initialState();
  assert.equal(reduce(s, { type: "theme", theme: "senal" }, 0).theme, "senal");
  assert.equal(reduce(s, { type: "theme", theme: "fucsia" }, 0), s);
  assert.equal(reduce(s, { type: "theme", theme: "noche" }, 0), s);
});

test("mensajes malformados devuelven el mismo objeto", () => {
  const s = initialState();
  for (const msg of [null, undefined, 42, "cut", {}, { type: "volar" }, []]) {
    assert.equal(reduce(s, msg, 0), s);
  }
});


test("una lectura larga (hasta 120 palabras, regla de aire 2) entra entera en el subtítulo", () => {
  assert.ok(MAX_WORDS >= 120, `MAX_WORDS = ${MAX_WORDS}`);
});
