import { test } from "node:test";
import assert from "node:assert/strict";
import { initial, reduce, STATES } from "../../dori_portal/static/estudio/turn.js";

const run = (events, start = initial()) =>
  events.reduce((acc, event) => {
    const { turn, actions } = reduce(acc.turn, event);
    return { turn, log: acc.log.concat(actions) };
  }, { turn: start, log: [] });

test("initial({auto:true}): el turno nace en hablando, sin pase (escucha continua)", () => {
  const auto = initial({ auto: true });
  assert.deepEqual(auto, {
    state: STATES.SPEAKING, passQueued: false, firstAudioAt: null, passAt: 0, result: null, pendingCall: null,
  });
});

test("initial() sin argumentos, e initial({auto:false}), siguen arrancando en en_espera (pase manual, sin cambios)", () => {
  const esperado = { state: STATES.IDLE, passQueued: false, firstAudioAt: null, passAt: null, result: null, pendingCall: null };
  assert.deepEqual(initial(), esperado);
  assert.deepEqual(initial({ auto: false }), esperado);
});

test("desde un turno automático, el resto del reductor no cambia: audio, herramienta y cut se comportan igual", () => {
  const auto = initial({ auto: true });
  const started = reduce(auto, { type: "audio_started", at: 200 });
  assert.equal(started.turn.firstAudioAt, 200);
  assert.deepEqual(started.actions, []);

  const call = { call_id: "c1", name: "clima", arguments: "{}" };
  const tool = reduce(started.turn, { type: "tool_call", at: 300, call });
  assert.equal(tool.turn.state, STATES.TOOL);
  assert.deepEqual(tool.actions, ["run_tool"]);

  const back = reduce(tool.turn, { type: "tool_done", at: 400 });
  assert.equal(back.turn.state, STATES.SPEAKING);
  assert.deepEqual(back.actions, ["send:function_call_output", "send:response.create"]);

  const end = reduce(back.turn, { type: "audio_stopped", at: 500 });
  assert.equal(end.turn.state, STATES.DONE);
  assert.equal(end.turn.result, "aire");
  assert.deepEqual(end.actions, ["mute", "close", "close_turn"]);

  // Un cut a mitad de un turno automático cierra "corte", igual que uno con pase real.
  const cutTurn = reduce(initial({ auto: true }), { type: "cut", at: 50 });
  assert.equal(cutTurn.turn.result, "corte");
  assert.deepEqual(cutTurn.actions, ["mute", "send:response.cancel", "send:output_audio_buffer.clear", "close", "close_turn"]);
});

test("prepare conecta; pass antes de connected se encola y sale solo al conectar", () => {
  const a = run([{ type: "prepare", at: 0 }]);
  assert.equal(a.turn.state, STATES.CONNECTING);
  assert.deepEqual(a.log, ["connect"]);
  const b = run([{ type: "pass", at: 100 }], a.turn);
  assert.equal(b.turn.passQueued, true);
  assert.deepEqual(b.log, []);
  const c = run([{ type: "connected", at: 800 }], b.turn);
  assert.equal(c.turn.state, STATES.SPEAKING);
  assert.deepEqual(c.log, ["send:response.create", "unmute"]);
  assert.equal(c.turn.passAt, 800);
});

test("sin pase encolado, connected deja el turno en tiene_algo y en silencio", () => {
  const { turn, log } = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }]);
  assert.equal(turn.state, STATES.READY);
  assert.deepEqual(log, ["connect"]);
});

test("pass en tiene_algo habla; un segundo pass no hace nada", () => {
  const ready = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }]).turn;
  const a = run([{ type: "pass", at: 1000 }], ready);
  assert.deepEqual(a.log, ["send:response.create", "unmute"]);
  const b = run([{ type: "pass", at: 1100 }], a.turn);
  assert.deepEqual(b.log, []);
  assert.equal(b.turn.passAt, 1000);
});

test("cut en hablando: mute primero, luego cancel, clear, close, close_turn; resultado corte", () => {
  const speaking = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }, { type: "pass", at: 1000 }]).turn;
  const { turn, log } = run([{ type: "cut", at: 1500 }], speaking);
  assert.equal(turn.state, STATES.DONE);
  assert.equal(turn.result, "corte");
  assert.deepEqual(log, ["mute", "send:response.cancel", "send:output_audio_buffer.clear", "close", "close_turn"]);
});

