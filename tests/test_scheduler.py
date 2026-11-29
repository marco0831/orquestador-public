import asyncio
import unittest

from orquestador.db import tasks as T
from orquestador.graph.nodes import Behavior
from orquestador.graph.state import TaskState
from tests.graphkit import approve_pending, kit, run_to_completion

# Modo experiment: cierra en `done` (en `full` el release es un stub fail-closed desde 9.4b y deja la tarea en `failed`).
EXP = lambda conn: dict(initial_state=lambda tid: TaskState(task_id=tid, mode="experiment"))
WATCH = lambda conn: {**EXP(conn), "watch": True, "watch_poll_s": 0.05}


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_blocks_only_dependents(self):
        async with kit(Behavior(fail_tasks={"A"}), sched_kw=EXP) as k:
            T.create_task(k.conn, "A", "metria", "falla")
            T.create_task(k.conn, "B", "metria", "depende de A", depends_on=("A",))
            T.create_task(k.conn, "D", "metria", "depende de B", depends_on=("B",))
            T.create_task(k.conn, "C", "metria", "independiente")
            st = await run_to_completion(k)
            self.assertEqual(st, {"A": "failed", "B": "blocked", "D": "blocked", "C": "done"})
            self.assertIn("RuntimeError", k.sched.errors["A"])
            self.assertEqual(k.log.count("analista", task="B"), 0)   # B y D nunca arrancaron
            self.assertEqual(k.log.count("analista", task="D"), 0)
            self.assertEqual(k.log.count("analista", task="C"), 1)

    async def test_dependent_waits_for_dependency_done(self):
        async with kit(sched_kw=EXP) as k:
            T.create_task(k.conn, "A", "metria", "a")
            T.create_task(k.conn, "B", "metria", "b", depends_on=("A",))
            st = await k.sched.run_until_idle()
            self.assertEqual((st["A"], st["B"]), ("waiting_gate", "pending"))
            st = await run_to_completion(k)
            self.assertEqual((st["A"], st["B"]), ("done", "done"))
            ev = k.log.entries()
            a_release = next(e["t"] for e in ev if e["task"] == "A" and e["node"] == "cierre"
                             and e["event"] == "end")
            b_start = next(e["t"] for e in ev if e["task"] == "B" and e["node"] == "analista")
            self.assertGreater(b_start, a_release)

    async def test_a_done_task_keeps_its_final_detail_for_the_run_table(self):
        """9.7: la tabla de `run` muestra el detalle de las tareas `done` (antes solo mostraba errores, y quedaba vacío)."""
        async with kit(sched_kw=EXP) as k:
            T.create_task(k.conn, "A", "metria", "a")
            st = await run_to_completion(k)
            self.assertEqual(st["A"], "done")
            self.assertEqual(k.sched.details["A"], "experimento cerrado: rama local sin publicar")
            self.assertNotIn("A", k.sched.errors)

    async def test_priority_order(self):
        async with kit(limit=1) as k:
            T.create_task(k.conn, "lo", "metria", "x", priority=1)
            T.create_task(k.conn, "hi", "metria", "x", priority=9)
            T.create_task(k.conn, "mid", "metria", "x", priority=5)
            await k.sched.run_until_idle()
            self.assertEqual(k.sched.started_order, ["hi", "mid", "lo"])

    async def test_global_concurrency_never_exceeded(self):
        async with kit(Behavior(delays={"analista": 0.3}), limit=2) as k:
            for i in range(5):
                T.create_task(k.conn, f"t{i}", "metria", "x")
            await k.sched.run_until_idle()
            self.assertEqual(k.sched.max_seen_running, 2)
            ev = [e for e in k.log.entries() if e["node"] == "analista"]
            marks = sorted([(e["t"], 1 if e["event"] == "start" else -1) for e in ev])
            cur = peak = 0
            for _, d in marks:
                cur += d
                peak = max(peak, cur)
            self.assertLessEqual(peak, 2)

    async def test_waiting_gate_frees_slot(self):
        async with kit(limit=1) as k:
            for i in range(3):
                T.create_task(k.conn, f"t{i}", "metria", "x")
            st = await k.sched.run_until_idle()
            self.assertEqual(set(st.values()), {"waiting_gate"})

    async def test_retry_limit_sets_waiting_human_gate(self):
        from orquestador.graph.nodes import NEVER
        async with kit(Behavior(reject_reviews=NEVER), max_retries=2) as k:
            T.create_task(k.conn, "t1", "metria", "x")
            await k.sched.run_until_idle()
            await approve_pending(k)
            st = await k.sched.run_until_idle()
            self.assertEqual(st["t1"], "waiting_gate")
            self.assertEqual(T.latest_gate(k.conn, "t1")[1], "HUMAN-INTERVENTION")
            self.assertEqual(k.log.count("implementer"), 3)
            await approve_pending(k, "rejected")
            st = await k.sched.run_until_idle()
            self.assertEqual(st["t1"], "cancelled")

    async def test_cancelled_dependency_blocks_dependents(self):
        async with kit() as k:
            T.create_task(k.conn, "A", "metria", "a")
            T.create_task(k.conn, "B", "metria", "b", depends_on=("A",))
            await k.sched.run_until_idle()
            await approve_pending(k, "rejected")
            st = await k.sched.run_until_idle()
            self.assertEqual((st["A"], st["B"]), ("cancelled", "blocked"))

    async def test_watch_resumes_after_gate_without_a_second_run(self):
        """10b: un solo `run_until_idle` con watch reanuda tras cada approve (GATE-PLAN y GATE-CIERRE) hasta `done`."""
        async with kit(sched_kw=WATCH) as k:
            T.create_task(k.conn, "A", "metria", "a")

            async def human():
                for _ in range(80):
                    await asyncio.sleep(0.05)
                    await approve_pending(k)
                    if T.statuses(k.conn).get("A") in ("done", "failed", "cancelled", "blocked"):
                        return
                raise AssertionError("la tarea no terminó bajo watch")

            st, _ = await asyncio.gather(k.sched.run_until_idle(), human())
            self.assertEqual(st["A"], "done")
            self.assertGreaterEqual(k.log.count("cierre", task="A"), 1)

    async def test_watch_with_only_ignores_other_tasks_and_exits(self):
        """Con `only={"A"}`, B ni arranca; al terminar A el watch sale aunque B siga `pending`."""
        async with kit(sched_kw=lambda c: {**WATCH(c), "only": {"A"}}) as k:
            T.create_task(k.conn, "A", "metria", "a")
            T.create_task(k.conn, "B", "metria", "b")

            async def human_a():
                for _ in range(80):
                    await asyncio.sleep(0.05)
                    await approve_pending(k, only={"A"})
                    if T.statuses(k.conn).get("A") in ("done", "failed", "cancelled", "blocked"):
                        return
                raise AssertionError("A no terminó bajo watch con only")

            st, _ = await asyncio.gather(k.sched.run_until_idle(), human_a())
            self.assertEqual(st["A"], "done")
            self.assertEqual(st["B"], "pending")                 # fuera de only: nunca se tocó
            self.assertIsNone(T.latest_gate(k.conn, "B"))


if __name__ == "__main__":
    unittest.main()
