"""Portabilidad para otra persona: repos.toml relativo, Jira local (orq.local.toml / ORQ_JIRA_*), token sin DPAPI y doctor."""
from __future__ import annotations

import os
import tempfile
import tomllib
import unittest
from pathlib import Path

from orquestador.config import repos as R
from orquestador.doctor import PY_DEPS, python_deps_check, run_checks
from orquestador.errors import ConfigError
from orquestador.jira import secrets as S
from orquestador.jira.config import load_jira
from orquestador.jira.errors import JiraAuthError
from orquestador.jira.local import apply_local

ROOT = Path(__file__).resolve().parents[1]
JIRA_TOML = ROOT / "config" / "jira.toml"


class ReposRelativeTest(unittest.TestCase):
    def test_repos_toml_versionado_solo_tiene_rutas_relativas(self):
        with open(ROOT / "config" / "repos.toml", "rb") as f:
            data = tomllib.load(f)
        ws = data["workspace"]
        self.assertEqual(ws["root"], "..")
        for p in [ws["worktrees_root"], *ws["forbidden_git_roots"], *(r["path"] for r in data["repos"])]:
            self.assertFalse(R._is_abs(p), p)
            self.assertNotIn("\\", p, p)

    def test_raiz_por_defecto_es_el_padre_del_checkout(self):
        data = {"workspace": {"root": "..", "worktrees_root": "_wt", "forbidden_git_roots": ["microfronts"]},
                "repos": [{"path": "microfronts/repo-x"}, {"path": "otra carpeta/Backend/svc"}]}
        out = R.rebase_workspace(data, None, Path("/ws/orquestador"))
        parent = Path(os.path.normpath("/ws"))
        self.assertEqual(out["workspace"]["root"], str(parent))
        self.assertEqual(out["workspace"]["worktrees_root"], str(parent / "_wt"))
        self.assertEqual(out["workspace"]["forbidden_git_roots"], [str(parent / "microfronts")])
        self.assertEqual(Path(out["repos"][0]["path"]), parent / "microfronts" / "repo-x")
        self.assertEqual(Path(out["repos"][1]["path"]), parent / "otra carpeta" / "Backend" / "svc")

    def test_override_reubica_las_relativas(self):
        data = {"workspace": {"root": "..", "worktrees_root": "_wt", "forbidden_git_roots": []},
                "repos": [{"path": "microfronts/repo-x"}]}
        out = R.rebase_workspace(data, "/otra/raiz", Path("/ws/orquestador"))
        self.assertEqual(Path(out["repos"][0]["path"]), Path("/otra/raiz", "microfronts", "repo-x"))

    def test_load_repos_resuelve_contra_el_padre_del_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d).resolve()
            (ws / "microfronts" / "repo-x" / ".git").mkdir(parents=True)
            cfg_dir = ws / "orquestador" / "config"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "repos.toml").write_text(
                '[workspace]\nroot = ".."\nworktrees_root = "_wt"\nforbidden_git_roots = []\n'
                "[[repos]]\nname = 'X'\nshort = 'x'\npath = 'microfronts/repo-x'\nbase_branch = 'dev'\nremote = 'origin'\n",
                encoding="utf-8")
            cfg = R.load_repos(cfg_dir / "repos.toml", env={}, base=ws / "orquestador")
            self.assertEqual(cfg.workspace.root, ws)
            self.assertEqual(cfg.repos[0].path, ws / "microfronts" / "repo-x")


