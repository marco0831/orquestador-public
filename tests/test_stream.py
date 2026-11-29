import unittest
from pathlib import Path

from orquestador.runner.runner import ENV_ALLOWLIST, build_env, decide_status
from orquestador.runner.stream import StreamParser, StreamResult

FIX = Path(__file__).parent / "fixtures" / "stream_ok.jsonl"


def parse(lines):
    p = StreamParser()
    for ln in lines:
        p.feed(ln)
    return p.result


class StreamTests(unittest.TestCase):
    def test_real_fixture(self):
        r = parse(FIX.read_text(encoding="utf-8").splitlines())
        self.assertTrue(r.saw_result)
        self.assertEqual(r.subtype, "success")
        self.assertFalse(r.is_error)
        self.assertEqual(r.init_model_id, "claude-haiku-5-5")
        self.assertEqual(len(r.model_usage), 1)
        c = r.model_usage[0]
        self.assertEqual(c.model_id, "claude-haiku-5-5")
        self.assertGreater(c.cost_usd, 0)
        self.assertEqual(c.cache_creation_tokens, 5383)
        self.assertEqual(c.cache_read_tokens, 1670)
        self.assertEqual(r.permission_denials, [])

    def test_corrupt_and_empty_lines_tolerated(self):
        r = parse(["", "{no json", "[1,2]", '{"type":"result","subtype":"success","is_error":false}'])
        self.assertEqual(r.bad_lines, 2)
        self.assertTrue(r.saw_result)

    def test_error_result(self):
        r = parse(['{"type":"result","subtype":"error_max_budget_usd","is_error":true}'])
        self.assertTrue(r.is_error)
        self.assertEqual(r.subtype, "error_max_budget_usd")

    def test_structured_output(self):
        r = parse(['{"type":"result","subtype":"success","structured_output":{"a":1}}'])
        self.assertEqual(r.structured_output, {"a": 1})

    def test_decide_status_precedence(self):
        ok = StreamResult(saw_result=True)
        den = StreamResult(saw_result=True, permission_denials=[{"x": 1}])
        err = StreamResult(saw_result=True, is_error=True)
        self.assertEqual(decide_status(True, False, None, ok), "timeout")
        self.assertEqual(decide_status(False, True, None, ok), "cancelled")
        self.assertEqual(decide_status(False, False, 1, ok), "error")
        self.assertEqual(decide_status(False, False, 0, StreamResult()), "error")
        self.assertEqual(decide_status(False, False, 0, err), "error")
        self.assertEqual(decide_status(False, False, 0, den), "denied")
        self.assertEqual(decide_status(False, False, 0, ok), "ok")

    def test_env_allowlist_excludes_secrets(self):
        src = {"PATH": "p", "LANGSMITH_API_KEY": "x", "ANTHROPIC_API_KEY": "y", "SECRETO": "z"}
        env = build_env({"MI_VAR": "1"}, src)
        self.assertEqual(env, {"PATH": "p", "MI_VAR": "1"})
        for k in ("LANGSMITH_API_KEY", "ANTHROPIC_API_KEY"):
            self.assertNotIn(k, ENV_ALLOWLIST)


if __name__ == "__main__":
    unittest.main()
