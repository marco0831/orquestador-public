"""10a.2: decidir gates desde la TUI. Base y checkpoints TEMPORALES (un `kit`), nunca la base real.

Cubre el flujo (presentar → congelar → decidir) con el mismo `gates_api.decide` que la CLI, la pantalla de decisión (prefijo o RECHAZAR,
confirmación, Esc), el freno del pegado, la consola real (al arrancar y al decidir) y el texto de confirmación de GATE-RELEASE.

Mutaciones (a–g) en scripts/mutants/tui_10a2.py, ejecutadas con scripts/mutate.py.
"""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from textual import events
from textual.widgets import Button, Input

from orquestador.db import tasks as T
from orquestador.errors import GateError
from orquestador.gate_snapshot import read_snapshot
from orquestador.gate_flow import Presentation
from orquestador.tui import app as tui_app
from orquestador.tui import decide
from orquestador.tui.app import OrchestratorTui, TaskDetailScreen
from orquestador.tui.decide import DecideContext, DecideScreen, confirmation_lines, expected_prefix, run_decide, run_present
from orquestador.tui.readonly import open_readonly
from tests.graphkit import kit


async def build_pending(d: Path) -> None:
    """Una tarea `t1` esperando GATE-PLAN, con su base (`d.sqlite`) y sus checkpoints (`ck.sqlite`) en `d`."""
    async with kit(workdir=d) as k:
        T.create_task(k.conn, "t1", "metria", "tarea de prueba")
        await k.sched.run_until_idle()


def _ctx(d: Path, console_ok=lambda: True) -> DecideContext:
    return DecideContext(d / "d.sqlite", d / "ck.sqlite", d / "logs", None, console_ok, "tester")


