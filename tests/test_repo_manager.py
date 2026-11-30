import os
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

from orquestador.config.repos import validate_repos
from orquestador.errors import OrchestratorError
from orquestador.git.guard import GitBlocked
from orquestador.git.repo_manager import make_dir_link
from orquestador.git.repo_manager import (LockfileMismatch, PushRefused, RepoManager, Worktree, WorktreeDirty)
from tests.gitkit import git, install_fake_node_modules, make_env


def snapshot(repo: Path) -> dict:
    return {"head": git(repo, "rev-parse", "HEAD").strip(), "branch": git(repo, "branch", "--show-current").strip(),
            "status": git(repo, "status", "--porcelain"), "stash": git(repo, "stash", "list"),
            "branches": git(repo, "for-each-ref", "refs/heads", "--format=%(refname) %(objectname)"),
            "config": git(repo, "config", "--list", "--local")}


class RepoManagerBase(unittest.TestCase):
    def setUp(self):
        self.e = make_env()
        cfg = validate_repos({
            "workspace": {"root": str(self.e.root), "worktrees_root": str(self.e.wt_root),
                          "forbidden_git_roots": [str(self.e.micro)]},
            "repos": [{"name": "Repo A", "short": "repoa", "path": str(self.e.repo), "base_branch": "dev",
                       "remote": "origin", "forbidden_remotes": ["gitlab"]}]})
        self.rm = RepoManager(cfg)

    def tearDown(self):
        self.e.tmp.cleanup()

    def new_wt(self, task="t1", ticket="J-1", slug="cambio", **kw):
        return self.rm.create_worktree("repoa", task, ticket, slug, **kw)


class RemotesAndUpstreamTests(RepoManagerBase):
    def test_remote_v_complete_and_forbidden_detected(self):
        names = {r.name: r for r in self.rm.remotes("repoa")}
        self.assertEqual(set(names), {"origin", "gitlab"})
        self.assertTrue(names["origin"].fetch and names["origin"].push)
        self.assertEqual(self.rm.forbidden_remotes_present("repoa"), ["gitlab"])

    def test_upstream_detected_and_missing(self):
        self.assertEqual(self.rm.upstream(self.e.repo), "origin/dev")
        git(self.e.repo, "branch", "sin-upstream")
        git(self.e.repo, "checkout", "sin-upstream")
        self.assertIsNone(self.rm.upstream(self.e.repo))

    def test_status(self):
        st = self.rm.status("repoa")
        self.assertEqual((st["branch"], st["upstream"], st["dirty"]), ("dev", "origin/dev", 0))
        self.assertEqual(st["forbidden_present"], ["gitlab"])

    def test_unknown_repo_rejected(self):
        with self.assertRaises(OrchestratorError):
            self.rm.status("otro")

    def test_fetch_never_contacts_gitlab(self):
        git(self.e.repo, "remote", "set-url", "gitlab", str(self.e.root / "no-existe.git"))
        self.rm.fetch("repoa")                                      # OK: solo origin
        with self.assertRaises(GitBlocked):
            self.rm.guard.run(["fetch", "gitlab"], self.e.repo)
        with self.assertRaises(GitBlocked):
            self.rm.guard.run(["fetch", "--all"], self.e.repo)


