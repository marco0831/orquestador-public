"""PermissionManager: perfiles por agente, Bash con patrones exactos, rutas protegidas, integridad."""
from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

from .config.models import ModelsConfig
from .config.repos import ReposConfig
from .errors import ConfigError, OrchestratorError
from .git.guard import GitGuard
from .runner.spec import LaunchSpec

WRITE_EXEC_TOOLS = {"Edit", "Write", "Bash", "PowerShell", "NotebookEdit"}
WILDCARDS = re.compile(r"[*?]")
FILE_TOOLS = {"Read", "Edit", "Write", "Grep", "Glob", "NotebookEdit"}


class PermissionsTamperedError(OrchestratorError):
    """permissions.toml no está comprometido en Git o tiene cambios sin commit."""


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pre_gate_agents: list[str]
    protected_write_paths: list[str]
    protected_read_paths: list[str]
    denied_bash: list[str]
    # Etapa 12: {dueño: rutas}. Protegidas contra Edit/Write para todos salvo el dueño; el dueño solo las edita con reglas Edit
    # que caen dentro de ellas, y a él no se le aplica la ruta protegida general que las cubre (p. ej. scripts/** para scripts/*.sh).
    owned_paths: dict[str, list[str]] = {}


class AgentProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tools: list[str]
    allowed: list[str]
    writes: bool
    write_scope: list[str] = []
    enabled: bool = True
    stage: int | None = None
    # Etapa 11 (ADR 0038): sin herramientas; el orquestador le entrega todo el contexto. Exige tools=[], allowed=[], writes=false.
    context_only: bool = False


class PermissionsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    policy: Policy
    agents: dict[str, AgentProfile]


def _tool_name(entry: str) -> str:
    return entry.split("(", 1)[0]


def _covers_any(protected: str, owned: list[str]) -> bool:
    """¿La ruta protegida general cubre alguna ruta del dueño? (p. ej. `scripts/**` cubre `scripts/*.sh`)."""
    import fnmatch
    pat = protected.replace("**", "*")
    return any(fnmatch.fnmatchcase(o, pat) for o in owned)


def validate_permissions(data: dict, models: ModelsConfig | None = None) -> PermissionsConfig:
    try:
        cfg = PermissionsConfig.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"permissions.toml inválido: {e}") from e
    if models is not None and set(cfg.agents) != set(models.agents):
        raise ConfigError("Los agentes de permissions.toml deben coincidir con los de models.toml: "
                          f"{sorted(set(cfg.agents) ^ set(models.agents))}")
    unknown_pre = set(cfg.policy.pre_gate_agents) - set(cfg.agents)
    if unknown_pre:
        raise ConfigError(f"pre_gate_agents desconocidos: {sorted(unknown_pre)}")
    for owner, paths in cfg.policy.owned_paths.items():
        if owner not in cfg.agents or owner in cfg.policy.pre_gate_agents or not paths:
            raise ConfigError(f"owned_paths: dueño desconocido, previo al gate o sin rutas: {owner}")
        prof = cfg.agents[owner]
        scopes = [e.split("(", 1)[1][:-1] for e in prof.allowed if _tool_name(e) in ("Edit", "Write")]
        if sorted(set(scopes)) != sorted(set(paths)) or sorted(set(prof.write_scope)) != sorted(set(paths)):
            raise ConfigError(f"{owner}: sus reglas Edit/Write y su write_scope deben ser exactamente sus owned_paths")
    for name, a in cfg.agents.items():
        if a.context_only:
            if a.tools or a.allowed or a.writes or a.write_scope:
                raise ConfigError(f"{name}: context_only exige tools=[], allowed=[], writes=false y sin write_scope")
            continue
        for entry in a.allowed:
            if _tool_name(entry) == "Bash":
                m = re.fullmatch(r"Bash\((.+)\)", entry)
                if not m or WILDCARDS.search(m.group(1)):
                    raise ConfigError(f"{name}: Bash solo con patrón exacto, sin comodines: {entry!r}")
            if _tool_name(entry) in FILE_TOOLS and "(" not in entry:
                raise ConfigError(f"{name}: {entry!r} sin alcance de ruta (S14: sin alcance se puede "
                                  "leer o escribir fuera del cwd); usa p. ej. 'Read(./**)'")
            if _tool_name(entry) not in a.tools:
                raise ConfigError(f"{name}: {entry!r} usa una herramienta que no está en tools")
        if any(WILDCARDS.search(t) for t in a.tools):
            raise ConfigError(f"{name}: tools no admite comodines")
        risky = WRITE_EXEC_TOOLS & set(a.tools)
        if not a.writes and risky:
            raise ConfigError(f"{name}: writes=false no admite {sorted(risky)}")
        if name in cfg.policy.pre_gate_agents and risky:
            raise ConfigError(f"{name}: un agente previo al gate no puede recibir {sorted(risky)}")
        if a.writes and not (risky & {"Edit", "Write"}):
            raise ConfigError(f"{name}: writes=true sin Edit/Write")
        # Diagnóstico de la Etapa 6: la regla Edit(<alcance>) gobierna TAMBIÉN a Write. Write(<alcance>) sin
        # Edit(<alcance>) no concede nada (el agente recibe denegaciones al crear archivos).
        edit_scopes = {e[len("Edit("):-1] for e in a.allowed if e.startswith("Edit(") and e.endswith(")")}
        for e in a.allowed:
            if e.startswith("Write(") and e[len("Write("):-1] not in edit_scopes:
                raise ConfigError(f"{name}: {e!r} necesita 'Edit({e[len('Write('):-1]})' (la regla Edit "
                                  "gobierna también a Write)")
        if a.writes and not edit_scopes:
            raise ConfigError(f"{name}: writes=true requiere una regla Edit(<alcance>) en allowed")
        if a.write_scope:
            for entry in a.allowed:
                if _tool_name(entry) in ("Edit", "Write") and "(" not in entry:
                    raise ConfigError(f"{name}: write_scope definido pero {entry!r} no tiene alcance")
        if not a.tools or not a.allowed:
            raise ConfigError(f"{name}: tools y allowed no pueden estar vacíos")
    return cfg


