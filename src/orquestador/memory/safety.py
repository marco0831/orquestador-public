"""La memoria local nunca se publica: `.orchestrator/` no puede estar rastreada, preparada ni visible."""
from __future__ import annotations

from pathlib import Path

from ..errors import OrchestratorError
from ..git.guard import GitGuard
from .store import MEM_DIR


class MemoryTrackedError(OrchestratorError):
    pass


def verify_memory_not_tracked(guard: GitGuard, worktree: Path) -> None:
    """Falla si `.orchestrator/` está rastreada, en el índice o visible en `status` (sin excluir)."""
    tracked = guard.out(["ls-files", "-z", "--", MEM_DIR], worktree)
    if tracked.strip("\0"):
        raise MemoryTrackedError(f"{MEM_DIR}/ está rastreada por Git: {tracked.split(chr(0))[0]}")
    staged = guard.out(["diff", "--cached", "--name-only", "-z", "--", MEM_DIR], worktree)
    if staged.strip("\0"):
        raise MemoryTrackedError(f"{MEM_DIR}/ está preparada para commit: {staged.split(chr(0))[0]}")
    visible = guard.out(["status", "--porcelain", "--", MEM_DIR], worktree)
    if visible.strip():
        raise MemoryTrackedError(f"{MEM_DIR}/ es visible para Git (no está excluida): {visible.strip()[:80]}")


def verify_memory_excluded(guard: GitGuard, repo: Path) -> None:
    """La exclusión debe estar EN VIGOR aunque `.orchestrator/` esté vacía: Git no ve directorios vacíos, así que
    `verify_memory_not_tracked` pasaría y la primera entrada escrita quedaría visible. Se consulta `check-ignore`."""
    r = guard.run(["check-ignore", "-q", "--", f"{MEM_DIR}/memory/.probe"], repo)
    if r.returncode == 1:
        raise MemoryTrackedError(f"{MEM_DIR}/ no está excluida (.git/info/exclude): no se escribe memoria")
    if r.returncode != 0:
        raise MemoryTrackedError(f"no se pudo comprobar la exclusión de {MEM_DIR}/: {r.stderr.strip()[:80]}")
