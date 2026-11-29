"""Etapa 8: el modo `verify` (experimento + unit y e2e ejecutados por el orquestador + final_validator), sobre nodos stub y funciones puras.

  verify : ... -> build_check -> verify_unit -> verify_e2e -> reviewer -> verify_final -> GATE-CIERRE -> cierre   (NO publica)

El flujo real con `fake_claude` está en `tests/test_verify_real.py`; la prueba exhaustiva de «nunca publica» (que ahora cubre verify) está
en `tests/test_real_agents.py`.
"""
import unittest

from orquestador.agents.verify import count_passed, decide_verify, result_from_run, unit_counts
from orquestador.db import tasks as T
from orquestador.graph import routes as R
from orquestador.graph.nodes import Behavior
from orquestador.graph.registry import MODE_AGENTS, REAL_AGENTS, missing_agents, real_nodes_enabled
from orquestador.graph.state import NodeResult, TaskState
from tests.graphkit import approve_pending, kit, run_to_completion

FULL_ONLY = ("unit", "e2e", "api", "final_validator", "gate_release", "release")
VERIFY_NODES = ("build_check", "verify_unit", "verify_e2e", "reviewer", "verify_final", "cierre")      # gate_cierre es un nodo de gate: no se bitacoriza


def vkit(behavior=None, **kw):
    return kit(behavior, sched_kw=lambda conn: dict(initial_state=lambda tid: TaskState(task_id=tid, mode="verify")), **kw)


def order(k):
    return [e["node"] for e in k.log.entries() if e["event"] == "end"]


class VerifyFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_verify_runs_the_sequence_and_closes_through_gate_cierre_never_touching_release(self):
        async with vkit() as k:
            T.create_task(k.conn, "V", "metria", "v", mode="verify")
            st = await run_to_completion(k)
            self.assertEqual(st["V"], "done")
            self.assertEqual([g for g, _ in k.conn.execute("SELECT gate, status FROM gates WHERE task_id='V' ORDER BY id")],
                             ["GATE-PLAN", "GATE-CIERRE"])
            seq = order(k)
            for a, b in zip(VERIFY_NODES, VERIFY_NODES[1:]):                       # el orden es EXACTAMENTE el pedido
                self.assertLess(seq.index(a), seq.index(b), (a, b))
            for node in VERIFY_NODES:
                self.assertEqual(k.log.count(node, "end"), 1, node)
            for node in FULL_ONLY:                                                  # ningún nodo del modo full
                self.assertEqual(k.log.count(node), 0, node)
            snap = await k.app.aget_state({"configurable": {"thread_id": "V"}})
            self.assertEqual(snap.values["detail"], "experimento cerrado: rama local sin publicar")

    async def test_a_failed_unit_stops_the_task_before_gate_cierre(self):
        async with vkit(Behavior(fail_unit_result=True)) as k:
            T.create_task(k.conn, "V", "metria", "v", mode="verify")
            st = await run_to_completion(k)
            self.assertEqual(st["V"], "failed")
            vals = (await k.app.aget_state({"configurable": {"thread_id": "V"}})).values
            self.assertIn("unit", vals["detail"])
            self.assertEqual(k.log.count("cierre"), 0)
            self.assertNotIn("GATE-CIERRE", [g for g, _ in k.conn.execute("SELECT gate, status FROM gates WHERE task_id='V'")])

    async def test_unit_not_executed_is_not_approved_in_verify_either(self):
        async with vkit(Behavior(unit_not_run=True)) as k:
            T.create_task(k.conn, "V", "metria", "v", mode="verify")
            self.assertEqual((await run_to_completion(k))["V"], "failed")
            self.assertNotIn("GATE-CIERRE", [g for g, _ in k.conn.execute("SELECT gate, status FROM gates WHERE task_id='V'")])

    async def test_rejecting_gate_cierre_cancels_the_verification(self):
        async with vkit() as k:
            T.create_task(k.conn, "V", "metria", "v", mode="verify")
            await k.sched.run_until_idle()
            await approve_pending(k)
            await k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(k.conn, "V")[1], "GATE-CIERRE")
            await approve_pending(k, "rejected")
            self.assertEqual((await k.sched.run_until_idle())["V"], "cancelled")
            self.assertEqual(k.log.count("cierre"), 0)

    async def test_review_rejections_loop_to_the_implementer_and_the_tests_run_again_before_each_review(self):
        async with vkit(Behavior(reject_reviews=1), max_retries=3) as k:
            T.create_task(k.conn, "V", "metria", "v", mode="verify")
            self.assertEqual((await run_to_completion(k))["V"], "done")
            self.assertEqual(k.log.count("implementer", "end"), 2)
            for node in ("verify_unit", "verify_e2e", "reviewer"):                  # cada vuelta: pruebas ANTES de la revisión
                self.assertEqual(k.log.count(node, "end"), 2, node)
            seq = order(k)
            for i, node in enumerate(seq):
                if node == "reviewer":
                    self.assertEqual(seq[i - 2:i], ["verify_unit", "verify_e2e"])    # justo antes de cada revisión
                    self.assertIn(seq[i + 1], ("implementer", "verify_final"))


