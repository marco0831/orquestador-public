"""9.3: notificaciones ntfy. Solo servidor HTTP local falso: ninguna prueba sale a la red (el socket real rechaza todo lo que no sea loopback)."""
import os
import re
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from orquestador import notify
from orquestador.db import tasks as T
from orquestador.graph.nodes import Behavior
from orquestador.graph.state import TaskState
from orquestador.notify import Notifier, clean_id, message
from tests.graphkit import approve_pending, kit

ROOT = Path(__file__).resolve().parents[1]
TOPIC = "orq-prueba-tema_123"
real_create_connection = socket.create_connection


def loopback_only(address, *a, **k):
    if address[0] not in ("127.0.0.1", "localhost", "::1"):
        raise AssertionError(f"una prueba intentó salir a la red: {address[0]}")
    return real_create_connection(address, *a, **k)


class FakeNtfy:
    """Servidor HTTP local que registra lo recibido. mode: ok | error | slow."""

    def __init__(self, mode="ok", delay=2.0):
        self.mode, self.delay, self.requests = mode, delay, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append({"path": self.path, "body": body, "headers": dict(self.headers), "method": "POST"})
                if outer.mode == "slow":
                    time.sleep(outer.delay)
                self.send_response(500 if outer.mode == "error" else 200)
                self.end_headers()
                try:
                    self.wfile.write(b"{}")
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def bodies(self):
        return [r["body"].decode("utf-8") for r in self.requests]


class NotifyBase(unittest.TestCase):
    def setUp(self):
        p = mock.patch("socket.create_connection", loopback_only)
        p.start()
        self.addCleanup(p.stop)
        self.servers = []

    def tearDown(self):
        for s in self.servers:
            s.close()

    def server(self, **kw):
        s = FakeNtfy(**kw)
        self.servers.append(s)
        return s


class MessageTests(unittest.TestCase):
    def test_text_is_id_state_and_gate_only(self):
        self.assertEqual(message("E1", "waiting_gate", "GATE-PLAN"), "E1 waiting_gate GATE-PLAN")
        self.assertEqual(message("E1", "done"), "E1 done")
        self.assertEqual(message("E1", "failed"), "E1 failed")
        self.assertEqual(message("E1", "done", "GATE-PLAN"), "E1 done")                 # el gate solo acompaña a waiting_gate
        self.assertEqual(message("E1", "waiting_gate", "gate inventado"), "E1 waiting_gate")
        for st in ("running", "cancelled", "blocked", "waiting_lock", "pending", ""):
            self.assertIsNone(message("E1", st))

    def test_the_id_can_not_smuggle_paths_spaces_or_long_text(self):
        self.assertEqual(clean_id("a b/c\\d:e"), "a_b_c_d_e")
        self.assertEqual(clean_id("src/app/x.ts"), "src_app_x.ts")
        self.assertEqual(len(clean_id("x" * 500)), 40)
        self.assertEqual(clean_id(""), "tarea")
        self.assertRegex(message("C:\\repo\\metria x", "done"), r"^[A-Za-z0-9._-]+ done$")


