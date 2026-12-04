# /// script
# requires-python = ">=3.12"
# ///
"""Measure what review sessions cost, from their Codex session logs.

    uv run scripts/review_cost.py <log.jsonl> [<log.jsonl> ...]
    uv run scripts/review_cost.py --find review-pr-29-pass2

Codex writes one JSON-lines log per session under ~/.codex/sessions. For each
log this prints, as a Markdown table (or JSON with --json):

- model requests, and the model and effort the session ran on;
- uncached input, cached input, output (with reasoning) and total tokens,
  summed over the requests, and whether the sums match the session's last
  cumulative count;
- the requests and share of tokens from the first verdict post to the end;
- quota points: the change in the displayed five-hour usage percentage from
  the first reading (taken after the first request) to the last, and an
  estimate from the token counts that includes the first request. One point is 1% of the
  five-hour allowance. The displayed change is the measure when nothing else
  used Codex at the same time; the estimate helps when something did.

The estimate's weights, in points per thousand tokens (uncached 0.084, cached
0.0071, output 0.92), were fitted on 2026-12-03 from two review sessions that
had a five-hour window to themselves (orca-baseline #34). Refit them if Codex
changes how it charges.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

WEIGHTS = {"uncached": 0.084, "cached": 0.0071, "output": 0.92}  # points per 1,000 tokens
POSTED_URL = re.compile(r"https://github\.com/[^\s\"'\\]+#(?:issuecomment|pullrequestreview)-\d+")
POSTED_LINE = re.compile(r"posted \S+ https://github\.com/[^\s\"'\\]+#(?:issuecomment|pullrequestreview)-\d+")
RUNNING = re.compile(r"Script running with cell ID (\d+)")  # it went on in the background; a wait returns it
WAIT_CELL = re.compile(r"\"cell_id\"\s*:\s*\"?(\d+)")


def may_post(command: str) -> bool:
    """Whether a command writes a verdict post: the delivery script delivering, `gh issue comment` or
    `gh pr review` on a number or URL, or a POST to a comments or reviews endpoint. Reading help
    doesn't count. Whether it actually posted is decided by its output."""
    if re.search(r"(?:--help|\s-h)(?:\s|$|[`'\"])", command):
        return False
    return bool(("deliver.py" in command and "--report" in command)
                or re.search(r"gh issue comment\s+[#\w/:.-]*\d", command)
                or re.search(r"gh pr review\s+[#\w/:.-]*\d", command)
                or (re.search(r"/(?:reviews|comments)\b", command)
                    and re.search(r"-X\s*POST|--method\s+POST|event=", command)))


def output_text(output) -> str:
    if isinstance(output, list):
        output = "\n".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in output)
    return str(output).replace("\\r\\n", "\n").replace("\\n", "\n")


def confirms_post(command: str, output: str) -> bool:
    """Whether a command wrote a post, by its output: the delivery script's `posted` line, the URL
    gh prints for a new comment or review, or `gh pr review`'s silent success. A read that prints
    review URLs isn't a post."""
    if "deliver.py" in command and POSTED_LINE.search(output):
        return True
    if "gh issue comment" in command and POSTED_URL.search(output):
        return True
    if (re.search(r"/reviews\b", command) and re.search(r"-X\s*POST|--method\s+POST|event=", command)
            and POSTED_URL.search(output)):
        return True
    return bool(re.search(r"gh pr review\s", command)) and bool(re.search(r"exit_code\"?:\s*0\b", output))


