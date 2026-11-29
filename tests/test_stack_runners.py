"""Etapa 12 F3b: comandos por stack, conteo JUnit, omitidas que no cuentan como verdes y requisitos del entorno (Docker, ~/.m2)."""
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

from orquestador.agents.build import UnitRunner, parse_junit_dir, stack_argv
from orquestador.agents.preflight import stack_problems
from orquestador.agents.verify import passed_of, result_from_run, unit_counts
from orquestador.auto_cierre import cierre_green
from orquestador.config.stacks import load_stacks
from tests.graphkit import CONFIG

STACKS = load_stacks(CONFIG / "stacks.toml").stacks


def junit(d: Path, name: str, tests: int, skipped=0, failures=0, errors=0) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / f"TEST-{name}.xml").write_text(f'<testsuite name="{name}" tests="{tests}" skipped="{skipped}" failures="{failures}" '
                                        f'errors="{errors}"/>', encoding="utf-8")


class JunitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name) / "build" / "test-results" / "test"

    def tearDown(self):
        self._tmp.cleanup()

    def test_sums_every_suite(self):
        junit(self.d, "A", 5, skipped=2)
        junit(self.d, "B", 3, failures=1)
        r = parse_junit_dir(self.d)
        self.assertEqual((r["tests"], r["skipped"], r["failures"], r["passed"], r["suites"]), (8, 2, 1, 5, 2))

    def test_no_xml_is_no_evidence(self):
        self.assertIsNone(parse_junit_dir(self.d))

    def test_skipped_are_reported_and_block_auto_cierre_but_not_the_node(self):
        run = {"exit_code": 0, "command": "gradlew.bat --no-daemon test", "ok": True,
               "report": {"junit": True, "tests": 10, "skipped": 4, "failures": 0, "errors": 0, "passed": 6}}
        res = result_from_run(run)
        self.assertEqual(res.status, "ok")
        self.assertIn("4 OMITIDAS", res.detail)
        self.assertEqual(passed_of(run), 6)
        self.assertFalse(cierre_green({"review_ok": True, "unit_run": run}))
        clean = {**run, "report": {**run["report"], "skipped": 0, "passed": 10}}
        self.assertTrue(cierre_green({"review_ok": True, "unit_run": clean}))

    def test_failures_or_no_report_fail_the_node(self):
        bad = {"exit_code": 0, "command": "gradlew.bat test", "report": {"junit": True, "tests": 2, "skipped": 0, "failures": 1,
                                                                      "errors": 0, "passed": 1}}
        self.assertEqual(result_from_run(bad).status, "failed")
        self.assertEqual(result_from_run({"exit_code": 0, "command": "gradlew.bat test", "report": None}).status, "failed")

    def test_counts_use_junit_for_baseline_and_run(self):
        base = {"report": {"junit": True, "passed": 100}}
        now = {"report": {"junit": True, "passed": 103}}
        self.assertEqual(unit_counts(base, now), {"before": 100, "now": 103, "added": 3})


class StackCommandTests(unittest.TestCase):
    def test_gradlew_never_goes_through_a_shell(self):
        wt = Path("C:/wt") if os.name == "nt" else Path("/wt")
        argv = stack_argv("./gradlew --no-daemon test", wt)
        if os.name == "nt":
            self.assertEqual(argv, [str(wt / "gradlew.bat"), "--no-daemon", "test"])
        else:
            self.assertEqual(argv, ["sh", "./gradlew", "--no-daemon", "test"])
        with self.assertRaises(ValueError):
            stack_argv("rm -rf /", wt)

    def test_the_repo_of_the_task_picks_the_command_and_old_xml_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp) / "wt"
            res_dir = wt / "build" / "test-results" / "test"
            junit(res_dir, "Stale", 99)
            script = Path(tmp) / "fake_gradle.py"
            script.write_text("import pathlib\nd = pathlib.Path('build/test-results/test')\nd.mkdir(parents=True, exist_ok=True)\n"
                              "(d / 'TEST-X.xml').write_text('<testsuite tests=\"3\" skipped=\"1\" failures=\"0\" errors=\"0\"/>')\n",
                              encoding="utf-8")
            runner = UnitRunner(Path(tmp) / "logs", 60, per_repo={"be-x": ("./gradlew --no-daemon test", "build/test-results/test")},
                                repo_of=lambda tid: "be-x")
            import orquestador.agents.build as B
            orig = B.stack_argv
            B.stack_argv = lambda cmd, w: [sys.executable, str(script)]
            try:
                r = asyncio.run(runner.run(wt, "t1"))
            finally:
                B.stack_argv = orig
            self.assertEqual((r.report["tests"], r.report["skipped"], r.report["suites"]), (3, 1, 1))     # el XML viejo no cuenta