class TopicTests(NotifyBase):
    def test_no_topic_sends_nothing_and_leaves_no_error(self):
        s = self.server()
        for env in ({}, {"ORQ_NTFY_TOPIC": ""}, {"ORQ_NTFY_TOPIC": "   "}):
            n = Notifier(env, server=s.url)
            with self.assertNoLogs("orquestador.notify"):
                self.assertIsNone(n.notify("E1", "done"))
                n.flush()
        self.assertEqual(s.requests, [])

    def test_invalid_topics_are_not_used(self):
        s = self.server()
        for bad in ("con espacio", "a/b", "../x", "x" * 65, "tema?x=1", "te\nma"):
            self.assertIsNone(Notifier({"ORQ_NTFY_TOPIC": bad}, server=s.url).notify("E1", "done"), bad)
        self.assertEqual(s.requests, [])

    def test_topic_comes_only_from_the_environment_variable(self):
        s = self.server()
        with mock.patch.dict(os.environ, {"ORQ_NTFY_TOPIC": TOPIC}):
            n = Notifier(server=s.url)                                                  # sin `env`: lee os.environ
            n.notify("E1", "done").join(5)
        self.assertEqual(s.requests[0]["path"], f"/{TOPIC}")
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ORQ_NTFY_TOPIC", None)
            self.assertIsNone(Notifier(server=s.url).notify("E1", "done"))
        self.assertEqual(len(s.requests), 1)

    def test_the_topic_is_never_in_config_the_repo_or_the_source(self):
        """Nunca en `config/` ni en el repo: la variable solo se nombra en notify.py (y en pruebas/docs); si hay un tema real definido, su valor no está en ningún archivo."""
        for p in (ROOT / "config").rglob("*"):
            if p.is_file():
                self.assertNotIn("ntfy", p.read_text(encoding="utf-8", errors="replace").lower(), p.name)
        named = [p.relative_to(ROOT).as_posix() for p in (ROOT / "src").rglob("*.py") if "ORQ_NTFY_TOPIC" in p.read_text(encoding="utf-8")]
        self.assertEqual(named, ["src/orquestador/notify.py"])
        real = os.environ.get("ORQ_NTFY_TOPIC")
        if real and real != TOPIC:
            for p in ROOT.rglob("*"):
                if p.is_file() and ".venv" not in p.parts and ".git" not in p.parts and "__pycache__" not in p.parts and p.suffix in (".py", ".md", ".toml", ".json", ".txt", ".sql"):
                    self.assertNotIn(real, p.read_text(encoding="utf-8", errors="replace"), p.name)


class SendTests(NotifyBase):
    def test_exact_request(self):
        s = self.server()
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url)
        n.notify("E1", "waiting_gate", "GATE-CIERRE").join(5)
        n.notify("E1", "done").join(5)
        n.notify("E2", "failed").join(5)
        self.assertEqual(s.bodies(), ["E1 waiting_gate GATE-CIERRE", "E1 done", "E2 failed"])
        for r in s.requests:
            self.assertEqual((r["method"], r["path"]), ("POST", f"/{TOPIC}"))
            self.assertEqual(r["headers"]["Content-Type"], "text/plain; charset=utf-8")
            self.assertNotIn("Title", r["headers"])
            self.assertNotIn("Authorization", r["headers"])
        self.assertEqual(n.last_status, 200)

    def test_not_notifiable_states_send_nothing(self):
        s = self.server()
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url)
        self.assertIsNone(n.notify("E1", "running"))
        self.assertEqual(s.requests, [])

    def test_timeout_does_not_block_the_caller(self):
        s = self.server(mode="slow", delay=2.0)
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url, timeout=0.3, flush_timeout=1.0)
        t0 = time.monotonic()
        with self.assertLogs("orquestador.notify", "WARNING") as cm:
            th = n.notify("E1", "done")
            self.assertLess(time.monotonic() - t0, 0.5)                                 # notify() vuelve de inmediato
            th.join(5)
        self.assertLess(time.monotonic() - t0, 1.8)                                     # y el envío se rindió por el timeout, sin esperar los 2 s
        self.assertIsNone(n.last_status)
        self.assertTrue(any("no se pudo enviar" in m for m in cm.output))

    def test_notify_returns_at_once_even_when_the_server_is_slow_but_within_the_timeout(self):
        s = self.server(mode="slow", delay=1.0)
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url, timeout=5.0, flush_timeout=5.0)
        t0 = time.monotonic()
        n.notify("E1", "done")
        self.assertLess(time.monotonic() - t0, 0.4)                                     # el envío tarda ~1 s: el llamador no lo espera
        n.flush()
        self.assertGreaterEqual(time.monotonic() - t0, 0.8)
        self.assertEqual(s.bodies(), ["E1 done"])

    def test_http_error_and_refused_connection_only_log(self):
        s = self.server(mode="error")
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url)
        with self.assertLogs("orquestador.notify", "WARNING") as cm:
            n.notify("E1", "done").join(5)
        self.assertIn("HTTPError", cm.output[0])
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            dead = sk.getsockname()[1]                                                  # puerto cerrado
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=f"http://127.0.0.1:{dead}")
        with self.assertLogs("orquestador.notify", "WARNING") as cm:
            n.notify("E1", "done").join(5)
        self.assertIn("no se pudo enviar", cm.output[0])

    def test_the_log_never_contains_the_topic_or_the_url(self):
        s = self.server(mode="error")
        with self.assertLogs("orquestador.notify", "WARNING") as cm:
            Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url).notify("E1", "done").join(5)
        text = "\n".join(cm.output)
        self.assertNotIn(TOPIC, text)
        self.assertNotIn(s.url, text)
        self.assertNotIn("127.0.0.1", text)

    def test_nothing_in_the_tests_reaches_the_real_network(self):
        with self.assertRaises(AssertionError):
            socket.create_connection(("ntfy.sh", 443), 1)                                # la guarda de esta clase de pruebas
        self.assertEqual(notify.DEFAULT_SERVER, "https://ntfy.sh")
        self.assertEqual(notify.TIMEOUT_S, 5.0)

    def test_flush_waits_for_pending_sends(self):
        s = self.server(mode="slow", delay=0.4)
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url, timeout=3, flush_timeout=3)
        n.notify("E1", "done")
        n.flush()
        self.assertEqual(s.bodies(), ["E1 done"])


