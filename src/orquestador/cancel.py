"""proto.8: cancela una tarea atascada (estado terminal `cancelled`), libera sus bloqueos y conserva rama/worktree/evidencia.
proto.11: si el worktree tiene cambios sin confirmar, guarda su diff como evidencia (sin retirar ni descartar nada)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .db import tasks as T
from .errors import GateError
from .locks import FileLockManager


def cancel_task(conn: sqlite3.Connection, task_id: str, *, rm=None, logs_dir: Path | str | None = None) -> dict:
    """Valida el estado, pasa la tarea a `cancelled`, guarda el patch (si hay `rm` y `logs_dir`) y libera sus bloqueos.
    NO retira ni descarta rama/worktree. Un fallo al guardar el patch NO impide la cancelación."""
    meta = T.get_meta(conn, task_id)
    if meta is None:
        raise GateError(f"La tarea {task_id} no existe")
    if meta.status == "done" or meta.status in T.TERMINAL_BAD:
        raise GateError(f"La tarea {task_id} ya está en estado terminal ({meta.status}); no se puede cancelar")
    T.set_status(conn, task_id, "cancelled")
    patch, patch_error = None, None
    if rm is not None and logs_dir is not None and meta.worktree_path:
        try:
            from .wt_retire import RetireService
            res = RetireService(rm, conn, logs_dir).save_patch_only(task_id)
            patch = res["path"] if res else None
        except Exception as e:  # la cancelación es lo prioritario
            patch_error = f"{type(e).__name__}: {e}"
    freed = FileLockManager(conn).release(task_id)
    out = {"branch": meta.branch, "worktree": meta.worktree_path, "freed_locks": freed, "patch": patch}
    if patch_error:
        out["patch_error"] = patch_error
    return out
