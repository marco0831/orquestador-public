"""Atajos de la CLI: reescriben argv a los comandos largos ANTES de argparse. No saltan ningún gate ni confirmación:
el comando expandido pasa por exactamente el mismo flujo (consola real, id/hash tecleado) que si se escribiera completo.

    orq go 4374 [4375 ...] [--max-usd X]  ->  run --real --watch --tasks SCRUM-4374 ...
    orq take 4374 staff [full] [--comments N] -> jira take SCRUM-4374 --repo staffpanel --mode verify|full
    orq inbox                              ->  jira inbox
    orq ls                                 ->  tasks list
    orq wl                                 ->  worktree list
    orq show|ok|no 4374                    ->  gate show|approve|reject SCRUM-4374
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from .errors import OrchestratorError

JIRA_PREFIX = "SCRUM"
DEFAULT_TAKE_MODE = "verify"
TAKE_MODES = ("verify", "full")
SIMPLE = {"inbox": ["jira", "inbox"], "ls": ["tasks", "list"], "wl": ["worktree", "list"]}
GATE = {"show": "show", "ok": "approve", "no": "reject"}
HELP = ("atajos: go <id...> | take <id> <repo> [verify|full] | inbox | ls | wl | show|ok|no <id>  "
        f"(un id solo numérico se completa como {JIRA_PREFIX}-<n>)")
_JIRA_KEY = re.compile(r"[A-Za-z][A-Za-z0-9]+-[0-9]+")


class ShortcutError(OrchestratorError):
    pass


def task_id(raw: str) -> str:
    """`4374` -> `SCRUM-4374`; `scrum-4374` -> `SCRUM-4374`; cualquier otro id (B1, T-...) queda igual."""
    s = raw.strip()
    if s.isdigit():
        return f"{JIRA_PREFIX}-{s}"
    if _JIRA_KEY.fullmatch(s):
        return s.upper()
    return s


def _ids(items: Sequence[str]) -> list[str]:
    out = [task_id(p) for item in items for p in item.split(",") if p.strip()]
    if not out:
        raise ShortcutError("falta el id de la tarea")
    return out


def resolve_repo(raw: str, shorts: Sequence[str]) -> str:
    """Nombre corto exacto o prefijo único (`staff` -> `staffpanel`, `met` -> `metria`)."""
    s = raw.lower()
    if s in shorts:
        return s
    hits = [r for r in shorts if r.startswith(s)]
    if len(hits) != 1:
        raise ShortcutError(f"repo {raw!r} {'ambiguo' if hits else 'desconocido'}; usa uno de: {', '.join(shorts)}")
    return hits[0]


def _split_flags(rest: Sequence[str]) -> tuple[list[str], list[str]]:
    i = next((k for k, a in enumerate(rest) if a.startswith("-")), len(rest))
    return list(rest[:i]), list(rest[i:])


def expand(argv: Sequence[str], repo_shorts: Callable[[], Sequence[str]]) -> list[str]:
    """Devuelve argv expandido; si el primer argumento no es un atajo, lo devuelve sin cambios."""
    if not argv:
        return list(argv)
    head, rest = argv[0], list(argv[1:])
    if head in SIMPLE:
        return SIMPLE[head] + rest
    if head in GATE:
        pos, flags = _split_flags(rest)
        if len(pos) != 1:
            raise ShortcutError(f"uso: orq {head} <id>")
        return ["gate", GATE[head], task_id(pos[0]), *flags]
    if head == "go":
        pos, flags = _split_flags(rest)
        return ["run", "--real", "--watch", "--tasks", *_ids(pos), *flags]
    if head == "take":
        pos, flags = _split_flags(rest)
        if len(pos) not in (2, 3):
            raise ShortcutError("uso: orq take <id> <repo> [verify|full] [--comments N]")
        mode = pos[2] if len(pos) == 3 else DEFAULT_TAKE_MODE
        if mode not in TAKE_MODES:
            raise ShortcutError(f"modo {mode!r} no válido para take: {' | '.join(TAKE_MODES)}")
        return ["jira", "take", task_id(pos[0]), "--repo", resolve_repo(pos[1], list(repo_shorts())), "--mode", mode, *flags]
    return list(argv)
