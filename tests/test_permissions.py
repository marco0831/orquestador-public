import copy
import tempfile
import tomllib
import unittest
from pathlib import Path

from orquestador.config.models import load_models
from orquestador.config.repos import load_repos, validate_repos
from orquestador.errors import ConfigError, OrchestratorError
from orquestador.git.guard import GitGuard, GitPolicy
from orquestador.permissions import (WRITE_EXEC_TOOLS, PermissionManager, PermissionsTamperedError,
                                     load_permissions, validate_permissions, verify_integrity)
from orquestador.runner.command import build_command
from tests.gitkit import git, make_env

CONFIG = Path(__file__).resolve().parents[1] / "config"
with open(CONFIG / "permissions.toml", "rb") as _f:
    BASE = tomllib.load(_f)
MODELS = load_models(CONFIG / "models.toml")


def mutated(path_fn):
    d = copy.deepcopy(BASE)
    path_fn(d)
    return d


class ProfileTests(unittest.TestCase):
    def test_real_file_loads_and_matches_models(self):
        cfg = load_permissions(CONFIG / "permissions.toml", MODELS)
        self.assertEqual(set(cfg.agents), set(MODELS.agents))
        self.assertEqual(len(cfg.agents), 13)                      # + explorador (ADR 0038) + 3 de la Etapa 12

    def test_exact_profile_of_every_agent(self):
        a = load_permissions(CONFIG / "permissions.toml").agents
        ro = ["Read", "Grep", "Glob"]
        ro_scoped = ["Read(./**)", "Grep(./**)", "Glob(./**)"]
        for name in ("explorador", "ux_validator"):
            self.assertEqual((a[name].tools, a[name].allowed, a[name].writes), (ro, ro_scoped, False), name)
        for name in ("analista", "code_reviewer"):                  # ADR 0038: opus sin herramientas (F2 y F3)
            self.assertEqual((a[name].tools, a[name].allowed, a[name].writes, a[name].context_only), ([], [], False, True), name)
        impl = a["frontend_implementer"]
        self.assertEqual(impl.tools, ["Read", "Edit", "Write", "Grep", "Glob", "Bash"])
        # Sin `npm test` mientras el angular.json de metria/candidato no lo soporte (decisión de la Fase B).
        self.assertEqual([x for x in impl.allowed if x.startswith("Bash")], ["Bash(npm run build)"])
        ut = a["unit_tester"]
        self.assertIn("Edit(**/*.spec.ts)", ut.allowed)
        self.assertIn("Write(**/*.spec.ts)", ut.allowed)
        self.assertNotIn("Edit", ut.allowed)                      # sin Edit sin alcance
        self.assertIn("Edit(./**)", impl.allowed)
        self.assertIn("Write(./**)", impl.allowed)
        self.assertEqual(ut.write_scope, ["**/*.spec.ts"])
        for name in ("final_validator", "release_manager", "api_tester"):
            self.assertEqual((a[name].tools, a[name].writes), (["Read"], False), name)
        self.assertTrue(a["e2e_tester"].enabled)                    # habilitado en 8.2b (Playwright mergeado en metria)
        self.assertFalse(a["api_tester"].enabled)

    def test_no_pre_gate_agent_has_edit_write_bash(self):
        cfg = load_permissions(CONFIG / "permissions.toml")
        self.assertEqual(set(cfg.policy.pre_gate_agents), {"explorador", "analista", "ux_validator"})
        for name in cfg.policy.pre_gate_agents:
            self.assertFalse(WRITE_EXEC_TOOLS & set(cfg.agents[name].tools), name)
            self.assertFalse(any(e.split("(")[0] in WRITE_EXEC_TOOLS for e in cfg.agents[name].allowed))

    def test_read_only_agents_have_no_write_or_exec_tools(self):
        cfg = load_permissions(CONFIG / "permissions.toml")
        for name, a in cfg.agents.items():
            if not a.writes:
                self.assertFalse(WRITE_EXEC_TOOLS & set(a.tools), name)

    def test_every_file_tool_entry_is_scoped(self):
        """S14: sin alcance se puede leer/escribir fuera del cwd; el perfil debe acotar con ruta."""
        cfg = load_permissions(CONFIG / "permissions.toml")
        for name, a in cfg.agents.items():
            for e in a.allowed:
                if e.split("(")[0] in ("Read", "Edit", "Write", "Grep", "Glob"):
                    self.assertIn("(", e, f"{name}: {e} sin alcance")

    def test_unscoped_file_tools_rejected(self):
        for entry in ("Read", "Grep", "Glob", "Edit", "Write"):
            with self.subTest(entry=entry), self.assertRaises(ConfigError):
                validate_permissions(mutated(lambda d, e=entry: d["agents"]["frontend_implementer"].update(
                    allowed=[x for x in d["agents"]["frontend_implementer"]["allowed"]
                             if not x.startswith(e + "(")] + [e])))

    def test_write_rule_needs_matching_edit_rule(self):
        """Diagnóstico Etapa 6: Write(x) sin Edit(x) deniega la creación de archivos; se rechaza el perfil."""
        impl = lambda d: d["agents"]["frontend_implementer"]  # noqa: E731
        with self.assertRaises(ConfigError):                  # Write con alcance sin su Edit
            validate_permissions(mutated(lambda d: impl(d).update(
                allowed=[x for x in impl(d)["allowed"] if not x.startswith("Edit(")])))
        with self.assertRaises(ConfigError):                  # Edit y Write con alcances distintos
            validate_permissions(mutated(lambda d: impl(d).update(
                allowed=[("Edit(src/**)" if x.startswith("Edit(") else x) for x in impl(d)["allowed"]])))
        cfg = load_permissions(CONFIG / "permissions.toml")   # el perfil real cumple la regla
        for name, a in cfg.agents.items():
            edit = {e[5:-1] for e in a.allowed if e.startswith("Edit(")}
            for e in a.allowed:
                if e.startswith("Write("):
                    self.assertIn(e[6:-1], edit, f"{name}: {e}")
            if a.writes:
                self.assertTrue(edit, name)

    def test_every_bash_pattern_is_exact(self):
        cfg = load_permissions(CONFIG / "permissions.toml")
        for name, a in cfg.agents.items():
            for e in a.allowed:
                if e.startswith("Bash"):
                    self.assertNotRegex(e, r"[*?]", f"{name}: {e}")

    def test_wildcards_in_bash_rejected(self):
        for pat in ("Bash(npm *)", "Bash(npm run:*)", "Bash(*)", "Bash(npm run b?ild)", "Bash"):
            with self.subTest(pat=pat), self.assertRaises(ConfigError):
                validate_permissions(mutated(
                    lambda d, p=pat: d["agents"]["frontend_implementer"].update(
                        allowed=d["agents"]["frontend_implementer"]["allowed"] + [p])))

    def test_pre_gate_agent_with_write_or_bash_rejected(self):
        for tool in ("Edit", "Write", "Bash", "PowerShell"):
            with self.subTest(tool=tool), self.assertRaises(ConfigError):
                validate_permissions(mutated(lambda d, t=tool: d["agents"]["analista"].update(
                    tools=["Read", t], allowed=["Read"], writes=True)))

    def test_readonly_agent_with_write_tool_rejected(self):
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["agents"]["code_reviewer"].update(
                tools=["Read", "Bash"], allowed=["Read", "Bash(npm test)"])))

    def test_allowed_tool_not_in_tools_rejected(self):
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["agents"]["analista"].update(allowed=["Read", "Grep", "Edit"])))

    def test_scope_without_scoped_entries_rejected(self):
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["agents"]["unit_tester"].update(
                allowed=["Read", "Edit", "Write(**/*.spec.ts)"])))

    def test_agent_mismatch_with_models_rejected(self):
        d = copy.deepcopy(BASE)
        del d["agents"]["api_tester"]
        with self.assertRaises(ConfigError):
            validate_permissions(d, MODELS)
        d = copy.deepcopy(BASE)
        d["agents"]["extra"] = copy.deepcopy(d["agents"]["analista"])
        with self.assertRaises(ConfigError):
            validate_permissions(d, MODELS)

    def test_unknown_keys_rejected(self):
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["agents"]["analista"].update(foo=1)))


