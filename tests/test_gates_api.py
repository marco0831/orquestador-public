import subprocess
import sys
import unittest
from pathlib import Path

from orquestador.db import tasks as T
from orquestador.gates_api import GateError, decide, show_gate
from orquestador.graph.state import TaskState  # noqa: F401
from tests.graphkit import kit

ROOT = Path(__file__).resolve().parents[1]


async def pending_gate(k, task="t1"):
    T.create_task(k.conn, task, "metria", "tarea")
    await k.sched.run_until_idle()
    assert T.get_status(k.conn, task) == "waiting_gate"
    return await show_gate(k.saver, k.conn, task)


class GatesApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_show_returns_full_plan_and_hash(self):
        async with kit() as k:
            info = await pending_gate(k)
            self.assertIn("Plan stub", info["plan"])
            self.assertEqual(len(info["plan_hash"]), 64)
            self.assertEqual(info["gate"], "GATE-PLAN")

    async def test_approve_without_tty_fails_and_changes_nothing(self):
        async with kit() as k:
            info = await pending_gate(k)
            with self.assertRaises(GateError):
                await decide(k.saver, k.conn, "t1", "approved", tty_ok=False, user="u",
                             typed_prefix=info["plan_hash"][:8])
            self.assertEqual(T.latest_gate(k.conn, "t1")[3], "pending")

    async def test_reject_without_tty_fails(self):
        async with kit() as k:
            await pending_gate(k)
            with self.assertRaises(GateError):
                await decide(k.saver, k.conn, "t1", "rejected", tty_ok=False, user="u")

    async def test_wrong_hash_fails(self):
        async with kit() as k:
            info = await pending_gate(k)
            for typed in ("00000000", "", None, info["plan_hash"][:7]):
                with self.subTest(typed=typed), self.assertRaises(GateError):
                    await decide(k.saver, k.conn, "t1", "approved", tty_ok=True, user="u",
                                 typed_prefix=typed)
            self.assertEqual(T.latest_gate(k.conn, "t1")[3], "pending")

    async def test_plan_modified_after_show_fails(self):
        async with kit() as k:
            info = await pending_gate(k)
            typed = info["plan_hash"][:8]            # lo que el humano vio con `gate show`
            await k.app.aupdate_state({"configurable": {"thread_id": "t1"}},
                                      {"plan": "PLAN ALTERADO", "plan_hash": "ab" * 32})
            with self.assertRaises(GateError):
                await decide(k.saver, k.conn, "t1", "approved", tty_ok=True, user="u",
                             typed_prefix=typed)
            self.assertEqual(T.latest_gate(k.conn, "t1")[3], "pending")

    async def test_approve_records_decided_by_and_scheduler_resumes(self):
        async with kit() as k:
            info = await pending_gate(k)
            await decide(k.saver, k.conn, "t1", "approved", tty_ok=True, user="usuario",
                         typed_prefix=info["plan_hash"][:8])
            row = T.latest_gate(k.conn, "t1")
            self.assertEqual((row[3], row[4]), ("approved", "usuario"))
            await k.sched.run_until_idle()
            self.assertEqual(k.log.count("implementer"), 1)
            self.assertEqual(T.get_status(k.conn, "t1"), "waiting_gate")   # ahora GATE-RELEASE
            self.assertEqual(T.latest_gate(k.conn, "t1")[1], "GATE-RELEASE")

    async def test_rejection_cancels_task(self):
        async with kit() as k:
            await pending_gate(k)
            await decide(k.saver, k.conn, "t1", "rejected", tty_ok=True, user="usuario")
            await k.sched.run_until_idle()
            self.assertEqual(T.get_status(k.conn, "t1"), "cancelled")
            self.assertEqual(k.log.count("implementer"), 0)

    async def test_forged_decision_with_wrong_hash_is_rejected_by_node(self):
        """Una fila 'approved' escrita sin pasar por decide() con otro hash no avanza la tarea."""
        async with kit() as k:
            await pending_gate(k)
            g = T.latest_gate(k.conn, "t1")
            k.conn.execute("UPDATE gates SET status='approved', decided_by='x', plan_hash=? "
                           "WHERE id=?", ("f" * 64, g[0]))
            k.conn.commit()
            await k.sched.run_until_idle()
            self.assertEqual(k.log.count("implementer"), 0)
            self.assertEqual(T.get_status(k.conn, "t1"), "cancelled")

    async def test_no_pending_gate(self):
        async with kit() as k:
            T.create_task(k.conn, "t1", "metria", "x")
            with self.assertRaises(GateError):
                await show_gate(k.saver, k.conn, "t1")


