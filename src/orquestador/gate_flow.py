"""Flujo de decisión de UN gate, compartido por la CLI (`gate show|approve|reject`) y la TUI (10a.2):
presentar → congelar el snapshot → decidir. Lo que se muestra es lo que se congela, y la decisión la toma `gates_api.decide`
(una sola transacción, `db/tasks.decide_gate`).

Este módulo NO abre conexiones: las reciben de quien lo llama (la CLI con `init_db` y `open_checkpointer`; la TUI desde
`tui/decide.py`, la única que abre conexiones de escritura, por operación).
"""
from __future__ import annotations

from dataclasses import dataclass

from .gate_snapshot import write_snapshot
from .gates_api import decide, render_decided, render_gate, resume_hint, show_gate
from .release_flow import ReleaseFlow

DECISION = {"approve": "approved", "reject": "rejected"}


@dataclass(frozen=True)
class Presentation:
    """Lo que la persona ve de un gate en un instante: `text` es EXACTAMENTE lo que se congela y lo que muestra `gate show`."""
    task_id: str
    info: dict
    text: str

    @property
    def decided(self) -> bool:
        return bool(self.info.get("decided"))


def release_steps(conn, rm):
    """Los pasos REALES de publicación (9.6), con el mismo journal que cablea `build_production` con `run --real`. Así, el texto del
    GATE-RELEASE que ve el operador es el de la publicación que de verdad se ejecutará."""
    from .graph.production import worktree_of_task
    from .journal import NodeJournal, make_git_probe
    from .release_service import ReleaseService
    return ReleaseService(conn, rm, journal=NodeJournal(conn, make_git_probe(rm.guard, worktree_of_task(conn))))


def context(conn, rm):
    """(flujo de publicación, constructor de evidencia) para presentar gates. `rm` puede ser None (p. ej. gates sin GATE-RELEASE):
    entonces no hay pasos de publicación y el texto del GATE-RELEASE lo dice (fail-closed)."""
    from .evidence import make_evidence_builder
    steps = release_steps(conn, rm) if rm is not None else None
    flow = ReleaseFlow(conn, rm, steps)
    guard = rm.guard if rm is not None else None
    return flow, make_evidence_builder(conn, guard, flow.draft_for_gate, publishes=flow.steps is not None)


async def present(saver, conn, task_id: str, flow: ReleaseFlow, evidence) -> Presentation:
    """Gate pendiente: evidencia EN VIVO y texto de `gate show`. Gate ya decidido: decisión y snapshot inmutable."""
    info = await show_gate(saver, conn, task_id, evidence, flow.draft_for_gate)
    text = render_decided(info) if info.get("decided") else render_gate(info)
    return Presentation(task_id, info, text)


def freeze(conn, logs_dir, pres: Presentation) -> dict:
    """Congela el texto PRESENTADO (no-op si el gate ya tiene snapshot). Debe llamarse antes de decidir."""
    return write_snapshot(conn, logs_dir, pres.task_id, pres.info["gate_id"], pres.info["gate"], pres.text)


async def decide_gate(saver, conn, task_id: str, action: str, *, typed: str | None, release_draft, tty_ok: bool, user: str,
                      fingerprint, chat: bool = False) -> dict:
    """approve|reject. Las comprobaciones (TTY, prefijo del hash vivo, release_hash, huella de GATE-CIERRE, transacción) son las de
    `gates_api.decide`. `fingerprint` es OBLIGATORIO: ninguna ruta de producción decide GATE-CIERRE sin comprobar la huella (10a.3)."""
    return await decide(saver, conn, task_id, DECISION[action], tty_ok=tty_ok, user=user, typed_prefix=typed,
                        release_draft=release_draft, fingerprint=fingerprint, chat=chat)


def outcome(action: str, task_id: str) -> str:
    """Texto final tras registrar la decisión: qué hacer para que el grafo avance (la decisión SOLO se registra)."""
    return resume_hint(DECISION[action], task_id)
