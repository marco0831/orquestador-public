"""Carga de runner.toml y verificación de la versión de claude."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from ..errors import ClaudeVersionMismatchError, ConfigError


class RunnerSection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    validated_version: str
    claude_path: str = ""
    default_timeout_s: float = 300
    logs_dir: str = "logs"


class RateLimitPolicy(BaseModel):
    """Rechazos por límite de tasa/uso/sobrecarga: reintento con espera creciente y tope de intentos. Agotados, la tarea va a
    HUMAN-INTERVENTION con el motivo. Los rechazos NO cuentan como fallo del agente ni consumen los reintentos reviewer->implementer."""
    model_config = ConfigDict(extra="forbid", frozen=True)
    max_attempts: int = 4            # lanzamientos TOTALES por llamada (el primero + 3 reintentos)
    initial_wait_s: float = 30.0
    factor: float = 2.0
    max_wait_s: float = 300.0

    @field_validator("max_attempts")
    @classmethod
    def _attempts(cls, v: int) -> int:
        if v < 1:
            raise ValueError("max_attempts debe ser >= 1")
        return v

    @field_validator("initial_wait_s", "max_wait_s")
    @classmethod
    def _waits(cls, v: float) -> float:
        if v < 0:
            raise ValueError("las esperas no pueden ser negativas")
        return v

    @field_validator("factor")
    @classmethod
    def _factor(cls, v: float) -> float:
        if v < 1:
            raise ValueError("factor debe ser >= 1")
        return v

    def wait_before_retry(self, retry_no: int) -> float:
        """Espera antes del reintento número `retry_no` (1 = primer reintento): initial * factor^(n-1), con techo."""
        return min(self.max_wait_s, self.initial_wait_s * self.factor ** (retry_no - 1))


class RunnerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    runner: RunnerSection
    rate_limit: RateLimitPolicy = RateLimitPolicy()


def load_runner(path: Path) -> RunnerConfig:
    try:
        with open(path, "rb") as f:
            cfg = RunnerConfig.model_validate(tomllib.load(f))
    except (OSError, tomllib.TOMLDecodeError, ValidationError) as e:
        raise ConfigError(f"runner.toml inválido ({path}): {e}") from e
    if not re.fullmatch(r"\d+\.\d+\.\d+", cfg.runner.validated_version):
        raise ConfigError("validated_version debe tener formato X.Y.Z")
    return cfg


def resolve_claude(cfg: RunnerConfig) -> str:
    found = cfg.runner.claude_path or shutil.which("claude")
    if not found:
        raise ConfigError("No se encontró el ejecutable `claude`")
    return found


def probe_claude_version(claude_path: str) -> str:
    """Devuelve X.Y.Z de `claude --version` ('2.1.311 (Claude Code)')."""
    out = subprocess.run([claude_path, "--version"], capture_output=True, text=True,
                         timeout=30).stdout.strip()
    m = re.match(r"(\d+\.\d+\.\d+)", out)
    if not m:
        raise ClaudeVersionMismatchError(f"Salida de `claude --version` no reconocida: {out!r}")
    return m.group(1)


# Flags que `runner/command.py` pasa a `claude` (ADR 0036). `--append-system-prompt-file` aparece en la ayuda como
# `--append-system-prompt[-file]`, así que basta con el prefijo `--append-system-prompt`.
REQUIRED_FLAGS = ("--model", "--effort", "--output-format", "--verbose", "--session-id", "--tools", "--allowedTools",
                  "--disallowedTools", "--restricted", "--permission-mode", "--permission-prompts", "--setting-sources",
                  "--append-system-prompt", "--strict-mcp-config", "--disable-slash-commands",
                  "--exclude-dynamic-system-prompt-sections", "--json-schema", "--max-budget-usd",
                  "--no-session-persistence")


def probe_claude_help(claude_path: str) -> str:
    return subprocess.run([claude_path, "--help"], capture_output=True, text=True, timeout=30).stdout


def missing_flags(help_text: str) -> list[str]:
    return [f for f in REQUIRED_FLAGS if not re.search(re.escape(f) + r"(?![A-Za-z])", help_text)]


def check_claude_version(cfg: RunnerConfig, probe: Callable[[], str],
                         help_probe: Callable[[], str] | None = None) -> str:
    """Igual a validated_version: OK. Distinta (ADR 0036): con `help_probe`, se revalida en vivo que `claude --help` traiga
    todos los REQUIRED_FLAGS y que no cambie la versión mayor; si es así solo avisa. Sin `help_probe`, aborta (estricto)."""
    actual = probe()
    expected = cfg.runner.validated_version
    if actual == expected:
        return actual
    if help_probe is not None and actual.split(".")[0] == expected.split(".")[0]:
        missing = missing_flags(help_probe())
        if not missing:
            print(f"AVISO: claude {actual} != validated_version {expected}; flags revalidados en vivo (todos presentes).",
                  file=sys.stderr)
            return actual
        raise ClaudeVersionMismatchError(f"claude {actual}: faltan flags que usa el runner: {', '.join(missing)}.")
    raise ClaudeVersionMismatchError(
        f"claude {actual} != validated_version {expected}. Revalida los flags (claude --help) y actualiza runner.toml.")
