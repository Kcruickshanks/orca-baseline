# /// script
# requires-python = ">=3.12"
# ///
"""Gather a review's evidence into one packet, so the reviewer reads it in one request.

The packet holds, in order:

- the revisions and, on a re-review, whether the starting point holds: the
  previous candidate is in this clone and is an ancestor of the candidate,
  the base is an ancestor of both, and the base is the one the previous
  review had (--previous-base);
- the contract: the issue's body, which holds the acceptance criteria;
- the record: on pass 1, each pull request's body, comments and reviews (with
  each review's state) and the issue's comments; on a re-review, the previous
  verdict and everything posted or edited at or after it, using GitHub's edit
  times, with any earlier comment edited at an unknown time listed by link,
  and each earlier issue comment with a `Tier:` or `Blast radius:` line, whole;
  with --given-request, the review request you were given shows as a link once
  its comment is found to hold the same text, line endings aside;
- the diff, each hunk with its whole enclosing section or function
  (`git diff -W`). A re-review shows previous..candidate once its starting
  point holds, and base...candidate otherwise. Over the size cap, the packet
  shows an index of the hunks and the plain diff, which keeps every change,
  and saves the full diff to a file.

Run it once per repository the request names. It prints the packet and saves
a copy (--out). Records normally come from `gh`; --record-pr and --record-issue
read the same JSON (`gh pr view --json title,body,url,comments,reviews`,
`gh issue view --json title,body,url,comments`, optionally with each item's
`lastEditedAt`) from files instead.

Example, a re-review:

    uv run collect.py --repo . --base <base> --candidate <candidate> \\
      --previous <previous candidate> --previous-base <its base> \\
      --verdict <link to the previous verdict> --pr 29 --issue 28
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import comment_key, gh_command, label, parse_ref, repo_slug, run, text_digest, utf8_output  # noqa: E402

# Git's built-in diff drivers know where sections and functions start, which is
# what `git diff -W` needs. A repo's own .gitattributes still takes precedence.
ATTRIBUTES = "\n".join(
    f"*.{ext} diff={driver}"
    for driver, exts in {
        "markdown": "md markdown mdx",
        "python": "py pyi",
        "ruby": "rb",
        "golang": "go",
        "rust": "rs",
        "java": "java",
        "kotlin": "kt kts",
        "csharp": "cs",
        "cpp": "c h cc cpp cxx hh hpp hxx",
        "php": "php",
        "perl": "pl pm",
        "bash": "sh bash",
        "css": "css scss",
        "html": "html htm",
        "elixir": "ex exs",
        "tex": "tex",
    }.items()
    for ext in exts.split()
) + "\n"

LF = chr(10)  # saved files keep Unix line endings on every host
TIER_LINE = re.compile(r"^[\W_]*(?:Tier|Blast radius)[\W_]*:")  # `Tier: routine`, `**Blast radius:**`, `__Tier:__`
PR_FIELDS = "title,body,url,comments,reviews"
ISSUE_FIELDS = "title,body,url,comments"


def git(repo: Path, *args: str, check: bool = True) -> str:
    out = run(["git", "-C", str(repo), *args])
    if check and out.returncode != 0:
        raise SystemExit(f"error: git {' '.join(args)}: {out.stderr.strip()}")
    return out.stdout


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return run(["git", "-C", str(repo), "merge-base", "--is-ancestor", older, newer]).returncode == 0


def when(text: str | None) -> datetime | None:
    if not text:
        return None
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def review_db_id(node_id: str | None) -> int | None:
    """The numeric id in a review's node id, as in a `#pullrequestreview-<id>` link.

    Current GitHub node ids are a type prefix and base64url-encoded MessagePack:
    an array of integers whose last element is the database id.
    """
    if not node_id:
        return None
    if str(node_id).isdigit():
        return int(node_id)
    try:
        raw = base64.urlsafe_b64decode(node_id.split("_", 1)[1] + "===")
        if not 0x90 <= raw[0] <= 0x9F:
            return None
        values, i = [], 1
        for _ in range(raw[0] & 0x0F):
            b = raw[i]
            if b <= 0x7F:
                values.append(b)
                i += 1
            else:
                width = {0xCC: 1, 0xCD: 2, 0xCE: 4, 0xCF: 8}[b]
                values.append(int.from_bytes(raw[i + 1 : i + 1 + width], "big"))
                i += 1 + width
        return values[-1] if values else None
    except (IndexError, KeyError, ValueError):
        return None


class Records:
    """Pull request and issue records, from files where given and otherwise from gh."""

    def __init__(self, files: dict[str, Path]):
        self.files = files

    def load(self, owner: str, repo: str, number: int, kind: str) -> dict:
        key = label(owner, repo, number)
        if key in self.files:
            return json.loads(self.files[key].read_text(encoding="utf-8"))
        sub, fields = ("pr", PR_FIELDS) if kind == "pr" else ("issue", ISSUE_FIELDS)
        out = run([*gh_command(), sub, "view", str(number), "--repo", f"{owner}/{repo}", "--json", fields])
        if out.returncode != 0:
            raise SystemExit(f"error: gh {sub} view {key}: {out.stderr.strip()}")
        data = json.loads(out.stdout)
        data["lastEditedAt"] = self.last_edited(owner, repo, number)
        # gh's views don't say when a comment or review was edited, so ask GraphQL for each one's edit time.
        attach_edit_times(data, self.edit_times(owner, repo, number, kind), owner, repo, number)
        return data

    @staticmethod
    def edit_times(owner: str, repo: str, number: int, kind: str) -> dict[str, str]:
        node = "pullRequest" if kind == "pr" else "issue"
        times: dict[str, str] = {}
        for conn in ("comments", "reviews") if kind == "pr" else ("comments",):
            query = (f"query($o:String!,$r:String!,$n:Int!,$endCursor:String){{repository(owner:$o,name:$r)"
                     f"{{{node}(number:$n){{{conn}(first:100,after:$endCursor){{nodes{{url lastEditedAt}}"
                     f"pageInfo{{hasNextPage endCursor}}}}}}}}}}")
            out = run([*gh_command(), "api", "graphql", "--paginate", "-f", f"query={query}", "-F", f"o={owner}",
                       "-F", f"r={repo}", "-F", f"n={number}", "--jq",
                       f".data.repository.{node}.{conn}.nodes[] | select(.lastEditedAt != null) "
                       "| [.url, .lastEditedAt] | @tsv"])
            if out.returncode != 0:
                raise SystemExit(f"error: reading edit times for {label(owner, repo, number)}: {out.stderr.strip()}")
            for line in out.stdout.splitlines():
                url, _, stamp = line.partition("\t")
                times[url] = stamp
        return times

    @staticmethod
    def last_edited(owner: str, repo: str, number: int) -> str | None:
        query = (
            "query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){issueOrPullRequest(number:$n)"
            "{... on PullRequest{lastEditedAt} ... on Issue{lastEditedAt}}}}"
        )
        out = run([*gh_command(), "api", "graphql", "-f", f"query={query}", "-F", f"o={owner}", "-F", f"r={repo}",
                   "-F", f"n={number}", "--jq", ".data.repository.issueOrPullRequest.lastEditedAt"])
        text = out.stdout.strip()
        return text if out.returncode == 0 and text and text != "null" else None


def attach_edit_times(record: dict, times: dict[str, str], owner: str, repo: str, number: int) -> None:
    """Give each comment and review its edit time, matching URLs without regard to case, since GitHub
    treats `CLI/cli` and `cli/cli` as the same repository."""
    lowered = {url.lower(): stamp for url, stamp in times.items()}
    for c in record.get("comments") or []:
        c["lastEditedAt"] = lowered.get(c.get("url", "").lower())
    for r in record.get("reviews") or []:
        r["lastEditedAt"] = lowered.get(review_url(r, owner, repo, number).lower())


def review_url(r: dict, owner: str, repo: str, number: int) -> str:
    if r.get("url"):
        return r["url"]
    db = review_db_id(r.get("id"))
    return f"https://github.com/{owner}/{repo}/pull/{number}#pullrequestreview-{db}" if db else ""


def entries(record: dict, owner: str, repo: str, number: int) -> list[dict]:
    """Comments and reviews as one list, oldest first."""
    items = []
    for c in record.get("comments") or []:
        items.append({"kind": "comment", "author": (c.get("author") or {}).get("login", "?"), "time": c.get("createdAt"),
                      "url": c.get("url", ""), "body": c.get("body", ""), "edited": bool(c.get("includesCreatedEdit")),
                      "edited_at": c.get("lastEditedAt")})
    for r in record.get("reviews") or []:
        commit = (r.get("commit") or {}).get("oid", "")
        items.append({"kind": "review", "author": (r.get("author") or {}).get("login", "?"), "time": r.get("submittedAt"),
                      "url": review_url(r, owner, repo, number), "body": r.get("body", ""),
                      "edited": bool(r.get("includesCreatedEdit")), "edited_at": r.get("lastEditedAt"),
                      "commit": commit, "state": r.get("state", "")})
    return sorted(items, key=lambda e: e["time"] or "")


def heading(e: dict, note: str = "") -> str:
    what = f"Review ({e['state']})" if e["kind"] == "review" and e.get("state") else \
        "Review" if e["kind"] == "review" else "Comment"
    at = f" on {e['commit'][:7]}" if e.get("commit") else ""
    return f"--- {what} by {e['author']}, {e['time']}{at}{note}\n{e['url']}\n"


def shown(e: dict, given: list[str] | None, note: str = "") -> str:
    """One comment or review for the packet, whole unless it's the request the reviewer was given, word for word.

    `given` is that request's link and digest. Both must match: a comment edited since, or the same text elsewhere, stays.
    """
    body = e["body"].strip()
    if given and comment_key(given[0]) and comment_key(e["url"]) == comment_key(given[0]):
        if text_digest(e["body"]) == given[1].lower():
            body = "(The review request you were given, word for word, so it isn't repeated here.)"
        else:
            note += ", doesn't match the request you were given, so shown whole"
    return heading(e, note) + body + "\n"


def find_verdict(link: str, all_entries: list[dict]) -> dict | None:
    m = re.search(r"#(pullrequestreview|issuecomment)-(\d+)", link)
    if not m:
        raise SystemExit(f"error: {link!r} isn't a link to a review or comment; pass --since <time> instead")
    suffix = f"#{m.group(1)}-{m.group(2)}"
    return next((e for e in all_entries if e["url"].endswith(suffix)), None)


def diff_section(repo: Path, rng: str, out: Path, cap: int) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".gitattributes", delete=False, encoding="utf-8") as f:
        f.write(ATTRIBUTES)
        attributes = f.name
    base = ["-c", f"core.attributesFile={attributes}", "-c", "core.quotepath=false", "diff", "--no-color", "--no-ext-diff"]
    try:
        stat = git(repo, *base, "--stat=200", rng)
        whole = git(repo, *base, "-W", rng)
        if whole.count("\n") <= cap:
            return f"{stat}\n```diff\n{whole}```\n"
        full = Path(f"{out}.diff")
        full.write_text(whole, encoding="utf-8", newline=LF)
        index, current = [], ""
        for line in whole.splitlines():
            if line.startswith("diff --git "):
                current = line.split(" b/", 1)[-1]
            elif line.startswith("@@"):
                index.append(f"- {current}: {line}")
        plain = git(repo, *base, "-U3", rng)
        return "".join([
            stat,
            f"The diff with whole sections and functions is {whole.count(chr(10))} lines, over the {cap}-line cap. "
            f"It's saved in full at {full}; read the sections you need from it. Hunks, with the section or function "
            "each sits in:\n",
            "\n".join(index) + "\n",
            # Every changed line stays in the packet, whatever the size.
            f"\nThe plain diff (three lines of context), with every change:\n\n```diff\n{plain}```\n",
        ])
    finally:
        Path(attributes).unlink(missing_ok=True)


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", type=Path, default=Path("."), help="the local checkout (default: here)")
    p.add_argument("--base", required=True, help="the base revision the request names")
    p.add_argument("--candidate", required=True, help="the candidate revision")
    p.add_argument("--previous", help="re-reviews: the previous reviewed candidate")
    p.add_argument("--previous-base", help="re-reviews: the base of the request the previous verdict answered")
    p.add_argument("--verdict", help="re-reviews: the link to the previous verdict")
    p.add_argument("--since", help="re-reviews: the previous verdict's time, in place of --verdict")
    p.add_argument("--pr", action="append", default=[], help="a pull request: N, owner/repo#N or its URL (repeatable)")
    p.add_argument("--issue", help="the issue that holds the acceptance criteria")
    p.add_argument("--given-request", nargs=2, metavar=("LINK", "SHA256"),
                   help="the review request you were given, as its Collector option line gives it")
    p.add_argument("--record-pr", action="append", default=[], metavar="REF=FILE", help="read that PR's record from a file")
    p.add_argument("--record-issue", action="append", default=[], metavar="REF=FILE", help="read that issue's record from a file")
    p.add_argument("--out", type=Path, help="where to save the packet (default: a file in the temp folder)")
    p.add_argument("--max-diff-lines", type=int, default=1500, help="the size cap for the diff (default: 1500 lines)")
    a = p.parse_args()

    repo = a.repo.resolve()
    slug = repo_slug(repo)
    cand = git(repo, "rev-parse", "--verify", f"{a.candidate}^{{commit}}").strip()
    base = git(repo, "rev-parse", "--verify", f"{a.base}^{{commit}}").strip()
    rereview = bool(a.previous)

    def resolve(rev: str | None) -> str | None:
        if not rev:
            return None
        found = run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"])
        return found.stdout.strip() if found.returncode == 0 else None

    prev, prev_base = resolve(a.previous), resolve(a.previous_base)
    out = a.out or Path(tempfile.gettempdir()) / f"review-packet-{cand[:7]}.md"
    files: dict[str, Path] = {}
    for spec in a.record_pr + a.record_issue:
        ref, _, path = spec.partition("=")
        files[label(*parse_ref(ref, slug))] = Path(path)
    records = Records(files)
    prs = [parse_ref(r, slug) for r in a.pr]
    issue = parse_ref(a.issue, slug) if a.issue else None

    lines = [f"# Review packet: {'Re-review' if rereview else 'Pass 1'}{f' ({slug})' if slug else ''}\n",
             f"Base {base[:7]} · Candidate {cand[:7]}" + (f" · Previous {(prev or a.previous)[:7]}" if rereview else "")
             + "\n"]

    rng = f"{base}...{cand}"
    if rereview:
        problems = []
        if not prev:
            problems.append(f"previous {a.previous[:12]} isn't in this clone (fetch it, or it was force-pushed away)")
        else:
            if not is_ancestor(repo, prev, cand):
                problems.append(f"previous {prev[:7]} is not an ancestor of candidate {cand[:7]}")
            if not (is_ancestor(repo, base, prev) and is_ancestor(repo, base, cand)):
                problems.append(f"base {base[:7]} is not an ancestor of both the previous candidate and the candidate")
        if not a.previous_base:
            problems.append("the previous review's base wasn't given (--previous-base), so the base can't be "
                            "confirmed unchanged")
        elif not prev_base:
            problems.append(f"the previous base {a.previous_base[:12]} isn't in this clone")
        elif prev_base != base:
            problems.append(f"the base changed from {prev_base[:7]} to {base[:7]} since the previous review")
        lines.append("=== Starting point ===\n")
        if problems:
            lines.append("Starting point not confirmed: " + "; ".join(problems) + ". The diff below is the full "
                         f"{base[:7]}...{cand[:7]}; review it as the skill's fallback describes.\n")
        elif prev == cand:
            rng = f"{prev}..{cand}"
            lines.append(f"Starting point confirmed: the candidate {cand[:7]} is unchanged since the previous review, "
                         "so the delta is empty.\n")
        else:
            rng = f"{prev}..{cand}"
            lines.append(f"Starting point confirmed: {prev[:7]} is an ancestor of {cand[:7]}, and base {base[:7]} "
                         f"is the previous review's base and an ancestor of both. The diff below is the delta "
                         f"{prev[:7]}..{cand[:7]}.\n")

    since = None
    pr_data = [(ref, records.load(*ref, "pr")) for ref in prs]
    issue_data = records.load(*issue, "issue") if issue else None
    all_entries = [e for ref, d in pr_data for e in entries(d, *ref)]
    if issue_data:
        all_entries += entries(issue_data, *issue)
    verdict = None
    if rereview and (prs or issue):
        if a.since:
            since = when(a.since)
        elif a.verdict:
            verdict = find_verdict(a.verdict, all_entries)
            home = re.match(r"https?://github\.com/([^/]+)/([^/]+)/pull/(\d+)", a.verdict)
            if not verdict and home:
                # The verdict sits on a companion pull request: load that record just to find it.
                ref = (home.group(1), home.group(2), int(home.group(3)))
                if ref not in prs:
                    verdict = find_verdict(a.verdict, entries(records.load(*ref, "pr"), *ref))
            if not verdict:
                print(f"error: the previous verdict {a.verdict} isn't in the record of "
                      f"{', '.join(label(*r) for r in prs + ([issue] if issue else []))}; "
                      "pass --since <its time> instead", file=sys.stderr)
                return 2
            since = when(verdict["time"])
        else:
            print("error: a re-review needs --verdict <link> or --since <time> to read the record since the "
                  "previous verdict", file=sys.stderr)
            return 2

    if issue_data:
        lines.append(f"=== Contract: {issue_data.get('title', '')} ({label(*issue)}) ===\n")
        lines.append((issue_data.get("body") or "").strip() + "\n")

    if not prs and not issue:
        lines.append("=== Record ===\n\nThe request has no pull request or issue named; use its acceptance criteria.\n")
    elif since is None:
        lines.append("=== Record: everything ===\n")
        for ref, d in pr_data:
            lines.append(f"--- Pull request {label(*ref)}: {d.get('title', '')}\n")
            lines.append((d.get("body") or "").strip() + "\n")
            for e in entries(d, *ref):
                lines.append(shown(e, a.given_request))
        if issue_data:
            lines.append(f"--- Issue {label(*issue)} comments\n")
            for e in entries(issue_data, *issue):
                lines.append(shown(e, a.given_request))
    else:
        stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(f"=== Record since the previous verdict ({stamp}) ===\n")
        if verdict:
            lines.append("--- The previous verdict\n" + heading(verdict) + verdict["body"].strip() + "\n")
        for ref, d in pr_data:
            edited = when(d.get("lastEditedAt"))
            if edited and edited < since:
                lines.append(f"--- Pull request {label(*ref)}: body unchanged since the verdict (not shown)\n")
            else:
                why = "edited at or after the verdict" if edited else "its last edit time isn't known"
                lines.append(f"--- Pull request {label(*ref)} body ({why})\n" + (d.get("body") or "").strip() + "\n")
        later, flagged = [], []
        for e in all_entries:
            t, edited_at = when(e["time"]), when(e.get("edited_at"))
            if verdict and ((e["url"] and e["url"] == verdict["url"]) or e["body"].strip() == verdict["body"].strip()):
                continue  # the verdict itself, or its copy on a companion pull request
            if t and t >= since:
                later.append((e, ""))
            elif edited_at and edited_at >= since:
                later.append((e, ", edited after the verdict"))
            elif e["edited"] and not edited_at:
                flagged.append(e)
        lines.append("--- Posted or edited after the verdict\n" if later else "--- Posted or edited after the verdict: nothing\n")
        for e, note in later:
            lines.append(shown(e, a.given_request, note))
        # An issue's tier and blast radius are its latest Tier: and Blast radius: lines, which may sit in a
        # comment from before the verdict, so every pass gets each such comment whole: its context tells a
        # decision from a quoted example.
        printed = {e["url"] for e, _ in later}
        setting = [e for e in (entries(issue_data, *issue) if issue_data else [])
                   if e["url"] not in printed and any(TIER_LINE.match(line) for line in e["body"].splitlines())]
        if setting:
            lines.append("--- Earlier issue comments that set a tier or blast radius (the latest decision applies)\n")
            for e in setting:
                lines.append(heading(e) + e["body"].strip() + "\n")
        if flagged:
            lines.append("--- Earlier comments edited at an unknown time (read one if it matters)\n")
            for e in flagged:
                first = (e["body"].strip().splitlines() or [""])[0][:100]
                lines.append(f"- {e['url']} ({e['author']}, {e['time']}): {first}\n")

    lines.append("=== Diff ===\n")
    lines.append(diff_section(repo, rng, out, a.max_diff_lines))
    packet = "\n".join(lines)
    out.write_text(packet, encoding="utf-8", newline=LF)
    sys.stdout.write(packet)
    sys.stdout.write(f"\n(Packet saved at {out}.)\n" if a.out is None else "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
