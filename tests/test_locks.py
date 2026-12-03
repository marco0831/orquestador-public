import math
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from orquestador.config.scheduler import SchedulerConfig, load_scheduler
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import OrchestratorError
from orquestador.graph.nodes import Behavior
from orquestador.locks import FileLockManager, LockBusy, normalize, overlaps, with_derived_specs
from tests.graphkit import CONFIG, approve_pending, kit, run_to_completion


class Clock:
    def __init__(self):
        self.t = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class NormalizeTests(unittest.TestCase):
    def test_canonical_form(self):
        self.assertEqual(normalize(r".\Src\App//A.ts"), "src/app/a.ts")
        self.assertEqual(normalize("src/app/"), "src/app")

    def test_rejects_ambiguous_paths(self):
        for bad in ("", "  ", "../x.ts", "src/../../x", r"C:\x.ts", "/etc/x", r"\\srv\share\x", "a\x00b", ".", "./"):
            with self.assertRaises(OrchestratorError, msg=bad):
                normalize(bad)

    def test_overlap_is_prefix_on_segment_boundary(self):
        self.assertTrue(overlaps("src/app", "src/app/a.ts"))
        self.assertTrue(overlaps("src/app/a.ts", "src/app"))
        self.assertFalse(overlaps("src/app", "src/application/a.ts"))
        self.assertFalse(overlaps("src/a.ts", "src/b.ts"))

    def test_derived_specs(self):
        self.assertEqual(with_derived_specs(["src/a.ts", "src/b.spec.ts", "src/t.d.ts", "x.html"]),
                         ["src/a.ts", "src/b.spec.ts", "src/t.d.ts", "x.html", "src/a.spec.ts"])


class LockManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "d.sqlite")
        self.clock = Clock()
        self.lm = FileLockManager(self.conn, max_wait_s=3600, now=self.clock)
        for t, repo in (("A", "metria"), ("B", "metria"), ("C", "candidato")):
            T.create_task(self.conn, t, repo, t)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_acquire_and_conflict_same_repo_case_insensitive(self):
        self.assertEqual(self.lm.try_acquire("A", "metria", ["src/app/A.ts"]), [])
        c = self.lm.try_acquire("B", "metria", ["SRC/app/a.ts"])
        # conflicto en el .ts y en su .spec.ts derivado
        self.assertEqual({(x.holder, x.held_path) for x in c}, {("A", "src/app/A.ts"), ("A", "src/app/A.spec.ts")})
        self.assertEqual(self.lm.held_by("B"), [])                      # nada parcial

    def test_same_path_in_another_repo_does_not_conflict(self):
        self.lm.try_acquire("A", "metria", ["src/a.ts"])
        self.assertEqual(self.lm.try_acquire("C", "candidato", ["src/a.ts"]), [])

    def test_all_or_nothing(self):
        self.lm.try_acquire("A", "metria", ["src/x.ts"])
        c = self.lm.try_acquire("B", "metria", ["src/free.ts", "src/x.ts", "src/free2.ts"])
        self.assertEqual(len(c), 2)                                     # x.ts y x.spec.ts
        self.assertEqual(self.lm.held_by("B"), [])
        self.assertEqual(sorted(self.lm.held_by("A")), ["src/x.spec.ts", "src/x.ts"])

    def test_directory_blocks_files_inside_and_vice_versa(self):
        self.lm.try_acquire("A", "metria", ["src/app/"])
        self.assertTrue(self.lm.try_acquire("B", "metria", ["src/app/deep/a.ts"]))
        self.lm.release("A")
        self.lm.try_acquire("A", "metria", ["src/app/deep/a.ts"])
        self.assertTrue(self.lm.try_acquire("B", "metria", ["src/app"]))

    def test_derived_spec_is_locked_too(self):
        self.lm.try_acquire("A", "metria", ["src/a.ts"])
        self.assertTrue(self.lm.try_acquire("B", "metria", ["src/a.spec.ts"]))

    def test_idempotent_for_the_same_task_and_release(self):
        self.assertEqual(self.lm.try_acquire("A", "metria", ["src/a.ts"]), [])
        self.assertEqual(self.lm.try_acquire("A", "metria", ["src/a.ts", "src/b.ts"]), [])
        self.assertEqual(len(self.lm.held_by("A")), 4)                  # a, a.spec, b, b.spec
        self.assertEqual(self.lm.release("A"), 4)
        self.assertEqual(self.lm.try_acquire("B", "metria", ["src/a.ts"]), [])

    def test_wait_is_recorded_and_ready_when_holder_releases(self):
        self.lm.try_acquire("A", "metria", ["src/a.ts"])
        with self.assertRaises(LockBusy) as cm:
            self.lm.acquire_for_task("B", ["src/a.ts"])
        self.assertEqual(cm.exception.conflicts[0].holder, "A")
        self.assertFalse(self.lm.ready("B"))
        self.lm.release("A")
        self.assertTrue(self.lm.ready("B"))
        self.assertEqual(self.lm.acquire_for_task("B", ["src/a.ts"]), "acquired")
        self.assertIsNone(self.conn.execute("SELECT 1 FROM lock_waits WHERE task_id='B'").fetchone())

    def test_wait_expires_after_max_wait_and_restarts_after_decision(self):
        self.lm.try_acquire("A", "metria", ["src/a.ts"])
        with self.assertRaises(LockBusy):
            self.lm.acquire_for_task("B", ["src/a.ts"])
        self.clock.advance(minutes=59)
        with self.assertRaises(LockBusy):
            self.lm.acquire_for_task("B", ["src/a.ts"])
        self.clock.advance(minutes=1, seconds=1)
        self.assertTrue(self.lm.ready("B"))                             # vencida: se reintenta para ir a HUMAN-INTERVENTION
        self.assertEqual(self.lm.acquire_for_task("B", ["src/a.ts"]), "expired")
        with self.assertRaises(LockBusy):                               # tras la decisión la espera EMPIEZA de nuevo
            self.lm.acquire_for_task("B", ["src/a.ts"])
        self.assertFalse(self.lm.waiting_expired("B"))

    def test_locks_survive_a_crash_and_only_finished_tasks_are_released(self):
        self.lm.try_acquire("A", "metria", ["src/a.ts"])
        self.lm.try_acquire("C", "candidato", ["src/c.ts"])
        T.set_status(self.conn, "A", "done")
        T.set_status(self.conn, "C", "waiting_gate")                    # revisión humana / interrumpida: conserva
        self.conn.close()
        conn2 = init_db(Path(self.tmp.name) / "d.sqlite")               # "proceso nuevo": los bloqueos vienen de la base
        self.conn = conn2
        lm2 = FileLockManager(conn2)
        self.assertEqual(sorted(lm2.held_by("C")), ["src/c.spec.ts", "src/c.ts"])
        self.assertEqual(lm2.release_finished_tasks(), ["A"])
        self.assertEqual(lm2.held_by("A"), [])
        self.assertEqual(sorted(lm2.held_by("C")), ["src/c.spec.ts", "src/c.ts"])

    def test_invalid_path_is_rejected_without_taking_anything(self):
        with self.assertRaises(OrchestratorError):
            self.lm.try_acquire("A", "metria", ["src/ok.ts", "../fuera.ts"])
        self.assertEqual(self.lm.held_by("A"), [])


