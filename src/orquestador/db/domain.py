"""SQLite de dominio: conexión y creación idempotente del esquema."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from ..errors import OrchestratorError

if TYPE_CHECKING:
    from ..runner.spec import LaunchSpec
    from ..runner.stream import StreamResult

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


SCHEMA_VERSION = 9
EXPLICIT_SCRIPT = "scripts/etapa12_migrate_v9.py"      # v8 y v9 son explícitas: ningún comando de `orq` migra la base real por su cuenta

# v1 -> v2: gates admite 'HUMAN-INTERVENTION' (límite de reintentos).
MIGRATION_2 = """
PRAGMA foreign_keys=OFF;
CREATE TABLE gates_new (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  gate          TEXT NOT NULL CHECK (gate IN ('GATE-PLAN','GATE-RELEASE','HUMAN-INTERVENTION')),
  plan_hash     TEXT,
  status        TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
  requested_at  TEXT NOT NULL,
  decided_at    TEXT,
  decided_by    TEXT
);
INSERT INTO gates_new SELECT id, task_id, gate, plan_hash, status, requested_at, decided_at,
  decided_by FROM gates;
DROP TABLE gates;
ALTER TABLE gates_new RENAME TO gates;
CREATE INDEX idx_gates_task ON gates(task_id);
UPDATE schema_version SET version = 2;
PRAGMA foreign_keys=ON;
"""
MIGRATIONS = {2: MIGRATION_2}      # v3 es transaccional y verificada: ver db/migrations.py


def init_db(path: Path | str, *, migrate_v8: bool = False, migrate_v9: bool = False) -> sqlite3.Connection:
    """Crea el esquema si no existe y aplica migraciones pendientes. Idempotente.

    Si hay que migrar una base existente, primero se hace un respaldo verificado en `<dir>/backup/`.
    La migración a v8 (Etapa 10a.3) NO se aplica sola: solo con `migrate_v8=True`, desde `scripts/etapa10a3_migrate_v8.py`. Sin ese
    parámetro, una base que no está en v8 se rechaza ANTES de respaldar o migrar nada.
    Etapa 12 F3a: igual para v9 (`migrate_v9=True`, desde `scripts/etapa12_migrate_v9.py`). Cualquiera de los dos parámetros lleva la base
    hasta SCHEMA_VERSION aplicando en orden los pasos explícitos pendientes.
    """
    from .migrations import (backup_db, migrate_to_v3, migrate_to_v4, migrate_to_v5, migrate_to_v6, migrate_to_v7, migrate_to_v8,
                             migrate_to_v9)
    conn = connect(path)
    try:
        has = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
        ).fetchone()
        if not has:
            conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
            conn.commit()
        else:
            version = schema_version(conn)
            target = SCHEMA_VERSION if (migrate_v8 or migrate_v9) else min(SCHEMA_VERSION, 7)
            if version < target and str(path) != ":memory:":
                backup_db(conn, Path(path), version)
            while version < target:
                version += 1
                if version in MIGRATIONS:
                    conn.executescript(MIGRATIONS[version])
                    conn.commit()
                elif version == 3:
                    migrate_to_v3(conn)
                elif version == 4:
                    migrate_to_v4(conn)
                elif version == 5:
                    migrate_to_v5(conn)
                elif version == 6:
                    migrate_to_v6(conn)
                elif version == 7:
                    migrate_to_v7(conn)
                elif version == 8:
                    migrate_to_v8(conn)
                else:
                    migrate_to_v9(conn)
            if version != SCHEMA_VERSION:
                raise OrchestratorError(
                    f"la base está en el esquema v{version} y el código exige v{SCHEMA_VERSION}: la migración a v{SCHEMA_VERSION} es "
                    f"explícita ({EXPLICIT_SCRIPT}), no la hace este comando")
    except BaseException:
        conn.close()          # una migración fallida no deja la base bloqueada (Windows)
        raise
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT version FROM schema_version").fetchone()[0]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


ANCHOR_STATUS = "cancelled"


def ensure_task(conn: sqlite3.Connection, task_id: str, repo_short: str = "n/a") -> None:
    """Crea la fila de la tarea si no existe (FK de runs). No toca una existente.

    Es una fila ANCLA (no una tarea real: la usan los runs sueltos, p. ej. sondas y experimentos), así que nace en un estado que el scheduler
    NUNCA retoma: `cancelled`. Con `running` (el estado anterior) cada fila quedaba como tarea «stale» y un `run` sin `--tasks` la lanzaba como
    RECOVER. `cancelled` es terminal (`TERMINAL_BAD`): no se ejecuta, `--real` la rechaza, sus bloqueos se liberan y no satisface dependencias
    (`done` sí lo haría: una tarea que depende de un ancla arrancaría como si hubiera terminado bien)."""
    now = _now()
    conn.execute(
        "INSERT OR IGNORE INTO tasks (id, repo_short, title, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)", (task_id, repo_short, task_id, ANCHOR_STATUS, now, now))
    conn.commit()


def start_run(conn: sqlite3.Connection, run_id: str, spec: "LaunchSpec", attempt: int,
              log_path: str) -> None:
    conn.execute(
        "INSERT INTO runs (id, task_id, agent_name, model_alias, effort, session_id, attempt, "
        "status, started_at, log_path) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)",
        (run_id, spec.task_id, spec.agent_name, spec.model_alias, spec.effort, spec.session_id,
         attempt, _now(), log_path))
    conn.commit()


def set_run_pid(conn: sqlite3.Connection, run_id: str, pid: int, pid_started: int | None) -> None:
    """Registra el proceso `claude` del run (para matar un huérfano si el orquestador cae)."""
    conn.execute("UPDATE runs SET pid=?, pid_started=? WHERE id=?", (pid, pid_started, run_id))
    conn.commit()


def finish_run(conn: sqlite3.Connection, run_id: str, status: str, exit_code: int | None,
               result: "StreamResult") -> None:
    conn.execute(
        "UPDATE runs SET status=?, exit_code=?, finished_at=?, model_id=? WHERE id=?",
        (status, exit_code, _now(), result.init_model_id, run_id))
    for c in result.model_usage:
        conn.execute(
            "INSERT INTO costs (run_id, model_id, cost_usd, input_tokens, output_tokens, "
            "cache_read_tokens, cache_creation_tokens) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, c.model_id, c.cost_usd, c.input_tokens, c.output_tokens,
             c.cache_read_tokens, c.cache_creation_tokens))
    conn.commit()
