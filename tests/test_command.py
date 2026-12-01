import tempfile
import unittest
from pathlib import Path

from orquestador.errors import ConfigError, ForbiddenEffortError, ForbiddenModelError
from orquestador.runner.command import FORBIDDEN_FLAGS, MAX_AGENTS_MD_CHARS, build_command
from orquestador.runner.spec import LaunchSpec


def make(**kw):
    base = dict(task_id="t", agent_name="analista", model_alias="haiku", effort="low",
                prompt="hola", cwd=Path("."), tools=["Read"], allowed_tools=["Read"])
    base.update(kw)
    return LaunchSpec(**base)


class CommandTests(unittest.TestCase):
    def test_model_and_effort_always_explicit(self):
        a = build_command(make(), "claude")
        self.assertEqual(a[a.index("--model") + 1], "haiku")
        self.assertEqual(a[a.index("--effort") + 1], "low")

    def test_fixed_safety_flags(self):
        a = build_command(make(), "claude")
        self.assertEqual(a[a.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(a[a.index("--permission-prompts") + 1], "none")
        self.assertIn("--tools", a)
        self.assertIn("--allowedTools", a)
        for f in FORBIDDEN_FLAGS:
            self.assertNotIn(f, a)
        for m in ("bypassPermissions", "auto"):
            self.assertNotIn(m, a)

    def test_prompt_by_stdin_not_in_argv(self):
        self.assertNotIn("hola", build_command(make(), "claude"))
        self.assertIn("hola", build_command(make(prompt_via="arg"), "claude"))

    def test_runner_does_not_use_no_session_persistence_by_default(self):
        self.assertNotIn("--no-session-persistence", build_command(make(), "claude"))

    def test_rejects_fable(self):
        with self.assertRaises(ForbiddenModelError):
            build_command(make(model_alias="fable"), "claude")

    def test_rejects_forbidden_efforts(self):
        for e in ("high", "xhigh", "max"):
            with self.subTest(e=e), self.assertRaises(ForbiddenEffortError):
                build_command(make(effort=e), "claude")

    def test_rejects_unknown_alias(self):
        with self.assertRaises(ConfigError):
            build_command(make(model_alias="gpt"), "claude")

    def test_omit_model_only_in_s5(self):
        with self.assertRaises(ConfigError):
            build_command(make(omit_model=True), "claude")
        a = build_command(make(omit_model=True, experiment="S5"), "claude")
        self.assertNotIn("--model", a)

    def test_requires_tools_and_allowed_tools(self):
        with self.assertRaises(ConfigError):
            build_command(make(tools=[]), "claude")
        with self.assertRaises(ConfigError):
            build_command(make(allowed_tools=[]), "claude")

    def test_context_only_launches_without_tools_and_with_the_deny_list(self):
        """Etapa 11 / S11: `--tools ""` sin --allowedTools, y la lista negra completa como segunda capa."""
        a = build_command(make(tools=[], allowed_tools=[], context_only=True, disallowed_tools=["Read(.env*)"]), "claude")
        self.assertEqual(a[a.index("--tools") + 1], "")
        self.assertNotIn("--allowedTools", a)
        dis = a[a.index("--disallowedTools") + 1].split(",")
        self.assertIn("Read(.env*)", dis)
        for t in ("Read", "Grep", "Glob", "Bash", "Edit", "Write", "ToolSearch", "Task", "Agent", "Skill", "RemoteTrigger"):
            self.assertIn(t, dis)
        self.assertEqual(len(dis), len(set(dis)))

    def test_context_only_with_tools_is_refused(self):
        with self.assertRaises(ConfigError):
            build_command(make(context_only=True), "claude")
        with self.assertRaises(ConfigError):
            build_command(make(context_only=True, tools=[], allowed_tools=["Read"]), "claude")

    def test_deny_list_is_not_added_to_agents_with_tools(self):
        a = build_command(make(), "claude")
        self.assertNotIn("--disallowedTools", a)

    def test_optional_flags(self):
        a = build_command(make(setting_sources="project", max_budget_usd=0.05,
                               append_system_prompt="x"), "claude")
        self.assertEqual(a[a.index("--setting-sources") + 1], "project")
        self.assertEqual(a[a.index("--max-budget-usd") + 1], "0.0500")
        self.assertIn("--append-system-prompt", a)


class InjectionTests(unittest.TestCase):
    def test_agents_md_injected_when_present(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "AGENTS.md").write_text("REGLA-X: usar signals", encoding="utf-8")
            a = build_command(make(cwd=Path(d), append_system_prompt="REGISTRO"), "claude")
            val = a[a.index("--append-system-prompt") + 1]
            self.assertIn("REGISTRO", val)
            self.assertIn("REGLA-X: usar signals", val)

    def test_no_injection_without_file_or_when_disabled(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertNotIn("--append-system-prompt", build_command(make(cwd=Path(d)), "claude"))
            (Path(d) / "AGENTS.md").write_text("x", encoding="utf-8")
            a = build_command(make(cwd=Path(d), inject_agents_md=False), "claude")
            self.assertNotIn("--append-system-prompt", a)

    def test_oversized_agents_md_rejected_not_truncated(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "AGENTS.md").write_text("x" * (MAX_AGENTS_MD_CHARS + 1), encoding="utf-8")
            with self.assertRaises(ConfigError):
                build_command(make(cwd=Path(d)), "claude")

    def test_kit_sized_agents_md_is_injected_whole(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "AGENTS.md").write_text("x" * 12_911, encoding="utf-8")   # Kit 0.6.0 del prototipo
            self.assertIn("--append-system-prompt", " ".join(build_command(make(cwd=Path(d)), "claude")))

    def test_context_reduction_flags_off_by_default(self):
        a = build_command(make(), "claude")
        self.assertNotIn("--disable-slash-commands", a)
        self.assertNotIn("--exclude-dynamic-system-prompt-sections", a)
        a = build_command(make(disable_slash_commands=True, exclude_dynamic_sections=True), "claude")
        self.assertIn("--disable-slash-commands", a)
        self.assertIn("--exclude-dynamic-system-prompt-sections", a)

    def test_disallowed_tools_and_restricted_flags(self):
        a = build_command(make(), "claude")
        self.assertNotIn("--disallowedTools", a)
        self.assertNotIn("--restricted", a)
        a = build_command(make(disallowed_tools=["Edit(package.json)", "Bash(git *)"], restricted=True),
                          "claude")
        self.assertEqual(a[a.index("--disallowedTools") + 1], "Edit(package.json),Bash(git *)")
        self.assertIn("--restricted", a)

    def test_strict_mcp_config_flag(self):
        a = build_command(make(), "claude")                       # activo por defecto
        self.assertIn("--strict-mcp-config", a)
        self.assertNotIn("--mcp-config", a)
        self.assertNotIn("--strict-mcp-config", build_command(make(strict_mcp_config=False), "claude"))


if __name__ == "__main__":
    unittest.main()
