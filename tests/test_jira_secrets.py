"""Almacén DPAPI / resolución de token Jira (sin red)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orquestador.jira import secrets as S
from orquestador.jira.errors import JiraAuthError


def _id(b: bytes) -> bytes:
    return b


class JiraSecretsTests(unittest.TestCase):
    def test_store_load_clear_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            path = S.store("tok-secreto", home, protect=_id)
            self.assertTrue(path.is_file())
            self.assertEqual(S.load(home, unprotect=_id), "tok-secreto")
            self.assertTrue(S.clear(home))
            self.assertIsNone(S.load(home, unprotect=_id))
            self.assertFalse(S.clear(home))

    def test_resolve_prefers_env_over_store(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            S.store("del-almacen", home, protect=_id)
            self.assertEqual(S.resolve("JIRA_API_TOKEN", {"JIRA_API_TOKEN": "del-env"}, home, unprotect=_id), "del-env")
            self.assertEqual(S.resolve("JIRA_API_TOKEN", {}, home, unprotect=_id), "del-almacen")

    def test_resolve_without_token_mentions_auth(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(JiraAuthError) as c:
                S.resolve("JIRA_API_TOKEN", {}, Path(d), unprotect=_id)
            self.assertIn("jira auth", str(c.exception))

    def test_empty_store_refused(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(JiraAuthError):
                S.store("  ", Path(d), protect=_id)

    def test_status_reports_source(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            self.assertIn("sin token", S.status("JIRA_API_TOKEN", {}, home))
            S.store("x", home, protect=_id)
            self.assertIn("almacén local", S.status("JIRA_API_TOKEN", {}, home))
            self.assertIn("variable", S.status("JIRA_API_TOKEN", {"JIRA_API_TOKEN": "y"}, home))


if __name__ == "__main__":
    unittest.main()
