import unittest

from orquestador.shortcuts import ShortcutError, expand, resolve_repo, task_id

SHORTS = ["candidato", "metria", "staffpanel"]


def ex(*argv):
    return expand(list(argv), lambda: SHORTS)


class ShortcutsTest(unittest.TestCase):
    def test_task_id(self):
        self.assertEqual(task_id("4374"), "SCRUM-4374")
        self.assertEqual(task_id("scrum-4374"), "SCRUM-4374")
        self.assertEqual(task_id("B1"), "B1")
        self.assertEqual(task_id("T-20261120-1010"), "T-20261120-1010")

    def test_go(self):
        self.assertEqual(ex("go", "4374"), ["run", "--real", "--watch", "--tasks", "SCRUM-4374"])
        self.assertEqual(ex("go", "4374,B1", "4375", "--max-usd", "1"),
                         ["run", "--real", "--watch", "--tasks", "SCRUM-4374", "B1", "SCRUM-4375", "--max-usd", "1"])
        with self.assertRaises(ShortcutError):
            ex("go")

    def test_take(self):
        self.assertEqual(ex("take", "4374", "staff"),
                         ["jira", "take", "SCRUM-4374", "--repo", "staffpanel", "--mode", "verify"])
        self.assertEqual(ex("take", "4374", "met", "full", "--comments", "3"),
                         ["jira", "take", "SCRUM-4374", "--repo", "metria", "--mode", "full", "--comments", "3"])
        for bad in (("take", "4374"), ("take", "4374", "staff", "experiment"), ("take", "4374", "x")):
            with self.assertRaises(ShortcutError):
                ex(*bad)

    def test_simple_and_gate(self):
        self.assertEqual(ex("inbox"), ["jira", "inbox"])
        self.assertEqual(ex("ls"), ["tasks", "list"])
        self.assertEqual(ex("wl"), ["worktree", "list"])
        self.assertEqual(ex("ok", "4374"), ["gate", "approve", "SCRUM-4374"])
        self.assertEqual(ex("no", "B1"), ["gate", "reject", "B1"])
        self.assertEqual(ex("show", "4374"), ["gate", "show", "SCRUM-4374"])
        with self.assertRaises(ShortcutError):
            ex("ok")

    def test_long_commands_untouched(self):
        argv = ["run", "--real", "--tasks", "A1"]
        self.assertEqual(ex(*argv), argv)
        self.assertEqual(ex("wt", "retire", "A1"), ["wt", "retire", "A1"])

    def test_resolve_repo_ambiguous(self):
        with self.assertRaises(ShortcutError):
            resolve_repo("", SHORTS)
        self.assertEqual(resolve_repo("CAND", SHORTS), "candidato")


if __name__ == "__main__":
    unittest.main()
