"""Decidir gates desde la TUI (10a.2). Es el ÚNICO módulo de la TUI que abre conexiones de escritura, y lo hace por operación:
`run_present` (presentar: lee checkpoint y evidencia en vivo) y `run_decide` (congelar lo presentado y decidir). Ambos usan `gate_flow`,
la misma lógica que la CLI, y la decisión es `gates_api.decide` (una transacción, `db/tasks.decide_gate`).

Defensas reales: la consola real (al arrancar y al decidir), el hash vivo que `decide` compara dentro de la transacción, y la
transacción misma. El freno del pegado en el campo (`BrakeInput`) es de uso, NO una garantía: en Windows el pegado puede llegar
como teclas (ver docs/modelo-amenaza.md § 1.7).
"""
from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from textual import events, on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static

from ..errors import GateError
from ..gate_flow import Presentation, context, decide_gate, freeze, outcome, present
from ..gate_fingerprint import fingerprint_fn
from ..gates_api import HASH_PREFIX_LEN
from ..persistence import open_checkpointer
from ..tty import stdin_is_real_console

REJECT_WORD = "RECHAZAR"              # 8 caracteres, igual que el prefijo: el mismo campo sirve para las dos decisiones


@dataclass(frozen=True)
class DecideContext:
    db_path: Path
    checkpoints_path: Path
    logs_dir: Path
    rm: object | None
    console_ok: Callable[[], bool]    # consola real: se evalúa al arrancar y al decidir
    user: str


def real_console(app) -> bool:
    """Consola real: stdin es una consola de verdad (`tty.stdin_is_real_console`) y la app NO corre headless ni en la web."""
    return stdin_is_real_console() and not app.is_headless and not app.is_web


def _write_conn(db_path: Path | str) -> sqlite3.Connection:
    """Conexión de ESCRITURA, por operación. `decide_gate` fija su propio busy_timeout dentro de la transacción."""
    conn = sqlite3.connect(db_path, timeout=10)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def expected_prefix(pres: Presentation) -> str | None:
    """Los 8 caracteres que hay que teclear para aprobar: del release_hash en GATE-RELEASE, del plan_hash en el resto. None si no hay."""
    info = pres.info
    h = info.get("release_hash") if info.get("gate") == "GATE-RELEASE" else info.get("plan_hash")
    return h[:HASH_PREFIX_LEN] if h else None


def confirmation_lines(pres: Presentation, action: str) -> list[str]:
    """Lo que la persona confirma. En GATE-RELEASE, el hash completo, el destino, las ramas y que NO es merge."""
    info = pres.info
    gate, task = info["gate"], pres.task_id
    if action == "reject":
        return [f"RECHAZAR {gate} de {task}.", "Registra la decisión; la tarea no avanza sola (ver el siguiente paso al confirmar)."]
    if gate == "GATE-RELEASE":
        d = info["release_draft"]
        return [f"APROBAR {gate} de {task}.", f"release_hash completo: {info['release_hash']}", f"destino (slug): {d.slug}",
                f"rama base: {d.base_branch}", f"rama: {d.branch}",
                "Aprobar PUBLICA EN DEV (commit + push fast-forward, sin PR, sin force; ADR 0034)."]
    return [f"APROBAR {gate} de {task}.", f"plan_hash completo: {info['plan_hash']}",
            "Registra la decisión; la tarea no avanza sola (ver el siguiente paso al confirmar)."]


def run_present(ctx: DecideContext, task_id: str) -> Presentation:
    """Presenta el gate pendiente con su evidencia en vivo. Abre y cierra sus conexiones; lo llama un worker de la TUI."""
    async def go() -> Presentation:
        conn = _write_conn(ctx.db_path)
        try:
            async with open_checkpointer(ctx.checkpoints_path) as saver:
                flow, evidence = context(conn, ctx.rm)
                return await present(saver, conn, task_id, flow, evidence)
        finally:
            conn.close()
    return asyncio.run(go())


def run_decide(ctx: DecideContext, pres: Presentation, action: str, typed: str | None) -> str:
    """Congela lo PRESENTADO y decide, en ese orden (como la CLI). Sin consola real no se congela ni se decide nada.
    Devuelve el texto del siguiente paso (`resume_hint`)."""
    async def go() -> str:
        if not ctx.console_ok():
            raise GateError("Las decisiones de gate exigen una terminal interactiva (TTY): la TUI está en solo lectura")
        conn = _write_conn(ctx.db_path)
        try:
            async with open_checkpointer(ctx.checkpoints_path) as saver:
                flow, _ = context(conn, ctx.rm)
                freeze(conn, ctx.logs_dir, pres)
                await decide_gate(saver, conn, pres.task_id, action, typed=typed, release_draft=flow.draft_for_gate,
                                  tty_ok=ctx.console_ok(), user=ctx.user, fingerprint=fingerprint_fn(conn, ctx.rm))
            return outcome(action, pres.task_id)
        finally:
            conn.close()
    return asyncio.run(go())


