# /// script
# requires-python = ">=3.12"
# ///
"""Merge a pull request only when its review, its tier and its checks clear the head.

    uv run merge.py --pr <owner>/<repo>#<N> --contract <owner>/<repo>#<issue>
      [--accepted <commit> --decision <link> --reason <text>] [--dry-run | --checks-only]
    uv run merge.py --pr <owner>/<repo>#<N> --quick --shown <commit> [--dry-run]

It counts only reviews and comments by the account gh is logged in as. In order:

1. If the pull request is already merged, it prints `merged <merge commit>`
   and exits 0, so a resumed merge is safe. It refuses one closed without a merge.
2. It finds the latest verdict on the pull request: a review with a `Verdict:`
   line. It refuses unless the verdict has a `Reviewed: <owner>/<repo>#<N> at
   <commit>` line naming the head, is pinned to that commit, and has `Request:`
   and `Tier:` lines, and unless the review request that `Request:` links names
   this contract, that commit as this pull request's candidate, and the
   verdict's tier. The request's Contract field links one issue, or starts with
   "No issue" for a task without one.
3. It clears the commit if the verdict is APPROVE at a tier not below the
   contract issue's current one: the issue's latest `Tier:` line, or standard.
   Lines are read as GitHub renders them, so lines it shows in code blocks or
   quotes don't count, and neither do copies of verdicts and review requests.
   With `--contract none` the current tier is standard.
4. Otherwise it clears the commit only if the owner accepted it at the pass
   limit: `--accepted <commit> --decision <link> --reason <text>`, where the
   link is the pass-limit report the implementer posted on a pull request in
   this change, with a `Commit:` line naming this pull request, that commit and
   the current tier, posted after the tier's latest change and after any edit
   to the issue's body or comments. It posts the acceptance once, with the ID of
   each finding the verdict left open. If it can't be sure it read every one, it
   points to the verdict's whole Blocking findings section instead.
5. It refuses unless the required checks succeeded on the head, in the latest
   pull-request run of each workflow and in that run's latest attempt. It reads
   the one `Required checks:` line in AGENTS.md on the base branch: check names
   in backticks, separated by commas, or `none`, which passes with a warning.
   With no line, every check on the head must have succeeded or been skipped,
   every workflow run must have finished successfully, and a head with no
   checks is refused. A line it can't read exits 3.
6. It merges with `--match-head-commit <commit>` and confirms the merge.

`--checks-only` runs only step 5, on the head. `--dry-run` runs every step,
but posts nothing and merges nothing.

`--quick --shown <commit>` merges a quick change, which has no issue and no
review (the implementer's references/quick-lane.md). It reads no verdict, and
after step 1 it refuses unless all of these hold:

- the head is the full commit given as --shown, the one shown to the owner;
- the pull request has the `quick` label and closes no issue: GitHub links none
  to it, and neither its title nor a whole commit message, which a squash merge
  puts on main, holds a closing keyword such as `Fixes #5`;
- AGENTS.md on the base branch has one `Quick paths:` line, with glob patterns
  in backticks, separated by commas. `none`, no line, or a line it can't read
  refuses. A pattern matches a whole path from the repo root: `*` and `?` stay
  within one folder name, and `**` as a whole folder name matches any number of
  folders;
- every path the change adds, changes or deletes, and both sides of every
  rename, matches a quick path, and none is an AGENTS.md or under `.github/`,
  whatever the patterns say;
- step 5 passes with at least one required check named, so `Required checks:
  none` or no line refuses.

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
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "reviewer" / "scripts"))
from common import FIX_FLAGGED, flagged, gh_command, label, parse_ref, run, utf8_output  # noqa: E402

TIMEOUT = 60
MERGE_TIMEOUT = 120
RANK = {"routine": 0, "standard": 1}
ASK = "ask the owner"

TIER_VALUE = r"[*_ \t]*`?(routine|standard)\b"
# A verdict's own lines: flush left, maybe bold or after a byte-order mark, never a list item.
VERDICT_LINE = re.compile(r"^\ufeff?[*_]*Verdict[*_]*[ \t]*:[*_ \t]*(.*)$", re.IGNORECASE)
REVIEWED_LINE = re.compile(
    r"^\ufeff?[*_]*Reviewed[*_]*[ \t]*:[*_ \t]*([\w.-]+)/([\w.-]+)#(\d+)[ \t]+at[ \t]+`?([0-9a-fA-F]{7,40})\b",
    re.IGNORECASE,
)
REQUEST_LINE = re.compile(r"^\ufeff?[*_]*Request[*_]*[ \t]*:(.*)$", re.IGNORECASE)
VERDICT_TIER = re.compile(r"^\ufeff?[*_]*Tier[*_]*[ \t]*:" + TIER_VALUE, re.IGNORECASE)
# A review request's fields: flush left, maybe a list item. Indented lines are notes inside a field.
REQUEST_FIELD = r"^(?:[-*+][ \t]+)?[*_]*{}[*_]*[ \t]*:[*_ \t]*"
REQUEST_TIER = re.compile(REQUEST_FIELD.format("Tier") + r"`?(routine|standard)\b", re.IGNORECASE)
REQUEST_CHANGE = re.compile(REQUEST_FIELD.format("Change") + r"(.*)$", re.IGNORECASE)
CANDIDATE = re.compile(r"(?<![Pp]revious )\bCandidate[*_]*[ \t]*:[*_ \t]*`?([0-9a-fA-F]{40})\b")
# An issue's tier lines: a line that starts with `Tier:`, maybe in a list or bold, as the skills define. They're
# read from the comment as GitHub renders it, so a line GitHub shows in a code block or a quote is quoted text, not
# a decision. A copy of a verdict or review request names the tier its review was launched for, so it doesn't count.
ISSUE_TIER = re.compile(r"^[\W_]*Tier[ \t]*:[ \t]*(routine|standard)\b", re.IGNORECASE)
COPY_START = re.compile(
    r"^\ufeff?[ \t]*(?:[*_]*Verdict[*_]*[ \t]*:|#+[ \t]*Review request\b|Run the reviewer skill\b)", re.IGNORECASE)
# The review request's Contract field, read from the rendered request, so every link is a destination GitHub resolved.
RENDERED_CONTRACT = re.compile(r"^[-*+]?[ \t]*Contract[ \t]*:[ \t]*(.*)$", re.IGNORECASE)
NO_ISSUE = re.compile(r"^\W*No issue\b", re.IGNORECASE)
ISSUE_HREF = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/issues/(\d+)/?(?:[#?].*)?")
RENDERED = "Accept: application/vnd.github.full+json"  # adds body_html, the body as GitHub renders it
COMMENT_PARENT = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/(pull|issues)/(\d+)#issuecomment-\d+")
BODY_EDITED = ("query($owner: String!, $name: String!, $number: Int!) "
               "{ repository(owner: $owner, name: $name) { issue(number: $number) { lastEditedAt } } }")
# The pass-limit report's line for each pull request: `Commit: <owner>/<repo>#<N> at <commit>, <tier> tier`.
COMMIT_LINE = re.compile(
    r"^[\W_]*Commit[*_]*[ \t]*:[*_ \t]*([\w.-]+)/([\w.-]+)#(\d+)[ \t]+at[ \t]+`?([0-9a-fA-F]{7,40})`?"
    r"[ \t,;(]*(?:at[ \t]+the[ \t]+)?(routine|standard)[ \t]+tier\b",
    re.IGNORECASE,
)
COMMENT_LINK = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/(?:pull|issues)/(\d+)#issuecomment-(\d+)")
PR_REF = re.compile(r"https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)|\b([\w.-]+)/([\w.-]+)#(\d+)")
# AGENTS.md's one-line fields. Any line that starts with the field counts as the field; its label's emphasis must then
# be closed and its value must be `none` or names in backticks, so a typo stops the merge instead of waiving a rule.
def field_line(name: str) -> re.Pattern:
    return re.compile(rf"^[ \t]*(?:[-*+][ \t]+)?[*_]*{name}\b", re.IGNORECASE)


def field_value(name: str) -> re.Pattern:
    return re.compile(rf"^[ \t]*(?:[-*+][ \t]+)?(?:(\*\*|__|\*|_){name}(?:\1:|:\1)|{name}:)[ \t]*(.*)$", re.IGNORECASE)


REQUIRED_LINE, REQUIRED_VALUE = field_line("Required checks"), field_value("Required checks")
QUICK_LINE, QUICK_VALUE = field_line("Quick paths"), field_value("Quick paths")
QUICK_LABEL = "quick"
LEAVE = "leave the quick lane, as the implementer skill's references/quick-lane.md says"
# A closing keyword and the issue it names, as GitHub reads them in a commit message that reaches the default branch.
CLOSING = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b:?[ \t]+"
    r"(?:https?://github\.com/[\w.-]+/[\w.-]+/issues/\d+|[\w.-]+/[\w.-]+#\d+|#\d+)\b",
    re.IGNORECASE,
)
# How a verdict's Blocking findings section is laid out, each matched on a line without its indent.
SECTION = re.compile(
    r"(?:#+[ \t]*)?[*_]*(Blocking findings|Verdict|Reviewed|Request|Tier|Summary|Host|Checked|Non-blocking suggestions"
    r"|Outside the supported setup|Checks still needed|New issues for the owner)\b(.*)$",
    re.IGNORECASE,
)
SECTION_NOTE = re.compile(r"[*_ \t]*(?:[:.\u2014\u2013]|$)[*_ \t]*(.*)$")  # without this, it's a sentence, not a section's name
CODE_FENCE = re.compile(r"(`{3,})[^`]*$|(~{3,})")
LIST_ITEM = re.compile(r"((?:[-*+]|(\d+)[.)])[ \t]+)(.*)$")
PROSE = re.compile(r"[^\W_]|[\"'\u2018\u201c(\[`]|[*_](?![*_])")  # not a heading, a bold label, a table, a tag or a bullet
FINDING = re.compile(r"[*_`]*(?:(?i:narrower variants? of)[ \t]+)?[*_`]*(F\d+)\b(.*)$")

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


def api(endpoint: str, what: str, rendered: bool = False) -> dict | None:
    """One object from the REST API, or None if GitHub says it doesn't exist."""
    out = gh("api", endpoint, *(["-H", RENDERED] if rendered else []))
    if out.returncode != 0:
        if re.search(r"\bHTTP 404\b", out.stderr):
            return None
        raise Unknown(f"couldn't read {what}: {first_error(out)}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        raise Unknown(f"couldn't read {what}: gh's reply isn't JSON") from None


def api_list(endpoint: str, jq: str, what: str, rendered: bool = False) -> list[dict]:
    """Every item of a listing, across its pages: gh prints each one as a line of JSON."""
    out = gh("api", "--paginate", endpoint, "--jq", jq, *(["-H", RENDERED] if rendered else []))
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


class RenderedLines(HTMLParser):
    """The lines of a body as GitHub renders it, each with its links, leaving out code blocks and quotes."""

    BREAKS = {"br", "p", "li", "ul", "ol", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td", "th", "hr",
              "table", "details", "summary", "dd", "dt"}
    QUOTED = {"pre", "blockquote"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[list] = [["", []]]
        self.quoted = 0

    def newline(self) -> None:
        if self.lines[-1][0].strip() or self.lines[-1][1]:
            self.lines.append(["", []])

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self.QUOTED:
            self.newline()
            self.quoted += 1
        elif tag in self.BREAKS:
            self.newline()
        elif tag == "a" and not self.quoted and (href := dict(attrs).get("href")):
            self.lines[-1][1].append(href)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.QUOTED:
            self.quoted = max(0, self.quoted - 1)
            self.newline()
        elif tag in self.BREAKS:
            self.newline()

    def handle_data(self, data: str) -> None:
        if self.quoted:
            return
        first, *rest = data.split("\n")
        self.lines[-1][0] += first
        for part in rest:
            self.newline()
            self.lines[-1][0] += part


def rendered_lines(item: dict, what: str) -> list[tuple[str, list[str]]]:
    """A comment's or issue's own lines, from the body_html GitHub rendered: (text, links) each.

    GitHub sends no rendered body for an empty one ("body_html": null), which has no lines.
    """
    html = item.get("body_html")
    if html is None:
        if not (item.get("body") or "").strip():
            return []
        raise Unknown(f"couldn't read {what}: GitHub didn't send its rendered body")
    parser = RenderedLines()
    parser.feed(html)
    parser.close()
    return [(text.strip(), links) for text, links in parser.lines if text.strip() or links]


def comment(link: str, what: str, login: str, change: set[Key]) -> tuple[dict, tuple[str, str]]:
    """The comment a link points to, if the logged-in account wrote it on a pull request in this change."""
    m = COMMENT_LINK.search(link)
    if not m:
        raise Refused(f"{what} isn't a link to a comment: {link.strip() or '(empty)'}")
    owner, repo, _, comment_id = m.groups()
    found = api(f"repos/{owner}/{repo}/issues/comments/{comment_id}", what, rendered=True)
    if found is None:
        raise Refused(f"{what}, {m.group(0)}, doesn't exist")
    url = found.get("html_url") or m.group(0)
    if author(found) != login.lower():
        raise Refused(f"{what}, {url}, was posted by {author(found) or 'an unknown account'}, not {login}")
    parent = COMMENT_PARENT.match(url)
    if not parent or parent.group(3) != "pull" or norm(key(*parent.group(1, 2, 4))) not in change:
        raise Refused(f"{what}, {url}, isn't on a pull request in this change "
                      f"({', '.join(sorted(show(k) for k in change))})")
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
    findings: list[str] = field(default_factory=list)  # empty unless every open finding's ID is known


def finding_id(text: str) -> str | None:
    """The ID a finding starts with, or None if there's none, or if its label, the ID and its title, names another.

    An older verdict may lead with the ID the finding is a narrower variant of.
    """
    if not (m := FINDING.match(text)):
        return None
    rest = re.sub(r"[*_`]", "", m.group(2))
    label = re.match(r"\s*[.:\u00b7]?.*?(?:[.:](?=\s|$)|$)", rest).group()
    label = re.sub(r"\bvariants? of F\d+", "", label, flags=re.IGNORECASE)
    more = re.search(r"\bF\d", label, re.IGNORECASE) or re.match(  # `F4 and F7`, or `F4, 5` and `F4-7`
        r"[\s,/&+\u2013\u2014-]*(?:(?:and|or|to|through|plus)\s+)?\d", label)
    return None if more else m.group(1)


def open_findings(body: str) -> list[str]:
    """The ID of each finding under Blocking findings, once each, or [] unless they're sure to be all of them.

    A finding is a top-level list item, a heading, or a paragraph that starts with a bold label or like `F1. Title`,
    and it starts with its one ID. Other paragraphs, and what's indented under a finding, are prose about the findings.
    The list isn't sure to be complete, or to hold only open findings, when an entry doesn't start with one ID, when an
    ID with no entry of its own stands where a finding's could, or when the layout leaves in doubt where an entry, a
    code block or the section ends.
    """
    found: set[str] = set()
    mentioned: set[str] = set()
    seen: set[str] = set()  # the section names so far, and those that ended the findings in the middle of a paragraph
    cut: set[str] = set()
    inside, doubt, blank, fence = False, False, True, None
    content, kind = None, ""  # the current list item's: text indented this far belongs to it, and its mark, as in `-` or `.`
    for raw in body.lstrip("\ufeff").expandtabs(4).splitlines():
        text, indent = raw.strip(), len(raw) - len(raw.lstrip())
        if fence:
            if text and indent < fence[1]:
                return []  # the item that holds the block ended, and the block with it
            if text.startswith(fence[0]) and not text.strip(fence[0][0]):
                fence = None
            continue
        wrapped, blank = not blank, not text  # a line under another may only continue its paragraph
        if not text:
            continue
        nested = indent >= (4 if content is None else content)
        if m := CODE_FENCE.match(text):
            fence = (m.group(1) or m.group(2), indent)
            continue
        if m := SECTION.match(text):
            name, note = m.group(1).lower(), SECTION_NOTE.match(m.group(2))
            starts, wrapped = name == "blocking findings", wrapped and not text.startswith("#")
            if (inside or starts) and bool(note) == nested:
                return []  # a sentence that starts like a section's name, or a section indented under a finding
            if note and not nested:
                if name in cut or (wrapped and name in seen and not starts and name != "reviewed"):
                    return []  # a section comes once, so one of the two is prose that wrapped just there
                seen.add(name)
                doubt = inside and wrapped and bool(note.group(1))
                if inside and wrapped:
                    cut.add(name)
                inside, content, text, wrapped, blank = starts, None, note.group(1), False, not note.group(1)
        ids = re.findall(r"\bF\d+\b", text)
        if doubt and ids:
            return []  # the line that ended the findings may be prose too, with this finding after it
        item = LIST_ITEM.match(text)
        mark = item.group(1).strip()[-1] if item else ""
        if item and not nested and wrapped and item.group(2) not in (None, "1") and mark != kind:
            item = None  # Markdown starts no list with `2.` in the middle of a paragraph
        if not nested:
            if item:
                content, kind = indent + len(item.group(1)), mark
            elif not wrapped:
                content, kind = None, ""
        if not inside or not text:
            continue
        mentioned.update(re.findall(r"(?:\*\*|__)(F\d+)\b", text))  # a bold ID is a label wherever it stands
        if nested:
            if item or FINDING.match(text):
                mentioned.update(ids)
        elif item or not PROSE.match(text):
            one = finding_id(item.group(3) if item else text.lstrip("# ")) if item or not wrapped else None
            if not one:
                return []
            found.add(one)
        elif not wrapped and (one := finding_id(text)) and re.match(r"F\d+[*_`\s]*[.:(\u00b7\u2014\u2013]", text):
            found.add(one)
        else:
            mentioned.update(ids)
    return sorted(found, key=lambda f: int(f[1:])) if mentioned <= found and not fence else []


def read_verdict(review: dict) -> Verdict:
    v = Verdict(url=review.get("html_url") or "the latest verdict", commit_id=(review.get("commit_id") or "").lower(),
                findings=open_findings(review.get("body") or ""))
    for line in (review.get("body") or "").splitlines():
        if (m := VERDICT_LINE.match(line)) and v.outcome is None:
            # Exactly one of the two values, so the format's unfilled "APPROVE | CHANGES REQUESTED" doesn't approve.
            v.outcome = re.sub(r"[*_`]", "", m.group(1)).strip().rstrip(".").strip().upper() or "(empty)"
        elif m := REVIEWED_LINE.match(line):
            v.reviewed.setdefault(norm(key(*m.group(1, 2, 3))), set()).add(m.group(4).lower())
        elif (m := REQUEST_LINE.match(line)) and v.request is None:
            v.request = m.group(1).strip()
        elif (m := VERDICT_TIER.match(line)) and v.tier is None:
            v.tier = m.group(1).lower()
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


def request_contract(lines: list[tuple[str, list[str]]]) -> Key | None | str:
    """The issue the rendered request's Contract field links, None for "No issue", or why it can't tell.

    GitHub's rendering resolves every link, Markdown and reference-style links and
    `#<N>` references alike, to the issue it points at, so the field's issue is
    the one issue its links point to. A field that starts with "No issue" is a
    task without one, whatever its criteria mention. Otherwise, a field that
    links no issue is "unlinked", and one that links two is "ambiguous".
    """
    for text, links in lines:
        if m := RENDERED_CONTRACT.match(text):
            if NO_ISSUE.match(m.group(1)):
                return None
            distinct = {norm(k): k for href in links if (h := ISSUE_HREF.fullmatch(href)) for k in [key(*h.groups())]}
            if len(distinct) > 1:
                return "ambiguous"
            return next(iter(distinct.values()), "unlinked")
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


def change_of(pr: Key, v: Verdict) -> set[Key]:
    """The pull requests in this change: this one and each one the verdict reviewed with it."""
    return {norm(pr), *v.reviewed}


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

    body_comment, _ = comment(v.request, "the review request the verdict links", login, change_of(pr, v))
    body = body_comment.get("body") or ""
    where = body_comment.get("html_url") or v.request
    named = request_contract(rendered_lines(body_comment, "the review request"))
    if named == "missing":
        raise Refused(f"the review request, {where}, has no Contract: field")
    if named == "ambiguous":
        raise Refused(f"the review request, {where}, links more than one issue in its Contract: field")
    if named == "unlinked":
        raise Refused(f"the review request, {where}, links no issue in its Contract: field, and doesn't start it "
                      "with \"No issue\"")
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


def is_copy(body: str) -> bool:
    """Whether a comment is a copy of a verdict or a review request, by its first line."""
    first = next((line for line in body.splitlines() if line.strip()), "")
    return bool(COPY_START.match(first))


@dataclass
class Tier:
    value: str
    changed: str | None  # when the value last changed, by the comment or body that changed it
    where: str
    edits: list[tuple[str, str]] = field(default_factory=list)  # (when, url) of edited comments
    body: Key | None = None  # the issue whose body counts, if the logged-in account wrote it


def current_tier(contract: Key | None, login: str) -> Tier:
    """The contract issue's tier, when it last changed, and where that's recorded.

    The tier is the latest `Tier:` line in the issue's body or comments written by
    the logged-in account, or standard if there's none. Lines are read as GitHub
    renders them, so one it shows in a code block or a quote doesn't count, and
    neither do copies of verdicts and review requests, whose `Tier:` line is a
    review's launch tier. A line that repeats the tier already in force isn't a
    change. Every edited comment by the account is recorded, copies included,
    since an edit may have removed a `Tier:` line.
    """
    if contract is None:
        return Tier("standard", None, "no contract issue, so standard")
    owner, repo, number = contract
    issue = api(f"repos/{owner}/{repo}/issues/{number}", f"the contract issue {show(contract)}", rendered=True)
    if issue is None:
        raise Refused(f"the contract issue {show(contract)} doesn't exist")
    comments = api_list(f"repos/{owner}/{repo}/issues/{number}/comments?per_page=100", ".[]",
                        f"the comments on {show(contract)}", rendered=True)
    t = Tier("standard", issue.get("created_at"), f"{show(contract)} has no Tier: line, so standard")
    mine = sorted((c for c in comments if author(c) == login.lower()), key=lambda c: c.get("created_at") or "")
    t.edits = [(c["updated_at"], c.get("html_url") or "a comment") for c in mine
               if (c.get("updated_at") or "") > (c.get("created_at") or "")]
    stated = [c for c in mine if not is_copy(c.get("body") or "")]
    if author(issue) == login.lower():
        t.body = contract
        stated.insert(0, issue)
    for item in stated:
        tiers = [m.group(1).lower() for text, _ in rendered_lines(item, f"the record on {show(contract)}")
                 if (m := ISSUE_TIER.match(text))]
        if tiers:
            t.where = item.get("html_url") or show(contract)
            if tiers[-1] != t.value:
                t.value, t.changed = tiers[-1], item.get("created_at")
    return t


def body_edited_at(issue: Key) -> str | None:
    """When the issue's body was last edited, which only GitHub's GraphQL API reports."""
    owner, repo, number = issue
    out = gh("api", "graphql", "-f", f"query={BODY_EDITED}", "-f", f"owner={owner}", "-f", f"name={repo}",
             "-F", f"number={number}")
    try:
        return json.loads(out.stdout)["data"]["repository"]["issue"]["lastEditedAt"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise Unknown(f"couldn't read when {show(issue)}'s body was last edited: {first_error(out)}") from None


def outstanding_risk(v: Verdict, tier: str) -> str:
    parts = []
    if v.outcome != "APPROVE":
        parts.append(f"{', '.join(v.findings)} open in {v.url}" if v.findings
                     else f"every finding under Blocking findings in {v.url}")
    if RANK[v.tier] < RANK[tier]:
        parts.append(f"no review at the {tier} tier, since {v.url} came from the {v.tier} tier")
    return "; ".join(parts)


def accept(pr: Key, commit: str, v: Verdict, t: Tier, a: argparse.Namespace, login: str) -> None:
    tier = t.value
    accepted = a.accepted.strip().lower()
    if accepted != commit:
        raise Refused(f"--accepted names {accepted}, but the reviewed head is {commit}")
    decision, _ = comment(a.decision, "the decision link", login, change_of(pr, v))
    link = decision.get("html_url") or a.decision.strip()
    lines = [m for line in (decision.get("body") or "").splitlines()
             if (m := COMMIT_LINE.match(line)) and norm(key(*m.group(1, 2, 3))) == norm(pr)]
    if not lines:
        raise Refused(f"the decision link, {link}, has no Commit: line for {show(pr)}")
    if not any(m.group(4).lower() == commit and m.group(5).lower() == tier for m in lines):
        named = ", ".join(f"{m.group(4).lower()} at the {m.group(5).lower()} tier" for m in lines)
        raise Refused(f"the decision link, {link}, names {named}, not {commit} at the current {tier} tier")
    asked = decision.get("created_at") or ""
    if t.changed and asked <= t.changed:
        raise Refused(f"the decision link, {link}, was posted before the tier's latest change, at {t.changed}",
                      "post a new pass-limit report naming the current tier, and ask the owner again")
    # An edit may have changed a Tier: line, and GitHub keeps no record of what it said before, so an edit
    # after the question counts as a change.
    edits = list(t.edits)
    if t.body is not None and (when := body_edited_at(t.body)):
        edits.append((when, f"{show(t.body)}'s body"))
    if late := sorted(e for e in edits if e[0] >= asked):
        raise Refused(f"the decision link, {link}, was posted before an edit to {late[-1][1]}, at {late[-1][0]}, "
                      "which may have changed the tier",
                      "post a new pass-limit report naming the current tier, and ask the owner again")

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
    if problem := flagged(text, "the acceptance"):
        raise Refused(f"orca-baseline's check found {problem}, which must not reach GitHub, so nothing was posted",
                      f"take it out of --reason: {FIX_FLAGGED}")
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


@dataclass
class Agents:
    text: str | None  # None when the base branch has no AGENTS.md
    where: str


def read_agents(owner: str, repo: str, base: str) -> Agents:
    """AGENTS.md as it is on the base branch, so a pull request can't change the rules it's judged by."""
    where = f"AGENTS.md on {owner}/{repo}'s {base} branch"
    data = api(f"repos/{owner}/{repo}/contents/AGENTS.md?ref={urllib.parse.quote(base, safe='')}", where)
    if data is None:
        return Agents(None, where)
    if data.get("encoding") != "base64":
        raise Unknown(f"couldn't read {where}: GitHub sent it as {data.get('encoding')!r}")
    return Agents(base64.b64decode(data.get("content") or "").decode("utf-8", "replace"), where)


def required_checks(agents: Agents) -> list[str] | None:
    """The check names on the base branch's `Required checks:` line, [] for `none`, None for no line."""
    text, where = agents.text, agents.where
    if text is None:
        return None
    lines = [line for line in text.splitlines() if REQUIRED_LINE.match(line)]
    if not lines:
        return None
    if len(lines) > 1:
        raise Unknown(f"{where} has {len(lines)} `Required checks:` lines; it needs exactly one")
    unreadable = Unknown(f"can't read the `Required checks:` line in {where}: {lines[0].strip()!r}. Write "
                         "`Required checks:` and then check names in backticks, separated by commas, or `none`")
    m = REQUIRED_VALUE.match(lines[0])
    if not m:
        raise unreadable
    value = re.sub(r"<!--.*?-->", "", m.group(2)).strip()
    if re.fullmatch(r"none|`none`", value, re.IGNORECASE):
        return []
    names = [n.strip() for n in re.findall(r"`([^`]*)`", value)]
    rest = re.sub(r"`[^`]*`", "", value)
    if not names or not all(names) or re.sub(r"\band\b|[\s,;]", "", rest):
        raise unreadable
    return list(dict.fromkeys(names))


def workflow_checks(owner: str, repo: str, sha: str, pull_request_only: bool) -> tuple[list[Check], list[Check]]:
    """The jobs in the latest attempt of each workflow's latest run on the commit, and those runs themselves.

    A run lists a job only once the jobs it waits for have finished, so a run
    that's still going, or was cancelled, can list only jobs that passed.
    """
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
    checks, whole = [], []
    for r in sorted(latest.values(), key=lambda r: (r.get("created_at") or "", r.get("id") or 0)):
        attempt = r.get("run_attempt") or 1
        where = f"{r.get('name') or 'workflow'} run {r.get('id')}, attempt {attempt}"
        whole.append(Check(f"the {r.get('name') or 'workflow'} run", r.get("status") or "unknown", r.get("conclusion"),
                           where, job=False))
        jobs = api_list(f"repos/{owner}/{repo}/actions/runs/{r.get('id')}/attempts/{attempt}/jobs?per_page=100",
                        ".jobs[]", f"the jobs of run {r.get('id')}")
        for j in jobs:
            checks.append(Check(j.get("name") or "(unnamed job)", j.get("status") or "unknown", j.get("conclusion"), where))
    return checks, whole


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


def check_commit(pr: Key, sha: str, base: str, agents: Agents | None = None, quick: bool = False) -> str:
    """Refuse unless the head's required checks passed; return a one-line summary.

    A quick change needs at least one named check, so `none` or no line refuses it.
    """
    owner, repo, number = pr
    agents = agents or read_agents(owner, repo, base)
    names = required_checks(agents)
    if quick and not names:
        said = "says `Required checks: none`" if names == [] else "has no `Required checks:` line"
        raise Refused(f"{agents.where} {said}, so the quick lane is off: it needs a required check to pass", LEAVE)
    if names == []:
        print(f"warning: AGENTS.md on {base} says `Required checks: none`, so no check was required")
        return "no checks required"
    if names is None:
        print(f"note: AGENTS.md on {base} has no `Required checks:` line, so every check on the head must pass")
        jobs, runs = workflow_checks(owner, repo, sha, pull_request_only=False)
        found = jobs + runs + other_checks(owner, repo, sha)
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

    found, runs = workflow_checks(owner, repo, sha, pull_request_only=True)
    unfinished = any(r.status != "completed" for r in runs)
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


# --- the quick lane ---------------------------------------------------------------------------


def pattern_problem(pattern: str) -> str | None:
    """Why a quick-path pattern can't be read, or None. Anything outside the documented syntax is refused."""
    if not pattern:
        return "a pattern is empty"
    if pattern != pattern.strip():
        return f"`{pattern}` has a space at either end"
    if pattern.startswith("/"):
        return f"`{pattern}` starts with /, but patterns start at the repo root without one"
    if "\\" in pattern:
        return f"`{pattern}` uses \\, but folders are separated by /"
    if re.search(r"[\[\]{}!]", pattern):
        return f"`{pattern}` uses [, ], {{, }} or !, which quick paths don't support"
    parts = pattern.split("/")
    if "" in parts:
        return f"`{pattern}` has an empty folder name"
    if any(part in (".", "..") for part in parts):
        return f"`{pattern}` uses . or .."
    if any("**" in part and part != "**" for part in parts):
        return f"`{pattern}` uses ** inside a name, but ** must be a whole folder name, as in `src/**/*.css`"
    return None


def quick_regex(pattern: str) -> re.Pattern:
    """A regular expression that matches a whole repo-relative path, as the quick-path pattern does.

    `*` matches any characters within one folder or file name, `?` one character
    within it, and `**` as a whole name any number of folders, none included,
    except at the end, where it matches everything below the folder before it.
    """
    parts, out = pattern.split("/"), ""
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part == "**":
            out += "[^/]+(?:/[^/]+)*" if last else "(?:[^/]+/)*"
            continue
        out += "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in part)
        out += "" if last else "/"
    return re.compile(out)


def quick_paths(agents: Agents) -> list[str]:
    """The patterns on the base branch's `Quick paths:` line. `none`, no line or one it can't read refuses."""
    text, where = agents.text, agents.where
    lines = [line for line in (text or "").splitlines() if QUICK_LINE.match(line)]
    if not lines:
        raise Refused(f"{where} has no `Quick paths:` line, so the quick lane is off", LEAVE)
    if len(lines) > 1:
        raise Refused(f"{where} has {len(lines)} `Quick paths:` lines; it needs exactly one", ASK)
    line = lines[0]

    def unreadable(why: str) -> Refused:
        return Refused(f"can't read the `Quick paths:` line in {where}, {line.strip()!r}: {why}. Write `Quick paths:` "
                       "and then glob patterns in backticks, separated by commas, or `none`", ASK)

    m = QUICK_VALUE.match(line)
    if not m:
        raise unreadable("its label isn't written as `Quick paths:`")
    value = re.sub(r"<!--.*?-->", "", m.group(2)).strip()
    if re.fullmatch(r"none|`none`", value, re.IGNORECASE):
        raise Refused(f"{where} says `Quick paths: none`, so the quick lane is off", LEAVE)
    patterns = re.findall(r"`([^`]*)`", value)
    if not patterns:
        raise unreadable("it names no pattern in backticks")
    if re.sub(r"\band\b|[\s,;]", "", re.sub(r"`[^`]*`", "", value)):
        raise unreadable("it has text outside the backticks")
    for pattern in patterns:
        if problem := pattern_problem(pattern):
            raise unreadable(problem)
    return list(dict.fromkeys(patterns))


def never_quick(path: str) -> str | None:
    """What a quick change may never touch, whatever the quick paths say: an AGENTS.md, or anything under .github/."""
    parts = path.split("/")
    if parts[-1].lower() == "agents.md":
        return "an AGENTS.md"
    if parts[0].lower() == ".github":
        return "anything under .github/"
    return None


VERBS = {"added": "adds", "removed": "deletes", "renamed": "renames", "copied": "copies"}


def check_quick_files(pr: Key, patterns: list[str], changed: int) -> None:
    """Refuse unless every path the change touches, both sides of a rename included, is a quick path."""
    owner, repo, number = pr
    files = api_list(f"repos/{owner}/{repo}/pulls/{number}/files?per_page=100", ".[]", "the pull request's files")
    if len(files) != changed:
        raise Refused(f"GitHub listed {len(files)} of the {changed} files {show(pr)} changes, so the rest can't be "
                      "checked", ASK)
    regexes = [quick_regex(p) for p in patterns]
    problems = []
    for f in files:
        path, status, before = f.get("filename") or "", f.get("status") or "changed", f.get("previous_filename")
        sides = [before, path] if before and before != path else [path]
        what = f"{before} to {path}" if len(sides) == 2 else path
        print(f"file: {status} {' -> '.join(sides)}")
        verb = VERBS.get(status, "changes")
        if never := next((n for side in sides if (n := never_quick(side))), None):
            problems.append(f"it {verb} {what}, and a quick change never touches {never}")
        elif outside := [side for side in sides if not any(r.fullmatch(side) for r in regexes)]:
            problems.append(f"it {verb} {what}, and {outside[0]} isn't in the quick paths" if len(sides) == 2
                            else f"it {verb} {what}, which isn't in the quick paths")
    if problems:
        raise Refused("; ".join(problems), LEAVE)


def check_quick_pr(pr: Key) -> int:
    """Refuse unless the pull request is labelled quick and closes no issue; return how many files it changes.

    Commit messages come from the REST API, which sends each whole. The GraphQL
    API behind `gh pr view --json commits` cuts a long subject line in two with
    an ellipsis, which would split a closing keyword, and stops at 100 commits.
    """
    owner, repo, number = pr
    out = gh("pr", "view", str(number), "--repo", f"{owner}/{repo}", "--json", "labels,closingIssuesReferences,title")
    if out.returncode != 0:
        raise Unknown(f"couldn't read {show(pr)}'s labels and issues: {first_error(out)}")
    try:
        view = json.loads(out.stdout)
    except json.JSONDecodeError:
        raise Unknown(f"couldn't read {show(pr)}'s labels and issues: gh's reply isn't JSON") from None
    if QUICK_LABEL not in {(lbl.get("name") or "").lower() for lbl in view.get("labels") or []}:
        raise Refused(f"{show(pr)} isn't labelled `{QUICK_LABEL}`",
                      f"label it `{QUICK_LABEL}` if it took the quick lane and run this again, or {LEAVE}")
    if closes := view.get("closingIssuesReferences") or []:
        named = ", ".join(i.get("url") or f"#{i.get('number')}" for i in closes)
        raise Refused(f"{show(pr)} closes {named}, and a quick change closes no issue",
                      f"work from that issue, or if it isn't this change's, unlink it; otherwise {LEAVE}")
    counts = api(f"repos/{owner}/{repo}/pulls/{number}", f"{show(pr)}'s commit and file counts")
    if counts is None:
        raise Unknown(f"couldn't read {show(pr)}'s commit and file counts: GitHub says it doesn't exist")
    commits = api_list(f"repos/{owner}/{repo}/pulls/{number}/commits?per_page=100", ".[]", "the pull request's commits")
    if len(commits) != int(counts.get("commits") or 0):
        raise Refused(f"GitHub listed {len(commits)} of the {counts.get('commits')} commits in {show(pr)}, so the "
                      "rest can't be checked for a closing keyword", ASK)
    texts = [("the title", view.get("title") or "")]
    texts += [(f"commit {(c.get('sha') or '')[:7]}'s message", (c.get("commit") or {}).get("message") or "")
              for c in commits]
    for where, text in texts:
        if m := CLOSING.search(text):
            raise Refused(f"{where} says \"{m.group(0)}\", which closes that issue once a squash merge puts it on "
                          "main, and a quick change closes no issue", f"reword it if no issue is meant, or {LEAVE}")
    return int(counts.get("changed_files") or 0)


def merge_quick(pr: Key, a: argparse.Namespace) -> int:
    owner, repo, number = pr
    view = pr_view(owner, repo, number)
    state = view.get("state")
    if state == "MERGED":
        print(f"merged {(view.get('mergeCommit') or {}).get('oid') or '(merge commit not reported)'}")
        return 0
    if state != "OPEN":
        raise Refused(f"{show(pr)} is closed without a merge")
    head, base = (view.get("headRefOid") or "").lower(), view.get("baseRefName") or "main"
    print(f"pull request: {show(pr)}, open, head {head}, base {base}")
    shown = a.shown.strip().lower()
    if head != shown:
        raise Refused(f"the head is {head}, but the owner was shown {shown}",
                      "show the owner the head commit, then run this again with --shown <that commit>")
    changed = check_quick_pr(pr)
    print(f"quick: labelled `{QUICK_LABEL}`, closes no issue, and the head is the commit shown to the owner")
    agents = read_agents(owner, repo, base)
    patterns = quick_paths(agents)
    print(f"quick paths: {', '.join(f'`{p}`' for p in patterns)} ({agents.where})")
    check_quick_files(pr, patterns, changed)
    print(f"checks: {check_commit(pr, head, base, agents, quick=True)}")
    return finish(pr, head, a, moved_step="show the owner the new head, then run this again with --shown <that commit>")


# --- the merge --------------------------------------------------------------------------------


def finish(pr: Key, head: str, a: argparse.Namespace, moved_step: str = "review the new commit before merging it") -> int:
    """Merge the cleared head, or with --dry-run say it would, and confirm the merge."""
    owner, repo, number = pr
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
        raise Refused(f"the head moved to {moved} while merging, so GitHub didn't merge {head}", moved_step)
    detail = first_error(out) if out.returncode != 0 else f"the pull request is still {after.get('state')}"
    raise Unknown(f"GitHub didn't confirm the merge: {detail}")


def merge(pr: Key, contract: Key | None, a: argparse.Namespace) -> int:
    owner, repo, number = pr
    view = pr_view(owner, repo, number)
    if a.checks_only:
        sha = (view.get("headRefOid") or "").lower()
        print(f"checks passed: {check_commit(pr, sha, view.get('baseRefName') or 'main')}")
        return 0
    state = view.get("state")
    if state == "MERGED":
        print(f"merged {(view.get('mergeCommit') or {}).get('oid') or '(merge commit not reported)'}")
        return 0
    if state != "OPEN":
        raise Refused(f"{show(pr)} is closed without a merge")
    login = whoami()
    head, base = (view.get("headRefOid") or "").lower(), view.get("baseRefName") or "main"
    print(f"pull request: {show(pr)}, open, head {head}, base {base}")

    v = check_verdict(pr, head, contract, login)
    t = current_tier(contract, login)
    tier = t.value
    print(f"contract: {show(contract)}, {tier} tier ({t.where})")
    if v.outcome == "APPROVE" and RANK[v.tier] >= RANK[tier]:
        print(f"cleared: approved at the {v.tier} tier")
        if a.accepted:
            print("note: the verdict clears the commit, so the acceptance isn't recorded")
    elif a.accepted:
        accept(pr, head, v, t, a, login)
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
    return finish(pr, head, a)


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pr", required=True, help="the pull request: owner/repo#N or its URL")
    p.add_argument("--contract", help="the contract issue: owner/repo#N, its URL, or none")
    p.add_argument("--accepted", help="the commit the owner accepted at the pass limit")
    p.add_argument("--decision", help="the link to the pass-limit report the owner answered")
    p.add_argument("--reason", help="the owner's reason for accepting it")
    p.add_argument("--quick", action="store_true", help="merge a quick change, which has no issue and no review")
    p.add_argument("--shown", help="with --quick, the full commit id shown to the owner")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="run every check, post nothing and merge nothing")
    mode.add_argument("--checks-only", action="store_true", help="check only the head's required checks")
    a = p.parse_args()

    if a.shown is not None and not a.quick:
        p.error("--shown goes with --quick")
    if a.quick:
        if a.checks_only:
            p.error("--quick and --checks-only don't go together")
        if a.contract is not None:
            p.error("--quick takes no --contract: a quick change has no issue")
        if any(x is not None for x in (a.accepted, a.decision, a.reason)):
            p.error("--quick takes no --accepted, --decision or --reason: a quick change has no review")
        if a.shown is None:
            p.error("--quick needs --shown <the full commit id shown to the owner>")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", a.shown.strip()):
            p.error(f"--shown needs a full 40-character commit id, not {a.shown.strip()!r}")

    try:
        pr = key(*parse_ref(a.pr, None))
        contract = None
        if not a.checks_only and not a.quick:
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
        return merge_quick(pr, a) if a.quick else merge(pr, contract, a)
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
