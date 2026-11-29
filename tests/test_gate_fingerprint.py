"""Etapa 10a.3: huella de estado de GATE-CIERRE (base, árbol y harness). Repositorios y bases TEMPORALES; nunca la base real.

Cubre: el harness canónico (solo ejecuciones del orquestador, sin rutas, tiempos ni ids); la tabla `gate_fingerprints` (inmutable,
migración v7 -> v8 explícita); el cálculo real con Git (base, árbol, ignorados); y la decisión de GATE-CIERRE (bloqueo por componente,
recuperación, reanudación). Las mutaciones de 10a.3 están en scripts/mutants/cierre_10a3.py.
"""
from __future__ import annotations

import asyncio
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from orquestador import gate_fingerprint as GF
from orquestador.db import tasks as T
from orquestador.db.domain import init_db
from orquestador.errors import GateError, OrchestratorError
from orquestador.gates_api import decide, make_gate_snapshotter, show_gate
from orquestador.git.repo_manager import RepoManager
from orquestador.graph.state import TaskState
from tests.gitkit import git, make_env
from tests.graphkit import approve_pending, kit
from tests.realkit import repo_cfg

# Etapa 12 F3a: una base nueva ya es v9; para simular una v7 hay que quitar también lo de la v9.
V9_DROP = "DROP TRIGGER task_write_grants_no_update; DROP TRIGGER task_write_grants_no_delete; DROP TABLE task_write_grants; "


def _vals(**over):
    v = {"plan_files": ["src/a.ts"], "mode": "verify",
         "build": {"ok": True, "exit_code": 0, "seconds": 1.2, "log": "/x/build.log", "tail": "compilado en 1.2s"},
         "unit_baseline": {"ok": True, "exit_code": 0, "seconds": 3.0, "log": "/x/base.log", "tail": "Tests  10 passed (10)"},
         "unit_run": {"ok": True, "exit_code": 0, "seconds": 5.0, "log": "/x/unit.log", "tail": "Tests  12 passed (12)",
                      "_run": {"run_id": "r1", "cost_usd": 0.1}},
         "e2e_run": {"ok": True, "exit_code": 0, "seconds": 9.0, "log": "/x/e2e.log", "tail": "e2e", "port": 4411,
                     "report": {"expected": 3, "unexpected": 0, "flaky": 0, "skipped": 0, "path": "/x/r.json"},
                     "changes": {"created": [], "modified": [], "deleted": []}},
         "review": {"verdict": "approve", "summary": "bien"}}
    v.update(over)
    return v


class HarnessCanonicalTests(unittest.TestCase):
    def test_experiment_harness_is_build_plan_files_and_mode_only(self):
        payload = GF.harness_payload(_vals(), "experiment")
        self.assertEqual(set(payload), {"mode", "plan_files", "build"})

    def test_log_paths_times_run_ids_and_cost_do_not_change_the_hash(self):
        """Mutación 4: si la huella incluye la ruta del log, este test falla (la ruta depende de ORQUESTADOR_HOME)."""
        a = _vals()
        b = _vals(build={**_vals()["build"], "log": "/otra/carpeta/build.log", "seconds": 99.0},
                  unit_run={**_vals()["unit_run"], "log": "/otra/unit.log", "seconds": 77.0, "_run": {"run_id": "zz", "cost_usd": 9.9},
                            "tail": "Tests  12 passed (12) en 8.4s"})
        self.assertEqual(GF.harness_hash(a, "verify"), GF.harness_hash(b, "verify"))

    def test_exit_codes_and_report_counts_change_the_hash(self):
        base = GF.harness_hash(_vals(), "verify")
        bad_exit = _vals(unit_run={**_vals()["unit_run"], "ok": False, "exit_code": 1})
        bad_report = _vals(e2e_run={**_vals()["e2e_run"], "report": {"expected": 2, "unexpected": 1, "flaky": 0, "skipped": 0}})
        self.assertNotEqual(base, GF.harness_hash(bad_exit, "verify"))
        self.assertNotEqual(base, GF.harness_hash(bad_report, "verify"))

    def test_the_review_is_not_part_of_the_harness_and_plan_files_order_is_irrelevant(self):
        base = GF.harness_hash(_vals(), "verify")
        self.assertEqual(base, GF.harness_hash(_vals(review={"verdict": "request_changes"}), "verify"))
        self.assertEqual(GF.harness_hash(_vals(plan_files=["b.ts", "a.ts"]), "verify"),
                         GF.harness_hash(_vals(plan_files=["a.ts", "b.ts"]), "verify"))
        self.assertNotEqual(GF.harness_hash(_vals(plan_files=["a.ts"]), "verify"), GF.harness_hash(_vals(plan_files=["a.ts", "c.ts"]), "verify"))


