"""Etapa 12 F3a: migra domain.sqlite v8 -> v9 (tabla `task_write_grants`, permiso de escritura por tarea en un repo de solo lectura,
+ 2 triggers de inmutabilidad), por el camino de producción (`init_db(path, migrate_v9=True)`: respaldo verificado en `<data>/backup/` +
migración transaccional con conteos y digest), y comprueba el resultado.

Uso:
  ENSAYO sobre una copia:   python scripts/etapa12_migrate_v9.py --db <copia.sqlite>
  MIGRACIÓN REAL (paso explícito de la persona, solo tras su commit):   python scripts/etapa12_migrate_v9.py --real

Sin argumentos NO hace nada. La real toma antes el candado de instancia (como `run`): con otro `run` vivo, aborta. Sin LLM, costo 0.
Solo AÑADE una tabla y dos triggers: el resto de las tablas debe quedar idéntico (conteos y digest).
"""
import argparse
import hashlib
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador import paths  # noqa: E402
from orquestador.db.domain import init_db, schema_version  # noqa: E402
from orquestador.db.migrations import snapshot  # noqa: E402
from orquestador.instance import InstanceLock  # noqa: E402

TRIGGERS_V9 = {"gate_evidence_no_update", "gate_evidence_no_delete", "gate_fingerprints_no_update", "gate_fingerprints_no_delete",
               "task_write_grants_no_update", "task_write_grants_no_delete"}


def state(conn):
    return dict(version=schema_version(conn), snap=snapshot(conn),
                integrity=conn.execute("PRAGMA integrity_check").fetchone()[0],
                fk=conn.execute("PRAGMA foreign_key_check").fetchall(),
                cost=conn.execute("SELECT COALESCE(ROUND(SUM(cost_usd), 6), 0) FROM costs").fetchone()[0],
                tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                triggers={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")})


def triggers_abort(conn):
    """En una transacción que se revierte: inserta un permiso de prueba y comprueba que UPDATE y DELETE abortan. Solo en una COPIA."""
    task = conn.execute("SELECT id FROM tasks ORDER BY id LIMIT 1").fetchone()
    if task is None:
        return None
    res = {}
    conn.execute("BEGIN")
    try:
        conn.execute("INSERT INTO task_write_grants VALUES (?, 'be-x', 'ensayo', 'x')", (task[0],))
        for name, stmt in (("UPDATE", "UPDATE task_write_grants SET repo_short='otro'"), ("DELETE", "DELETE FROM task_write_grants")):
            try:
                conn.execute(stmt)
                res[name] = False
            except sqlite3.DatabaseError as e:
                res[name] = "inmutable" in str(e)
    finally:
        conn.rollback()
    res["revertida"] = conn.execute("SELECT COUNT(*) FROM task_write_grants").fetchone()[0] == 0
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--db", help="ensayo sobre ESTA copia de domain.sqlite")
    g.add_argument("--real", action="store_true", help="migra la base REAL (paso explícito de la persona)")
    a = ap.parse_args()
    if not a.db and not a.real:
        ap.print_help()
        return 2
    real = a.real
    db = paths.domain_db() if real else Path(a.db).resolve()
    if not real and db == paths.domain_db().resolve():
        sys.exit("--db apunta a la base real: usa --real si de verdad quieres migrarla.")
    if not db.exists():
        sys.exit(f"No existe {db}")
    lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire() if real else None
    ok = False
    try:
        print(f"{'BASE REAL' if real else 'ENSAYO (copia)'}: {db}  ({db.stat().st_size} bytes)")
        pre = sqlite3.connect(db)
        before = state(pre)
        pre.close()
        print(f"ANTES : v{before['version']} integrity={before['integrity']} fk_check={before['fk']} costo_total={before['cost']}")
        if before["version"] != 8:
            print(f"Se esperaba v8, la base es v{before['version']}: nada que hacer.")
            return 1
        conn = init_db(db, migrate_v9=True)                      # respaldo verificado + migración (producción)
        after = state(conn)
        grants = conn.execute("SELECT COUNT(*) FROM task_write_grants").fetchone()[0]
        trig = None if real else triggers_abort(conn)
        conn.close()
        print(f"DESPUES: v{after['version']} integrity={after['integrity']} fk_check={after['fk']} costo_total={after['cost']}")
        backups = sorted((db.parent / "backup").glob(f"{db.stem}.v8.*.sqlite"))
        if not backups:
            print(f"No hay respaldo {db.stem}.v8.* en", db.parent / "backup")
            return 1
        b = backups[-1]
        print(f"Respaldo: {b}  ({b.stat().st_size} bytes, sha256 {hashlib.sha256(b.read_bytes()).hexdigest()[:16]}...)")
        bc = sqlite3.connect(b)
        bstate = state(bc)
        bc.close()
        checks = {
            "versión 9": after["version"] == 9,
            "datos idénticos (conteos+digest)": after["snap"] == before["snap"],
            "integrity_check ok": after["integrity"] == "ok",
            "foreign_key_check vacío": after["fk"] == [],
            "costo total idéntico": after["cost"] == before["cost"],
            "task_write_grants existe y está vacía": "task_write_grants" in after["tables"] and grants == 0,
            "6 triggers de inmutabilidad (v7, v8 y v9)": after["triggers"] >= TRIGGERS_V9,
            "respaldo = copia fiel de la v8": bstate["version"] == 8 and bstate["snap"] == before["snap"] and bstate["integrity"] == "ok",
        }
        if trig is not None:
            checks["los triggers abortan UPDATE y DELETE (fila de prueba revertida)"] = all(trig.values()) and {"UPDATE", "DELETE"} <= set(trig)
        for k, v in checks.items():
            print(f"  [{'OK' if v else 'FALLA'}] {k}")
        ok = all(checks.values())
        print("RESULTADO:", "OK" if ok else "FALLA")
    finally:
        if lock:
            lock.release()
    return 0 if ok else 1


sys.exit(main())
