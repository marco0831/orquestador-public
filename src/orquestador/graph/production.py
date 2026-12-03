"""Constructor de PRODUCCIÓN del grafo y del scheduler: el único camino que arma todas las piezas obligatorias.

`build_graph` exige un `Wiring` completo; aquí se crea con: verificación cruzada de GATE-RELEASE, `FileLockManager`,
capa 3 sobre el worktree de la tarea, guarda de interrupciones y memoria local. El scheduler de producción lleva además
bloqueos, recuperación tras caída (exige la instancia única) y `RepoManager.readiness` como rechazo previo de repos no listos.

Los nodos siguen siendo los de `Behavior` hasta que la Fase B los reemplace por agentes reales (`ClaudeRunner`).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from langgraph.checkpoint.base import BaseCheckpointSaver

from .. import gate_fingerprint
from ..config.scheduler import SchedulerConfig
from ..git.repo_manager import RepoManager
from ..instance import InstanceLock
from ..journal import NodeJournal, make_git_probe
from ..locks import FileLockManager
from ..permissions import PermissionManager
from ..recovery import Recovery
from ..release_check import make_release_verifier
from ..scheduler import Scheduler
from .build import build_graph
from .nodes import Behavior
from .wiring import MemoryWiring, Wiring, make_interruption_guard, make_layer3_verifier
from ..adr_flow import AdrWiring
from ..errors import ConfigError


def worktree_of_task(conn: sqlite3.Connection):
    def lookup(task_id: str) -> Path | None:
        row = conn.execute("SELECT worktree_path FROM tasks WHERE id=?", (task_id,)).fetchone()
        return Path(row[0]) if row and row[0] else None
    return lookup


def make_initial_state(conn: sqlite3.Connection, repos=None):
    """Estado inicial de una tarea nueva: modo, requerimiento (verificado por hash contra lo registrado al crearla) y si el repo tiene
    E2E (`e2e` de repos.toml; sin `repos` se asume que sí)."""
    from ..db import tasks as T
    from ..requirements import load_requirement
    from .state import TaskState

    def build(task_id: str):
        m = T.get_meta(conn, task_id)
        e2e = True if repos is None else any(r.e2e for r in repos.repos if r.short == m.repo_short)
        return TaskState(task_id=task_id, mode=m.mode, requirement=load_requirement(task_id, m.requirement_sha256),
                         e2e_available=e2e)
    return build


def build_production_wiring(conn: sqlite3.Connection, rm: RepoManager, cfg: SchedulerConfig) -> Wiring:
    return Wiring(
        release_verifier=make_release_verifier(conn),
        cierre_verifier=make_release_verifier(conn, gate="GATE-CIERRE", extra=gate_fingerprint.resume_extra(conn)),
        locks=FileLockManager(conn, max_wait_s=cfg.locks.max_wait_s,
                           wait_while_holder_active=cfg.locks.wait_while_holder_active),
        write_verifier=make_layer3_verifier(rm.guard, worktree_of_task(conn)),
        interruption_guard=make_interruption_guard(conn),
        memory=MemoryWiring(conn, lambda short: rm.repo(short).path, rm.guard),
        node_journal=NodeJournal(conn, make_git_probe(rm.guard, worktree_of_task(conn))),
        adr=AdrWiring(rm.guard, lambda short: rm.repo(short).path, repo_of_task(conn)),
    )


def repo_of_task(conn: sqlite3.Connection):
    def lookup(task_id: str) -> str:
        row = conn.execute("SELECT repo_short FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise ConfigError(f"tarea desconocida: {task_id}")
        return row[0]
    return lookup


def build_production(conn: sqlite3.Connection, behavior: Behavior, checkpointer: BaseCheckpointSaver,
                     cfg: SchedulerConfig, rm: RepoManager, pm: PermissionManager,
                     instance_lock: InstanceLock, runtime=None, *, only: set[str] | None = None,
                     initial_state=None, gate_snapshotter=None, notifier=None,
                     watch: bool = False, watch_poll_s: float | None = None,
                     auto_cierre=None, on_done=None, on_event=None) -> tuple[object, Scheduler, Wiring]:
    """(grafo compilado, scheduler, wiring). Falla si no se adquirió la instancia única.
    `watch` (10b): el scheduler no sale en waiting_gate/waiting_lock; espera la decisión y reanuda sin otro `run`."""
    wiring = build_production_wiring(conn, rm, cfg)
    if runtime is not None:
        wiring = wiring.with_parts(agents=runtime)        # agentes REALES (solo con `run --real`)
        from ..release_flow import attach_release
        from ..release_service import ReleaseService
        wiring = attach_release(wiring, conn, rm, ReleaseService(conn, rm, journal=wiring.node_journal))   # 9.6: pasos REALES (gh solo vía GhGuard); 9.5: recálculo del release_hash antes de publicar; GATE-RELEASE verifica el hash aprobado
    app = build_graph(behavior, cfg.scheduler.max_retries, checkpointer, wiring)
    recovery = Recovery(conn, writes_of=lambda agent: pm.profile(agent).writes, instance_lock=instance_lock)
    scheduler = Scheduler(conn, app, cfg, initial_state=initial_state, locks=wiring.locks, recovery=recovery,
                          preflight=rm.readiness, only=only, gate_snapshotter=gate_snapshotter, notifier=notifier,
                          watch=watch, watch_poll_s=watch_poll_s, auto_cierre=auto_cierre, on_done=on_done,
                          on_event=on_event)
    return app, scheduler, wiring
