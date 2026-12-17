// Carreras del glue de `/estudio` (estudio.js real, arnés en estudio-harness.js). Lo
// que program.js/turn.js no pueden ver: el reductor decide bien y síncrono, pero entre
// medio hay `await`s de red y ahí es donde el kill switch se pierde.
//
// Conversación por botón (spec 2026-09-20): la ventana cambió de lugar pero sigue
// existiendo. Antes era "Dori" en la transcripción → POST …/turnos → response.create;
// ahora el turno lo abre el `response.created` que manda OpenAI (el VAD decide solo) y
// el POST …/turnos viaja en segundo plano — o sea que hay un turno VIVO, hablando, con
// `turnId` todavía en null. Silenciar ahí tiene que callarlo igual y, cuando el POST
// vuelva, cerrar esa fila.
import { test } from "node:test";
import assert from "node:assert/strict";
import { deferred, loadEstudio } from "./estudio-harness.js";

const closesOf = (h, id) => h.callsTo(`/estudio/turnos/${id}/cierre`);
const cancels = (h) => h.sent.filter((event) => event.type === "response.cancel");

test("Silenciar con el POST del turno en vuelo calla a DORI y cierra igual esa fila", async (t) => {
  const turno = deferred();
  const h = await loadEstudio({
    onRequest: (path) => (path.endsWith("/turnos") ? turno.promise : undefined),
  });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  // OpenAI arranca una respuesta sola: el turno existe YA, el POST está en vuelo.
  h.emit({ type: "response.created" });
  h.emit({ type: "output_audio_buffer.started" });
  assert.equal(h.callsTo("/turnos").length, 1, "el turno se registra en segundo plano");
  assert.equal(h.el("voz").muted, false, "DORI está hablando");

  // El kill switch, con el turno todavía sin id del lado del servidor.
  h.escape();
  assert.equal(h.el("voz").muted, true, "Silenciar mutea de inmediato, sin esperar al POST");
  assert.equal(cancels(h).length, 1, "y le pide a OpenAI que corte la respuesta");
  assert.equal(h.root.dataset.state, "escuchando", "la conversación entera se cierra");

  // Recién ahora responde el servidor: la fila existe y hay que cerrarla igual
  // (regla 6 de aire: todo queda registrado).
  turno.resolve({ turn_id: 7 });
  await h.settle();

  const cierre = closesOf(h, 7);
  assert.equal(cierre.length, 1);
  assert.equal(cierre[0].body.result, "silenciado");
});

test("un segundo Escape en esa ventana sigue siendo inofensivo", async (t) => {
  const turno = deferred();
  const h = await loadEstudio({
    onRequest: (path) => (path.endsWith("/turnos") ? turno.promise : undefined),
  });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.emit({ type: "response.created" });
  h.escape();
  h.escape(); // el operador insiste: no tiene que romper nada ni abrir nada.
  turno.resolve({ turn_id: 11 });
  await h.settle();
  h.escape();
  await h.settle();

  assert.equal(closesOf(h, 11).length, 1, "un solo cierre, no uno por Escape");
  assert.equal(h.root.dataset.state, "escuchando");
});

test("después del Silenciar, la conversación siguiente abre exactamente un turno", async (t) => {
  const primero = deferred();
  let pendiente = true;
  const h = await loadEstudio({
    onRequest: (path) => {
      if (!path.endsWith("/turnos")) return undefined;
      if (pendiente) { pendiente = false; return primero.promise; }
      return { turn_id: 22 };
    },
  });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.emit({ type: "response.created" });
  h.escape();
  primero.resolve({ turn_id: 21 });
  await h.settle();

  await h.talk(); // el operador vuelve a abrir la conversación
  h.emit({ type: "response.created" });
  await h.settle();

  assert.equal(h.callsTo("/turnos").length, 2, "un POST por respuesta, ni uno de más");
  assert.equal(h.root.dataset.state, "conversando");
  assert.equal(closesOf(h, 21)[0].body.result, "silenciado", "el turno cortado quedó cerrado");
  assert.equal(closesOf(h, 22).length, 0, "el turno nuevo sigue abierto, hablando");

  // Y ese turno nuevo sí responde al kill switch, por el camino de siempre.
  h.emit({ type: "output_audio_buffer.started" });
  h.escape();
  await h.settle();
  assert.equal(h.el("voz").muted, true);
  assert.equal(closesOf(h, 22)[0].body.result, "silenciado");
});

test("Detener en la misma ventana cierra el turno en vuelo y no lo deja sonando", async (t) => {
  const turno = deferred();
  const h = await loadEstudio({
    onRequest: (path) => (path.endsWith("/turnos") ? turno.promise : undefined),
  });
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.emit({ type: "response.created" });
  h.el("detener").dispatch("click");
  await h.settle();
  assert.equal(h.el("voz").muted, true, "Detener calla lo que estuviera sonando");
  turno.resolve({ turn_id: 31 });
  await h.settle();

  assert.equal(closesOf(h, 31)[0].body.result, "silenciado");
  assert.equal(h.root.dataset.state, "detenido");
});

