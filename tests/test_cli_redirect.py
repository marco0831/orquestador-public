"""`gate show` con la salida REDIRIGIDA (`| Set-Clipboard`, a un archivo): en Windows el stdout redirigido usa cp1252 y los
caracteres fuera de él tronaban con UnicodeEncodeError. Debe salir en UTF-8. En proceso, con config comprometida y HOME temporales."""
import sys
import unittest
from unittest import mock

from orquestador import cli
from tests.test_cli_tasks import CliTasksBase

FUERA_DE_CP1252 = "flecha → marca ✓ mayor-igual ≥ comillas “tipográficas” japonés 日本"


class RedirectedOutputTests(CliTasksBase):
    def setUp(self):
        super().setUp()
        self.req.write_text(f"Requerimiento con {FUERA_DE_CP1252}\n", encoding="utf-8")

    def redirected(self, *args):
        """Ejecuta main con stdout apuntando a un ARCHIVO abierto con cp1252 (lo que da Windows al redirigir). Devuelve (código, bytes)."""
        path = self.home / "salida.txt"
        with open(path, "w", encoding="cp1252", newline="") as f, mock.patch.object(sys, "stdout", f):
            code = cli.main(list(args))
        return code, path.read_bytes()

    def test_gate_show_with_stdout_redirected_survives_characters_outside_cp1252(self):
        self.assertEqual(self.cli("tasks", "create", "--repo", "metria", "--mode", "experiment", "--title", "t",
                                  "--requirement-file", str(self.req), "--id", "T-U")[0], 0)
        with mock.patch("orquestador.git.repo_manager.RepoManager.readiness", return_value=None):   # no depende de node_modules de la máquina
            code, _ = self.redirected("run", "--stub-nodes")
        self.assertEqual(code, 0)
        with mock.patch("orquestador.evidence.plan_evidence", return_value=["", "  evidencia: " + FUERA_DE_CP1252]):
            code, raw = self.redirected("gate", "show", "T-U")
        self.assertEqual(code, 0)
        text = raw.decode("utf-8")                                           # UTF-8 válido, no cp1252
        self.assertIn("Tarea T-U", text)
        self.assertIn(FUERA_DE_CP1252, " ".join(text.split()))               # el texto íntegro, sin signos de interrogación

    def test_a_console_is_left_alone(self):
        class Tty:
            def isatty(self): return True
            def reconfigure(self, **k): raise AssertionError("no debe tocar una consola")
        with mock.patch.object(sys, "stdout", Tty()), mock.patch.object(sys, "stderr", Tty()):
            cli._force_utf8_when_redirected()

    def test_streams_without_reconfigure_are_ignored(self):
        import io
        with mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", io.StringIO()):
            cli._force_utf8_when_redirected()


if __name__ == "__main__":
    unittest.main()
