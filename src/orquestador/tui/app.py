"""TUI (10a/10b): tareas, backlog (filtro/carril/editar status), costos, worktrees y «qué hacer ahora».

La base llega con `readonly.open_readonly`. Decidir gates: `decide.py`. Cambiar status del backlog: `backlog.write_item_status`
(solo el TOML, no la base).
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Callable

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Static, TabbedContent, TabPane

from ..db import tasks as T
from ..errors import OrchestratorError
from . import backlog, data, render
from .decide import DecideContext, DecideScreen, real_console, run_present


class TaskDetailScreen(Screen):
    BINDINGS = [("escape", "app.pop_screen", "Volver"), ("a", "decide('approve')", "Aprobar gate"),
                ("r", "decide('reject')", "Rechazar gate")]

    def __init__(self, conn: sqlite3.Connection, task_id: str, logs_root: Path) -> None:
        super().__init__()
        self.conn, self.logs_root = conn, logs_root
        self.task_id = task_id
        self.detail = data.task_detail(conn, task_id, logs_root)

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent():
            with TabPane("Evidencia", id="evidence"):
                with VerticalScroll():
                    yield Static(render.detail_header(self.detail), markup=False)
                    for gv in self.detail.gates:
                        yield Static(render.gate_block(gv), markup=False)
                    if not self.detail.gates:
                        yield Static(Text("(la tarea no tiene gates)"), markup=False)
            with TabPane("Diff", id="diff"):
                with VerticalScroll():
                    last = self.detail.gates[-1] if self.detail.gates else None
                    text = data.diff_section(last.snapshot["text"]) if last and last.snapshot["text"] else None
                    yield Static(render.diff_text(text), markup=False)
            with TabPane("Logs", id="logs"):
                yield DataTable(id="log_table", cursor_type="row")
                yield VerticalScroll(Static(Text("(selecciona un log)"), markup=False, id="log_body"))
            with TabPane("Runs", id="runs"):
                with VerticalScroll():
                    yield Static(render.runs_text(self.detail), markup=False)
        yield Footer()

    def action_decide(self, action: str) -> None:
        self.app.request_decision(self.task_id, action)

    def on_mount(self) -> None:
        table = self.query_one("#log_table", DataTable)
        table.add_columns("ruta")
        for p in self.detail.logs:
            table.add_row(str(p), key=str(p))

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.data_table.id != "log_table" or event.row_key is None:
            return
        body = self.query_one("#log_body", Static)
        try:
            text = data.tail(Path(str(event.row_key.value)), self.logs_root)
            body.update(Text(text or "(log vacío)"))
        except (OrchestratorError, OSError) as e:
            body.update(Text(f"no se pudo leer el log: {type(e).__name__}: {data.printable(e)}"))


class OrchestratorTui(App):
    TITLE = "Orquestador"
    BINDINGS = [("1", "tab('tasks')", "Tareas"), ("2", "tab('backlog')", "Backlog"), ("3", "tab('costs')", "Costos"),
                ("4", "tab('worktrees')", "Worktrees"), ("f", "backlog_filter", "Filtro"),
                ("g", "backlog_group", "Carril"), ("s", "backlog_status", "Status"),
                ("r", "reload", "Recargar"), ("q", "quit", "Salir")]

    def __init__(self, conn: sqlite3.Connection, logs_root: Path, rm=None, today=date.today, *,
                 decide_ctx: DecideContext | None = None, console_check: Callable[[App], bool] = real_console,
                 backlog_path: Path | None = None) -> None:
        super().__init__()
        self.conn, self.logs_root, self.rm, self.today = conn, logs_root, rm, today
        self.backlog_path = backlog_path if backlog_path is not None else backlog.default_path()
        self.decide_ctx = decide_ctx
        self.console_check = console_check
        self._dctx = None if decide_ctx is None else replace(decide_ctx, console_ok=lambda: self.console_check(self))
        self._bl_filter = "todos"
        self._bl_group = False
        self._bl_items: list[backlog.BacklogItem] = []

    def decisions_enabled(self) -> bool:
        return self._dctx is not None and self.console_check(self)

    def _mode_text(self) -> str:
        return ("Decisiones: HABILITADAS (consola real): «a»/«r» en el detalle. Backlog: f/g/s."
                if self.decisions_enabled() else
                "SOLO LECTURA de gates (sin consola real). Backlog: f=filtro g=carril s=status.")

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static(self._mode_text(), id="mode", markup=False)
        yield Static(id="next_actions", markup=False)
        with TabbedContent(id="main"):
            with TabPane("Tareas", id="tasks"):
                yield DataTable(id="task_table", cursor_type="row")
            with TabPane("Backlog", id="backlog"):
                yield Static(id="backlog_summary", markup=False)
                yield DataTable(id="backlog_table", cursor_type="row")
            with TabPane("Costos", id="costs"):
                with VerticalScroll():
                    yield Static(id="costs_body", markup=False)
            with TabPane("Worktrees", id="worktrees"):
                with VerticalScroll():
                    yield Static(id="wt_body", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self.query_one("#task_table", DataTable).add_columns("id", "repo", "modo", "estado", "costo USD", "título")
        self.query_one("#backlog_table", DataTable).add_columns("id", "estado", "carril", "título", "detalle")
        self.action_reload()

    def request_decision(self, task_id: str, action: str) -> None:
        if not self.decisions_enabled():
            self.notify("Solo lectura: no hay consola real.", severity="warning")
            return
        self._present_worker(task_id, action)

    @work(thread=True, exclusive=True, group="present")
    def _present_worker(self, task_id: str, action: str) -> None:
        try:
            pres = run_present(self._dctx, task_id)
        except Exception as e:  # noqa: BLE001
            self.call_from_thread(self.notify, f"No se pudo presentar el gate: {type(e).__name__}: {data.printable(e)}",
                                  severity="error")
            return
        if pres.decided:
            self.call_from_thread(self.notify, f"{task_id} no tiene un gate pendiente.", severity="warning")
            return
        self.call_from_thread(self.push_screen, DecideScreen(self._dctx, pres, action), self._after_decision)

    def _after_decision(self, text: str | None) -> None:
        if text:
            self.notify(text, title="Decisión registrada", timeout=30)
            self.action_reload()

    def _pending_gates(self) -> list[tuple[str, str]]:
        out = []
        for t in T.list_tasks(self.conn, "waiting_gate"):
            g = T.latest_gate(self.conn, t.id)
            if g and g[3] == "pending":
                out.append((t.id, g[1]))
        return out

    def _fill_backlog_table(self) -> None:
        items = backlog.filtered(self._bl_items, self._bl_filter)
        bt = self.query_one("#backlog_table", DataTable)
        bt.clear()
        if self._bl_group:
            for lane, group in backlog.by_lane(items):
                bt.add_row(f"— {backlog.LANE_LABEL[lane]} —", "", "", "", "", key=f"__lane_{lane}")
                for it in group:
                    bt.add_row(it.id, backlog.status_text(it.status), backlog.LANE_LABEL[it.lane],
                               it.title, it.detail, key=it.id)
        else:
            for it in items:
                bt.add_row(it.id, backlog.status_text(it.status), backlog.LANE_LABEL[it.lane],
                           it.title, it.detail, key=it.id)
        summary = render.backlog_summary(self._bl_items, backlog.counts(self._bl_items),
                                         status_filter=self._bl_filter, group_by_lane=self._bl_group)
        self.query_one("#backlog_summary", Static).update(summary)

    def action_reload(self) -> None:
        table = self.query_one("#task_table", DataTable)
        table.clear()
        rows = data.task_rows(self.conn)
        for r in rows:
            table.add_row(r.id, r.repo, r.mode, backlog.status_text(r.status, task=True), f"{r.cost_usd:.4f}",
                          data.printable(r.title), key=r.id)
        self.query_one("#next_actions", Static).update(render.next_actions_text(rows, self._pending_gates()))
        try:
            self._bl_items = backlog.load(self.backlog_path)
            self._fill_backlog_table()
        except OrchestratorError as e:
            self._bl_items = []
            self._fill_backlog_table()
            self.query_one("#backlog_summary", Static).update(Text(f"ERROR backlog: {data.printable(e)}\n", style="bold red"))
        total, per_task = data.costs_on(self.conn, self.today())
        titles = {r.id: r.title for r in rows}
        self.query_one("#costs_body", Static).update(render.costs_text(total, per_task, titles))
        self.query_one("#wt_body", Static).update(
            render.worktrees_text(data.worktrees(self.rm) if self.rm is not None else {"-": "(sin RepoManager)"}))

    def action_tab(self, name: str) -> None:
        self.query_one("#main", TabbedContent).active = name

    def action_backlog_filter(self) -> None:
        self._bl_filter = backlog.next_filter(self._bl_filter)
        self._fill_backlog_table()
        self.notify(f"Filtro backlog: {self._bl_filter}")

    def action_backlog_group(self) -> None:
        self._bl_group = not self._bl_group
        self._fill_backlog_table()
        self.notify("Vista por carril" if self._bl_group else "Vista plana")

    def action_backlog_status(self) -> None:
        if self.query_one("#main", TabbedContent).active != "backlog":
            self.notify("Ve a Backlog (2) y selecciona un ítem", severity="warning")
            return
        table = self.query_one("#backlog_table", DataTable)
        if table.cursor_row is None or table.row_count == 0:
            self.notify("Selecciona un ítem del backlog", severity="warning")
            return
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
        iid = str(key.value) if key is not None else ""
        if not iid or iid.startswith("__lane_"):
            self.notify("Selecciona un ítem (no un encabezado de carril)", severity="warning")
            return
        cur = next((i for i in self._bl_items if i.id == iid), None)
        if cur is None:
            self.notify(f"Ítem {iid} no encontrado", severity="error")
            return
        nxt = backlog.next_status(cur.status)
        try:
            backlog.write_item_status(self.backlog_path, iid, nxt)
        except OrchestratorError as e:
            self.notify(str(e), severity="error")
            return
        self.action_reload()
        self.notify(f"{iid}: {cur.status} → {nxt}")

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.data_table.id == "task_table" and event.row_key is not None:
            self.push_screen(TaskDetailScreen(self.conn, str(event.row_key.value), self.logs_root))
