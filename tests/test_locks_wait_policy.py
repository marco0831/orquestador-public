import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from orquestador.config.scheduler import LocksSection
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.locks import FileLockManager


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class WaitPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "d.sqlite")
        self.clock = Clock()
        for t in ("A", "B"):
            T.create_task(self.conn, t, "metria", t)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def _lm(self, **kw):
        return FileLockManager(self.conn, now=self.clock, **kw)

    def _waiting(self, lm, holder_status):
        lm.try_acquire("A", "metria", ["src/x.ts"])
        self.conn.execute("UPDATE tasks SET status=? WHERE id='A'", (holder_status,))
        self.conn.commit()
        self.assertTrue(lm.try_acquire("B", "metria", ["src/x.ts"]))   # B queda en lock_waits

    def test_config_zero_means_infinite(self):
        self.assertTrue(math.isinf(LocksSection(max_wait_minutes=0).max_wait_s))
        self.assertEqual(LocksSection(max_wait_minutes=2).max_wait_s, 120)
        self.assertFalse(LocksSection().wait_while_holder_active)   # opt-in: por defecto apagado (se activa en scheduler.toml)
        with self.assertRaises(ValueError):
            LocksSection(max_wait_minutes=-1)

    def test_zero_never_expires(self):
        lm = self._lm(max_wait_s=math.inf, wait_while_holder_active=False)
        self._waiting(lm, "failed")
        self.clock.advance(days=30)
        self.assertFalse(lm.waiting_expired("B"))

    def test_live_holder_does_not_expire(self):
        lm = self._lm(max_wait_s=3600, wait_while_holder_active=True)
        self._waiting(lm, "waiting_gate")
        self.clock.advance(minutes=59)
        self.assertFalse(lm.waiting_expired("B"))
        self.clock.advance(hours=5)
        self.assertFalse(lm.waiting_expired("B"))

    def test_terminal_holder_expires_after_cap(self):
        lm = self._lm(max_wait_s=3600, wait_while_holder_active=True)
        self._waiting(lm, "failed")
        self.clock.advance(minutes=59)
        self.assertFalse(lm.waiting_expired("B"))
        self.clock.advance(minutes=2)
        self.assertTrue(lm.waiting_expired("B"))

    def test_old_behavior_when_disabled(self):
        lm = self._lm(max_wait_s=3600, wait_while_holder_active=False)
        self._waiting(lm, "waiting_gate")
        self.clock.advance(minutes=61)
        self.assertTrue(lm.waiting_expired("B"))


if __name__ == "__main__":
    unittest.main()
