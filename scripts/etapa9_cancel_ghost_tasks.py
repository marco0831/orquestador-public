"""Etapa 9 / 9.4a.1: pasa a `cancelled` las filas «fantasma» de `tasks` que dejó `ensure_task` (ancla de FK de los runs sueltos de los
experimentos previos al orquestador, creadas como `running`). NO borra nada: los runs y costos las referencian y son historial.

Uso:
  ENSAYO sobre una copia:   python scripts/etapa9_cancel_ghost_tasks.py --db <copia.sqlite> [--checkpoints <copia checkpoints.sqlite>]
  BASE REAL (paso explícito de la persona):   python scripts/etapa9_cancel_ghost_tasks.py --real

Sin argumentos NO hace nada. `--real` toma antes el candado de instancia (con otro `run` vivo, aborta), hace un respaldo verificado en
`<data>/backup/domain.ghosts.<fecha>.sqlite` y cambia en UNA transacción solo `status` de las filas que cumplen la guarda; si cualquier
comprobación falla, revierte. Sin LLM, costo 0.

Guarda (todas): status='running' Y repo_short='n/a' Y sin checkpoint de LangGraph, sin worktree, sin run en vuelo, sin gates ni bloqueos de
archivos, sin dependencias. Las que no la cumplen se OMITEN y se listan con el motivo. Sin `checkpoints.sqlite` no se puede comprobar la guarda: aborta.
"""
import argparse
import hashlib
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador import paths  # noqa: E402
from orquestador.db.domain import schema_version  # noqa: E402
from orquestador.instance import InstanceBusy, InstanceLock  # noqa: E402

TASK_COLS = ("id", "repo_short", "title", "jira_key", "priority", "branch", "worktree_path", "created_at", "updated_at", "mode", "max_usd",
             "requirement_sha256")                       # todas MENOS `status`: es lo único que puede cambiar
TABLES = {"runs": "id", "costs": "id", "gates": "id", "file_locks": "rowid", "lock_waits": "rowid", "node_journal": "rowid",
          "task_dependencies": "rowid", "gate_evidence": "gate_id"}


def digest(conn, table, order, cols="*"):
    h = hashlib.sha256()
    n = 0
    for r in conn.execute(f"SELECT {cols} FROM {table} ORDER BY {order}"):
        h.update(repr(tuple(r)).encode("utf-8"))
        n += 1
    return n, h.hexdigest()


def snapshot(conn):
    s = {t: digest(conn, t, o) for t, o in TABLES.items() if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()}
    s["tasks (sin status)"] = digest(conn, "tasks", "id", ", ".join(TASK_COLS))
    return s


def checkpoint_threads(path: Path) -> set[str]:
    c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        return {r[0] for r in c.execute("SELECT DISTINCT thread_id FROM checkpoints")}
    finally:
        c.close()


def classify(conn, threads: set[str]):
    """([ids que cumplen la guarda], [(id, motivo)] de las `running` que se omiten)."""
    ok, skipped = [], []
    for tid, repo, wt in conn.execute("SELECT id, repo_short, worktree_path FROM tasks WHERE status='running' ORDER BY id").fetchall():
        why = []
        if repo != "n/a":
            why.append(f"repo_short={repo!r} (no es un ancla)")
        if tid in threads:
            why.append("tiene checkpoint de LangGraph")
        if wt:
            why.append("tiene worktree")
        if conn.execute("SELECT 1 FROM runs WHERE task_id=? AND status='running' LIMIT 1", (tid,)).fetchone():
            why.append("tiene un run en vuelo")
        if conn.execute("SELECT 1 FROM gates WHERE task_id=? LIMIT 1", (tid,)).fetchone():
            why.append("tiene gates")
        if conn.execute("SELECT 1 FROM file_locks WHERE task_id=? LIMIT 1", (tid,)).fetchone():
            why.append("tiene bloqueos de archivos")
        for tbl, label in (("lock_waits", "espera de bloqueos"), ("node_journal", "bitácora de nodos")):
            if conn.execute(f"SELECT 1 FROM {tbl} WHERE task_id=? LIMIT 1", (tid,)).fetchone():
                why.append(f"tiene {label}")
        if conn.execute("SELECT 1 FROM task_dependencies WHERE task_id=? OR depends_on_task_id=? LIMIT 1", (tid, tid)).fetchone():
            why.append("tiene dependencias")
        (skipped.append((tid, "; ".join(why))) if why else ok.append(tid))
    return ok, skipped


