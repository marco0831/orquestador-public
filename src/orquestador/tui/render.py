"""Texto de las vistas de la TUI. Todo se construye como `rich.text.Text` (nunca como markup): el texto de agentes que contiene
`[bold]` o secuencias ANSI se muestra literal. Las cadenas de estado vienen de `gates_api.render_snapshot`, el mismo formato que `gate show`.
"""
from __future__ import annotations

from rich.text import Text

from ..gates_api import render_snapshot
from .data import GateView, TaskDetail, printable

LABEL = {"OK": "VERIFICADO", "ALTERADO": "ALTERADO", "FALTA": "FALTA", "SIN_SNAPSHOT": "SIN SNAPSHOT"}


def gate_block(gv: GateView) -> Text:
    """Un gate con su verificación del snapshot (VERIFICADO / ALTERADO / FALTA / SIN SNAPSHOT) y el texto congelado si está OK."""
    head = f"{gv.gate} #{gv.gate_id} · {gv.status} · pedido {printable(gv.requested_at)}"
    if gv.decided_at:
        head += f" · decidido {printable(gv.decided_at)} por {printable(gv.decided_by)}"
    t = Text(head + "\n", style="bold")
    t.append(f"snapshot: {LABEL.get(gv.snapshot['status'], gv.snapshot['status'])}\n")
    body = "\n".join(printable(ln) for ln in render_snapshot(gv.snapshot, gv.pre_v7))
    t.append(body + "\n")
    return t


def detail_header(detail: TaskDetail) -> Text:
    m = detail.meta
    t = Text(f"Tarea {m.id} · repo {m.repo_short} · modo {m.mode} · estado {m.status}\n", style="bold")
    t.append(f"título: {printable(m.title)}\nrama: {printable(m.branch or '-')} · worktree: {printable(m.worktree_path or '-')}\n")
    t.append(f"costo total: {sum(r.cost_usd for r in detail.runs):.4f} USD · runs: {len(detail.runs)}\n")
    return t


def runs_text(detail: TaskDetail) -> Text:
    if not detail.runs:
        return Text("(sin runs)")
    t = Text()
    for r in detail.runs:
        code = "-" if r.exit_code is None else str(r.exit_code)
        t.append(f"{printable(r.started_at)} {printable(r.agent)} {printable(r.status)} exit {code} {r.cost_usd:.4f} USD\n")
    return t


def diff_text(text: str | None) -> Text:
    if text is None:
        return Text("(el snapshot no contiene el diff)")
    return Text(printable(text) or "(sin cambios)")


def costs_text(total: float, per_task: list[tuple[str, float]], titles: dict[str, str]) -> Text:
    t = Text(f"Gasto de hoy (día local): {total:.4f} USD\n", style="bold")
    if not per_task:
        t.append("(sin ejecuciones hoy)\n")
    for tid, cost in per_task:
        t.append(f"  {printable(tid)} {cost:.4f} USD · {printable(titles.get(tid, ''))}\n")
    return t


def worktrees_text(lines: dict[str, str]) -> Text:
    t = Text()
    for short, body in lines.items():
        t.append(f"{printable(short)}\n", style="bold")
        t.append((body or "(sin worktrees)") + "\n")
    return t


def backlog_summary(items, counts: dict[str, int], *, status_filter: str = "todos",
                    group_by_lane: bool = False) -> Text:
    """Cabecera de la pestaña Backlog: totales, filtro activo y atajos."""
    from . import backlog as B
    shown = B.filtered(items, status_filter)
    t = Text(f"Backlog · {len(shown)}/{len(items)} ítems", style="bold")
    t.append(f" · filtro={status_filter}", style="cyan")
    t.append(f" · vista={'carril' if group_by_lane else 'plana'}\n", style="dim")
    if not items:
        t.append("(sin docs/backlog.toml o lista vacía)\n", style="dim")
        return t
    parts: list[Text] = []
    for status, n in counts.items():
        if n == 0:
            continue
        cell = B.status_text(status)
        cell.append(f" {n}", style=B.STATUS_STYLE.get(status, ""))
        parts.append(cell)
    for i, part in enumerate(parts):
        if i:
            t.append("  ·  ", style="dim")
        t.append(part)
    t.append("\n")
    t.append("f=filtro  g=agrupar carril  s=ciclo status del ítem  r=recargar\n", style="dim")
    return t


def next_actions_text(rows, pending_gates: list[tuple[str, str]]) -> Text:
    """Resumen «qué hacer ahora»: gates pendientes + hint de --watch."""
    t = Text()
    waiting = [r for r in rows if r.status == "waiting_gate"]
    running = [r for r in rows if r.status == "running"]
    if pending_gates:
        t.append("Ahora: ", style="bold yellow")
        t.append(", ".join(f"{tid}→{gate}" for tid, gate in pending_gates[:8]))
        if len(pending_gates) > 8:
            t.append(f" (+{len(pending_gates) - 8})")
        t.append("\n")
        t.append("  Decide con «a»/«r» en el detalle, o `gate approve|reject`. ", style="dim")
        t.append("Si tienes `run --watch`, reanuda solo.\n", style="dim")
    elif waiting:
        t.append(f"Ahora: {len(waiting)} tarea(s) en waiting_gate (abre el detalle).\n", style="bold yellow")
    elif running:
        t.append(f"Ahora: {len(running)} tarea(s) en ejecución.\n", style="bold cyan")
    else:
        t.append("Ahora: nada pendiente de gate. ", style="dim")
        t.append("Para autonomía: `run --real --watch --tasks …`\n", style="dim")
    return t