class CliTtyTests(unittest.TestCase):
    def test_nul_device_is_not_a_real_console(self):
        """isatty() es True para NUL en Windows; stdin_is_real_console() debe ser False."""
        code = ("import sys; from orquestador.tty import stdin_is_real_console as f;"
                "print(sys.stdin.isatty(), f())")
        r = subprocess.run([sys.executable, "-c", code], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True)
        self.assertTrue(r.stdout.strip().endswith("False"), r.stdout + r.stderr)

    def test_pipe_is_not_a_real_console(self):
        code = "from orquestador.tty import stdin_is_real_console as f; print(f())"
        r = subprocess.run([sys.executable, "-c", code], input="", capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "False")

    def test_cli_approve_without_tty_aborts(self):
        r = subprocess.run([sys.executable, "-m", "orquestador", "gate", "approve", "no-existe"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 1)
        self.assertIn("TTY", r.stdout + r.stderr)

    def test_cli_reject_without_tty_aborts(self):
        r = subprocess.run([sys.executable, "-m", "orquestador", "gate", "reject", "no-existe"],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 1)
        self.assertIn("TTY", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()


class ResumeHintTests(unittest.TestCase):
    """Tras `gate approve|reject`: sin `run` activo no avanza; con `--watch` vivo basta la decisión; el hint da ambos comandos."""

    def test_approve_gives_the_exact_command_and_does_not_promise_automatic_resume(self):
        from orquestador.gates_api import resume_hint
        h = resume_hint("approved", "E1")
        self.assertIn("orq run --real --tasks E1", h)
        self.assertIn("orq run --real --watch --tasks E1", h)
        self.assertIn("NO avanza sola", h)
        self.assertNotIn("python -m", h)
        self.assertIn("waiting_gate", h)
        self.assertIn("se reanudará", h)
        self.assertNotIn("El scheduler reanudará la tarea", h)

    def test_reject_says_the_task_will_be_cancelled_and_odd_ids_are_quoted(self):
        from orquestador.gates_api import resume_hint
        self.assertIn("se cancelará", resume_hint("rejected", "E1"))
        self.assertIn('--tasks "mi tarea"', resume_hint("approved", "mi tarea"))


class GateCliMessageTests(unittest.IsolatedAsyncioTestCase):
    """El comando `gate` imprime ese texto (la CLI real, con la base y los checkpoints sustituidos)."""

    async def _run_gate(self, action, typed, decide_error=None):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest import mock

        from orquestador import cli
        info = {"gate_id": 7, "task_id": "E1", "gate": "GATE-CIERRE", "mode": "verify", "plan": "plan", "plan_files": ["a.ts"], "evidence": "ev", "plan_hash": "ab" * 32}
        decided = []

        async def fake_show(*a, **k):
            return info

        async def fake_decide(saver, conn, task_id, decision, **k):
            if decide_error is not None:
                raise decide_error
            decided.append((task_id, decision))
            return info

        def fake_snapshot(conn, logs_dir, task_id, gate_id, gate, text):
            decided.append(("snapshot", gate_id, gate, text))
            return {}

        @asynccontextmanager
        async def fake_checkpointer(path):
            yield object()

        from orquestador import gate_flow      # 10a.2: presentar/congelar/decidir viven en gate_flow (la CLI los usa desde ahí)
        printed = []
        with mock.patch.object(gate_flow, "show_gate", fake_show), mock.patch.object(gate_flow, "decide", fake_decide), mock.patch.object(gate_flow, "write_snapshot", fake_snapshot), \
                mock.patch.object(cli, "init_db", lambda p: SimpleNamespace(close=lambda: None)), \
                mock.patch.object(cli, "open_checkpointer", fake_checkpointer), \
                mock.patch.object(cli, "stdin_is_real_console", lambda: True), \
                mock.patch.object(cli, "_repo_manager", lambda *a, **k: SimpleNamespace(guard=None)), \
                mock.patch("builtins.input", lambda prompt="": typed), \
                mock.patch.object(cli.console, "print", lambda s="", **k: printed.append(str(s))):
            await cli._gate(action, "E1")
        return "\n".join(printed), decided

    async def test_approve_prints_the_resume_command(self):
        text, decided = await self._run_gate("approve", "abababab")
        self.assertEqual([d[0] for d in decided], ["snapshot", "E1"])           # el snapshot se congela ANTES de registrar la decisión
        self.assertEqual(decided[0][1:3], (7, "GATE-CIERRE"))
        self.assertIn("GATE-CIERRE de E1", decided[0][3])
        self.assertEqual(decided[1], ("E1", "approved"))
        self.assertIn("orq run --real --tasks E1", text)
        self.assertNotIn("python -m orquestador", text)
        self.assertNotIn("El scheduler reanudará la tarea", text)

    async def test_a_decision_that_did_not_change_the_row_never_prints_registrado(self):
        """10a.1b: si `decide` falla (p. ej. otro decisor ganó), la CLI propaga el error y NO imprime «Registrado» ni el comando de reanudación."""
        printed = []
        with self.assertRaises(GateError) as c:
            from unittest import mock

            from orquestador import cli
            with mock.patch.object(cli.console, "print", lambda s="", **k: printed.append(str(s))):
                await self._run_gate("approve", "abababab", decide_error=GateError("el gate ya fue decidido por ana el 2026-11-19T10:00:00Z como rechazado"))
        self.assertIn("ya fue decidido por ana", str(c.exception))
        self.assertFalse(any("Registrado" in x or "orq run --real" in x for x in printed))

    async def test_reject_prints_cancel_and_the_command(self):
        text, decided = await self._run_gate("reject", "RECHAZAR")
        self.assertEqual([d[0] for d in decided], ["snapshot", "E1"])
        self.assertEqual(decided[1], ("E1", "rejected"))
        self.assertIn("se cancelará", text)
        self.assertIn("run --real --tasks E1", text)

    async def test_show_of_a_decided_gate_prints_decision_and_snapshot_state(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest import mock

        from orquestador import cli
        info = {"decided": True, "gate_id": 3, "gate": "GATE-CIERRE", "task_id": "E1", "plan_hash": "ab" * 32, "status": "approved",
                "requested_at": "2026-11-17T20:07:49Z", "decided_at": "2026-11-17T21:41:02Z", "decided_by": "usuario", "pre_v7": True,
                "snapshot": {"status": "SIN_SNAPSHOT", "path": None, "expected": None, "actual": None, "text": None}}

        async def fake_show(*a, **k):
            return info

        @asynccontextmanager
        async def fake_checkpointer(path):
            yield object()

        printed = []
        from orquestador import gate_flow      # 10a.2: presentar vive en gate_flow
        with mock.patch.object(gate_flow, "show_gate", fake_show), mock.patch.object(cli, "init_db", lambda p: SimpleNamespace(close=lambda: None)), \
                mock.patch.object(cli, "open_checkpointer", fake_checkpointer), mock.patch.object(cli, "_repo_manager", lambda *a, **k: SimpleNamespace(guard=None)), \
                mock.patch.object(cli.console, "print", lambda s="", **k: printed.append(str(s))):
            await cli._gate("show", "E1")                                 # sin error
        text = " ".join(printed)
        for piece in ("APROBADO por usuario", "2026-11-17T21:41:02Z", "sin snapshot (gate anterior a v7)"):
            self.assertIn(piece, text)
