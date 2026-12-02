#!/usr/bin/env python3
"""Minimal Paseo usage dashboard server (zero external dependencies).

GET  /                     dashboard HTML
GET  /manifest.webmanifest PWA manifest
GET  /usage.json           latest sanitized snapshot
POST /push                 Bearer-authenticated upload (enabled only when PASEO_USAGE_TOKEN is set)
"""
import hmac
import json
import os
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "9475"))
RAW_TOKEN = os.environ.get("PASEO_USAGE_TOKEN", "")
TOKEN = RAW_TOKEN.encode() if RAW_TOKEN else None
STATE = os.environ.get("STATE_DIRECTORY", "/var/lib/paseo-usage")
DATA = os.environ.get("DATA_FILE", os.path.join(STATE, "usage.json"))
HERE = os.path.dirname(os.path.abspath(__file__))
MAX_BODY = 64 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "paseo-usage"
    sys_version = ""

    def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/manifest.webmanifest":
            with open(os.path.join(HERE, "manifest.webmanifest"), "rb") as f:
                self._send(200, f.read(), "application/manifest+json")
        elif self.path == "/icon.svg":
            with open(os.path.join(HERE, "icon.svg"), "rb") as f:
                self._send(200, f.read(), "image/svg+xml")
        elif self.path == "/usage.json":
            try:
                with open(DATA, "rb") as f:
                    self._send(200, f.read(), "application/json")
            except FileNotFoundError:
                self._send(404, b"no data")
        else:
            self._send(404, b"not found")

    def do_POST(self):
        if self.path != "/push" or TOKEN is None:
            return self._send(404, b"not found")
        auth = self.headers.get("Authorization", "")
        want = b"Bearer " + TOKEN
        if not hmac.compare_digest(auth.encode(), want):
            return self._send(401, b"unauthorized")
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._send(400, b"bad length")
        if n <= 0 or n > MAX_BODY:
            return self._send(413, b"bad size")
        raw = self.rfile.read(n)
        try:
            doc = json.loads(raw)
            assert isinstance(doc, dict) and isinstance(doc.get("accounts"), list)
            assert isinstance(doc.get("generatedAt"), str)
        except Exception:
            return self._send(400, b"bad json")
        parent = os.path.dirname(os.path.abspath(DATA))
        os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=parent)
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(doc, separators=(",", ":")).encode())
        os.chmod(tmp, 0o644)
        os.replace(tmp, DATA)
        self._send(204)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
