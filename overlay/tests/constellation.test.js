import test from "node:test";
import assert from "node:assert/strict";
import {
  POINT_COUNT, REF_SIZE, BEAT_MS, CUT_FRESH_MS, CUT_COOLDOWN_MS,
  stateParams, hexToRgb, beatPulse, unitScale, shouldKick,
} from "../src/constellation.js";

test("constantes de la spec", () => {
  assert.equal(POINT_COUNT, 46);
  assert.equal(REF_SIZE, 640);
});

test("focus por estado: nube en idle, anillo cerrado en ready y speaking", () => {
  assert.equal(stateParams("idle").focus, 0);
  assert.equal(stateParams("listening").focus, 0.55);
  assert.equal(stateParams("thinking").focus, 0.85);
  assert.equal(stateParams("ready").focus, 1);
  assert.equal(stateParams("speaking").focus, 1);
});

test("thinking es el que gira más rápido", () => {
  const spins = ["idle", "listening", "ready", "speaking", "offline"].map((s) => stateParams(s).spin);
  assert.ok(spins.every((spin) => spin < stateParams("thinking").spin));
});

test("offline atenúa y casi frena", () => {
  assert.equal(stateParams("offline").dim, 0.3);
  assert.ok(stateParams("offline").drift < 0.2);
  assert.equal(stateParams("idle").dim, 1);
});

test("estado desconocido usa los parámetros de idle", () => {
  assert.deepEqual(stateParams("bailando"), stateParams("idle"));
  assert.deepEqual(stateParams("toString"), stateParams("idle"));
});

test("hexToRgb", () => {
  assert.equal(hexToRgb("#ffb648"), "255,182,72");
  assert.equal(hexToRgb("#000000"), "0,0,0");
});

test("beatPulse arranca en 1 y decae dentro de cada latido", () => {
  assert.equal(beatPulse(0), 1);
  assert.equal(beatPulse(BEAT_MS), 1);
  assert.ok(beatPulse(BEAT_MS / 2) < 0.2);
  assert.ok(beatPulse(BEAT_MS - 1) > 0);
});

test("unitScale: 1 en la referencia 640x1080, limitado por el lado que ajusta", () => {
  assert.equal(unitScale(640, 1080), 1);
  assert.equal(unitScale(320, 1080), 0.5);
  assert.equal(unitScale(1920, 1080), (1080 * 0.6) / 640);
});

test("el impulso del corte se dispara con un corte reciente y sin impulso previo", () => {
  assert.equal(shouldKick(1000, 1000, -Infinity), true);
  assert.equal(shouldKick(1000, 1000 - (CUT_FRESH_MS - 1), -Infinity), true);
});

test("un corte viejo no dispara el impulso", () => {
  assert.equal(shouldKick(1000, 1000 - CUT_FRESH_MS, -Infinity), false);
  assert.equal(shouldKick(9000, 1000, -Infinity), false);
});

test("un cut reenviado enseguida no repite el impulso", () => {
  assert.equal(shouldKick(1100, 1100, 1000), false);
  assert.equal(shouldKick(1000 + CUT_COOLDOWN_MS - 1, 1000 + CUT_COOLDOWN_MS - 1, 1000), false);
  assert.equal(shouldKick(1000 + CUT_COOLDOWN_MS, 1000 + CUT_COOLDOWN_MS, 1000), true);
});
