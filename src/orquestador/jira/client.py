"""Cliente HTTP de Jira (solo lectura). Toda petición pasa por JiraGuard antes de salir a la red.

- Autenticación básica con el correo de config/jira.toml y el token (`token_env` o almacén DPAPI vía `secrets.resolve`).
- El token nunca se imprime. El almacén vive fuera del repo (`%LOCALAPPDATA%/orquestador/secrets/`).
- Sin reintentos: no hay escrituras que proteger y un 429 se informa tal cual.
- 401/403 → JiraAuthError («token inválido, caducado o sin alcance»): el llamador no hace nada más.
- `base_url` y `opener` son inyectables: las pruebas apuntan a un servidor local falso.
"""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .config import JiraConfig, api_root
from .errors import AUTH_MSG, IDENTITY_MSG, JiraAuthError, JiraError, JiraIdentityError
from .guard import JiraGuard
from . import secrets as jira_secrets

MAX_RESPONSE_BYTES = 5_000_000


class JiraClient:
    def __init__(self, cfg: JiraConfig, env: Mapping[str, str], *, base_url: str | None = None,
                 home: Path | None = None, token: str | None = None) -> None:
        if token is None:
            token = jira_secrets.resolve(cfg.site.token_env, env, home)
        token = (token or "").strip()
        if not token:
            raise JiraAuthError(f"falta el token de Jira: {AUTH_MSG}")
        self.token = token                                          # para scrub de secretos en take; no se imprime
        creds = f"{cfg.site.email}:{token}".encode("utf-8")
        self._auth = "Basic " + base64.b64encode(creds).decode("ascii")
        self._root = (base_url or api_root(cfg.site)).rstrip("/")
        self._timeout = cfg.site.timeout_s
        self._guard = JiraGuard()

    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        self._guard.check(method, path, body)                 # antes de cualquier red
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Authorization": self._auth, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self._root + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as r:      # noqa: S310 - host validado en config/jira.toml
                raw = r.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            if code in (401, 403):
                raise JiraAuthError(AUTH_MSG) from None
            if code == 404:
                raise JiraError("ticket inexistente o sin acceso (HTTP 404)") from None
            if code == 429:
                raise JiraError("límite de peticiones de Jira (HTTP 429); vuelve a intentarlo más tarde") from None
            raise JiraError(f"Jira respondió HTTP {code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise JiraError("sin conexión con Jira (red o tiempo agotado)") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise JiraError("respuesta de Jira demasiado grande")
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise JiraError("la respuesta de Jira no es JSON válido") from None

    def myself(self) -> dict:
        return self._call("GET", "/myself")

    def verify_identity(self, email: str) -> None:
        """Antes de cualquier otra lectura: /myself debe devolver 200 con accountId y el correo de config/jira.toml.
        Jira responde a un token inválido con búsquedas ANÓNIMAS vacías (200), así que sin esta comprobación parecería «0 tickets»."""
        try:
            me = self.myself()
        except JiraAuthError:
            raise JiraIdentityError(IDENTITY_MSG) from None
        account = me.get("accountId") if isinstance(me, dict) else None
        mail = me.get("emailAddress") if isinstance(me, dict) else None
        if not account or not isinstance(mail, str) or mail.strip().lower() != email.strip().lower():
            raise JiraIdentityError(IDENTITY_MSG)

    def search(self, jql: str, fields: list[str], max_results: int, next_page_token: str | None = None) -> dict:
        body: dict[str, Any] = {"jql": jql, "fields": fields, "maxResults": max_results}
        if next_page_token:
            body["nextPageToken"] = next_page_token
        return self._call("POST", "/search/jql", body)

    def issue(self, key: str) -> dict:
        return self._call("GET", f"/issue/{key}")

    def comments(self, key: str) -> list[dict]:
        data = self._call("GET", f"/issue/{key}/comment")
        return list(data.get("comments", [])) if isinstance(data, dict) else []
