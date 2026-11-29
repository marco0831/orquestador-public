"""Modos de tarea sobre el grafo con nodos stub: analysis / experiment / full, GATE-CIERRE y la regla de final_validator."""
import unittest

from langchain_core.runnables import RunnableConfig

from orquestador.db import tasks as T
from orquestador.graph.nodes import Behavior, make_nodes
from orquestador.graph.state import NodeResult, TaskState
from orquestador.release_check import make_release_verifier
from tests.graphkit import approve_pending, kit, run_to_completion

FULL_ONLY = ("unit", "e2e", "api", "final_validator", "gate_release", "release")


def mode_kit(mode, behavior=None, **kw):
    return kit(behavior, sched_kw=lambda conn: dict(initial_state=lambda tid: TaskState(task_id=tid, mode=mode)), **kw)


def gate_rows(k, tid):
    return [(g, s) for g, s in k.conn.execute("SELECT gate, status FROM gates WHERE task_id=? ORDER BY id", (tid,))]


class ModeFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_analysis_stops_right_after_gate_plan(self):
        async with mode_kit("analysis") as k:
            T.create_task(k.conn, "A", "metria", "a", mode="analysis")
            st = await run_to_completion(k)
            self.assertEqual(st["A"], "done")
            self.assertEqual(gate_rows(k, "A"), [("GATE-PLAN", "approved")])
            self.assertEqual(k.log.count("finish_analysis", "end"), 1)
            for node in ("acquire_locks", "implementer", "build_check", "reviewer", "gate_cierre", "cierre") + FULL_ONLY:
                self.assertEqual(k.log.count(node), 0, node)

    async def test_experiment_closes_through_gate_cierre_and_never_touches_release(self):
        async with mode_kit("experiment") as k:
            T.create_task(k.conn, "E", "metria", "e", mode="experiment")
            st = await run_to_completion(k)
            self.assertEqual(st["E"], "done")
            self.assertEqual(gate_rows(k, "E"), [("GATE-PLAN", "approved"), ("GATE-CIERRE", "approved")])
            for node in ("prepare_worktree", "analista", "acquire_locks", "implementer", "build_check", "reviewer", "cierre"):
                self.assertEqual(k.log.count(node, "end"), 1, node)
            for node in FULL_ONLY:
                self.assertEqual(k.log.count(node), 0, node)
            snap = await k.app.aget_state({"configurable": {"thread_id": "E"}})
            self.assertEqual(snap.values["detail"], "experimento cerrado: rama local sin publicar")

    async def test_full_mode_still_goes_through_release_not_through_cierre(self):
        async with mode_kit("full") as k:
            T.create_task(k.conn, "F", "metria", "f")
            st = await run_to_completion(k)
            self.assertEqual(st["F"], "failed")                    # 9.4b: release fail-closed
            self.assertEqual(gate_rows(k, "F"), [("GATE-PLAN", "approved"), ("GATE-RELEASE", "approved")])
            self.assertEqual((k.log.count("gate_cierre"), k.log.count("cierre")), (0, 0))
            self.assertEqual(k.log.count("release", "end"), 1)

    async def test_rejecting_gate_cierre_cancels_the_experiment(self):
        async with mode_kit("experiment") as k:
            T.create_task(k.conn, "E", "metria", "e", mode="experiment")
            await k.sched.run_until_idle()
            await approve_pending(k)                                        # GATE-PLAN
            await k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(k.conn, "E")[1], "GATE-CIERRE")
            await approve_pending(k, "rejected")
            st = await k.sched.run_until_idle()
            self.assertEqual(st["E"], "cancelled")
            self.assertEqual(k.log.count("cierre"), 0)

    async def test_review_rejections_loop_to_the_implementer_in_experiment_too(self):
        async with mode_kit("experiment", Behavior(reject_reviews=2), max_retries=3) as k:
            T.create_task(k.conn, "E", "metria", "e", mode="experiment")
            st = await run_to_completion(k)
            self.assertEqual(st["E"], "done")
            self.assertEqual(k.log.count("implementer", "end"), 3)
            self.assertEqual(k.log.count("reviewer", "end"), 3)

    async def test_retry_limit_goes_to_human_intervention_in_experiment(self):
        async with mode_kit("experiment", Behavior(reject_reviews=99), max_retries=1) as k:
            T.create_task(k.conn, "E", "metria", "e", mode="experiment")
            await k.sched.run_until_idle()
            await approve_pending(k)
            await k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(k.conn, "E")[1], "HUMAN-INTERVENTION")
            self.assertEqual(k.log.count("gate_cierre"), 0)


