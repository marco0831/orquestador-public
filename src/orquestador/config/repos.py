"""Carga y validación de repos.toml. No ejecuta Git."""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from ..errors import ConfigError


class Workspace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root: Path
    worktrees_root: Path
    forbidden_git_roots: list[Path]


TASK_MODES = ("analysis", "experiment", "verify", "full")
DEFAULT_MODES = ("analysis", "experiment", "verify")
REPO_KINDS = ("frontend", "backend")
REPO_ACCESS = ("write", "read")
KNOWN_STACKS = ("angular-npm", "angular-pnpm", "spring-gradle")   # presets de config/stacks.toml (Etapa 12; pnpm: proto.1)
NODE_STACKS = frozenset({"angular-npm", "angular-pnpm"})          # node_modules enlazado desde el checkout principal
KIND_STACKS = {"frontend": {"angular-npm", "angular-pnpm"}, "backend": {"spring-gradle"}}
READ_ONLY_MODES = ("analysis",)                       # repo `access = "read"`: sin escritura hasta `--allow-write` (Etapa 12 F3)


class RepoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    short: str
    path: Path
    base_branch: str  # rama de integración; nunca se compara con el HEAD actual
    remote: str
    forbidden_remotes: list[str] = []
    # Modos de tarea que este repo admite (`tasks create` y `run --real` rechazan los demás). `full` no se admite en ninguno hasta la Etapa 9.
    modes: list[str] = list(DEFAULT_MODES)
    # ¿Tiene Playwright (e2e/, `npm run test:e2e`) mergeado en su rama base y pasando en un worktree? Hoy ninguno (metria, en 8.1b). Si es false y el analista marca `needs_e2e`,
    # GATE-PLAN lo advierte y el modo verify NO se aprueba («e2e requerido pero no disponible»).
    e2e: bool = False
    # Slug `owner/repo` del destino de publicación (Etapa 9). Opcional hasta 9.6: sin él, el release_hash usa el que se deriva del remote (sin credenciales).
    # Con él, un cambio en repos.toml entre la aprobación y la publicación cambia el release_hash y aborta.
    slug: str | None = None
    # Etapa 12 (diseño aprobado 2026-11-28): tipo de repo, acceso y preset de stack. Los valores por defecto son los de los 3 frontends.
    kind: str = "frontend"
    access: str = "write"          # "read": nadie escribe (ni Git del orquestador) salvo permiso por tarea (F3)
    stack: str = "angular-npm"
    # proto.7: de dónde sale el worktree. "origin" (por defecto) = `<remote>/<base_branch>` tras fetch; "local" = la rama LOCAL `base_branch`
    # (sin fetch ni push: los commits locales llegan al worktree). Para repos cuya base aún no se publica (p. ej. el prototipo).
    worktree_base: Literal["origin", "local"] = "origin"

    @field_validator("slug")
    @classmethod
    def _slug_shape(cls, v):
        if v is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", v):
            raise ValueError(f"slug inválido (se espera owner/repo): {v!r}")
        return v


class ReposConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    workspace: Workspace
    repos: list[RepoConfig]


def _norm(p: Path) -> Path:
    return Path(str(p.resolve()).lower())


def check_task_mode(repo: RepoConfig, mode: str, allow_write: str | None = None) -> str | None:
    """Motivo por el que `repo` no admite una tarea en `mode` (None = la admite). Única regla para tasks create, jira take y run.
    `allow_write` = repo con permiso de escritura de ESA tarea (`tasks create --allow-write`, tabla task_write_grants)."""
    if mode not in repo.modes:
        return f"el repo {repo.short} no admite el modo {mode} (repos.toml: {', '.join(repo.modes)})"
    if getattr(repo, "access", "write") == "read" and mode not in READ_ONLY_MODES and allow_write != repo.short:
        return (f"el repo {repo.short} es de SOLO LECTURA: sin permiso solo admite {', '.join(READ_ONLY_MODES)} "
                f"(para escribir: tasks create --allow-write {repo.short}, en consola real)")
    return None


def writable_repos(cfg: ReposConfig) -> list[RepoConfig]:
    return [r for r in cfg.repos if r.access == "write"]


