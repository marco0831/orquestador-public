"""Especificación de lanzamiento de un agente (`claude -p`)."""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..config.models import ModelsConfig


class LaunchSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    agent_name: str
    model_alias: str
    effort: str
    prompt: str
    cwd: Path
    tools: list[str]            # --tools (herramientas integradas disponibles)
    allowed_tools: list[str]    # --allowedTools (auto-aprobadas); siempre junto con --tools
    disallowed_tools: list[str] = Field(default_factory=list)   # --disallowedTools (rutas protegidas)
    # Etapa 11 (ADR 0038): agente SIN herramientas; recibe todo su contexto del orquestador. Exige tools=[] y allowed_tools=[].
    context_only: bool = False
    restricted: bool = False    # --restricted (S13, Etapa 5): solo se activa si el experimento lo justifica
    json_schema: str | None = None
    append_system_prompt: str | None = None
    append_system_prompt_file: Path | None = None   # --append-system-prompt-file (existe en 2.1.311, verificado)
    memory_context: str | None = None   # memoria seleccionada (retrieval.select): DATO NO CONFIABLE enmarcado
    setting_sources: str | None = None   # None => no se pasa el flag
    timeout_s: float = 300.0
    max_budget_usd: float | None = None
    session_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    extra_env: dict[str, str] = Field(default_factory=dict)
    # --strict-mcp-config sin --mcp-config: ningún MCP. Por defecto ACTIVO: a partir del 2.º turno
    # los conectores MCP del usuario añaden 40-90k tokens de contexto (Etapa 4, medición de turnos).
    strict_mcp_config: bool = True
    disable_slash_commands: bool = False          # --disable-slash-commands (a medir, S12b)
    exclude_dynamic_sections: bool = False        # --exclude-dynamic-system-prompt-sections (a medir)
    inject_agents_md: bool = True        # inyecta AGENTS.md del cwd vía --append-system-prompt
    # Solo para experimentos. El runner real deja estos valores por defecto.
    no_session_persistence: bool = False
    verbose: bool = True
    prompt_via: Literal["stdin", "arg"] = "stdin"
    omit_model: bool = False             # solo S5; el builder exige experiment="S5"
    experiment: str | None = None


def spec_for_agent(cfg: ModelsConfig, agent: str, **kw) -> LaunchSpec:
    """Crea un LaunchSpec tomando alias y effort de models.toml."""
    ag = cfg.agents[agent]
    return LaunchSpec(agent_name=agent, model_alias=ag.alias, effort=ag.effort, **kw)
