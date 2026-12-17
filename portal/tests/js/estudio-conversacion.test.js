// Conversación por botón (spec docs/superpowers/specs/2026-09-20-conversacion-por-boton-design.md
// §7): el ciclo completo de una conversación contra el estudio.js real. DORI oye todo
// el programa pero solo habla entre Hablar y Cortar; adentro responde sola a cada cosa
// que le dicen, sin que nadie apriete nada entre pregunta y pregunta.
import { test } from "node:test";
import assert from "node:assert/strict";
import { deferred, loadEstudio } from "./estudio-harness.js";

const userTexts = (h) =>
  h.sent
    .filter((event) => event.type === "conversation.item.create" && event.item.role === "user")
    .map((event) => event.item.content[0].text);
const systemTexts = (h) =>
  h.sent
    .filter((event) => event.type === "conversation.item.create" && event.item.role === "system")
    .map((event) => event.item.content[0].text);
const vadOf = (update) => update.session.audio.input.turn_detection;

test("Hablar mete el clon del micrófono en la voz, enciende el VAD y manda la hora", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  assert.equal(h.el("hablar").textContent, "Hablar");
  assert.equal(h.el("hablar").disabled, false, "con el programa escuchando se puede abrir");
  assert.equal(h.voiceSender.track, null, "antes de Hablar la voz no recibe audio");

  await h.talk();

  assert.equal(h.root.dataset.state, "conversando");
  assert.equal(h.el("hablar").textContent, "Terminar", "el mismo botón cierra");
  assert.equal(h.voiceSender.track, h.voiceMicTrack, "entra el CLON, no la pista de la sesión que oye");
  assert.notEqual(h.voiceMicTrack, h.micTrack, "son dos pistas distintas: un peer cada una");

  assert.equal(h.sessionUpdates.length, 1);
  assert.deepEqual(vadOf(h.sessionUpdates[0]), {
    type: "server_vad",
    create_response: true,
    interrupt_response: false,
  });
  assert.equal(h.sessionUpdates[0].session.type, "realtime");

  assert.equal(systemTexts(h).length, 1, "la hora entra una vez, al abrir");
  assert.match(systemTexts(h)[0], /Hora y fecha actuales del estudio: \d\d:\d\d del /);
  assert.equal(await h.overlayState(), "ready", "el overlay avisa que DORI está a la escucha");
});

test("dentro de la conversación DORI responde sola: cada response.created abre su turno", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  for (const [i, pregunta] of ["¿qué hora es?", "¿y el clima en La Paz?"].entries()) {
    h.emit({ type: "conversation.item.input_audio_transcription.completed", transcript: pregunta });
    h.emit({ type: "response.created" });
    await h.settle();
    assert.equal(h.callsTo("/turnos").length, i + 1, "un turno por respuesta, sin apretar nada");

    h.emit({ type: "output_audio_buffer.started" });
    assert.equal(h.micTrack.enabled, false, "half-duplex: se apagan los dos tracks");
    assert.equal(h.voiceMicTrack.enabled, false);
    assert.equal(await h.overlayState(), "speaking");

    h.emit({ type: "output_audio_buffer.stopped" });
    await h.settle();
    const cierre = h.callsTo(`/estudio/turnos/${i + 1}/cierre`);
    assert.equal(cierre.length, 1);
    assert.equal(cierre[0].body.result, "aire");
    assert.equal(cierre[0].body.question, pregunta);
    assert.equal(h.root.dataset.state, "conversando", "la conversación sigue abierta");
    assert.equal(h.micTrack.enabled, true, "y el micrófono vuelve");
    assert.equal(await h.overlayState(), "ready");
  }
});

