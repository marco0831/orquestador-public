"""10a.1b: la decisión de un gate es UNA transacción (BEGIN IMMEDIATE) y nunca informa un éxito que no ocurrió.

Cubre: dos decisores concurrentes (gana uno; el otro recibe quién/cuándo/qué); el UPDATE de una fila (rowcount); un escritor retenido (espera y
decide, o vence con un mensaje claro y SIN esperar de más); la transacción de verdad (nadie más decide mientras corren las comprobaciones finales);
el `busy_timeout` se restaura; y que abrir el checkpointer (DDL de `setup()`) no se bloquea con un run escribiendo.
Mutaciones de 10a.1b: quitar el chequeo de rowcount, decidir fuera de la transacción, sin busy_timeout.
"""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path

from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import GateError


class Base:
    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "domain.sqlite"
        conn = init_db(self.path)
        T.create_task(conn, "T-1", "candidato", "tarea")
        self.gate = T.open_gate(conn, "T-1", "GATE-PLAN", "ab" * 32)
        conn.close()
        self.conns: list[sqlite3.Connection] = []
        return self

    def __exit__(self, *exc):
        for c in self.conns:
            c.close()
        self._tmp.cleanup()

    def conn(self, **kw) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, **kw)
        self.conns.append(c)
        return c

    def row(self):
        c = sqlite3.connect(self.path)
        try:
            return c.execute("SELECT status, decided_by FROM gates WHERE id=?", (self.gate,)).fetchone()
        finally:
            c.close()


class DecideTransactionTests(unittest.TestCase):
    def test_a_pending_gate_is_decided_once(self):
        with Base() as b:
            T.decide_gate(b.conn(), b.gate, "approved", "ana", expected_hash="ab" * 32)
            self.assertEqual(b.row(), ("approved", "ana"))

    def test_the_second_decider_gets_who_when_and_what(self):
        with Base() as b:
            T.decide_gate(b.conn(), b.gate, "approved", "ana")
            with self.assertRaises(GateError) as c:
                T.decide_gate(b.conn(), b.gate, "rejected", "beto")
            msg = str(c.exception)
            self.assertIn("ya fue decidido por ana el 20", msg)          # quién y cuándo (ISO que empieza por el año)
            self.assertIn("como aprobado", msg)                           # qué
            self.assertEqual(b.row(), ("approved", "ana"))               # la decisión del primero no se pisa

    def test_two_concurrent_deciders_exactly_one_wins(self):
        with Base() as b:
            barrier = threading.Barrier(2)
            out: dict[str, object] = {}

            def decide(user, verdict):
                conn = sqlite3.connect(b.path)
                try:
                    barrier.wait()
                    T.decide_gate(conn, b.gate, verdict, user)
                    out[user] = "ok"
                except GateError as e:
                    out[user] = str(e)
                finally:
                    conn.close()
            ts = [threading.Thread(target=decide, args=("ana", "approved")), threading.Thread(target=decide, args=("beto", "rejected"))]
            [t.start() for t in ts]
            [t.join(20) for t in ts]
            winners = [u for u, v in out.items() if v == "ok"]
            losers = [u for u, v in out.items() if v != "ok"]
            self.assertEqual((len(winners), len(losers)), (1, 1), out)
            self.assertIn(f"ya fue decidido por {winners[0]} el ", out[losers[0]])
            self.assertEqual(b.row()[1], winners[0])

    def test_an_update_that_changes_no_row_is_an_error_not_a_success(self):
        """Mutación «quitar el chequeo de rowcount»: con el gate pendiente y releído, un UPDATE que no cambia nada NO debe darse por registrado."""
        class Sneaky(sqlite3.Connection):
            def execute(self, sql, params=()):
                if sql.startswith("UPDATE gates"):
                    params = (*params[:3], -1)                            # otro decisor se llevó el gate entre la relectura y el UPDATE
                return super().execute(sql, params)
        with Base() as b:
            conn = b.conn(factory=Sneaky)
            with self.assertRaises(GateError) as c:
                T.decide_gate(conn, b.gate, "approved", "ana")
            self.assertIn("no cambió ninguna fila", str(c.exception))
            self.assertEqual(b.row(), ("pending", None))

    def test_a_changed_plan_hash_or_a_failing_final_check_writes_nothing(self):
        with Base() as b:
            with self.assertRaises(GateError) as c:
                T.decide_gate(b.conn(), b.gate, "approved", "ana", expected_hash="00" * 32)
            self.assertIn("plan_hash", str(c.exception))

            def bad(_conn):
                raise GateError("el snapshot no es confiable")
            with self.assertRaises(GateError):
                T.decide_gate(b.conn(), b.gate, "approved", "ana", check=bad)
            self.assertEqual(b.row(), ("pending", None))

    def test_nobody_else_can_decide_while_the_final_checks_run(self):
        """Mutación «decidir fuera de la transacción»: dentro de `check` (ya releído el gate) otro decisor NO puede escribir; sin BEGIN IMMEDIATE sí."""
        with Base() as b:
            seen = {}

            def check(_conn):
                other = b.conn()
                t0 = time.monotonic()
                try:
                    T.decide_gate(other, b.gate, "rejected", "beto", busy_ms=300)
                    seen["other"] = "decidió"
                except GateError as e:
                    seen["other"] = str(e)
                seen["waited"] = time.monotonic() - t0
            T.decide_gate(b.conn(), b.gate, "approved", "ana", check=check)
            self.assertIn("ocupada", seen["other"])
            self.assertEqual(b.row(), ("approved", "ana"))


