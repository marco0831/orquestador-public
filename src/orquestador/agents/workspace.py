"""Preparación del worktree de una tarea: `git fetch origin` (lectura de red autorizada), worktree desde `origin/<base>` en una rama
local `orq/exp-<tarea>` que NO se publica, y la junction de `node_modules` (solo si el lockfile y el árbol instalado coinciden).

Es idempotente: tras una caída a mitad de la preparación, reanudar reutiliza el worktree y completa lo que falte.
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import threading
from pathlib import Path

from ..config.repos import NODE_STACKS
from ..db import tasks as T
from ..errors import OrchestratorError
from ..git.repo_manager import RepoManager, Worktree


def slug(task_id: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", task_id.lower()).strip("-")[:40]
    return s or "tarea"


class WorkspaceService:
    # Un candado por repo: dos tareas del MISMO repo no pueden hacer `git fetch` / `git worktree add` a la vez (Git escribe FETCH_HEAD,
    # packed-refs y .git/worktrees con sus propios bloqueos y una carrera termina en «index.lock»). Entre repos distintos sí corren juntas.
    _git_locks: dict[str, threading.Lock] = {}
    _git_locks_guard = threading.Lock()

    def __init__(self, rm: RepoManager, conn: sqlite3.Connection) -> None:
        self.rm = rm
        self.conn = conn

    @classmethod
    def _repo_lock(cls, repo_short: str) -> threading.Lock:
        with cls._git_locks_guard:
            return cls._git_locks.setdefault(repo_short, threading.Lock())

    def prepare(self, task_id: str) -> dict:
        meta = T.get_meta(self.conn, task_id)
        if meta is None:
            raise OrchestratorError(f"tarea desconocida: {task_id}")
        if meta.worktree_path and Path(meta.worktree_path).is_dir():
            wt = Worktree(meta.repo_short, Path(meta.worktree_path), meta.branch or "", "")
        else:
            self.rm.fetch(meta.repo_short)                                   # git fetch origin (lectura de red)
            wt = self.rm.create_worktree(meta.repo_short, task_id, "exp", slug(task_id), do_fetch=False)
            T.set_worktree(self.conn, task_id, str(wt.path), wt.branch)      # se registra ANTES de enlazar: reanudable
        if self._uses_npm(meta.repo_short) and not os.path.lexists(wt.path / "node_modules"):
            self.rm.link_node_modules(wt)                                    # LockfileMismatch / NodeModulesMismatch detienen la tarea
        return {"path": str(wt.path), "branch": wt.branch}

    def _uses_npm(self, repo_short: str) -> bool:
        """Etapa 12: la junction de node_modules es de los repos Node (npm o pnpm); un repo Gradle no tiene lockfile de Node."""
        return getattr(self.rm.repo(repo_short), "stack", "angular-npm") in NODE_STACKS

    def _create(self, repo_short: str, task_id: str) -> Worktree:
        """Solo Git (fetch + worktree): no toca SQLite, así que puede correr en un hilo."""
        with self._repo_lock(repo_short):
            self.rm.fetch(repo_short)
            return self.rm.create_worktree(repo_short, task_id, "exp", slug(task_id), do_fetch=False)

    async def aprepare(self, task_id: str) -> dict:
        """Como `prepare`, pero SIN bloquear el bucle de eventos: lo lento (fetch, worktree, junction) corre en un hilo y SQLite solo se toca
        en el hilo del bucle (una conexión no se comparte entre hilos). Con varias tareas, una no congela a las demás."""
        meta = T.get_meta(self.conn, task_id)
        if meta is None:
            raise OrchestratorError(f"tarea desconocida: {task_id}")
        if meta.worktree_path and Path(meta.worktree_path).is_dir():
            wt = Worktree(meta.repo_short, Path(meta.worktree_path), meta.branch or "", "")
        else:
            fut = asyncio.ensure_future(asyncio.to_thread(self._create, meta.repo_short, task_id))
            try:
                wt = await asyncio.shield(fut)
            except asyncio.CancelledError:
                # El hilo no se puede detener: se espera a que termine y se REGISTRA el worktree, para que reanudar sea idempotente.
                wt = await fut
                T.set_worktree(self.conn, task_id, str(wt.path), wt.branch)
                raise
            T.set_worktree(self.conn, task_id, str(wt.path), wt.branch)
        if self._uses_npm(meta.repo_short) and not os.path.lexists(wt.path / "node_modules"):
            await asyncio.to_thread(self.rm.link_node_modules, wt)
        return {"path": str(wt.path), "branch": wt.branch}
