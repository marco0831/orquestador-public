import sqlite3
import tempfile
import unittest
from pathlib import Path

from orquestador import paths
from orquestador.db.domain import init_db
from orquestador.errors import ConfigError
from orquestador.migrate_data import MigrationError, migrate, table_counts_and_digest


def seed(root: Path):
    (root / "data").mkdir()
    (root / "logs" / "t1").mkdir(parents=True)
    conn = init_db(root / "data" / "domain.sqlite")        # modo WAL
    conn.execute("INSERT INTO tasks (id, repo_short, title, status, created_at, updated_at) "
                 "VALUES ('t1','m','t','running','x','x')")
    for i in range(3):
        log = root / "logs" / "t1" / f"r{i}.jsonl"
        log.write_text(f'{{"i": {i}}}\n', encoding="utf-8")
        conn.execute("INSERT INTO runs (id, task_id, agent_name, model_alias, effort, status, "
                     "started_at, log_path) VALUES (?, 't1', 'a', 'haiku', 'low', 'ok', 'x', ?)",
                     (f"r{i}", str(log)))
        conn.execute("INSERT INTO costs (run_id, model_id, cost_usd, cache_creation_tokens) "
                     "VALUES (?, 'm', 0.5, 7)", (f"r{i}",))
    conn.commit()
    return conn                                              # conexión abierta: datos en el WAL


class MigrateDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.dest = Path(self.tmp.name) / "home"
        self.root.mkdir()
        conn = seed(self.root)
        self.before = table_counts_and_digest(conn)
        conn.close()                      # igual que en la realidad: ningún proceso con la BD abierta

    def tearDown(self):
        self.tmp.cleanup()

    def test_lossless_counts_digest_and_log_paths(self):
        before_counts, before_digest = self.before
        rep = migrate(self.root, self.dest)
        self.assertEqual(len(rep.dbs), 1)
        r = rep.dbs[0]
        self.assertEqual(r.integrity, "ok")
        self.assertEqual(r.tables["runs"], 3)
        self.assertEqual(r.tables["costs"], 3)
        self.assertEqual(r.tables, before_counts)
        self.assertEqual(r.digest, before_digest)            # contenido idéntico al origen
        self.assertEqual(r.log_paths_rewritten, 3)
        d = sqlite3.connect(self.dest / "data" / "domain.sqlite")
        paths_ = [p for (p,) in d.execute("SELECT log_path FROM runs")]
        d.close()
        for p in paths_:
            self.assertTrue(p.startswith(str(self.dest / "logs")))
            self.assertTrue(Path(p).is_file())
        self.assertEqual(rep.log_files, 3)

    def test_source_renamed_not_deleted(self):
        rep = migrate(self.root, self.dest)
        self.assertTrue((self.root / "data.migrated" / "domain.sqlite").exists())
        self.assertTrue((self.root / "logs.migrated" / "t1" / "r0.jsonl").exists())
        self.assertFalse((self.root / "data").exists())
        self.assertEqual(len(rep.renamed), 2)

    def test_refuses_nonempty_destination(self):
        (self.dest / "data").mkdir(parents=True)
        (self.dest / "data" / "x.sqlite").write_text("x")
        with self.assertRaises(MigrationError):
            migrate(self.root, self.dest)
        self.assertTrue((self.root / "data" / "domain.sqlite").exists())   # origen intacto

    def test_locked_source_fails_without_changing_anything(self):
        conn = sqlite3.connect(self.root / "data" / "domain.sqlite")   # proceso con la BD abierta
        conn.execute("SELECT 1 FROM tasks").fetchall()
        try:
            with self.assertRaises(MigrationError):
                migrate(self.root, self.dest)
        finally:
            conn.close()
        self.assertTrue((self.root / "data" / "domain.sqlite").exists())
        self.assertTrue((self.root / "logs" / "t1" / "r0.jsonl").exists())
        self.assertFalse((self.root / "data.migrated").exists())
        self.assertFalse(self.dest.exists() and any(self.dest.rglob("*")))

    def test_idempotent_second_run_does_nothing(self):
        migrate(self.root, self.dest)
        self.assertTrue(migrate(self.root, self.dest).nothing_to_do)

    def test_failure_leaves_source_and_cleans_destination(self):
        (self.root / "data" / "malo.sqlite").write_text("esto no es sqlite")
        with self.assertRaises(Exception):
            migrate(self.root, self.dest)
        self.assertTrue((self.root / "data" / "domain.sqlite").exists())
        self.assertFalse((self.dest / "data").exists())


class PathsTests(unittest.TestCase):
    def test_default_under_localappdata(self):
        h = paths.home({"LOCALAPPDATA": r"C:\Users\x\AppData\Local"}, "win32")
        self.assertEqual(h, Path(r"C:\Users\x\AppData\Local") / "orquestador")
        self.assertEqual(paths.domain_db(h), h / "data" / "domain.sqlite")
        self.assertEqual(paths.logs_dir(h), h / "logs")

    def test_override_and_missing(self):
        self.assertEqual(paths.home({"ORQUESTADOR_HOME": r"D:\o", "LOCALAPPDATA": "x"}), Path(r"D:\o"))
        with self.assertRaises(ConfigError):
            paths.home({})

    def test_runner_env_never_receives_home_override(self):
        from orquestador.runner.runner import build_env
        env = build_env({}, {"ORQUESTADOR_HOME": "x", "PATH": "p"})
        self.assertNotIn("ORQUESTADOR_HOME", env)


if __name__ == "__main__":
    unittest.main()
