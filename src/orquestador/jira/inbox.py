"""`orq jira inbox`: tickets asignados a la persona en los estados de config/jira.toml. SOLO LECTURA en Jira.

«Nuevos» = claves que no estaban en la última consulta correcta (archivo `logs/jira/seen.json`, fuera del repo). Si la consulta
falla (token, red), no se actualiza el archivo y no se envía nada. El aviso ntfy es solo el conteo: `jira <n> nuevos`.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from .client import JiraClient
from .config import JiraConfig
from .errors import JiraError
from .text import clean_line

FIELDS = ["summary", "status", "priority"]


@dataclass(frozen=True)
class Row:
    key: str
    title: str
    status: str
    priority: str


def fetch_inbox(client: JiraClient, cfg: JiraConfig, secrets=()) -> list[Row]:
    rows: list[Row] = []
    seen_keys: set[str] = set()
    token: str | None = None
    for _ in range(cfg.inbox.max_pages):
        data = client.search(cfg.inbox.jql, FIELDS, cfg.inbox.max_results, token)
        for issue in data.get("issues", []) or []:
            key = str(issue.get("key", ""))
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            f = issue.get("fields") or {}
            rows.append(Row(
                key=key,
                title=clean_line(f.get("summary", ""), secrets),
                status=clean_line((f.get("status") or {}).get("name", ""), secrets),
                priority=clean_line((f.get("priority") or {}).get("name", "sin prioridad"), secrets),
            ))
        token = data.get("nextPageToken")
        if not token or data.get("isLast") is True:
            break
    return rows


def load_seen(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        keys = data["keys"]
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError("forma")
        return set(keys)
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise JiraError(f"{path.name} no es legible ({type(e).__name__}): se detiene para no contar tickets nuevos de más") from e


def save_seen(path: Path, keys: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"keys": keys}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def run_inbox(client: JiraClient, cfg: JiraConfig, seen_path: Path, secrets=(), notifier=None) -> tuple[list[Row], int]:
    """Devuelve (filas, nuevos). Si algo falla antes de guardar, lanza JiraError y no cambia el estado ni avisa."""
    client.verify_identity(cfg.site.email)                # antes de leer nada: un token anónimo daría «0 tickets» sin error
    rows = fetch_inbox(client, cfg, secrets)
    seen = load_seen(seen_path)
    new = sum(1 for r in rows if r.key not in seen)
    save_seen(seen_path, [r.key for r in rows])
    if new and notifier is not None:
        notifier.send_text(f"jira {new} nuevos")
    return rows, new
