// La tabla de estados de la spec de conversación por botón (2026-09-20 §3), completa.
import { test } from "node:test";
import assert from "node:assert/strict";
import { STATES, initialProgram, reduceProgram } from "../../dori_portal/static/estudio/program.js";

const run = (events, start = initialProgram()) =>
  events.reduce((acc, event) => {
    const { program, actions } = reduceProgram(acc.program, event);
    return { program, log: acc.log.concat(actions) };
  }, { program: start, log: [] });

const OTHER_THAN = (...states) => Object.values(STATES).filter((s) => !states.includes(s));

test("estado inicial: apagado", () => {
  assert.deepEqual(initialProgram(), { state: STATES.OFF });
});

test("no existe más el estado respondiendo (ningún turno mueve el programa)", () => {
  // Conversación por botón §3: OpenAI crea las respuestas dentro de la conversación; el
  // programa se queda en "conversando" todo el tiempo.
  assert.deepEqual(Object.values(STATES), [
    "apagado", "conectando", "escuchando", "conversando", "sin_conexion", "detenido",
  ]);
});

test("start desde apagado conecta; start desde detenido también", () => {
  const a = run([{ type: "start" }]);
  assert.equal(a.program.state, STATES.CONNECTING);
  assert.deepEqual(a.log, ["create_program", "connect"]);

  const detenido = { state: STATES.STOPPED };
  const b = run([{ type: "start" }], detenido);
  assert.equal(b.program.state, STATES.CONNECTING);
  assert.deepEqual(b.log, ["create_program", "connect"]);
});

test("start en cualquier otro estado no hace nada (un programa a la vez)", () => {
  for (const state of OTHER_THAN(STATES.OFF, STATES.STOPPED)) {
    const { program, actions } = reduceProgram({ state }, { type: "start" });
    assert.equal(program.state, state);
    assert.deepEqual(actions, []);
  }
});

test("connected desde conectando pasa a escuchando", () => {
  const { program, log } = run([{ type: "start" }, { type: "connected" }]);
  assert.equal(program.state, STATES.LISTENING);
  assert.deepEqual(log, ["create_program", "connect", "overlay:listening"]);
});

test("connected desde sin_conexion (reconexión) también pasa a escuchando, no a conversando", () => {
  // Spec §2 ("Reconexión"): la conversación no se reabre sola — el operador vuelve a
  // apretar Hablar. Volver a conversando solo le metería el micrófono a la sesión de
  // voz sin que nadie lo pidiera.
  const { program, actions } = reduceProgram({ state: STATES.OFFLINE }, { type: "connected" });
  assert.equal(program.state, STATES.LISTENING);
  assert.deepEqual(actions, ["overlay:listening"]);
});

test("connected repetido (ya escuchando o conversando) no hace nada", () => {
  for (const state of [STATES.LISTENING, STATES.CONVERSING]) {
    const { program, actions } = reduceProgram({ state }, { type: "connected" });
    assert.equal(program.state, state);
    assert.deepEqual(actions, []);
  }
});

test("talk desde escuchando abre la conversación: micrófono, VAD, hora y overlay ready", () => {
  const { program, actions } = reduceProgram({ state: STATES.LISTENING }, { type: "talk" });
  assert.equal(program.state, STATES.CONVERSING);
  assert.deepEqual(actions, ["voice:mic_on", "voice:vad_on", "send_clock", "overlay:ready"]);
});

test("talk fuera de escuchando no hace nada (ni siquiera conversando: ahí el botón corta)", () => {
  for (const state of OTHER_THAN(STATES.LISTENING)) {
    const { program, actions } = reduceProgram({ state }, { type: "talk" });
    assert.equal(program.state, state);
    assert.deepEqual(actions, []);
  }
});

test("cut desde conversando calla, saca el micrófono, apaga el VAD y vuelve a escuchando", () => {
  const { program, actions } = reduceProgram({ state: STATES.CONVERSING }, { type: "cut" });
  assert.equal(program.state, STATES.LISTENING);
  assert.deepEqual(actions, ["turn:cut", "voice:vad_off", "voice:mic_off", "overlay:listening"]);
});

