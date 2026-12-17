import test from "node:test";
import assert from "node:assert/strict";
import { createFpsMeter } from "../src/fps.js";

// Simula frames cada stepMs entre from y to (inclusive) y devuelve la última lectura.
function run(meter, from, to, stepMs) {
  let reading = { fps: 0, min: 0 };
  for (let now = from; now <= to; now += stepMs) reading = meter.tick(now);
  return reading;
}

test("sin un segundo completo todavía no hay lectura", () => {
  assert.deepEqual(run(createFpsMeter(), 0, 500, 20), { fps: 0, min: 0 });
});

test("mide 50 fps con frames cada 20 ms", () => {
  assert.deepEqual(run(createFpsMeter(), 0, 3000, 20), { fps: 50, min: 50 });
});

test("min recuerda la caída dentro de la ventana", () => {
  const meter = createFpsMeter();
  run(meter, 0, 2000, 20);
  run(meter, 2040, 3000, 40);
  const reading = run(meter, 3020, 5000, 20);
  assert.equal(reading.fps, 50);
  assert.ok(reading.min <= 26, `min fue ${reading.min}`);
});

test("la caída sale de la ventana cuando pasa el tiempo", () => {
  const meter = createFpsMeter(3);
  run(meter, 0, 1000, 40);
  const reading = run(meter, 1020, 6000, 20);
  assert.equal(reading.min, 50);
});
