"""Arranque: chequeo de LangSmith y carga de configuración."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .config.integrity import read_only_guard, verify_config_integrity
from .config.limits import LimitsConfig, load_limits
from .config.models import ModelsConfig, load_models
from .config.runner import (RunnerConfig, check_claude_version, load_runner, probe_claude_help,
                            probe_claude_version, resolve_claude)
from .config.repos import ReposConfig, load_repos
from .config.scheduler import SchedulerConfig, load_scheduler
from .permissions import PermissionManager, load_permissions
from .errors import LangSmithEnabledError

LANGSMITH_VARS = (
    "LANGSMITH_TRACING",
    "LANGCHAIN_TRACING_V2",
    "LANGSMITH_API_KEY",
    "LANGCHAIN_API_KEY",
    "LANGSMITH_ENDPOINT",
)


def check_langsmith(env: Mapping[str, str]) -> None:
    """Aborta si alguna variable está definida (incluso vacía o con valor 'false')."""
    found = [v for v in LANGSMITH_VARS if v in env]
    if found:
        raise LangSmithEnabledError(
            "LangSmith debe estar apagado. Variables definidas: " + ", ".join(found)
        )


@dataclass(frozen=True)
class Bootstrap:
    models: ModelsConfig
    repos: ReposConfig
    runner: RunnerConfig
    scheduler: SchedulerConfig
    limits: LimitsConfig
    permissions: PermissionManager
    claude_path: str
    claude_version: str


def bootstrap(config_dir: Path, env: Mapping[str, str],
              claude_version: Callable[[], str] | None = None,
              check_integrity: bool = True) -> Bootstrap:
    """`claude_version`: sonda de versión inyectable (pruebas). Por defecto, `claude --version`.
    `check_integrity`: exige que TODOS los `config/*.toml` estén comprometidos y sin cambios (solo las pruebas lo apagan);
    se verifica ANTES de cargar ninguna configuración."""
    check_langsmith(env)
    if check_integrity:
        verify_config_integrity(config_dir, read_only_guard())
    runner = load_runner(config_dir / "runner.toml")
    claude_path = resolve_claude(runner) if claude_version is None else "claude"
    probe = claude_version or (lambda: probe_claude_version(claude_path))
    help_probe = None if claude_version else (lambda: probe_claude_help(claude_path))
    version = check_claude_version(runner, probe, help_probe)
    models = load_models(config_dir / "models.toml")
    repos = load_repos(config_dir / "repos.toml")
    scheduler = load_scheduler(config_dir / "scheduler.toml")
    limits = load_limits(config_dir / "limits.toml")
    perms = load_permissions(config_dir / "permissions.toml", models)
    return Bootstrap(models=models, repos=repos, runner=runner, scheduler=scheduler, limits=limits,
                     permissions=PermissionManager(perms, repos),
                     claude_path=claude_path, claude_version=version)
