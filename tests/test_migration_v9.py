"""Etapa 12 F3a: migración v8 -> v9 (tabla task_write_grants), permiso de escritura por tarea y guard de repos de solo lectura."""
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from orquestador.config.repos import check_task_mode, load_repos
from orquestador.db import tasks as T
from orquestador.db.domain import init_db, schema_version
from orquestador.db.migrations import snapshot
from orquestador.errors import OrchestratorError
from orquestador.git.guard import GitBlocked
from orquestador.git.repo_manager import build_guard
from tests.graphkit import CONFIG

V9_DROP = "DROP TRIGGER task_write_grants_no_update; DROP TRIGGER task_write_grants_no_delete; DROP TABLE task_write_grants; "


class MigrationV9Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.path = self.d / "domain.sqlite"
        conn = init_db(self.path)
        T.create_task(conn, "t1", "be-candidate", "x", mode="analysis")
        conn.executescript(V9_DROP + "UPDATE schema_version SET version = 8;")
        conn.commit()
        conn.close()

    def tearDown(self):
        self._tmp.cleanup()

    def test_v8_is_refused_without_the_flag_before_any_backup(self):
        with self.assertRaises(OrchestratorError) as e:
            init_db(self.path)
        self.assertIn("etapa12_migrate_v9", str(e.exception))
        self.assertFalse((self.d / "backup").exists())

    def test_migration_adds_only_the_table_keeps_rows_and_backs_up(self):
        c = sqlite3.connect(self.path)
        before = snapshot(c)
        c.close()
        conn = init_db(self.path, migrate_v9=True)
        try:
            self.assertEqual(schema_version(conn), 9)
            self.assertEqual(snapshot(conn), before)
            self.assertTrue(any(p.name.startswith("domain.v8.") for p in (self.d / "backup").glob("*.sqlite")))
        finally:
            conn.close()

    def test_a_grant_is_immutable_and_unique_per_task(self):
        conn = init_db(self.path, migrate_v9=True)
        try:
            self.assertIsNone(T.write_grant(conn, "t1"))
            T.grant_write(conn, "t1", "be-candidate", "persona")
            self.assertEqual(T.write_grant(conn, "t1"), "be-candidate")
            for stmt in ("UPDATE task_write_grants SET repo_short='be-iam'", "DELETE FROM task_write_grants"):
                with self.assertRaises(sqlite3.DatabaseError, msg=stmt) as ex:
                    conn.execute(stmt)
                self.assertIn("inmutable", str(ex.exception))
            with self.assertRaises(sqlite3.IntegrityError):
                T.grant_write(conn, "t1", "be-iam", "persona")
        finally:
            conn.close()


class AllowWriteRuleTests(unittest.TestCase):
    def setUp(self):
        self.repos = load_repos(CONFIG / "repos.toml")
        self.be = next(r for r in self.repos.repos if r.short == "be-candidate")

    def test_a_read_only_repo_needs_the_grant_of_that_same_repo(self):
        self.assertIn("SOLO LECTURA", check_task_mode(self.be, "verify"))
        self.assertIn("SOLO LECTURA", check_task_mode(self.be, "verify", "be-iam"))
        self.assertIsNone(check_task_mode(self.be, "verify", "be-candidate"))
        self.assertIsNone(check_task_mode(self.be, "analysis"))
        self.assertIn("no admite", check_task_mode(self.be, "full", "be-candidate"))

    def test_guard_allows_only_worktree_metadata_on_a_read_only_checkout(self):
        g = build_guard(self.repos)
        top = str(self.be.path)
        kind = g._kind(g._toplevel(self.be.path))
        self.assertEqual(kind, "readonly")
        wt = str(self.repos.workspace.worktrees_root / "be-candidate-t1")
        g._allowlist(["worktree", "add", "--no-track", "-b", "orq/exp-t1", wt, "origin/dev"], kind)
        g._allowlist(["fetch", "origin"], kind)
        g._allowlist(["config", "branch.orq/exp-t1.remote", "origin"], kind)
        for argv in (["add", "-A"], ["commit", "-m", "x"], ["push", "origin", "HEAD:refs/heads/dev"], ["worktree", "add", "x"]):
            with self.assertRaises(GitBlocked, msg=argv):
                g._allowlist(argv, kind)
        self.assertTrue(top)


if __name__ == "__main__":
    unittest.main()
