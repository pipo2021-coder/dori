import test from "node:test";
import assert from "node:assert/strict";
import { normalizeState, createBridge } from "../src/bridge.js";

// ---- normalizeState (pura) --------------------------------------------------------

test("normalizeState devuelve el estado normalizado para un payload válido", () => {
  const out = normalizeState({
    state: "speaking",
    words: ["hola", "mesa"],
    theme: "papel",
    imagen_id: 5,
    url: "/overlay/imagenes/5.webp",
    algo_desconocido: "se ignora",
  });
  assert.deepEqual(out, { state: "speaking", words: ["hola", "mesa"], theme: "papel", imageId: 5 });
});

test("normalizeState: state fuera de los seis conocidos → null", () => {
  assert.equal(normalizeState({ state: "bailando", words: [] }), null);
  assert.equal(normalizeState({ words: [] }), null);
  assert.equal(normalizeState(null), null);
  assert.equal(normalizeState("speaking"), null);
});

test("normalizeState: words que no es lista se normaliza a []", () => {
  const out = normalizeState({ state: "idle", words: "hola" });
  assert.deepEqual(out.words, []);
  const sinWords = normalizeState({ state: "idle" });
  assert.deepEqual(sinWords.words, []);
});

test("normalizeState: words filtra lo que no es string (minor, ronda 1)", () => {
  const out = normalizeState({ state: "idle", words: ["hola", 7, null, undefined, {}, "mesa", ["a"]] });
  assert.deepEqual(out.words, ["hola", "mesa"]);
});

// ---- createBridge: embebido (postMessage) ------------------------------------------

function makeEmbeddedHarness(overrides = {}) {
  const applied = [];
  let handler = null;
  let unsubscribed = false;
  const bridge = createBridge({
    apply: (action) => applied.push(action),
    embedded: true,
    origin: "https://dori.test",
    addMessageListener: (fn) => {
      handler = fn;
      return () => { unsubscribed = true; handler = null; };
    },
    ...overrides,
  });
  return {
    applied,
    bridge,
    fire: (data, origin = "https://dori.test") => handler({ origin, data }),
    get unsubscribed() { return unsubscribed; },
    get listening() { return handler !== null; },
  };
}

test("bridge embebido: acepta solo mensajes del origen correcto", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  h.fire({ type: "dori:estado", state: "listening", words: [] }, "https://otro-origen.test");
  assert.deepEqual(h.applied, []);
  h.fire({ type: "dori:estado", state: "listening", words: [] }, "https://dori.test");
  assert.deepEqual(h.applied, [{ type: "state", state: "listening" }, { type: "image", url: null }]);
});

test("bridge embebido: ignora mensajes que no son type dori:estado", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  h.fire({ type: "otra-cosa", state: "listening" });
  assert.deepEqual(h.applied, []);
  h.fire(null);
  assert.deepEqual(h.applied, []);
});

test("bridge embebido: aplica state/speak/theme solo al cambiar", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  h.fire({ type: "dori:estado", state: "listening", words: [], theme: "noche" });
  // Primer payload: todo es "nuevo" contra el estado sin inicializar del puente, así
  // que state/theme/image (url ausente) se aplican una vez cada uno.
  assert.deepEqual(h.applied, [
    { type: "state", state: "listening" },
    { type: "theme", theme: "noche" },
    { type: "image", url: null },
  ]);

  h.applied.length = 0;
  h.fire({ type: "dori:estado", state: "listening", words: [], theme: "noche" });
  assert.deepEqual(h.applied, [], "nada cambió: no repite state, theme ni image");

  h.fire({ type: "dori:estado", state: "speaking", words: ["hola", "dori"], theme: "papel" });
  assert.deepEqual(h.applied, [
    { type: "state", state: "speaking" },
    // Important 1 (ronda 1): wordIndex = última palabra — el puente no tiene
    // temporización palabra por palabra, manda la frase entera ya dicha.
    { type: "speak", words: ["hola", "dori"], wordIndex: 1, state: "speaking" },
    { type: "theme", theme: "papel" },
  ]);

  h.applied.length = 0;
  h.fire({ type: "dori:estado", state: "speaking", words: ["hola", "dori"], theme: "papel" });
  // Important 2 (ronda 1): misma frase, mismo estado — no se reenvía speak (no hay
  // reinicio de la animación en cada payload, solo cuando el contenido cambia).
  assert.deepEqual(h.applied, [], "misma frase: no vuelve a mandar speak");
});