class FingerprintStoreTests(unittest.TestCase):
    FP1 = {"base": "a" * 40, "tree": "b" * 40, "harness": "c" * 64}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        self.path = self.d / "domain.sqlite"
        conn = init_db(self.path)
        T.create_task(conn, "t1", "metria", "x", mode="experiment")
        self.gate = T.open_gate(conn, "t1", "GATE-CIERRE", "ab" * 32)
        conn.close()

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_fingerprint_is_recorded_once_and_never_overwritten(self):
        conn = init_db(self.path)
        GF.record(conn, self.gate, self.FP1)
        GF.record(conn, self.gate, {"base": "f" * 40, "tree": "e" * 40, "harness": "d" * 64})
        self.assertEqual(GF.stored(conn, self.gate), self.FP1)
        conn.close()

    def test_update_and_delete_are_refused_on_a_migrated_database(self):
        """Mutación 5: quitar el trigger de UPDATE de la migración v8 hace fallar esta prueba (la v8 se prueba migrando, no solo en fresco)."""
        conn = init_db(self.path)
        GF.record(conn, self.gate, self.FP1)
        conn.close()
        v7 = self.d / "v7.sqlite"
        shutil.copy(self.path, v7)
        c = sqlite3.connect(v7)
        c.executescript("DROP TRIGGER gate_fingerprints_no_update; DROP TRIGGER gate_fingerprints_no_delete; "
                        "DROP TABLE gate_fingerprints; " + V9_DROP + "UPDATE schema_version SET version = 7;")
        c.commit()
        c.close()
        migrated = init_db(v7, migrate_v8=True)
        try:
            GF.record(migrated, self.gate, self.FP1)
            # valores VÁLIDOS (40 caracteres): solo el trigger puede rechazar el cambio, no un CHECK de longitud
            with self.assertRaises(sqlite3.DatabaseError) as u:
                migrated.execute("UPDATE gate_fingerprints SET base = ?", ("f" * 40,))
            self.assertIn("inmutable", str(u.exception))
            with self.assertRaises(sqlite3.DatabaseError) as d:
                migrated.execute("DELETE FROM gate_fingerprints")
            self.assertIn("inmutable", str(d.exception))
        finally:
            migrated.close()

    def test_changed_names_the_components_that_moved(self):
        live = {"base": "a" * 40, "tree": "0" * 40, "harness": "1" * 64}
        self.assertEqual(GF.changed(self.FP1, live), ["tree", "harness"])
        self.assertEqual(GF.changed(self.FP1, dict(self.FP1)), [])

    def test_migration_refuses_without_the_flag_before_any_backup_and_migrates_with_it(self):
        conn = init_db(self.path)
        conn.executescript("DROP TRIGGER gate_fingerprints_no_update; DROP TRIGGER gate_fingerprints_no_delete; "
                           "DROP TABLE gate_fingerprints; " + V9_DROP + "UPDATE schema_version SET version = 7;")
        conn.commit()
        conn.close()
        with self.assertRaises(OrchestratorError) as e:
            init_db(self.path)                                             # sin el flag: rechaza ANTES de respaldar o migrar
        self.assertIn("etapa12_migrate_v9", str(e.exception))
        self.assertFalse((self.d / "backup").exists())
        conn = init_db(self.path, migrate_v8=True)
        self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone()[0], 9)
        self.assertTrue(any(p.name.startswith("domain.v7.") for p in (self.d / "backup").glob("*.sqlite")))
        conn.close()