test("silence (Escape) en conversando es exactamente lo mismo que cut", () => {
  const escape = reduceProgram({ state: STATES.CONVERSING }, { type: "silence" });
  const boton = reduceProgram({ state: STATES.CONVERSING }, { type: "cut" });
  assert.equal(escape.program.state, STATES.LISTENING);
  assert.deepEqual(escape.actions, boton.actions);
});

test("cut/silence fuera de conversando no hace nada (Escape nunca se deshabilita)", () => {
  for (const state of OTHER_THAN(STATES.CONVERSING)) {
    for (const type of ["cut", "silence"]) {
      const { program, actions } = reduceProgram({ state }, { type });
      assert.equal(program.state, state);
      assert.deepEqual(actions, [], `${type} en ${state}`);
    }
  }
});

test("transcript fuera de la conversación se registra Y se le reenvía escrita a la voz", () => {
  for (const state of OTHER_THAN(STATES.CONVERSING)) {
    const { program, actions } = reduceProgram({ state }, { type: "transcript", text: "che como va" });
    assert.equal(program.state, state);
    assert.deepEqual(actions, ["record_transcript", "forward_transcript"]);
  }
});

test("transcript durante la conversación se registra pero NO se reenvía (la voz ya oye)", () => {
  const { program, actions } = reduceProgram({ state: STATES.CONVERSING }, { type: "transcript", text: "dori que hora es" });
  assert.equal(program.state, STATES.CONVERSING);
  assert.deepEqual(actions, ["record_transcript"]);
});

test("el nombre en la transcripción ya no abre ningún turno, en ningún estado", () => {
  // Spec §2: `transcript.triggered` sobrevive solo para resaltar la línea en la consola.
  for (const state of Object.values(STATES)) {
    const { actions } = reduceProgram({ state }, { type: "transcript", text: "dori", triggered: true });
    assert.ok(!actions.includes("new_turn"), `${state} no puede abrir un turno por el nombre`);
  }
});

test("turn_done durante la conversación no la cierra: el overlay vuelve a ready", () => {
  const { program, actions } = reduceProgram({ state: STATES.CONVERSING }, { type: "turn_done" });
  assert.equal(program.state, STATES.CONVERSING);
  assert.deepEqual(actions, ["overlay:ready"]);
});

test("turn_done fuera de la conversación no hace nada", () => {
  for (const state of OTHER_THAN(STATES.CONVERSING)) {
    const { program, actions } = reduceProgram({ state }, { type: "turn_done" });
    assert.equal(program.state, state);
    assert.deepEqual(actions, []);
  }
});

test("disconnected desde una sesión viva (incluida la conversación) reconecta", () => {
  for (const state of [STATES.CONNECTING, STATES.LISTENING, STATES.CONVERSING]) {
    const { program, actions } = reduceProgram({ state }, { type: "disconnected" });
    assert.equal(program.state, STATES.OFFLINE);
    assert.deepEqual(actions, ["overlay:offline", "reconnect"]);
  }
});

test("disconnected repetido (ya sin_conexion) o sin sesión no hace nada", () => {
  for (const state of [STATES.OFF, STATES.OFFLINE, STATES.STOPPED]) {
    const { program, actions } = reduceProgram({ state }, { type: "disconnected" });
    assert.equal(program.state, state);
    assert.deepEqual(actions, []);
  }
});

test("reconnect_failed desde sin_conexion detiene el programa Y cierra la sesión/micrófono", () => {
  // Ronda 2 (Critical 2): agotar los reintentos cerraba el programa en el servidor
  // pero dejaba la sesión WebRTC (y el micrófono) abiertos en el navegador para
  // siempre — "close_session" primero, mismo criterio que STOP/BUDGET_EXCEEDED.
  const { program, actions } = reduceProgram({ state: STATES.OFFLINE }, { type: "reconnect_failed" });
  assert.equal(program.state, STATES.STOPPED);
  assert.deepEqual(actions, ["close_session", "stop_program", "overlay:offline"]);
});

