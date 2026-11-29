import unittest
from unittest import mock

from langgraph.types import Command

from orquestador.graph import build as build_mod
from orquestador.graph.nodes import NEVER, Behavior
from orquestador.graph.state import TaskState
from tests.graphkit import kit

CFG = {"configurable": {"thread_id": "t1"}}


def resume(h, decision="approved", by="tester"):
    return Command(resume={"decision": decision, "plan_hash": h, "decided_by": by})


async def start(k):
    r = await k.app.ainvoke(TaskState(task_id="t1"), CFG)
    return r, r["__interrupt__"][0].value


class GraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_s7_gate_node_reexecuted_from_start_previous_not_repeated(self):
        calls = {"gate_plan": 0}
        original = build_mod.gate_plan

        async def counting(state):
            calls["gate_plan"] += 1
            return await original(state)

        with mock.patch.object(build_mod, "gate_plan", counting):
            async with kit() as k:
                _, v = await start(k)
                self.assertEqual(v["gate"], "GATE-PLAN")
                self.assertEqual(calls["gate_plan"], 1)
                await k.app.ainvoke(resume(v["plan_hash"]), CFG)
                self.assertEqual(calls["gate_plan"], 2)          # reejecutado desde su inicio
                self.assertEqual(k.log.count("analista"), 1)     # el nodo previo NO se repite

    async def test_implementer_unreachable_until_gate_resolved(self):
        async with kit() as k:
            _, v = await start(k)
            self.assertEqual(k.log.count("implementer"), 0)
            st = await k.app.aget_state(CFG)
            self.assertEqual(st.next, ("gate_plan",))
            self.assertEqual(k.log.count("implementer"), 0)

    async def test_rejection_stops_task(self):
        async with kit() as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"], "rejected"), CFG)
            self.assertEqual(r["status"], "rejected")
            self.assertEqual(k.log.count("implementer"), 0)

    async def test_wrong_plan_hash_rejected_by_gate_node(self):
        async with kit() as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume("0" * 64), CFG)
            self.assertEqual(r["status"], "rejected")
            self.assertIn("plan_hash", r["detail"])
            self.assertEqual(k.log.count("implementer"), 0)

    async def test_decision_without_decided_by_rejected(self):
        async with kit() as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"], by=""), CFG)
            self.assertEqual(r["status"], "rejected")

    async def test_full_flow_two_gates_done(self):
        async with kit() as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"]), CFG)
            v2 = r["__interrupt__"][0].value
            self.assertEqual(v2["gate"], "GATE-RELEASE")
            self.assertEqual(k.log.count("release"), 0)
            r = await k.app.ainvoke(resume(v2["plan_hash"]), CFG)
            self.assertEqual(r["status"], "failed")            # 9.4b: el release es un stub FAIL-CLOSED (no publica, nunca `done`)
            self.assertEqual(r["detail"], "publicación no implementada (9.6); no se publicó nada")
            self.assertEqual(k.log.count("release"), 1)

    async def test_reviewer_observations_loop_back_then_pass(self):
        async with kit(Behavior(reject_reviews=2)) as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"]), CFG)
            self.assertEqual(r["__interrupt__"][0].value["gate"], "GATE-RELEASE")
            self.assertEqual(k.log.count("implementer"), 3)
            self.assertEqual(k.log.count("reviewer"), 3)

    async def test_retry_limit_triggers_human_intervention(self):
        async with kit(Behavior(reject_reviews=NEVER), max_retries=3) as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"]), CFG)
            h = r["__interrupt__"][0].value
            self.assertEqual(h["gate"], "HUMAN-INTERVENTION")
            self.assertEqual(k.log.count("implementer"), 4)   # 1 + 3 reintentos
            self.assertEqual(k.log.count("reviewer"), 4)
            r = await k.app.ainvoke(resume(h["plan_hash"], "rejected"), CFG)  # abortar
            self.assertEqual(r["status"], "aborted")
            self.assertEqual(k.log.count("unit"), 0)

    async def test_human_retry_resets_counter(self):
        async with kit(Behavior(reject_reviews=NEVER), max_retries=1) as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"]), CFG)
            self.assertEqual(r["__interrupt__"][0].value["gate"], "HUMAN-INTERVENTION")
            self.assertEqual(k.log.count("implementer"), 2)
            r = await k.app.ainvoke(resume(v["plan_hash"]), CFG)     # reintentar
            self.assertEqual(r["__interrupt__"][0].value["gate"], "HUMAN-INTERVENTION")
            self.assertEqual(k.log.count("implementer"), 4)

    async def test_full_runs_its_test_nodes_sequentially_never_in_parallel(self):
        """9.4b: sin ramas paralelas. build -> verify_unit -> verify_e2e -> reviewer -> final_validator, cada uno termina antes de que empiece el siguiente."""
        b = Behavior(delays={"verify_unit": 0.2, "verify_e2e": 0.2})
        async with kit(b) as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"]), CFG)
            ev = {(e["node"], e["event"]): e["t"] for e in k.log.entries()}
            order = ["verify_unit", "verify_e2e", "reviewer", "final_validator"]
            for a, c in zip(order, order[1:]):
                self.assertLessEqual(ev[(a, "end")], ev[(c, "start")], (a, c))
            for gone in ("unit", "e2e", "api"):
                self.assertEqual(k.log.count(gone), 0, gone)
            self.assertEqual(r["__interrupt__"][0].value["gate"], "GATE-RELEASE")
            st = (await k.app.aget_state(CFG)).values
            self.assertEqual(st["results"]["e2e"].status, "no_aplica")
            self.assertEqual(st["results"]["unit"].status, "ok")
            self.assertNotIn("api", st["results"])

    async def test_failed_unit_result_ends_without_release_gate(self):
        async with kit(Behavior(fail_unit_result=True)) as k:
            _, v = await start(k)
            r = await k.app.ainvoke(resume(v["plan_hash"]), CFG)
            self.assertEqual(r["status"], "failed")
            self.assertNotIn("__interrupt__", r)
            self.assertEqual(k.log.count("release"), 0)


if __name__ == "__main__":
    unittest.main()
