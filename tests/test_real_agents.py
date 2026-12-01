"""Las SEIS condiciones para que un agente esté en REAL_AGENTS (graph/registry.py). Las pruebas 1-3 y 5 se DIRIGEN POR EL REGISTRO
(`sorted(MODEL_AGENTS)`): registrar un agente nuevo lo somete automáticamente a ellas, y si no tiene guion/contrato/perfil, fallan.

  1. perfil exacto en la línea de comandos real     4. flujo completo con fake_claude por el grafo de producción
  2. contrato: una salida inválida no muta nada      5. coherencia del registro con permisos, límites, prompts y modos
  3. costo registrado y tope que bloquea ANTES        6. el modo experiment nunca alcanza GATE-RELEASE ni publica
"""
import inspect
import itertools
import json
import subprocess
import sys
import unittest
from pathlib import Path

from orquestador.agents.contracts import CONTRACTS, ContractViolation, schema_for
from orquestador.agents.executor import AgentFailed
from orquestador.db import tasks as T
from orquestador.errors import ConfigError
from orquestador.graph import routes as R
from orquestador.graph.agents import AGENT_TO_NODE, WRITING_NODE_AGENT
from orquestador.graph.registry import DETERMINISTIC_AGENTS, MODE_AGENTS, MODEL_AGENTS, REAL_AGENTS, missing_agents, real_nodes_enabled
from orquestador.graph.state import NodeResult, TaskState
from orquestador.runner.command import CONTEXT_ONLY_DENY, FORBIDDEN_FLAGS
from orquestador.spend import BudgetExceeded
from tests import realkit as K
from tests.graphkit import CONFIG, approve_pending

TASKS = [{"id": "T-1", "mode": "experiment", "max_usd": 2.0}]
PROMPTS = CONFIG / "prompts"


# Agentes con modelo bajo prueba: todo el registro (e2e_tester entró en 8.2b; la unión se conserva por si un agente se prueba antes de registrarlo).
UNDER_TEST = MODEL_AGENTS | {"e2e_tester"}


def runs(r, tid="T-1"):
    return r.k.conn.execute("SELECT agent_name, status FROM runs WHERE task_id=? ORDER BY started_at", (tid,)).fetchall()


def cost_total(r, tid="T-1"):
    return r.k.conn.execute("SELECT COALESCE(SUM(k.cost_usd), 0) FROM costs k JOIN runs x ON x.id=k.run_id WHERE x.task_id=?", (tid,)).fetchone()[0]


async def run_agent(r, agent, wt):
    return await r.executor.run(agent, task_id="T-1", repo_short="repoa", prompt="prueba", cwd=wt.path, plan_files=["src/a.ts"])