test("cut o discard antes de hablar descartan sin cancelar nada", () => {
  for (const type of ["cut", "discard"]) {
    for (const upTo of [[{ type: "prepare", at: 0 }], [{ type: "prepare", at: 0 }, { type: "connected", at: 700 }]]) {
      const { turn, log } = run([{ type, at: 900 }], run(upTo).turn);
      assert.equal(turn.result, "descartado");
      assert.deepEqual(log, ["mute", "close", "close_turn"]);
    }
  }
});

test("I2: cut en en_espera (sin preparar nada) es un no-op — Corte nunca se deshabilita en la UI, y acá es por qué es seguro dejarlo siempre habilitado", () => {
  const { turn, log } = run([{ type: "cut", at: 0 }]);
  assert.equal(turn.state, STATES.IDLE);
  assert.equal(turn.result, null);
  assert.deepEqual(log, []);
});

test("la respuesta termina sola: audio_started guarda el instante; response_done solo no cierra (llega antes que el stop real de OpenAI), audio_stopped sí cierra como aire", () => {
  const speaking = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }, { type: "pass", at: 1000 }]).turn;
  const a = run([{ type: "audio_started", at: 1640 }], speaking);
  assert.equal(a.turn.firstAudioAt, 1640);
  assert.deepEqual(a.log, []);
  // OpenAI manda response.done ANTES que output_audio_buffer.stopped: cerrar acá cortaría a
  // DORI a mitad de frase (Critical 1 de la ronda 1 de revisión). Se ignora.
  const afterDone = run([{ type: "response_done", at: 5000 }], a.turn);
  assert.equal(afterDone.turn.state, STATES.SPEAKING);
  assert.equal(afterDone.turn.result, null);
  assert.deepEqual(afterDone.log, []);
  // audio_stopped es quien cierra, venga antes o después de response_done.
  const b = run([{ type: "audio_stopped", at: 6000 }], afterDone.turn);
  assert.equal(b.turn.result, "aire");
  assert.deepEqual(b.log, ["mute", "close", "close_turn"]);
});

test("audio_started repetido no pisa firstAudioAt ni genera acciones", () => {
  const speaking = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }, { type: "pass", at: 1000 }]).turn;
  const a = run([{ type: "audio_started", at: 1640 }], speaking);
  const b = run([{ type: "audio_started", at: 9999 }], a.turn);
  assert.equal(b.turn.firstAudioAt, 1640);
  assert.deepEqual(b.log, []);
});

test("timeout: descartado si no habló, corte_auto si estaba hablando", () => {
  const ready = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }]).turn;
  assert.equal(run([{ type: "timeout", at: 60000 }], ready).turn.result, "descartado");
  const speaking = run([{ type: "pass", at: 1000 }], ready).turn;
  const { turn, log } = run([{ type: "timeout", at: 13000 }], speaking);
  assert.equal(turn.result, "corte_auto");
  assert.deepEqual(log, ["mute", "send:response.cancel", "send:output_audio_buffer.clear", "close", "close_turn"]);
});

test("error cierra como error desde cualquier estado abierto; cerrado ignora todo", () => {
  const a = run([{ type: "prepare", at: 0 }, { type: "error", at: 10 }]);
  assert.equal(a.turn.result, "error");
  assert.deepEqual(a.log, ["connect", "mute", "close", "close_turn"]);
  const b = run([{ type: "pass", at: 20 }, { type: "prepare", at: 30 }, { type: "cut", at: 40 }], a.turn);
  assert.deepEqual(b.log, []);
  assert.equal(b.turn.state, STATES.DONE);
});

test("reduce no muta el turno que recibe", () => {
  const start = initial();
  const frozen = JSON.stringify(start);
  reduce(start, { type: "prepare", at: 0 });
  assert.equal(JSON.stringify(start), frozen);
});

const speaking = () => run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }, { type: "pass", at: 1000 }, { type: "audio_started", at: 1600 }]).turn;
const CALL = { call_id: "c1", name: "clima", arguments: "{\"lugar\":\"La Paz\"}" };

