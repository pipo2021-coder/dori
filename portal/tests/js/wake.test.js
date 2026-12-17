import { test } from "node:test";
import assert from "node:assert/strict";
import { onlyWakeWords, detect, containsWake } from "../../dori_portal/static/estudio/wake.js";

const VARIANTS = ["dori", "dory", "doris"];

test("detect dispara con cualquier variante, como palabra suelta", () => {
  for (const variant of VARIANTS) {
    assert.equal(detect(`che ${variant}, contame algo`, VARIANTS).triggered, true, variant);
  }
});

test("detect no dispara si la palabra está pegada a otra (adorimos, doristo)", () => {
  assert.equal(detect("estabamos todos adorimos con la charla", VARIANTS).triggered, false);
  assert.equal(detect("doristo no es nada conocido", VARIANTS).triggered, false);
  assert.equal(detect("el doradori no existe", VARIANTS).triggered, false);
});

test("detect ignora acentos y mayúsculas: Dorí dispara igual que dori", () => {
  assert.equal(detect("che Dorí, contame algo", VARIANTS).triggered, true);
  assert.equal(detect("DORÍ!", VARIANTS).triggered, true);
  assert.equal(detect("¿DORY estás ahí?", VARIANTS).triggered, true);
});

test("detect tolera puntuación pegada a la palabra", () => {
  assert.equal(detect("dori, ¿qué hora es?", VARIANTS).triggered, true);
  assert.equal(detect("(dori)", VARIANTS).triggered, true);
  assert.equal(detect("¡dori!", VARIANTS).triggered, true);
  assert.equal(detect("dori.", VARIANTS).triggered, true);
  assert.equal(detect("...dori...", VARIANTS).triggered, true);
});

test("detect: question es siempre la frase original completa, dispare o no", () => {
  const con = "Dori, ¿qué hora es?";
  assert.equal(detect(con, VARIANTS).question, con);
  const sin = "no la nombramos en esta frase";
  assert.equal(detect(sin, VARIANTS).question, sin);
});

test("detect con texto vacío o solo espacios no dispara", () => {
  assert.deepEqual(detect("", VARIANTS), { triggered: false, question: "" });
  assert.deepEqual(detect("   ", VARIANTS), { triggered: false, question: "   " });
});

test("detect sin variantes (o variantes vacías) nunca dispara", () => {
  assert.equal(detect("dori, hola", []).triggered, false);
  assert.equal(detect("dori, hola", undefined).triggered, false);
});

test("containsWake es el booleano equivalente a detect(...).triggered", () => {
  assert.equal(containsWake("che dori, contame", VARIANTS), true);
  assert.equal(containsWake("adorimos a los perros", VARIANTS), false);
  assert.equal(containsWake("Dorí anda por ahí", VARIANTS), true);
});

test("una variante en medio de otras palabras normales dispara una sola vez que sea real", () => {
  const { triggered, question } = detect("bueno dori dejame preguntarte algo", VARIANTS);
  assert.equal(triggered, true);
  assert.equal(question, "bueno dori dejame preguntarte algo");
});

test("onlyWakeWords: el nombre repetido sin nada más es alucinación, no una pregunta", () => {
  assert.equal(onlyWakeWords("Dori, Dory, Doris.", VARIANTS), true);
  assert.equal(onlyWakeWords("dori dori dori", VARIANTS), true);
  assert.equal(onlyWakeWords("¡Dori!", VARIANTS), true);
  assert.equal(onlyWakeWords("Dori, ¿qué hora es?", VARIANTS), false);
  assert.equal(onlyWakeWords("", VARIANTS), false);
  assert.equal(onlyWakeWords("hola", VARIANTS), false);
});
