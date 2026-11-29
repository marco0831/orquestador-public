"""Operaciones de dominio sobre tareas, dependencias y gates."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..errors import GateError
from .domain import _now

TERMINAL_BAD = ("failed", "blocked", "cancelled")


@dataclass(frozen=True)
class TaskRow:
    id: str
    repo_short: str
    title: str
    priority: int
    status: str
    created_at: str


MODES = ("analysis", "experiment", "verify", "full")


@dataclass(frozen=True)
class TaskMeta:
    id: str
    repo_short: str
    title: str
    mode: str
    max_usd: float | None
    requirement_sha256: str | None
    branch: str | None
    worktree_path: str | None
    status: str


def create_task(conn: sqlite3.Connection, task_id: str, repo_short: str, title: str,
                priority: int = 0, depends_on: tuple[str, ...] = (), *, mode: str = "full",
                max_usd: float | None = None, requirement_sha256: str | None = None, jira_key: str | None = None) -> None:
    if mode not in MODES:
        raise ValueError(f"modo de tarea inválido: {mode!r} (usa {', '.join(MODES)})")
    now = _now()
    conn.execute(
        "INSERT INTO tasks (id, repo_short, title, priority, status, created_at, updated_at, mode, max_usd, "
        "requirement_sha256, jira_key) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)",
        (task_id, repo_short, title, priority, now, now, mode, max_usd, requirement_sha256, jira_key))
    for dep in depends_on:
        conn.execute("INSERT INTO task_dependencies VALUES (?, ?)", (task_id, dep))
    conn.commit()


def grant_write(conn: sqlite3.Connection, task_id: str, repo_short: str, granted_by: str) -> None:
    """Etapa 12 F3a: permiso de escritura de ESTA tarea en un repo de solo lectura. Inmutable (triggers v9); una sola vez por tarea."""
    conn.execute("INSERT INTO task_write_grants (task_id, repo_short, granted_by, granted_at) VALUES (?, ?, ?, ?)",
                 (task_id, repo_short, granted_by, _now()))
    conn.commit()


def write_grant(conn: sqlite3.Connection, task_id: str) -> str | None:
    """Repo (short) en el que la tarea tiene permiso de escritura, o None."""
    row = conn.execute("SELECT repo_short FROM task_write_grants WHERE task_id=?", (task_id,)).fetchone()
    return row[0] if row else None


def get_meta(conn: sqlite3.Connection, task_id: str) -> TaskMeta | None:
    row = conn.execute("SELECT id, repo_short, title, mode, max_usd, requirement_sha256, branch, worktree_path, status "
                       "FROM tasks WHERE id=?", (task_id,)).fetchone()
    return TaskMeta(*row) if row else None


def set_status(conn: sqlite3.Connection, task_id: str, status: str) -> None:
    conn.execute("UPDATE tasks SET status=?, updated_at=? WHERE id=?", (status, _now(), task_id))
    conn.commit()


def set_worktree(conn: sqlite3.Connection, task_id: str, path: str, branch: str) -> None:
    """Worktree y rama de la tarea (la capa 3 verifica los cambios de ESTE directorio)."""
    conn.execute("UPDATE tasks SET worktree_path=?, branch=?, updated_at=? WHERE id=?",
                 (str(path), branch, _now(), task_id))
    conn.commit()


def get_status(conn: sqlite3.Connection, task_id: str) -> str:
    return conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()[0]


def statuses(conn: sqlite3.Connection) -> dict[str, str]:
    return dict(conn.execute("SELECT id, status FROM tasks"))


def list_tasks(conn: sqlite3.Connection, status: str | None = None) -> list[TaskRow]:
    q = "SELECT id, repo_short, title, priority, status, created_at FROM tasks"
    args: tuple = ()
    if status:
        q += " WHERE status=?"
        args = (status,)
    return [TaskRow(*r) for r in conn.execute(q + " ORDER BY priority DESC, created_at, id", args)]


def dependencies(conn: sqlite3.Connection) -> dict[str, list[str]]:
    deps: dict[str, list[str]] = {}
    for t, d in conn.execute("SELECT task_id, depends_on_task_id FROM task_dependencies"):
        deps.setdefault(t, []).append(d)
    return deps


# ---- gates -------------------------------------------------------------------------------
def open_gate(conn: sqlite3.Connection, task_id: str, gate: str, plan_hash: str | None) -> int:
    """Registra un gate pendiente (idempotente: si ya hay uno pendiente del mismo tipo, lo devuelve)."""
    row = conn.execute(
        "SELECT id FROM gates WHERE task_id=? AND gate=? AND status='pending'",
        (task_id, gate)).fetchone()
    if row:
        return row[0]
    cur = conn.execute(
        "INSERT INTO gates (task_id, gate, plan_hash, status, requested_at) "
        "VALUES (?, ?, ?, 'pending', ?)", (task_id, gate, plan_hash, _now()))
    conn.commit()
    return cur.lastrowid


def latest_gate(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | tuple | None:
    return conn.execute(
        "SELECT id, gate, plan_hash, status, decided_by FROM gates WHERE task_id=? "
        "ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()


def gate_row(conn: sqlite3.Connection, gate_id: int) -> tuple | None:
    """(id, gate, plan_hash, status, requested_at, decided_at, decided_by) de un gate."""
    return conn.execute("SELECT id, gate, plan_hash, status, requested_at, decided_at, decided_by FROM gates WHERE id=?",
                        (gate_id,)).fetchone()


BUSY_TIMEOUT_MS = 30_000      # cuánto espera la decisión a un escritor (p. ej. un `run` activo) antes de fallar con un mensaje claro
_VERDICT = {"approved": "aprobado", "rejected": "rechazado"}


def decide_gate(conn: sqlite3.Connection, gate_id: int, status: str, decided_by: str, *, expected_hash: str | None = None,
                check=None, busy_ms: int = BUSY_TIMEOUT_MS) -> None:
    """Registra la decisión en UNA transacción (`BEGIN IMMEDIATE`): relee el gate dentro (debe seguir `pending` y, si se da, tener el mismo
    `plan_hash` que se mostró), ejecuta `check(conn)` (comprobaciones finales, p. ej. el hash ligado al snapshot) y exige que el UPDATE cambie
    EXACTAMENTE una fila. Si no, `GateError` y no se escribe nada (sin «éxito» silencioso para el segundo decisor). La CLI y la TUI usan esta
    misma función. Con la base ocupada espera `busy_ms` y luego falla con un mensaje claro."""
    assert status in ("approved", "rejected")
    if conn.in_transaction:
        conn.commit()
    prev = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    conn.execute(f"PRAGMA busy_timeout={int(busy_ms)}")
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as e:
            if "locked" in str(e) or "busy" in str(e):
                raise GateError(f"la base está ocupada (otro proceso escribe, p. ej. un run activo) y no se pudo registrar la decisión tras "
                                f"{busy_ms / 1000:g} s; NO se registró nada: reintenta") from e
            raise
        try:
            row = conn.execute("SELECT status, plan_hash, decided_at, decided_by FROM gates WHERE id=?", (gate_id,)).fetchone()
            if row is None:
                raise GateError(f"el gate {gate_id} no existe")
            if row[0] != "pending":
                raise GateError(f"el gate ya fue decidido por {row[3]} el {row[2]} como {_VERDICT.get(row[0], row[0])}")
            if expected_hash is not None and row[1] != expected_hash:
                raise GateError("el plan_hash del gate cambió después de mostrarse; revisa con `gate show`")
            if check is not None:
                check(conn)
            cur = conn.execute("UPDATE gates SET status=?, decided_at=?, decided_by=? WHERE id=? AND status='pending'",
                               (status, _now(), decided_by, gate_id))
            if cur.rowcount != 1:
                raise GateError("la decisión no cambió ninguna fila (el gate dejó de estar pendiente); NO se registró nada")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.execute(f"PRAGMA busy_timeout={int(prev)}")
