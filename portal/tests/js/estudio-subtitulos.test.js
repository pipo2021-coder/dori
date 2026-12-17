// Subtítulos al ritmo de la voz (2026-09-24): antes el overlay pintaba cada delta de
// texto apenas llegaba — el texto se adelantaba segundos a lo que DORI decía.
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadEstudio } from "./estudio-harness.js";

const FRASE = "Hola mesa, hoy abre la portada con el diésel.";

test("sin audio no hay subtítulo, y con audio las palabras salen al ritmo de la voz", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();
  h.emit({ type: "response.created" });
  await h.settle();

  h.emit({ type: "response.output_audio_transcript.delta", delta: FRASE });
  assert.deepEqual(await h.overlayWords(), [], "el texto llegó, pero todavía no suena nada");

  h.emit({ type: "output_audio_buffer.started" });
  const first = await h.overlayWords();
  assert.ok(first.length >= 1 && first.length <= 2, `recién empieza: ${first.join(" ")}`);

  h.advanceClock(2000); // 2 s de voz a 15 c/s ≈ 30 caracteres
  const later = await h.overlayWords();
  assert.ok(later.length >= 6 && later.length <= 8, `a los 2 s: ${later.join(" ")}`);
  assert.deepEqual(later, FRASE.split(" ").slice(0, later.length));
});

test("Silenciar corta el subtítulo aunque el reloj siga corriendo", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();
  h.emit({ type: "response.created" });
  await h.settle();
  h.emit({ type: "response.output_audio_transcript.delta", delta: FRASE });
  h.emit({ type: "output_audio_buffer.started" });
  await h.overlayWords();

  h.el("silenciar").dispatch("click");
  await h.settle();
  const after = await h.overlayState();
  h.advanceClock(5000);
  assert.notEqual(await h.overlayState(), "speaking", "el reloj no reabre el subtítulo");
  assert.notEqual(after, "speaking");
});
