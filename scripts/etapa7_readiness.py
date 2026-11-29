"""Etapa 7 / A5: `RepoManager.readiness` sobre los 3 repos REALES (solo lectura: `git rev-parse`, `git diff --name-only` y
lectura de lockfiles; sin fetch, sin instalar, sin LLM). Muestra qué repos pueden recibir tareas y por qué."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador.config.repos import load_repos  # noqa: E402
from orquestador.git.repo_manager import RepoManager  # noqa: E402

rm = RepoManager(load_repos(ROOT / "config" / "repos.toml"))
for r in rm.cfg.repos:
    why = rm.readiness(r.short)
    print(f"{r.short:11} -> {'LISTO' if why is None else 'RECHAZADO: ' + why}")
