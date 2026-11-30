"""9.4a.1 (higiene): script de cancelación de tareas fantasma, estado de `ensure_task` y negativa de `run --stub-nodes` contra la base real."""
from orquestador.runner.process import kill_tree_sync as _kill_tree_sync
import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador import cli, paths
from orquestador.db import domain, tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import OrchestratorError
from orquestador.scheduler import Scheduler

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "etapa9_cancel_ghost_tasks.py"
NOW = "2026-11-15T00:00:00Z"


def digest(conn, sql):
    h = hashlib.sha256()
    for r in conn.execute(sql):
        h.update(repr(tuple(r)).encode())
    return h.hexdigest()


class GhostScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.data = self.home / "data"
        self.data.mkdir(parents=True)
        self.db = self.data / "domain.sqlite"
        conn = init_db(self.db)
        add = lambda tid, repo="n/a", status="running", wt=None: conn.execute(
            "INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at, worktree_path) VALUES (?,?,?,?,?,?,?)",
            (tid, repo, tid, status, NOW, NOW, wt))
        for i in range(3):
            add(f"ghost{i}")
        add("real-repo", repo="metria")                      # running pero de un repo real
        add("with-ckpt")                                     # tiene checkpoint
        add("with-wt", wt="C:/x/_wt/a")                      # worktree
        add("in-flight")                                     # run en vuelo
        add("with-gate")                                     # gate
        add("with-lock")                                     # bloqueo
        add("done-one", status="done")
        for tid, st in (("ghost0", "ok"), ("in-flight", "running")):
            conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at) VALUES (?,?,?,?,?,?,?)",
                         (f"run-{tid}", tid, "analista", "haiku", "low", st, NOW))
        conn.execute("INSERT INTO costs (run_id, model_id, cost_usd) VALUES ('run-ghost0', 'm', 0.25)")
        conn.execute("INSERT INTO gates (task_id, gate, status, requested_at) VALUES ('with-gate', 'GATE-PLAN', 'pending', ?)", (NOW,))
        conn.execute("INSERT INTO file_locks VALUES ('metria', 'a.ts', 'a.ts', 'with-lock', ?)", (NOW,))
        conn.commit()
        conn.close()
        c = sqlite3.connect(self.data / "checkpoints.sqlite")
        c.execute("CREATE TABLE checkpoints (thread_id TEXT)")
        c.execute("INSERT INTO checkpoints VALUES ('with-ckpt')")
        c.commit()
        c.close()

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args, home=None):
        env = {**os.environ, "ORQUESTADOR_HOME": str(home or Path(self.tmp.name) / "elsewhere"), "LOCALAPPDATA": str(Path(self.tmp.name) / "local"),
               "PYTHONIOENCODING": "utf-8"}
        p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, encoding="utf-8", env=env)
        return p.returncode, p.stdout + p.stderr

    def statuses(self):
        c = sqlite3.connect(self.db)
        try:
            return dict(c.execute("SELECT id, status FROM tasks"))
        finally:
            c.close()

    def hashes(self):
        c = sqlite3.connect(self.db)
        try:
            return tuple(digest(c, f"SELECT * FROM {t} ORDER BY 1") for t in ("runs", "costs", "gates", "file_locks"))
        finally:
            c.close()

    def test_without_arguments_it_does_nothing(self):
        before = self.statuses()
        code, out = self.run_script()
        self.assertEqual(code, 2)
        self.assertIn("usage", out)
        self.assertEqual(self.statuses(), before)
        self.assertFalse((self.data / "backup").exists())

    def test_the_rehearsal_cancels_only_the_guarded_ghosts_lists_the_rest_and_changes_only_status(self):
        h0 = self.hashes()
        code, out = self.run_script("--db", str(self.db))
        self.assertEqual(code, 0, out)
        self.assertIn("RESULTADO: OK", out)
        st = self.statuses()
        self.assertEqual({k: v for k, v in st.items() if k.startswith("ghost")}, {"ghost0": "cancelled", "ghost1": "cancelled", "ghost2": "cancelled"})
        for tid in ("real-repo", "with-ckpt", "with-wt", "in-flight", "with-gate", "with-lock"):
            self.assertEqual(st[tid], "running", tid)                       # omitidas
            self.assertIn(f"OMITIDA {tid}:", out)
        self.assertEqual(st["done-one"], "done")
        for why in ("repo_short='metria'", "checkpoint", "worktree", "run en vuelo", "gates", "bloqueos de archivos"):
            self.assertIn(why, out)
        self.assertEqual(self.hashes(), h0)                                 # runs, costs, gates (y locks) idénticos
        c = sqlite3.connect(self.db)
        self.assertEqual(c.execute("SELECT updated_at FROM tasks WHERE id='ghost1'").fetchone()[0], NOW)    # solo cambió status
        c.close()

    def test_a_verified_backup_is_left_before_the_change(self):
        self.run_script("--db", str(self.db))
        (b,) = list((self.data / "backup").glob("domain.ghosts.*.sqlite"))
        c = sqlite3.connect(b)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM tasks WHERE status='running'").fetchone()[0], 9)       # el estado de ANTES
        self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        c.close()

    def test_a_second_run_finds_nothing_to_do(self):
        self.run_script("--db", str(self.db))
        code, out = self.run_script("--db", str(self.db))
        self.assertEqual(code, 0)
        self.assertIn("RESULTADO: OK", out)
        self.assertIn("candidatas", out)

    def test_a_failed_check_rolls_everything_back_and_reports_FALLA(self):
        """Un trigger malicioso toca `costs` al actualizar tasks: la comprobación de digests falla y la transacción se revierte."""
        c = sqlite3.connect(self.db)
        c.execute("CREATE TRIGGER evil AFTER UPDATE ON tasks BEGIN UPDATE costs SET cost_usd = cost_usd + 1; END")
        c.commit()
        c.close()
        before = self.statuses()
        code, out = self.run_script("--db", str(self.db))
        self.assertEqual(code, 1)
        self.assertIn("RESULTADO: FALLA", out)
        self.assertIn("[FALLA] runs, costs y gates idénticos", out)
        self.assertIn("Se REVIRTIÓ", out)
        self.assertEqual(self.statuses(), before)
        c = sqlite3.connect(self.db)
        self.assertEqual(c.execute("SELECT cost_usd FROM costs").fetchone()[0], 0.25)
        c.close()

    def test_without_the_checkpoints_file_it_refuses_and_changes_nothing(self):
        (self.data / "checkpoints.sqlite").unlink()
        before = self.statuses()
        code, out = self.run_script("--db", str(self.db))
        self.assertEqual(code, 1)
        self.assertIn("no se puede comprobar la guarda", out)
        self.assertEqual(self.statuses(), before)

    def test_db_pointing_at_the_real_database_is_refused(self):
        local = Path(self.tmp.name) / "local"
        real = local / "orquestador" / "data"
        real.mkdir(parents=True)
        (real / "domain.sqlite").write_bytes(self.db.read_bytes())
        env = {**os.environ, "LOCALAPPDATA": str(local), "PYTHONIOENCODING": "utf-8"}
        env.pop("ORQUESTADOR_HOME", None)
        p = subprocess.run([sys.executable, str(SCRIPT), "--db", str(real / "domain.sqlite")], capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 1)
        self.assertIn("apunta a la base real", p.stdout)

    def test_real_aborts_when_another_instance_holds_the_lock_and_works_otherwise(self):
        holder = ("import sys, time; sys.path.insert(0, sys.argv[2]); from orquestador.instance import InstanceLock; "
                  "l = InstanceLock(sys.argv[1]).acquire(); print('LOCKED', flush=True); time.sleep(300)")
        h = subprocess.Popen([sys.executable, "-c", holder, str(self.data / "orchestrator.lock"), str(ROOT / "src")],
                             stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(h.stdout.readline().strip(), "LOCKED")
            before = self.statuses()
            code, out = self.run_script("--real", home=self.home)
            self.assertEqual(code, 1)
            self.assertIn("Abortado", out)
            self.assertEqual(self.statuses(), before)
        finally:
            _kill_tree_sync(h.pid)
            h.wait(timeout=30)
            h.stdout.close()
        code, out = self.run_script("--real", home=self.home)                                # sin candado vivo, sobre el home temporal
        self.assertEqual(code, 0, out)
        self.assertIn("BASE REAL", out)
        self.assertIn("RESULTADO: OK", out)
        self.assertEqual(self.statuses()["ghost2"], "cancelled")


class AnchorTaskTests(unittest.IsolatedAsyncioTestCase):
    def test_ensure_task_creates_the_anchor_in_a_state_the_scheduler_never_resumes(self):
        conn = init_db(":memory:")
        domain.ensure_task(conn, "probe-1")
        self.assertEqual(conn.execute("SELECT status, repo_short FROM tasks WHERE id='probe-1'").fetchone(), ("cancelled", "n/a"))
        self.assertEqual(domain.ANCHOR_STATUS, "cancelled")
        self.assertIn("cancelled", T.TERMINAL_BAD)
        domain.ensure_task(conn, "probe-1")                                  # idempotente

    def test_ensure_task_does_not_touch_an_existing_row(self):
        conn = init_db(":memory:")
        conn.execute("INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at) VALUES ('x','metria','x','pending',?,?)", (NOW, NOW))
        domain.ensure_task(conn, "x")
        self.assertEqual(conn.execute("SELECT status, repo_short FROM tasks WHERE id='x'").fetchone(), ("pending", "metria"))

    async def test_an_anchor_task_is_never_taken_as_stale_by_the_scheduler(self):
        from tests.graphkit import kit
        from orquestador.graph.nodes import Behavior
        async with kit(Behavior()) as k:
            domain.ensure_task(k.conn, "anchor-1")
            st = await k.sched.run_until_idle()
            self.assertEqual(st["anchor-1"], "cancelled")
            self.assertEqual(k.sched.started_order, [])                       # ni se lanzó
            self.assertEqual(k.log.count("analista"), 0)

    def test_a_real_run_of_an_anchor_is_refused(self):
        conn = init_db(":memory:")
        domain.ensure_task(conn, "anchor-2")
        with self.assertRaises(OrchestratorError) as c:
            cli._validate_real_tasks(conn, ["anchor-2"])
        self.assertIn("'cancelled'", str(c.exception))


class StubRunGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.local = Path(self.tmp.name) / "local"
        self.local.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, **kw):
        e = {k: v for k, v in os.environ.items() if k != "ORQUESTADOR_HOME"}
        e.update(LOCALAPPDATA=str(self.local), **kw)
        return e

    @unittest.skipUnless(os.name == "nt", "la carpeta por defecto sale de %LOCALAPPDATA% solo en Windows")
    def test_is_default_home(self):
        self.assertTrue(paths.is_default_home(self.env()))
        self.assertFalse(paths.is_default_home(self.env(ORQUESTADOR_HOME=str(Path(self.tmp.name) / "otro"))))
        self.assertTrue(paths.is_default_home(self.env(ORQUESTADOR_HOME=str(self.local / "orquestador"))))       # mismo lugar explícito
        self.assertFalse(paths.is_default_home({}))

    def test_stub_without_tasks_against_the_default_home_is_refused_before_touching_anything(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            with self.assertRaises(OrchestratorError) as c:
                cli.cmd_run(stub_nodes=True)
        msg = str(c.exception)
        for needle in ("TODAS las tareas de la base REAL", "ORQUESTADOR_HOME", "--tasks"):
            self.assertIn(needle, msg)
        self.assertEqual(list(self.local.iterdir()), [])                      # ni candado, ni base, ni logs

    def test_through_main_the_refusal_is_a_clear_error_with_exit_1(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            self.assertEqual(cli.main(["run", "--stub-nodes"]), 1)
        self.assertEqual(list(self.local.iterdir()), [])

    def test_with_a_temporary_home_the_stub_run_is_not_refused_by_the_guard(self):
        env = self.env(ORQUESTADOR_HOME=str(Path(self.tmp.name) / "tmp-home"))
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(cli, "bootstrap", side_effect=RuntimeError("llegó al bootstrap")):
            with self.assertRaises(RuntimeError):                              # pasó la guarda: llega hasta el bootstrap
                cli.cmd_run(stub_nodes=True)

    def test_with_tasks_the_stub_run_is_not_refused_even_on_the_default_home(self):
        with mock.patch.dict(os.environ, self.env(), clear=True), mock.patch.object(cli, "bootstrap", side_effect=RuntimeError("llegó al bootstrap")):
            with self.assertRaises(RuntimeError):
                cli.cmd_run(stub_nodes=True, tasks=["T-1"])

    def test_real_mode_is_not_affected_by_the_guard(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            with self.assertRaises(OrchestratorError) as c:
                cli.cmd_run(stub_nodes=False, real=True)
        self.assertIn("--real exige --tasks", str(c.exception))

    def test_max_usd_is_still_only_for_real(self):
        with mock.patch.dict(os.environ, self.env(ORQUESTADOR_HOME=str(Path(self.tmp.name) / "h")), clear=True):
            with self.assertRaises(OrchestratorError) as c:
                cli.cmd_run(stub_nodes=True, max_usd=1.0)
        self.assertIn("--max-usd solo se usa con --real", str(c.exception))


class StubTasksCliWiringTests(unittest.IsolatedAsyncioTestCase):
    """`run --stub-nodes --tasks A` pasa `only={'A'}` al scheduler; un id inexistente se rechaza; sin --tasks no hay restricción (base temporal)."""

    async def run_stub(self, ids):
        from types import SimpleNamespace
        seen = {}

        def fake_build(*a, **kw):
            seen.update(kw)
            raise RuntimeError("capturado")
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"ORQUESTADOR_HOME": d}):
                conn = init_db(paths.domain_db())
                T.create_task(conn, "A", "repoa", "A")
                conn.close()
                with mock.patch("orquestador.git.repo_manager.RepoManager"), \
                        mock.patch("orquestador.graph.production.build_production", fake_build):
                    boot = SimpleNamespace(repos=None, scheduler=None, permissions=None)
                    try:
                        await cli._run_scheduler(boot, None, True, ids)
                    except RuntimeError as e:
                        self.assertEqual(str(e), "capturado")
        return seen

    async def test_only_is_the_listed_ids(self):
        self.assertEqual((await self.run_stub(["A"]))["only"], {"A"})

    async def test_without_tasks_there_is_no_restriction_on_a_temporary_home(self):
        self.assertIsNone((await self.run_stub([]))["only"])

    async def test_an_unknown_id_is_refused(self):
        with self.assertRaises(OrchestratorError) as c:
            await self.run_stub(["NOPE"])
        self.assertIn("no existe(n) la(s) tarea(s): NOPE", str(c.exception))


class StubTasksRestrictionTests(unittest.IsolatedAsyncioTestCase):
    """`--tasks` con `--stub-nodes` limita el scheduler a esos ids (no toca las demás tareas `running`)."""

    async def test_the_scheduler_only_touches_the_listed_tasks(self):
        from tests.graphkit import kit
        from orquestador.graph.nodes import Behavior
        async with kit(Behavior(), sched_kw=lambda conn: dict(only={"A"})) as k:
            for tid in ("A", "B"):
                T.create_task(k.conn, tid, "repoa", tid)
            await k.sched.run_until_idle()
            st = T.statuses(k.conn)
            self.assertEqual(st["A"], "waiting_gate")
            self.assertEqual(st["B"], "pending")


if __name__ == "__main__":
    unittest.main()