def _gate(d: Path) -> tuple[str, str | None]:
    c = sqlite3.connect(d / "d.sqlite")
    try:
        return c.execute("SELECT status, decided_by FROM gates WHERE task_id='t1' ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        c.close()


def _snapshot_text(d: Path) -> str | None:
    c = sqlite3.connect(d / "d.sqlite")
    try:
        gid = c.execute("SELECT id FROM gates WHERE task_id='t1' ORDER BY id DESC LIMIT 1").fetchone()[0]
        s = read_snapshot(c, gid)
        return s["text"] if s["status"] == "OK" else None
    finally:
        c.close()


def _snapshot_rows(d: Path) -> int:
    c = sqlite3.connect(d / "d.sqlite")
    try:
        return c.execute("SELECT COUNT(*) FROM gate_evidence").fetchone()[0]
    finally:
        c.close()


class DecideFlowTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        asyncio.run(build_pending(self.d))
        self.ctx = _ctx(self.d)

    def tearDown(self):
        self._tmp.cleanup()

    def test_presenting_freezing_and_deciding_records_the_approval_with_the_snapshot_of_what_was_shown(self):
        pres = run_present(self.ctx, "t1")
        self.assertFalse(pres.decided)
        msg = run_decide(self.ctx, pres, "approve", expected_prefix(pres))
        self.assertIn("orq run --real --tasks t1", msg)                  # la decisión NO avanza sola: se dice cómo seguir
        self.assertEqual(_gate(self.d), ("approved", "tester"))
        self.assertEqual(_snapshot_text(self.d), pres.text)               # lo que se congela es lo que se presentó

    def test_a_wrong_prefix_is_refused_nothing_is_recorded_but_the_shown_text_is_frozen(self):
        """Mutación a: congelar DESPUÉS de decidir deja sin snapshot una decisión rechazada; aquí el snapshot debe existir igualmente."""
        pres = run_present(self.ctx, "t1")
        with self.assertRaises(GateError):
            run_decide(self.ctx, pres, "approve", "00000000")
        self.assertEqual(_gate(self.d), ("pending", None))
        self.assertEqual(_snapshot_text(self.d), pres.text)

    def test_without_a_real_console_nothing_is_frozen_and_nothing_is_recorded(self):
        """Mutación c: sin consola real no se congela ni se decide nada (antes de tocar la base)."""
        pres = run_present(self.ctx, "t1")
        no_console = _ctx(self.d, console_ok=lambda: False)
        with self.assertRaises(GateError):
            run_decide(no_console, pres, "approve", expected_prefix(pres))
        self.assertEqual(_gate(self.d), ("pending", None))
        self.assertEqual(_snapshot_rows(self.d), 0)

    def test_reject_is_recorded_with_the_exact_word_and_needs_no_prefix(self):
        pres = run_present(self.ctx, "t1")
        run_decide(self.ctx, pres, "reject", "RECHAZAR")
        self.assertEqual(_gate(self.d), ("rejected", "tester"))

    def test_the_gate_release_confirmation_shows_the_full_hash_slug_branches_and_that_it_is_not_a_merge(self):
        draft = SimpleNamespace(slug="acme-org/involve-ng-staffpanel", base_branch="dev", branch="orq/exp-v1f")
        pres = Presentation("T-1", {"gate": "GATE-RELEASE", "release_hash": "ab" * 32, "release_draft": draft}, "texto")
        self.assertEqual(expected_prefix(pres), "abababab")
        text = "\n".join(confirmation_lines(pres, "approve"))
        for piece in ("ab" * 32, "acme-org/involve-ng-staffpanel", "dev", "orq/exp-v1f", "PUBLICA EN DEV", "sin PR"):
            self.assertIn(piece, text)


class LiveRecomputeTests(unittest.TestCase):
    """Mutación (d) del GATE-PLAN: decidir SIN recalcular el hash/evidencia en vivo. Lo presentado puede estar viejo: al decidir se vuelve a leer."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        asyncio.run(build_pending(self.d))
        self.ctx = _ctx(self.d)

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_prefix_typed_from_a_stale_presentation_is_refused_against_the_live_hash(self):
        pres = run_present(self.ctx, "t1")
        stale = replace(pres, info={**pres.info, "plan_hash": "ff" * 32})          # la pantalla se armó con un hash que ya no es el vivo
        self.assertEqual(expected_prefix(stale), "ffffffff")
        with self.assertRaises(GateError) as c:
            run_decide(self.ctx, stale, "approve", expected_prefix(stale))
        self.assertIn("Hash incorrecto", str(c.exception))
        self.assertEqual(_gate(self.d), ("pending", None))

    def test_a_plan_that_changed_after_the_gate_was_presented_is_refused_even_with_the_right_prefix(self):
        pres = run_present(self.ctx, "t1")
        c = sqlite3.connect(self.d / "d.sqlite")
        c.execute("UPDATE gates SET plan_hash = ? WHERE task_id='t1'", ("00" * 32,))      # el hash del gate ya no es el del checkpoint
        c.commit()
        c.close()
        with self.assertRaises(GateError) as e:
            run_decide(self.ctx, pres, "approve", expected_prefix(pres))
        self.assertIn("El plan cambió", str(e.exception))
        self.assertEqual(_gate(self.d), ("pending", None))


class OnlyGatesApiDecideTests(unittest.TestCase):
    """Mutación (f) del GATE-PLAN: la TUI y `gate_flow` deciden SOLO por `gates_api.decide`; ninguna llama a `decide_gate` de la base."""
    FILES = sorted((Path(__file__).resolve().parents[1] / "src" / "orquestador" / "tui").glob("*.py")) +         [Path(__file__).resolve().parents[1] / "src" / "orquestador" / "gate_flow.py"]

    def test_no_module_of_the_tui_or_gate_flow_writes_the_decision_directly(self):
        import ast
        for path in self.FILES:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, {"decide_gate", "set_status"}, f"{path.name}:{node.lineno} decide fuera de gates_api.decide")
                if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("db.tasks"):
                    self.assertFalse({a.name for a in node.names} & {"decide_gate", "set_status"}, f"{path.name}:{node.lineno} importa la escritura")

    def test_gate_flow_decide_gate_calls_gates_api_decide(self):
        import ast
        tree = ast.parse((Path(__file__).resolve().parents[1] / "src" / "orquestador" / "gate_flow.py").read_text(encoding="utf-8"))
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "decide_gate")
        calls = {n.func.id for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertIn("decide", calls)
        imported = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "gates_api"]
        self.assertTrue(any(a.name == "decide" for n in imported for a in n.names))


class DecideScreenTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        await build_pending(self.d)
        self.conn = open_readonly(self.d / "d.sqlite")

    async def asyncTearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def _app(self, console=lambda app: True, ctx=None):
        return OrchestratorTui(self.conn, self.d / "logs", None, decide_ctx=ctx or _ctx(self.d), console_check=console)

    async def _open_decision(self, app, pilot, key):
        app.push_screen(TaskDetailScreen(self.conn, "t1", self.d / "logs"))
        await pilot.pause()
        await pilot.press(key)
        await app.workers.wait_for_complete()
        await pilot.pause()
        return app.screen

    async def test_without_a_real_console_the_app_stays_read_only_and_says_so(self):
        app = self._app(console=lambda app: False)
        async with app.run_test() as pilot:
            self.assertIn("SOLO LECTURA", str(app.query_one("#mode").render()))
            screen = await self._open_decision(app, pilot, "a")
            self.assertNotIsInstance(screen, DecideScreen)
        self.assertEqual(_gate(self.d), ("pending", None))

    async def test_a_wrong_prefix_does_not_reach_the_confirmation(self):
        """Mutación d: el prefijo se valida en la pantalla antes de pedir confirmación."""
        app = self._app()
        async with app.run_test() as pilot:
            screen = await self._open_decision(app, pilot, "a")
            self.assertIsInstance(screen, DecideScreen)
            await pilot.press(*"00000000")
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(screen.stage, "input")
            self.assertFalse(screen.query_one("#confirm", Button).display)
        self.assertEqual(_gate(self.d), ("pending", None))

    async def test_a_valid_prefix_only_asks_for_confirmation_and_nothing_is_recorded_yet(self):
        """Mutación b: sin el paso de confirmación, el prefijo correcto decide de inmediato."""
        app = self._app()
        async with app.run_test() as pilot:
            screen = await self._open_decision(app, pilot, "a")
            await pilot.press(*screen.expected)
            await pilot.press("enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(screen.stage, "confirm")
            self.assertEqual(_gate(self.d), ("pending", None))

    async def test_confirming_records_the_approval_and_closes_the_screen(self):
        app = self._app()
        async with app.run_test() as pilot:
            screen = await self._open_decision(app, pilot, "a")
            await pilot.press(*screen.expected)
            await pilot.press("enter")
            await pilot.pause()
            screen.query_one("#confirm", Button).press()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertNotIsInstance(app.screen, DecideScreen)
        self.assertEqual(_gate(self.d), ("approved", "tester"))

    async def test_reject_needs_the_exact_word(self):
        """Mutación e: RECHAZAR se exige exacto antes de la confirmación."""
        app = self._app()
        async with app.run_test() as pilot:
            screen = await self._open_decision(app, pilot, "r")
            await pilot.press(*"RECHAZA")
            await pilot.press("enter")
            await pilot.pause()
            self.assertEqual(screen.stage, "input")
        self.assertEqual(_gate(self.d), ("pending", None))

    async def test_pasted_text_is_ignored_in_the_decision_field(self):
        """Mutación f: el campo de la decisión ignora el pegado (freno de uso, no garantía)."""
        app = self._app()
        async with app.run_test() as pilot:
            screen = await self._open_decision(app, pilot, "a")
            field = screen.query_one("#typed", Input)
            field.post_message(events.Paste("abcdefgh"))
            await pilot.pause()
            self.assertEqual(field.value, "")

    async def test_decisions_are_disabled_in_headless_even_with_a_real_stdin(self):
        """Mutación g: headless nunca cuenta como consola real, aunque stdin lo sea."""
        app = OrchestratorTui(self.conn, self.d / "logs", None, decide_ctx=_ctx(self.d))
        with mock.patch.object(decide, "stdin_is_real_console", lambda: True):
            async with app.run_test() as pilot:
                self.assertFalse(app.decisions_enabled())
                screen = await self._open_decision(app, pilot, "a")
                self.assertNotIsInstance(screen, DecideScreen)


if __name__ == "__main__":
    unittest.main()
