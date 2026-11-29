import sqlite3
import tempfile
import unittest
from pathlib import Path

from orquestador.db.domain import connect, init_db, schema_version
import functools as _functools
init_db = _functools.partial(init_db, migrate_v8=True)   # migraciones históricas: llegan a la versión actual (la v8 es explícita)

V2_SQL = (Path(__file__).parent / "fixtures" / "schema_v2.sql").read_text(encoding="utf-8")


def make_v2_db(path: Path):
    """Base v2 REAL (el esquema anterior a la Etapa 7), no el esquema actual con retoques."""
    conn = connect(path)
    conn.executescript(V2_SQL)
    conn.commit()
    return conn


V1_GATES = """
DROP TABLE gates;
CREATE TABLE gates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id TEXT NOT NULL REFERENCES tasks(id),
  gate TEXT NOT NULL CHECK (gate IN ('GATE-PLAN','GATE-RELEASE')),
  plan_hash TEXT,
  status TEXT NOT NULL CHECK (status IN ('pending','approved','rejected')),
  requested_at TEXT NOT NULL, decided_at TEXT, decided_by TEXT);
CREATE INDEX idx_gates_task ON gates(task_id);
UPDATE schema_version SET version = 1;
"""


class MigrationTests(unittest.TestCase):
    def test_v1_to_v2_preserves_rows_and_allows_human_gate(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "d.sqlite"
            conn = make_v2_db(p)
            conn.executescript(V1_GATES)
            conn.execute("INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at)"
                         " VALUES ('t', 'm', 't', 'pending', 'x', 'x')")
            conn.execute("INSERT INTO gates (task_id, gate, plan_hash, status, requested_at, "
                         "decided_by) VALUES ('t', 'GATE-PLAN', 'abc', 'approved', 'x', 'usuario')")
            conn.commit()
            with self.assertRaises(sqlite3.IntegrityError):      # v1 no admite el gate humano
                conn.execute("INSERT INTO gates (task_id, gate, status, requested_at) "
                             "VALUES ('t', 'HUMAN-INTERVENTION', 'pending', 'x')")
            conn.rollback()
            self.assertEqual(schema_version(conn), 1)
            conn.close()

            conn = init_db(p)                                    # migra v1 -> v2 -> v3
            self.assertEqual(schema_version(conn), 9)
            self.assertEqual(conn.execute("SELECT gate, plan_hash, decided_by FROM gates")
                             .fetchall(), [("GATE-PLAN", "abc", "usuario")])
            conn.execute("INSERT INTO gates (task_id, gate, status, requested_at) "
                         "VALUES ('t', 'HUMAN-INTERVENTION', 'pending', 'x')")
            conn.execute("PRAGMA foreign_keys=ON")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO gates (task_id, gate, status, requested_at) "
                             "VALUES ('t', 'OTRO', 'pending', 'x')")
            conn.close()
            conn = init_db(p)                                    # idempotente
            self.assertEqual(schema_version(conn), 9)
            conn.close()

    def test_fresh_db_is_v5(self):
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "d.sqlite")
            self.assertEqual(schema_version(conn), 9)
            conn.close()


if __name__ == "__main__":
    unittest.main()
