"""Carga de limits.toml: tiempo y gasto máximos por run de cada agente real, y parámetros de la verificación."""
from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..errors import ConfigError


class AgentLimit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    timeout_s: float = Field(gt=0, le=3600)
    max_budget_usd: float | None = Field(default=None, gt=0)   # sin tope por run: el gasto lo controla el SpendGuard


class LimitsPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    contract_retries: int = Field(ge=0, le=2)
    max_diff_chars: int = Field(ge=1000, le=500_000)
    build_timeout_s: float = Field(gt=0, le=3600)
    # ADR 0038, Fase 3: contexto del code_reviewer (sin contar el diff) y búsqueda de usos de los símbolos cambiados.
    review_context_chars: int = Field(default=80_000, ge=10_000, le=500_000)
    review_max_symbols: int = Field(default=15, ge=0, le=50)
    review_max_hits: int = Field(default=10, ge=1, le=50)


class LimitsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    policy: LimitsPolicy
    agents: dict[str, AgentLimit]


def load_limits(path: Path) -> LimitsConfig:
    try:
        with open(path, "rb") as f:
            return LimitsConfig.model_validate(tomllib.load(f))
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as e:
        raise ConfigError(f"limits.toml inválido ({path}): {e}") from e
