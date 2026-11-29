"""ADR 0037: los hallazgos de UX (>= [gates] ux_apply) se incorporan al plan ANTES de GATE-PLAN."""
from __future__ import annotations

import unittest

from orquestador.agents.contracts import AnalystOutput, UxOutput, render_plan, ux_to_apply
from orquestador.agents.prompts import reviewer_prompt
from orquestador.config.scheduler import GatesSection
from orquestador.db import tasks as T
from tests import realkit as K
from tests.test_verify_real import V, vals, vscript

UX_MAJOR = K.ux_out(findings=[{"severity": "major", "area": "a11y", "description": "role=status debe existir desde el inicio.",
                               "file": "src/a.ts", "recommendation": "Renderizar el nodo vacío"},
                              {"severity": "info", "area": "copy", "description": "Detalle menor.", "file": None, "recommendation": ""}])


class UnitTests(unittest.TestCase):
    def test_threshold(self):
        ux = UxOutput.model_validate({**UX_MAJOR, "findings": UX_MAJOR["findings"] + [
            {"severity": "minor", "area": "a11y", "description": "aria-busy", "file": None, "recommendation": ""}]})
        self.assertEqual([f.severity for f in ux_to_apply(ux, "minor")], ["major", "minor"])
        self.assertEqual([f.severity for f in ux_to_apply(ux, "major")], ["major"])
        self.assertEqual(ux_to_apply(ux, "off"), [])
        self.assertEqual(GatesSection().ux_apply, "off")

    def test_plan_and_reviewer_show_applied_ux(self):
        a = AnalystOutput.model_validate(K.analyst_out(ux_applied=["Nodo status desde el inicio"], ux_deferred=["X: fuera de alcance"]))
        plan = render_plan(a, UxOutput.model_validate(UX_MAJOR))
        self.assertIn("UX APLICADO (obligatorio en la implementación)\n- Nodo status desde el inicio", plan)
        self.assertIn("UX DESCARTADO (motivo)\n- X: fuera de alcance", plan)
        self.assertIn("UX APLICADO", reviewer_prompt("r", plan, "diff", False, "ok"))


class FlowTests(unittest.IsolatedAsyncioTestCase):
    def script(self):
        second = K.analyst_out(needs_e2e=False, ux_applied=["role=status desde el inicio"])
        return vscript(needs_e2e=False, ux_validator=[{"output": UX_MAJOR, "cost": 0.1}],
                       analista=[{"output": K.analyst_out(needs_e2e=False), "cost": 0.2}, {"output": second, "cost": 0.2}])

    async def test_ux_findings_make_the_analyst_redo_the_plan_before_the_gate(self):
        async with K.real_kit(self.script(), tasks=V, repo_e2e=False, e2e_tester_enabled=False) as r:
            r.rt.ux_apply = "minor"
            await r.k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(r.k.conn, "T-1")[1], "GATE-PLAN")
            self.assertEqual(K.calls(r, "analista"), 2)
            v = (await vals(r)).values
            self.assertIn("UX APLICADO (obligatorio en la implementación)\n- role=status desde el inicio", v["plan"])
            self.assertIn("_run_ux_revision", v["analysis"])

    async def test_off_keeps_a_single_analyst_pass(self):
        async with K.real_kit(self.script(), tasks=V, repo_e2e=False, e2e_tester_enabled=False) as r:
            await r.k.sched.run_until_idle()
            self.assertEqual(K.calls(r, "analista"), 1)
            self.assertNotIn("UX APLICADO", (await vals(r)).values["plan"])


if __name__ == "__main__":
    unittest.main()
