"""Paso 1 de la autonomía: sandbox ÚNICO por operación (run --real, gate show|approve|reject, wt retire)."""
import inspect
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from orquestador import cli, paths
from orquestador.git.repo_manager import RepoManager
from orquestador.sandbox import operation_sandbox, rmtree_force, sandbox_base
from tests import realkit as K
from tests.gitkit import git, make_env


class OperationSandboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.dict(os.environ, {"ORQUESTADOR_HOME": self.tmp.name})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_each_operation_gets_its_own_folder_inside_the_shared_base_and_it_is_removed_afterwards(self):
        with operation_sandbox("gate") as d:
            self.assertEqual(d.parent, sandbox_base())
            self.assertTrue(d.name.startswith("gate-") and d.is_dir())
            (d / "orq-index-x").write_text("x")
        self.assertFalse(d.exists())
        self.assertEqual(list(sandbox_base().iterdir()), [])

    def test_it_is_removed_in_a_finally_even_when_the_operation_fails(self):
        with self.assertRaises(RuntimeError), operation_sandbox("run") as d:
            (d / "algo").write_text("x")
            raise RuntimeError("la operación falló")
        self.assertFalse(d.exists())

    def test_read_only_files_like_git_objects_do_not_stop_the_cleanup(self):
        with operation_sandbox("retire") as d:
            f = d / "repo" / ".git" / "objects" / "ab" / "cdef"
            f.parent.mkdir(parents=True)
            f.write_text("objeto")
            os.chmod(f, 0o444)
        self.assertFalse(d.exists())

    def test_two_simultaneous_operations_do_not_share_a_folder_and_closing_one_leaves_the_other_intact(self):
        with operation_sandbox("gate") as a:
            with operation_sandbox("gate") as b:
                self.assertNotEqual(a, b)
                (a / "mio").write_text("a")
                (b / "mio").write_text("b")
            self.assertFalse(b.exists())                                   # la que terminó se borró...
            self.assertEqual((a / "mio").read_text(), "a")                 # ...y la otra sigue entera
        self.assertEqual(list(sandbox_base().iterdir()), [])

    def test_only_simple_operation_names_are_accepted(self):
        for bad in ("", "../x", "a b", "A", "x" * 40, "a/b"):
            with self.subTest(bad), self.assertRaises(ValueError):
                with operation_sandbox(bad):
                    pass

    def test_rmtree_force_removes_what_it_can_and_never_raises(self):
        d = Path(self.tmp.name) / "x"
        (d / "sub").mkdir(parents=True)
        (d / "sub" / "f").write_text("x")
        os.chmod(d / "sub" / "f", 0o444)
        rmtree_force(d)
        self.assertFalse(d.exists())


class ConcurrentTreeTests(unittest.TestCase):
    """Dos operaciones SIMULTÁNEAS calculando el árbol hipotético (índices temporales) no se pisan."""

    def test_two_operations_with_their_own_sandbox_compute_their_trees_at_the_same_time(self):
        envs = [make_env(), make_env()]
        try:
            with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"ORQUESTADOR_HOME": home}):
                with operation_sandbox("gate") as sa, operation_sandbox("run") as sb:
                    rms, wts = [], []
                    for e, sbx in zip(envs, (sa, sb)):
                        rm = RepoManager(K.repo_cfg(e), sandbox_root=sbx)
                        rms.append(rm)
                        wts.append(rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False))
                    expected = [git(w.path, "rev-parse", "HEAD^{tree}").strip() for w in wts]
                    results, errors = [[], []], []

                    def work(i):
                        try:
                            for _ in range(6):
                                results[i].append(rms[i].would_commit_tree(wts[i]))
                        except Exception as ex:  # noqa: BLE001
                            errors.append(ex)
                    threads = [threading.Thread(target=work, args=(i,)) for i in (0, 1)]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join()
                    self.assertEqual(errors, [])
                    self.assertEqual(results[0], [expected[0]] * 6)
                    self.assertEqual(results[1], [expected[1]] * 6)
                    for sbx in (sa, sb):                                  # ningún índice temporal quedó en su carpeta
                        self.assertEqual([p.name for p in sbx.glob("orq-index-*")], [])
                self.assertEqual(list(sandbox_base().iterdir()), [])
        finally:
            for e in envs:
                e.tmp.cleanup()


class CliUsesUniqueSandboxesTests(unittest.TestCase):
    def test_the_repo_manager_session_gives_a_unique_sandbox_and_removes_it(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"ORQUESTADOR_HOME": home}):
            with cli._repo_manager_session("gate") as rm1, cli._repo_manager_session("gate") as rm2:
                s1, s2 = rm1.guard.p.sandbox_root, rm2.guard.p.sandbox_root
                self.assertNotEqual(s1, s2)
                self.assertEqual((s1.parent, s2.parent), (sandbox_base(), sandbox_base()))
                self.assertTrue(s1.is_dir() and s2.is_dir())
            self.assertFalse(s1.exists() or s2.exists())
            with self.assertRaises(KeyError), cli._repo_manager_session("retire") as rm:
                s = rm.guard.p.sandbox_root
                raise KeyError("falló")
            self.assertFalse(s.exists())

    def test_plain_repo_manager_has_no_sandbox_for_commands_that_do_not_need_one(self):
        self.assertIsNone(cli._repo_manager().guard.p.sandbox_root)

    def test_run_gate_and_wt_retire_each_use_a_unique_sandbox_and_clean_it_in_a_finally(self):
        src = inspect.getsource(cli)
        self.assertNotIn('tmp_dir() / "retire"', src)                           # ya no hay una carpeta fija compartida
        for name, needle in (("cmd_wt_retire", '_repo_manager_session("retire")'), ("_gate", '_repo_manager_session("gate")'),
                             ("_run_scheduler", 'operation_sandbox("run")')):
            body = inspect.getsource(getattr(cli, name))
            self.assertIn(needle, body, name)
            self.assertIn("stack.close()", body.split("finally:")[-1], name)    # el borrado va en el finally
        self.assertIn("ExitStack", inspect.getsource(cli.cmd_wt_retire))


if __name__ == "__main__":
    unittest.main()
