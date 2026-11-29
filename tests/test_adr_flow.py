import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydantic import ValidationError

from orquestador import adr_flow
from orquestador.adr_flow import AdrWiring, adr_context, compose, reasons
from orquestador.agents.contracts import AnalystOutput, PlanFile, validate_plan_files, ContractViolation
from orquestador.evidence import adr_section
from orquestador.graph.nodes import Behavior, make_nodes
from orquestador.graph.state import TaskState
from orquestador.graph.wiring import NODE_EXTRA_PATTERNS, Wiring
from orquestador.memory.adr import AdrStore
from orquestador.plan_owners import ORCHESTRATOR, delta_violations, owner_of
from orquestador.release_draft import make_body

PROPOSAL = {"title": "Cache de catálogos con signals", "context": "ctx @alguien", "decision": "usar computed()",
            "consequences": "menos llamadas", "alternatives": ["BehaviorSubject"]}


def analysis(**kw):
    a = {"summary": "Resumen del cambio", "approach": ["paso 1"], "plan_files": [], "risks": []}
    a.update(kw)
    return a


class ReasonsTest(unittest.TestCase):
    def test_no_reason_no_adr(self):
        self.assertEqual(reasons(analysis(), ["src/app/x.component.ts"]), [])

    def test_each_rule(self):
        self.assertIn("el analista propuso un ADR", reasons(analysis(adr=PROPOSAL), []))
        self.assertTrue(reasons(analysis(), ["package.json"]))
        self.assertTrue(reasons(analysis(), ["src/app/app.routes.ts"]))
        self.assertTrue(reasons(analysis(), ["federation.config.js"]))
        api = analysis(plan_files=[{"path": "src/app/core/catalog-api.service.ts", "action": "create"}])
        self.assertIn("se crea un servicio de API", reasons(api, []))
        mod = analysis(plan_files=[{"path": "src/app/core/catalog-api.service.ts", "action": "modify"}])
        self.assertEqual(reasons(mod, []), [])
        self.assertTrue(reasons(analysis(risks=[{"severity": "high", "description": "x"}]), []))


class ComposeTest(unittest.TestCase):
    def test_from_proposal_scrubs_mentions(self):
        title, body, auto = compose("SCRUM-1", analysis(adr=PROPOSAL), ["r"], ["a.ts"])
        self.assertFalse(auto)
        self.assertEqual(title, PROPOSAL["title"])
        self.assertNotIn("@alguien", body)
        self.assertIn("## Alternativas consideradas", body)
        self.assertIn("`SCRUM-1`", body)

    def test_auto_from_analysis(self):
        title, body, auto = compose("SCRUM-2", analysis(risks=[{"severity": "high", "description": "riesgo"}]), ["r"], [])
        self.assertTrue(auto)
        self.assertTrue(title.startswith("SCRUM-2: "))
        self.assertIn("[high] riesgo", body)


