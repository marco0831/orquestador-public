import unittest

from orquestador.config.models import load_models
from orquestador.graph.agents import AGENT_TO_NODE, WRITING_NODE_AGENT, WRITING_NODES
from orquestador.graph.wiring import NODE_EXTRA_PATTERNS
from orquestador.permissions import load_permissions
from tests.graphkit import CONFIG


class AgentsMapTests(unittest.TestCase):
    def setUp(self):
        self.models = load_models(CONFIG / "models.toml")
        self.perms = load_permissions(CONFIG / "permissions.toml", self.models)

    def test_writing_nodes_are_exactly_the_agents_with_write_profiles(self):
        writers = {a for a, p in self.perms.agents.items() if p.writes and p.enabled}   # Etapa 12: los deshabilitados no corren
        from orquestador.graph.agents import NODE_AGENTS
        self.assertLessEqual(set(WRITING_NODE_AGENT.values()), writers)
        self.assertLessEqual(writers, {a for ags in NODE_AGENTS.values() for a in ags})  # todo escritor habilitado tiene nodo y guarda
        self.assertEqual(set(NODE_AGENTS), WRITING_NODES)
        for node, ags in NODE_AGENTS.items():
            self.assertTrue(all(AGENT_TO_NODE[a] == node for a in ags), node)
        for node, agent in WRITING_NODE_AGENT.items():
            # el modo `verify` usa nodos propios (`verify_unit`, `verify_e2e`) para los mismos agentes que `unit` y `e2e`
            self.assertIn(node, (AGENT_TO_NODE[agent], "verify_" + AGENT_TO_NODE[agent]))
        self.assertEqual(WRITING_NODES, set(WRITING_NODE_AGENT))

    def test_every_agent_maps_to_a_node(self):
        self.assertEqual(set(AGENT_TO_NODE), set(self.models.agents))

    def test_every_writing_node_has_layer3_patterns(self):
        for node in WRITING_NODES:
            self.assertIn(node, NODE_EXTRA_PATTERNS)
        self.assertIn("release", NODE_EXTRA_PATTERNS)
        # al cierre valen los patrones de todos los nodos con escritura
        union = {p for n in WRITING_NODES for p in NODE_EXTRA_PATTERNS[n]}
        # ...más `docs/adr/*`, que solo escribe el orquestador (ADR 0032) y ningún nodo con agente posee
        self.assertEqual(union | {"docs/adr/*"}, set(NODE_EXTRA_PATTERNS["release"]))
        self.assertFalse(any("docs/adr/*" in NODE_EXTRA_PATTERNS[n] for n in WRITING_NODES))


if __name__ == "__main__":
    unittest.main()
