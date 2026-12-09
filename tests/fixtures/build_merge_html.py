# /// script
# requires-python = ">=3.12"
# ///
"""Render the merge script's Markdown test cases with GitHub's own renderer.

    uv run tests/fixtures/build_merge_html.py

It sends each case to GitHub's Markdown API in comment mode (`gh api markdown
-f mode=gfm`), which renders text as GitHub renders an issue or pull request
comment, and writes tests/fixtures/merge-html.json: each case's Markdown and
the HTML GitHub returned. The merge script reads tier lines and the review
request's Contract field from that HTML, so the tests check it against what
GitHub really renders: indented code, long fences, lazy quote lines and
reference-style links included. It needs the network and a logged-in gh.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path


def sha(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()


HEAD, BASE = sha("head"), sha("base")  # the same commits tests/test_merge_script.py uses

CASES = {
    # Pass 1's F4: a raise that quotes the routine verdict in a code block, then in a quote.
    "raise-quoting-a-fenced-verdict": (
        "Tier: standard (raised from routine), because of this verdict:\n\n```text\nVerdict: APPROVE\n"
        f"Reviewed: acme/widgets#7 at {HEAD}\nTier: routine\n```\n\n> Tier: routine\n"
    ),
    # Pass 2's F4: the old wording in an indented code block, in a four-backtick fence around a
    # three-backtick example, and as a lazy line that continues a quote.
    "raise-quoting-indented-code": "Tier: standard\n\nThe old line was:\n\n    Tier: routine\n",
    "raise-quoting-a-long-fence": "Tier: standard\n\n````text\n```\nTier: routine\n```\n````\n",
    "raise-quoting-a-lazy-quote": "Tier: standard\n\n> The old line was:\nTier: routine\n",
    # Pass 2's F5: the Contract field as a reference-style link, defined below the request.
    "request-with-a-reference-link": (
        f"## Review request\n- Change: https://github.com/acme/widgets/pull/7\n- Base: {BASE}   Candidate: {HEAD}\n"
        "- Contract: [the merge check issue][contract], with its Context\n- Tier: standard\n"
        "- Verification: the tests.\n\n[contract]: https://github.com/acme/widgets/issues/5\n"
    ),
}


def main() -> int:
    out = {}
    for name, text in CASES.items():
        r = subprocess.run(["gh", "api", "markdown", "-f", "mode=gfm", "-f", "context=cli/cli", "-f", f"text={text}"],
                           capture_output=True, text=True, encoding="utf-8")
        if r.returncode != 0:
            print(f"error: {name}: {r.stderr.strip()}", file=sys.stderr)
            return 1
        out[name] = {"markdown": text, "html": r.stdout}
    path = Path(__file__).resolve().parent / "merge-html.json"
    path.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(out)} cases to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
