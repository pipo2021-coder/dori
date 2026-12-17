// La escena (rediseño de /estudio): el cajón lateral y el modo pantalla completa. Es
// estado de pantalla puro —no toca el programa ni el turno—, pero el operador depende de
// los dos en vivo: el cajón es donde está la transcripción y pantalla completa es lo que
// deja la constelación sola al aire. Los tres botones se ejercitan contra el estudio.js
// real, igual que el resto de los tests de esta carpeta.
import { test } from "node:test";
import assert from "node:assert/strict";
import { loadEstudio } from "./estudio-harness.js";

test("el cajón lateral arranca siempre cerrado y el botón Panel lo abre y lo vuelve a cerrar", async (t) => {
  // Pedido del usuario (2026-09-24): siempre minimizado al cargar, sin recordar lo que
  // quedó la vez anterior. Se abre a mano cuando hace falta.
  const h = await loadEstudio();
  t.after(() => h.cleanup());

  const panel = h.el("panel-lateral");
  const toggle = h.el("panel-toggle");
  assert.equal(panel.hidden, true, "arranca minimizado");
  assert.equal(toggle.getAttribute("aria-expanded"), "false");

  toggle.dispatch("click");
  assert.equal(panel.hidden, false);
  assert.equal(toggle.getAttribute("aria-expanded"), "true");

  toggle.dispatch("click");
  assert.equal(panel.hidden, true);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
});

test("Pantalla completa pone y saca la clase del body, y el mouse devuelve la barra", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());

  const boton = h.el("pantalla-completa");
  assert.equal(h.body.classList.contains("escena-full"), false);

  boton.dispatch("click");
  assert.equal(h.body.classList.contains("escena-full"), true);
  assert.equal(boton.textContent, "Salir de pantalla completa");
  assert.equal(boton.getAttribute("aria-pressed"), "true");

  // Con la barra escondida, mover el mouse la asoma (la clase la saca un temporizador).
  assert.equal(h.body.classList.contains("peek"), false);
  h.mouseMove();
  assert.equal(h.body.classList.contains("peek"), true);

  boton.dispatch("click");
  assert.equal(h.body.classList.contains("escena-full"), false);
  assert.equal(h.body.classList.contains("peek"), false, "salir no deja el asomo colgado");
  assert.equal(boton.textContent, "Pantalla completa");
  assert.equal(boton.getAttribute("aria-pressed"), "false");

  // Fuera de pantalla completa el mouse no hace nada: la barra ya está a la vista.
  h.mouseMove();
  assert.equal(h.body.classList.contains("peek"), false);
});

test("Escape sigue silenciando en pantalla completa (regla 3 de aire)", async (t) => {
  const h = await loadEstudio();
  t.after(() => h.cleanup());
  await h.start();
  await h.talk();

  h.el("pantalla-completa").dispatch("click");
  assert.equal(h.body.classList.contains("escena-full"), true);

  h.escape();
  await h.settle(2);
  assert.equal(h.root.dataset.state, "escuchando", "la conversación se cerró igual");
});
