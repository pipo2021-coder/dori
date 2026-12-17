// Dispositivos de audio del navegador. En el estudio, la "entrada" es la interfaz USB que
// trae el mix-minus de la consola y la "salida" el canal dedicado. Sin lógica de aire.

const STORAGE_PREFIX = "dori.estudio.";

export async function listDevices() {
  // Sin permiso concedido, enumerateDevices devuelve labels vacíos: se pide primero.
  const probe = await navigator.mediaDevices.getUserMedia({ audio: true });
  probe.getTracks().forEach((track) => track.stop());
  const devices = await navigator.mediaDevices.enumerateDevices();
  const pick = (kind) =>
    devices.filter((d) => d.kind === kind).map((d) => ({ deviceId: d.deviceId, label: d.label || d.deviceId }));
  return { inputs: pick("audioinput"), outputs: pick("audiooutput") };
}

export function openMic(deviceId) {
  // Sin procesamiento del navegador: el audio ya viene tratado por la consola.
  return navigator.mediaDevices.getUserMedia({
    audio: {
      ...(deviceId ? { deviceId: { exact: deviceId } } : {}),
      // Cancelación de eco activa: con mix-minus real no hace nada; sin él (una PC
      // con parlantes), evita que la voz de DORI vuelva por el micrófono y el VAD del
      // servidor la tome como alguien hablando encima de ella.
      echoCancellation: true,
      noiseSuppression: false,
      autoGainControl: false,
    },
  });
}

export async function attachOutput(audioElement, sinkId) {
  if (!sinkId || typeof audioElement.setSinkId !== "function") return false;
  await audioElement.setSinkId(sinkId);
  return true;
}

export function levelMeter(stream, onLevel, intervalMs = 100) {
  const context = new AudioContext();
  const analyser = context.createAnalyser();
  analyser.fftSize = 512;
  context.createMediaStreamSource(stream).connect(analyser);
  const data = new Uint8Array(analyser.fftSize);
  const timer = setInterval(() => {
    analyser.getByteTimeDomainData(data);
    let sum = 0;
    for (const sample of data) { const v = (sample - 128) / 128; sum += v * v; }
    onLevel(Math.min(1, Math.sqrt(sum / data.length) * 3));
  }, intervalMs);
  return () => { clearInterval(timer); context.close(); };
}

export function remember(key, value) {
  try { localStorage.setItem(STORAGE_PREFIX + key, value); } catch { /* sin almacenamiento: se ignora */ }
}

export function recall(key) {
  try { return localStorage.getItem(STORAGE_PREFIX + key) || ""; } catch { return ""; }
}
