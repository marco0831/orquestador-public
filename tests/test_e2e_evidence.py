"""Etapa 8.2b: la evidencia E2E que decide `verify_final`. Parte contra el JSON REAL de Playwright 1.65.0 (`tests/fixtures/playwright-1.65.0-report.json`,
obtenido ejecutando el `E2eRunner` del orquestador en un worktree de metria desde origin/dev), reglas puras de cambios bajo `e2e/`,
y el `CommandRunner` con procesos reales (timeout con árbol de procesos, reporte viejo, lista blanca de entorno)."""
import asyncio
import json
import socket
import sys
import tempfile
import unittest
import os
from pathlib import Path

from orquestador.agents.build import E2eRunner, parse_playwright_report
from orquestador.agents.verify import classify_e2e_changes, decide_verify, e2e_change_problems
from orquestador.graph.state import NodeResult, TaskState
from orquestador.runner import process
from orquestador.runner.runner import build_env


async def wait_until(cond, timeout: float = 10.0, step: float = 0.02) -> bool:
    """Sondea `cond()` hasta que sea verdadera o venza el tope (sustituye a un `sleep` fijo: la prueba avanza en cuanto se cumple)."""
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if cond():
            return True
        await asyncio.sleep(step)
    return bool(cond())

FIXTURE = Path(__file__).parent / "fixtures" / "playwright-1.65.0-report.json"
WT = Path(r"C:\Users\usuario\involve\_wt\metria-S83")          # el worktree donde se obtuvo el JSON real
SMOKE = "e2e/assigned-tests-empty.e2e.ts"


def spec(file, status="expected", n=1):
    return {"title": file, "file": file, "specs": [{"file": file, "tests": [{"status": status} for _ in range(n)]}]}


