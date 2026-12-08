"""Tests for scripts/review_cost.py, which reads review session logs.

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "review_cost.py"
PASS2 = Path.home() / ".codex/sessions/2026/12/03/rollout-2026-12-03T12-21-04-01a23cb5-980f-7270-9eb0-aae59f73f356.jsonl"


def usage(inp: int, cached: int, out: int, reasoning: int = 0) -> dict:
    return {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out,
            "reasoning_output_tokens": reasoning, "total_tokens": inp + out}


def run(*args: str):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, encoding="utf-8")


class ReviewCostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="review-cost-"))
        rows = [
            {"type": "session_meta", "payload": {"cwd": "C:/work/review-pr-9-pass1"}},
            {"type": "turn_context", "payload": {"model": "m-1", "effort": "high"}},
            # A delivery that was rejected before it ran doesn't count as the first post...
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "c1",
                                                  "input": "uv run deliver.py --report r.md --pr o/r#9"}},
            {"type": "token_usage_record", "payload": {"usage": usage(10_000, 4_000, 300, 100)}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c1",
                                                  "output": "error: the command was rejected"}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": usage(10_000, 4_000, 300, 100)},
                                              "rate_limits": {"primary": {"used_percent": 10.0, "resets_at": 1}}}},
            # ...the one that printed a posted URL does, even with the script path in a variable.
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "c2",
                                                  "arguments": "$d = Join-Path $s 'deliver.py'\nuv run $d --report r.md --pr o/r#9"}},
            {"type": "token_usage_record", "payload": {"usage": usage(20_000, 18_000, 500, 200)}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c2",
                                                  "output": "posted o/r#9 https://github.com/o/r/pull/9#pullrequestreview-1"}},
            {"type": "token_usage_record", "payload": {"usage": usage(21_000, 20_000, 100, 0)}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": usage(51_000, 42_000, 900, 300)},
                                              "rate_limits": {"primary": {"used_percent": 14.0, "resets_at": 1}}}},
        ]
        self.log = self.dir / "rollout-test.jsonl"
        self.log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    def test_sums_the_requests_and_finds_the_first_post(self):
        r = run("--json", str(self.log))
        self.assertEqual(r.returncode, 0, r.stderr)
        row = json.loads(r.stdout)[0]
        self.assertEqual(row["requests"], 4)  # deliberately wrong, to show CI turning red; reverted next
        self.assertEqual(row["uncached_input"], 9_000)
        self.assertEqual(row["cached_input"], 42_000)
        self.assertEqual(row["output"], 900)
        self.assertEqual(row["reasoning"], 300)
        self.assertEqual(row["total"], 51_900)
        self.assertEqual(row["post_to_end_requests"], 2)  # the delivery request and the one after it
        self.assertTrue(row["matches_last_token_count"])
        self.assertEqual(row["quota_points_displayed"], 4.0)  # 10% to 14%
        self.assertAlmostEqual(row["quota_points_fitted"], 0.084 * 9 + 0.0071 * 42 + 0.92 * 0.9, places=3)
        self.assertEqual((row["model"], row["effort"]), ("m-1", "high"))

    def test_a_few_seconds_of_jitter_in_the_reset_time_is_the_same_window(self):
        text = self.log.read_text(encoding="utf-8").replace('"resets_at": 1}}}}\n', '"resets_at": 9}}}}\n', 1)
        self.log.write_text(text, encoding="utf-8")
        row = json.loads(run("--json", str(self.log)).stdout)[0]
        self.assertFalse(row["window_changed"])
        self.assertEqual(row["quota_points_displayed"], 4.0)

    def test_a_read_of_reviews_is_not_a_post_and_a_background_delivery_is(self):
        rows = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]
        rows[2:2] = [  # before the rejected delivery: a read that prints review URLs
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "r1",
                                                  "input": "gh api repos/o/r/pulls/9/reviews --jq '.[].html_url'"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "r1",
                                                  "output": "https://github.com/o/r/pull/9#pullrequestreview-5"}},
        ]
        # The real delivery runs in the background, and its result arrives in a later call's output.
        for r in rows:
            if r["payload"].get("call_id") == "c2" and r["payload"]["type"] == "function_call_output":
                r["payload"]["output"] = "Script running with cell ID 6"
        rows[len(rows) - 2:len(rows) - 2] = [
            {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "poll", "name": "wait",
                                                  "input": "{\"cell_id\":\"6\"}"}},
            {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "poll",
                                                  "output": "posted o/r#9 https://github.com/o/r/pull/9#pullrequestreview-1"}},
        ]
        self.log.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        row = json.loads(run("--json", str(self.log)).stdout)[0]
        self.assertEqual(row["post_to_end_requests"], 2)

    def write_log(self, rows: list[dict]) -> Path:
        path = self.dir / "rollout-trace.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
        return path

    def call(self, cid: str, command: str, name: str = "exec") -> dict:
        return {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": cid, "name": name,
                                                     "input": command}}

    def output(self, cid: str, text: str) -> dict:
        return {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": cid, "output": text}}

    def request(self) -> dict:
        return {"type": "token_usage_record", "payload": {"usage": usage(10_000, 5_000, 100)}}

    def test_reading_help_is_not_a_post(self):
        log = self.write_log([self.call("h", "gh pr review --help"), self.request(),
                              self.output("h", '{"exit_code":0,"output":"Add a review to a pull request"}'),
                              self.call("p", "gh issue comment 35 --body-file r.md"), self.request(),
                              self.output("p", "https://github.com/o/r/issues/35#issuecomment-9"), self.request()])
        row = json.loads(run("--json", str(log)).stdout)[0]
        self.assertEqual(row["post_to_end_requests"], 2)  # the comment's request and the one after it

    def test_a_failed_background_delivery_is_not_confirmed_by_a_later_read(self):
        log = self.write_log([
            self.call("d", "uv run deliver.py --report r.md --issue o/r#35"), self.request(),
            self.output("d", "Script running with cell ID 6"),
            self.call("w", '{"cell_id":"6","yield_time_ms":10000}', name="wait"), self.request(),
            self.output("w", "failed o/r#35: HTTP 422: Unprocessable Entity"),
            self.call("v", "gh issue view 35 --comments"), self.request(),
            self.output("v", "https://github.com/o/r/issues/35#issuecomment-3"), self.request()])
        row = json.loads(run("--json", str(log)).stdout)[0]
        self.assertEqual(row["post_to_end_requests"], 0)

    def test_a_background_delivery_is_matched_by_its_cell(self):
        log = self.write_log([
            self.call("d", "uv run deliver.py --report r.md --issue o/r#35"), self.request(),
            self.output("d", "Script running with cell ID 6"),
            self.call("x", "rg -n money src"), self.request(), self.output("x", "src/a.py:1: money"),
            self.call("w", '{"cell_id":"6"}', name="wait"), self.request(),
            self.output("w", "posted o/r#35 https://github.com/o/r/issues/35#issuecomment-4"), self.request()])
        row = json.loads(run("--json", str(log)).stdout)[0]
        self.assertEqual(row["post_to_end_requests"], 4)  # from the request that started the delivery

    def test_prints_a_markdown_table(self):
        r = run(str(self.log))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| Log | Model | Requests |", r.stdout)
        self.assertIn("rollout-test.jsonl", r.stdout)

    @unittest.skipUnless(PASS2.exists(), "PR #29 pass 2's log is only on the implementer's machine")
    def test_reproduces_pr29_pass2(self):
        row = json.loads(run("--json", str(PASS2)).stdout)[0]
        self.assertEqual((row["requests"], row["total"], row["uncached_input"]), (18, 1_351_359, 73_581))
        self.assertEqual(row["post_to_end_requests"], 6)


if __name__ == "__main__":
    unittest.main()
