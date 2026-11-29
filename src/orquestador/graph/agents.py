"""Relación entre agentes (models.toml / permissions.toml) y nodos del grafo.

`WRITING_NODES` son los nodos cuyo agente escribe en el worktree: nunca se reejecutan solos tras una caída,
pasan por la capa 3 y necesitan bloqueos de archivos. Una prueba exige que coincida con los perfiles con `writes = true`.
"""
from __future__ import annotations

AGENT_TO_NODE = {
    "explorador": "analista",                 # ADR 0038: corre DENTRO del nodo analista, antes del planificador (sin escritura)
    "analista": "analista", "ux_validator": "analista", "frontend_implementer": "implementer",
    "code_reviewer": "reviewer", "unit_tester": "verify_unit", "e2e_tester": "verify_e2e",
    "api_tester": None,                       # api_tester no existe: sin nodo (needs_api no se aprueba, agents/verify.py::decide_verify)
    "final_validator": "final_validator", "release_manager": "release",
    # Etapa 12: los de backend ocupan los mismos nodos que sus pares de front según el stack del repo (config/stacks.toml, F3); devops
    # (F4) corre DENTRO del nodo implementer, después del implementer de código, solo si el plan trae archivos de infraestructura.
    "backend_implementer": "implementer", "backend_unit_tester": "verify_unit", "devops": "implementer",
}
# `verify_unit` y `verify_e2e` son los ÚNICOS nodos de pruebas, SECUENCIALES, en los modos `verify` y `full` (9.4b: sin ramas paralelas).
WRITING_NODE_AGENT = {"implementer": "frontend_implementer", "verify_unit": "unit_tester", "verify_e2e": "e2e_tester"}
WRITING_NODES = frozenset(WRITING_NODE_AGENT)
# Etapa 12 F3c: TODOS los agentes que pueden correr en cada nodo con escritura (el stack del repo elige uno). La guarda de interrupción
# revisa todos: un run interrumpido de cualquiera de ellos impide reejecutar el nodo solo.
NODE_AGENTS = {"implementer": ("frontend_implementer", "backend_implementer", "devops"),
               "verify_unit": ("unit_tester", "backend_unit_tester"),
               "verify_e2e": ("e2e_tester",)}
