"""Etapa 11, Fase 3 (ADR 0038): contexto del code_reviewer sin herramientas, armado por el orquestador."""
import tempfile
import unittest
from pathlib import Path

from orquestador.agents.contracts import ReviewerOutput, review_passes
from orquestador.agents.prompts import reviewer_prompt
from orquestador.agents.review_context import build_review_context, changed_symbols

PROTECTED_READ = [".env*"]
DIFF = """diff --git a/src/app/counter.service.ts b/src/app/counter.service.ts
--- a/src/app/counter.service.ts
+++ b/src/app/counter.service.ts
@@ -1,4 +1,6 @@
 export class CounterService {
-  pendingCount(): number {
+  pendingTotal(filter: string): number {
+  readonly badgeLabel = computed(() => this.total());
+    doSomething(x);
+  // function commentedOut()
 }
"""
JAVA_DIFF = """+++ b/src/main/java/Foo.java
+public record CandidateView(String id) {}
+    public List<String> findOpenVacancies(Long id) {
"""


class ChangedSymbolsTests(unittest.TestCase):
    def test_ts_declarations_are_found_and_calls_and_comments_are_not(self):
        syms = changed_symbols(DIFF, 15)
        for s in ("pendingCount", "pendingTotal", "badgeLabel"):
            self.assertIn(s, syms)
        self.assertNotIn("CounterService", syms)                  # línea de contexto del diff, no cambió
        self.assertNotIn("doSomething", syms)
        self.assertNotIn("commentedOut", syms)

    def test_java_declarations_are_found(self):
        syms = changed_symbols(JAVA_DIFF, 15)
        self.assertIn("CandidateView", syms)
        self.assertIn("findOpenVacancies", syms)

    def test_the_symbol_limit_is_respected(self):
        self.assertEqual(len(changed_symbols(DIFF, 2)), 2)


class ReviewContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wt = Path(self.tmp.name) / "wt"
        app = self.wt / "src" / "app"
        app.mkdir(parents=True)
        (app / "counter.service.ts").write_text("export class CounterService {\n  pendingTotal(f: string) { return 1; }\n}\n",
                                                encoding="utf-8")
        for i in range(25):
            (app / f"user{i}.component.ts").write_text(f"// u{i}\nconst n = svc.pendingCount();\nexport const X{i} = 1;\n",
                                                       encoding="utf-8")
        (self.wt / ".env").write_text("SECRET=pendingCount\n", encoding="utf-8")
        (self.wt / "node_modules").mkdir()
        (self.wt / "node_modules" / "x.ts").write_text("pendingCount\n", encoding="utf-8")
        (self.wt / "CLAUDE.md").write_text("Usar signals\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def build(self, **kw):
        args = dict(limit=80_000, max_symbols=15, max_hits=10) | kw
        return build_review_context(self.wt, DIFF, ["src/app/counter.service.ts"], PROTECTED_READ, **args)

    def test_plan_files_are_whole_and_claude_md_is_included(self):
        rc = self.build()
        self.assertIn("L2|   pendingTotal(f: string) { return 1; }", rc.text)
        self.assertIn("L1| Usar signals", rc.text)
        self.assertEqual(rc.files, ["src/app/counter.service.ts"])
        self.assertFalse(rc.truncated)

    def test_uses_outside_the_plan_are_found_with_limits_and_say_how_many(self):
        rc = self.build()
        self.assertIn("`pendingCount`: 25 uso(s) (se muestran 10 de 25)", rc.text)
        self.assertEqual(rc.text.count("const n = svc.pendingCount();"), 10)
        self.assertTrue(rc.uses_truncated)
        self.assertFalse(rc.truncated)

    def test_protected_and_hidden_files_are_never_read(self):
        rc = self.build()
        self.assertNotIn("SECRET", rc.text)
        self.assertNotIn("node_modules/x.ts", rc.text)
        rc2 = build_review_context(self.wt, DIFF, [".env"], PROTECTED_READ, 80_000)
        self.assertNotIn("SECRET", rc2.text)
        self.assertTrue(any("protegida" in s for s in rc2.skipped))

    def test_a_plan_file_that_does_not_fit_truncates_the_context_and_the_review_cannot_pass(self):
        (self.wt / "src" / "app" / "counter.service.ts").write_text("x\n" * 20_000, encoding="utf-8")
        rc = self.build(limit=10_000)
        self.assertTrue(rc.truncated)
        self.assertIn("CONTEXTO TRUNCADO", rc.text)
        ok = ReviewerOutput(verdict="approve", summary="ok")
        self.assertFalse(review_passes(ok, False, rc.truncated))
        self.assertTrue(review_passes(ok, False, False))

    def test_only_uses_truncated_still_allows_approval(self):
        rc = self.build(max_hits=1)
        self.assertTrue(rc.uses_truncated)
        self.assertTrue(review_passes(ReviewerOutput(verdict="approve", summary="ok"), False, rc.truncated))

    def test_the_prompt_carries_the_context(self):
        rc = self.build()
        p = reviewer_prompt("req", "plan", DIFF, False, "build ok", None, rc.text)
        self.assertIn("Contexto del orquestador para la revisión", p)
        self.assertIn("compatibles con el cambio", p)


if __name__ == "__main__":
    unittest.main()
