"""RepoManager: remotes, upstream, worktrees desde origin/<base>, junction de node_modules, push."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..config.repos import RepoConfig, ReposConfig
from ..errors import OrchestratorError
from ..memory.safety import verify_memory_not_tracked
from ..config.repos import NODE_STACKS
from .deps_check import node_deps
from .guard import SAFE_NAME, TREE_INDEX_PREFIX, GitGuard, GitPolicy, PUSH_BRANCH, PUSH_REF, is_orq_branch

PROTECTED_EXCLUDE = ".orchestrator/"


def is_dir_link(p: Path) -> bool:
    return os.path.isjunction(p) or os.path.islink(p)


def make_dir_link(link: Path, target: Path, platform: str | None = None) -> None:
    """Enlace de directorio: junction en Windows (no exige privilegios), symlink en macOS/Linux."""
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
        if r.returncode != 0 or not os.path.isjunction(link):
            raise OrchestratorError(f"no se pudo crear la junction: {r.stderr or r.stdout}")
        return
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError as e:
        raise OrchestratorError(f"no se pudo crear el symlink: {e}") from e


def remove_dir_link(link: Path) -> None:
    """Quita solo el enlace: os.rmdir sobre una junction / os.unlink sobre un symlink no tocan el destino."""
    if os.path.islink(link):
        os.unlink(link)
    elif os.path.isjunction(link):
        os.rmdir(link)
    else:
        raise OrchestratorError(f"{link} no es una junction ni un symlink; no se elimina")


class WorktreeDirty(OrchestratorError):
    pass


class LockfileMismatch(OrchestratorError):
    """package-lock.json del worktree != checkout principal: instalar requiere confirmación humana
    (la tarea debe ir a human_intervention)."""


class NodeModulesMismatch(OrchestratorError):
    """El `node_modules` del checkout principal no corresponde a su lockfile: no se enlaza ni se instala nada
    (la tarea debe ir a human_intervention)."""


class PushRefused(OrchestratorError):
    pass


@dataclass(frozen=True)
class Remote:
    name: str
    url: str
    fetch: bool
    push: bool


@dataclass(frozen=True)
class Worktree:
    repo_short: str
    path: Path
    branch: str
    base_sha: str


def _check_sandbox_root(cfg: ReposConfig, root: Path) -> None:
    """El sandbox de verificación va FUERA de microfronts\\, de los repos y de _wt\\ (nunca dentro de lo que protege el GitGuard)."""
    from .guard import _norm, _within
    n = _norm(root)
    protected = [cfg.workspace.worktrees_root, *cfg.workspace.forbidden_git_roots, *[r.path for r in cfg.repos]]
    for p in protected:
        if _within(n, _norm(p)) or _within(_norm(p), n):
            raise OrchestratorError(f"el sandbox de retiro no puede estar dentro (ni contener) {p}")


def build_guard(cfg: ReposConfig, sandbox_root: Path | None = None) -> GitGuard:
    forbidden = {"gitlab"}
    for r in cfg.repos:
        forbidden |= set(r.forbidden_remotes)
    return GitGuard(GitPolicy(
        writable_repos=[r.path for r in cfg.repos if r.access == "write"],      # Etapa 12: repos `read` fuera del Git con escritura
        readonly_repos=[r.path for r in cfg.repos if r.access == "read"],       # ...salvo metadatos para crear/quitar worktrees (F3a)
        worktrees_root=cfg.workspace.worktrees_root,
        forbidden_roots=list(cfg.workspace.forbidden_git_roots),
        forbidden_remotes=forbidden,
        allowed_remotes={r.remote for r in cfg.repos},
        allowed_local_bases={r.base_branch for r in cfg.repos if getattr(r, "worktree_base", "origin") == "local"},
        sandbox_root=sandbox_root,
    ))


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _start_ref(repo) -> str:
    """Ref de la que sale el worktree: la rama LOCAL (`worktree_base = "local"`, proto.7) o `<remote>/<base_branch>` (por defecto)."""
    if getattr(repo, "worktree_base", "origin") == "local":
        return repo.base_branch
    return f"{repo.remote}/{repo.base_branch}"


class RepoManager:
    def __init__(self, cfg: ReposConfig, guard: GitGuard | None = None, sandbox_root: Path | None = None) -> None:
        self.cfg = cfg
        if sandbox_root is not None:
            _check_sandbox_root(cfg, Path(sandbox_root))
        self.guard = guard or build_guard(cfg, sandbox_root)

    # ---- consulta ------------------------------------------------------------------------
    def repo(self, short: str) -> RepoConfig:
        for r in self.cfg.repos:
            if r.short == short:
                return r
        raise OrchestratorError(f"Repo no autorizado: {short}")

    def remotes(self, short: str) -> list[Remote]:
        out = self.guard.out(["remote", "-v"], self.repo(short).path)
        found: dict[str, dict] = {}
        for line in out.splitlines():
            m = re.match(r"^(\S+)\s+(\S.*?)\s+\((fetch|push)\)$", line.strip())
            if m:
                d = found.setdefault(m.group(1), {"url": m.group(2), "fetch": False, "push": False})
                d[m.group(3)] = True
        return [Remote(n, d["url"], d["fetch"], d["push"]) for n, d in found.items()]

    def forbidden_remotes_present(self, short: str) -> list[str]:
        repo = self.repo(short)
        return [r.name for r in self.remotes(short) if r.name in repo.forbidden_remotes]

    def upstream(self, path: Path) -> str | None:
        r = self.guard.run(["rev-parse", "--abbrev-ref", "@{u}"], path)
        return r.stdout.strip() if r.returncode == 0 else None

    def status(self, short: str) -> dict:
        repo = self.repo(short)
        return {
            "branch": self.guard.out(["branch", "--show-current"], repo.path).strip(),
            "upstream": self.upstream(repo.path),
            "dirty": len([x for x in self.guard.out(["status", "--porcelain"], repo.path).splitlines() if x]),
            "remotes": self.remotes(short),
            "forbidden_present": self.forbidden_remotes_present(short),
        }

    def worktree_list(self, short: str) -> list[str]:
        return self.guard.out(["worktree", "list"], self.repo(short).path).splitlines()

    # ---- fetch / worktrees ---------------------------------------------------------------
    def fetch(self, short: str) -> None:
        repo = self.repo(short)
        if repo.remote in repo.forbidden_remotes:
            raise OrchestratorError(f"remote prohibido: {repo.remote}")
        r = self.guard.run(["fetch", repo.remote], repo.path)
        if r.returncode != 0:
            raise OrchestratorError(f"git fetch {repo.remote} falló: {r.stderr.strip()}")

    def create_worktree(self, short: str, task: str, ticket: str, slug: str,
                        do_fetch: bool = True) -> Worktree:
        """git worktree add -b orq/<ticket>-<slug> <_wt\\short-task> origin/<base> (nunca desde dev local)."""
        repo = self.repo(short)
        for label, v in (("task", task), ("ticket", ticket), ("slug", slug)):
            if not SAFE_NAME.match(v) or v in (".", ".."):
                raise OrchestratorError(f"{label} inválido: {v!r}")
        branch = f"orq/{ticket}-{slug}"
        if not is_orq_branch(branch):
            raise OrchestratorError(f"rama inválida: {branch}")
        path = Path(self.cfg.workspace.worktrees_root) / f"{short}-{task}"
        if path.exists():
            raise OrchestratorError(f"el worktree ya existe: {path}")
        local = getattr(repo, "worktree_base", "origin") == "local"
        if do_fetch and not local:
            self.fetch(short)
        start = _start_ref(repo)
        base = self.guard.run(["rev-parse", "--verify", "--quiet", start], repo.path)
        if base.returncode != 0:
            raise OrchestratorError(f"no existe {start}" + ("" if local else " (haz fetch)"))
        r = self.guard.run(["worktree", "add", "--no-track", "-b", branch, str(path), start], repo.path)
        if r.returncode != 0:
            raise OrchestratorError(f"git worktree add falló: {r.stderr.strip()}")
        # El upstream lo fija el orquestador (no el agente): misma rama, remote permitido.
        self.guard.out(["config", f"branch.{branch}.remote", repo.remote], path)
        self.guard.out(["config", f"branch.{branch}.merge", f"refs/heads/{branch}"], path)
        sha = self.guard.out(["rev-parse", "HEAD"], path).strip()
        if sha != base.stdout.strip():
            raise OrchestratorError(f"el worktree no parte de {start}")
        return Worktree(short, path, branch, sha)

    def readiness(self, short: str) -> str | None:
        """Motivo por el que el repo NO puede recibir tareas, o None si está listo.

        1. `package.json` y `package-lock.json` del checkout principal deben ser idénticos a los de `origin/<base>`
           (los worktrees salen de `origin/<base>`); 2. su `node_modules` debe corresponder al lockfile (criterio 12).
        """
        repo = self.repo(short)
        start = _start_ref(repo)
        if self.guard.run(["rev-parse", "--verify", "--quiet", start], repo.path).returncode != 0:
            return f"no existe {start}" + ("" if start == repo.base_branch else " (haz fetch)")
        stack = getattr(repo, "stack", "angular-npm")
        if stack not in NODE_STACKS:          # Etapa 12: un repo Gradle no tiene package.json ni node_modules
            return None
        lockfile, check = node_deps(stack)    # proto.1: package-lock.json (npm) o pnpm-lock.yaml (pnpm)
        out =self.guard.out(["diff", "--name-only", start, "--", "package.json", lockfile], repo.path)
        if out.strip():
            files = ", ".join(x for x in out.split() if x)
            return f"{files} del checkout principal difiere de {start}: resuelve los cambios locales del repo"
        rep = check(repo.path / "node_modules", repo.path / lockfile)
        if not rep.ok:
            return f"node_modules no corresponde a {lockfile}: {rep.summary()}"
        return None

    # ---- node_modules por junction -------------------------------------------------------
    def link_node_modules(self, wt: Worktree) -> Path:
        """Junction wt\\node_modules -> checkout principal. Exige el lockfile del stack (package-lock.json o pnpm-lock.yaml) idéntico."""
        repo = self.repo(wt.repo_short)
        lockfile, check = node_deps(getattr(repo, "stack", "angular-npm"))
        a, b = wt.path / lockfile, repo.path / lockfile
        if not a.is_file() or not b.is_file() or sha256_file(a) != sha256_file(b):
            raise LockfileMismatch(
                f"{lockfile} de {wt.path.name} difiere del checkout principal: instalar "
                "dependencias requiere confirmación humana")
        target, link = repo.path / "node_modules", wt.path / "node_modules"
        if not target.is_dir() or is_dir_link(target):
            raise OrchestratorError(f"node_modules del checkout principal no disponible: {target}")
        # Que el lockfile coincida NO garantiza que node_modules coincida: se verifica el árbol instalado (criterio 12).
        rep = check(target, b)
        if not rep.ok:
            raise NodeModulesMismatch(f"node_modules de {repo.short} no corresponde a su lockfile: {rep.summary()}. "
                                      "Instalar dependencias requiere confirmación humana")
        if os.path.lexists(link):
            raise OrchestratorError(f"ya existe {link}")
        make_dir_link(link, target)
        if not os.path.isjunction(link):
            # Un symlink (macOS/Linux) es un ARCHIVO para Git: `node_modules/` del .gitignore no lo cubre y saldría como no seguido.
            self.ensure_excluded(wt.repo_short, "/node_modules")
        return link

    @staticmethod
    def unlink_node_modules(wt: Worktree) -> bool:
        """Elimina SOLO el enlace (junction o symlink); nunca el destino."""
        link = wt.path / "node_modules"
        if not os.path.lexists(link):
            return False
        remove_dir_link(link)
        return True

    @staticmethod
    def _find_junctions(root: Path) -> list[Path]:
        found: list[Path] = []
        for cur, dirs, _ in os.walk(root, followlinks=False):
            if os.path.normcase(cur) == os.path.normcase(str(root / ".git")):
                dirs[:] = []
                continue
            for d in list(dirs):
                p = Path(cur) / d
                if os.path.isjunction(p) or p.is_symlink():
                    found.append(p)
                    dirs.remove(d)
        return found

    def remove_worktree(self, wt: Worktree, delete_branch: bool = True) -> dict:
        repo = self.repo(wt.repo_short)
        unlinked = self.unlink_node_modules(wt)          # SIEMPRE antes de git worktree remove
        extra = self._find_junctions(wt.path)
        if extra:
            raise WorktreeDirty(f"junction/symlink inesperado en el worktree: {extra[0]}")
        dirty = [x for x in self.guard.out(["status", "--porcelain"], wt.path).splitlines() if x]
        if dirty:
            raise WorktreeDirty(f"el worktree tiene {len(dirty)} cambios sin confirmar; no se retira")
        r = self.guard.run(["worktree", "remove", str(wt.path)], repo.path)
        if r.returncode != 0:
            raise OrchestratorError(f"git worktree remove falló: {r.stderr.strip()}")
        deleted = False
        if delete_branch and is_orq_branch(wt.branch):
            deleted = self.guard.run(["branch", "-d", wt.branch], repo.path).returncode == 0
        return {"junction_removed": unlinked, "branch_deleted": deleted}

    # ---- exclusión local -----------------------------------------------------------------
    def ensure_excluded(self, short: str, pattern: str = PROTECTED_EXCLUDE) -> bool:
        """Añade el patrón a .git/info/exclude (dir común: aplica también a los worktrees)."""
        repo = self.repo(short)
        common = Path(self.guard.out(["rev-parse", "--git-common-dir"], repo.path).strip())
        common = common if common.is_absolute() else (repo.path / common)
        exclude = common / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if pattern in [ln.strip() for ln in text.splitlines()]:
            return False
        exclude.write_text(text + ("" if not text or text.endswith("\n") else "\n") + pattern + "\n",
                           encoding="utf-8")
        return True

    # ---- commit y push -------------------------------------------------------------------
    def commit(self, wt: Worktree, message: str) -> str:
        """add -A + commit dentro del worktree. Nunca publica `.orchestrator/`: se verifica ANTES y DESPUÉS
        del `add` (si no estuviera excluida, `add -A` la prepararía)."""
        verify_memory_not_tracked(self.guard, wt.path)
        self.guard.out(["add", "-A"], wt.path)
        verify_memory_not_tracked(self.guard, wt.path)
        self.guard.out(["commit", "-m", message], wt.path)
        return self.guard.out(["rev-parse", "HEAD"], wt.path).strip()

    def would_commit_tree(self, wt: Worktree) -> str:
        """Árbol (hash) que tendría el commit de `commit(wt, ...)`: `add -A` sobre un índice TEMPORAL del sandbox. No toca el índice real ni crea
        ningún commit; con un commit real posterior, `HEAD^{tree}` es este mismo valor (prueba con ignorados, sin seguimiento, CRLF y binarios)."""
        root = self.guard.p.sandbox_root
        if root is None:
            raise OrchestratorError("sin sandbox_root: no se puede calcular el árbol del commit hipotético")
        verify_memory_not_tracked(self.guard, wt.path)
        Path(root).mkdir(parents=True, exist_ok=True)
        return self.guard.tree_session().tree_of(wt.path, Path(root) / f"{TREE_INDEX_PREFIX}{uuid.uuid4().hex}")

    def require_own_upstream(self, wt: Worktree) -> dict:
        """Precondición de TODA publicación (el push y, en la Etapa 9, `gh pr create`): la rama actual es la orq/ del worktree y su upstream es
        SU PROPIA rama remota en el remote permitido. Un upstream heredado de `origin/dev` (git lo deja así al crear una rama `feat` desde
        `origin/dev`) se rechaza. Solo lee. Devuelve {"branch", "remote", "merge"}; lanza PushRefused si algo no cuadra."""
        repo = self.repo(wt.repo_short)
        branch = self.guard.out(["rev-parse", "--abbrev-ref", "HEAD"], wt.path).strip()
        if branch != wt.branch or not is_orq_branch(branch):
            raise PushRefused(f"rama actual {branch!r} no es la rama orq/ del worktree")
        cfg = {}
        for key in ("remote", "merge"):
            r = self.guard.run(["config", "--get", f"branch.{branch}.{key}"], wt.path)
            if r.returncode != 0 or not r.stdout.strip():
                raise PushRefused(f"sin upstream configurado (branch.{branch}.{key}): se detiene")
            cfg[key] = r.stdout.strip()
        if cfg["remote"] != repo.remote or cfg["remote"] in repo.forbidden_remotes:
            raise PushRefused(f"remote no permitido: {cfg['remote']}")
        if cfg["merge"] != f"refs/heads/{branch}":
            raise PushRefused(f"el upstream apunta a {cfg['merge']}, no a su propia rama orq/")
        return {"branch": branch, "remote": cfg["remote"], "merge": cfg["merge"]}

    def push(self, wt: Worktree) -> None:
        """ADR 0034: push del worktree orq/<rama> DIRECTO a refs/heads/dev (fast-forward, nunca force)."""
        verify_memory_not_tracked(self.guard, wt.path)
        repo = self.repo(wt.repo_short)
        if repo.base_branch != PUSH_BRANCH:
            raise PushRefused(f"la rama base de {repo.short} es {repo.base_branch!r}: solo se publica a {PUSH_BRANCH!r}")
        branch = self.guard.out(["rev-parse", "--abbrev-ref", "HEAD"], wt.path).strip()
        if branch != wt.branch or not is_orq_branch(branch):
            raise PushRefused(f"rama actual {branch!r} no es la rama orq/ del worktree")
        r = self.guard.run(["push", repo.remote, f"HEAD:{PUSH_REF}"], wt.path)
        if r.returncode != 0:
            raise PushRefused(f"git push falló: {r.stderr.strip()}")
