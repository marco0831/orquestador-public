"""C1/C2 de la Fase C: reservas por agente y RESERVAS EN VUELO EN MEMORIA (sin migración; el candado de instancia garantiza un solo
orquestador y la recuperación mata los runs huérfanos tras una caída). Con tareas simultáneas, dos lanzamientos no pueden pasar el freno a
la vez: si el tope salta SOLO por lo que otro run tiene en vuelo, el lanzamiento ESPERA; un tope real (lo gastado) lanza."""
import asyncio
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

from orquestador.config.scheduler import load_scheduler
from orquestador.db.domain import init_db
from orquestador.runner.runner import ClaudeRunner
from orquestador.runner.spec import LaunchSpec
from orquestador.spend import BudgetExceeded, SpendGuard
from tests.test_spend import CONFIG, FAKE, add_run, utc
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]


def cfg_with(**spend):
    c = load_scheduler(CONFIG / "scheduler.toml").spend
    return c.model_copy(update=spend)


class InflightGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "d.sqlite")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def guard(self, **spend):
        return SpendGuard(self.conn, cfg_with(**spend))

    def test_the_second_launch_is_blocked_by_the_first_ones_reservation_for_the_run_cap(self):
        g = self.guard()
        g.begin_run(0.5)                                         # sonnet reserva 0.40: cabe UN lanzamiento, no dos
        t1 = g.reserve("A", "sonnet")
        with self.assertRaises(BudgetExceeded) as c:
            g.reserve("B", "sonnet")
        self.assertEqual((c.exception.scope, c.exception.transient), ("de esta ejecución", True))
        g.release(t1)
        g.release(g.reserve("B", "sonnet"))                      # liberada la primera, cabe

    def test_without_a_per_task_cap_inflight_runs_of_one_task_never_block(self):
        """ADR 0039: sin tope por tarea, dos reservas de la misma tarea caben (no hay ámbito 'por tarea')."""
        g = self.guard()
        for tid in ("A", "B"):
            self.conn.execute("INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at, max_usd) "
                              "VALUES (?, 'm', 't', 'running', 'x', 'x', 0.5)", (tid,))
        self.conn.commit()
        ta = g.reserve("A", "sonnet")
        tb = g.reserve("A", "sonnet")
        g.release(tb)
        g.release(ta)
        g.release(g.reserve("B", "sonnet"))

    def test_the_daily_cap_counts_every_inflight_run(self):
        g = self.guard(global_daily_usd=0.5)
        t1 = g.reserve("A", "sonnet")
        with self.assertRaises(BudgetExceeded) as c:
            g.reserve("B", "sonnet")
        self.assertEqual(c.exception.scope, "diario")
        g.release(t1)

    def test_a_real_cap_is_not_transient_and_wins_over_a_transient_one(self):
        g = self.guard(global_daily_usd=0.5)
        add_run(self.conn, "r1", "A", 0.45, utc(datetime.now().astimezone()))      # lo GASTADO ya no deja cupo para sonnet
        with self.assertRaises(BudgetExceeded) as c:
            g.reserve("A", "sonnet")
        self.assertFalse(c.exception.transient)
        self.assertEqual(g.inflight(), 0)                                           # un lanzamiento rechazado no reserva nada

    def test_a_reserve_that_does_not_fit_even_alone_is_never_transient(self):
        g = self.guard(global_daily_usd=0.3)                     # opus reserva 0.80 > 0.30
        with self.assertRaises(BudgetExceeded) as c:
            g.reserve("A", "opus")
        self.assertFalse(c.exception.transient)

    def test_release_is_idempotent_and_unknown_tokens_are_ignored(self):
        g = self.guard()
        t = g.reserve("A", "haiku")
        g.release(t), g.release(t), g.release(999)
        self.assertEqual(g.inflight(), 0)


