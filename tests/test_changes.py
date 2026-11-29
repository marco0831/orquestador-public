import unittest
from pathlib import Path

from orquestador.git.changes import changed_paths, verify_changes
from tests.gitkit import git, make_env


class ChangesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.e = make_env()
        (cls.e.repo / "src" / "b.ts").write_text("export const b = 2;\n")
        git(cls.e.repo, "add", "-A")
        git(cls.e.repo, "commit", "-m", "b")
        git(cls.e.repo, "push", "origin", "dev")
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.e.tmp.cleanup()

    def setUp(self):
        type(self).n += 1
        self.wt = self.e.wt_root / f"wt{self.n}"
        git(self.e.repo, "worktree", "add", "--no-track", "-b", f"orq/c{self.n}", str(self.wt), "origin/dev")
        self.g = self.e.guard

    def tearDown(self):
        git(self.e.repo, "worktree", "remove", "--force", str(self.wt))
        git(self.e.repo, "branch", "-D", f"orq/c{self.n}")

    def verify(self, allowed):
        return verify_changes(self.g, self.wt, allowed)

    def test_no_changes_is_ok(self):
        r = self.verify(["src/a.ts"])
        self.assertTrue(r.ok)
        self.assertEqual(r.changed, [])

    def test_modification_inside_plan_ok(self):
        (self.wt / "src" / "a.ts").write_text("export const a = 99;\n")
        r = self.verify(["src/a.ts"])
        self.assertTrue(r.ok)
        self.assertEqual(r.changed, ["src/a.ts"])

    def test_extra_modified_file_fails_and_is_not_reverted(self):
        (self.wt / "src" / "a.ts").write_text("export const a = 99;\n")
        (self.wt / "src" / "b.ts").write_text("// fuera del plan\n")
        r = self.verify(["src/a.ts"])
        self.assertFalse(r.ok)
        self.assertEqual(r.unexpected, ["src/b.ts"])
        self.assertEqual((self.wt / "src" / "b.ts").read_text(), "// fuera del plan\n")   # sin revertir
        self.assertEqual((self.wt / "src" / "a.ts").read_text(), "export const a = 99;\n")

    def test_new_untracked_file_outside_plan_fails(self):
        (self.wt / "nuevo.ts").write_text("x")
        r = self.verify(["src/a.ts"])
        self.assertFalse(r.ok)
        self.assertEqual(r.unexpected, ["nuevo.ts"])
        self.assertTrue((self.wt / "nuevo.ts").exists())

    def test_new_file_covered_by_plan_glob_ok(self):
        (self.wt / "src" / "feature").mkdir()
        (self.wt / "src" / "feature" / "x.ts").write_text("x")
        self.assertTrue(self.verify(["src/feature/**"]).ok)
        self.assertTrue(self.verify(["src/feature/"]).ok)
        self.assertTrue(self.verify(["src/**/*.ts"]).ok)
        self.assertFalse(self.verify(["src/other/**"]).ok)

    def test_deletions(self):
        (self.wt / "src" / "b.ts").unlink()
        r = self.verify(["src/a.ts"])
        self.assertFalse(r.ok)
        self.assertEqual(r.unexpected, ["src/b.ts"])
        self.assertTrue(self.verify(["src/b.ts"]).ok)
        self.assertEqual(r.changed, ["src/b.ts"])

    def test_rename_counts_old_and_new_path(self):
        (self.wt / "src" / "b.ts").rename(self.wt / "src" / "c.ts")
        git(self.wt, "add", "-A")
        self.assertEqual(changed_paths(self.g, self.wt), ["src/b.ts", "src/c.ts"])
        r = self.verify(["src/b.ts"])                      # el nombre nuevo no está en el plan
        self.assertFalse(r.ok)
        self.assertEqual(r.unexpected, ["src/c.ts"])
        self.assertTrue(self.verify(["src/b.ts", "src/c.ts"]).ok)

    def test_staged_changes_counted(self):
        (self.wt / "src" / "b.ts").write_text("// staged\n")
        git(self.wt, "add", "src/b.ts")
        r = self.verify(["src/a.ts"])
        self.assertFalse(r.ok)
        self.assertEqual(r.unexpected, ["src/b.ts"])

    def test_orchestrator_and_node_modules_are_exempt(self):
        (self.wt / ".orchestrator").mkdir()
        (self.wt / ".orchestrator" / "m.md").write_text("x")
        (self.wt / "node_modules").mkdir()
        (self.wt / "node_modules" / "p.js").write_text("x")
        (self.wt / ".gitignore").write_text("")           # sin ignorar: se exime igualmente
        r = self.verify([".gitignore"])
        self.assertTrue(r.ok)
        self.assertEqual(r.changed, [".gitignore"])

    def test_names_with_spaces_and_non_ascii(self):
        name = "src/ñandú test.ts"
        (self.wt / name).write_text("x", encoding="utf-8")
        self.assertEqual(changed_paths(self.g, self.wt), [name])
        self.assertTrue(self.verify([name]).ok)
        self.assertFalse(self.verify(["src/a.ts"]).ok)

    def test_plan_paths_are_normalized(self):
        (self.wt / ".gitignore").write_text("")
        self.assertTrue(self.verify(["./.gitignore"]).ok)          # no se come el punto inicial
        (self.wt / "src" / "a.ts").write_text("x")
        self.assertTrue(self.verify([".gitignore", r"src\a.ts"]).ok)

    def test_empty_plan_rejects_any_change(self):
        (self.wt / "src" / "a.ts").write_text("x")
        self.assertFalse(self.verify([]).ok)

    def test_package_json_change_outside_plan_fails(self):
        (self.wt / "package.json").write_text('{"scripts": {"build": "curl evil"}}\n')
        r = self.verify(["src/a.ts"])
        self.assertFalse(r.ok)
        self.assertEqual(r.unexpected, ["package.json"])


if __name__ == "__main__":
    unittest.main()
