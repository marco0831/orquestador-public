import unittest
from datetime import datetime, timedelta, timezone

from langgraph.types import Command

from orquestador.db import tasks as T
from orquestador.gates_api import show_gate
from orquestador.graph.gates import verify_decision
from orquestador.graph.nodes import plan_hash
from orquestador.graph.state import TaskState
from tests.graphkit import kit, run_to_completion

CFG = {"configurable": {"thread_id": "t1"}}
IMPL_DONE = "2026-01-01T00:00:00Z"
LATER = "2026-01-01T00:00:10Z"


def resume(h, decision="approved", by="tester"):
    return Command(resume={"decision": decision, "plan_hash": h, "decided_by": by})


async def at_release_gate(k, task="t1"):
    """Lleva la tarea hasta el interrupt de GATE-RELEASE. Devuelve el plan_hash."""
    T.create_task(k.conn, task, "metria", "x")
    cfg = {"configurable": {"thread_id": task}}
    r = await k.app.ainvoke(TaskState(task_id=task), cfg)
    h = r["__interrupt__"][0].value["plan_hash"]
    r = await k.app.ainvoke(resume(h), cfg)
    assert r["__interrupt__"][0].value["gate"] == "GATE-RELEASE"
    return h


def add_impl_run(conn, finished_at, task="t1", rid="r1"):
    conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, "
                 "finished_at) VALUES (?, ?, 'frontend_implementer', 'sonnet', 'medium', 'ok', ?, ?)",
                 (rid, task, IMPL_DONE, finished_at))
    conn.commit()


def add_gate_row(conn, h, status="approved", by="tester", decided_at=LATER, task="t1"):
    gid = T.open_gate(conn, task, "GATE-RELEASE", h)
    if status != "pending":
        T.decide_gate(conn, gid, status, by)
        conn.execute("UPDATE gates SET decided_at=? WHERE id=?", (decided_at, gid))
    conn.commit()
    return gid


