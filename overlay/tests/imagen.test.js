import test from "node:test";
import assert from "node:assert/strict";
import { nextImage, createImagePoller, createImageApplier } from "../src/imagen.js";

test("nextImage detecta cambios y conserva lo anterior si el portal no responde", () => {
  const none = { id: null, url: null };
  assert.deepEqual(nextImage(none, { imagen_id: null, url: null }), { id: null, url: null, changed: false });
  const shown = nextImage(none, { imagen_id: 3, url: "/overlay/imagenes/3.webp" });
  assert.deepEqual(shown, { id: 3, url: "/overlay/imagenes/3.webp", changed: true });
  assert.deepEqual(nextImage(shown, { imagen_id: 3, url: "/overlay/imagenes/3.webp" }), { id: 3, url: "/overlay/imagenes/3.webp", changed: false });
  assert.deepEqual(nextImage(shown, null), { id: 3, url: "/overlay/imagenes/3.webp", changed: false });
  assert.deepEqual(nextImage(shown, { imagen_id: null, url: null }), { id: null, url: null, changed: true });
});

// Doble mínimo de un <img>: classList con visible booleano legible por los tests, y
// addEventListener/removeEventListener a mano (sin EventTarget real) para simular
// transitionend.
function makeImgDouble() {
  const listeners = {};
  return {
    hidden: true,
    src: "",
    classList: {
      visible: false,
      add(c) { if (c === "visible") this.visible = true; },
      remove(c) { if (c === "visible") this.visible = false; },
    },
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter((f) => f !== fn); },
    _fire(type) { (listeners[type] || []).slice().forEach((fn) => fn()); },
  };
}

function makePollerHarness(overrides = {}) {
  const el = makeImgDouble();
  const calls = [];
  const timers = [];
  const rafCallbacks = [];
  const timeouts = [];
  const poller = createImagePoller({
    el,
    intervalMs: 10,
    fetchJson: async (url) => { calls.push(url); return overrides.payload; },
    setInterval: (fn) => { timers.push(fn); return 1; },
    clearInterval: () => { timers.length = 0; },
    requestAnimationFrame: (fn) => { rafCallbacks.push(fn); return rafCallbacks.length; },
    setTimeout: (fn, ms) => { timeouts.push({ fn, ms }); return timeouts.length; },
    clearTimeout: (id) => { timeouts[id - 1] = null; },
    ...overrides.pollerOverrides,
  });
  return { el, calls, timers, rafCallbacks, timeouts, poller };
}

test("createImagePoller: start() dispara un tick inmediato, sin esperar el primer intervalo", async () => {
  const { calls, timers, poller } = makePollerHarness({ payload: { imagen_id: null, url: null } });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(calls, ["/overlay/imagen"]);
  assert.equal(timers.length, 1, "también programa el sondeo por intervalo, para después del primero");
  poller.stop();
});

test("createImagePoller: un tick que tarda no se solapa con el siguiente (guarda de reentrada)", async () => {
  const calls = [];
  let resolveFetch;
  const el = makeImgDouble();
  const timers = [];
  const poller = createImagePoller({
    el, intervalMs: 10,
    fetchJson: (url) => { calls.push(url); return new Promise((resolve) => { resolveFetch = resolve; }); },
    setInterval: (fn) => { timers.push(fn); return 1; }, clearInterval: () => { timers.length = 0; },
  });
  poller.start();
  await Promise.resolve();
  assert.equal(calls.length, 1, "start() ya disparó el tick inmediato");
  // El intervalo "dispara" mientras el primer tick sigue esperando fetchJson: el guard
  // de reentrada tiene que ignorarlo, no encolar un segundo fetch superpuesto.
  timers[0]();
  await Promise.resolve();
  assert.equal(calls.length, 1, "un tick en curso no puede solaparse con el siguiente");
  resolveFetch({ imagen_id: null, url: null });
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  // Libre de nuevo: el próximo tick del intervalo sí pega.
  timers[0]();
  await Promise.resolve();
  assert.equal(calls.length, 2);
  poller.stop();
});