test("una respuesta rezagada después del corte no suena: se cancela y se queda muteada", async (t) => {
  // Criterio de aceptación 1: sin conversación abierta, DORI no habla digan lo que
  // digan — ni siquiera si el VAD alcanzó a crear una respuesta justo antes del corte.
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();
  h.escape();
  await h.settle();

  h.emit({ type: "response.created" });
  await h.settle();

  assert.equal(h.callsTo("/turnos").length, 0, "no se abre ningún turno fuera de la conversación");
  assert.equal(h.el("voz").muted, true);
  assert.ok(h.sent.some((event) => event.type === "response.cancel"));
  assert.ok(h.sent.some((event) => event.type === "output_audio_buffer.clear"));
});

test("el camino normal sigue entero: Hablar → response.created → audio → cierre 'aire'", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  // Sin apretar Hablar, lo que se diga en el programa no abre nada.
  await h.transcript("che, qué frío hace");
  assert.equal(h.root.dataset.state, "escuchando");
  assert.equal(h.callsTo("/turnos").length, 0);
  assert.equal(h.callsTo("/transcripcion").length, 1, "pero la frase se registra igual");

  await h.talk();
  assert.equal(h.root.dataset.state, "conversando");

  // La sesión de voz transcribe lo que oye: esa es la pregunta del turno.
  h.emit({
    type: "conversation.item.input_audio_transcription.completed",
    transcript: "¿qué hora es?",
  });
  h.emit({ type: "response.created" });
  await h.settle();
  assert.equal(h.callsTo("/turnos").length, 1);
  assert.equal(h.callsTo("/turnos")[0].body.question, "¿qué hora es?");
  assert.equal(h.el("voz").muted, false);

  h.emit({ type: "output_audio_buffer.started" });
  assert.equal(h.micTrack.enabled, false, "mientras DORI habla el micrófono se apaga (half-duplex)");
  assert.equal(h.voiceMicTrack.enabled, false, "los DOS tracks: si no, se oye a sí misma");
  h.emit({ type: "response.output_audio_transcript.delta", delta: "son las ocho" });
  h.emit({ type: "output_audio_buffer.stopped" });
  await h.settle();

  const cierre = closesOf(h, 1);
  assert.equal(cierre.length, 1);
  assert.equal(cierre[0].body.result, "aire");
  assert.equal(cierre[0].body.answer, "son las ocho");
  assert.equal(cierre[0].body.question, "¿qué hora es?");
  assert.equal(h.root.dataset.state, "conversando", "la conversación sigue abierta");
  assert.equal(h.micTrack.enabled, true, "al cerrar el turno vuelve a escuchar");
  assert.equal(h.voiceMicTrack.enabled, true);
});

test("Minor 5: un /detener que falla no pierde el programa — Detener sigue disponible", async (t) => {
  // Antes, `programId` se borraba ANTES de saber si el POST había funcionado: un
  // /detener caído dejaba el programa activo en el servidor y el botón escondido.
  let falla = true;
  const h = await loadEstudio({
    onRequest: (path) => {
      if (!path.endsWith("/detener")) return undefined;
      if (falla) { falla = false; return Promise.reject(new TypeError("red caída")); }
      return {};
    },
  });
  t.after(() => h.cleanup());
  await h.start();

  h.el("detener").dispatch("click");
  await h.settle();
  assert.equal(h.root.dataset.state, "detenido");
  assert.equal(h.el("detener").hidden, false, "el programa sigue vivo en el servidor: hay que poder cerrarlo");

  h.el("detener").dispatch("click");
  await h.settle();
  assert.equal(h.callsTo("/detener").length, 2, "el segundo intento sí llega al servidor");
  assert.equal(h.el("detener").hidden, true, "cerrado de verdad: ya no hay nada que detener");
});

test("Minor 6: el 409 de Iniciar deja Detener disponible para el programa que ya estaba activo", async (t) => {
  // El servidor devuelve el program_id del programa en curso junto con el 409. Sin
  // usarlo, la pantalla quedaba en un callejón sin salida: ni Iniciar (hay otro
  // programa) ni Detener (no sabía a quién cerrar), solo recargar la página.
  const h = await loadEstudio({
    onRequest: (path) =>
      path === "/estudio/programas"
        ? { __httpError: true, status: 409, body: { error: "ya hay un programa en curso", program_id: 42 } }
        : undefined,
  });
  t.after(() => h.cleanup());

  h.el("iniciar").dispatch("click");
  await h.settle(20);

  assert.equal(h.root.dataset.state, "detenido");
  assert.equal(h.el("aviso").textContent, "ya hay un programa en curso");
  assert.equal(h.el("detener").hidden, false, "Detener queda a mano para cerrar el programa ajeno");
  assert.equal(
    h.callsTo("/detener").length,
    0,
    "pero nadie lo cierra solo: podría estar al aire en otra máquina",
  );

  h.el("detener").dispatch("click");
  await h.settle();
  assert.deepEqual(
    h.callsTo("/detener").map((call) => call.path),
    ["/estudio/programas/42/detener"],
  );
  assert.equal(h.el("detener").hidden, true);
});
