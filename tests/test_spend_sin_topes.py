"""ADR 0039: sin topes por tarea ni diarios; el gasto se registra y no frena; el AVISO diario (`alerta_diaria_usd`) avisa una vez al día
y jamás bloquea ni tumba un run. Base temporal en memoria: nunca toca la base real."""
import unittest
from datetime import date
from types import SimpleNamespace

from orquestador.config.scheduler import SpendSection
from orquestador.db import domain
from orquestador.spend import SpendGuard, local_day_bounds_utc

DAY1 = date(2026, 11, 20)
DAY2 = date(2026, 11, 21)
RESERVE = {"haiku": 0.05, "sonnet": 0.40, "opus": 0.80}


class FakeNotifier:
    def __init__(self, fail: bool = False):
        self.sent: list[str] = []
        self.fail = fail

    def send_text(self, text):
        if self.fail:
            raise RuntimeError("ntfy caído")
        self.sent.append(text)


def spend_cfg(alerta=200.0, per_task=None, daily=None):
    return SpendSection(per_task_usd=per_task, global_daily_usd=daily, alerta_diaria_usd=alerta, reserve_usd=RESERVE)


def add_task(conn, tid="T1"):
    conn.execute("INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at) "
                 "VALUES (?, 'metria', 't', 'pending', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')", (tid,))


def add_cost(conn, day: date, usd: float, rid: str, tid: str = "T1"):
    """Un run que empezó a mediodía del día local `day` con un costo de `usd`."""
    started = local_day_bounds_utc(day)[0]          # medianoche local en UTC: el run cae dentro de ese día local
    conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at) "
                 "VALUES (?, ?, 'analista', 'sonnet', 'medium', 'ok', ?)", (rid, tid, started))
    conn.execute("INSERT INTO costs (run_id, model_id, cost_usd) VALUES (?, 'claude-sonnet-5-5', ?)", (rid, usd))
    conn.commit()


class SpendBase(unittest.TestCase):
    def setUp(self):
        self.conn = domain.init_db(":memory:")
        add_task(self.conn)
        self.today = DAY1
        self.notifier = FakeNotifier()
        self.n = 0

    def guard(self, cfg=None):
        return SpendGuard(self.conn, cfg or spend_cfg(), today=lambda: self.today, notifier=self.notifier)

    def cost(self, usd, day=None):
        self.n += 1
        add_cost(self.conn, day or self.today, usd, f"R{self.n}")

    def alerts(self):
        return self.conn.execute("SELECT day FROM spend_alerts ORDER BY day").fetchall()


class SinTopesTests(SpendBase):
    def test_task_cap_is_none_even_with_tasks_max_usd(self):
        self.conn.execute("UPDATE tasks SET max_usd = 1.0 WHERE id = 'T1'")
        self.assertIsNone(self.guard().task_cap("T1"))

    def test_spend_far_above_old_caps_never_blocks_a_launch(self):
        self.cost(5000.0)                                   # muy por encima de los antiguos 5 USD por tarea y 25 diarios
        g = self.guard(spend_cfg(alerta=None, per_task=None, daily=None))
        token = g.reserve("T1", "sonnet", "analista")       # no lanza
        g.release(token)

    def test_a_configured_daily_cap_still_blocks_when_set(self):
        """Los topes siguen funcionando si se configuran de nuevo: quitarlos es solo cuestión de configuración."""
        from orquestador.spend import BudgetExceeded
        self.cost(30.0)
        with self.assertRaises(BudgetExceeded):
            self.guard(spend_cfg(alerta=None, daily=25.0)).check("T1", "sonnet", "analista")

    def test_cost_is_recorded_in_costs_without_limits(self):
        self.conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at) "
                          "VALUES ('RX', 'T1', 'analista', 'sonnet', 'medium', 'running', ?)",
                          (local_day_bounds_utc(self.today)[0],))
        result = SimpleNamespace(init_model_id="claude-sonnet-5-5", model_usage=[SimpleNamespace(
            model_id="claude-sonnet-5-5", cost_usd=12.5, input_tokens=1, output_tokens=1,
            cache_read_tokens=0, cache_creation_tokens=0)])
        domain.finish_run(self.conn, "RX", "ok", 0, result)
        g = self.guard(spend_cfg(alerta=None))
        self.assertEqual(self.conn.execute("SELECT COUNT(*), SUM(cost_usd) FROM costs WHERE run_id='RX'").fetchone(), (1, 12.5))
        self.assertEqual(g.task_spent("T1"), 12.5)


class AvisoDiarioTests(SpendBase):
    def test_no_alert_below_threshold(self):
        self.cost(150.0)
        self.assertFalse(self.guard().after_cost())
        self.assertEqual(self.notifier.sent, [])

    def test_alert_fires_once_when_crossing_200(self):
        self.cost(150.0)
        g = self.guard()
        self.assertFalse(g.after_cost())
        self.cost(60.0)                                     # cruza 200 (total 210)
        self.assertTrue(g.after_cost())
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertIn("210.00", self.notifier.sent[0])

    def test_same_day_is_not_repeated(self):
        self.cost(210.0)
        g = self.guard()
        self.assertTrue(g.after_cost())
        self.cost(50.0)
        self.assertFalse(g.after_cost())
        self.assertFalse(g.after_cost())
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(len(self.alerts()), 1)

    def test_the_next_local_day_can_alert_again(self):
        self.cost(210.0)
        self.assertTrue(self.guard().after_cost())
        self.today = DAY2
        self.cost(205.0, day=DAY2)
        self.assertTrue(self.guard().after_cost())
        self.assertEqual(len(self.notifier.sent), 2)
        self.assertEqual([d for (d,) in self.alerts()], [DAY1.isoformat(), DAY2.isoformat()])

    def test_failing_ntfy_does_not_break_the_run_and_is_not_retried_the_same_day(self):
        self.cost(210.0)
        bad = FakeNotifier(fail=True)
        g = SpendGuard(self.conn, spend_cfg(), today=lambda: self.today, notifier=bad)
        self.assertTrue(g.after_cost())                     # el aviso se intentó; no lanza
        self.assertFalse(g.after_cost())
        self.assertEqual(len(self.alerts()), 1)

    def test_no_threshold_means_no_alert_and_no_table_write(self):
        self.cost(999.0)
        self.assertFalse(self.guard(spend_cfg(alerta=None)).after_cost())
        self.assertEqual(self.notifier.sent, [])

    def test_alert_without_notifier_is_still_marked_and_never_raises(self):
        self.cost(210.0)
        g = SpendGuard(self.conn, spend_cfg(), today=lambda: self.today, notifier=None)
        self.assertTrue(g.after_cost())
        self.assertEqual(len(self.alerts()), 1)


if __name__ == "__main__":
    unittest.main()
