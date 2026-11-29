"""C3.1 de la Fase C: concurrencia de tareas con agentes REALES sobre `fake_claude` (nada gasta), por el grafo de producción:
dos y tres tareas simultáneas, límite de concurrencia, bloqueos de archivos entre tareas que tocan el mismo archivo, `prepare_worktree`
sin congelar el bucle de eventos y cancelación a medias. Si estas pruebas pasan completas, se autoriza el run real concurrente (C3.2)."""
import asyncio
import time
import unittest

from orquestador.db import tasks as T
from tests import realkit as K
from tests.graphkit import approve_pending
from tests.test_real_agents import exp_script

A = [{"id": f"T-{i}", "mode": "analysis", "max_usd": 2.0} for i in (1, 2, 3)]
E = [{"id": f"T-{i}", "mode": "experiment", "max_usd": 2.0} for i in (1, 2)]


def gate_of(r, tid):
    g = T.latest_gate(r.k.conn, tid)
    return g[1] if g else None


class TwoAndThreeTasksTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_simultaneous_analysis_tasks_both_reach_gate_plan_with_their_own_worktree(self):
        async with K.real_kit(exp_script(), tasks=A[:2], limit=2, barrier=2) as r:   # barrera: los dos runs están EN VUELO a la vez (sin retardo arbitrario)
            peak = {"max": 0}
            orig = r.guard.reserve

            def spy(*a, **k):
                t = orig(*a, **k)
                peak["max"] = max(peak["max"], len(r.guard._inflight))
                return t

            r.guard.reserve = spy
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], st["T-2"]), ("waiting_gate", "waiting_gate"))
            self.assertEqual((gate_of(r, "T-1"), gate_of(r, "T-2")), ("GATE-PLAN", "GATE-PLAN"))
            self.assertEqual(r.k.sched.max_seen_running, 2)           # de verdad corrieron a la vez
            self.assertEqual(peak["max"], 2)                          # con dos runs de agente en vuelo al mismo tiempo
            self.assertEqual(r.k.sched.errors, {})                    # ningún error de SQLite entre hilos ni de otra índole
            paths = {tid: T.get_meta(r.k.conn, tid).worktree_path for tid in ("T-1", "T-2")}
            self.assertEqual(len(set(paths.values())), 2)             # un worktree por tarea
            self.assertEqual({T.get_meta(r.k.conn, t).branch for t in ("T-1", "T-2")}, {"orq/exp-t-1", "orq/exp-t-2"})
            self.assertEqual(r.guard.inflight(), 0)
            self.assertEqual(r.k.conn.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0], 0)

    async def test_three_tasks_respect_the_concurrency_limit_and_all_finish(self):
        async with K.real_kit(exp_script(), tasks=A, limit=2, barrier=2) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual([st[t] for t in ("T-1", "T-2", "T-3")], ["waiting_gate"] * 3)
            self.assertEqual(r.k.sched.max_seen_running, 2)           # nunca más de 2 a la vez
            self.assertEqual(r.k.sched.errors, {})
            await approve_pending(r.k)
            st = await r.k.sched.run_until_idle()
            self.assertEqual([st[t] for t in ("T-1", "T-2", "T-3")], ["done"] * 3)

    async def test_a_tight_run_cap_makes_the_second_task_wait_instead_of_failing(self):
        cheap = exp_script(analista=[{"output": K.analyst_out(), "cost": 0.01}], ux_validator=[{"output": K.ux_out(), "cost": 0.01}])
        # ADR 0038: con el analista en opus (reserva 0.80) se fija una reserva de 0.60 para los tres agentes previos al gate: dos en vuelo
        # (1.20) no caben en 1.00; en fila sí (0.60 + lo gastado).
        tight = {"global_daily_usd": 1.0, "reserve_by_agent_usd": {"explorador": 0.6, "analista": 0.6, "ux_validator": 0.6}}
        async with K.real_kit(cheap, tasks=A[:2], limit=2, claude_delay_s=0.3, spend=tight) as r:
            peak = {"max": 0}
            orig = r.guard.reserve

            def spy(*a, **k):
                t = orig(*a, **k)
                peak["max"] = max(peak["max"], len(r.guard._inflight))
                return t

            r.guard.reserve = spy
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], st["T-2"]), ("waiting_gate", "waiting_gate"))   # ninguna falló: la segunda esperó
            self.assertEqual(r.k.sched.errors, {})
            self.assertEqual(peak["max"], 1)                                             # y nunca hubo dos runs en vuelo


class SameRepoGitTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_tasks_of_the_same_repo_never_run_git_fetch_or_worktree_add_at_the_same_time(self):
        async with K.real_kit(exp_script(), tasks=A[:2], limit=2) as r:
            active = {"now": 0, "max": 0}
            real_fetch = r.rm.fetch

            def slow_fetch(short):                                 # solapar las dos preparaciones si nada las serializa
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
                time.sleep(0.3)
                try:
                    return real_fetch(short)
                finally:
                    active["now"] -= 1

            r.rm.fetch = slow_fetch
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], st["T-2"]), ("waiting_gate", "waiting_gate"))
            self.assertEqual(active["max"], 1)                     # el candado por repo las serializó
            self.assertEqual(r.k.sched.errors, {})


class SharedFilesTests(unittest.IsolatedAsyncioTestCase):
    async def test_two_experiments_planning_the_same_file_serialize_through_file_locks(self):
        script = exp_script()
        async with K.real_kit(script, tasks=E, limit=2) as r:
            await r.k.sched.run_until_idle()
            await approve_pending(r.k)                                     # GATE-PLAN de las dos (ambas planean src/a.ts)
            st = await r.k.sched.run_until_idle()
            states = sorted((st["T-1"], st["T-2"]))
            self.assertEqual(states, ["waiting_gate", "waiting_lock"])     # una sigue; la otra espera los bloqueos
            first = "T-1" if st["T-1"] == "waiting_gate" else "T-2"
            second = "T-2" if first == "T-1" else "T-1"
            self.assertEqual(gate_of(r, first), "GATE-CIERRE")
            await approve_pending(r.k, only={first})                       # la primera se cierra y libera sus bloqueos
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st[first], st[second]), ("done", "waiting_gate"))
            self.assertEqual(gate_of(r, second), "GATE-CIERRE")


class EventLoopAndCancellationTests(unittest.IsolatedAsyncioTestCase):
    async def test_prepare_worktree_does_not_freeze_the_event_loop(self):
        async with K.real_kit(exp_script(), tasks=A[:1], limit=1) as r:
            real_fetch = r.rm.fetch

            def slow_fetch(short):                                         # fetch lento, bloqueante, EN UN HILO
                time.sleep(0.7)
                return real_fetch(short)

            r.rm.fetch = slow_fetch
            gaps: list[float] = []

            async def ticker():
                last = time.monotonic()
                while True:
                    await asyncio.sleep(0.05)
                    now = time.monotonic()
                    gaps.append(now - last)
                    last = now

            t = asyncio.create_task(ticker())
            t0 = time.monotonic()
            await r.k.sched.run_until_idle()
            t.cancel()
            self.assertGreaterEqual(time.monotonic() - t0, 0.7)            # el fetch lento sí ocurrió
            self.assertLess(max(gaps), 0.4)                                # y el bucle siguió respondiendo mientras tanto

    async def test_cancelling_mid_run_kills_the_agent_and_leaves_nothing_in_flight(self):
        async with K.real_kit(exp_script(), tasks=A[:2], limit=2, claude_delay_s=30) as r:
            t = asyncio.create_task(r.k.sched.run_until_idle())
            for _ in range(400):                                           # esperar a que haya agentes en vuelo
                if r.guard.inflight() > 0 and r.k.conn.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0] >= 2:
                    break
                await asyncio.sleep(0.05)
            self.assertGreaterEqual(r.k.conn.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0], 2)
            t.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t
            self.assertEqual(r.guard.inflight(), 0)                        # reservas liberadas
            self.assertEqual(r.k.conn.execute("SELECT COUNT(*) FROM runs WHERE status='running'").fetchone()[0], 0)
            self.assertEqual({x[0] for x in r.k.conn.execute("SELECT status FROM runs")}, {"cancelled"})


if __name__ == "__main__":
    unittest.main()