class WorktreeTests(RepoManagerBase):
    def test_create_from_origin_dev_not_local_dev(self):
        (self.e.repo / "local.txt").write_text("commit local sin push")
        git(self.e.repo, "add", "-A")
        git(self.e.repo, "commit", "-m", "solo local")
        local_head = git(self.e.repo, "rev-parse", "HEAD").strip()
        origin_dev = git(self.e.repo, "rev-parse", "origin/dev").strip()
        wt = self.new_wt()
        self.assertNotEqual(local_head, origin_dev)
        self.assertEqual(wt.base_sha, origin_dev)                    # parte de origin/dev
        self.assertFalse((wt.path / "local.txt").exists())
        self.assertEqual(wt.branch, "orq/J-1-cambio")
        self.assertEqual(wt.path, self.e.wt_root / "repoa-t1")

    def test_fetch_picks_up_new_origin_commits(self):
        other = self.e.root / "otro-clon"
        git(self.e.root, "clone", str(self.e.origin), str(other))
        git(other, "checkout", "dev")
        (other / "nuevo.txt").write_text("x")
        git(other, "add", "-A")
        git(other, "commit", "-m", "nuevo en origin")
        git(other, "push", "origin", "dev")
        wt = self.new_wt()
        self.assertTrue((wt.path / "nuevo.txt").exists())

    def test_original_repo_untouched_even_when_dirty(self):
        (self.e.repo / "src" / "a.ts").write_text("// cambio local ajeno\n")      # tracked modificado
        (self.e.repo / "sin-seguimiento.txt").write_text("x")
        (self.e.repo / "otro.txt").write_text("y")
        before = snapshot(self.e.repo)
        content = (self.e.repo / "src" / "a.ts").read_text()
        wt = self.new_wt()
        mid = snapshot(self.e.repo)
        self.assertEqual({k: v for k, v in mid.items() if k not in ("branches", "config")},
                         {k: v for k, v in before.items() if k not in ("branches", "config")})
        self.rm.remove_worktree(wt)
        after = snapshot(self.e.repo)
        self.assertEqual(after, before)                              # incluso ramas y config locales
        self.assertEqual((self.e.repo / "src" / "a.ts").read_text(), content)
        self.assertTrue((self.e.repo / "otro.txt").exists())

    def test_invalid_names_and_collisions(self):
        for kw in ({"task": "../x"}, {"task": "a b"}, {"ticket": "J 1"}, {"slug": "x/../y"},
                   {"slug": ".."}, {"task": ""}):
            with self.subTest(kw=kw), self.assertRaises(OrchestratorError):
                self.new_wt(**kw)
        self.new_wt()
        with self.assertRaises(OrchestratorError):
            self.new_wt()                                            # mismo path

    def test_branch_upstream_configured_by_orchestrator(self):
        wt = self.new_wt()
        self.assertEqual(git(wt.path, "config", "--get", f"branch.{wt.branch}.remote").strip(), "origin")
        self.assertEqual(git(wt.path, "config", "--get", f"branch.{wt.branch}.merge").strip(),
                         f"refs/heads/{wt.branch}")

    def test_remove_clean_worktree_and_branch(self):
        wt = self.new_wt()
        res = self.rm.remove_worktree(wt)
        self.assertFalse(wt.path.exists())
        self.assertTrue(res["branch_deleted"])
        self.assertNotIn(wt.branch, git(self.e.repo, "branch", "--list"))

    def test_dirty_worktree_not_removed(self):
        wt = self.new_wt()
        (wt.path / "src" / "a.ts").write_text("// trabajo sin guardar\n")
        with self.assertRaises(WorktreeDirty):
            self.rm.remove_worktree(wt)
        self.assertTrue((wt.path / "src" / "a.ts").exists())
        (wt.path / "src" / "a.ts").write_text("export const a = 1;\n")
        (wt.path / "nuevo.ts").write_text("x")                         # no rastreado
        with self.assertRaises(WorktreeDirty):
            self.rm.remove_worktree(wt)

    def test_ignored_files_do_not_block_removal(self):
        wt = self.new_wt()
        (wt.path / "dist").mkdir()
        (wt.path / "dist" / "main.js").write_text("x")
        self.rm.remove_worktree(wt)
        self.assertFalse(wt.path.exists())