test("la pregunta que llega DESPUÉS del response.created se completa al cerrar el turno", async (t) => {
  // Spec §2: la transcripción de entrada de la sesión de voz puede llegar tarde.
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.emit({ type: "response.created" });
  await h.settle();
  assert.equal(h.callsTo("/turnos")[0].body.question, "", "el POST sale con la pregunta vacía");

  h.emit({
    type: "conversation.item.input_audio_transcription.completed",
    transcript: "¿cuánto salió el dólar?",
  });
  h.emit({ type: "output_audio_buffer.started" });
  h.emit({ type: "output_audio_buffer.stopped" });
  await h.settle();

  assert.equal(h.callsTo("/estudio/turnos/1/cierre")[0].body.question, "¿cuánto salió el dólar?");
});

test("durante la conversación la transcripción barata se registra pero no se reenvía", async (t) => {
  // La voz oye el mismo audio: reenviárselo escrito le duplicaría cada frase.
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  await h.transcript("antes de abrir, esto sí le llega");
  assert.deepEqual(userTexts(h), ["antes de abrir, esto sí le llega"]);

  await h.talk();
  await h.transcript("esto ya lo oye por el micrófono");
  await h.settle();

  assert.deepEqual(userTexts(h), ["antes de abrir, esto sí le llega"], "no se duplica");
  assert.equal(h.callsTo("/transcripcion").length, 2, "pero las dos frases quedan registradas");
});

test("Escape corta: cancela, mutea, saca el micrófono, apaga el VAD y vuelve a escuchando", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.emit({ type: "response.created" });
  h.emit({ type: "output_audio_buffer.started" });
  await h.settle();

  h.escape();

  assert.equal(h.el("voz").muted, true);
  assert.ok(h.sent.some((event) => event.type === "response.cancel"));
  assert.ok(h.sent.some((event) => event.type === "output_audio_buffer.clear"));
  assert.equal(h.voiceSender.track, null, "el micrófono sale de la sesión de voz");
  assert.equal(h.sessionUpdates.length, 2);
  assert.equal(vadOf(h.sessionUpdates[1]).create_response, false, "sin VAD, DORI no arranca sola");
  assert.equal(h.root.dataset.state, "escuchando");
  assert.equal(h.el("hablar").textContent, "Hablar");
  assert.equal(await h.overlayState(), "listening");

  await h.settle();
  assert.equal(h.callsTo("/estudio/turnos/1/cierre")[0].body.result, "silenciado");
});

test("el botón Terminar corta igual que Escape", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.el("hablar").dispatch("click"); // ya dice "Terminar"
  await h.settle();

  assert.equal(h.root.dataset.state, "escuchando");
  assert.equal(h.voiceSender.track, null);
  assert.equal(vadOf(h.sessionUpdates[1]).create_response, false);
});

test("90 s sin que hable nadie cierran la conversación solos", async (t) => {
  // El tope real es DORI_CONVERSACION_TIMEOUT_S; acá se baja a 1 s para no dormir 90.
  const h = await loadEstudio({ dataset: { conversationTimeoutS: "1" } });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  const deadline = Date.now() + 4000;
  while (h.root.dataset.state === "conversando" && Date.now() < deadline) await h.settle(1);

  assert.equal(h.root.dataset.state, "escuchando", "se cerró sola");
  assert.equal(h.voiceSender.track, null, "y el micrófono salió de la sesión de voz");
  assert.equal(vadOf(h.sessionUpdates[1]).create_response, false);
  assert.match(h.el("aviso").textContent, /silencio/i);
});

test("mientras alguien habla, el reloj de silencio se reinicia", async (t) => {
  const h = await loadEstudio({ dataset: { conversationTimeoutS: "1" } });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  // A los ~700 ms alguien empieza a hablar: la conversación no puede cerrarse a los
  // 1000 ms del arranque.
  await new Promise((resolve) => setTimeout(resolve, 700));
  h.emit({ type: "input_audio_buffer.speech_started" });
  await new Promise((resolve) => setTimeout(resolve, 600));

  assert.equal(h.root.dataset.state, "conversando", "el reloj arrancó de cero al oír voz");
});

