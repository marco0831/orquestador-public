"""Punto 2 de la Fase B: la instancia única se adquiere en `run` ANTES de abrir la base, crear checkpoints o construir nada.
Procesos reales con un ORQUESTADOR_HOME temporal (nunca se toca la base real)."""
import inspect
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orquestador import cli
from orquestador.db import tasks as T
from orquestador.db.domain import init_db, schema_version
from tests.test_migration_v4 import make_v3_db

ROOT = Path(__file__).resolve().parents[1]
SRC = str(ROOT / "src")


def _config_is_committed() -> bool:
    from orquestador.config.integrity import ConfigTamperedError, verify_config_integrity
    try:
        verify_config_integrity(ROOT / "config", strict=True)
        return True
    except ConfigTamperedError:
        return False


# `run` verifica la integridad de la configuración REAL: con config/ sin comprometer (p. ej. justo tras cambiar un perfil, antes del
# commit de la persona) las pruebas que llegan hasta `bootstrap` se omiten; se ejecutan en una copia comprometida (scripts/verify_clean_copy.py).
CONFIG_COMMITTED = _config_is_committed()
needs_committed_config = unittest.skipUnless(CONFIG_COMMITTED, "config/ sin comprometer: ejecutar en una copia comprometida")
HOLDER = ("import sys, time; sys.path.insert(0, sys.argv[2]); from orquestador.instance import InstanceLock; "
          "l = InstanceLock(sys.argv[1]).acquire(); print('LOCKED', flush=True); time.sleep(300)")


def flat(s: str) -> str:
    return re.sub(r"\s+", " ", s)


class CliRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.lock = self.home / "data" / "orchestrator.lock"
        self.holder = None

    def tearDown(self):
        if self.holder:
            subprocess.run(["taskkill", "/PID", str(self.holder.pid), "/T", "/F"], capture_output=True)
            self.holder.wait(timeout=30)
            self.holder.stdout.close()
        self.tmp.cleanup()

    def env(self):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("LANGSMITH", "LANGCHAIN"))}
        e.update(ORQUESTADOR_HOME=str(self.home), PYTHONIOENCODING="utf-8", COLUMNS="200")
        return e

    def run_cli(self, *args):
        r = subprocess.run([sys.executable, "-m", "orquestador", *args], cwd=ROOT, env=self.env(), capture_output=True,
                           text=True, encoding="utf-8", timeout=180)
        return r.returncode, flat(r.stdout + r.stderr)

    def hold_lock(self):
        self.holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.lock), SRC], stdout=subprocess.PIPE,
                                       text=True)
        self.assertEqual(self.holder.stdout.readline().strip(), "LOCKED")

    def files(self):
        return sorted(str(p.relative_to(self.home)) for p in self.home.rglob("*"))

    def kill_holder(self):
        subprocess.run(["taskkill", "/PID", str(self.holder.pid), "/T", "/F"], capture_output=True)
        self.holder.wait(timeout=30)
        self.holder.stdout.close()
        self.holder = None

    # ---- sin nodos reales ----
    def test_without_any_mode_flag_it_refuses_before_touching_anything(self):
        code, out = self.run_cli("run")
        self.assertEqual(code, 1)
        self.assertIn("indica exactamente una opción", out)
        self.assertIn("--stub-nodes", out)
        self.assertIn("--real", out)
        self.assertEqual(self.files(), [])                       # ni siquiera el candado, la base ni los logs

    def test_inconsistent_flags_are_refused_before_touching_anything(self):
        cases = [(("run", "--stub-nodes", "--real", "--tasks", "T", "--max-usd", "1"), "exactamente una opción"),
                 (("run", "--real"), "--real exige --tasks"),
                 (("run", "--real", "--max-usd", "1.0"), "--real exige --tasks"),
                 (("run", "--real", "--tasks", "T", "--max-usd", "0"), "--max-usd debe ser > 0"),
                 (("run", "--real", "--tasks", "A,A", "--max-usd", "1"), "sin repetir"),
                 (("run", "--real", "--tasks", " , ", "--max-usd", "1"), "ids no vacíos"),
                 (("run", "--stub-nodes", "--tasks", "A,A"), "sin repetir"),        # 9.4a.1: `--tasks` ya se admite con --stub-nodes
                 (("run", "--stub-nodes", "--max-usd", "1"), "solo se usa con --real"),
                 (("run", "--watch"), "exactamente una opción")]                   # 10b: --watch solo acompaña a --real/--stub-nodes
        for args, msg in cases:
            with self.subTest(args=args):
                code, out = self.run_cli(*args)
                self.assertEqual(code, 1)
                self.assertIn(msg, out)
                self.assertEqual(self.files(), [])

    def test_tasks_accepts_comma_list_and_separate_arguments(self):
        """PowerShell parte `--tasks C1,C2` en dos argumentos; ambas formas deben dar los mismos ids (en orden)."""
        from unittest import mock
        from orquestador import cli
        for argv in (["--tasks", "C1,C2"], ["--tasks", "C1", "C2"], ["--tasks", "C1,", "C2"], ["--tasks", "C1", "C2,C3"]):
            with self.subTest(argv=argv), mock.patch.object(cli, "cmd_run") as m:
                cli.main(["run", "--real", *argv])
                tasks = m.call_args.args[2]
                got = [x.strip() for p in ([tasks] if isinstance(tasks, str) else tasks) for x in p.split(",") if x.strip()]
                self.assertEqual(got, ["C1", "C2", "C3"][:len(got)])
                self.assertEqual(got[:2], ["C1", "C2"])

    def test_watch_flag_reaches_cmd_run(self):
        """10b: `--watch` llega a cmd_run (reanudación tras gate sin nuevo tecleo)."""
        from unittest import mock
        from orquestador import cli
        with mock.patch.object(cli, "cmd_run") as m:
            cli.main(["run", "--real", "--watch", "--tasks", "T1"])
            self.assertTrue(m.call_args.kwargs["watch"])
            cli.main(["run", "--real", "--tasks", "T1"])
            self.assertFalse(m.call_args.kwargs["watch"])

    def test_separate_arguments_reach_the_run_validation(self):
        code, out = self.run_cli("run", "--real", "--tasks", "A", "A")
        self.assertEqual(code, 1)
        self.assertIn("sin repetir", out)
        self.assertEqual(self.files(), [])

    def test_real_run_also_takes_the_instance_lock_first(self):
        self.hold_lock()
        code, out = self.run_cli("run", "--real", "--tasks", "T-1", "--max-usd", "1.0")
        self.assertEqual(code, 1)
        self.assertIn("otra instancia del orquestador", out)
        self.assertEqual(self.files(), ["data", "data\\orchestrator.lock"])          # sin base, checkpoints, requerimientos ni logs

    # ---- la instancia única va PRIMERO ----
    def test_second_instance_is_refused_without_touching_database_checkpoints_or_logs(self):
        self.hold_lock()
        code, out = self.run_cli("run", "--stub-nodes")
        self.assertEqual(code, 1)
        self.assertIn("otra instancia del orquestador", out)
        self.assertEqual(self.files(), ["data", "data\\orchestrator.lock"])     # solo el archivo del candado

    def test_second_instance_does_not_migrate_an_old_database(self):
        db = self.home / "data" / "domain.sqlite"
        db.parent.mkdir(parents=True)
        make_v3_db(db).close()
        before = db.read_bytes()
        self.hold_lock()
        code, out = self.run_cli("run", "--stub-nodes")
        self.assertEqual(code, 1)
        self.assertIn("otra instancia", out)
        c = sqlite3.connect(db)
        try:
            self.assertEqual(schema_version(c), 3)               # NO se migró a v4
        finally:
            c.close()
        self.assertFalse((self.home / "data" / "backup").exists())
        self.assertFalse((self.home / "data" / "checkpoints.sqlite").exists())
        self.assertEqual(db.read_bytes(), before)                # ni un byte cambió

    @needs_committed_config
    def test_after_the_holder_dies_the_os_releases_the_lock_and_run_works(self):
        self.hold_lock()
        self.assertEqual(self.run_cli("run", "--stub-nodes")[0], 1)
        self.kill_holder()
        code, out = self.run_cli("run", "--stub-nodes")
        self.assertEqual(code, 0, out)
        self.assertIn("NODOS STUB", out)
        self.assertIn("Sin tareas", out)
        c = sqlite3.connect(self.home / "data" / "domain.sqlite")
        try:
            self.assertEqual(schema_version(c), 9)   # base nueva: schema.sql es v9 (Etapa 12 F3a)
        finally:
            c.close()

    @needs_committed_config
    def test_lock_is_released_when_run_finishes(self):
        for _ in range(2):                                       # dos ejecuciones seguidas: la 1.ª libera el candado
            code, out = self.run_cli("run", "--stub-nodes")
            self.assertEqual(code, 0, out)

    @needs_committed_config
    def test_run_reports_task_states_and_the_scheduler_rejection_reason(self):
        (self.home / "data").mkdir(parents=True)
        conn = init_db(self.home / "data" / "domain.sqlite")
        T.create_task(conn, "T-sin-repo", "no-existe", "repo desconocido")
        conn.close()
        code, out = self.run_cli("run", "--stub-nodes")
        self.assertEqual(code, 0, out)
        self.assertIn("T-sin-repo", out)
        self.assertIn("failed", out)
        self.assertIn("repo no listo", out)

    # ---- orden en el código ----
    def test_in_the_source_the_lock_is_acquired_before_anything_that_has_side_effects(self):
        src = inspect.getsource(cli.cmd_run)
        lock, boot, run = src.index(".acquire()"), src.index("bootstrap("), src.index("asyncio.run(")
        self.assertLess(lock, boot)
        self.assertLess(boot, run)
        self.assertLess(src.index("indica exactamente una opción"), lock)  # la validación de banderas (sin efectos) va antes del candado
        self.assertLess(src.index("--real exige --tasks"), lock)
        side_effects = inspect.getsource(cli._run_scheduler)
        for needle in ("init_db(", "open_checkpointer(", "build_production("):
            self.assertNotIn(needle, src)                                    # ninguno ocurre en cmd_run, solo tras el candado
            self.assertIn(needle, side_effects)
        self.assertIn("finally", src)
        self.assertIn("lock.release()", src)

    def test_real_agents_are_only_built_after_validation_and_the_typed_confirmation(self):
        body = inspect.getsource(cli._run_scheduler)
        validate, confirm, runtime = (body.index("_validate_real_tasks("), body.index("_confirm_real_run("),
                                      body.index("_build_real_runtime("))
        self.assertLess(validate, confirm)
        self.assertLess(confirm, runtime)
        module = inspect.getsource(cli)
        self.assertEqual(module.count("ClaudeRunner("), 1)                   # el runner solo se crea en un sitio...
        self.assertIn("ClaudeRunner(", inspect.getsource(cli._build_real_runtime))   # ...tras la confirmación
        self.assertNotIn("ClaudeRunner(", inspect.getsource(cli.cmd_run))

    def test_build_production_requires_the_held_lock_even_if_cli_is_bypassed(self):
        from orquestador.instance import InstanceLock
        from orquestador.recovery import Recovery
        from orquestador.errors import OrchestratorError
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "d.sqlite")
            with self.assertRaises(OrchestratorError):
                Recovery(conn, writes_of=lambda a: False, instance_lock=InstanceLock(Path(d) / "x.lock"))
            conn.close()


if __name__ == "__main__":
    unittest.main()