class SchedulerIntegrationTests(NotifyBase, unittest.IsolatedAsyncioTestCase):
    def _kw(self, n):
        # modo experiment: termina en `done` (el release de `full` es fail-closed desde 9.4b y notificaría `failed`)
        return lambda conn: {"notifier": n, "initial_state": lambda tid: TaskState(task_id=tid, mode="experiment")}

    async def _run_to_the_end(self, k):
        T.create_task(k.conn, "t1", "metria", "Requerimiento secreto en src/app/x.ts")
        await k.sched.run_until_idle()
        for _ in range(6):
            if not await approve_pending(k):
                break
            await k.sched.run_until_idle()

    async def test_waiting_gate_with_the_gate_name_and_done(self):
        s = self.server()
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url)
        async with kit(sched_kw=self._kw(n)) as k:
            await self._run_to_the_end(k)
            self.assertEqual(T.get_status(k.conn, "t1"), "done")
        b = s.bodies()
        self.assertEqual(b[0], "t1 waiting_gate GATE-PLAN")
        self.assertEqual(b[-1], "t1 done")
        self.assertTrue(all(re.fullmatch(r"t1 (waiting_gate GATE-[A-Z]+|done)", x) for x in b), b)

    async def test_failed(self):
        s = self.server()
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url)
        async with kit(behavior=Behavior(fail_tasks={"t1"}), sched_kw=self._kw(n)) as k:
            T.create_task(k.conn, "t1", "metria", "x")
            await k.sched.run_until_idle()
            self.assertEqual(T.get_status(k.conn, "t1"), "failed")
        self.assertEqual(s.bodies(), ["t1 failed"])

    async def test_text_has_no_repo_paths_requirement_or_costs(self):
        s = self.server()
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url)
        async with kit(sched_kw=self._kw(n)) as k:
            await self._run_to_the_end(k)
        self.assertTrue(s.requests)
        for body in s.bodies():
            for forbidden in ("metria", "src/", "app/", "x.ts", "Requerimiento", "secreto", "USD", "$", "\\", ":", "orq/", "diff"):
                self.assertNotIn(forbidden, body)
            self.assertLessEqual(len(body), 60)

    async def test_no_topic_no_requests_and_the_flow_is_unchanged(self):
        s = self.server()
        n = Notifier({}, server=s.url)
        async with kit(sched_kw=self._kw(n)) as k:
            await self._run_to_the_end(k)
            self.assertEqual(T.get_status(k.conn, "t1"), "done")
            self.assertEqual(k.sched.errors, {})
        self.assertEqual(s.requests, [])

    async def test_network_failures_never_touch_the_task_or_the_scheduler(self):
        for mode, kw in (("error", {}), ("slow", {"timeout": 0.2, "flush_timeout": 0.5})):
            s = self.server(mode=mode, delay=1.0)
            n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url, **kw)
            async with kit(sched_kw=self._kw(n)) as k:
                t0 = time.monotonic()
                with self.assertLogs("orquestador.notify", "WARNING"):
                    await self._run_to_the_end(k)
                self.assertEqual(T.get_status(k.conn, "t1"), "done", mode)
                self.assertEqual(k.sched.errors, {}, mode)
                self.assertLess(time.monotonic() - t0, 25, mode)

    async def test_a_notifier_that_raises_does_not_break_the_scheduler(self):
        class Boom:
            def notify(self, *a, **k):
                raise RuntimeError("falla inesperada")

            def flush(self):
                raise RuntimeError("falla inesperada")

        async with kit(sched_kw=lambda conn: {"notifier": Boom(), "initial_state": lambda tid: TaskState(task_id=tid, mode="experiment")}) as k:
            await self._run_to_the_end(k)
            self.assertEqual(T.get_status(k.conn, "t1"), "done")
            self.assertEqual(k.sched.errors, {})

    async def test_repo_not_ready_failure_is_notified_too(self):
        s = self.server()
        n = Notifier({"ORQ_NTFY_TOPIC": TOPIC}, server=s.url)
        async with kit(sched_kw=lambda conn: {"notifier": n, "preflight": lambda short: "repo sin preparar"}) as k:
            T.create_task(k.conn, "t1", "metria", "x")
            await k.sched.run_until_idle()
            self.assertEqual(T.get_status(k.conn, "t1"), "failed")
        self.assertEqual(s.bodies(), ["t1 failed"])