test("una caída durante la conversación reconecta y vuelve a escuchando, no a conversando", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.ear.drop("failed");
  assert.equal(h.root.dataset.state, "sin_conexion");

  const deadline = Date.now() + 5000;
  while (h.root.dataset.state !== "escuchando" && Date.now() < deadline) await h.settle(1);
  assert.equal(h.root.dataset.state, "escuchando", "la conversación NO se reabre sola");
  assert.equal(h.voiceSender.track, null, "la voz nueva nace sin micrófono");
  assert.equal(h.el("hablar").textContent, "Hablar");

  // Y se puede volver a abrir a mano, contra la sesión nueva.
  await h.talk();
  assert.equal(h.root.dataset.state, "conversando");
  assert.equal(h.voiceSender.track, h.voiceMicTrack);
});

test("el costo suma los minutos de conversación: 2 min = 2 × la tarifa de audio", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();
  h.advanceClock(120000); // dos minutos de conversación abierta
  h.el("detener").dispatch("click");
  await h.settle();

  const [detener] = h.callsTo("/detener");
  // 120 s conectados × 0.003/min (0.006) + 120 s de conversación × 0.06/min (0.12).
  assert.equal(Number(detener.body.audio_seconds), 120);
  assert.ok(
    Math.abs(Number(detener.body.cost_usd) - 0.126) < 0.002,
    `esperaba ~0.126, fue ${detener.body.cost_usd}`,
  );
});

test("sin conversación, los mismos dos minutos cuestan centavos", async (t) => {
  // Criterio de aceptación 4: fuera de la conversación el costo sigue siendo el de la
  // sesión barata sola.
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  h.advanceClock(120000);
  h.el("detener").dispatch("click");
  await h.settle();

  const [detener] = h.callsTo("/detener");
  assert.equal(detener.body.cost_usd, "0.0060");
});

// ---- arreglos de la revisión (ronda 1) ---------------------------------------------

test("I1: una herramienta pedida con el POST del turno en vuelo espera el id, no llama a /null/", async (t) => {
  // El turno nace síncrono con el response.created; si el modelo pide una herramienta
  // antes de que vuelva el POST …/turnos, la URL salía /estudio/turnos/null/herramienta
  // → 422 → tool_failed → turno cerrado como error justo después de la frase puente.
  const turno = deferred();
  const h = await loadEstudio({
    onRequest: (path) => {
      if (path.endsWith("/turnos")) return turno.promise;
      if (path.endsWith("/herramienta")) return { call_id: "c1", output: "{}", ms: 12 };
      return undefined;
    },
  });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.emit({ type: "response.created" });
  h.emit({
    type: "response.output_item.done",
    item: { type: "function_call", call_id: "c1", name: "clima", arguments: '{"lugar":"La Paz"}' },
  });
  await h.settle();
  assert.equal(h.callsTo("/herramienta").length, 0, "todavía no: no hay id del turno");

  turno.resolve({ turn_id: 9 });
  await h.settle();

  assert.deepEqual(
    h.callsTo("/herramienta").map((call) => call.path),
    ["/estudio/turnos/9/herramienta"],
    "se llama una sola vez, con el id real",
  );
});

test("I1: si el POST del turno falló, la herramienta no se llama contra una URL inválida", async (t) => {
  const h = await loadEstudio({
    onRequest: (path) =>
      path.endsWith("/turnos")
        ? { __httpError: true, status: 500, body: { error: "la base explotó" } }
        : undefined,
  });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.emit({ type: "response.created" });
  h.emit({
    type: "response.output_item.done",
    item: { type: "function_call", call_id: "c1", name: "clima", arguments: '{"lugar":"La Paz"}' },
  });
  await h.settle();

  assert.equal(h.callsTo("/herramienta").length, 0, "ninguna llamada a /null/");
  assert.ok(
    !h.calls.some((call) => call.path.includes("/turnos/null/")),
    "y nada con null en la URL",
  );
});