class BrakeInput(Input):
    """Campo de la decisión que IGNORA el pegado. Freno de uso, no garantía: si el pegado llega como teclas, este freno no lo para."""

    def _on_paste(self, event: events.Paste) -> None:
        event.prevent_default()        # impide el manejador de la clase base (Input._on_paste inserta el texto)
        event.stop()


class DecideScreen(ModalScreen[str | None]):
    """Pide el prefijo (o RECHAZAR), muestra la confirmación y decide en un worker. Esc cancela en cualquier paso antes de decidir."""

    BINDINGS = [Binding("escape", "cancel", "Cancelar")]

    def __init__(self, ctx: DecideContext, pres: Presentation, action: str) -> None:
        super().__init__()
        self.ctx, self.pres, self.action = ctx, pres, action
        self.expected = expected_prefix(pres) if action == "approve" else REJECT_WORD
        self.typed: str | None = None
        self.stage = "input"                       # input -> confirm -> running -> (cierra con dismiss) | failed

    def compose(self) -> ComposeResult:
        verb = "aprobar" if self.action == "approve" else "rechazar"
        if self.action == "approve":
            prompt = (f"Teclea los primeros {HASH_PREFIX_LEN} caracteres del "
                      f"{'release_hash' if self.pres.info['gate'] == 'GATE-RELEASE' else 'plan_hash'} y pulsa Enter.")
        else:
            prompt = f"Escribe {REJECT_WORD} y pulsa Enter para {verb}."
        with Vertical(id="decide_box"):
            yield Static(f"{verb.capitalize()} {self.pres.info['gate']} de {self.pres.task_id}", id="title")
            yield Static(prompt, id="prompt")
            yield BrakeInput(max_length=HASH_PREFIX_LEN, id="typed")
            yield Static("", id="msg", markup=False)
            yield Static("", id="confirm_text", markup=False)
            with Horizontal(id="buttons"):
                yield Button("Confirmar", id="confirm", variant="success")
                yield Button("Cancelar", id="cancel")

    def on_mount(self) -> None:
        self.query_one("#confirm", Button).display = False
        self.query_one("#typed", Input).focus()

    def _msg(self, text: str) -> None:
        self.query_one("#msg", Static).update(text)

    @on(Input.Submitted, "#typed")
    def _submitted(self, event: Input.Submitted) -> None:
        if self.stage != "input":
            return
        typed = event.value.strip()
        if self.action == "approve":
            if self.expected is None:
                self._msg("No hay hash para aprobar: no se puede aprobar este gate.")
                return
            if typed != self.expected:
                self._msg(f"El prefijo no coincide con el hash vivo ({HASH_PREFIX_LEN} caracteres). No se decidió nada.")
                self.query_one("#typed", Input).value = ""
                return
        elif typed != REJECT_WORD:
            self._msg(f"Escribe {REJECT_WORD} exactamente para rechazar. No se decidió nada.")
            self.query_one("#typed", Input).value = ""
            return
        self.typed = typed
        self.stage = "confirm"
        self.query_one("#typed", Input).disabled = True
        self.query_one("#confirm_text", Static).update("\n".join(confirmation_lines(self.pres, self.action)))
        self.query_one("#confirm", Button).display = True
        self.query_one("#confirm", Button).focus()
        self._msg("Confirma con Enter (o Esc para cancelar). Hasta confirmar no se registra nada.")

    @on(Button.Pressed, "#confirm")
    def _confirm(self) -> None:
        if self.stage != "confirm":
            return
        self.stage = "running"
        self.query_one("#confirm", Button).disabled = True
        self.query_one("#cancel", Button).disabled = True
        self._msg("Decidiendo: congelando la evidencia y registrando la decisión…")
        self._decide()

    @on(Button.Pressed, "#cancel")
    def _cancel_button(self) -> None:
        self.action_cancel()

    def action_cancel(self) -> None:
        if self.stage == "running":
            return                                  # no se interrumpe una decisión en curso
        self.dismiss(None)

    @work(thread=True, exclusive=True, group="decide")
    def _decide(self) -> None:
        try:
            text = run_decide(self.ctx, self.pres, self.action, self.typed)
        except Exception as e:  # noqa: BLE001 - se muestra el motivo; la transacción no dejó nada a medias
            self.app.call_from_thread(self._failed, f"{type(e).__name__}: {e}")
            return
        self.app.call_from_thread(self.dismiss, text)

    def _failed(self, message: str) -> None:
        self.stage = "failed"
        self.query_one("#confirm", Button).display = False
        self.query_one("#cancel", Button).disabled = False
        self._msg(f"NO se registró la decisión: {message}")
