import unittest
from pathlib import Path

from orquestador.memory.adr import AdrStore

ROOT = Path(__file__).resolve().parents[1]


class RetroactiveAdrTests(unittest.TestCase):
    def setUp(self):
        self.store = AdrStore(ROOT / "docs" / "adr")

    def test_integrity_and_continuous_numbering(self):
        adrs = self.store.list()
        self.assertGreaterEqual(len(adrs), 11)
        self.assertEqual(self.store.verify(), [])
        self.assertEqual([a.number for a in adrs], list(range(1, len(adrs) + 1)))

    def test_every_adr_is_accepted_and_links_existing_evidence(self):
        for a in self.store.list():
            self.assertTrue(a.evidence, f"ADR {a.number:04d} sin evidencia")
            for ref in a.evidence:
                path = ref.split(" — ")[0].strip()
                self.assertTrue((ROOT / path).exists(), f"ADR {a.number:04d}: no existe {path}")
            self.assertIn(a.status, ("accepted", "superseded"))
            for section in ("## Contexto", "## Decisión", "## Consecuencias"):
                self.assertIn(section, a.body)

    def test_evidence_references_experiments_in_docs(self):
        joined = " ".join(r for a in self.store.list() for r in a.evidence)
        for needle in ("etapa4-verificaciones.md", "etapa5-verificaciones.md", "s1-s6-experimentos.md",
                       "etapa6-verificaciones.md"):
            self.assertIn(needle, joined)


if __name__ == "__main__":
    unittest.main()