class PreflightTests(unittest.TestCase):
    def test_missing_core_starter_and_docker_down_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            m2 = Path(tmp)
            probs = stack_problems(STACKS["spring-gradle"], with_tests=True, m2=m2, docker=lambda: False)
            self.assertEqual(len(probs), 2)
            self.assertIn("publishToMavenLocal", probs[0])
            self.assertIn("Docker", probs[1])
            for p in STACKS["spring-gradle"].requires_maven_local:
                (m2 / p).mkdir(parents=True)
            self.assertEqual(stack_problems(STACKS["spring-gradle"], with_tests=True, m2=m2, docker=lambda: True), [])
            self.assertEqual(stack_problems(STACKS["spring-gradle"], with_tests=False, m2=m2, docker=lambda: False), [])

    def test_npm_stack_has_no_requirements(self):
        self.assertEqual(stack_problems(STACKS["angular-npm"], with_tests=True, m2=Path("nada"), docker=lambda: False), [])


if __name__ == "__main__":
    unittest.main()


class StackRolesTests(unittest.TestCase):
    """Etapa 12 F3c: dueños de archivos y textos para el agente según el stack."""

    def test_src_test_belongs_to_the_unit_tester(self):
        from orquestador.plan_owners import IMPLEMENTER, UNIT_TESTER, owner_of
        self.assertEqual(owner_of("src/test/java/com/x/FooTest.java"), UNIT_TESTER)
        self.assertEqual(owner_of("src/main/java/com/x/Foo.java"), IMPLEMENTER)

    def test_prompts_name_the_gradle_commands_only_for_gradle(self):
        from orquestador.agents.prompts import implementer_prompt, unit_tester_prompt
        g = STACKS["spring-gradle"]
        self.assertIn("compileJava", implementer_prompt("r", "p", ["src/main/A.java"], "", g))
        self.assertIn("src/test/**", unit_tester_prompt("r", "p", ["src/main/A.java"], "d", g))
        self.assertIn("npm run build", implementer_prompt("r", "p", ["src/app/a.ts"]))
        self.assertNotIn("gradlew", unit_tester_prompt("r", "p", ["src/app/a.ts"], "d", STACKS["angular-npm"]))


class StackEnvTests(unittest.TestCase):
    """Etapa 12 F6: el stack puede fijar variables NO secretas para build/unit (AWS_REGION ficticia)."""

    def test_real_spring_stack_sets_aws_region(self):
        st = load_stacks(CONFIG / "stacks.toml").stacks["spring-gradle"]
        self.assertEqual(st.env.get("AWS_REGION"), "us-east-1")

    def test_secret_like_names_are_rejected(self):
        from orquestador.config.stacks import validate_stacks
        from orquestador.errors import ConfigError
        base = {"implementer": "a", "unit_tester": "b", "build": "x", "unit": "y", "test_report": "npm-count"}
        for bad in ("AWS_SECRET_ACCESS_KEY", "API_TOKEN", "db_url"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                validate_stacks({"stacks": {"s": {**base, "env": {bad: "x"}}}})

    def test_runner_passes_the_stack_env_to_the_command(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "env.txt"
            code = f"import os; open(r'{out}','w').write(os.environ.get('AWS_REGION',''))"
            r = UnitRunner(Path(d) / "logs", 60, argv=[sys.executable, "-c", code],
                           env_per_repo={"be": {"AWS_REGION": "us-east-1"}}, repo_of=lambda t: "be")
            asyncio.run(r.run(Path(d), "T1"))
            self.assertEqual(out.read_text(), "us-east-1")