class CierreCrossCheckTests(unittest.IsolatedAsyncioTestCase):
    def parts(self, conn):
        return dict(cierre_verifier=make_release_verifier(conn, gate="GATE-CIERRE"))

    def sched_kw(self, conn):
        return dict(initial_state=lambda tid: TaskState(task_id=tid, mode="experiment"))

    async def test_gate_cierre_is_cross_checked_against_the_database(self):
        """Sin un run del implementer en la base, la aprobación de GATE-CIERRE no basta: la verificación cruzada falla."""
        async with kit(Behavior(), parts=self.parts, sched_kw=self.sched_kw) as k:
            T.create_task(k.conn, "E", "metria", "e", mode="experiment")
            st = await run_to_completion(k)
            self.assertEqual(st["E"], "failed")
            detail = (await k.app.aget_state({"configurable": {"thread_id": "E"}})).values["detail"]
            self.assertIn("verificación cruzada", detail)
            self.assertIn("no hay runs del implementer", detail)

    async def test_with_a_finished_implementer_run_before_the_decision_it_closes(self):
        holder = {}

        def start(task_id, node):
            if node == "implementer":
                holder["conn"].execute(
                    "INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, finished_at) "
                    "VALUES (?, ?, 'frontend_implementer', 'haiku', 'low', 'ok', '2026-01-01T00:00:00Z', '2026-01-01T00:00:09Z')",
                    (f"r-{task_id}", task_id))
                holder["conn"].commit()

        async with kit(Behavior(start_hook=start), parts=self.parts, sched_kw=self.sched_kw) as k:
            holder["conn"] = k.conn
            T.create_task(k.conn, "E", "metria", "e", mode="experiment")
            self.assertEqual((await run_to_completion(k))["E"], "done")

    async def test_the_cierre_verifier_reads_its_own_gate_not_the_release_one(self):
        """Una fila GATE-RELEASE aprobada no sirve para cerrar con GATE-CIERRE."""
        async with kit(Behavior(), parts=self.parts, sched_kw=self.sched_kw) as k:
            T.create_task(k.conn, "E", "metria", "e", mode="experiment")
            v = make_release_verifier(k.conn, gate="GATE-CIERRE")
            k.conn.execute("INSERT INTO gates (task_id, gate, plan_hash, status, requested_at, decided_at, decided_by) "
                           "VALUES ('E', 'GATE-RELEASE', 'h', 'approved', 'x', '2026-12-01T00:00:00Z', 'usuario')")
            k.conn.commit()
            ok, why = v(TaskState(task_id="E", plan_hash="h"), {"decided_by": "usuario"})
            self.assertFalse(ok)
            self.assertIn("no hay fila GATE-CIERRE", why)


class FinalValidatorRuleTests(unittest.IsolatedAsyncioTestCase):
    """Regla de la persona responsable: `unit` no ejecutado = NO aprobado (nunca OK ni «no aplica»)."""

    async def validate(self, results):
        node = make_nodes(Behavior())["final_validator"]
        return await node(TaskState(task_id="x", review_ok=True, results=results), RunnableConfig(configurable={}))

    async def test_unit_must_be_executed_and_green(self):
        ok = {"unit": NodeResult(status="ok"), "e2e": NodeResult(status="no_aplica")}
        self.assertNotIn("status", await self.validate(ok))           # aprobado: no pone `failed`
        for label, res in {"sin unit": {}, "no_ejecutado": {"unit": NodeResult(status="no_ejecutado")},
                           "no_aplica": {"unit": NodeResult(status="no_aplica")}}.items():
            with self.subTest(label):
                out = await self.validate(res)
                self.assertEqual(out["status"], "failed")
                self.assertIn("unit no aprobado", out["detail"])
        out = await self.validate({"unit": NodeResult(status="failed")})
        self.assertEqual(out["status"], "failed")
        self.assertIn("unit", out["detail"])

    async def test_a_full_task_whose_unit_was_not_executed_never_opens_gate_release(self):
        async with mode_kit("full", Behavior(unit_not_run=True)) as k:
            T.create_task(k.conn, "F", "metria", "f")
            await k.sched.run_until_idle()
            await approve_pending(k)                                              # GATE-PLAN
            st = await k.sched.run_until_idle()
            self.assertEqual(st["F"], "failed")
            self.assertNotIn("GATE-RELEASE", [g for g, _ in gate_rows(k, "F")])
            self.assertEqual(k.log.count("gate_release"), 0)
            detail = (await k.app.aget_state({"configurable": {"thread_id": "F"}})).values["detail"]
            self.assertIn("unit no aprobado", detail)

    async def test_with_the_unit_executed_the_same_task_reaches_gate_release(self):
        async with mode_kit("full") as k:
            T.create_task(k.conn, "F", "metria", "f")
            await k.sched.run_until_idle()
            await approve_pending(k)
            await k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(k.conn, "F")[1], "GATE-RELEASE")


if __name__ == "__main__":
    unittest.main()
