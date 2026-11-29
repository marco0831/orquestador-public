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

V4_SQL = (Path(__file__).parent / "fixtures" / "schema_v4.sql").read_text(encoding="utf-8")


def make_v4_db(path: Path):
    """Base v4 REAL (el esquema anterior a los modos de tarea y GATE-CIERRE)."""
    conn = connect(path)
    conn.executescript(V4_SQL)
    conn.commit()
    return conn


class MigrationV5Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "domain.sqlite"
        conn = make_v4_db(self.path)
        seed_v2(conn)
        conn.execute("INSERT INTO node_journal (task_id, node, attempt, event, status, checkpoint_id, head, state_hash, at) "
                     "VALUES ('t1', 'implementer', 1, 'node_end', 'ok', 'c', 'h', 's', 'x')")
        conn.execute("INSERT INTO file_locks VALUES ('metria', 'src/a.ts', 'src/a.ts', 't2', 'x')")
        conn.commit()
        self.before = snapshot(conn)
        self.journal_before = conn.execute("SELECT * FROM node_journal").fetchall()
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_preserves_all_rows_and_sets_defaults_for_existing_tasks(self):
        conn = init_db(self.path)
        self.assertEqual(schema_version(conn), 9)
        self.assertEqual(snapshot(conn), self.before)
        self.assertEqual(conn.execute("SELECT * FROM node_journal").fetchall(), self.journal_before)
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        rows = conn.execute("SELECT mode, max_usd, requirement_sha256 FROM tasks").fetchall()
        self.assertEqual(set(rows), {("full", None, None)})            # las tareas existentes quedan en modo 'full'
        self.assertEqual(conn.execute("SELECT gate, status FROM gates").fetchall(), [("GATE-PLAN", "approved")])
        conn.close()

    def test_new_constraints_and_the_new_gate(self):
        conn = init_db(self.path)
        conn.execute("UPDATE tasks SET mode='experiment', max_usd=2.0, requirement_sha256='abc' WHERE id='t1'")
        conn.execute("INSERT INTO gates (task_id, gate, status, requested_at) VALUES ('t1', 'GATE-CIERRE', 'pending', 'x')")
        for gate in ("GATE-PLAN", "GATE-RELEASE", "HUMAN-INTERVENTION"):                     # los anteriores siguen
            conn.execute("INSERT INTO gates (task_id, gate, status, requested_at) VALUES ('t1', ?, 'pending', 'x')", (gate,))
        for bad in ("UPDATE tasks SET mode='otro' WHERE id='t1'", "UPDATE tasks SET max_usd=0 WHERE id='t1'",
                    "UPDATE tasks SET max_usd=-1 WHERE id='t1'",
                    "INSERT INTO gates (task_id, gate, status, requested_at) VALUES ('t1', 'GATE-OTRO', 'pending', 'x')"):
            with self.assertRaises(sqlite3.IntegrityError, msg=bad):
                conn.execute(bad)
        conn.execute("UPDATE tasks SET max_usd=NULL WHERE id='t1'")                           # NULL = el tope global
        conn.rollback()
        conn.close()

    def test_backup_is_a_faithful_v4_copy(self):
        init_db(self.path).close()
        backups = list((self.dir / "backup").glob("domain.v4.*.sqlite"))
        self.assertEqual(len(backups), 1)
        b = sqlite3.connect(backups[0])
        self.assertEqual((schema_version(b), snapshot(b)), (4, self.before))
        self.assertEqual(b.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        b.close()

    def test_migrated_schema_equals_fresh_v5_schema(self):
        migrated, fresh = init_db(self.path), init_db(self.dir / "fresh.sqlite")
        self.assertEqual(table_shapes(migrated), table_shapes(fresh))
        migrated.close()
        fresh.close()

    def test_failure_rolls_back_everything_and_can_be_retried(self):
        broken = [*migrations._V5_GATES[:3], "SELECT * FROM tabla_que_no_existe"]
        with mock.patch.object(migrations, "_V5_GATES", broken):
            with self.assertRaises(sqlite3.OperationalError):
                init_db(self.path)
        conn = sqlite3.connect(self.path)
        self.assertEqual(schema_version(conn), 4)
        self.assertEqual(snapshot(conn), self.before)                                   # gates intactas (no se perdió el DROP)
        self.assertNotIn("mode", {r[1] for r in conn.execute("PRAGMA table_info(tasks)")})
        self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='gates_new'").fetchone())
        conn.close()
        init_db(self.path).close()                                                      # reintento correcto

    def test_idempotent(self):
        init_db(self.path).close()
        init_db(self.path).close()
        self.assertEqual(len(list((self.dir / "backup").glob("*.sqlite"))), 1)

    def test_older_databases_go_all_the_way_to_v5(self):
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
