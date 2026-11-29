"""Repos Git temporales para las pruebas (nunca se tocan los repos reales)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

from orquestador.git.guard import GitGuard, GitPolicy

IDENT = ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false",
         "-c", "core.autocrlf=false", "-c", "init.defaultBranch=dev"]


PKG_ENTRY = {"version": "1.0.0", "resolved": "https://registry.npmjs.org/paquete/-/paquete-1.0.0.tgz",
             "integrity": "sha512-AAAA"}
LOCK = {"name": "x", "lockfileVersion": 3, "packages": {"": {"name": "x"}, "node_modules/paquete": PKG_ENTRY}}
LOCK_TEXT = json.dumps(LOCK, indent=1) + "\n"
HIDDEN_LOCK_TEXT = json.dumps({"name": "x", "lockfileVersion": 3, "packages": {"node_modules/paquete": PKG_ENTRY}})


def install_fake_node_modules(repo: Path, hidden: str = HIDDEN_LOCK_TEXT) -> Path:
    """node_modules de prueba con su lockfile oculto (lo que npm escribe) coherente con el package-lock.json."""
    nm = repo / "node_modules"
    (nm / "paquete").mkdir(parents=True, exist_ok=True)
    (nm / "paquete" / "index.js").write_text("module.exports = 1;")
    if hidden:
        (nm / ".package-lock.json").write_text(hidden)
    return nm


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    r = subprocess.run(["git", *IDENT, *args], cwd=cwd, env=env, capture_output=True, text=True,
                       encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"git {args} falló: {r.stderr}")
    return r.stdout


_TEMPLATE: tempfile.TemporaryDirectory | None = None
_TEMPLATE_DIRS = ("origin.git", "gitlab.git", "microfronts", "_wt", "otro")


def _build_template(root: Path) -> None:
    """Construye UNA vez por proceso el entorno git completo (origin y gitlab bare, microfronts con su .git propio y vacío, repoA clonado con su
    commit inicial en `dev`, `_wt` y un repo no autorizado). Es exactamente lo que `make_env` hacía en cada llamada (~15 procesos git, ~1,5 s)."""
    origin, gitlab = root / "origin.git", root / "gitlab.git"
    for b in (origin, gitlab):
        git(root, "init", "--bare", str(b))
    micro = root / "microfronts"
    micro.mkdir()
    git(micro, "init")                                   # .git propio y vacío, como en la realidad
    repo = micro / "repoA"
    git(micro, "clone", str(origin), str(repo))
    (repo / "src").mkdir()
    (repo / "src" / "a.ts").write_text("export const a = 1;\n")
    (repo / "package.json").write_text('{"name": "x", "scripts": {"test": "echo ok"}}\n')
    (repo / "package-lock.json").write_text(LOCK_TEXT)
    (repo / "AGENTS.md").write_text("# Reglas\n- usar signals\n")
    (repo / ".gitignore").write_text("node_modules/\ndist/\n")
    git(repo, "checkout", "-b", "dev")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "inicial")
    git(repo, "push", "-u", "origin", "dev")
    git(repo, "remote", "add", "gitlab", str(gitlab))
    (root / "_wt").mkdir()
    git(root, "init", str(root / "otro"))                # repo NO autorizado


def cleanup_template() -> None:
    """Borra la plantilla (el ejecutor la llama al terminar un proceso; si no, el finalizador de TemporaryDirectory la borra al salir del intérprete)."""
    global _TEMPLATE
    if _TEMPLATE is not None:
        _TEMPLATE.cleanup()
        _TEMPLATE = None


def _template_root() -> Path:
    global _TEMPLATE
    if _TEMPLATE is None:
        _TEMPLATE = tempfile.TemporaryDirectory(prefix="orq-tpl-")
        _build_template(Path(_TEMPLATE.name))
    return Path(_TEMPLATE.name)


def _path_forms(p: Path) -> list[str]:
    raw = str(p)
    return [raw.replace("\\", "\\\\"), raw, raw.replace("\\", "/")]          # como las escribe `.git/config` (escapada), tal cual y con `/`


def _rebase_config(config: Path, old: Path, new: Path) -> None:
    """Las rutas ABSOLUTAS de los remotos de repoA (origin y gitlab) apuntan a la plantilla: se reescriben a las del entorno nuevo."""
    text = config.read_text(encoding="utf-8")
    for o, n in zip(_path_forms(old), _path_forms(new)):
        text = text.replace(o, n)
    config.write_text(text, encoding="utf-8", newline="\n")


def make_env():
    """Entorno git temporal. Se copia de una PLANTILLA construida una vez por proceso (mismo contenido y mismas garantías, sin ~15 procesos git por
    prueba); las rutas absolutas de los remotos se reescriben. Cada llamada devuelve un entorno propio e independiente."""
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    tpl = _template_root()
    for name in _TEMPLATE_DIRS:
        shutil.copytree(tpl / name, root / name, symlinks=True)
    _rebase_config(root / "microfronts" / "repoA" / ".git" / "config", tpl, root)
    origin, gitlab = root / "origin.git", root / "gitlab.git"
    micro = root / "microfronts"
    repo = micro / "repoA"
    wt_root = root / "_wt"
    other = root / "otro"
    policy = GitPolicy(writable_repos=[repo], worktrees_root=wt_root, forbidden_roots=[micro])
    return SimpleNamespace(tmp=tmp, root=root, micro=micro, repo=repo, origin=origin, gitlab=gitlab,
                           wt_root=wt_root, other=other, policy=policy, guard=GitGuard(policy))
