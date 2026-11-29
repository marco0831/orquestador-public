import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador.db import migrations
from orquestador.db.domain import init_db, schema_version
import functools as _functools
init_db = _functools.partial(init_db, migrate_v8=True)   # migraciones históricas: llegan a la versión actual (la v8 es explícita)
from orquestador.db.migrations import MigrationError, snapshot
from tests.test_migration import make_v2_db


def seed_v2(conn):
    """Datos realistas de v2: tareas, dependencias, runs (uno 'running'), costos y gates."""
    for tid, st in (("t1", "done"), ("t2", "running"), ("t3", "waiting_gate")):
        conn.execute("INSERT INTO tasks (id, repo_short, title, priority, status, created_at, updated_at) "
                     "VALUES (?, 'metria', ?, 1, ?, 'x', 'x')", (tid, f"tarea {tid} ñ", st))
    conn.execute("INSERT INTO task_dependencies VALUES ('t2', 't1')")
    for rid, tid, st, fin in (("r1", "t1", "ok", "2026-01-01T00:00:01Z"), ("r2", "t2", "running", None),
                              ("r3", "t3", "denied", "2026-01-01T00:00:09Z")):
        conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, model_id, attempt, status, "
                     "exit_code, started_at, finished_at, log_path) VALUES (?, ?, 'frontend_implementer', 'sonnet', "
                     "'low', 'claude-sonnet-5-5', 1, ?, 0, '2026-01-01T00:00:00Z', ?, 'C:\\logs\\x.jsonl')",
                     (rid, tid, st, fin))
    conn.execute("INSERT INTO costs (run_id, model_id, cost_usd, input_tokens, output_tokens) "
                 "VALUES ('r1', 'claude-sonnet-5-5', 0.1234, 10, 20)")
    conn.execute("INSERT INTO gates (task_id, gate, plan_hash, status, requested_at, decided_at, decided_by) "
                 "VALUES ('t3', 'GATE-PLAN', 'h', 'approved', 'a', 'b', 'usuario')")
    conn.commit()


def table_shapes(conn):
    out = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        cols = [tuple(r[1:]) for r in conn.execute(f"PRAGMA table_info({name})")]
        fks = sorted((r[2], r[3], r[4]) for r in conn.execute(f"PRAGMA foreign_key_list({name})"))
        idx = sorted(r[1] for r in conn.execute(f"PRAGMA index_list({name})") if not r[1].startswith("sqlite_"))
        out[name] = (cols, fks, idx)
    return out


class MigrationV3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "domain.sqlite"
        conn = make_v2_db(self.path)
        seed_v2(conn)
        self.before = snapshot(conn)
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_data_is_preserved_exactly_and_new_features_work(self):
        conn = init_db(self.path)
        self.assertEqual(schema_version(conn), 9)
        self.assertEqual(snapshot(conn), self.before)                 # conteos y digest de TODAS las tablas v2
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
        self.assertTrue({"pid", "pid_started"} <= cols)
        conn.execute("UPDATE runs SET status='interrupted' WHERE id='r2'")        # ahora se admite
        conn.execute("UPDATE tasks SET status='waiting_lock' WHERE id='t3'")
        conn.execute("INSERT INTO file_locks VALUES ('metria', 'src/a.ts', 'src/A.ts', 't2', 'x')")
        conn.execute("INSERT INTO lock_waits (task_id, repo_short, files_json, since) VALUES ('t3', 'metria', '[]', 'x')")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("UPDATE runs SET status='otro' WHERE id='r1'")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("UPDATE tasks SET status='otro' WHERE id='t1'")
        conn.rollback()
        conn.close()

    def test_migrated_schema_equals_fresh_v3_schema(self):
        migrated = init_db(self.path)
        fresh = init_db(self.dir / "fresh.sqlite")
        self.assertEqual(table_shapes(migrated), table_shapes(fresh))
        for c in (migrated, fresh):
            c.close()

    def test_backup_is_made_before_migrating_and_is_a_valid_v2_copy(self):
        init_db(self.path).close()
        backups = list((self.dir / "backup").glob("domain.v2.*.sqlite"))
        self.assertEqual(len(backups), 1)
        b = sqlite3.connect(backups[0])
        self.assertEqual(schema_version(b), 2)
        self.assertEqual(snapshot(b), self.before)
        self.assertEqual(b.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        b.close()

    def test_idempotent_and_no_new_backup_when_already_v3(self):
        init_db(self.path).close()
        init_db(self.path).close()
        self.assertEqual(len(list((self.dir / "backup").glob("*.sqlite"))), 1)

    def test_failure_midway_rolls_back_everything(self):
        with mock.patch.object(migrations, "_NEW_TABLES", ["CREATE TABLE file_locks (", ]):   # SQL inválido a mitad
            with self.assertRaises(sqlite3.OperationalError):
                init_db(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(schema_version(conn), 2)
        self.assertEqual(snapshot(conn), self.before)
        self.assertNotIn("pid", {r[1] for r in conn.execute("PRAGMA table_info(runs)")})   # sin media migración
        self.assertEqual(conn.execute("SELECT name FROM sqlite_master WHERE name IN ('tasks_new','runs_new')").fetchall(), [])
        conn.close()
        self.assertEqual(len(list((self.dir / "backup").glob("*.sqlite"))), 1)             # el respaldo sigue
        init_db(self.path).close()                                                          # y se puede reintentar

    def test_data_altering_migration_is_detected_and_rolled_back(self):
        real = migrations.snapshot
        calls = {"n": 0}

        def fake(conn):
            calls["n"] += 1
            s = real(conn)
            if calls["n"] == 4:           # 1-2: comparación del respaldo; 3: antes; 4: después
                s["runs"] = (s["runs"][0] - 1, "otro")
            return s

        with mock.patch.object(migrations, "snapshot", fake):
            with self.assertRaises(MigrationError):
                init_db(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(schema_version(conn), 2)
        self.assertEqual(real(conn), self.before)
        conn.close()

    def test_backup_failure_aborts_before_touching_the_database(self):
        with mock.patch.object(migrations, "backup_db", side_effect=MigrationError("sin espacio")):
            with self.assertRaises(MigrationError):
                init_db(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(schema_version(conn), 2)
        self.assertEqual(snapshot(conn), self.before)
        conn.close()


if __name__ == "__main__":
    unittest.main()
