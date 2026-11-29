"""Editar el requerimiento de una tarea SIN cambiarle el id (ADR 0036, `orq tasks amend`).

Solo antes de implementar: la tarea debe estar `pending` o esperando GATE-PLAN. Entonces:
  1. el requerimiento anterior se conserva como `<id>.prev-<sha8>.md` (nunca se pierde ni se sobrescribe);
  2. el GATE-PLAN pendiente se registra como rechazado por `amend:<usuario>` (queda en el historial de gates);
  3. se borra el hilo de LangGraph de la tarea (checkpoints): el siguiente `run` arranca de cero con el texto nuevo;
  4. la tarea vuelve a `pending` con el sha nuevo. El worktree, si existe, se reutiliza (aún no tiene cambios).
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from .db import tasks as T
from .errors import OrchestratorError
from .requirements import requirement_path, store_requirement

AMEND_PREFIX = "amend:"


def can_amend(conn, task_id: str) -> tuple[T.TaskMeta, int | None]:
    """(meta, id del GATE-PLAN pendiente o None). Lanza si la tarea no se puede editar."""
    meta = T.get_meta(conn, task_id)
    if meta is None:
        raise OrchestratorError(f"tarea desconocida: {task_id}")
    if meta.status == "pending":
        return meta, None
    g = T.latest_gate(conn, task_id)
    if meta.status == "waiting_gate" and g is not None and g[1] == "GATE-PLAN" and g[3] == "pending":
        return meta, g[0]
    raise OrchestratorError(f"{task_id} está en {meta.status}: solo se edita en pending o esperando GATE-PLAN "
                            "(después ya hay código escrito; crea otra tarea)")


async def amend_task(conn, saver, task_id: str, text: str, user: str, home=None) -> str:
    meta, gate_id = can_amend(conn, task_id)
    cur = requirement_path(task_id, home)
    prev = cur.with_name(f"{task_id}.prev-{(meta.requirement_sha256 or 'none')[:8]}.md")
    if cur.is_file():
        os.replace(cur, prev)
    try:
        sha = store_requirement(task_id, text, home)
    except Exception:
        if prev.is_file():
            os.replace(prev, cur)                       # deja todo como estaba
        raise
    if gate_id is not None:
        T.decide_gate(conn, gate_id, "rejected", AMEND_PREFIX + user)
    await saver.adelete_thread(task_id)
    conn.execute("UPDATE tasks SET requirement_sha256=?, status='pending', updated_at=? WHERE id=?",
                 (sha, datetime.now(timezone.utc).isoformat(), task_id))
    conn.commit()
    return sha
