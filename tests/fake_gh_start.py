"""A stand-in for `gh`, for testing the handoff skill's start.py without the network.

State lives in the JSON file named by FAKE_GH_STATE, which the tests build:

- user: the logged-in account, which `gh api user` reports.
- now: the created_at of a comment posted through the fake.
- issues: "<owner>/<repo>#<N>" -> {state, title, labels (names), pull_request (true for a pull request), body}.
  `gh issue list --repo <repo> --label <name> --state open --search "sort:created-asc" --limit <n> --json
  number,title` lists the open issues with that label, oldest (lowest number) first, as a claim queries them.
- comments: "<owner>/<repo>#<N>" -> comments as the REST API lists them: {id, user, body, created_at, html_url}.
- next_id: the id the next posted comment gets.
- page_cap: the most items GitHub serves per page (100); a test lowers it to spread a listing over pages. A
  listing serves the page its `page` and `per_page` ask for (30 by default), and only `gh api --paginate`
  reads the pages after it.
- fail: one failure per kind of call, each used up when it fires:
  - "post": "error" fails without landing; "lost" lands, then fails, as a lost reply does.
  - "patch": "error" fails without saving.
  - "label": "error" fails with HTTP 502, without removing the label; "lost" removes it, then fails; "taken" finds
    it gone, as when another session claims it just before.
  - "queue": "error" fails the next `gh issue list`; any other text is what that call prints.
  - "delete": "error" fails without deleting.
  - "read": <n> makes the n-th comment listing, and every later one, fail; "read_once": <n> only the n-th.
- rival: a comment the fake adds to an issue right after the next POST lands, as another session's start
  would: {"issue": "<owner>/<repo>#<N>", "body": ..., "created_at": ...}.

Every call is appended to "log". A listing called with --jq prints one JSON object per line, as gh does.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


def find(mapping: dict, k: str, default=None):
    """GitHub ignores case in owner and repository names, so the fake does too."""
    return next((v for kk, v in mapping.items() if kk.lower() == k.lower()), default)


def fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def emit(items, as_lines: bool) -> int:
    if as_lines:
        for item in items:
            print(json.dumps(item))
    else:
        print(json.dumps(items))
    return 0


def pages(state: dict, items: list, query: dict, paginate: bool) -> list:
    """The items GitHub serves: one page, or with --paginate that page and every one after it."""
    size = min(int(query.get("per_page", ["30"])[0]), state.get("page_cap", 100))
    first = int(query.get("page", ["1"])[0])
    start = (first - 1) * size
    return items[start:] if paginate else items[start:start + size]


def comment_url(state: dict, issue_key: str, comment_id: int) -> str:
    repo, number = issue_key.split("#")
    issue = find(state["issues"], issue_key) or {}
    kind = "pull" if issue.get("pull_request") else "issues"
    return f"https://github.com/{repo}/{kind}/{number}#issuecomment-{comment_id}"


def all_comments(state: dict):
    for issue_key, items in state["comments"].items():
        for item in items:
            yield issue_key, items, item


def api_command(state: dict, argv: list[str]) -> int:
    method, endpoint, fields, jq, paginate = "GET", None, {}, None, False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-X", "--method"):
            method = argv[i + 1]
            i += 2
        elif a in ("-f", "--raw-field", "-F", "--field"):
            k, _, v = argv[i + 1].partition("=")
            if a in ("-F", "--field") and v.startswith("@"):
                v = Path(v[1:]).read_text(encoding="utf-8")
            fields[k] = v
            i += 2
        elif a in ("-H", "--header"):
            i += 2
        elif a in ("--jq", "-q"):
            jq = argv[i + 1]
            i += 2
        elif a == "--paginate":
            paginate = True
            i += 1
        elif a.startswith("-"):
            return fail(f"fake gh: unsupported flag {a}")
        else:
            if endpoint is not None:
                return fail(f"fake gh: two endpoints, {endpoint} and {a}")
            endpoint = a
            i += 1
    if endpoint == "user":
        print(state["user"] if jq == ".login" else json.dumps({"login": state["user"]}))
        return 0
    url = urlsplit(endpoint)
    query = parse_qs(url.query)
    parts = url.path.strip("/").split("/")
    if parts[0] != "repos" or len(parts) < 4:
        return fail(f"fake gh: every call must name its repo, not {endpoint}")
    repo, rest = f"{parts[1]}/{parts[2]}", parts[3:]
    lines = jq is not None
    fails = state["fail"]

    if rest[0] != "issues":
        return fail(f"fake gh: unsupported endpoint {endpoint}")

    # repos/<repo>/issues?state=open: the issues and pull requests, as GitHub lists them.
    if rest == ["issues"] and method == "GET":
        wanted = query.get("state", ["open"])[0]
        listed = []
        for key, issue in sorted(state["issues"].items(), key=lambda kv: int(kv[0].split("#")[1])):
            if key.split("#")[0].lower() != repo.lower() or (wanted != "all" and issue["state"] != wanted):
                continue
            number = int(key.split("#")[1])
            item = {"number": number, "title": issue.get("title", ""), "state": issue["state"],
                    "labels": [{"name": n} for n in issue.get("labels", [])],
                    "comments": len(find(state["comments"], key, [])),
                    "html_url": f"https://github.com/{repo}/issues/{number}"}
            if issue.get("pull_request"):
                item["pull_request"] = {"url": f"https://api.github.com/repos/{repo}/pulls/{number}"}
            listed.append(item)
        return emit(pages(state, listed, query, paginate), lines)

    # repos/<repo>/issues/comments/<id>: one comment, to edit or delete.
    if rest[:2] == ["issues", "comments"] and len(rest) == 3:
        for issue_key, items, item in all_comments(state):
            if str(item["id"]) != rest[2] or issue_key.split("#")[0].lower() != repo.lower():
                continue
            if method == "PATCH":
                if fails.pop("patch", None):
                    return fail("HTTP 502: Bad Gateway")
                item["body"] = fields.get("body", item["body"])
                print(json.dumps(item))
                return 0
            if method == "DELETE":
                if fails.pop("delete", None):
                    return fail("HTTP 502: Bad Gateway")
                items.remove(item)
                return 0
            print(json.dumps(item))
            return 0
        return fail("gh: Not Found (HTTP 404)")

    issue_key = f"{repo}#{rest[1]}"
    issue = find(state["issues"], issue_key)
    if issue is None:
        return fail("gh: Not Found (HTTP 404)")
    issue_key = next(k for k in state["issues"] if k.lower() == issue_key.lower())

    # repos/<repo>/issues/<N>
    if len(rest) == 2 and method == "GET":
        number = int(rest[1])
        item = {"number": number, "title": issue.get("title", ""), "state": issue["state"],
                "body": issue.get("body", ""), "labels": [{"name": n} for n in issue.get("labels", [])],
                "comments": len(state["comments"].get(issue_key, [])),
                "html_url": f"https://github.com/{repo}/{'pull' if issue.get('pull_request') else 'issues'}/{number}"}
        if issue.get("pull_request"):
            item["pull_request"] = {"url": f"https://api.github.com/repos/{repo}/pulls/{number}"}
        print(json.dumps(item))
        return 0

    # repos/<repo>/issues/<N>/comments
    if rest[2:] == ["comments"]:
        if method == "GET":
            state["reads"] = state.get("reads", 0) + 1
            if fails.get("read") is not None and state["reads"] >= fails["read"]:
                return fail("HTTP 502: Bad Gateway")
            if fails.get("read_once") == state["reads"]:
                return fail("HTTP 502: Bad Gateway")
            return emit(pages(state, state["comments"].get(issue_key, []), query, paginate), lines)
        if method == "POST":
            mode = fails.pop("post", None)
            if mode == "error":
                return fail("HTTP 502: Bad Gateway")
            state["next_id"] += 1
            item = {"id": state["next_id"], "user": {"login": state["user"]}, "body": fields.get("body", ""),
                    "created_at": state["now"], "html_url": comment_url(state, issue_key, state["next_id"])}
            state["comments"].setdefault(issue_key, []).append(item)
            rival = state.pop("rival", None)
            if rival:
                state["next_id"] += 1
                target = next(k for k in state["issues"] if k.lower() == rival["issue"].lower())
                state["comments"].setdefault(target, []).append({
                    "id": state["next_id"], "user": {"login": state["user"]}, "body": rival["body"],
                    "created_at": rival["created_at"], "html_url": comment_url(state, target, state["next_id"])})
            if mode == "lost":
                return fail("HTTP 502: Bad Gateway")
            print(json.dumps(item))
            return 0

    # repos/<repo>/issues/<N>/labels/<name>
    if rest[2:3] == ["labels"] and len(rest) == 4 and method == "DELETE":
        name = unquote(rest[3])
        mode = fails.pop("label", None)
        if mode == "error":
            return fail("HTTP 502: Bad Gateway")
        if mode == "taken":
            issue["labels"].remove(name)
        if name not in issue.get("labels", []):
            return fail("gh: Label does not exist (HTTP 404)")
        issue["labels"].remove(name)
        if mode == "lost":
            return fail("HTTP 502: Bad Gateway")
        print(json.dumps([{"name": n} for n in issue["labels"]]))
        return 0

    return fail(f"fake gh: unsupported {method} {endpoint}")


def issue_list(state: dict, argv: list[str]) -> int:
    """gh issue list, with only the flags a claim's query uses."""
    opts = dict(zip(argv[::2], argv[1::2]))
    if len(argv) % 2 or set(opts) - {"--repo", "--label", "--state", "--search", "--limit", "--json"}:
        return fail(f"fake gh: unsupported issue list {argv}")
    if "--repo" not in opts or opts.get("--search", "sort:created-asc") != "sort:created-asc":
        return fail("fake gh: issue list needs --repo, and sorts only by sort:created-asc")
    broken = state["fail"].pop("queue", None)
    if broken == "error":
        return fail("HTTP 502: Bad Gateway")
    if broken is not None:
        print(broken)
        return 0
    found = []
    for key, issue in sorted(state["issues"].items(), key=lambda kv: int(kv[0].split("#")[1])):
        if (key.split("#")[0].lower() != opts["--repo"].lower() or issue.get("pull_request")
                or issue["state"] != opts.get("--state", "open")
                or ("--label" in opts and opts["--label"] not in issue.get("labels", []))):
            continue
        found.append({"number": int(key.split("#")[1]), "title": issue.get("title", "")})
    fields = opts.get("--json", "number,title").split(",")
    print(json.dumps([{k: item[k] for k in fields} for item in found[:int(opts.get("--limit", "30"))]]))
    return 0


def main(argv: list[str]) -> int:
    path = Path(os.environ["FAKE_GH_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state["log"].append(argv)
    try:
        if argv[:1] == ["api"]:
            return api_command(state, argv[1:])
        if argv[:2] == ["issue", "list"]:
            return issue_list(state, argv[2:])
        return fail(f"fake gh: unsupported command {argv[:1]}")
    finally:
        path.write_text(json.dumps(state, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