test("bridge embebido: words vacías con el mismo state manda clear (el cambio de state ya limpia solo)", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  h.fire({ type: "dori:estado", state: "speaking", words: ["hola"] });
  h.applied.length = 0;

  h.fire({ type: "dori:estado", state: "speaking", words: [] });
  assert.deepEqual(h.applied, [{ type: "clear" }], "mismo state, la frase se fue: clear explícito");

  h.applied.length = 0;
  h.fire({ type: "dori:estado", state: "listening", words: [] });
  assert.deepEqual(h.applied, [{ type: "state", state: "listening" }], "cambió de state: ese solo ya limpia, sin clear aparte");
});

test("bridge embebido: last.words no se desincroniza con un cambio de estado en el medio (Important 3, ronda 1)", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  // speaking con "hola dori" → sin_conexion (states.js descarta la frase solo) →
  // speaking otra vez con LAS MISMAS palabras. Sin el fix, sameWords las ve iguales
  // contra el last.words cacheado (que nunca se enteró del vaciado) y el segundo
  // "speak" nunca se manda — el subtítulo queda borrado para siempre.
  h.fire({ type: "dori:estado", state: "speaking", words: ["hola", "dori"] });
  h.applied.length = 0;

  h.fire({ type: "dori:estado", state: "offline", words: [] });
  assert.deepEqual(h.applied, [{ type: "state", state: "offline" }], "el cambio de estado ya limpia solo, sin clear aparte");
  h.applied.length = 0;

  h.fire({ type: "dori:estado", state: "speaking", words: ["hola", "dori"] });
  assert.deepEqual(h.applied, [
    { type: "state", state: "speaking" },
    { type: "speak", words: ["hola", "dori"], wordIndex: 1, state: "speaking" },
  ], "las mismas palabras de antes tienen que volver a mandarse: el estado las había vaciado de verdad");
});

test("bridge embebido: 'thinking' CON frase no se lee como 'al aire' (Important 4, revisión final)", () => {
  // El estudio empuja `thinking` con las palabras ya dichas mientras DORI busca con una
  // herramienta (la frase puente: "dame un segundo, lo busco"). El puente aplica el
  // estado y después la frase — si "speak" no llevara el estado, states.js lo pisaría
  // con "speaking" y en pantalla diría que DORI está al aire mientras espera la
  // búsqueda.
  const h = makeEmbeddedHarness();
  h.bridge.start();
  h.fire({ type: "dori:estado", state: "thinking", words: ["dame", "un", "segundo"] });
  assert.deepEqual(
    h.applied.filter((a) => a.type === "speak"),
    [{ type: "speak", words: ["dame", "un", "segundo"], wordIndex: 2, state: "thinking" }],
  );
});

test("bridge embebido: la imagen se aplica vía apply({type:'image', url}) y no repite si no cambió", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  h.fire({ type: "dori:estado", state: "idle", words: [], imagen_id: 3, url: "/overlay/imagenes/3.webp" });
  assert.ok(h.applied.some((a) => a.type === "image" && a.url === "/overlay/imagenes/3.webp"));

  h.applied.length = 0;
  h.fire({ type: "dori:estado", state: "idle", words: [], imagen_id: 3, url: "/overlay/imagenes/3.webp" });
  assert.equal(h.applied.some((a) => a.type === "image"), false, "misma imagen: no repite");
});

test("bridge embebido: la imagen dedupe por imagen_id (minor, ronda 1), no por la url exacta", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  h.fire({ type: "dori:estado", state: "idle", words: [], imagen_id: 3, url: "/overlay/imagenes/3.webp" });
  h.applied.length = 0;
  // Mismo imagen_id, url distinta (caso raro pero posible si el servidor cambia el
  // esquema de la url): no se considera "cambio" porque la clave real es el id.
  h.fire({ type: "dori:estado", state: "idle", words: [], imagen_id: 3, url: "/otra/ruta/3.webp" });
  assert.equal(h.applied.some((a) => a.type === "image"), false);

  h.fire({ type: "dori:estado", state: "idle", words: [], imagen_id: 4, url: "/overlay/imagenes/4.webp" });
  assert.ok(h.applied.some((a) => a.type === "image" && a.url === "/overlay/imagenes/4.webp"));
});

