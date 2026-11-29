"""Diff del worktree calculado por el orquestador (el agente nunca lo calcula ni lo resume): para el reviewer y para el gate.

Incluye archivos modificados/borrados (diff contra HEAD) y archivos NUEVOS (contenido completo, con marca). Excluye `node_modules/` y
`.orchestrator/`. Si supera el máximo se trunca CON AVISO y el llamador lo sabe (el reviewer no puede aprobar un diff truncado).
"""
from __future__ import annotations

from pathlib import Path

from ..git.changes import EXEMPT_TOP_LEVEL, _norm
from ..git.guard import GitGuard

PER_FILE_NEW_CHARS = 20_000
CHUNK = 40


def _split(out: str) -> list[str]:
    return sorted({_norm(p) for p in out.split("\0") if p and _norm(p).split("/", 1)[0] not in EXEMPT_TOP_LEVEL})


def changed_files(guard: GitGuard, worktree: Path) -> tuple[list[str], list[str]]:
    """(rastreados modificados o borrados, archivos nuevos sin rastrear)."""
    tracked = _split(guard.out(["diff", "--name-only", "--no-renames", "-z", "HEAD"], worktree))
    new = _split(guard.out(["ls-files", "--others", "--exclude-standard", "-z"], worktree))
    return tracked, new


def diff_for_review(guard: GitGuard, worktree: Path, max_chars: int) -> tuple[str, bool]:
    worktree = Path(worktree)
    tracked, new = changed_files(guard, worktree)
    parts: list[str] = []
    for i in range(0, len(tracked), CHUNK):
        parts.append(guard.out(["diff", "HEAD", "--no-color", "--", *tracked[i:i + CHUNK]], worktree))
    for rel in new:
        f = worktree / rel
        head = f"diff --git a/{rel} b/{rel}\nARCHIVO NUEVO: {rel}\n"
        try:
            data = f.read_bytes()
        except OSError as e:
            parts.append(head + f"(no se pudo leer: {type(e).__name__})\n")
            continue
        if b"\x00" in data[:8000]:
            parts.append(head + f"(archivo binario, {len(data)} bytes)\n")
            continue
        text = data.decode("utf-8", "replace")
        cut = len(text) > PER_FILE_NEW_CHARS
        body = "\n".join("+" + ln for ln in text[:PER_FILE_NEW_CHARS].split("\n"))
        parts.append(head + body + ("\n[... archivo truncado ...]\n" if cut else "\n"))
    text = "".join(parts)
    if len(text) > max_chars:
        return text[:max_chars] + "\n[... DIFF TRUNCADO por tamaño ...]\n", True
    return text, False


def diff_stat(guard: GitGuard, worktree: Path) -> str:
    tracked, new = changed_files(guard, Path(worktree))
    out = guard.out(["diff", "HEAD", "--stat", "--no-color", "--", *tracked], Path(worktree)) if tracked else ""
    if new:
        out += "".join(f" {p} | archivo NUEVO\n" for p in new)
    return out.strip() or "(sin cambios)"