test("I2: el session.update lleva el bloque audio completo, no solo turn_detection", async (t) => {
  // Si el servidor reemplazara el objeto en vez de fusionarlo, un update pelado se
  // llevaría puesta la transcripción de entrada (pregunta vacía en el registro) o la
  // voz de salida (cambio de voz al aire).
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();
  h.escape();
  await h.settle();

  assert.equal(h.sessionUpdates.length, 2, "uno al abrir, uno al cortar");
  for (const [i, update] of h.sessionUpdates.entries()) {
    const audio = update.session.audio;
    assert.deepEqual(audio.input.transcription, { model: "gpt-4o-mini-transcribe", language: "es" });
    assert.deepEqual(audio.output, { voice: "marin" });
    assert.equal(audio.input.turn_detection.type, "server_vad");
    assert.equal(audio.input.turn_detection.create_response, i === 0);
    assert.equal(audio.input.turn_detection.interrupt_response, false);
  }
});

test("M3: una respuesta larga o una vuelta de herramienta no acercan el cierre por silencio", async (t) => {
  // Antes, solo el response.created que ABRÍA turno rearmaba el reloj: una búsqueda
  // lenta con DORI hablando podía cerrar la conversación en medio de la frase.
  const h = await loadEstudio({ dataset: { conversationTimeoutS: "1" } });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  await new Promise((resolve) => setTimeout(resolve, 700));
  h.emit({ type: "response.created" }); // abre el turno y rearma
  await new Promise((resolve) => setTimeout(resolve, 700));
  h.emit({ type: "output_audio_buffer.started" }); // sonando: también rearma
  await new Promise((resolve) => setTimeout(resolve, 700));

  assert.equal(h.root.dataset.state, "conversando", "nunca estuvo 1 s sin señales de vida");
});

test("M4: una transcripción que llega después de cerrar el turno no es la pregunta del siguiente", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  // Turno 1: cierra sin que su transcripción de entrada haya llegado.
  h.emit({ type: "response.created" });
  await h.settle();
  h.emit({ type: "output_audio_buffer.started" });
  h.emit({ type: "output_audio_buffer.stopped" });
  await h.settle();
  assert.equal(h.callsTo("/estudio/turnos/1/cierre")[0].body.question, "");

  // Llega tarde: era del turno 1, que ya se registró. No puede colgarse del turno 2.
  h.emit({
    type: "conversation.item.input_audio_transcription.completed",
    transcript: "esto lo preguntaron para el turno 1",
  });
  h.emit({ type: "response.created" });
  await h.settle();

  assert.equal(h.callsTo("/turnos")[1].body.question, "", "el turno 2 nace sin pregunta prestada");
});

test("M5: una caída con la conversación abierta también detiene el clon del micrófono", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();
  const clon = h.voiceMicTrack;

  h.ear.drop("failed");
  await h.settle();

  assert.equal(clon.stopped, true, "sin esto queda una pista viva por cada caída");

  // Y el par reconectado trae su propio clon, vivo.
  const deadline = Date.now() + 5000;
  while (h.root.dataset.state !== "escuchando" && Date.now() < deadline) await h.settle(1);
  assert.equal(h.root.dataset.state, "escuchando");
  await h.talk();
  assert.equal(h.voiceMicTrack.stopped, false);
  assert.notEqual(h.voiceMicTrack, clon);
});

test("Detener con la conversación abierta cierra el micrófono y el clon", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.el("detener").dispatch("click");
  await h.settle();

  assert.equal(h.root.dataset.state, "detenido");
  assert.equal(h.micTrack.stopped, true, "la pista de la sesión que oye la cierra realtime.js");
  assert.equal(h.voiceMicTrack.stopped, true, "el clon no lo cierra nadie más: lo cierra el estudio");
  assert.equal(h.el("hablar").disabled, true);
});
