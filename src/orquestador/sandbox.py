"""Sandbox ÚNICO por operación (Etapa 9 / paso 1 de la autonomía).

`run --real`, `gate show|approve|reject` y `wt retire` usan cada uno una subcarpeta propia (`mkdtemp`) dentro de `<tmp>/sandbox`, borrada SIEMPRE en un
`finally`. Así dos operaciones simultáneas (p. ej. un `gate show` mientras corre `run --real`) no comparten carpeta: ni se pisan los índices temporales
del árbol hipotético del release_hash ni los repos temporales de verificación del retiro, y un cuelgue de una no deja basura que la otra tropiece.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import paths

KIND = re.compile(r"[a-z][a-z0-9-]{0,15}")


def sandbox_base(home: Path | None = None) -> Path:
    return paths.tmp_dir(home) / "sandbox"


def rmtree_force(p: Path) -> None:
    """Borra aunque `.git/objects` sea de solo lectura (Windows). Lo que no se pueda borrar queda para el siguiente arranque, pero no tumba la operación."""
    def onexc(func, path, exc):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            pass
    shutil.rmtree(p, onexc=onexc)


@contextmanager
def operation_sandbox(kind: str, home: Path | None = None) -> Iterator[Path]:
    """Una carpeta única `<tmp>/sandbox/<kind>-<aleatorio>` para ESTA operación; se borra en un `finally` (también si la operación falla)."""
    if not KIND.fullmatch(kind):
        raise ValueError(f"tipo de operación no válido para un sandbox: {kind!r}")
    base = sandbox_base(home)
    base.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(prefix=f"{kind}-", dir=base))
    try:
        yield d
    finally:
        rmtree_force(d)