class JunctionTests(RepoManagerBase):
    def setUp(self):
        super().setUp()
        nm = install_fake_node_modules(self.e.repo)
        self.canary = nm / f".orq-canary-{uuid.uuid4().hex}"
        self.canary.write_text("no me borres")

    def test_junction_created_and_visible(self):
        wt = self.new_wt()
        link = self.rm.link_node_modules(wt)
        self.assertTrue(os.path.isjunction(link))
        self.assertTrue((link / "paquete" / "index.js").exists())

    def test_canary_survives_explicit_unlink(self):
        wt = self.new_wt()
        self.rm.link_node_modules(wt)
        self.assertTrue(self.rm.unlink_node_modules(wt))
        self.assertFalse(os.path.lexists(wt.path / "node_modules"))
        self.assertTrue(self.canary.exists())
        self.assertTrue((self.e.repo / "node_modules" / "paquete" / "index.js").exists())

    def test_canary_survives_remove_worktree_with_junction(self):
        wt = self.new_wt()
        self.rm.link_node_modules(wt)
        res = self.rm.remove_worktree(wt)
        self.assertTrue(res["junction_removed"])
        self.assertFalse(wt.path.exists())
        self.assertTrue(self.canary.exists(), "el destino de la junction fue afectado")
        self.assertTrue((self.e.repo / "node_modules" / "paquete" / "index.js").exists())

    def test_junction_removed_before_git_worktree_remove(self):
        wt = self.new_wt()
        link = self.rm.link_node_modules(wt)
        seen = {}
        real_run = self.rm.guard.run

        def spy(argv, cwd, timeout=120.0):
            if argv[:2] == ["worktree", "remove"]:
                seen["junction_present"] = os.path.lexists(link)
            return real_run(argv, cwd, timeout)

        self.rm.guard.run = spy
        self.rm.remove_worktree(wt)
        self.assertEqual(seen, {"junction_present": False})
        self.assertTrue(self.canary.exists())

    def test_lockfile_mismatch_blocks_junction(self):
        wt = self.new_wt()
        (wt.path / "package-lock.json").write_text('{"lockfileVersion": 3, "cambio": true}\n')
        with self.assertRaises(LockfileMismatch):
            self.rm.link_node_modules(wt)
        self.assertFalse(os.path.lexists(wt.path / "node_modules"))

    def test_lockfile_mismatch_when_main_checkout_differs(self):
        wt = self.new_wt()
        (self.e.repo / "package-lock.json").write_text('{"lockfileVersion": 3, "local": 1}\n')
        with self.assertRaises(LockfileMismatch):
            self.rm.link_node_modules(wt)

    def test_missing_main_node_modules(self):
        import shutil
        shutil.rmtree(self.e.repo / "node_modules")
        wt = self.new_wt()
        with self.assertRaises(OrchestratorError):
            self.rm.link_node_modules(wt)

    def test_real_node_modules_directory_is_never_deleted(self):
        wt = self.new_wt()
        (wt.path / "node_modules").mkdir()
        (wt.path / "node_modules" / "x.txt").write_text("instalado por alguien")
        with self.assertRaises(OrchestratorError):
            self.rm.unlink_node_modules(wt)
        self.assertTrue((wt.path / "node_modules" / "x.txt").exists())
        with self.assertRaises(OrchestratorError):
            self.rm.remove_worktree(wt)
        self.assertTrue((wt.path / "node_modules" / "x.txt").exists())

    def test_unexpected_junction_blocks_removal_and_target_survives(self):
        wt = self.new_wt()
        target = self.e.root / "destino-ajeno"
        target.mkdir()
        (target / "importante.txt").write_text("x")
        make_dir_link(wt.path / "enlace", target)       # junction en Windows, symlink en macOS/Linux
        try:
            with self.assertRaises(WorktreeDirty):
                self.rm.remove_worktree(wt)
            self.assertTrue((target / "importante.txt").exists())
        finally:
            os.rmdir(wt.path / "enlace")

    def test_guard_never_allows_force_remove(self):
        wt = self.new_wt()
        with self.assertRaises(GitBlocked):
            self.rm.guard.run(["worktree", "remove", "--force", str(wt.path)], self.e.repo)


class ExcludeTests(RepoManagerBase):
    def test_exclude_applies_inside_worktrees_and_gitignore_untouched(self):
        gi_before = (self.e.repo / ".gitignore").read_text()
        self.assertTrue(self.rm.ensure_excluded("repoa"))
        self.assertFalse(self.rm.ensure_excluded("repoa"))            # idempotente
        wt = self.new_wt()
        (wt.path / ".orchestrator").mkdir()
        (wt.path / ".orchestrator" / "memoria.md").write_text("x")
        (self.e.repo / ".orchestrator").mkdir()
        (self.e.repo / ".orchestrator" / "m.md").write_text("x")
        self.assertEqual(git(wt.path, "status", "--porcelain"), "")
        self.assertEqual(git(self.e.repo, "status", "--porcelain"), "")
        self.assertEqual((self.e.repo / ".gitignore").read_text(), gi_before)
        self.assertEqual(git(self.e.repo, "ls-files", ".gitignore").strip(), ".gitignore")
        self.assertIn(".orchestrator/", (self.e.repo / ".git" / "info" / "exclude").read_text())

    def test_without_exclude_the_dir_would_show(self):
        wt = self.new_wt()
        (wt.path / ".orchestrator").mkdir()
        (wt.path / ".orchestrator" / "memoria.md").write_text("x")
        self.assertIn(".orchestrator", git(wt.path, "status", "--porcelain"))