def load_permissions(path: Path, models: ModelsConfig | None = None) -> PermissionsConfig:
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"No se pudo leer {path}: {e}") from e
    return validate_permissions(data, models)


def verify_integrity(path: Path, guard: GitGuard) -> None:
    """permissions.toml debe estar rastreado y sin cambios respecto al commit (HEAD)."""
    repo_dir, rel = path.parent.parent, f"{path.parent.name}/{path.name}"
    try:
        tracked = guard.run(["ls-files", "--error-unmatch", "--", rel], repo_dir)
        status = guard.run(["status", "--porcelain", "--", rel], repo_dir)
        head = guard.run(["rev-parse", "--verify", "--quiet", "HEAD"], repo_dir)
    except OrchestratorError as e:
        raise PermissionsTamperedError(f"No se pudo verificar la integridad de {rel}: {e}") from e
    if tracked.returncode != 0:
        raise PermissionsTamperedError(f"{rel} no está rastreado por Git (hay que comprometerlo)")
    if head.returncode != 0:
        raise PermissionsTamperedError("el repositorio no tiene commits")
    if status.stdout.strip():
        raise PermissionsTamperedError(
            f"{rel} tiene cambios sin commit ({status.stdout.strip()}); haz commit antes de arrancar")


class PermissionManager:
    def __init__(self, cfg: PermissionsConfig, repos: ReposConfig) -> None:
        self.cfg = cfg
        self.repos = repos

    def profile(self, agent: str) -> AgentProfile:
        return self.cfg.agents[agent]

    def disallowed_tools(self, agent: str) -> list[str]:
        """Rutas protegidas (Edit/Write), lecturas protegidas y Bash denegado, para --disallowedTools."""
        pol = self.cfg.policy
        out: list[str] = []
        mine = pol.owned_paths.get(agent, [])
        others = [p for owner, paths in pol.owned_paths.items() if owner != agent for p in paths]
        for p in [*(q for q in pol.protected_write_paths if not _covers_any(q, mine)), *others]:
            for pat in dict.fromkeys([p, p if p.startswith("**/") else f"**/{p}"]):
                out += [f"Edit({pat})", f"Write({pat})"]
        for p in pol.protected_read_paths:
            for pat in dict.fromkeys([p, p if p.startswith("**/") else f"**/{p}"]):
                out.append(f"Read({pat})")
        out += [f"Bash({b})" for b in pol.denied_bash]
        return out

    def repo_access(self, path: Path | str) -> str:
        """'write' solo dentro de los 3 repos autorizados o de _wt; todo lo demás es solo lectura."""
        p = os.path.normcase(os.path.realpath(str(path)))
        roots = [r.path for r in self.repos.repos if r.access == "write"] + [self.repos.workspace.worktrees_root]   # Etapa 12: `read` nunca
        for r in roots:
            rr = os.path.normcase(os.path.realpath(str(r)))
            if p == rr or p.startswith(rr.rstrip("\\/") + os.sep):
                return "write"
        return "read"

    def assert_can_write(self, path: Path | str) -> None:
        if self.repo_access(path) != "write":
            raise OrchestratorError(f"{path} está fuera de los repos autorizados: solo lectura")

    def apply(self, models: ModelsConfig, agent: str, **spec_kw) -> LaunchSpec:
        prof = self.profile(agent)
        if not prof.enabled:
            raise OrchestratorError(f"El agente {agent} no está habilitado (etapa {prof.stage})")
        cwd = spec_kw.get("cwd")
        if prof.writes:
            if cwd is None:
                raise OrchestratorError("un agente con escritura requiere cwd")
            self.assert_can_write(cwd)
        ag = models.agents[agent]
        for forbidden in ("tools", "allowed_tools", "disallowed_tools"):
            if forbidden in spec_kw:
                raise OrchestratorError(f"{forbidden} lo define el perfil de permisos, no el llamador")
        return LaunchSpec(agent_name=agent, model_alias=ag.alias, effort=ag.effort, context_only=prof.context_only,
                          tools=list(prof.tools), allowed_tools=list(prof.allowed),
                          disallowed_tools=self.disallowed_tools(agent), **spec_kw)