class RealTreeTests(unittest.TestCase):
    """Git real en un worktree temporal: base, árbol y ignorados."""

    def setUp(self):
        self.e = make_env()
        self.cfg = repo_cfg(self.e)
        self.rm = RepoManager(self.cfg, sandbox_root=Path(self.e.root) / "sandbox")
        self.conn = init_db(Path(self.e.root) / "d.sqlite")
        self.wt = self.rm.create_worktree("repoa", "T-1", "exp", "t1", do_fetch=False)
        git(self.wt.path, "config", "user.name", "t")
        git(self.wt.path, "config", "user.email", "t@example.com")
        T.create_task(self.conn, "T-1", "repoa", "x", mode="experiment")
        T.set_worktree(self.conn, "T-1", str(self.wt.path), self.wt.branch)
        self.meta = T.get_meta(self.conn, "T-1")

    def tearDown(self):
        self.conn.close()
        self.e.tmp.cleanup()

    def test_base_is_head_and_the_fingerprint_is_stable_without_changes(self):
        a = GF.compute(self.rm, self.meta, _vals())
        b = GF.compute(self.rm, self.meta, _vals())
        self.assertEqual(a, b)
        self.assertEqual(a["base"], git(self.wt.path, "rev-parse", "HEAD").strip())

    def test_a_tracked_change_moves_the_tree_and_reverting_restores_it(self):
        """Mutación 3: el árbol como HEAD^{tree} no ve los cambios sin confirmar; este test lo detecta."""
        before = GF.compute(self.rm, self.meta, _vals())["tree"]
        f = self.wt.path / "src" / "a.ts"                                  # versionado en la plantilla: se restaura su contenido original
        original = f.read_bytes()
        f.write_text("export const a = 2;\n", encoding="utf-8")
        changed = GF.compute(self.rm, self.meta, _vals())["tree"]
        self.assertNotEqual(before, changed)
        f.write_bytes(original)
        self.assertEqual(before, GF.compute(self.rm, self.meta, _vals())["tree"])

    def test_an_ignored_file_does_not_move_the_tree_as_in_the_release(self):
        (self.wt.path / ".gitignore").write_text("local-only.log\n", encoding="utf-8")
        git(self.wt.path, "add", ".gitignore")
        git(self.wt.path, "commit", "-m", "ignorar local-only.log")
        before = GF.compute(self.rm, self.meta, _vals())
        (self.wt.path / "local-only.log").write_text("ruido\n", encoding="utf-8")
        self.assertEqual(before["tree"], GF.compute(self.rm, self.meta, _vals())["tree"])


