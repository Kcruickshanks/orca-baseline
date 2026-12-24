# /// script
# requires-python = ">=3.12"
# ///
"""Post one review report to every pull request and issue named, in one command.

Each pull request gets a comment review pinned to its reviewed commit, which
every pull request needs (--commit, or <ref>@<commit> for one that differs).
Each issue gets a comment. The script prints one line per target:

- `posted <target> <url>`: the report is there.
- `failed <target>: <error>`: GitHub refused the post (an HTTP 4xx), or the
  first check couldn't run, so the report isn't there.
- `uncertain <target>: <error>`: the post hit a server error or a timeout
  and no copy was found yet, but it may still land; look at the target before
  running the script again.

It exits 1 if any target failed or is uncertain. It never reads back a post
that succeeded: the URL GitHub returns is the confirmation.

It never retries a post on its own, because a write that timed out can land
after any check. Instead it first checks each target for an existing copy of
this report (on a pull request, one pinned to the same commit) and skips the
target if one is there, so running it again doesn't post twice.

Example:

    uv run deliver.py --report review.md --commit <candidate> \\
      --pr owner/repo#29 --pr owner/other-repo#3@<its candidate>
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import FIX_FLAGGED, flagged, gh_command, label, parse_ref, repo_slug, run, utf8_output  # noqa: E402

UNKNOWN = object()  # a lookup that couldn't say either way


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


def existing_copy(endpoint: str, body: str, commit: str | None, timeout: float):
    """The URL of a post on this target with this exact report, None if there's none, or UNKNOWN."""
    try:
        out = run([*gh_command(), "api", "--paginate", endpoint, "--jq", ".[] | {html_url, body, commit_id}"],
                  timeout=timeout)
    except subprocess.TimeoutExpired:
        return UNKNOWN
    if out.returncode != 0:
        return UNKNOWN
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


def deliver(name: str, endpoint: str, post: list[str], body: str, commit: str | None, timeout: float) -> bool:
    found = existing_copy(endpoint, body, commit, timeout)
    if found is UNKNOWN:
        print(f"failed {name}: couldn't check it for an earlier copy of this report, so nothing was posted")
        return False
    if found:
        print(f"posted {name} {found} (already there)")
        return True
    ok, result = attempt(post, timeout)
    if ok:
        print(f"posted {name} {result}")
        return True
    # The post failed. Only a client error (HTTP 4xx) shows GitHub refused it. After a server error or a
    # timeout the write may still land, even after a check finds nothing, so the script never retries.
    found = existing_copy(endpoint, body, commit, timeout)
    if found and found is not UNKNOWN:
        print(f"posted {name} {found} (found after: {result})")
        return True
    if found is not UNKNOWN and re.search(r"\bHTTP 4\d\d\b", result):
        print(f"failed {name}: {result}")
        return False
    print(f"uncertain {name}: the post may still land ({result}); look at {name} before running this again")
    return False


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
    if problem := flagged(body, a.report.name):
        print(f"error: orca-baseline's check found {problem}, which must not reach GitHub, so nothing was posted; "
              f"{FIX_FLAGGED}", file=sys.stderr)
        return 2
    prs = [(r.rpartition("@")[0], r.rpartition("@")[2]) if "@" in r else (r, a.commit) for r in a.pr]
    unpinned = [r for r, commit in prs if not commit]
    if unpinned:
        print(f"error: every --pr needs its reviewed commit, from --commit or <ref>@<commit>; missing for "
              f"{', '.join(unpinned)}. Nothing was posted.", file=sys.stderr)
        return 2
    refs = [r for r, _ in prs] + a.issue
    slug = repo_slug(a.repo.resolve()) if any(r.strip().lstrip("#").isdigit() for r in refs) else None
    targets = [("pr", parse_ref(r, slug), commit) for r, commit in prs]
    targets += [("issue", parse_ref(r, slug), None) for r in a.issue]
    if not targets:
        print("error: name at least one --pr or --issue", file=sys.stderr)
        return 2

    ok = True
    for kind, (owner, repo, number), commit in targets:
        if kind == "pr":
            endpoint = f"repos/{owner}/{repo}/pulls/{number}/reviews"
            extra = ["-f", "event=COMMENT", "-f", f"commit_id={commit}"]
        else:
            endpoint = f"repos/{owner}/{repo}/issues/{number}/comments"
            extra = []
        post = ["api", endpoint, "-X", "POST", *extra, "-F", f"body=@{a.report.resolve()}", "--jq", ".html_url"]
        ok &= deliver(label(owner, repo, number), endpoint, post, body, commit, a.timeout)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