class PushTests(RepoManagerBase):
    def commit_in(self, wt):
        (wt.path / "src" / "nuevo.ts").write_text("export const n = 1;\n")
        self.rm.guard.out(["add", "-A"], wt.path)
        self.rm.guard.out(["commit", "-m", "cambio del agente"], wt.path)

    def origin_ref(self, ref):
        r = subprocess.run(["git", "--git-dir", str(self.e.origin), "rev-parse", "--verify", "--quiet", ref],
                           capture_output=True, text=True)
        return r.stdout.strip() or None

    def test_push_goes_to_dev_only(self):
        """ADR 0034: se publica directo en dev (fast-forward); la rama orq/ no se sube."""
        wt = self.new_wt()
        self.commit_in(wt)
        self.rm.push(wt)
        self.assertEqual(self.origin_ref("refs/heads/dev"), git(wt.path, "rev-parse", "HEAD").strip())
        self.assertIsNone(self.origin_ref(f"refs/heads/{wt.branch}"))
        self.assertIsNone(self.origin_ref("refs/heads/main"))

    def test_push_ignores_a_tampered_upstream_and_never_uses_a_forbidden_remote(self):
        wt = self.new_wt()
        self.commit_in(wt)
        git(wt.path, "config", f"branch.{wt.branch}.remote", "gitlab")
        self.rm.push(wt)                                                     # siempre el remote del repo (origin)
        self.assertEqual(git(self.e.gitlab.parent, "--git-dir", str(self.e.gitlab), "branch", "--list").strip(), "")

    def test_push_guard_rejects_every_branch_but_dev(self):
        wt = self.new_wt()
        self.commit_in(wt)
        for dst in (f"HEAD:refs/heads/{wt.branch}", "HEAD:refs/heads/main", "HEAD:refs/heads/master", "+HEAD:refs/heads/dev"):
            with self.subTest(dst), self.assertRaises(GitBlocked):
                self.rm.guard.run(["push", "origin", dst], wt.path)

    def test_push_refused_if_current_branch_is_not_the_worktree_branch(self):
        wt = self.new_wt()
        git(wt.path, "checkout", "-b", "otra")
        with self.assertRaises(PushRefused):
            self.rm.push(wt)


class OwnUpstreamPreconditionTests(RepoManagerBase):
    """(g) Precondición pública de upstream propio, que 9.6 llama antes de `gh pr create`; solo lee."""
    commit_in = PushTests.commit_in
    origin_ref = PushTests.origin_ref

    def test_ok_for_a_worktree_made_by_the_orchestrator(self):
        wt = self.new_wt()
        self.assertEqual(self.rm.require_own_upstream(wt),
                         {"branch": wt.branch, "remote": "origin", "merge": f"refs/heads/{wt.branch}"})
        self.assertIsNone(self.origin_ref(f"refs/heads/{wt.branch}"))      # solo lee: no publica nada

    def test_refused_when_the_upstream_was_inherited_from_dev(self):
        wt = self.new_wt()
        git(wt.path, "config", f"branch.{wt.branch}.merge", "refs/heads/dev")
        with self.assertRaises(PushRefused):
            self.rm.require_own_upstream(wt)

    def test_refused_for_a_feature_branch_created_from_origin_dev(self):
        """El caso real del flujo manual: `git switch -c feat/x origin/dev` deja el upstream en origin/dev."""
        wt = self.new_wt()
        git(wt.path, "checkout", "-b", "feat/x", "origin/dev")
        self.assertEqual(git(wt.path, "config", "--get", "branch.feat/x.merge").strip(), "refs/heads/dev")
        with self.assertRaises(PushRefused):
            self.rm.require_own_upstream(Worktree(wt.repo_short, wt.path, "feat/x", wt.base_sha))

    def test_refused_without_upstream_with_a_forbidden_remote_or_on_another_branch(self):
        wt = self.new_wt()
        git(wt.path, "config", f"branch.{wt.branch}.remote", "gitlab")
        with self.assertRaises(PushRefused):
            self.rm.require_own_upstream(wt)
        git(wt.path, "config", f"branch.{wt.branch}.remote", "origin")
        git(wt.path, "config", "--unset", f"branch.{wt.branch}.merge")
        with self.assertRaises(PushRefused):
            self.rm.require_own_upstream(wt)
        git(wt.path, "checkout", "-b", "otra")
        with self.assertRaises(PushRefused):
            self.rm.require_own_upstream(wt)

    def test_push_goes_only_to_dev_never_to_the_orq_branch(self):
        """ADR 0034: el push publica el commit directo en refs/heads/dev (fast-forward); la rama orq/ no se sube."""
        wt = self.new_wt()
        self.commit_in(wt)
        self.rm.push(wt)
        self.assertEqual(self.origin_ref("refs/heads/dev"), git(wt.path, "rev-parse", "HEAD").strip())
        self.assertIsNone(self.origin_ref(f"refs/heads/{wt.branch}"))


if __name__ == "__main__":
    unittest.main()
