"""Verificación cruzada de GATE-RELEASE: fila de `gates` (domain.sqlite) contra el estado de LangGraph."""
from __future__ import annotations

import sqlite3

from .graph.state import TaskState


def make_release_verifier(conn: sqlite3.Connection, gate: str = "GATE-RELEASE", extra=None):
    """Devuelve verify(state, decision) -> (ok, motivo). Solo lee; no tiene efectos secundarios. `extra(state, decision) -> (ok, motivo)` se
    ejecuta al final si todo lo demás pasó (9.5: recálculo del release_hash)."""
    def verify(state: TaskState, decision: dict) -> tuple[bool, str]:
        row = conn.execute(
            "SELECT status, plan_hash, decided_at, decided_by FROM gates "
            "WHERE task_id=? AND gate=? ORDER BY id DESC LIMIT 1",
            (state.task_id, gate)).fetchone()
        if row is None:
            return False, f"no hay fila {gate} en domain.sqlite"
        status, row_hash, decided_at, decided_by = row
        if status != "approved":
            return False, f"la fila del gate está '{status}', no 'approved'"
        if row_hash != state.plan_hash:
            return False, "plan_hash de la fila distinto del estado de LangGraph"
        if not decided_by or decided_by != decision.get("decided_by"):
            return False, "decided_by de la fila distinto del de la reanudación"
        if not decided_at:
            return False, "la fila no tiene decided_at"
        runs = conn.execute("SELECT finished_at FROM runs WHERE task_id=? AND agent_name='frontend_implementer'",
                            (state.task_id,)).fetchall()
        if not runs:
            return False, "no hay runs del implementer en domain.sqlite"
        if any(f is None for (f,) in runs):
            return False, "hay un run del implementer sin terminar"
        last = max(f for (f,) in runs)
        if not decided_at > last:
            return False, f"decided_at ({decided_at}) no es posterior al último run del implementer ({last})"
        if extra is not None:
            return extra(state, decision)
        return True, "ok"
    return verify
