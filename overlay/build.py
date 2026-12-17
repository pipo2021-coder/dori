"""Genera overlay/index.html: un solo archivo que carga sin red (CLAUDE.md §8).

Uso:
    python3 overlay/build.py           escribe index.html
    python3 overlay/build.py --check   sale con 1 si index.html está desactualizado
"""

from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
FONTS_DIR = ROOT / "fonts"
OUTPUT = ROOT / "index.html"

# Orden de dependencia: cada módulo solo usa nombres de los anteriores.
MODULES = [
    "themes.js",
    "states.js",
    "subtitles.js",
    "fps.js",
    "constellation.js",
    "keyboard.js",
    "imagen.js",
    "bridge.js",
    "main.js",
]

# (familia CSS, archivo). Son fuentes variables: un archivo cubre todos los pesos.
FONTS = [
    ("Outfit", "outfit.woff2"),
    ("Fraunces", "fraunces-italic.woff2"),
    ("JetBrains Mono", "jetbrains-mono.woff2"),
]

# El import se consume hasta la comilla que cierra el especificador (con ; opcional):
# nunca hasta el próximo ; del archivo, que se comería la sentencia siguiente.
IMPORT_RE = re.compile(
    r"^import\s+(?:[\w*${}\s,]+\s+from\s+)?[\"'][^\"'\n]+[\"'];?[ \t]*\n",
    re.MULTILINE,
)
EXPORT_RE = re.compile(
    r"^export\s+(?=(?:async\s+)?(?:const|let|function|class)\b)",
    re.MULTILINE,
)
LEFTOVER_RE = re.compile(r"^\s*(?:import|export)\b", re.MULTILINE)
# Declaraciones de columna 0: lo que queda compartiendo scope después del build.
DECLARATION_RE = re.compile(
    r"^(?:export\s+)?(?:async\s+)?(?:function\b\s*\*?|const\b|let\b|var\b|class\b)"
    r"\s*([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)


def strip_source(name: str, code: str) -> str:
    """Devuelve el código sin import ni export, listo para compartir scope."""
    code = IMPORT_RE.sub("", code)
    code = EXPORT_RE.sub("", code)
    leftover = LEFTOVER_RE.search(code)
    if leftover:
        line = code.count("\n", 0, leftover.start()) + 1
        raise SystemExit(f"{name}:{line}: import/export que el build no sabe quitar")
    return code.strip()


def strip_module(name: str) -> str:
    """Lee un módulo de src/ y lo devuelve listo para concatenar."""
    return strip_source(name, (SRC / name).read_text(encoding="utf-8"))


def check_unique_scope(modules: dict[str, str]) -> None:
    """Aborta si dos módulos declaran el mismo nombre: el build los junta en un scope."""
    seen: dict[str, str] = {}
    for name, code in modules.items():
        for identifier in DECLARATION_RE.findall(code):
            if identifier in seen:
                raise SystemExit(
                    f"{name}: '{identifier}' ya está declarado en {seen[identifier]}; "
                    "todos los módulos comparten un solo scope"
                )
            seen[identifier] = name


def font_faces() -> str:
    faces = []
    for family, filename in FONTS:
        data = base64.b64encode((FONTS_DIR / filename).read_bytes()).decode("ascii")
        faces.append(
            "@font-face {\n"
            f'  font-family: "{family}";\n'
            "  font-style: normal;\n"
            "  font-weight: 100 900;\n"
            "  font-display: block;\n"
            f'  src: url(data:font/woff2;base64,{data}) format("woff2");\n'
            "}"
        )
    return "\n".join(faces)


def render() -> str:
    modules = {name: strip_module(name) for name in MODULES}
    check_unique_scope(modules)
    script = "\n".join(f"// ---- {name} ----\n{code}\n" for name, code in modules.items())
    script = f'(function () {{\n"use strict";\n{script}}})();'
    html = (SRC / "template.html").read_text(encoding="utf-8")
    html = html.replace("/*__FONTS__*/", font_faces())
    html = html.replace("/*__CSS__*/", (SRC / "overlay.css").read_text(encoding="utf-8").strip())
    # El script va último para que su contenido no se revise buscando marcadores.
    return html.replace("/*__JS__*/", script)


def main(argv: list[str]) -> int:
    html = render()
    if "--check" in argv:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != html:
            sys.stderr.write(
                "overlay/index.html está desactualizado: correr python3 overlay/build.py\n"
            )
            return 1
        return 0
    OUTPUT.write_text(html, encoding="utf-8")
    sys.stdout.write(f"{OUTPUT.relative_to(ROOT.parent)}: {len(html) // 1024} KB\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