test("bridge embebido: un payload inválido (state desconocido) es totalmente inerte — ni imagen ni lastAt (minor, ronda 1)", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  assert.equal(h.bridge.lastAt, null);
  h.fire({ type: "dori:estado", state: "bailando", words: [], imagen_id: 9, url: "/overlay/imagenes/9.webp" });
  assert.deepEqual(h.applied, [], "state inválido: ni siquiera la imagen se aplica");
  assert.equal(h.bridge.lastAt, null, "tampoco se actualiza lastAt de un payload que no se aplicó");

  h.fire({ type: "dori:estado", state: "idle", words: [] });
  assert.notEqual(h.bridge.lastAt, null, "un payload válido sí lo actualiza, para contrastar con el caso anterior");
});

test("bridge embebido: stop() da de baja el listener", () => {
  const h = makeEmbeddedHarness();
  h.bridge.start();
  assert.equal(h.listening, true);
  h.bridge.stop();
  assert.equal(h.unsubscribed, true);
  assert.equal(h.listening, false);
});

// ---- createBridge: por sondeo -------------------------------------------------------

function makeSondeoHarness(overrides = {}) {
  const applied = [];
  const calls = [];
  const timers = [];
  const bridge = createBridge({
    apply: (action) => applied.push(action),
    embedded: false,
    intervalMs: 10,
    fetchJson: async (url) => { calls.push(url); return overrides.payload; },
    setInterval: (fn) => { timers.push(fn); return 1; },
    clearInterval: () => { timers.length = 0; },
    ...overrides.bridgeOverrides,
  });
  return { applied, calls, timers, bridge };
}

test("bridge por sondeo: llama a fetchJson(/overlay/estado) ya, y de nuevo cada intervalMs", async () => {
  const { applied, calls, timers, bridge } = makeSondeoHarness({ payload: { state: "listening", words: [] } });
  bridge.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(calls, ["/overlay/estado"]);
  assert.equal(timers.length, 1, "también programa el sondeo por intervalo, para después del primero");
  assert.deepEqual(applied, [{ type: "state", state: "listening" }, { type: "image", url: null }]);

  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(calls.length, 2);
  bridge.stop();
});

test("bridge por sondeo: si fetchJson falla o devuelve null, conserva lo último (no llama apply)", async () => {
  let payload = { state: "listening", words: [] };
  const { applied, timers, bridge } = makeSondeoHarness({
    get payload() { return payload; },
  });
  bridge.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(applied, [{ type: "state", state: "listening" }, { type: "image", url: null }]);

  payload = null;
  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(applied, [{ type: "state", state: "listening" }, { type: "image", url: null }], "sin payload nuevo: no se aplica nada más");
  bridge.stop();
});

test("bridge por sondeo: fetchJson que rechaza no rompe el ciclo", async () => {
  const { applied, timers, bridge } = makeSondeoHarness({
    bridgeOverrides: {
      fetchJson: async () => { throw new Error("red caída"); },
    },
  });
  bridge.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(applied, []);
  assert.doesNotThrow(() => timers[0]());
  bridge.stop();
});

test("bridge por sondeo: sin intervalMs (sin ?poll=) no arranca ningún sondeo", async () => {
  const { calls, timers, bridge } = makeSondeoHarness({
    payload: { state: "listening", words: [] },
    bridgeOverrides: { intervalMs: 0 },
  });
  bridge.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(calls, []);
  assert.equal(timers.length, 0);
});

test("bridge por sondeo: pasa un AbortSignal con timeout intervalMs*3 a fetchJson, si el runtime lo tiene (minor, ronda 1)", async () => {
  const calls = [];
  const bridge = createBridge({
    apply: () => {},
    embedded: false,
    intervalMs: 10,
    fetchJson: async (url, options) => { calls.push({ url, options }); return { state: "listening", words: [] }; },
    setInterval: () => 1,
    clearInterval: () => {},
  });
  bridge.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/overlay/estado");
  if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    assert.ok(calls[0].options, "con AbortSignal.timeout disponible, tiene que mandar options con signal");
    assert.ok(calls[0].options.signal instanceof AbortSignal);
  }
  bridge.stop();
});

test("bridge por sondeo: stop() limpia el intervalo, no quedan timers corriendo", async () => {
  const { timers, bridge } = makeSondeoHarness({ payload: { state: "listening", words: [] } });
  bridge.start();
  await Promise.resolve(); await Promise.resolve();
  bridge.stop();
  assert.equal(timers.length, 0);
});
