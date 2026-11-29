"""GhGuard: la ÚNICA vía a `gh` (Etapa 9 / 9.6). Nadie fuera de este módulo invoca `gh` (hay una prueba que escanea `src/`).

Solo existen TRES formas de argv, exactas (se construyen aquí y se validan aquí; cualquier otra se rechaza):
  1. `gh api user --jq .login`                                                       (lectura: ¿qué cuenta es?)
  2. `gh pr list --repo <slug> --head <orq/rama> --state all --json number,url,isDraft,state,headRefName --limit 5`   (lectura: ¿ya hay un PR?)
  3. `gh pr create --repo <slug> --base <base> --head <orq/rama> --draft --title <t> --body-file <archivo>`
«Sin PR» es una lista VACÍA; un error de `gh` (red, permisos, JSON roto) NUNCA es «sin PR». `gh pr view` ya no se usa (no tiene `--head`).
Prohibido, sin excepción: `pr view|merge|edit|close|ready|comment`, cualquier `gh api` distinto de la lectura del usuario, `--web`, `--dry-run` (puede hacer
push), `--fill*`, `--body` (solo `--body-file`), otro `--repo`/`--base`/`--head` que no sea el de la publicación, y cualquier otro subcomando.
Token: si existe `GH_TOKEN` se pasa SOLO al proceso `gh` de la publicación; si no, `gh` usa su sesión (keyring). El resto de `GH_*`/`GITHUB_*` se elimina del entorno.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ..errors import OrchestratorError
from .guard import is_orq_branch

def expected_gh_login(env=None, local: Path | None = None) -> str:
    """Cuenta de GitHub con la que se permite publicar: ORQ_GH_LOGIN o `[github] login` de orq.local.toml. Vacía = el release se niega."""
    import os
    import tomllib
    src = os.environ if env is None else env
    if src.get("ORQ_GH_LOGIN"):
        return src["ORQ_GH_LOGIN"].strip()
    local = local or Path(__file__).resolve().parents[3] / "orq.local.toml"
    try:
        with open(local, "rb") as f:
            return str(tomllib.load(f).get("github", {}).get("login", "")).strip()
    except (OSError, tomllib.TOMLDecodeError):
        return ""


GH_EXPECTED_LOGIN = expected_gh_login()
PR_LIST_FIELDS = "number,url,isDraft,state,headRefName"
PR_LIST_LIMIT = "5"
SLUG = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_FORBIDDEN_FLAGS = ("--web", "-w", "--dry-run", "--fill", "--fill-first", "--fill-verbose", "--body", "-b", "--editor", "-e", "--force", "--recover")
_FORBIDDEN_PR = ("view", "merge", "edit", "close", "reopen", "ready", "comment", "review", "checkout", "diff", "checks", "status", "lock", "unlock")


class GhBlocked(OrchestratorError):
    """Comando de `gh` rechazado por el GhGuard."""


class GhError(OrchestratorError):
    """`gh` terminó con error (o devolvió algo inesperado)."""


@dataclass(frozen=True)
class GhPolicy:
    slug: str            # el ÚNICO repositorio destino de esta publicación
    base: str            # la ÚNICA rama base del PR


class GhGuard:
    def __init__(self, policy: GhPolicy, executable: Sequence[str] | None = None, *, token: str | None = None,
                 env: Mapping[str, str] | None = None, timeout: float = 60.0) -> None:
        if not SLUG.fullmatch(policy.slug):
            raise GhBlocked(f"slug no válido: {policy.slug!r}")
        self.policy = policy
        self._exe = list(executable) if executable is not None else None
        self._src_env = dict(os.environ if env is None else env)
        self._token = token if token is not None else self._src_env.get("GH_TOKEN")
        self.timeout = timeout

    # ---- argv exactos ------------------------------------------------------------------------
    @staticmethod
    def login_argv() -> list[str]:
        return ["api", "user", "--jq", ".login"]

    def pr_list_argv(self, branch: str) -> list[str]:
        return ["pr", "list", "--repo", self.policy.slug, "--head", branch, "--state", "all", "--json", PR_LIST_FIELDS, "--limit", PR_LIST_LIMIT]

    def pr_create_argv(self, branch: str, title: str, body_file: Path | str) -> list[str]:
        return ["pr", "create", "--repo", self.policy.slug, "--base", self.policy.base, "--head", branch, "--draft",
                "--title", title, "--body-file", str(body_file)]

    # ---- validación --------------------------------------------------------------------------
    def check(self, argv: list[str]) -> str:
        """Devuelve el tipo (`login` | `pr_list` | `pr_create`) o lanza GhBlocked. Es la ÚNICA política."""
        if not argv or any(not isinstance(x, str) or "\x00" in x or "\n" in x or "\r" in x for x in argv):
            raise GhBlocked("argv vacío o con caracteres de control")
        for x in argv:
            if x.split("=", 1)[0] in _FORBIDDEN_FLAGS:
                raise GhBlocked(f"gh: {x} está prohibido (--web, --dry-run, --fill, --body, --editor…)")
        if argv == self.login_argv():
            return "login"
        if argv[0] == "api":
            raise GhBlocked("gh api: solo `gh api user --jq .login`")
        if argv[0] != "pr" or len(argv) < 2:
            raise GhBlocked(f"gh {argv[0] if argv else ''}: subcomando no permitido (solo `api user`, `pr list` y `pr create`)")
        if argv[1] in _FORBIDDEN_PR:
            raise GhBlocked(f"gh pr {argv[1]}: prohibido (el orquestador nunca hace merge ni edita PRs)")
        if argv[1] == "list":
            if len(argv) != 12 or argv[2] != "--repo" or argv[4] != "--head" or argv[6] != "--state" or argv[8] != "--json" or argv[10] != "--limit":
                raise GhBlocked("gh pr list: forma exacta `pr list --repo <slug> --head <orq/rama> --state all --json <campos> --limit 5`")
            self._repo(argv[3])
            self._branch(argv[5])
            if argv[7] != "all" or argv[9] != PR_LIST_FIELDS or argv[11] != PR_LIST_LIMIT:
                raise GhBlocked("gh pr list: --state, --json y --limit no permitidos (solo `all`, los campos fijos y 5)")
            return "pr_list"
        if argv[1] == "create":
            if len(argv) != 13 or argv[2] != "--repo" or argv[4] != "--base" or argv[6] != "--head" or argv[8] != "--draft" \
                    or argv[9] != "--title" or argv[11] != "--body-file":
                raise GhBlocked("gh pr create: forma exacta `pr create --repo <slug> --base <base> --head <orq/rama> --draft --title <t> --body-file <f>`")
            self._repo(argv[3])
            if argv[5] != self.policy.base:
                raise GhBlocked(f"gh pr create: la base debe ser {self.policy.base!r}, no {argv[5]!r}")
            self._branch(argv[7])
            if not argv[10].strip() or argv[10].startswith("-") or len(argv[10]) > 256:
                raise GhBlocked("gh pr create: título vacío, que empieza por '-' o demasiado largo")
            if argv[12] in ("", "-") or not Path(argv[12]).is_absolute():
                raise GhBlocked("gh pr create: --body-file debe ser un archivo (ruta absoluta), no la entrada estándar")
            return "pr_create"
        raise GhBlocked(f"gh pr {argv[1]}: no permitido")

    def _repo(self, slug: str) -> None:
        if slug != self.policy.slug:
            raise GhBlocked(f"gh: --repo debe ser {self.policy.slug!r}, no {slug!r}")

    @staticmethod
    def _branch(b: str) -> None:
        if not is_orq_branch(b):
            raise GhBlocked(f"gh: la rama debe ser orq/*, no {b!r}")

    # ---- ejecución ---------------------------------------------------------------------------
    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in self._src_env.items() if not k.upper().startswith(("GH_", "GITHUB_"))}
        env.update({"GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"})
        if self._token:
            env["GH_TOKEN"] = self._token                      # solo para el proceso gh de la publicación
        return env

    def _executable(self) -> list[str]:
        if self._exe is not None:
            return self._exe
        found = shutil.which("gh")
        if not found:
            raise GhError("no se encontró `gh` en el PATH")
        return [found]

    def run(self, argv: list[str], cwd: Path | str) -> subprocess.CompletedProcess:
        self.check(argv)
        return subprocess.run([*self._executable(), *argv], cwd=cwd, env=self._env(), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=self.timeout)

    # ---- operaciones -------------------------------------------------------------------------
    def login(self, cwd: Path | str) -> str:
        r = self.run(self.login_argv(), cwd)
        if r.returncode != 0 or not r.stdout.strip():
            raise GhError(f"gh no pudo decir la cuenta ({r.returncode}): {r.stderr.strip()[:300]}")
        return r.stdout.strip()

    def pr_list(self, branch: str, cwd: Path | str) -> list[dict]:
        """Los PR de la rama (cualquier estado). Lista VACÍA = no hay ninguno. Un error de gh o una salida que no es una lista de PR de ESA rama
        lanza GhError: nunca se interpreta como «sin PR»."""
        r = self.run(self.pr_list_argv(branch), cwd)
        if r.returncode != 0:
            raise GhError(f"gh pr list falló ({r.returncode}): {r.stderr.strip()[:300]}")
        try:
            data = json.loads(r.stdout)
        except ValueError as e:
            raise GhError(f"gh pr list no devolvió JSON: {r.stdout[:200]!r}") from e
        if not isinstance(data, list) or any(not isinstance(p, dict) for p in data):
            raise GhError(f"gh pr list no devolvió una lista de PR: {r.stdout[:200]!r}")
        for p in data:
            if p.get("headRefName") != branch:
                raise GhError(f"gh pr list devolvió un PR de otra rama: {p.get('headRefName')!r}")
        return data

    def pr_create(self, branch: str, title: str, body_file: Path | str, cwd: Path | str) -> str:
        r = self.run(self.pr_create_argv(branch, title, body_file), cwd)
        if r.returncode != 0:
            raise GhError(f"gh pr create falló ({r.returncode}): {r.stderr.strip()[:300]}")
        urls = [ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith(("https://", "http://"))]
        if not urls:
            raise GhError(f"gh pr create no devolvió la URL del PR: {r.stdout[:200]!r}")
        return urls[-1]