test("createImagePoller: mostrar anima — hidden se saca ya, la clase visible recién en el próximo frame", async () => {
  const { el, rafCallbacks, poller } = makePollerHarness({ payload: { imagen_id: 5, url: "/overlay/imagenes/5.webp" } });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(el.hidden, false, "hidden se saca ya: la imagen tiene que estar en el DOM antes de animar");
  assert.equal(el.src, "/overlay/imagenes/5.webp");
  assert.equal(el.classList.visible, false, "todavía no: si se agrega en el mismo tick que hidden=false, el navegador colapsa los dos cambios y la transición nunca se ve");
  assert.equal(rafCallbacks.length, 1);
  rafCallbacks[0]();
  assert.equal(el.classList.visible, true);
  poller.stop();
});

test("createImagePoller: ocultar anima — espera transitionend antes de poner hidden", async () => {
  let payload = { imagen_id: 5, url: "/overlay/imagenes/5.webp" };
  const { el, timers, rafCallbacks, poller } = makePollerHarness({ get payload() { return payload; } });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  rafCallbacks[0](); // termina de "mostrar" antes de retirarla, como en el uso real.
  assert.equal(el.hidden, false);

  payload = { imagen_id: null, url: null };
  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(el.classList.visible, false, "la clase se saca ya: arranca el fundido");
  assert.equal(el.hidden, false, "todavía tiene que verse mientras se desvanece");
  el._fire("transitionend");
  assert.equal(el.hidden, true);
  poller.stop();
});

test("createImagePoller: si transitionend nunca llega, el respaldo de 500ms pone hidden igual", async () => {
  let payload = { imagen_id: 5, url: "/overlay/imagenes/5.webp" };
  const { el, timers, timeouts, poller } = makePollerHarness({ get payload() { return payload; } });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(el.hidden, false);

  payload = { imagen_id: null, url: null };
  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(el.hidden, false);
  const fallback = timeouts.find((t) => t && t.ms === 500);
  assert.ok(fallback, "tiene que haber un respaldo de 500ms");
  fallback.fn();
  assert.equal(el.hidden, true);
  // transitionend llegando DESPUÉS del respaldo no puede explotar (ya se resolvió).
  assert.doesNotThrow(() => el._fire("transitionend"));
  poller.stop();
});

test("createImagePoller se detiene: no quedan intervalos corriendo", async () => {
  const { timers, poller } = makePollerHarness({ payload: { imagen_id: null, url: null } });
  poller.start();
  await Promise.resolve(); await Promise.resolve();
  poller.stop();
  assert.equal(timers.length, 0);
});

// Ronda 2, minor E: si una imagen nueva aparece MIENTRAS la anterior todavía se está
// desvaneciendo (transitionend/respaldo pendientes), mostrar la nueva tiene que
// cancelar ese hide en curso — si no, el hide viejo podía terminar más tarde y poner
// hidden=true sobre la imagen NUEVA que ya se estaba mostrando.
test("createImagePoller: mostrar una imagen nueva cancela un hide pendiente de la anterior", async () => {
  let payload = { imagen_id: 5, url: "/overlay/imagenes/5.webp" };
  const { el, timers, rafCallbacks, timeouts, poller } = makePollerHarness({ get payload() { return payload; } });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  rafCallbacks[0]();
  assert.equal(el.hidden, false);

  payload = { imagen_id: null, url: null }; // arranca a ocultar...
  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(el.classList.visible, false, "el fundido arrancó");
  assert.equal(el.hidden, false, "pero todavía no terminó");

  payload = { imagen_id: 8, url: "/overlay/imagenes/8.webp" }; // ...y antes de terminar, aparece una nueva
  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(el.hidden, false, "la imagen nueva tiene que quedar visible");
  assert.equal(el.src, "/overlay/imagenes/8.webp");

  // El respaldo o el transitionend del hide VIEJO, si llegaran tarde, no pueden tapar
  // la imagen nueva.
  const staleFallback = timeouts.find((t) => t && t.ms === 500);
  if (staleFallback) staleFallback.fn();
  el._fire("transitionend");
  assert.equal(el.hidden, false, "un hide viejo que llega tarde no puede ocultar la imagen nueva");
  poller.stop();
});

