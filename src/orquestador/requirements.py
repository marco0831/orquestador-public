"""Requerimiento de una tarea: se guarda FUERA de los repos y de los worktrees y se ata a la tarea por su SHA-256.

Lo escribe la persona (`tasks create --requirement-file`), el orquestador lo copia, lo sanea y registra su hash; antes de usarlo
se vuelve a verificar. A los agentes se les entrega enmarcado como DATO (no como instrucciones del sistema).
"""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

from . import paths
from .errors import OrchestratorError
from .memory.sanitize import sanitize_text

# 8000 -> 40000 (2026-11-26): SCRUM-4377 midió 18 045 sin comentarios. El requerimiento va por stdin (sin límite de línea de comandos) y se
# enmarca como DATO; el costo es ~1 token por 4 caracteres en cada agente. Sigue fallando cerrado (nunca se trunca en silencio).
MAX_REQUIREMENT_CHARS = 40_000
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class RequirementError(OrchestratorError):
    pass


def _path(task_id: str, home: Path | None) -> Path:
    if not SAFE_ID.match(task_id) or task_id.endswith("."):
        raise RequirementError(f"id de tarea no válido: {task_id!r}")
    return paths.requirements_dir(home) / f"{task_id}.md"


def requirement_path(task_id: str, home: Path | None = None) -> Path:
    return _path(task_id, home)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_newlines(text: str) -> str:
    """Un salto de linea por salto: CRLF, CR CR LF (doble conversion en Windows/PowerShell) y CR suelto pasan a LF.
    Sin esto, la lectura universal de Python duplicaba los saltos de un archivo con CR CR LF."""
    return re.sub(r"\r+\n|\r", "\n", text)


def store_requirement(task_id: str, text: str, home: Path | None = None) -> str:
    """Copia el requerimiento (saneado: sin caracteres de control ni etiquetas que imiten mensajes del sistema). Nunca sobrescribe.
    Devuelve el SHA-256 del texto GUARDADO."""
    text = normalize_newlines(text or "")
    if not text.strip():
        raise RequirementError("el requerimiento está vacío")
    if len(text) > MAX_REQUIREMENT_CHARS:
        raise RequirementError(f"el requerimiento excede {MAX_REQUIREMENT_CHARS} caracteres ({len(text)}); resúmelo")
    clean, _ = sanitize_text(text, MAX_REQUIREMENT_CHARS, {})
    target = _path(task_id, home)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(clean)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.link(tmp, target)                      # falla si ya existe: nunca se sobrescribe un requerimiento
        except FileExistsError as e:
            raise RequirementError(f"ya existe un requerimiento para la tarea {task_id}") from e
    finally:
        tmp.unlink(missing_ok=True)
    return sha256_text(clean)


def load_requirement(task_id: str, expected_sha256: str | None, home: Path | None = None) -> str:
    """Lee el requerimiento y verifica que sigue siendo el registrado al crear la tarea."""
    p = _path(task_id, home)
    if not p.is_file():
        raise RequirementError(f"no existe el requerimiento de la tarea {task_id} ({p})")
    text = p.read_text(encoding="utf-8")
    if expected_sha256 is None or sha256_text(text) != expected_sha256:
        raise RequirementError(f"el requerimiento de {task_id} cambió desde que se creó la tarea (hash distinto); se detiene")
    return text
