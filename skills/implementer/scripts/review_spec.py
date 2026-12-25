# /// script
# requires-python = ">=3.12"
# ///
"""Check a posted review request by the merge script's rules, then build what a reviewer is given from its file.

    uv run review_spec.py --pr <owner>/<repo>#<N> --contract <owner>/<repo>#<issue>
      --request <request.md> --posted <the posted comment's link> --out <spec.md>

Give --pr once for each pull request in the change, and `--contract none` for a
task with no issue. It writes the spec only if the merge script could later
accept the request: the comment holds the file's text, its Contract field names
this contract alone, its tier is the issue's current one, and its Change field
covers the pull requests given and names each one's head as its candidate. A
second Contract, Tier or Candidate that says something else refuses it too.
When it can't tell, it refuses, because a repost costs less than a review.

The spec is the request, word for word, under two lines: one tells the reviewer
which comment it was posted as, and the other holds an option for the reviewer's
collector, with that link and the request's SHA-256. The collector reads the
comment, and once it finds the same text there, shows a link to it instead of
repeating what the reviewer already has.

Exit codes: 0 wrote the spec, and only then; 1 refused, with the reason and the
next step on the last two lines; 2 help, a usage error or a file it can't use;
3 it couldn't read GitHub. Join the launch to it with &&. Except for help, it
first removes an earlier spec at --out, if the file is still exactly what this
script wrote. It never removes or replaces any other file, and posts nothing.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "reviewer" / "scripts"))
from common import comment_key, parse_ref, text_digest, utf8_output  # noqa: E402
from merge import (ISSUE_HREF, Key, Refused, Unknown, comment, contract_key, current_tier, key, norm, pr_view,  # noqa: E402
                   read_request, refs, rendered_lines, request_contract, request_tier, show, whoami)

# The Change field, how many pull requests it says it covers, and the template's fields that can follow its entries, in
# the rendered request. A label of any other name stays part of the Change field, so an entry can't drop out of it.
CHANGE = re.compile(r"[-*+]?[ \t]*Change[ \t]*:", re.IGNORECASE)
COUNT = re.compile(CHANGE.pattern + r"[*_ \t]*(\w+)\b[^.:;(]{0,30}?\b(?:pull requests|PRs)\b", re.IGNORECASE)
NUMBERS = {word: n for n, word in enumerate("one two three four five six seven eight nine ten".split(), 1)}
NEXT_FIELD = re.compile(r"[-*+]?[ \t]*(?:Previous candidate|Contract|Tier|Verification|Self-check|Known gaps"
                        r"|Changed outside Git|Report to|Review history)[ \t]*:", re.IGNORECASE)
# Each commit the request calls a candidate, whether or not the merge could read it: any word with a digit in it.
ANY_CANDIDATE = re.compile(r"(?:^[ \t]*(?:[-*+][ \t]+)?[*_]*(?i:candidate)|(?<![Pp]revious )\bCandidate)[*_]*[ \t]*:"
                           r"[*_ \t]*`?(\w*\d\w*)")
NEXT = ("don't start the reviewer. Fix what's wrong, post the request again if its text changed, and run this again "
        "with that comment's link")


def check(request: str, link: str, prs: dict[Key, Key], contract: Key | None) -> None:
    """Refuse unless the comment holds this request, and says what the merge will need, once and without contradiction."""
    login = whoami()
    found, _ = comment(link, "the posted request", login, set(prs))
    body, said = found.get("body") or "", f"the review request, {link},"
    if text_digest(body) != text_digest(request):
        raise Refused(f"the posted request, {link}, isn't the text in the request file")
    lines = rendered_lines(found, "the review request")
    check_coverage(lines, said, prs)

    current, heads = current_tier(contract, login), {}
    for pr in prs.values():
        candidate, tier = read_request(found, contract, pr)
        head = (pr_view(*pr).get("headRefOid") or "").lower()
        if candidate != head:
            raise Refused(f"{said} names {candidate} as {show(pr)}'s candidate, but the head is {head}")
        if tier != current.value:
            raise Refused(f"{said} names the {tier} tier, but the current tier is {current.value} ({current.where})")
        heads[norm(pr)] = head
        print(f"review request: contract {show(contract)}, {tier} tier, {show(pr)} at {candidate}")

    # The merge reads one value of each field, so any other one would reach only the reviewer. Its readers find them
    # all when they're given one line at a time.
    for line in lines:
        named = request_contract([line])
        if named != "missing" and (isinstance(named, str) or norm(named) != norm(contract)):
            raise Refused(f"{said} has another Contract: line, {line[0][:60]!r}, that doesn't name {show(contract)}")
    if len({tier for line in body.splitlines() if (tier := request_tier(line))}) > 1:
        raise Refused(f"{said} names more than one tier")
    for line in body.splitlines():
        about = [heads[k] for k in heads if k in refs(line) or len(heads) == 1]
        for commit in ANY_CANDIDATE.findall(line):
            if not about or not all(head.startswith(commit.lower()) for head in about):
                raise Refused(f"{said} names {commit} as a candidate on a line that doesn't link the pull request it's "
                              "the head of")


def check_coverage(lines: list[tuple[str, list[str]]], said: str, prs: dict[Key, Key]) -> None:
    """Refuse unless the Change field, up to the template's next field, covers no pull request the command leaves out."""
    inside, seen, extra, counts = False, False, set(), []
    for text, links in lines:
        if CHANGE.match(text):
            inside = seen = True
        elif NEXT_FIELD.match(text):
            inside = False
        if inside:
            issues = {norm(key(*m.groups())) for href in links if (m := ISSUE_HREF.fullmatch(href))}
            extra |= {k for part in (text, *links) for k in refs(part)} - issues - set(prs)
            counts += [m[1]] if (m := COUNT.match(text)) else []
    if not seen:
        raise Refused(f"{said} has no Change: field")
    if extra:
        raise Refused(f"{said} names {', '.join(sorted(map(show, extra)))}, but no --pr does. If it's only context, move "
                      "it below the Contract field")
    for count in counts:
        if (int(count) if count.isdigit() else NUMBERS.get(count.lower())) != len(prs):
            raise Refused(f"{said} covers {count} pull requests, but the command lists {len(prs)}")