class SchedulerConfigTests(unittest.TestCase):
    def test_default_wait_is_60_minutes_and_configurable(self):
        cfg = load_scheduler(CONFIG / "scheduler.toml")
        self.assertEqual(cfg.locks.max_wait_minutes, 60)
        self.assertEqual(cfg.locks.max_wait_s, 3600)
        # proto.10: 0 = sin tope (espera infinita) ahora es válido; un negativo no
        c0 = SchedulerConfig.model_validate({**cfg.model_dump(), "locks": {"max_wait_minutes": 0}})
        self.assertEqual(c0.locks.max_wait_s, math.inf)
        with self.assertRaises(Exception):
            SchedulerConfig.model_validate({**cfg.model_dump(), "locks": {"max_wait_minutes": -1}})


class SchedulerLockFlowTests(unittest.IsolatedAsyncioTestCase):
    """Dos tareas del mismo repo con los mismos archivos: nunca escriben en paralelo."""

    def parts(self, clock):
        def make(conn):
            return dict(locks=FileLockManager(conn, max_wait_s=3600, now=clock))
        return make

    def sched_kw(self, k_holder):
        return lambda conn: dict(locks=k_holder["locks"])

    async def test_second_task_waits_then_proceeds_and_never_overlaps(self):
        clock = Clock()
        holder = {}

        def parts(conn):
            holder["locks"] = FileLockManager(conn, max_wait_s=3600, now=clock)
            return dict(locks=holder["locks"])

        async with kit(Behavior(plan_files=["src/shared.ts"]), parts=parts,
                       sched_kw=lambda conn: dict(locks=holder["locks"])) as k:
            T.create_task(k.conn, "A", "metria", "a", priority=9)
            T.create_task(k.conn, "B", "metria", "b", priority=1)
            await k.sched.run_until_idle()                              # ambas llegan a GATE-PLAN
            await approve_pending(k)                                    # se aprueban los dos planes
            st = await k.sched.run_until_idle()
            states = {t: st[t] for t in "AB"}
            self.assertEqual(sorted(states.values()), ["waiting_gate", "waiting_lock"])   # uno avanza, el otro espera
            waiter = next(t for t, s in states.items() if s == "waiting_lock")
            holder_task = next(t for t, s in states.items() if s == "waiting_gate")
            self.assertEqual(k.log.count("implementer", task=waiter), 0)              # el que espera NO escribió
            self.assertGreaterEqual(k.log.count("implementer", task=holder_task), 1)
            self.assertIn("esperando bloqueos", k.sched.errors[waiter])
            self.assertEqual(holder["locks"].held_by(waiter), [])

            st = await run_to_completion(k)                             # el titular termina y libera
            self.assertEqual((st["A"], st["B"]), ("failed", "failed"))             # terminan (liberan) en el release fail-closed de 9.4b
            self.assertEqual(holder["locks"].held_by("A") + holder["locks"].held_by("B"), [])
            # nunca hubo dos implementers "en vuelo" sobre el mismo archivo: A.end antes de B.start (o al revés)
            ev = [e for e in k.log.entries() if e["node"] == "implementer"]
            first, second = holder_task, waiter
            end_first = max(e["t"] for e in ev if e["task"] == first and e["event"] == "end")
            start_second = min(e["t"] for e in ev if e["task"] == second and e["event"] == "start")
            self.assertLess(end_first, start_second)

    async def test_timeout_sends_the_task_to_human_intervention_and_retry_restarts_the_wait(self):
        clock = Clock()
        holder = {}

        def parts(conn):
            holder["locks"] = FileLockManager(conn, max_wait_s=3600, now=clock)
            return dict(locks=holder["locks"])

        async with kit(Behavior(plan_files=["src/shared.ts"]), parts=parts,
                       sched_kw=lambda conn: dict(locks=holder["locks"])) as k:
            T.create_task(k.conn, "A", "metria", "a", priority=9)
            T.create_task(k.conn, "B", "metria", "b", priority=1)
            await k.sched.run_until_idle()
            await approve_pending(k)
            await k.sched.run_until_idle()                              # A avanza hasta GATE-RELEASE, B espera
            self.assertEqual(T.get_status(k.conn, "B"), "waiting_lock")
            st = await k.sched.run_until_idle()                         # aún no vence: sigue esperando, sin gate
            self.assertEqual(st["B"], "waiting_lock")
            clock.advance(minutes=61)                                   # vence la espera
            st = await k.sched.run_until_idle()
            self.assertEqual(st["B"], "waiting_gate")
            g = T.latest_gate(k.conn, "B")
            self.assertEqual((g[1], g[3]), ("HUMAN-INTERVENTION", "pending"))
            self.assertEqual(k.log.count("implementer", task="B"), 0)
            snap = await k.app.aget_state({"configurable": {"thread_id": "B"}})
            self.assertTrue(snap.values["lock_timeout"])
            # La persona aprueba reintentar: A sigue con los archivos, la espera de B empieza de nuevo (otra vez waiting_lock)
            await approve_pending(k, only={"B"})                        # solo la de B: A sigue en su GATE-RELEASE
            st = await k.sched.run_until_idle()
            self.assertEqual(st["B"], "waiting_lock")
            self.assertEqual(k.log.count("implementer", task="B"), 0)
            self.assertEqual(st["A"], "waiting_gate")

    async def test_interrupted_or_human_review_keeps_locks_but_terminal_states_release(self):
        clock = Clock()
        holder = {}

        def parts(conn):
            holder["locks"] = FileLockManager(conn, max_wait_s=3600, now=clock)
            return dict(locks=holder["locks"])

        async with kit(Behavior(plan_files=["src/shared.ts"], reject_reviews=99), max_retries=0, parts=parts,
                       sched_kw=lambda conn: dict(locks=holder["locks"])) as k:
            T.create_task(k.conn, "A", "metria", "a")
            await k.sched.run_until_idle()
            await approve_pending(k)
            st = await k.sched.run_until_idle()                         # reviewer rechaza -> HUMAN-INTERVENTION
            self.assertEqual(st["A"], "waiting_gate")
            self.assertEqual(T.latest_gate(k.conn, "A")[1], "HUMAN-INTERVENTION")
            self.assertTrue(holder["locks"].held_by("A"))               # en revisión humana CONSERVA los bloqueos
            await approve_pending(k, "rejected")                        # la persona aborta -> cancelled
            st = await k.sched.run_until_idle()
            self.assertEqual(st["A"], "cancelled")
            self.assertEqual(holder["locks"].held_by("A"), [])          # estado terminal: libera


if __name__ == "__main__":
    unittest.main()
