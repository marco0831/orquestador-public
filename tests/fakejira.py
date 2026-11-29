"""Jira FALSO para las pruebas de la Etapa 9b. Solo escucha en 127.0.0.1 y sirve el fixture sintético.

Registra cada petición en `requests` ((método, ruta, cuerpo)) para comprobar que nada que no sea lectura sale del cliente.
`mode` fuerza fallos: "ok" | "401" | "403" | "404" | "429" | "500" | "badjson". `page_size` fuerza paginación en la búsqueda.
"""
from __future__ import annotations

import base64
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "jira" / "scrum_fake.json"
ISSUE = re.compile(r"/issue/([A-Z][A-Z0-9]+-[0-9]+)")
COMMENTS = re.compile(r"/issue/([A-Z][A-Z0-9]+-[0-9]+)/comment")


class FakeJira:
    def __init__(self, email: str, token: str, page_size: int = 50) -> None:
        self.data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.expected_auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        self.mode = "ok"
        self.email = email
        self.myself_email = email          # correo que devuelve /myself (otra cuenta = otro correo)
        self.anonymous = False             # caso real: /myself 401 y búsquedas 200 vacías (respuesta anónima)
        self.page_size = page_size
        self.requests: list[tuple[str, str, object]] = []
        self._server: ThreadingHTTPServer | None = None

    def start(self) -> str:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:      # silencio en la consola de las pruebas
                pass

            def _send(self, code: int, payload) -> None:
                raw = payload.encode("utf-8") if isinstance(payload, str) else json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _route(self, method: str, body) -> None:
                path = self.path.split("?", 1)[0]
                if path.startswith("/rest/api/3"):
                    path = path[len("/rest/api/3"):]
                fake.requests.append((method, path, body))
                if fake.mode in ("401", "403", "404", "429", "500"):
                    return self._send(int(fake.mode), {"errorMessages": ["fake"]})
                if fake.anonymous:
                    if method == "GET" and path == "/myself":
                        return self._send(401, {"errorMessages": ["anon"]})
                    if method == "POST" and path == "/search/jql":
                        return self._send(200, {"issues": [], "isLast": True})
                if self.headers.get("Authorization") != fake.expected_auth:
                    return self._send(401, {"errorMessages": ["auth"]})
                if fake.mode == "badjson":
                    return self._send(200, "<html>no es json</html>")
                if method == "GET" and path == "/myself":
                    return self._send(200, {"accountId": "fake-account-id-0001", "displayName": "Persona Ejemplo",
                                            "emailAddress": fake.myself_email})
                if method == "POST" and path == "/search/jql":
                    return self._send(200, fake.search_page(body or {}))
                if method == "GET":
                    m = COMMENTS.fullmatch(path)
                    if m:
                        if m.group(1) not in fake.data["issues"]:
                            return self._send(404, {"errorMessages": ["no existe"]})
                        return self._send(200, {"comments": fake.data["comments"].get(m.group(1), [])})
                    m = ISSUE.fullmatch(path)
                    if m and m.group(1) in fake.data["issues"]:
                        return self._send(200, fake.data["issues"][m.group(1)])
                    return self._send(404, {"errorMessages": ["no existe"]})
                return self._send(405, {"errorMessages": ["método no soportado por el falso"]})

            def do_GET(self) -> None:
                self._route("GET", None)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode("utf-8") if n else ""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw
                self._route("POST", body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/rest/api/3"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def search_page(self, body: dict) -> dict:
        keys = self.data["search"]
        start = self.page_size if body.get("nextPageToken") == "p2" else 0
        chunk = keys[start:start + self.page_size]
        issues = [self.data["issues"][k] for k in chunk]
        more = start + self.page_size < len(keys)
        out = {"issues": issues, "isLast": not more}
        if more:
            out["nextPageToken"] = "p2"
        return out