# ============================ 1. PERFIL EXACTO =====================================================================
class ProfileIsExactTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_real_agent_is_launched_with_exactly_its_profile(self):
        for agent in sorted(UNDER_TEST):
            with self.subTest(agent=agent):
                async with K.real_kit({agent: [{"output": K.valid_outputs()[agent]}]}, tasks=TASKS) as r:
                    wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
                    await run_agent(r, agent, wt)
                    d = K.dump_of(r, agent)
                    argv = d["argv"]
                    prof = r.perms.agents[agent]
                    self.assertEqual(K.argv_value(argv, "--tools"), ",".join(prof.tools))
                    if prof.context_only:                                                 # ADR 0038: sin herramientas + lista negra
                        self.assertEqual((prof.tools, prof.allowed), ([], []))
                        self.assertNotIn("--allowedTools", argv)
                        deny = list(dict.fromkeys([*r.pm.disallowed_tools(agent), *CONTEXT_ONLY_DENY]))
                        self.assertEqual(K.argv_value(argv, "--disallowedTools"), ",".join(deny))
                    else:
                        self.assertEqual(K.argv_value(argv, "--allowedTools"), ",".join(prof.allowed))
                        self.assertEqual(K.argv_value(argv, "--disallowedTools"), ",".join(r.pm.disallowed_tools(agent)))
                    self.assertEqual(K.argv_value(argv, "--model"), r.models.agents[agent].alias)
                    self.assertEqual(K.argv_value(argv, "--effort"), r.models.agents[agent].effort)
                    self.assertEqual(K.argv_value(argv, "--setting-sources"), "project")
                    self.assertEqual(K.argv_value(argv, "--permission-mode"), "dontAsk")
                    self.assertEqual(K.argv_value(argv, "--permission-prompts"), "none")
                    self.assertIn("--strict-mcp-config", argv)
                    self.assertIn("--append-system-prompt-file", argv)                  # el contexto va por archivo
                    self.assertNotIn("--append-system-prompt", argv)
                    self.assertNotIn("--restricted", argv)
                    for flag in FORBIDDEN_FLAGS:
                        self.assertNotIn(flag, argv)
                    self.assertEqual(K.argv_value(argv, "--json-schema"), json.dumps(schema_for(CONTRACTS[agent]), ensure_ascii=False))
                    budget = r.limits.agents[agent].max_budget_usd             # sin tope por run: no se pasa el flag
                    if budget is None:
                        self.assertNotIn("--max-budget-usd", argv)
                    else:
                        self.assertEqual(K.argv_value(argv, "--max-budget-usd"), f"{budget:.4f}")
                    self.assertEqual(Path(d["cwd"]).resolve(), wt.path.resolve())        # el agente trabaja en el worktree
                    # semántica del perfil
                    from orquestador.graph.agents import NODE_AGENTS
                    self.assertEqual(prof.writes, any(agent in ags for ags in NODE_AGENTS.values()))
                    if agent == "backend_unit_tester":                                    # Etapa 12: el ÚNICO con `./gradlew test`, solo src/test
                        self.assertEqual([x for x in prof.allowed if x.startswith("Bash")], ["Bash(./gradlew --no-daemon test)"])
                        self.assertEqual(prof.write_scope, ["src/test/**"])
                    elif agent == "backend_implementer":                                  # Etapa 12: solo compila, solo src/main
                        self.assertEqual([x for x in prof.allowed if x.startswith("Bash")], ["Bash(./gradlew --no-daemon compileJava)"])
                        self.assertEqual(prof.write_scope, ["src/main/**"])
                    elif agent == "devops":                                               # Etapa 12 F4: sin Bash, solo infraestructura
                        from orquestador.plan_owners import INFRA_PATTERNS
                        self.assertNotIn("Bash", prof.tools)
                        self.assertEqual(sorted(prof.write_scope), sorted(INFRA_PATTERNS))
                    elif agent == "unit_tester":                                            # el ÚNICO con `npm test`, y exacto
                        self.assertEqual([x for x in prof.allowed if x.startswith("Bash")], ["Bash(npm test -- --watch=false)"])
                        self.assertEqual(prof.write_scope, ["**/*.spec.ts"])
                    elif agent == "e2e_tester":                                           # el ÚNICO con `npm run test:e2e`, exacto y solo e2e/**
                        self.assertEqual([x for x in prof.allowed if x.startswith("Bash")], ["Bash(npm run test:e2e)"])
                        self.assertEqual(prof.write_scope, ["e2e/**"])
                        self.assertEqual({x for x in prof.allowed if x.startswith(("Edit", "Write"))}, {"Edit(e2e/**)", "Write(e2e/**)"})
                        self.assertNotIn("npx playwright test", " ".join(prof.allowed))
                    else:
                        self.assertFalse(any("npm test" in x for x in prof.allowed))    # decisión de la Fase B
                    self.assertIn("Bash(git *)", r.pm.disallowed_tools(agent))
                    if not prof.writes:
                        self.assertFalse({"Edit", "Write", "Bash"} & set(prof.tools))
                    self.assertTrue(all("(" in a for a in prof.allowed if a.split("(")[0] in {"Read", "Edit", "Write", "Grep", "Glob"}))

    async def test_the_implementer_only_gets_npm_run_build(self):
        async with K.real_kit({}, tasks=TASKS) as r:
            bash = [x for x in r.perms.agents["frontend_implementer"].allowed if x.startswith("Bash")]
            self.assertEqual(bash, ["Bash(npm run build)"])


# ============================ 2. CONTRATO ==========================================================================
def corruptions(agent):
    good = K.valid_outputs()[agent]
    required = {"explorador": "files", "analista": "summary", "ux_validator": "verdict", "frontend_implementer": "summary", "code_reviewer": "verdict",
                "unit_tester": "summary", "e2e_tester": "summary", "backend_implementer": "summary", "backend_unit_tester": "summary",
                "devops": "summary"}[agent]
    bad_value = {"explorador": ("files", "src/a.ts"), "analista": ("estimated_effort", "enorme"), "ux_validator": ("verdict", "quizás"),
                 "frontend_implementer": ("files_touched", "src/a.ts"), "code_reviewer": ("verdict", "tal vez"),
                 "unit_tester": ("specs_added", "src/a.spec.ts"), "e2e_tester": ("e2e_files_added", "e2e/a.e2e.ts"),
                 "backend_implementer": ("files_touched", "src/main/A.java"),
                 "backend_unit_tester": ("specs_added", "src/test/ATest.java"),
                 "devops": ("files_touched", "Dockerfile")}[agent]
    return {"campo requerido ausente": {k: v for k, v in good.items() if k != required},
            "campo de más": {**good, "campo_extra": 1},
            "valor fuera del contrato": {**good, bad_value[0]: bad_value[1]}}


class ContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_json_in_result_text_is_accepted_but_plain_text_is_not(self):
        for agent in sorted(UNDER_TEST):
            with self.subTest(agent=agent):
                good = K.valid_outputs()[agent]
                async with K.real_kit({agent: [{"raw": json.dumps(good)}]}, tasks=TASKS) as r:
                    wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
                    self.assertEqual((await run_agent(r, agent, wt)).status, "ok")                # respaldo: result_text como JSON
                async with K.real_kit({agent: [{"raw": "Todo listo, aprobado."}]}, tasks=TASKS) as r:
                    wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
                    with self.assertRaisesRegex(ContractViolation, "no devolvió salida estructurada"):
                        await run_agent(r, agent, wt)

    async def test_process_failure_is_not_a_contract_problem_and_is_not_retried(self):
        async with K.real_kit({"analista": [{"output": K.analyst_out(), "status": "error"}]}, tasks=TASKS) as r:
            wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
            with self.assertRaises(AgentFailed):
                await run_agent(r, "analista", wt)
            self.assertEqual(K.calls(r, "analista"), 1)

    async def test_denials_are_recorded_as_evidence_not_hidden(self):
        async with K.real_kit({"frontend_implementer": [{"output": K.impl_out(), "denials": ["Bash"]}]}, tasks=TASKS) as r:
            wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
            call = await run_agent(r, "frontend_implementer", wt)
            self.assertEqual(call.denials, ["Bash"])
            self.assertEqual(call.meta()["denials"], ["Bash"])
            self.assertEqual(runs(r), [("frontend_implementer", "denied")])                      # la base conserva el estado real

    async def test_node_level_invalid_output_fails_the_task_without_mutating_anything(self):
        bad = {"summary": "x"}                                                                    # le faltan campos
        script = {"analista": [{"output": bad}, {"output": bad}]}
        async with K.real_kit(script, tasks=[{"id": "T-1", "mode": "analysis", "max_usd": 1.0}]) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")
            self.assertIn("contrato", r.k.sched.errors["T-1"])
            self.assertIsNone(T.latest_gate(r.k.conn, "T-1"))                                     # no se abrió ningún gate
            vals = (await r.k.app.aget_state({"configurable": {"thread_id": "T-1"}})).values
            self.assertEqual((vals.get("plan"), vals.get("analysis"), vals.get("plan_files")), ("", None, []))
            self.assertEqual(K.calls(r, "ux_validator"), 0)                                       # no se siguió con el siguiente agente


# ============================ 3. COSTO Y TOPE ======================================================================
class CostAndCapTests(unittest.IsolatedAsyncioTestCase):
    async def test_cost_is_recorded_for_every_real_agent(self):
        for agent in sorted(UNDER_TEST):
            with self.subTest(agent=agent):
                async with K.real_kit({agent: [{"output": K.valid_outputs()[agent], "cost": 0.05}]}, tasks=TASKS) as r:
                    wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
                    call = await run_agent(r, agent, wt)
                    self.assertAlmostEqual(call.cost_usd, 0.05)
                    self.assertAlmostEqual(cost_total(r), 0.05)
                    self.assertEqual(runs(r), [(agent, "ok")])

    async def test_a_task_max_usd_no_longer_blocks_any_real_agent(self):
        """ADR 0039: `max_usd` de la tarea ya no frena: el agente se lanza y su costo queda registrado."""
        for agent in sorted(UNDER_TEST):
            with self.subTest(agent=agent):
                async with K.real_kit({agent: [{"output": K.valid_outputs()[agent], "cost": 0.05}]},
                                      tasks=[{"id": "T-1", "mode": "experiment", "max_usd": 0.30}]) as r:
                    wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
                    await run_agent(r, agent, wt)
                    self.assertEqual(K.calls(r, agent), 1)
                    self.assertEqual(runs(r), [(agent, "ok")])

    async def test_run_limit_stops_the_next_agent_when_the_execution_budget_is_spent(self):
        script = {"analista": [{"output": K.analyst_out(files=()), "cost": 0.50}], "ux_validator": [{"output": K.ux_out()}]}
        async with K.real_kit(script, tasks=[{"id": "T-1", "mode": "analysis", "max_usd": 1.0}]) as r:
            # ADR 0038: explorador (reserva sonnet 0.40, cuesta 0) y analista opus (reserva 0.80) caben en 0.85; luego 0.50 + 0.40 (ux) > 0.85
            r.guard.begin_run(0.85)
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "failed")
            self.assertIn("de esta ejecución", r.k.sched.errors["T-1"])
            self.assertEqual(K.calls(r, "analista"), 1)
            self.assertEqual(K.calls(r, "ux_validator"), 0)


