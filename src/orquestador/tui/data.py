"""Consultas de SOLO LECTURA de la TUI (10a.1). Ninguna función escribe: reciben la conexión de `readonly.open_readonly`.

Todo lo que viene de agentes (snapshots, logs, títulos) se devuelve tal cual; `printable` quita secuencias ANSI y de control antes de mostrarlo.
Las rutas de logs se aceptan solo si están DENTRO de la carpeta de logs: vienen de la base y del texto de los agentes.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from ..db import tasks as T
from ..errors import OrchestratorError
from ..evidence import RULE
from ..gate_snapshot import OK, SIN_SNAPSHOT, decided_before_v7, read_snapshot
from ..spend import local_day_bounds_utc, spent_on

TAIL_LINES = 200
TAIL_BYTES = 64 * 1024
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
LOG_REF = re.compile(r"\blog: (.+?)\s*$", re.M)            # línea de evidencia: «log: <ruta>» (build, unit, e2e)
CIERRE_MARK = "Aprobar cierra el experimento"              # línea que `cierre_evidence` escribe justo después del diff


def printable(s: object) -> str:
    """Texto seguro para mostrar: sin secuencias ANSI ni caracteres de control (los saltos de línea y tabuladores se conservan)."""
    return CONTROL.sub("", ANSI.sub("", str(s or "")))


@dataclass(frozen=True)
class TaskRow:
    id: str
    repo: str
    mode: str
    status: str
    title: str
    cost_usd: float


@dataclass(frozen=True)
class GateView:
    gate_id: int
    gate: str
    status: str
    requested_at: str
    decided_at: str | None
    decided_by: str | None
    snapshot: dict
    pre_v7: bool | None


@dataclass(frozen=True)
class RunRow:
    id: str
    agent: str
    status: str
    exit_code: int | None
    started_at: str
    cost_usd: float
    log: Path | None


@dataclass
class TaskDetail:
    meta: T.TaskMeta
    gates: list[GateView] = field(default_factory=list)
    runs: list[RunRow] = field(default_factory=list)
    logs: list[Path] = field(default_factory=list)       # logs de runs y de build/unit/e2e del último snapshot, dentro de la carpeta de logs


def inside(path: Path | str, root: Path | str) -> bool:
    try:
        return Path(path).resolve().is_relative_to(Path(root).resolve())
    except OSError:
        return False


def task_rows(conn: sqlite3.Connection) -> list[TaskRow]:
    rows = conn.execute(
        "SELECT t.id, t.repo_short, t.mode, t.status, t.title, COALESCE((SELECT SUM(k.cost_usd) FROM costs k "
        "JOIN runs r ON r.id=k.run_id WHERE r.task_id=t.id), 0) FROM tasks t ORDER BY t.priority DESC, t.created_at, t.id")
    return [TaskRow(*r) for r in rows]


def costs_on(conn: sqlite3.Connection, day: date) -> tuple[float, list[tuple[str, float]]]:
    """(total del día LOCAL, [(tarea, gasto del día)]). El total es el MISMO cálculo que usan los topes (`spend.spent_on`)."""
    lo, hi = local_day_bounds_utc(day)
    per_task = conn.execute(
        "SELECT r.task_id, SUM(k.cost_usd) FROM costs k JOIN runs r ON r.id=k.run_id "
        "WHERE r.started_at >= ? AND r.started_at < ? GROUP BY r.task_id ORDER BY 2 DESC", (lo, hi)).fetchall()
    return spent_on(conn, day), [(tid, round(c, 4)) for tid, c in per_task]


def task_detail(conn: sqlite3.Connection, task_id: str, logs_root: Path) -> TaskDetail:
    meta = T.get_meta(conn, task_id)
    if meta is None:
        raise OrchestratorError(f"no existe la tarea {task_id}")
    detail = TaskDetail(meta=meta)
    for gid, gate, status, requested, decided, by in conn.execute(
            "SELECT id, gate, status, requested_at, decided_at, decided_by FROM gates WHERE task_id=? ORDER BY id", (task_id,)):
        snap = read_snapshot(conn, gid)
        pre = decided_before_v7(conn, decided) if snap["status"] == SIN_SNAPSHOT and decided else None
        detail.gates.append(GateView(gid, gate, status, requested, decided, by, snap, pre))
    for rid, agent, status, code, started, cost, log in conn.execute(
            "SELECT r.id, r.agent_name, r.status, r.exit_code, r.started_at, COALESCE((SELECT SUM(k.cost_usd) FROM costs k "
            "WHERE k.run_id=r.id), 0), r.log_path FROM runs r WHERE r.task_id=? ORDER BY r.started_at", (task_id,)):
        detail.runs.append(RunRow(rid, agent, status, code, started, cost, Path(log) if log else None))
    logs = [r.log for r in detail.runs if r.log]
    if detail.gates and detail.gates[-1].snapshot["status"] == OK:
        logs += [Path(m.strip()) for m in LOG_REF.findall(detail.gates[-1].snapshot["text"])]
    seen: set[str] = set()
    for p in logs:
        key = str(p)
        if key not in seen and inside(p, logs_root):
            seen.add(key)
            detail.logs.append(p)
    return detail


def diff_section(snapshot_text: str) -> str | None:
    """El bloque «DIFF COMPLETO» del snapshot congelado (sin recalcular nada). None si el snapshot no lo tiene.
    Termina en la siguiente sección (regla) o en la línea de cierre que `cierre_evidence` escribe tras el diff."""
    lines = snapshot_text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.startswith("DIFF COMPLETO")), None)
    if start is None:
        return None
    out: list[str] = []
    for ln in lines[start + 2:]:                            # tras el título viene la regla de cierre de la sección
        if ln == RULE or ln.startswith(CIERRE_MARK):
            break
        out.append(ln)
    return "\n".join(out).rstrip("\n")


def tail(path: Path, root: Path, lines: int = TAIL_LINES, max_bytes: int = TAIL_BYTES) -> str:
    """Cola de un log: como mucho `lines` líneas y `max_bytes` bytes. Rechaza rutas fuera de `root`."""
    if not inside(path, root):
        raise OrchestratorError(f"log fuera de la carpeta de logs: {path}")
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - max_bytes))
        data = f.read()
    text = data.decode("utf-8", errors="replace")
    if size > max_bytes:
        text = text.split("\n", 1)[-1]                      # descarta la línea cortada al inicio
    return printable("\n".join(text.splitlines()[-lines:]))


def worktrees(rm) -> dict[str, str]:
    """Worktrees vivos por repo (`git worktree list`, solo lectura). Un repo que falla no tumba la vista: se dice qué pasó."""
    out: dict[str, str] = {}
    for repo in rm.cfg.repos:
        try:
            out[repo.short] = printable("\n".join(rm.worktree_list(repo.short)))
        except Exception as e:  # noqa: BLE001 - la vista muestra el error, no lo oculta
            out[repo.short] = f"no se pudo listar: {type(e).__name__}: {printable(e)}"
    return out
