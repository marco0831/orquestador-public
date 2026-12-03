import tempfile
import unittest
from pathlib import Path

from orquestador.cancel import cancel_task
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import GateError
from orquestador.locks import FileLockManager


class CancelTaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.conn = init_db(Path(self.tmp.name) / "domain.sqlite")
        self.addCleanup(self.conn.close)
        T.create_task(self.conn, "A", "metria", "atascada")
        T.set_worktree(self.conn, "A", "C:/wt/A", "orq/A")
        FileLockManager(self.conn).try_acquire("A", "metria", ["src/a.ts", "src/b.ts"])
        T.set_status(self.conn, "A", "waiting_gate")

    def _locks(self):
        return self.conn.execute("SELECT COUNT(*) FROM file_locks WHERE task_id='A'").fetchone()[0]

    def test_cancels_waiting_gate_and_frees_locks(self):
        self.assertEqual(self._locks(), 4)   # src/a.ts y src/b.ts + sus .spec.ts derivados (with_derived_specs)
        res = cancel_task(self.conn, "A")
        self.assertEqual(T.get_status(self.conn, "A"), "cancelled")
        self.assertEqual(self._locks(), 0)
        self.assertEqual(res["freed_locks"], 4)

    def test_keeps_branch_and_worktree(self):
        res = cancel_task(self.conn, "A")
        meta = T.get_meta(self.conn, "A")
        self.assertEqual((meta.branch, meta.worktree_path), ("orq/A", "C:/wt/A"))
        self.assertEqual((res["branch"], res["worktree"]), ("orq/A", "C:/wt/A"))

    def test_rejects_terminal_tasks(self):
        for st in ("done", "failed", "blocked", "cancelled"):
            T.set_status(self.conn, "A", st)
            with self.assertRaises(GateError, msg=st):
                cancel_task(self.conn, "A")
            self.assertEqual(T.get_status(self.conn, "A"), st)

    def test_second_cancel_rejected(self):
        cancel_task(self.conn, "A")
        with self.assertRaises(GateError):
            cancel_task(self.conn, "A")

    def test_unknown_id_rejected(self):
        with self.assertRaises(GateError):
            cancel_task(self.conn, "NOPE")


if __name__ == "__main__":
    unittest.main()
