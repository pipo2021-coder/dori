// Escucha barata (spec docs/superpowers/specs/2026-09-18-escucha-barata-design.md §6):
// el programa abre DOS sesiones de Realtime — una que solo transcribe (barata, con el
// micrófono) y una de voz que no recibe audio (recvonly) y se entera de lo que se dice
// por texto. Lo que se prueba acá es esa costura: quién lleva el micrófono, qué le
// llega escrito a la voz, en qué orden, qué pasa si se cae una sola, y cómo queda el
// costo estimado ahora que los minutos casi no cuentan y las respuestas sí.
import { test } from "node:test";
import assert from "node:assert/strict";
import { CALLS_URL, loadEstudio } from "./estudio-harness.js";

const userTexts = (h) =>
  h.sent
    .filter((event) => event.type === "conversation.item.create" && event.item.role === "user")
    .map((event) => event.item.content[0].text);

test("Iniciar abre dos sesiones: la de voz sin pista y la del micrófono sin ?model=", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  assert.equal(h.peers.length, 2, "un programa son dos conexiones WebRTC");
  const [voz, oido] = h.peers;

  // La de voz no manda un solo byte de audio: de ahí sale el ahorro. Conversación por
  // botón (spec §2): el transceiver es `sendrecv` para poder meterle el micrófono en
  // caliente más tarde, pero arranca SIN pista — sin pista no sale RTP.
  assert.equal(voz.tracks.length, 0, "la sesión de voz no lleva el micrófono");
  assert.equal(voz.transceivers.length, 1);
  assert.equal(voz.transceivers[0].direction, "sendrecv");
  assert.equal(voz.transceivers[0].sender.track, null, "sin pista: cero tokens de audio");
  assert.equal(voz.url, `${CALLS_URL}?model=gpt-realtime-de-prueba`);

  // La que oye lleva el micrófono y va sin ?model=: el suyo viaja dentro de su clave.
  assert.equal(oido.tracks.length, 1, "el micrófono entra por la sesión de transcripción");
  assert.deepEqual(oido.transceivers, [], "no necesita pista de bajada: no recibe nada");
  assert.equal(oido.url, CALLS_URL, "la sesión de transcripción no lleva ?model=");
});

test("una frase sin disparo le llega escrita a la voz y no abre ningún turno", async (t) => {
  // DORI tiene que enterarse de TODO lo que se dice (es su memoria del programa),
  // aunque no la nombren: eso es lo que antes le llegaba como audio y ahora como texto.
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  await h.transcript("che, qué frío hace");

  assert.deepEqual(userTexts(h), ["che, qué frío hace"]);
  assert.deepEqual(
    h.sent.filter((event) => event.type === "response.create"),
    [],
    "sin la palabra de disparo, nadie le pide una respuesta",
  );
  assert.equal(h.callsTo("/turnos").length, 0);
  assert.equal(h.callsTo("/transcripcion").length, 1, "pero la frase se registra igual");
  assert.equal(h.root.dataset.state, "escuchando");
});

test("el nombre en la transcripción ya no hace hablar a DORI: solo memoria", async (t) => {
  // Conversación por botón, criterio de aceptación 1: sin apretar Hablar, DORI no
  // habla digan lo que digan — ni siquiera si la nombran.
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  await h.transcript("dori, ¿qué hora es?");
  await h.settle();

  assert.deepEqual(userTexts(h), ["dori, ¿qué hora es?"], "le llega escrita, como cualquier otra");
  assert.deepEqual(h.sent.filter((event) => event.type === "response.create"), []);
  assert.equal(h.callsTo("/turnos").length, 0, "ningún turno");
  assert.equal(h.root.dataset.state, "escuchando");
  assert.equal(h.callsTo("/transcripcion")[0].body.triggered, true, "pero se resalta igual");
});

test("si se cae una sola sesión se reconecta el par entero, una sola vez", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  // Se cae la que oye; la de voz sigue "viva" para WebRTC, pero no sirve sola.
  h.ear.drop("failed");
  assert.equal(h.root.dataset.state, "sin_conexion");
  assert.equal(h.peers[0].connectionState, "closed", "la de voz se cierra con su par");
  // La notificación de la otra (o una repetida) no puede contar como una segunda caída.
  h.peers[0].drop("disconnected");

  // La primera espera de reconexión es de 1 s real (RECONNECT_DELAYS_MS): se espera
  // contra el reloj, no contra una cantidad de vueltas del bucle de eventos.
  const deadline = Date.now() + 5000;
  while (h.root.dataset.state !== "escuchando" && Date.now() < deadline) await h.settle(1);
  assert.equal(h.root.dataset.state, "escuchando", "el par se reconectó solo");
  assert.equal(h.callsTo("/clave").length, 1, "una sola llamada: las dos claves vienen juntas");
  assert.equal(h.peers.length, 4, "un par nuevo, no una sesión suelta");
  assert.equal(h.peers[3].tracks.length, 1, "la nueva sesión que oye vuelve a llevar el micrófono");
  assert.equal(h.peers[2].transceivers[0].direction, "sendrecv");
  assert.equal(h.peers[2].transceivers[0].sender.track, null, "la voz vuelve a nacer sin pista");
});

