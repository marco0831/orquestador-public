"""10b.3/10b.5: auto GATE-CIERRE when_green."""
from __future__ import annotations

import unittest

from orquestador.auto_cierre import AUTO_USER, cierre_green
from orquestador.errors import GateError
from orquestador.gates_api import decide
from tests.graphkit import approve_pending, kit


class GreenTests(unittest.TestCase):
    def test_green_requires_no_halt_and_no_failed_results(self):
        self.assertTrue(cierre_green({"halt": "", "review_ok": True, "build": {"ok": True}, "results": {}}))
        self.assertFalse(cierre_green({"halt": "capa3: x"}))
        self.assertFalse(cierre_green({"halt": "", "build": {"ok": False}}))
        self.assertFalse(cierre_green({"halt": "", "unit_run": {"ok": False}}))
        self.assertFalse(cierre_green({"halt": "", "results": {"unit": {"status": "failed"}}}))
        self.assertFalse(cierre_green({"halt": "", "build": {"ok": True}, "results": {}}))  # sin review_ok
        self.assertFalse(cierre_green({"halt": "", "review_ok": False, "results": {}}))


class AutoDecideTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_rejects_non_cierre_and_wrong_user(self):
        from orquestador.graph.state import TaskState
        async with kit(sched_kw=lambda c: dict(initial_state=lambda tid: TaskState(task_id=tid, mode="experiment"))) as k:
            from orquestador.db import tasks as T
            T.create_task(k.conn, "A", "metria", "a")
            await k.sched.run_until_idle()
            with self.assertRaises(GateError):
                await decide(k.saver, k.conn, "A", "approved", tty_ok=False, user=AUTO_USER,
                             typed_prefix="0" * 8, auto=True)
            await approve_pending(k)  # GATE-PLAN
            await k.sched.run_until_idle()
            # Tras plan, implementer… hasta GATE-CIERRE o done según stubs
            g = T.latest_gate(k.conn, "A")
            if g and g[1] == "GATE-CIERRE" and g[3] == "pending":
                with self.assertRaises(GateError):
                    await decide(k.saver, k.conn, "A", "approved", tty_ok=False, user="otra",
                                 typed_prefix="0" * 8, auto=True)


if __name__ == "__main__":
    unittest.main()
