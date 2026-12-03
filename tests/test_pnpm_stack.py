"""proto.1: stack angular-pnpm (lockfile de pnpm, pnpm/corepack sin shell, `prepare` antes de build/unit) y límites sin tope por run."""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador.agents import build as B
from orquestador.agents.build import BuildRunner, UnitRunner, display_command, stack_argv
from orquestador.agents.prompts import implementer_prompt, unit_tester_prompt
from orquestador.config.limits import AgentLimit, load_limits
from orquestador.config.repos import KIND_STACKS, NODE_STACKS, load_repos
from orquestador.config.stacks import load_stacks
from orquestador.git.deps_check import check_installed_tree, check_pnpm_tree, node_deps

ROOT = Path(__file__).resolve().parents[1]
STACKS = load_stacks(ROOT / "config" / "stacks.toml").stacks

DEPS = "lockfileVersion: '9.0'\n\nimporters:\n  .:\n    dependencies:\n      left-pad:\n        specifier: 1.3.0\n        version: 1.3.0\n"
FIRST = "lockfileVersion: '9.0'\n\nimporters:\n  .:\n    packageManagerDependencies:\n      pnpm:\n        version: 12.18.0\n"


class PnpmTreeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "node_modules" / ".pnpm").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, lock: str, installed: str | None) -> None:
        (self.root / "pnpm-lock.yaml").write_bytes(lock.encode("utf-8"))
        if installed is not None:
            (self.root / "node_modules" / ".pnpm" / "lock.yaml").write_bytes(installed.encode("utf-8"))

    def check(self):
        return check_pnpm_tree(self.root / "node_modules", self.root / "pnpm-lock.yaml")

    def test_two_documents_and_crlf_equal_to_installed_lf_is_ok(self):
        lock = ("---\n" + FIRST + "\n---\n" + DEPS).replace("\n", "\r\n")
        self._write(lock, DEPS)
        rep = self.check()
        self.assertTrue(rep.ok, rep.summary())

    def test_different_installed_lock_fails(self):
        self._write("---\n" + FIRST + "\n---\n" + DEPS, DEPS.replace("1.3.0", "1.2.0"))
        rep = self.check()
        self.assertFalse(rep.ok)
        self.assertIn("difiere", rep.summary())

    def test_missing_installed_lock_is_no_evidence(self):
        self._write(DEPS, None)
        rep = self.check()
        self.assertFalse(rep.ok)
        self.assertIn("no hay evidencia de lo instalado", rep.summary())

    def test_empty_lock_fails_closed(self):
        self._write("", "")
        self.assertFalse(self.check().ok)

    def test_node_deps_by_stack_keeps_npm_as_default(self):
        self.assertEqual(node_deps("angular-pnpm"), ("pnpm-lock.yaml", check_pnpm_tree))
        self.assertEqual(node_deps("angular-npm"), ("package-lock.json", check_installed_tree))


class PnpmArgvTests(unittest.TestCase):
    def _which(self, found: dict):
        return mock.patch.object(B.shutil, "which", side_effect=lambda name: found.get(name))

    def test_pnpm_on_path(self):
        with self._which({"pnpm": r"C:\bin\pnpm.cmd", "corepack": r"C:\bin\corepack.cmd"}):
            argv = stack_argv("pnpm build", Path("."))
        self.assertEqual(argv, [r"C:\bin\pnpm.cmd", "build"])
        self.assertEqual(display_command(argv), "pnpm build")

    def test_only_corepack(self):
        with self._which({"corepack": r"C:\bin\corepack.cmd"}):
            argv = stack_argv("pnpm test", Path("."))
        self.assertEqual(argv, [r"C:\bin\corepack.cmd", "pnpm", "test"])
        self.assertEqual(display_command(argv), "pnpm test")

    def test_neither_pnpm_nor_corepack_is_a_clear_error(self):
        with self._which({}):
            with self.assertRaises(FileNotFoundError) as e:
                stack_argv("pnpm build", Path("."))
        self.assertIn("corepack", str(e.exception))

    def test_npm_display_is_unchanged(self):
        self.assertEqual(display_command([r"C:\bin\npm.cmd", "run", "build"]), "npm.cmd run build")