test("C1: si la voz se cae mientras la otra negocia, el par no se da por bueno", async (t) => {
  // La ventana del bug: la sesión de voz ya está abierta y la de transcripción todavía
  // negocia. Antes, esa caída no cerraba nada y la apertura seguía adelante: el
  // programa decía "Escuchando" con una voz muerta, cada response.create se descartaba
  // en silencio y ninguna caída posterior volvía a disparar la reconexión.
  const h = await loadEstudio({ holdChannelOpen: [1] });
  t.after(() => h.cleanup());

  h.el("iniciar").dispatch("click");
  for (let i = 0; i < 40 && h.peers.length < 2; i++) await h.settle(1);
  assert.equal(h.peers.length, 2, "la voz abrió; la del micrófono sigue negociando");
  assert.equal(h.root.dataset.state, "conectando");

  // M1: una frase que llegue en esta ventana no puede abrir un turno — no hay sesión
  // de voz a la que mandarle nada, así que nacería mudo y moriría por watchdog.
  await h.transcript("dori, ¿estás?");
  assert.equal(h.callsTo("/turnos").length, 0, "sin sesión no se abre ningún turno");

  h.peers[0].drop("failed");
  h.peers[1].openChannel(); // la segunda termina de abrir, tarde
  await h.settle(20);

  assert.notEqual(h.root.dataset.state, "escuchando", "media sesión no es una sesión");
  assert.equal(h.root.dataset.state, "detenido");
  assert.equal(h.peers[0].connectionState, "closed");
  assert.equal(h.peers[1].connectionState, "closed", "no queda ninguna conexión viva");
  assert.equal(h.micTrack.stopped, true, "ni el micrófono abierto");

  // Y la marca de "ya se cayó" no envenena al programa siguiente: este par abre bien y
  // su caída sí dispara la reconexión.
  h.el("iniciar").dispatch("click");
  const abierto = Date.now() + 5000;
  while (h.root.dataset.state !== "escuchando" && Date.now() < abierto) await h.settle(1);
  assert.equal(h.root.dataset.state, "escuchando", "el segundo Iniciar sí abre el par");

  h.ear.drop("disconnected");
  assert.equal(h.root.dataset.state, "sin_conexion");
  const deadline = Date.now() + 5000;
  while (h.root.dataset.state !== "escuchando" && Date.now() < deadline) await h.settle(1);
  assert.equal(h.root.dataset.state, "escuchando", "la caída posterior sí reconecta");
});

test("I1: que OpenAI cierre el canal (sesión de 60 min) es una caída, no un silencio", async (t) => {
  // OpenAI corta toda sesión Realtime a los 60 minutos cerrando el canal de datos.
  // pc.connectionState puede no moverse nunca: sin este detector, DORI quedaba muda a
  // mitad de programa y la pantalla seguía diciendo "Escuchando".
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  h.ear.channel.close();
  assert.equal(h.root.dataset.state, "sin_conexion");
  assert.equal(h.peers[0].connectionState, "closed", "se cierra el par entero");

  const deadline = Date.now() + 5000;
  while (h.root.dataset.state !== "escuchando" && Date.now() < deadline) await h.settle(1);
  assert.equal(h.root.dataset.state, "escuchando", "el par se reconectó solo");
  assert.equal(h.callsTo("/clave").length, 1);
});

test("I1: el error session_expired reconecta; cualquier otro error solo se avisa", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();

  h.emit({ type: "error", error: { message: "algo raro pasó" } });
  assert.equal(h.el("aviso").textContent, "algo raro pasó");
  assert.equal(h.root.dataset.state, "escuchando", "un error común no tira la sesión");

  h.emit({
    type: "error",
    error: { code: "session_expired", message: "Your session hit the maximum duration" },
  });
  assert.equal(h.root.dataset.state, "sin_conexion", "una sesión vencida es una caída");
  assert.equal(h.el("aviso").textContent, "Your session hit the maximum duration");
  assert.equal(h.peers[1].connectionState, "closed", "se cierra también la que oye");
});

test("el costo son las respuestas, no los minutos: dos respuestas = 2 × la tarifa", async (t) => {
  // Con la sesión de voz sin audio de entrada, un programa entero en el que nadie abre
  // la conversación casi no cuesta: lo que se paga es cada vez que DORI habla (más los
  // minutos de conversación, que en este test son cero).
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  for (let i = 0; i < 2; i++) {
    h.emit({ type: "response.created" });
    await h.settle();
    h.emit({ type: "output_audio_buffer.started" });
    h.emit({ type: "output_audio_buffer.stopped" });
    await h.settle();
  }
  assert.equal(h.callsTo("/turnos").length, 2, "dos respuestas del VAD, dos turnos");

  h.el("detener").dispatch("click");
  await h.settle();

  const [detener] = h.callsTo("/detener");
  // 0 minutos conectados y 0 de conversación (el test dura milisegundos) + 2 ×
  // costResponseUsd (0.02).
  assert.equal(detener.body.audio_seconds, 0);
  assert.equal(detener.body.cost_usd, "0.0400");
});
