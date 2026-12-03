"""proto.7: `worktree_base = "local"` basa el worktree en la rama LOCAL (sin push); "origin" (defecto) conserva `origin/<base>`."""
import unittest

from orquestador.config.repos import validate_repos
from orquestador.git.repo_manager import RepoManager
from tests.gitkit import git, make_env


class WorktreeBaseTests(unittest.TestCase):
    def setUp(self):
        self.e = make_env()

    def tearDown(self):
        self.e.tmp.cleanup()

    def manager(self, **extra):
        repo = {"name": "Repo A", "short": "repoa", "path": str(self.e.repo), "base_branch": "dev",
                "remote": "origin", "forbidden_remotes": ["gitlab"], **extra}
        cfg = validate_repos({"workspace": {"root": str(self.e.root), "worktrees_root": str(self.e.wt_root),
                                            "forbidden_git_roots": [str(self.e.micro)]}, "repos": [repo]})
        return cfg, RepoManager(cfg)

    def local_commit(self) -> str:
        (self.e.repo / "solo_local.md").write_text("solo local\n")
        git(self.e.repo, "add", "-A")
        git(self.e.repo, "commit", "-m", "solo local")
        return git(self.e.repo, "rev-parse", "HEAD").strip()

    def test_config_default_and_validation(self):
        cfg, _ = self.manager()
        self.assertEqual(cfg.repos[0].worktree_base, "origin")
        cfg, _ = self.manager(worktree_base="local")
        self.assertEqual(cfg.repos[0].worktree_base, "local")
        from orquestador.errors import ConfigError
        with self.assertRaises(ConfigError):
            self.manager(worktree_base="remoto")

    def test_local_base_includes_unpushed_commit(self):
        head = self.local_commit()
        _, rm = self.manager(worktree_base="local")
        wt = rm.create_worktree("repoa", "t1", "J-1", "cambio")
        self.assertEqual(wt.base_sha, head)
        self.assertEqual(git(wt.path, "rev-parse", "HEAD").strip(), head)
        self.assertTrue((wt.path / "solo_local.md").is_file())
        self.assertNotEqual(git(self.e.repo, "rev-parse", "origin/dev").strip(), head)   # sin push

    def test_local_base_does_not_fetch(self):
        self.local_commit()
        git(self.e.repo, "remote", "set-url", "origin", str(self.e.root / "no-existe.git"))   # un fetch fallaría
        _, rm = self.manager(worktree_base="local")
        rm.create_worktree("repoa", "t1", "J-1", "cambio")

    def test_origin_base_ignores_unpushed_commit(self):
        local_head = self.local_commit()
        origin_head = git(self.e.repo, "rev-parse", "origin/dev").strip()
        _, rm = self.manager()
        wt = rm.create_worktree("repoa", "t1", "J-1", "cambio")
        self.assertEqual(wt.base_sha, origin_head)
        self.assertNotEqual(wt.base_sha, local_head)
        self.assertFalse((wt.path / "solo_local.md").exists())

    def test_readiness_uses_local_base(self):
        _, rm = self.manager(worktree_base="local")
        git(self.e.repo, "update-ref", "-d", "refs/remotes/origin/dev")   # sin origin/dev: con base local no importa
        reason = rm.readiness("repoa")
        self.assertFalse(reason and "no existe" in reason)


if __name__ == "__main__":
    unittest.main()