class CierreDecisionTests(unittest.TestCase):
    """GATE-CIERRE de un experimento real del grafo (kit), con una huella FALSA controlada por el test: se prueba la comparación y el
    bloqueo; el cálculo real con Git está en RealTreeTests."""

    class Fp:
        def __init__(self):
            self.v = {"base": "a" * 40, "tree": "b" * 40, "harness": "c" * 64}

        def __call__(self, task_id, vals):
            return dict(self.v)

    def setUp(self):
        self._logs = tempfile.TemporaryDirectory()
        self.logs = Path(self._logs.name)

    def tearDown(self):
        self._logs.cleanup()

    async def _to_cierre(self, k, fp):
        """Un experimento hasta GATE-CIERRE pendiente. La huella se fija al ABRIR el gate, como en producción (el scheduler llama al hook)."""
        T.create_task(k.conn, "t1", "metria", "x", mode="experiment")
        await k.sched.run_until_idle()
        await approve_pending(k)                                           # GATE-PLAN
        await k.sched.run_until_idle()
        g = T.latest_gate(k.conn, "t1")
        self.assertEqual((g[1], g[3]), ("GATE-CIERRE", "pending"))
        return await show_gate(k.saver, k.conn, "t1")

    def _kit_kw(self, fp, *, snapshot_fingerprint=True):
        def sched_kw(conn):
            hook = make_gate_snapshotter(conn, self.logs, lambda info, vals: "EV", fingerprint=fp if snapshot_fingerprint else None)
            return dict(initial_state=lambda tid: TaskState(task_id=tid, mode="experiment"), gate_snapshotter=hook)
        return dict(sched_kw=sched_kw)

    def _decide(self, k, info, fp, action="approved"):
        return decide(k.saver, k.conn, "t1", action, tty_ok=True, user="tester",
                      typed_prefix=info["plan_hash"][:8] if action == "approved" else None, fingerprint=fp)

    def test_the_gate_is_approved_when_nothing_moved(self):
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                self.assertIsNotNone(GF.stored(k.conn, info["gate_id"]))      # fijada al abrir
                await self._decide(k, info, fp)
                self.assertEqual(T.latest_gate(k.conn, "t1")[3], "approved")
        asyncio.run(go())

    def test_a_tree_change_after_opening_is_refused_and_nothing_is_recorded(self):
        """Mutaciones 1 (comparar la huella fijada consigo misma) y 2 (comparar solo la base) y 6 (avisar sin bloquear) y 7 (no recalcular):
        este test exige el bloqueo por ÁRBOL con la huella viva."""
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                fp.v["tree"] = "d" * 40                                        # cambia el árbol después de abrir el gate
                with self.assertRaises(GateError) as c:
                    await self._decide(k, info, fp)
                self.assertIn("el árbol", str(c.exception))
                self.assertEqual(T.latest_gate(k.conn, "t1")[3], "pending")
        asyncio.run(go())

    def test_a_base_change_is_refused_by_name(self):
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                fp.v["base"] = "e" * 40
                with self.assertRaises(GateError) as c:
                    await self._decide(k, info, fp)
                self.assertIn("la base", str(c.exception))
        asyncio.run(go())

    def test_a_harness_change_is_refused_by_name(self):
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                fp.v["harness"] = "f" * 64
                with self.assertRaises(GateError) as c:
                    await self._decide(k, info, fp)
                self.assertIn("los resultados del arnés", str(c.exception))
        asyncio.run(go())

    def test_a_gate_opened_without_a_fingerprint_cannot_be_approved(self):
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp, snapshot_fingerprint=False)) as k:
                info = await self._to_cierre(k, fp)
                with self.assertRaises(GateError) as c:
                    await self._decide(k, info, fp)
                self.assertIn("sin huella fijada", str(c.exception))
                self.assertEqual(T.latest_gate(k.conn, "t1")[3], "pending")
        asyncio.run(go())

    def test_rejecting_needs_no_fingerprint_and_is_recorded(self):
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                fp.v["tree"] = "d" * 40
                await self._decide(k, info, fp, action="rejected")
                self.assertEqual(T.latest_gate(k.conn, "t1")[3], "rejected")
        asyncio.run(go())

    def test_cierre_cannot_be_approved_without_a_fingerprint_function_by_default(self):
        """10a.3 fail-closed: la huella es OBLIGATORIA para aprobar GATE-CIERRE. Mutación: el default vuelve a permitir decidir sin huella."""
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                with self.assertRaises(GateError) as c:
                    await decide(k.saver, k.conn, "t1", "approved", tty_ok=True, user="tester", typed_prefix=info["plan_hash"][:8])
                self.assertIn("exige la huella", str(c.exception))
                self.assertEqual(T.latest_gate(k.conn, "t1")[3], "pending")
        asyncio.run(go())

    def test_only_the_explicit_legacy_flag_allows_it_and_rejecting_never_needs_it(self):
        async def go():
            fp = self.Fp()
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                await decide(k.saver, k.conn, "t1", "rejected", tty_ok=True, user="tester")                    # rechazar no exige huella
                self.assertEqual(T.latest_gate(k.conn, "t1")[3], "rejected")
            async with kit(**self._kit_kw(fp)) as k:
                info = await self._to_cierre(k, fp)
                await decide(k.saver, k.conn, "t1", "approved", tty_ok=True, user="tester", typed_prefix=info["plan_hash"][:8],
                             allow_no_fingerprint=True)
                self.assertEqual(T.latest_gate(k.conn, "t1")[3], "approved")
        asyncio.run(go())

    def test_no_module_of_src_passes_the_legacy_flag(self):
        """La bandera es solo de pruebas heredadas: ningún módulo de src/ la pasa (ni como argumento ni como atributo)."""
        import ast
        import inspect
        self.assertIs(inspect.signature(decide).parameters["allow_no_fingerprint"].default, False)
        src = Path(__file__).resolve().parents[1] / "src" / "orquestador"
        for path in sorted(src.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.keyword) and node.arg == "allow_no_fingerprint":
                    self.fail(f"{path.relative_to(src)}:{node.value.lineno} pasa allow_no_fingerprint")
                if isinstance(node, ast.Attribute) and node.attr == "allow_no_fingerprint":
                    self.fail(f"{path.relative_to(src)}:{node.lineno} usa allow_no_fingerprint")

    def test_resuming_without_a_fingerprint_row_is_refused(self):
        """Verificación al reanudar: sin la fila de huella, la reanudación se rechaza (defensa en profundidad)."""
        conn = init_db(Path(tempfile.mkdtemp()) / "d.sqlite")
        T.create_task(conn, "t1", "metria", "x", mode="experiment")
        T.open_gate(conn, "t1", "GATE-CIERRE", "ab" * 32)
        ok, why = GF.resume_extra(conn)(SimpleNamespace(task_id="t1"), {})
        self.assertFalse(ok)
        self.assertIn("sin huella fijada", why)
        conn.close()


if __name__ == "__main__":
    unittest.main()
