"""Conexión de SOLO LECTURA a `domain.sqlite` para la TUI (10a.1).

No usa `db.domain.connect()` ni `init_db()`: los dos escriben (`PRAGMA journal_mode=WAL`, migraciones con respaldo). Aquí la base se abre
con `mode=ro` y `query_only`. Si no existe, falla SIN crearla; si el esquema no es el actual, pide `orq init-db` fuera de la TUI.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from ..db.domain import SCHEMA_VERSION, schema_version
from ..errors import OrchestratorError


def open_readonly(path: Path | str) -> sqlite3.Connection:
    p = Path(path)
    if not p.is_file():
        raise OrchestratorError(f"no existe la base {p}: la TUI no la crea")
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    version = schema_version(conn)
    if version != SCHEMA_VERSION:
        conn.close()
        raise OrchestratorError(f"la base está en el esquema v{version} y la TUI exige v{SCHEMA_VERSION}: la migración es explícita (scripts/etapa12_migrate_v9.py), no la hace la TUI")
    return conn