def validate_repos(data: dict, stacks: frozenset[str] | set[str] = frozenset(KNOWN_STACKS)) -> ReposConfig:
    try:
        cfg = ReposConfig.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"repos.toml inválido: {e}") from e

    forbidden = [_norm(p) for p in cfg.workspace.forbidden_git_roots]
    root = _norm(cfg.workspace.root)
    shorts: set[str] = set()
    for r in cfg.repos:
        if r.short in shorts:
            raise ConfigError(f"Nombre corto duplicado: {r.short}")
        shorts.add(r.short)
        if not r.base_branch.strip():
            raise ConfigError(f"Repo '{r.short}': base_branch vacío")
        bad = [m for m in r.modes if m not in TASK_MODES]
        if bad or not r.modes or len(set(r.modes)) != len(r.modes):
            raise ConfigError(f"Repo '{r.short}': modes inválido {r.modes} (usa un subconjunto sin repetir de {list(TASK_MODES)})")
        if r.remote in r.forbidden_remotes:
            raise ConfigError(f"Repo '{r.short}': el remote '{r.remote}' está prohibido")
        if r.kind not in REPO_KINDS or r.access not in REPO_ACCESS or r.stack not in stacks:
            raise ConfigError(f"Repo '{r.short}': kind/access/stack inválidos ({r.kind}/{r.access}/{r.stack}); "
                              f"usa {list(REPO_KINDS)}, {list(REPO_ACCESS)} y un stack de {sorted(stacks)}")
        if r.stack not in KIND_STACKS[r.kind]:
            raise ConfigError(f"Repo '{r.short}': el stack {r.stack} no corresponde a un repo {r.kind}")
        if r.access == "read" and "full" in r.modes:
            raise ConfigError(f"Repo '{r.short}': un repo de solo lectura no puede admitir el modo full")
        p = _norm(r.path)
        if p in forbidden:
            raise ConfigError(f"Repo '{r.short}': ruta en raíz prohibida ({r.path})")
        if root not in p.parents:
            raise ConfigError(f"Repo '{r.short}': fuera del workspace ({r.path})")
        if not r.path.is_dir():
            raise ConfigError(f"Repo '{r.short}': la ruta no existe ({r.path})")
        if not (r.path / ".git").exists():
            raise ConfigError(f"Repo '{r.short}': no contiene .git ({r.path})")
    return cfg


WORKSPACE_ENV = "ORQ_WORKSPACE"
LOCAL_FILE = "orq.local.toml"     # en la raíz del checkout, NO en config/ (config/*.toml se verifica contra Git) y en .gitignore


def _is_abs(p: str) -> bool:
    return PureWindowsPath(p).is_absolute() or PurePosixPath(p).is_absolute()


def _slashes(p: str) -> str:
    return p.replace("\\", "/").rstrip("/")


def workspace_override(orq_root: Path, env: dict[str, str] | None = None) -> str | None:
    """Raíz del workspace local: `ORQ_WORKSPACE` o `[workspace] root` de `<checkout>/orq.local.toml`. None = la de repos.toml."""
    env = os.environ if env is None else env
    if env.get(WORKSPACE_ENV):
        return env[WORKSPACE_ENV]
    local = Path(orq_root) / LOCAL_FILE
    if local.is_file():
        try:
            with open(local, "rb") as f:
                root = tomllib.load(f).get("workspace", {}).get("root")
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ConfigError(f"No se pudo leer {local}: {e}") from e
        if root:
            return str(root)
    return None


def rebase_workspace(data: dict, override: str | None, base_dir: Path) -> dict:
    """Resuelve las rutas de repos.toml: una ruta relativa cuelga de la raíz del workspace (y una raíz relativa, de `base_dir`);
    con `override`, una ruta absoluta bajo la raíz declarada se traslada a la nueva raíz. Sin override ni rutas relativas no cambia nada."""
    ws = data.get("workspace")
    if not isinstance(ws, dict) or not isinstance(ws.get("root"), str):
        return data
    declared = ws["root"]
    new_root = override or declared
    if not _is_abs(new_root):                       # p. ej. root = ".." → carpeta padre del checkout del orquestador
        new_root = os.path.normpath(str(Path(base_dir) / new_root))
    old = _slashes(declared).casefold()

    def fix(p):
        if not isinstance(p, str):
            return p
        if not _is_abs(p):
            return str(Path(new_root) / p)
        s = _slashes(p)
        if override and _is_abs(declared) and (s.casefold() == old or s.casefold().startswith(old + "/")):
            rest = s[len(old):].lstrip("/")
            return str(Path(new_root, *rest.split("/"))) if rest else str(Path(new_root))
        return p

    out = dict(data)
    out["workspace"] = {**ws, "root": str(Path(new_root)) if (override or not _is_abs(declared)) else declared,
                        "worktrees_root": fix(ws.get("worktrees_root")),
                        "forbidden_git_roots": [fix(x) for x in ws.get("forbidden_git_roots", [])]}
    out["repos"] = [{**r, "path": fix(r.get("path"))} if isinstance(r, dict) else r for r in data.get("repos", [])]
    return out


def load_repos(path: Path, env: dict[str, str] | None = None, base: Path | None = None) -> ReposConfig:
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"No se pudo leer {path}: {e}") from e
    orq_root = Path(path).resolve().parent.parent
    # Una raíz relativa (root = "..") cuelga del checkout del CÓDIGO del orquestador, no de dónde esté el repos.toml
    # (las pruebas copian config/ a carpetas temporales y deben seguir viendo el workspace real).
    code_root = Path(base) if base is not None else Path(__file__).resolve().parents[3]
    data = rebase_workspace(data, workspace_override(orq_root, env), code_root)
    stacks_file = Path(path).parent / "stacks.toml"
    if stacks_file.is_file():
        from .stacks import load_stacks
        return validate_repos(data, set(load_stacks(stacks_file).stacks))
    return validate_repos(data)
