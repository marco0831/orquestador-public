"""9.4c: el ejecutor paralelo (scripts/run_tests.py), la suite rápida, la plantilla de repos git y la barrera de fake_claude."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests import gitkit
from tests.test_runner_fake import FAKE

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_tests.py"
spec = importlib.util.spec_from_file_location("run_tests_script", SCRIPT)
RT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RT)


def write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class SelectFastTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        t = self.root / "tests"
        write(t / "__init__.py", "")
        write(t / "kit.py", "from orquestador.graph.nodes import Behavior\n")
        write(t / "test_a.py", "from orquestador.notify import Notifier\nimport unittest\n")
        write(t / "test_b.py", "from tests.kit import K\n")
        write(t / "test_c.py", "from tests.test_b import X\n")
        write(t / "test_d.py", "from orquestador.graph import wiring\n")
        write(t / "test_e.py", "PATH = 'config/zeta.toml'\n")
        write(t / "test_smoke.py", "")
        write(t / "test_mapped.py", "")
        write(t / "fast_map.json", json.dumps({"smoke": ["tests.test_smoke"], "map": {"src/orquestador/agents/": ["tests.test_mapped"], "docs/x.md": ["tests.test_mapped"]}}))

    def tearDown(self):
        self.tmp.cleanup()

    def sel(self, *files):
        return RT.select_fast(self.root, list(files))

    def test_a_changed_source_module_selects_the_tests_that_import_it_directly_plus_the_smoke_core(self):
        mods, notes = self.sel("src/orquestador/notify.py")
        self.assertEqual(mods, ["tests.test_a", "tests.test_smoke"])
        self.assertEqual(notes, [])

    def test_imports_of_the_form_from_package_import_module_count(self):
        self.assertIn("tests.test_d", self.sel("src/orquestador/graph/wiring.py")[0])

    def test_helpers_and_other_test_modules_are_followed_transitively_but_only_through_tests(self):
        mods = self.sel("src/orquestador/graph/nodes.py")[0]
        self.assertEqual(mods, ["tests.test_b", "tests.test_c", "tests.test_smoke"])          # kit -> test_b -> test_c; test_a no

    def test_a_changed_helper_or_test_selects_its_importers(self):
        self.assertEqual(self.sel("tests/kit.py")[0], ["tests.test_b", "tests.test_c", "tests.test_smoke"])
        self.assertEqual(self.sel("tests/test_b.py")[0], ["tests.test_b", "tests.test_c", "tests.test_smoke"])
        self.assertEqual(self.sel("tests/test_a.py")[0], ["tests.test_a", "tests.test_smoke"])

    def test_the_curated_map_adds_modules_by_prefix_or_exact_file(self):
        self.assertIn("tests.test_mapped", self.sel("src/orquestador/agents/prompts.py")[0])
        self.assertIn("tests.test_mapped", self.sel("docs/x.md")[0])

    def test_a_non_source_file_is_found_by_its_path_in_the_tests(self):
        self.assertIn("tests.test_e", self.sel("config/zeta.toml")[0])

    def test_unmapped_files_are_reported_but_docs_are_not_noise(self):
        mods, notes = self.sel("src/orquestador/otro.py", "docs/otra.md")
        self.assertEqual(mods, ["tests.test_smoke"])
        self.assertEqual(notes, ["sin pruebas mapeadas para src/orquestador/otro.py"])

    def test_the_smoke_core_always_runs_even_without_changes(self):
        self.assertEqual(self.sel()[0], ["tests.test_smoke"])

    def test_the_real_fast_map_only_names_existing_modules_and_a_real_smoke_core(self):
        cfg = json.loads((ROOT / "tests" / "fast_map.json").read_text(encoding="utf-8"))
        mods = set(RT.test_modules(ROOT))
        self.assertGreaterEqual(len(cfg["smoke"]), 5)
        for m in cfg["smoke"] + [x for v in cfg["map"].values() for x in v]:
            self.assertIn(m, mods, m)


def make_suite(root: Path, serial: list[str] | None = None) -> None:
    t = root / "tests"
    write(t / "__init__.py", "")
    write(t / "test_ok.py", (
        "import json, os, tempfile, time, unittest\nfrom pathlib import Path\n\n"
        "def note(name):\n    out = os.environ.get('ORQ_SUITE_OUT')\n    if out:\n        (Path(out) / f'{name}.json').write_text(json.dumps({\n"
        "            'temp': tempfile.gettempdir(), 'home': os.environ.get('ORQUESTADOR_HOME'), 'port': os.environ.get('ORQ_TEST_PORT_BASE'),\n"
        "            'worker': os.environ.get('ORQ_TEST_WORKER'), 't0': time.time()}))\n\n"
        "class A(unittest.TestCase):\n    def test_1(self):\n        note('A1'); time.sleep(0.4)\n    def test_2(self):\n        note('A2')\n\n"
        "class B(unittest.TestCase):\n    def test_1(self):\n        note('B1'); time.sleep(0.4)\n\n"
        "class C(unittest.TestCase):\n    def test_1(self):\n        note('C1'); time.sleep(0.4)\n\n"
        "class D(unittest.TestCase):\n    def test_1(self):\n        note('D1'); time.sleep(0.4)\n\n"
        "class S(unittest.TestCase):\n    def test_1(self):\n        note('S1')\n    @unittest.skip('omitida')\n    def test_skipped(self):\n        pass\n"))
    write(t / "suite_serial.json", json.dumps({"units": serial or []}))


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "r"
        self.out = Path(self.tmp.name) / "out"
        self.out.mkdir()
        make_suite(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args):
        env = {**os.environ, "ORQ_SUITE_OUT": str(self.out)}
        p = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env)
        return p.returncode, p.stdout + p.stderr

    def notes(self):
        return {f.stem: json.loads(f.read_text()) for f in self.out.glob("*.json")}

    def test_parallel_run_passes_counts_every_test_including_skipped_and_leaves_no_orq_folder(self):
        before = {p.name for p in Path(tempfile.gettempdir()).glob("orq-*")}
        code, out = self.run_script("-j", "3")
        self.assertEqual(code, 0, out)
        self.assertIn("Ran 7 tests", out)
        self.assertIn("omitidas 1", out)
        self.assertEqual({p.name for p in Path(tempfile.gettempdir()).glob("orq-*")} - before, set())

    def test_serial_mode_runs_the_same_tests(self):
        code, out = self.run_script("--serial")
        self.assertEqual(code, 0, out)
        self.assertIn("Ran 7 tests", out)

    def test_every_worker_has_its_own_temp_home_and_port_range_and_none_is_the_real_one(self):
        code, out = self.run_script("-j", "3")
        self.assertEqual(code, 0, out)
        notes = self.notes()
        self.assertEqual(len(notes), 6)
        by_worker = {}
        for n in notes.values():
            by_worker.setdefault(n["worker"], set()).add((n["temp"], n["home"], n["port"]))
        for w, ident in by_worker.items():
            self.assertEqual(len(ident), 1, w)                                       # un trabajador = un solo entorno
        envs = [next(iter(v)) for v in by_worker.values()]
        self.assertEqual(len({e[0] for e in envs}), len(envs))                       # TEMP distinto por trabajador
        self.assertEqual(len({e[1] for e in envs}), len(envs))                       # ORQUESTADOR_HOME distinto
        self.assertEqual(len({e[2] for e in envs}), len(envs))                       # rango de puertos distinto
        self.assertGreater(len(by_worker), 1)                                        # de verdad se repartió entre procesos
        real_home = Path(os.environ.get("LOCALAPPDATA", "x")) / "orquestador"
        for temp, home, port in envs:
            self.assertNotEqual(Path(home).resolve(), real_home.resolve())
            self.assertTrue(30000 <= int(port) < 40000)
            self.assertNotEqual(Path(temp).resolve(), Path(tempfile.gettempdir()).resolve())

    def test_a_failing_test_fails_the_run_with_its_traceback(self):
        write(self.root / "tests" / "test_bad.py", "import unittest\nclass X(unittest.TestCase):\n    def test_boom(self):\n        self.assertEqual(1, 2)\n")
        code, out = self.run_script("-j", "2")
        self.assertEqual(code, 1)
        self.assertIn("FAIL: tests.test_bad.X.test_boom", out)
        self.assertIn("FAILED (failures=1", out)
        self.assertIn("Ran 8 tests", out)

    def test_an_import_error_is_a_failure_not_a_lost_module(self):
        write(self.root / "tests" / "test_broken.py", "import modulo_que_no_existe\n")
        code, out = self.run_script("-j", "2")
        self.assertEqual(code, 1)
        self.assertIn("test_broken", out)

    def test_the_serial_group_runs_after_the_parallel_phase_and_alone(self):
        make_suite(self.root, serial=["tests.test_ok.S"])
        code, out = self.run_script("-j", "3")
        self.assertEqual(code, 0, out)
        self.assertIn("1 clase(s) en el grupo serial", out)
        n = self.notes()
        self.assertGreaterEqual(n["S1"]["t0"], max(n[k]["t0"] for k in ("A1", "A2", "B1", "C1", "D1")))

    def test_the_run_fails_if_fewer_tests_ran_than_were_discovered(self):
        results = [{"module": "m", "cls": "c", "n": 4, "skipped": 0, "secs": 1.0, "failures": [], "errors": [], "unexpected": [], "times": []}]
        self.assertEqual(RT.report(results, expected=5, wall=1.0), 1)
        self.assertEqual(RT.report(results, expected=4, wall=1.0), 0)

    def test_a_dead_worker_counts_as_an_error(self):
        # el resultado de un trabajador muerto se registra como error (ver run_units); aquí se comprueba que el informe lo trata como fallo
        r = [{"module": "m", "cls": "c", "n": 0, "skipped": 0, "secs": 0.0, "failures": [], "errors": [("m.c", "el trabajador murió")], "unexpected": [], "times": []}]
        self.assertEqual(RT.report(r, expected=0, wall=0.1), 1)


class TemplateEnvTests(unittest.TestCase):
    """`make_env` copia una plantilla construida una vez; cada entorno debe ser propio e independiente y equivalente al construido a mano."""

    def test_each_env_is_independent_and_its_remotes_point_inside_itself(self):
        e1, e2 = gitkit.make_env(), gitkit.make_env()
        try:
            self.assertNotEqual(e1.root, e2.root)
            for e in (e1, e2):
                remotes = gitkit.git(e.repo, "remote", "-v")
                self.assertIn(str(e.origin), remotes)
                self.assertIn(str(e.gitlab), remotes)
                self.assertEqual(gitkit.git(e.repo, "rev-parse", "HEAD").strip(), gitkit.git(e.repo, "rev-parse", "origin/dev").strip())
                self.assertEqual(gitkit.git(e.repo, "status", "--porcelain").strip(), "")
                self.assertEqual(gitkit.git(e.repo, "branch", "--show-current").strip(), "dev")
            (e1.repo / "nuevo.txt").write_text("x")
            gitkit.git(e1.repo, "add", "-A")
            gitkit.git(e1.repo, "commit", "-m", "solo en e1")
            gitkit.git(e1.repo, "push", "origin", "dev")
            self.assertNotEqual(gitkit.git(e1.origin, "rev-parse", "dev").strip(), gitkit.git(e2.origin, "rev-parse", "dev").strip())
            self.assertFalse((e2.repo / "nuevo.txt").exists())
            self.assertNotIn(str(e1.root), gitkit.git(e2.repo, "remote", "-v"))
        finally:
            e1.tmp.cleanup()
            e2.tmp.cleanup()

    def test_the_template_has_the_same_layout_as_before(self):
        e = gitkit.make_env()
        try:
            for rel in ("origin.git", "gitlab.git", "microfronts/.git", "microfronts/repoA/.git", "microfronts/repoA/src/a.ts",
                        "microfronts/repoA/package-lock.json", "microfronts/repoA/AGENTS.md", "_wt", "otro/.git"):
                self.assertTrue((e.root / rel).exists(), rel)
            self.assertEqual(gitkit.git(e.micro, "rev-parse", "--is-inside-work-tree").strip(), "true")
            self.assertEqual(e.policy.writable_repos, [e.repo])
            self.assertFalse(any(e.wt_root.iterdir()))
        finally:
            e.tmp.cleanup()

    def test_make_env_is_much_cheaper_than_building_one(self):
        gitkit.make_env().tmp.cleanup()                                              # asegura la plantilla
        t = time.perf_counter()
        for _ in range(3):
            gitkit.make_env().tmp.cleanup()
        per = (time.perf_counter() - t) / 3
        self.assertLess(per, 1.2, f"make_env tarda {per:.2f}s: ¿volvió a construir el entorno con git en cada llamada?")


class BarrierTests(unittest.TestCase):
    def launch(self, d, n, timeout):
        env = {**os.environ, "FAKE_BARRIER_DIR": str(d), "FAKE_BARRIER_N": str(n), "FAKE_BARRIER_TIMEOUT_S": str(timeout)}
        p = subprocess.Popen([sys.executable, str(FAKE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        p.stdin.close()                                                              # fake_claude lee todo stdin al arrancar: sin cerrarlo no entra a la barrera
        return p

    def test_two_processes_with_a_barrier_of_two_are_in_flight_at_the_same_time(self):
        with tempfile.TemporaryDirectory() as d:
            t = time.perf_counter()
            a = self.launch(d, 2, 20)
            time.sleep(0.5)
            self.assertIsNone(a.poll(), "el primero debe esperar al segundo")        # sigue esperando: no hay N marcas
            b = self.launch(d, 2, 20)
            for p in (a, b):
                p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0)
            self.assertLess(time.perf_counter() - t, 15)

    def test_a_lone_process_waits_for_the_timeout_so_serialized_runs_would_be_detected(self):
        with tempfile.TemporaryDirectory() as d:
            t = time.perf_counter()
            a = self.launch(d, 2, 1.0)
            a.communicate(timeout=30)
            self.assertGreaterEqual(time.perf_counter() - t, 1.0)


if __name__ == "__main__":
    unittest.main()


class MutateToolTests(unittest.TestCase):
    """`scripts/mutate.py`: cada mutación se corre solo contra las pruebas que la cubren y el archivo se restaura siempre."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "m.py").write_bytes(b"def f():\r\n    return 1\r\n\r\n\r\ndef g():\r\n    return 'x'\r\n")        # CRLF de verdad (write_text lo duplicaría)
        write(self.root / "tests" / "__init__.py", "")
        write(self.root / "tests" / "test_m.py", "import sys\nsys.path.insert(0, '.')\nimport unittest\nimport m\n\nclass T(unittest.TestCase):\n    def test_f(self):\n        self.assertEqual(m.f(), 1)\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_spec(self, muts, *args):
        spec = self.root / "spec.py"
        spec.write_text("MUTS = " + repr(muts), encoding="utf-8")
        p = subprocess.run([sys.executable, str(ROOT / "scripts" / "mutate.py"), str(spec), "--root", str(self.root), *args],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return p.returncode, p.stdout + p.stderr

    def test_a_covered_mutation_is_detected_an_equivalent_one_survives_and_the_file_is_restored_byte_for_byte(self):
        before = (self.root / "m.py").read_bytes()
        code, out = self.run_spec([("cambia f", "m.py", "return 1", "return 2", ["tests.test_m.T"]),
                                   ("cambia g (no cubierta)", "m.py", "return 'x'", "return 'y'", ["tests.test_m.T.test_f"])], "--strict")
        self.assertIn("1 cambia f: DETECTADA", out)
        self.assertIn("2 cambia g (no cubierta): SOBREVIVIÓ", out)
        self.assertEqual(code, 1)                                                    # --strict: hubo un superviviente
        self.assertEqual((self.root / "m.py").read_bytes(), before)                   # incluido CRLF

    def test_the_tool_refuses_specs_that_would_run_against_the_whole_suite_or_nothing(self):
        for tests, text in (([], "sin pruebas que la cubran"), (["tests"], "suite completa"), (["discover"], "suite completa"),
                            ([f"tests.test_{i}" for i in range(9)], "máximo 8")):
            with self.subTest(tests=tests):
                code, out = self.run_spec([("x", "m.py", "return 1", "return 2", tests)])
                self.assertEqual(code, 2)
                self.assertIn(text, out)
        self.assertEqual((self.root / "m.py").read_bytes().count(b"return 1"), 1)              # ninguna spec inválida tocó el archivo

    def test_an_ambiguous_anchor_is_not_applied(self):
        code, out = self.run_spec([("ambigua", "m.py", "return", "yield", ["tests.test_m.T"])])
        self.assertIn("ANCLA NO ÚNICA (2)", out)
        self.assertIn(b"return 1", (self.root / "m.py").read_bytes())


class MethodSplitTests(unittest.TestCase):
    """Las clases pesadas (según suite_weights.json) y sin fixtures de clase se reparten POR MÉTODO; el total no cambia y los pesos se fusionan."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "r"
        t = self.root / "tests"
        write(t / "__init__.py", "")
        write(t / "test_split.py", "import unittest\n\nclass Heavy(unittest.TestCase):\n    def test_a(self):\n        pass\n    def test_b(self):\n        pass\n"
                                   "    def test_c(self):\n        pass\n\nclass Fixture(unittest.TestCase):\n    @classmethod\n    def setUpClass(cls):\n        cls.x = 1\n"
                                   "    def test_a(self):\n        self.assertEqual(self.x, 1)\n    def test_b(self):\n        self.assertEqual(self.x, 1)\n\n"
                                   "class Light(unittest.TestCase):\n    def test_a(self):\n        pass\n")
        write(t / "suite_weights.json", json.dumps({"tests.test_split.Heavy": 50.0, "tests.test_split.Fixture": 50.0, "tests.otro.Antigua": 9.0}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, *args):
        p = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return p.returncode, p.stdout + p.stderr

    def test_only_classes_without_class_fixtures_are_splittable_and_unit_keys_are_stable(self):
        class Plain(unittest.TestCase):
            def test_x(self):
                pass

        class WithFixture(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                pass

            def test_x(self):
                pass

        class WithTeardown(unittest.TestCase):
            @classmethod
            def tearDownClass(cls):
                pass

            def test_x(self):
                pass
        self.assertTrue(RT._splittable(Plain))
        self.assertFalse(RT._splittable(WithFixture))
        self.assertFalse(RT._splittable(WithTeardown))
        self.assertEqual(RT.unit_key(("m", "C", "t")), "m.C.t")
        self.assertEqual(RT.unit_key(("m", "C", None)), "m.C")

    def test_a_run_with_split_units_runs_every_test_and_merges_the_weights(self):
        code, out = self.run_script("-j", "2", "--update-weights")
        self.assertEqual(code, 0, out)
        self.assertIn("6 pruebas, 5 unidades (3 por método)", out)
        self.assertIn("Ran 6 tests", out)
        w = json.loads((self.root / "tests" / "suite_weights.json").read_text())
        self.assertNotIn("tests.test_split.Heavy", w)                                # sustituida por sus métodos
        self.assertEqual({k for k in w if k.startswith("tests.test_split.Heavy.")}, {f"tests.test_split.Heavy.test_{x}" for x in "abc"})
        self.assertIn("tests.test_split.Fixture", w)
        self.assertEqual(w["tests.otro.Antigua"], 9.0)                               # lo que no se corrió se conserva
