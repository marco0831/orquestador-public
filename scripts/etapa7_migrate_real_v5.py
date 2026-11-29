"""Etapa 7 / Fase B: migra la base REAL (domain.sqlite v4 -> v5: tasks.mode/max_usd/requirement_sha256 y el gate GATE-CIERRE) por el
camino de producción (`init_db`: respaldo verificado en `<data>/backup/` + migración transaccional con comprobación de conteos y
digest). Autorizado por el usuario, con el mismo procedimiento de la v3/v4: versión, conteos y digest por tabla (las 5 de la v2),
integrity_check, foreign_key_check, costo total, tablas v3/v4 conservadas, y el respaldo debe ser copia fiel de la v4.
Toma antes el candado de instancia (como `run`). Sin LLM, costo 0."""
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


def state(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
    return dict(version=schema_version(conn), snap=snapshot(conn),
                integrity=conn.execute("PRAGMA integrity_check").fetchone()[0],
                fk=conn.execute("PRAGMA foreign_key_check").fetchall(),
                cost=conn.execute("SELECT COALESCE(ROUND(SUM(cost_usd), 6), 0) FROM costs").fetchone()[0],
                running=conn.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0],
                tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")},
                task_cols=cols,
                gates_sql=conn.execute("SELECT sql FROM sqlite_master WHERE name='gates'").fetchone()[0],
                locks=conn.execute("SELECT COUNT(*) FROM file_locks").fetchone()[0],
                journal=conn.execute("SELECT COUNT(*) FROM node_journal").fetchone()[0])


db = paths.domain_db()
lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire()      # como `run`: sin otra instancia viva
ok = False
try:
    print(f"Base real: {db}  ({db.stat().st_size} bytes)")
    pre = sqlite3.connect(db)
    before = state(pre)
    pre.close()
    print(f"ANTES : v{before['version']} integrity={before['integrity']} fk_check={before['fk']} costo_total={before['cost']} "
          f"runs 'running'={before['running']} columnas nuevas={sorted({'mode', 'max_usd', 'requirement_sha256'} & before['task_cols'])}")
    for t, (n, h) in before["snap"].items():
        print(f"   {t:18} filas={n:4}  digest={h[:16]}...")
    if before["version"] != 4:
        sys.exit(f"Se esperaba v4, la base es v{before['version']}: nada que hacer.")

    conn = init_db(db)                                       # respaldo + migración (producción)
    after = state(conn)
    modes = conn.execute("SELECT mode, max_usd IS NULL, requirement_sha256 IS NULL, COUNT(*) FROM tasks GROUP BY 1, 2, 3").fetchall()
    conn.close()

    print(f"DESPUES: v{after['version']} integrity={after['integrity']} fk_check={after['fk']} costo_total={after['cost']} "
          f"runs 'running'={after['running']}")
    print(f"   tareas por (modo, sin tope, sin hash): {modes}")
    backups = sorted((db.parent / "backup").glob("domain.v4.*.sqlite"))
    b = backups[-1]
    print(f"Respaldo: {b}  ({b.stat().st_size} bytes, sha256 {hashlib.sha256(b.read_bytes()).hexdigest()[:16]}...)")
    bc = sqlite3.connect(b)
    bstate = state(bc)
    bc.close()

    checks = {
        "versión 5": after["version"] == 5,
        "datos idénticos (conteos+digest de las 5 tablas)": after["snap"] == before["snap"],
        "integrity_check ok": after["integrity"] == "ok",
        "foreign_key_check vacío": after["fk"] == [],
        "costo total idéntico": after["cost"] == before["cost"],
        "columnas nuevas de tasks": {"mode", "max_usd", "requirement_sha256"} <= after["task_cols"],
        "tareas existentes en modo 'full', sin tope ni hash": modes == [("full", 1, 1, before["snap"]["tasks"][0])],
        "gates admite GATE-CIERRE": "GATE-CIERRE" in after["gates_sql"],
        "tablas v3/v4 conservadas": {"file_locks", "lock_waits", "node_journal"} <= after["tables"]
                                    and (after["locks"], after["journal"]) == (before["locks"], before["journal"]),
        "respaldo = copia fiel de la v4 (versión, digests, integrity)":
            bstate["version"] == 4 and bstate["snap"] == before["snap"] and bstate["integrity"] == "ok",
    }
    for k, v in checks.items():
        print(f"  [{'OK' if v else 'FALLA'}] {k}")
    ok = all(checks.values())
    print("RESULTADO:", "OK" if ok else "FALLA")
finally:
    lock.release()
sys.exit(0 if ok else 1)