class PerAgentReserveTests(unittest.TestCase):
    def test_the_agent_reserve_wins_over_the_model_one_and_missing_agents_fall_back(self):
        cfg = cfg_with(reserve_by_agent_usd={"analista": 0.10})
        g = SpendGuard(init_db(Path(tempfile.mkdtemp()) / "d.sqlite"), cfg)
        self.assertEqual((g.reserve_for("sonnet", "analista"), g.reserve_for("sonnet", "ux_validator"), g.reserve_for("sonnet")),
                         (0.10, cfg.reserve_usd["sonnet"], cfg.reserve_usd["sonnet"]))

    def test_the_real_config_only_calibrates_known_agents_above_the_minimum_sample(self):
        from orquestador.config.models import load_models
        spend = load_scheduler(CONFIG / "scheduler.toml").spend
        models = load_models(CONFIG / "models.toml")
        self.assertTrue(set(spend.reserve_by_agent_usd) <= set(models.agents))
        self.assertEqual(spend.reserve_by_agent_usd, {})          # ADR 0038: la del analista (sonnet) se retiró; rige la de opus hasta recalibrar
        for agent, v in spend.reserve_by_agent_usd.items():                         # nunca por encima de la reserva de su modelo
            self.assertLessEqual(v, spend.reserve_usd[models.agents[agent].alias])

    def test_invalid_agent_reserves_are_refused(self):
        from pydantic import ValidationError
        from orquestador.config.scheduler import SpendSection
        for bad in ({"analista": 0}, {"analista": -1}):
            with self.assertRaises(ValidationError):
                SpendSection.model_validate({**cfg_with().model_dump(), "reserve_by_agent_usd": bad})


class CalibrationScriptTests(unittest.TestCase):
    def load(self):
        spec = importlib.util.spec_from_file_location("calibracion", ROOT / "scripts" / "etapa7_calibracion.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    def test_the_rule_needs_three_samples_and_doubles_the_observed_maximum(self):
        m = self.load()
        self.assertEqual(m.recommend([0.17, 0.14], 0.40)[0], 0.40)                  # 2 corridas: se mantiene
        self.assertEqual(m.recommend([0.17, 0.14, 0.176], 0.40)[0], 0.36)           # 2 x 0.176 = 0.352 -> 0.36
        self.assertEqual(m.recommend([0.30, 0.10, 0.10], 0.80)[0], 0.60)
        self.assertEqual(m.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.95), 10)

    def test_it_reads_the_database_read_only_and_ignores_stub_and_failed_runs(self):
        m = self.load()
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "d.sqlite")
            conn.execute("INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at, mode) "
                         "VALUES ('R', 'm', 't', 'done', 'x', 'x', 'analysis'), ('F', 'm', 't', 'done', 'x', 'x', 'full')")
            for rid, task, status, cost in (("1", "R", "ok", 0.2), ("2", "R", "error", 0.0), ("3", "F", "ok", 0.9)):
                conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, finished_at) "
                             "VALUES (?, ?, 'analista', 'sonnet', 'low', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:10Z')",
                             (rid, task, status))
                conn.execute("INSERT INTO costs (run_id, model_id, cost_usd, input_tokens, output_tokens) VALUES (?, 'm', ?, 1, 2)", (rid, cost))
            conn.commit()
            conn.close()
            ro = sqlite3_ro(Path(d) / "d.sqlite")
            try:
                data = m.collect(ro)
            finally:
                ro.close()
            self.assertEqual(data["analista"]["costs"], [0.2])                       # el error sin costo y la tarea `full` no cuentan
            self.assertEqual(data["analista"]["secs"], [10.0])


def sqlite3_ro(path):
    import sqlite3
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


