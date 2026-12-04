# /// script
# requires-python = ">=3.12"
# ///
"""Post one review report to every pull request and issue named, in one command.

Each pull request gets a comment review pinned to the reviewed commit; each
issue gets a comment. The script prints one line per target: `posted <target>
<url>`, or `failed <target>: <error>`. It exits 1 if any target failed. It
never reads back a post that succeeded: the exit status and the URL that
GitHub returns are the confirmation.

A post can fail after it has landed, as when the connection drops before the
reply arrives. So before retrying a failed target once, the script lists that
target's reviews or comments and looks for this report. If it's there, the
target counts as posted, and nothing is posted twice.

Example:

    uv run deliver.py --report review.md --commit <candidate> \\
      --pr owner/repo#29 --pr owner/other-repo#3@<its candidate>
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import gh_command, label, parse_ref, repo_slug, run, utf8_output  # noqa: E402


def normalise(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def attempt(args: list[str], timeout: float) -> tuple[bool, str]:
    try:
        out = run([*gh_command(), *args], timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"no reply within {timeout:g} seconds"
    if out.returncode == 0 and out.stdout.strip():
        return True, out.stdout.strip().splitlines()[-1]
    lines = [l for l in out.stderr.splitlines() if l.strip()] or [f"exit status {out.returncode}"]
    return False, lines[0].strip()


def already_posted(endpoint: str, body: str, commit: str | None, timeout: float) -> str | None:
    """The URL of a post on this target with this exact report, if one landed."""
    fields = "{html_url, body, commit_id}"
    try:
        out = run([*gh_command(), "api", "--paginate", endpoint, "--jq", f".[] | {fields}"], timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    if out.returncode != 0:
        return None
    want = normalise(body)
    for line in out.stdout.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if normalise(item.get("body") or "") != want:
            continue
        if commit and item.get("commit_id") and not item["commit_id"].startswith(commit):
            continue
        return item.get("html_url")
    return None


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--report", type=Path, required=True, help="the report file, written once")
    p.add_argument("--commit", help="the reviewed commit; pull request reviews are pinned to it")
    p.add_argument("--pr", action="append", default=[],
                   help="a pull request: owner/repo#N, N or its URL, with @<commit> when it differs from --commit (repeatable)")
    p.add_argument("--issue", action="append", default=[], help="an issue to comment on: owner/repo#N, N or its URL (repeatable)")
    p.add_argument("--repo", type=Path, default=Path("."), help="the checkout whose origin a bare N refers to")
    p.add_argument("--timeout", type=float, default=60, help="seconds to wait for each reply (default: 60)")
    a = p.parse_args()

    body = a.report.read_text(encoding="utf-8")
    if not body.strip():
        print(f"error: {a.report} is empty", file=sys.stderr)
        return 2
    prs = [(r.rpartition("@")[0], r.rpartition("@")[2]) if "@" in r else (r, a.commit) for r in a.pr]
    refs = [r for r, _ in prs] + a.issue
    slug = repo_slug(a.repo.resolve()) if any(r.strip().lstrip("#").isdigit() for r in refs) else None
    targets = [("pr", parse_ref(r, slug), commit) for r, commit in prs]
    targets += [("issue", parse_ref(r, slug), None) for r in a.issue]
    if not targets:
        print("error: name at least one --pr or --issue", file=sys.stderr)
        return 2

    failed = 0
    for kind, (owner, repo, number), commit in targets:
        name = label(owner, repo, number)
        if kind == "pr":
            endpoint = f"repos/{owner}/{repo}/pulls/{number}/reviews"
            extra = ["-f", "event=COMMENT"] + (["-f", f"commit_id={commit}"] if commit else [])
        else:
            endpoint = f"repos/{owner}/{repo}/issues/{number}/comments"
            extra = []
        post = ["api", endpoint, "-X", "POST", *extra, "-F", f"body=@{a.report.resolve()}", "--jq", ".html_url"]
        ok, result = attempt(post, a.timeout)
        if ok:
            print(f"posted {name} {result}")
            continue
        found = already_posted(endpoint, body, commit, a.timeout)
        if found:
            print(f"posted {name} {found} (found after: {result})")
            continue
        ok, retry = attempt(post, a.timeout)
        if ok:
            print(f"posted {name} {retry} (on retry, after: {result})")
        else:
            print(f"failed {name}: {retry}")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
