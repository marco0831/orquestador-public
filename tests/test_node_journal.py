"""Criterio 13: bitácora de nodos con escritura (node_start / node_end con hash del worktree) y reanudación sin reejecutar."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from orquestador.config.repos import validate_repos
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.git.repo_manager import RepoManager
from orquestador.graph.nodes import Behavior
from orquestador.graph.wiring import Wiring
from orquestador.journal import NO_WORKTREE, NodeJournal, checkpoint_is_durable, make_git_probe, worktree_state
from orquestador.persistence import open_checkpointer
from orquestador.scheduler import DURABILITY
from tests.gitkit import git, make_env
from tests.graphkit import approve_pending, kit, run_to_completion

HARNESS = str(Path(__file__).parent / "harness_task.py")
ROOT = Path(__file__).resolve().parents[1]


class FakeProbe:
    def __init__(self):
        self.value = ("H1", "hash-0")

    def __call__(self, task_id):
        return self.value


def add_task(conn, tid="t1"):
    conn.execute("INSERT OR IGNORE INTO tasks (id, repo_short, title, status, created_at, updated_at) "
                 "VALUES (?, 'metria', 'x', 'running', 'x', 'x')", (tid,))
    conn.commit()


class JournalUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "d.sqlite")
        add_task(self.conn)
        add_task(self.conn, "t2")
        self.probe = FakeProbe()
        self.j = NodeJournal(self.conn, self.probe)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_start_and_end_record_hashes_attempts_and_checkpoint(self):
        s1 = self.j.start("t1", "implementer", "ck-A")
        self.probe.value = ("H1", "hash-1")
        e1 = self.j.end(s1, "ok")
        s2 = self.j.start("t1", "implementer", "ck-B")
        a, b, c = self.j.row(s1), self.j.row(e1), self.j.row(s2)
        self.assertEqual((a.event, a.attempt, a.state_hash, a.checkpoint_id), ("node_start", 1, "hash-0", "ck-A"))
        self.assertEqual((b.event, b.attempt, b.state_hash, b.status, b.start_id), ("node_end", 1, "hash-1", "ok", s1))
        self.assertEqual((c.attempt, c.state_hash), (2, "hash-1"))
        self.assertEqual(len(self.j.rows("t1", "implementer")), 3)
        self.assertEqual(self.j.rows("t2"), [])

    def test_node_end_can_record_an_error(self):
        e = self.j.end(self.j.start("t1", "unit", "ck"), "error")
        self.assertEqual(self.j.row(e).status, "error")

    def test_fresh_checkpoint_may_run(self):
        self.assertIsNone(self.j.check_resume("t1", "implementer", "ck-A"))

    def test_node_start_without_node_end_blocks_and_reports_equal_or_different_worktree(self):
        self.j.start("t1", "implementer", "ck-A")
        why = self.j.check_resume("t1", "implementer", "ck-A")
        self.assertIn("node_start sin node_end", why)
        self.assertIn("IGUAL", why)
        self.probe.value = ("H1", "hash-CAMBIADO")
        why = self.j.check_resume("t1", "implementer", "ck-A")
        self.assertIn("DIFIERE", why)
        self.assertIn("hash-CAMBIAD"[:12], why)

    def test_node_end_without_checkpoint_blocks_and_compares_with_the_hash_at_the_end(self):
        s = self.j.start("t1", "implementer", "ck-A")
        self.probe.value = ("H1", "hash-fin")
        self.j.end(s, "ok")
        why = self.j.check_resume("t1", "implementer", "ck-A")
        self.assertIn("node_end sin checkpoint", why)
        self.assertIn("IGUAL", why)                       # el worktree actual = el registrado al terminar
        self.probe.value = ("H1", "hash-tras-la-caida")
        self.assertIn("DIFIERE", self.j.check_resume("t1", "implementer", "ck-A"))

    def test_a_legitimate_retry_starts_from_a_new_checkpoint_and_is_not_blocked(self):
        s = self.j.start("t1", "implementer", "ck-A")
        self.j.end(s, "ok")                                # el nodo terminó Y se checkpointeó; luego el reviewer lo rechazó
        self.assertIsNone(self.j.check_resume("t1", "implementer", "ck-B"))

    def test_other_nodes_and_tasks_do_not_interfere(self):
        self.j.start("t1", "implementer", "ck-A")
        self.assertIsNone(self.j.check_resume("t1", "unit", "ck-A"))
        self.assertIsNone(self.j.check_resume("t2", "implementer", "ck-A"))

    def test_parallel_nodes_sharing_a_checkpoint_are_independent(self):
        su = self.j.start("t1", "unit", "ck-P")
        self.j.end(su, "ok")
        self.j.start("t1", "e2e", "ck-P")
        self.assertIn("node_end sin checkpoint", self.j.check_resume("t1", "unit", "ck-P"))
        self.assertIn("node_start sin node_end", self.j.check_resume("t1", "e2e", "ck-P"))

    def test_unknown_checkpoint_fails_closed(self):
        self.assertIn("no se pudo determinar el checkpoint", self.j.check_resume("t1", "implementer", ""))

    def test_the_latest_start_of_the_same_checkpoint_decides(self):
        s = self.j.start("t1", "implementer", "ck-A")
        self.j.end(s, "ok")
        self.j.start("t1", "implementer", "ck-A")          # un 2.º start desde el mismo checkpoint (no debería ocurrir)
        self.assertIn("node_start sin node_end", self.j.check_resume("t1", "implementer", "ck-A"))


class WorktreeStateTests(unittest.TestCase):
    def setUp(self):
        self.e = make_env()
        cfg = validate_repos({
            "workspace": {"root": str(self.e.root), "worktrees_root": str(self.e.wt_root),
                          "forbidden_git_roots": [str(self.e.micro)]},
            "repos": [{"name": "A", "short": "repoa", "path": str(self.e.repo), "base_branch": "dev", "remote": "origin",
                       "forbidden_remotes": ["gitlab"]}]})
        self.rm = RepoManager(cfg)
        self.wt = self.rm.create_worktree("repoa", "t1", "J-1", "cambio").path

    def tearDown(self):
        self.e.tmp.cleanup()

    def state(self):
        return worktree_state(self.rm.guard, self.wt)

    def test_clean_state_is_stable_and_every_kind_of_change_alters_it(self):
        head, clean = self.state()
        self.assertEqual(self.state(), (head, clean))
        seen = {clean}

        def changed(label):
            _, h = self.state()
            self.assertNotIn(h, seen, label)
            seen.add(h)

        (self.wt / "src" / "a.ts").write_text("export const a = 2;\n")
        changed("archivo modificado")
        (self.wt / "src" / "a.ts").write_text("export const a = 3;\n")
        changed("el MISMO archivo con otro contenido")
        (self.wt / "src" / "nuevo.ts").write_text("export {};\n")
        changed("archivo nuevo (no rastreado)")
        (self.wt / "bin.dat").write_bytes(bytes(range(256)))
        changed("archivo binario nuevo")
        (self.wt / "package.json").unlink()
        changed("archivo borrado")
        git(self.wt, "add", "-A")
        _, staged = self.state()
        self.assertIn(staged, seen)                       # preparar (add) no cambia el contenido: mismo estado

    def test_head_change_is_part_of_the_state(self):
        head, _ = self.state()
        git(self.wt, "commit", "--allow-empty", "-m", "otro")
        self.assertNotEqual(self.state()[0], head)

    def test_exempt_directories_do_not_count(self):
        _, clean = self.state()
        (self.wt / "node_modules").mkdir()
        (self.wt / "node_modules" / "x.js").write_text("x")
        (self.wt / ".orchestrator").mkdir()
        (self.wt / ".orchestrator" / "m.md").write_text("m")
        self.assertEqual(self.state()[1], clean)

    def test_same_content_in_two_different_files_is_not_confused(self):
        (self.wt / "a1.txt").write_text("x")
        _, h1 = self.state()
        (self.wt / "a1.txt").unlink()
        (self.wt / "a2.txt").write_text("x")
        self.assertNotEqual(self.state()[1], h1)          # la ruta cuenta, no solo el contenido

    def test_probe_without_worktree(self):
        probe = make_git_probe(self.rm.guard, lambda t: None)
        self.assertEqual(probe("t"), NO_WORKTREE)


class JournalInGraphTests(unittest.IsolatedAsyncioTestCase):
    def parts(self, probe):
        return lambda conn: dict(node_journal=NodeJournal(conn, probe))

    async def test_every_writing_node_is_journaled_and_retries_use_new_checkpoints(self):
        async with kit(Behavior(reject_reviews=1), parts=self.parts(FakeProbe()), max_retries=3) as k:
            T.create_task(k.conn, "J", "metria", "x")
            st = await run_to_completion(k)
            self.assertEqual(st["J"], "failed")                  # 9.4b: release fail-closed
            rows = k.wiring.node_journal.rows("J")
            by_node = {}
            for r in rows:
                by_node.setdefault(r.node, []).append((r.event, r.attempt, r.status))
            self.assertEqual(by_node["implementer"], [("node_start", 1, None), ("node_end", 1, "ok"),
                                                      ("node_start", 2, None), ("node_end", 2, "ok")])
            self.assertEqual(sorted(by_node), ["implementer", "verify_e2e", "verify_unit"])          # solo los nodos CON escritura
            starts = [r for r in rows if r.node == "implementer" and r.event == "node_start"]
            self.assertNotEqual(starts[0].checkpoint_id, starts[1].checkpoint_id)       # reintento legítimo
            self.assertTrue(all(r.checkpoint_id for r in rows))
            self.assertEqual(k.log.count("implementer", "halt-journal"), 0)

    async def test_error_in_a_writing_node_is_journaled_as_error(self):
        async with kit(Behavior(fail_nodes={"implementer"}), parts=self.parts(FakeProbe())) as k:
            T.create_task(k.conn, "E", "metria", "x")
            await k.sched.run_until_idle()
            await approve_pending(k)
            st = await k.sched.run_until_idle()
            self.assertEqual(st["E"], "failed")
            ends = [r for r in k.wiring.node_journal.rows("E") if r.event == "node_end"]
            self.assertEqual([(r.node, r.status) for r in ends], [("implementer", "error")])


class DurabilityTests(unittest.IsolatedAsyncioTestCase):
    """Hallazgo de la caída real: con durabilidad asíncrona el checkpoint de arranque del nodo puede no llegar a disco."""

    async def test_scheduler_uses_sync_durability_on_every_invocation(self):
        self.assertEqual(DURABILITY, "sync")
        seen = []
        async with kit(Behavior(), parts=lambda c: dict(node_journal=NodeJournal(c, FakeProbe()))) as k:
            real = k.app.ainvoke

            async def spy(*a, **kw):
                seen.append(kw.get("durability"))
                return await real(*a, **kw)

            k.app.ainvoke = spy
            T.create_task(k.conn, "D", "metria", "x")
            await run_to_completion(k)
            self.assertTrue(seen)
            self.assertEqual(set(seen), {"sync"})

    async def test_checkpoint_is_durable_only_if_it_is_on_disk(self):
        async with kit(Behavior(), parts=lambda c: dict(node_journal=NodeJournal(c, FakeProbe()))) as k:
            T.create_task(k.conn, "D", "metria", "x")
            await k.sched.run_until_idle()
            cfg = {"configurable": {"thread_id": "D"}}
            snap = await k.app.aget_state(cfg)
            real_id = snap.config["configurable"]["checkpoint_id"]
            self.assertTrue(await checkpoint_is_durable(k.saver, cfg["configurable"], real_id))
            self.assertFalse(await checkpoint_is_durable(k.saver, cfg["configurable"], "no-existe-en-disco"))

    async def test_a_writing_node_refuses_to_start_if_its_checkpoint_is_not_durable(self):
        class NotDurable:                      # un "saver" que no encuentra el checkpoint (como tras una caída con async)
            async def aget_tuple(self, cfg):
                return None

        from orquestador.graph.nodes import make_nodes
        from langchain_core.runnables import RunnableConfig
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "d.sqlite")
            add_task(conn, "N")
            journal = NodeJournal(conn, FakeProbe())
            nodes = make_nodes(Behavior(), Wiring.for_tests(node_journal=journal), NotDurable())
            from orquestador.graph.state import TaskState
            cfg = RunnableConfig(configurable={"thread_id": "N", "checkpoint_map": {"": "ck-1"}})
            out = await nodes["implementer"](TaskState(task_id="N"), cfg)
            self.assertIn("no es durable", out["halt"])
            self.assertEqual(journal.rows("N"), [])             # no se registró node_start: no se lanzó nada
            conn.close()


def run_harness(work, mode):
    return subprocess.run([sys.executable, HARNESS, str(work), mode], cwd=ROOT, capture_output=True, text=True, timeout=120)


def exec_count(work, node, event="start"):
    import json
    p = work / "exec.jsonl"
    es = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x] if p.exists() else []
    return sum(1 for e in es if e["node"] == node and e["event"] == event)


class RealCrashBetweenNodeEndAndCheckpointTests(unittest.TestCase):
    """Caída REAL: el proceso muere (os._exit) justo después de registrar node_end y antes del checkpoint de LangGraph."""

    def crash_then_resume(self, work: Path, modify_between: bool):
        r1 = run_harness(work, "e1")
        self.assertEqual(r1.returncode, 86, r1.stderr)                    # murió donde debía
        db = sqlite3.connect(work / "d.sqlite")
        try:
            rows = db.execute("SELECT event, attempt, status, state_hash FROM node_journal WHERE node='implementer' "
                              "ORDER BY id").fetchall()
        finally:
            db.close()
        self.assertEqual([(e, a, s) for e, a, s, _ in rows], [("node_start", 1, None), ("node_end", 1, "ok")])
        self.assertNotEqual(rows[0][3], rows[1][3])                       # el hash cambió entre node_start y node_end
        self.assertEqual(exec_count(work, "implementer", "end"), 0)       # el nodo nunca llegó a devolver su resultado
        if modify_between:
            (work / "wt" / "a.txt").write_text("v2-editado-a-mano", encoding="utf-8")
        r2 = run_harness(work, "e2")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        return r2

    def check_common(self, work, r2):
        self.assertIn("'T1': 'waiting_gate'", r2.stdout)
        self.assertEqual(exec_count(work, "implementer"), 1, "el implementer se reejecutó")
        self.assertEqual(exec_count(work, "implementer", "halt-journal"), 1)
        self.assertEqual(exec_count(work, "reviewer"), 0)
        db = sqlite3.connect(work / "d.sqlite")
        try:
            gate = db.execute("SELECT gate, status FROM gates WHERE task_id='T1' ORDER BY id DESC LIMIT 1").fetchone()
            n_starts = db.execute("SELECT COUNT(*) FROM node_journal WHERE node='implementer' AND event='node_start'").fetchone()[0]
        finally:
            db.close()
        self.assertEqual(gate, ("HUMAN-INTERVENTION", "pending"))
        self.assertEqual(n_starts, 1)                                    # no se registró un 2.º node_start

    def test_resume_never_reruns_and_reports_unchanged_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            r2 = self.crash_then_resume(Path(d), modify_between=False)
            self.check_common(Path(d), r2)
            halt = next(x for x in r2.stdout.splitlines() if x.startswith("HALT:"))
            self.assertIn("node_end sin checkpoint", halt)
            self.assertIn("IGUAL", halt)

    def test_resume_never_reruns_and_reports_changed_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            r2 = self.crash_then_resume(Path(d), modify_between=True)
            self.check_common(Path(d), r2)
            halt = next(x for x in r2.stdout.splitlines() if x.startswith("HALT:"))
            self.assertIn("node_end sin checkpoint", halt)
            self.assertIn("DIFIERE", halt)


if __name__ == "__main__":
    unittest.main()