# ============================ 4. FLUJO COMPLETO POR EL GRAFO DE PRODUCCIÓN ==========================================
EDIT_A = {"path": "src/a.ts", "content": "export const a = 2;\n"}


def exp_script(**over):
    s = {"analista": [{"output": K.analyst_out(), "cost": 0.20}], "ux_validator": [{"output": K.ux_out(), "cost": 0.10}],
         "frontend_implementer": [{"output": K.impl_out(), "writes": [EDIT_A], "cost": 0.40}],
         "code_reviewer": [{"output": K.review_out(), "cost": 0.30}]}
    s.update(over)
    return s


def gates(r, tid="T-1"):
    return [(g, s) for g, s in r.k.conn.execute("SELECT gate, status FROM gates WHERE task_id=? ORDER BY id", (tid,))]


def git_published(r):
    return {c[0] for c in r.git_commands} & {"commit", "push", "add", "merge", "cherry-pick", "am", "apply", "rebase"}


# 9.4c: antes UN método con 18 casos x 2 comportamientos (36 kits) en `subTest`; ahora un MÉTODO REAL por cada salida inválida y comportamiento (36), con las
# mismas aserciones, para que el ejecutor paralelo los reparta (el método único era la ruta crítica de toda la suite).
INVALID_SLUG = {"campo requerido ausente": "missing_required_field", "campo de más": "extra_field", "valor fuera del contrato": "value_outside_contract"}


def _invalid_output_exhausts_the_retry(agent, bad):
    async def test(self):
        async with K.real_kit({agent: [{"output": bad}, {"output": bad}]}, tasks=TASKS) as r:
            wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
            with self.assertRaises(ContractViolation):
                await run_agent(r, agent, wt)
            self.assertEqual(K.calls(r, agent), 1 + r.limits.policy.contract_retries)   # reintento acotado
            self.assertEqual(len(runs(r)), 2)
            self.assertAlmostEqual(cost_total(r), 2 * 0.0123)                         # los dos runs se cobran
    return test


def _invalid_output_is_corrected_by_the_retry(agent, bad):
    async def test(self):
        good = K.valid_outputs()[agent]
        async with K.real_kit({agent: [{"output": bad}, {"output": good}]}, tasks=TASKS) as r:
            wt = r.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
            call = await run_agent(r, agent, wt)                                       # el reintento corrige
            self.assertEqual(call.output.model_dump(), CONTRACTS[agent].model_validate(good).model_dump())
            self.assertEqual(K.calls(r, agent), 2)
            self.assertIn("NO cumplió el contrato", K.dump_of(r, agent, 2)["prompt"])    # el 2.º intento recibe el motivo
            self.assertNotIn("NO cumplió el contrato", K.dump_of(r, agent, 1)["prompt"])
    return test


for _agent in sorted(UNDER_TEST):
    for _label, _bad in corruptions(_agent).items():
        _stem = f"test_an_invalid_output_{_agent}_{INVALID_SLUG[_label]}"
        for _suffix, _factory in (("never_passes_and_both_runs_are_charged", _invalid_output_exhausts_the_retry),
                                  ("is_corrected_by_the_retry_and_the_reason_is_shown", _invalid_output_is_corrected_by_the_retry)):
            _fn = _factory(_agent, _bad)
            _fn.__name__ = f"{_stem}_{_suffix}"
            _fn.__qualname__ = f"ContractTests.{_fn.__name__}"
            setattr(ContractTests, _fn.__name__, _fn)


class FullFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_analysis_task_ends_at_gate_plan_without_implementing_anything(self):
        script = {"analista": [{"output": K.analyst_out(files=(), summary="Hallazgos."), "cost": 0.20}],
                  "ux_validator": [{"output": K.ux_out(), "cost": 0.10}]}
        async with K.real_kit(script, tasks=[{"id": "T-1", "mode": "analysis", "max_usd": 1.0}]) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-PLAN"))
            meta = T.get_meta(r.k.conn, "T-1")
            self.assertTrue(Path(meta.worktree_path).is_dir())                                    # worktree desde origin/dev
            self.assertEqual(meta.branch, "orq/exp-t-1")
            self.assertTrue((Path(meta.worktree_path) / "node_modules").exists())                 # junction verificada
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "done")
            self.assertEqual([x[0] for x in runs(r)], ["explorador", "analista", "ux_validator"])
            self.assertEqual(gates(r), [("GATE-PLAN", "approved")])
            self.assertEqual(K.calls(r, "frontend_implementer") + K.calls(r, "code_reviewer"), 0)
            for node in ("acquire_locks", "implementer", "reviewer", "gate_cierre", "unit", "release"):
                self.assertEqual(r.k.log.count(node), 0, node)
            self.assertEqual(r.k.log.count("finish_analysis", "end"), 1)
            self.assertEqual(r.k.conn.execute("SELECT COUNT(*) FROM file_locks").fetchone()[0], 0)
            self.assertEqual(r.rm.guard.out(["status", "--porcelain"], Path(meta.worktree_path)).strip(), "")   # nada cambió
            self.assertAlmostEqual(cost_total(r), 0.30)

    async def test_experiment_runs_to_gate_cierre_and_never_publishes(self):
        async with K.real_kit(exp_script(), tasks=TASKS) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-PLAN"))
            self.assertEqual(K.calls(r, "frontend_implementer"), 0)                               # nada se implementa antes del plan
            vals = (await r.k.app.aget_state({"configurable": {"thread_id": "T-1"}})).values
            self.assertEqual(vals["plan_files"], ["src/a.ts"])
            self.assertIn("RESUMEN", vals["plan"])
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            meta = T.get_meta(r.k.conn, "T-1")
            self.assertEqual((Path(meta.worktree_path) / "src" / "a.ts").read_text(), EDIT_A["content"])   # el agente "editó"
            self.assertEqual([x[0] for x in runs(r)], ["explorador", "analista", "ux_validator", "frontend_implementer", "code_reviewer"])
            self.assertEqual(r.k.conn.execute("SELECT status FROM tasks WHERE id='T-1'").fetchone()[0], "waiting_gate")
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "done")
            self.assertEqual(gates(r), [("GATE-PLAN", "approved"), ("GATE-CIERRE", "approved")])
            self.assertAlmostEqual(cost_total(r), 1.00)
            # --- el modo experiment NUNCA alcanza GATE-RELEASE ni los nodos del modo completo ---
            for node in ("unit", "e2e", "api", "final_validator", "gate_release", "release"):
                self.assertEqual(r.k.log.count(node), 0, node)
            self.assertNotIn("GATE-RELEASE", [g for g, _ in gates(r)])
            self.assertEqual(r.k.log.count("cierre", "end"), 1)
            # --- ni un solo comando de Git que publique o modifique la historia ---
            self.assertEqual(git_published(r), set())
            refs = subprocess.run(["git", "for-each-ref", "refs/heads"], cwd=r.e.origin, capture_output=True, text=True).stdout
            self.assertNotIn("orq/", refs)                                                         # la rama NO se publicó
            self.assertEqual(r.k.conn.execute("SELECT COUNT(*) FROM file_locks").fetchone()[0], 0)   # tarea terminada: libera

    async def test_reviewer_rejection_feeds_back_to_the_implementer_once(self):
        script = exp_script(
            frontend_implementer=[{"output": K.impl_out(), "writes": [EDIT_A]},
                                  {"output": K.impl_out(), "writes": [{**EDIT_A, "content": "export const a = 3;\n"}]}],
            code_reviewer=[{"output": K.review_out("request_changes", [K.finding("major", description="Falta el aria-label.")])},
                           {"output": K.review_out()}])
        async with K.real_kit(script, tasks=TASKS) as r:
            await r.k.sched.run_until_idle()
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            self.assertEqual((K.calls(r, "frontend_implementer"), K.calls(r, "code_reviewer")), (2, 2))
            p1, p2 = K.dump_of(r, "frontend_implementer", 1)["prompt"], K.dump_of(r, "frontend_implementer", 2)["prompt"]
            self.assertNotIn("Observaciones de la vuelta anterior", p1)
            self.assertIn("Observaciones de la vuelta anterior", p2)
            self.assertIn("Falta el aria-label.", p2)                                              # el hallazgo llega al implementer
            self.assertEqual(r.k.log.count("implementer", "start"), 2)

    async def test_a_minor_only_review_still_passes_but_blocker_or_truncation_never_do(self):
        from orquestador.agents.contracts import ReviewerOutput, review_passes
        ok = ReviewerOutput.model_validate(K.review_out("approve", [K.finding("minor"), K.finding("nit")]))
        self.assertTrue(review_passes(ok, False))
        self.assertFalse(review_passes(ok, True))                                                  # diff truncado: no aprueba
        for sev in ("blocker", "major"):
            self.assertFalse(review_passes(ReviewerOutput.model_validate(K.review_out("approve", [K.finding(sev)])), False))
        self.assertFalse(review_passes(ReviewerOutput.model_validate(K.review_out("request_changes")), False))

    async def test_a_failed_build_is_run_by_the_orchestrator_and_sends_the_task_back(self):
        script = exp_script(frontend_implementer=[{"output": K.impl_out(build_summary="OK según yo"), "writes": [EDIT_A]},
                                                  {"output": K.impl_out(), "writes": [EDIT_A]}])
        async with K.real_kit(script, tasks=TASKS) as r:
            counter = r.tmp / "build.count"
            r.rt.build.argv = [sys.executable, "-c", K.FAIL_ONCE, str(counter)]       # falla la 1.ª vez y pasa la 2.ª
            await r.k.sched.run_until_idle()
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "GATE-CIERRE"))
            self.assertEqual(K.calls(r, "frontend_implementer"), 2)                                # el implementer repitió
            self.assertEqual(K.calls(r, "code_reviewer"), 1)                                       # el reviewer solo vio el build bueno
            self.assertIn("El build ejecutado por el orquestador FALLÓ", K.dump_of(r, "frontend_implementer", 2)["prompt"])
            self.assertIn("build FALLA", K.dump_of(r, "frontend_implementer", 2)["prompt"])        # con la cola real de la salida
            self.assertEqual(counter.read_text(), "2")

    async def test_change_outside_the_plan_stops_at_human_intervention_before_build_and_review(self):
        script = exp_script(frontend_implementer=[{"output": K.impl_out(), "writes": [EDIT_A, {"path": "src/otro.ts", "content": "export {};\n"}]}])
        async with K.real_kit(script, tasks=TASKS) as r:
            await r.k.sched.run_until_idle()
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], T.latest_gate(r.k.conn, "T-1")[1]), ("waiting_gate", "HUMAN-INTERVENTION"))
            self.assertEqual(r.k.log.count("build_check"), 0)
            self.assertEqual(K.calls(r, "code_reviewer"), 0)
            meta = T.get_meta(r.k.conn, "T-1")
            self.assertTrue((Path(meta.worktree_path) / "src" / "otro.ts").exists())               # no se revierte

    async def test_a_plan_with_protected_or_nonexistent_files_is_rejected_against_the_repo(self):
        cases = {"protegida": K.analyst_out(files=(("package.json", "modify", "x"),)),
                 "modify inexistente": K.analyst_out(files=(("src/no-existe.ts", "modify", "x"),)),
                 "create existente": K.analyst_out(files=(("src/a.ts", "create", "x"),)),
                 "ruta con ..": K.analyst_out(files=(("../fuera.ts", "create", "x"),)),
                 "directorio protegido": K.analyst_out(files=(("scripts/x.js", "create", "x"),)),
                 "protegida en subdirectorio": K.analyst_out(files=(("web/package.json", "create", "x"),)),
                 "experiment sin archivos": K.analyst_out(files=())}
        for label, bad in cases.items():
            with self.subTest(label):
                async with K.real_kit({"analista": [{"output": bad}, {"output": bad}]}, tasks=TASKS) as r:
                    st = await r.k.sched.run_until_idle()
                    self.assertEqual(st["T-1"], "failed")
                    self.assertIn("plan_files inválido", r.k.sched.errors["T-1"])
                    self.assertEqual(K.calls(r, "analista"), 2)
                    self.assertEqual(K.calls(r, "ux_validator"), 0)

    async def test_gate_show_has_the_orchestrator_evidence_at_every_gate(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        async with K.real_kit(exp_script(), tasks=TASKS) as r:
            ev = make_evidence_builder(r.k.conn, r.rm.guard)
            await r.k.sched.run_until_idle()
            info = await show_gate(r.k.saver, r.k.conn, "T-1", ev)
            self.assertEqual(info["mode"], "experiment")
            for needle in ("modo experiment", "EXPERIMENTO: no se publica", "EVIDENCIA DE LOS AGENTES", "analista: run"):
                self.assertIn(needle, info["evidence"], needle)
            await approve_pending(r.k, only={"T-1"})
            await r.k.sched.run_until_idle()
            info = await show_gate(r.k.saver, r.k.conn, "T-1", ev)
            self.assertEqual(info["gate"], "GATE-CIERRE")
            for needle in ("CAMBIOS REALES", "src/a.ts", "CAPA 3", "OK: todos los cambios están dentro del plan", "BUILD",
                           "OK | exit 0", "REVISOR", "veredicto: approve", "DIFF COMPLETO", "+export const a = 2;",
                           "NO hay commit ni push"):
                self.assertIn(needle, info["evidence"], needle)
            self.assertNotIn("USD", info["evidence"])                      # el gate no reporta costos
            self.assertNotIn("COSTOS", info["evidence"])
            self.assertNotIn("GATE-RELEASE", info["evidence"])

    async def test_the_real_nodes_refuse_to_mix_with_stubs_if_an_agent_is_not_registered(self):
        from unittest import mock
        with mock.patch("orquestador.graph.registry.REAL_AGENTS", frozenset({"analista"})):
            with self.assertRaisesRegex(ConfigError, "sin registrar en REAL_AGENTS"):
                async with K.real_kit({}, tasks=TASKS):
                    pass


# ============================ 5. COHERENCIA DEL REGISTRO ===========================================================
class RegistryCoherenceTests(unittest.TestCase):
    def setUp(self):
        from orquestador.config.limits import load_limits
        from orquestador.config.models import load_models
        from orquestador.permissions import load_permissions
        self.models = load_models(CONFIG / "models.toml")
        self.perms = load_permissions(CONFIG / "permissions.toml", self.models)
        self.limits = load_limits(CONFIG / "limits.toml")

    def test_every_registered_agent_has_everything_it_needs(self):
        for agent in sorted(UNDER_TEST):
            with self.subTest(agent=agent):
                self.assertIn(agent, self.models.agents)
                self.assertTrue(self.perms.agents[agent].enabled, "el perfil debe estar habilitado")
                self.assertIn(agent, self.limits.agents)
                self.assertIn(agent, CONTRACTS)
                self.assertIn(agent, AGENT_TO_NODE)
                prompt = (PROMPTS / f"{agent}.md").read_text(encoding="utf-8")
                self.assertIn("JSON", prompt)
                self.assertIn("DATOS", prompt)                          # instrucción explícita contra la inyección
                self.assertEqual(self.models.agents[agent].effort in ("low", "medium"), True)
                self.assertNotEqual(self.models.agents[agent].alias, "fable")

    def test_agents_that_are_not_ready_can_never_be_registered_by_accident(self):
        self.assertIn("e2e_tester", REAL_AGENTS)                                    # registrado en 8.2b
        self.assertNotIn("api_tester", REAL_AGENTS)                                 # no existe: needs_api no se aprueba
        self.assertIn("release_manager", REAL_AGENTS)                               # registrado en 9.6 (determinista)
        self.assertTrue(real_nodes_enabled("full"))
        self.assertEqual(missing_agents("full"), set())
        self.assertEqual(missing_agents("verify"), set())                          # con E2E en el repo: verify es real (8.2b)
        self.assertEqual(missing_agents("verify", e2e=False), set())               # y sin E2E también
        self.assertEqual(missing_agents("full", e2e=False), set())
        self.assertTrue(real_nodes_enabled("analysis") and real_nodes_enabled("experiment"))

    def test_unit_tester_is_registered_and_its_flow_is_covered_by_the_verify_tests(self):
        """unit_tester entró con `npm test` pasando en los 3 repos (desde origin/dev). Condición 4 (flujo completo por el grafo de producción):
        tests/test_verify_real.py; condición 6 (nunca publica): la prueba exhaustiva de abajo, que ahora recorre también `verify`."""
        self.assertIn("unit_tester", REAL_AGENTS)
        self.assertIn("unit_tester", MODE_AGENTS["verify"] & MODE_AGENTS["full"])
        src = (Path(__file__).parent / "test_verify_real.py").read_text(encoding="utf-8")
        self.assertIn("test_full_verify_runs_both_testers", src)
        self.assertIn("unit_tester", WRITING_NODE_AGENT.values())

    def test_every_mode_only_needs_known_agents_and_real_writers_are_writing_nodes(self):
        for mode, agents in MODE_AGENTS.items():
            self.assertLessEqual(agents, set(self.models.agents), mode)
        writers = {a for a in REAL_AGENTS if self.perms.agents[a].writes}
        self.assertEqual(REAL_AGENTS, MODEL_AGENTS | DETERMINISTIC_AGENTS)
        self.assertFalse(MODEL_AGENTS & DETERMINISTIC_AGENTS)
        from orquestador.graph.agents import NODE_AGENTS                          # Etapa 12: varios agentes por nodo según el stack
        self.assertLessEqual(writers, {a for ags in NODE_AGENTS.values() for a in ags})   # todo escritor real pasa por capa 3, bitácora y bloqueos

    def test_these_tests_are_driven_by_the_registry_itself(self):
        src = Path(__file__).read_text(encoding="utf-8")
        self.assertGreaterEqual(src.count("sorted(UNDER_TEST)"), 6)             # perfil, contrato (x3), costo, tope
        for agent in MODEL_AGENTS:
            self.assertIn(agent, K.valid_outputs())                              # sin guion de salida válida, las pruebas fallan

    def test_prompts_do_not_grant_what_the_profile_denies(self):
        impl = (PROMPTS / "frontend_implementer.md").read_text(encoding="utf-8")
        self.assertNotIn("npm test", impl)
        self.assertIn("npm run build", impl)
        for agent in ("explorador", "ux_validator"):
            self.assertIn("solo puedes leer", (PROMPTS / f"{agent}.md").read_text(encoding="utf-8").lower())
        for agent in ("analista", "code_reviewer"):                                # ADR 0038 F2 y F3
            self.assertIn("no tienes herramientas", (PROMPTS / f"{agent}.md").read_text(encoding="utf-8").lower())


# ============================ 6. EXPERIMENT NUNCA PUBLICA ==========================================================
class ExperimentNeverPublishesTests(unittest.TestCase):
    def states(self):
        for status, review_ok, halt, lock_to, retries in itertools.product(
                ("running", "done", "failed", "rejected", "aborted"), (None, True, False), ("", "capa3"), (False, True), (0, 3, 4, 9)):
            for build in (None, {"ok": True}, {"ok": False}):
                for mode in ("analysis", "experiment", "verify"):      # verify: cierra en GATE-CIERRE, tampoco publica
                    yield TaskState(task_id="x", mode=mode, status=status, review_ok=review_ok, halt=halt, lock_timeout=lock_to,
                                    retries=retries, build=build, results={"build": NodeResult(status="ok")})

    def test_no_route_of_analysis_experiment_or_verify_reaches_a_release_or_full_mode_node(self):
        n = 0
        for s in self.states():
            for dest in (R.route_after_gate_plan(s), R.route_locks(s), R.route_after_write(s), R.route_after_build(s, 3),
                         R.route_review(s, 3), R.after_gate("cierre")(s), R.after_verify_step("verify_e2e")(s),
                         R.after_verify_step("reviewer")(s), R.route_after_verify_final(s)):
                dests = dest if isinstance(dest, list) else [dest]
                self.assertFalse(set(dests) & set(R.FULL_ONLY_NODES), (s.mode, s.status, dests))
                n += 1
        self.assertGreater(n, 5000)

    def test_experiment_review_goes_to_gate_cierre_and_full_goes_to_final_validator(self):
        self.assertEqual(R.route_review(TaskState(task_id="x", mode="experiment", review_ok=True), 3), "gate_cierre")
        self.assertEqual(R.route_review(TaskState(task_id="x", mode="full", review_ok=True), 3), "final_validator")

    def test_verify_runs_its_tests_before_the_review_and_never_goes_to_the_full_branches(self):
        s = TaskState(task_id="x", mode="verify", review_ok=True, build={"ok": True})
        self.assertEqual(R.route_after_build(s, 3), "verify_unit")                          # build -> pruebas -> reviewer
        self.assertEqual(R.after_verify_step("reviewer")(s), "reviewer")
        self.assertEqual(R.route_review(s, 3), "verify_final")
        self.assertFalse({"unit", "e2e", "api"} & set([R.route_review(s, 3)]))
        self.assertEqual(R.route_after_verify_final(s), "gate_cierre")                       # y cierra en GATE-CIERRE, no en GATE-RELEASE

    def test_analysis_stops_after_gate_plan_and_only_experiment_verify_and_full_implement(self):
        self.assertEqual(R.route_after_gate_plan(TaskState(task_id="x", mode="analysis")), "finish_analysis")
        self.assertEqual(R.route_after_gate_plan(TaskState(task_id="x", mode="experiment")), "acquire_locks")
        self.assertEqual(R.route_after_gate_plan(TaskState(task_id="x", mode="verify")), "acquire_locks")

    def test_the_closing_node_does_not_touch_git_or_publish(self):
        import ast
        import textwrap
        from orquestador.graph import nodes
        src = inspect.getsource(nodes.make_nodes)
        fn = ast.parse(textwrap.dedent(src[src.index("def cierre("):src.index("def finish_analysis(")])).body[0]
        code = " ".join(ast.unparse(stmt) for stmt in fn.body[1:])             # sin el docstring
        for word in ("commit", "push", "guard", "RepoManager", "subprocess", "git"):
            self.assertNotIn(word, code)
        self.assertIn("'status': 'done'", code)

    def test_gate_release_is_a_distinct_gate_reserved_for_publishing(self):
        from orquestador.graph.build import build_graph
        self.assertIn("GATE-RELEASE está reservado para PUBLICAR", R.__doc__)
        self.assertIn("gate_release", inspect.getsource(build_graph))                  # sigue existiendo para el modo full
        self.assertIn("gate_cierre", inspect.getsource(build_graph))                   # y es OTRO nodo, no el mismo reutilizado


if __name__ == "__main__":
    unittest.main()
