import test from "node:test";
import assert from "node:assert/strict";
import { THEMES, DEFAULT_THEME, resolveTheme } from "../src/themes.js";

const TOKENS = ["accent", "bg", "dim", "dot", "fg", "font", "glow", "line", "nameStyle"];

test("existen exactamente los tres temas", () => {
  assert.deepEqual(Object.keys(THEMES).sort(), ["noche", "papel", "senal"]);
});

test("todos los temas tienen exactamente los mismos tokens", () => {
  for (const [id, theme] of Object.entries(THEMES)) {
    assert.deepEqual(Object.keys(theme).sort(), TOKENS, `tema ${id}`);
  }
});

test("los colores son hex de 6 dígitos y line es r,g,b", () => {
  for (const [id, theme] of Object.entries(THEMES)) {
    for (const token of ["bg", "fg", "dim", "accent", "dot"]) {
      assert.match(theme[token], /^#[0-9a-f]{6}$/, `${id}.${token}`);
    }
    assert.match(theme.line, /^\d{1,3},\d{1,3},\d{1,3}$/, `${id}.line`);
    assert.equal(typeof theme.glow, "boolean", `${id}.glow`);
    assert.ok(["spaced", "italic", "tally"].includes(theme.nameStyle), `${id}.nameStyle`);
  }
});

test("el tema por defecto existe", () => {
  assert.equal(DEFAULT_THEME, "noche");
  assert.ok(THEMES[DEFAULT_THEME]);
});

test("resolveTheme acepta ids válidos y rechaza el resto", () => {
  assert.equal(resolveTheme("papel"), "papel");
  assert.equal(resolveTheme("azul"), null);
  assert.equal(resolveTheme(null), null);
  assert.equal(resolveTheme("toString"), null);
});
