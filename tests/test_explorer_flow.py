"""Etapa 11 (ADR 0038): explorador -> dossier del orquestador -> analista sin herramientas -> una sola vuelta de `needs_context`."""
import unittest

from orquestador.db import tasks as T
from tests import realkit as K
from tests.test_verify_real import vals

TASKS = [{"id": "T-1", "mode": "analysis", "max_usd": 5.0}]


def script(analista, explorador=None):
    s = {"analista": analista, "ux_validator": [{"output": K.ux_out(), "cost": 0.05}]}
    if explorador is not None:
        s["explorador"] = explorador
    return s


class ExplorerFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_analyst_gets_the_orchestrator_dossier_and_never_a_protected_file(self):
        ex = [{"output": K.explorer_out(files=(("src/a.ts", "vista", ()), (".env", "config", ()))), "cost": 0.03}]
        async with K.real_kit(script([{"output": K.analyst_out(files=()), "cost": 0.2}], ex), tasks=TASKS) as r:
            await r.k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "GATE-PLAN")
            prompt = K.dump_of(r, "analista")["prompt"]
            self.assertIn("Dossier del orquestador", prompt)
            self.assertIn("L1| export const a = 1;", prompt)                       # lo leyó el orquestador del worktree
            self.assertIn("No tienes herramientas", prompt)
            argv = K.dump_of(r, "analista")["argv"]
            self.assertEqual(K.argv_value(argv, "--tools"), "")
            self.assertNotIn("--allowedTools", argv)
            a = (await vals(r)).values["analysis"]
            self.assertEqual(a["_dossier"]["files"], ["src/a.ts"])
            self.assertTrue(any(s.startswith(".env") for s in a["_dossier"]["skipped"]))
            self.assertIn("_run_explorer", a)
            self.assertEqual((K.calls(r, "explorador"), K.calls(r, "analista")), (1, 1))

    async def test_needs_context_triggers_exactly_one_more_round(self):
        first = K.analyst_out(files=(), needs_context=[{"path": "src/a.ts", "question": "¿qué exporta?"}])
        second = K.analyst_out(files=(), summary="Con contexto.")
        async with K.real_kit(script([{"output": first, "cost": 0.2}, {"output": second, "cost": 0.2}],
                                     [{"output": K.explorer_out(files=()), "cost": 0.0}]), tasks=TASKS) as r:
            await r.k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "GATE-PLAN")
            self.assertEqual((K.calls(r, "explorador"), K.calls(r, "analista")), (2, 2))
            self.assertIn("¿qué exporta?", K.dump_of(r, "explorador", 2)["prompt"])
            p2 = K.dump_of(r, "analista", 2)["prompt"]
            self.assertIn("vuelta FINAL", p2)
            self.assertIn("L1| export const a = 1;", p2)                           # la ruta pedida entra aunque el explorador no la señale
            a = (await vals(r)).values["analysis"]
            self.assertEqual(a["summary"], "Con contexto.")
            self.assertIn("_run_context", a)

    async def test_context_still_missing_after_the_final_round_becomes_an_open_question(self):
        ask = K.analyst_out(files=(), needs_context=[{"question": "¿Dónde está el backend?"}])
        async with K.real_kit(script([{"output": ask, "cost": 0.2}, {"output": ask, "cost": 0.2}]), tasks=TASKS) as r:
            await r.k.sched.run_until_idle()
            self.assertEqual(K.calls(r, "analista"), 2)                              # nunca una tercera vuelta
            a = (await vals(r)).values["analysis"]
            self.assertEqual(a["needs_context"], [])
            self.assertIn("Contexto no disponible:  — ¿Dónde está el backend?", a["open_questions"])
            self.assertIn("Contexto no disponible", (await vals(r)).values["plan"])

    async def test_an_experiment_plan_that_asks_for_context_is_validated_only_after_the_round(self):
        """En experiment el plan exige >= 1 archivo; si la primera vuelta pide contexto con plan vacío, no se cobra un reintento de contrato."""
        first = K.analyst_out(files=(), needs_context=[{"path": "src/a.ts"}])
        tasks = [{"id": "T-1", "mode": "experiment", "max_usd": 5.0}]
        async with K.real_kit(script([{"output": first, "cost": 0.2}, {"output": K.analyst_out(), "cost": 0.2}]), tasks=tasks) as r:
            await r.k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "GATE-PLAN")
            self.assertEqual(K.calls(r, "analista"), 2)
            self.assertNotIn("NO cumplió el contrato", K.dump_of(r, "analista", 2)["prompt"])


if __name__ == "__main__":
    unittest.main()
