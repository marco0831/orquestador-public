"""Huella de estado de GATE-CIERRE (Etapa 10a.3). Se fija al ABRIR el gate (y se guarda en `gate_fingerprints`, inmutable) y se
recalcula DENTRO de la transacción de la decisión. Se compara la huella, nunca el texto renderizado.

- base: SHA de HEAD del worktree (la base aprobada del experimento; el experimento no commitea).
- tree: árbol del commit hipotético (`RepoManager.would_commit_tree`: índice temporal del sandbox, como el release de 9.5).
- harness: SHA-256 canónico de lo que EJECUTÓ EL ORQUESTADOR: build (siempre), y en verify/full también unit_baseline, unit_run y e2e_run;
  más plan_files y mode. Sin rutas de logs, sin tiempos, sin ids de run ni costos, y sin `review` (es un juicio del agente).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .db import tasks as T
from .errors import GateError

FIELDS = ("base", "tree", "harness")
NAMES = {"base": "la base", "tree": "el árbol", "harness": "los resultados del arnés (build, unit, e2e)"}
EXPERIMENT_KEYS = ("build",)
FULL_KEYS = ("build", "unit_baseline", "unit_run", "e2e_run")


def _run_part(d: dict | None, *, with_passed: bool) -> dict | None:
    """Solo lo determinista de una ejecución del orquestador: código de salida, conteos del reporte y listas de cambios."""
    if not d:
        return None
    out: dict = {"ok": d.get("ok"), "exit_code": d.get("exit_code")}
    rep = d.get("report")
    if rep:
        out["report"] = {k: rep.get(k) for k in ("expected", "unexpected", "flaky", "skipped")}
    ch = d.get("changes")
    if ch:
        out["changes"] = {k: sorted(ch.get(k) or []) for k in ("created", "modified", "deleted")}
    if with_passed:
        from .agents.verify import count_passed
        out["passed"] = count_passed(d.get("tail"))      # número de «N passed» de la cola: determinista; la cola completa no se hashea
    return out


def harness_payload(vals: dict, mode: str) -> dict:
    keys = EXPERIMENT_KEYS if mode == "experiment" else FULL_KEYS
    payload: dict = {"mode": mode, "plan_files": sorted({str(p).replace("\\", "/") for p in (vals.get("plan_files") or [])})}
    for k in keys:
        payload[k] = _run_part(vals.get(k), with_passed=k in ("unit_baseline", "unit_run", "e2e_run"))
    return payload


def harness_hash(vals: dict, mode: str) -> str:
    canon = json.dumps(harness_payload(vals, mode), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def compute(rm, meta: T.TaskMeta, vals: dict) -> dict:
    """{base, tree, harness} del estado ACTUAL del worktree de la tarea. Git solo lee (y el árbol usa el índice temporal del sandbox)."""
    if not meta.worktree_path or not meta.branch:
        raise GateError(f"la tarea {meta.id} no tiene worktree o rama: no se puede calcular la huella de GATE-CIERRE")
    from .git.repo_manager import Worktree
    path = Path(meta.worktree_path)
    base = rm.guard.out(["rev-parse", "HEAD"], path).strip()
    tree = rm.would_commit_tree(Worktree(meta.repo_short, path, meta.branch, ""))
    return {"base": base, "tree": tree, "harness": harness_hash(vals, meta.mode)}


def fingerprint_fn(conn: sqlite3.Connection, rm):
    """`fingerprint(task_id, vals) -> {base, tree, harness}`: el único punto que calcula la huella (lo usan el scheduler al abrir el gate
    y la decisión, así que no pueden divergir)."""
    def fingerprint(task_id: str, vals: dict) -> dict:
        meta = T.get_meta(conn, task_id)
        if meta is None:
            raise GateError(f"no existe la tarea {task_id}")
        if rm is None:
            raise GateError("sin RepoManager: no se puede calcular la huella de GATE-CIERRE")
        return compute(rm, meta, vals)
    return fingerprint


def record(conn: sqlite3.Connection, gate_id: int, fp: dict) -> None:
    """Fija la huella del gate. Una sola vez: si ya existe, NO se sobrescribe (la tabla también lo impide con triggers)."""
    from datetime import datetime, timezone
    conn.execute("INSERT OR IGNORE INTO gate_fingerprints (gate_id, base, tree, harness, created_at) VALUES (?, ?, ?, ?, ?)",
                 (gate_id, fp["base"], fp["tree"], fp["harness"], datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
    conn.commit()


def stored(conn: sqlite3.Connection, gate_id: int) -> dict | None:
    row = conn.execute("SELECT base, tree, harness FROM gate_fingerprints WHERE gate_id=?", (gate_id,)).fetchone()
    return None if row is None else {"base": row[0], "tree": row[1], "harness": row[2]}


def changed(fixed: dict, live: dict) -> list[str]:
    """Componentes de la huella que cambiaron (en el orden de FIELDS)."""
    return [k for k in FIELDS if fixed[k] != live[k]]


def resume_extra(conn: sqlite3.Connection):
    """Extra del verificador de GATE-CIERRE al reanudar: la fila aprobada debe tener su huella fijada."""
    def extra(state, decision) -> tuple[bool, str]:
        row = conn.execute("SELECT id FROM gates WHERE task_id=? AND gate='GATE-CIERRE' ORDER BY id DESC LIMIT 1",
                           (state.task_id,)).fetchone()
        if row is None or stored(conn, row[0]) is None:
            return False, "GATE-CIERRE sin huella fijada en gate_fingerprints"
        return True, "ok"
    return extra
