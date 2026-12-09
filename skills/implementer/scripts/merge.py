# /// script
# requires-python = ">=3.12"
# ///
"""Merge a pull request only when its review, its tier and its checks clear the head.

    uv run merge.py --pr <owner>/<repo>#<N> --contract <owner>/<repo>#<issue>
      [--accepted <commit> --decision <link> --reason <text>] [--dry-run | --checks-only]

It counts only reviews and comments by the account gh is logged in as. In order:

1. If the pull request is already merged, it prints `merged <merge commit>`
   and exits 0, so a resumed merge is safe. It refuses one closed without a merge.
2. It finds the latest verdict on the pull request: a review with a `Verdict:`
   line. It refuses unless the verdict has a `Reviewed: <owner>/<repo>#<N> at
   <commit>` line naming the head, is pinned to that commit, and has `Request:`
   and `Tier:` lines, and unless the review request that `Request:` links names
   this contract, that commit as this pull request's candidate, and the
   verdict's tier.
3. It clears the commit if the verdict is APPROVE at a tier not below the
   contract issue's current one: the issue's latest `Tier:` line, or standard.
   With `--contract none` the current tier is standard.
4. Otherwise it clears the commit only if the owner accepted it at the pass
   limit: `--accepted <commit> --decision <link> --reason <text>`, where the
   link is the pass-limit report the implementer posted, with a `Commit:` line
   naming this pull request, that commit and the current tier, posted after the
   tier's latest change. It posts the acceptance on the pull request once.
5. It refuses unless the required checks succeeded on the head, in the latest
   pull-request run of each workflow and in that run's latest attempt. It reads
   the one `Required checks:` line in AGENTS.md on the base branch: check names
   in backticks, separated by commas, or `none`, which passes with a warning.
   With no line, every check on the head must have succeeded or been skipped,
   and a head with no checks is refused. A line it can't read exits 3.
6. It merges with `--match-head-commit <commit>` and confirms the merge.

`--checks-only` runs only step 5, on the head. `--dry-run` runs every step,
but posts nothing and merges nothing.

Exit codes: 0 merged (with --dry-run, it would merge; with --checks-only, the
checks passed); 1 refused, with the reason and the next step on the last two
lines; 2 a usage error; 3 outcome unknown: check the pull request, then run
this again. Setting REVIEWER_GH replaces the gh command, which the tests use
for a fake.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "reviewer" / "scripts"))
from common import gh_command, label, parse_ref, run, utf8_output  # noqa: E402

TIMEOUT = 60
MERGE_TIMEOUT = 120
RANK = {"routine": 0, "standard": 1}
ASK = "ask the owner"

TIER_VALUE = r"[*_ \t]*`?(routine|standard)\b"
# A verdict's own lines: flush left, maybe bold or after a byte-order mark, never a list item.
VERDICT_LINE = re.compile(r"^﻿?[*_]*Verdict[*_]*[ \t]*:[*_ \t]*(.*)$", re.IGNORECASE)
REVIEWED_LINE = re.compile(
    r"^﻿?[*_]*Reviewed[*_]*[ \t]*:[*_ \t]*([\w.-]+)/([\w.-]+)#(\d+)[ \t]+at[ \t]+`?([0-9a-fA-F]{7,40})\b",
    re.IGNORECASE,
)
REQUEST_LINE = re.compile(r"^﻿?[*_]*Request[*_]*[ \t]*:(.*)$", re.IGNORECASE)
VERDICT_TIER = re.compile(r"^﻿?[*_]*Tier[*_]*[ \t]*:" + TIER_VALUE, re.IGNORECASE)
# A review request's fields: flush left, maybe a list item. Indented lines are notes inside a field.
REQUEST_FIELD = r"^(?:[-*+][ \t]+)?[*_]*{}[*_]*[ \t]*:[*_ \t]*"
REQUEST_TIER = re.compile(REQUEST_FIELD.format("Tier") + r"`?(routine|standard)\b", re.IGNORECASE)
REQUEST_CONTRACT = re.compile(REQUEST_FIELD.format("Contract") + r"(.*)$", re.IGNORECASE)
REQUEST_CHANGE = re.compile(REQUEST_FIELD.format("Change") + r"(.*)$", re.IGNORECASE)
CANDIDATE = re.compile(r"(?<![Pp]revious )\bCandidate[*_]*[ \t]*:[*_ \t]*`?([0-9a-fA-F]{40})\b")
# An issue's tier lines: any line that starts with `Tier:`, quoted or in a list, as the skills define.
# A verdict or review request copied onto the issue names the tier its review was launched for, so it doesn't count.
ISSUE_TIER = re.compile(r"^[\W_]*Tier[*_ \t]*:" + TIER_VALUE, re.IGNORECASE)
REQUEST_HEADING = re.compile(r"^[ \t]*#+[ \t]*Review request\b", re.IGNORECASE)
# The pass-limit report's line for each pull request: `Commit: <owner>/<repo>#<N> at <commit>, <tier> tier`.
COMMIT_LINE = re.compile(
    r"^[\W_]*Commit[*_]*[ \t]*:[*_ \t]*([\w.-]+)/([\w.-]+)#(\d+)[ \t]+at[ \t]+`?([0-9a-fA-F]{7,40})`?"
    r"[ \t,;(]*(?:at[ \t]+the[ \t]+)?(routine|standard)[ \t]+tier\b",
    re.IGNORECASE,
)
COMMENT_LINK = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/(?:pull|issues)/(\d+)#issuecomment-(\d+)")
PR_REF = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)|\b([\w.-]+)/([\w.-]+)#(\d+)")
REQUIRED_LINE = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?[*_]*Required checks[*_]*[ \t]*:(.*)$", re.IGNORECASE)
FINDINGS_START = re.compile(r"^\W*Blocking findings\W*", re.IGNORECASE)
# Any other field of the verdict format ends the blocking findings, in whatever order the reviewer wrote them.
FINDINGS_END = re.compile(
    r"^\W*(Verdict|Reviewed|Request|Tier|Summary|Host|Checked|Non-blocking suggestions|Outside the supported setup"
    r"|Checks still needed|New issues for the owner)\b",
    re.IGNORECASE,
)
FINDING_ID = re.compile(r"^[\s\d.)*_-]*(F\d+)\b")


class Refused(Exception):
    def __init__(self, reason: str, next_step: str = ASK):
        super().__init__(reason)
        self.reason, self.next_step = reason, next_step


class Unknown(Exception):
    pass


Key = tuple[str, str, int]  # (owner, repo, number), spelled as written; norm() compares them without case


def key(owner: str, repo: str, number: int | str) -> Key:
    return owner, repo, int(number)


def norm(k: Key | None) -> Key | None:
    return None if k is None else (k[0].lower(), k[1].lower(), k[2])


def show(k: Key | None) -> str:
    return "none" if k is None else f"{k[0]}/{k[1]}#{k[2]}"


# --- gh ---------------------------------------------------------------------------------------


def gh(*args: str, timeout: float = TIMEOUT) -> subprocess.CompletedProcess:
    try:
        return run([*gh_command(), *args], timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Unknown(f"gh {' '.join(args[:2])} gave no reply within {timeout:g} seconds") from None


def first_error(out: subprocess.CompletedProcess) -> str:
    lines = [line.strip() for line in out.stderr.splitlines() if line.strip()]
    return lines[0] if lines else f"exit status {out.returncode}"


def api(endpoint: str, what: str) -> dict | None:
    """One object from the REST API, or None if GitHub says it doesn't exist."""
    out = gh("api", endpoint)
    if out.returncode != 0:
        if re.search(r"\bHTTP 404\b", out.stderr):
            return None
        raise Unknown(f"couldn't read {what}: {first_error(out)}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        raise Unknown(f"couldn't read {what}: gh's reply isn't JSON") from None


def api_list(endpoint: str, jq: str, what: str) -> list[dict]:
    """Every item of a listing, across its pages: gh prints each one as a line of JSON."""
    out = gh("api", "--paginate", endpoint, "--jq", jq)
    if out.returncode != 0:
        raise Unknown(f"couldn't read {what}: {first_error(out)}")
    items = []
    for line in out.stdout.splitlines():
        if line.strip():
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                raise Unknown(f"couldn't read {what}: gh's reply isn't JSON") from None
    return items


def whoami() -> str:
    out = gh("api", "user", "--jq", ".login")
    login = out.stdout.strip()
    if out.returncode != 0 or not login:
        raise Unknown(f"couldn't tell which account gh is logged in as: {first_error(out)}")
    return login


def pr_view(owner: str, repo: str, number: int) -> dict:
    out = gh("pr", "view", str(number), "--repo", f"{owner}/{repo}", "--json",
             "state,headRefOid,baseRefName,mergeCommit,url")
    if out.returncode != 0:
        raise Unknown(f"couldn't read {label(owner, repo, number)}: {first_error(out)}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        raise Unknown(f"couldn't read {label(owner, repo, number)}: gh's reply isn't JSON") from None


def author(item: dict) -> str:
    return ((item.get("user") or {}).get("login") or "").lower()


def comment(link: str, what: str, login: str) -> tuple[dict, tuple[str, str]]:
    """The issue or pull request comment a link points to, if the logged-in account wrote it."""
    m = COMMENT_LINK.search(link)
    if not m:
        raise Refused(f"{what} isn't a link to a comment: {link.strip() or '(empty)'}")
    owner, repo, _, comment_id = m.groups()
    found = api(f"repos/{owner}/{repo}/issues/comments/{comment_id}", what)
    if found is None:
        raise Refused(f"{what}, {m.group(0)}, doesn't exist")
    if author(found) != login.lower():
        raise Refused(f"{what}, {m.group(0)}, was posted by {author(found) or 'an unknown account'}, not {login}")
    return found, (owner, repo)


# --- the verdict and its review request -------------------------------------------------------


@dataclass
class Verdict:
    url: str
    commit_id: str
    outcome: str | None = None
    reviewed: dict[Key, set[str]] = field(default_factory=dict)
    request: str | None = None
    tier: str | None = None
    findings: list[str] = field(default_factory=list)


def read_verdict(review: dict) -> Verdict:
    v = Verdict(url=review.get("html_url") or "the latest verdict", commit_id=(review.get("commit_id") or "").lower())
    inside = False
    for line in (review.get("body") or "").splitlines():
        if (m := VERDICT_LINE.match(line)) and v.outcome is None:
            value = re.sub(r"[*_`]", "", m.group(1)).strip().upper()
            v.outcome = next((o for o in ("APPROVE", "CHANGES REQUESTED") if value.startswith(o)), value or "(empty)")
        elif m := REVIEWED_LINE.match(line):
            v.reviewed.setdefault(norm(key(*m.group(1, 2, 3))), set()).add(m.group(4).lower())
        elif (m := REQUEST_LINE.match(line)) and v.request is None:
            v.request = m.group(1).strip()
        elif (m := VERDICT_TIER.match(line)) and v.tier is None:
            v.tier = m.group(1).lower()
        if m := FINDINGS_START.match(line):
            inside, line = True, line[m.end():]
        elif inside and FINDINGS_END.match(line):
            inside = False
        if inside and (m := FINDING_ID.match(line)) and m.group(1) not in v.findings:
            v.findings.append(m.group(1))
    return v


def latest_verdict(reviews: list[dict], login: str) -> dict | None:
    mine = [r for r in reviews if author(r) == login.lower() and r.get("submitted_at")
            and any(VERDICT_LINE.match(line) for line in (r.get("body") or "").splitlines())]
    mine.sort(key=lambda r: r["submitted_at"])
    return mine[-1] if mine else None


def refs(line: str) -> set[Key]:
    found = set()
    for m in PR_REF.finditer(line):
        found.add(norm(key(*m.group(1, 2, 3)) if m.group(1) else key(*m.group(4, 5, 6))))
    return found


def request_contract(body: str, home: tuple[str, str]) -> Key | None | str:
    """The issue the request's Contract field starts with, None for no issue, or "missing"."""
    for line in body.splitlines():
        if m := REQUEST_CONTRACT.match(line):
            value = m.group(1).strip().lstrip("<[`").strip()
            if found := re.match(r"https?://github\.com/([^/\s]+)/([^/\s]+)/issues/(\d+)\b", value):
                return key(*found.groups())
            if found := re.match(r"([\w.-]+)/([\w.-]+)#(\d+)\b", value):
                return key(*found.groups())
            if found := re.match(r"#(\d+)\b", value):
                return key(*home, found.group(1))
            return None
    return "missing"


def request_candidate(body: str, pr: Key) -> str | None:
    """The full commit the request names as this pull request's candidate, or None.

    With several pull requests, each one's line links it and gives its Candidate.
    With one, the Change field links it and the Base line gives the Candidate.
    """
    candidates, change = [], None
    for line in body.splitlines():
        if change is None and (m := REQUEST_CHANGE.match(line)):
            change = refs(m.group(1))
        if m := CANDIDATE.search(line):
            candidates.append((m.group(1).lower(), refs(line)))
    mine = {sha for sha, named in candidates if norm(pr) in named}
    if mine:
        return mine.pop() if len(mine) == 1 else None
    bare = [sha for sha, named in candidates if not named]
    return bare[0] if len(bare) == 1 and change == {norm(pr)} else None


def request_tier(body: str) -> str | None:
    for line in body.splitlines():
        if m := REQUEST_TIER.match(line):
            return m.group(1).lower()
    return None


def check_verdict(pr: Key, head: str, contract: Key | None, login: str) -> Verdict:
    owner, repo, number = pr
    reviews = api_list(f"repos/{owner}/{repo}/pulls/{number}/reviews?per_page=100", ".[]", "the reviews")
    review = latest_verdict(reviews, login)
    if review is None:
        raise Refused(f"{show(pr)} has no verdict from {login}")
    v = read_verdict(review)
    print(f"verdict: {v.outcome} at the {v.tier or '(missing)'} tier, {v.url}")
    reviewed = v.reviewed.get(norm(pr))
    if not reviewed:
        raise Refused(f"the latest verdict, {v.url}, has no Reviewed: line for {show(pr)}")
    if len(reviewed) > 1:
        raise Refused(f"the latest verdict, {v.url}, names more than one commit for {show(pr)}")
    commit = reviewed.pop()
    if len(commit) != 40:
        raise Refused(f"the latest verdict's Reviewed: line gives {commit}, not a full commit id")
    if commit != head:
        raise Refused(f"the latest verdict reviewed {commit}, but the head is {head}")
    if v.commit_id != commit:
        raise Refused(f"the latest verdict, {v.url}, is pinned to {v.commit_id or 'no commit'}, not the commit it reviewed, {commit}")
    if v.outcome not in ("APPROVE", "CHANGES REQUESTED"):
        raise Refused(f"the latest verdict's Verdict: line reads {v.outcome}, not APPROVE or CHANGES REQUESTED")
    if not v.request:
        raise Refused(f"the latest verdict, {v.url}, has no Request: line")
    if not v.tier:
        raise Refused(f"the latest verdict, {v.url}, has no Tier: line")

    body_comment, home = comment(v.request, "the review request the verdict links", login)
    body = body_comment.get("body") or ""
    where = body_comment.get("html_url") or v.request
    named = request_contract(body, home)
    if named == "missing":
        raise Refused(f"the review request, {where}, has no Contract: field")
    if norm(named) != norm(contract):
        raise Refused(f"the review request, {where}, names the contract {show(named)}, not {show(contract)}")
    candidate = request_candidate(body, pr)
    if candidate is None:
        raise Refused(f"the review request, {where}, doesn't name one full candidate commit for {show(pr)}")
    if candidate != commit:
        raise Refused(f"the review request, {where}, names {candidate} as {show(pr)}'s candidate, not the reviewed {commit}")
    tier = request_tier(body)
    if tier is None:
        raise Refused(f"the review request, {where}, has no Tier: field")
    if tier != v.tier:
        raise Refused(f"the review request, {where}, names the {tier} tier, but the verdict says {v.tier}")
    print(f"review request: {where}, contract {show(named)}, candidate {candidate}, {tier} tier")
    return v


# --- the contract's tier and the owner's acceptance -------------------------------------------


def current_tier(contract: Key | None, login: str) -> tuple[str, str | None, str]:
    """The contract issue's tier, when it last changed, and where that's recorded.

    The tier is the latest `Tier:` line in the issue's body or comments written by
    the logged-in account, or standard if there's none. Copies of verdicts and
    review requests are skipped: their `Tier:` line is a review's launch tier.
    """
    if contract is None:
        return "standard", None, "no contract issue, so standard"
    owner, repo, number = contract
    issue = api(f"repos/{owner}/{repo}/issues/{number}", f"the contract issue {show(contract)}")
    if issue is None:
        raise Refused(f"the contract issue {show(contract)} doesn't exist")
    comments = api_list(f"repos/{owner}/{repo}/issues/{number}/comments?per_page=100", ".[]",
                        f"the comments on {show(contract)}")
    tier, changed, where = "standard", issue.get("created_at"), f"{show(contract)} has no Tier: line, so standard"
    texts = [issue] if author(issue) == login.lower() else []
    texts += sorted((c for c in comments if author(c) == login.lower()), key=lambda c: c.get("created_at") or "")
    for item in texts:
        lines = (item.get("body") or "").splitlines()
        if item is not issue and any(VERDICT_LINE.match(line) or REQUEST_HEADING.match(line) for line in lines):
            continue
        for line in lines:
            if m := ISSUE_TIER.match(line):
                tier, changed, where = m.group(1).lower(), item.get("created_at"), item.get("html_url") or show(contract)
    return tier, changed, where


def outstanding_risk(v: Verdict, tier: str) -> str:
    parts = []
    if v.outcome != "APPROVE":
        parts.append(f"{', '.join(v.findings)} open in {v.url}" if v.findings else f"the blocking findings in {v.url}")
    if RANK[v.tier] < RANK[tier]:
        parts.append(f"no review at the {tier} tier, since {v.url} came from the {v.tier} tier")
    return "; ".join(parts)


def accept(pr: Key, commit: str, v: Verdict, tier: str, changed: str | None, a: argparse.Namespace, login: str) -> None:
    accepted = a.accepted.strip().lower()
    if accepted != commit:
        raise Refused(f"--accepted names {accepted}, but the reviewed head is {commit}")
    decision, _ = comment(a.decision, "the decision link", login)
    link = decision.get("html_url") or a.decision.strip()
    lines = [m for line in (decision.get("body") or "").splitlines()
             if (m := COMMIT_LINE.match(line)) and norm(key(*m.group(1, 2, 3))) == norm(pr)]
    if not lines:
        raise Refused(f"the decision link, {link}, has no Commit: line for {show(pr)}")
    if not any(m.group(4).lower() == commit and m.group(5).lower() == tier for m in lines):
        named = ", ".join(f"{m.group(4).lower()} at the {m.group(5).lower()} tier" for m in lines)
        raise Refused(f"the decision link, {link}, names {named}, not {commit} at the current {tier} tier")
    if changed and (decision.get("created_at") or "") <= changed:
        raise Refused(f"the decision link, {link}, was posted before the tier's latest change, at {changed}")

    owner, repo, number = pr
    prefix = f"Owner accepted {commit} at the pass limit, at the {tier} tier, answering {link}:"
    text = f"{prefix} {a.reason.strip().rstrip('.')}. Outstanding risk: {outstanding_risk(v, tier)}."

    def recorded() -> str | None:
        comments = api_list(f"repos/{owner}/{repo}/issues/{number}/comments?per_page=100", ".[]", "the comments")
        return next((c.get("html_url") or "found" for c in comments
                     if author(c) == login.lower() and (c.get("body") or "").strip().startswith(prefix)), None)

    if found := recorded():
        print(f"acceptance: already recorded at {found}")
        return
    if a.dry_run:
        print(f"dry run: would post: {text}")
        return
    out = gh("api", f"repos/{owner}/{repo}/issues/{number}/comments", "-X", "POST", "-f", f"body={text}",
             "--jq", ".html_url")
    if out.returncode == 0 and out.stdout.strip():
        print(f"acceptance: posted {out.stdout.strip()}")
        return
    if found := recorded():  # the reply was lost, but the comment landed
        print(f"acceptance: posted {found}")
        return
    raise Unknown(f"couldn't post the acceptance: {first_error(out)}")


# --- checks -----------------------------------------------------------------------------------


@dataclass
class Check:
    name: str
    status: str
    conclusion: str | None
    where: str
    job: bool = True

    @property
    def state(self) -> str:
        return (self.conclusion or "no conclusion") if self.status == "completed" else f"pending ({self.status})"


def required_checks(owner: str, repo: str, base: str) -> list[str] | None:
    """The check names on the base branch's `Required checks:` line, [] for `none`, None for no line."""
    where = f"AGENTS.md on {owner}/{repo}'s {base} branch"
    data = api(f"repos/{owner}/{repo}/contents/AGENTS.md?ref={urllib.parse.quote(base, safe='')}", where)
    if data is None:
        return None
    if data.get("encoding") != "base64":
        raise Unknown(f"couldn't read {where}: GitHub sent it as {data.get('encoding')!r}")
    text = base64.b64decode(data.get("content") or "").decode("utf-8", "replace")
    lines = [m.group(1) for line in text.splitlines() if (m := REQUIRED_LINE.match(line))]
    if not lines:
        return None
    if len(lines) > 1:
        raise Unknown(f"{where} has {len(lines)} `Required checks:` lines; it needs exactly one")
    value = re.sub(r"<!--.*?-->", "", lines[0]).strip().strip("*_").strip()
    if re.fullmatch(r"`?none`?\.?", value, re.IGNORECASE):
        return []
    names = [n.strip() for n in re.findall(r"`([^`]*)`", value)]
    rest = re.sub(r"`[^`]*`", "", value)
    if not names or not all(names) or re.sub(r"\band\b|[\s,;.]", "", rest):
        raise Unknown(f"can't read the `Required checks:` line in {where}: {lines[0].strip()!r}. "
                      "Write check names in backticks, separated by commas, or `none`")
    return list(dict.fromkeys(names))


def workflow_checks(owner: str, repo: str, sha: str, pull_request_only: bool) -> tuple[list[Check], bool]:
    """The jobs in the latest attempt of each workflow's latest run on the commit, and whether a run is unfinished."""
    query = f"repos/{owner}/{repo}/actions/runs?head_sha={sha}&per_page=100"
    if pull_request_only:
        query += "&event=pull_request"
    runs = [r for r in api_list(query, ".workflow_runs[]", "the workflow runs")
            if (r.get("head_sha") or "").lower() == sha and (not pull_request_only or r.get("event") == "pull_request")]
    latest: dict[tuple, dict] = {}
    for r in runs:
        group = (r.get("workflow_id"), r.get("event"))
        if group not in latest or (r.get("created_at") or "", r.get("id") or 0) > (
                latest[group].get("created_at") or "", latest[group].get("id") or 0):
            latest[group] = r
    checks, unfinished = [], False
    for r in sorted(latest.values(), key=lambda r: (r.get("created_at") or "", r.get("id") or 0)):
        attempt = r.get("run_attempt") or 1
        where = f"{r.get('name') or 'workflow'} run {r.get('id')}, attempt {attempt}"
        unfinished |= r.get("status") != "completed"
        jobs = api_list(f"repos/{owner}/{repo}/actions/runs/{r.get('id')}/attempts/{attempt}/jobs?per_page=100",
                        ".jobs[]", f"the jobs of run {r.get('id')}")
        if not jobs:
            checks.append(Check(f"{r.get('name') or 'workflow'} (no jobs)", r.get("status") or "unknown",
                                r.get("conclusion"), where, job=False))
        for j in jobs:
            checks.append(Check(j.get("name") or "(unnamed job)", j.get("status") or "unknown", j.get("conclusion"), where))
    return checks, unfinished


def other_checks(owner: str, repo: str, sha: str) -> list[Check]:
    """Check runs from apps other than GitHub Actions, and commit statuses."""
    checks = []
    for c in api_list(f"repos/{owner}/{repo}/commits/{sha}/check-runs?per_page=100", ".check_runs[]", "the check runs"):
        app = (c.get("app") or {}).get("slug") or "an app"
        if app != "github-actions":
            checks.append(Check(c.get("name") or "(unnamed)", c.get("status") or "unknown", c.get("conclusion"), f"app {app}"))
    for s in api_list(f"repos/{owner}/{repo}/commits/{sha}/status?per_page=100", ".statuses[]", "the commit statuses"):
        state = s.get("state")
        checks.append(Check(s.get("context") or "(unnamed)", "pending" if state == "pending" else "completed",
                            {"success": "success", "failure": "failure", "error": "error"}.get(state), "commit status"))
    return checks


def check_commit(pr: Key, sha: str, base: str) -> str:
    """Refuse unless the head's required checks passed; return a one-line summary."""
    owner, repo, number = pr
    names = required_checks(owner, repo, base)
    if names == []:
        print(f"warning: AGENTS.md on {base} says `Required checks: none`, so no check was required")
        return "no checks required"
    if names is None:
        print(f"note: AGENTS.md on {base} has no `Required checks:` line, so every check on the head must pass")
        found, _ = workflow_checks(owner, repo, sha, pull_request_only=False)
        found += other_checks(owner, repo, sha)
        if not found:
            raise Refused("this project names no required checks and none ran",
                          "add a `Required checks:` line, which the owner can merge by hand")
        problems = [c for c in found if not (c.status == "completed" and c.conclusion in ("success", "skipped"))]
        for c in found:
            print(f"check: {c.name}: {c.state} in {c.where}")
        if problems:
            raise Refused("; ".join(f"{c.name} is {c.state} in {c.where}" for c in problems),
                          next_step(any(c.status != "completed" for c in problems), any(c.status == "completed" for c in problems), False, pr))
        return f"every check on {sha[:7]} passed or was skipped ({len(found)} in all)"

    found, unfinished = workflow_checks(owner, repo, sha, pull_request_only=True)
    problems, failed, pending, missing = [], False, False, False
    for name in names:
        matches = [c for c in found if c.job and c.name == name]
        if not matches:
            problems.append(f"`{name}` hasn't run yet on {sha[:7]}" if unfinished
                            else f"`{name}` didn't run in the latest pull-request run on {sha[:7]}")
            pending |= unfinished
            missing |= not unfinished
        for c in matches:
            print(f"check: {name}: {c.state} in {c.where}")
            if not (c.status == "completed" and c.conclusion == "success"):
                problems.append(f"`{name}` is {c.state} in {c.where}")
                pending |= c.status != "completed"
                failed |= c.status == "completed"
    if problems:
        raise Refused("; ".join(problems), next_step(pending, failed, missing, pr))
    return f"{', '.join(f'`{n}`' for n in names)} succeeded on {sha[:7]}"


def next_step(pending: bool, failed: bool, missing: bool, pr: Key) -> str:
    owner, repo, number = pr
    if failed:
        return ("fix what failed and push, or rerun the run if it failed for a reason outside the change, "
                "then run this again")
    if missing:
        return "check that the workflow runs on pull requests and names the check as written, then run this again"
    return f"wait for the checks to finish (gh pr checks {number} --repo {owner}/{repo} --watch), then run this again"


# --- the merge --------------------------------------------------------------------------------


def merge(pr: Key, contract: Key | None, a: argparse.Namespace) -> int:
    owner, repo, number = pr
    view = pr_view(owner, repo, number)
    if a.checks_only:
        sha = (view.get("headRefOid") or "").lower()
        print(f"checks passed: {check_commit(pr, sha, view.get('baseRefName') or 'main')}")
        return 0
    login = whoami()
    state = view.get("state")
    if state == "MERGED":
        print(f"merged {(view.get('mergeCommit') or {}).get('oid') or '(merge commit not reported)'}")
        return 0
    if state != "OPEN":
        raise Refused(f"{show(pr)} is closed without a merge")
    head, base = (view.get("headRefOid") or "").lower(), view.get("baseRefName") or "main"
    print(f"pull request: {show(pr)}, open, head {head}, base {base}")

    v = check_verdict(pr, head, contract, login)
    tier, changed, where = current_tier(contract, login)
    print(f"contract: {show(contract)}, {tier} tier ({where})")
    if v.outcome == "APPROVE" and RANK[v.tier] >= RANK[tier]:
        print(f"cleared: approved at the {v.tier} tier")
        if a.accepted:
            print("note: the verdict clears the commit, so the acceptance isn't recorded")
    elif a.accepted:
        accept(pr, head, v, tier, changed, a, login)
        print(f"cleared: the owner accepted {head} at the {tier} tier")
    elif RANK[v.tier] < RANK[tier]:
        raise Refused(f"tier rose after the review: dispatch the full review (the verdict came from the {v.tier} "
                      f"tier, and the issue is now {tier})",
                      "follow step 7's \"After a raise\" in the implementer skill")
    else:
        raise Refused(f"the verdict is {v.outcome}",
                      "respond to the review, or at the pass limit, ask the owner and run this again with "
                      "--accepted, --decision and --reason")

    print(f"checks: {check_commit(pr, head, base)}")
    if a.dry_run:
        print(f"dry run: would merge {head}")
        return 0

    out = gh("pr", "merge", str(number), "--repo", f"{owner}/{repo}", "--squash", "--match-head-commit", head,
             timeout=MERGE_TIMEOUT)
    after = pr_view(owner, repo, number)
    if after.get("state") == "MERGED":
        print(f"merged {(after.get('mergeCommit') or {}).get('oid') or '(merge commit not reported)'}")
        return 0
    moved = (after.get("headRefOid") or "").lower()
    if after.get("state") == "OPEN" and moved and moved != head:
        raise Refused(f"the head moved to {moved} while merging, so GitHub didn't merge {head}",
                      "review the new commit before merging it")
    detail = first_error(out) if out.returncode != 0 else f"the pull request is still {after.get('state')}"
    raise Unknown(f"GitHub didn't confirm the merge: {detail}")


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pr", required=True, help="the pull request: owner/repo#N or its URL")
    p.add_argument("--contract", help="the contract issue: owner/repo#N, its URL, or none")
    p.add_argument("--accepted", help="the commit the owner accepted at the pass limit")
    p.add_argument("--decision", help="the link to the pass-limit report the owner answered")
    p.add_argument("--reason", help="the owner's reason for accepting it")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="run every check, post nothing and merge nothing")
    mode.add_argument("--checks-only", action="store_true", help="check only the head's required checks")
    a = p.parse_args()

    try:
        pr = key(*parse_ref(a.pr, None))
        contract = None
        if not a.checks_only:
            if not a.contract:
                p.error("--contract is required, unless you pass --checks-only")
            if a.contract.strip().lower() != "none":
                contract = key(*parse_ref(a.contract, f"{pr[0]}/{pr[1]}"))
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 2
        raise
    given = [x is not None for x in (a.accepted, a.decision, a.reason)]
    if any(given) and not all(given):
        p.error("--accepted, --decision and --reason go together")

    try:
        return merge(pr, contract, a)
    except Refused as e:
        print(f"refused: {e.reason}")
        print(f"next: {e.next_step}")
        return 1
    except Unknown as e:
        print(f"unknown: {e}")
        print("next: check the pull request, then run this again")
        return 3


if __name__ == "__main__":
    sys.exit(main())
