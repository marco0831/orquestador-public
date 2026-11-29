"""Estado Pydantic del grafo de una tarea."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field

CLEAR_HALT = "\x00clear"      # lo escribe human_intervention al aprobar un reintento


class NodeResult(BaseModel):
    status: Literal["ok", "no_aplica", "failed", "no_ejecutado"]
    detail: str = ""


def merge_results(a: dict | None, b: dict | None) -> dict:
    """Reducer para las ramas paralelas (unit/e2e/api escriben claves distintas)."""
    return {**(a or {}), **(b or {})}


def merge_halt(a: str | None, b: str | None) -> str:
    """Reducer de `halt`: las ramas paralelas acumulan motivos; CLEAR_HALT lo vacía."""
    if b == CLEAR_HALT:
        return ""
    parts = [x for x in (a or "", b or "") if x]
    return "; ".join(dict.fromkeys(parts))


class TaskState(BaseModel):
    task_id: str
    mode: Literal["analysis", "experiment", "verify", "full"] = "full"
    requirement: str = ""                 # texto del requerimiento (dato de la persona, verificado por hash)
    worktree: str = ""                    # ruta del worktree de la tarea (se fija en prepare_worktree)
    branch: str = ""
    # Salidas validadas de los agentes (contratos pydantic, `agents/contracts.py`) y evidencia del orquestador.
    analysis: dict | None = None
    ux: dict | None = None
    implementation: dict | None = None
    review: dict | None = None
    build: dict | None = None
    unit_baseline: dict | None = None     # `npm test` sobre el worktree SIN tocar (origin/dev), antes del analista (modo verify): pruebas preexistentes
    unit_run: dict | None = None          # `npm test -- --watch=false` EJECUTADO POR EL ORQUESTADOR (modo verify): exit code y cola
    e2e_run: dict | None = None           # `npm run test:e2e` ejecutado por el orquestador: exit code, cola y reporte JSON resumido
    e2e_applicable: bool = False
    e2e_available: bool = True            # repos.toml `e2e`: ¿el repo tiene Playwright en su rama base? (se fija al crear el estado inicial)
    api_applicable: bool = False
    adr: dict | None = None               # ADR que escribió el ORQUESTADOR (adr_flow): número, ruta, destino y motivos
    plan: str = ""
    plan_files: list[str] = Field(default_factory=list)   # archivos que el plan declara que tocará
    plan_hash: str = ""
    retries: int = 0                      # revisiones fallidas acumuladas
    review_ok: bool | None = None
    results: Annotated[dict[str, NodeResult], merge_results] = Field(default_factory=dict)
    # Motivo por el que un paso con escritura se detuvo y la tarea pasa a revisión humana
    # ("capa3: ...", "interrumpido: ..."). Vacío = sin problema. No se revierte nada.
    halt: Annotated[str, merge_halt] = ""
    rate_limited_node: str = ""          # nodo con agente que agotó los reintentos por límite de tasa: tras la persona, se retoma AHÍ
    lock_timeout: bool = False            # la espera de bloqueos de archivos venció (-> HUMAN-INTERVENTION)
    status: Literal["running", "done", "failed", "rejected", "aborted"] = "running"
    detail: str = ""
