"""9.1 (c): snapshot inmutable de la evidencia de cada gate y migración v7 (`gate_evidence`)."""
import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador import gate_snapshot as GS
from orquestador.db import tasks as T
from orquestador.db.domain import connect, init_db, schema_version
from orquestador.db.migrations import snapshot
from orquestador.gate_snapshot import ALTERADO, FALTA, NO_SNAPSHOT_TEXT, OK, SIN_SNAPSHOT, read_snapshot, write_snapshot
from orquestador.gates_api import GateError, decide, make_gate_snapshotter, render_decided, render_gate, show_gate
from tests.graphkit import approve_pending, kit
from tests.test_migration_v3 import seed_v2

V6_SQL = (Path(__file__).parent / "fixtures" / "schema_v6.sql").read_text(encoding="utf-8")
sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731


class SnapshotBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.logs = self.dir / "logs"
        self.conn = init_db(self.dir / "domain.sqlite")
        T.create_task(self.conn, "t1", "metria", "tarea")
        self.gate_id = T.open_gate(self.conn, "t1", "GATE-PLAN", "h" * 64)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def path(self):
        return GS.snapshot_path(self.logs, "t1", self.gate_id, "GATE-PLAN")


class WriteOnceTests(SnapshotBase):
    def test_writes_next_to_the_task_logs_and_registers_the_hash(self):
        r = write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "evidencia ñ")
        self.assertEqual(r["action"], "created")
        self.assertEqual(r["path"], self.logs / "t1" / f"gate-{self.gate_id}-GATE-PLAN.evidence.txt")
        data = r["path"].read_bytes()
        self.assertEqual(data.decode("utf-8"), "evidencia ñ")
        row = self.conn.execute("SELECT path, sha256, bytes FROM gate_evidence WHERE gate_id=?", (self.gate_id,)).fetchone()
        self.assertEqual(row, (str(r["path"]), sha(data), len(data)))
        self.assertEqual(list(r["path"].parent.glob("*.tmp-*")), [])

    def test_a_second_write_never_overwrites_the_file_or_the_row(self):
        write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "primera")
        before = self.path().read_bytes()
        r = write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "OTRA evidencia")
        self.assertEqual(r["action"], "exists")
        self.assertEqual(self.path().read_bytes(), before)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM gate_evidence").fetchone()[0], 1)
        self.assertEqual(read_snapshot(self.conn, self.gate_id)["text"], "primera")

    def test_kill_between_the_file_and_the_row_completes_without_rewriting(self):
        """Caída simulada entre los dos pasos: hay archivo y no hay fila. La siguiente llamada registra el hash del archivo EXISTENTE."""
        with mock.patch.object(GS, "_register", side_effect=KeyboardInterrupt("kill")):
            with self.assertRaises(KeyboardInterrupt):
                write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "texto original")
        self.assertTrue(self.path().exists())
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM gate_evidence").fetchone()[0], 0)
        original = self.path().read_bytes()
        r = write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "texto DISTINTO del reintento")
        self.assertEqual(r["action"], "completed")
        self.assertEqual(self.path().read_bytes(), original)                       # no se reescribió
        self.assertEqual(r["sha256"], sha(original))
        s = read_snapshot(self.conn, self.gate_id)
        self.assertEqual((s["status"], s["text"]), (OK, "texto original"))

    def test_kill_while_writing_leaves_no_half_file_under_the_real_name(self):
        with mock.patch.object(GS.os, "link", side_effect=KeyboardInterrupt("kill")):
            with self.assertRaises(KeyboardInterrupt):
                write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "x")
        self.assertFalse(self.path().exists())

    def test_task_ids_that_escape_the_logs_directory_are_refused(self):
        for bad in ("..", "a/b", "..\\x", ""):
            with self.assertRaises(ValueError, msg=bad):
                GS.snapshot_path(self.logs, bad, 1, "GATE-PLAN")


class ReadTests(SnapshotBase):
    def test_ok_missing_and_altered(self):
        write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "contenido")
        s = read_snapshot(self.conn, self.gate_id)
        self.assertEqual((s["status"], s["text"]), (OK, "contenido"))
        self.path().write_bytes(b"contenido alterado")
        s = read_snapshot(self.conn, self.gate_id)
        self.assertEqual(s["status"], ALTERADO)
        self.assertIsNone(s["text"])                                               # un archivo alterado no se muestra como válido
        self.assertNotEqual(s["expected"], s["actual"])
        self.path().unlink()
        s = read_snapshot(self.conn, self.gate_id)
        self.assertEqual((s["status"], s["text"]), (FALTA, None))

    def test_one_byte_change_is_detected(self):
        write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "abc")
        self.path().write_bytes(b"abd")
        self.assertEqual(read_snapshot(self.conn, self.gate_id)["status"], ALTERADO)

    def test_gate_without_a_row_is_pre_v7(self):
        self.assertEqual(read_snapshot(self.conn, self.gate_id)["status"], SIN_SNAPSHOT)


