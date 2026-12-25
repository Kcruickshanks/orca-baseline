# /// script
# requires-python = ">=3.12"
# ///
"""Check a posted review request by the merge script's rules, then build what a reviewer is given from its file.

    uv run review_spec.py --pr <owner>/<repo>#<N> --contract <owner>/<repo>#<issue>
      --request <request.md> --posted <the posted comment's link> --out <spec.md>

Give --pr once for each pull request in the change, and `--contract none` for a
task with no issue. It writes the spec only if the merge script could later
accept the request: the comment holds the file's text, its Contract field names
this contract alone, its tier is the issue's current one, and it names each
pull request's head as its candidate, and no other pull request's.

The spec is the request, word for word, under two lines: one tells the reviewer
which comment it was posted as, and the other holds an option for the reviewer's
collector, with that link and the request's SHA-256. The collector reads the
comment, and once it finds the same text there, shows a link to it instead of
repeating what the reviewer already has.

Exit codes: 0 wrote the spec; 1 refused, with the reason and the next step on
the last two lines; 2 a usage error or a file it can't use; 3 it couldn't read
GitHub. It removes an earlier file at --out first, so any exit but 0 leaves no
spec to launch a reviewer from. It posts nothing.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "reviewer" / "scripts"))
from common import comment_key, parse_ref, text_digest, utf8_output  # noqa: E402
from merge import (CANDIDATE, Key, Refused, Unknown, comment, contract_key, current_tier, key, norm,  # noqa: E402
                   pr_view, read_request, refs, show, whoami)

NEXT = ("don't start the reviewer. Fix what's wrong, post the request again if its text changed, and run this again "
        "with that comment's link")


def check(request: str, link: str, prs: dict[Key, Key], contract: Key | None) -> None:
    """Refuse unless the comment holds this request, and the merge's own readers find what the merge will need."""
    login = whoami()
    found, _ = comment(link, "the posted request", login, set(prs))
    body = found.get("body") or ""
    if text_digest(body) != text_digest(request):
        raise Refused(f"the posted request, {link}, isn't the text in the request file")
    if extra := {k for line in body.splitlines() if CANDIDATE.search(line) for k in refs(line)} - set(prs):
        raise Refused(f"the review request, {link}, names a candidate for {', '.join(sorted(map(show, extra)))}, "
                      "but no --pr does")
    current = current_tier(contract, login)
    for pr in prs.values():
        candidate, tier = read_request(found, contract, pr)
        head = (pr_view(*pr).get("headRefOid") or "").lower()
        if candidate != head:
            raise Refused(f"the review request, {link}, names {candidate} as {show(pr)}'s candidate, but the head is {head}")
        if tier != current.value:
            raise Refused(f"the review request, {link}, names the {tier} tier, but the current tier is {current.value} "
                          f"({current.where})")
        print(f"review request: contract {show(contract)}, {tier} tier, {show(pr)} at {candidate}")


def main() -> int:
    utf8_output()
    # Remove an earlier spec before anything can fail, a mistyped option included.
    files = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    files.add_argument("--request", type=Path, help="the file the review request was posted from")
    files.add_argument("--out", type=Path, help="where to write the spec, for worker-start's --spec-file")
    known, _ = files.parse_known_args()
    try:
        if known.out and known.out.exists():
            if known.request and known.request.exists() and known.out.samefile(known.request):
                print("error: --out is the request file", file=sys.stderr)
                return 2
            known.out.unlink()
    except OSError as e:
        print(f"error: couldn't remove the earlier spec, so don't start a reviewer from it: {e}", file=sys.stderr)
        return 2

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                parents=[files], allow_abbrev=False)
    p.add_argument("--pr", action="append", required=True, help="a pull request in the change: owner/repo#N or its URL")
    p.add_argument("--contract", required=True, help="the contract issue: owner/repo#N, its URL, or none")
    p.add_argument("--posted", required=True, help="the link `gh pr comment` printed for the request")
    a = p.parse_args()
    if a.request is None or a.out is None:
        p.error("--request and --out are required")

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
    spec = (f"Run the reviewer skill on this review request, posted at {link}.\n"
            f"Collector option: --given-request {link} {text_digest(request)}\n\n{request}")
    part = None  # written whole to a new file of its own first, so a write cut short leaves no spec either
    try:
        with tempfile.NamedTemporaryFile(dir=a.out.parent, prefix=f"{a.out.name}.", delete=False) as f:
            part = Path(f.name)
            f.write(spec.encode("utf-8"))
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
