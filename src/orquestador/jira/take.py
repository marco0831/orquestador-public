"""`orq jira take <CLAVE> --repo <r> --mode verify|full [--comments N]`. Dos pasos, SIN lanzar `run`:

1. prepare(): valida clave, repo, modo, claves repetidas y N; lee el ticket (solo lectura); construye el requerimiento saneado y
   lo escribe en logs/jira/<CLAVE>.md para revisarlo. No crea nada en la base ni en data/requirements.
2. commit(): exige consola real, pide teclear la clave y solo entonces guarda el requerimiento (store_requirement) y crea la
   tarea con id = clave y jira_key = clave.
"""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection

from ..config.repos import check_task_mode, load_repos
from ..db import tasks as T
from ..memory.sanitize import sensitive_env_values
from ..requirements import RequirementError, requirement_path, store_requirement
from .client import JiraClient
from .config import JiraConfig
from .errors import JiraError
from .requirement import build_requirement, comments_from_jira, ticket_from_issue

KEY = re.compile(r"[A-Z][A-Z0-9]+-[0-9]+")
TAKE_MODES = ("verify", "full")


@dataclass(frozen=True)
class Draft:
    key: str
    repo: str
    mode: str
    title: str
    text: str
    path: Path


def _write_draft(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def prepare(client: JiraClient, cfg: JiraConfig, *, key: str, repo: str, mode: str, comments_n: int, repos_path: Path,
            conn: Connection, draft_dir: Path, secrets=()) -> Draft:
    if not KEY.fullmatch(key):
        raise JiraError(f"clave de Jira no válida: {key!r} (formato SCRUM-123)")
    if mode not in TAKE_MODES:
        raise JiraError(f"take admite solo modos {', '.join(TAKE_MODES)} (recibido: {mode})")
    repos = load_repos(repos_path).repos
    cfg_repo = next((r for r in repos if r.short == repo), None)
    if cfg_repo is None:
        raise JiraError(f"repo no autorizado: {repo} (usa {', '.join(r.short for r in repos)})")
    why = check_task_mode(cfg_repo, mode)
    if why:
        raise JiraError(why)
    if not 0 <= comments_n <= cfg.take.max_comments:
        raise JiraError(f"--comments debe estar entre 0 y {cfg.take.max_comments}")
    if T.get_meta(conn, key) is not None:
        raise JiraError(f"clave repetida: ya existe la tarea {key}; no se crea otra")
    if requirement_path(key, None).exists():
        raise JiraError(f"clave repetida: ya existe un requerimiento para {key}; no se sobrescribe")
    client.verify_identity(cfg.site.email)                # antes de leer el ticket
    issue = client.issue(key)
    if str(issue.get("key", "")) != key:
        raise JiraError(f"Jira devolvió otra clave ({issue.get('key')!r}) para {key}; se detiene")
    ticket = ticket_from_issue(issue, cfg.site.host, secrets)
    comments = comments_from_jira(client.comments(key), comments_n, secrets) if comments_n else []
    text = build_requirement(ticket, comments)
    path = draft_dir / f"{key}.md"
    _write_draft(path, text)
    return Draft(key=key, repo=repo, mode=mode, title=ticket.title or key, text=text, path=path)


def commit(conn: Connection, draft: Draft, *, tty_ok: bool, confirm: Callable[[str], str]) -> str:
    """Guarda el requerimiento y crea la tarea SOLO con consola real y la clave tecleada. Devuelve el SHA-256 del requerimiento."""
    if not tty_ok:
        raise JiraError("la confirmación exige una terminal interactiva (TTY); no se creó nada")
    if confirm(f"Teclea la clave {draft.key} para confirmar: ").strip() != draft.key:
        raise JiraError("la clave no coincide; no se creó nada")
    return _create(conn, draft)


def commit_auto(conn: Connection, draft: Draft, *, session) -> str:
    """`orq auto` (ADR 0033): sin tecleo por ticket. Solo dentro de una sesión ya confirmada en consola real (`session.confirmed`)."""
    if session is None or not getattr(session, "confirmed", False):
        raise JiraError("crear tareas sin confirmación exige una sesión de `orq auto` confirmada")
    return _create(conn, draft)


def _create(conn: Connection, draft: Draft) -> str:
    try:
        sha = store_requirement(draft.key, draft.text)
    except RequirementError as e:
        raise JiraError(str(e)) from e
    try:
        T.create_task(conn, draft.key, draft.repo, draft.title, mode=draft.mode, requirement_sha256=sha, jira_key=draft.key)
    except Exception as e:  # noqa: BLE001 - no dejar un requerimiento huérfano si la tarea no se creó
        requirement_path(draft.key, None).unlink(missing_ok=True)
        raise JiraError(f"no se pudo crear la tarea {draft.key}: {e}") from e
    return sha


def default_draft_dir(logs_dir: Path) -> Path:
    return logs_dir / "jira"


def env_secrets(env: Mapping[str, str]) -> list[str]:
    """Valores de variables sensibles (incluido JIRA_API_TOKEN): se redactan si aparecen en un ticket o comentario."""
    return sensitive_env_values(env)
