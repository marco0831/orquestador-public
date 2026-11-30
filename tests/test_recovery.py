import subprocess
from orquestador.runner.process import kill_tree_sync as _kill_tree_sync
import sys
import tempfile
import time
import unittest
from pathlib import Path

from orquestador.db.domain import init_db
from orquestador.errors import OrchestratorError
from orquestador.instance import InstanceBusy, InstanceLock
from orquestador.recovery import Recovery, unresolved_interruption
from orquestador.runner import process

SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]
HOLDER = ("import sys, time; sys.path.insert(0, sys.argv[2]); from orquestador.instance import InstanceLock; "
          "l = InstanceLock(sys.argv[1]).acquire(); print('LOCKED', flush=True); time.sleep(120)")
SRC = str(Path(__file__).resolve().parents[1] / "src")


def add_task(conn, tid="t1"):
    conn.execute("INSERT OR IGNORE INTO tasks (id, repo_short, title, status, created_at, updated_at) "
                 "VALUES (?, 'metria', 'x', 'running', 'x', 'x')", (tid,))


def add_run(conn, rid, agent, status="running", pid=None, started=None, task="t1"):
    add_task(conn, task)
    conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, started_at, pid, pid_started) "
                 "VALUES (?, ?, ?, 'haiku', 'low', ?, '2026-01-01T00:00:00Z', ?, ?)", (rid, task, agent, status, pid, started))
    conn.commit()


class InstanceLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "data" / "orchestrator.lock"

    def tearDown(self):
        self.tmp.cleanup()

    def test_second_instance_is_refused_and_release_allows_again(self):
        a = InstanceLock(self.path).acquire()
        with self.assertRaises(InstanceBusy):
            InstanceLock(self.path).acquire()
        a.release()
        with InstanceLock(self.path) as b:
            self.assertTrue(b.held)
        self.assertFalse(b.held)

    def test_os_releases_the_lock_when_the_holder_process_dies(self):
        p = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.path), SRC], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "LOCKED")
            with self.assertRaises(InstanceBusy):
                InstanceLock(self.path).acquire()
        finally:
            _kill_tree_sync(p.pid)
            p.wait(timeout=30)
            p.stdout.close()
        # El SO libera el bloqueo al morir el titular, pero bajo carga (varios procesos de prueba + antivirus) puede tardar un instante tras `wait()`:
        # se sondea con tope de 10 s en vez de exigir la liberación en el mismo microsegundo. Pasado el tope, la prueba FALLA igual que antes.
        deadline = time.monotonic() + 10.0
        while True:
            try:
                InstanceLock(self.path).acquire().release()      # sin archivo huérfano que adivinar
                break
            except InstanceBusy:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)


