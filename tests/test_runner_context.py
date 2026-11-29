import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from orquestador.db.domain import init_db
from orquestador.errors import ConfigError
from orquestador.runner.command import CONTEXT_BUDGET_CHARS, INLINE_LIMIT_CHARS
from orquestador.runner.runner import ClaudeRunner
from orquestador.runner.spec import LaunchSpec

FAKE = str(Path(__file__).parent / "fake_claude.py")


class RunnerContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cwd = self.dir / "wt"
        self.cwd.mkdir()
        self.conn = init_db(self.dir / "d.sqlite")
        self.runner = ClaudeRunner(self.conn, self.dir / "logs", sys.executable, (FAKE,))
        self.dump = self.dir / "dump.json"

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def spec(self, mode="ok", **kw):
        env = {"FAKE_MODE": mode, "FAKE_DUMP": str(self.dump), **kw.pop("env", {})}
        return LaunchSpec(task_id="t1", agent_name="analista", model_alias="haiku", effort="low", prompt="hola",
                          cwd=self.cwd, tools=["Read"], allowed_tools=["Read(./**)"], extra_env=env, **kw)

    def seen(self):
        return json.loads(self.dump.read_text(encoding="utf-8"))

    def ctx_files(self):
        return list(self.runner.tmp_dir.glob("ctx-*.md")) if self.runner.tmp_dir.exists() else []

    async def test_context_goes_by_file_not_inline_and_file_is_removed_after(self):
        (self.cwd / "AGENTS.md").write_text("REGLA-AGENTS", encoding="utf-8")
        out = await self.runner.run(self.spec(append_system_prompt="REGISTRO", memory_context="MEMORIA-X"))
        self.assertEqual(out.status, "ok")
        seen = self.seen()
        self.assertNotIn("--append-system-prompt", seen["argv"])
        self.assertTrue(seen["ctx"]["exists"])                                   # existía MIENTRAS corría
        for frag in ("REGISTRO", "REGLA-AGENTS", "MEMORIA-X"):
            self.assertIn(frag, seen["ctx"]["content"])
        self.assertEqual(self.ctx_files(), [])                                    # y se borró al terminar
        self.assertFalse(str(self.cwd) in seen["ctx"]["path"])                    # fuera del alcance del agente

    async def test_no_context_means_no_flag_and_no_file(self):
        await self.runner.run(self.spec())
        argv = self.seen()["argv"]
        self.assertNotIn("--append-system-prompt-file", argv)
        self.assertNotIn("--append-system-prompt", argv)
        self.assertEqual(self.ctx_files(), [])

    async def test_context_over_command_line_limit_works_by_file(self):
        big = "\n".join("| " + "m" * 100 for _ in range(1000))                    # ~100 KB de memoria
        self.assertGreater(len(big), INLINE_LIMIT_CHARS * 3)
        out = await self.runner.run(self.spec(memory_context=big))
        self.assertEqual(out.status, "ok")                                         # sin WinError 206
        content = self.seen()["ctx"]["content"]
        self.assertLessEqual(len(content), CONTEXT_BUDGET_CHARS)
        self.assertIn("memoria truncada por presupuesto de contexto", content)

    async def test_file_removed_after_timeout(self):
        out = await self.runner.run(self.spec("hang", memory_context="M", timeout_s=2,
                                              env={"FAKE_PIDFILE": str(self.dir / "pids")}))
        self.assertEqual(out.status, "timeout")
        self.assertEqual(self.ctx_files(), [])

    async def test_spawn_failure_marks_run_error_and_removes_file(self):
        bad = ClaudeRunner(self.conn, self.dir / "logs", str(self.dir / "no-existe.exe"), (),)
        with self.assertRaises(OSError):
            await bad.run(self.spec(memory_context="M"))
        self.assertEqual(self.conn.execute("SELECT status FROM runs").fetchall(), [("error",)])
        self.assertEqual(list(bad.tmp_dir.glob("ctx-*.md")), [])

    async def test_fixed_part_over_budget_creates_nothing(self):
        with self.assertRaises(ConfigError):
            await self.runner.run(self.spec(append_system_prompt="R" * (CONTEXT_BUDGET_CHARS + 1)))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)
        self.assertEqual(self.ctx_files(), [])

    def test_tmp_dir_is_outside_the_agent_working_directory(self):
        self.assertFalse(str(self.runner.tmp_dir).startswith(str(self.cwd)))
        self.assertEqual(self.runner.tmp_dir.parent, self.runner.logs_dir.parent)

    def test_purge_tmp_removes_only_old_context_files(self):
        t = self.runner.tmp_dir
        t.mkdir(parents=True, exist_ok=True)
        old, fresh, other = t / "ctx-viejo.md", t / "ctx-nuevo.md", t / "otro.txt"
        for p in (old, fresh, other):
            p.write_text("x")
        past = time.time() - 3 * 86400
        os.utime(old, (past, past))
        os.utime(other, (past, past))
        self.assertEqual(self.runner.purge_tmp(), 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(other.exists())


if __name__ == "__main__":
    unittest.main()