def spec_text(link: str, request: str) -> str:
    return (f"Run the reviewer skill on this review request, posted at {link}.\n"
            f"Collector option: --given-request {link} {text_digest(request)}\n\n{request}")


def clear_earlier_spec(argv: list[str]) -> None:
    """Remove the spec an earlier run left at --out, however the rest of the command reads.

    Only a file that still holds the text this script wrote is removed, and never the request file.
    """
    def values(option: str) -> list[Path]:
        pairs = [value for name, value in zip(argv, argv[1:]) if name == option]
        return [p for p in map(Path, pairs + [a.partition("=")[2] for a in argv if a.startswith(f"{option}=")]) if p.is_file()]

    for path in values("--out"):
        text = path.read_bytes().decode("utf-8", "replace")
        link = re.search(r"posted at (\S+)\.\n", text)
        if link and text == spec_text(link[1], text.partition("\n\n")[2]) and not any(
                path.samefile(request) for request in values("--request")):
            path.unlink()


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                allow_abbrev=False)
    p.add_argument("--pr", action="append", required=True, help="a pull request in the change: owner/repo#N or its URL")
    p.add_argument("--contract", required=True, help="the contract issue: owner/repo#N, its URL, or none")
    p.add_argument("--request", type=Path, required=True, help="the file the review request was posted from")
    p.add_argument("--posted", required=True, help="the link `gh pr comment` printed for it")
    p.add_argument("--out", type=Path, required=True, help="where to write the spec, for worker-start's --spec-file")
    if {"-h", "--help"} & set(sys.argv[1:]):
        p.print_help()
        return 2  # not argparse's 0, which would let a joined worker-start run
    try:
        clear_earlier_spec(sys.argv[1:])  # before anything can fail, a mistyped option included
    except OSError as e:
        print(f"error: couldn't remove the earlier spec, so don't start a reviewer from it: {e}", file=sys.stderr)
        return 2
    a = p.parse_args()
    if a.out.exists():
        print(f"error: {a.out} isn't an earlier spec, so it was left as it is; name another file for --out",
              file=sys.stderr)
        return 2

    link = a.posted.strip()
    if not comment_key(link):
        print(f"error: {link!r} isn't a link to a comment", file=sys.stderr)
        return 2
    try:
        named = [key(*parse_ref(ref, None)) for ref in a.pr]
        contract = contract_key(a.contract, named[0])
        request = a.request.read_bytes().decode("utf-8")
    except SystemExit as e:
        print(e.code, file=sys.stderr)
        return 2
    except (OSError, UnicodeDecodeError) as e:
        print(f"error: couldn't read {a.request}: {e}", file=sys.stderr)
        return 2
    if not request.strip():
        print(f"error: {a.request} is empty", file=sys.stderr)
        return 2

    try:
        check(request, link, {norm(pr): pr for pr in named}, contract)
    except Refused as e:
        print(f"refused: {e.reason}")
        print(f"next: {NEXT}")
        return 1
    except Unknown as e:
        print(f"unknown: {e}")
        print("next: don't start the reviewer. Run this again")
        return 3
    part = None  # written whole to a new file of its own first, so a write cut short leaves no spec either
    try:
        with tempfile.NamedTemporaryFile(dir=a.out.parent, prefix=f"{a.out.name}.", delete=False) as f:
            part = Path(f.name)
            f.write(spec_text(link, request).encode("utf-8"))
        os.replace(part, a.out)
    except OSError as e:
        if part:
            part.unlink(missing_ok=True)
        print(f"error: couldn't write {a.out}: {e}", file=sys.stderr)
        return 2
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