class JiraLocalTest(unittest.TestCase):
    def _local(self, text: str) -> Path:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        p = Path(d.name, "orq.local.toml")
        p.write_text(text, encoding="utf-8")
        return p

    def test_jira_toml_versionado_trae_valores_de_ejemplo(self):
        cfg = load_jira(JIRA_TOML, env={}, local_file=ROOT / "no-existe.toml")
        self.assertEqual(cfg.site.host, "example.atlassian.net")
        self.assertTrue(cfg.site.email.endswith("@example.com"))
        self.assertEqual(cfg.site.cloud_id, "00000000-0000-0000-0000-000000000000")

    def test_orq_local_toml_reemplaza_el_sitio(self):
        local = self._local('[jira.site]\nhost = "mi-sitio.atlassian.net"\nemail = "yo@empresa.com"\n')
        cfg = load_jira(JIRA_TOML, env={}, local_file=local)
        self.assertEqual((cfg.site.host, cfg.site.email), ("mi-sitio.atlassian.net", "yo@empresa.com"))
        self.assertEqual(cfg.site.token_env, "JIRA_API_TOKEN")              # lo demás se conserva

    def test_variables_ganan_al_archivo_local(self):
        local = self._local('[jira.site]\nhost = "archivo.atlassian.net"\n')
        env = {"ORQ_JIRA_HOST": "env.atlassian.net", "ORQ_JIRA_EMAIL": "e@x.com",
               "ORQ_JIRA_CLOUD_ID": "11111111-2222-3333-4444-555555555555"}
        cfg = load_jira(JIRA_TOML, env=env, local_file=local)
        self.assertEqual(cfg.site.host, "env.atlassian.net")
        self.assertEqual(cfg.site.cloud_id, "11111111-2222-3333-4444-555555555555")

    def test_valores_locales_siguen_validandose(self):
        local = self._local('[jira.site]\nhost = "evil.example.com"\n')
        with self.assertRaises(ConfigError):
            load_jira(JIRA_TOML, env={}, local_file=local)

    def test_local_toml_corrupto(self):
        with self.assertRaises(ConfigError):
            apply_local({}, self._local("[jira\n"), {})


class JiraTokenPlatformTest(unittest.TestCase):
    def test_store_solo_en_windows(self):
        self.assertTrue(S.store_supported("win32"))
        self.assertFalse(S.store_supported("darwin"))
        self.assertFalse(S.store_supported("linux"))

    def test_posix_sin_variable_da_mensaje_claro(self):
        with tempfile.TemporaryDirectory() as d:
            for plat in ("darwin", "linux"):
                with self.assertRaises(JiraAuthError) as c:
                    S.resolve("JIRA_API_TOKEN", {}, Path(d), platform=plat)
                self.assertIn("JIRA_API_TOKEN", str(c.exception))
                self.assertIn("solo está disponible en Windows", str(c.exception))

    def test_posix_con_variable_funciona(self):
        self.assertEqual(S.resolve("JIRA_API_TOKEN", {"JIRA_API_TOKEN": " t "}, Path("x"), platform="linux"), "t")

    def test_windows_conserva_el_almacen(self):
        with tempfile.TemporaryDirectory() as d:
            path = S.token_path(Path(d))
            path.parent.mkdir(parents=True)
            path.write_bytes(b"del-almacen")
            self.assertEqual(S.resolve("JIRA_API_TOKEN", {}, Path(d), unprotect=lambda b: b, platform="win32"), "del-almacen")
            with self.assertRaises(JiraAuthError) as c:
                S.resolve("JIRA_API_TOKEN", {}, Path(d, "vacio"), platform="win32")
            self.assertIn("orq jira auth", str(c.exception))


class DoctorDepsTest(unittest.TestCase):
    def test_todas_importan(self):
        c = python_deps_check(lambda m: None)
        self.assertTrue(c.ok and c.required)

    def test_faltantes_se_listan_con_instruccion(self):
        def imp(module):
            if module in ("textual", "langgraph.checkpoint.sqlite"):
                raise ImportError(module)
        c = python_deps_check(imp)
        self.assertFalse(c.ok)
        self.assertIn("textual", c.detail)
        self.assertIn("langgraph-checkpoint-sqlite", c.detail)
        self.assertIn("requirements.lock", c.detail)

    def test_lista_de_dependencias(self):
        self.assertEqual(set(PY_DEPS), {"langgraph", "langgraph-checkpoint-sqlite", "pydantic", "rich", "textual", "PyYAML"})

    def test_run_checks_incluye_dependencias(self):
        self.assertIn("dependencias Python", [c.name for c in run_checks(lambda cmd: None, py=(3, 13, 0))])


if __name__ == "__main__":
    unittest.main()
