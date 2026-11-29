"""Scheduler multitarea: prioridad, concurrencia global, dependencias, reanudación, bloqueos de archivos y recuperación."""
from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable

from langgraph.types import Command

from . import linked as L
from .config.scheduler import SchedulerConfig
from .db import tasks as T
from .graph.state import TaskState
from .locks import FileLockManager, LockBusy
from .recovery import Recovery

FINAL_TO_TASK = {"done": "done", "failed": "failed", "rejected": "cancelled",
                 "aborted": "cancelled"}
# Cada checkpoint se persiste ANTES de ejecutar el paso siguiente: sin esto, tras una caída LangGraph puede regenerar el checkpoint
# desde el que arrancó un nodo con escritura y la bitácora no lo reconocería (criterio 13).
DURABILITY = "sync"
RELEASE_LOCKS_ON = ("done", "failed", "cancelled")     # `interrupted`/revisión humana conservan los bloqueos
# Estados en los que --watch sigue vivo esperando a la persona o a un bloqueo (no terminales).
WATCH_HOLD = ("waiting_gate", "waiting_lock")
DEFAULT_WATCH_POLL_S = 1.0
AUTO_LABEL = {"GATE-CIERRE": "when_green", "GATE-PLAN": "when_low_risk", "GATE-RELEASE": "chat: release en verde"}