test("tool_call en hablando pasa a herramienta y pide ejecutar; fuera de hablando se ignora", () => {
  const { turn, log } = run([{ type: "tool_call", at: 3000, call: CALL }], speaking());
  assert.equal(turn.state, STATES.TOOL);
  assert.deepEqual(turn.pendingCall, CALL);
  assert.deepEqual(log, ["run_tool"]);
  const ready = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }]).turn;
  const ignored = run([{ type: "tool_call", at: 800, call: CALL }], ready);
  assert.equal(ignored.turn.state, STATES.READY);
  assert.deepEqual(ignored.log, []);
});

test("en herramienta el fin del audio puente no cierra; tool_done vuelve a hablando y responde", () => {
  const tool = run([{ type: "tool_call", at: 3000, call: CALL }], speaking()).turn;
  const quiet = run([{ type: "audio_stopped", at: 3100 }, { type: "response_done", at: 3200 }], tool);
  assert.equal(quiet.turn.state, STATES.TOOL);
  assert.deepEqual(quiet.log, []);
  const back = run([{ type: "tool_done", at: 5000 }], quiet.turn);
  assert.equal(back.turn.state, STATES.SPEAKING);
  assert.equal(back.turn.pendingCall, null);
  assert.equal(back.turn.firstAudioAt, 1600);
  assert.deepEqual(back.log, ["send:function_call_output", "send:response.create"]);
  const end = run([{ type: "audio_stopped", at: 9000 }], back.turn);
  assert.equal(end.turn.result, "aire");
});

test("en herramienta, audio_started guarda firstAudioAt sin cambiar de estado (Important 2, ronda 1: la frase puente puede arrancar DESPUÉS del function_call)", () => {
  const speakingNoAudio = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }, { type: "pass", at: 1000 }]).turn;
  const tool = run([{ type: "tool_call", at: 3000, call: CALL }], speakingNoAudio).turn;
  assert.equal(tool.state, STATES.TOOL);
  assert.equal(tool.firstAudioAt, null);
  const withAudio = run([{ type: "audio_started", at: 3200 }], tool);
  assert.equal(withAudio.turn.state, STATES.TOOL);
  assert.equal(withAudio.turn.firstAudioAt, 3200);
  assert.deepEqual(withAudio.log, []);
  // Repetido: no pisa el valor ni genera acciones (mismo criterio que en hablando).
  const again = run([{ type: "audio_started", at: 9999 }], withAudio.turn);
  assert.equal(again.turn.firstAudioAt, 3200);
  assert.deepEqual(again.log, []);
});

test("corte, timeout, tool_failed y error durante la herramienta", () => {
  const tool = run([{ type: "tool_call", at: 3000, call: CALL }], speaking()).turn;
  assert.deepEqual(run([{ type: "cut", at: 3500 }], tool).log, ["mute", "send:response.cancel", "send:output_audio_buffer.clear", "close", "close_turn"]);
  assert.equal(run([{ type: "cut", at: 3500 }], tool).turn.result, "corte");
  assert.equal(run([{ type: "timeout", at: 9000 }], tool).turn.result, "corte_auto");
  const failed = run([{ type: "tool_failed", at: 4000 }], tool);
  assert.equal(failed.turn.result, "error");
  assert.deepEqual(failed.log, ["mute", "close", "close_turn"]);
});

test("las listas de acciones son copias: dos llamadas con el mismo camino no comparten el array", () => {
  const speaking = run([{ type: "prepare", at: 0 }, { type: "connected", at: 700 }, { type: "pass", at: 1000 }]).turn;
  const a = reduce(speaking, { type: "cut", at: 1500 });
  const b = reduce(speaking, { type: "cut", at: 1500 });
  assert.deepEqual(a.actions, b.actions);
  assert.notEqual(a.actions, b.actions);
  // Mutar lo que devuelve una llamada no puede afectar a la próxima: las constantes
  // internas (SILENT_CLOSE/CANCEL_CLOSE/SPEAK) están congeladas.
  a.actions.push("algo-que-no-deberia-quedar");
  const c = reduce(speaking, { type: "cut", at: 1500 });
  assert.deepEqual(c.actions, b.actions);
});
