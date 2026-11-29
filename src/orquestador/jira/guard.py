"""JiraGuard: la ÚNICA vía a la API de Jira (Etapa 9b). Solo lectura.

Rutas permitidas (relativas a la raíz de la API; sin query string):
  1. GET  /myself                       → "myself"   (¿qué cuenta es el token?)
  2. POST /search/jql                   → "search"   (búsqueda JQL; POST por ser JQL largo, no escribe nada)
  3. GET  /issue/<CLAVE>                → "issue"
  4. GET  /issue/<CLAVE>/comment        → "comments"
El cuerpo de `search` solo puede tener {jql, fields, maxResults, nextPageToken}. Cualquier otro método, ruta, clave
de cuerpo o valor fuera de forma se rechaza ANTES de salir a la red.
"""
from __future__ import annotations

import re

from .errors import JiraBlocked

SEARCH_BODY_KEYS = frozenset({"jql", "fields", "maxResults", "nextPageToken"})
ISSUE = re.compile(r"/issue/([A-Z][A-Z0-9]+-[0-9]+)")
COMMENTS = re.compile(r"/issue/([A-Z][A-Z0-9]+-[0-9]+)/comment")
FIELD = re.compile(r"[A-Za-z0-9_.]{1,64}")


class JiraGuard:
    def check(self, method: str, path: str, body: dict | None = None) -> str:
        """Devuelve el tipo de petición (`myself` | `search` | `issue` | `comments`) o lanza JiraBlocked."""
        if "?" in path or "#" in path or "\n" in path or "\r" in path:
            raise JiraBlocked("ruta con query string o caracteres de control: no permitida")
        if method == "GET":
            if body is not None:
                raise JiraBlocked("GET no admite cuerpo")
            if path == "/myself":
                return "myself"
            if COMMENTS.fullmatch(path):
                return "comments"
            if ISSUE.fullmatch(path):
                return "issue"
            raise JiraBlocked(f"GET {path}: ruta no permitida")
        if method == "POST" and path == "/search/jql":
            self._check_search(body)
            return "search"
        raise JiraBlocked(f"{method} {path}: no permitido (la integración es de solo lectura)")

    @staticmethod
    def _check_search(body: dict | None) -> None:
        if not isinstance(body, dict):
            raise JiraBlocked("búsqueda: el cuerpo debe ser un objeto JSON")
        extra = set(body) - SEARCH_BODY_KEYS
        if extra:
            raise JiraBlocked(f"búsqueda: claves no permitidas en el cuerpo: {sorted(extra)}")
        jql = body.get("jql")
        if not isinstance(jql, str) or not 10 <= len(jql) <= 2000 or "\x00" in jql:
            raise JiraBlocked("búsqueda: jql ausente o fuera de rango")
        if "fields" in body:
            f = body["fields"]
            if not isinstance(f, list) or len(f) > 50 or not all(isinstance(x, str) and FIELD.fullmatch(x) for x in f):
                raise JiraBlocked("búsqueda: fields debe ser una lista de nombres de campo")
        if "maxResults" in body:
            m = body["maxResults"]
            if isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= 100:
                raise JiraBlocked("búsqueda: maxResults fuera de rango (1..100)")
        if "nextPageToken" in body:
            t = body["nextPageToken"]
            if not isinstance(t, str) or len(t) > 2000:
                raise JiraBlocked("búsqueda: nextPageToken no válido")
