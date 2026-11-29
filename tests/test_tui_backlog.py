"""10b: pestaña Backlog de la TUI (docs/backlog.toml, estados con color, solo lectura)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orquestador.errors import OrchestratorError
from orquestador.tui import backlog, render
from orquestador.tui.app import OrchestratorTui
from tests.test_tui_readonly import Base, DAY


SAMPLE = """
[[items]]
id = "a1"
title = "Hecho uno"
detail = "d"
status = "hecho"
lane = "autonomia"

[[items]]
id = "b1"
title = "Espera"
detail = "persona"
status = "espera_persona"
lane = "persona"

[[items]]
id = "c1"
title = "Pendiente"
detail = "x"
status = "pendiente"
lane = "deuda"
"""


class BacklogLoadTests(unittest.TestCase):
    def test_loads_sorts_and_colors_status(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "backlog.toml"
            p.write_text(SAMPLE, encoding="utf-8")
            items = backlog.load(p)
            self.assertEqual([i.id for i in items], ["a1", "b1", "c1"])  # hecho → espera → pendiente
            self.assertEqual(backlog.counts(items)["hecho"], 1)
            self.assertEqual(backlog.status_text("hecho").plain, "HECHO")
            self.assertEqual(backlog.status_text("hecho").style, "bold green")
            self.assertEqual(backlog.status_text("waiting_gate", task=True).style, "bold yellow")

    def test_missing_file_is_empty(self):
        self.assertEqual(backlog.load(Path("/no/existe/backlog.toml")), [])

    def test_unknown_status_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.toml"
            p.write_text('[[items]]\nid="x"\ntitle="t"\nstatus="raro"\nlane="deuda"\n', encoding="utf-8")
            with self.assertRaises(OrchestratorError) as c:
                backlog.load(p)
            self.assertIn("status desconocido", str(c.exception))

    def test_summary_lists_counts_with_labels(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "backlog.toml"
            p.write_text(SAMPLE, encoding="utf-8")
            items = backlog.load(p)
            plain = render.backlog_summary(items, backlog.counts(items)).plain
            self.assertIn("3 ítems", plain)
            self.assertIn("HECHO", plain)
            self.assertIn("ESPERA PERSONA", plain)


class BacklogEditTests(unittest.TestCase):
    def test_set_status_cycles_in_toml(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "backlog.toml"
            p.write_text(SAMPLE, encoding="utf-8")
            it = backlog.write_item_status(p, "b1", "hecho")
            self.assertEqual(it.status, "hecho")
            self.assertEqual(next(i.status for i in backlog.load(p) if i.id == "b1"), "hecho")
            self.assertIn('status = "hecho"', p.read_text(encoding="utf-8"))

    def test_filter_and_next_status(self):
        self.assertEqual(backlog.next_status("hecho"), "en_curso")
        self.assertEqual(backlog.next_filter("todos"), "hecho")
        items = [backlog.BacklogItem("1", "t", "", "hecho", "deuda"),
                 backlog.BacklogItem("2", "t", "", "pendiente", "deuda")]
        self.assertEqual(len(backlog.filtered(items, "hecho")), 1)


class BacklogScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_backlog_tab_shows_colored_rows_and_next_actions(self):
        with Base() as b, tempfile.TemporaryDirectory() as d:
            p = Path(d) / "backlog.toml"
            p.write_text(SAMPLE, encoding="utf-8")
            conn = b.ro()
            app = OrchestratorTui(conn, b.logs, rm=None, today=lambda: DAY, backlog_path=p)
            async with app.run_test() as pilot:
                self.assertEqual(app.query_one("#backlog_table").row_count, 3)
                summary = str(app.query_one("#backlog_summary").render())
                self.assertIn("ítems", summary)
                self.assertIn("HECHO", summary)
                next_txt = str(app.query_one("#next_actions").render())
                self.assertIn("Ahora:", next_txt)
                app.action_backlog_filter()
                await pilot.pause()
                self.assertEqual(app._bl_filter, "hecho")
                app.action_backlog_group()
                await pilot.pause()
                self.assertTrue(app._bl_group)
                self.assertEqual(app.query_one("#task_table").row_count, 3)
            conn.close()


if __name__ == "__main__":
    unittest.main()