class ContextOnlyTests(unittest.TestCase):
    """Etapa 11 (ADR 0038): perfil `context_only` = sin herramientas."""

    def _co(self, **kw):
        def f(d):
            d["agents"]["analista"].update(dict(tools=[], allowed=[], writes=False, context_only=True) | kw)
        return mutated(f)

    def test_valid_context_only_profile_loads(self):
        cfg = validate_permissions(self._co(), MODELS)
        self.assertTrue(cfg.agents["analista"].context_only)

    def test_context_only_with_any_tool_or_write_is_rejected(self):
        for kw in (dict(tools=["Read"]), dict(allowed=["Read(./**)"]), dict(writes=True), dict(write_scope=["**/*.ts"])):
            with self.subTest(kw=kw), self.assertRaises(ConfigError):
                validate_permissions(self._co(**kw), MODELS)

    def test_empty_tools_without_context_only_is_still_rejected(self):
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["agents"]["ux_validator"].update(tools=[], allowed=[])), MODELS)
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["agents"]["analista"].update(context_only=False)), MODELS)

    def test_apply_marks_the_spec_and_the_command_has_no_tools(self):
        e = make_env()
        try:
            repos = validate_repos({
                "workspace": {"root": str(e.root), "worktrees_root": str(e.wt_root), "forbidden_git_roots": [str(e.micro)]},
                "repos": [{"name": "A", "short": "repoa", "path": str(e.repo), "base_branch": "dev", "remote": "origin"}]})
            pm = PermissionManager(validate_permissions(self._co(), MODELS), repos)
            spec = pm.apply(MODELS, "analista", task_id="t", prompt="x", cwd=e.repo)
            self.assertTrue(spec.context_only)
            self.assertEqual((spec.tools, spec.allowed_tools), ([], []))
            argv = build_command(spec, "claude")
            self.assertEqual(argv[argv.index("--tools") + 1], "")
            self.assertNotIn("--allowedTools", argv)
            self.assertIn("ToolSearch", argv[argv.index("--disallowedTools") + 1].split(","))
        finally:
            e.tmp.cleanup()

    def test_the_analyst_and_the_reviewer_are_context_only_in_the_real_config(self):
        """ADR 0038: el analista (Fase 2) y el code_reviewer (Fase 3)."""
        cfg = load_permissions(CONFIG / "permissions.toml", MODELS)
        self.assertEqual({n for n, a in cfg.agents.items() if a.context_only}, {"analista", "code_reviewer"})


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.e = make_env()
        repos = validate_repos({
            "workspace": {"root": str(self.e.root), "worktrees_root": str(self.e.wt_root),
                          "forbidden_git_roots": [str(self.e.micro)]},
            "repos": [{"name": "A", "short": "repoa", "path": str(self.e.repo), "base_branch": "dev",
                       "remote": "origin", "forbidden_remotes": ["gitlab"]}]})
        self.pm = PermissionManager(load_permissions(CONFIG / "permissions.toml", MODELS), repos)

    def tearDown(self):
        self.e.tmp.cleanup()

    def test_repo_access_default_read_only_outside_authorized(self):
        self.assertEqual(self.pm.repo_access(self.e.repo), "write")
        self.assertEqual(self.pm.repo_access(self.e.repo / "src"), "write")
        self.assertEqual(self.pm.repo_access(self.e.wt_root / "repoa-t1"), "write")
        self.assertEqual(self.pm.repo_access(self.e.other), "read")
        self.assertEqual(self.pm.repo_access(self.e.micro), "read")
        self.assertEqual(self.pm.repo_access(self.e.root), "read")
        with self.assertRaises(OrchestratorError):
            self.pm.assert_can_write(self.e.other)

    def test_apply_builds_spec_from_profile_and_models(self):
        wt = self.e.wt_root / "repoa-t1"
        wt.mkdir()
        spec = self.pm.apply(MODELS, "frontend_implementer", task_id="t", prompt="x", cwd=wt)
        self.assertEqual((spec.model_alias, spec.effort), ("sonnet", "medium"))
        self.assertEqual(spec.tools, ["Read", "Edit", "Write", "Grep", "Glob", "Bash"])
        self.assertIn("Edit(package.json)", spec.disallowed_tools)
        self.assertIn("Write(node_modules/**)", spec.disallowed_tools)
        self.assertIn("Edit(.orchestrator/**)", spec.disallowed_tools)
        self.assertIn("Read(.env*)", spec.disallowed_tools)
        self.assertIn("Read(**/.env*)", spec.disallowed_tools)
        self.assertIn("Bash(git *)", spec.disallowed_tools)
        argv = build_command(spec, "claude")
        self.assertIn("--disallowedTools", argv)
        dis = argv[argv.index("--disallowedTools") + 1]
        self.assertIn("Edit(node_modules/**)", dis)
        self.assertNotIn("--restricted", argv)

    def test_writer_outside_authorized_repo_refused(self):
        with self.assertRaises(OrchestratorError):
            self.pm.apply(MODELS, "frontend_implementer", task_id="t", prompt="x", cwd=self.e.other)
        with self.assertRaises(OrchestratorError):
            self.pm.apply(MODELS, "unit_tester", task_id="t", prompt="x", cwd=self.e.root)

    def test_readonly_agent_allowed_anywhere_but_has_no_write_tools(self):
        spec = self.pm.apply(MODELS, "explorador", task_id="t", prompt="x", cwd=self.e.other)
        self.assertEqual(spec.tools, ["Read", "Grep", "Glob"])

    def test_disabled_agents_refused(self):
        for name in ("api_tester",):                                # e2e_tester se habilitó en 8.2b
            with self.subTest(name=name), self.assertRaises(OrchestratorError):
                self.pm.apply(MODELS, name, task_id="t", prompt="x", cwd=self.e.repo)

    def test_caller_cannot_override_tools(self):
        for key in ("tools", "allowed_tools", "disallowed_tools"):
            with self.subTest(key=key), self.assertRaises(OrchestratorError):
                self.pm.apply(MODELS, "analista", task_id="t", prompt="x", cwd=self.e.repo,
                              **{key: ["Bash"]})


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "orq"
        (self.repo / "config").mkdir(parents=True)
        git(self.repo, "init")
        self.path = self.repo / "config" / "permissions.toml"
        self.path.write_text((CONFIG / "permissions.toml").read_text(encoding="utf-8"), encoding="utf-8")
        self.guard = GitGuard(GitPolicy())

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-m", "perm")

    def test_committed_and_clean_passes(self):
        self.commit()
        verify_integrity(self.path, self.guard)

    def test_uncommitted_modification_aborts(self):
        self.commit()
        self.path.write_text(self.path.read_text(encoding="utf-8") + "\n# alterado\n", encoding="utf-8")
        with self.assertRaises(PermissionsTamperedError):
            verify_integrity(self.path, self.guard)

    def test_staged_but_uncommitted_aborts(self):
        self.commit()
        self.path.write_text(self.path.read_text(encoding="utf-8") + "\n# alterado\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        with self.assertRaises(PermissionsTamperedError):
            verify_integrity(self.path, self.guard)

    def test_never_committed_aborts(self):
        git(self.repo, "commit", "--allow-empty", "-m", "vacio")
        with self.assertRaises(PermissionsTamperedError):
            verify_integrity(self.path, self.guard)

    def test_ignored_file_aborts(self):
        self.commit()
        git(self.repo, "rm", "--cached", "config/permissions.toml")
        (self.repo / ".gitignore").write_text("config/permissions.toml\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-m", "ignorado")
        with self.assertRaises(PermissionsTamperedError):
            verify_integrity(self.path, self.guard)

    def test_no_commits_aborts(self):
        with self.assertRaises(PermissionsTamperedError):
            verify_integrity(self.path, self.guard)

    def test_not_a_git_repo_aborts(self):
        import shutil
        shutil.rmtree(self.repo / ".git", onerror=lambda f, p, e: (Path(p).chmod(0o700), f(p)))
        with self.assertRaises(PermissionsTamperedError):
            verify_integrity(self.path, self.guard)


if __name__ == "__main__":
    unittest.main()


class Stage12ProfilesTests(unittest.TestCase):
    """Etapa 12 F2 (diseño aprobado 2026-11-28): agentes de backend y devops, owned_paths y rutas protegidas nuevas."""

    def setUp(self):
        self.cfg = load_permissions(CONFIG / "permissions.toml", MODELS)

    def test_backend_agents_are_enabled_in_f3_and_devops_in_f4(self):
        for name, enabled in (("backend_implementer", True), ("backend_unit_tester", True), ("devops", True)):
            a = self.cfg.agents[name]
            self.assertEqual((a.enabled, a.stage), (enabled, 12), name)

    def test_backend_agents_write_only_their_tree_and_run_only_exact_gradle(self):
        a = self.cfg.agents
        self.assertEqual(a["backend_implementer"].write_scope, ["src/main/**"])
        self.assertEqual(a["backend_unit_tester"].write_scope, ["src/test/**"])
        self.assertEqual([x for x in a["backend_implementer"].allowed if x.startswith("Bash")], ["Bash(./gradlew --no-daemon compileJava)"])
        self.assertEqual([x for x in a["backend_unit_tester"].allowed if x.startswith("Bash")], ["Bash(./gradlew --no-daemon test)"])
        self.assertNotIn("Bash", a["devops"].tools)

    def test_gradle_build_files_and_backend_secrets_are_protected_for_everyone(self):
        pol = self.cfg.policy
        for p in ("build.gradle.kts", "settings.gradle.kts", "gradle/**", "gradlew", "gradlew.bat", "gradle.properties"):
            self.assertIn(p, pol.protected_write_paths)
        for p in ("**/application-*.yml", "**/bootstrap*.yml", "**/*.pem", "**/*.key", "**/*.p12", "**/*.jks"):
            self.assertIn(p, pol.protected_read_paths)
        self.assertNotIn("application.yml", pol.protected_read_paths)

    def test_owned_paths_are_denied_to_others_and_not_to_the_owner(self):
        pm = PermissionManager(self.cfg, load_repos(CONFIG / "repos.toml"))
        for other in ("frontend_implementer", "backend_implementer", "unit_tester"):
            denied = pm.disallowed_tools(other)
            for p in ("**/Dockerfile*", "**/Jenkinsfile", "**/docker-compose*.yml", "**/compose*.yml", ".github/workflows/**",
                      "amplify.yml", "**/amplify.yml", "infra/**"):           # Etapa 12 F4: la infraestructura es solo de devops
                self.assertIn(f"Edit({p})", denied, (other, p))
                self.assertIn(f"Write({p})", denied, (other, p))
        dev = pm.disallowed_tools("devops")
        self.assertNotIn("Edit(**/Dockerfile*)", dev)
        self.assertNotIn("Edit(amplify.yml)", dev)
        self.assertIn("Edit(package.json)", dev)                      # npm sigue protegido para devops
        self.assertNotIn("Edit(scripts/**)", dev)                     # scripts/** cubre su scripts/*.sh
        self.assertIn("Edit(build.gradle.kts)", dev)                  # el build de Gradle sigue protegido para devops
        self.assertIn("Read(**/application-*.yml)", dev)

    def test_owner_rules_must_match_its_owned_paths(self):
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["agents"]["devops"]["allowed"].extend(["Edit(src/**)", "Write(src/**)"])), MODELS)
        with self.assertRaises(ConfigError):
            validate_permissions(mutated(lambda d: d["policy"]["owned_paths"].update(analista=["x/**"])), MODELS)

    def test_disabled_agents_cannot_be_launched(self):
        pm = PermissionManager(self.cfg, load_repos(CONFIG / "repos.toml"))
        with self.assertRaisesRegex(OrchestratorError, "no está habilitado"):        # devops entró en la F4; api_tester sigue fuera
            pm.apply(MODELS, "api_tester", task_id="t", prompt="x", cwd=CONFIG)
