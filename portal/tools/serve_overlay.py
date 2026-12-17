"""Herramienta de desarrollo: sirve overlay/index.html con la MISMA CSP que le pone el
portal, sin login, para comprobar en un navegador real que los hashes no rompen nada.

Uso: python portal/tools/serve_overlay.py [puerto]
"""

from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "portal"))

from dori_portal import security

HTML = (ROOT / "overlay" / "index.html").read_text(encoding="utf-8")
POLICY = security.overlay_csp(HTML)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # nombre que exige http.server
        body = HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
