import sqlite3
import tempfile
import unittest
from pathlib import Path

from orquestador.db.domain import init_db, schema_version

TS = "2026-01-01T00:00:00Z"


def add_task(conn, tid):
    conn.execute(
        "INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at) "
        "VALUES (?, 'metria', 't', 'pending', ?, ?)", (tid, TS, TS))


def add_run(conn, rid, tid, **kw):
    v = dict(alias="sonnet", effort="medium", status="ok")
    v.update(kw)
    conn.execute(
        "INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at) "
        "VALUES (?, ?, 'analista', ?, ?, ?, ?)",
        (rid, tid, v["alias"], v["effort"], v["status"], TS))


class DomainDbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "domain.sqlite"
        self.conn = init_db(self.path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_schema_created(self):
        names = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"schema_version", "tasks", "task_dependencies", "runs",
                         "costs", "gates"} <= names)
        self.assertNotIn("agents", names)
        self.assertEqual(schema_version(self.conn), 9)

    def test_runs_requires_alias_and_effort(self):
        add_task(self.conn, "t1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO runs (id, task_id, agent_name, status, started_at) "
                "VALUES ('r', 't1', 'a', 'ok', ?)", (TS,))

    def test_runs_rejects_forbidden_effort_and_alias(self):
        add_task(self.conn, "t1")
        with self.assertRaises(sqlite3.IntegrityError):
            add_run(self.conn, "r1", "t1", effort="high")
        with self.assertRaises(sqlite3.IntegrityError):
            add_run(self.conn, "r2", "t1", alias="fable")

    def test_invalid_task_status_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at) "
                "VALUES ('x', 'metria', 't', 'bogus', ?, ?)", (TS, TS))

    def test_invalid_gate_rejected(self):
        add_task(self.conn, "t1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO gates (task_id, gate, status, requested_at) "
                "VALUES ('t1', 'GATE-X', 'pending', ?)", (TS,))

    def test_costs_fk_and_not_null(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO costs (run_id, model_id, cost_usd) VALUES ('nope','m',0.1)")
        add_task(self.conn, "t1")
        add_run(self.conn, "r1", "t1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO costs (run_id, model_id, cost_usd) "
                              "VALUES (NULL,'m',0.1)")
        self.conn.execute(
            "INSERT INTO costs (run_id, model_id, cost_usd, cache_read_tokens, "
            "cache_creation_tokens) VALUES ('r1','claude-sonnet-5-5',0.1,5,6)")

    def test_task_dependencies_broken_fk(self):
        add_task(self.conn, "a")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO task_dependencies VALUES ('a', 'fantasma')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO task_dependencies VALUES ('fantasma', 'a')")

    def test_task_dependencies_self_and_duplicate(self):
        add_task(self.conn, "a")
        add_task(self.conn, "b")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO task_dependencies VALUES ('a', 'a')")
        self.conn.execute("INSERT INTO task_dependencies VALUES ('a', 'b')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO task_dependencies VALUES ('a', 'b')")

    def test_init_db_idempotent(self):
        add_task(self.conn, "keep")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.path)
        self.assertEqual(schema_version(self.conn), 9)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
