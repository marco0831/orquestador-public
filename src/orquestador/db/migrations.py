"""Migración v2 -> v3 de domain.sqlite, con respaldo previo y verificación de integridad de datos.

v3: `runs.status` admite 'interrupted'; `runs.pid`/`runs.pid_started`; `tasks.status` admite 'waiting_lock';
tablas `file_locks` y `lock_waits` (FileLockManager).

Seguridad de la migración (la base real contiene el historial de costos y gates):
1. respaldo con la API de backup de SQLite (verifica `integrity_check` y conteos) ANTES de tocar nada;
2. toda la reconstrucción de tablas ocurre en UNA transacción: si algo falla, `ROLLBACK` y la base queda como estaba;
3. antes del `COMMIT` se comparan conteos y el digest de las filas (columnas v2) contra los de antes, y
   `PRAGMA foreign_key_check` debe ser vacío.
"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

from ..errors import OrchestratorError


class MigrationError(OrchestratorError):
    pass


# Columnas de la v2 (las que deben conservarse idénticas).
V2_COLUMNS = {
    "tasks": ("id", "repo_short", "title", "jira_key", "priority", "status", "branch", "worktree_path",
              "created_at", "updated_at"),
    "task_dependencies": ("task_id", "depends_on_task_id"),
    "runs": ("id", "task_id", "agent_name", "model_alias", "effort", "model_id", "session_id", "attempt",
             "status", "exit_code", "started_at", "finished_at", "log_path"),
    "costs": ("id", "run_id", "model_id", "cost_usd", "input_tokens", "output_tokens", "cache_read_tokens",
              "cache_creation_tokens"),
    "gates": ("id", "task_id", "gate", "plan_hash", "status", "requested_at", "decided_at", "decided_by"),
}

_TASKS = """CREATE TABLE tasks_new (
  id            TEXT PRIMARY KEY,
  repo_short    TEXT NOT NULL,
  title         TEXT NOT NULL,
  jira_key      TEXT,
  priority      INTEGER NOT NULL DEFAULT 0,
  status        TEXT NOT NULL CHECK (status IN
                ('pending','running','waiting_gate','waiting_lock','blocked','failed','done','cancelled')),
  branch        TEXT,
  worktree_path TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
)"""
_RUNS = """CREATE TABLE runs_new (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  agent_name    TEXT NOT NULL,
  model_alias   TEXT NOT NULL CHECK (model_alias IN ('haiku','sonnet','opus')),
  effort        TEXT NOT NULL CHECK (effort IN ('low','medium')),
  model_id      TEXT,
  session_id    TEXT,
  attempt       INTEGER NOT NULL DEFAULT 1,
  status        TEXT NOT NULL CHECK (status IN
                ('running','ok','error','timeout','cancelled','denied','interrupted')),
  exit_code     INTEGER,
  started_at    TEXT NOT NULL,
  finished_at   TEXT,
  log_path      TEXT,
  pid           INTEGER,
  pid_started   INTEGER
)"""
_NEW_TABLES = [
    """CREATE TABLE file_locks (
  repo_short  TEXT NOT NULL,
  path_norm   TEXT NOT NULL,
  path        TEXT NOT NULL,
  task_id     TEXT NOT NULL REFERENCES tasks(id),
  acquired_at TEXT NOT NULL,
  PRIMARY KEY (repo_short, path_norm)
)""",
    """CREATE TABLE lock_waits (
  task_id     TEXT PRIMARY KEY REFERENCES tasks(id),
  repo_short  TEXT NOT NULL,
  files_json  TEXT NOT NULL,
  since       TEXT NOT NULL,
  holders     TEXT NOT NULL DEFAULT ''
)""",
    "CREATE INDEX idx_locks_task ON file_locks(task_id)",
]


def snapshot(conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """Conteo y digest SHA-256 de las filas (solo columnas v2, ordenadas) de cada tabla de la v2."""
    out: dict[str, tuple[int, str]] = {}
    for table, cols in V2_COLUMNS.items():
        order = "task_id, depends_on_task_id" if table == "task_dependencies" else "id"
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM {table} ORDER BY {order}").fetchall()
        h = hashlib.sha256()
        for r in rows:
            h.update(repr(tuple(r)).encode("utf-8"))
        out[table] = (len(rows), h.hexdigest())
    return out


def backup_db(conn: sqlite3.Connection, path: Path, version: int) -> Path:
    """Copia consistente de la base (API de backup) en `<dir>/backup/`, verificada antes de migrar."""
    bdir = Path(path).parent / "backup"
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    dest = bdir / f"{Path(path).stem}.v{version}.{stamp}.sqlite"
    n = 1
    while dest.exists():
        dest = bdir / f"{Path(path).stem}.v{version}.{stamp}-{n}.sqlite"
        n += 1
    conn.commit()
    dst = sqlite3.connect(dest)
    try:
        conn.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise MigrationError(f"el respaldo {dest} no pasa integrity_check: {ok}")
        if snapshot(dst) != snapshot(conn):
            raise MigrationError(f"el respaldo {dest} no coincide con la base: se aborta la migración")
    except Exception:
        dst.close()
        dest.unlink(missing_ok=True)
        raise
    dst.close()
    return dest


def migrate_to_v3(conn: sqlite3.Connection) -> None:
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")                       # fuera de transacción (si no, no tiene efecto)
    before = snapshot(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(_TASKS)
        conn.execute(f"INSERT INTO tasks_new ({', '.join(V2_COLUMNS['tasks'])}) "
                     f"SELECT {', '.join(V2_COLUMNS['tasks'])} FROM tasks")
        conn.execute("DROP TABLE tasks")
        conn.execute("ALTER TABLE tasks_new RENAME TO tasks")
        conn.execute(_RUNS)
        conn.execute(f"INSERT INTO runs_new ({', '.join(V2_COLUMNS['runs'])}) "
                     f"SELECT {', '.join(V2_COLUMNS['runs'])} FROM runs")
        conn.execute("DROP TABLE runs")
        conn.execute("ALTER TABLE runs_new RENAME TO runs")
        conn.execute("CREATE INDEX idx_runs_task ON runs(task_id)")
        for stmt in _NEW_TABLES:
            conn.execute(stmt)
        conn.execute("UPDATE schema_version SET version = 3")
        after = snapshot(conn)
        if after != before:
            changed = [t for t in before if before[t] != after[t]]
            raise MigrationError(f"la migración alteraría datos de: {', '.join(changed)}; se revierte")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise MigrationError(f"foreign_key_check no está vacío tras migrar: {bad[:3]}; se revierte")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


_JOURNAL = [
    """CREATE TABLE node_journal (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  node          TEXT NOT NULL,
  attempt       INTEGER NOT NULL,
  event         TEXT NOT NULL CHECK (event IN ('node_start','node_end')),
  status        TEXT CHECK (status IN ('ok','error')),
  checkpoint_id TEXT NOT NULL,
  start_id      INTEGER,
  head          TEXT NOT NULL,
  state_hash    TEXT NOT NULL,
  at            TEXT NOT NULL
)""",
    "CREATE INDEX idx_journal_task_node ON node_journal(task_id, node)",
]


def migrate_to_v4(conn: sqlite3.Connection) -> None:
    """v3 -> v4: tabla `node_journal`. Solo AÑADE una tabla: las demás no se tocan (se verifica igualmente)."""
    conn.commit()
    before = snapshot(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in _JOURNAL:
            conn.execute(stmt)
        conn.execute("UPDATE schema_version SET version = 4")
        if snapshot(conn) != before:
            raise MigrationError("la migración v4 alteraría datos existentes; se revierte")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


_V5_TASKS = [
    "ALTER TABLE tasks ADD COLUMN mode TEXT NOT NULL DEFAULT 'full' CHECK (mode IN ('analysis','experiment','full'))",
    "ALTER TABLE tasks ADD COLUMN max_usd REAL CHECK (max_usd IS NULL OR max_usd > 0)",
    "ALTER TABLE tasks ADD COLUMN requirement_sha256 TEXT",
]
_V5_GATES = [
    """CREATE TABLE gates_new (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id       TEXT NOT NULL REFERENCES tasks(id),
  gate          TEXT NOT NULL CHECK (gate IN ('GATE-PLAN','GATE-CIERRE','GATE-RELEASE','HUMAN-INTERVENTION')),
  plan_hash     TEXT,
  status        TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
  requested_at  TEXT NOT NULL,
  decided_at    TEXT,
  decided_by    TEXT
)""",
    "INSERT INTO gates_new SELECT id, task_id, gate, plan_hash, status, requested_at, decided_at, decided_by FROM gates",
    "DROP TABLE gates",
    "ALTER TABLE gates_new RENAME TO gates",
    "CREATE INDEX idx_gates_task ON gates(task_id)",
]


def migrate_to_v5(conn: sqlite3.Connection) -> None:
    """v4 -> v5: `tasks.mode`, `tasks.max_usd`, `tasks.requirement_sha256` y el gate GATE-CIERRE (reconstruye `gates`).
    Conserva todas las filas (se verifica con conteos y digest antes del COMMIT)."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    before = snapshot(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in _V5_TASKS + _V5_GATES:
            conn.execute(stmt)
        conn.execute("UPDATE schema_version SET version = 5")
        after = snapshot(conn)
        if after != before:
            changed = [t for t in before if before[t] != after[t]]
            raise MigrationError(f"la migración v5 alteraría datos de: {', '.join(changed)}; se revierte")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise MigrationError(f"foreign_key_check no está vacío tras migrar a v5: {bad[:3]}; se revierte")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


