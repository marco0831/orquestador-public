"""Etapa 12 F3b: requisitos del entorno de un stack antes de lanzar comandos o agentes (decisiones 2 y 3 del diseño).

- `requires_maven_local`: rutas bajo `~/.m2/repository` (core-starter). Solo se VERIFICAN; si faltan, se dice qué comando correr.
- `requires_docker`: `docker info` debe responder (las pruebas de integración usan Testcontainers). Solo en modos con pruebas.
Devuelve la lista de problemas (vacía = listo). No escribe nada.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from ..config.stacks import Stack

CORE_STARTER_HINT = ("en involve-sb-core-starter (rama dev): ./gradlew --no-daemon publishToMavenLocal -x test  "
                     "(o gradlew.bat en PowerShell)")


def m2_root(env: dict | None = None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("M2_REPO") or Path.home() / ".m2" / "repository")


def docker_responds(timeout_s: float = 30.0) -> bool:
    exe = shutil.which("docker")
    if not exe:
        return False
    try:
        r = subprocess.run([exe, "info", "--format", "{{.ServerVersion}}"], capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and bool(r.stdout.strip())


def infra_problems(files: list[str], *, which=shutil.which) -> list[str]:
    """Etapa 12 F4: si el plan toca un compose, validarlo exige el CLI de Docker (`docker compose config -q`; no hace falta el daemon)."""
    from .infra_check import is_compose
    composes = [f for f in files if is_compose(f)]
    if composes and not which("docker"):
        return [f"Docker no está instalado o no está en el PATH: hace falta para validar {', '.join(composes)} "
                "(`docker compose config -q`)"]
    return []


def stack_problems(stack: Stack, *, with_tests: bool, m2: Path | None = None, docker=docker_responds) -> list[str]:
    out: list[str] = []
    root = m2 or m2_root()
    missing = [p for p in stack.requires_maven_local if not (root / p).is_dir()]
    if missing:
        out.append(f"faltan en {root}: {', '.join(missing)}. Publícalo {CORE_STARTER_HINT}")
    if with_tests and stack.requires_docker and not docker():
        out.append("Docker no responde (`docker info`): levanta Docker Desktop; las pruebas de integración lo exigen")
    return out
