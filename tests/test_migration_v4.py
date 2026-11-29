import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador.db import migrations
from orquestador.db.domain import connect, init_db, schema_version
import functools as _functools
init_db = _functools.partial(init_db, migrate_v8=True)   # migraciones históricas: llegan a la versión actual (la v8 es explícita)
from orquestador.db.migrations import MigrationError, snapshot
from tests.test_migration_v3 import seed_v2, table_shapes

V3_SQL = (Path(__file__).parent / "fixtures" / "schema_v3.sql").read_text(encoding="utf-8")


def make_v3_db(path: Path):
    """Base v3 REAL (el esquema anterior al diario de nodos)."""
    conn = connect(path)
    conn.executescript(V3_SQL)
    conn.commit()
    return conn


class MigrationV4Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "domain.sqlite"
        conn = make_v3_db(self.path)
        seed_v2(conn)                     # tareas, runs, costos y gates (columnas comunes a v2/v3)
        conn.execute("INSERT INTO file_locks VALUES ('metria', 'src/a.ts', 'src/a.ts', 't2', 'x')")
        conn.commit()
        self.before = snapshot(conn)
        self.locks_before = conn.execute("SELECT * FROM file_locks").fetchall()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_v3_to_v4_adds_the_journal_and_preserves_everything(self):
        conn = init_db(self.path)
        self.assertEqual(schema_version(conn), 9)
        self.assertEqual(snapshot(conn), self.before)
        self.assertEqual(conn.execute("SELECT * FROM file_locks").fetchall(), self.locks_before)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        conn.execute("INSERT INTO node_journal (task_id, node, attempt, event, status, checkpoint_id, head, state_hash, at) "
                     "VALUES ('t1', 'implementer', 1, 'node_end', 'ok', 'c', 'h', 's', 'x')")
        for bad in ("INSERT INTO node_journal (task_id, node, attempt, event, checkpoint_id, head, state_hash, at) "
                    "VALUES ('t1', 'n', 1, 'otro', 'c', 'h', 's', 'x')",
                    "INSERT INTO node_journal (task_id, node, attempt, event, status, checkpoint_id, head, state_hash, at) "
                    "VALUES ('t1', 'n', 1, 'node_end', 'raro', 'c', 'h', 's', 'x')",
                    "INSERT INTO node_journal (task_id, node, attempt, event, checkpoint_id, head, state_hash, at) "
                    "VALUES ('no-existe', 'n', 1, 'node_start', 'c', 'h', 's', 'x')"):
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(bad)
        conn.rollback()
        conn.close()

    def test_backup_before_migrating_is_a_valid_v3_copy(self):
        init_db(self.path).close()
        backups = list((self.dir / "backup").glob("domain.v3.*.sqlite"))
        self.assertEqual(len(backups), 1)
        b = sqlite3.connect(backups[0])
        self.assertEqual(schema_version(b), 3)
        self.assertEqual(snapshot(b), self.before)
        b.close()

    def test_v2_goes_through_v3_to_v4(self):
        from tests.test_migration import make_v2_db
        p = self.dir / "v2.sqlite"
        c = make_v2_db(p)
        seed_v2(c)
        c.close()
        conn = init_db(p)
        self.assertEqual(schema_version(conn), 9)
        conn.close()

    def test_migrated_schema_equals_fresh_v5_schema(self):
        migrated, fresh = init_db(self.path), init_db(self.dir / "fresh.sqlite")
        self.assertEqual(table_shapes(migrated), table_shapes(fresh))
        migrated.close()
        fresh.close()

    def test_failure_rolls_back_and_can_be_retried(self):
        with mock.patch.object(migrations, "_JOURNAL", ["CREATE TABLE node_journal ("]):
            with self.assertRaises(sqlite3.OperationalError):
                init_db(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(schema_version(conn), 3)
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='node_journal'").fetchone())
        self.assertEqual(snapshot(conn), self.before)
        conn.close()
        init_db(self.path).close()                      # reintento correcto

    def test_idempotent(self):
        init_db(self.path).close()
        init_db(self.path).close()
        self.assertEqual(len(list((self.dir / "backup").glob("*.sqlite"))), 1)


if __name__ == "__main__":
    unittest.main()
