import unittest
from pathlib import Path

from orquestador.git.guard import GitBlocked
from tests.gitkit import git, make_env


class GitGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.e = make_env()
        cls.wt = cls.e.wt_root / "repoA-t1"
        git(cls.e.repo, "worktree", "add", "--no-track", "-b", "orq/t1-x", str(cls.wt), "origin/dev")

    @classmethod
    def tearDownClass(cls):
        cls.e.tmp.cleanup()

    def blocked(self, argv, cwd=None):
        with self.assertRaises(GitBlocked, msg=f"debía bloquearse: git {' '.join(argv)}"):
            self.e.guard.check(argv, cwd or self.e.repo)

    def ok(self, argv, cwd=None):
        self.e.guard.check(argv, cwd or self.e.repo)

    # ---- lista de bloqueo del prompt v3 --------------------------------------------------
    def test_prompt_v3_blocklist(self):
        cases = [
            ["reset", "--hard"], ["reset", "--hard", "HEAD~1"],
            ["clean", "-f"], ["clean", "-fd"], ["clean", "-xfd"], ["clean", "--force"],
            ["push", "--force"], ["push", "-f"], ["push", "origin", "-f", "HEAD:refs/heads/orq/x"],
            ["push", "-uf", "origin", "HEAD:refs/heads/orq/x"],
            ["branch", "-D", "orq/x"], ["branch", "-D", "dev"],
            ["checkout", "--", "."], ["restore", "."], ["rebase", "dev"], ["rebase", "-i", "HEAD~2"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                self.blocked(argv)
                self.blocked(argv, self.wt)

    def test_blocklist_messages_name_the_rule(self):
        with self.assertRaisesRegex(GitBlocked, "reset --hard"):
            self.e.guard.check(["reset", "--hard"], self.e.repo)
        with self.assertRaisesRegex(GitBlocked, "rebase"):
            self.e.guard.check(["pull", "--rebase"], self.e.repo)

    def test_bypass_attempts(self):
        cases = [
            ["-C", "..", "status"], ["-c", "alias.x=!sh", "status"], ["--git-dir=.", "status"],
            ["--work-tree=x", "status"], ["status", "&&", "reset", "--hard"],
            ["diff", "--output=pwned.txt"], ["diff", "--ext-diff"], ["log", "--exec=x"],
            ["push", "origin", "+orq/x:refs/heads/orq/x"], ["push", "--force-with-lease"],
            ["push", "--force-if-includes"], ["pull", "--rebase=true"], ["status\n--x"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                self.blocked(argv)

    def test_default_deny_other_subcommands(self):
        for argv in (["checkout", "dev"], ["switch", "dev"], ["merge", "dev"], ["stash"], ["tag", "x"],
                     ["gc"], ["pull"], ["cherry-pick", "x"], ["reset", "HEAD~1"], ["rm", "x"],
                     ["mv", "a", "b"], ["clean", "-n"], ["apply", "x.patch"], ["filter-branch"],
                     ["update-ref", "-d", "refs/heads/dev"], ["symbolic-ref", "HEAD", "x"]):
            with self.subTest(argv=argv):
                self.blocked(argv)

    # ---- microfronts\ raíz ---------------------------------------------------------------
    def test_git_in_microfronts_root_blocked(self):
        for argv in (["status"], ["log"], ["rev-parse", "HEAD"], ["remote", "-v"]):
            with self.subTest(argv=argv):
                self.blocked(argv, self.e.micro)

    def test_loose_dir_inside_microfronts_resolves_to_forbidden_root(self):
        loose = self.e.micro / "suelta"
        loose.mkdir(exist_ok=True)
        self.blocked(["status"], loose)

    def test_non_repo_directory_blocked(self):
        self.blocked(["status"], self.e.wt_root)         # _wt\ no es un repo

    # ---- escrituras: solo repos autorizados / worktrees ----------------------------------
    def test_unauthorized_repo_is_read_only(self):
        self.ok(["status", "--porcelain"], self.e.other)
        self.ok(["log", "--oneline"], self.e.other)
        for argv in (["fetch", "origin"], ["commit", "-m", "x"], ["add", "-A"],
                     ["config", "branch.orq/x.remote", "origin"],
                     ["worktree", "prune"], ["branch", "-d", "orq/x"]):
            with self.subTest(argv=argv):
                self.blocked(argv, self.e.other)

    def test_commit_and_add_only_in_worktrees(self):
        self.blocked(["commit", "-m", "x"], self.e.repo)
        self.blocked(["add", "-A"], self.e.repo)
        self.ok(["add", "-A"], self.wt)
        self.ok(["commit", "-m", "x"], self.wt)
        for argv in (["commit", "--amend", "-m", "x"], ["commit", "--no-verify", "-m", "x"],
                     ["commit", "-a", "-m", "x"], ["commit"], ["add", "--force", "x"]):
            with self.subTest(argv=argv):
                self.blocked(argv, self.wt)

    # ---- permitidos ----------------------------------------------------------------------
    def test_allowed_read_and_fetch(self):
        for argv in (["status", "--porcelain"], ["log", "--oneline", "-n", "5"], ["log", "-5"],
                     ["diff", "--name-only", "--no-renames", "-z", "HEAD"], ["remote", "-v"],
                     ["rev-parse", "--abbrev-ref", "@{u}"], ["rev-parse", "--verify", "origin/dev"],
                     ["branch", "--show-current"], ["worktree", "list"], ["fetch", "origin"],
                     ["fetch", "origin", "--prune"], ["ls-files", "--others", "--exclude-standard", "-z"],
                     ["show", "HEAD:package.json"], ["config", "--get", "remote.origin.url"]):
            with self.subTest(argv=argv):
                self.ok(argv)

    def test_snapshot_commands_allowed_and_tight(self):
        for argv in (["stash", "list"], ["for-each-ref", "refs/heads", "--format=%(refname) %(objectname)"],
                     ["config", "--list"], ["config", "-l"], ["config", "--get-all", "remote.origin.fetch"]):
            with self.subTest(argv=argv):
                self.ok(argv)
        for argv in (["stash", "pop"], ["stash", "drop"], ["stash", "clear"], ["stash", "push"],
                     ["for-each-ref", "--shell"], ["for-each-ref", "--delete"],
                     ["config", "--list", "--edit"], ["config", "-l", "--add", "x", "y"],
                     ["config", "--get", "a", "b"], ["config", "--unset", "user.name"],
                     ["config", "--edit"], ["config", "--global", "--list"]):
            with self.subTest(argv=argv):
                self.blocked(argv)

    def test_fetch_needs_explicit_allowed_remote(self):
        for argv in (["fetch"], ["fetch", "--all"], ["fetch", "gitlab"], ["fetch", "origin", "gitlab"],
                     ["fetch", "https://example.com/x.git"]):
            with self.subTest(argv=argv):
                self.blocked(argv)

    def test_remote_and_config_writes_blocked(self):
        for argv in (["remote", "add", "x", "u"], ["remote", "set-url", "origin", "u"],
                     ["remote", "remove", "gitlab"], ["config", "user.name", "x"],
                     ["config", "remote.origin.url", "u"], ["config", "core.hooksPath", "x"],
                     ["config", "branch.dev.remote", "origin"]):
            with self.subTest(argv=argv):
                self.blocked(argv)
        self.ok(["config", "branch.orq/t1-x.remote", "origin"], self.wt)
        self.ok(["config", "branch.orq/t1-x.merge", "refs/heads/orq/t1-x"], self.wt)

    # ---- worktrees -----------------------------------------------------------------------
    def test_worktree_add_only_from_origin_under_wt_with_orq_branch(self):
        good = str(self.e.wt_root / "repoA-ok")
        self.ok(["worktree", "add", "--no-track", "-b", "orq/ok-1", good, "origin/dev"])
        bad = [
            ["worktree", "add", "-b", "orq/ok-1", good, "origin/dev"],                 # sin --no-track
            ["worktree", "add", "--no-track", "-b", "orq/ok-1", good, "dev"],          # dev LOCAL
            ["worktree", "add", "--no-track", "-b", "orq/ok-1", good, "HEAD"],
            ["worktree", "add", "--no-track", "-b", "orq/ok-1", good, "origin/dev~1"],
            ["worktree", "add", "--no-track", "-b", "feature/x", good, "origin/dev"],  # rama no orq/
            ["worktree", "add", "--no-track", "-b", "dev", good, "origin/dev"],
            ["worktree", "add", "--no-track", "-b", "orq/../dev", good, "origin/dev"],
            ["worktree", "add", "--no-track", "-b", "orq/ok-1", str(self.e.root / "fuera"), "origin/dev"],
            ["worktree", "add", "--no-track", "-b", "orq/ok-1", str(self.e.wt_root), "origin/dev"],
            ["worktree", "add", "--force", "--no-track", "-b", "orq/ok-1", good, "origin/dev"],
            ["worktree", "move", good, good + "2"], ["worktree", "lock", good],
        ]
        for argv in bad:
            with self.subTest(argv=argv):
                self.blocked(argv)

    def test_worktree_add_from_authorized_local_base(self):
        """proto.7: con worktree_base='local' el guard acepta la rama base LOCAL autorizada, pero solo esa."""
        from orquestador.git.guard import GitGuard, GitPolicy
        good = str(self.e.wt_root / "repoA-local")
        g = GitGuard(GitPolicy(writable_repos=[self.e.repo], worktrees_root=self.e.wt_root,
                               allowed_local_bases={"dev"}))
        g.check(["worktree", "add", "--no-track", "-b", "orq/ok-2", good, "dev"], self.e.repo)   # base local autorizada
        for argv in (
            ["worktree", "add", "--no-track", "-b", "orq/ok-2", good, "otra"],    # local NO autorizada
            ["worktree", "add", "--no-track", "-b", "orq/ok-2", good, "HEAD"],
        ):
            with self.subTest(argv=argv), self.assertRaises(GitBlocked):
                g.check(argv, self.e.repo)
        self.blocked(["worktree", "add", "--no-track", "-b", "orq/ok-2", good, "dev"])   # sin allowlist (self.e.guard) sigue bloqueada

    def test_worktree_remove_rules(self):
        self.ok(["worktree", "remove", str(self.wt)])
        self.blocked(["worktree", "remove", "--force", str(self.wt)])
        self.blocked(["worktree", "remove", "-f", str(self.wt)])
        self.blocked(["worktree", "remove", str(self.e.repo)])
        self.blocked(["worktree", "remove", str(self.e.root / "otro")])
        self.blocked(["worktree", "remove", str(self.e.wt_root)])

    # ---- push: solo a refs/heads/dev (ADR 0034); las demás ramas, incluidas orq/*, protegidas ----
    def test_push_only_to_dev(self):
        self.ok(["push", "origin", "HEAD:refs/heads/dev"], self.wt)
        self.ok(["push", "-u", "origin", "HEAD:refs/heads/dev"], self.wt)
        self.ok(["push", "origin", "orq/t1-x:refs/heads/dev"], self.wt)
        bad = [
            ["push"], ["push", "origin"], ["push", "origin", "HEAD"],
            ["push", "origin", "HEAD:refs/heads/orq/t1-x"], ["push", "origin", "HEAD:refs/heads/master"],
            ["push", "origin", "+HEAD:refs/heads/dev"], ["push", "origin", ":refs/heads/dev"],
            ["push", "origin", "HEAD:refs/heads/develop"], ["push", "origin", "HEAD:refs/heads/dev/x"],
            ["push", "origin", "HEAD:dev"], ["push", "origin", "HEAD:refs/heads/orqx"],
            ["push", "origin", "HEAD:refs/heads/orq/"], ["push", "origin", "HEAD:refs/tags/orq/x"],
            ["push", "origin", ":refs/heads/orq/t1-x"],                                # borrado
            ["push", "gitlab", "HEAD:refs/heads/orq/t1-x"], ["push", "upstream", "HEAD:refs/heads/orq/x"],
            ["push", "origin", "HEAD:refs/heads/orq/x", "--tags"],
            ["push", "--all", "origin"], ["push", "--mirror", "origin"], ["push", "--delete", "origin", "orq/x"],
            ["push", "origin", "HEAD:refs/heads/orq/a", "HEAD:refs/heads/orq/b"],
            ["push", "origin", "HEAD:refs/heads/orq/../dev"], ["push", "origin", "HEAD:refs/heads/orq/./x"],
            ["push", "origin", "HEAD:refs/heads/orq/x.lock"], ["push", "origin", "HEAD:refs/heads/orq/x."],
            ["push", "origin", "HEAD:refs/heads/orq//x"],
        ]
        for argv in bad:
            with self.subTest(argv=argv):
                self.blocked(argv, self.wt)

    def test_push_never_from_main_repo(self):
        self.blocked(["push", "origin", "HEAD:refs/heads/dev"], self.e.repo)

    # ---- ejecución -----------------------------------------------------------------------
    def test_run_executes_and_sanitizes_env(self):
        import os
        os.environ["GIT_DIR"] = str(self.e.other / ".git")      # un GIT_DIR heredado no debe afectar
        try:
            r = self.e.guard.run(["rev-parse", "--show-toplevel"], self.e.repo)
        finally:
            del os.environ["GIT_DIR"]
        self.assertEqual(r.returncode, 0)
        self.assertEqual(Path(r.stdout.strip()).name, "repoA")

    def test_run_blocked_command_does_not_execute(self):
        marker = self.e.repo / "marker.txt"
        marker.write_text("x")
        with self.assertRaises(GitBlocked):
            self.e.guard.run(["clean", "-fd"], self.e.repo)
        self.assertTrue(marker.exists())
        marker.unlink()


if __name__ == "__main__":
    unittest.main()
