import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from orquestador.db import tasks as T
from orquestador.git.deps_check import check_installed_tree
from orquestador.git.repo_manager import NodeModulesMismatch, is_dir_link
from orquestador.graph.nodes import Behavior
from tests.gitkit import HIDDEN_LOCK_TEXT, LOCK, PKG_ENTRY, git, install_fake_node_modules
from tests.graphkit import kit
from tests.test_repo_manager import RepoManagerBase


def entry(name, ver, **kw):
    return {"version": ver, "resolved": f"https://registry.npmjs.org/{name}/-/{name}-{ver}.tgz",
            "integrity": f"sha512-{name}{ver}==", **kw}


def build(base: Path, lock_pk: dict, hidden_pk: dict | None):
    base.mkdir(parents=True, exist_ok=True)
    (base / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {"": {}, **lock_pk}}))
    nm = base / "node_modules"
    nm.mkdir(exist_ok=True)
    if hidden_pk is not None:
        (nm / ".package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": hidden_pk}))
    return nm, base / "package-lock.json"


class CheckInstalledTreeTests(unittest.TestCase):
    """Los 5 casos del experimento etapa7_nm_check.py: `npm ls` falla en 3 de ellos; esta comparación en ninguno."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.lock = {"node_modules/a": entry("a", "1.0.0"), "node_modules/b": entry("b", "2.0.0")}

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, hidden, lock=None):
        nm, lp = build(self.d / "p", lock or self.lock, hidden)
        return check_installed_tree(nm, lp)

    def test_consistent_tree_is_ok(self):
        r = self.check(dict(self.lock))
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual((r.locked, r.installed), (2, 2))

    def test_different_installed_version(self):
        h = dict(self.lock, **{"node_modules/a": entry("a", "1.1.0")})
        r = self.check(h)
        self.assertFalse(r.ok)
        self.assertIn("node_modules/a: version", " ".join(r.reasons))

    def test_locked_package_not_installed(self):
        r = self.check({"node_modules/a": self.lock["node_modules/a"]})
        self.assertFalse(r.ok)
        self.assertIn("sin instalar", " ".join(r.reasons))

    def test_extraneous_installed_package(self):
        r = self.check(dict(self.lock, **{"node_modules/zz": entry("zz", "9.9.9")}))
        self.assertFalse(r.ok)
        self.assertIn("que el lock no contiene", " ".join(r.reasons))

    def test_same_version_different_integrity(self):
        h = dict(self.lock, **{"node_modules/a": {**self.lock["node_modules/a"], "integrity": "sha512-OTRO=="}})
        r = self.check(h)
        self.assertFalse(r.ok)
        self.assertIn("integrity", " ".join(r.reasons))

    def test_different_resolved_url(self):
        h = dict(self.lock, **{"node_modules/a": {**self.lock["node_modules/a"], "resolved": "https://evil.example/a.tgz"}})
        self.assertFalse(self.check(h).ok)

    def test_missing_hidden_lockfile_means_no_evidence(self):
        r = self.check(None)
        self.assertFalse(r.ok)
        self.assertIn("no hay evidencia", " ".join(r.reasons))

    def test_optional_platform_packages_missing_are_tolerated_but_counted(self):
        lock = dict(self.lock, **{"node_modules/@x/win32": entry("win32", "1.0.0", optional=True)})
        r = self.check(dict(self.lock), lock)
        self.assertTrue(r.ok, r.reasons)
        self.assertEqual(r.optional_missing, 1)

    def test_non_optional_missing_is_not_tolerated(self):
        lock = dict(self.lock, **{"node_modules/c": entry("c", "1.0.0", dev=True)})
        self.assertFalse(self.check(dict(self.lock), lock).ok)

    def test_unreadable_or_old_lockfile_is_a_failure_not_a_crash(self):
        nm, lp = build(self.d / "q", self.lock, dict(self.lock))
        lp.write_text("{ no es json")
        self.assertFalse(check_installed_tree(nm, lp).ok)
        lp.write_text(json.dumps({"lockfileVersion": 1, "dependencies": {}}))
        r = check_installed_tree(nm, lp)
        self.assertFalse(r.ok)
        self.assertIn("packages", r.reasons[0])

    def test_reasons_are_bounded(self):
        lock = {f"node_modules/p{i}": entry(f"p{i}", "1.0.0") for i in range(40)}
        hidden = {k: {**v, "version": "2.0.0"} for k, v in lock.items()}
        r = self.check(hidden, lock)
        self.assertFalse(r.ok)
        self.assertLessEqual(len(r.reasons), 10)


class JunctionNodeModulesTests(RepoManagerBase):
    """Criterio 12: antes de crear la junction se verifica el árbol instalado, no solo el hash del lockfile."""

    def test_consistent_tree_links(self):
        install_fake_node_modules(self.e.repo)
        link = self.rm.link_node_modules(self.new_wt())
        self.assertTrue(is_dir_link(link))

    def test_lockfiles_equal_but_installed_version_differs_blocks_the_junction(self):
        bad = {"name": "x", "lockfileVersion": 3, "packages": {"node_modules/paquete": {**PKG_ENTRY, "version": "1.0.1"}}}
        install_fake_node_modules(self.e.repo, hidden=json.dumps(bad))
        wt = self.new_wt()
        self.assertEqual((wt.path / "package-lock.json").read_bytes(), (self.e.repo / "package-lock.json").read_bytes())
        with self.assertRaises(NodeModulesMismatch) as cm:
            self.rm.link_node_modules(wt)
        self.assertIn("confirmación humana", str(cm.exception))
        self.assertFalse(os.path.lexists(wt.path / "node_modules"))      # no se creó nada

    def test_missing_hidden_lockfile_blocks(self):
        install_fake_node_modules(self.e.repo, hidden="")
        wt = self.new_wt()
        with self.assertRaises(NodeModulesMismatch):
            self.rm.link_node_modules(wt)
        self.assertFalse(os.path.lexists(wt.path / "node_modules"))

    def test_extraneous_package_blocks(self):
        extra = {"name": "x", "lockfileVersion": 3, "packages": {
            "node_modules/paquete": PKG_ENTRY, "node_modules/intruso": entry("intruso", "1.0.0")}}
        install_fake_node_modules(self.e.repo, hidden=json.dumps(extra))
        with self.assertRaises(NodeModulesMismatch):
            self.rm.link_node_modules(self.new_wt())


class ReadinessTests(RepoManagerBase):
    """El repo recibe tareas solo si sus manifiestos coinciden con origin/<base> y su node_modules coincide con el lock."""

    def setUp(self):
        super().setUp()
        install_fake_node_modules(self.e.repo)

    def test_ready_repo(self):
        self.assertIsNone(self.rm.readiness("repoa"))

    def test_local_lockfile_change_rejects_the_repo_like_staffpanel_today(self):
        (self.e.repo / "package-lock.json").write_text(json.dumps({**LOCK, "extra": 1}) + "\n")
        why = self.rm.readiness("repoa")
        self.assertIn("package-lock.json", why)
        self.assertIn("origin/dev", why)

    def test_local_package_json_change_rejects_the_repo(self):
        (self.e.repo / "package.json").write_text('{"name": "x", "dependencies": {"nuevo": "1.0.0"}}\n')
        self.assertIn("package.json", self.rm.readiness("repoa"))

    def test_staged_change_is_also_detected(self):
        (self.e.repo / "package.json").write_text('{"name": "x", "version": "9"}\n')
        git(self.e.repo, "add", "package.json")
        self.assertIn("package.json", self.rm.readiness("repoa"))

    def test_unrelated_local_changes_do_not_reject(self):
        (self.e.repo / "src" / "a.ts").write_text("export const a = 2;\n")
        self.assertIsNone(self.rm.readiness("repoa"))

    def test_inconsistent_node_modules_rejects(self):
        shutil.rmtree(self.e.repo / "node_modules")
        install_fake_node_modules(self.e.repo, hidden="")
        self.assertIn("node_modules", self.rm.readiness("repoa"))

    def test_gradle_repo_skips_npm_checks(self):
        """Etapa 12 F6: un repo Gradle no tiene node_modules; readiness no debe exigirlo."""
        from unittest import mock
        shutil.rmtree(self.e.repo / "node_modules")
        real = self.rm.repo("repoa")
        with mock.patch.object(self.rm, "repo", return_value=mock.Mock(wraps=real, path=real.path, remote=real.remote,
                                                                       base_branch=real.base_branch, stack="spring-gradle")):
            self.assertIsNone(self.rm.readiness("repoa"))
        self.assertIn("node_modules", self.rm.readiness("repoa"))

    def test_clean_checkout_equal_to_origin_dev_is_ready_again_after_fixing(self):
        (self.e.repo / "package.json").write_text('{"name": "otro"}\n')
        self.assertIsNotNone(self.rm.readiness("repoa"))
        git(self.e.repo, "restore", "package.json")
        self.assertIsNone(self.rm.readiness("repoa"))


class SchedulerPreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_task_of_a_not_ready_repo_is_rejected_without_starting_and_dependents_are_blocked(self):
        def sched_kw(conn):
            return dict(preflight=lambda repo: "package-lock.json difiere de origin/dev" if repo == "staffpanel" else None)

        async with kit(Behavior(), sched_kw=sched_kw) as k:
            T.create_task(k.conn, "S", "staffpanel", "no debe arrancar")
            T.create_task(k.conn, "D", "metria", "depende de S", depends_on=("S",))
            T.create_task(k.conn, "M", "metria", "repo listo")
            st = await k.sched.run_until_idle()
            self.assertEqual((st["S"], st["D"], st["M"]), ("failed", "blocked", "waiting_gate"))
            self.assertIn("repo no listo", k.sched.errors["S"])
            self.assertIn("origin/dev", k.sched.errors["S"])
            self.assertEqual(k.log.count("analista", task="S"), 0)
            self.assertEqual(k.log.count("analista", task="M"), 1)


if __name__ == "__main__":
    unittest.main()