def backup(db: Path) -> Path:
    bdir = db.parent / "backup"
    bdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    dest = bdir / f"{db.stem}.ghosts.{stamp}.sqlite"
    n = 1
    while dest.exists():
        dest = bdir / f"{db.stem}.ghosts.{stamp}-{n}.sqlite"
        n += 1
    src = sqlite3.connect(db)
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def main(argv=None) -> int:
    for st in (sys.stdout, sys.stderr):
        try:
            st.reconfigure(encoding="utf-8")
        except Exception:  # noqa: BLE001 - salida redirigida o ya UTF-8
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--db", help="ensayo sobre ESTA copia de domain.sqlite")
    g.add_argument("--real", action="store_true", help="la base REAL (paso explícito de la persona)")
    ap.add_argument("--checkpoints", help="checkpoints.sqlite a consultar (por defecto el que está junto a la base)")
    a = ap.parse_args(argv)
    if not a.db and not a.real:
        ap.print_help()
        return 2
    real = a.real
    db = paths.domain_db() if real else Path(a.db).resolve()
    if not real and db == paths.domain_db().resolve():
        print("--db apunta a la base real: usa --real si de verdad quieres cambiarla.")
        return 1
    if not db.exists():
        print(f"No existe {db}")
        return 1
    ckpt = Path(a.checkpoints).resolve() if a.checkpoints else db.parent / "checkpoints.sqlite"
    if not ckpt.exists():
        print(f"No existe {ckpt}: sin los checkpoints no se puede comprobar la guarda; no se cambia nada.")
        return 1
    lock = None
    if real:
        try:
            lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire()
        except InstanceBusy as e:
            print(f"Abortado: {e}. No se cambia nada.")
            return 1
    try:
        print(f"{'BASE REAL' if real else 'ENSAYO (copia)'}: {db}  ({db.stat().st_size} bytes)")
        conn = sqlite3.connect(db, isolation_level=None)
        conn.execute("PRAGMA foreign_keys=ON")
        version = schema_version(conn)
        before = snapshot(conn)
        status_before = dict(conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status").fetchall())
        ids, skipped = classify(conn, checkpoint_threads(ckpt))
        print(f"ANTES : v{version} tareas por estado={status_before}")
        print(f"        candidatas (running + repo 'n/a' + sin checkpoint/worktree/run en vuelo/gates/bloqueos)={len(ids)}  omitidas={len(skipped)}")
        for tid, why in skipped:
            print(f"        OMITIDA {tid}: {why}")
        for t, (n, h) in before.items():
            print(f"   {t:20} filas={n:4}  digest={h[:16]}...")
        if not ids:
            print("No hay nada que cancelar.")
            print("RESULTADO: OK")
            return 0
        b = backup(db)
        bc = sqlite3.connect(f"file:{b.as_posix()}?mode=ro", uri=True)
        b_ok = (bc.execute("PRAGMA integrity_check").fetchone()[0] == "ok" and snapshot(bc) == before
                and dict(bc.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status").fetchall()) == status_before)
        bc.close()
        print(f"Respaldo: {b}  ({b.stat().st_size} bytes, sha256 {hashlib.sha256(b.read_bytes()).hexdigest()[:16]}...)")
        if not b_ok:
            print("El respaldo NO es copia fiel de la base. No se cambia nada.")
            print("RESULTADO: FALLA")
            return 1
        conn.execute("BEGIN IMMEDIATE")
        try:
            marks = ",".join("?" * len(ids))
            cur = conn.execute(f"UPDATE tasks SET status='cancelled' WHERE status='running' AND repo_short='n/a' AND id IN ({marks})", ids)
            changed = cur.rowcount
            after = snapshot(conn)
            status_after = dict(conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status").fetchall())
            expected = dict(status_before)
            expected["running"] = expected.get("running", 0) - len(ids)
            expected["cancelled"] = expected.get("cancelled", 0) + len(ids)
            expected = {k: v for k, v in expected.items() if v}
            checks = {
                f"cambió exactamente {len(ids)} filas": changed == len(ids),
                "runs, costs y gates idénticos (conteos y digest)": all(after[t] == before[t] for t in ("runs", "costs", "gates")),
                "el resto de tablas idénticas (conteos y digest)": all(after[t] == before[t] for t in before if t != "tasks (sin status)"),
                "tasks idéntica salvo `status`": after["tasks (sin status)"] == before["tasks (sin status)"],
                "tareas por estado = antes, con los fantasmas pasados de running a cancelled": status_after == expected,
                "ninguna de las omitidas cambió": all(conn.execute("SELECT status FROM tasks WHERE id=?", (t,)).fetchone()[0] == "running" for t, _ in skipped),
                "integrity_check ok": conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                "foreign_key_check vacío": conn.execute("PRAGMA foreign_key_check").fetchall() == [],
                "versión del esquema intacta": schema_version(conn) == version,
            }
            if all(checks.values()):
                conn.execute("COMMIT")
            else:
                conn.execute("ROLLBACK")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        print(f"DESPUES: tareas por estado={status_after}  (cambiadas: {changed})")
        for t, (n, h) in after.items():
            print(f"   {t:20} filas={n:4}  digest={h[:16]}...")
        for k, v in checks.items():
            print(f"  [{'OK' if v else 'FALLA'}] {k}")
        ok = all(checks.values())
        if not ok:
            print("Se REVIRTIÓ la transacción: la base quedó como estaba.")
        print("RESULTADO:", "OK" if ok else "FALLA")
        conn.close()
        return 0 if ok else 1
    finally:
        if lock:
            lock.release()


if __name__ == "__main__":
    sys.exit(main())
