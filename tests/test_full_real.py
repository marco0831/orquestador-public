"""9.4b: el modo `full` real (sin publicar): secuencial como verify, hasta GATE-RELEASE; `release` es un stub FAIL-CLOSED; `needs_api` no se aprueba."""
import itertools
import tomllib
import unittest
from pathlib import Path

from orquestador import cli
from orquestador.agents.verify import API_NOT_AVAILABLE, decide_verify
from orquestador.config.repos import load_repos
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import OrchestratorError
from orquestador.graph import routes as R
from orquestador.graph.agents import AGENT_TO_NODE, WRITING_NODE_AGENT
from orquestador.graph.nodes import RELEASE_NOT_IMPLEMENTED, Behavior, make_nodes
from orquestador.graph.registry import MODE_AGENTS, missing_agents
from orquestador.graph.state import NodeResult, TaskState
from tests import realkit as K
from tests.graphkit import CONFIG, approve_pending, kit
from tests.test_real_agents import EDIT_A, exp_script, git_published
from tests.test_verify_real import E2E, SPEC, gates, to_plan_gate_and_on, vals, vscript

F = [{"id": "T-1", "mode": "full", "max_usd": 5.0}]
V = [{"id": "T-1", "mode": "verify", "max_usd": 5.0}]
AGENTS_ORDER = ["explorador", "analista", "ux_validator", "frontend_implementer", "unit_tester", "e2e_tester", "code_reviewer"]


def agents_run(r):
    return [x[0] for x in r.k.conn.execute("SELECT agent_name FROM runs WHERE task_id='T-1' ORDER BY started_at")]


def api_script(**kw):
    return vscript(needs_e2e=False, analista=[{"output": K.analyst_out(needs_e2e=False, needs_api=True), "cost": 0.20}], **kw)


