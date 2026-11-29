"""¿El árbol de `node_modules` instalado corresponde al `package-lock.json`? (criterio bloqueante 12, Etapa 7)

Que el lockfile coincida NO garantiza que `node_modules` coincida. Se compara el lockfile oculto que npm escribe en
`node_modules/.package-lock.json` (lo que npm cree que está instalado) contra `package-lock.json`.
Elegido con evidencia (`scripts/etapa7_nm_check.py`): `npm ls --all` deja pasar con exit 0 paquetes de más, otra `integrity` y la
ausencia del lockfile oculto; esta comparación detecta los cinco casos.

Reglas (todas exigidas):
- debe existir `node_modules/.package-lock.json` (sin él no hay evidencia: no se aprueba);
- todo paquete instalado existe en el lock con el mismo `version`, `resolved`, `integrity` y `link`;
- no hay paquetes instalados que el lock no contenga;
- lo que el lock tiene y no está instalado solo se tolera si es `optional` (binarios de otras plataformas).

Límite conocido: verifica el registro de npm, no el contenido de los archivos (una edición manual dentro de
`node_modules` no se detecta; ningún agente puede escribir allí: rutas protegidas).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

KEYS = ("version", "resolved", "integrity", "link")
MAX_REASONS = 8


@dataclass
class DepsReport:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    locked: int = 0
    installed: int = 0
    optional_missing: int = 0

    def summary(self) -> str:
        return "; ".join(self.reasons) if self.reasons else "node_modules corresponde al lockfile"


def _packages(path: Path, what: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"no se pudo leer {what} ({path}): {e}") from e
    pk = data.get("packages")
    if not isinstance(pk, dict):
        raise ValueError(f"{what} no tiene 'packages' (¿lockfileVersion < 2?)")
    return pk


def check_installed_tree(node_modules: Path, lock_path: Path) -> DepsReport:
    hidden_path = Path(node_modules) / ".package-lock.json"
    if not hidden_path.is_file():
        return DepsReport(False, [f"falta {hidden_path}: no hay evidencia de lo instalado"])
    try:
        lock = _packages(Path(lock_path), "package-lock.json")
        hidden = _packages(hidden_path, "node_modules/.package-lock.json")
    except ValueError as e:
        return DepsReport(False, [str(e)])
    reasons: list[str] = []
    diffs = [(k, f, v.get(f), lock[k].get(f)) for k, v in hidden.items() if k in lock for f in KEYS
             if v.get(f) != lock[k].get(f)]
    extra = [k for k in hidden if k and k not in lock]
    missing = [k for k, w in lock.items() if k and k not in hidden and not w.get("optional")]
    optional_missing = sum(1 for k, w in lock.items() if k and k not in hidden and w.get("optional"))
    for k, f, got, want in diffs[:MAX_REASONS]:
        reasons.append(f"{k}: {f} instalado={got!r} lock={want!r}")
    if len(diffs) > MAX_REASONS:
        reasons.append(f"... {len(diffs) - MAX_REASONS} diferencias más")
    if extra:
        reasons.append(f"{len(extra)} paquetes instalados que el lock no contiene (p. ej. {extra[0]})")
    if missing:
        reasons.append(f"{len(missing)} paquetes del lock sin instalar (p. ej. {missing[0]})")
    return DepsReport(not reasons, reasons, locked=len(lock) - ("" in lock), installed=len(hidden),
                      optional_missing=optional_missing)
