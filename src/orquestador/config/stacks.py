"""Carga de stacks.toml (Etapa 12, diseño aprobado 2026-11-28): preset por tecnología con los agentes de cada rol y los comandos
AUTORITATIVOS que ejecuta el orquestador. En la F1 solo se carga y valida; el flujo lo usa desde la F3."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..errors import ConfigError


class Stack(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    implementer: str = Field(min_length=1)
    unit_tester: str = Field(min_length=1)
    build: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    test_report: str = Field(pattern=r"^(npm-count|junit-xml)$")
    junit_dir: str = ""                   # solo junit-xml: carpeta de los XML relativa al worktree
    requires_docker: bool = False         # verify exige `docker info` respondiendo (decisión 3)
    prepare: str = ""                     # proto.1: comando previo a build/unit, una vez por worktree (p. ej. `pnpm contracts`)
    env: dict[str, str] = {}              # F6: variables NO secretas para build/unit (p. ej. AWS_REGION ficticia para LocalStack)
    requires_maven_local: list[str] = []  # rutas bajo ~/.m2/repository que deben existir antes de compilar (core-starter)


class StacksConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    stacks: dict[str, Stack]


def validate_stacks(data: dict) -> StacksConfig:
    try:
        cfg = StacksConfig.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"stacks.toml inválido: {e}") from e
    for name, s in cfg.stacks.items():
        if s.test_report == "junit-xml" and not s.junit_dir:
            raise ConfigError(f"stack {name}: test_report junit-xml exige junit_dir")
        for k in s.env:
            if not re.fullmatch(r"[A-Z][A-Z0-9_]*", k) or re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", k):
                raise ConfigError(f"stack {name}: env {k!r} no permitido (solo nombres en mayúsculas y nunca secretos)")
    return cfg


def load_stacks(path: Path) -> StacksConfig:
    try:
        with open(path, "rb") as f:
            return validate_stacks(tomllib.load(f))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"No se pudo leer {path}: {e}") from e
