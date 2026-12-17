import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import vm from "node:vm";

const overlayDir = join(import.meta.dirname, "..");
const html = () => readFileSync(join(overlayDir, "index.html"), "utf8");

test("index.html está al día con src/", () => {
  execFileSync("python3", [join(overlayDir, "build.py"), "--check"], { stdio: "pipe" });
});

test("carga sin red: ninguna URL externa en el archivo generado", () => {
  assert.doesNotMatch(html(), /https?:\/\//i);
});

test("las tres fuentes van embebidas como data URI", () => {
  const faces = html().match(/url\(data:font\/woff2;base64,/g) ?? [];
  assert.equal(faces.length, 3);
  for (const family of ["Outfit", "Fraunces", "JetBrains Mono"]) {
    assert.ok(html().includes(`font-family: "${family}"`), family);
  }
});

test("el script no conserva import/export y compila", () => {
  const script = html().match(/<script>([\s\S]*)<\/script>/)[1];
  assert.doesNotMatch(script, /^\s*(import|export)\b/m);
  new vm.Script(script);
});

// El quitado de import/export y la guardia de scope único se prueban en Python;
// se enganchan acá para que un solo comando siga cubriendo todo.
test("los tests de build.py pasan", () => {
  execFileSync("python3", ["-m", "unittest", "overlay/tests/test_build.py"], {
    cwd: join(overlayDir, ".."),
    stdio: "pipe",
  });
});

test("no quedan marcadores del build sin reemplazar", () => {
  assert.doesNotMatch(html(), /__(FONTS|CSS|JS)__/);
});
