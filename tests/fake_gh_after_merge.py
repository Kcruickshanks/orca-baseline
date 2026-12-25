"""A stand-in for `gh`, for testing the handoff skill's start_after_merge.py without the network.

It answers one call itself, the GraphQL query for what closed an issue, and hands the rest to the fakes beside it:
workflow runs and AGENTS.md to fake_gh_merge.py, and issues, comments and labels to fake_gh_start.py. All three share
the JSON file named by FAKE_GH_STATE, whose other keys those two describe. This one adds:

- closers: "<owner>/<repo>#<N>" -> what closed the issue each time, oldest first, as GitHub's ClosedEvent.closer: null
  for a person, {"__typename": "Commit"}, or a pull request with the fields the query asks for.
- fail: {"closer": true} makes the next such query fail.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import fake_gh_merge
import fake_gh_start


def closed_by(argv: list[str]) -> int:
    path = Path(os.environ["FAKE_GH_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state["log"].append(argv)
    failing = state["fail"].pop("closer", None)
    path.write_text(json.dumps(state, indent=1), encoding="utf-8")
    if failing:
        return fake_gh_start.fail("HTTP 502: Bad Gateway")
    fields = dict(v.partition("=")[::2] for flag, v in zip(argv, argv[1:]) if flag in ("-f", "-F"))
    if "CLOSED_EVENT" not in fields["query"]:
        return fake_gh_start.fail("fake gh: unsupported GraphQL query")
    ref = f"{fields['owner']}/{fields['name']}#{fields['number']}"
    issue = fake_gh_start.find(state["issues"], ref)
    if issue is None:
        print(json.dumps({"data": {"repository": {"issue": None}}}))
        return fake_gh_start.fail(f"gh: Could not resolve to an Issue with the number of {fields['number']}.")
    nodes = [{"closer": c} for c in fake_gh_start.find(state["closers"], ref, [])[-1:]]
    print(json.dumps({"data": {"repository": {"issue": {"state": issue["state"].upper(),
                                                        "timelineItems": {"nodes": nodes}}}}}))
    return 0


def main(argv: list[str]) -> int:
    if argv[:2] == ["api", "graphql"]:
        return closed_by(argv)
    if any("/contents/" in a or "/actions/" in a for a in argv):
        return fake_gh_merge.main(argv)
    return fake_gh_start.main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