class CliWiringTests(unittest.IsolatedAsyncioTestCase):
    """`run --stub-nodes` es un ensayo sin agentes: no notifica. `run --real` sí lleva un Notifier al scheduler."""

    async def _run(self, stub):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from orquestador import cli
        got = {}

        class FakeSched:
            errors = {}

            async def run_until_idle(self):
                return {}

        def fake_build(conn, behavior, saver, cfg, rm, pm, lock, runtime, **kw):
            got.update(kw)
            return None, FakeSched(), None

        @asynccontextmanager
        async def fake_ck(path):
            yield object()

        # `run` real lee `scheduler.retire` al terminar (Etapa 10b); antes la prueba pasaba None y fallaba ahí (preexistente, visto en la Etapa 11).
        boot = SimpleNamespace(repos=None, scheduler=SimpleNamespace(retire=SimpleNamespace(auto_clean_on_done=False)), permissions=None)
        with mock.patch.object(cli, "init_db", lambda p: SimpleNamespace(close=lambda: None)), mock.patch.object(cli, "open_checkpointer", fake_ck),                 mock.patch("orquestador.graph.production.build_production", fake_build),                 mock.patch("orquestador.graph.production.make_initial_state", lambda conn, repos: None),                 mock.patch("orquestador.git.repo_manager.RepoManager", lambda repos, **kw: SimpleNamespace(guard=None)),                 mock.patch.object(cli, "make_gate_snapshotter", lambda *a, **k: None), mock.patch("orquestador.evidence.make_evidence_builder", lambda *a, **k: None),                 mock.patch.object(cli, "_validate_real_tasks", lambda *a: []), mock.patch.object(cli, "_confirm_real_run", lambda *a: None),                 mock.patch.object(cli, "_build_real_runtime", lambda *a: None), mock.patch.object(cli.console, "print", lambda *a, **k: None):
            await cli._run_scheduler(boot, None, stub, ["t1"] if not stub else None)
        return got

    async def test_stub_nodes_do_not_notify(self):
        self.assertIsNone((await self._run(True))["notifier"])

    async def test_real_runs_carry_a_notifier(self):
        self.assertIsInstance((await self._run(False))["notifier"], Notifier)


if __name__ == "__main__":
    unittest.main()
