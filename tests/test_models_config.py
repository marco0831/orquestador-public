import copy
import tomllib
import unittest
from pathlib import Path

from orquestador.config.models import load_models, validate_models
from orquestador.errors import ConfigError, ForbiddenEffortError, ForbiddenModelError

MODELS_TOML = Path(__file__).resolve().parents[1] / "config" / "models.toml"
with open(MODELS_TOML, "rb") as _f:
    BASE = tomllib.load(_f)


def mutated(agent="analista", **changes):
    d = copy.deepcopy(BASE)
    d["agents"][agent].update(changes)
    return d


class ModelsConfigTests(unittest.TestCase):
    def test_real_models_toml_loads(self):
        cfg = load_models(MODELS_TOML)
        self.assertEqual(cfg.agents["code_reviewer"].alias, "opus")
        self.assertEqual(cfg.agents["api_tester"].alias, "haiku")
        self.assertEqual(len(cfg.agents), 13)                           # + backend_implementer, backend_unit_tester, devops (Etapa 12)

    def test_rejects_fable_alias(self):
        with self.assertRaises(ForbiddenModelError):
            validate_models(mutated(alias="fable"))

    def test_rejects_fable_model_id(self):
        with self.assertRaises(ForbiddenModelError):
            validate_models(mutated(alias="claude-fable-5-2"))

    def test_rejects_forbidden_efforts(self):
        for effort in ("high", "xhigh", "max"):
            with self.subTest(effort=effort), self.assertRaises(ForbiddenEffortError):
                validate_models(mutated(effort=effort))

    def test_rejects_unknown_alias(self):
        with self.assertRaises(ConfigError):
            validate_models(mutated(alias="gpt"))

    def test_rejects_extra_keys(self):
        with self.assertRaises(ConfigError):
            validate_models(mutated(foo="bar"))

    def test_missing_agent(self):
        d = copy.deepcopy(BASE)
        del d["agents"]["analista"]
        with self.assertRaises(ConfigError):
            validate_models(d)

    def test_empty_justification(self):
        with self.assertRaises(ConfigError):
            validate_models(mutated(justification="  "))

    def test_policy_cannot_widen(self):
        d = copy.deepcopy(BASE)
        d["policy"]["allowed_efforts"] = ["low", "medium", "high"]
        with self.assertRaises(ForbiddenEffortError):
            validate_models(d)


if __name__ == "__main__":
    unittest.main()