class VerifyRoutesTests(unittest.TestCase):
    def test_review_ok_in_verify_goes_to_verify_final_because_the_tests_already_ran(self):
        for mode, dest in (("verify", "verify_final"), ("experiment", "gate_cierre"), ("full", "final_validator")):
            self.assertEqual(R.route_review(TaskState(task_id="x", mode=mode, review_ok=True), 3), dest)

    def test_a_good_build_goes_to_verify_unit_in_verify_and_to_the_reviewer_elsewhere(self):
        for mode, dest in (("verify", "verify_unit"), ("experiment", "reviewer"), ("full", "verify_unit")):
            self.assertEqual(R.route_after_build(TaskState(task_id="x", mode=mode, build={"ok": True}), 3), dest)
        self.assertEqual(R.route_after_build(TaskState(task_id="x", mode="verify", build={"ok": False}, retries=1), 3), "implementer")

    def test_verify_e2e_hands_over_to_the_reviewer(self):
        self.assertEqual(R.after_verify_step("reviewer")(TaskState(task_id="x", mode="verify")), "reviewer")

    def test_each_verify_step_hands_over_to_the_next_unless_halted_or_finished(self):
        for step, nxt in (("verify_e2e", "verify_e2e"), ("verify_final", "verify_final")):
            route = R.after_verify_step(nxt)
            self.assertEqual(route(TaskState(task_id="x", mode="verify")), nxt)
            self.assertEqual(route(TaskState(task_id="x", mode="verify", halt="capa3 (x)")), "human_intervention")
            for status in ("failed", "done", "rejected", "aborted"):
                self.assertNotIn(route(TaskState(task_id="x", mode="verify", status=status)), (nxt, "human_intervention"))

    def test_verify_final_goes_to_gate_cierre_only_when_still_running(self):
        self.assertEqual(R.route_after_verify_final(TaskState(task_id="x", mode="verify")), "gate_cierre")
        self.assertEqual(R.route_after_verify_final(TaskState(task_id="x", mode="verify", status="failed")), R.END)
        self.assertEqual(R.route_after_verify_final(TaskState(task_id="x", mode="verify", halt="x")), "human_intervention")

    def test_a_rate_limited_verify_node_is_resumed_in_that_node(self):
        for node in ("verify_unit", "verify_e2e"):
            self.assertEqual(R.after_human(TaskState(task_id="x", mode="verify", rate_limited_node=node)), node)


class RegistryTests(unittest.TestCase):
    def test_verify_needs_unit_e2e_and_final_validator_on_top_of_the_experiment_agents(self):
        self.assertEqual(MODE_AGENTS["verify"], MODE_AGENTS["experiment"] | {"unit_tester", "e2e_tester", "final_validator"})

    def test_verify_cannot_be_real_until_those_agents_are_registered(self):
        self.assertEqual(missing_agents("verify"), set())                                   # unit_tester, e2e_tester (8.2b) y final_validator son reales
        self.assertTrue(real_nodes_enabled("verify"))                                       # repo CON e2e
        self.assertTrue(real_nodes_enabled("verify", e2e=False))                            # repo SIN e2e
        self.assertTrue(real_nodes_enabled("experiment"))
        self.assertIn("unit_tester", REAL_AGENTS)
        self.assertIn("final_validator", REAL_AGENTS)
        self.assertIn("e2e_tester", REAL_AGENTS)


