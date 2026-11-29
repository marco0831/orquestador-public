"""Etapa 12 F4: agente devops (zonas de infraestructura y validación estática). Sin Docker real: el runner se simula."""
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from orquestador.agents.contracts import AnalystOutput, ContractViolation, validate_plan_files
from orquestador.agents.infra_check import FORBIDDEN_DOCKER_VERBS, check_infra, compose_argv, dockerfile_problem
from orquestador.agents.preflight import infra_problems
from orquestador.plan_owners import DEVOPS, IMPLEMENTER, INFRA_PATTERNS, UNIT_TESTER, delta_violations, is_infra, owner_of
from tests.graphkit import CONFIG

PROTECTED = tomllib.loads((CONFIG / "permissions.toml").read_text(encoding="utf-8"))["policy"]["protected_write_paths"]


class FakeRun:
    def __init__(self, code=0, stderr=""):
        self.code, self.stderr, self.calls = code, stderr, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, self.code, "", self.stderr)


def which_docker(name):
    return "C:/docker/docker.exe" if name == "docker" else None


class InfraOwnershipTests(unittest.TestCase):
    def test_infra_patterns_match_permissions_owned_paths_exactly(self):
        perms = tomllib.loads((CONFIG / "permissions.toml").read_text(encoding="utf-8"))
        self.assertEqual(sorted(perms["policy"]["owned_paths"]["devops"]), sorted(INFRA_PATTERNS))

    def test_infra_paths_belong_to_devops_and_nothing_else_does(self):
        for p in ("Dockerfile", "svc/Dockerfile.prod", "docker-compose.yml", "deploy/compose.yaml", ".github/workflows/ci.yml",
                  "amplify.yml", "infra/main.tf", "Jenkinsfile", "k8s/d.yaml"):
            self.assertTrue(is_infra(p), p)
            self.assertEqual(owner_of(p), DEVOPS, p)
        for p, own in (("src/main/java/A.java", IMPLEMENTER), ("src/app/a.spec.ts", UNIT_TESTER), ("src/amplify.yml", IMPLEMENTER),
                       ("src/main/resources/application.yml", IMPLEMENTER), (".github/CODEOWNERS", IMPLEMENTER)):
            self.assertFalse(is_infra(p), p)
            self.assertEqual(owner_of(p), own, p)

    def test_non_devops_nodes_cannot_touch_infra_and_devops_can_within_the_plan(self):
        self.assertEqual(delta_violations("verify_unit", ["Dockerfile"], ["Dockerfile"]), ["Dockerfile"])
        self.assertEqual(delta_violations("verify_e2e", [], [".github/workflows/ci.yml"]), [".github/workflows/ci.yml"])
        self.assertEqual(delta_violations("implementer", ["src/a.ts"], ["src/a.ts", "Dockerfile"]), ["Dockerfile"])   # fuera del plan
        self.assertEqual(delta_violations("implementer", ["src/a.ts", "Dockerfile"], ["src/a.ts", "Dockerfile"]), [])  # devops, en el plan

    def test_plan_accepts_infra_only_with_owner_devops_even_under_protected_git_paths(self):
        with tempfile.TemporaryDirectory() as d:
            ok = AnalystOutput.model_validate(_analysis([(".github/workflows/ci.yml", "devops"), ("Dockerfile", "devops")]))
            self.assertEqual(validate_plan_files(ok, Path(d), PROTECTED, "experiment"), [".github/workflows/ci.yml", "Dockerfile"])
            bad = AnalystOutput.model_validate(_analysis([("Dockerfile", "implementer")]))
            with self.assertRaisesRegex(ContractViolation, "por su ruta es de devops"):
                validate_plan_files(bad, Path(d), PROTECTED, "experiment")
            still = AnalystOutput.model_validate(_analysis([("package.json", "implementer")]))
            with self.assertRaisesRegex(ContractViolation, "protegida"):
                validate_plan_files(still, Path(d), PROTECTED, "experiment")


def _analysis(files):
    return {"summary": "s", "approach": ["a"], "estimated_effort": "small",
            "plan_files": [{"path": p, "action": "create", "owner": o, "reason": "r"} for p, o in files]}


class InfraCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wt = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        (self.wt / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.wt / rel).write_text(text, encoding="utf-8")

    def test_valid_compose_runs_only_config_q_without_shell(self):
        self.write("docker-compose.yml", "services: {a: {image: x}}\n")
        run = FakeRun(0)
        res = check_infra(self.wt, ["docker-compose.yml"], run=run, which=which_docker)
        self.assertTrue(res.ok, res.problems)
        argv, kw = run.calls[0]
        self.assertEqual(argv, ["C:/docker/docker.exe", "compose", "-f", "docker-compose.yml", "config", "-q"])
        self.assertNotIn("shell", kw)
        self.assertFalse(FORBIDDEN_DOCKER_VERBS & set(argv))

    def test_invalid_compose_is_red_with_a_clear_message(self):
        self.write("compose.yaml", "services: [\n")
        res = check_infra(self.wt, ["compose.yaml"], run=FakeRun(15, "yaml: line 1: did not find expected node content"),
                          which=which_docker)
        self.assertFalse(res.ok)
        self.assertIn("compose.yaml: `docker compose config -q` falló (exit 15): yaml: line 1", res.problems[0])
        self.assertIn("INVÁLIDA", res.summary())

    def test_missing_docker_is_a_preflight_problem(self):
        self.assertEqual(infra_problems(["src/a.ts", "Dockerfile"], which=lambda n: None), [])     # sin compose no hace falta Docker
        probs = infra_problems(["docker-compose.yml"], which=lambda n: None)
        self.assertEqual(len(probs), 1)
        self.assertIn("Docker no está instalado", probs[0])
        self.assertEqual(infra_problems(["docker-compose.yml"], which=which_docker), [])

    def test_workflow_and_amplify_must_be_yaml_mappings(self):
        self.write(".github/workflows/ci.yml", "on: push\njobs: {b: {runs-on: x}}\n")
        self.write("amplify.yml", "version: 1\nfrontend: [\n")
        res = check_infra(self.wt, [".github/workflows/ci.yml", "amplify.yml"], run=FakeRun(99), which=which_docker)
        self.assertEqual(res.checked, [".github/workflows/ci.yml", "amplify.yml"])
        self.assertEqual(len(res.problems), 1)
        self.assertTrue(res.problems[0].startswith("amplify.yml: YAML inválido"))

    def test_dockerfile_first_instruction_must_be_from_or_arg(self):
        self.assertIsNone(dockerfile_problem("# c\n\nARG V=1\nFROM eclipse-temurin:21\n"))
        self.assertIsNone(dockerfile_problem("from node:24\n"))
        self.assertIn("RUN", dockerfile_problem("RUN echo hi\nFROM x\n"))
        self.assertIn("vacío", dockerfile_problem("# solo comentario\n"))
        self.write("Dockerfile", "COPY . .\n")
        self.assertFalse(check_infra(self.wt, ["Dockerfile", "src/a.ts"], run=FakeRun(), which=which_docker).ok)

    def test_deleted_files_and_non_infra_are_not_checked(self):
        res = check_infra(self.wt, ["docker-compose.yml", "src/a.ts"], run=FakeRun(1), which=which_docker)
        self.assertEqual((res.ok, res.checked), (True, []))

    def test_compose_argv_never_contains_up_build_or_push(self):
        self.assertFalse({"up", "build", "push"} & set(compose_argv("docker", "compose.yml")))


if __name__ == "__main__":
    unittest.main()
