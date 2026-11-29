"""Etapa 7 / A1: migra la base REAL (domain.sqlite v2 -> v3) por el camino de producción (`init_db`: respaldo verificado en
`%LOCALAPPDATA%\\orquestador\\data\\backup\\` + migración transaccional con comprobación de conteos/digest).
Autorizado por el usuario. Antes y después se comparan: versión, conteos y digest por tabla, integrity_check, costo total,
foreign_key_check. Sin LLM, costo 0."""
import hashlib
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from orquestador import paths  # noqa: E402
from orquestador.db.domain import init_db, schema_version  # noqa: E402
from orquestador.db.migrations import snapshot  # noqa: E402


def state(conn):
    return dict(version=schema_version(conn), snap=snapshot(conn),
                integrity=conn.execute("PRAGMA integrity_check").fetchone()[0],
                cost=conn.execute("SELECT COALESCE(ROUND(SUM(cost_usd), 6), 0) FROM costs").fetchone()[0],
                running=conn.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0])


db = paths.domain_db()
print(f"Base real: {db}  ({db.stat().st_size} bytes)")
pre = sqlite3.connect(db)
before = state(pre)
pre.close()
print(f"ANTES : v{before['version']} integrity={before['integrity']} costo_total={before['cost']} runs 'running'={before['running']}")
for t, (n, h) in before["snap"].items():
    print(f"   {t:18} filas={n:4}  digest={h[:16]}…")
if before["version"] >= 3:
    sys.exit("La base ya es v3: nada que migrar.")

conn = init_db(db)                                       # respaldo + migración (producción)
after = state(conn)
fk = conn.execute("PRAGMA foreign_key_check").fetchall()
cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
tabs = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
conn.close()

print(f"DESPUÉS: v{after['version']} integrity={after['integrity']} costo_total={after['cost']} runs 'running'={after['running']}")
backups = sorted((db.parent / "backup").glob("domain.v2.*.sqlite"))
print(f"Respaldo: {backups[-1]}  ({backups[-1].stat().st_size} bytes, sha256 {hashlib.sha256(backups[-1].read_bytes()).hexdigest()[:16]}…)")
b = sqlite3.connect(backups[-1])
bstate = state(b)
b.close()

ok = (after["version"] == 3 and after["snap"] == before["snap"] and after["integrity"] == "ok" and not fk
      and after["cost"] == before["cost"] and {"pid", "pid_started"} <= cols and {"file_locks", "lock_waits"} <= tabs
      and bstate["snap"] == before["snap"] and bstate["version"] == 2 and bstate["integrity"] == "ok")
print(f"datos idénticos (conteos+digest de las 5 tablas): {after['snap'] == before['snap']}")
print(f"foreign_key_check vacío: {not fk}; columnas pid/pid_started en runs: {({'pid', 'pid_started'} <= cols)}")
print(f"tablas nuevas file_locks/lock_waits: {({'file_locks', 'lock_waits'} <= tabs)}")
print(f"respaldo = copia fiel de la v2 (v{bstate['version']}, mismos digests, integrity={bstate['integrity']}): {bstate['snap'] == before['snap']}")
print("RESULTADO:", "OK" if ok else "FALLA")
sys.exit(0 if ok else 1)
