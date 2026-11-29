"""10a.1: TUI de SOLO LECTURA. Base temporal (ORQUESTADOR_HOME), nunca la base real.

Cubre: la conexión `mode=ro` (no crea, no migra, rechaza escrituras); las consultas; la verificación del snapshot (VERIFICADO, ALTERADO,
FALTA); el texto literal (sin markup ni ANSI); los logs acotados; la misma cuenta de gasto que los topes; y que ningún módulo de la TUI
llama a una función de escritura. Las mutaciones de 10a.1 (quitar `mode=ro`, activar markup, escribir desde una vista) hacen fallar estas pruebas.
"""
from __future__ import annotations

import ast
import re
import hashlib
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from orquestador import paths
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import OrchestratorError
from orquestador.evidence import RULE
from orquestador.gate_snapshot import write_snapshot
from orquestador.spend import spent_on
from orquestador.tui import data, render
from orquestador.tui.app import OrchestratorTui, TaskDetailScreen
from orquestador.tui.readonly import open_readonly

TUI_DIR = Path(__file__).resolve().parents[1] / "src" / "orquestador" / "tui"
DAY = date(2026, 11, 18)
INJECTED = "[bold red]INJ[/bold red] \x1b[31mANSI\x1b[0m"


def _snapshot_text(logs: Path, task: str) -> str:
    return "\n".join([
        f"GATE-PLAN de {task} {INJECTED}", "", "Archivos del plan:", "  - src/a.ts", "",
        "BUILD (`npm run build`, ejecutado por el orquestador)", RULE,
        f"  OK | exit 0 | 1.0s | log: {logs / task / 'build.log'}", "",
        RULE, "DIFF COMPLETO contra la rama base", RULE,
        "+ linea añadida", "- linea quitada", "",
        "Aprobar cierra el experimento. NO hay commit ni push."])