test("reconnect_failed fuera de sin_conexion no hace nada", () => {
  for (const state of OTHER_THAN(STATES.OFFLINE)) {
    const { program, actions } = reduceProgram({ state }, { type: "reconnect_failed" });
    assert.equal(program.state, state);
    assert.deepEqual(actions, []);
  }
});

test("stop detiene desde cualquier estado con algo que cerrar, incluida la conversación", () => {
  for (const state of OTHER_THAN(STATES.STOPPED)) {
    const { program, actions } = reduceProgram({ state }, { type: "stop" });
    assert.equal(program.state, STATES.STOPPED);
    assert.deepEqual(actions, ["close_session", "stop_program", "overlay:idle"]);
  }
});

test("stop ya detenido no repite las acciones de cierre", () => {
  const { program, actions } = reduceProgram({ state: STATES.STOPPED }, { type: "stop" });
  assert.equal(program.state, STATES.STOPPED);
  assert.deepEqual(actions, []);
});

test("budget_exceeded es como stop, más warn_budget (también en conversando)", () => {
  const { program, actions } = reduceProgram({ state: STATES.CONVERSING }, { type: "budget_exceeded" });
  assert.equal(program.state, STATES.STOPPED);
  assert.deepEqual(actions, ["close_session", "stop_program", "overlay:idle", "warn_budget"]);
});

test("budget_exceeded ya detenido no hace nada", () => {
  const { program, actions } = reduceProgram({ state: STATES.STOPPED }, { type: "budget_exceeded" });
  assert.equal(program.state, STATES.STOPPED);
  assert.deepEqual(actions, []);
});

test("evento desconocido o malformado no hace nada", () => {
  const start = { state: STATES.LISTENING };
  for (const event of [null, undefined, 42, "start", {}, { type: "volar" }, []]) {
    const { program, actions } = reduceProgram(start, event);
    assert.equal(program.state, STATES.LISTENING);
    assert.deepEqual(actions, []);
  }
});

test("reduceProgram nunca muta el program que recibe", () => {
  const start = initialProgram();
  const frozen = JSON.stringify(start);
  reduceProgram(start, { type: "start" });
  assert.equal(JSON.stringify(start), frozen);
});

test("reduceProgram no devuelve el mismo objeto program que recibió (siempre una copia)", () => {
  const start = { state: STATES.LISTENING };
  const { program } = reduceProgram(start, { type: "volar" });
  assert.notEqual(program, start);
  assert.deepEqual(program, start);
});

test("las listas de acciones son copias: dos llamadas con el mismo camino no comparten el array", () => {
  const a = reduceProgram({ state: STATES.OFF }, { type: "start" });
  const b = reduceProgram({ state: STATES.OFF }, { type: "start" });
  assert.deepEqual(a.actions, b.actions);
  assert.notEqual(a.actions, b.actions);
  a.actions.push("algo-que-no-deberia-quedar");
  const c = reduceProgram({ state: STATES.OFF }, { type: "start" });
  assert.deepEqual(c.actions, b.actions);
});

test("secuencia completa: start → connected → transcript → talk → transcript → turn_done → cut → stop", () => {
  const { program, log } = run([
    { type: "start" },
    { type: "connected" },
    { type: "transcript", text: "che todo bien" },
    { type: "talk" },
    { type: "transcript", text: "dori que hora es" },
    { type: "turn_done" },
    { type: "cut" },
    { type: "stop" },
  ]);
  assert.equal(program.state, STATES.STOPPED);
  assert.deepEqual(log, [
    "create_program", "connect",
    "overlay:listening",
    "record_transcript", "forward_transcript",
    "voice:mic_on", "voice:vad_on", "send_clock", "overlay:ready",
    "record_transcript",
    "overlay:ready",
    "turn:cut", "voice:vad_off", "voice:mic_off", "overlay:listening",
    "close_session", "stop_program", "overlay:idle",
  ]);
});
