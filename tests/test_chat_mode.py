"""ADR 0035: modo chat (`[gates] chat`). Apagado = todo como antes; encendido = GATE-PLAN desde el chat y GATE-RELEASE automático en verde."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from orquestador.auto_cierre import AUTO_RELEASE_USER, AUTO_USERS, CHAT_PREFIX, release_blockers
from orquestador.cli import _parser as build_parser, _require_chat_mode
from orquestador.config.scheduler import GatesSection
from orquestador.db import tasks as T
from orquestador.errors import GateError
from orquestador.gates_api import decide, show_gate
from orquestador.scheduler import Scheduler
from tests.graphkit import approve_pending, kit

GREEN = {"review_ok": True, "build": {"ok": True}, "unit_run": {"ok": True}, "e2e_run": {"ok": True},
         "analysis": {"summary": "s", "risks": [], "adr": None}, "plan_files": ["src/app/a.ts"]}


class ConfigTest(unittest.TestCase):
    def test_default_is_off(self):
        self.assertFalse(GatesSection().chat)

    def test_require_chat_mode(self):
        with self.assertRaises(GateError):
            _require_chat_mode(SimpleNamespace(scheduler=SimpleNamespace(gates=GatesSection())))
        _require_chat_mode(SimpleNamespace(scheduler=SimpleNamespace(gates=GatesSection(chat=True))))

    def test_parser_flags(self):
        p = build_parser()
        self.assertTrue(p.parse_args(["run", "--real", "--chat", "--tasks", "A"]).chat)
        self.assertEqual(p.parse_args(["gate", "approve", "A", "--chat", "abcd1234"]).chat, "abcd1234")
        self.assertIsNone(p.parse_args(["gate", "approve", "A"]).chat)
        self.assertTrue(p.parse_args(["jira", "take", "S-1", "--repo", "staffpanel", "--mode", "full", "--chat"]).chat)

    def test_scheduler_adds_release_only_in_chat_mode(self):
        def gates(**kw):
            s = Scheduler.__new__(Scheduler)
            s.cfg = SimpleNamespace(gates=GatesSection(**kw))
            return s._auto_gates()
        self.assertNotIn("GATE-RELEASE", gates(cierre="when_green", plan="when_low_risk"))
        self.assertIn("GATE-RELEASE", gates(chat=True))
        self.assertEqual(AUTO_USERS[AUTO_RELEASE_USER], "GATE-RELEASE")


class ReleaseBlockersTest(unittest.TestCase):
    def test_green_passes(self):
        self.assertEqual(release_blockers(GREEN), [])

    def test_blockers(self):
        for bad in ({**GREEN, "review_ok": False}, {**GREEN, "e2e_run": {"ok": False}}, {**GREEN, "halt": "x"},
                    {**GREEN, "analysis": {**GREEN["analysis"], "risks": [{"severity": "high", "description": "d"}]}},
                    {**GREEN, "plan_files": ["package.json"]}):
            self.assertTrue(release_blockers(bad), bad)


class ChatDecideTest(unittest.IsolatedAsyncioTestCase):
    async def test_chat_approves_plan_with_the_shown_hash_only(self):
        async with kit() as k:
            T.create_task(k.conn, "C", "metria", "c")
            await k.sched.run_until_idle()
            info = await show_gate(k.saver, k.conn, "C")
            self.assertEqual(info["gate"], "GATE-PLAN")
            with self.assertRaises(GateError):                                  # hash equivocado
                await decide(k.saver, k.conn, "C", "approved", tty_ok=False, user=CHAT_PREFIX + "p", typed_prefix="0" * 8, chat=True)
            with self.assertRaises(GateError):                                  # usuario sin prefijo chat:
                await decide(k.saver, k.conn, "C", "approved", tty_ok=False, user="p", typed_prefix=info["plan_hash"][:8], chat=True)
            await decide(k.saver, k.conn, "C", "approved", tty_ok=False, user=CHAT_PREFIX + "p",
                         typed_prefix=info["plan_hash"][:8], chat=True)
            row = k.conn.execute("SELECT decided_by FROM gates WHERE task_id='C' AND gate='GATE-PLAN'").fetchone()
            self.assertEqual(row[0], "chat:p")

    async def test_chat_cannot_decide_other_gates(self):
        async with kit() as k:
            T.create_task(k.conn, "R", "metria", "r")
            await k.sched.run_until_idle()
            await approve_pending(k)
            await k.sched.run_until_idle()
            g = T.latest_gate(k.conn, "R")
            if g and g[3] == "pending" and g[1] != "GATE-PLAN":
                with self.assertRaises(GateError):
                    await decide(k.saver, k.conn, "R", "approved", tty_ok=False, user="chat:p", typed_prefix="0" * 8, chat=True)

    async def test_without_chat_flag_tty_is_still_required(self):
        async with kit() as k:
            T.create_task(k.conn, "N", "metria", "n")
            await k.sched.run_until_idle()
            info = await show_gate(k.saver, k.conn, "N")
            with self.assertRaises(GateError):
                await decide(k.saver, k.conn, "N", "approved", tty_ok=False, user="chat:p", typed_prefix=info["plan_hash"][:8])


if __name__ == "__main__":
    unittest.main()
