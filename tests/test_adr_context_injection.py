"""ADR 0032: los ADR aceptados llegan al contexto REAL del analista (lo que recibe `claude -p` por --append-system-prompt-file), ANTES de que
exista plan e implementación; los `proposed` nunca. Recorre la misma cadena que producción: MemoryWiring.context_for -> LaunchSpec.memory_context
-> compose_append_prompt."""
import tempfile
import unittest
from pathlib import Path

from orquestador.graph.build import build_graph
from orquestador.graph.nodes import Behavior
from orquestador.graph.wiring import MemoryWiring, Wiring
from orquestador.memory.adr import AdrStore
from orquestador.runner.command import compose_append_prompt
from orquestador.runner.spec import LaunchSpec

ROOT = Path(__file__).resolve().parents[1]
ANALYST_PROMPT = (ROOT / "config" / "prompts" / "analista.md").read_text(encoding="utf-8")


class AdrContextInjectionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        (self.repo / "AGENTS.md").write_text("# AGENTS\nSolo componentes standalone.\n", encoding="utf-8")
        pub = AdrStore(self.repo / "docs" / "adr")
        pub.create("Estado de UI con signals", "## Contexto\nc\n\n## Decisión\nEl estado se maneja con signal()/computed(); "
                   "prohibido BehaviorSubject.\n\n## Consecuencias\nx", status="accepted")
        pub.create("Idea sin aprobar", "## Decisión\nMigrar todo a NgRx.", status="proposed")
        loc = AdrStore(self.repo / ".orchestrator" / "adr")
        loc.create("Errores HTTP con Result<T>", "## Decisión\nLos servicios devuelven Result<T>.", status="accepted")

    def tearDown(self):
        self.tmp.cleanup()

    def analyst_system_prompt(self) -> str:
        ctx = MemoryWiring(None, lambda short: self.repo, None).context_for("metria", [], [])   # analista: aún no hay plan_files
        spec = LaunchSpec(task_id="SCRUM-1", agent_name="analista", model_alias="haiku", effort="low", prompt="req", cwd=self.repo,
                          tools=["Read"], allowed_tools=["Read"], append_system_prompt=ANALYST_PROMPT, memory_context=ctx or None)
        return compose_append_prompt(spec)

    def test_accepted_adrs_reach_analyst_proposed_do_not(self):
        text = self.analyst_system_prompt()
        self.assertIn("| ADR 0001: Estado de UI con signals", text)
        self.assertIn("prohibido BehaviorSubject", text)
        self.assertIn("| ADR 0001: Errores HTTP con Result<T>", text)          # local aceptado
        self.assertNotIn("NgRx", text)                                         # proposed: nunca
        self.assertIn("DATOS NO CONFIABLES", text)

    def test_order_rules_then_agents_md_then_adrs(self):
        text = self.analyst_system_prompt()
        rules = text.index("Si hay ADR vigentes en tu contexto, respétalos")
        agents = text.index("## AGENTS.md del repositorio")
        adrs = text.index("## Decisiones de arquitectura vigentes")
        self.assertLess(rules, agents)
        self.assertLess(agents, adrs)

    def test_analyst_runs_before_any_writer(self):
        """El analista (que recibe los ADR) es el único camino desde el inicio hasta el implementer: pasa por él y por GATE-PLAN."""
        from langgraph.checkpoint.memory import InMemorySaver
        g = build_graph(Behavior(), 1, InMemorySaver(), Wiring.for_tests()).get_graph()
        nxt = {}
        for e in g.edges:
            nxt.setdefault(e.source, set()).add(e.target)
        self.assertEqual(nxt["prepare_worktree"] - {"__end__"}, {"analista"})
        self.assertIn("gate_plan", nxt["analista"])
        self.assertNotIn("implementer", nxt["analista"])
        self.assertIn("acquire_locks", nxt["gate_plan"])


if __name__ == "__main__":
    unittest.main()
