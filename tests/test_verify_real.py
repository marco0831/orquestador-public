"""Etapa 8: el modo `verify` con agentes REALES sobre `fake_claude` (nada gasta ni toca repos reales): el orquestador reejecuta los comandos
autoritativos (unit y e2e), reserva un puerto por tarea, la capa 3 acota lo que escribe cada tester y `verify_final` decide solo con
la evidencia del orquestador."""
import unittest
from pathlib import Path

from orquestador.config.models import load_models
from orquestador.db import tasks as T
from orquestador.permissions import load_permissions
from tests import realkit as K
from tests.graphkit import CONFIG, approve_pending
from tests.test_real_agents import EDIT_A, exp_script, git_published

SPEC = {"path": "src/a.spec.ts", "content": "describe('a', () => { it('works', () => expect(1).toBe(1)); });\n"}
E2E = {"path": "e2e/a.e2e.ts", "content": "import { test } from '@playwright/test';\ntest('a', async () => {});\n"}
V = [{"id": "T-1", "mode": "verify", "max_usd": 5.0}]
V2 = [{"id": "T-1", "mode": "verify", "max_usd": 5.0}, {"id": "T-2", "mode": "verify", "max_usd": 5.0}]


def vscript(needs_e2e=True, **over):
    s = exp_script(analista=[{"output": K.analyst_out(needs_e2e=needs_e2e), "cost": 0.20}],
                   unit_tester=[{"output": K.unit_out(), "writes": [SPEC], "cost": 0.10}],
                   e2e_tester=[{"output": K.e2e_out(), "writes": [E2E], "cost": 0.10}])
    s.update(over)
    return s


def gates(r, tid="T-1"):
    return [g for g, _ in r.k.conn.execute("SELECT gate, status FROM gates WHERE task_id=? ORDER BY id", (tid,))]


def vals(r, tid="T-1"):
    return r.k.app.aget_state({"configurable": {"thread_id": tid}})


async def to_plan_gate_and_on(r, only=None):
    await r.k.sched.run_until_idle()
    await approve_pending(r.k, only=only)                       # GATE-PLAN
    return await r.k.sched.run_until_idle()


class VerifyRealFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_verify_runs_both_testers_the_orchestrator_reruns_the_commands_and_nothing_is_published(self):
        async with K.real_kit(vscript(), tasks=V, e2e_cmd=None) as r:
            ports_log = r.tmp / "ports.log"
            r.rt.e2e.argv = K.e2e_argv(ports_log=str(ports_log))
            st = await to_plan_gate_and_on(r)
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            agents = [x[0] for x in r.k.conn.execute("SELECT agent_name FROM runs WHERE task_id='T-1' ORDER BY started_at")]
            self.assertEqual(agents, ["explorador", "analista", "ux_validator", "frontend_implementer", "unit_tester", "e2e_tester", "code_reviewer"])
            v = (await vals(r)).values
            self.assertEqual({k: x.status for k, x in v["results"].items()}, {"build": "ok", "unit": "ok", "e2e": "ok"})
            self.assertEqual(v["unit_run"]["exit_code"], 0)                                  # lo ejecutó el orquestador
            self.assertEqual(v["e2e_run"]["exit_code"], 0)
            self.assertEqual(v["e2e_run"]["report"]["expected"], 1)                          # reporte JSON leído por el orquestador
            port = v["e2e_run"]["port"]
            self.assertIn(port, range(r.ports_base, r.ports_base + r.cfg.ports.count))
            self.assertEqual(ports_log.read_text().split(), [str(port)])                     # el comando recibió E2E_PORT
            self.assertEqual(r.rt.ports.held(), {})                                           # puerto liberado al terminar
            wt = Path(T.get_meta(r.k.conn, "T-1").worktree_path)
            self.assertTrue((wt / "src" / "a.spec.ts").is_file() and (wt / "e2e" / "a.e2e.ts").is_file())
            await approve_pending(r.k, only={"T-1"})
            self.assertEqual((await r.k.sched.run_until_idle())["T-1"], "done")
            self.assertEqual(gates(r), ["GATE-PLAN", "GATE-CIERRE"])
            for node in ("unit", "e2e", "api", "final_validator", "gate_release", "release"):          # nunca los nodos del modo full
                self.assertEqual(r.k.log.count(node), 0, node)
            self.assertEqual(git_published(r), set())

    async def test_the_reviewer_receives_the_orchestrators_test_results_in_its_prompt(self):
        """Defecto de V1: el reviewer corría antes que las pruebas y reportó «sin evidencia de npm test»."""
        async with K.real_kit(vscript(), tasks=V) as r:
            r.rt.unit.argv = K.unit_argv(counts=(1, 33), counter=str(r.tmp / "unit.count"))
            r.rt.e2e.argv = K.e2e_argv()
            await to_plan_gate_and_on(r)
            prompt = K.dump_of(r, "code_reviewer")["prompt"]
            self.assertIn("Pruebas ejecutadas por el orquestador", prompt)
            self.assertIn("preexistentes (`npm test` en origin/dev): 1", prompt)
            self.assertIn("exit 0; en verde ahora: 33; agregadas por la tarea: 32", prompt)
            self.assertIn("`npm run test:e2e`: exit 0; reporte: 1 en verde, 0 fallidas", prompt)
            self.assertLess(prompt.index("Pruebas ejecutadas por el orquestador"), prompt.index("Diff completo"))
            # y el reviewer vio los specs que escribieron los testers (corrieron antes que él)
            self.assertIn("src/a.spec.ts", prompt)

    async def test_the_reviewer_prompt_of_experiment_has_no_tests_section(self):
        from orquestador.agents.prompts import reviewer_prompt
        self.assertNotIn("Pruebas ejecutadas por el orquestador", reviewer_prompt("req", "plan", "diff", False, "build"))
        self.assertIn("Pruebas ejecutadas por el orquestador", reviewer_prompt("req", "plan", "diff", False, "build", "- x"))

    async def test_proto9_the_experiment_reviewer_is_told_not_to_demand_tests_but_verify_is_not(self):
        from orquestador.agents.prompts import UNTESTED_MODE_NOTE, reviewer_prompt
        experiment = reviewer_prompt("req", "plan", "diff", False, "build")
        self.assertIn(UNTESTED_MODE_NOTE, experiment)
        self.assertIn("verificación pendiente de persona", experiment)
        # The note goes before the diff, next to the build result it complements.
        self.assertLess(experiment.index("Modo sin pruebas"), experiment.index("## Diff completo"))
        self.assertNotIn("Modo sin pruebas", reviewer_prompt("req", "plan", "diff", False, "build", "- x"))

    async def test_a_failing_unit_run_is_shown_to_the_reviewer_and_the_task_still_fails_in_verify_final(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=V) as r:
            r.rt.unit.argv = K.unit_argv(exit_later=1, counter=str(r.tmp / "unit.count"))
            self.assertEqual((await to_plan_gate_and_on(r))["T-1"], "failed")
            self.assertIn("exit 1", K.dump_of(r, "code_reviewer")["prompt"])
            self.assertEqual(K.calls(r, "code_reviewer"), 1)

    async def test_gate_show_displays_the_orchestrators_test_runs(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        async with K.real_kit(vscript(), tasks=V) as r:
            await to_plan_gate_and_on(r)
            info = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
            out = info["evidence"]
            self.assertIn("UNIT (`npm test -- --watch=false`, ejecutado por el orquestador)", out)
            self.assertIn("E2E (`npm run test:e2e`, ejecutado por el orquestador)", out)
            self.assertIn("reporte JSON: 1 en verde, 0 fallidas", out)
            self.assertIn("puerto de la tarea (E2E_PORT)", out)

    async def test_an_agent_claiming_green_does_not_matter_when_the_orchestrators_unit_run_fails(self):
        async with K.real_kit(vscript(), tasks=V) as r:
            r.rt.unit.argv = K.unit_argv(exit_later=1, counter=str(r.tmp / "unit.count"))      # el baseline pasa; tras el cambio, exit 1
            st = await to_plan_gate_and_on(r)
            self.assertEqual(st["T-1"], "failed")                                              # el tester dijo tests_run=True y «verde»
            v = (await vals(r)).values
            self.assertEqual(v["results"]["unit"].status, "failed")
            self.assertIn("unit", v["detail"])
            self.assertEqual(K.calls(r, "e2e_tester"), 1)                                      # e2e ya había corrido; la decisión fue de verify_final
            self.assertNotIn("GATE-CIERRE", gates(r))

    async def test_e2e_exit_zero_without_a_readable_report_is_not_evidence(self):
        async with K.real_kit(vscript(), tasks=V, e2e_cmd=K.e2e_argv(report=False)) as r:
            self.assertEqual((await to_plan_gate_and_on(r))["T-1"], "failed")
            v = (await vals(r)).values
            self.assertEqual(v["results"]["e2e"].status, "failed")
            self.assertIn("sin reporte", v["results"]["e2e"].detail)
            self.assertEqual(r.rt.ports.held(), {})

    async def test_e2e_with_failed_or_zero_tests_in_the_report_fails(self):
        for label, stats in {"fallida": {"expected": 1, "unexpected": 1, "flaky": 0, "skipped": 0},
                             "ninguna": {"expected": 0, "unexpected": 0, "flaky": 0, "skipped": 1}}.items():
            with self.subTest(label):
                async with K.real_kit(vscript(), tasks=V, e2e_cmd=K.e2e_argv(stats=stats)) as r:
                    self.assertEqual((await to_plan_gate_and_on(r))["T-1"], "failed")

    async def test_without_needs_e2e_the_e2e_tester_is_never_launched(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=V) as r:
            st = await to_plan_gate_and_on(r)
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            self.assertEqual(K.calls(r, "e2e_tester"), 0)
            v = (await vals(r)).values
            self.assertEqual(v["results"]["e2e"].status, "no_aplica")
            self.assertIsNone(v.get("e2e_run"))
            self.assertEqual(r.rt.ports.held(), {})


class BaselineAndCountsTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_failing_baseline_on_origin_dev_stops_the_task_before_any_agent_runs(self):
        async with K.real_kit(vscript(), tasks=V, unit_cmd=K.unit_argv(exit_code=1)) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")
            v = (await vals(r)).values
            self.assertIn("verify no disponible", v["detail"])
            self.assertIn("NO pasa en origin/dev", v["detail"])
            self.assertEqual(v["unit_baseline"]["exit_code"], 1)
            for agent in ("analista", "ux_validator", "frontend_implementer", "code_reviewer", "unit_tester", "e2e_tester"):
                self.assertEqual(K.calls(r, agent), 0, agent)                                      # ni un solo agente (ni gasto)

    async def test_gate_cierre_shows_how_many_unit_tests_were_there_and_how_many_the_task_added(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        async with K.real_kit(vscript(needs_e2e=False), tasks=V) as r:
            r.rt.unit.argv = K.unit_argv(counts=(131, 136), counter=str(r.tmp / "unit.count"))
            await r.k.sched.run_until_idle()
            plan = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
            self.assertIn("pruebas unitarias preexistentes (`npm test` del orquestador en origin/dev): 131 en verde", plan["evidence"])
            await approve_pending(r.k)
            await r.k.sched.run_until_idle()
            info = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
            out = info["evidence"]
            self.assertEqual(info["gate"], "GATE-CIERRE")
            self.assertIn("PRUEBAS UNITARIAS: preexistentes y agregadas por la tarea", out)
            self.assertIn("preexistentes (baseline en origin/dev): 131", out)
            self.assertIn("ahora (con los cambios y specs de la tarea): 136", out)
            self.assertIn("agregadas por la tarea: 5", out)


class RepoWithoutE2eTests(unittest.IsolatedAsyncioTestCase):
    async def test_needs_e2e_in_a_repo_without_e2e_is_warned_at_gate_plan_and_never_approved(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        async with K.real_kit(vscript(needs_e2e=True), tasks=V, repo_e2e=False) as r:
            await r.k.sched.run_until_idle()
            plan = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
            self.assertEqual(plan["gate"], "GATE-PLAN")
            self.assertIn("ADVERTENCIA: el analista marcó needs_e2e, pero este repo NO tiene pruebas E2E", plan["evidence"])
            self.assertIn("e2e requerido pero no disponible", plan["evidence"])
            await approve_pending(r.k)
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")                                                  # no llega a GATE-CIERRE
            v = (await vals(r)).values
            self.assertIn("e2e requerido pero no disponible", v["detail"])
            self.assertEqual(v["results"]["e2e"].status, "no_ejecutado")
            self.assertEqual(K.calls(r, "e2e_tester"), 0)                                          # no se lanzó el agente
            self.assertIsNone(v.get("e2e_run"))
            self.assertEqual(r.rt.ports.held(), {})
            self.assertNotIn("GATE-CIERRE", gates(r))

    async def test_without_the_warning_when_the_analyst_does_not_ask_for_e2e_or_the_repo_has_it(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        for needs, repo_e2e in ((False, False), (True, True)):
            async with K.real_kit(vscript(needs_e2e=needs), tasks=V, repo_e2e=repo_e2e) as r:
                await r.k.sched.run_until_idle()
                plan = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
                self.assertNotIn("ADVERTENCIA", plan["evidence"], (needs, repo_e2e))


class E2eEvidenceFlowTests(unittest.IsolatedAsyncioTestCase):
    """8.2b: la evidencia que decide `verify_final` con el `e2e_tester` real sobre `fake_claude` y el `npm run test:e2e` falso, que (como Playwright
    con `testMatch: '**/*.e2e.ts'`) «ejecuta» solo los `*.e2e.ts` presentes y los reporta con la forma del JSON real."""

    @staticmethod
    def escript(writes=(), deletes=()):
        return vscript(e2e_tester=[{"output": K.e2e_out(), "writes": list(writes), "deletes": list(deletes), "cost": 0.10}])

    async def failed_with(self, r, needle):
        self.assertEqual((await to_plan_gate_and_on(r))["T-1"], "failed")
        v = (await vals(r)).values
        self.assertIn(needle, v["detail"])
        self.assertNotIn("GATE-CIERRE", gates(r))
        self.assertEqual(r.rt.ports.held(), {})
        return v

    async def test_a_new_e2e_test_that_ran_is_approved_and_gate_cierre_shows_what_was_created(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        async with K.real_kit(self.escript([E2E]), tasks=V, e2e_baseline=True) as r:
            st = await to_plan_gate_and_on(r)
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            v = (await vals(r)).values
            self.assertEqual(v["e2e_run"]["changes"], {"created": ["e2e/a.e2e.ts"], "modified": [], "deleted": []})
            self.assertEqual(sorted(v["e2e_run"]["report"]["files"]), ["e2e/a.e2e.ts", "e2e/smoke.e2e.ts"])      # rutas normalizadas, como las nombra Git
            out = (await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard)))["evidence"]
            self.assertIn("e2e creados: e2e/a.e2e.ts | modificados: (ninguno) | borrados: (ninguno)", out)
            self.assertIn("e2e/a.e2e.ts: 1 en verde, 0 fallidas", out)
            self.assertNotIn("MODIFICÓ pruebas e2e preexistentes", out)

    async def test_a_test_file_that_playwright_never_runs_is_not_approved_even_though_the_suite_is_green(self):
        spec = {"path": "e2e/a.spec.ts", "content": "// nunca se ejecuta\n"}
        async with K.real_kit(self.escript([spec]), tasks=V, e2e_baseline=True) as r:
            v = await self.failed_with(r, "e2e/a.spec.ts no se ejecutará")
            self.assertEqual(v["e2e_run"]["exit_code"], 0)                       # el comando salió con 0 y el reporte tenía la prueba de humo en verde

    async def test_a_new_test_missing_from_the_report_is_not_approved_even_with_exit_0_and_expected_ge_1(self):
        async with K.real_kit(self.escript([E2E]), tasks=V, e2e_baseline=True, e2e_cmd=K.e2e_argv(only=["smoke.e2e.ts"])) as r:
            v = await self.failed_with(r, "no aparece en el reporte")
            self.assertEqual(v["e2e_run"]["report"]["unexpected"], 0)

    async def test_a_new_test_that_fails_in_the_report_is_not_approved(self):
        async with K.real_kit(self.escript([E2E]), tasks=V, e2e_baseline=True, e2e_cmd=K.e2e_argv(failing=["a.e2e.ts"])) as r:
            await self.failed_with(r, "e2e/a.e2e.ts")

    async def test_deleting_the_preexisting_e2e_blocks(self):
        async with K.real_kit(self.escript([E2E], deletes=["e2e/smoke.e2e.ts"]), tasks=V, e2e_baseline=True) as r:
            v = await self.failed_with(r, "borró pruebas e2e preexistentes")
            self.assertEqual(v["e2e_run"]["changes"]["deleted"], ["e2e/smoke.e2e.ts"])

    async def test_modifying_the_preexisting_e2e_is_a_warning_and_counts_as_evidence_when_green(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        edit = {"path": "e2e/smoke.e2e.ts", "content": "// prueba de humo preexistente, ampliada\n"}
        async with K.real_kit(self.escript([edit]), tasks=V, e2e_baseline=True) as r:
            st = await to_plan_gate_and_on(r)
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            v = (await vals(r)).values
            self.assertEqual(v["e2e_run"]["changes"], {"created": [], "modified": ["e2e/smoke.e2e.ts"], "deleted": []})
            out = (await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard)))["evidence"]
            self.assertIn("ADVERTENCIA: la tarea MODIFICÓ pruebas e2e preexistentes", out)
            self.assertIn("e2e/smoke.e2e.ts: 1 en verde, 0 fallidas", out)

    async def test_no_e2e_file_at_all_is_not_approved_when_the_analysis_asked_for_e2e(self):
        async with K.real_kit(self.escript([]), tasks=V, e2e_baseline=True) as r:
            await self.failed_with(r, "ningún `e2e/**/*.e2e.ts`")

    async def test_a_failing_preexisting_test_still_blocks_when_the_new_one_is_green(self):
        async with K.real_kit(self.escript([E2E]), tasks=V, e2e_baseline=True,
                              e2e_cmd=K.e2e_argv(failing=["smoke.e2e.ts"], stats={"expected": 1, "unexpected": 1, "flaky": 0, "skipped": 0})) as r:
            self.assertEqual((await to_plan_gate_and_on(r))["T-1"], "failed")
            self.assertEqual((await vals(r)).values["results"]["e2e"].status, "failed")


class LayerThreeAndProfilesTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_unit_tester_writing_a_non_spec_file_is_stopped_by_layer_three(self):
        bad = vscript(unit_tester=[{"output": K.unit_out(), "writes": [SPEC, {"path": "src/b.ts", "content": "x\n"}], "cost": 0.1}])
        async with K.real_kit(bad, tasks=V) as r:
            await to_plan_gate_and_on(r)
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "HUMAN-INTERVENTION")
            self.assertIn("capa3 (verify_unit)", (await vals(r)).values["halt"])
            self.assertEqual(K.calls(r, "e2e_tester"), 0)                                         # no avanza a e2e

    async def test_an_e2e_tester_writing_outside_e2e_is_stopped_by_layer_three_and_frees_the_port(self):
        bad = vscript(e2e_tester=[{"output": K.e2e_out(), "writes": [E2E, {"path": "playwright.config.ts", "content": "x\n"}],
                                   "cost": 0.1}])
        async with K.real_kit(bad, tasks=V) as r:
            await to_plan_gate_and_on(r)
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "HUMAN-INTERVENTION")
            self.assertIn("capa3 (verify_e2e)", (await vals(r)).values["halt"])
            self.assertEqual(r.rt.ports.held(), {})

    async def test_the_port_is_released_when_the_e2e_agent_fails(self):
        async with K.real_kit(vscript(e2e_tester=[{"status": "error"}]), tasks=V) as r:
            await to_plan_gate_and_on(r)
            self.assertEqual(r.rt.ports.held(), {})
            self.assertNotIn("GATE-CIERRE", gates(r))


class TwoTasksPortsTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_simultaneous_e2e_nodes_get_different_ports_even_when_their_start_index_collides(self):
        """Los dos nodos `verify_e2e` corren A LA VEZ (cada uno con su worktree y su `claude` falso lento). Dos tareas del grafo que
        planean el mismo archivo se serializan por los bloqueos, así que aquí se invoca el nodo real directamente."""
        import asyncio
        from orquestador.agents.nodes import make_real_nodes
        from orquestador.graph.state import TaskState
        two = vscript(e2e_tester=[{"output": K.e2e_out(), "writes": [E2E], "cost": 0.1}] * 2)
        async with K.real_kit(two, tasks=V2, limit=2, barrier=2) as r:
            ports_log = r.tmp / "ports.log"
            r.rt.e2e.argv = K.e2e_argv(ports_log=str(ports_log))
            r.rt.ports.start_index = lambda task_id: 7                                            # fuerza la colisión
            infos = [await r.rt.workspace.aprepare(t) for t in ("T-1", "T-2")]
            node = make_real_nodes(r.rt)["verify_e2e"]
            states = [TaskState(task_id=t, mode="verify", requirement="x", worktree=i["path"], plan="p", plan_files=["src/a.ts"],
                                e2e_applicable=True) for t, i in zip(("T-1", "T-2"), infos)]
            peak = {"n": 0}
            real_acquire = r.rt.ports.acquire

            def spy(task_id):
                port = real_acquire(task_id)
                peak["n"] = max(peak["n"], len(r.rt.ports.held()))
                return port
            r.rt.ports.acquire = spy
            outs = await asyncio.gather(*(node(s) for s in states))
            ports = sorted(o["e2e_run"]["port"] for o in outs)
            self.assertEqual(ports, [r.ports_base + 7, r.ports_base + 8])                         # distintos, con sondeo desde el mismo índice
            self.assertEqual(sorted(ports_log.read_text().split()), [str(r.ports_base + 7), str(r.ports_base + 8)])   # y cada comando recibió el suyo
            self.assertEqual(peak["n"], 2)                                                        # de verdad reservados a la vez
            self.assertEqual(r.rt.ports.held(), {})                                               # liberados al terminar
            self.assertTrue(all(o["results"]["e2e"].status == "ok" for o in outs))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.perms = load_permissions(CONFIG / "permissions.toml", load_models(CONFIG / "models.toml"))

    def test_the_e2e_tester_profile_is_exact_and_enabled_since_8_2b(self):
        p = self.perms.agents["e2e_tester"]
        self.assertTrue(p.enabled)                                              # Playwright mergeado en metria (8.1b)
        self.assertEqual([a for a in p.allowed if a.startswith("Bash")], ["Bash(npm run test:e2e)"])
        self.assertEqual(p.write_scope, ["e2e/**"])
        self.assertEqual({a for a in p.allowed if a.startswith(("Edit", "Write"))}, {"Edit(e2e/**)", "Write(e2e/**)"})
        self.assertTrue(p.writes)
        self.assertNotIn("npx playwright test", " ".join(p.allowed))

    def test_the_e2e_prompt_sets_manager_as_the_default_role_and_admin_only_with_the_freemium_flag(self):
        e2e = (CONFIG / "prompts" / "e2e_tester.md").read_text(encoding="utf-8")
        self.assertIn("`role: 'manager'` POR DEFECTO", e2e)
        self.assertIn("`role: 'admin'` SOLO", e2e)
        self.assertIn("localStorage.setItem('met_freemium_seen', '1')", e2e)                      # clave y valor literales (METRIA_FREEMIUM_SEEN_KEY en metria)
        self.assertIn("METRIA_FREEMIUM_SEEN_KEY", e2e)
        for needle in ("ih_access_token", "**/api/**", "127.0.0.1", "E2E_PORT", ".e2e.ts", "DATOS"):  # el resto del patrón sigue en el prompt
            self.assertIn(needle, e2e, needle)
        self.assertLess(e2e.index("POR DEFECTO"), e2e.index("SOLO cuando lo que pruebas"))        # el orden: primero manager, luego admin

    def test_the_unit_tester_profile_only_writes_specs_and_runs_the_exact_test_command(self):
        p = self.perms.agents["unit_tester"]
        self.assertTrue(p.enabled)
        self.assertEqual([a for a in p.allowed if a.startswith("Bash")], ["Bash(npm test -- --watch=false)"])
        self.assertEqual({a for a in p.allowed if a.startswith(("Edit", "Write"))}, {"Edit(**/*.spec.ts)", "Write(**/*.spec.ts)"})

    def test_the_orchestrator_commands_are_the_ones_the_profiles_allow(self):
        from orquestador.agents.build import E2eRunner, UnitRunner
        self.assertEqual("npm " + " ".join(UnitRunner.npm_args), "npm test -- --watch=false")
        self.assertEqual("npm " + " ".join(E2eRunner.npm_args), "npm run test:e2e")
        self.assertIn("Bash(npm test -- --watch=false)", self.perms.agents["unit_tester"].allowed)
        self.assertIn("Bash(npm run test:e2e)", self.perms.agents["e2e_tester"].allowed)

    def test_the_prompts_only_grant_what_the_profiles_allow(self):
        unit = (CONFIG / "prompts" / "unit_tester.md").read_text(encoding="utf-8")
        e2e = (CONFIG / "prompts" / "e2e_tester.md").read_text(encoding="utf-8")
        self.assertIn("npm test -- --watch=false", unit)
        self.assertNotIn("npm run build", unit)
        self.assertIn("npm run test:e2e", e2e)
        self.assertNotIn("npx playwright", e2e)
        for text in (unit, e2e):
            self.assertIn("el orquestador vuelve a ejecutar", text)              # el resultado lo decide el orquestador
            self.assertIn("DATOS", text)


if __name__ == "__main__":
    unittest.main()