class ProcessIdentityTests(unittest.TestCase):
    def test_start_time_identifies_the_process_and_rejects_reused_pid(self):
        p = subprocess.Popen(SLEEPER)
        try:
            st = process.start_time(p.pid)
            self.assertIsNotNone(st)
            self.assertTrue(process.is_same_process_alive(p.pid, st))
            self.assertFalse(process.is_same_process_alive(p.pid, st - 1))      # mismo PID, otro proceso
            self.assertIsNone(process.is_same_process_alive(p.pid, None))       # sin identidad: no se puede afirmar
        finally:
            process.kill_tree_sync(p.pid)
            p.wait(timeout=30)
        self.assertFalse(process.is_same_process_alive(p.pid, st))              # ya murió


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "d.sqlite")
        self.lock = InstanceLock(Path(self.tmp.name) / "i.lock").acquire()
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            process.kill_tree_sync(p.pid)
            p.wait(timeout=30)
        self.lock.release()
        self.conn.close()
        self.tmp.cleanup()

    def rec(self, **kw):
        return Recovery(self.conn, writes_of=lambda a: a == "frontend_implementer", instance_lock=self.lock, **kw)

    def spawn(self):
        p = subprocess.Popen(SLEEPER)
        self.procs.append(p)
        return p

    def test_requires_the_instance_lock(self):
        with self.assertRaises(OrchestratorError):
            Recovery(self.conn, writes_of=lambda a: False, instance_lock=InstanceLock(Path(self.tmp.name) / "x.lock"))

    def test_orphan_process_is_killed_and_run_marked_interrupted(self):
        p = self.spawn()
        add_run(self.conn, "r1", "frontend_implementer", pid=p.pid, started=process.start_time(p.pid))
        rep = self.rec().recover_task("t1")
        self.assertEqual((rep.interrupted, rep.writing, rep.killed), (["r1"], ["r1"], [p.pid]))
        p.wait(timeout=30)                                                      # murió de verdad
        self.assertIsNotNone(p.returncode)
        row = self.conn.execute("SELECT status, finished_at FROM runs WHERE id='r1'").fetchone()
        self.assertEqual(row[0], "interrupted")
        self.assertTrue(row[1])

    def test_reused_pid_is_not_killed(self):
        p = self.spawn()
        add_run(self.conn, "r1", "frontend_implementer", pid=p.pid, started=process.start_time(p.pid) - 5)
        rep = self.rec().recover_task("t1")
        self.assertEqual((rep.killed, rep.unverified), ([], []))
        self.assertIsNone(p.poll())                                             # sigue vivo: era OTRO proceso
        self.assertEqual(self.conn.execute("SELECT status FROM runs WHERE id='r1'").fetchone()[0], "interrupted")

    def test_pid_without_identity_is_reported_not_killed(self):
        p = self.spawn()
        add_run(self.conn, "r1", "frontend_implementer", pid=p.pid, started=None)
        rep = self.rec().recover_task("t1")
        self.assertEqual((rep.killed, rep.unverified), ([], [p.pid]))
        self.assertIsNone(p.poll())

    def test_read_only_run_is_interrupted_but_not_flagged_as_writing(self):
        add_run(self.conn, "r1", "analista")
        add_run(self.conn, "r2", "frontend_implementer")
        rep = self.rec().recover_task("t1")
        self.assertEqual(sorted(rep.interrupted), ["r1", "r2"])
        self.assertEqual(rep.writing, ["r2"])

    def test_finished_runs_and_other_tasks_are_untouched(self):
        add_run(self.conn, "ok1", "frontend_implementer", status="ok")
        add_run(self.conn, "o2", "frontend_implementer", task="t2")
        self.rec().recover_task("t1")
        st = dict(self.conn.execute("SELECT id, status FROM runs"))
        self.assertEqual((st["ok1"], st["o2"]), ("ok", "running"))


class UnresolvedInterruptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "d.sqlite")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def interrupt(self, agent="frontend_implementer", at="2026-01-01T10:00:00Z"):
        add_run(self.conn, f"r{agent}{at}", agent, status="interrupted")
        self.conn.execute("UPDATE runs SET finished_at=? WHERE status='interrupted'", (at,))
        self.conn.commit()

    def gate(self, status, requested):
        self.conn.execute("INSERT INTO gates (task_id, gate, plan_hash, status, requested_at, decided_at, decided_by) "
                          "VALUES ('t1', 'HUMAN-INTERVENTION', 'h', ?, ?, 'x', 'usuario')", (status, requested))
        self.conn.commit()

    def test_no_interruption_means_no_block(self):
        add_task(self.conn)
        self.assertIsNone(unresolved_interruption(self.conn, "t1", "frontend_implementer"))

    def test_interrupted_run_blocks_until_a_later_human_approval(self):
        self.interrupt()
        self.assertIn("interrumpido", unresolved_interruption(self.conn, "t1", "frontend_implementer"))
        self.gate("pending", "2026-01-01T10:00:05Z")
        self.assertIsNotNone(unresolved_interruption(self.conn, "t1", "frontend_implementer"))   # sin decidir
        self.conn.execute("UPDATE gates SET status='rejected'")
        self.assertIsNotNone(unresolved_interruption(self.conn, "t1", "frontend_implementer"))   # rechazada
        self.conn.execute("UPDATE gates SET status='approved'")
        self.conn.commit()
        self.assertIsNone(unresolved_interruption(self.conn, "t1", "frontend_implementer"))

    def test_an_older_approval_does_not_resolve_a_newer_interruption(self):
        add_task(self.conn)
        self.gate("approved", "2026-01-01T09:00:00Z")           # aprobación ANTERIOR a la interrupción
        self.interrupt(at="2026-01-01T10:00:00Z")
        self.assertIsNotNone(unresolved_interruption(self.conn, "t1", "frontend_implementer"))

    def test_other_agents_are_not_affected(self):
        self.interrupt("frontend_implementer")
        self.assertIsNone(unresolved_interruption(self.conn, "t1", "unit_tester"))


if __name__ == "__main__":
    unittest.main()