@unittest.skipUnless(os.name == "nt", "el reporte real es de Windows (rutas C:/...)")
class ParseRealReportTests(unittest.TestCase):
    def test_the_real_report_gives_stats_and_the_smoke_test_with_a_path_relative_to_the_worktree(self):
        rep = parse_playwright_report(FIXTURE, WT)
        self.assertEqual({k: rep[k] for k in ("expected", "unexpected", "flaky", "skipped")}, {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0})
        self.assertEqual(rep["files"], {SMOKE: {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0}})

    def test_the_real_report_confirms_that_suite_files_are_relative_to_testdir_not_to_the_repo_root(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(data["suites"][0]["file"], "assigned-tests-empty.e2e.ts")                 # sin «e2e/»: relativo a testDir
        self.assertTrue(data["config"]["rootDir"].endswith("/e2e"))                                  # rootDir = testDir, con «/»
        self.assertEqual(data["config"]["projects"][0]["testMatch"], ["**/*.e2e.ts"])
        self.assertNotIn("suites", data["suites"][0])                                                # este reporte NO tiene suites anidadas (no hay describe)

    def test_the_path_is_normalised_whatever_the_slashes_and_the_case(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        for root in ("C:/Users/usuario/involve/_wt/metria-S83/e2e", r"C:\Users\usuario\involve\_wt\metria-S83\e2e",
                     "c:/users/USUARIO/involve/_wt/metria-S83/e2e/"):
            with self.subTest(root=root), tempfile.TemporaryDirectory() as d:
                data["config"]["rootDir"] = root
                p = Path(d) / "r.json"
                p.write_text(json.dumps(data), encoding="utf-8")
                self.assertEqual(list(parse_playwright_report(p, WT)["files"]), [SMOKE])

    def test_nested_suites_from_describe_blocks_are_counted_under_their_file(self):
        """SINTÉTICO (el JSON real no tiene describe): Playwright anida las `suites` de un `describe` dentro de la del archivo."""
        with tempfile.TemporaryDirectory() as d:
            data = {"config": {"rootDir": (WT / "e2e").as_posix()}, "stats": {"expected": 3, "unexpected": 1, "flaky": 0, "skipped": 0},
                    "suites": [{"title": "a.e2e.ts", "file": "a.e2e.ts", "specs": [],
                                "suites": [{"title": "grupo", "file": "a.e2e.ts", "specs": [{"file": "a.e2e.ts", "tests": [{"status": "expected"}, {"status": "unexpected"}]}],
                                            "suites": [{"title": "sub", "file": "a.e2e.ts", "specs": [{"file": "a.e2e.ts", "tests": [{"status": "expected"}]}]}]}]},
                               spec("dir/b.e2e.ts")]}
            p = Path(d) / "r.json"
            p.write_text(json.dumps(data), encoding="utf-8")
            files = parse_playwright_report(p, WT)["files"]
            self.assertEqual(files["e2e/a.e2e.ts"], {"expected": 2, "unexpected": 1, "flaky": 0, "skipped": 0})
            self.assertEqual(files["e2e/dir/b.e2e.ts"]["expected"], 1)

    def test_without_root_dir_or_outside_the_worktree_the_path_does_not_match_a_git_file(self):
        with tempfile.TemporaryDirectory() as d:
            for cfg in ({}, {"rootDir": "D:/otro/lugar/e2e"}):
                p = Path(d) / "r.json"
                p.write_text(json.dumps({"config": cfg, "stats": {"expected": 1}, "suites": [spec("x.e2e.ts")]}), encoding="utf-8")
                self.assertNotIn("e2e/x.e2e.ts", parse_playwright_report(p, WT)["files"])

    def test_a_missing_or_unreadable_report_is_no_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(parse_playwright_report(Path(d) / "no.json", WT))
            bad = Path(d) / "bad.json"
            bad.write_text("{no es json", encoding="utf-8")
            self.assertIsNone(parse_playwright_report(bad, WT))
            bad.write_text(json.dumps({"suites": []}), encoding="utf-8")                 # sin `stats`
            self.assertIsNone(parse_playwright_report(bad, WT))

    def test_a_report_with_a_malformed_suite_tree_keeps_the_stats_but_has_no_per_file_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "r.json"
            p.write_text(json.dumps({"config": {"rootDir": "x"}, "stats": {"expected": 1}, "suites": [{"specs": 5}]}), encoding="utf-8")
            rep = parse_playwright_report(p, WT)
            self.assertEqual((rep["expected"], rep["files"]), (1, {}))


def exists_in(*present):
    return lambda p: p in present


class ChangeRulesTests(unittest.TestCase):
    def green(self, *files):
        return {"files": {f: {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0} for f in files}}

    def test_classification_comes_from_git_lists_and_only_covers_e2e(self):
        ch = classify_e2e_changes(["e2e/old.e2e.ts", "e2e/gone.e2e.ts", "src/a.ts"], ["e2e/new.e2e.ts", "src/b.spec.ts"], exists_in("e2e/old.e2e.ts"))
        self.assertEqual(ch, {"created": ["e2e/new.e2e.ts"], "modified": ["e2e/old.e2e.ts"], "deleted": ["e2e/gone.e2e.ts"]})

    def test_a_new_e2e_test_that_ran_green_is_approved_with_no_warning(self):
        ch = {"created": ["e2e/new.e2e.ts"], "modified": [], "deleted": []}
        self.assertEqual(e2e_change_problems(ch, self.green("e2e/new.e2e.ts", SMOKE)), ([], []))

    def test_a_new_test_that_does_not_appear_in_the_report_is_not_approved(self):
        ch = {"created": ["e2e/new.e2e.ts"], "modified": [], "deleted": []}
        why, _ = e2e_change_problems(ch, self.green(SMOKE))                    # solo corrió la de humo: el exit 0 y expected>=1 NO bastan
        self.assertEqual(len(why), 1)
        self.assertIn("no aparece en el reporte", why[0])

    def test_a_new_test_with_failures_or_zero_green_is_not_approved(self):
        ch = {"created": ["e2e/new.e2e.ts"], "modified": [], "deleted": []}
        for st in ({"expected": 0, "unexpected": 0}, {"expected": 1, "unexpected": 1}, {"expected": 0, "unexpected": 0, "skipped": 1}):
            self.assertTrue(e2e_change_problems(ch, {"files": {"e2e/new.e2e.ts": st}})[0], st)

    def test_a_file_that_playwright_never_runs_is_not_approved_and_says_why(self):
        for name in ("e2e/new.spec.ts", "e2e/dir/new.test.ts"):
            why, _ = e2e_change_problems({"created": [name], "modified": [], "deleted": []}, self.green(SMOKE))
            self.assertTrue(any("no se ejecutará" in w and "testMatch" in w for w in why), (name, why))

    def test_a_helper_next_to_a_green_test_is_fine_but_a_helper_alone_is_not_a_test(self):
        both = {"created": ["e2e/new.e2e.ts", "e2e/helpers.ts"], "modified": [], "deleted": []}
        self.assertEqual(e2e_change_problems(both, self.green("e2e/new.e2e.ts"))[0], [])
        alone = {"created": ["e2e/helpers.ts"], "modified": [], "deleted": []}
        self.assertTrue(any("ningún" in w for w in e2e_change_problems(alone, self.green(SMOKE))[0]))

    def test_no_e2e_change_at_all_is_not_approved_when_the_analysis_asked_for_e2e(self):
        why, _ = e2e_change_problems({"created": [], "modified": [], "deleted": []}, self.green(SMOKE))
        self.assertTrue(any("ningún" in w for w in why))

    def test_deleting_a_preexisting_e2e_blocks(self):
        why, _ = e2e_change_problems({"created": ["e2e/new.e2e.ts"], "modified": [], "deleted": [SMOKE]}, self.green("e2e/new.e2e.ts"))
        self.assertTrue(any("borró" in w and SMOKE in w for w in why))

    def test_modifying_a_preexisting_e2e_only_warns_and_counts_as_evidence_when_green(self):
        ch = {"created": [], "modified": [SMOKE], "deleted": []}
        why, warn = e2e_change_problems(ch, self.green(SMOKE))
        self.assertEqual(why, [])
        self.assertTrue(any("modificó pruebas e2e preexistentes" in w for w in warn))
        why, _ = e2e_change_problems(ch, {"files": {}})                         # modificado pero no aparece en verde: no cuenta
        self.assertTrue(why)

    def test_missing_classification_is_not_approved(self):
        self.assertTrue(e2e_change_problems(None, self.green(SMOKE))[0])


def prod_state(changes, report_files, **over):
    rep = {"expected": 1 + sum(1 for _ in report_files), "unexpected": 0, "flaky": 0, "skipped": 0,
           "files": {f: {"expected": 1, "unexpected": 0, "flaky": 0, "skipped": 0} for f in report_files}}
    base = dict(task_id="x", mode="verify", review_ok=True, e2e_applicable=True, e2e_available=True,
                results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"), "e2e": NodeResult(status="ok")},
                unit_baseline={"ok": True, "exit_code": 0}, unit_run={"ok": True, "exit_code": 0, "timed_out": False},
                e2e_run={"ok": True, "exit_code": 0, "timed_out": False, "report": rep, "changes": changes})
    base.update(over)
    return TaskState(**base)


class DecideVerifyAddsTheNewRuleTests(unittest.TestCase):
    NEW = {"created": ["e2e/new.e2e.ts"], "modified": [], "deleted": []}

    def test_a_green_new_test_with_a_green_suite_is_approved(self):
        self.assertEqual(decide_verify(prod_state(self.NEW, ["e2e/new.e2e.ts", SMOKE]), require_evidence=True), [])

    def test_the_old_rule_still_applies_a_failing_preexisting_test_blocks_even_if_the_new_one_is_green(self):
        s = prod_state(self.NEW, ["e2e/new.e2e.ts", SMOKE])
        s.e2e_run["report"]["unexpected"] = 1                                   # la de humo preexistente falló
        self.assertTrue(decide_verify(s, require_evidence=True))
        s2 = prod_state(self.NEW, ["e2e/new.e2e.ts"], results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"),
                                                                 "e2e": NodeResult(status="failed")})
        self.assertTrue(decide_verify(s2, require_evidence=True))

    def test_the_new_rule_blocks_what_the_old_one_alone_would_approve(self):
        s = prod_state(self.NEW, [SMOKE])                                       # exit 0, expected=2, unexpected=0 y la nueva NO corrió
        s.e2e_run["report"]["expected"] = 2
        why = decide_verify(s, require_evidence=True)
        self.assertEqual(len(why), 1)
        self.assertIn("e2e/new.e2e.ts", why[0])

    def test_a_modified_preexisting_test_that_is_green_is_approved(self):
        self.assertEqual(decide_verify(prod_state({"created": [], "modified": [SMOKE], "deleted": []}, [SMOKE]), require_evidence=True), [])

    def test_a_deleted_preexisting_test_blocks(self):
        self.assertTrue(decide_verify(prod_state({"created": ["e2e/new.e2e.ts"], "modified": [], "deleted": [SMOKE]}, ["e2e/new.e2e.ts"]),
                                      require_evidence=True))

    def test_without_the_orchestrators_classification_production_does_not_approve(self):
        self.assertTrue(decide_verify(prod_state(None, ["e2e/new.e2e.ts"]), require_evidence=True))

    def test_stub_mode_without_evidence_is_unchanged(self):
        s = TaskState(task_id="x", mode="verify", review_ok=True, e2e_applicable=True, e2e_available=True,
                      results={"build": NodeResult(status="ok"), "unit": NodeResult(status="ok"), "e2e": NodeResult(status="ok")})
        self.assertEqual(decide_verify(s, require_evidence=False), [])


class CommandRunnerWithRealProcessesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "wt").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def port_is_free(port):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return True
            except OSError:
                return False

    async def test_a_timeout_kills_the_whole_process_tree_and_frees_the_port(self):
        """Como `playwright test` → webServer (`npx ng serve`) → node: el padre lanza un hijo que escucha en un puerto; el timeout no deja ni al hijo."""
        pidfile, portfile = self.root / "child.pid", self.root / "child.port"
        child = ("import socket, time, pathlib\n"
                 "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen()\n"
                 f"pathlib.Path({str(portfile)!r}).write_text(str(s.getsockname()[1]))\n"
                 "time.sleep(300)\n")
        parent = ("import subprocess, sys, time, pathlib\n"
                  f"c = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
                  f"pathlib.Path({str(pidfile)!r}).write_text(str(c.pid))\n"
                  "time.sleep(300)\n")
        runner = E2eRunner(self.root / "logs", 4.0, [sys.executable, "-c", parent])
        res = await runner.run(self.root / "wt", "T-1")
        self.assertTrue(res.timed_out)
        self.assertFalse(res.ok)
        pid, port = int(pidfile.read_text()), int(portfile.read_text())
        await wait_until(lambda: (lambda q: q is None or not q[1])(process._query(pid)) and self.port_is_free(port))      # sondeo, no un sleep fijo
        q = process._query(pid)
        self.assertTrue(q is None or not q[1], "el proceso hijo sigue vivo tras el timeout")
        self.assertTrue(self.port_is_free(port), "el puerto del hijo sigue ocupado tras el timeout")

    async def test_cancellation_also_kills_the_tree(self):
        pidfile = self.root / "child.pid"
        parent = ("import subprocess, sys, time, pathlib\n"
                  "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
                  f"pathlib.Path({str(pidfile)!r}).write_text(str(c.pid))\n"
                  "time.sleep(300)\n")
        runner = E2eRunner(self.root / "logs", 120.0, [sys.executable, "-c", parent])
        task = asyncio.create_task(runner.run(self.root / "wt", "T-1"))
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            await asyncio.sleep(0.1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        pid = int(pidfile.read_text())
        await wait_until(lambda: (lambda q: q is None or not q[1])(process._query(pid)))
        q = process._query(pid)
        self.assertTrue(q is None or not q[1])

    async def test_an_old_report_is_never_read_each_run_gets_a_new_report_path(self):
        runner = E2eRunner(self.root / "logs", 30.0, [sys.executable, "-c", "pass"])          # sale con 0 y NO escribe el reporte
        first = runner.report_path("T-1")
        first.write_text(json.dumps({"stats": {"expected": 5, "unexpected": 0}}), encoding="utf-8")     # un reporte viejo y «verde»
        second = runner.report_path("T-1")
        self.assertNotEqual(first, second)
        res = await runner.run(self.root / "wt", "T-1", env={"PLAYWRIGHT_JSON_OUTPUT_NAME": str(second)}, report=second)
        self.assertEqual(res.exit_code, 0)
        self.assertIsNone(res.report)                                                        # sin reporte nuevo no hay evidencia
        self.assertTrue(first.exists())                                                      # el viejo sigue ahí, sin leerse

    async def test_the_report_lives_outside_the_worktree(self):
        runner = E2eRunner(self.root / "logs", 30.0, [sys.executable, "-c", "pass"])
        wt = (self.root / "wt").resolve()
        self.assertFalse(str(runner.report_path("T-1").resolve()).lower().startswith(str(wt).lower()))


class EnvAllowlistTests(unittest.TestCase):
    def test_what_playwright_and_ng_need_on_windows_passes_and_secrets_do_not(self):
        src = {"PATH": "p", "SystemRoot": "r", "COMSPEC": "c", "APPDATA": "a", "LOCALAPPDATA": "l", "USERPROFILE": "u", "TEMP": "t", "TMP": "t2",
               "PLAYWRIGHT_BROWSERS_PATH": "D:/pw", "GITHUB_TOKEN": "secreto", "ANTHROPIC_API_KEY": "secreto"}
        env = build_env({"E2E_PORT": "4400"}, src)
        for k in ("PATH", "SystemRoot", "COMSPEC", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP", "PLAYWRIGHT_BROWSERS_PATH"):
            self.assertEqual(env[k], src[k], k)
        self.assertEqual(env["E2E_PORT"], "4400")
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)


if __name__ == "__main__":
    unittest.main()