class Scheduler:
    def __init__(self, conn: sqlite3.Connection, app, cfg: SchedulerConfig,
                 initial_state: Callable[[str], TaskState] | None = None, *,
                 locks: FileLockManager | None = None, recovery: Recovery | None = None,
                 preflight: Callable[[str], str | None] | None = None,
                 only: set[str] | None = None, gate_snapshotter: Callable[[str, int, str, dict], object] | None = None,
                 notifier=None, watch: bool = False, watch_poll_s: float | None = None,
                 auto_cierre=None, on_done=None, on_event: Callable[[str], None] | None = None) -> None:
        self.conn = conn
        self.app = app
        self.cfg = cfg
        self.initial_state = initial_state or (lambda tid: TaskState(task_id=tid))
        self.locks = locks
        self.recovery = recovery
        self.preflight = preflight            # repo_short -> motivo de rechazo (None = el repo está listo)
        self.notifier = notifier                   # `notify.Notifier` (best effort: waiting_gate, done, failed); None = sin notificaciones
        self.gate_snapshotter = gate_snapshotter   # (tarea, id del gate, gate, estado) -> congela la evidencia al abrir el gate
        self.only = only                      # si se indica, SOLO estas tareas se tocan (run --real --tasks ...)
        self.watch = watch                    # 10b: ocioso con gate/lock pendiente → espera y reanuda (sin nuevo `run`)
        poll = cfg.watch.poll_s if watch_poll_s is None else watch_poll_s
        self.watch_poll_s = poll if poll > 0 else DEFAULT_WATCH_POLL_S
        self.auto_cierre = auto_cierre        # async (task_id) -> bool: intenta GATE-CIERRE when_green
        self.on_done = on_done                # (task_id) -> str|None: p. ej. auto-retire limpio
        self.on_event = on_event              # mensaje de consola (reanudación, auto-cierre, retire)
        self.errors: dict[str, str] = {}
        self.details: dict[str, str] = {}     # detalle de la última terminación de cada tarea (p. ej. «PR en borrador abierto: <URL>»)
        self.max_seen_running = 0
        self.started_order: list[str] = []
        self._stale: set[str] | None = None

    def _emit(self, msg: str) -> None:
        if self.on_event is not None:
            try:
                self.on_event(msg)
            except Exception:  # noqa: BLE001
                pass

    # ---- ciclo principal ---------------------------------------------------------------
    async def run_until_idle(self) -> dict[str, str]:
        if self._stale is None:  # tareas 'running' de un proceso anterior (murió a mitad)
            self._stale = {t.id for t in T.list_tasks(self.conn, "running")}
            if self.locks:        # los bloqueos de tareas ya terminadas no deben sobrevivir a una caída
                self.locks.release_finished_tasks()
        running: dict[asyncio.Task, str] = {}
        try:
            return await self._loop(running)
        finally:
            await self._flush_notifications()
            # Si el scheduler se cancela (Ctrl+C) o falla, las tareas en curso NO pueden quedar huérfanas: se cancelan y se espera
            # a que terminen (el runner mata el árbol de `claude` y deja el run 'cancelled'). Sin esto seguían lanzando agentes y
            # tocando una base ya cerrada. La tarea queda 'running' en la base y la reanudación la recupera (recovery).
            for t in running:
                t.cancel()
            if running:
                await asyncio.gather(*running, return_exceptions=True)

    async def _loop(self, running: dict[asyncio.Task, str]) -> dict[str, str]:
        limit = self.cfg.scheduler.max_concurrent_tasks
        while True:
            self._block_dependents()
            for task_id, payload in self._startable(set(running.values())):
                if len(running) >= limit:
                    break
                if payload == "FRESH" and self._reject(task_id):
                    continue
                self._stale.discard(task_id)
                running[asyncio.create_task(self._drive(task_id, payload))] = task_id
                self.started_order.append(task_id)
                self.max_seen_running = max(self.max_seen_running, len(running))
            if not running:
                if self.watch and self._awaiting_human():
                    await self._try_auto_cierre_pending()
                    if self._startable(set()):
                        continue
                    await self._flush_notifications()
                    await asyncio.sleep(self.watch_poll_s)
                    continue
                return T.statuses(self.conn)
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for d in done:
                running.pop(d)
                d.result()  # _drive no propaga errores de tarea; solo errores propios

    def _scoped_statuses(self) -> dict[str, str]:
        st = T.statuses(self.conn)
        return st if self.only is None else {k: v for k, v in st.items() if k in self.only}

    def _awaiting_human(self) -> bool:
        """True si alguna tarea del alcance sigue en waiting_gate / waiting_lock (hay que esperar a la persona o al lock)."""
        st = self._scoped_statuses()
        return any(s in WATCH_HOLD for s in st.values()) or any(L.is_waiting(self.conn, t) for t, s in st.items() if s == "blocked")

    def _reject(self, task_id: str) -> bool:
        """Repo no listo (p. ej. staffpanel con lockfile distinto de origin/dev): la tarea no arranca."""
        if self.preflight is None:
            return False
        row = self.conn.execute("SELECT repo_short FROM tasks WHERE id=?", (task_id,)).fetchone()
        try:
            reason = self.preflight(row[0])
        except Exception as e:  # noqa: BLE001 - un repo que no se puede evaluar no está listo; no tumba al scheduler
            reason = f"no se pudo evaluar la preparación del repo '{row[0]}': {e}"
        if reason is None:
            return False
        self.errors[task_id] = f"repo no listo: {reason}"
        T.set_status(self.conn, task_id, "failed")
        self._notify(task_id, "failed")
        return True

    def _block_dependents(self) -> None:
        """Cascada de bloqueos (dependencia mala -> `blocked` terminal) y, Etapa 12 F5, tareas ligadas: una `blocked` en espera vuelve a
        `pending` cuando TODAS sus dependencias se cumplen; una dependencia mala deja la origen en intervención humana (mensaje)."""
        deps = T.dependencies(self.conn)
        changed = True
        while changed:
            changed = False
            st = T.statuses(self.conn)
            for tid, ds in deps.items():
                if st[tid] == "pending" and any(L.is_bad(self.conn, d, st) for d in ds):    # `blocked` en espera NO es mala
                    T.set_status(self.conn, tid, "blocked")
                    changed = True
        for tid in L.release_ready(self.conn):
            self.errors.pop(tid, None)
            self._emit(f"{tid}: dependencias cumplidas (GATE-CIERRE aprobado o done); vuelve a pending")
        st = T.statuses(self.conn)
        for tid in deps:
            bad = L.bad_deps(self.conn, tid, st) if st[tid] in ("blocked", "waiting_gate") else []
            msg = ("HUMAN-INTERVENTION: la tarea ligada " + ", ".join(f"{d} quedó {st[d]}" for d in bad) +
                   "; decide una persona (crea otra tarea con --linked-to, o rechaza/cancela esta)") if bad else ""
            if msg and self.errors.get(tid) != msg:
                self.errors[tid] = msg
                self._emit(f"{tid}: {msg}")

    def _startable(self, active: set[str]) -> list[tuple[str, object]]:
        st = T.statuses(self.conn)
        deps = T.dependencies(self.conn)
        out: list[tuple[str, object]] = []
        for t in T.list_tasks(self.conn, "waiting_gate"):  # 1) gates ya decididos
            g = T.latest_gate(self.conn, t.id)
            if g and g[3] in ("approved", "rejected") and not L.hold_resume(self.conn, t.id, g[3]):   # F5: approve espera a sus ligadas
                out.append((t.id, Command(resume={"decision": g[3], "plan_hash": g[2],
                                                  "decided_by": g[4]})))
        for t in T.list_tasks(self.conn, "waiting_lock"):  # 1b) esperando bloqueos de archivos
            if self.locks and t.id not in active and self.locks.ready(t.id):
                out.append((t.id, "RETRY"))
        for tid in sorted(self._stale or ()):  # 2) tareas recuperadas tras una caída
            if st.get(tid) == "running" and tid not in active:
                out.append((tid, "RECOVER"))
        for t in T.list_tasks(self.conn, "pending"):  # 3) listas por prioridad
            if all(L.satisfied(self.conn, d, st) for d in deps.get(t.id, [])):      # done o GATE-CIERRE aprobado (F5)
                out.append((t.id, "FRESH"))
        return [(tid, payload) for tid, payload in out if self.only is None or tid in self.only]

    # ---- ejecución de una tarea ---------------------------------------------------------
    async def _drive(self, task_id: str, payload) -> None:
        cfg = {"configurable": {"thread_id": task_id}}
        T.set_status(self.conn, task_id, "running")
        try:
            if payload == "RECOVER" and self.recovery:
                # Mata procesos `claude` huérfanos y marca `interrupted` los runs en vuelo. Los nodos con escritura
                # no se reejecutan solos (lo impide la guarda del nodo); los de solo lectura sí (S7).
                self.recovery.recover_task(task_id)
            if payload == "RETRY":
                payload = None
            elif payload in ("FRESH", "RECOVER"):
                snap = await self.app.aget_state(cfg)
                payload = None if (payload == "RECOVER" and snap.values) else self.initial_state(task_id)
            res = await self.app.ainvoke(payload, cfg, durability=DURABILITY)
        except LockBusy as e:
            self.errors[task_id] = f"esperando bloqueos: {e}"
            T.set_status(self.conn, task_id, "waiting_lock")      # no es un fallo: espera a que se liberen
            return
        except Exception as e:  # noqa: BLE001 - un fallo de tarea no tumba al scheduler
            self.errors[task_id] = f"{type(e).__name__}: {e}"
            self._finish(task_id, "failed")
            return
        self.errors.pop(task_id, None)
        if res.get("__interrupt__"):
            v = res["__interrupt__"][0].value
            gate_id = T.open_gate(self.conn, task_id, v["gate"], v.get("plan_hash"))
            await self._snapshot_gate(task_id, gate_id, v["gate"], cfg)
            T.set_status(self.conn, task_id, "waiting_gate")
            self._notify(task_id, "waiting_gate", v["gate"])
            self._emit(f"{task_id}: {v['gate']} pendiente")
            if await self._auto_cierre_one(task_id):
                self._emit(f"{task_id}: {v['gate']} auto-aprobado ({AUTO_LABEL.get(v['gate'], 'auto')})")
            return
        if isinstance(payload, Command):
            self._emit(f"{task_id}: reanudado tras decisión de gate")
        self.details[task_id] = str(res.get("detail") or "")
        self._finish(task_id, FINAL_TO_TASK.get(res["status"], "failed"))

    def _auto_gates(self) -> set[str]:
        """Gates que la política permite auto-aprobar (el callback vuelve a comprobar la evidencia). RELEASE y HUMAN nunca."""
        g = self.cfg.gates
        return ({"GATE-CIERRE"} if getattr(g, "cierre", "always") == "when_green" else set()) | \
               ({"GATE-PLAN"} if getattr(g, "plan", "always") == "when_low_risk" else set()) | \
               ({"GATE-RELEASE"} if getattr(g, "chat", False) is True else set())          # ADR 0035: solo en modo chat

    async def _auto_cierre_one(self, task_id: str) -> bool:
        if self.auto_cierre is None or not self._auto_gates():
            return False
        try:
            return bool(await self.auto_cierre(task_id))
        except Exception as e:  # noqa: BLE001 - no tumba el scheduler; la persona puede decidir a mano
            self.errors[task_id] = f"auto GATE-CIERRE: {type(e).__name__}: {e}"
            self._emit(f"{task_id}: auto GATE-CIERRE falló ({type(e).__name__})")
            return False

    async def _try_auto_cierre_pending(self) -> None:
        for t in T.list_tasks(self.conn, "waiting_gate"):
            if self.only is not None and t.id not in self.only:
                continue
            g = T.latest_gate(self.conn, t.id)
            if g and g[3] == "pending" and g[1] in self._auto_gates():
                if await self._auto_cierre_one(t.id):
                    self._emit(f"{t.id}: {g[1]} auto-aprobado ({AUTO_LABEL.get(g[1], 'auto')})")

    async def _snapshot_gate(self, task_id: str, gate_id: int, gate: str, cfg: dict) -> None:
        """Congela la evidencia del gate recién abierto. Un fallo NO tumba la tarea (el gate sigue siendo válido): queda en `errors` y
        `gate approve|reject` reintenta el snapshot (idempotente) antes de registrar la decisión."""
        if self.gate_snapshotter is None:
            return
        try:
            vals = (await self.app.aget_state(cfg)).values or {}
            self.gate_snapshotter(task_id, gate_id, gate, vals)
        except Exception as e:  # noqa: BLE001
            self.errors[task_id] = f"snapshot de evidencia del gate {gate_id}: {type(e).__name__}: {e}"

    def _notify(self, task_id: str, state: str, gate: str | None = None) -> None:
        """Best effort: un fallo de red o de cualquier otra cosa NUNCA llega a la tarea ni al scheduler (`Notifier` ya no lanza; esto es el cinturón)."""
        if self.notifier is None:
            return
        try:
            self.notifier.notify(task_id, state, gate)
        except Exception:  # noqa: BLE001
            pass

    async def _flush_notifications(self) -> None:
        if self.notifier is None:
            return
        try:
            await asyncio.to_thread(self.notifier.flush)
        except Exception:  # noqa: BLE001
            pass

    def _finish(self, task_id: str, status: str) -> None:
        T.set_status(self.conn, task_id, status)
        if status in ("done", "failed"):
            self._notify(task_id, status)
        if self.locks and status in RELEASE_LOCKS_ON:
            self.locks.release(task_id)
        if status == "done" and self.on_done is not None and getattr(self.cfg.retire, "auto_clean_on_done", False):
            try:
                detail = self.on_done(task_id)
                if detail:
                    prev = self.details.get(task_id, "")
                    self.details[task_id] = f"{prev}; {detail}".lstrip("; ")
                    self._emit(f"{task_id}: {detail}")
            except Exception as e:  # noqa: BLE001
                self.errors[task_id] = f"auto-retire: {type(e).__name__}: {e}"
                self._emit(f"{task_id}: auto-retire falló ({type(e).__name__})")