class PrepareTests(unittest.TestCase):
    """`prepare` corre una vez por worktree antes de build/unit; si falla, el run falla con su salida."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.wt = self.tmp / "wt"
        self.wt.mkdir()
        B.CommandRunner._prepared.clear()

    def tearDown(self):
        B.CommandRunner._prepared.clear()
        self._tmp.cleanup()

    def _fake_argv(self, prep_ok: bool):
        py = sys.executable

        def fake(command, worktree):
            if command == "pnpm contracts":
                code = ("import pathlib; p=pathlib.Path('order.txt'); p.write_text(p.read_text() + 'prepare,' if p.exists() else 'prepare,')"
                        if prep_ok else "import sys; print('contracts roto'); sys.exit(3)")
            else:
                code = "import pathlib; p=pathlib.Path('order.txt'); p.write_text(p.read_text() + 'main,' if p.exists() else 'main,')"
            return [py, "-c", code]
        return fake

    def _runner(self, cls):
        return cls(self.tmp / "logs", 60, per_repo={"prototipo": ("pnpm build", "")}, repo_of=lambda _t: "prototipo",
                   prepare_per_repo={"prototipo": "pnpm contracts"})

    def test_prepare_runs_once_before_build_and_unit(self):
        with mock.patch.object(B, "stack_argv", side_effect=self._fake_argv(True)):
            r1 = asyncio.run(self._runner(BuildRunner).run(self.wt, "T-1"))
            r2 = asyncio.run(self._runner(UnitRunner).run(self.wt, "T-1"))
        self.assertTrue(r1.ok and r2.ok, (r1.tail, r2.tail))
        self.assertEqual((self.wt / "order.txt").read_text(), "prepare,main,main,")

    def test_failed_prepare_is_a_build_failure(self):
        with mock.patch.object(B, "stack_argv", side_effect=self._fake_argv(False)):
            r = asyncio.run(self._runner(BuildRunner).run(self.wt, "T-1"))
        self.assertFalse(r.ok)
        self.assertEqual(r.exit_code, 3)
        self.assertIn("(prepare)", r.command)
        self.assertIn("contracts roto", r.tail)
        self.assertFalse((self.wt / "order.txt").exists())          # build no corrió


class PnpmConfigTests(unittest.TestCase):
    def test_stack_and_prototype_repo(self):
        st = STACKS["angular-pnpm"]
        self.assertEqual((st.build, st.unit, st.test_report, st.prepare), ("pnpm build:preview", "pnpm test", "npm-count", "pnpm contracts"))
        self.assertEqual(STACKS["angular-npm"].prepare, "")
        self.assertIn("angular-pnpm", KIND_STACKS["frontend"])
        self.assertEqual(NODE_STACKS, {"angular-npm", "angular-pnpm"})
        cfg = load_repos(ROOT / "config" / "repos.toml")
        self.assertEqual(next(r for r in cfg.repos if r.short == "prototipo").stack, "angular-pnpm")

    def test_prompts_use_the_stack_commands_with_npm_fallback(self):
        st = STACKS["angular-pnpm"]
        self.assertIn("`pnpm build:preview`", implementer_prompt("r", "p", [], stack=st))
        self.assertIn("`pnpm test`", unit_tester_prompt("r", "p", [], "d", stack=st))
        self.assertIn("`npm run build`", implementer_prompt("r", "p", []))
        self.assertIn("`npm test -- --watch=false`", unit_tester_prompt("r", "p", [], "d"))


class LimitsWithoutBudgetTests(unittest.TestCase):
    def test_no_per_run_budget(self):
        lim = load_limits(ROOT / "config" / "limits.toml")
        self.assertTrue(lim.agents)
        self.assertTrue(all(a.max_budget_usd is None for a in lim.agents.values()))
        self.assertEqual(AgentLimit(timeout_s=10, max_budget_usd=5.0).max_budget_usd, 5.0)   # sin el antiguo le=2.0


if __name__ == "__main__":
    unittest.main()