test("createImagePoller: stop() cancela el respaldo de un hide en curso", async () => {
  let payload = { imagen_id: 5, url: "/overlay/imagenes/5.webp" };
  const { el, timers, rafCallbacks, timeouts, poller } = makePollerHarness({ get payload() { return payload; } });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  rafCallbacks[0]();
  payload = { imagen_id: null, url: null };
  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.equal(el.hidden, false, "el fundido está en curso");
  const fallbackIndex = timeouts.findIndex((t) => t && t.ms === 500);
  assert.ok(fallbackIndex >= 0, "tiene que haber un respaldo de 500ms pendiente");
  poller.stop();
  assert.equal(timeouts[fallbackIndex], null, "stop() tiene que cancelar el respaldo del hide en curso, no dejarlo suelto");
});

// Ronda 2, minor B: createImagePoller ya sabe cuándo cambió — main.js lo usa para
// correr la constelación cuando hay imagen (ver overlay.css, html.con-imagen #sky).
test("createImagePoller llama onChange(url) al mostrar y onChange(null) al ocultar", async () => {
  const changes = [];
  let payload = { imagen_id: 5, url: "/overlay/imagenes/5.webp" };
  const { timers, poller } = makePollerHarness({
    get payload() { return payload; },
    pollerOverrides: { onChange: (url) => changes.push(url) },
  });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(changes, ["/overlay/imagenes/5.webp"]);

  payload = { imagen_id: null, url: null };
  timers[0]();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(changes, ["/overlay/imagenes/5.webp", null]);
  poller.stop();
});

test("createImagePoller sin onChange no explota (es opcional)", async () => {
  const { el, poller } = makePollerHarness({ payload: { imagen_id: 5, url: "/overlay/imagenes/5.webp" } });
  poller.start();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  // Minor (revisión final): no alcanza con que no tire — sin onChange, el poller
  // tiene que seguir mostrando la imagen igual (onChange es un aviso aparte, no una
  // condición para que showNow() corra).
  assert.equal(el.src, "/overlay/imagenes/5.webp");
  poller.stop();
});

// Escucha continua (Task 3): createImageApplier es lo que usa bridge.js — ya recibe la
// url resuelta (viene en el mismo payload de /overlay/estado), sin sondear aparte.
function makeApplierHarness(overrides = {}) {
  const el = makeImgDouble();
  const rafCallbacks = [];
  const timeouts = [];
  const applier = createImageApplier({
    el,
    requestAnimationFrame: (fn) => { rafCallbacks.push(fn); return rafCallbacks.length; },
    setTimeout: (fn, ms) => { timeouts.push({ fn, ms }); return timeouts.length; },
    clearTimeout: (id) => { timeouts[id - 1] = null; },
    ...overrides,
  });
  return { el, rafCallbacks, timeouts, applier };
}

test("createImageApplier.applyImage muestra, oculta y no repite si la url no cambió", () => {
  const { el, rafCallbacks, applier } = makeApplierHarness();
  assert.equal(applier.applyImage("/overlay/imagenes/5.webp"), true);
  assert.equal(el.hidden, false);
  assert.equal(el.src, "/overlay/imagenes/5.webp");
  assert.equal(el.classList.visible, false, "la clase visible espera al próximo frame");
  rafCallbacks[0]();
  assert.equal(el.classList.visible, true);

  assert.equal(applier.applyImage("/overlay/imagenes/5.webp"), false, "misma url: no vuelve a animar");

  assert.equal(applier.applyImage(null), true);
  assert.equal(el.classList.visible, false, "ocultar arranca el fundido ya");
  el._fire("transitionend");
  assert.equal(el.hidden, true);

  assert.equal(applier.applyImage(null), false, "ya estaba oculta: no repite");
});

test("createImageApplier.applyImage llama onChange y stop() cancela un hide pendiente", () => {
  const changes = [];
  const { el, timeouts, applier } = makeApplierHarness({ onChange: (url) => changes.push(url) });
  applier.applyImage("/overlay/imagenes/9.webp");
  assert.deepEqual(changes, ["/overlay/imagenes/9.webp"]);
  applier.applyImage(null);
  assert.deepEqual(changes, ["/overlay/imagenes/9.webp", null]);
  assert.equal(el.hidden, false, "el fundido está en curso");
  const fallbackIndex = timeouts.findIndex((t) => t && t.ms === 500);
  assert.ok(fallbackIndex >= 0);
  applier.stop();
  assert.equal(timeouts[fallbackIndex], null, "stop() cancela el respaldo pendiente");
});