def ok_state(**kw):
    base = dict(task_id="x", mode="verify", review_ok=True, e2e_applicable=False,
                results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"), "e2e": NodeResult(status="no_aplica")})
    base.update(kw)
    return TaskState(**base)


UNIT_OK = {"ok": True, "exit_code": 0, "timed_out": False}
E2E_OK = {"ok": True, "exit_code": 0, "timed_out": False, "changes": {"created": ["e2e/new.e2e.ts"], "modified": [], "deleted": []},
           "report": {"expected": 2, "unexpected": 0, "flaky": 0, "skipped": 0,
                      "files": {"e2e/new.e2e.ts": {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0}}}}      # la regla nueva exige la clasificación y el archivo en el reporte


class DecideVerifyTests(unittest.TestCase):
    def test_approved_without_e2e(self):
        self.assertEqual(decide_verify(ok_state(), require_evidence=False), [])
        self.assertEqual(decide_verify(ok_state(unit_run=UNIT_OK, unit_baseline=UNIT_OK), require_evidence=True), [])

    def test_approved_with_e2e(self):
        s = ok_state(e2e_applicable=True, unit_run=UNIT_OK, unit_baseline=UNIT_OK, e2e_run=E2E_OK,
                     results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"), "e2e": NodeResult(status="ok")})
        self.assertEqual(decide_verify(s, require_evidence=True), [])

    def test_each_kind_of_failure_blocks(self):
        cases = {
            "unit failed": ok_state(results={"unit": NodeResult(status="failed")}),
            "unit missing": ok_state(results={}),
            "unit not run": ok_state(results={"unit": NodeResult(status="no_ejecutado")}),
            "unit no_aplica": ok_state(results={"unit": NodeResult(status="no_aplica")}),
            "build failed": ok_state(results={"build": NodeResult(status="failed"), "unit": NodeResult(status="ok")}),
            "review not ok": ok_state(review_ok=False),
            "review unknown": ok_state(review_ok=None),
            "e2e required but missing": ok_state(e2e_applicable=True),
            "e2e required but failed": ok_state(e2e_applicable=True, results={"unit": NodeResult(status="ok"),
                                                                              "e2e": NodeResult(status="failed")}),
            "e2e required but no_aplica": ok_state(e2e_applicable=True, results={"unit": NodeResult(status="ok"),
                                                                                  "e2e": NodeResult(status="no_aplica")}),
        }
        for label, s in cases.items():
            with self.subTest(label):
                self.assertTrue(decide_verify(s, require_evidence=False), label)

    def test_without_the_orchestrators_runs_a_fabricated_state_is_not_enough_in_production(self):
        self.assertTrue(decide_verify(ok_state(), require_evidence=True))                                       # sin unit_run
        for bad in ({**UNIT_OK, "exit_code": 1}, {**UNIT_OK, "ok": False}, {**UNIT_OK, "timed_out": True}):
            self.assertTrue(decide_verify(ok_state(unit_run=bad), require_evidence=True), bad)
        res = {"unit": NodeResult(status="ok"), "e2e": NodeResult(status="ok")}
        for e2e in (None, {**E2E_OK, "exit_code": 1}, {**E2E_OK, "report": None},
                    {**E2E_OK, "report": {"expected": 0, "unexpected": 0}}, {**E2E_OK, "report": {"expected": 2, "unexpected": 1}}):
            with self.subTest(e2e=e2e):
                s = ok_state(e2e_applicable=True, unit_run=UNIT_OK, e2e_run=e2e, results=res)
                self.assertTrue(decide_verify(s, require_evidence=True))

    def test_a_missing_or_failed_baseline_is_not_approved_in_production(self):
        self.assertTrue(decide_verify(ok_state(unit_run=UNIT_OK), require_evidence=True))                       # sin baseline
        self.assertIn("de base", " ".join(decide_verify(ok_state(unit_run=UNIT_OK), require_evidence=True)))
        for bad in ({**UNIT_OK, "exit_code": 1}, {**UNIT_OK, "ok": False}):
            self.assertTrue(decide_verify(ok_state(unit_run=UNIT_OK, unit_baseline=bad), require_evidence=True), bad)

    def test_e2e_required_but_unavailable_is_not_approved_with_an_explicit_reason(self):
        for evidence in (False, True):
            for e2e in (None, NodeResult(status="no_ejecutado"), NodeResult(status="no_aplica"), NodeResult(status="ok")):
                res = {"unit": NodeResult(status="ok"), **({"e2e": e2e} if e2e else {})}
                s = ok_state(e2e_applicable=True, e2e_available=False, unit_run=UNIT_OK, unit_baseline=UNIT_OK, results=res)
                why = decide_verify(s, require_evidence=evidence)
                self.assertTrue(any("e2e requerido pero no disponible" in w for w in why), (evidence, e2e, why))
                self.assertTrue(any("repos.toml" in w for w in why))
        # sin needs_e2e, que el repo no tenga e2e NO bloquea
        self.assertEqual(decide_verify(ok_state(e2e_applicable=False, e2e_available=False, unit_run=UNIT_OK, unit_baseline=UNIT_OK),
                                       require_evidence=True), [])

    def test_the_agents_self_report_never_enters_the_decision(self):
        s = ok_state(results={"unit": NodeResult(status="failed")}, implementation={"build_run": True, "summary": "todo verde"},
                     unit_run={**UNIT_OK, "_run": {"status": "ok"}, "tests_run": True})
        self.assertTrue(decide_verify(s, require_evidence=True))


class UnitCountTests(unittest.TestCase):
    def test_reads_the_vitest_summary_with_or_without_colors_and_failures(self):
        self.assertEqual(count_passed(" Test Files  26 passed (26)\n      Tests  131 passed (131)\n"), 131)
        self.assertEqual(count_passed("\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m131 passed\x1b[39m\x1b[90m (131)\x1b[39m"), 131)
        self.assertEqual(count_passed(" Tests  4 failed | 303 passed (307)"), 303)
        self.assertEqual(count_passed(" Tests  1 failed | 2 skipped | 10 passed (13)"), 10)
        self.assertIsNone(count_passed("sin resumen"))
        self.assertIsNone(count_passed(None))
        self.assertIsNone(count_passed(" Test Files  3 passed (3)"))                                     # «Test Files» no es «Tests»

    def test_counts_preexisting_and_added_by_the_task(self):
        c = unit_counts({"tail": " Tests  131 passed (131)"}, {"tail": " Tests  136 passed (136)"})
        self.assertEqual(c, {"before": 131, "now": 136, "added": 5})
        self.assertEqual(unit_counts({"tail": "x"}, {"tail": " Tests  1 passed (1)"})["added"], None)
        self.assertEqual(unit_counts(None, None), {"before": None, "now": None, "added": None})


class StubVerifyWithoutE2eTests(unittest.IsolatedAsyncioTestCase):
    async def run_with(self, **state):
        async with kit(Behavior(), sched_kw=lambda conn: dict(
                initial_state=lambda tid: TaskState(task_id=tid, mode="verify", **state))) as k:
            T.create_task(k.conn, "V", "metria", "v", mode="verify")
            st = await run_to_completion(k)
            snap = await k.app.aget_state({"configurable": {"thread_id": "V"}})
            gates = [g for g, _ in k.conn.execute("SELECT gate, status FROM gates WHERE task_id='V' ORDER BY id")]
            return st["V"], snap.values, gates

    async def test_needs_e2e_in_a_repo_without_e2e_fails_with_the_explicit_reason_before_gate_cierre(self):
        status, vals, gates = await self.run_with(e2e_applicable=True, e2e_available=False)
        self.assertEqual(status, "failed")
        self.assertIn("e2e requerido pero no disponible", vals["detail"])
        self.assertNotIn("GATE-CIERRE", gates)

    async def test_needs_e2e_in_a_repo_with_e2e_closes_and_without_needs_e2e_the_repo_flag_is_irrelevant(self):
        self.assertEqual((await self.run_with(e2e_applicable=True, e2e_available=True))[0], "done")
        self.assertEqual((await self.run_with(e2e_applicable=False, e2e_available=False))[0], "done")


class ResultFromRunTests(unittest.TestCase):
    def test_unit(self):
        self.assertEqual(result_from_run({"exit_code": 0, "command": "npm test"}).status, "ok")
        self.assertEqual(result_from_run({"exit_code": 1, "command": "npm test"}).status, "failed")
        self.assertEqual(result_from_run({"exit_code": None, "timed_out": True}).status, "failed")

    def test_e2e_needs_a_readable_report_with_green_tests(self):
        ok = {"exit_code": 0, "command": "npm run test:e2e", "report": {"expected": 1, "unexpected": 0}}
        self.assertEqual(result_from_run(ok, need_report=True).status, "ok")
        for label, run in {"sin reporte": {**ok, "report": None}, "fallidas": {**ok, "report": {"expected": 1, "unexpected": 2}},
                           "ninguna": {**ok, "report": {"expected": 0, "unexpected": 0}}, "exit 1": {**ok, "exit_code": 1}}.items():
            with self.subTest(label):
                self.assertEqual(result_from_run(run, need_report=True).status, "failed")


if __name__ == "__main__":
    unittest.main()
