"""scripts/verify_clean_copy.py no deja su copia temporal en %TEMP% (antes `rmtree(ignore_errors=True)` fallaba en silencio con los objetos de
solo lectura de .git y cada corrida de la suite dejaba una carpeta orq-clean-*)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class VerifyCleanCopyCleansUpTests(unittest.TestCase):
    def run_script(self, *unittest_args):
        with tempfile.TemporaryDirectory() as t:
            env = {**os.environ, "TEMP": t, "TMP": t, "TMPDIR": t}          # %TEMP% privado: el conteo es exacto aunque haya otras corridas
            r = subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_clean_copy.py"), *unittest_args], cwd=ROOT, env=env,
                               capture_output=True, text=True, timeout=600)
            return r, sorted(os.listdir(t))

    def test_a_successful_run_leaves_no_folder(self):
        r, left = self.run_script("tests.test_deps_check")
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertEqual(left, [])
        self.assertNotIn("AVISO", r.stderr)

    def test_a_failing_run_leaves_no_folder_either(self):
        r, left = self.run_script("tests.no_existe_este_modulo")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()
