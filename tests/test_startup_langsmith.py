from orquestador.config.runner import load_runner as _lr
from pathlib import Path as _P
VALIDATED = _lr(_P(__file__).resolve().parents[1] / "config" / "runner.toml").runner.validated_version
import unittest
from pathlib import Path

from orquestador.errors import LangSmithEnabledError
from orquestador.startup import LANGSMITH_VARS, bootstrap, check_langsmith

CONFIG = Path(__file__).resolve().parents[1] / "config"


class LangSmithTests(unittest.TestCase):
    def test_vars_cover_required_five(self):
        self.assertEqual(
            set(LANGSMITH_VARS),
            {"LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGSMITH_API_KEY",
             "LANGCHAIN_API_KEY", "LANGSMITH_ENDPOINT"},
        )

    def test_each_var_aborts(self):
        for var in LANGSMITH_VARS:
            for value in ("true", "false", ""):
                with self.subTest(var=var, value=value), self.assertRaises(LangSmithEnabledError):
                    check_langsmith({var: value})

    def test_clean_env_ok(self):
        check_langsmith({"PATH": "x"})

    def test_bootstrap_aborts_before_loading_config(self):
        with self.assertRaises(LangSmithEnabledError):
            bootstrap(CONFIG / "no-existe", {"LANGSMITH_TRACING": "true"})

    def test_bootstrap_clean_env_loads(self):
        boot = bootstrap(CONFIG, {}, claude_version=lambda: VALIDATED, check_integrity=False)
        self.assertEqual(len([r for r in boot.repos.repos if r.kind == "frontend"]), 3)       # + 12 backend de solo lectura (Etapa 12)
        self.assertEqual(len(boot.models.agents), 13)                                         # + 3 agentes de la Etapa 12


if __name__ == "__main__":
    unittest.main()
