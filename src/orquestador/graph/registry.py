"""Registro de agentes REALES y qué agentes exige cada modo de tarea.

Un agente CON MODELO entra en `REAL_AGENTS` solo si cumple las seis condiciones de `tests/test_real_agents.py` (perfil exacto, contrato, costo y
tope, flujo completo con `fake_claude`, coherencia con `permissions.toml`/`limits.toml`/prompts, y modo `experiment` sin publicación).
Un agente DETERMINISTA (Python, sin modelo; `DETERMINISTIC_AGENTS`) cumple las condiciones que le aplican (`tests/test_deterministic_agents.py`):
nunca lanza `claude`, no cuesta, decide solo con la evidencia del orquestador, flujo completo por el grafo de producción, coherencia y nunca publica.
Una prueba de coherencia impide registrar un agente sin ellas. `run` solo acepta nodos reales para un modo si TODOS sus agentes están
aquí; `api_tester` NO está (no existe: `needs_api` no se aprueba). `release_manager` entró en 9.6 como determinista (publicación por pasos idempotentes,
`gh` solo vía GhGuard). `full` sigue sin estar en `repos.toml` hasta 9.7 (decisión de la persona).
"""
from __future__ import annotations

# unit_tester entró el 2026-11-17 con las seis condiciones (tests/test_real_agents.py + tests/test_verify_real.py) y con `npm test` pasando en
# un worktree desde origin/dev de los 3 repos (docs/etapa8-verificaciones.md). e2e_tester entró el 2026-11-17 (8.2b): seis condiciones (tests/test_real_agents.py, test_verify_real.py, test_e2e_evidence.py), humo real del E2eRunner en un
# worktree de metria desde origin/dev y aceptación del perfil exacto con el CLI real (scripts/etapa8_aceptacion_e2e.py).
# explorador (Etapa 11, ADR 0038): lee y localiza para el planificador (analista, context_only); corre dentro del nodo `analista`.
MODEL_AGENTS: frozenset[str] = frozenset({"explorador", "analista", "ux_validator", "frontend_implementer", "code_reviewer", "unit_tester", "e2e_tester",
                                         "backend_implementer", "backend_unit_tester",    # Etapa 12 F3d
                                         "devops"})                                       # Etapa 12 F4
# final_validator: en `verify` lo implementa `verify_final` (Python puro, agents/verify.py::decide_verify); no llama a ningún modelo.
# release_manager (9.6): `ReleaseService` (commit, push, PR en borrador; idempotente; `gh` solo vía `git/gh_guard.py`); sin modelo.
DETERMINISTIC_AGENTS: frozenset[str] = frozenset({"final_validator", "release_manager"})
REAL_AGENTS: frozenset[str] = MODEL_AGENTS | DETERMINISTIC_AGENTS

MODE_AGENTS: dict[str, frozenset[str]] = {
    "analysis": frozenset({"explorador", "analista", "ux_validator"}),
    "experiment": frozenset({"explorador", "analista", "ux_validator", "frontend_implementer", "code_reviewer"}),
    # verify: experimento + pruebas autoritativas (unit y e2e los EJECUTA el orquestador) + final_validator; cierra en GATE-CIERRE, no publica.
    "verify": frozenset({"explorador", "analista", "ux_validator", "frontend_implementer", "code_reviewer", "unit_tester", "e2e_tester",
                         "final_validator"}),
    # full (9.4b): el mismo camino secuencial de verify + final_validator + release; `release_manager` NO existe todavía, así que `run --real`
    # lo rechaza. api_tester no es agente de ningún modo: `needs_api` no se aprueba (decide_verify).
    "full": frozenset({"explorador", "analista", "ux_validator", "frontend_implementer", "code_reviewer", "unit_tester", "e2e_tester",
                       "final_validator", "release_manager"}),
}


def missing_agents(mode: str, e2e: bool = True) -> set[str]:
    """Agentes que el modo necesita y todavía no son reales. `e2e=False` (el repo no tiene E2E, `repos.toml`) quita `e2e_tester` de `verify` y `full`:
    `verify_e2e` no lo lanza nunca en ese repo (una tarea con needs_e2e simplemente no se aprueba). Por defecto se exige (lo conservador)."""
    needed = set(MODE_AGENTS[mode])
    if mode in ("verify", "full") and not e2e:
        needed.discard("e2e_tester")
    return needed - set(REAL_AGENTS)


def real_nodes_enabled(mode: str, e2e: bool = True) -> bool:
    return not missing_agents(mode, e2e)