# ============================ el runner con runs simultáneos ===================================================================
class ConcurrentRunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = init_db(self.dir / "d.sqlite")
        self.guard = SpendGuard(self.conn, load_scheduler(CONFIG / "scheduler.toml").spend)
        self.runner = ClaudeRunner(self.conn, self.dir / "logs", sys.executable, (FAKE,), guard=self.guard)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def spec(self, task, delay="0.6"):
        return LaunchSpec(task_id=task, agent_name="ux_validator", model_alias="sonnet", effort="low", prompt="hola", cwd=self.dir,
                          tools=["Read"], allowed_tools=["Read"], extra_env={"FAKE_DELAY_S": delay})

    def spy_peak(self) -> dict:
        """Registra el máximo de reservas SIMULTÁNEAS en el SpendGuard."""
        peak = {"max": 0}
        orig = self.guard.reserve

        def spy(*a, **k):
            t = orig(*a, **k)
            peak["max"] = max(peak["max"], len(self.guard._inflight))
            return t

        self.guard.reserve = spy
        return peak

    async def test_two_simultaneous_tasks_with_a_tight_cap_the_second_waits_and_never_overlaps(self):
        self.guard.begin_run(0.5)                                # solo cabe un run en vuelo (sonnet reserva 0.40)
        peak = self.spy_peak()
        a, b = await asyncio.gather(self.runner.run(self.spec("A")), self.runner.run(self.spec("B")))
        self.assertEqual((a.status, b.status), ("ok", "ok"))      # la segunda ESPERÓ (no falló) y corrió después
        self.assertEqual(peak["max"], 1)                           # nunca hubo dos reservas a la vez
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM runs WHERE status='ok'").fetchone()[0], 2)
        self.assertEqual(self.guard.inflight(), 0)

    async def test_without_a_tight_cap_the_two_runs_overlap(self):
        peak = self.spy_peak()
        a, b = await asyncio.gather(self.runner.run(self.spec("A")), self.runner.run(self.spec("B")))
        self.assertEqual((a.status, b.status), ("ok", "ok"))
        self.assertEqual(peak["max"], 2)                           # con holgura, los dos corren a la vez

    async def test_a_real_cap_does_not_wait_it_raises_without_creating_a_run(self):
        add_run(self.conn, "r0", "A", 4.9, utc(datetime.now().astimezone()))        # diario (configurado): 4.9 + 0.40 > 5.00
        self.runner.guard = SpendGuard(self.conn, cfg_with(global_daily_usd=5.0))
        with self.assertRaises(BudgetExceeded) as c:
            await self.runner.run(self.spec("A"))
        self.assertEqual(c.exception.scope, "diario")
        self.assertFalse(c.exception.transient)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM runs WHERE task_id='A'").fetchone()[0], 1)

    async def test_cancelling_while_the_process_is_being_created_leaves_no_running_run(self):
        """Defecto visto en la suite completa (intermitente): una cancelación justo durante `create_subprocess_exec` dejaba el run
        'running' para siempre. Aquí la creación se bloquea a propósito para provocarlo siempre."""
        from unittest import mock
        started = asyncio.Event()

        async def never(*a, **k):
            started.set()
            await asyncio.Event().wait()

        with mock.patch("asyncio.create_subprocess_exec", never):
            t = asyncio.create_task(self.runner.run(self.spec("A")))
            await asyncio.wait_for(started.wait(), 10)
            t.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t
        self.assertEqual(self.conn.execute("SELECT status FROM runs WHERE task_id='A'").fetchone()[0], "cancelled")
        self.assertEqual(self.guard.inflight(), 0)

    async def test_the_reservation_is_released_on_error_and_on_cancellation(self):
        bad = self.spec("A").model_copy(update={"cwd": self.dir / "no-existe"})
        with self.assertRaises(Exception):
            await self.runner.run(bad)                            # el proceso no arranca
        self.assertEqual(self.guard.inflight(), 0)
        t = asyncio.create_task(self.runner.run(self.spec("B", delay="30")))
        for _ in range(100):
            if self.guard.inflight():
                break
            await asyncio.sleep(0.05)
        self.assertGreater(self.guard.inflight(), 0)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        self.assertEqual(self.guard.inflight(), 0)
        self.assertEqual(self.conn.execute("SELECT status FROM runs WHERE task_id='B'").fetchone()[0], "cancelled")


if __name__ == "__main__":
    unittest.main()
