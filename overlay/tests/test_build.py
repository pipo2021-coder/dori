"""Tests de overlay/build.py: quitar import/export sin comerse código ajeno.

Se corren con `python3 -m unittest overlay/tests/test_build.py`; build.test.js los
engancha al comando único de tests.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import build


class StripSource(unittest.TestCase):
    def test_import_sin_punto_y_coma_no_se_come_la_sentencia_siguiente(self):
        code = 'import { a } from "./a.js"\nconst b = a + 1;\nconst c = 2;\n'
        out = build.strip_source("m.js", code)
        self.assertNotIn("import", out)
        self.assertIn("const b = a + 1;", out)
        self.assertIn("const c = 2;", out)

    def test_import_multilinea_con_punto_y_coma(self):
        code = 'import {\n  a,\n  b,\n} from "./a.js";\nconst c = a + b;\n'
        out = build.strip_source("m.js", code)
        self.assertEqual(out, "const c = a + b;")

    def test_import_sin_especificadores(self):
        out = build.strip_source("m.js", 'import "./efecto.js"\nconst a = 1;\n')
        self.assertEqual(out, "const a = 1;")

    def test_export_async_function(self):
        out = build.strip_source("m.js", "export async function cargar() {}\n")
        self.assertEqual(out, "async function cargar() {}")

    def test_export_default_aborta(self):
        with self.assertRaises(SystemExit):
            build.strip_source("m.js", "export default function () {}\n")

    def test_export_llave_aborta(self):
        with self.assertRaises(SystemExit):
            build.strip_source("m.js", "const a = 1;\nexport { a };\n")


class CheckUniqueScope(unittest.TestCase):
    def test_dos_veces_la_misma_function_aborta_nombrando_el_identificador(self):
        modules = {
            "a.js": "function clamp(v) {\n  return v;\n}\n",
            "b.js": "function clamp(v) {\n  return v;\n}\n",
        }
        with self.assertRaises(SystemExit) as caught:
            build.check_unique_scope(modules)
        message = str(caught.exception)
        self.assertIn("clamp", message)
        self.assertIn("a.js", message)
        self.assertIn("b.js", message)

    def test_const_contra_function_con_el_mismo_nombre_aborta(self):
        modules = {"a.js": "const paso = 1;\n", "b.js": "function paso() {}\n"}
        with self.assertRaises(SystemExit):
            build.check_unique_scope(modules)

    def test_generadores_y_clases_tambien_cuentan(self):
        modules = {"a.js": "function* pasos() {}\n", "b.js": "class Pasos {}\n"}
        build.check_unique_scope(modules)
        with self.assertRaises(SystemExit):
            build.check_unique_scope({"a.js": "class Pasos {}\n", "b.js": "let Pasos = 1;\n"})
        with self.assertRaises(SystemExit):
            build.check_unique_scope({"a.js": "var pasos = 1;\n", "b.js": "function pasos() {}\n"})

    def test_nombres_anidados_no_cuentan(self):
        modules = {
            "a.js": "function uno() {\n  const x = 1;\n  return x;\n}\n",
            "b.js": "function dos() {\n  const x = 2;\n  return x;\n}\n",
        }
        build.check_unique_scope(modules)

    def test_los_modulos_reales_no_repiten_nombres(self):
        build.check_unique_scope({name: build.strip_module(name) for name in build.MODULES})


if __name__ == "__main__":
    unittest.main()
