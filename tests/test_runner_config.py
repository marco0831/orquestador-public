import tempfile
import unittest
from pathlib import Path

from orquestador.config.runner import REQUIRED_FLAGS, check_claude_version, load_runner, missing_flags
from orquestador.errors import ClaudeVersionMismatchError, ConfigError
from orquestador.startup import bootstrap

CONFIG = Path(__file__).resolve().parents[1] / "config"


class RunnerConfigTests(unittest.TestCase):
    def test_real_runner_toml(self):
        cfg = load_runner(CONFIG / "runner.toml")
        self.assertEqual(cfg.runner.validated_version, "2.1.326")

    def test_matching_version_ok(self):
        cfg = load_runner(CONFIG / "runner.toml")
        self.assertEqual(check_claude_version(cfg, lambda: "2.1.326"), "2.1.326")

    def test_mismatch_aborts(self):
        cfg = load_runner(CONFIG / "runner.toml")
        for v in ("2.1.322", "2.1.330", "3.0.0"):
            with self.subTest(v=v), self.assertRaises(ClaudeVersionMismatchError):
                check_claude_version(cfg, lambda v=v: v)

    def test_bootstrap_aborts_on_mismatch(self):
        with self.assertRaises(ClaudeVersionMismatchError):
            bootstrap(CONFIG, {}, claude_version=lambda: "9.9.9", check_integrity=False)

    def test_other_version_with_all_flags_only_warns(self):  # ADR 0036
        cfg = load_runner(CONFIG / "runner.toml")
        full = " ".join(REQUIRED_FLAGS)
        self.assertEqual(check_claude_version(cfg, lambda: "2.1.399", lambda: full), "2.1.399")

    def test_missing_flag_or_new_major_aborts(self):
        cfg = load_runner(CONFIG / "runner.toml")
        partial = " ".join(f for f in REQUIRED_FLAGS if f != "--json-schema")
        with self.assertRaisesRegex(ClaudeVersionMismatchError, "--json-schema"):
            check_claude_version(cfg, lambda: "2.1.399", lambda: partial)
        with self.assertRaises(ClaudeVersionMismatchError):
            check_claude_version(cfg, lambda: "3.0.0", lambda: " ".join(REQUIRED_FLAGS))

    def test_flag_prefix_does_not_count_as_present(self):
        self.assertIn("--tools", missing_flags("--toolsx --model"))
        self.assertNotIn("--append-system-prompt", missing_flags("--append-system-prompt[-file] <p>"))

    def test_bad_format_and_extra_keys(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.toml"
            p.write_text('[runner]\nvalidated_version = "latest"\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_runner(p)
            p.write_text('[runner]\nvalidated_version = "1.0.0"\nfoo = 1\n', encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_runner(p)


if __name__ == "__main__":
    unittest.main()
