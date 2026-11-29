"""Carga y validación de models.toml."""
from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from ..errors import ConfigError, ForbiddenEffortError, ForbiddenModelError

HARD_ALIASES = frozenset({"haiku", "sonnet", "opus"})
HARD_EFFORTS = frozenset({"low", "medium"})
FORBIDDEN_EFFORTS = frozenset({"high", "xhigh", "max"})
REQUIRED_AGENTS = frozenset({
    "explorador", "analista", "ux_validator", "frontend_implementer", "code_reviewer",          # explorador: ADR 0038
    "unit_tester", "e2e_tester", "api_tester", "final_validator", "release_manager",
    "backend_implementer", "backend_unit_tester", "devops",                                     # Etapa 12 (registrados; se habilitan en F3/F4)
})


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_aliases: list[str]
    allowed_efforts: list[str]


class AgentModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alias: str
    effort: str
    justification: str


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    policy: Policy
    agents: dict[str, AgentModel]


def _check_model(alias: str, agent: str) -> None:
    if "fable" in alias.lower():
        raise ForbiddenModelError(f"Agente '{agent}': el modelo fable está prohibido")


def _check_effort(effort: str, agent: str) -> None:
    if effort.lower() in FORBIDDEN_EFFORTS:
        raise ForbiddenEffortError(f"Agente '{agent}': effort '{effort}' prohibido")


def validate_models(data: dict) -> ModelsConfig:
    try:
        cfg = ModelsConfig.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"models.toml inválido: {e}") from e

    for a in cfg.policy.allowed_aliases:
        _check_model(a, "[policy]")
    for ef in cfg.policy.allowed_efforts:
        _check_effort(ef, "[policy]")
    if not set(cfg.policy.allowed_aliases) <= HARD_ALIASES:
        raise ConfigError("[policy] solo puede estrechar los alias permitidos")
    if not set(cfg.policy.allowed_efforts) <= HARD_EFFORTS:
        raise ConfigError("[policy] solo puede estrechar los efforts permitidos")

    missing = REQUIRED_AGENTS - set(cfg.agents)
    extra = set(cfg.agents) - REQUIRED_AGENTS
    if missing or extra:
        raise ConfigError(f"Agentes faltantes: {sorted(missing)}; desconocidos: {sorted(extra)}")

    for name, ag in cfg.agents.items():
        _check_model(ag.alias, name)
        _check_effort(ag.effort, name)
        if ag.alias not in cfg.policy.allowed_aliases:
            raise ConfigError(f"Agente '{name}': alias '{ag.alias}' no permitido")
        if ag.effort not in cfg.policy.allowed_efforts:
            raise ConfigError(f"Agente '{name}': effort '{ag.effort}' no permitido")
        if not ag.justification.strip():
            raise ConfigError(f"Agente '{name}': justificación vacía")
    return cfg


def load_models(path: Path) -> ModelsConfig:
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"No se pudo leer {path}: {e}") from e
    return validate_models(data)