_V6_TASKS = """CREATE TABLE tasks_new (
  id            TEXT PRIMARY KEY,
  repo_short    TEXT NOT NULL,
  title         TEXT NOT NULL,
  jira_key      TEXT,
  priority      INTEGER NOT NULL DEFAULT 0,
  status        TEXT NOT NULL CHECK (status IN
                ('pending','running','waiting_gate','waiting_lock','blocked','failed','done','cancelled')),
  branch        TEXT,
  worktree_path TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  mode          TEXT NOT NULL DEFAULT 'full' CHECK (mode IN ('analysis','experiment','verify','full')),
  max_usd       REAL CHECK (max_usd IS NULL OR max_usd > 0),
  requirement_sha256 TEXT
)"""
_V6_EXTRA = ("id", "mode", "max_usd", "requirement_sha256")


def _extra_digest(conn: sqlite3.Connection) -> str:
    h = hashlib.sha256()
    for r in conn.execute(f"SELECT {', '.join(_V6_EXTRA)} FROM tasks ORDER BY id"):
        h.update(repr(tuple(r)).encode("utf-8"))
    return h.hexdigest()


def migrate_to_v6(conn: sqlite3.Connection) -> None:
    """v5 -> v6: `tasks.mode` admite 'verify' (SQLite no altera un CHECK: se reconstruye `tasks`). Conserva todas las filas y las
    columnas v5 (modo, tope, hash del requerimiento); se verifica con conteos y digests antes del COMMIT."""
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    before, extra = snapshot(conn), _extra_digest(conn)
    cols = ", ".join(V2_COLUMNS["tasks"] + ("mode", "max_usd", "requirement_sha256"))
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(_V6_TASKS)
        conn.execute(f"INSERT INTO tasks_new ({cols}) SELECT {cols} FROM tasks")
        conn.execute("DROP TABLE tasks")
        conn.execute("ALTER TABLE tasks_new RENAME TO tasks")
        conn.execute("UPDATE schema_version SET version = 6")
        after = snapshot(conn)
        if after != before or _extra_digest(conn) != extra:
            changed = [t for t in before if before[t] != after[t]] or ["tasks (modo, tope o hash)"]
            raise MigrationError(f"la migración v6 alteraría datos de: {', '.join(changed)}; se revierte")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise MigrationError(f"foreign_key_check no está vacío tras migrar a v6: {bad[:3]}; se revierte")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


