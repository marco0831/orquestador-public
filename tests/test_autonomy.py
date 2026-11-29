"""ADR 0033: GATE-PLAN when_low_risk (B) y piloto automático `orq auto` (A)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from orquestador.auto_cierre import AUTO_PLAN_USER, AUTO_USER, plan_risk_blockers, try_auto_plan
from orquestador.autopilot import AutoSession, Pick, auto_jql, classify, intake, runnable
from orquestador.config.scheduler import GatesSection
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import GateError
from orquestador.gates_api import decide
from orquestador.jira.config import AutoSection, InboxSection, JiraConfig, SiteSection, TakeSection
from orquestador.jira.errors import JiraError
from orquestador.jira.take import commit_auto
from orquestador.scheduler import Scheduler
from tests.graphkit import approve_pending, kit

LOW = {"analysis": {"summary": "s", "estimated_effort": "small", "plan_files": [{"path": "src/app/a.ts", "action": "modify"}],
                    "risks": [{"severity": "low", "description": "d"}], "open_questions": [], "needs_api": False, "adr": None},
       "plan_files": ["src/app/a.ts"], "ux": {"verdict": "ok"}, "halt": ""}


def with_(**a):
    v = {**LOW, "analysis": {**LOW["analysis"], **a}}
    return v


class PlanRiskTest(unittest.TestCase):
    def test_low_risk_passes(self):
        self.assertEqual(plan_risk_blockers(LOW), [])

    def test_each_blocker(self):
        cases = [with_(estimated_effort="medium"), with_(open_questions=["?"]), with_(needs_api=True),
                 with_(risks=[{"severity": "high", "description": "x"}]), with_(adr={"title": "t"}),
                 with_(plan_files=[{"path": "src/app/app.routes.ts", "action": "modify"}]),
                 {**LOW, "plan_files": ["a", "b", "c", "d"]}, {**LOW, "ux": {"verdict": "changes_needed"}},
                 {**LOW, "halt": "capa3"}, {**LOW, "analysis": None}]
        for v in cases:
            self.assertTrue(plan_risk_blockers(v), v)

    def test_config_default_is_human(self):
        self.assertEqual(GatesSection().plan, "always")


class AutoDecideTest(unittest.IsolatedAsyncioTestCase):
    async def test_auto_users_only_their_gate_and_stub_plan_not_auto(self):
        from orquestador.graph.state import TaskState
        async with kit(sched_kw=lambda c: dict(initial_state=lambda tid: TaskState(task_id=tid, mode="experiment"))) as k:
            T.create_task(k.conn, "A", "metria", "a")
            await k.sched.run_until_idle()
            self.assertEqual(T.latest_gate(k.conn, "A")[1], "GATE-PLAN")
            # el grafo stub no tiene análisis validado: el plan NO es de riesgo bajo y no se auto-aprueba
            self.assertFalse(await try_auto_plan(k.saver, k.conn, "A"))
            self.assertEqual(T.latest_gate(k.conn, "A")[3], "pending")
            with self.assertRaises(GateError):                 # auto:when_green no decide GATE-PLAN
                await decide(k.saver, k.conn, "A", "approved", tty_ok=False, user=AUTO_USER, typed_prefix="0" * 8, auto=True)
            with self.assertRaises(GateError):                 # usuario automático desconocido
                await decide(k.saver, k.conn, "A", "approved", tty_ok=False, user="auto:otro", typed_prefix="0" * 8, auto=True)
            with self.assertRaises(GateError):                 # auto nunca rechaza
                await decide(k.saver, k.conn, "A", "rejected", tty_ok=False, user=AUTO_PLAN_USER, auto=True)
            info = await decide(k.saver, k.conn, "A", "approved", tty_ok=False, user=AUTO_PLAN_USER,
                                typed_prefix=await _plan_prefix(k, "A"), auto=True)
            self.assertEqual(info["gate"], "GATE-PLAN")
            row = k.conn.execute("SELECT decided_by FROM gates WHERE task_id='A' AND gate='GATE-PLAN'").fetchone()
            self.assertEqual(row[0], AUTO_PLAN_USER)

    async def test_low_risk_user_cannot_touch_release(self):
        async with kit() as k:
            T.create_task(k.conn, "R", "metria", "r")
            await k.sched.run_until_idle()
            await approve_pending(k)                           # GATE-PLAN (persona)
            await k.sched.run_until_idle()
            g = T.latest_gate(k.conn, "R")
            if g and g[3] == "pending" and g[1] == "GATE-RELEASE":
                with self.assertRaises(GateError):
                    await decide(k.saver, k.conn, "R", "approved", tty_ok=False, user=AUTO_PLAN_USER, typed_prefix="0" * 8, auto=True)

    def test_scheduler_auto_gates_by_policy(self):
        def sched(cierre, plan):
            cfg = SimpleNamespace(gates=GatesSection(cierre=cierre, plan=plan))
            s = Scheduler.__new__(Scheduler)
            s.cfg = cfg
            return s._auto_gates()
        self.assertEqual(sched("always", "always"), set())
        self.assertEqual(sched("when_green", "when_low_risk"), {"GATE-CIERRE", "GATE-PLAN"})
        self.assertNotIn("GATE-RELEASE", sched("when_green", "when_low_risk"))


async def _plan_prefix(k, task_id):
    from orquestador.gates_api import show_gate
    return (await show_gate(k.saver, k.conn, task_id))["plan_hash"][:8]


def jcfg(**auto):
    return JiraConfig(site=SiteSection(host="x.atlassian.net", cloud_id="00000000-0000-0000-0000-000000000000", api_base="site",
                                       email="a@b.co", token_env="JIRA_API_TOKEN"),
                      inbox=InboxSection(jql='assignee = currentUser() AND status in ("Por hacer") ORDER BY priority DESC'),
                      take=TakeSection(), auto=AutoSection(**auto))


def issue(key, *labels, summary="t"):
    return {"key": key, "fields": {"summary": summary, "labels": list(labels)}}


MODES = {"staffpanel": ["verify", "full"], "metria": ["verify"]}


class AutopilotTest(unittest.TestCase):
    def test_jql_keeps_scope_and_order(self):
        j = auto_jql(jcfg())
        self.assertTrue(j.startswith('(assignee = currentUser() AND status in ("Por hacer")) AND labels = "orq"'))
        self.assertTrue(j.endswith(" ORDER BY priority DESC"))

    def test_classify(self):
        c = jcfg()
        self.assertEqual(classify(issue("S-1", "orq", "orq-staff"), c, MODES, set()), Pick("S-1", "t", "staffpanel", "verify"))
        self.assertEqual(classify(issue("S-2", "orq", "orq-staff", "orq-full"), c, MODES, set()).mode, "full")
        self.assertIn("no admite", classify(issue("S-3", "orq", "orq-metria", "orq-full"), c, MODES, set()).skip)
        self.assertIn("sin etiqueta", classify(issue("S-4", "orq"), c, MODES, set()).skip)
        self.assertIn("varias", classify(issue("S-5", "orq", "orq-staff", "orq-metria"), c, MODES, set()).skip)
        self.assertIn("ya existe", classify(issue("S-6", "orq", "orq-staff"), c, MODES, {"S-6"}).skip)
        self.assertIn("no autorizado", classify(issue("S-7", "orq", "orq-candidato"), c, MODES, set()).skip)

    def test_intake_creates_only_with_session_and_caps(self):
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "d.sqlite")
            T.create_task(conn, "S-9", "staffpanel", "vieja")
            client = SimpleNamespace(verify_identity=lambda e: None, search=lambda *a: {"issues": [
                issue("S-1", "orq", "orq-staff"), issue("S-2", "orq", "orq-metria"), issue("S-3", "orq", "orq-staff"),
                issue("S-9", "orq", "orq-staff"), issue("S-4", "orq")]})

            def prepare(**kw):
                return SimpleNamespace(**kw)

            def commit(conn, draft, *, session):
                T.create_task(conn, draft.key, draft.repo, "t", mode=draft.mode, jira_key=draft.key)

            s = AutoSession(max_usd=1, confirmed=True)
            created, skipped = intake(client, jcfg(max_new_per_cycle=2), conn, s, repo_modes=MODES, prepare=prepare, commit=commit)
            self.assertEqual(created, ["S-1", "S-2"])
            reasons = {p.key: p.skip for p in skipped}
            self.assertIn("tope", reasons["S-3"])
            self.assertIn("ya existe", reasons["S-9"])
            self.assertEqual(s.taken, ["S-1", "S-2"])
            self.assertTrue(s.covers(["S-1"]))
            self.assertFalse(s.covers(["S-9"]))                # nunca ejecuta tareas que no tomó
            self.assertFalse(s.covers([]))
            T.set_status(conn, "S-2", "done")
            self.assertEqual(runnable(conn, s), ["S-1"])
            conn.close()

    def test_commit_auto_requires_confirmed_session(self):
        for bad in (None, AutoSession(max_usd=1)):
            with self.assertRaises(JiraError):
                commit_auto(None, None, session=bad)


if __name__ == "__main__":
    unittest.main()
