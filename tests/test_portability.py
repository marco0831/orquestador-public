"""Portabilidad Windows/macOS/Linux: carpeta de datos, rutas del workspace, enlace de node_modules y `orq doctor`."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador import paths
from orquestador.config import repos as R
from orquestador.doctor import Check, ensure_db, run_checks
from orquestador.errors import ConfigError, OrchestratorError
from orquestador.git import repo_manager as RM


class DataDirTest(unittest.TestCase):
    def test_windows_sin_cambios(self):
        self.assertEqual(paths.home({"LOCALAPPDATA": r"C:\L"}, "win32"), Path(r"C:\L") / "orquestador")

    def test_macos(self):
        self.assertEqual(paths.home({"HOME": "/Users/x"}, "darwin"),
                         Path("/Users/x") / "Library" / "Application Support" / "orquestador")

    def test_linux_xdg_y_fallback(self):
        self.assertEqual(paths.home({"HOME": "/h", "XDG_DATA_HOME": "/xdg"}, "linux"), Path("/xdg") / "orquestador")
        self.assertEqual(paths.home({"HOME": "/h", "XDG_DATA_HOME": "rel"}, "linux"), Path("/h") / ".local" / "share" / "orquestador")
        self.assertEqual(paths.home({"HOME": "/h"}, "linux"), Path("/h") / ".local" / "share" / "orquestador")

    def test_override_y_error(self):
        self.assertEqual(paths.home({"ORQUESTADOR_HOME": "/o", "HOME": "/h"}, "linux"), Path("/o"))
        with self.assertRaises(ConfigError):
            paths.home({}, "darwin")
        self.assertFalse(paths.is_default_home({}, "linux"))

    def test_is_default_home_por_so(self):
        self.assertTrue(paths.is_default_home({"HOME": "/h"}, "linux"))
        self.assertFalse(paths.is_default_home({"HOME": "/h", "ORQUESTADOR_HOME": "/otro"}, "linux"))


DATA = {"workspace": {"root": r"C:\Users\a\involve", "worktrees_root": r"C:\Users\a\involve\_wt",
                      "forbidden_git_roots": [r"C:\Users\a\involve\microfronts"]},
        "repos": [{"short": "x", "path": r"C:\Users\a\involve\microfronts\repo-x"},
                  {"short": "y", "path": "otro/repo-y"},
                  {"short": "z", "path": r"D:\fuera\repo-z"}]}


class WorkspaceRebaseTest(unittest.TestCase):
    def test_sin_override_no_cambia_absolutas(self):
        out = R.rebase_workspace(DATA, None, Path("/orq"))
        self.assertEqual(out["workspace"]["root"], DATA["workspace"]["root"])
        self.assertEqual(out["repos"][0]["path"], DATA["repos"][0]["path"])
        self.assertEqual(out["repos"][1]["path"], str(Path(r"C:\Users\a\involve") / "otro/repo-y"))

    def test_override_traslada_lo_que_cuelga_de_la_raiz(self):
        out = R.rebase_workspace(DATA, "/home/b/involve", Path("/orq"))
        self.assertEqual(out["workspace"]["root"], str(Path("/home/b/involve")))
        self.assertEqual(out["workspace"]["worktrees_root"], str(Path("/home/b/involve", "_wt")))
        self.assertEqual(out["workspace"]["forbidden_git_roots"], [str(Path("/home/b/involve", "microfronts"))])
        self.assertEqual(out["repos"][0]["path"], str(Path("/home/b/involve", "microfronts", "repo-x")))
        self.assertEqual(out["repos"][1]["path"], str(Path("/home/b/involve") / "otro/repo-y"))
        self.assertEqual(out["repos"][2]["path"], r"D:\fuera\repo-z")     # fuera de la raíz: intacta (y la validación la rechazará)

    def test_raiz_relativa_cuelga_del_checkout(self):
        data = {"workspace": {"root": "..", "worktrees_root": "_wt", "forbidden_git_roots": []}, "repos": []}
        out = R.rebase_workspace(data, None, Path("/orq"))
        self.assertEqual(out["workspace"]["root"], os.path.normpath(str(Path("/orq") / "..")))

    def test_override_env_gana_al_archivo_local(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, R.LOCAL_FILE).write_text('[workspace]\nroot = "/desde/archivo"\n', encoding="utf-8")
            self.assertEqual(R.workspace_override(Path(d), {}), "/desde/archivo")
            self.assertEqual(R.workspace_override(Path(d), {R.WORKSPACE_ENV: "/desde/env"}), "/desde/env")
            self.assertIsNone(R.workspace_override(Path(d, "nada"), {}))

    def test_load_repos_con_override_valida_en_la_nueva_raiz(self):
        with tempfile.TemporaryDirectory() as d:
            ws = Path(d, "ws")
            (ws / "repo-x" / ".git").mkdir(parents=True)
            cfg_dir = Path(d, "orq", "config")
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "repos.toml").write_text(
                "[workspace]\nroot = 'C:\\otra\\maquina'\nworktrees_root = 'C:\\otra\\maquina\\_wt'\nforbidden_git_roots = []\n"
                "[[repos]]\nname = 'X'\nshort = 'x'\npath = 'C:\\otra\\maquina\\repo-x'\nbase_branch = 'dev'\nremote = 'origin'\n",
                encoding="utf-8")
            cfg = R.load_repos(cfg_dir / "repos.toml", env={R.WORKSPACE_ENV: str(ws)})
            self.assertEqual(cfg.repos[0].path, ws / "repo-x")


class DirLinkTest(unittest.TestCase):
    def test_windows_usa_junction(self):
        with mock.patch.object(RM.subprocess, "run") as run, mock.patch.object(RM.os.path, "isjunction", return_value=True):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            RM.make_dir_link(Path("l"), Path("t"), platform="win32")
            self.assertEqual(run.call_args[0][0][:4], ["cmd", "/c", "mklink", "/J"])

    def test_posix_usa_symlink(self):
        with mock.patch.object(RM.os, "symlink") as sl, mock.patch.object(RM.subprocess, "run") as run:
            RM.make_dir_link(Path("l"), Path("t"), platform="darwin")
            sl.assert_called_once_with(Path("t"), Path("l"), target_is_directory=True)
            run.assert_not_called()

    def test_posix_error_se_traduce(self):
        with mock.patch.object(RM.os, "symlink", side_effect=OSError("sin permiso")):
            with self.assertRaises(OrchestratorError):
                RM.make_dir_link(Path("l"), Path("t"), platform="linux")

    def test_remove_quita_solo_el_enlace(self):
        with mock.patch.object(RM.os.path, "islink", return_value=True), mock.patch.object(RM.os, "unlink") as ul:
            RM.remove_dir_link(Path("l"))
            ul.assert_called_once()
        with mock.patch.object(RM.os.path, "islink", return_value=False), \
                mock.patch.object(RM.os.path, "isjunction", return_value=False):
            with self.assertRaises(OrchestratorError):
                RM.remove_dir_link(Path("l"))

    def test_enlace_real_en_esta_plataforma(self):
        with tempfile.TemporaryDirectory() as d:
            target, link = Path(d, "t"), Path(d, "l")
            target.mkdir()
            (target / "f.txt").write_text("x", encoding="utf-8")
            RM.make_dir_link(link, target)
            self.assertTrue(RM.is_dir_link(link))
            RM.remove_dir_link(link)
            self.assertFalse(os.path.lexists(link))
            self.assertTrue((target / "f.txt").is_file())


class DoctorTest(unittest.TestCase):
    def test_checks_con_runner_simulado(self):
        outs = {"git": "git version 2.45.0", "claude": "2.1.0 (Claude Code)", "node": "v22.1.0", "npm": "11.0.0"}
        checks = {c.name: c for c in run_checks(lambda cmd: outs.get(cmd[0]), py=(3, 13, 1))}
        self.assertTrue(checks["python"].ok and checks["git"].ok and checks["claude"].ok and checks["npm"].ok)
        self.assertFalse(checks["node"].ok)                        # 22 < 24
        self.assertFalse(checks["docker"].ok)
        self.assertFalse(checks["docker"].required)

    def test_python_viejo(self):
        checks = {c.name: c for c in run_checks(lambda cmd: None, py=(3, 11, 0))}
        self.assertFalse(checks["python"].ok)

    def test_ensure_db_crea_y_luego_no_toca(self):
        from orquestador.db.domain import SCHEMA_VERSION
        with tempfile.TemporaryDirectory() as d:
            db = Path(d, "data", "domain.sqlite")
            c1 = ensure_db(db)
            self.assertTrue(c1.ok and "creada" in c1.detail and f"v{SCHEMA_VERSION}" in c1.detail, c1)
            mtime = db.stat().st_mtime_ns
            c2 = ensure_db(db)
            self.assertTrue(c2.ok and "creada" not in c2.detail)
            self.assertEqual(db.stat().st_mtime_ns, mtime)
        self.assertIsInstance(c2, Check)


if __name__ == "__main__":
    unittest.main()
