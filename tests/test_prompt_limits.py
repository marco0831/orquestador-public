"""C4 de la Fase C: el prompt del analista declara los límites de su contrato. En A1 el primer análisis se rechazó por `approach` con 28
elementos (máximo 12) y el reintento se cobró. La prueba se DIRIGE POR EL CONTRATO: si un límite cambia en `contracts.py`, el prompt debe
actualizarse (y recíprocamente), así no se desvían."""
import re
import unittest
from pathlib import Path

from orquestador.agents.contracts import MAX_PLAN_FILES, AnalystOutput, PlanFile, Risk

PROMPT = (Path(__file__).resolve().parents[1] / "config" / "prompts" / "analista.md").read_text(encoding="utf-8")


def max_of(model, field):
    for m in model.model_fields[field].metadata:
        if hasattr(m, "max_length"):
            return m.max_length
    return None


def section() -> str:
    m = re.search(r"## Límites del contrato.*?(?=\n## )", PROMPT, re.S)
    assert m, "falta la sección «Límites del contrato» en el prompt del analista"
    return m.group(0)


class AnalystPromptLimitsTests(unittest.TestCase):
    def line_for(self, name: str) -> str:
        lines = [ln for ln in section().splitlines() if f"`{name}`" in ln]
        self.assertTrue(lines, f"el prompt no declara el límite de `{name}`")
        return lines[0]

    def test_every_list_and_text_limit_of_the_contract_is_stated_with_its_exact_number(self):
        for name in ("summary", "approach", "plan_files", "risks", "open_questions", "out_of_scope"):
            with self.subTest(field=name):
                limit = max_of(AnalystOutput, name)
                self.assertIsNotNone(limit)
                self.assertIn(str(limit), self.line_for(name), f"el límite de `{name}` ({limit}) no está en el prompt")

    def test_nested_field_limits_are_stated_too(self):
        plan, risks = self.line_for("plan_files"), self.line_for("risks")
        self.assertIn(str(max_of(PlanFile, "path")), plan)
        self.assertIn(str(max_of(PlanFile, "reason")), plan)
        self.assertIn(str(max_of(Risk, "description")), risks)
        self.assertIn(str(max_of(Risk, "mitigation")), risks)
        self.assertEqual(MAX_PLAN_FILES, max_of(AnalystOutput, "plan_files"))

    def test_the_prompt_tells_the_analyst_how_to_stay_within_the_approach_limit(self):
        self.assertIn("AGRUPA", self.line_for("approach"))

    def test_the_a1_failure_would_have_been_caught_by_the_contract_not_the_prompt(self):
        """La red de seguridad sigue siendo el contrato: 28 elementos se rechazan aunque el prompt lo advierta."""
        from pydantic import ValidationError
        ok = {"summary": "x", "approach": ["a"] * 28, "estimated_effort": "small"}
        with self.assertRaises(ValidationError):
            AnalystOutput.model_validate(ok)
        AnalystOutput.model_validate({**ok, "approach": ["a"] * 12})


if __name__ == "__main__":
    unittest.main()
