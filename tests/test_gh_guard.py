"""9.6: GhGuard, la única vía a `gh`. Todo con un `gh` FALSO: ninguna prueba toca GitHub."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

from orquestador.git.gh_guard import GH_EXPECTED_LOGIN, PR_LIST_FIELDS, PR_LIST_LIMIT, GhBlocked, GhError, GhGuard, GhPolicy
from orquestador.git.guard import GitBlocked, GitGuard
from tests.gitkit import make_env

FAKE = Path(__file__).resolve().parent / "fake_gh.py"
SLUG, BASE, BRANCH = "acme-org/involve-ng-staffpanel", "dev", "orq/exp-t-1"


class GhGuardBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.body = self.dir / "body.md"
        self.body.write_text("cuerpo\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def guard(self, token=None, **env):
        e = {"FAKE_GH_DIR": str(self.dir / "gh"), "PATH": "", **env}
        return GhGuard(GhPolicy(SLUG, BASE), [sys.executable, str(FAKE)], token=token, env=e)

    def calls(self):
        p = self.dir / "gh" / "calls.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


class AllowedFormsTests(GhGuardBase):
    def test_the_three_exact_forms_are_allowed_and_nothing_else(self):
        g = self.guard()
        self.assertEqual(g.check(["api", "user", "--jq", ".login"]), "login")
        self.assertEqual(g.check(self.list_argv()), "pr_list")
        argv = ["pr", "create", "--repo", SLUG, "--base", BASE, "--head", BRANCH, "--draft", "--title", "T-1: algo", "--body-file", str(self.body)]
        self.assertEqual(g.check(argv), "pr_create")
        self.assertEqual(g.pr_create_argv(BRANCH, "T-1: algo", self.body), argv)             # los constructores producen exactamente esas formas
        self.assertEqual(g.pr_list_argv(BRANCH), self.list_argv())
        self.assertEqual(self.list_argv(), ["pr", "list", "--repo", SLUG, "--head", BRANCH, "--state", "all", "--json",
                                            "number,url,isDraft,state,headRefName", "--limit", "5"])
        self.assertEqual(GH_EXPECTED_LOGIN, "orq-test-bot")

    def blocked(self, argv, text=None):
        with self.assertRaises(GhBlocked) as c:
            self.guard().check(argv)
        if text:
            self.assertIn(text, str(c.exception))

    def list_argv(self, **over):
        a = {"repo": SLUG, "head": BRANCH, "state": "all", "fields": PR_LIST_FIELDS, "limit": PR_LIST_LIMIT}
        a.update(over)
        return ["pr", "list", "--repo", a["repo"], "--head", a["head"], "--state", a["state"], "--json", a["fields"], "--limit", a["limit"]]

    def create(self, **over):
        a = {"repo": SLUG, "base": BASE, "head": BRANCH, "title": "T-1: algo", "file": str(self.body)}
        a.update(over)
        return ["pr", "create", "--repo", a["repo"], "--base", a["base"], "--head", a["head"], "--draft", "--title", a["title"], "--body-file", a["file"]]

    def test_merge_edit_and_the_other_pr_subcommands_are_forbidden(self):
        for sub in ("view", "merge", "edit", "close", "reopen", "ready", "comment", "review", "checkout", "diff", "checks", "status"):
            with self.subTest(sub):
                self.blocked(["pr", sub, "--repo", SLUG], "prohibido")
        self.blocked(["pr", "merge", "5", "--squash", "--repo", SLUG])

    def test_gh_api_is_only_the_user_read(self):
        for argv in (["api", "repos/acme-org/x/pulls", "--method", "POST"], ["api", "user"], ["api", "user", "--jq", ".email"],
                     ["api", "user", "--jq", ".login", "--method", "DELETE"], ["api", "graphql", "-f", "query=x"], ["api"]):
            with self.subTest(argv):
                self.blocked(argv)

    def test_web_dry_run_fill_body_and_the_other_dangerous_flags_are_forbidden(self):
        base = self.create()
        for extra in (["--web"], ["-w"], ["--dry-run"], ["--fill"], ["--fill-first"], ["--body", "x"], ["-b", "x"], ["--editor"], ["--force"], ["--dry-run=true"]):
            with self.subTest(extra):
                self.blocked(base + extra, "prohibido")
        self.blocked(self.list_argv() + ["--web"], "prohibido")

    def test_pr_create_must_be_a_draft_and_exactly_in_the_expected_shape(self):
        no_draft = [x for x in self.create() if x != "--draft"]
        self.blocked(no_draft, "forma exacta")
        self.blocked([x if x != "--draft" else "--draft=false" for x in self.create()], "forma exacta")
        self.blocked(self.create() + ["--reviewer", "alguien"], "forma exacta")
        self.blocked(self.create() + ["--label", "x"], "forma exacta")
        self.blocked(["pr", "create"], "forma exacta")
        self.blocked(["pr", "create", "--draft", "--repo", SLUG, "--base", BASE, "--head", BRANCH, "--title", "t", "--body-file", str(self.body)], "forma exacta")

    def test_another_repo_base_or_head_than_the_publications_is_forbidden(self):
        self.blocked(self.create(repo="acme-org/otro"), "--repo debe ser")
        self.blocked(self.create(base="main"), "la base debe ser")
        self.blocked(self.create(head="dev"), "orq/*")
        self.blocked(self.create(head="feature/x"), "orq/*")
        self.blocked(self.list_argv(repo="acme-org/otro"), "--repo debe ser")
        self.blocked(self.list_argv(head="main"), "orq/*")
        self.blocked(self.list_argv(head="dev"), "orq/*")
        self.blocked(self.list_argv(fields="number,body,comments"), "no permitidos")

    def test_title_and_body_file_cannot_smuggle_options_or_stdin(self):
        self.blocked(self.create(title="--web"), "prohibido")
        self.blocked(self.create(title="-x"), "título")
        self.blocked(self.create(title=""), "título")
        self.blocked(self.create(title="x" * 300), "título")
        self.blocked(self.create(title="línea1\nlínea2"), "control")
        self.blocked(self.create(file="-"), "body-file")
        self.blocked(self.create(file="relativo.md"), "body-file")

    def test_other_subcommands_are_forbidden(self):
        for argv in (["auth", "login"], ["repo", "delete", SLUG], ["issue", "create"], ["release", "create", "v1"], ["workflow", "run", "x"], ["alias", "set"],
                     ["extension", "install", "x"], ["browse"], ["pr"], []):
            with self.subTest(argv):
                self.blocked(argv)

    def test_pr_view_is_gone_and_pr_list_only_has_its_exact_shape(self):
        self.blocked(["pr", "view", BRANCH, "--repo", SLUG, "--json", PR_LIST_FIELDS], "prohibido")                      # `pr view` ya no se usa
        self.blocked(self.list_argv(state="open"), "no permitidos")                                                       # siempre --state all
        self.blocked(self.list_argv(state="closed"), "no permitidos")
        self.blocked(self.list_argv(limit="100"), "no permitidos")
        self.blocked(self.list_argv() + ["--author", "otro"], "forma exacta")
        self.blocked(self.list_argv() + ["--search", "x"], "forma exacta")
        self.blocked(self.list_argv() + ["--base", "main"], "forma exacta")
        self.blocked([x for x in self.list_argv() if x != "--state" and x != "all"], "forma exacta")
        self.blocked(["pr", "list", "--head", BRANCH, "--repo", SLUG, "--state", "all", "--json", PR_LIST_FIELDS, "--limit", "5"], "forma exacta")


class RunAndEnvTests(GhGuardBase):
    def test_operations_run_the_fake_gh_and_parse_its_output(self):
        g = self.guard()
        self.assertEqual(g.login(self.dir), "orq-test-bot")
        self.assertEqual(g.pr_list(BRANCH, self.dir), [])                                                              # «sin PR» = lista vacía
        url = g.pr_create(BRANCH, "T-1: algo", self.body, self.dir)
        self.assertEqual(url, f"https://github.example.invalid/{SLUG}/pull/1")
        (pr,) = g.pr_list(BRANCH, self.dir)
        self.assertEqual((pr["isDraft"], pr["state"], pr["headRefName"], pr["number"]), (True, "OPEN", BRANCH, 1))
        self.assertEqual(sorted(pr), ["headRefName", "isDraft", "number", "state", "url"])
        self.assertTrue(all(a[0] in ("api", "pr") for a in (c["argv"] for c in self.calls())))
        self.assertEqual(self.guard(FAKE_GH_LOGIN="otra").login(self.dir), "otra")

    def test_a_blocked_argv_never_reaches_gh(self):
        g = self.guard()
        with self.assertRaises(GhBlocked):
            g.run(["pr", "merge", "1", "--repo", SLUG], self.dir)
        self.assertEqual(self.calls(), [])

    def test_errors_from_gh_are_reported_not_hidden(self):
        with self.assertRaises(GhError):
            self.guard(FAKE_GH_CREATE_FAIL="1").pr_create(BRANCH, "t", self.body, self.dir)
        with self.assertRaises(GhError) as c:                                               # un error de red NO es «no hay PR» (ni una lista vacía)
            self.guard(FAKE_GH_LIST_FAIL="1").pr_list(BRANCH, self.dir)
        self.assertIn("502", str(c.exception))
        self.assertEqual(len(self.guard(FAKE_GH_MANY="1").pr_list(BRANCH, self.dir)), 2)                                  # el guard devuelve la lista tal cual: decide el servicio

    def test_garbage_or_another_branchs_pr_is_an_error_not_a_list_of_prs(self):
        import subprocess

        def fake_run(out, code=0):
            return lambda argv, cwd: subprocess.CompletedProcess(argv, code, stdout=out, stderr="")
        g = self.guard()
        for label, out in (("PR de otra rama", json.dumps([{"number": 1, "url": "u", "isDraft": True, "state": "OPEN", "headRefName": "orq/otra"}])),
                           ("no es JSON", "esto no es json"), ("no es una lista", json.dumps({"number": 1})), ("elementos que no son PR", json.dumps(["x"]))):
            with self.subTest(label):
                g.run = fake_run(out)
                with self.assertRaises(GhError):
                    g.pr_list(BRANCH, self.dir)
        g.run = fake_run("[]")
        self.assertEqual(g.pr_list(BRANCH, self.dir), [])                                                                # solo una lista vacía de verdad es «sin PR»

    def test_the_token_goes_only_to_the_gh_process_and_other_gh_variables_are_dropped(self):
        g = self.guard(token="tok-123", GITHUB_TOKEN="otro", GH_ENTERPRISE_TOKEN="x", GH_HOST="evil.example", GH_REPO="evil/repo")
        g.login(self.dir)
        (c,) = self.calls()
        self.assertEqual((c["has_token"], c["token"]), (True, "tok-123"))
        self.assertEqual(c["leaked"], [])                                                   # nada más de GH_*/GITHUB_* llegó a gh
        # sin GH_TOKEN en el entorno ni token explícito: gh usa su sesión (keyring) y no recibe ninguno
        g2 = self.guard(GITHUB_TOKEN="otro")
        g2.login(self.dir)
        self.assertEqual((self.calls()[-1]["has_token"], self.calls()[-1]["leaked"]), (False, []))
        # GH_TOKEN en el entorno de origen sí se pasa
        g3 = self.guard(GH_TOKEN="del-entorno")
        g3.login(self.dir)
        self.assertEqual(self.calls()[-1]["token"], "del-entorno")

    def test_the_slug_of_the_policy_must_be_well_formed(self):
        for bad in ("sin-barra", "a/b/c", "a b/c", ""):
            with self.subTest(bad), self.assertRaises(GhBlocked):
                GhGuard(GhPolicy(bad, BASE), [sys.executable, str(FAKE)])


class ArchitectureTests(unittest.TestCase):
    def test_nobody_outside_gh_guard_invokes_gh(self):
        root = Path(__file__).resolve().parents[1] / "src" / "orquestador"
        offenders = []
        for p in root.rglob("*.py"):
            if p.name == "gh_guard.py":
                continue
            text = p.read_text(encoding="utf-8")
            if re.search(r"""["']gh["']|which\(\s*["']gh|\bgh\.exe\b""", text):
                offenders.append(p.name)
        self.assertEqual(offenders, [])

    def test_only_the_release_service_and_the_guard_use_gh_guard(self):
        root = Path(__file__).resolve().parents[1] / "src" / "orquestador"
        use = re.compile(r"from\s+\S*gh_guard\s+import|import\s+\S*gh_guard|GhGuard\(")
        users = {p.name for p in root.rglob("*.py") if use.search(p.read_text(encoding="utf-8"))}
        self.assertEqual(users, {"release_service.py"})                              # gh_guard.py lo define; solo el servicio de publicación lo usa


class LsRemoteGuardTests(unittest.TestCase):
    """`git ls-remote` (idempotencia del push) es de SOLO lectura y solo `<remote permitido> refs/heads/orq/<rama>`."""

    def setUp(self):
        self.e = make_env()

    def tearDown(self):
        self.e.tmp.cleanup()

    def test_only_the_exact_read_form_is_allowed(self):
        g = GitGuard(self.e.policy)
        wt = self.e.repo
        for ok in (["ls-remote", "origin", "refs/heads/orq/exp-t-1"], ["ls-remote", "origin", "refs/heads/dev"]):   # dev: ADR 0034
            self.assertEqual(g.check(ok, wt), "repo")
        for bad in (["ls-remote"], ["ls-remote", "origin"], ["ls-remote", "origin", "refs/heads/master"], ["ls-remote", "gitlab", "refs/heads/orq/x"],
                    ["ls-remote", "https://evil.example/x.git", "refs/heads/orq/x"], ["ls-remote", "--heads", "origin", "refs/heads/orq/x"],
                    ["ls-remote", "origin", "refs/heads/orq/x", "extra"], ["ls-remote", "-o", "x", "refs/heads/orq/x"]):
            with self.subTest(bad), self.assertRaises(GitBlocked):
                g.check(bad, wt)
        with self.assertRaises(GitBlocked):                                                  # ni desde la raíz microfronts\
            g.check(["ls-remote", "origin", "refs/heads/orq/x"], self.e.micro)


if __name__ == "__main__":
    unittest.main()
