"""Funciones de ruteo del grafo, puras y probables una a una. El modo de la tarea decide el camino:

  analysis   : prepare_worktree -> analista (+ux) -> GATE-PLAN -> finish_analysis                      (fin; aprobar = aceptar el análisis)
  experiment : ... -> GATE-PLAN -> acquire_locks -> implementer -> build_check -> reviewer -> GATE-CIERRE -> cierre
  verify     : ... -> build_check -> verify_unit -> verify_e2e -> reviewer -> verify_final -> GATE-CIERRE -> cierre        (no publica)
  full       : ... -> build_check -> verify_unit -> verify_e2e -> reviewer -> final_validator -> GATE-RELEASE -> release   (SECUENCIAL como verify;
               9.4b: sin ramas paralelas; `release` es un stub fail-closed: no publica y deja la tarea en `failed`)

GATE-RELEASE está reservado para PUBLICAR (Etapa 9): ninguna ruta de los modos `experiment`, `verify` ni `analysis` puede llegar a él.
"""
from __future__ import annotations

from langgraph.graph import END

from .state import TaskState

FULL_ONLY_NODES = ("final_validator", "gate_release", "release")
TESTED_MODES = ("verify", "full")        # modos con pruebas autoritativas (unit y e2e los ejecuta el orquestador) ANTES del reviewer


def running(s: TaskState) -> bool:
    return s.status == "running"


def route_after_gate_plan(s: TaskState):
    if not running(s):
        return END
    return "finish_analysis" if s.mode == "analysis" else "acquire_locks"


def route_after_prepare(s: TaskState):
    """Modo verify: si el `npm test` de base (origin/dev) no pasa, la tarea ya está `failed` y no se lanza ningún agente."""
    return "analista" if running(s) else END


def route_after_analyst(s: TaskState):
    return "human_intervention" if s.halt else "gate_plan"      # límite de tasa agotado -> la persona


def route_locks(s: TaskState):
    if not running(s):
        return END
    return "human_intervention" if s.lock_timeout else "implementer"


def route_after_write(s: TaskState):
    return "human_intervention" if s.halt else "build_check"


def _retry(s: TaskState, max_retries: int):
    return "implementer" if s.retries <= max_retries else "human_intervention"


def route_after_build(s: TaskState, max_retries: int):
    if s.build is not None and not s.build.get("ok", True):
        return _retry(s, max_retries)           # build_check ya sumó el reintento
    return "verify_unit" if s.mode in TESTED_MODES else "reviewer"      # verify y full: las pruebas corren ANTES de la revisión (ella recibe sus resultados)


def route_review(s: TaskState, max_retries: int):
    if s.halt:
        return "human_intervention"             # límite de tasa agotado en el reviewer: no cuenta como revisión fallida
    if s.review_ok:
        # Nunca una lista: no hay ramas paralelas. verify cierra en GATE-CIERRE (verify_final); full va a final_validator -> GATE-RELEASE;
        # analysis/experiment NUNCA salen hacia final_validator/release. Las pruebas ya corrieron antes del reviewer.
        if s.mode == "full":
            return "final_validator"
        return "verify_final" if s.mode == "verify" else "gate_cierre"
    return _retry(s, max_retries)


def after_verify_step(nxt: str):
    """Tras `verify_unit` / `verify_e2e`: un `halt` (capa 3, interrupción, límite de tasa) va a la persona; si no, al paso siguiente."""
    def route(s: TaskState):
        if s.halt:
            return "human_intervention"
        return nxt if running(s) else END
    return route


def route_after_verify_final(s: TaskState):
    """`verify_final` decide solo con las ejecuciones del orquestador: aprobado -> GATE-CIERRE; no aprobado -> la tarea falla (END)."""
    if s.halt:
        return "human_intervention"
    return "gate_cierre" if running(s) else END


def route_final(s: TaskState):
    if s.halt:
        return "human_intervention"
    return "gate_release" if running(s) else END


def after_human(s: TaskState):
    """Tras la persona en HUMAN-INTERVENTION: si un agente agotó los reintentos por límite de tasa, se retoma ESE nodo; si no, se
    reintenta la implementación (acquire_locks, idempotente)."""
    if not running(s):
        return END
    return s.rate_limited_node or "acquire_locks"


def after_gate(nxt: str):
    return lambda s: nxt if running(s) else END
