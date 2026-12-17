// Detección de "Dori" en la transcripción en vivo (escucha continua, spec
// 2026-09-18 §2/§5). Puro: sin DOM, sin red. estudio.js la llama con cada
// `conversation.item.input_audio_transcription.completed`.
//
// Regla: cualquier variante como PALABRA COMPLETA dispara — "adorimos" no ("dori" va
// pegado a otra palabra), "dori," sí (la coma no es parte de la palabra). Acentos y
// mayúsculas no importan: "Dorí" dispara igual que "dori".

// Minúsculas, sin acentos (NFD + quita diacríticos) y sin signos (se reemplazan por
// espacio, no se borran — así "dori,que" no se pega en "doriwue").
function normalize(text) {
  return text
    .normalize("NFD")
    .replace(/[̀-ͯ]/gu, "")
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s]/gu, " ");
}

function escapeRegExp(text) {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// variants ya vienen en minúsculas (DORI_WAKE_VARIANTS=dori,dory,doris), pero se
// normalizan igual por si alguna trae acento a mano.
function wakePattern(variants) {
  const words = (Array.isArray(variants) ? variants : [])
    .map((variant) => normalize(String(variant)).trim())
    .filter(Boolean)
    .map(escapeRegExp);
  if (words.length === 0) return null;
  return new RegExp(`\\b(?:${words.join("|")})\\b`, "u");
}

export function containsWake(text, variants) {
  if (typeof text !== "string") return false;
  const pattern = wakePattern(variants);
  if (!pattern) return false;
  return pattern.test(normalize(text));
}

export function detect(text, variants) {
  const question = typeof text === "string" ? text : "";
  // Nada que buscar: ni gasta el regex ni arriesga un match espurio en texto vacío.
  if (!question.trim()) return { triggered: false, question };
  return { triggered: containsWake(text, variants), question };
}

// Alucinación del transcriptor: con silencio o ruido de fondo devuelve el nombre
// repetido ("Dori, Dory, Doris.", "dori dori dori") sin que nadie haya hablado. Una
// transcripción hecha SOLO de palabras de disparo no es una pregunta: no dispara ni le
// llega a DORI. Alguien que de verdad la llama dice algo más ("Dori, ¿qué hora es?").
export function onlyWakeWords(text, variants) {
  if (typeof text !== "string") return false;
  const words = normalize(text).split(/\s+/).filter(Boolean);
  if (words.length === 0) return false;
  const known = new Set((Array.isArray(variants) ? variants : []).map((v) => normalize(String(v)).trim()));
  return words.every((word) => known.has(word));
}
