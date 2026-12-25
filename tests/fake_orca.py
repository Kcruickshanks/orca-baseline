"""A stand-in for Orca's CLI, for testing the handoff skill's start.py without Orca.

State lives in the JSON file named by FAKE_ORCA_STATE, which the tests build:

- current: the workspace `orca worktree current --json` reports, or null outside one.
- workspaces: the workspaces Orca has, each {id, name, displayName, branch, linkedIssue, agent}.
- launches: each agent Orca started, with its operation, workspace, prompt and whether the prompt was delivered.
- ledger: "<operation id>" -> {argv, cwd, reply}: what Orca replays for `--retry-launch <operation id>`. A
  replay must repeat the same command, without its --retry-launch, from the same folder, as Orca requires.
- modes: how each launch goes, one used up per launch, then "ok":
  - "ok": the agent starts and its prompt is delivered.
  - "lost": the agent starts and gets its prompt, but the reply is lost; the error carries the operation id.
  - "lost-no-id": the same, from a host that can't replay, so the error carries no operation id.
  - "reject": Orca refuses before creating anything.
  - "undelivered": the agent starts, but its prompt isn't delivered.
- rename: "ok", or "fail" to refuse a display name given to `orca worktree set`, which also sets a workspace's
  `--workspace-status`, as the implementer marks its workspace done.
- root: the folder a new workspace's path starts with, C:/orca unless set.
- stopped: true while Orca isn't running, which only `orca status --json` shows here.
- next_op: a counter for operation ids, which have Orca's shape: 13 digits, a hyphen, 32 hex digits.

A launch's reply has Orca 1.4.292's shape: `worktree create --agent` puts it under result.launch, beside
result.worktree, and `agent launch` puts its fields straight under result.

Each call is appended to "log" with the folder it ran from.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def say(reply: dict, code: int = 0) -> int:
    print(json.dumps(reply, indent=2))
    return code


def error(code: str, message: str, data: dict | None = None) -> int:
    return say({"id": "local", "ok": False, "error": {"code": code, "message": message,
                                                      **({"data": data} if data else {})}}, 1)


def flags(argv: list[str]) -> dict[str, str | bool]:
    found, i = {}, 0
    while i < len(argv):
        a = argv[i]
        if a in ("--json", "--no-parent"):
            found[a] = True
            i += 1
        else:
            found[a] = argv[i + 1]
            i += 2
    return found


def without_retry(argv: list[str]) -> list[str]:
    out, i = [], 0
    while i < len(argv):
        if argv[i] == "--retry-launch":
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


def launch(state: dict, argv: list[str], cwd: str, f: dict, workspace: dict | None) -> int:
    """worktree create --agent, or agent launch: start the agent, or replay an earlier launch."""
    if "--retry-launch" in f:
        entry = state["ledger"].get(f["--retry-launch"])
        if entry is None:
            return error("agent_session_operation_expired", "The earlier launch can no longer be replayed.")
        if entry["argv"] != without_retry(argv) or entry["cwd"] != cwd:
            return error("agent_session_conflict", "The replay doesn't repeat the earlier launch's command and folder.")
        state.setdefault("replays", []).append(f["--retry-launch"])
        return say(entry["reply"])
    mode = state["modes"].pop(0) if state["modes"] else "ok"
    if mode == "reject":
        return error("invalid_argument", f"Unknown TUI agent \"{f.get('--agent')}\"")
    if workspace is None:
        name = f["--name"]
        root = state.get("root", "C:/orca")
        workspace = {"id": f"repo-id::{root}/workspaces/{name}", "name": name, "displayName": "",
                     "branch": f"refs/heads/{f.get('--branch') or 'owner-account/' + name}",
                     "linkedIssue": int(f["--issue"]) if "--issue" in f else None, "agent": f.get("--agent")}
        state["workspaces"].append(workspace)
    state["next_op"] += 1
    op = f"{1796000000000 + state['next_op']}-{state['next_op']:032x}"
    delivered = mode != "undelivered"
    state["launches"].append({"operation": op, "worktree": workspace["id"], "agent": f.get("--agent"),
                              "prompt": f.get("--prompt"), "delivered": delivered})
    launched = {"outcome": {"kind": "terminal", "handle": f"term-{state['next_op']}"},
                "receipt": {"mode": "terminal", "detail": "started as a terminal"},
                "worktreeId": workspace["id"], "operationId": op,
                "prompt": {"delivery": "submit", "outcome": "handed-to-terminal" if delivered else "not-delivered"}}
    # As Orca 1.4.292 prints them: `worktree create --agent` nests the launch beside the new workspace, and
    # `agent launch` prints the launch's fields straight under result.
    result = {"worktree": workspace, "launch": launched} if argv[:2] == ["worktree", "create"] else launched
    reply = {"id": "rpc", "ok": True, "result": result}
    state["ledger"][op] = {"argv": without_retry(argv), "cwd": cwd, "reply": reply}
    if mode == "lost":
        return error("agent_session_operation_unknown",
                     "Orca could not confirm the launch outcome; the agent may already be running.",
                     {"launchOutcome": "unknown", "retrySafe": True, "operationId": op})
    if mode == "lost-no-id":
        return error("agent_session_operation_unknown",
                     "Orca could not confirm the launch outcome; the agent may already be running.",
                     {"launchOutcome": "unknown", "retrySafe": False})
    return say(reply)


def by_selector(state: dict, selector: str) -> dict | None:
    wanted = selector.removeprefix("id:")
    return next((w for w in state["workspaces"] if w["id"] == wanted), None)


def main(argv: list[str], cwd: str | None = None) -> int:
    path = Path(os.environ["FAKE_ORCA_STATE"])
    state = json.loads(path.read_text(encoding="utf-8"))
    cwd = cwd or os.getcwd()
    state["log"].append({"argv": argv, "cwd": cwd})
    try:
        f = flags(argv[2:])
        if argv[:1] == ["status"]:
            return say({"id": "local-status", "ok": True,
                        "result": {"runtime": {"reachable": not state.get("stopped", False)}}})
        if argv[:2] == ["worktree", "current"]:
            if not state.get("current"):
                return error("selector_not_found", "No Orca workspace contains this folder.")
            return say({"id": "rpc", "ok": True, "result": {"worktree": state["current"]}})
        if argv[:2] == ["worktree", "create"]:
            return launch(state, argv, cwd, f, None)
        if argv[:2] == ["agent", "launch"]:
            workspace = by_selector(state, f.get("--worktree", ""))
            if workspace is None:
                return error("selector_not_found", f"No workspace matches {f.get('--worktree')}.")
            return launch(state, argv, cwd, f, workspace)
        if argv[:2] == ["worktree", "set"]:
            workspace = by_selector(state, f.get("--worktree", ""))
            if workspace is None:
                return error("selector_not_found", f"No workspace matches {f.get('--worktree')}.")
            if "--display-name" in f:
                if state.get("rename") == "fail":
                    return error("runtime_error", "Couldn't save the display name.")
                workspace["displayName"] = f["--display-name"]
            if "--workspace-status" in f:
                workspace["workspaceStatus"] = f["--workspace-status"]
            return say({"id": "rpc", "ok": True, "result": {"worktree": workspace}})
        return error("invalid_argument", f"fake orca: unsupported command {argv[:2]}")
    finally:
        path.write_text(json.dumps(state, indent=1), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
