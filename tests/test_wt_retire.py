"""9.2: `orq wt retire` (servicio, CLI) y las ampliaciones de GitGuard que lo hacen posible. Repos temporales; nunca se toca un repo real."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from orquestador import cli, wt_retire
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import OrchestratorError
from orquestador.git.guard import GitBlocked
from orquestador.git.repo_manager import RepoManager
from orquestador.gates_api import GateError
from orquestador.wt_retire import RetireError, RetireService
from tests.gitkit import git, install_fake_node_modules
from tests import test_repo_manager as trm
from tests.test_repo_manager import RepoManagerBase

SRC = Path(__file__).resolve().parents[1] / "src" / "orquestador"
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
BIN = b"\x00\x01\xffbinario\r\n\x00"


class RetireBase(RepoManagerBase):
    commit_in = trm.PushTests.commit_in

    def setUp(self):
        super().setUp()
        self.rm = RepoManager(self.rm.cfg, sandbox_root=self.e.root / "sandbox")
        self.logs = self.e.root / "logs"
        self.conn = init_db(self.e.root / "domain.sqlite")
        install_fake_node_modules(self.e.repo)
        self.svc = RetireService(self.rm, self.conn, self.logs)

    def tearDown(self):
        self.conn.close()
        super().tearDown()

    def make(self, task="t1", status="done"):
        wt = self.new_wt(task=task, ticket=f"J-{task}", slug="cambio")
        self.rm.link_node_modules(wt)
        T.create_task(self.conn, task, "repoa", "tarea")
        T.set_worktree(self.conn, task, str(wt.path), wt.branch)
        T.set_status(self.conn, task, status)
        return wt

    def dirty(self, wt):
        """Cambios de todos los tipos, con CRLF y binario. Devuelve los bytes esperados."""
        exp = {}
        exp["a"] = b"export const a = 2;\r\nexport const b = 3;\r\n"
        (wt.path / "src" / "a.ts").write_bytes(exp["a"])                    # tracked modificado
        (wt.path / "package.json").unlink()                                 # tracked borrado
        exp["new"] = b"export const n = 1;\r\n"
        (wt.path / "src" / "new.ts").write_bytes(exp["new"])                # sin seguimiento (texto CRLF)
        (wt.path / "blob.bin").write_bytes(BIN)                             # sin seguimiento (binario)
        (wt.path / "dist").mkdir()
        (wt.path / "dist" / "x.js").write_text("ignorado")                  # ignorado (.gitignore: dist/)
        return exp

    def jsonl(self, task="t1"):
        return [json.loads(x) for x in (self.logs / task / "retire.jsonl").read_text(encoding="utf-8").splitlines()]

    def state(self, wt):
        return {"status": git(wt.path, "status", "--porcelain", "--untracked-files=all"),
                "a": (wt.path / "src" / "a.ts").read_bytes(), "junction": os.path.isjunction(wt.path / "node_modules")}


class CleanRetireTests(RetireBase):
    def test_clean_worktree_is_retired_junction_first_and_the_branch_deleted(self):
        wt = self.make()
        canary = wt_retire.canary(self.e.repo)
        res = self.svc.retire("t1")
        self.assertTrue(res["junction_removed"] and res["branch_deleted"] and res["result"] == "ok")
        self.assertFalse(wt.path.exists())
        self.assertEqual(git(self.e.repo, "branch", "--list", "orq/*").strip(), "")
        self.assertEqual((res["canary_before"], res["canary_after"]), (canary, canary))
        self.assertEqual(wt_retire.canary(self.e.repo), canary)
        self.assertTrue((self.e.repo / "node_modules" / "paquete" / "index.js").exists())     # el destino de la junction intacto
        self.assertNotIn("archive", res)
        self.assertEqual(self.jsonl()[-1]["result"], "ok")

    def test_a_branch_with_commits_is_kept_not_forced(self):
        wt = self.make()
        self.commit_in(wt)
        res = self.svc.retire("t1")
        self.assertFalse(res["branch_deleted"])
        self.assertIn(wt.branch, git(self.e.repo, "branch", "--list", "orq/*"))
        self.assertFalse(wt.path.exists())


class DirtyRetireTests(RetireBase):
    def test_dirty_without_save_patch_refuses_lists_and_touches_nothing(self):
        wt = self.make()
        self.dirty(wt)
        before = self.state(wt)
        with self.assertRaises(RetireError) as cm:
            self.svc.retire("t1")
        msg = str(cm.exception)
        for piece in ("src/a.ts", "package.json", "?? src/new.ts", "?? blob.bin", "--save-patch"):
            self.assertIn(piece, msg)
        self.assertEqual(self.state(wt), before)                            # ni siquiera se quitó la junction
        self.assertFalse((self.logs / "t1").exists())

    def test_save_patch_roundtrip_verifies_discards_and_retires(self):
        wt = self.make()
        exp = self.dirty(wt)
        res = self.svc.retire("t1", save_patch=True)
        self.assertEqual(res["result"], "ok")
        self.assertFalse(wt.path.exists())
        z = Path(res["archive"]["path"])
        self.assertEqual(z.parent, self.logs / "t1")
        self.assertEqual(res["archive"]["sha256"], sha(z.read_bytes()))
        self.assertEqual(Path(str(z) + ".sha256").read_text().split()[0], sha(z.read_bytes()))
        with zipfile.ZipFile(z) as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {"tracked.patch", "manifest.json", "untracked/src/new.ts", "untracked/blob.bin"})
            self.assertEqual(zf.read("untracked/blob.bin"), BIN)
            self.assertEqual(zf.read("untracked/src/new.ts"), exp["new"])
            patch = zf.read("tracked.patch")
            manifest = json.loads(zf.read("manifest.json"))
        self.assertIn("dist/", manifest["ignored_not_included"])
        # el patch se reaplica de verdad en un repo temporal (fuera del sandbox del servicio)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d) / "c"
            git(self.e.root, "clone", "-q", "-b", "dev", str(self.e.root / "origin.git"), str(d))
            (d / "p.patch").write_bytes(patch)
            git(d, "apply", "--binary", "p.patch")
            lf = lambda b: b.replace(b"\r\n", b"\n")  # noqa: E731
            self.assertEqual(lf((d / "src" / "a.ts").read_bytes()), lf(exp["a"]))
            self.assertFalse((d / "package.json").exists())
        log = self.jsonl()[-1]
        self.assertTrue(log["verified"])
        self.assertEqual(log["discarded"], {"restored": 2, "untracked_deleted": 2})
        self.assertIn("IGNORADOS", log["ignored_excluded"]["declared"])
        self.assertIn("dist/", log["ignored_excluded"]["entries"])
        self.assertEqual(log["canary_before"], log["canary_after"])
        self.assertEqual(list((self.e.root / "sandbox").iterdir()), [])     # el sandbox se borró

    def test_verification_failure_discards_nothing_and_the_sandbox_is_cleaned(self):
        wt = self.make()
        self.dirty(wt)
        before = self.state(wt)
        failed = subprocess.CompletedProcess(["apply"], 1, "", "no se pudo aplicar")
        with mock.patch.object(self.svc.git, "apply_in_sandbox", return_value=failed):
            with self.assertRaises(RetireError) as cm:
                self.svc.retire("t1", save_patch=True)
        self.assertIn("NO se reaplica", str(cm.exception))
        after = self.state(wt)
        self.assertEqual({k: after[k] for k in ("status", "a")}, {k: before[k] for k in ("status", "a")})   # nada descartado
        self.assertTrue((wt.path / "blob.bin").exists() and (wt.path / "src" / "new.ts").exists())
        self.assertTrue(list((self.logs / "t1").glob("retire-*.zip")))     # lo guardado se conserva
        self.assertEqual(self.jsonl()[-1]["result"], "error")
        self.assertEqual(list((self.e.root / "sandbox").iterdir()), [])
        self.assertTrue(wt.path.exists())

    def test_a_replay_that_does_not_reproduce_the_worktree_is_detected(self):
        wt = self.make()
        self.dirty(wt)
        real = self.svc.git.apply_in_sandbox

        def corrupt(patch, sandbox, **kw):                                   # el reaplicado difiere en contenido, no solo en fines de línea
            r = real(patch, sandbox, **kw)
            with open(Path(sandbox) / "src" / "a.ts", "ab") as f:
                f.write(b"// corrupto\n")
            return r

        with mock.patch.object(self.svc.git, "apply_in_sandbox", side_effect=corrupt):
            with self.assertRaises(RetireError) as cm:
                self.svc.retire("t1", save_patch=True)
        self.assertIn("no reproduce", str(cm.exception))
        self.assertTrue((wt.path / "blob.bin").exists())

    def test_untracked_files_over_the_cap_are_refused_listed_with_size(self):
        wt = self.make()
        (wt.path / "grande1.dat").write_bytes(b"x" * 700)
        (wt.path / "grande2.dat").write_bytes(b"y" * 600)
        svc = RetireService(self.rm, self.conn, self.logs, max_untracked_bytes=1000)
        with self.assertRaises(RetireError) as cm:
            svc.retire("t1", save_patch=True)
        msg = str(cm.exception)
        self.assertIn("grande1.dat  700 B", msg)
        self.assertIn("grande2.dat  600 B", msg)
        self.assertIn("tope", msg)
        self.assertTrue((wt.path / "grande1.dat").exists() and os.path.isjunction(wt.path / "node_modules"))
        self.assertEqual(wt_retire.MAX_UNTRACKED_BYTES, 50 * 1024 * 1024)

    def test_unsupported_states_are_refused(self):
        wt = self.make()
        git(wt.path, "mv", "src/a.ts", "src/b.ts")
        with self.assertRaises(RetireError) as cm:
            self.svc.retire("t1", save_patch=True)
        self.assertIn("estados que el retiro no maneja", str(cm.exception))
        self.assertTrue((wt.path / "src" / "b.ts").exists())

    def test_staged_new_file_is_saved_and_unstaged_then_deleted(self):
        wt = self.make()
        (wt.path / "src" / "nuevo.ts").write_bytes(b"x\r\n")
        git(wt.path, "add", "src/nuevo.ts")
        res = self.svc.retire("t1", save_patch=True)
        self.assertEqual(res["discarded"], {"restored": 1, "untracked_deleted": 1})
        self.assertFalse(wt.path.exists())

    def test_ignored_files_do_not_block_removal_and_are_declared(self):
        wt = self.make()
        (wt.path / "dist").mkdir()
        (wt.path / "dist" / "x.js").write_text("x")
        res = self.svc.retire("t1")                                         # limpio salvo ignorados
        self.assertEqual(res["result"], "ok")
        self.assertFalse(wt.path.exists())
        self.assertIn("dist/", self.jsonl()[-1]["ignored_excluded"]["entries"])


class EolNormalizationTests(RetireBase):
    """El reaplicado compara texto normalizando CRLF/LF (core.autocrlf=true reescribe fines de línea): cuando de verdad hizo falta, se registra.
    Un binario se compara EXACTO."""

    def _lf_in_sandbox(self, rel):
        """Simula a Git reescribiendo fines de línea en el sandbox: tras el `apply` real, convierte CRLF→LF en `rel`."""
        real = self.svc.git.apply_in_sandbox

        def wrapper(patch, sandbox, **kw):
            r = real(patch, sandbox, **kw)
            f = Path(sandbox) / rel
            f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n"))
            return r
        return mock.patch.object(self.svc.git, "apply_in_sandbox", side_effect=wrapper)

    def test_text_verified_through_eol_normalization_is_registered_in_jsonl_and_output(self):
        wt = self.make()
        self.dirty(wt)
        with self._lf_in_sandbox("src/a.ts"):
            res = self.svc.retire("t1", save_patch=True)
        self.assertEqual(res["eol_normalized"], ["src/a.ts"])
        self.assertEqual(res["archive"]["eol_normalized"], ["src/a.ts"])
        self.assertEqual(self.jsonl()[-1]["eol_normalized"], ["src/a.ts"])

    def test_exact_match_registers_an_empty_list_and_a_clean_worktree_too(self):
        wt = self.make("t1")
        self.assertEqual(self.svc.retire("t1")["eol_normalized"], [])
        wt = self.make("t2")
        (wt.path / "src" / "nuevo.txt").write_bytes(b"x")
        res = self.svc.retire("t2", save_patch=True)
        self.assertEqual(res["eol_normalized"], [])
        self.assertEqual(self.jsonl("t2")[-1]["eol_normalized"], [])

    def _tracked_binary(self, wt):
        (wt.path / "data.bin").write_bytes(b"\x00base\r\n\x00")
        git(wt.path, "add", "data.bin")
        git(wt.path, "commit", "-q", "-m", "binario")
        (wt.path / "data.bin").write_bytes(b"\x00cambiado\r\nlinea\r\n\x00")

    def test_a_tracked_binary_is_compared_exactly_and_never_normalized(self):
        wt = self.make()
        self._tracked_binary(wt)
        res = self.svc.retire("t1", save_patch=True)                         # reaplicado idéntico byte a byte
        self.assertEqual(res["eol_normalized"], [])

    def test_a_binary_that_differs_only_in_crlf_is_a_verification_failure(self):
        wt = self.make()
        self._tracked_binary(wt)
        with self._lf_in_sandbox("data.bin"):
            with self.assertRaises(RetireError) as cm:
                self.svc.retire("t1", save_patch=True)
        self.assertIn("no reproduce data.bin", str(cm.exception))
        self.assertEqual((wt.path / "data.bin").read_bytes(), b"\x00cambiado\r\nlinea\r\n\x00")      # nada descartado
        self.assertEqual(self.jsonl()[-1]["result"], "error")


class PreconditionTests(RetireBase):
    def test_only_terminal_tasks(self):
        for st in ("pending", "running", "waiting_gate", "waiting_lock", "blocked"):
            wt = self.make(task=f"x-{st}".replace("_", "-"), status=st)
            with self.assertRaises(RetireError, msg=st):
                self.svc.plan(f"x-{st}".replace("_", "-"))
            self.assertTrue(wt.path.exists())
        for st in ("done", "failed", "cancelled"):
            self.make(task=f"y-{st}", status=st)
            self.svc.plan(f"y-{st}")

    def test_a_task_with_a_running_run_is_refused(self):
        self.make()
        self.conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, attempt, status, started_at) "
                          "VALUES ('r1', 't1', 'x', 'sonnet', 'low', 1, 'running', 'x')")
        self.conn.commit()
        with self.assertRaises(RetireError):
            self.svc.plan("t1")

    def test_unknown_task_and_task_without_worktree(self):
        with self.assertRaises(RetireError):
            self.svc.plan("no-existe")
        T.create_task(self.conn, "t2", "repoa", "x")
        T.set_status(self.conn, "t2", "done")
        with self.assertRaises(RetireError):
            self.svc.plan("t2")

    def test_worktree_must_hang_from_worktrees_root_of_repos_toml(self):
        """Ajuste A: la raíz sale de repos.toml (worktrees_root), no de una suposición `microfronts\\_wt`."""
        self.make()
        for bad in (self.e.root / "otro" / "wt", self.e.micro / "_wt" / "t1", self.e.wt_root, self.e.wt_root.parent):
            bad.mkdir(parents=True, exist_ok=True)
            T.set_worktree(self.conn, "t1", str(bad), self.conn.execute("SELECT branch FROM tasks WHERE id='t1'").fetchone()[0])
            with self.assertRaises(RetireError, msg=str(bad)) as cm:
                self.svc.plan("t1")
            self.assertIn("worktrees_root", str(cm.exception))

    def test_branch_must_be_orq(self):
        wt = self.make()
        T.set_worktree(self.conn, "t1", str(wt.path), "feat/x")
        with self.assertRaises(RetireError):
            self.svc.plan("t1")

    def test_worktree_on_another_branch_is_refused(self):
        wt = self.make()
        git(wt.path, "checkout", "-b", "orq/otra")
        with self.assertRaises(RetireError):
            self.svc.plan("t1")

    def test_a_worktree_that_changed_after_planning_aborts(self):
        wt = self.make()
        plan = self.svc.plan("t1")
        (wt.path / "intruso.txt").write_text("x")
        with self.assertRaises(RetireError):
            self.svc.execute(plan)
        self.assertTrue((wt.path / "intruso.txt").exists())


class CanaryTests(RetireBase):
    def _flip_after(self, n_good):
        calls = {"n": 0}
        real = wt_retire.canary

        def canary(p):
            calls["n"] += 1
            c = real(p)
            return c if calls["n"] <= n_good else {**c, "entries": (c["entries"] or 0) + 1}
        return canary

    def test_a_canary_change_after_removing_the_junction_aborts_before_saving_or_discarding(self):
        wt = self.make()
        self.dirty(wt)
        with mock.patch.object(wt_retire, "canary", self._flip_after(1)):
            with self.assertRaises(RetireError) as cm:
                self.svc.retire("t1", save_patch=True)
        self.assertIn("CANARIO", str(cm.exception))
        self.assertTrue((wt.path / "blob.bin").exists() and (wt.path / "src" / "new.ts").exists())
        self.assertEqual(list((self.logs / "t1").glob("retire-*.zip")), [])                # abortó antes de guardar nada
        self.assertEqual(self.jsonl()[-1]["result"], "error")

    def test_a_canary_change_at_the_end_is_reported_as_error(self):
        wt = self.make()
        with mock.patch.object(wt_retire, "canary", self._flip_after(2)):
            with self.assertRaises(RetireError) as cm:
                self.svc.retire("t1")
        self.assertIn("CANARIO", str(cm.exception))
        self.assertEqual(self.jsonl()[-1]["result"], "error")


class GuardExtensionTests(RetireBase):
    def test_agent_side_guard_can_not_restore_init_or_apply(self):
        wt = self.make()
        (wt.path / "src" / "a.ts").write_bytes(b"cambiado\r\n")
        g = self.rm.guard                                                    # el guard que reciben los nodos de agentes
        for argv, cwd in ((["restore", "--source=HEAD", "--staged", "--worktree", "--", "src/a.ts"], wt.path),
                          (["restore", "--staged", "--", "src/a.ts"], wt.path),
                          (["init", "-q"], self.e.root / "sandbox"),
                          (["apply", "--binary", str(self.e.root / "sandbox" / "p.patch")], self.e.root / "sandbox")):
            (self.e.root / "sandbox").mkdir(exist_ok=True)
            with self.assertRaises(GitBlocked, msg=" ".join(argv)):
                g.run(argv, cwd)
            with self.assertRaises(GitBlocked, msg=" ".join(argv)):
                g.run_bytes(argv, cwd)
        self.assertEqual((wt.path / "src" / "a.ts").read_bytes(), b"cambiado\r\n")

    def test_agent_side_guard_can_not_use_a_real_repo_inside_the_sandbox(self):
        """Mutación 11: un repo REAL en el sandbox (lo crea la sesión de retiro) tampoco es utilizable con el guard de los nodos."""
        g = self.rm.guard
        d = self.e.root / "sandbox" / "t"
        d.mkdir(parents=True)
        self.assertEqual(g.retire_session().run(["init", "-q"], d).returncode, 0)
        (d / "p.patch").write_bytes(b"")
        for argv in (["apply", "--binary", str(d / "p.patch")], ["status"], ["log"], ["diff"], ["rev-parse", "HEAD"]):
            with self.assertRaises(GitBlocked, msg=" ".join(argv)):
                g.run(argv, d)
            with self.assertRaises(GitBlocked, msg=" ".join(argv)):
                g.run_bytes(argv, d)

    def test_only_the_retire_service_asks_for_a_privileged_session(self):
        users = {p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py")
                 if re.search(r"retire_session|privileged\s*=\s*True", p.read_text(encoding="utf-8"))}
        self.assertEqual(users, {"git/guard.py", "wt_retire.py"})
        for p in list((SRC / "agents").glob("*.py")) + list((SRC / "graph").glob("*.py")):
            self.assertNotIn("retire_session", p.read_text(encoding="utf-8"), p.name)
            self.assertNotIn("wt_retire", p.read_text(encoding="utf-8"), p.name)

    def test_privileged_restore_works_only_with_explicit_paths(self):
        wt = self.make()
        (wt.path / "src" / "a.ts").write_bytes(b"cambiado\r\n")
        s = self.rm.guard.retire_session()
        for bad in (["restore", "."], ["restore", "--source=HEAD", "--staged", "--worktree", "--", "."],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--", "src/*"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--", "../x"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--", "/abs"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--", "C:/x"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--", ":(glob)**"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--", ".git/config"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "src/a.ts"],
                    ["restore", "--source=otra", "--staged", "--worktree", "--", "src/a.ts"],
                    ["restore", "--worktree", "--", "src/a.ts"],
                    ["restore", "--source=HEAD", "--staged", "--worktree", "--", *[f"f{i}" for i in range(201)]]):
            with self.assertRaises(GitBlocked, msg=" ".join(bad[:7])):
                s.run(bad, wt.path)
        self.assertEqual((wt.path / "src" / "a.ts").read_bytes(), b"cambiado\r\n")
        r = s.run(["restore", "--source=HEAD", "--staged", "--worktree", "--", "src/a.ts"], wt.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(git(wt.path, "status", "--porcelain"), "")

    def test_restore_is_refused_in_the_main_checkout_even_when_privileged(self):
        s = self.rm.guard.retire_session()
        with self.assertRaises(GitBlocked):
            s.run(["restore", "--staged", "--", "src/a.ts"], self.e.repo)

    def test_the_other_destructive_commands_stay_blocked_even_in_a_retire_session(self):
        wt = self.make()
        s = self.rm.guard.retire_session()
        for argv in (["clean", "-fd"], ["clean", "-n"], ["worktree", "remove", "--force", str(wt.path)], ["reset", "--hard"],
                     ["checkout", "--", "."], ["branch", "-D", wt.branch], ["push", "--force", "origin", "HEAD"], ["apply", "x.patch"],
                     ["rebase", "dev"], ["stash", "push"]):
            with self.assertRaises(GitBlocked, msg=" ".join(argv)):
                s.run(argv, wt.path)

    def test_sandbox_init_and_apply_are_confined(self):
        wt = self.make()
        sb = self.e.root / "sandbox"
        s = self.rm.guard.retire_session()
        for cwd in (self.e.repo, wt.path, self.e.micro, self.e.root, sb):          # init fuera del sandbox (o en su raíz) se bloquea
            cwd.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(GitBlocked, msg=str(cwd)):
                s.run(["init", "-q"], cwd)
        with self.assertRaises(GitBlocked):
            s.run(["init", "-q", "--bare"], sb / "x")
        d = sb / "t"
        d.mkdir()
        self.assertEqual(s.run(["init", "-q"], d).returncode, 0)
        (d / "p.patch").write_bytes(b"diff --git a/f b/f\nnew file mode 100644\n--- /dev/null\n+++ b/f\n@@ -0,0 +1 @@\n+x\n")
        for argv in (["apply", "--binary", "--directory=x", str(d / "p.patch")], ["apply", str(d / "p.patch")],
                     ["apply", "--binary", str(self.e.root / "fuera.patch")], ["apply", "--binary", "--unsafe-paths", str(d / "p.patch")],
                     ["status"], ["add", "-A"], ["commit", "-m", "x"], ["config", "--list"], ["fetch", "origin"]):
            with self.assertRaises(GitBlocked, msg=" ".join(argv)):
                s.run(argv, d)
        self.assertEqual(s.run(["apply", "--binary", "--check", str(d / "p.patch")], d).returncode, 0)
        self.assertEqual(s.run(["apply", "--binary", str(d / "p.patch")], d).returncode, 0)
        self.assertTrue((d / "f").exists())

    def test_sandbox_root_must_be_outside_microfronts_wt_and_repos(self):
        cfg = self.rm.cfg
        for bad in (self.e.wt_root / "sb", self.e.micro / "sb", self.e.repo / "sb", self.e.wt_root, self.e.micro):
            with self.assertRaises(OrchestratorError, msg=str(bad)):
                RepoManager(cfg, sandbox_root=bad)
        RepoManager(cfg, sandbox_root=self.e.root / "ok-sandbox")

    def test_diff_binary_is_allowed_for_reading_and_restore_needs_no_sandbox(self):
        wt = self.make()
        (wt.path / "blob.bin").write_bytes(BIN)
        git(wt.path, "add", "blob.bin")
        r = self.rm.guard.run_bytes(["diff", "--binary", "HEAD"], wt.path)
        self.assertEqual(r.returncode, 0)
        self.assertIn(b"GIT binary patch", r.stdout)
        self.assertIsInstance(r.stdout, bytes)


class _ConnProxy:
    """La CLI cierra la conexión al terminar: la prueba la reutiliza."""
    def __init__(self, c):
        self._c = c

    def __getattr__(self, n):
        return getattr(self._c, n)

    def close(self):
        pass


class CliTests(RetireBase):
    def _run(self, task, typed, tty=True, save=False):
        printed = []
        lc = mock.patch.object(cli.paths, "logs_dir", lambda h=None: self.logs)
        with mock.patch.object(cli, "stdin_is_real_console", lambda: tty), mock.patch.object(cli, "_repo_manager", lambda *a, **k: self.rm), \
                mock.patch.object(cli, "init_db", lambda p: _ConnProxy(self.conn)), mock.patch("builtins.input", lambda prompt="": typed), lc, \
                mock.patch.object(cli.console, "print", lambda s="", **k: printed.append(str(s))):
            cli.cmd_wt_retire(task, save)
        return "\n".join(printed)

    def test_force_does_not_exist(self):
        with self.assertRaises(SystemExit):
            cli._parser().parse_args(["wt", "retire", "t1", "--force"])
        a = cli._parser().parse_args(["wt", "retire", "t1", "--save-patch"])
        self.assertEqual((a.cmd, a.action, a.task_id, a.save_patch), ("wt", "retire", "t1", True))

    def test_without_a_real_console_nothing_happens(self):
        wt = self.make()
        with self.assertRaises(GateError):
            self._run("t1", "t1", tty=False)
        self.assertTrue(wt.path.exists())

    def test_the_id_must_be_typed_even_for_a_clean_worktree(self):
        wt = self.make()
        with self.assertRaises(GateError):
            self._run("t1", "otra")
        self.assertTrue(wt.path.exists())
        text = self._run("t1", "t1")
        self.assertFalse(wt.path.exists())
        self.assertIn("Worktree limpio", text)
        self.assertIn("IGNORADOS (NO entran en el patch", text)

    def test_dirty_without_flag_refuses_before_asking_for_the_id(self):
        wt = self.make()
        self.dirty(wt)
        asked = []
        with mock.patch("builtins.input", lambda prompt="": asked.append(prompt) or "t1"):
            with self.assertRaises(RetireError):
                with mock.patch.object(cli, "stdin_is_real_console", lambda: True), mock.patch.object(cli, "_repo_manager", lambda *a, **k: self.rm), \
                        mock.patch.object(cli, "init_db", lambda p: _ConnProxy(self.conn)):
                    cli.cmd_wt_retire("t1", False)
        self.assertEqual(asked, [])
        self.assertTrue((wt.path / "blob.bin").exists())

    def test_save_patch_through_the_cli_reports_archive_and_ignored(self):
        wt = self.make()
        self.dirty(wt)
        text = self._run("t1", "t1", save=True)
        for piece in ("Guardado:", "verificado en sandbox", "sha256", "IGNORADOS", "dist/", "Canario de node_modules idéntico antes y después: True"):
            self.assertIn(piece, text)
        self.assertFalse(wt.path.exists())


if __name__ == "__main__":
    unittest.main()
