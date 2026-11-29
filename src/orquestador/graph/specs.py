"""Fábrica de `LaunchSpec` para los agentes: perfil de permisos + contexto de memoria recuperado.

`retrieval.select(...)` alimenta `LaunchSpec.memory_context` (criterio 10 de la Etapa 7). La memoria llega enmarcada como
DATOS NO CONFIABLES y las entradas `proposed` nunca se inyectan (lo garantiza `retrieval.select`).
"""
from __future__ import annotations

from pathlib import Path

from ..config.models import ModelsConfig
from ..permissions import PermissionManager
from ..runner.spec import LaunchSpec
from .wiring import MemoryWiring


class AgentSpecFactory:
    def __init__(self, pm: PermissionManager, models: ModelsConfig, memory: MemoryWiring | None) -> None:
        self.pm = pm
        self.models = models
        self.memory = memory

    def make(self, agent: str, *, task_id: str, repo_short: str, prompt: str, cwd: Path,
             plan_files: list[str] | tuple[str, ...] = (), keywords: list[str] | tuple[str, ...] = (),
             **spec_kw) -> LaunchSpec:
        ctx = self.memory.context_for(repo_short, list(plan_files), list(keywords)) if self.memory else ""
        return self.pm.apply(self.models, agent, task_id=task_id, prompt=prompt, cwd=cwd,
                             memory_context=ctx or None, **spec_kw)