class BusyWriterTests(unittest.TestCase):
    def _hold_writer(self, b: Base, seconds: float) -> threading.Thread:
        ready = threading.Event()

        def hold():
            w = sqlite3.connect(b.path, isolation_level=None)
            w.execute("BEGIN IMMEDIATE")                                  # como un run que escribe
            ready.set()
            time.sleep(seconds)
            w.execute("ROLLBACK")
            w.close()
        t = threading.Thread(target=hold)
        t.start()
        self.assertTrue(ready.wait(10))
        return t

    def test_waits_for_a_writer_and_then_decides(self):
        with Base() as b:
            t = self._hold_writer(b, 0.6)
            T.decide_gate(b.conn(), b.gate, "approved", "ana", busy_ms=10_000)
            t.join(10)
            self.assertEqual(b.row(), ("approved", "ana"))

    def test_gives_up_with_a_clear_message_and_does_not_wait_longer_than_asked(self):
        """Mutación «sin busy_timeout»: sin el PRAGMA, la espera sería la de sqlite3 por defecto (5 s), no la pedida."""
        with Base() as b:
            t = self._hold_writer(b, 8)
            t0 = time.monotonic()
            with self.assertRaises(GateError) as c:
                T.decide_gate(b.conn(), b.gate, "approved", "ana", busy_ms=300)
            waited = time.monotonic() - t0
            self.assertLess(waited, 3.0)
            self.assertIn("ocupada", str(c.exception))
            self.assertIn("NO se registró nada", str(c.exception))
            self.assertEqual(b.row(), ("pending", None))
            t.join(20)

    def test_the_previous_busy_timeout_is_restored(self):
        with Base() as b:
            conn = b.conn()
            before = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            T.decide_gate(conn, b.gate, "approved", "ana", busy_ms=1234)
            self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], before)


class DecideApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_decider_that_loses_the_race_after_showing_the_gate_gets_the_error(self):
        """`decide` leyó el gate pendiente y, antes de escribir, otro decisor lo decidió: el error dice quién/cuándo/qué y no se pisa nada."""
        from unittest import mock

        from orquestador.gates_api import decide, show_gate
        from tests.graphkit import kit
        async with kit() as k:
            T.create_task(k.conn, "t1", "metria", "tarea")
            await k.sched.run_until_idle()
            info = await show_gate(k.saver, k.conn, "t1")
            real = T.decide_gate

            def other_wins_first(conn, gate_id, status, by, **kw):
                other = sqlite3.connect(k.conn.execute("PRAGMA database_list").fetchone()[2])
                try:
                    real(other, gate_id, "rejected", "otra-persona")
                finally:
                    other.close()
                return real(conn, gate_id, status, by, **kw)
            with mock.patch.object(T, "decide_gate", other_wins_first), self.assertRaises(GateError) as c:
                await decide(k.saver, k.conn, "t1", "approved", tty_ok=True, user="yo", typed_prefix=info["plan_hash"][:8])
            self.assertIn("ya fue decidido por otra-persona", str(c.exception))
            self.assertIn("como rechazado", str(c.exception))
            self.assertEqual(T.latest_gate(k.conn, "t1")[3:5], ("rejected", "otra-persona"))


class CheckpointerSetupDoesNotBlockTests(unittest.IsolatedAsyncioTestCase):
    async def test_opening_the_checkpointer_with_a_run_writing_does_not_wait(self):
        """Verificado en 10a.1b: con el esquema ya creado, `saver.setup()` (CREATE IF NOT EXISTS) no toma el candado de escritura. Si una versión
        futura de langgraph lo cambia, esta prueba lo avisa antes de que `gate approve` se bloquee contra un run activo."""
        from orquestador.persistence import open_checkpointer
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "cp.sqlite"
            async with open_checkpointer(p):
                pass
            w = sqlite3.connect(p, isolation_level=None)
            w.execute("BEGIN IMMEDIATE")
            try:
                t0 = time.monotonic()
                async with open_checkpointer(p):
                    pass
                self.assertLess(time.monotonic() - t0, 2.0)
            finally:
                w.execute("ROLLBACK")
                w.close()


if __name__ == "__main__":
    unittest.main()
