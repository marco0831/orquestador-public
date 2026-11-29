"""Nodos de gate. Cada gate vive en su nodo; NO hay efectos secundarios antes de interrupt().

La reanudación debe traer {"decision", "plan_hash", "decided_by"}; si el hash no coincide con el
del estado, el gate rechaza. El único camino de reanudación es el comando humano `gate approve`
(con TTY) más el scheduler; ningún agente ni configuración puede desactivar estos nodos.
"""
from __future__ import annotations

from collections.abc import Callable

from langgraph.types import interrupt

from .nodes import plan_hash
from .state import CLEAR_HALT, TaskState

APPROVE = "approved"


def verify_decision(decision: object, state: TaskState) -> tuple[bool, str]:
    if not isinstance(decision, dict):
        return False, "decisión inválida"
    if not decision.get("decided_by"):
        return False, "decisión sin decided_by"
    if plan_hash(state.plan, state.plan_files) != state.plan_hash:
        return False, "el plan o sus archivos no coinciden con su hash (estado alterado)"
    if decision.get("plan_hash") != state.plan_hash:
        return False, "plan_hash no coincide con el estado (plan modificado o decisión ajena)"
    if decision.get("decision") != APPROVE:
        return False, "decisión rechazada"
    return True, "aprobado"


def _payload(gate: str, state: TaskState, **extra) -> dict:
    return {"gate": gate, "task_id": state.task_id, "plan": state.plan,
            "plan_files": list(state.plan_files), "plan_hash": state.plan_hash, **extra}


async def gate_plan(state: TaskState) -> dict:
    decision = interrupt(_payload("GATE-PLAN", state))
    ok, why = verify_decision(decision, state)
    return {"detail": "GATE-PLAN aprobado"} if ok else {"status": "rejected", "detail": why}


ReleaseVerifier = Callable[[TaskState, dict], tuple[bool, str]]


def _make_gate(name: str, verifier: ReleaseVerifier | None):
    """Gate de cierre con verificación cruzada opcional (fila de `gates` vs estado de LangGraph).

    El verificador solo LEE (sin efectos secundarios) y se ejecuta DESPUÉS de interrupt().
    Si no cuadra, la tarea se detiene en `failed`.
    """
    async def gate(state: TaskState) -> dict:
        decision = interrupt(_payload(name, state, mode=state.mode, results={
            k: v.status for k, v in state.results.items()}))
        ok, why = verify_decision(decision, state)
        if not ok:
            return {"status": "rejected", "detail": why}
        if verifier is not None:
            ok, why = verifier(state, decision)
            if not ok:
                return {"status": "failed", "detail": f"verificación cruzada: {why}"}
        return {"detail": f"{name} aprobado"}
    return gate


def make_gate_release(verifier: ReleaseVerifier | None = None):
    """GATE-RELEASE: reservado para PUBLICAR (Etapa 9). Ninguna ruta de los modos `analysis` y `experiment` llega a él."""
    return _make_gate("GATE-RELEASE", verifier)


def make_gate_cierre(verifier: ReleaseVerifier | None = None):
    """GATE-CIERRE: cierra un experimento (modo `experiment`): se revisa el diff y no se publica nada."""
    return _make_gate("GATE-CIERRE", verifier)


async def human_intervention(state: TaskState) -> dict:
    """Se alcanza al superar el límite de reintentos, al detenerse un paso con escritura (capa 3 / interrupción) o al
    vencer la espera de bloqueos de archivos. approved = reintentar; rejected = abortar."""
    decision = interrupt(_payload("HUMAN-INTERVENTION", state, retries=state.retries, halt=state.halt,
                                  lock_timeout=state.lock_timeout))
    ok, why = verify_decision(decision, state)
    if ok:
        # La persona decidió reintentar (también tras una interrupción o un fallo de capa 3): se limpia el motivo.
        upd = {"halt": CLEAR_HALT, "lock_timeout": False, "detail": "intervención humana: reintentar"}
        if not state.rate_limited_node:        # tras un límite de tasa NO se reinician los reintentos reviewer->implementer
            upd.update(retries=0, review_ok=None)
        return upd
    return {"status": "aborted", "detail": why}
