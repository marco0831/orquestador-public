"""9.4a: cada archivo del plan tiene un dueño (implementer, unit_tester, e2e_tester) y la capa 3 mide el DELTA de cada run."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from orquestador.agents.contracts import AnalystOutput, ContractViolation, render_plan, UxOutput, validate_plan_files
from orquestador.graph.gates import verify_decision
from orquestador.graph.nodes import plan_hash
from orquestador.graph.state import TaskState
from orquestador.graph.wiring import NODE_EXTRA_PATTERNS, Layer3
from orquestador.plan_owners import (CLEAN, E2E_TESTER, GONE, IMPLEMENTER, UNIT_TESTER, delta, delta_violations, fingerprint,
                                     files_of, owner_of)
from tests import realkit as K
from tests.test_real_agents import EDIT_A, exp_script
from tests.test_verify_real import E2E, SPEC, V, gates, to_plan_gate_and_on, vals
from orquestador.db import tasks as T

EDIT_A2 = {"path": "src/a.ts", "content": "export const a = 3;\n"}
E2E_PLAN = ("e2e/a.e2e.ts", "create", "Cubrir el flujo")
PROTECTED = ["package.json"]


class OwnerOfTests(unittest.TestCase):
    def test_owner_by_path_with_e2e_before_spec(self):
        for path, owner in {"e2e/a.e2e.ts": E2E_TESTER, "e2e/x.spec.ts": E2E_TESTER, "e2e/sub/y.test.ts": E2E_TESTER,
                            "src/a.spec.ts": UNIT_TESTER, "src/app/x.component.spec.ts": UNIT_TESTER,
                            "src/a.ts": IMPLEMENTER, "src/e2e/helper.ts": IMPLEMENTER, "e2e.ts": IMPLEMENTER,
                            "./e2e/a.e2e.ts": E2E_TESTER, "e2e\\a.e2e.ts": E2E_TESTER, "README.md": IMPLEMENTER}.items():
            with self.subTest(path):
                self.assertEqual(owner_of(path), owner)

    def test_files_of_splits_a_plan_by_owner(self):
        plan = ["src/a.ts", "src/a.spec.ts", "e2e/a.e2e.ts", "e2e/b.spec.ts"]
        self.assertEqual(files_of(plan, IMPLEMENTER), ["src/a.ts"])
        self.assertEqual(files_of(plan, UNIT_TESTER), ["src/a.spec.ts"])
        self.assertEqual(files_of(plan, E2E_TESTER), ["e2e/a.e2e.ts", "e2e/b.spec.ts"])


class DeltaTests(unittest.TestCase):
    def test_fingerprint_and_delta(self):
        with tempfile.TemporaryDirectory() as d:
            wt = Path(d)
            (wt / "a.txt").write_text("1")
            (wt / "b.txt").write_text("1")
            before = fingerprint(wt, ["a.txt", "b.txt", "gone.txt"])
            self.assertEqual(before["gone.txt"], GONE)
            self.assertEqual(before["a.txt"], hashlib.sha256(b"1").hexdigest())
            (wt / "a.txt").write_text("2")                        # modificado por el run
            (wt / "c.txt").write_text("1")                        # creado por el run
            after = fingerprint(wt, ["a.txt", "b.txt", "gone.txt", "c.txt"])
            self.assertEqual(delta(before, after), ["a.txt", "c.txt"])       # b.txt (lo de antes) no cuenta
            self.assertEqual(delta(before, before), [])

    def test_a_file_restored_or_deleted_by_the_run_is_in_its_delta(self):
        self.assertEqual(delta({"a": "h"}, {}), ["a"])                      # volvió a ser igual a HEAD
        self.assertEqual(delta({"a": "h"}, {"a": GONE}), ["a"])             # borrado
        self.assertEqual(delta({}, {"a": "h"}), ["a"])
        self.assertEqual(delta({"a": CLEAN}, {}), [])

    def test_the_delta_must_stay_inside_the_owners_files(self):
        plan = ["src/a.ts", "src/a.spec.ts", "e2e/a.e2e.ts"]
        v = delta_violations
        self.assertEqual(v("implementer", plan, ["src/a.ts"]), [])
        self.assertEqual(v("implementer", plan, ["src/a.ts", "src/b.ts", "src/a.spec.ts", "e2e/a.e2e.ts"]),
                         ["src/b.ts", "src/a.spec.ts", "e2e/a.e2e.ts"])
        for node in ("verify_unit",):
            self.assertEqual(v(node, plan, ["src/a.spec.ts", "src/derived.spec.ts"]), [])        # los suyos y los derivados
            self.assertEqual(v(node, plan, ["src/a.ts", "e2e/a.e2e.ts", "e2e/x.spec.ts"]), ["src/a.ts", "e2e/a.e2e.ts", "e2e/x.spec.ts"])
        for node in ("verify_e2e",):
            self.assertEqual(v(node, plan, ["e2e/a.e2e.ts", "e2e/x.spec.ts", "e2e/sub/z.e2e.ts"]), [])
            self.assertEqual(v(node, plan, ["src/a.ts", "src/a.spec.ts", "playwright.config.ts"]),
                             ["src/a.ts", "src/a.spec.ts", "playwright.config.ts"])

    def test_every_writing_node_has_an_owner_and_the_union_barrier(self):
        from orquestador.graph.agents import WRITING_NODES
        from orquestador.plan_owners import NODE_OWNER
        self.assertEqual(set(NODE_OWNER), set(WRITING_NODES))
        for n in WRITING_NODES:
            self.assertEqual(set(NODE_EXTRA_PATTERNS[n]), {"*.spec.ts", "e2e/*", "src/test/*"})   # src/test: Gradle (Etapa 12)


class CompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wt = Path(self.tmp.name)
        (self.wt / "src").mkdir()
        (self.wt / "src" / "a.ts").write_text("x")
        (self.wt / "src" / "a.spec.ts").write_text("x")

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, files, mode="verify", needs_e2e=True):
        a = AnalystOutput.model_validate(K.analyst_out(files=files, needs_e2e=needs_e2e))
        return validate_plan_files(a, self.wt, PROTECTED, mode)

    def rejected(self, files, text, **kw):
        with self.assertRaises(ContractViolation) as c:
            self.check(files, **kw)
        self.assertIn(text, str(c.exception))

    def test_a_correct_plan_passes_in_verify_and_full(self):
        for mode in ("verify", "full"):
            self.assertEqual(self.check((("src/a.ts", "modify", "x"), ("src/a.spec.ts", "modify", "y"), E2E_PLAN), mode=mode),
                             ["src/a.ts", "src/a.spec.ts", "e2e/a.e2e.ts"])

    def test_an_e2e_file_assigned_to_the_implementer_is_rejected_at_composition_the_e1_case(self):
        self.rejected((("src/a.ts", "modify", "x"), ("e2e/a.e2e.ts", "create", "x", "implementer")),
                      "e2e/a.e2e.ts: dueño declarado implementer pero por su ruta es de e2e_tester")

    def test_e2e_x_spec_ts_is_the_e2e_testers_not_the_unit_testers(self):
        self.rejected((("e2e/x.spec.ts", "create", "x", "unit_tester"),), "por su ruta es de e2e_tester")
        self.assertEqual(self.check((("e2e/x.spec.ts", "create", "x", "e2e_tester"),)), ["e2e/x.spec.ts"])

    def test_a_spec_assigned_to_the_implementer_is_rejected(self):
        self.rejected((("src/a.spec.ts", "modify", "x", "implementer"),), "por su ruta es de unit_tester")

    def test_a_declared_owner_that_does_not_match_the_path_is_rejected_both_ways(self):
        self.rejected((("src/a.ts", "modify", "x", "unit_tester"),), "por su ruta es de implementer")
        self.rejected((("src/a.ts", "modify", "x", "e2e_tester"),), "por su ruta es de implementer")

    def test_experiment_rejects_files_of_testers(self):
        self.rejected((("src/a.ts", "modify", "x"), ("src/a.spec.ts", "modify", "x")), "el modo experiment no ejecuta testers", mode="experiment")
        self.rejected((("src/a.ts", "modify", "x"), E2E_PLAN), "el modo experiment no ejecuta testers", mode="experiment")
        self.assertEqual(self.check((("src/a.ts", "modify", "x"),), mode="experiment"), ["src/a.ts"])

    def test_an_e2e_file_needs_needs_e2e(self):
        self.rejected((("src/a.ts", "modify", "x"), E2E_PLAN), "el análisis no marcó needs_e2e", needs_e2e=False)

    def test_the_plan_text_shows_each_files_owner_and_the_hash_covers_it(self):
        a = AnalystOutput.model_validate(K.analyst_out(files=(("src/a.ts", "modify", "x"), E2E_PLAN), needs_e2e=True))
        ux = UxOutput.model_validate(K.ux_out())
        text = render_plan(a, ux)
        self.assertIn("- modify src/a.ts [implementer]: x", text)
        self.assertIn("- create e2e/a.e2e.ts [e2e_tester]: Cubrir el flujo", text)
        self.assertNotEqual(plan_hash(text, ["src/a.ts"]), plan_hash(text.replace("[e2e_tester]", "[implementer]"), ["src/a.ts"]))


class PlanHashCompatibilityTests(unittest.TestCase):
    def test_the_formula_is_the_one_of_stage_7_so_gates_opened_before_9_4a_still_validate(self):
        plan, files = "plan viejo\nTarea: X", ["src/b.ts", "e2e/a.e2e.ts"]            # un plan de antes: el e2e va en plan_files
        legacy = hashlib.sha256((plan + "\n" + json.dumps(sorted(files))).encode("utf-8")).hexdigest()   # fórmula literal de la Etapa 7
        self.assertEqual(plan_hash(plan, files), legacy)
        st = TaskState(task_id="X", plan=plan, plan_files=files, plan_hash=legacy)
        self.assertEqual(verify_decision({"decision": "approved", "plan_hash": legacy, "decided_by": "p"}, st), (True, "aprobado"))

    def test_the_owner_is_not_part_of_the_state(self):
        self.assertNotIn("plan_owners", TaskState.model_fields)
        self.assertEqual(TaskState.model_fields["plan_files"].annotation, list[str])


class Layer3UnitTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_snapshot_in_a_writing_node_is_a_violation_but_the_release_check_needs_none(self):
        async with K.real_kit(exp_script(), tasks=V) as r:
            await r.k.sched.run_until_idle()
            layer3 = r.wiring.write_verifier
            self.assertIsInstance(layer3, Layer3)
            s = TaskState(task_id="T-1", plan_files=["src/a.ts"])
            self.assertIn("sin la huella previa", " ".join(layer3(s, "implementer")))
            self.assertEqual(layer3(s, "release"), [])

    async def test_the_union_barrier_still_catches_what_the_delta_does_not_see(self):
        """Segunda barrera: algo ajeno al plan que YA estaba en el worktree antes del run (delta vacío) sigue siendo «fuera del plan»."""
        async with K.real_kit(exp_script(), tasks=V) as r:
            await r.k.sched.run_until_idle()
            layer3 = Layer3(r.rm.guard, lambda tid: r.e.repo)
            (r.e.repo / "src" / "stray.ts").write_text("export const s = 1;\n")
            s = TaskState(task_id="T-1", plan_files=["src/a.ts"])
            before = layer3.snapshot(s)
            self.assertIn("src/stray.ts", before)
            self.assertEqual(layer3(s, "verify_unit", before), ["cambio fuera del plan: src/stray.ts"])


class ImplementerRetryAfterTestersTests(unittest.IsolatedAsyncioTestCase):
    def script(self, **over):
        s = exp_script(
            analista=[{"output": K.analyst_out(files=(("src/a.ts", "modify", "x"),), needs_e2e=True), "cost": 0.20}],
            frontend_implementer=[{"output": K.impl_out(), "writes": [EDIT_A], "cost": 0.40},
                                  {"output": K.impl_out(), "writes": [EDIT_A2], "cost": 0.40}],
            unit_tester=[{"output": K.unit_out(), "writes": [SPEC], "cost": 0.10}],
            e2e_tester=[{"output": K.e2e_out(), "writes": [E2E], "cost": 0.10}],
            code_reviewer=[{"output": K.review_out("request_changes", [K.finding("major")]), "cost": 0.30},
                           {"output": K.review_out(), "cost": 0.30}])
        s.update(over)
        return s

    async def test_the_implementer_retry_in_verify_is_not_halted_by_what_the_testers_left_in_the_worktree(self):
        """§1 de 9.4a (fallaba con el código anterior): en verify el reviewer corre DESPUÉS de los testers; un `request_changes` devuelve la
        tarea al implementer y el worktree ya trae el spec y el e2e de los testers. Eso NO es una violación del implementer."""
        async with K.real_kit(self.script(), tasks=V) as r:
            r.rt.e2e.argv = K.e2e_argv()
            st = await to_plan_gate_and_on(r)
            v = (await vals(r)).values
            self.assertEqual(v.get("halt") or "", "", v.get("halt"))
            self.assertEqual(K.calls(r, "frontend_implementer"), 2)
            self.assertEqual((st["T-1"], gates(r)[-1]), ("waiting_gate", "GATE-CIERRE"))

    async def test_the_implementer_touching_the_testers_files_in_the_retry_is_caught_by_the_delta(self):
        """El delta es del run: lo que dejaron los testers no cuenta, pero si el implementer lo CAMBIA, sí."""
        touch_spec = {"path": "src/a.spec.ts", "content": "// el implementer lo toca\n"}
        s = self.script(frontend_implementer=[{"output": K.impl_out(), "writes": [EDIT_A]},
                                              {"output": K.impl_out(), "writes": [EDIT_A2, touch_spec]}])
        async with K.real_kit(s, tasks=V) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await to_plan_gate_and_on(r)
            halt = (await vals(r)).values["halt"]
            self.assertIn("capa3 (implementer)", halt)
            self.assertIn("cambio fuera de los archivos de su dueño (implementer): src/a.spec.ts", halt)
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "HUMAN-INTERVENTION")


class E1CaseFlowTests(unittest.IsolatedAsyncioTestCase):
    """El caso de E1: el plan listaba el `.e2e.ts` y el implementer lo escribió. Ahora falla en composición o en capa 3."""

    def script(self, plan_files, **over):
        s = exp_script(analista=[{"output": K.analyst_out(files=plan_files, needs_e2e=True), "cost": 0.20}] * 2,
                       unit_tester=[{"output": K.unit_out(), "writes": [SPEC], "cost": 0.10}],
                       e2e_tester=[{"output": K.e2e_out(), "writes": [E2E], "cost": 0.10}])
        s.update(over)
        return s

    async def test_the_old_e1_plan_with_the_e2e_assigned_to_the_implementer_fails_at_composition(self):
        plan = (("src/a.ts", "modify", "x"), ("e2e/a.e2e.ts", "create", "x", "implementer"))
        async with K.real_kit(self.script(plan), tasks=V) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")
            self.assertIn("dueño declarado implementer pero por su ruta es de e2e_tester", r.k.sched.errors["T-1"])
            self.assertEqual(K.calls(r, "frontend_implementer"), 0)
            self.assertEqual(K.calls(r, "ux_validator"), 0)

    async def test_the_corrected_plan_goes_through_and_each_agent_only_gets_its_files(self):
        plan = (("src/a.ts", "modify", "x"), E2E_PLAN)
        async with K.real_kit(self.script(plan), tasks=V) as r:
            r.rt.e2e.argv = K.e2e_argv()
            st = await to_plan_gate_and_on(r)
            self.assertEqual((st["T-1"], gates(r)[-1]), ("waiting_gate", "GATE-CIERRE"))
            impl = K.dump_of(r, "frontend_implementer")["prompt"]
            files = impl.split("## Los ÚNICOS archivos que puedes modificar o crear")[1].split("Las pruebas")[0]
            self.assertIn("- src/a.ts", files)
            self.assertNotIn("e2e/a.e2e.ts", files)
            e2e = K.dump_of(r, "e2e_tester")["prompt"]
            self.assertIn("## Archivos e2e que el plan te asigna\n- e2e/a.e2e.ts", e2e)
            self.assertIn("## Specs que el plan te asigna\n- (ninguno", K.dump_of(r, "unit_tester")["prompt"])

    async def test_an_implementer_that_writes_e2e_anyway_is_stopped_by_layer_three(self):
        plan = (("src/a.ts", "modify", "x"), E2E_PLAN)
        cheat = [{"output": K.impl_out(), "writes": [EDIT_A, E2E]}]
        async with K.real_kit(self.script(plan, frontend_implementer=cheat), tasks=V) as r:
            await to_plan_gate_and_on(r)
            halt = (await vals(r)).values["halt"]
            self.assertIn("capa3 (implementer)", halt)
            self.assertIn("e2e/a.e2e.ts", halt)
            self.assertEqual(K.calls(r, "unit_tester"), 0)

    async def test_an_e2e_tester_that_modifies_src_passes_the_union_but_fails_the_delta(self):
        """src/a.ts ESTÁ en el plan (la unión lo admite): solo el delta por dueño lo detiene."""
        plan = (("src/a.ts", "modify", "x"), E2E_PLAN)
        bad = [{"output": K.e2e_out(), "writes": [E2E, {"path": "src/a.ts", "content": "export const a = 99;\n"}]}]
        async with K.real_kit(self.script(plan, e2e_tester=bad), tasks=V) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await to_plan_gate_and_on(r)
            halt = (await vals(r)).values["halt"]
            self.assertIn("capa3 (verify_e2e)", halt)
            self.assertIn("cambio fuera de los archivos de su dueño (e2e_tester): src/a.ts", halt)
            self.assertNotIn("cambio fuera del plan", halt)
            self.assertEqual(r.rt.ports.held(), {})

    async def test_a_unit_tester_writing_an_e2e_spec_is_stopped_by_the_delta(self):
        plan = (("src/a.ts", "modify", "x"),)
        bad = [{"output": K.unit_out(), "writes": [SPEC, {"path": "e2e/x.spec.ts", "content": "// no es suyo\n"}]}]
        async with K.real_kit(self.script(plan, unit_tester=bad), tasks=V) as r:
            await to_plan_gate_and_on(r)
            halt = (await vals(r)).values["halt"]
            self.assertIn("capa3 (verify_unit)", halt)
            self.assertIn("(unit_tester): e2e/x.spec.ts", halt)

    async def test_an_unmodified_preexisting_spec_is_not_the_testers_violation(self):
        """Un spec que ya traía el worktree (de un run anterior) no cuenta para el unit_tester que no lo toca."""
        plan = (("src/a.ts", "modify", "x"),)
        async with K.real_kit(self.script(plan), tasks=V) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await to_plan_gate_and_on(r)
            self.assertEqual(((await vals(r)).values.get("halt") or ""), "")


class ExperimentCompositionFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_experiment_rejects_a_plan_with_a_spec_or_an_e2e_file(self):
        for label, f in {"spec": ("src/a.spec.ts", "create", "x"), "e2e": E2E_PLAN}.items():
            with self.subTest(label):
                bad = K.analyst_out(files=(("src/a.ts", "modify", "x"), f), needs_e2e=True)
                async with K.real_kit({"analista": [{"output": bad}, {"output": bad}]}, tasks=[{"id": "T-1", "mode": "experiment"}]) as r:
                    st = await r.k.sched.run_until_idle()
                    self.assertEqual(st["T-1"], "failed")
                    self.assertIn("el modo experiment no ejecuta testers", r.k.sched.errors["T-1"])


class PromptCoherenceTests(unittest.TestCase):
    def test_the_role_prompts_state_the_ownership_rules(self):
        from tests.graphkit import CONFIG
        rd = lambda n: (CONFIG / "prompts" / f"{n}.md").read_text(encoding="utf-8")
        analyst = rd("analista")
        for needle in ("`owner`", "e2e_tester", "unit_tester", "`e2e/x.spec.ts`", "NUNCA escribe pruebas", "experiment"):
            self.assertIn(needle, analyst, needle)
        self.assertIn("NO escribas ni modifiques pruebas", rd("frontend_implementer"))
        self.assertIn("Specs que el plan te asigna", rd("unit_tester"))
        self.assertIn("Archivos e2e que el plan te asigna", rd("e2e_tester"))

    def test_the_contract_requires_the_owner_with_exactly_the_three_owners(self):
        from orquestador.agents.contracts import PlanFile, schema_for
        from orquestador.plan_owners import OWNERS
        sch = schema_for(PlanFile)
        self.assertIn("owner", sch["required"])
        self.assertEqual(set(sch["properties"]["owner"]["enum"]), set(OWNERS))


if __name__ == "__main__":
    unittest.main()
