"""`orq doctor` / `orq init`: verifica el entorno (Python, claude, Node>=24/npm, Docker, git) y crea la base vacía si no existe.

No instala nada: solo consulta versiones y, si falta `domain.sqlite`, la crea en SCHEMA_VERSION. Una base existente NO se toca
(las migraciones siguen siendo explícitas: `init-db` y los scripts de migración).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MIN_PYTHON = (3, 13)
MIN_NODE = 24


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    required: bool = True


Runner = Callable[[list[str]], "str | None"]


def _run(cmd: list[str]) -> str | None:
    """Salida de `cmd` (stdout+stderr) o None si no existe / falla. En Windows resuelve .cmd/.exe con shutil.which."""
    exe = shutil.which(cmd[0])
    if not exe:
        return None
    try:
        r = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return (r.stdout or r.stderr).strip() if r.returncode == 0 else None


def _version(text: str | None) -> tuple[int, ...] | None:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(x) for x in m.groups() if x is not None) if m else None


def _tool(name: str, cmd: list[str], run: Runner, required: bool = True, min_major: int | None = None) -> Check:
    out = run(cmd)
    if out is None:
        return Check(name, False, "no encontrado en PATH", required)
    v = _version(out)
    if min_major is not None and (v is None or v[0] < min_major):
        return Check(name, False, f"{out.splitlines()[0]} (se exige >= {min_major})", required)
    return Check(name, True, out.splitlines()[0], required)


def run_checks(run: Runner = _run, py: tuple[int, ...] = tuple(sys.version_info[:3])) -> list[Check]:
    checks = [Check("python", py[:2] >= MIN_PYTHON, ".".join(map(str, py)) + f" (se exige >= {'.'.join(map(str, MIN_PYTHON))})")]
    checks.append(_tool("git", ["git", "--version"], run))
    checks.append(_tool("claude", ["claude", "--version"], run))
    checks.append(_tool("node", ["node", "--version"], run, min_major=MIN_NODE))
    checks.append(_tool("npm", ["npm", "--version"], run))
    checks.append(_tool("docker", ["docker", "--version"], run, required=False))   # solo lo usan backends/e2e
    checks.append(python_deps_check())
    return checks


# paquete pip -> módulo que se importa
PY_DEPS = {"langgraph": "langgraph", "langgraph-checkpoint-sqlite": "langgraph.checkpoint.sqlite", "pydantic": "pydantic",
           "rich": "rich", "textual": "textual", "PyYAML": "yaml"}
INSTALL_HINT = ("instálalas en el venv: `python -m pip install --only-binary=:all: -r requirements.lock` "
                "y `python -m pip install -e . --no-deps`")


def _import(module: str) -> None:
    import importlib
    importlib.import_module(module)


def python_deps_check(importer: Callable[[str], None] = _import) -> Check:
    """¿Importan las dependencias Python? Falla con la lista de las que faltan y cómo instalarlas."""
    missing = []
    for pkg, module in PY_DEPS.items():
        try:
            importer(module)
        except Exception:  # noqa: BLE001 - ImportError u otro fallo al importar: cuenta como ausente
            missing.append(pkg)
    if missing:
        return Check("dependencias Python", False, f"faltan {', '.join(missing)}; {INSTALL_HINT}")
    return Check("dependencias Python", True, ", ".join(PY_DEPS))


def ensure_db(db_path: Path) -> Check:
    """Crea la base vacía en SCHEMA_VERSION si no existe; si existe, solo informa su versión (no migra)."""
    from .db.domain import SCHEMA_VERSION, connect, init_db, schema_version
    db_path = Path(db_path)
    if db_path.exists():
        conn = connect(db_path)
        try:
            v = schema_version(conn)
        except Exception as e:  # noqa: BLE001 - base ilegible: se informa, no se toca
            return Check("base", False, f"{db_path}: no se pudo leer el esquema ({e})")
        finally:
            conn.close()
        ok = v == SCHEMA_VERSION
        return Check("base", ok, f"{db_path} (esquema v{v}" + ("" if ok else f"; el código exige v{SCHEMA_VERSION}: migración explícita") + ")")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = init_db(db_path)
    try:
        return Check("base", True, f"{db_path} creada (esquema v{schema_version(conn)})")
    finally:
        conn.close()


def doctor(db_path: Path, run: Runner = _run) -> tuple[bool, list[Check]]:
    checks = run_checks(run)
    checks.append(ensure_db(db_path))
    return all(c.ok for c in checks if c.required), checks
