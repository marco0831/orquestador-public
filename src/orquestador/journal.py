"""Bitácora de nodos con escritura (criterio 13 de la Etapa 7).

Antes de lanzar un agente con escritura se registra `node_start` (tarea, nodo, intento, checkpoint de LangGraph y hash del
estado del worktree: diff + archivos nuevos); al terminar, `node_end` con el hash. Al reanudar, un nodo con escritura que LangGraph
vuelve a ejecutar desde el MISMO checkpoint del que ya había arrancado **nunca se reejecuta**: va a HUMAN-INTERVENTION informando
si el worktree cambió desde lo registrado.

REQUISITO: durabilidad `sync` (cada checkpoint se persiste ANTES de ejecutar el paso siguiente). Con la asíncrona, el checkpoint
desde el que arrancó el nodo puede no haber llegado a disco y tras una caída LangGraph lo regenera con otro id (la bitácora no lo
reconocería). Los nodos con escritura verifican que su checkpoint es durable y, si no, no arrancan.

Por qué basta el `checkpoint_id` (con durabilidad `sync`): LangGraph solo ejecuta un nodo si no tiene resultado guardado. Si el diario ya tiene un `node_start`
de ESE nodo desde el checkpoint actual, o bien murió a mitad (`node_start` sin `node_end`) o bien terminó y su resultado no llegó al
checkpoint (`node_end` sin checkpoint). Un reintento legítimo (p. ej. tras el reviewer o tras aprobar la persona) arranca desde un
checkpoint NUEVO y no se confunde con una reejecución.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .git.changes import changed_paths
from .git.guard import GitGuard

async def checkpoint_is_durable(saver, conf: dict, checkpoint_id: str) -> bool:
    """¿El checkpoint desde el que arranca el nodo está YA en disco? Con durabilidad asíncrona de LangGraph no lo está: si el
    proceso cae, al reanudar LangGraph regenera ids nuevos y el nodo parece nuevo (hallazgo de la caída real de la Etapa 7).
    Por eso el scheduler usa `durability="sync"` y los nodos con escritura se niegan a arrancar si su checkpoint no es durable."""
    cfg = {"configurable": {"thread_id": conf.get("thread_id"), "checkpoint_ns": "", "checkpoint_id": checkpoint_id}}
    return (await saver.aget_tuple(cfg)) is not None


# (task_id) -> (head, hash del estado). Producción: git; pruebas: cualquier función.
Probe = Callable[[str], tuple[str, str]]
NO_WORKTREE = ("sin-worktree", "sin-worktree")


def worktree_state(guard: GitGuard, worktree: Path) -> tuple[str, str]:
    """(HEAD, sha256 del estado). El estado = cada archivo modificado, borrado o NUEVO (ruta + sha256 de su contenido)."""
    head = guard.out(["rev-parse", "HEAD"], worktree).strip()
    h = hashlib.sha256()
    for rel in changed_paths(guard, worktree):
        f = Path(worktree) / rel
        try:
            if f.is_file():
                digest = hashlib.sha256(f.read_bytes()).hexdigest()
            else:
                digest = "BORRADO" if not f.exists() and not f.is_symlink() else "NO-ARCHIVO"
        except OSError as e:
            digest = f"ILEGIBLE:{type(e).__name__}"
        h.update(f"{rel}\0{digest}\n".encode("utf-8"))
    return head, h.hexdigest()


def make_git_probe(guard: GitGuard, worktree_of: Callable[[str], Path | None]) -> Probe:
    def probe(task_id: str) -> tuple[str, str]:
        wt = worktree_of(task_id)
        return NO_WORKTREE if wt is None else worktree_state(guard, Path(wt))
    return probe


@dataclass(frozen=True)
class JournalRow:
    id: int
    task_id: str
    node: str
    attempt: int
    event: str
    status: str | None
    checkpoint_id: str
    start_id: int | None
    head: str
    state_hash: str
    at: str


COLS = "id, task_id, node, attempt, event, status, checkpoint_id, start_id, head, state_hash, at"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class NodeJournal:
    def __init__(self, conn: sqlite3.Connection, probe: Probe) -> None:
        self.conn = conn
        self.probe = probe

    # ---- escritura ------------------------------------------------------------------------
    def start(self, task_id: str, node: str, checkpoint_id: str) -> int:
        """`node_start` ANTES de lanzar el agente. Devuelve el id de la fila (para cerrar con `end`)."""
        head, state = self.probe(task_id)
        attempt = self.conn.execute("SELECT COUNT(*) FROM node_journal WHERE task_id=? AND node=? AND event='node_start'",
                                    (task_id, node)).fetchone()[0] + 1
        cur = self.conn.execute(
            "INSERT INTO node_journal (task_id, node, attempt, event, checkpoint_id, head, state_hash, at) "
            "VALUES (?, ?, ?, 'node_start', ?, ?, ?, ?)", (task_id, node, attempt, checkpoint_id, head, state, _now()))
        self.conn.commit()
        return cur.lastrowid

    def end(self, start_id: int, status: str = "ok") -> int:
        """`node_end` al terminar el agente, con el hash del worktree en ese momento."""
        s = self.row(start_id)
        head, state = self.probe(s.task_id)
        cur = self.conn.execute(
            "INSERT INTO node_journal (task_id, node, attempt, event, status, checkpoint_id, start_id, head, state_hash, at) "
            "VALUES (?, ?, ?, 'node_end', ?, ?, ?, ?, ?, ?)",
            (s.task_id, s.node, s.attempt, status, s.checkpoint_id, start_id, head, state, _now()))
        self.conn.commit()
        return cur.lastrowid

    # ---- lectura --------------------------------------------------------------------------
    def row(self, row_id: int) -> JournalRow:
        return JournalRow(*self.conn.execute(f"SELECT {COLS} FROM node_journal WHERE id=?", (row_id,)).fetchone())

    def rows(self, task_id: str, node: str | None = None) -> list[JournalRow]:
        q, args = f"SELECT {COLS} FROM node_journal WHERE task_id=?", [task_id]
        if node:
            q, args = q + " AND node=?", args + [node]
        return [JournalRow(*r) for r in self.conn.execute(q + " ORDER BY id", args)]

    def check_resume(self, task_id: str, node: str, checkpoint_id: str) -> str | None:
        """Motivo para NO reejecutar (-> HUMAN-INTERVENTION), o None si el nodo puede ejecutarse.

        Se llama justo antes de `start`, cuando LangGraph ya decidió ejecutar el nodo."""
        if not checkpoint_id:
            return ("no se pudo determinar el checkpoint de LangGraph del nodo "
                    f"'{node}': no se puede descartar una reejecución, se detiene")
        starts = [r for r in self.rows(task_id, node) if r.event == "node_start" and r.checkpoint_id == checkpoint_id]
        if not starts:
            return None
        s = starts[-1]
        end = next((r for r in self.rows(task_id, node) if r.event == "node_end" and r.start_id == s.id), None)
        _, now_hash = self.probe(task_id)
        if end is None:
            why = (f"node_start sin node_end: el nodo '{node}' (intento {s.attempt}) empezó a las {s.at} y no terminó "
                   "(el proceso cayó a mitad del agente)")
            recorded, label = s.state_hash, "al empezar"
        else:
            why = (f"node_end sin checkpoint: el nodo '{node}' (intento {s.attempt}) terminó ({end.status}) a las {end.at} "
                   "pero su resultado no llegó al checkpoint de LangGraph (el proceso cayó justo después)")
            recorded, label = end.state_hash, "al terminar"
        diff = ("el worktree actual DIFIERE del registrado" if now_hash != recorded
                else "el worktree actual es IGUAL al registrado")
        return f"{why}; {diff} (hash {label}: {recorded[:12]}…, actual: {now_hash[:12]}…). No se reejecuta automáticamente."
