// Tokens de cada tema. El render no tiene ninguna rama por tema: solo lee de acá.
// Para sumar un tema alcanza con agregar una entrada con los mismos tokens.

export const DEFAULT_THEME = "noche";

export const THEMES = {
  noche: {
    bg: "#0e0c12",
    fg: "#f4f0e8",
    dim: "#7d7887",
    accent: "#ffb648",
    dot: "#ffb648",
    line: "155,123,255",
    glow: true,
    font: "Outfit",
    nameStyle: "spaced",
  },
  papel: {
    bg: "#efe8da",
    fg: "#1d1a17",
    dim: "#8c8375",
    accent: "#d8432b",
    dot: "#1d1a17",
    line: "216,67,43",
    glow: false,
    font: "Fraunces",
    nameStyle: "italic",
  },
  senal: {
    bg: "#07110e",
    fg: "#e6fff5",
    dim: "#5d8072",
    accent: "#ff5fa2",
    dot: "#5ef2b8",
    line: "255,95,162",
    glow: true,
    font: "JetBrains Mono",
    nameStyle: "tally",
  },
};

// Devuelve el id si es un tema conocido; null si no (incluye claves heredadas).
export function resolveTheme(id) {
  return typeof id === "string" && Object.hasOwn(THEMES, id) ? id : null;
}
