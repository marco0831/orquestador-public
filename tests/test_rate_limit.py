"""C5: rechazos por límite de tasa. El runner los detecta en stream-json (y stderr), reintenta con espera creciente y tope de intentos,
NO los cuenta como fallo del agente ni gasta los reintentos reviewer->implementer, y al agotarlos manda la tarea a HUMAN-INTERVENTION con
el motivo. Todo con `fake_claude` simulando el rechazo (nada gasta). [supuesto] el formato exacto de un rechazo real no se capturó nunca:
por eso se detectan varias señales (evento `rate_limit_event`, HTTP 429/529, texto y stderr)."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from orquestador.config.runner import RateLimitPolicy, load_runner
from orquestador.config.scheduler import load_scheduler
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.agents.executor import AgentFailed
from orquestador.runner.runner import ClaudeRunner, RateLimited
from orquestador.runner.spec import LaunchSpec
from orquestador.runner.stream import StreamParser
from orquestador.spend import SpendGuard
from tests import realkit as K
from tests.graphkit import CONFIG, approve_pending
from tests.test_real_agents import EDIT_A, exp_script

FAKE = str(Path(__file__).parent / "fake_claude.py")
FIXTURE = Path(__file__).parent / "fixtures" / "stream_ok.jsonl"
TASKS_A = [{"id": "T-1", "mode": "analysis", "max_usd": 2.0}]
TASKS_E = [{"id": "T-1", "mode": "experiment", "max_usd": 2.0}]
RL = {"rate_limit": "event"}


# ============================ detección en el stream =========================================================================
class DetectionTests(unittest.TestCase):
    def feed(self, *events):
        p = StreamParser()
        for e in events:
            p.feed(json.dumps(e))
        return p.result

    def test_a_rejected_rate_limit_event_is_a_signal_with_its_reset_time(self):
        r = self.feed({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1794728400,
                                                                       "rateLimitType": "five_hour"}})
        self.assertEqual((r.rate_limit.source, r.rate_limit.resets_at), ("event", 1794728400.0))
        self.assertIn("rejected", r.rate_limit.detail)
        self.assertIn("five_hour", r.rate_limit.detail)

    def test_allowed_events_are_not_rate_limits_including_the_real_fixture(self):
        for line in FIXTURE.read_text(encoding="utf-8").splitlines():
            p = StreamParser()
            p.feed(line)
            self.assertIsNone(p.result.rate_limit)
        for status in ("allowed", "allowed_warning"):
            self.assertIsNone(self.feed({"type": "rate_limit_event", "rate_limit_info": {"status": status}}).rate_limit)
        self.assertIsNone(self.feed({"type": "rate_limit_event", "rate_limit_info": {}}).rate_limit)

    def test_error_results_with_http_codes_or_limit_text_are_signals(self):
        for ev, source in (({"api_error_status": 429, "result": "x"}, "http"), ({"api_error_status": 529, "result": "x"}, "http"),
                           ({"result": "5-hour limit reached - resets 3pm"}, "text"),
                           ({"result": "Claude AI usage limit reached|1794728400"}, "text"),
                           ({"result": "API Error: overloaded_error"}, "text"), ({"result": "Too many requests"}, "text")):
            with self.subTest(ev=ev):
                r = self.feed({"type": "result", "is_error": True, **ev})
                self.assertEqual(r.rate_limit.source, source)

    def test_an_ordinary_error_or_a_successful_mention_is_not_a_rate_limit(self):
        self.assertIsNone(self.feed({"type": "result", "is_error": True, "result": "Syntax error en el archivo"}).rate_limit)
        self.assertIsNone(self.feed({"type": "result", "is_error": False, "result": "el texto menciona rate limit"}).rate_limit)
        self.assertIsNone(self.feed({"type": "result", "is_error": True, "api_error_status": 500, "result": "boom"}).rate_limit)

    def test_stderr_lines_count_and_the_first_signal_wins(self):
        p = StreamParser()
        p.feed_stderr("warning: algo irrelevante")
        self.assertIsNone(p.result.rate_limit)
        p.feed_stderr("Error: usage limit reached, try again later")
        self.assertEqual(p.result.rate_limit.source, "stderr")
        p.feed(json.dumps({"type": "result", "is_error": True, "api_error_status": 429, "result": "x"}))
        self.assertEqual(p.result.rate_limit.source, "stderr")


# ============================ política de espera =============================================================================
class PolicyTests(unittest.TestCase):
    def test_wait_grows_geometrically_with_a_ceiling(self):
        p = RateLimitPolicy(max_attempts=6, initial_wait_s=30, factor=2, max_wait_s=100)
        self.assertEqual([p.wait_before_retry(n) for n in (1, 2, 3, 4)], [30, 60, 100, 100])

    def test_invalid_policies_are_refused(self):
        for bad in ({"max_attempts": 0}, {"factor": 0.5}, {"initial_wait_s": -1}, {"max_wait_s": -1}, {"otra": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                RateLimitPolicy(**bad)

    def test_the_real_runner_toml_defines_a_bounded_policy(self):
        pol = load_runner(CONFIG / "runner.toml").rate_limit
        self.assertEqual((pol.max_attempts, pol.initial_wait_s, pol.factor, pol.max_wait_s), (4, 30.0, 2.0, 300.0))


# ============================ el runner ======================================================================================
class RunnerRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = init_db(self.dir / "d.sqlite")
        self.sleeps: list[float] = []
        self.inflight_while_sleeping: list[float] = []
        cfg = load_scheduler(CONFIG / "scheduler.toml").spend
        self.guard = SpendGuard(self.conn, cfg)

        async def sleep(s: float) -> None:
            self.sleeps.append(s)
            self.inflight_while_sleeping.append(self.guard.inflight())     # durante la espera NO se retiene ninguna reserva

        self.sleep = sleep

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def runner(self, policy="default", sleep=None):
        pol = RateLimitPolicy(max_attempts=4, initial_wait_s=30, factor=2, max_wait_s=100) if policy == "default" else policy
        return ClaudeRunner(self.conn, self.dir / "logs", sys.executable, (FAKE,), guard=self.guard, rate_limit=pol,
                            sleep=sleep or self.sleep)

    def spec(self, kind="event", fails=2, **env):
        return LaunchSpec(task_id="t1", agent_name="analista", model_alias="sonnet", effort="low", prompt="hola", cwd=self.dir,
                          tools=["Read"], allowed_tools=["Read"],
                          extra_env={"FAKE_RL_KIND": kind, "FAKE_RL_FAILS": str(fails),
                                     "FAKE_RL_COUNTER": str(self.dir / f"n-{kind}-{fails}"), **env})

    def statuses(self):
        return [r[0] for r in self.conn.execute("SELECT status FROM runs ORDER BY started_at")]

    async def test_it_retries_with_growing_waits_until_the_agent_answers(self):
        for kind in ("event", "http", "text", "stderr"):
            with self.subTest(kind=kind):
                self.sleeps.clear()
                self.conn.execute("DELETE FROM costs"), self.conn.execute("DELETE FROM runs")
                out = await self.runner().run(self.spec(kind))
                self.assertEqual((out.status, out.rate_limited), ("ok", False))
                self.assertEqual(self.sleeps, [30, 60])
                self.assertEqual(self.statuses(), ["error", "error", "ok"])           # cada intento es un run propio
                self.assertEqual(self.guard.inflight(), 0)

    async def test_waits_are_capped_and_exhaustion_raises_rate_limited_not_an_agent_failure(self):
        r = self.runner()
        with self.assertRaises(RateLimited) as c:
            await r.run(self.spec("event", fails=99))
        self.assertNotIsInstance(c.exception, AgentFailed)
        self.assertEqual((c.exception.attempts, c.exception.agent), (4, "analista"))
        self.assertEqual(self.sleeps, [30, 60, 100])                                   # techo de 100 s
        self.assertEqual(self.statuses(), ["error"] * 4)
        self.assertIn("límite de tasa en analista tras 4 intento(s)", str(c.exception))
        self.assertIn("five_hour", str(c.exception))
        self.assertIn("se levanta hacia", str(c.exception))                            # la hora de reinicio que informó el evento
        self.assertEqual(self.guard.inflight(), 0)

    async def test_without_a_policy_there_is_one_attempt_and_no_wait(self):
        with self.assertRaises(RateLimited) as c:
            await self.runner(policy=None).run(self.spec("http", fails=99))
        self.assertEqual(c.exception.attempts, 1)
        self.assertEqual(self.sleeps, [])

    async def test_an_ordinary_agent_error_is_not_retried(self):
        script = self.dir / "s.json"
        script.write_text(json.dumps({"analista": [{"status": "error", "raw": "Syntax error en el archivo"}]}), encoding="utf-8")
        spec = self.spec(fails=0, FAKE_SCRIPT=str(script)).model_copy(update={"json_schema": json.dumps({"properties": {"approach": {}}})})
        out = await self.runner().run(spec)
        self.assertEqual((out.status, out.rate_limited), ("error", False))
        self.assertEqual((self.sleeps, self.statuses()), ([], ["error"]))

    async def test_every_attempt_goes_through_the_spend_guard_and_a_cap_stops_the_retries(self):
        self.guard.begin_run(0.5)                                                      # reserva de sonnet 0.40: solo cabe UN lanzamiento a la vez
        r = self.runner()
        out = await r.run(self.spec("event", fails=1))                                 # reserva liberada al terminar cada intento
        self.assertEqual(out.status, "ok")
        self.assertEqual(self.statuses(), ["error", "ok"])

    async def test_cancelling_during_the_wait_leaves_no_reservation_and_no_process(self):
        gate = asyncio.Event()

        async def blocked(s: float) -> None:
            self.inflight_while_sleeping.append(self.guard.inflight())
            await gate.wait()

        t = asyncio.create_task(self.runner(sleep=blocked).run(self.spec("event", fails=99)))
        for _ in range(200):
            if self.inflight_while_sleeping:
                break
            await asyncio.sleep(0.05)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        self.assertEqual(self.inflight_while_sleeping, [0])
        self.assertEqual(self.guard.inflight(), 0)


# ============================ el grafo =======================================================================================
async def values(r, tid="T-1") -> dict:
    return (await r.k.app.aget_state({"configurable": {"thread_id": tid}})).values


def intervention(r, tid="T-1"):
    return T.latest_gate(r.k.conn, tid)


class GraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_exhausted_analyst_goes_to_human_intervention_with_the_reason_and_is_resumed_there(self):
        script = exp_script(analista=[RL, RL, RL, {"output": K.analyst_out(), "cost": 0.2}])
        async with K.real_kit(script, tasks=TASKS_A) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], intervention(r)[1]), ("waiting_gate", "HUMAN-INTERVENTION"))
            self.assertEqual(K.calls(r, "analista"), 3)                                # 3 intentos del runner; ningún reintento de contrato
            self.assertEqual(r.sleeps, [5.0, 10.0])
            v = await values(r)
            self.assertIn("límite de tasa (analista)", v["halt"])
            self.assertEqual((v["retries"], v["rate_limited_node"]), (0, "analista"))
            self.assertEqual(K.calls(r, "ux_validator"), 0)
            self.assertIn("error", [x[1] for x in r.k.conn.execute("SELECT agent_name, status FROM runs")])

            await approve_pending(r.k, only={"T-1"})                                   # la persona decide reintentar
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], intervention(r)[1]), ("waiting_gate", "GATE-PLAN"))   # retomó el analista, no otro nodo
            self.assertEqual(K.calls(r, "analista"), 4)
            self.assertEqual(r.k.log.count("analista", "end"), 2)
            self.assertEqual((await values(r))["rate_limited_node"], "")

    async def test_the_human_gate_shows_the_reason(self):
        from orquestador.evidence import make_evidence_builder
        from orquestador.gates_api import show_gate
        script = exp_script(analista=[RL, RL, RL])
        async with K.real_kit(script, tasks=TASKS_A) as r:
            await r.k.sched.run_until_idle()
            info = await show_gate(r.k.saver, r.k.conn, "T-1", make_evidence_builder(r.k.conn, r.rm.guard))
            self.assertEqual(info["gate"], "HUMAN-INTERVENTION")
            self.assertIn("límite de tasa (analista)", info["evidence"])

    async def test_a_rate_limit_at_the_reviewer_does_not_spend_the_reviewer_to_implementer_retries(self):
        reject = {"output": K.review_out("request_changes", [K.finding("major")])}
        script = exp_script(
            frontend_implementer=[{"output": K.impl_out(), "writes": [EDIT_A]},
                                  {"output": K.impl_out(), "writes": [{**EDIT_A, "content": "export const a = 3;\n"}]}],
            code_reviewer=[reject, RL, RL, RL, {"output": K.review_out()}])
        async with K.real_kit(script, tasks=TASKS_E) as r:
            await r.k.sched.run_until_idle()
            await approve_pending(r.k, only={"T-1"})                                   # GATE-PLAN
            await r.k.sched.run_until_idle()
            self.assertEqual(intervention(r)[1], "HUMAN-INTERVENTION")
            v = await values(r)
            self.assertEqual((v["retries"], v["rate_limited_node"]), (1, "reviewer"))   # solo la revisión rechazada cuenta
            self.assertIn("límite de tasa (reviewer)", v["halt"])
            self.assertEqual((K.calls(r, "frontend_implementer"), K.calls(r, "code_reviewer")), (2, 4))

            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], intervention(r)[1]), ("waiting_gate", "GATE-CIERRE"))
            v = await values(r)
            self.assertEqual(v["retries"], 1)                                           # NO se reinició: la persona no recibe vueltas gratis
            self.assertEqual(K.calls(r, "frontend_implementer"), 2)                     # se retomó el reviewer, no el implementer
            self.assertEqual(K.calls(r, "code_reviewer"), 5)

    async def test_a_rate_limit_at_the_implementer_resumes_at_the_implementer_with_locks_kept(self):
        script = exp_script(frontend_implementer=[RL, RL, RL, {"output": K.impl_out(), "writes": [EDIT_A]}])
        async with K.real_kit(script, tasks=TASKS_E) as r:
            await r.k.sched.run_until_idle()
            await approve_pending(r.k, only={"T-1"})
            await r.k.sched.run_until_idle()
            self.assertEqual(intervention(r)[1], "HUMAN-INTERVENTION")
            self.assertEqual((await values(r))["rate_limited_node"], "implementer")
            self.assertEqual(K.calls(r, "code_reviewer"), 0)
            await approve_pending(r.k, only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], intervention(r)[1]), ("waiting_gate", "GATE-CIERRE"))
            self.assertEqual(K.calls(r, "frontend_implementer"), 4)

    async def test_rejecting_the_intervention_aborts_the_task_without_more_agents(self):
        script = exp_script(analista=[RL, RL, RL, {"output": K.analyst_out()}])
        async with K.real_kit(script, tasks=TASKS_A) as r:
            await r.k.sched.run_until_idle()
            await approve_pending(r.k, "rejected", only={"T-1"})
            st = await r.k.sched.run_until_idle()
            self.assertEqual(st["T-1"], "cancelled")
            self.assertEqual(K.calls(r, "analista"), 3)

    async def test_a_transient_rejection_is_absorbed_by_the_runner_and_the_task_never_notices(self):
        script = exp_script(analista=[RL, {"output": K.analyst_out()}])
        async with K.real_kit(script, tasks=TASKS_A) as r:
            st = await r.k.sched.run_until_idle()
            self.assertEqual((st["T-1"], intervention(r)[1]), ("waiting_gate", "GATE-PLAN"))
            self.assertEqual(r.sleeps, [5.0])
            v = await values(r)
            self.assertEqual((v["halt"], v["retries"], v["rate_limited_node"]), ("", 0, ""))


if __name__ == "__main__":
    unittest.main()
