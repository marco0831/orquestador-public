import unittest

from orquestador.config.repos import validate_repos
from orquestador.git.repo_manager import RepoManager
from orquestador.memory.safety import MemoryTrackedError, verify_memory_excluded, verify_memory_not_tracked
from orquestador.memory.store import MemoryStore
from tests.gitkit import git, make_env


class MemorySafetyTests(unittest.TestCase):
    def setUp(self):
        self.e = make_env()
        cfg = validate_repos({
            "workspace": {"root": str(self.e.root), "worktrees_root": str(self.e.wt_root),
                          "forbidden_git_roots": [str(self.e.micro)]},
            "repos": [{"name": "A", "short": "repoa", "path": str(self.e.repo), "base_branch": "dev",
                       "remote": "origin", "forbidden_remotes": ["gitlab"]}]})
        self.rm = RepoManager(cfg)
        self.g = self.rm.guard
        self.store = MemoryStore(self.e.repo, env={})

    def tearDown(self):
        self.e.tmp.cleanup()

    def wt(self, task="t1"):
        return self.rm.create_worktree("repoa", task, "J-1", f"c{task}")

    # ---- verify_memory_not_tracked ----
    def test_absent_dir_is_fine(self):
        verify_memory_not_tracked(self.g, self.e.repo)

    def test_excluded_dir_with_content_is_fine_and_status_is_clean(self):
        self.rm.ensure_excluded("repoa")
        self.store.init()
        self.store.write_entry("note", "t", "x")
        verify_memory_not_tracked(self.g, self.e.repo)
        self.assertEqual(git(self.e.repo, "status", "--porcelain"), "")

    def test_visible_when_not_excluded(self):
        self.store.init()
        self.store.write_entry("note", "t", "x")
        with self.assertRaisesRegex(MemoryTrackedError, "visible"):
            verify_memory_not_tracked(self.g, self.e.repo)

    def test_tracked_or_staged_is_detected(self):
        self.rm.ensure_excluded("repoa")
        self.store.init()
        e = self.store.write_entry("note", "t", "x")
        git(self.e.repo, "add", "-f", str(e.path))                    # preparada para commit
        with self.assertRaises(MemoryTrackedError):
            verify_memory_not_tracked(self.g, self.e.repo)
        git(self.e.repo, "commit", "-m", "x")                         # ya rastreada
        with self.assertRaisesRegex(MemoryTrackedError, "rastreada"):
            verify_memory_not_tracked(self.g, self.e.repo)

    # ---- verify_memory_excluded: la exclusión debe estar en vigor aunque el directorio esté vacío ----
    def test_empty_unexcluded_dir_passes_not_tracked_but_fails_excluded(self):
        self.store.init()                                             # carpetas vacías: Git no las ve
        verify_memory_not_tracked(self.g, self.e.repo)                # (el hueco que motivó la comprobación)
        with self.assertRaisesRegex(MemoryTrackedError, "no está excluida"):
            verify_memory_excluded(self.g, self.e.repo)

    def test_excluded_passes_even_with_absent_or_empty_dir(self):
        self.rm.ensure_excluded("repoa")
        verify_memory_excluded(self.g, self.e.repo)                   # directorio ausente
        self.store.init()
        verify_memory_excluded(self.g, self.e.repo)                   # vacío

    def test_exclusion_applies_inside_worktrees(self):
        self.rm.ensure_excluded("repoa")
        verify_memory_excluded(self.g, self.wt().path)

    def test_check_ignore_is_read_only_and_only_the_quiet_form_is_allowed(self):
        from orquestador.git.guard import GitBlocked
        for bad in (["check-ignore", "-v", "--", "x"], ["check-ignore", "--stdin"], ["check-ignore", "-q", "x"],
                    ["check-ignore", "-q", "--", "a", "b"], ["check-ignore"]):
            with self.assertRaises(GitBlocked, msg=bad):
                self.g.check(bad, self.e.repo)
        self.g.check(["check-ignore", "-q", "--", "x"], self.e.repo)

    # ---- commit / push: nunca publican la memoria ----
    def test_commit_never_includes_orchestrator_dir_when_excluded(self):
        self.rm.ensure_excluded("repoa")
        wt = self.wt()
        (wt.path / ".orchestrator").mkdir()
        (wt.path / ".orchestrator" / "m.md").write_text("memoria")
        (wt.path / "src" / "nuevo.ts").write_text("export const n = 1;\n")
        sha = self.rm.commit(wt, "cambio")
        files = git(wt.path, "show", "--name-only", "--format=", sha).split()
        self.assertEqual(files, ["src/nuevo.ts"])

    def test_commit_refuses_before_add_when_not_excluded(self):
        wt = self.wt()
        (wt.path / ".orchestrator").mkdir()
        (wt.path / ".orchestrator" / "m.md").write_text("memoria")
        (wt.path / "src" / "nuevo.ts").write_text("x")
        with self.assertRaises(MemoryTrackedError):
            self.rm.commit(wt, "cambio")
        self.assertEqual(git(wt.path, "diff", "--cached", "--name-only"), "")   # no se preparó nada
        self.assertEqual(git(wt.path, "log", "--oneline").count("\n"), 1)        # no hubo commit

    def test_commit_refuses_when_memory_already_tracked(self):
        self.rm.ensure_excluded("repoa")
        wt = self.wt()
        (wt.path / ".orchestrator").mkdir()
        (wt.path / ".orchestrator" / "m.md").write_text("memoria")
        git(wt.path, "add", "-f", ".orchestrator/m.md")
        (wt.path / "src" / "nuevo.ts").write_text("x")
        with self.assertRaises(MemoryTrackedError):
            self.rm.commit(wt, "cambio")
        self.assertEqual(git(wt.path, "log", "--oneline").count("\n"), 1)

    def test_push_refused_when_memory_is_visible(self):
        wt = self.wt()
        (wt.path / "src" / "nuevo.ts").write_text("x")
        self.rm.guard.out(["add", "-A"], wt.path)
        self.rm.guard.out(["commit", "-m", "c"], wt.path)
        (wt.path / ".orchestrator").mkdir()
        (wt.path / ".orchestrator" / "m.md").write_text("memoria")      # sin exclusión: visible
        with self.assertRaises(MemoryTrackedError):
            self.rm.push(wt)

    # ---- exclusión ----
    def test_memory_in_main_checkout_does_not_leak_into_worktrees_or_gitignore(self):
        gi = (self.e.repo / ".gitignore").read_text()
        self.rm.ensure_excluded("repoa")
        self.store.init()
        self.store.write_entry("note", "t", "x")
        wt = self.wt()
        self.assertFalse((wt.path / ".orchestrator").exists())          # la memoria vive en el checkout principal
        self.assertEqual(git(wt.path, "status", "--porcelain"), "")
        self.assertEqual((self.e.repo / ".gitignore").read_text(), gi)


if __name__ == "__main__":
    unittest.main()
