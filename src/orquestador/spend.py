"""Control de gasto a nivel orquestador. Se verifica ANTES de lanzar un agente.

Sin topes por tarea ni diarios (scheduler.toml sin `per_task_usd` / `global_daily_usd`): el gasto se registra y no frena nada.
Solo queda el AVISO diario (`alerta_diaria_usd`): una notificación por día local, best effort, marcada en la base."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone

_ALERT_DDL = "CREATE TABLE IF NOT EXISTS spend_alerts (day TEXT PRIMARY KEY, total_usd REAL NOT NULL, sent_at TEXT NOT NULL)"
log = logging.getLogger('orquestador.spend')

from .config.scheduler import SpendSection
from .errors import OrchestratorError


class BudgetExceeded(OrchestratorError):
    def __init__(self, scope: str, spent: float, reserve: float, limit: float, transient: bool = False):
        self.scope = scope
        # transient: el tope salta SOLO por las reservas de runs que ya están en vuelo; cuando terminen, el lanzamiento cabría.
        self.transient = transient
        super().__init__(f"Tope {scope} excedido: gastado y en vuelo {spent:.4f} + reserva {reserve:.2f} "
                         f"> {limit:.2f} USD")


def local_day_bounds_utc(day: date) -> tuple[str, str]:
    """Inicio y fin (UTC, ISO) del día LOCAL `day`."""
    tz = datetime.now().astimezone().tzinfo
    start = datetime.combine(day, time.min, tzinfo=tz)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return (start.astimezone(timezone.utc).strftime(fmt),
            (start + timedelta(days=1)).astimezone(timezone.utc).strftime(fmt))


def _local_today() -> date:
    return datetime.now().astimezone().date()


def spent_on(conn: sqlite3.Connection, day: date) -> float:
    """Gasto de las ejecuciones que empezaron el día LOCAL `day`. Lo usan `SpendGuard.daily_spent` (topes) y la TUI (10a.1): mismo cálculo."""
    lo, hi = local_day_bounds_utc(day)
    return conn.execute(
        "SELECT COALESCE(SUM(k.cost_usd),0) FROM costs k JOIN runs r ON r.id=k.run_id "
        "WHERE r.started_at >= ? AND r.started_at < ?", (lo, hi)).fetchone()[0]


class SpendGuard:
    def __init__(self, conn: sqlite3.Connection, cfg: SpendSection,
                 today: Callable[[], date] = _local_today, notifier=None) -> None:
        self.conn = conn
        self.cfg = cfg
        self.today = today
        self.notifier = notifier                     # `notify.Notifier` para el aviso diario (None = sin aviso)
        self.run_limit_usd: float | None = None      # tope de ESTA ejecución de `run` (se fija con begin_run)
        self._run_started: str | None = None
        self._inflight: dict[int, tuple[str, float]] = {}      # token -> (tarea, reserva) de los runs en vuelo
        self._next_token = 0
        self._released: asyncio.Event | None = None      # se activa cuando un run en vuelo termina (reserve_wait)

    def begin_run(self, limit_usd: float, started: str | None = None) -> None:
        """Fija el tope de gasto de esta ejecución: se cuenta desde AHORA (solo runs lanzados a partir de aquí). `started` (UTC ISO) cuenta desde
        un instante anterior: `orq auto` lo usa para que el tope sea de TODA la sesión y no de cada ciclo."""
        if limit_usd <= 0:
            raise OrchestratorError("el tope de la ejecución debe ser > 0")
        self.run_limit_usd = limit_usd
        self._run_started = started or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def run_spent(self) -> float:
        if self._run_started is None:
            return 0.0
        return self.conn.execute(
            "SELECT COALESCE(SUM(k.cost_usd),0) FROM costs k JOIN runs r ON r.id=k.run_id WHERE r.started_at >= ?",
            (self._run_started,)).fetchone()[0]

    def task_spent(self, task_id: str) -> float:
        return self.conn.execute(
            "SELECT COALESCE(SUM(k.cost_usd),0) FROM costs k JOIN runs r ON r.id=k.run_id "
            "WHERE r.task_id=?", (task_id,)).fetchone()[0]

    def task_cap(self, task_id: str) -> float | None:
        """Sin tope por tarea: siempre None (ni `scheduler.toml` ni `tasks.max_usd` frenan). El gasto de la tarea sigue registrado."""
        return None

    def daily_spent(self) -> float:
        return spent_on(self.conn, self.today())

    def reserve_for(self, model_alias: str, agent: str | None = None) -> float:
        """Reserva de un lanzamiento: la del AGENTE si está calibrada en la configuración; si no, la del modelo."""
        if agent is not None and agent in self.cfg.reserve_by_agent_usd:
            return self.cfg.reserve_by_agent_usd[agent]
        return self.cfg.reserve_usd[model_alias]

    def inflight(self, task_id: str | None = None) -> float:
        """Suma de las reservas de los runs EN VUELO (de una tarea, o de todos)."""
        return sum(r for t, r in self._inflight.values() if task_id is None or t == task_id)

    def check(self, task_id: str, model_alias: str, agent: str | None = None) -> None:
        """Lanza BudgetExceeded si lanzar un agente podría superar un tope. Cuenta lo gastado MÁS las reservas de los runs
        que ya están en vuelo (con tareas simultáneas, dos lanzamientos no pueden pasar el freno a la vez)."""
        reserve = self.reserve_for(model_alias, agent)
        scopes = []      # solo cuentan los ámbitos CON tope: por tarea y diario se omiten si son None
        cap = self.task_cap(task_id)
        if cap is not None:
            scopes.append(("por tarea", self.task_spent(task_id), self.inflight(task_id), cap))
        if self.run_limit_usd is not None:
            scopes.append(("de esta ejecución", self.run_spent(), self.inflight(), self.run_limit_usd))
        if self.cfg.global_daily_usd is not None:
            scopes.append(("diario", self.daily_spent(), self.inflight(), self.cfg.global_daily_usd))
        over = [BudgetExceeded(name, spent + fly, reserve, limit, transient=fly > 0 and spent + reserve <= limit)
                for name, spent, fly, limit in scopes if spent + fly + reserve > limit]
        if over:       # un tope REAL (lo gastado ya no cabe) manda sobre uno que solo salta por runs en vuelo
            raise next((e for e in over if not e.transient), over[0])

    def reserve(self, task_id: str, model_alias: str, agent: str | None = None) -> int:
        """`check` + reserva EN MEMORIA, sin ningún `await` entre ambos (atómico en el bucle de eventos). Devuelve el token que
        `release` libera al terminar el run (con éxito, error o cancelación). Sin migración: el candado de instancia garantiza un
        solo orquestador y, tras una caída, la recuperación mata los runs huérfanos; la reserva en memoria muere con el proceso."""
        self.check(task_id, model_alias, agent)
        self._next_token += 1
        self._inflight[self._next_token] = (task_id, self.reserve_for(model_alias, agent))
        return self._next_token

    async def reserve_wait(self, task_id: str, model_alias: str, agent: str | None = None) -> int:
        """Como `reserve`, pero si el tope salta SOLO por las reservas de otros runs en vuelo, ESPERA a que alguno termine y reintenta
        (una tarea simultánea no falla por algo transitorio). Un tope real (lo gastado, o una reserva que no cabe ni sola) lanza."""
        while True:
            try:
                return self.reserve(task_id, model_alias, agent)
            except BudgetExceeded as e:
                if not e.transient:
                    raise
                if self._released is None:
                    self._released = asyncio.Event()
                self._released.clear()
                await self._released.wait()

    def release(self, token: int) -> None:
        self._inflight.pop(token, None)
        if self._released is not None:
            self._released.set()

    def after_cost(self) -> bool:
        """Aviso diario, SIN frenar: tras registrar el costo de un run. Si el gasto del día local cruza `alerta_diaria_usd`, marca el día
        en `spend_alerts` (una sola vez) y envía un aviso por ntfy en segundo plano. Devuelve True si avisó. Best effort: nunca lanza."""
        threshold = self.cfg.alerta_diaria_usd
        if threshold is None:
            return False
        try:
            day = self.today()
            self.conn.execute(_ALERT_DDL)
            total = spent_on(self.conn, day)
            if total < threshold:
                return False
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            cur = self.conn.execute("INSERT OR IGNORE INTO spend_alerts (day, total_usd, sent_at) VALUES (?, ?, ?)",
                                    (day.isoformat(), total, now))
            self.conn.commit()
            if cur.rowcount == 0:          # ya avisado hoy
                return False
            if self.notifier is not None:  # se marca ANTES de enviar: a lo sumo un intento al día
                try:
                    self.notifier.send_text(f"orq: gasto de hoy {total:.2f} USD (aviso al cruzar {threshold:.2f}; no frena nada)")
                except Exception as e:  # noqa: BLE001 - el envío falla sin tumbar nada; el día ya quedó marcado
                    log.warning("aviso de gasto diario no enviado (%s)", type(e).__name__)
            return True
        except Exception as e:  # noqa: BLE001 - el aviso jamás afecta al run
            log.warning("aviso de gasto diario no registrado (%s)", type(e).__name__)
            return False
