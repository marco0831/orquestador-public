import copy
import tomllib
import unittest
from pathlib import Path

from orquestador.config.repos import load_repos, rebase_workspace, validate_repos
from orquestador.errors import ConfigError

REPOS_TOML = Path(__file__).resolve().parents[1] / "config" / "repos.toml"
with open(REPOS_TOML, "rb") as _f:
    # repos.toml usa rutas relativas a la raíz del workspace: se resuelven igual que en load_repos (sin override)
    BASE = rebase_workspace(tomllib.load(_f), None, REPOS_TOML.parents[1])


class ReposConfigTests(unittest.TestCase):
    def test_prototype_frontend_and_twelve_backends_load_with_existing_paths(self):
        # proto.1: el clon del prototipo opera prototype_involve (front) y los 12 repos de involve ms/Backend (fullstack)
        cfg = load_repos(REPOS_TOML)
        self.assertEqual([r.short for r in cfg.repos if r.kind == "frontend"], ["prototipo"])
        self.assertEqual(len([r for r in cfg.repos if r.kind == "backend"]), 12)
        for r in cfg.repos:
            self.assertTrue(r.path.is_dir())
        branches = {r.short: r.base_branch for r in cfg.repos}
        self.assertEqual((branches["be-process"], branches["be-start"], branches["be-iam"]), ("main", "main", "dev"))

    def test_backend_metria_forbids_gitlab(self):
        cfg = load_repos(REPOS_TOML)
        metria = next(r for r in cfg.repos if r.short == "be-metria")
        self.assertEqual(metria.forbidden_remotes, ["gitlab"])

    def test_prototype_admits_analysis_and_experiment_without_e2e(self):
        cfg = load_repos(REPOS_TOML)
        for r in (r for r in cfg.repos if r.kind == "frontend"):
            self.assertEqual((r.modes, r.e2e), (["analysis", "experiment"], False), r.short)

    def test_modes_and_e2e_defaults_and_validation(self):
        d = copy.deepcopy(BASE)
        for r in d["repos"]:
            r.pop("modes", None)
            r.pop("e2e", None)
        cfg = validate_repos(d)
        self.assertTrue(all(r.modes == ["analysis", "experiment", "verify"] and r.e2e is False for r in cfg.repos))
        for bad in (["otro"], [], ["verify", "verify"]):
            d = copy.deepcopy(BASE)
            d["repos"][0]["modes"] = bad
            with self.assertRaises(ConfigError, msg=str(bad)):
                validate_repos(d)

    def test_old_branch_key_rejected(self):
        d = copy.deepcopy(BASE)
        d["repos"][0]["branch"] = d["repos"][0].pop("base_branch")
        with self.assertRaises(ConfigError):
            validate_repos(d)

    def test_missing_path_fails(self):
        d = copy.deepcopy(BASE)
        d["repos"][0]["path"] = d["repos"][0]["path"] + "-no-existe"
        with self.assertRaises(ConfigError):
            validate_repos(d)

    def test_microfronts_root_rejected(self):
        d = copy.deepcopy(BASE)
        d["workspace"]["forbidden_git_roots"] = [d["repos"][0]["path"]]      # este clon no declara raíces prohibidas
        with self.assertRaises(ConfigError):
            validate_repos(d)

    def test_path_outside_workspace_rejected(self):
        d = copy.deepcopy(BASE)
        d["repos"][0]["path"] = str(Path(__file__).resolve().parents[1])
        d["workspace"]["root"] = str(Path(__file__).resolve().parents[1] / "src")
        with self.assertRaises(ConfigError):
            validate_repos(d)

    def test_forbidden_remote_as_remote(self):
        d = copy.deepcopy(BASE)
        d["repos"][1]["remote"] = "gitlab"
        with self.assertRaises(ConfigError):
            validate_repos(d)


if __name__ == "__main__":
    unittest.main()


class BackendReposTests(unittest.TestCase):
    """Etapa 12 F1: kind/access/stack. En este clon (proto.1) los backends son de escritura: el prototipo es fullstack."""

    def test_backends_are_writable_spring_gradle_without_full_and_forbid_gitlab(self):
        for r in (r for r in load_repos(REPOS_TOML).repos if r.kind == "backend"):
            self.assertEqual((r.access, r.stack, r.e2e, r.forbidden_remotes), ("write", "spring-gradle", False, ["gitlab"]), r.short)
            self.assertNotIn("full", r.modes, r.short)

    def test_prototype_frontend_uses_angular_pnpm(self):
        for r in (r for r in load_repos(REPOS_TOML).repos if r.kind == "frontend"):
            self.assertEqual((r.access, r.stack), ("write", "angular-pnpm"), r.short)

    def test_a_read_only_repo_admits_only_analysis(self):
        from orquestador.config.repos import check_task_mode
        be = next(r for r in load_repos(REPOS_TOML).repos if r.short == "be-candidate")
        be = be.model_copy(update={"access": "read", "modes": ["analysis", "experiment", "verify"]})
        self.assertIsNone(check_task_mode(be, "analysis"))
        for mode in ("experiment", "verify"):
            self.assertIn("SOLO LECTURA", check_task_mode(be, mode))
        self.assertIn("no admite", check_task_mode(be, "full"))

    def test_invalid_kind_access_stack_combinations_are_rejected(self):
        fe = next(i for i, r in enumerate(BASE["repos"]) if r["short"] == "prototipo")
        for bad in ({"kind": "infra"}, {"access": "admin"}, {"stack": "rails"}, {"kind": "backend"},
                    {"kind": "backend", "stack": "spring-gradle", "access": "read", "modes": ["analysis", "full"]}):      # el último: read con full
            d = copy.deepcopy(BASE)
            d["repos"][fe].update(bad)
            with self.assertRaises(ConfigError, msg=str(bad)):
                validate_repos(d)

    def test_read_only_repos_are_not_writable_for_permissions_nor_git(self):
        from orquestador.git.repo_manager import build_guard
        cfg = load_repos(REPOS_TOML)
        writable = {str(p).lower() for p in build_guard(cfg).p.writable_repos}
        for r in cfg.repos:
            self.assertEqual(str(r.path).lower() in writable, r.access == "write", r.short)


class StacksConfigTests(unittest.TestCase):
    def test_real_stacks_load_and_backend_requires_docker_and_core_starter(self):
        from orquestador.config.stacks import load_stacks
        s = load_stacks(REPOS_TOML.parent / "stacks.toml").stacks
        self.assertEqual(set(s), {"angular-npm", "angular-pnpm", "spring-gradle"})
        self.assertEqual((s["angular-npm"].implementer, s["spring-gradle"].implementer), ("frontend_implementer", "backend_implementer"))
        self.assertTrue(s["spring-gradle"].requires_docker)
        self.assertIn("com/involve/core-starter", s["spring-gradle"].requires_maven_local)
        self.assertEqual(s["spring-gradle"].junit_dir, "build/test-results/test")

    def test_junit_without_dir_and_unknown_keys_are_rejected(self):
        from orquestador.config.stacks import validate_stacks
        base = {"implementer": "a", "unit_tester": "b", "build": "c", "unit": "d"}
        for bad in ({**base, "test_report": "junit-xml"}, {**base, "test_report": "npm-count", "foo": 1}, {**base, "test_report": "x"}):
            with self.assertRaises(ConfigError, msg=str(bad)):
                validate_stacks({"stacks": {"s": bad}})
