import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from orquestador import paths
from orquestador.runner.runner import ClaudeRunner


class TmpLocationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "rutas de %LOCALAPPDATA%: solo Windows")
    def test_default_tmp_is_under_orquestador_home_not_system_temp(self):
        env = {"LOCALAPPDATA": r"C:\Users\x\AppData\Local"}
        self.assertEqual(paths.tmp_dir(paths.home(env)), Path(r"C:\Users\x\AppData\Local\orquestador\tmp"))
        sys_temp = os.path.normcase(tempfile.gettempdir())
        self.assertFalse(os.path.normcase(str(paths.tmp_dir(paths.home(env)))).startswith(sys_temp))

    def test_runner_default_tmp_matches_paths_tmp_dir(self):
        with tempfile.TemporaryDirectory() as d:
            h = Path(d) / "orquestador"
            r = ClaudeRunner(sqlite3.connect(":memory:"), paths.logs_dir(h), "claude")
            self.assertEqual(r.tmp_dir, paths.tmp_dir(h))


if __name__ == "__main__":
    unittest.main()
