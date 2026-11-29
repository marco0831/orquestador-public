"""Capa 3 del gate: los cambios del worktree deben ser un subconjunto de los archivos del plan aprobado.

Si hay cambios fuera del plan, el resultado es `ok=False` (el run falla y va a revisión humana).
Esta función NUNCA revierte nada.
"""
from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .guard import GitGuard

# Directorios que el orquestador crea o enlaza y que no cuentan como cambios del agente.
# (Su escritura la impiden las rutas protegidas del PermissionManager, no esta verificación.)
EXEMPT_TOP_LEVEL = ("node_modules", ".orchestrator")


@dataclass
class ChangeReport:
    ok: bool
    changed: list[str] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)


def _norm(p: str) -> str:
    p = p.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def _matches(path: str, pattern: str) -> bool:
    pattern = _norm(pattern)
    if pattern.endswith("/"):
        pattern += "**"
    return fnmatch.fnmatchcase(path, pattern.replace("**", "*"))


def changed_paths(guard: GitGuard, worktree: Path) -> list[str]:
    """Modificados, borrados, renombrados (como borrado + alta), staged y no rastreados."""
    tracked = guard.out(["diff", "--name-only", "--no-renames", "-z", "HEAD"], worktree)
    untracked = guard.out(["ls-files", "--others", "--exclude-standard", "-z"], worktree)
    paths = {_norm(p) for p in (tracked + "\0" + untracked).split("\0") if p}
    return sorted(p for p in paths if p.split("/", 1)[0] not in EXEMPT_TOP_LEVEL)


def verify_changes(guard: GitGuard, worktree: Path, allowed: Iterable[str]) -> ChangeReport:
    allowed = list(allowed)
    changed = changed_paths(guard, worktree)
    unexpected = [p for p in changed if not any(_matches(p, a) for a in allowed)]
    return ChangeReport(ok=not unexpected, changed=changed, unexpected=unexpected)
