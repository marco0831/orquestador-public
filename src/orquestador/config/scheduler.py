"""Carga de scheduler.toml (concurrencia, reintentos, topes de gasto y autonomía 10b)."""
from __future__ import annotations

import math
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from ..errors import ConfigError

ALIASES = {"haiku", "sonnet", "opus"}


class SchedulerSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_concurrent_tasks: int
    max_retries: int

    @field_validator("max_concurrent_tasks")
    @classmethod
    def _pos(cls, v: int) -> int:
        if v < 1:
            raise ValueError("max_concurrent_tasks debe ser >= 1")
        return v

    @field_validator("max_retries")
    @classmethod
    def _nonneg(cls, v: int) -> int:
        if v < 0:
            raise ValueError("max_retries debe ser >= 0")
        return v


class SpendSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    per_task_usd: float | None = None         # sin valor = sin tope por tarea
    global_daily_usd: float | None = None     # sin valor = sin tope diario
    alerta_diaria_usd: float | None = None    # solo AVISA (una vez al día, ntfy); no frena nada. Sin valor = sin aviso
    reserve_usd: dict[str, float]
    reserve_by_agent_usd: dict[str, float] = {}      # reserva calibrada por AGENTE (si falta, rige la del modelo)

    @field_validator("per_task_usd", "global_daily_usd", "alerta_diaria_usd")
    @classmethod
    def _opt_pos(cls, v: float | None) -> float | None:
        if v is not None and v <= 0:
            raise ValueError("topes y alerta de gasto deben ser > 0 (o quitarse del archivo)")
        return v

    @field_validator("reserve_by_agent_usd")
    @classmethod
    def _by_agent(cls, v: dict[str, float]) -> dict[str, float]:
        if any(x <= 0 for x in v.values()):
            raise ValueError("las reservas por agente deben ser > 0")
        return v

    @field_validator("reserve_usd")
    @classmethod
    def _reserve(cls, v: dict[str, float]) -> dict[str, float]:
        if set(v) != ALIASES:
            raise ValueError(f"reserve_usd debe definir exactamente {sorted(ALIASES)}")
        if any(x <= 0 for x in v.values()):
            raise ValueError("las reservas deben ser > 0")
        return v


class LocksSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    max_wait_minutes: float = 60.0      # espera máxima por bloqueos de archivos; luego HUMAN-INTERVENTION (0 = sin tope)
    wait_while_holder_active: bool = False   # opt-in (actívalo en scheduler.toml): true = no vence mientras las tareas que bloquean sigan vivas (no terminales)

    @field_validator("max_wait_minutes")
    @classmethod
    def _pos(cls, v: float) -> float:
        if v < 0:
            raise ValueError("max_wait_minutes debe ser >= 0 (0 = sin tope)")
        return v

    @property
    def max_wait_s(self) -> float:
        return math.inf if self.max_wait_minutes == 0 else self.max_wait_minutes * 60


class PortsSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    base: int = 4400                  # rango de puertos para servir la app en las pruebas E2E: [base, base + count)
    count: int = 100

    @field_validator("base")
    @classmethod
    def _base(cls, v: int) -> int:
        if v < 1024:
            raise ValueError("ports.base debe ser >= 1024")
        return v

    @field_validator("count")
    @classmethod
    def _count(cls, v: int) -> int:
        if v < 2:
            raise ValueError("ports.count debe ser >= 2 (con concurrencia 2 hacen falta al menos dos puertos)")
        return v


class WatchSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    poll_s: float = 1.0

    @field_validator("poll_s")
    @classmethod
    def _poll(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("watch.poll_s debe ser > 0")
        return v


class GatesSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    cierre: Literal["always", "when_green"] = "always"
    plan: Literal["always", "when_low_risk"] = "always"      # ADR 0033: GATE-PLAN se aprueba solo con riesgo bajo determinista
    ux_apply: Literal["off", "major", "minor"] = "off"   # ADR 0037: hallazgos UX >= este nivel se incorporan al plan antes del GATE-PLAN
    chat: bool = False      # ADR 0035: true = el "ok" del chat (skill /orq) aprueba run/take/GATE-PLAN y GATE-RELEASE es automático en verde


class RetireSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    auto_clean_on_done: bool = False


class SchedulerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    scheduler: SchedulerSection
    spend: SpendSection
    locks: LocksSection = LocksSection()
    ports: PortsSection = PortsSection()
    watch: WatchSection = WatchSection()
    gates: GatesSection = GatesSection()
    retire: RetireSection = RetireSection()


def load_scheduler(path: Path) -> SchedulerConfig:
    try:
        with open(path, "rb") as f:
            return SchedulerConfig.model_validate(tomllib.load(f))
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as e:
        raise ConfigError(f"scheduler.toml inválido ({path}): {e}") from e