def analyse(path: Path) -> dict:
    reqs: list[dict] = []
    first_post = None
    calls: dict[str, tuple[int, str]] = {}  # call id -> (the request that made the call, the command)
    cells: dict[str, tuple[int, str]] = {}  # background cell id -> the call that started it
    waits: dict[str, str] = {}  # call id of a wait -> the cell it waits for
    last_total = None
    readings: list[tuple[float, object]] = []
    model = effort = cwd = None
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = rec.get("type")
        p = rec.get("payload") or {}
        if kind == "session_meta":
            cwd = p.get("cwd")
        elif kind == "turn_context":
            model, effort = p.get("model", model), p.get("effort", effort)
        elif kind == "response_item" and p.get("type") in ("custom_tool_call", "function_call"):
            command = str(p.get("input") or p.get("arguments") or "")
            cid = p.get("call_id", "")
            if may_post(command):
                calls[cid] = (len(reqs), command)  # its request's usage record comes next
            elif p.get("name") == "wait" and WAIT_CELL.search(command):
                waits[cid] = WAIT_CELL.search(command).group(1)
        elif kind == "response_item" and p.get("type") in ("custom_tool_call_output", "function_call_output"):
            text = output_text(p.get("output"))
            cid = p.get("call_id", "")
            made = calls.get(cid)
            if cid in waits:
                made = cells.get(waits[cid])  # the result of a background call, matched by its cell
            started = RUNNING.search(text)
            if made and started:
                cells[started.group(1)] = made
            elif made and confirms_post(made[1], text):
                first_post = made[0] if first_post is None else min(first_post, made[0])
        elif kind == "token_usage_record":
            reqs.append(p["usage"])
        elif p.get("type") == "token_count" and p.get("info"):
            last_total = p["info"].get("total_token_usage")
            primary = (p.get("rate_limits") or {}).get("primary") or {}
            if primary.get("used_percent") is not None:
                readings.append((float(primary["used_percent"]), primary.get("resets_at")))

    def total(key: str) -> int:
        return sum(u.get(key, 0) for u in reqs)

    inp, cached, out = total("input_tokens"), total("cached_input_tokens"), total("output_tokens")
    tokens = total("total_tokens")
    tail = reqs[first_post:] if first_post is not None else []
    tail_tokens = sum(u.get("total_tokens", 0) for u in tail)
    fitted = (WEIGHTS["uncached"] * (inp - cached) + WEIGHTS["cached"] * cached + WEIGHTS["output"] * out) / 1000
    resets = [r for _, r in readings if isinstance(r, (int, float))]
    window_changed = bool(resets) and max(resets) - min(resets) > 600  # the reset time jitters by seconds
    displayed = readings[-1][0] - readings[0][0] if readings and not window_changed else None
    return {
        "log": path.name,
        "workspace": Path(cwd).name if cwd else None,
        "model": model,
        "effort": effort,
        "requests": len(reqs),
        "uncached_input": inp - cached,
        "cached_input": cached,
        "output": out,
        "reasoning": total("reasoning_output_tokens"),
        "total": tokens,
        "post_to_end_requests": len(tail),
        "post_to_end_share": round(tail_tokens / tokens, 3) if tokens and tail else 0.0,
        "matches_last_token_count": bool(last_total) and last_total.get("input_tokens") == inp
        and last_total.get("cached_input_tokens") == cached and last_total.get("output_tokens") == out,
        "quota_first_reading": readings[0][0] if readings else None,
        "quota_last_reading": readings[-1][0] if readings else None,
        "quota_points_displayed": displayed,
        "quota_points_fitted": round(fitted, 3),
        "window_changed": window_changed,
    }


def find_logs(text: str) -> list[Path]:
    root = Path.home() / ".codex" / "sessions"
    hits = []
    for path in sorted(root.rglob("rollout-*.jsonl")):
        with path.open(encoding="utf-8") as f:
            head = f.readline()
        if text in head:
            hits.append(path)
    return hits


def table(rows: list[dict]) -> str:
    out = ["| Log | Model | Requests | Uncached | Cached | Output (reasoning) | Total | First post to end | "
           "Quota points (displayed) | Quota points (estimated) |",
           "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in rows:
        shown = "n/a" if r["quota_points_displayed"] is None else f"{r['quota_points_displayed']:g}"
        if r["window_changed"]:
            shown += " (window reset mid-session)"
        tail = f"{r['post_to_end_requests']} requests, {r['post_to_end_share']:.0%}" if r["post_to_end_requests"] else "none"
        model = f"{r['model'] or '?'} {r['effort'] or ''}".strip()
        out.append(f"| {r['log']} | {model} | {r['requests']} | {r['uncached_input']:,} | {r['cached_input']:,} | "
                   f"{r['output']:,} ({r['reasoning']:,}) | {r['total']:,} | {tail} | {shown} | "
                   f"{r['quota_points_fitted']:.1f} |")
    return "\n".join(out)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("logs", nargs="*", type=Path, help="session log files")
    p.add_argument("--find", help="also measure every session whose first line contains this text, such as a workspace name")
    p.add_argument("--json", action="store_true", help="print JSON instead of a Markdown table")
    a = p.parse_args()
    logs = list(a.logs) + (find_logs(a.find) if a.find else [])
    if not logs:
        print("error: name at least one log, or use --find", file=sys.stderr)
        return 2
    rows = [analyse(path) for path in logs]
    print(json.dumps(rows, indent=2) if a.json else table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
