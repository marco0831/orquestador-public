import copy
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from orquestador.config.scheduler import load_scheduler
from orquestador.db.domain import init_db
from orquestador.errors import ConfigError
from orquestador.runner.runner import ClaudeRunner
from orquestador.runner.spec import LaunchSpec
from orquestador.spend import BudgetExceeded, SpendGuard

CONFIG = Path(__file__).resolve().parents[1] / "config"
FAKE = str(Path(__file__).parent / "fake_claude.py")


def add_run(conn, rid, task, cost, started_at, alias="haiku"):
    conn.execute("INSERT OR IGNORE INTO tasks (id, repo_short, title, status, created_at, "
                 "updated_at) VALUES (?, 'm', 't', 'running', 'x', 'x')", (task,))
    conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, "
                 "started_at) VALUES (?, ?, 'a', ?, 'low', 'ok', ?)", (rid, task, alias, started_at))
    conn.execute("INSERT INTO costs (run_id, model_id, cost_usd) VALUES (?, 'm', ?)", (rid, cost))
    conn.commit()


def utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SpendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "d.sqlite")
        self.cfg = load_scheduler(CONFIG / "scheduler.toml").spend

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def now_local(self):
        return datetime.now().astimezone()

    def test_config_values(self):
        self.assertIsNone(self.cfg.per_task_usd)          # ADR 0039: sin tope por tarea
        self.assertIsNone(self.cfg.global_daily_usd)      # ADR 0039: sin tope diario
        self.assertEqual(self.cfg.alerta_diaria_usd, 200.0)
        self.assertEqual(self.cfg.reserve_usd, {"haiku": 0.05, "sonnet": 0.40, "opus": 0.80})
        self.assertEqual(load_scheduler(CONFIG / "scheduler.toml").scheduler.max_retries, 3)
        self.assertEqual(load_scheduler(CONFIG / "scheduler.toml").scheduler.max_concurrent_tasks, 2)

    def test_no_per_task_cap_so_a_big_task_spend_never_blocks(self):
        """ADR 0039: sin tope por tarea, ni siquiera con gasto alto, lanzar no se bloquea."""
        add_run(self.conn, "r1", "t1", 4.58, utc(self.now_local()))
        g = SpendGuard(self.conn, self.cfg)
        g.check("t1", "haiku")
        g.check("t1", "sonnet")
        g.check("t1", "opus")

    def test_other_task_not_affected_by_task_cap(self):
        add_run(self.conn, "r1", "t1", 4.99, utc(self.now_local()))
        SpendGuard(self.conn, self.cfg).check("t2", "sonnet")

    def test_daily_cap_blocks_across_tasks_when_configured(self):
        """El tope diario sigue existiendo si se configura explícitamente (ADR 0039 solo quita el valor por defecto)."""
        add_run(self.conn, "r1", "t1", 4.0, utc(self.now_local()))
        add_run(self.conn, "r2", "t2", 4.0, utc(self.now_local()))
        add_run(self.conn, "r3", "t3", 4.0, utc(self.now_local()))
        add_run(self.conn, "r4", "t4", 4.0, utc(self.now_local()))
        add_run(self.conn, "r5", "t5", 8.9, utc(self.now_local()))   # 24.9 hoy
        g = SpendGuard(self.conn, self.cfg.model_copy(update={"global_daily_usd": 25.0}))
        with self.assertRaises(BudgetExceeded) as c:
            g.check("nueva", "sonnet")                                # 24.9 + 0.40 > 25
        self.assertEqual(c.exception.scope, "diario")

    def test_daily_cap_resets_on_date_change(self):
        capped = self.cfg.model_copy(update={"global_daily_usd": 25.0})
        ayer = self.now_local() - timedelta(days=1)
        for i in range(5):
            add_run(self.conn, f"y{i}", f"ty{i}", 5.0, utc(ayer))     # 25.0 ayer
        today = self.now_local().date()
        hoy = SpendGuard(self.conn, capped, today=lambda: today)
        hoy.check("nueva", "opus")                                    # hoy no cuenta lo de ayer
        self.assertEqual(hoy.daily_spent(), 0.0)
        ayer_guard = SpendGuard(self.conn, capped, today=lambda: today - timedelta(days=1))
        with self.assertRaises(BudgetExceeded):                       # el mismo gasto, visto ayer
            ayer_guard.check("nueva", "haiku")

    def test_day_boundary_is_local_midnight(self):
        from orquestador.spend import local_day_bounds_utc
        lo, hi = local_day_bounds_utc(date(2026, 11, 14))
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        span = datetime.strptime(hi, fmt) - datetime.strptime(lo, fmt)
        self.assertEqual(span, timedelta(hours=24))
        tz = datetime.now().astimezone().tzinfo
        local_lo = datetime.strptime(lo, fmt).replace(tzinfo=timezone.utc).astimezone(tz)
        self.assertEqual((local_lo.hour, local_lo.minute), (0, 0))

    def test_invalid_scheduler_configs(self):
        import tomllib
        with open(CONFIG / "scheduler.toml", "rb") as f:
            base = tomllib.load(f)
        from orquestador.config.scheduler import SchedulerConfig
        from pydantic import ValidationError
        bad = copy.deepcopy(base)
        del bad["spend"]["reserve_usd"]["opus"]
        with self.assertRaises(ValidationError):
            SchedulerConfig.model_validate(bad)
        bad = copy.deepcopy(base)
        bad["scheduler"]["max_concurrent_tasks"] = 0
        with self.assertRaises(ValidationError):
            SchedulerConfig.model_validate(bad)
        with self.assertRaises(ConfigError):
            load_scheduler(CONFIG / "no-existe.toml")


class RunnerGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_guard_blocks_before_launch_no_run_created(self):
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "d.sqlite")
            cfg = load_scheduler(CONFIG / "scheduler.toml").spend.model_copy(update={"global_daily_usd": 5.0})
            add_run(conn, "r0", "t1", 4.9, utc(datetime.now().astimezone()))
            import sys
            runner = ClaudeRunner(conn, Path(d) / "logs", sys.executable, (FAKE,),
                                  guard=SpendGuard(conn, cfg))
            spec = LaunchSpec(task_id="t1", agent_name="analista", model_alias="sonnet",
                              effort="low", prompt="x", cwd=Path(d), tools=["Read"],
                              allowed_tools=["Read"], extra_env={"FAKE_MODE": "ok"})
            before = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
            with self.assertRaises(BudgetExceeded):
                await runner.run(spec)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], before)
            self.assertFalse((Path(d) / "logs").exists())             # ni siquiera se creó el log
            conn.close()

    async def test_guard_allows_when_under_cap(self):
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "d.sqlite")
            cfg = load_scheduler(CONFIG / "scheduler.toml").spend
            import sys
            runner = ClaudeRunner(conn, Path(d) / "logs", sys.executable, (FAKE,),
                                  guard=SpendGuard(conn, cfg))
            spec = LaunchSpec(task_id="t1", agent_name="analista", model_alias="haiku",
                              effort="low", prompt="x", cwd=Path(d), tools=["Read"],
                              allowed_tools=["Read"], extra_env={"FAKE_MODE": "ok"})
            out = await runner.run(spec)
            self.assertEqual(out.status, "ok")
            conn.close()


if __name__ == "__main__":
    unittest.main()