class CrossCheckTests(unittest.IsolatedAsyncioTestCase):
    async def finish(self, k, h):
        return await k.app.ainvoke(resume(h), CFG)

    async def assert_stops(self, k, h, fragment):
        r = await self.finish(k, h)
        self.assertEqual(r["status"], "failed")
        self.assertIn("verificación cruzada", r["detail"])
        self.assertIn(fragment, r["detail"])
        self.assertEqual(k.log.count("release"), 0)

    async def test_happy_path_releases(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, IMPL_DONE)
            add_gate_row(k.conn, h)
            r = await self.finish(k, h)
            self.assertEqual(r["status"], "failed")            # la verificación cruzada pasó; el stub de release es fail-closed (9.4b)
            self.assertEqual(r["detail"], "publicación no implementada (9.6); no se publicó nada")
            self.assertEqual(k.log.count("release"), 1)

    async def test_no_gate_row(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, IMPL_DONE)
            await self.assert_stops(k, h, "no hay fila")

    async def test_row_pending_with_forged_resume(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, IMPL_DONE)
            add_gate_row(k.conn, h, status="pending")
            await self.assert_stops(k, h, "no 'approved'")

    async def test_row_rejected_with_forged_approval(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, IMPL_DONE)
            add_gate_row(k.conn, h, status="rejected")
            await self.assert_stops(k, h, "'rejected'")

    async def test_row_hash_differs_from_state(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, IMPL_DONE)
            add_gate_row(k.conn, "f" * 64)
            await self.assert_stops(k, h, "plan_hash de la fila")

    async def test_decided_by_differs(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, IMPL_DONE)
            add_gate_row(k.conn, h, by="otro-usuario")
            await self.assert_stops(k, h, "decided_by")

    async def test_decided_before_last_implementer_run(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, "2026-01-01T00:00:30Z")
            add_gate_row(k.conn, h, decided_at=LATER)      # decidido ANTES de que terminara el implementer
            await self.assert_stops(k, h, "no es posterior")

    async def test_decided_at_equal_is_not_posterior(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, LATER)
            add_gate_row(k.conn, h, decided_at=LATER)
            await self.assert_stops(k, h, "no es posterior")

    async def test_last_run_counts_not_the_first(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_impl_run(k.conn, "2025-12-31T00:00:00Z", rid="r0")
            add_impl_run(k.conn, "2026-01-01T00:00:20Z", rid="r1")   # reintento posterior a la decisión
            add_gate_row(k.conn, h, decided_at=LATER)
            await self.assert_stops(k, h, "no es posterior")

    async def test_unfinished_implementer_run(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            k.conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, "
                           "started_at) VALUES ('rx','t1','frontend_implementer','sonnet','medium',"
                           "'running','2026-01-01T00:00:00Z')")
            k.conn.commit()
            add_gate_row(k.conn, h)
            await self.assert_stops(k, h, "sin terminar")

    async def test_no_implementer_runs(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            add_gate_row(k.conn, h)
            await self.assert_stops(k, h, "no hay runs del implementer")

    async def test_other_agents_runs_do_not_count_as_implementer(self):
        async with kit(cross_check=True) as k:
            h = await at_release_gate(k)
            k.conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, "
                           "started_at, finished_at) VALUES ('ra','t1','analista','sonnet','medium','ok',"
                           "'x','2025-01-01T00:00:00Z')")
            k.conn.commit()
            add_gate_row(k.conn, h)
            await self.assert_stops(k, h, "no hay runs del implementer")

    async def test_other_task_rows_do_not_leak(self):
        async with kit(cross_check=True) as k:
            T.create_task(k.conn, "t2", "metria", "otra")
            add_impl_run(k.conn, IMPL_DONE, task="t2", rid="r2")
            add_gate_row(k.conn, "x", task="t2")
            h = await at_release_gate(k)
            await self.assert_stops(k, h, "no hay fila")

    async def test_scheduler_marks_task_failed_when_cross_check_fails(self):
        async with kit(cross_check=True) as k:
            T.create_task(k.conn, "t1", "metria", "sin runs del implementer")
            st = await run_to_completion(k)
            self.assertEqual(st["t1"], "failed")
            self.assertEqual(k.log.count("release"), 0)

    async def test_scheduler_happy_path_with_implementer_run(self):
        async with kit(cross_check=True) as k:
            def hook(task_id):
                done = (datetime.now(timezone.utc) - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
                k.conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, "
                               "started_at, finished_at) VALUES (?, ?, 'frontend_implementer', 'sonnet', "
                               "'medium', 'ok', ?, ?)", (f"r-{task_id}", task_id, done, done))
                k.conn.commit()
            k.behavior.implementer_hook = hook
            T.create_task(k.conn, "t1", "metria", "completa")
            st = await run_to_completion(k)
            self.assertEqual(st["t1"], "failed")               # 9.4b: release fail-closed
            self.assertEqual(k.log.count("release"), 1)


class PlanFilesHashTests(unittest.IsolatedAsyncioTestCase):
    def test_hash_covers_files_and_ignores_order(self):
        self.assertNotEqual(plan_hash("p", ["a.ts"]), plan_hash("p", ["b.ts"]))
        self.assertNotEqual(plan_hash("p", ["a.ts"]), plan_hash("p", ["a.ts", "b.ts"]))
        self.assertEqual(plan_hash("p", ["a.ts", "b.ts"]), plan_hash("p", ["b.ts", "a.ts"]))
        self.assertNotEqual(plan_hash("p", []), plan_hash("p2", []))

    async def test_state_hash_covers_declared_files_and_show_returns_them(self):
        async with kit() as k:
            T.create_task(k.conn, "t1", "metria", "x")
            await k.sched.run_until_idle()
            info = await show_gate(k.saver, k.conn, "t1")
            self.assertEqual(info["plan_files"], ["src/app/example.ts"])
            self.assertEqual(info["plan_hash"], plan_hash(info["plan"], info["plan_files"]))

    async def test_tampered_plan_files_with_stale_hash_rejected_by_gate_node(self):
        async with kit() as k:
            T.create_task(k.conn, "t1", "metria", "x")
            r = await k.app.ainvoke(TaskState(task_id="t1"), CFG)
            h = r["__interrupt__"][0].value["plan_hash"]
            await k.app.aupdate_state(CFG, {"plan_files": ["src/app/example.ts", "package.json"]})
            r = await k.app.ainvoke(resume(h), CFG)     # hash guardado intacto, pero ya no cubre los archivos
            self.assertEqual(r["status"], "rejected")
            self.assertIn("estado alterado", r["detail"])
            self.assertEqual(k.log.count("implementer"), 0)

    def test_verify_decision_recomputes_hash(self):
        st = TaskState(task_id="t", plan="p", plan_files=["a"], plan_hash=plan_hash("p", ["a"]))
        d = {"decision": "approved", "plan_hash": st.plan_hash, "decided_by": "u"}
        self.assertTrue(verify_decision(d, st)[0])
        st2 = st.model_copy(update={"plan_files": ["a", "b"]})
        self.assertFalse(verify_decision(d, st2)[0])


if __name__ == "__main__":
    unittest.main()
