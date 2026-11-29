"""Etapa 7 / Fase B: migra la base REAL (domain.sqlite v3 -> v4: tabla `node_journal`) por el camino de producción (`init_db`:
respaldo verificado en `<data>/backup/` + migración transaccional con comprobación de conteos y digest). Autorizado por el usuario.
Antes y después se comparan: versión, conteos y digest por tabla (las 5 de la v2), integrity_check, foreign_key_check, costo total,
tablas file_locks / lock_waits (v3) y la tabla nueva. El respaldo debe ser copia fiel de la v3. Sin LLM, costo 0.
Toma antes el candado de instancia (como `run`): no se migra con otra instancia viva."""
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
    return dict(version=schema_version(conn), snap=snapshot(conn),
                integrity=conn.execute("PRAGMA integrity_check").fetchone()[0],
                fk=conn.execute("PRAGMA foreign_key_check").fetchall(),
                cost=conn.execute("SELECT COALESCE(ROUND(SUM(cost_usd), 6), 0) FROM costs").fetchone()[0],
                running=conn.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0],
                tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")})


db = paths.domain_db()
lock = InstanceLock(paths.data_dir() / "orchestrator.lock").acquire()      # como `run`: sin otra instancia viva
try:
    print(f"Base real: {db}  ({db.stat().st_size} bytes)")
    pre = sqlite3.connect(db)
    before = state(pre)
    pre.close()
    print(f"ANTES : v{before['version']} integrity={before['integrity']} fk_check={before['fk']} costo_total={before['cost']} "
          f"runs 'running'={before['running']} node_journal existe={'node_journal' in before['tables']}")
    for t, (n, h) in before["snap"].items():
        print(f"   {t:18} filas={n:4}  digest={h[:16]}...")
    if before["version"] != 3:
        sys.exit(f"Se esperaba v3, la base es v{before['version']}: nada que hacer.")

    conn = init_db(db)                                       # respaldo + migración (producción)
    after = state(conn)
    journal_rows = conn.execute("SELECT COUNT(*) FROM node_journal").fetchone()[0]
    conn.close()

    print(f"DESPUES: v{after['version']} integrity={after['integrity']} fk_check={after['fk']} costo_total={after['cost']} "
          f"runs 'running'={after['running']} node_journal filas={journal_rows}")
    backups = sorted((db.parent / "backup").glob("domain.v3.*.sqlite"))
    b = backups[-1]
    print(f"Respaldo: {b}  ({b.stat().st_size} bytes, sha256 {hashlib.sha256(b.read_bytes()).hexdigest()[:16]}...)")
    bc = sqlite3.connect(b)
    bstate = state(bc)
    bc.close()

    checks = {
        "versión 4": after["version"] == 4,
        "datos idénticos (conteos+digest de las 5 tablas)": after["snap"] == before["snap"],
        "integrity_check ok": after["integrity"] == "ok",
        "foreign_key_check vacío": after["fk"] == [],
        "costo total idéntico": after["cost"] == before["cost"],
        "tablas v3 conservadas (file_locks, lock_waits)": {"file_locks", "lock_waits"} <= after["tables"],
        "tabla node_journal creada y vacía": "node_journal" in after["tables"] and journal_rows == 0,
        "respaldo = copia fiel de la v3 (versión, digests, integrity)":
            bstate["version"] == 3 and bstate["snap"] == before["snap"] and bstate["integrity"] == "ok",
    }
    for k, v in checks.items():
        print(f"  [{'OK' if v else 'FALLA'}] {k}")
    ok = all(checks.values())
    print("RESULTADO:", "OK" if ok else "FALLA")
finally:
    lock.release()
sys.exit(0 if ok else 1)
