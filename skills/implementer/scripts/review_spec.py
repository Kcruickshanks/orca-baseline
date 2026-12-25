# /// script
# requires-python = ">=3.12"
# ///
"""Build what a reviewer is given from the review request's own file.

    uv run review_spec.py --request <request.md> --posted <the posted comment's link> --out <spec.md>

The spec is the request, word for word, under two lines: one tells the reviewer
which comment it was posted as, and the other holds an option for the reviewer's
collector, with that link and the request's SHA-256. The collector reads the
comment, and once it finds the same text there, shows a link to it instead of
repeating what the reviewer already has.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "reviewer" / "scripts"))
from common import comment_key, text_digest, utf8_output  # noqa: E402


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--request", type=Path, required=True, help="the file the review request was posted from")
    p.add_argument("--posted", required=True, help="the link `gh pr comment` printed for it")
    p.add_argument("--out", type=Path, required=True, help="where to write the spec, for worker-start's --spec-file")
    a = p.parse_args()

    link = a.posted.strip()
    if not comment_key(link):
        print(f"error: {link!r} isn't a link to a comment", file=sys.stderr)
        return 2
    request = a.request.read_bytes().decode("utf-8")
    if not request.strip():
        print(f"error: {a.request} is empty", file=sys.stderr)
        return 2
    spec = (f"Run the reviewer skill on this review request, posted at {link}.\n"
            f"Collector option: --given-request {link} {text_digest(request)}\n\n{request}")
    a.out.write_bytes(spec.encode("utf-8"))
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
