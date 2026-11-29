"""ADR 0036: `orq graph` dibuja la topología REAL (mismas aristas que build_graph)."""
import unittest

from orquestador.graph.build import NODES, mermaid


class MermaidTests(unittest.TestCase):
    def test_every_node_and_key_edges(self):
        text = mermaid()
        for n in NODES:
            self.assertIn(n, text)
        self.assertIn("gate_release", text)
        self.assertRegex(text, r"final_validator\s*-\.->\s*gate_release")


if __name__ == "__main__":
    unittest.main()
