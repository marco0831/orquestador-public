"""proto.11 (c): commit local del worktree de experiment/verify al cerrar; (d): guardar el diff como evidencia sin retirar."""
import zipfile
from pathlib import Path

from orquestador.auto_retire import try_commit_experiment, try_retire_clean
from orquestador.cancel import cancel_task
from orquestador.db import tasks as T
from tests.gitkit import git
from tests.test_wt_retire import RetireBase


class _Base(RetireBase):
    def make_mode(self, mode, status="done", task="t1"):
        wt = self.new_wt(task=task, ticket=f"J-{task}", slug="cambio")
        self.rm.link_node_modules(wt)
        T.create_task(self.conn, task, "repoa", "tarea", mode=mode)
        T.set_worktree(self.conn, task, str(wt.path), wt.branch)
        T.set_status(self.conn, task, status)
        return wt

    def touch(self, wt):
        (wt.path / "src" / "a.ts").write_bytes(b"export const a = 2;\n")
        (wt.path / "src" / "nuevo.ts").write_bytes(b"export const n = 1;\n")


class ExperimentCommitTests(_Base):
    def test_experiment_dirty_worktree_gets_a_local_commit_and_branch_survives_retire(self):
        wt = self.make_mode("experiment")
        head0 = git(wt.path, "rev-parse", "HEAD").strip()
        self.touch(wt)
        sha = try_commit_experiment(self.svc, self.conn, "t1")
        self.assertTrue(sha)
        self.assertNotEqual(git(wt.path, "rev-parse", "HEAD").strip(), head0)
        self.assertEqual(git(wt.path, "status", "--porcelain", "--untracked-files=all").strip(), "")
        self.assertIn("experimento", git(wt.path, "log", "-1", "--format=%s"))
        detail = try_retire_clean(self.svc, "t1")
        self.assertIn("rama conservada", detail)
        self.assertFalse(wt.path.exists())
        self.assertIn(wt.branch, git(self.e.repo, "branch", "--list", "orq/*"))

    def test_verify_mode_also_commits(self):
        wt = self.make_mode("verify")
        self.touch(wt)
        self.assertTrue(try_commit_experiment(self.svc, self.conn, "t1"))

    def test_full_and_analysis_modes_do_nothing(self):
        for i, mode in enumerate(("full", "analysis")):
            wt = self.make_mode(mode, task=f"m{i}")
            self.touch(wt)
            head0 = git(wt.path, "rev-parse", "HEAD").strip()
            self.assertIsNone(try_commit_experiment(self.svc, self.conn, f"m{i}"))
            self.assertEqual(git(wt.path, "rev-parse", "HEAD").strip(), head0)

    def test_clean_experiment_worktree_does_nothing(self):
        wt = self.make_mode("experiment")
        head0 = git(wt.path, "rev-parse", "HEAD").strip()
        self.assertIsNone(try_commit_experiment(self.svc, self.conn, "t1"))
        self.assertEqual(git(wt.path, "rev-parse", "HEAD").strip(), head0)


class SavePatchOnlyTests(_Base):
    def test_dirty_writes_zip_and_keeps_worktree_untouched(self):
        wt = self.make_mode("full", status="cancelled")
        self.touch(wt)
        before = self.state(wt)
        res = self.svc.save_patch_only("t1")
        z = Path(res["path"])
        self.assertEqual(z.parent, self.logs / "t1")
        with zipfile.ZipFile(z) as zf:
            self.assertIn("tracked.patch", zf.namelist())
            self.assertIn("untracked/src/nuevo.ts", zf.namelist())
        self.assertTrue(wt.path.exists())
        self.assertEqual(self.state(wt), before)
        self.assertTrue(self.jsonl()[-1]["patch_only"])

    def test_clean_returns_none(self):
        self.make_mode("full", status="cancelled")
        self.assertIsNone(self.svc.save_patch_only("t1"))
        self.assertFalse((self.logs / "t1").exists())


class CancelSavesPatchTests(_Base):
    def test_cancel_saves_patch_and_keeps_worktree(self):
        wt = self.make_mode("full", status="running")
        self.touch(wt)
        res = cancel_task(self.conn, "t1", rm=self.rm, logs_dir=self.logs)
        self.assertTrue(res["patch"] and Path(res["patch"]).exists())
        self.assertTrue(wt.path.exists())
        self.assertEqual(T.get_meta(self.conn, "t1").status, "cancelled")

    def test_cancel_clean_worktree_has_no_patch(self):
        self.make_mode("full", status="running")
        res = cancel_task(self.conn, "t1", rm=self.rm, logs_dir=self.logs)
        self.assertIsNone(res["patch"])

    def test_cancel_still_succeeds_if_saving_fails(self):
        wt = self.make_mode("full", status="running")
        self.touch(wt)
        class Boom:
            @property
            def cfg(self):
                raise RuntimeError("boom")
            guard = None
        res = cancel_task(self.conn, "t1", rm=Boom(), logs_dir=self.logs)
        self.assertIsNone(res["patch"])
        self.assertIn("patch_error", res)
        self.assertEqual(T.get_meta(self.conn, "t1").status, "cancelled")
