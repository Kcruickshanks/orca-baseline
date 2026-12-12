"""A stand-in for `gh`, for testing the implementer's merge.py without the network.

State lives in the JSON file named by FAKE_GH_STATE, which the tests build:

- user: the logged-in account, which `gh api user` reports.
- prs: "<owner>/<repo>#<N>" -> {state, head, base, merge_commit}, served by
  `gh pr view` with the link spelled as the key spells the repo, as GitHub
  spells it whatever case the call used (`--jq .url` prints just the link),
  and for quick
  mode: title, labels (names), closes (issue URLs, as closingIssuesReferences),
  commits ({sha, message}, served whole by pulls/<N>/commits, up to 250, and cut
  as GitHub's GraphQL cuts them by `gh pr view --json commits`), files (as
  pulls/<N>/files lists them), and commit_count and changed_files, which
  pulls/<N> reports and which default to the lengths of those lists.
- reviews, comments: "<owner>/<repo>#<N>" -> a list of review or comment objects,
  as the REST API returns them. Comments cover issues and pull requests alike.
- issues: "<owner>/<repo>#<N>" -> an issue object; its "last_edited_at" is what
  the GraphQL query for the body's last edit returns.
- files: "<owner>/<repo>@<ref>:<path>" -> the file's text.
- runs: "<owner>/<repo>" -> workflow runs, each with "attempts": {"<n>": [jobs]}.
- check_runs, statuses: "<owner>/<repo>@<sha>" -> lists.
- fail: {"checks": true} makes every runs, check-runs and status call fail;
  {"merge": "lost-reply"} makes the merge land, then fail, and the next
  `gh pr view` fail too; {"user": true} makes `gh api user` fail.
- now: the created_at of a comment posted through the fake.

Every call is appended to "log", so tests can see what was posted or merged.
A listing called with --jq prints one JSON object per line, as gh does. Issues
and comments carry body_html only when the call asks for GitHub's full media
type, with `-H "Accept: application/vnd.github.full+json"`, as GitHub does.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def find(mapping: dict, k: str, default=None):
    """GitHub ignores case in owner and repository names, so the fake does too."""
    return next((v for kk, v in mapping.items() if kk.lower() == k.lower()), default)


FULL = re.compile(r"accept[ \t]*:[ \t]*application/vnd\.github(?:\.v3)?\.full\+json[ \t]*", re.IGNORECASE)


def rendered(item: dict) -> dict:
    """The item with body_html, as GitHub sends it for the full media type.

    A test can give the real HTML GitHub rendered, from tests/fixtures/merge-html.json.
    An empty body renders as null, as GitHub sends it for octocat/Hello-World#11889.
    Otherwise this stands in for GitHub's renderer on plain text: one paragraph, a line
    per <br>, with Markdown links and bare GitHub links made into anchors. It knows
    nothing of code blocks or quotes, which only the real fixtures cover.
    """
    if "body_html" in item:
        return item
    if item.get("body") is None:
        return {**item, "body_html": None}
    lines = []
    for line in (item.get("body") or "").splitlines():
        line = html.escape(line, quote=False)
        line = re.sub(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', line)
        line = re.sub(r'(?<![">])(https?://github\.com/[^\s<)"]+)', r'<a href="\1">\1</a>', line)
        lines.append(line)
    return {**item, "body_html": "<p>" + "<br>\n".join(lines) + "</p>\n"}


def media(item: dict, full: bool) -> dict:
    """The item as GitHub sends it: with body_html for the full media type, and without it otherwise."""
    return rendered(item) if full else {k: v for k, v in item.items() if k != "body_html"}


def graphql_commit(commit: dict) -> dict:
    """A commit as `gh pr view --json commits` sends it, from GitHub's GraphQL API.

    GitHub cuts a subject line longer than 72 characters after its 69th, ending the
    headline with an ellipsis and starting the body with one, as PR #80's head
    commit showed: "...closing keywo…" and "…rds (#66)".
    """
    subject, _, body = commit["message"].partition("\n")
    body = body.lstrip("\n")
    if len(subject) > 72:
        subject, body = subject[:69] + "…", "…" + subject[69:] + ("\n\n" + body if body else "")
    return {"oid": commit["sha"], "messageHeadline": subject, "messageBody": body}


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


def pr_command(state: dict, argv: list[str]) -> int:
    sub, number = argv[0], argv[1]
    opts = {argv[i]: argv[i + 1] for i in range(2, len(argv) - 1) if argv[i].startswith("--") and not argv[i + 1].startswith("--")}
    if "--repo" not in opts:
        return fail("fake gh: every pr command must name its repo")
    pr = find(state["prs"], f"{opts['--repo']}#{number}")
    if pr is None:
        return fail("GraphQL: Could not resolve to a PullRequest (repository.pullRequest)")
    if sub == "view":
        if state["fail"].pop("view_once", False):
            return fail("HTTP 502: Bad Gateway")
        # GitHub spells the link as the repo is named, however the call spelled it.
        named = next(k for k in state["prs"] if k.lower() == f"{opts['--repo']}#{number}".lower())
        url = f"https://github.com/{named.replace('#', '/pull/')}"
        if opts.get("--jq") == ".url":
            print(url)
            return 0
        view = {
            "state": pr["state"],
            "headRefOid": pr["head"],
            "baseRefName": pr["base"],
            "mergeCommit": {"oid": pr["merge_commit"]} if pr.get("merge_commit") else None,
            "url": url,
            "title": pr.get("title", ""),
            "labels": [{"name": n} for n in pr.get("labels", [])],
            "closingIssuesReferences": [{"url": u, "number": int(u.rsplit("/", 1)[1])} for u in pr.get("closes", [])],
            "changedFiles": pr.get("changed_files", len(pr.get("files", []))),
            "commits": [graphql_commit(c) for c in pr.get("commits", [])],
        }
        print(json.dumps({k: view[k] for k in opts["--json"].split(",")}))
        return 0
    if sub == "merge":
        if "--squash" not in argv:
            return fail("fake gh: merge without --squash")
        if pr["state"] != "OPEN":
            return fail(f"X Pull request {opts['--repo']}#{number} was already merged or closed")
        if opts.get("--match-head-commit") != pr["head"]:
            return fail("GraphQL: Head branch was modified. Review and try the merge again. (mergePullRequest)")
        pr["state"] = "MERGED"
        pr["merge_commit"] = hashlib.sha1(f"merge of {pr['head']}".encode()).hexdigest()
        if state["fail"].get("merge") == "lost-reply":
            state["fail"]["view_once"] = True
            return fail("HTTP 502: Bad Gateway")
        print(f"Squashed and merged pull request {opts['--repo']}#{number}")
        return 0
    return fail(f"fake gh: unsupported pr command {sub}")


def api_command(state: dict, argv: list[str]) -> int:
    method, endpoint, fields, jq, headers = "GET", None, {}, None, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-X", "--method"):
            method = argv[i + 1]
            i += 2
        elif a in ("-f", "--raw-field", "-F", "--field"):
            k, _, v = argv[i + 1].partition("=")
            fields[k] = v
            i += 2
        elif a in ("-H", "--header"):
            headers.append(argv[i + 1])
            i += 2
        elif a in ("--jq", "-q"):
            jq = argv[i + 1]
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            endpoint = endpoint or a
            i += 1
    if endpoint == "user":
        if state["fail"].get("user"):
            return fail("HTTP 502: Bad Gateway")
        print(state["user"] if jq == ".login" else json.dumps({"login": state["user"]}))
        return 0
    if endpoint == "graphql":
        issue = find(state["issues"], f"{fields.get('owner')}/{fields.get('name')}#{fields.get('number')}")
        if issue is None or "lastEditedAt" not in fields.get("query", ""):
            return fail("fake gh: unsupported GraphQL query")
        print(json.dumps({"data": {"repository": {"issue": {"lastEditedAt": issue.get("last_edited_at")}}}}))
        return 0
    url = urlsplit(endpoint)
    query = parse_qs(url.query)
    parts = url.path.strip("/").split("/")
    if parts[0] != "repos" or len(parts) < 4:
        return fail(f"fake gh: unsupported endpoint {endpoint}")
    repo, rest = f"{parts[1]}/{parts[2]}", parts[3:]
    lines = jq is not None
    full = any(FULL.fullmatch(h) for h in headers)

    if method == "POST":
        if rest[0] == "issues" and rest[2:] == ["comments"]:
            state["next_id"] += 1
            target = f"{repo}#{rest[1]}"
            kind = "pull" if find(state["prs"], target) else "issues"
            item = {
                "id": state["next_id"],
                "user": {"login": state["user"]},
                "body": fields.get("body", ""),
                "created_at": state["now"],
                "html_url": f"https://github.com/{repo}/{kind}/{rest[1]}#issuecomment-{state['next_id']}",
            }
            target = next((k for k in state["comments"] if k.lower() == target.lower()), target)
            state["comments"].setdefault(target, []).append(item)
            print(item["html_url"] if jq == ".html_url" else json.dumps(item))
            return 0
        return fail(f"fake gh: unsupported POST {endpoint}")

    if rest[0] in ("actions", "commits") and state["fail"].get("checks"):
        return fail("HTTP 503: Service Unavailable")
    if rest[0] == "pulls" and rest[2:] == ["reviews"]:
        return emit(find(state["reviews"], f"{repo}#{rest[1]}", []), lines)
    if rest[0] == "pulls" and rest[2:] in (["files"], ["commits"], []):
        pr = find(state["prs"], f"{repo}#{rest[1]}")
        if pr is None:
            return fail("gh: Not Found (HTTP 404)")
        if rest[2:] == ["files"]:
            return emit(pr.get("files", []), lines)
        if rest[2:] == ["commits"]:  # GitHub lists at most 250, each with its whole message
            return emit([{"sha": c["sha"], "commit": {"message": c["message"]}}
                         for c in pr.get("commits", [])[:250]], lines)
        print(json.dumps({"commits": pr.get("commit_count", len(pr.get("commits", []))),
                          "changed_files": pr.get("changed_files", len(pr.get("files", [])))}))
        return 0
    if rest[:2] == ["issues", "comments"]:
        for items in state["comments"].values():
            for item in items:
                if str(item["id"]) == rest[2]:
                    print(json.dumps(media(item, full)))
                    return 0
        return fail("gh: Not Found (HTTP 404)")
    if rest[0] == "issues" and rest[2:] == ["comments"]:
        return emit([media(c, full) for c in find(state["comments"], f"{repo}#{rest[1]}", [])], lines)
    if rest[0] == "issues" and len(rest) == 2:
        issue = find(state["issues"], f"{repo}#{rest[1]}")
        if issue is None:
            return fail("gh: Not Found (HTTP 404)")
        print(json.dumps(media(issue, full)))
        return 0
    if rest[0] == "contents":
        text = find(state["files"], f"{repo}@{query['ref'][0]}:{'/'.join(rest[1:])}")
        if text is None:
            return fail("gh: Not Found (HTTP 404)")
        print(json.dumps({"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}))
        return 0
    if rest == ["actions", "runs"]:
        runs = [
            {k: v for k, v in r.items() if k != "attempts"}
            for r in find(state["runs"], repo, [])
            if r["head_sha"] == query["head_sha"][0] and ("event" not in query or r["event"] == query["event"][0])
        ]
        return emit(runs, lines)
    if rest[:2] == ["actions", "runs"] and rest[3:4] == ["attempts"] and rest[5:] == ["jobs"]:
        for r in find(state["runs"], repo, []):
            if str(r["id"]) == rest[2]:
                return emit(r["attempts"].get(rest[4], []), lines)
        return fail("gh: Not Found (HTTP 404)")
    if rest[0] == "commits" and rest[2:] == ["check-runs"]:
        return emit(find(state["check_runs"], f"{repo}@{rest[1]}", []), lines)
    if rest[0] == "commits" and rest[2:] == ["status"]:
        return emit(find(state["statuses"], f"{repo}@{rest[1]}", []), lines)
    return fail(f"fake gh: unsupported endpoint {endpoint}")


def main(argv: list[str]) -> int:
    path = Path(os.environ["FAKE_GH_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    state["log"].append(argv)
    try:
        if argv[:1] == ["pr"]:
            return pr_command(state, argv[1:])
        if argv[:1] == ["api"]:
            return api_command(state, argv[1:])
        return fail(f"fake gh: unsupported command {argv[:1]}")
    finally:
        path.write_text(json.dumps(state, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