class TriggersTests(SnapshotBase):
    def test_update_and_delete_abort_and_the_row_is_intact(self):
        write_snapshot(self.conn, self.logs, "t1", self.gate_id, "GATE-PLAN", "abc")
        before = self.conn.execute("SELECT * FROM gate_evidence").fetchall()
        for stmt in ("UPDATE gate_evidence SET sha256='" + "0" * 64 + "'", "UPDATE gate_evidence SET path='otro'", "DELETE FROM gate_evidence"):
            with self.assertRaises(sqlite3.DatabaseError, msg=stmt) as cm:
                self.conn.execute(stmt)
            self.assertIn("inmutable", str(cm.exception))
        self.conn.rollback()
        self.assertEqual(self.conn.execute("SELECT * FROM gate_evidence").fetchall(), before)

    def test_sha256_must_look_like_a_sha256_and_the_gate_must_exist(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO gate_evidence VALUES (?, 'p', 'corto', 1, 'x')", (self.gate_id,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO gate_evidence VALUES (999, 'p', ?, 1, 'x')", ("0" * 64,))
        self.conn.rollback()


class ShowDecidedGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_show_of_a_decided_gate_reads_the_snapshot_and_never_needs_the_worktree(self):
        with tempfile.TemporaryDirectory() as logs:
            hook = lambda conn: {"gate_snapshotter": make_gate_snapshotter(conn, logs, lambda info, vals: "EVIDENCIA DEL DIFF")}  # noqa: E731
            async with kit(sched_kw=hook) as k:
                T.create_task(k.conn, "t1", "metria", "tarea")
                await k.sched.run_until_idle()
                pending = await show_gate(k.saver, k.conn, "t1", lambda info, vals: "EVIDENCIA DEL DIFF")
                await approve_pending(k)
                info = await show_gate(k.saver, k.conn, "t1")            # el gate ya está decidido
                self.assertTrue(info["decided"])
                self.assertEqual((info["status"], info["decided_by"]), ("approved", "tester"))
                self.assertEqual(info["snapshot"]["status"], OK)
                self.assertEqual(info["snapshot"]["text"], render_gate(pending))      # congelado = lo que se vio al abrir
                text = render_decided(info)
                for piece in ("APROBADO por tester", info["decided_at"], "EVIDENCIA DEL DIFF", "verificado"):
                    self.assertIn(piece, text)

    async def _decided_without_snapshot(self, k, backup_offset_days):
        """Un gate decidido ahora, sin snapshot, con (o sin) respaldo `d.v6.*` fechado `backup_offset_days` días respecto de hoy."""
        from datetime import datetime, timedelta
        if backup_offset_days is not None:
            bdir = k.dir / "backup"
            bdir.mkdir()
            stamp = (datetime.now() + timedelta(days=backup_offset_days)).strftime("%Y%m%dT%H%M%S")
            (bdir / f"d.v6.{stamp}.sqlite").write_bytes(b"")
        T.create_task(k.conn, "t1", "metria", "tarea")
        await k.sched.run_until_idle()
        await approve_pending(k)                                            # sin snapshotter: nadie congeló el gate al abrir
        info = await show_gate(k.saver, k.conn, "t1")
        self.assertEqual(info["snapshot"]["status"], SIN_SNAPSHOT)
        return info

    async def test_gate_decided_before_the_migration_says_pre_v7_without_error(self):
        async with kit() as k:
            info = await self._decided_without_snapshot(k, +1)              # la migración (respaldo) es POSTERIOR a la decisión
            self.assertIs(info["pre_v7"], True)
            text = render_decided(info)
            self.assertIn("sin snapshot (gate anterior a v7)", text)
            self.assertNotIn("falló al abrir", text)
            self.assertEqual(NO_SNAPSHOT_TEXT, "sin snapshot (gate anterior a v7)")

    async def test_gate_decided_after_the_migration_without_snapshot_says_it_failed(self):
        async with kit() as k:
            info = await self._decided_without_snapshot(k, -1)              # la migración fue ANTES de decidirse: debió tener snapshot
            self.assertIs(info["pre_v7"], False)
            text = render_decided(info)
            self.assertIn("snapshot no disponible: falló al abrir; ver errors", text)
            self.assertNotIn("anterior a v7", text)

    async def test_without_a_v6_backup_the_age_of_the_gate_is_reported_as_unknown(self):
        async with kit() as k:
            info = await self._decided_without_snapshot(k, None)
            self.assertIsNone(info["pre_v7"])
            text = render_decided(info)
            self.assertIn("no se pudo determinar", text)
            self.assertNotIn("(gate anterior a v7)", text)

    def test_cutoff_reads_the_newest_backup_stamp_as_local_time(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as d:
            conn = init_db(Path(d) / "domain.sqlite")
            self.assertIsNone(GS.migration_cutoff(conn))
            b = Path(d) / "backup"
            b.mkdir()
            for n in ("domain.v6.20261117T214902.sqlite", "domain.v6.20261110T080000.sqlite", "domain.v5.20261201T000000.sqlite"):
                (b / n).write_bytes(b"")
            want = datetime(2026, 11, 17, 21, 49, 2).astimezone(timezone.utc)
            self.assertEqual(GS.migration_cutoff(conn), want)
            conn.close()

    async def test_missing_and_altered_are_reported_for_a_decided_gate(self):
        with tempfile.TemporaryDirectory() as logs:
            hook = lambda conn: {"gate_snapshotter": make_gate_snapshotter(conn, logs, lambda info, vals: "EV")}  # noqa: E731
            async with kit(sched_kw=hook) as k:
                T.create_task(k.conn, "t1", "metria", "tarea")
                await k.sched.run_until_idle()
                await approve_pending(k)
                files = list(Path(logs).rglob("*.evidence.txt"))
                self.assertEqual(len(files), 1)
                files[0].write_bytes(b"EV alterado")
                text = render_decided(await show_gate(k.saver, k.conn, "t1"))
                self.assertIn("ALTERADO", text)
                self.assertNotIn("EV alterado", text)
                files[0].unlink()
                text = render_decided(await show_gate(k.saver, k.conn, "t1"))
                self.assertIn("FALTA", text)

    async def test_decide_still_refuses_a_gate_that_is_not_pending(self):
        async with kit() as k:
            T.create_task(k.conn, "t1", "metria", "tarea")
            await k.sched.run_until_idle()
            await approve_pending(k)
            with self.assertRaises(GateError):
                await decide(k.saver, k.conn, "t1", "approved", tty_ok=True, user="u", typed_prefix="x")

    async def test_a_failing_snapshotter_does_not_take_the_task_down(self):
        def boom(task_id, gate_id, gate, vals):
            raise OSError("disco lleno")
        async with kit(sched_kw=lambda conn: {"gate_snapshotter": boom}) as k:
            T.create_task(k.conn, "t1", "metria", "tarea")
            await k.sched.run_until_idle()
            self.assertEqual(T.get_status(k.conn, "t1"), "waiting_gate")
            self.assertIn("snapshot de evidencia", k.sched.errors["t1"])


class MigrationV7Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "domain.sqlite"
        conn = connect(self.path)
        conn.executescript(V6_SQL)
        seed_v2(conn)
        conn.commit()
        self.before = snapshot(conn)
        conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_adds_only_the_table_and_two_triggers_and_keeps_every_row(self):
        conn = init_db(self.path, migrate_v8=True)
        self.assertEqual(schema_version(conn), 9)
        self.assertEqual(snapshot(conn), self.before)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM gate_evidence").fetchone()[0], 0)
        trg = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        self.assertEqual(trg, {"gate_evidence_no_update", "gate_evidence_no_delete",
                               "gate_fingerprints_no_update", "gate_fingerprints_no_delete",    # v8 (10a.3) añade sus dos triggers
                               "task_write_grants_no_update", "task_write_grants_no_delete"})   # v9 (Etapa 12 F3a), los suyos
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        conn.close()

    def test_backup_is_made_and_is_a_faithful_v6_copy(self):
        init_db(self.path, migrate_v8=True).close()
        b = list((self.dir / "backup").glob("domain.v6.*.sqlite"))
        self.assertEqual(len(b), 1)
        c = sqlite3.connect(b[0])
        self.assertEqual((schema_version(c), snapshot(c)), (6, self.before))
        self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='gate_evidence'").fetchone())
        c.close()

    def test_migrated_and_fresh_databases_have_the_same_gate_evidence_ddl(self):
        migrated = init_db(self.path, migrate_v8=True)
        fresh = init_db(self.dir / "fresh.sqlite")
        q = "SELECT type, name, sql FROM sqlite_master WHERE name LIKE 'gate_evidence%' ORDER BY name"
        norm = lambda rows: [(t, n, " ".join(s.split())) for t, n, s in rows]  # noqa: E731
        self.assertEqual(norm(migrated.execute(q).fetchall()), norm(fresh.execute(q).fetchall()))
        self.assertEqual(len(fresh.execute(q).fetchall()), 3)
        migrated.close()
        fresh.close()

    def test_failure_rolls_back_and_leaves_v6(self):
        from orquestador.db import migrations
        with mock.patch.object(migrations, "snapshot", side_effect=[self.before, {"gates": (0, "x")}]):
            with self.assertRaises(migrations.MigrationError):
                init_db(self.path, migrate_v8=True)
        c = sqlite3.connect(self.path)
        self.assertEqual(schema_version(c), 6)
        self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='gate_evidence'").fetchone())
        c.close()

    def test_init_db_is_idempotent_once_on_v7(self):
        init_db(self.path, migrate_v8=True).close()
        init_db(self.path, migrate_v8=True).close()
        self.assertEqual(len(list((self.dir / "backup").glob("*.sqlite"))), 1)    # el segundo init_db no migra ni respalda


if __name__ == "__main__":
    unittest.main()