_V7 = [
    """CREATE TABLE gate_evidence (
  gate_id    INTEGER PRIMARY KEY REFERENCES gates(id),
  path       TEXT NOT NULL,
  sha256     TEXT NOT NULL CHECK (length(sha256) = 64),
  bytes      INTEGER NOT NULL CHECK (bytes >= 0),
  created_at TEXT NOT NULL
)""",
    """CREATE TRIGGER gate_evidence_no_update BEFORE UPDATE ON gate_evidence
BEGIN SELECT RAISE(ABORT, 'gate_evidence es inmutable: no se actualiza'); END""",
    """CREATE TRIGGER gate_evidence_no_delete BEFORE DELETE ON gate_evidence
BEGIN SELECT RAISE(ABORT, 'gate_evidence es inmutable: no se borra'); END""",
]


def migrate_to_v7(conn: sqlite3.Connection) -> None:
    """v6 -> v7: tabla `gate_evidence` (hash del snapshot inmutable de la evidencia de cada gate) y sus dos triggers. Solo AÑADE: ninguna
    tabla existente se toca (se verifica con conteos y digest antes del COMMIT). Los gates anteriores no tienen fila: `gate show` lo dice."""
    conn.commit()
    before = snapshot(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in _V7:
            conn.execute(stmt)
        conn.execute("UPDATE schema_version SET version = 7")
        if snapshot(conn) != before:
            raise MigrationError("la migración v7 alteraría datos existentes; se revierte")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise MigrationError(f"foreign_key_check no está vacío tras migrar a v7: {bad[:3]}; se revierte")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

_V8 = [
    """CREATE TABLE gate_fingerprints (
  gate_id    INTEGER PRIMARY KEY REFERENCES gates(id),
  base       TEXT NOT NULL CHECK (length(base) = 40),
  tree       TEXT NOT NULL CHECK (length(tree) = 40),
  harness    TEXT NOT NULL CHECK (length(harness) = 64),
  created_at TEXT NOT NULL
)""",
    """CREATE TRIGGER gate_fingerprints_no_update BEFORE UPDATE ON gate_fingerprints
BEGIN SELECT RAISE(ABORT, 'gate_fingerprints es inmutable: no se actualiza'); END""",
    """CREATE TRIGGER gate_fingerprints_no_delete BEFORE DELETE ON gate_fingerprints
BEGIN SELECT RAISE(ABORT, 'gate_fingerprints es inmutable: no se borra'); END""",
]


def migrate_to_v8(conn: sqlite3.Connection) -> None:
    """v7 -> v8 (Etapa 10a.3): tabla `gate_fingerprints` (huella de estado de GATE-CIERRE: base, árbol y harness) y sus dos triggers.
    Solo AÑADE: ninguna tabla existente se toca (conteos y digest antes del COMMIT). NO la aplica `init_db` sola: solo con
    `init_db(path, migrate_v8=True)`, desde `scripts/etapa10a3_migrate_v8.py`."""
    conn.commit()
    before = snapshot(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in _V8:
            conn.execute(stmt)
        conn.execute("UPDATE schema_version SET version = 8")
        if snapshot(conn) != before:
            raise MigrationError("la migración v8 alteraría datos existentes; se revierte")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise MigrationError(f"foreign_key_check no está vacío tras migrar a v8: {bad[:3]}; se revierte")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

_V9 = [
    """CREATE TABLE task_write_grants (
  task_id    TEXT PRIMARY KEY REFERENCES tasks(id),
  repo_short TEXT NOT NULL,
  granted_by TEXT NOT NULL,
  granted_at TEXT NOT NULL
)""",
    """CREATE TRIGGER task_write_grants_no_update BEFORE UPDATE ON task_write_grants
BEGIN SELECT RAISE(ABORT, 'task_write_grants es inmutable: no se actualiza'); END""",
    """CREATE TRIGGER task_write_grants_no_delete BEFORE DELETE ON task_write_grants
BEGIN SELECT RAISE(ABORT, 'task_write_grants es inmutable: no se borra'); END""",
]


def migrate_to_v9(conn: sqlite3.Connection) -> None:
    """v8 -> v9 (Etapa 12 F3a): tabla `task_write_grants` (permiso de escritura por tarea en un repo de solo lectura) y sus dos
    triggers. Solo AÑADE (conteos y digest antes del COMMIT). NO la aplica `init_db` sola: solo con `init_db(path, migrate_v9=True)`,
    desde `scripts/etapa12_migrate_v9.py`."""
    conn.commit()
    before = snapshot(conn)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in _V9:
            conn.execute(stmt)
        conn.execute("UPDATE schema_version SET version = 9")
        if snapshot(conn) != before:
            raise MigrationError("la migración v9 alteraría datos existentes; se revierte")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise MigrationError(f"foreign_key_check no está vacío tras migrar a v9: {bad[:3]}; se revierte")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
