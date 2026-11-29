import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HARNESS = str(Path(__file__).parent / "harness_task.py")
ROOT = Path(__file__).resolve().parents[1]


def entries(path):
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def count(es, node, event="start"):
    return sum(1 for e in es if e["node"] == node and e["event"] == event)


class KillResumeTests(unittest.TestCase):
    def test_kill_mid_task_and_resume_without_repeating_completed_nodes(self):
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            log = work / "exec.jsonl"
            p = subprocess.Popen([sys.executable, HARNESS, str(work), "first"], cwd=ROOT,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                deadline = time.time() + 60
                while time.time() < deadline and count(entries(log), "reviewer") == 0:
                    time.sleep(0.2)
                self.assertEqual(count(entries(log), "reviewer"), 1, "el reviewer no arrancó")
                self.assertEqual(count(entries(log), "reviewer", "end"), 0)
            finally:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                               capture_output=True)       # muere a mitad del reviewer
                p.wait(timeout=30)
                p.stdout.close()
                p.stderr.close()
            before = entries(log)
            self.assertEqual(count(before, "analista", "end"), 1)
            self.assertEqual(count(before, "implementer", "end"), 1)

            r = subprocess.run([sys.executable, HARNESS, str(work), "second"], cwd=ROOT,
                               capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("waiting_gate", r.stdout)          # llegó a GATE-RELEASE
            after = entries(log)
            self.assertEqual(count(after, "analista"), 1, "analista repetido")
            self.assertEqual(count(after, "implementer"), 1, "implementer repetido")
            self.assertEqual(count(after, "reviewer"), 2)    # el nodo en vuelo se reejecuta (S7)
            self.assertEqual(count(after, "reviewer", "end"), 1)
            for n in ("verify_unit", "verify_e2e", "final_validator"):
                self.assertEqual(count(after, n), 1, n)
            self.assertEqual(count(after, "release"), 0)     # GATE-RELEASE sin aprobar


class KillResumeWritingNodeTests(unittest.TestCase):
    """Criterio 1 con una caída REAL: el orquestador muere dejando huérfano al proceso `claude` de un nodo CON escritura."""

    def test_writing_node_is_not_rerun_orphan_is_killed_and_task_goes_to_human_intervention(self):
        import sqlite3
        from orquestador.runner import process
        with tempfile.TemporaryDirectory() as d:
            work = Path(d)
            log = work / "exec.jsonl"
            p = subprocess.Popen([sys.executable, HARNESS, str(work), "w1"], cwd=ROOT,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            child_pid = None
            try:
                deadline = time.time() + 60
                while time.time() < deadline and not (work / "child.pid").exists():
                    time.sleep(0.2)
                self.assertTrue((work / "child.pid").exists(), "el implementer no arrancó")
                time.sleep(0.5)
                child_pid = int((work / "child.pid").read_text())
                self.assertEqual(count(entries(log), "implementer"), 1)
                self.assertEqual(count(entries(log), "implementer", "end"), 0)
            finally:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/F"], capture_output=True)    # SIN /T: el hijo queda huérfano
                p.wait(timeout=30)
                p.stdout.close()
                p.stderr.close()
            try:
                started = process.start_time(child_pid)                      # identidad del huérfano (igual a la registrada en el run)
                self.assertTrue(process.is_same_process_alive(child_pid, started), "el huérfano debería seguir vivo")

                r = subprocess.run([sys.executable, HARNESS, str(work), "w2"], cwd=ROOT, capture_output=True,
                                   text=True, timeout=120)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("'T1': 'waiting_gate'", r.stdout)

                after = entries(log)
                self.assertEqual(count(after, "implementer"), 1, "el implementer se reejecutó SOLO")
                self.assertEqual(count(after, "implementer", "halt-interrupted"), 1)
                self.assertEqual(count(after, "reviewer"), 0)
                self.assertEqual(count(after, "analista"), 1)
                time.sleep(0.5)
                self.assertFalse(process.is_same_process_alive(child_pid, started), "el huérfano NO se mató")
                db = sqlite3.connect(work / "d.sqlite")
                try:
                    self.assertEqual(db.execute("SELECT status FROM runs WHERE id='run-w'").fetchone()[0], "interrupted")
                    self.assertEqual(db.execute("SELECT pid_started FROM runs WHERE id='run-w'").fetchone()[0], started)
                    gate = db.execute("SELECT gate, status FROM gates WHERE task_id='T1' ORDER BY id DESC LIMIT 1").fetchone()
                    self.assertEqual(gate, ("HUMAN-INTERVENTION", "pending"))
                finally:
                    db.close()
            finally:
                if child_pid:
                    subprocess.run(["taskkill", "/PID", str(child_pid), "/T", "/F"], capture_output=True)


if __name__ == "__main__":
    unittest.main()
