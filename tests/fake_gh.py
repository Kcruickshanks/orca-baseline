"""A stand-in for `gh api`, for testing deliver.py without the network.

State lives in the JSON file named by FAKE_GH_STATE. FAKE_GH_MODE picks the
behaviour of each POST:

- ok: record the post and print its URL.
- timeout-after-landing:<n>: on the n-th POST, record it, then hang.
- fail:<n>: on the n-th POST, fail with a server error, without recording it.
- reject:<n>: on the n-th POST, fail with a client error (HTTP 422), without recording it.
- timeout-without-landing:<n>: on the n-th POST, hang without recording it.
- fail:always-on-gadgets: every POST to a `gadgets` endpoint fails.
- Adding `,lookup-fails-from:<n>` makes the n-th GET and every later one fail.

A GET (a listing, as deliver.py makes to reconcile) prints each recorded post
for that endpoint as one JSON object per line, as `gh api --jq '.[] | {...}'`
would, and counts the read.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "api":
        print(f"fake gh: unsupported command {argv[:1]}", file=sys.stderr)
        return 2
    method, endpoint, fields = "GET", None, {}
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("-X", "--method"):
            method = argv[i + 1]
            i += 2
        elif a in ("-f", "--raw-field", "-F", "--field"):
            key, _, value = argv[i + 1].partition("=")
            if a in ("-F", "--field") and value.startswith("@"):
                value = Path(value[1:]).read_text(encoding="utf-8")
            fields[key] = value
            if method == "GET":
                method = "POST"
            i += 2
        elif a in ("--jq", "-q"):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            endpoint = endpoint or a
            i += 1
    state_path = Path(os.environ["FAKE_GH_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"posts": [], "reads": 0, "count": 0}
    modes = os.environ.get("FAKE_GH_MODE", "ok").split(",")
    mode = modes[0]
    lookup_fails_from = next((int(m.split(":")[1]) for m in modes if m.startswith("lookup-fails-from:")), None)

    def save() -> None:
        state_path.write_text(json.dumps(state), encoding="utf-8")

    if method == "GET":
        state["reads"] += 1
        save()
        if lookup_fails_from is not None and state["reads"] >= lookup_fails_from:
            print("HTTP 503: Service Unavailable", file=sys.stderr)
            return 1
        for p in state["posts"]:
            if p["endpoint"] == endpoint:
                print(json.dumps({"html_url": p["url"], "body": p["fields"].get("body", ""),
                                  "commit_id": p["fields"].get("commit_id")}))
        return 0

    state["count"] += 1
    n = state["count"]
    if mode == "fail:always-on-gadgets" and "gadgets" in endpoint:
        save()
        print("HTTP 502: Bad Gateway", file=sys.stderr)
        return 1
    if mode.startswith("fail:") and mode[5:].isdigit() and n == int(mode[5:]):
        save()
        print("HTTP 502: Bad Gateway", file=sys.stderr)
        return 1
    if mode.startswith("reject:") and n == int(mode.split(":")[1]):
        save()
        print("HTTP 422: Unprocessable Entity", file=sys.stderr)
        return 1
    if mode.startswith("timeout-without-landing:") and n == int(mode.split(":")[1]):
        save()
        time.sleep(30)  # the reply never comes, and nothing has landed yet
        return 1
    owner, repo, kind, number = endpoint.split("/")[1:5]
    pid = 1000 + len(state["posts"])
    if kind == "pulls":
        url = f"https://github.com/{owner}/{repo}/pull/{number}#pullrequestreview-{pid}"
    else:
        url = f"https://github.com/{owner}/{repo}/issues/{number}#issuecomment-{pid}"
    state["posts"].append({"endpoint": endpoint, "fields": fields, "url": url})
    save()
    if mode.startswith("timeout-after-landing:") and n == int(mode.split(":")[1]):
        time.sleep(30)
    print(url)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
