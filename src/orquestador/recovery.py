"""Recuperación tras la caída del orquestador (criterio bloqueante 1 de la Etapa 7).

Al reanudar una tarea cuyo proceso orquestador murió:
1. Todo run `running` de la tarea se marca `interrupted`. Si su proceso `claude` sigue vivo (huérfano) se mata el árbol
   de procesos, pero solo si el PID coincide con la hora de creación registrada (un PID reutilizado no se toca).
2. Un nodo **de solo lectura** se reejecuta sin más (S7).
3. Un nodo **con escritura** NO se reejecuta solo: `unresolved_interruption` lo detiene hasta que una persona apruebe
   el gate HUMAN-INTERVENTION (el worktree puede tener cambios a medias; no se revierte nada).

Requiere la instancia única (`InstanceLock`): si hubiera otra instancia viva, un run `running` podría ser legítimo.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Callable

from .db.domain import _now
from .errors import OrchestratorError
from .instance import InstanceLock
from .runner import process


@dataclass
class RecoveryReport:
    interrupted: list[str] = field(default_factory=list)          # run ids
    writing: list[str] = field(default_factory=list)              # run ids de agentes con escritura
    killed: list[int] = field(default_factory=list)               # PIDs huérfanos que se mataron
    unverified: list[int] = field(default_factory=list)           # PIDs sin hora de creación: NO se mataron


class Recovery:
    def __init__(self, conn: sqlite3.Connection, *, writes_of: Callable[[str], bool],
                 instance_lock: InstanceLock,
                 is_alive: Callable[[int, int | None], bool | None] = process.is_same_process_alive,
                 kill: Callable[[int], None] = process.kill_tree_sync) -> None:
        if not instance_lock.held:
            raise OrchestratorError("la recuperación exige haber adquirido la instancia única (InstanceLock)")
        self.conn = conn
        self.writes_of = writes_of
        self._is_alive = is_alive
        self._kill = kill

    def recover_task(self, task_id: str) -> RecoveryReport:
        rep = RecoveryReport()
        rows = self.conn.execute("SELECT id, agent_name, pid, pid_started FROM runs "
                                 "WHERE task_id=? AND status='running' ORDER BY started_at", (task_id,)).fetchall()
        for run_id, agent, pid, started in rows:
            if pid is not None:
                alive = self._is_alive(pid, started)
                if alive:
                    self._kill(pid)
                    rep.killed.append(pid)
                elif alive is None:
                    rep.unverified.append(pid)
            self.conn.execute("UPDATE runs SET status='interrupted', finished_at=? WHERE id=? AND status='running'",
                              (_now(), run_id))
            rep.interrupted.append(run_id)
            if self.writes_of(agent):
                rep.writing.append(run_id)
        self.conn.commit()
        return rep


def unresolved_interruption(conn: sqlite3.Connection, task_id: str, agent: str) -> str | None:
    """Motivo si el agente (con escritura) tiene un run `interrupted` sin resolver, o None.

    Resuelto = existe un gate HUMAN-INTERVENTION aprobado solicitado en o después de la interrupción
    (la persona decidió reintentar sabiendo que el worktree puede tener cambios a medias).
    """
    last = conn.execute("SELECT MAX(finished_at) FROM runs WHERE task_id=? AND agent_name=? AND status='interrupted'",
                        (task_id, agent)).fetchone()[0]
    if last is None:
        return None
    ok = conn.execute("SELECT 1 FROM gates WHERE task_id=? AND gate='HUMAN-INTERVENTION' AND status='approved' "
                      "AND requested_at >= ? LIMIT 1", (task_id, last)).fetchone()
    if ok:
        return None
    return f"run de {agent} interrumpido ({last}) sin revisión humana: el worktree puede tener cambios a medias"