class Base:
    """Base temporal con tres tareas: T-1 gate OK, T-2 snapshot FALTA, T-3 snapshot ALTERADO. Costos de hoy en T-1 y T-2."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._conns: list[sqlite3.Connection] = []
        self.home = Path(self._tmp.name) / "orq"
        self.logs = self.home / "logs"
        self.env = mock.patch.dict(os.environ, {"ORQUESTADOR_HOME": str(self.home)})
        self.env.start()
        self.db = paths.domain_db()
        conn = init_db(self.db)
        for tid, title in (("T-1", "Tarea [bold]uno[/]"), ("T-2", "Tarea dos"), ("T-3", "Tarea tres")):
            T.create_task(conn, tid, "candidato", title, mode="full")
            conn.execute("UPDATE tasks SET status='waiting_gate', branch='orq/exp-t1', worktree_path=? WHERE id=?",
                         (str(self.home / "wt" / tid), tid))
            conn.commit()
        self.gate = {}
        for tid in ("T-1", "T-2", "T-3"):
            gid = T.open_gate(conn, tid, "GATE-PLAN", "ab" * 32)
            self.gate[tid] = gid
            write_snapshot(conn, self.logs, tid, gid, "GATE-PLAN", _snapshot_text(self.logs, tid))
        T.decide_gate(conn, self.gate["T-1"], "approved", "tester")
        (self.logs / "T-2" / f"gate-{self.gate['T-2']}-GATE-PLAN.evidence.txt").unlink()           # FALTA
        with open(self.logs / "T-3" / f"gate-{self.gate['T-3']}-GATE-PLAN.evidence.txt", "ab") as f:
            f.write(b"\nalterado")                                                                   # ALTERADO
        log_ok = self.logs / "T-1" / "run.jsonl"
        log_ok.parent.mkdir(parents=True, exist_ok=True)
        log_ok.write_text("\n".join(f"linea {i}" for i in range(1000)), encoding="utf-8")
        outside = Path(self._tmp.name) / "fuera.log"
        outside.write_text("secreto fuera de logs", encoding="utf-8")
        conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, log_path) "
                     "VALUES ('r1', 'T-1', 'analista', 'sonnet', 'low', 'ok', '2026-11-18T15:00:00Z', ?)", (str(log_ok),))
        conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, log_path) "
                     "VALUES ('r2', 'T-1', 'implementer', 'sonnet', 'low', 'ok', '2026-11-18T16:00:00Z', ?)", (str(outside),))
        conn.execute("INSERT INTO costs (run_id, model_id, cost_usd) VALUES ('r1', 'claude-sonnet-5-5', 0.25)")
        conn.execute("INSERT INTO costs (run_id, model_id, cost_usd) VALUES ('r2', 'claude-sonnet-5-5', 0.50)")
        conn.commit()
        conn.close()
        return self

    def __exit__(self, *exc):
        for c in self._conns:                                   # antes de borrar la carpeta (Windows no borra un archivo abierto)
            c.close()
        self.env.stop()
        self._tmp.cleanup()

    def ro(self) -> sqlite3.Connection:
        c = open_readonly(self.db)
        self._conns.append(c)
        return c


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ReadonlyConnectionTests(unittest.TestCase):
    def test_missing_base_is_refused_and_not_created(self):
        with tempfile.TemporaryDirectory() as d:
            missing = Path(d) / "no.sqlite"
            with self.assertRaises(OrchestratorError):
                open_readonly(missing)
            self.assertFalse(missing.exists())

    def test_writes_through_the_readonly_connection_are_refused(self):
        """Mutación «quitar mode=ro». `query_only` también bloquea, así que se prueba la barrera de APERTURA: aunque alguien
        desactive `query_only`, la conexión sigue siendo de solo lectura. Sin `mode=ro`, la escritura pasa y la prueba falla."""
        with Base() as b:
            conn = b.ro()
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at) "
                             "VALUES ('X', 'candidato', 'x', 'pending', 'now', 'now')")
            conn.execute("PRAGMA query_only=OFF")                      # quien quiera escribir tendrá que reabrir la base
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("UPDATE gates SET status='approved'")
            conn.close()

    def test_reading_does_not_change_the_database_file(self):
        with Base() as b:
            before = _file_sha(b.db)
            conn = b.ro()
            data.task_rows(conn)
            data.task_detail(conn, "T-1", b.logs)
            conn.close()
            self.assertEqual(before, _file_sha(b.db))

    def test_a_database_with_another_schema_version_is_refused(self):
        with Base() as b:
            w = sqlite3.connect(b.db)
            w.execute("UPDATE schema_version SET version = 6")
            w.commit()
            w.close()
            with self.assertRaises(OrchestratorError) as c:
                b.ro()
            self.assertIn("etapa12_migrate_v9", str(c.exception))


class QueryTests(unittest.TestCase):
    def test_task_rows_carry_mode_status_and_cost(self):
        with Base() as b:
            conn = b.ro()
            rows = {r.id: r for r in data.task_rows(conn)}
            conn.close()
            self.assertEqual((rows["T-1"].mode, rows["T-1"].status), ("full", "waiting_gate"))
            self.assertAlmostEqual(rows["T-1"].cost_usd, 0.75)
            self.assertEqual(rows["T-3"].cost_usd, 0)

    def test_gate_verification_is_ok_falta_or_alterado(self):
        with Base() as b:
            conn = b.ro()
            status = {t: data.task_detail(conn, t, b.logs).gates[-1].snapshot["status"] for t in ("T-1", "T-2", "T-3")}
            self.assertEqual(status, {"T-1": "OK", "T-2": "FALTA", "T-3": "ALTERADO"})
            conn.close()

    def test_an_altered_snapshot_text_is_not_shown(self):
        with Base() as b:
            conn = b.ro()
            text = render.gate_block(data.task_detail(conn, "T-3", b.logs).gates[-1]).plain
            conn.close()
            self.assertIn("ALTERADO", text)
            self.assertIn("No se muestra su contenido", text)
            self.assertNotIn("DIFF COMPLETO", text)

    def test_logs_are_only_those_inside_the_logs_folder(self):
        with Base() as b:
            conn = b.ro()
            logs = [p.name for p in data.task_detail(conn, "T-1", b.logs).logs]
            conn.close()
            self.assertIn("run.jsonl", logs)                  # dentro de logs/
            self.assertIn("build.log", logs)                  # referenciado en el snapshot OK
            self.assertNotIn("fuera.log", logs)               # fuera: excluido

    def test_tail_is_bounded_and_refuses_paths_outside_the_logs_folder(self):
        with Base() as b:
            text = data.tail(b.logs / "T-1" / "run.jsonl", b.logs)
            self.assertEqual(len(text.splitlines()), data.TAIL_LINES)
            self.assertTrue(text.endswith("linea 999"))
            with self.assertRaises(OrchestratorError):
                data.tail(Path(b.home).parent / "fuera.log", b.logs)

    def test_daily_total_is_the_same_count_the_spend_limits_use(self):
        with Base() as b:
            conn = b.ro()
            total, per_task = data.costs_on(conn, DAY)
            self.assertAlmostEqual(total, spent_on(conn, DAY))
            self.assertEqual(dict(per_task), {"T-1": 0.75})
            conn.close()

    def test_diff_comes_only_from_the_frozen_snapshot(self):
        text = _snapshot_text(Path("L"), "T-1")
        self.assertEqual(data.diff_section(text), "+ linea añadida\n- linea quitada")
        self.assertIsNone(data.diff_section("sin diff aquí"))

    def test_printable_strips_ansi_and_control_characters(self):
        self.assertEqual(data.printable("a\x1b[31mb\x1b[0m\x07c\n"), "abc\n")


class RenderTests(unittest.TestCase):
    def test_agent_text_is_shown_literally_not_as_markup(self):
        """Mutación «activar markup»: si el texto se convierte en markup, `[bold red]` desaparece y la prueba falla."""
        with Base() as b:
            conn = b.ro()
            text = render.gate_block(data.task_detail(conn, "T-1", b.logs).gates[-1]).plain
            conn.close()
            self.assertIn("[bold red]INJ[/bold red]", text)
            self.assertNotIn("\x1b", text)


class ScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_app_renders_tasks_costs_and_the_literal_evidence(self):
        with Base() as b:
            conn = b.ro()
            app = OrchestratorTui(conn, b.logs, rm=None, today=lambda: DAY)
            async with app.run_test() as pilot:
                self.assertEqual(app.query_one("#task_table").row_count, 3)
                self.assertIn("0.7500", str(app.query_one("#costs_body").render()))
                app.push_screen(TaskDetailScreen(conn, "T-1", b.logs))
                await pilot.pause()
                shown = " ".join(str(w.render()) for w in app.screen.query("Static"))
                self.assertIn("[bold red]INJ[/bold red]", shown)
                self.assertNotIn("\x1b", shown)
            conn.close()


class NoWritesFromTheViewsTests(unittest.TestCase):
    """Reglas de escritura de la TUI (10a.1 + 10a.2):
    - Llamadas de escritura (WRITE_API): solo en `decide.py`. Mutación «escritura desde una vista»: una llamada en otro módulo hace fallar esta prueba.
    - Apertura de conexiones (OPENERS): solo `decide.py` (escritura, por operación) y `readonly.py` (solo lectura, `mode=ro`).
    - SQL de escritura en cadenas: en ningún módulo salvo `decide.py`, que no tiene SQL propio."""
    WRITE_API = {"decide_gate", "write_snapshot", "set_status", "open_gate", "create_task", "set_worktree", "init_db",
                 "connect", "start_run", "finish_run", "set_run_pid", "ensure_task", "decide", "_register", "freeze", "decide_gate"}
    OPENERS = {"open_checkpointer", "init_db", "connect", "_write_conn"}
    WRITER = "decide.py"
    OPENER_MODULES = {"decide.py", "readonly.py"}
    WRITE_SQL = re.compile(r"(INSERT|UPDATE|DELETE|CREATE|DROP|ALTER)")

    @staticmethod
    def _name(call: ast.Call) -> tuple[str, str]:
        fn = call.func
        if isinstance(fn, ast.Attribute):
            return fn.attr, getattr(fn.value, "id", "")
        return getattr(fn, "id", ""), ""

    def test_only_decide_writes_and_only_the_read_and_write_openers_open_connections(self):
        for path in sorted(TUI_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name, receiver = self._name(node)
                    if path.name != self.WRITER and name in self.WRITE_API and not (name == "connect" and receiver == "sqlite3"):
                        self.fail(f"{path.name}:{node.lineno} llama a {name}")
                    if path.name not in self.OPENER_MODULES and name in self.OPENERS and not (name == "connect" and receiver == "sqlite3"):
                        self.fail(f"{path.name}:{node.lineno} abre una conexión: {name}")
                    if path.name not in self.OPENER_MODULES and name == "connect" and receiver == "sqlite3":
                        self.fail(f"{path.name}:{node.lineno} abre una conexión sqlite3")
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and path.name != self.WRITER:
                    self.assertIsNone(self.WRITE_SQL.search(node.value.upper()), f"{path.name}:{node.lineno} contiene SQL de escritura")


if __name__ == "__main__":
    unittest.main()