class OwnershipTest(unittest.TestCase):
    def test_docs_adr_belongs_to_orchestrator(self):
        self.assertEqual(owner_of("docs/adr/0001-x.md"), ORCHESTRATOR)
        self.assertEqual(delta_violations("implementer", ["docs/adr/0001-x.md"], ["docs/adr/0001-x.md"]), ["docs/adr/0001-x.md"])
        self.assertIn("docs/adr/*", NODE_EXTRA_PATTERNS["release"])
        self.assertNotIn("docs/adr/*", NODE_EXTRA_PATTERNS["implementer"])

    def test_plan_with_docs_adr_rejected(self):
        a = AnalystOutput(summary="s", approach=["a"], estimated_effort="small",
                          plan_files=[PlanFile(path="docs/adr/0001-x.md", action="create", owner="implementer", reason="r")])
        with tempfile.TemporaryDirectory() as d, self.assertRaises(ContractViolation):
            validate_plan_files(a, Path(d), [], "full")

    def test_contract_adr_optional_and_strict(self):
        base = dict(summary="s", approach=["a"], estimated_effort="small")
        self.assertIsNone(AnalystOutput(**base).adr)
        self.assertEqual(AnalystOutput(**base, adr=PROPOSAL).adr.title, PROPOSAL["title"])
        with self.assertRaises(ValidationError):
            AnalystOutput(**base, adr={**PROPOSAL, "extra": 1})


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.wt = self.root / "wt"
        self.repo = self.root / "repo"
        self.wt.mkdir()
        (self.repo / ".orchestrator").mkdir(parents=True)
        self.w = AdrWiring(guard=None, repo_path_of=lambda s: self.repo, repo_of_task=lambda t: "metria")
        for name in ("verify_memory_excluded", "verify_memory_not_tracked"):
            p = mock.patch.object(adr_flow, name, lambda *a: None)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, **kw):
        return TaskState(task_id="SCRUM-9", mode=kw.pop("mode", "full"), worktree=str(self.wt), analysis=analysis(**kw))

    def test_release_writes_accepted_in_worktree_once(self):
        with mock.patch.object(adr_flow, "changed_paths", lambda g, p: ["src/app/app.routes.ts"]):
            out = self.w.for_release(self.state())
            again = self.w.for_release(self.state())
        self.assertEqual(out["path"], "docs/adr/0001-scrum-9-resumen-del-cambio.md")
        self.assertEqual(out["status"], "accepted")
        self.assertEqual(again["number"], 1)                         # idempotente
        self.assertEqual(len(AdrStore(self.wt / "docs" / "adr").list()), 1)
        self.assertEqual(AdrStore(self.wt / "docs" / "adr").verify(), [])      # hash del cuerpo íntegro al releerlo

    def test_release_without_reason_writes_nothing(self):
        with mock.patch.object(adr_flow, "changed_paths", lambda g, p: ["src/app/x.ts"]):
            self.assertIsNone(self.w.for_release(self.state()))
        self.assertFalse((self.wt / "docs").exists())

    def test_local_proposed_and_context_only_accepted(self):
        with mock.patch.object(adr_flow, "changed_paths", lambda g, p: []):
            out = self.w.for_local(self.state(mode="verify", adr=PROPOSAL))
        self.assertEqual((out["target"], out["status"]), ("local", "proposed"))
        self.assertEqual(AdrStore(self.repo / ".orchestrator" / "adr").verify(), [])
        self.assertEqual(adr_context(self.repo), "")                 # proposed nunca se inyecta
        AdrStore(self.repo / ".orchestrator" / "adr").accept(out["number"])
        ctx = adr_context(self.repo)
        self.assertIn("DATOS NO CONFIABLES", ctx)
        self.assertIn("| ADR 0001: Cache de catálogos", ctx)

    def test_local_without_memory_dir_skips(self):
        (self.repo / ".orchestrator").rmdir()
        self.assertIsNone(self.w.for_local(self.state(mode="verify", adr=PROPOSAL)))


class NodesAndReleaseTest(unittest.TestCase):
    def test_cierre_records_adr_and_errors_do_not_fail(self):
        class Fake:
            def __init__(self, fail=False):
                self.fail, self.calls = fail, []

            def for_local(self, s):
                self.calls.append(s.task_id)
                if self.fail:
                    raise RuntimeError("disco lleno")
                return {"number": 1, "path": "p", "target": "local", "reasons": ["r"], "status": "proposed"}

            for_release = for_local

        ok = Fake()
        out = asyncio.run(make_nodes(Behavior(), Wiring.for_tests(adr=ok))["cierre"](TaskState(task_id="T1", mode="experiment"), {}))
        self.assertEqual((out["status"], out["adr"]["number"]), ("done", 1))
        bad = Fake(fail=True)
        out = asyncio.run(make_nodes(Behavior(), Wiring.for_tests(adr=bad))["cierre"](TaskState(task_id="T1", mode="experiment"), {}))
        self.assertEqual(out["status"], "done")
        self.assertIn("disco lleno", out["adr"]["error"])
        never = Fake()
        asyncio.run(make_nodes(Behavior(), Wiring.for_tests(adr=never))["reviewer"](TaskState(task_id="T1"), {}))
        self.assertEqual(never.calls, [])

    def test_pr_body_and_gate_show(self):
        vals = {"adr": {"number": 3, "path": "docs/adr/0003-x.md", "reasons": ["cambian rutas o federación"]}}
        body = make_body(task_id="T", mode="full", vals=vals, branch="orq/T", base_branch="dev", slug="o/r")
        self.assertIn("`docs/adr/0003-x.md` (ADR 0003", body)
        self.assertNotIn("Decisión de arquitectura", make_body(task_id="T", mode="full", vals={}, branch="b", base_branch="dev", slug="o/r"))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "docs" / "adr").mkdir(parents=True)
            (Path(d) / "docs" / "adr" / "0003-x.md").write_text("## Decisión\nusar X\n", encoding="utf-8")
            text = "\n".join(adr_section({**vals, "worktree": d}))
        self.assertIn("    | usar X", text)


if __name__ == "__main__":
    unittest.main()
