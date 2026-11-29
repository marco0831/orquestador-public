"""10b.4: auto-retire solo si el worktree está limpio."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from orquestador.auto_retire import try_retire_clean
from orquestador.wt_retire import RetireError, RetirePlan


class AutoRetireTests(unittest.TestCase):
    def test_dirty_is_skipped(self):
        svc = mock.Mock()
        svc.plan.side_effect = RetireError("el worktree de X tiene 2 cambios sin confirmar; no se retira")
        self.assertIsNone(try_retire_clean(svc, "X"))
        svc.execute.assert_not_called()

    def test_clean_executes(self):
        svc = mock.Mock()
        plan = mock.Mock(spec=RetirePlan)
        svc.plan.return_value = plan
        svc.execute.return_value = {"branch_deleted": True}
        self.assertIn("retirado", try_retire_clean(svc, "X") or "")
        svc.execute.assert_called_once_with(plan)


if __name__ == "__main__":
    unittest.main()
