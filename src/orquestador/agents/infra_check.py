"""Etapa 12 F4: validación ESTÁTICA de los archivos de infraestructura que toca una tarea (los escribe solo el agente devops).

- compose (`docker-compose*.yml`, `compose*.yml`): `docker compose -f <archivo> config -q` (argv sin shell, como `build.stack_argv`).
- workflows de GitHub y `amplify.yml`: deben ser YAML válido (un mapeo).
- Dockerfile: la primera instrucción (sin comentarios ni líneas vacías) debe ser `FROM` o `ARG`.
Nunca `up`, `build`, `push` ni `run`: solo `config -q`, que no arranca nada. Docker ausente es un problema de PREFLIGHT
(`preflight.infra_problems`), no una validación fallida.
"""
from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ..plan_owners import _norm, is_infra

COMPOSE_TIMEOUT_S = 60.0
FORBIDDEN_DOCKER_VERBS = frozenset({"up", "build", "push", "run", "start", "create", "pull"})


def is_compose(path: str) -> bool:
    name = _norm(path).rsplit("/", 1)[-1]
    return any(fnmatch.fnmatchcase(name, p) for p in ("docker-compose*.yml", "docker-compose*.yaml", "compose*.yml", "compose*.yaml"))


def is_workflow_yaml(path: str) -> bool:
    p = _norm(path)
    return p == "amplify.yml" or (p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml")))


def is_dockerfile(path: str) -> bool:
    return _norm(path).rsplit("/", 1)[-1].startswith("Dockerfile")


def compose_argv(docker: str, file: str) -> list[str]:
    argv = [docker, "compose", "-f", file, "config", "-q"]
    assert not FORBIDDEN_DOCKER_VERBS & set(argv), argv                  # defensa: este módulo jamás levanta ni publica nada
    return argv


def dockerfile_problem(text: str) -> str | None:
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        word = re.split(r"\s+", line, maxsplit=1)[0].upper()
        return None if word in ("FROM", "ARG") else f"la primera instrucción es {word!r}; debe ser FROM o ARG"
    return "está vacío: debe empezar con FROM o ARG"


def yaml_problem(text: str) -> str | None:
    try:
        import yaml                                                      # PyYAML: llega como dependencia transitiva [S: no declarada]
    except ImportError:
        return "no se puede validar: PyYAML no está disponible"
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return f"YAML inválido: {str(e).splitlines()[0] if str(e) else e}"
    return None if isinstance(data, dict) else "YAML válido pero no es un mapeo (se espera un objeto en la raíz)"


@dataclass
class InfraResult:
    ok: bool = True
    checked: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def asdict(self) -> dict:
        return {"ok": self.ok, "checked": list(self.checked), "problems": list(self.problems)}

    def summary(self) -> str:
        if not self.checked:
            return "infraestructura: nada que validar"
        return ("infraestructura válida: " + ", ".join(self.checked)) if self.ok else \
            "infraestructura INVÁLIDA: " + " | ".join(self.problems)


def check_infra(worktree: Path, files: list[str], *, run=subprocess.run, which=shutil.which) -> InfraResult:
    """Valida los archivos de infraestructura de `files` que existen en el worktree (los borrados no se validan)."""
    res = InfraResult()
    for rel in sorted({_norm(f) for f in files if is_infra(f)}):
        path = Path(worktree) / rel
        if not path.is_file():
            continue
        problem: str | None = None
        if is_compose(rel):
            docker = which("docker")
            if not docker:
                problem = "Docker no está instalado o no está en el PATH (preflight): no se puede validar el compose"
            else:
                try:
                    r = run(compose_argv(docker, rel), cwd=str(worktree), capture_output=True, text=True, timeout=COMPOSE_TIMEOUT_S)
                    if r.returncode != 0:
                        msg = (r.stderr or r.stdout or "").strip().splitlines()
                        problem = f"`docker compose config -q` falló (exit {r.returncode}): {msg[-1] if msg else 'sin salida'}"
                except (OSError, subprocess.TimeoutExpired) as e:
                    problem = f"no se pudo ejecutar `docker compose config -q`: {e}"
        elif is_workflow_yaml(rel):
            problem = yaml_problem(path.read_text(encoding="utf-8", errors="replace"))
        elif is_dockerfile(rel):
            problem = dockerfile_problem(path.read_text(encoding="utf-8", errors="replace"))
        else:
            continue                                                     # otra infraestructura (k8s, helm, scripts): sin chequeo propio
        res.checked.append(rel)
        if problem:
            res.ok = False
            res.problems.append(f"{rel}: {problem}")
    return res
