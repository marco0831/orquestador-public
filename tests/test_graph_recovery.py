"""Criterio 1 de la Etapa 7: tras una caída, un nodo CON escritura no se reejecuta solo (va a HUMAN-INTERVENTION);
uno de solo lectura sí se reejecuta. Caída simulada cancelando las tareas en vuelo (el estado queda como tras un kill)."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from orquestador.db import tasks as T
from orquestador.graph.nodes import Behavior
from orquestador.graph.wiring import make_interruption_guard
from orquestador.instance import InstanceLock
from orquestador.recovery import Recovery
from orquestador.scheduler import Scheduler
from tests.graphkit import approve_pending, kit, run_to_completion

NODE_AGENT = {"analista": "analista", "implementer": "frontend_implementer"}


def fixed_behavior(inflight_node):
    """Al iniciar `inflight_node` deja un run 'running' (como haría el runner) y se queda esperando."""
    holder = {}

    def start_hook(task_id, node):
        if node in NODE_AGENT and holder["conn"] is not None:
            holder["conn"].execute(
                "INSERT OR IGNORE INTO tasks (id, repo_short, title, status, created_at, updated_at) "
                "VALUES (?, 'metria', 'x', 'running', 'x', 'x')", (task_id,))
            holder["conn"].execute(
                "INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at) "
                "VALUES (?, ?, ?, 'haiku', 'low', 'running', '2026-01-01T00:00:00Z')",
                (f"run-{node}-{len(holder['runs'])}", task_id, NODE_AGENT[node]))
            holder["conn"].commit()
            holder["runs"].append(node)

    def implementer_hook(task_id):                  # el run del implementer termina bien
        holder["conn"].execute("UPDATE runs SET status='ok', finished_at='2026-01-01T00:00:09Z' "
                               "WHERE task_id=? AND agent_name='frontend_implementer' AND status='running'", (task_id,))
        holder["conn"].commit()

    holder.update(conn=None, runs=[])
    return Behavior(start_hook=start_hook, implementer_hook=implementer_hook, delays={inflight_node: 60.0}), holder


async def crash(k, node):
    """Arranca el scheduler, espera a que `node` esté en vuelo y mata todo (sin cerrar nada limpiamente)."""
    t = asyncio.create_task(k.sched.run_until_idle())
    for _ in range(300):
        if k.log.count(node) >= 1:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    for task in asyncio.all_tasks():
        if task.get_coro().__qualname__.endswith("_drive") or task is t:
            task.cancel()
    await asyncio.gather(*[x for x in asyncio.all_tasks() if x.get_coro().__qualname__.endswith("_drive")] + [t],
                         return_exceptions=True)


class GraphRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lock = InstanceLock(Path(self.tmp.name) / "i.lock").acquire()

    async def asyncTearDown(self):
        self.lock.release()
        self.tmp.cleanup()

    def parts(self, conn):
        return dict(interruption_guard=make_interruption_guard(conn))

    def new_scheduler(self, k):
        rec = Recovery(k.conn, writes_of=lambda a: a == "frontend_implementer", instance_lock=self.lock)
        return Scheduler(k.conn, k.app, k.cfg, recovery=rec)

    async def test_interrupted_writing_node_is_not_rerun_and_goes_to_human_intervention(self):
        b, holder = fixed_behavior("implementer")
        async with kit(b, parts=self.parts) as k:
            holder["conn"] = k.conn
            T.create_task(k.conn, "W", "metria", "con escritura")
            await k.sched.run_until_idle()                              # GATE-PLAN
            await approve_pending(k)
            await crash(k, "implementer")                               # cae con el implementer en vuelo
            self.assertEqual(k.log.count("implementer", "start"), 1)
            self.assertEqual(T.get_status(k.conn, "W"), "running")      # el proceso murió con la tarea 'running'
            b.delays.clear()

            k.sched = self.new_scheduler(k)                             # proceso nuevo: recupera y reanuda
            st = await k.sched.run_until_idle()
            self.assertEqual(st["W"], "waiting_gate")
            g = T.latest_gate(k.conn, "W")
            self.assertEqual((g[1], g[3]), ("HUMAN-INTERVENTION", "pending"))
            self.assertEqual(k.log.count("implementer", "start"), 1, "el implementer se reejecutó SOLO")
            self.assertEqual(k.log.count("implementer", "halt-interrupted"), 1)
            self.assertEqual(k.log.count("reviewer"), 0)
            runs = k.conn.execute("SELECT status FROM runs WHERE agent_name='frontend_implementer'").fetchall()
            self.assertEqual(runs, [("interrupted",)])
            snap = await k.app.aget_state({"configurable": {"thread_id": "W"}})
            self.assertIn("interrumpido (implementer)", snap.values["halt"])

            # La persona aprueba el reintento sabiendo que el worktree puede estar a medias: ahora sí se reejecuta.
            st = await run_to_completion(k)
            self.assertEqual(st["W"], "failed")                          # llega al release fail-closed de 9.4b (no publica)
            self.assertEqual(k.log.count("implementer", "start"), 2)
            snap = await k.app.aget_state({"configurable": {"thread_id": "W"}})
            self.assertEqual(snap.values["halt"], "")

    async def test_interrupted_read_only_node_is_rerun_automatically(self):
        b, holder = fixed_behavior("analista")
        async with kit(b, parts=self.parts) as k:
            holder["conn"] = k.conn
            T.create_task(k.conn, "R", "metria", "solo lectura")
            await crash(k, "analista")                                  # cae con el analista en vuelo
            self.assertEqual(k.log.count("analista", "start"), 1)
            b.delays.clear()
            k.sched = self.new_scheduler(k)
            st = await k.sched.run_until_idle()
            self.assertEqual(st["R"], "waiting_gate")
            self.assertEqual(T.latest_gate(k.conn, "R")[1], "GATE-PLAN")       # llegó al gate normal
            self.assertEqual(k.log.count("analista", "start"), 2)              # se reejecutó (S7)
            self.assertEqual([r[0] for r in k.conn.execute(
                "SELECT status FROM runs WHERE agent_name='analista' ORDER BY id")], ["interrupted", "running"])

    async def test_without_recovery_wired_runs_stay_running(self):
        """Control: sin Recovery el run huérfano no se marca (por eso la producción lo exige)."""
        b, holder = fixed_behavior("analista")
        async with kit(b, parts=self.parts) as k:
            holder["conn"] = k.conn
            T.create_task(k.conn, "R", "metria", "x")
            await crash(k, "analista")
            b.delays.clear()
            k.sched = Scheduler(k.conn, k.app, k.cfg)
            await k.sched.run_until_idle()
            self.assertEqual(k.conn.execute("SELECT status FROM runs ORDER BY id LIMIT 1").fetchone()[0], "running")


if __name__ == "__main__":
    unittest.main()
