"""v5 -> v6: `tasks.mode` admite 'verify' (Etapa 8). SQLite no altera un CHECK: se reconstruye `tasks` conservando TODO."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador.db import migrations
from orquestador.db.domain import connect, init_db, schema_version
import functools as _functools
init_db = _functools.partial(init_db, migrate_v8=True)   # migraciones históricas: llegan a la versión actual (la v8 es explícita)
from orquestador.db.migrations import snapshot
from tests.test_migration_v3 import seed_v2, table_shapes

V5_SQL = (Path(__file__).parent / "fixtures" / "schema_v5.sql").read_text(encoding="utf-8")


def make_v5_db(path: Path):
    conn = connect(path)
    conn.executescript(V5_SQL)
    conn.commit()
    return conn


class MigrationV6Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "domain.sqlite"
        conn = make_v5_db(self.path)
        seed_v2(conn)
        conn.execute("UPDATE tasks SET mode='experiment', max_usd=2.5, requirement_sha256='abc' WHERE id='t1'")
        conn.execute("UPDATE tasks SET mode='analysis', max_usd=NULL, requirement_sha256='def' WHERE id='t2'")
        conn.execute("INSERT INTO file_locks VALUES ('metria', 'src/a.ts', 'src/a.ts', 't2', 'x')")
        conn.commit()
        self.before = snapshot(conn)
        self.extra = conn.execute("SELECT id, mode, max_usd, requirement_sha256 FROM tasks ORDER BY id").fetchall()
        self.counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                       for t in ("runs", "costs", "gates", "file_locks", "task_dependencies")}
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_preserves_every_row_and_the_v5_columns(self):
        conn = init_db(self.path)
        self.assertEqual(schema_version(conn), 9)
        self.assertEqual(snapshot(conn), self.before)
        self.assertEqual(conn.execute("SELECT id, mode, max_usd, requirement_sha256 FROM tasks ORDER BY id").fetchall(), self.extra)
        for t, n in self.counts.items():
            self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0], n, t)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        conn.close()

    def test_verify_is_accepted_and_the_other_checks_still_hold(self):
        conn = init_db(self.path)
        for mode in ("analysis", "experiment", "verify", "full"):
            conn.execute("UPDATE tasks SET mode=? WHERE id='t1'", (mode,))
        for bad in ("UPDATE tasks SET mode='otro' WHERE id='t1'", "UPDATE tasks SET max_usd=0 WHERE id='t1'",
                    "UPDATE tasks SET status='raro' WHERE id='t1'"):
            with self.assertRaises(sqlite3.IntegrityError, msg=bad):
                conn.execute(bad)
        conn.rollback()
        conn.close()

    def test_foreign_keys_to_tasks_keep_working(self):
        conn = init_db(self.path)
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO gates (task_id, gate, status, requested_at) VALUES ('no-existe', 'GATE-PLAN', 'pending', 'x')")
        conn.rollback()
        conn.close()

    def test_backup_is_a_faithful_v5_copy(self):
        init_db(self.path).close()
        backups = list((self.dir / "backup").glob("domain.v5.*.sqlite"))
        self.assertEqual(len(backups), 1)
        b = sqlite3.connect(backups[0])
        self.assertEqual((schema_version(b), snapshot(b)), (5, self.before))
        self.assertEqual(b.execute("SELECT id, mode, max_usd, requirement_sha256 FROM tasks ORDER BY id").fetchall(), self.extra)
        self.assertEqual(b.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        b.close()

    def test_migrated_schema_equals_fresh_v6_schema(self):
        migrated, fresh = init_db(self.path), init_db(self.dir / "fresh.sqlite")
        self.assertEqual(table_shapes(migrated), table_shapes(fresh))
        migrated.close()
        fresh.close()

    def test_failure_rolls_back_everything_and_can_be_retried(self):
        with mock.patch.object(migrations, "_V6_TASKS", "CREATE TABLE tasks_new (id TEXT PRIMARY KEY, CHECK (columna_que_no_existe > 0))"):
            with self.assertRaises(sqlite3.OperationalError):
                init_db(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(schema_version(conn), 5)
        self.assertEqual(snapshot(conn), self.before)
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='tasks_new'").fetchone())
        with self.assertRaises(sqlite3.IntegrityError):                                     # sigue siendo el esquema v5
            conn.execute("UPDATE tasks SET mode='verify' WHERE id='t1'")
        conn.rollback()
        conn.close()
        init_db(self.path).close()                                                          # reintento correcto

    def test_a_migration_that_would_alter_data_is_reverted(self):
        real = migrations._extra_digest
        calls = {"n": 0}

        def lying(conn):
            calls["n"] += 1
            return real(conn) if calls["n"] == 1 else "otro-digest"
        with mock.patch.object(migrations, "_extra_digest", lying):
            with self.assertRaises(migrations.MigrationError):
                init_db(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(schema_version(conn), 5)
        conn.close()

    def test_idempotent(self):
        init_db(self.path).close()
        init_db(self.path).close()
        self.assertEqual(len(list((self.dir / "backup").glob("*.sqlite"))), 1)

    def test_older_databases_go_all_the_way_to_v6(self):
        from tests.test_migration import make_v2_db
        p = self.dir / "v2.sqlite"
        c = make_v2_db(p)
        seed_v2(c)
        c.close()
        conn = init_db(p)
        self.assertEqual(schema_version(conn), 9)
        conn.close()


if __name__ == "__main__":
    unittest.main()
