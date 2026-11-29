"""Etapa 12 F5: tareas ligadas (task_dependencies + 'blocked', sin estado nuevo) y gates §5 (backend/devops siempre humanos)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador import linked as L
from orquestador.agents.contracts import AnalystOutput, ContractViolation
from orquestador.config.scheduler import load_scheduler
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import OrchestratorError
from orquestador.graph.nodes import plan_hash
from orquestador.scheduler import Scheduler

CONFIG = Path(__file__).resolve().parents[1] / "config"
KINDS = {"metria": "frontend", "iam": "backend"}


def analysis(**kw) -> AnalystOutput:
    base = {"summary": "s", "approach": ["a"], "estimated_effort": "small"}
    return AnalystOutput.model_validate({**base, **kw})


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "domain.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def task(self, tid, status="pending", repo="metria"):
        T.create_task(self.conn, tid, repo, tid, mode="verify")
        if status != "pending":
            T.set_status(self.conn, tid, status)

    def gate(self, tid, gate, status="pending"):
        gid = T.open_gate(self.conn, tid, gate, "h" * 64)
        if status != "pending":
            T.decide_gate(self.conn, gid, status, "tester")
        return gid

    def sched(self):
        return Scheduler(self.conn, None, load_scheduler(CONFIG / "scheduler.toml"))


class ContractTests(unittest.TestCase):
    def test_optional_fields_default_to_none(self):
        a = analysis()
        self.assertIsNone(a.needs_backend)
        self.assertIsNone(a.needs_devops)
        L.validate_links(a, {})                                         # sin propuesta no se exige nada

    def test_backend_repo_must_be_kind_backend(self):
        ok = analysis(needs_backend={"repo": "iam", "contract": "GET /x -> XDto", "files": ["src/main/X.java"]})
        L.validate_links(ok, KINDS)
        for kinds, repo in ((KINDS, "metria"), (KINDS, "nope"), ({}, "iam")):
            with self.subTest(repo=repo, kinds=kinds), self.assertRaises(ContractViolation):
                L.validate_links(analysis(needs_backend={"repo": repo, "contract": "c"}), kinds)

    def test_devops_repo_must_exist(self):
        L.validate_links(analysis(needs_devops={"repo": "iam", "file": "docker-compose.yml"}), KINDS)
        with self.assertRaises(ContractViolation):
            L.validate_links(analysis(needs_devops={"repo": "x", "file": "f"}), KINDS)

    def test_extra_fields_are_rejected(self):
        with self.assertRaises(Exception):
            analysis(needs_backend={"repo": "iam", "contract": "c", "otro": 1})


class ProposalTests(unittest.TestCase):
    def test_block_has_exact_command_and_changes_plan_hash(self):
        a = analysis(needs_backend={"repo": "iam", "contract": "POST /y", "files": ["A.java"]},
                     needs_devops={"repo": "iam", "file": "docker-compose.yml"})
        block = L.render_links(a, "T-1")
        self.assertIn("PROPUESTA DE TAREA LIGADA", block)
        self.assertIn("orq tasks create --linked-to T-1 --repo iam --mode verify --allow-write iam --title", block)
        self.assertIn("--requirement-file", block)
        self.assertIn("DEVOPS en iam: docker-compose.yml", block)
        self.assertNotEqual(plan_hash("PLAN", ["a.ts"]), plan_hash("PLAN\n\n" + block, ["a.ts"]))

    def test_no_block_without_needs(self):
        self.assertEqual("", L.render_links(analysis(), "T-1"))


class LinkTests(DbCase):
    def test_pending_origin_goes_blocked_and_waits(self):
        self.task("A")
        self.task("B")
        msg = L.link(self.conn, "A", "B")
        self.assertIn("blocked", msg)
        self.assertEqual("blocked", T.get_status(self.conn, "A"))
        self.assertEqual({"A": ["B"]}, T.dependencies(self.conn))
        self.assertTrue(L.is_waiting(self.conn, "A"))
        self.assertEqual("blocked (esperando B)", L.wait_label(self.conn, "A", "blocked"))

    def test_waiting_gate_origin_keeps_its_status(self):
        self.task("A", "waiting_gate")
        self.gate("A", "GATE-PLAN")
        self.task("B")
        L.link(self.conn, "A", "B")
        self.assertEqual("waiting_gate", T.get_status(self.conn, "A"))

    def test_missing_or_terminal_origin_is_refused(self):
        with self.assertRaises(OrchestratorError):
            L.check_origin(self.conn, "NOPE")
        for st in ("done", "failed", "cancelled", "blocked"):
            with self.subTest(st=st):
                self.task("O-" + st, st)
                with self.assertRaises(OrchestratorError):
                    L.check_origin(self.conn, "O-" + st)


class SchedulerTests(DbCase):
    def setUp(self):
        super().setUp()
        self.task("A")
        self.task("B")
        L.link(self.conn, "A", "B")

    def startable(self):
        return [t for t, _ in self.sched()._startable(set())]

    def test_blocked_origin_is_not_startable_until_cierre_approved(self):
        s = self.sched()
        s._block_dependents()
        self.assertEqual(["B"], self.startable())
        T.set_status(self.conn, "B", "waiting_gate")
        self.gate("B", "GATE-CIERRE", "approved")
        s._block_dependents()
        self.assertEqual("pending", T.get_status(self.conn, "A"))
        self.assertIn("A", self.startable())

    def test_done_dependency_also_releases(self):
        T.set_status(self.conn, "B", "done")
        self.sched()._block_dependents()
        self.assertEqual("pending", T.get_status(self.conn, "A"))

    def test_bad_dependency_means_human_intervention(self):
        for bad in ("cancelled", "failed"):
            with self.subTest(bad=bad):
                T.set_status(self.conn, "B", bad)
                s = self.sched()
                s._block_dependents()
                self.assertEqual("blocked", T.get_status(self.conn, "A"))
                self.assertFalse(L.is_waiting(self.conn, "A"))
                self.assertIn("HUMAN-INTERVENTION", s.errors["A"])
                self.assertIn("intervención humana", L.wait_label(self.conn, "A", "blocked"))
                self.assertNotIn("A", self.startable())

    def test_waiting_origin_does_not_cascade_block_its_dependents(self):
        self.task("C")
        self.conn.execute("INSERT INTO task_dependencies VALUES ('C', 'A')")
        self.conn.commit()
        self.sched()._block_dependents()
        self.assertEqual("pending", T.get_status(self.conn, "C"))

    def test_terminal_blocked_still_cascades(self):
        self.task("X", "failed")
        self.task("Y")
        self.conn.execute("INSERT INTO task_dependencies VALUES ('Y', 'X')")
        self.conn.commit()
        self.sched()._block_dependents()
        self.assertEqual("blocked", T.get_status(self.conn, "Y"))

    def test_approved_gate_of_origin_is_held_until_dependency(self):
        T.set_status(self.conn, "A", "waiting_gate")
        self.gate("A", "GATE-PLAN", "approved")
        self.assertNotIn("A", self.startable())
        T.set_status(self.conn, "B", "done")
        self.assertIn("A", self.startable())

    def test_rejected_gate_of_origin_is_not_held(self):
        T.set_status(self.conn, "A", "waiting_gate")
        self.gate("A", "GATE-PLAN", "rejected")
        self.assertIn("A", self.startable())


class HumanOnlyGateTests(DbCase):
    def test_backend_and_devops_plans_never_auto(self):
        self.task("F")
        front = {"analysis": {"_repo_kind": "frontend"}, "plan_files": ["src/app/a.ts"]}
        self.assertIsNone(L.human_only_reason(self.conn, "F", "GATE-PLAN", front))
        self.assertIsNone(L.human_only_reason(self.conn, "F", "GATE-CIERRE", front))
        back = {"analysis": {"_repo_kind": "backend"}, "plan_files": ["src/main/A.java"]}
        self.assertIsNotNone(L.human_only_reason(self.conn, "F", "GATE-PLAN", back))
        self.assertIsNone(L.human_only_reason(self.conn, "F", "GATE-CIERRE", back))
        dev = {"analysis": {}, "plan_files": ["docker-compose.yml"]}
        self.assertIsNotNone(L.human_only_reason(self.conn, "F", "GATE-PLAN", dev))
        self.assertIsNotNone(L.human_only_reason(self.conn, "F", "GATE-CIERRE", dev))
        nd = {"analysis": {"needs_devops": {"repo": "iam", "file": "x"}}, "plan_files": []}
        self.assertIsNotNone(L.human_only_reason(self.conn, "F", "GATE-CIERRE", nd))

    def test_write_grant_marks_backend(self):
        self.task("G", repo="iam")
        T.grant_write(self.conn, "G", "iam", "tester")
        self.assertIsNotNone(L.human_only_reason(self.conn, "G", "GATE-PLAN", {"analysis": {}}))


class AutoPlanTests(DbCase, unittest.IsolatedAsyncioTestCase):
    async def test_try_auto_plan_and_cierre_skip_human_only(self):
        from orquestador import auto_cierre
        self.task("B", repo="iam")
        vals = {"analysis": {"summary": "s", "estimated_effort": "trivial", "_repo_kind": "backend"}, "plan_files": ["docker/x"],
                "review_ok": True}

        async def fake_show(saver, conn, tid, ev, rd, gate="GATE-PLAN"):
            return {"gate": fake_show.gate, "vals": vals, "plan_hash": "h" * 64}
        with mock.patch("orquestador.gates_api.show_gate", fake_show), \
                mock.patch.object(auto_cierre, "decide", mock.AsyncMock()) as dec:
            fake_show.gate = "GATE-PLAN"
            self.assertFalse(await auto_cierre.try_auto_plan(None, self.conn, "B"))
            fake_show.gate = "GATE-CIERRE"
            self.assertFalse(await auto_cierre.try_auto_cierre(None, self.conn, "B", fingerprint=None))
            dec.assert_not_called()


if __name__ == "__main__":
    unittest.main()
