"""Construcción del grafo de una tarea (sección 2 del prompt v3), con modos.

  analysis   : prepare_worktree -> analista(+ux) -> GATE-PLAN -> finish_analysis
  experiment : ... -> GATE-PLAN -> acquire_locks -> implementer -> build_check -> reviewer -> GATE-CIERRE -> cierre
  verify     : ... -> build_check -> verify_unit -> verify_e2e -> reviewer -> verify_final -> GATE-CIERRE -> cierre
  full       : ... -> build_check -> verify_unit -> verify_e2e -> reviewer -> final_validator -> GATE-RELEASE -> release   (secuencial; release no publica)

Cualquier `halt` (capa 3, bitácora o interrupción de un paso con escritura) y el vencimiento de la espera de bloqueos llevan a
HUMAN-INTERVENTION; aprobar un reintento vuelve a `acquire_locks` (idempotente) y de ahí al implementer. GATE-RELEASE es solo del
modo `full`: ninguna ruta de `analysis` ni `experiment` llega a él (ver `routes.py` y sus pruebas).
"""
from __future__ import annotations

from functools import partial

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from . import routes as R
from .gates import gate_plan, human_intervention, make_gate_cierre, make_gate_release
from .nodes import Behavior, make_nodes
from .state import TaskState
from .wiring import Wiring


def build_graph(behavior: Behavior, max_retries: int, checkpointer: BaseCheckpointSaver, wiring: Wiring):
    """`wiring` es obligatorio: un grafo de producción exige verificadores de release y de cierre, bloqueos de archivos,
    capa 3, guarda de interrupciones, bitácora y memoria (`Wiring.require_complete`). Solo la variante de pruebas (`unwired`)
    los omite."""
    wiring.require_complete()
    nodes = make_nodes(behavior, wiring, checkpointer)
    g = StateGraph(TaskState)
    for name, fn in nodes.items():
        g.add_node(name, fn)
    g.add_node("gate_plan", gate_plan)
    g.add_node("gate_cierre", make_gate_cierre(wiring.cierre_verifier))
    g.add_node("gate_release", make_gate_release(wiring.release_verifier))
    g.add_node("human_intervention", human_intervention)
    _add_edges(g, max_retries)
    return g.compile(checkpointer=checkpointer)


NODES = ("prepare_worktree", "analista", "gate_plan", "finish_analysis", "acquire_locks", "implementer", "build_check",
         "reviewer", "verify_unit", "verify_e2e", "verify_final", "gate_cierre", "cierre", "final_validator", "gate_release",
         "release", "human_intervention")


def mermaid() -> str:
    """Topología REAL (las mismas aristas que `build_graph`) en Mermaid, sin agentes, sin Git y sin checkpointer (`orq graph`)."""
    g = StateGraph(TaskState)
    for name in NODES:
        g.add_node(name, lambda s: {})
    _add_edges(g, 1)
    return g.compile().get_graph().draw_mermaid()


def _add_edges(g: StateGraph, max_retries: int) -> None:
    g.add_edge(START, "prepare_worktree")
    g.add_conditional_edges("prepare_worktree", R.route_after_prepare, ["analista", END])
    g.add_conditional_edges("analista", R.route_after_analyst, ["gate_plan", "human_intervention"])
    g.add_conditional_edges("gate_plan", R.route_after_gate_plan, ["finish_analysis", "acquire_locks", END])
    g.add_edge("finish_analysis", END)
    g.add_conditional_edges("acquire_locks", R.route_locks, ["implementer", "human_intervention", END])
    g.add_conditional_edges("implementer", R.route_after_write, ["build_check", "human_intervention"])
    g.add_conditional_edges("build_check", partial(R.route_after_build, max_retries=max_retries),
                            ["reviewer", "verify_unit", "implementer", "human_intervention"])
    g.add_conditional_edges("reviewer", partial(R.route_review, max_retries=max_retries),
                            ["gate_cierre", "verify_final", "final_validator", "implementer", "human_intervention"])
    g.add_conditional_edges("verify_unit", R.after_verify_step("verify_e2e"), ["verify_e2e", "human_intervention", END])
    g.add_conditional_edges("verify_e2e", R.after_verify_step("reviewer"), ["reviewer", "human_intervention", END])
    g.add_conditional_edges("verify_final", R.route_after_verify_final, ["gate_cierre", "human_intervention", END])
    g.add_conditional_edges("gate_cierre", R.after_gate("cierre"), ["cierre", END])
    g.add_edge("cierre", END)
    g.add_conditional_edges("final_validator", R.route_final, ["gate_release", "human_intervention", END])
    g.add_conditional_edges("gate_release", R.after_gate("release"), ["release", END])
    g.add_edge("release", END)
    g.add_conditional_edges("human_intervention", R.after_human, ["acquire_locks", "analista", "implementer", "reviewer",
                                                                    "verify_unit", "verify_e2e", END])
