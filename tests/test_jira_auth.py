"""Alta del token (`jira auth`) y almacén DPAPI: verificar antes de guardar, prioridad env, fallo cerrado. Sin red real."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from getpass import getuser
from pathlib import Path

from orquestador.jira import secrets as S
from orquestador.jira.auth import verify_and_store
from orquestador.jira.config import load_jira
from orquestador.jira.errors import JiraAuthError, JiraIdentityError
from tests.fakejira import FakeJira

EMAIL = "cuenta@ejemplo.test"
TOKEN = "tok-fake-PRUEBA-0002"
ROOT = Path(__file__).resolve().parents[1]
CFG_TEXT = (ROOT / "config" / "jira.toml").read_text(encoding="utf-8")


def _identidad(b: bytes) -> bytes:
    return b


def _no_debe_leerse(b: bytes) -> bytes:
    raise AssertionError("el almacén no debía leerse con JIRA_API_TOKEN definido")


def _corrupto(b: bytes) -> bytes:
    raise JiraAuthError("DPAPI no pudo descifrar el token (archivo corrupto)")


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.cfg_path = self.home / "jira.toml"
        self.cfg_path.write_text(CFG_TEXT.replace('email = "you@example.com"', f'email = "{EMAIL}"'), encoding="utf-8")
        self.cfg = load_jira(self.cfg_path)
        self.fake = FakeJira(EMAIL, TOKEN, page_size=1)
        self.base = self.fake.start()

    def tearDown(self):
        self.fake.stop()
        self.tmp.cleanup()

    def test_401_no_guarda_nada(self):
        self.fake.mode = "401"
        with self.assertRaises(JiraIdentityError):
            verify_and_store(self.cfg, {}, "token-malo", self.home, base_url=self.base)
        self.assertFalse(S.token_path(self.home).exists())
        self.assertFalse(S.token_path(self.home).with_suffix(".dpapi.tmp").exists())

    def test_cuenta_distinta_no_guarda_nada(self):
        self.fake.myself_email = "otra@ejemplo.test"
        with self.assertRaises(JiraIdentityError):
            verify_and_store(self.cfg, {}, TOKEN, self.home, base_url=self.base)
        self.assertFalse(S.token_path(self.home).exists())

    def test_env_tiene_prioridad_y_no_lee_el_almacen(self):
        S.store("del-almacen", self.home, protect=_identidad)
        self.assertEqual(S.resolve("JIRA_API_TOKEN", {"JIRA_API_TOKEN": "del-env"}, self.home, unprotect=_no_debe_leerse),
                         "del-env")

    def test_archivo_corrupto_falla_cerrado(self):
        S.store("del-almacen", self.home, protect=_identidad)
        with self.assertRaises(JiraAuthError):
            S.resolve("JIRA_API_TOKEN", {}, self.home, unprotect=_corrupto)

    def test_texto_no_utf8_falla_cerrado(self):
        S.store("del-almacen", self.home, protect=_identidad)
        with self.assertRaises(JiraAuthError):
            S.load(self.home, unprotect=lambda b: b"\xff\xfe\x00")

    @unittest.skipUnless(sys.platform == "win32", "DPAPI y icacls son solo Windows")
    def test_token_bueno_se_guarda_cifrado_y_se_lee(self):
        path = verify_and_store(self.cfg, {}, TOKEN, self.home, base_url=self.base)
        self.assertTrue(path.is_file())
        self.assertNotIn(TOKEN.encode("utf-8"), path.read_bytes())     # cifrado, no en claro
        self.assertEqual(S.resolve("JIRA_API_TOKEN", {}, self.home), TOKEN)

    @unittest.skipUnless(sys.platform == "win32", "DPAPI y icacls son solo Windows")
    def test_acl_solo_para_el_usuario_actual(self):
        path = verify_and_store(self.cfg, {}, TOKEN, self.home, base_url=self.base)
        out = subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout
        aces = [line for line in out.splitlines() if ":(" in line]
        self.assertEqual(len(aces), 1, out)                             # sin herencia: una sola entrada
        self.assertIn(getuser(), aces[0])


if __name__ == "__main__":
    unittest.main()
