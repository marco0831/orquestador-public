"""GitGuard: único punto de ejecución de Git del orquestador.

Política: (1) lista de bloqueo del prompt v3 con mensajes explícitos; (2) lista de PERMITIDOS por
subcomando (todo lo demás se rechaza); (3) sin opciones globales (`-C`, `-c`, `--git-dir`...): el
repositorio es siempre el `cwd`; (4) el `cwd` debe resolverse a un toplevel conocido, nunca a la raíz
`microfronts\\`; (5) las escrituras solo en repos autorizados o worktrees bajo `_wt`; (6) todo push
va a `refs/heads/orq/*`, sin importar el upstream configurado; (7) entorno saneado, sin shell.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import OrchestratorError

ORQ_BRANCH = re.compile(r"^orq/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")
ORQ_REF = re.compile(r"^refs/heads/(orq/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*)$")
SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


def is_orq_branch(name: str) -> bool:
    """orq/<...> sin segmentos '.'/'..', sin '..' y sin terminar en '.' o '.lock'."""
    if not ORQ_BRANCH.match(name):
        return False
    segs = name.split("/")
    return (".." not in name and all(s not in (".", "") for s in segs)
            and not name.endswith(".") and not name.endswith(".lock"))


def orq_ref_branch(ref: str) -> str | None:
    m = ORQ_REF.match(ref)
    return m.group(1) if m and is_orq_branch(m.group(1)) else None


PUSH_BRANCH = "dev"                          # ADR 0034: la ÚNICA rama a la que se puede subir; las demás quedan protegidas
PUSH_REF = f"refs/heads/{PUSH_BRANCH}"


class GitBlocked(OrchestratorError):
    """Comando de Git rechazado por el GitGuard."""


@dataclass
class GitPolicy:
    writable_repos: list[Path] = field(default_factory=list)   # los 3 repos autorizados
    worktrees_root: Path | None = None
    forbidden_roots: list[Path] = field(default_factory=list)  # microfronts\
    forbidden_remotes: set[str] = field(default_factory=lambda: {"gitlab"})
    allowed_remotes: set[str] = field(default_factory=lambda: {"origin"})
    allowed_local_bases: set[str] = field(default_factory=set)   # proto.7: ramas base LOCALES que un repo con worktree_base="local" puede usar como punto de partida
    sandbox_root: Path | None = None       # SOLO para el servicio de retiro (verificar un patch); fuera de microfronts\\ y de _wt\\
    # Etapa 12 F3a (decisión 1): repos `access = "read"`. En su checkout principal solo se permite lo que toca METADATOS de .git para
    # crear y quitar worktrees (fetch del remote permitido, worktree add/remove/prune, upstream y borrado de ramas orq/*). Nunca add,
    # commit ni push en el checkout: eso solo existe dentro de un worktree, y escribir ahí exige el permiso por tarea.
    readonly_repos: list[Path] = field(default_factory=list)


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def _within(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip("\\/") + os.sep)


# Comandos que el prompt v3 manda bloquear: se comprueban primero para dar un motivo claro.
def _blocklist_reason(a: list[str]) -> str | None:
    sub, rest = a[0], a[1:]
    flags = set(rest)
    if sub == "reset" and "--hard" in flags:
        return "reset --hard"
    if sub == "clean" and any(re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*|--force", x) for x in rest):
        return "clean -f*"
    if sub == "push" and any(x in ("-f", "--force", "--force-with-lease", "--force-if-includes")
                             or x.startswith("--force-with-lease=") or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", x)
                             or x.startswith("+") or ":+" in x for x in rest):
        return "push --force / -f / +refspec"
    if sub == "branch" and any(x == "-D" or x == "--delete" and "--force" in flags for x in rest):
        return "branch -D"
    if sub == "checkout" and "--" in rest:
        return "checkout --"
    if sub == "restore" and "." in rest:
        return "restore ."
    if sub == "rebase" or (sub == "pull" and ("--rebase" in flags or any(x.startswith("--rebase=") for x in rest))):
        return "rebase"
    return None


READ_FLAGS = {
    "status": {"--porcelain", "-s", "--short", "-b", "--branch", "-z", "--untracked-files", "-u", "--ignored", "--"},
    "log": {"--oneline", "-n", "--format", "--pretty", "--stat", "--name-only", "--no-color", "--"},
    "diff": {"--name-only", "--name-status", "--no-renames", "--stat", "-z", "--cached", "--staged",
             "--no-color", "--unified", "-U", "--", "--binary"},
    "show": {"--stat", "--name-only", "--no-color", "--format", "--pretty", "-s", "--"},
    "ls-files": {"--others", "--exclude-standard", "-z", "--error-unmatch", "-o", "-c", "--cached", "--"},
}


def _check_flags(sub: str, rest: list[str]) -> None:
    allowed = READ_FLAGS[sub]
    for x in rest:
        if not x.startswith("-"):
            continue
        key = x.split("=", 1)[0]
        if key not in allowed and not re.fullmatch(r"-n\d+|-U\d+|--unified=\d+|-\d+", x):
            raise GitBlocked(f"git {sub}: opción no permitida: {x}")


RESTORE_MAX_PATHS = 200


def _safe_rel(p: str) -> None:
    """Ruta de `restore`: relativa, explícita (sin `.`, `..`, comodines ni pathspec mágico)."""
    if (not p or p in (".", "..") or p[0] in ":-/\\" or re.match(r"^[A-Za-z]:", p) or any(c in p for c in "*?[]\\")
            or any(seg in ("", ".", "..", ".git") for seg in p.split("/"))):
        raise GitBlocked(f"git restore: ruta no permitida (debe ser relativa y explícita): {p!r}")


class RetireGit:
    """Sesión PRIVILEGIADA de Git: la única vía a `git restore` y al sandbox. Solo la crea `GitGuard.retire_session()`, y solo el servicio
    de retiro (`wt_retire.py`) la pide: los nodos de agentes usan `guard.run`, que rechaza esos comandos (hay una prueba que lo exige)."""

    def __init__(self, guard: "GitGuard") -> None:
        self._g = guard

    def run(self, argv: list[str], cwd: Path, timeout: float = 120.0) -> subprocess.CompletedProcess:
        return self._g._exec(argv, cwd, timeout, privileged=True, text=True)

    def run_bytes(self, argv: list[str], cwd: Path, timeout: float = 120.0) -> subprocess.CompletedProcess:
        return self._g._exec(argv, cwd, timeout, privileged=True, text=False)

    def out(self, argv: list[str], cwd: Path, timeout: float = 120.0) -> str:
        r = self.run(argv, cwd, timeout)
        if r.returncode != 0:
            raise OrchestratorError(f"git {' '.join(argv)} falló ({r.returncode}): {r.stderr.strip()}")
        return r.stdout

    def apply_in_sandbox(self, patch: Path, sandbox: Path, *, check: bool = False) -> subprocess.CompletedProcess:
        """Reaplica `patch` en el repo temporal `sandbox` (la ÚNICA construcción de `git apply` fuera de RepoManager)."""
        return self.run(["apply", "--binary", *(["--check"] if check else []), str(patch)], sandbox)


TREE_INDEX_PREFIX = "orq-index-"
_TREE_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class TreeGit:
    """Sesión PRIVILEGIADA y ESTRECHA (9.5): SOLO calcula el árbol que tendría un commit con `add -A`, usando un índice TEMPORAL
    (`GIT_INDEX_FILE`) dentro del sandbox. Corre exactamente tres comandos fijos (`read-tree HEAD`, `add -A`, `write-tree`), solo en un
    worktree, y el índice real del worktree no se toca. Solo la crea `GitGuard.tree_session()` y solo `repo_manager.py` la pide (hay una prueba)."""

    def __init__(self, guard: "GitGuard") -> None:
        self._g = guard

    def tree_of(self, worktree: Path, index_file: Path, timeout: float = 120.0) -> str:
        g = self._g
        root = g.p.sandbox_root
        if root is None:
            raise GitBlocked("árbol hipotético: no hay sandbox configurado")
        idx, wt = Path(index_file), Path(worktree)
        if not (idx.name.startswith(TREE_INDEX_PREFIX) and _norm(idx.parent) == _norm(root)):
            raise GitBlocked(f"índice temporal: debe ser un archivo `{TREE_INDEX_PREFIX}*` directamente dentro del sandbox")
        if any(_norm(wt) == _norm(f) for f in g.p.forbidden_roots):
            raise GitBlocked("Git en la raíz microfronts\\ está prohibido")
        if g._kind(g._toplevel(wt)) != "worktree":
            raise GitBlocked("el árbol hipotético solo se calcula dentro de un worktree")
        env = {**g._env(), "GIT_INDEX_FILE": str(idx)}
        try:
            out = ""
            for argv in (["read-tree", "HEAD"], ["add", "-A"], ["write-tree"]):
                r = subprocess.run(["git", *argv], cwd=wt, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
                if r.returncode != 0:
                    raise OrchestratorError(f"git {' '.join(argv)} (índice temporal) falló ({r.returncode}): {r.stderr.strip()}")
                out = r.stdout.strip()
        finally:
            for f in (idx, idx.with_name(idx.name + ".lock")):
                f.unlink(missing_ok=True)
        if not _TREE_ID.fullmatch(out):
            raise OrchestratorError(f"git write-tree devolvió algo que no es un árbol: {out!r}")
        return out


class GitGuard:
    def __init__(self, policy: GitPolicy) -> None:
        self.p = policy

    def retire_session(self) -> RetireGit:
        return RetireGit(self)

    def tree_session(self) -> TreeGit:
        return TreeGit(self)

    # ---- ubicación -----------------------------------------------------------------------
    def _toplevel(self, cwd: Path) -> str:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True,
                           text=True, env=self._env())
        if r.returncode != 0:
            raise GitBlocked(f"{cwd} no es un repositorio Git")
        return _norm(r.stdout.strip())

    def _kind(self, top: str) -> str:
        """'forbidden' | 'repo' | 'worktree' | 'other'."""
        if any(_norm(f) == top for f in self.p.forbidden_roots):
            return "forbidden"
        if any(_norm(r) == top for r in self.p.writable_repos):
            return "repo"
        if any(_norm(r) == top for r in self.p.readonly_repos):
            return "readonly"
        if self.p.worktrees_root and _within(top, _norm(self.p.worktrees_root)) \
                and top != _norm(self.p.worktrees_root):
            return "worktree"
        if self.p.sandbox_root and _within(top, _norm(self.p.sandbox_root)) and top != _norm(self.p.sandbox_root):
            return "sandbox"
        return "other"

    def _check_init(self, argv: list[str], cwd: Path, privileged: bool) -> str:
        """`git init -q` SOLO dentro del sandbox y solo en sesión de retiro (nunca en repos, en `_wt\\` ni en `microfronts\\`)."""
        root = self.p.sandbox_root
        if not privileged or root is None:
            raise GitBlocked("git init: solo lo usa el servicio de retiro en su sandbox")
        n = _norm(cwd)
        if argv != ["init", "-q"] or not _within(n, _norm(root)) or n == _norm(root):
            raise GitBlocked("git init: solo `init -q` dentro del sandbox de verificación")
        if (self.p.worktrees_root and _within(n, _norm(self.p.worktrees_root))) or any(_within(n, _norm(f)) for f in self.p.forbidden_roots):
            raise GitBlocked("git init: el sandbox no puede estar en _wt\\ ni en microfronts\\")
        return "sandbox"

    def _sandbox(self, a: list[str]) -> None:
        """En el sandbox solo `apply --binary [--check] <parche dentro del sandbox>`."""
        root = _norm(self.p.sandbox_root)
        if a[0] == "apply" and a[1:2] == ["--binary"] and (len(a) == 3 or (len(a) == 4 and a[2] == "--check")) \
                and _within(_norm(a[-1]), root):
            return
        raise GitBlocked("sandbox: solo `apply --binary [--check] <parche dentro del sandbox>`")

    def _restore(self, rest: list[str]) -> None:
        """`restore --source=HEAD --staged --worktree -- <rutas>` o `restore --staged -- <rutas>`: rutas explícitas, nunca `.`."""
        if rest[:4] == ["--source=HEAD", "--staged", "--worktree", "--"]:
            paths = rest[4:]
        elif rest[:2] == ["--staged", "--"]:
            paths = rest[2:]
        else:
            raise GitBlocked("git restore: solo `--source=HEAD --staged --worktree -- <rutas>` o `--staged -- <rutas>`")
        if not 1 <= len(paths) <= RESTORE_MAX_PATHS:
            raise GitBlocked(f"git restore: entre 1 y {RESTORE_MAX_PATHS} rutas explícitas")
        for p in paths:
            _safe_rel(p)

    # ---- política ------------------------------------------------------------------------
    def check(self, argv: list[str], cwd: Path, *, privileged: bool = False) -> str:
        """Valida `git <argv>` ejecutado en `cwd`. Devuelve el tipo de toplevel. Lanza GitBlocked."""
        if not argv:
            raise GitBlocked("comando vacío")
        if argv[0].startswith("-"):
            raise GitBlocked(f"opciones globales de git no permitidas: {argv[0]}")
        if any(("\x00" in x or "\n" in x) for x in argv):
            raise GitBlocked("argumento con caracteres de control")
        cwd = Path(cwd)
        if any(_norm(cwd) == _norm(f) for f in self.p.forbidden_roots):
            raise GitBlocked("Git en la raíz microfronts\\ está prohibido")
        if argv[0] == "init":
            return self._check_init(argv, cwd, privileged)
        top = self._toplevel(cwd)
        kind = self._kind(top)
        if kind == "forbidden":
            raise GitBlocked("Git en la raíz microfronts\\ está prohibido")
        reason = _blocklist_reason(argv)
        if reason:
            raise GitBlocked(f"bloqueado por lista: {reason}")
        self._allowlist(argv, kind, privileged)
        return kind

    def _allowlist(self, a: list[str], kind: str, privileged: bool = False) -> None:
        sub, rest = a[0], a[1:]
        write_ok = kind in ("repo", "worktree")
        meta_ok = write_ok or kind == "readonly"          # solo metadatos de .git para worktrees (Etapa 12 F3a)
        if kind == "sandbox":
            if not privileged:
                raise GitBlocked("el sandbox de verificación solo lo usa el servicio de retiro")
            self._sandbox(a)
            return
        if sub == "restore":
            if not privileged:
                raise GitBlocked("git restore solo lo invoca el servicio de retiro")
            if kind != "worktree":
                raise GitBlocked("git restore solo dentro de un worktree")
            self._restore(rest)
            return
        if sub in READ_FLAGS:
            _check_flags(sub, rest)
            return
        if sub == "rev-parse":
            if not rest or any(x not in ("--show-toplevel", "--git-common-dir", "--abbrev-ref", "--verify",
                                         "--quiet", "HEAD", "@{u}", "--git-dir", "--is-inside-work-tree",
                                         "--short") and not re.fullmatch(r"[A-Za-z0-9_./@{}^~-]+", x)
                               for x in rest):
                raise GitBlocked("git rev-parse: argumentos no permitidos")
            return
        if sub == "ls-remote":                                  # solo lectura: ¿existe ya refs/heads/orq/<rama> en el remote permitido? (idempotencia del push)
            if not write_ok:
                raise GitBlocked("git ls-remote solo en repos autorizados o worktrees")
            if len(rest) != 2 or rest[0].startswith("-") or rest[0] in self.p.forbidden_remotes or rest[0] not in self.p.allowed_remotes \
                    or (orq_ref_branch(rest[1]) is None and rest[1] != PUSH_REF):
                raise GitBlocked(f"git ls-remote: solo `<remote permitido> refs/heads/orq/<rama>|{PUSH_REF}`")
            return
        if sub == "remote":
            if rest in ([], ["-v"], ["show"]) or (len(rest) == 2 and rest[0] == "get-url"):
                return
            raise GitBlocked("git remote: solo `-v` y `get-url`")
        if sub == "branch":
            if rest in (["--show-current"], ["--list"], ["-a"], ["-r"], ["-vv"], ["-v"], []):
                return
            if len(rest) == 2 and rest[0] == "-d" and is_orq_branch(rest[1]) and meta_ok:
                return
            raise GitBlocked("git branch: solo lectura, o `-d` sobre ramas orq/*")
        if sub == "check-ignore":
            if len(rest) == 3 and rest[:2] == ["-q", "--"]:       # solo lectura: ¿está excluida esta ruta?
                return
            raise GitBlocked("git check-ignore: solo `-q -- <ruta>`")
        if sub == "stash":
            if rest == ["list"]:
                return
            raise GitBlocked("git stash: solo `list`")
        if sub == "for-each-ref":
            if all(x.startswith("--format=") or re.fullmatch(r"refs/[A-Za-z0-9._/*-]+", x) for x in rest):
                return
            raise GitBlocked("git for-each-ref: solo --format= y patrones refs/*")
        if sub == "config":
            if rest in (["--list"], ["-l"]) or (len(rest) == 2 and rest[0] in ("--get", "--get-all")):
                return
            if len(rest) == 2 and meta_ok and re.fullmatch(r"branch\.orq/[A-Za-z0-9._/-]+\.(remote|merge)", rest[0]):
                return
            raise GitBlocked("git config: solo lectura, o branch.orq/*.remote|merge")
        if sub == "worktree":
            self._worktree(rest, meta_ok)
            return
        if sub == "fetch":
            if not meta_ok:
                raise GitBlocked("git fetch solo en repos autorizados o worktrees")
            args = [x for x in rest if x != "--prune"]
            if len(args) != 1 or args[0] in self.p.forbidden_remotes or args[0] not in self.p.allowed_remotes:
                raise GitBlocked("git fetch exige un remote explícito permitido (origin)")
            return
        if sub == "add":
            if kind != "worktree":
                raise GitBlocked("git add solo dentro de un worktree")
            if not rest or any(x.startswith("-") and x not in ("--", "-A", "--all") for x in rest):
                raise GitBlocked("git add: opciones no permitidas")
            return
        if sub == "commit":
            if kind != "worktree":
                raise GitBlocked("git commit solo dentro de un worktree")
            bad = [x for x in rest if x in ("--amend", "--no-verify", "-n", "--no-gpg-sign", "-a", "--all")]
            if bad or not any(x == "-m" for x in rest):
                raise GitBlocked("git commit: exige -m; sin --amend/--no-verify")
            return
        if sub == "push":
            self._push(rest, kind)
            return
        raise GitBlocked(f"git {sub}: subcomando no permitido")

    def _worktree(self, rest: list[str], write_ok: bool) -> None:
        if rest == ["list"] or rest == ["list", "--porcelain"]:
            return
        if not write_ok:
            raise GitBlocked("git worktree: modificar solo en repos autorizados")
        root = _norm(self.p.worktrees_root) if self.p.worktrees_root else None
        if rest == ["prune"]:
            return
        if rest and rest[0] == "add":
            if len(rest) != 6 or rest[1:3] != ["--no-track", "-b"]:
                raise GitBlocked("worktree add exige: add --no-track -b <rama orq/*> <ruta> origin/<base>")
            _, _, _, branch, path, start = rest
            if not is_orq_branch(branch):
                raise GitBlocked("worktree add: la rama debe ser orq/*")
            origin_ok = start.startswith("origin/") and bool(SAFE_NAME.match(start[len("origin/"):].replace("/", "-")))
            local_ok = start in self.p.allowed_local_bases and bool(SAFE_NAME.match(start.replace("/", "-")))
            if not origin_ok and not local_ok:
                raise GitBlocked("worktree add: el punto de partida debe ser origin/<rama>, o una rama base local autorizada (worktree_base='local')")
            if root is None or not _within(_norm(path), root) or _norm(path) == root:
                raise GitBlocked("worktree add: la ruta debe estar bajo _wt\\")
            return
        if rest and rest[0] == "remove":
            if len(rest) != 2:
                raise GitBlocked("worktree remove: sin --force; exige exactamente una ruta")
            if root is None or not _within(_norm(rest[1]), root) or _norm(rest[1]) == root:
                raise GitBlocked("worktree remove: la ruta debe estar bajo _wt\\")
            return
        raise GitBlocked("git worktree: subcomando no permitido")

    def _push(self, rest: list[str], kind: str) -> None:
        if kind != "worktree":
            raise GitBlocked("git push solo desde un worktree")
        args = [x for x in rest if x not in ("-u", "--set-upstream")]
        if len(args) != 2 or any(x.startswith("-") for x in rest if x not in ("-u", "--set-upstream")):
            raise GitBlocked(f"git push exige: push [-u] <remote> <origen>:{PUSH_REF}")
        remote, refspec = args
        if remote in self.p.forbidden_remotes or remote not in self.p.allowed_remotes:
            raise GitBlocked(f"push: remote no permitido: {remote}")
        if refspec.count(":") != 1:
            raise GitBlocked(f"push: el destino debe ser explícito (origen:{PUSH_REF})")
        src, dst = refspec.split(":")
        if not src or src.startswith("+"):
            raise GitBlocked("push: origen vacío (borrado) o forzado")
        if dst != PUSH_REF:
            raise GitBlocked(f"push: solo se puede subir a {PUSH_REF}; las demás ramas están protegidas")

    # ---- ejecución -----------------------------------------------------------------------
    @staticmethod
    def _env() -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "GIT_EDITOR": "true"})
        return env

    def _exec(self, argv: list[str], cwd: Path, timeout: float, *, privileged: bool, text: bool) -> subprocess.CompletedProcess:
        self.check(argv, cwd, privileged=privileged)
        if text:
            return subprocess.run(["git", *argv], cwd=cwd, env=self._env(), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
        return subprocess.run(["git", *argv], cwd=cwd, env=self._env(), capture_output=True, timeout=timeout)

    def run(self, argv: list[str], cwd: Path, timeout: float = 120.0) -> subprocess.CompletedProcess:
        return self._exec(argv, cwd, timeout, privileged=False, text=True)

    def run_bytes(self, argv: list[str], cwd: Path, timeout: float = 120.0) -> subprocess.CompletedProcess:
        """Igual que `run` pero sin decodificar: el patch y los archivos binarios o con CRLF no se pueden pasar por texto."""
        return self._exec(argv, cwd, timeout, privileged=False, text=False)

    def out(self, argv: list[str], cwd: Path, timeout: float = 120.0) -> str:
        r = self.run(argv, cwd, timeout)
        if r.returncode != 0:
            raise OrchestratorError(f"git {' '.join(argv)} falló ({r.returncode}): {r.stderr.strip()}")
        return r.stdout
