"""Alta del token de Jira (`orq jira auth`): se verifica contra `/myself` ANTES de guardarlo.

Si la verificación falla, no se escribe nada en el almacén. Sin consola: la entrada del token la pone el CLI.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from . import secrets as jira_secrets
from .client import JiraClient
from .config import JiraConfig


def verify_and_store(cfg: JiraConfig, env: Mapping[str, str], token: str, home: Path, *,
                     base_url: str | None = None) -> Path:
    client = JiraClient(cfg, env, base_url=base_url, token=token)
    client.verify_identity(cfg.site.email)
    return jira_secrets.store(token, home)