class NeedsApiTests(unittest.IsolatedAsyncioTestCase):
    """UNA sola regla dentro de `decide_verify`, para verify y full (antes verify aprobaba un needs_api: defecto)."""

    def ok_state(self, **over):
        base = dict(task_id="x", mode="verify", review_ok=True, e2e_applicable=False, e2e_available=False,
                    results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"), "e2e": NodeResult(status="no_aplica")},
                    unit_baseline={"ok": True, "exit_code": 0}, unit_run={"ok": True, "exit_code": 0, "timed_out": False})
        base.update(over)
        return TaskState(**base)

    def test_decide_verify_refuses_needs_api_in_both_modes_with_the_explicit_reason(self):
        for mode in ("verify", "full"):
            with self.subTest(mode):
                self.assertEqual(decide_verify(self.ok_state(mode=mode), require_evidence=True), [])
                why = decide_verify(self.ok_state(mode=mode, api_applicable=True), require_evidence=True)
                self.assertEqual(why, [API_NOT_AVAILABLE])
        self.assertEqual(API_NOT_AVAILABLE, "api requerido pero api_tester no existe")

    async def test_verify_with_needs_api_is_not_approved_with_an_explicit_reason(self):
        async with K.real_kit(api_script(), tasks=V) as r:
            st = await to_plan_gate_and_on(r)
            v = (await vals(r)).values
            self.assertEqual(st["T-1"], "failed", v.get("detail"))
            self.assertIn(API_NOT_AVAILABLE, v["detail"])
            self.assertNotIn("GATE-CIERRE", gates(r))

    async def test_full_with_needs_api_is_not_approved_and_never_opens_gate_release(self):
        async with K.real_kit(api_script(), tasks=F) as r:
            st = await to_plan_gate_and_on(r)
            v = (await vals(r)).values
            self.assertEqual(st["T-1"], "failed", v.get("detail"))
            self.assertIn(API_NOT_AVAILABLE, v["detail"])
            self.assertNotIn("GATE-RELEASE", gates(r))

    async def test_the_plan_gate_warns_that_a_needs_api_task_cannot_be_approved(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        for mode, tasks in (("verify", V), ("full", F)):
            with self.subTest(mode):
                async with K.real_kit(api_script(), tasks=tasks) as r:
                    await r.k.sched.run_until_idle()
                    info = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
                    self.assertEqual(info["gate"], "GATE-PLAN")
                    self.assertIn("ADVERTENCIA: el analista marcó needs_api", info["evidence"])
                    self.assertIn("api requerido pero api_tester no existe", info["evidence"])

    def test_the_analyst_is_told_to_mark_needs_api_and_never_to_hide_it(self):
        """Coherencia prompt/regla: el prompt pide MARCAR needs_api (y avisa que la tarea no se aprobará, lo cual es correcto); jamás ocultarlo."""
        import re
        from orquestador.agents.prompts import analyst_prompt
        rule = "Marca `needs_api` si el cambio requiere pruebas de API; la tarea NO se aprobará mientras no exista api_tester, y eso es lo correcto."
        for mode in ("verify", "full"):
            p = analyst_prompt("req", mode)
            self.assertIn(rule, p)
            self.assertNotRegex(p, re.compile(r"no\s+marques\s+`?needs_api|omite\s+`?needs_api|oculta\s+`?needs_api|evita\s+`?needs_api", re.I))
        analyst_md = (CONFIG / "prompts" / "analista.md").read_text(encoding="utf-8")
        self.assertNotRegex(analyst_md, re.compile(r"no\s+marques|omite\s+`?needs_|oculta", re.I))      # el rol tampoco pide ocultar necesidades


class FullRoutesTests(unittest.TestCase):
    """Ninguna ruta de `full` es paralela ni llega a `release` sin pasar por final_validator y un GATE-RELEASE aprobado."""

    def states(self):
        for status, review_ok, halt, lock_to, retries in itertools.product(
                ("running", "done", "failed", "rejected", "aborted"), (None, True, False), ("", "capa3"), (False, True), (0, 3, 4, 9)):
            for build in (None, {"ok": True}, {"ok": False}):
                for mode in ("analysis", "experiment", "verify", "full"):
                    yield TaskState(task_id="x", mode=mode, status=status, review_ok=review_ok, halt=halt, lock_timeout=lock_to,
                                    retries=retries, build=build, results={"build": NodeResult(status="ok")})

    def routes(self, s):
        return {"after_gate_plan": R.route_after_gate_plan(s), "locks": R.route_locks(s), "after_write": R.route_after_write(s),
                "after_build": R.route_after_build(s, 3), "review": R.route_review(s, 3), "gate_cierre": R.after_gate("cierre")(s),
                "gate_release": R.after_gate("release")(s), "unit_step": R.after_verify_step("verify_e2e")(s),
                "e2e_step": R.after_verify_step("reviewer")(s), "verify_final": R.route_after_verify_final(s), "final": R.route_final(s),
                "analyst": R.route_after_analyst(s), "prepare": R.route_after_prepare(s), "human": R.after_human(s)}

    def test_no_route_ever_returns_a_list_so_there_are_no_parallel_branches(self):
        n = 0
        for s in self.states():
            for name, dest in self.routes(s).items():
                self.assertNotIsInstance(dest, (list, tuple, set), (name, s.mode, s.status))
                n += 1
        self.assertGreater(n, 10000)

    def test_only_the_designated_route_can_reach_each_full_only_node(self):
        owner = {"final_validator": {"review"}, "gate_release": {"final"}, "release": {"gate_release"}}
        self.assertEqual(set(owner), set(R.FULL_ONLY_NODES))
        for s in self.states():
            for name, dest in self.routes(s).items():
                if dest in R.FULL_ONLY_NODES:
                    self.assertIn(name, owner[dest], (name, dest, s.mode))
                if dest == "final_validator":
                    self.assertEqual(s.mode, "full", (name, s.mode))                                  # solo `full` llega a final_validator

    def test_final_validator_needs_an_approved_review_and_gate_release_comes_only_after_it(self):
        for s in self.states():
            if R.route_review(s, 3) == "final_validator":
                self.assertEqual((s.mode, s.review_ok, s.halt), ("full", True, ""))
            if R.route_final(s) == "gate_release":
                self.assertEqual((s.status, s.halt), ("running", ""))

    def test_full_goes_build_unit_e2e_reviewer_final_validator(self):
        s = TaskState(task_id="x", mode="full", build={"ok": True}, review_ok=True)
        self.assertEqual(R.route_after_build(s, 3), "verify_unit")
        self.assertEqual(R.after_verify_step("verify_e2e")(s), "verify_e2e")
        self.assertEqual(R.after_verify_step("reviewer")(s), "reviewer")
        self.assertEqual(R.route_review(s, 3), "final_validator")
        self.assertEqual(R.route_final(s), "gate_release")
        self.assertEqual(R.after_gate("release")(s), "release")

    def test_a_rejected_review_goes_back_to_the_implementer_in_full(self):
        self.assertEqual(R.route_review(TaskState(task_id="x", mode="full", review_ok=False, retries=1), 3), "implementer")


class GraphStructureTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_compiled_graph_has_no_unit_e2e_api_nodes_nor_parallel_edges(self):
        async with kit() as k:
            g = k.app.get_graph()
            names = set(g.nodes)
            for gone in ("unit", "e2e", "api"):
                self.assertNotIn(gone, names)
            for need in ("verify_unit", "verify_e2e", "verify_final", "final_validator", "gate_release", "release"):
                self.assertIn(need, names)
            sources = {}
            for e in g.edges:
                sources.setdefault(e.source, []).append(e)
            for src, edges in sources.items():
                self.assertLessEqual(len([e for e in edges if not e.conditional]), 1, f"{src} tiene varias aristas fijas (rama paralela)")
            into = lambda t: {e.source for e in g.edges if e.target == t}
            self.assertEqual(into("release"), {"gate_release"})
            self.assertEqual(into("gate_release"), {"final_validator"})
            self.assertEqual(into("final_validator"), {"reviewer"})


class FullPlanCompositionTests(unittest.TestCase):
    def test_full_requires_at_least_one_file_like_experiment_and_verify(self):
        import tempfile
        from orquestador.agents.contracts import AnalystOutput, ContractViolation, validate_plan_files
        with tempfile.TemporaryDirectory() as d:
            empty = AnalystOutput.model_validate(K.analyst_out(files=()))
            for mode in ("experiment", "verify", "full"):
                with self.subTest(mode), self.assertRaises(ContractViolation) as c:
                    validate_plan_files(empty, Path(d), [], mode)
                self.assertIn(f"el modo {mode} exige al menos un archivo en el plan", str(c.exception))
            self.assertEqual(validate_plan_files(empty, Path(d), [], "analysis"), [])


class RegistryAndRealRefusalTests(unittest.TestCase):
    def test_registry_and_agent_maps_follow_the_sequential_layout(self):
        self.assertEqual(missing_agents("full"), set())                                      # 9.6: release_manager es real (determinista)
        self.assertEqual(missing_agents("full", e2e=False), set())
        self.assertIn("e2e_tester", MODE_AGENTS["full"])
        self.assertEqual(set(WRITING_NODE_AGENT), {"implementer", "verify_unit", "verify_e2e"})
        self.assertEqual((AGENT_TO_NODE["unit_tester"], AGENT_TO_NODE["e2e_tester"], AGENT_TO_NODE["api_tester"]), ("verify_unit", "verify_e2e", None))

    def test_repos_toml_admits_full_only_in_staffpanel(self):
        """9.7: `full` real se habilita primero en staffpanel (commit cc2c7bd); metria y candidato siguen sin `full` hasta después."""
        data = tomllib.loads((CONFIG / "repos.toml").read_text(encoding="utf-8"))
        for repo in data["repos"]:
            if repo.get("kind", "frontend") == "backend":                # Etapa 12: backend de solo lectura, nunca full
                self.assertNotIn("full", repo["modes"], repo["short"])
                continue
            self.assertIn("full", repo["modes"], repo["short"])          # 2026-11-25: los tres repos admiten full

    def test_run_real_refuses_full_because_the_repo_does_not_admit_it(self):
        conn = init_db(":memory:")
        T.create_task(conn, "F1", "metria", "f", mode="full")
        repos = load_repos(CONFIG / "repos.toml")
        repos = repos.model_copy(update={"repos": [r.model_copy(update={"modes": [m for m in r.modes if m != "full"]}) for r in repos.repos]})
        with self.assertRaises(OrchestratorError) as c:
            cli._validate_real_tasks(conn, ["F1"], repos)
        self.assertIn("no admite el modo full", str(c.exception))

    def test_since_9_6_only_repos_toml_keeps_full_out_of_run_real(self):
        """Ya no falta ningún agente: si un repo admitiera `full` (9.7), `run --real` lo aceptaría; hoy lo único que lo impide es `repos.toml`."""
        from unittest import mock
        conn = init_db(":memory:")
        T.create_task(conn, "F1", "metria", "f", mode="full")
        repos = load_repos(CONFIG / "repos.toml")
        repos = repos.model_copy(update={"repos": [r.model_copy(update={"modes": [*r.modes, "full"]}) for r in repos.repos]})
        with mock.patch("orquestador.requirements.load_requirement", lambda *a, **k: "requerimiento"):
            self.assertEqual([m.id for m in cli._validate_real_tasks(conn, ["F1"], repos)], ["F1"])


class ReleaseStubIsFailClosedTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_release_stub_never_says_done(self):
        from langchain_core.runnables import RunnableConfig
        out = await make_nodes(Behavior())["release"](TaskState(task_id="x"), RunnableConfig(configurable={}))
        self.assertEqual(out, {"status": "failed", "detail": "publicación no implementada (9.6); no se publicó nada"})
        self.assertEqual(RELEASE_NOT_IMPLEMENTED, out["detail"])


class FullRealFlowTests(unittest.IsolatedAsyncioTestCase):
    async def to_release_gate(self, r):
        st = await to_plan_gate_and_on(r)
        self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-RELEASE"), (await vals(r)).values.get("detail"))
        return st

    async def test_full_with_e2e_runs_everything_in_order_and_stops_at_gate_release_without_publishing(self):
        async with K.real_kit(vscript(), tasks=F) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await self.to_release_gate(r)
            self.assertEqual(agents_run(r), AGENTS_ORDER)                                   # secuencial, en este orden
            v = (await vals(r)).values
            self.assertEqual({k: x.status for k, x in v["results"].items()}, {"build": "ok", "unit": "ok", "e2e": "ok"})
            self.assertEqual((v["unit_run"]["exit_code"], v["e2e_run"]["exit_code"]), (0, 0))   # los ejecutó el orquestador
            self.assertTrue(v["unit_baseline"]["ok"])                                       # baseline tomado también en full
            self.assertEqual(r.rt.ports.held(), {})
            for gone in ("unit", "e2e", "api"):
                self.assertEqual(r.k.log.count(gone), 0, gone)
            self.assertEqual(git_published(r), set())

    async def test_full_without_e2e_never_launches_the_e2e_tester(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=F) as r:
            await self.to_release_gate(r)
            self.assertEqual(agents_run(r), [a for a in AGENTS_ORDER if a != "e2e_tester"])
            self.assertEqual((await vals(r)).values["results"]["e2e"].status, "no_aplica")

    async def test_approving_gate_release_leaves_the_task_failed_and_publishes_nothing(self):
        async with K.real_kit(vscript(), tasks=F) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await self.to_release_gate(r)
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")
            self.assertEqual((await vals(r)).values["detail"], "publicación no implementada (9.6); no se publicó nada")
            self.assertEqual(gates(r), ["GATE-PLAN", "GATE-RELEASE"])
            self.assertEqual(r.k.log.count("release", "end"), 1)
            self.assertEqual(git_published(r), set())                                       # ni commit, ni push, ni nada
            self.assertFalse({c[0] for c in r.git_commands} & {"push", "commit", "add", "merge", "tag"})

    async def test_rejecting_gate_release_cancels_and_publishes_nothing(self):
        async with K.real_kit(vscript(), tasks=F) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await self.to_release_gate(r)
            await approve_pending(r.k, "rejected", only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "cancelled")
            self.assertEqual(r.k.log.count("release"), 0)
            self.assertEqual(git_published(r), set())

    async def test_gate_release_shows_the_evidence_and_says_approving_does_not_publish_without_release_steps(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        async with K.real_kit(vscript(), tasks=F) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await self.to_release_gate(r)
            info = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
            ev = info["evidence"]
            self.assertEqual(info["gate"], "GATE-RELEASE")
            for needle in ("CAMBIOS REALES", "CAPA 3 (recalculada ahora)", "BUILD", "UNIT (`npm test -- --watch=false`, ejecutado por el orquestador)",
                           "E2E (`npm run test:e2e`, ejecutado por el orquestador)", "DIFF COMPLETO",
                           "publicación NO disponible en este run (sin pasos de release): aprobar NO publica nada", "COMPLETA: como verify"):
                self.assertIn(needle, ev, needle)
            self.assertNotIn("Aprobar cierra el experimento", ev)

    async def test_a_rejected_review_goes_back_to_the_implementer_and_the_tests_run_again(self):
        s = vscript(frontend_implementer=[{"output": K.impl_out(), "writes": [EDIT_A], "cost": 0.40}],
                    code_reviewer=[{"output": K.review_out("request_changes", [K.finding("major")]), "cost": 0.30},
                                   {"output": K.review_out(), "cost": 0.30}])
        async with K.real_kit(s, tasks=F) as r:
            r.rt.e2e.argv = K.e2e_argv()
            await self.to_release_gate(r)
            for agent, n in (("frontend_implementer", 2), ("unit_tester", 2), ("e2e_tester", 2), ("code_reviewer", 2)):
                self.assertEqual(K.calls(r, agent), n, agent)
            order = agents_run(r)
            self.assertEqual(order[3:], ["frontend_implementer", "unit_tester", "e2e_tester", "code_reviewer",
                                         "frontend_implementer", "unit_tester", "e2e_tester", "code_reviewer"])

    async def test_a_unit_failure_in_full_never_reaches_gate_release(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=F) as r:
            r.rt.unit.argv = K.unit_argv(exit_later=1, counter=str(r.tmp / "unit.count"))
            st = await to_plan_gate_and_on(r)
            self.assertEqual(st["T-1"], "failed")
            self.assertNotIn("GATE-RELEASE", gates(r))

    async def test_needs_e2e_in_a_repo_without_e2e_is_not_approved_in_full(self):
        async with K.real_kit(vscript(), tasks=F, repo_e2e=False) as r:
            st = await to_plan_gate_and_on(r)
            v = (await vals(r)).values
            self.assertEqual(st["T-1"], "failed", v.get("detail"))
            self.assertIn("e2e requerido pero no disponible", v["detail"])

    async def test_layer_three_by_delta_applies_to_every_node_of_full(self):
        plan = K.analyst_out(files=(("src/a.ts", "modify", "x"), ("e2e/a.e2e.ts", "create", "x")), needs_e2e=True)
        base = dict(analista=[{"output": plan, "cost": 0.2}] * 2)
        cases = {
            "implementer escribe e2e": (dict(frontend_implementer=[{"output": K.impl_out(), "writes": [EDIT_A, E2E]}]), "capa3 (implementer)"),
            "unit_tester toca src": (dict(unit_tester=[{"output": K.unit_out(), "writes": [SPEC, {"path": "src/a.ts", "content": "x\n"}]}]),
                                     "cambio fuera de los archivos de su dueño (unit_tester): src/a.ts"),
            "e2e_tester modifica src": (dict(e2e_tester=[{"output": K.e2e_out(), "writes": [E2E, {"path": "src/a.ts", "content": "export const a = 99;\n"}]}]),
                                        "cambio fuera de los archivos de su dueño (e2e_tester): src/a.ts"),
        }
        for label, (over, text) in cases.items():
            with self.subTest(label):
                scr = {"unit_tester": [{"output": K.unit_out(), "writes": [SPEC]}], "e2e_tester": [{"output": K.e2e_out(), "writes": [E2E]}],
                       **base, **over}
                async with K.real_kit(exp_script(**scr), tasks=F) as r:
                    r.rt.e2e.argv = K.e2e_argv()
                    await to_plan_gate_and_on(r)
                    halt = (await vals(r)).values["halt"]
                    self.assertIn(text, halt)
                    self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "HUMAN-INTERVENTION")
                    self.assertNotIn("GATE-RELEASE", gates(r))


if __name__ == "__main__":
    unittest.main()
