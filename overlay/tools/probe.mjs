// Uso: node overlay/tools/probe.mjs <url> <expresión JS> [espera en ms] [captura.png]
// Abre la URL en Chrome headless en tiempo real, espera, evalúa la expresión en la
// página e imprime el resultado. Con el cuarto argumento guarda además una captura
// tomada en ese mismo instante. Sale con código 1 si la expresión lanza una
// excepción o si Chrome no responde. La ruta de Chrome se puede pisar con CHROME_PATH.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const CHROME = process.env.CHROME_PATH
  ?? "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const [url, expression, waitMs = "1000", screenshotPath] = process.argv.slice(2);
if (!url || !expression) {
  console.error("uso: node overlay/tools/probe.mjs <url> <expresión> [espera en ms] [captura.png]");
  process.exit(2);
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const port = 9300 + Math.floor(Math.random() * 500);
const profileDir = mkdtempSync(join(tmpdir(), "dori-probe-"));
const chrome = spawn(CHROME, [
  "--headless=new",
  `--remote-debugging-port=${port}`,
  `--user-data-dir=${profileDir}`,
  "--window-size=640,1080",
  "--hide-scrollbars",
  "about:blank",
], { stdio: "ignore" });
let spawnError = null;
chrome.on("error", (error) => {
  spawnError = error;
});

let exitCode = 0;
try {
  let target;
  for (let attempt = 0; attempt < 50 && !target; attempt += 1) {
    if (spawnError) throw new Error(`no se pudo lanzar Chrome (${CHROME}): ${spawnError.message}`);
    await sleep(200);
    try {
      const pages = await (await fetch(`http://127.0.0.1:${port}/json`)).json();
      target = pages.find((page) => page.type === "page");
    } catch {
      // Chrome todavía no abrió el puerto.
    }
  }
  if (!target) throw new Error("Chrome no abrió el puerto de depuración");

  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve);
    socket.addEventListener("error", () => reject(new Error("no se pudo conectar al depurador")));
  });
  const pending = new Map();
  let nextId = 0;
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    pending.get(message.id)?.(message);
  });
  const send = async (method, params = {}) => {
    const message = await new Promise((resolve) => {
      nextId += 1;
      pending.set(nextId, resolve);
      socket.send(JSON.stringify({ id: nextId, method, params }));
    });
    if (message.error) throw new Error(`${method}: ${message.error.message}`);
    return message.result;
  };

  await send("Page.navigate", { url });
  await sleep(Number(waitMs));
  // awaitPromise: una expresión async (por ejemplo medir algo 1 s después) se espera.
  const evaluation = await send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  });
  if (evaluation.exceptionDetails) {
    const details = evaluation.exceptionDetails;
    throw new Error(`la expresión lanzó: ${details.exception?.description ?? details.text}`);
  }
  if (screenshotPath) {
    const shot = await send("Page.captureScreenshot", { format: "png" });
    writeFileSync(screenshotPath, Buffer.from(shot.data, "base64"));
  }
  console.log(evaluation.result.value);
} catch (error) {
  console.error(`probe: ${error.message}`);
  exitCode = 1;
} finally {
  // El perfil temporal se borra recién cuando Chrome terminó de soltarlo.
  if (!spawnError && chrome.exitCode === null && chrome.signalCode === null) {
    chrome.kill();
    await new Promise((resolve) => chrome.once("exit", resolve));
  }
  rmSync(profileDir, { recursive: true, force: true, maxRetries: 3 });
}
process.exit(exitCode);
