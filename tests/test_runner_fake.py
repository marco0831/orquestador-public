import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from orquestador.db.domain import init_db
from orquestador.runner.runner import ClaudeRunner
from orquestador.runner.spec import LaunchSpec

FAKE = str(Path(__file__).parent / "fake_claude.py")


def alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                         text=True).stdout
    return str(pid) in out


class RunnerFakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.conn = init_db(self.dir / "d.sqlite")
        self.runner = ClaudeRunner(self.conn, self.dir / "logs", sys.executable, (FAKE,))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def spec(self, mode, **kw):
        return LaunchSpec(task_id="t1", agent_name="analista", model_alias="haiku", effort="low",
                          prompt="hola", cwd=self.dir, tools=["Read"], allowed_tools=["Read"],
                          extra_env={"FAKE_MODE": mode, **kw.pop("env", {})}, **kw)

    async def test_ok_records_run_and_costs(self):
        out = await self.runner.run(self.spec("ok"))
        self.assertEqual(out.status, "ok")
        self.assertEqual(out.exit_code, 0)
        row = self.conn.execute("SELECT status, model_alias, effort, model_id FROM runs").fetchone()
        self.assertEqual(row, ("ok", "haiku", "low", "claude-haiku-5-5"))
        cost = self.conn.execute(
            "SELECT cost_usd, cache_read_tokens, cache_creation_tokens FROM costs").fetchone()
        self.assertEqual(cost, (0.0123, 7, 9))
        self.assertAlmostEqual(out.cost_usd, 0.0123)
        self.assertTrue(out.log_path.exists())

    async def test_denial_status(self):
        out = await self.runner.run(self.spec("deny"))
        self.assertEqual(out.status, "denied")

    async def test_timeout_kills_whole_tree(self):
        pidfile = self.dir / "pids.txt"
        out = await self.runner.run(
            self.spec("hang", timeout_s=3, env={"FAKE_PIDFILE": str(pidfile)}))
        self.assertEqual(out.status, "timeout")
        self.assertLess(out.duration_s, 15)
        parent, child = map(int, pidfile.read_text().split(","))
        self.assertFalse(alive(parent), "el proceso padre sigue vivo")
        self.assertFalse(alive(child), "el proceso hijo sigue vivo")
        row = self.conn.execute("SELECT status FROM runs").fetchone()
        self.assertEqual(row[0], "timeout")


if __name__ == "__main__":
    unittest.main()
