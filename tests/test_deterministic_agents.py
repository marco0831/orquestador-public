"""Condiciones de REAL_AGENTS para un agente DETERMINISTA (Python, sin modelo): `final_validator`. De las seis condiciones de los agentes con modelo
le aplican (1) no lanza `claude` ni tiene perfil de escritura, (3) no cuesta, (4) flujo completo por el grafo de producción con `fake_claude`,
(5) coherencia con el registro y la configuración, (6) nunca publica; y la suya propia: decide SOLO con la evidencia del orquestador.
Las condiciones de contrato y prompt no aplican (no hay salida de modelo que validar). El registro de agentes con modelo exige el resto."""
import unittest
from pathlib import Path

from orquestador.agents.contracts import CONTRACTS
from orquestador.agents.verify import decide_verify
from orquestador.config.models import load_models
from orquestador.db import tasks as T
from orquestador.graph.registry import DETERMINISTIC_AGENTS, MODE_AGENTS, MODEL_AGENTS, REAL_AGENTS
from orquestador.graph.state import NodeResult, TaskState
from orquestador.permissions import load_permissions
from tests import realkit as K
from tests.graphkit import CONFIG, approve_pending
from tests.test_real_agents import git_published
from tests.test_verify_real import V, gates, to_plan_gate_and_on, vals, vscript


def ok_state(**over):
    base = dict(task_id="x", mode="verify", review_ok=True, e2e_applicable=False, e2e_available=False,
                results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"), "e2e": NodeResult(status="no_aplica")},
                unit_baseline={"ok": True, "exit_code": 0}, unit_run={"ok": True, "exit_code": 0, "timed_out": False})
    base.update(over)
    return TaskState(**base)


class RegistryTests(unittest.TestCase):
    def test_final_validator_is_registered_as_deterministic_and_has_no_model_contract(self):
        self.assertEqual(DETERMINISTIC_AGENTS, {"final_validator", "release_manager"})           # release_manager entró en 9.6
        self.assertIn("final_validator", REAL_AGENTS)
        self.assertNotIn("final_validator", MODEL_AGENTS)
        self.assertNotIn("final_validator", CONTRACTS)                            # no hay salida de modelo que validar
        self.assertFalse((CONFIG / "prompts" / "final_validator.md").exists())    # y nadie le escribe un prompt «por si acaso»

    def test_its_profile_is_read_only_and_cannot_run_anything(self):
        models = load_models(CONFIG / "models.toml")
        prof = load_permissions(CONFIG / "permissions.toml", models).agents["final_validator"]
        self.assertFalse(prof.writes)
        self.assertEqual(prof.tools, ["Read"])
        self.assertFalse({"Edit", "Write", "Bash"} & set(prof.tools))
        self.assertIn("final_validator", MODE_AGENTS["verify"])

    def test_verify_final_is_python_and_does_not_reference_the_runner_or_the_executor(self):
        src = (Path(__file__).parents[1] / "src" / "orquestador" / "graph" / "nodes.py").read_text(encoding="utf-8")
        body = src.split("def verify_final", 1)[1].split("def release", 1)[0]
        self.assertIn("decide_verify", body)
        for forbidden in ("executor", "claude", "rt.", "agents.run"):
            self.assertNotIn(forbidden, body, forbidden)


class DecidesOnlyWithTheOrchestratorEvidenceTests(unittest.TestCase):
    def test_a_fully_evidenced_state_is_approved(self):
        self.assertEqual(decide_verify(ok_state(), require_evidence=True), [])

    def test_results_that_say_ok_without_the_orchestrator_runs_are_not_approved_in_production(self):
        self.assertTrue(decide_verify(ok_state(unit_run=None), require_evidence=True))              # sin npm test del orquestador
        self.assertTrue(decide_verify(ok_state(unit_baseline=None), require_evidence=True))         # sin baseline
        self.assertTrue(decide_verify(ok_state(unit_run={"ok": True, "exit_code": 1}), require_evidence=True))
        self.assertTrue(decide_verify(ok_state(unit_run={"ok": True, "exit_code": 0, "timed_out": True}), require_evidence=True))

    def test_every_missing_piece_blocks_the_approval(self):
        self.assertTrue(decide_verify(ok_state(review_ok=None), require_evidence=True))
        self.assertTrue(decide_verify(ok_state(review_ok=False), require_evidence=True))
        self.assertTrue(decide_verify(ok_state(results={"build": NodeResult(status="failed"), "unit": NodeResult(status="ok")}),
                                      require_evidence=True))
        self.assertTrue(decide_verify(ok_state(results={"build": NodeResult(status="ok"), "unit": NodeResult(status="no_ejecutado")}),
                                      require_evidence=True))
        self.assertTrue(decide_verify(ok_state(e2e_applicable=True, e2e_available=False), require_evidence=True))   # needs_e2e sin E2E


class FinalValidatorInTheProductionGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_verify_on_a_repo_without_e2e_runs_end_to_end_with_e2e_tester_disabled_and_no_model_decides(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=V, repo_e2e=False, e2e_tester_enabled=False) as r:
            st = await to_plan_gate_and_on(r)
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            agents = [x[0] for x in r.k.conn.execute("SELECT agent_name FROM runs WHERE task_id='T-1' ORDER BY started_at")]
            self.assertEqual(agents, ["explorador", "analista", "ux_validator", "frontend_implementer", "unit_tester", "code_reviewer"])
            self.assertEqual(K.calls(r, "final_validator"), 0)
            self.assertEqual(K.calls(r, "e2e_tester"), 0)
            n_cost = r.k.conn.execute("SELECT COUNT(*) FROM costs k JOIN runs x ON x.id=k.run_id "
                                      "WHERE x.agent_name IN ('final_validator', 'e2e_tester')").fetchone()[0]
            self.assertEqual(n_cost, 0)                                                              # final_validator no cuesta
            v = (await vals(r)).values
            self.assertIn("verificación aprobada", v["detail"])
            self.assertEqual(v["unit_run"]["exit_code"], 0)
            await approve_pending(r.k, only={"T-1"})
            self.assertEqual((await r.k.sched.run_until_idle())["T-1"], "done")
            self.assertEqual(gates(r), ["GATE-PLAN", "GATE-CIERRE"])
            self.assertEqual(git_published(r), set())                                                # nunca publica

    async def test_a_failing_unit_run_by_the_orchestrator_is_not_approved_whatever_the_agent_said(self):
        async with K.real_kit(vscript(needs_e2e=False), tasks=V, repo_e2e=False, e2e_tester_enabled=False) as r:
            r.rt.unit.argv = K.unit_argv(exit_later=1, counter=str(r.tmp / "unit.count"))
            self.assertEqual((await to_plan_gate_and_on(r))["T-1"], "failed")
            self.assertNotIn("GATE-CIERRE", gates(r))
            self.assertEqual(K.calls(r, "final_validator"), 0)

    async def test_needs_e2e_on_a_repo_without_e2e_is_not_approved_and_still_launches_no_e2e_agent(self):
        async with K.real_kit(vscript(needs_e2e=True), tasks=V, repo_e2e=False, e2e_tester_enabled=False) as r:
            await r.k.sched.run_until_idle()
            await approve_pending(r.k)
            self.assertEqual((await r.k.sched.run_until_idle())["T-1"], "failed")
            self.assertIn("e2e requerido pero no disponible", (await vals(r)).values["detail"])
            self.assertEqual(K.calls(r, "e2e_tester"), 0)
