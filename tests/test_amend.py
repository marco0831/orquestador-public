"""ADR 0036: `orq tasks amend` cambia el requerimiento sin cambiar el id."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orquestador.amend import amend_task
from orquestador.db import tasks as T
from orquestador.errors import OrchestratorError
from orquestador.requirements import requirement_path, sha256_text, store_requirement
from tests.graphkit import approve_pending, kit


class AmendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    async def asyncTearDown(self):
        self._tmp.cleanup()

    async def test_amend_at_gate_plan_keeps_id_and_restarts(self):
        async with kit() as k:
            old = store_requirement("A", "v1", self.home)
            T.create_task(k.conn, "A", "metria", "a", requirement_sha256=old)
            await k.sched.run_until_idle()
            self.assertEqual(T.get_status(k.conn, "A"), "waiting_gate")
            sha = await amend_task(k.conn, k.saver, "A", "v2 con cambios", "p", self.home)
            self.assertEqual(sha, sha256_text("v2 con cambios"))
            self.assertEqual(T.get_status(k.conn, "A"), "pending")
            self.assertEqual(T.get_meta(k.conn, "A").requirement_sha256, sha)
            g = T.latest_gate(k.conn, "A")
            self.assertEqual((g[1], g[3], g[4]), ("GATE-PLAN", "rejected", "amend:p"))
            self.assertIsNone(await k.saver.aget_tuple({"configurable": {"thread_id": "A"}}))
            self.assertEqual(requirement_path("A", self.home).read_text(encoding="utf-8"), "v2 con cambios")
            self.assertEqual(requirement_path("A", self.home).with_name(f"A.prev-{old[:8]}.md").read_text(encoding="utf-8"), "v1")
            await k.sched.run_until_idle()                                  # arranca de cero: nuevo GATE-PLAN pendiente
            g2 = T.latest_gate(k.conn, "A")
            self.assertEqual((g2[1], g2[3]), ("GATE-PLAN", "pending"))
            self.assertNotEqual(g2[0], g[0])

    async def test_amend_pending_task(self):
        async with kit() as k:
            store_requirement("P", "v1", self.home)
            T.create_task(k.conn, "P", "metria", "p")
            await amend_task(k.conn, k.saver, "P", "v2", "p", self.home)
            self.assertEqual(T.get_status(k.conn, "P"), "pending")

    async def test_refused_after_plan_approved(self):
        async with kit() as k:
            store_requirement("B", "v1", self.home)
            T.create_task(k.conn, "B", "metria", "b")
            await k.sched.run_until_idle()
            await approve_pending(k)
            await k.sched.run_until_idle()
            with self.assertRaises(OrchestratorError):
                await amend_task(k.conn, k.saver, "B", "v2", "p", self.home)
            self.assertEqual(requirement_path("B", self.home).read_text(encoding="utf-8"), "v1")

    async def test_unknown_task(self):
        async with kit() as k:
            with self.assertRaises(OrchestratorError):
                await amend_task(k.conn, k.saver, "X", "v2", "p", self.home)


if __name__ == "__main__":
    unittest.main()
