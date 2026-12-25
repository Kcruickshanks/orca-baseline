# /// script
# requires-python = ">=3.12"
# ///
"""Start a new session for an issue in Orca, record it on the issue, and never launch it twice.

    uv run start.py --repo <owner>/<repo> --pick <N | "N item k"> --role <implementer | coordinator>
      [--topic <topic>] [--type <type>] --agent <id> --model <model> --effort <effort>
      --prompt-file <file> [--from-pr <owner>/<repo>#<M>] [--claim-label <label>] [--dry-run]
    uv run start.py --continue --handoff <task-state comment link> --agent <id> --model <model>
      --effort <effort> --prompt-file <file> [--dry-run]
    uv run start.py --list-started --repo <owner>/<repo>

A pick is an issue, `#<N>`, or an unfiled item of a tracking issue, `#<N> item <k>`. Its records are comments on
that issue. Each keeps a sentence for people and ends with one machine-readable line,
`<!-- orca-start {...} -->`: a `Starting` record before the launch, a `Started` record once Orca confirms the
prompt was delivered, or a `Start failed` record in place of the `Starting` one when Orca refused the launch and
nothing was created. The prose-only `Starting` and `Started` comments of earlier starts count too. Only comments by
the account gh is logged in as count. A record writes the home folder as `~`, in each folder it names, in Orca's
workspace ID and in the prompt, which the agent receives in that same form, so no record shows a full path from
this computer.

A start, in order:

1. It reads every record for the pick, through every page of the issue's comments.
2. If a `Started` record exists for the pick and role, it reports it and exits 0 without launching.
3. If a `Starting` record exists for the same pick, role and source (this same start, run again), it re-issues
   the launch only when the record holds Orca's operation ID and this is the machine that made it: the same
   command, from the same folder, with `--retry-launch`, which replays the earlier result instead of launching
   again. Anything else exits 3 and launches nothing. The source is the merged pull request given as `--from-pr`,
   or else the caller's Orca workspace; for a merge's start, a record of the same pick in another role also counts,
   because a merge authorizes one start. A `Starting` record from another source exits 1.
4. With no record, and the issue open, `--claim-label` first checks that the pick is the oldest open issue with that
   label. If another issue is, none is, or GitHub can't say, it exits 1 with nothing posted. Every run that finds no
   record checks again, so a failed read never lets a later run skip it.
5. It posts `Starting`, reads again, and stops if an earlier record for the same pick and role is there, deleting
   its own. With `--claim-label`, it then removes the label: if the label is already gone it deletes its record and
   stops, and if the outcome is unknown it keeps the record and exits 3. It creates the workspace with the agent,
   saves Orca's operation ID, renames the workspace, and posts `Started` only when Orca's reply shows the prompt was
   delivered (`journaled` or `handed-to-terminal`). It never sends the prompt a second time.
6. On a definite refusal it replaces `Starting` with `Start failed` and exits 4. On a lost reply it saves Orca's
   operation ID and exits 3, and a rerun on this machine replays it. A failed rename is reported and doesn't undo
   a confirmed start.

`--continue --handoff <link>` launches the agent in the caller's existing workspace and adds no record. The handoff
link is the continuation's key: a receipt for it in the workspace's Git folder goes from pending to confirmed, so a
rerun with the same link reports a confirmed receipt, replays a pending one with Orca's operation ID, or stops as
unknown when no ID was saved. Confirmed receipts are kept.

`--list-started` prints every pick with a live start record (`Starting` or `Started`), with its role, across every
page of open issues and their comments, or `none`.

Exit codes: 0 started, or already started (with --dry-run, it would start or replay); 1 not started, with the
reason and the next step on the last two lines, such as a pick another start owns or a label already gone; 2 a
usage error; 3 unknown: the last line says whether to run this again on this machine or ask the owner; 4 start
failed: Orca refused the launch and nothing was created. Setting REVIEWER_GH replaces the gh command and START_ORCA
the orca command, which the tests use for fakes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "reviewer" / "scripts"))
from common import FIX_FLAGGED, flagged, gh_command, guard, parse_ref, run, utf8_output  # noqa: E402

TIMEOUT = 60
ORCA_TIMEOUT = 600  # longer than Orca's own reply timeouts, which report the operation ID
ROLES = ("implementer", "coordinator")
KINDS = ("starting", "started", "failed")
DELIVERED = ("journaled", "handed-to-terminal")
# Error codes Orca gives when it can't confirm a launch's outcome. Any other error is a refusal before anything ran.
UNKNOWN_CODES = {"agent_session_operation_unknown", "runtime_timeout"}
OWNER = "ask the owner, as the README's \"Recover from an unknown start\" says"
RERUN = "run this same command again on this machine: it replays Orca's launch instead of starting another"

PICK = re.compile(r"#?(\d+)(?:[ \t]+item[ \t]+(\d+))?")
TOPIC = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
REPO = re.compile(r"[\w.-]+/[\w.-]+")
RECORD_START = re.compile(r"^<!--[ \t]*orca-start\b")
RECORD_LINE = re.compile(r"^<!--[ \t]*orca-start[ \t]+(.*?)[ \t]*-->$")
PICK_TEXT = r"(#\d+(?:[ \t]+item[ \t]+\d+)?)"
# Records written before this script, such as those on #60: their first line, maybe bold.
PROSE_ROLE = r"(implementer|coordinator)"
PROSE_STARTING = re.compile(
    rf"^[*_]*Starting[*_]*[ \t]+{PROSE_ROLE}[ \t]+for[ \t]+{PICK_TEXT}[ \t]+from[ \t]+(.+?)\.(?=[ \t*_]|$)",
    re.IGNORECASE)
PROSE_STARTED = re.compile(
    rf"^[*_]*Started[*_]*[ \t]+{PROSE_ROLE}[ \t]+for[ \t]+{PICK_TEXT}[ \t]+in[ \t]+(.+?)[ \t]+on[ \t]+(\S+?)\.?[*_]*$",
    re.IGNORECASE)
HANDOFF = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)/(?:issues|pull)/(\d+)#issuecomment-(\d+)")


class ReadError(Exception):
    """GitHub couldn't be read; each caller says what that means for the start."""


class Refused(Exception):
    """Nothing was launched, and nothing about the start is unknown."""

    def __init__(self, reason: str, next_step: str = "report it"):
        super().__init__(reason)
        self.reason, self.next_step = reason, next_step


class Unknown(Exception):
    """The start may or may not have launched, or its record can't be read."""

    def __init__(self, reason: str, next_step: str = OWNER):
        super().__init__(reason)
        self.reason, self.next_step = reason, next_step


class Failed(Exception):
    """Orca refused the launch, and nothing was created."""

    def __init__(self, reason: str, next_step: str = "fix what Orca reported, then run this again"):
        super().__init__(reason)
        self.reason, self.next_step = reason, next_step


@dataclass(frozen=True)
class Pick:
    issue: int
    item: int | None = None

    def __str__(self) -> str:
        return f"#{self.issue}" + (f" item {self.item}" if self.item is not None else "")


def read_pick(text: str) -> Pick | None:
    m = PICK.fullmatch(text.strip())
    return Pick(int(m.group(1)), int(m.group(2)) if m.group(2) else None) if m else None


@dataclass
class Record:
    kind: str  # starting, started, failed, or unreadable
    pick: Pick | None
    role: str
    id: int
    url: str
    created: str
    data: dict = field(default_factory=dict)
    prose: bool = False

    @property
    def order(self) -> tuple[str, int]:
        return self.created, self.id

    @property
    def origin(self) -> str:
        return self.data.get("from") or ""


def machine() -> str:
    return socket.gethostname()


def here() -> Path:
    return Path.cwd().resolve()


def home() -> Path:
    return Path.home()


def portable(path: Path) -> str:
    """A folder as the record keeps it: under the home folder as ~/..., so the record doesn't spell out the home."""
    try:
        return "~/" + path.relative_to(home()).as_posix()
    except ValueError:
        return path.as_posix()


def local_path(text: object) -> Path | None:
    if not isinstance(text, str) or not text:
        return None
    return home() / text[2:] if text.startswith("~/") else Path(text)


def scrub(text: str) -> str:
    """Text as a record publishes it: the home folder written as ~, in each form orca-baseline's check knows, such
    as with either slash and as Git Bash spells a Windows drive (/c/Users/...), so no record shows a full path from
    this computer."""
    return guard().scrub(text, str(home()))


def public(d: dict) -> dict:
    """A record's data as GitHub shows it: each text with the home folder written as ~. The argv stays exact,
    because a replay must repeat it, and its prompt was scrubbed before the launch."""
    return {k: scrub(v) if isinstance(v, str) else v for k, v in d.items()}


def one_line(text: str) -> str:
    return " ".join(str(text).split())


def describe(origin: str) -> str:
    if origin.startswith("pr:"):
        return f"the merge of {origin[3:]}"
    return origin.removeprefix("workspace:") or "an unnamed source"


# --- gh ---------------------------------------------------------------------------------------


def gh(*args: str, timeout: float = TIMEOUT) -> subprocess.CompletedProcess:
    """Run gh; a call with no reply in time comes back as a failure, never an exception, so each caller decides."""
    try:
        return run([*gh_command(), *args], timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"gh gave no reply within {timeout:g} seconds")


def first_error(out: subprocess.CompletedProcess) -> str:
    lines = [line.strip() for line in out.stderr.splitlines() if line.strip()]
    return lines[0] if lines else f"exit status {out.returncode}"


def not_found(out: subprocess.CompletedProcess) -> bool:
    return bool(re.search(r"\bHTTP 404\b", out.stderr))


def api(endpoint: str, what: str) -> dict | None:
    """One object from the REST API, or None if GitHub says it doesn't exist."""
    out = gh("api", endpoint)
    if out.returncode != 0:
        if not_found(out):
            return None
        raise ReadError(f"couldn't read {what}: {first_error(out)}")
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        raise ReadError(f"couldn't read {what}: gh's reply isn't JSON") from None


def api_list(endpoint: str, what: str) -> list[dict]:
    """Every item of a listing, across its pages: gh prints each one as a line of JSON."""
    out = gh("api", "--paginate", endpoint, "--jq", ".[]")
    if out.returncode != 0:
        raise ReadError(f"couldn't read {what}: {first_error(out)}")
    items = []
    for line in out.stdout.splitlines():
        if line.strip():
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                raise ReadError(f"couldn't read {what}: gh's reply isn't JSON") from None
    return items


def whoami() -> str:
    out = gh("api", "user", "--jq", ".login")
    login = out.stdout.strip()
    if out.returncode != 0 or not login:
        raise ReadError(f"couldn't tell which account gh is logged in as: {first_error(out)}")
    return login


def send_body(method: str, endpoint: str, body: str) -> tuple[dict | None, str]:
    """POST or PATCH a comment body from a file, which keeps any length and character intact: (comment, error).

    It posts nothing that orca-baseline's check flags."""
    if problem := flagged(body, "the record", str(home())):
        return None, f"orca-baseline's check found {problem}, which must not reach GitHub, so nothing was posted"
    with tempfile.TemporaryDirectory(prefix="orca-start-") as folder:
        path = Path(folder) / "body.md"
        path.write_text(body, encoding="utf-8")
        out = gh("api", endpoint, "-X", method, "-F", f"body=@{path}")
    if out.returncode != 0:
        return None, first_error(out)
    try:
        reply = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None, "gh's reply isn't JSON"
    return (reply, "") if isinstance(reply, dict) and reply.get("id") else (None, "gh's reply has no comment id")


def delete(endpoint: str) -> tuple[bool, str, bool]:
    """DELETE something: (deleted, error, GitHub said it doesn't exist)."""
    out = gh("api", "-X", "DELETE", endpoint)
    if out.returncode == 0:
        return True, "", False
    return False, first_error(out), not_found(out)


def oldest_with(label: str, repo: str) -> int | None:
    """The oldest open issue with the label, or None if there is none: the query the implementer's report names an
    issue from (its references/report.md), so the claim follows the same order."""
    what = f"which open `{label}` issue is oldest"
    out = gh("issue", "list", "--repo", repo, "--label", label, "--state", "open", "--search", "sort:created-asc",
             "--limit", "1", "--json", "number,title")
    if out.returncode != 0:
        raise ReadError(f"couldn't read {what}: {first_error(out)}")
    try:
        found = json.loads(out.stdout)
        if found == []:
            return None
        return int(found[0]["number"])
    except (ValueError, TypeError, LookupError):
        raise ReadError(f"couldn't read {what}: gh's reply isn't a list of issues") from None


# --- records ----------------------------------------------------------------------------------


def machine_line(data: dict) -> str:
    """The record's data as one JSON line inside an HTML comment, which GitHub doesn't show.

    `<`, `>` and `&` are written as JSON escapes, so no prompt text can end the HTML comment early.
    """
    text = json.dumps(data, ensure_ascii=False)
    text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f"<!-- orca-start {text} -->"


def parse_record(comment: dict) -> Record | None:
    lines = [line.strip() for line in (comment.get("body") or "").splitlines() if line.strip()]
    if not lines:
        return None
    base = {"id": int(comment.get("id") or 0), "url": comment.get("html_url") or "",
            "created": comment.get("created_at") or ""}
    if RECORD_START.match(lines[-1]):
        m = RECORD_LINE.match(lines[-1])
        try:
            data = json.loads(m.group(1)) if m else None
        except json.JSONDecodeError:
            data = None
        pick = read_pick(str(data.get("pick") or "")) if isinstance(data, dict) else None
        if (not isinstance(data, dict) or data.get("kind") not in KINDS or pick is None
                or not isinstance(data.get("role"), str)):
            return Record("unreadable", None, "", **base)
        return Record(data["kind"], pick, data["role"].lower(), data=data, **base)
    if m := PROSE_STARTING.match(lines[0]):
        return Record("starting", read_pick(m.group(2)), m.group(1).lower(),
                      data={"from": f"workspace:{m.group(3).strip()}"}, prose=True, **base)
    if m := PROSE_STARTED.match(lines[0]):
        return Record("started", read_pick(m.group(2)), m.group(1).lower(),
                      data={"display": m.group(3).strip(), "branch": m.group(4)}, prose=True, **base)
    return None


def issue_records(owner: str, repo: str, number: int, login: str) -> tuple[list[Record], list[Record]]:
    """The records on an issue by the logged-in account, through every page: (readable, unreadable)."""
    comments = api_list(f"repos/{owner}/{repo}/issues/{number}/comments?per_page=100", f"the comments on #{number}")
    found = [r for c in comments
             if ((c.get("user") or {}).get("login") or "").lower() == login.lower() and (r := parse_record(c))]
    return [r for r in found if r.kind != "unreadable"], [r for r in found if r.kind == "unreadable"]


def pick_records(owner: str, repo: str, pick: Pick, login: str) -> list[Record]:
    records, unreadable = issue_records(owner, repo, pick.issue, login)
    if unreadable:
        raise Unknown(f"couldn't read the start record at {unreadable[0].url}, so this can't tell what it records")
    return [r for r in records if r.pick == pick]


def fenced(text: str) -> str:
    longest = max((len(run_) for run_ in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def prompt_of(argv: list[str]) -> str:
    return argv[argv.index("--prompt") + 1]


def starting_body(d: dict) -> str:
    d = public(d)
    lines = [f"Starting {d['role']} for {d['pick']} from {describe(d['from'])}.",
             f"Prompt ({d['agent']} on {d['model']}, {d['effort']} effort):", "", fenced(prompt_of(d["argv"])), ""]
    if d.get("claim"):
        lines.append(f"Claimed by removing the `{d['claim']}` label.")
    if d.get("orca_op"):
        lines.append(f"Orca's launch operation: `{d['orca_op']}`.")
    if d.get("error"):
        lines.append(f"Last error: {one_line(d['error'])}")
    return "\n".join([*lines, "", machine_line(d)]) + "\n"


def failed_body(d: dict) -> str:
    d = public(d)
    lines = [f"Start failed for {d['pick']}: {one_line(d['error']).rstrip('.')}."]
    if d.get("claim"):
        lines.append(f"The `{d['claim']}` label was claimed and stays off, so the issue can't start twice.")
    return "\n".join([*lines, "", machine_line(d)]) + "\n"


def started_body(d: dict) -> str:
    d = public(d)
    lines = [f"Started {d['role']} for {d['pick']} in {d['display']} on {d['branch'] or 'an unreported branch'}.",
             f"Orca workspace: `{d['orca_workspace']}`."]
    return "\n".join([*lines, "", machine_line(d)]) + "\n"


@dataclass
class Live:
    """This start's own `Starting` record."""
    owner: str
    repo: str
    issue: int
    id: int
    url: str
    created: str
    data: dict

    def save(self, body: str | None = None) -> tuple[bool, str]:
        reply, err = send_body("PATCH", f"repos/{self.owner}/{self.repo}/issues/comments/{self.id}",
                               body or starting_body(self.data))
        return reply is not None, err


# --- orca -------------------------------------------------------------------------------------


def orca_command() -> list[str]:
    """Orca's CLI: `orca` on PATH, or else the one Orca names in ORCA_CLI_COMMAND for the sessions it starts.

    A Windows batch file is never used, because cmd.exe reparses its arguments and can cut a prompt at a newline.
    START_ORCA overrides both, which the tests use for a fake.
    """
    override = os.environ.get("START_ORCA")
    if override:
        return [sys.executable, override] if override.endswith(".py") else [override]
    found = shutil.which("orca")
    if found and not found.lower().endswith((".cmd", ".bat")):
        return [found]
    named = os.environ.get("ORCA_CLI_COMMAND") or ""
    if named and Path(named).is_file() and not named.lower().endswith((".cmd", ".bat")):
        return [named]
    raise Refused("Orca's CLI (orca) isn't on PATH", "start Orca, or install its CLI, then run this again")


@dataclass
class Outcome:
    kind: str  # delivered, undelivered, lost, or rejected
    op: str | None = None
    worktree: str | None = None
    branch: str | None = None
    prompt: str | None = None
    error: str = ""


def orca(args: list[str], cwd: Path, timeout: float = ORCA_TIMEOUT) -> tuple[subprocess.CompletedProcess | None, str]:
    try:
        return run([*orca_command(), *args], cwd=cwd, timeout=timeout), ""
    except subprocess.TimeoutExpired:
        return None, f"Orca gave no reply within {timeout:g} seconds"
    except OSError as e:
        return None, f"couldn't run Orca: {e}"


def reply_json(out: subprocess.CompletedProcess | None) -> dict | None:
    if out is None:
        return None
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def classify(out: subprocess.CompletedProcess | None, failure: str) -> Outcome:
    """What Orca's reply to a launch says happened."""
    if out is None:
        # Orca never ran (OSError) only when it couldn't be started at all; a timeout leaves the launch unknown.
        return Outcome("rejected" if failure.startswith("couldn't run") else "lost", error=failure)
    data = reply_json(out)
    if data is None:
        return Outcome("lost", error=f"Orca's reply isn't JSON ({first_error(out) if out.stderr.strip() else 'no output'})")
    if data.get("ok") is False or ("error" in data and "result" not in data):
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        extra = err.get("data") if isinstance(err.get("data"), dict) else {}
        message = f"{err.get('code') or 'error'}: {one_line(err.get('message') or 'no message')}"
        if err.get("code") in UNKNOWN_CODES or extra.get("launchOutcome") == "unknown":
            op = extra.get("operationId")
            return Outcome("lost", op=op if isinstance(op, str) and op else None, error=message)
        return Outcome("rejected", error=message)
    result = data.get("result") if isinstance(data.get("result"), dict) else {}
    # `worktree create --agent` nests the launch under result.launch, beside result.worktree; `agent launch` puts
    # the same fields straight under result.
    launch = result.get("launch") if isinstance(result.get("launch"), dict) else result
    worktree = result.get("worktree") if isinstance(result.get("worktree"), dict) else {}
    wid = worktree.get("id") or launch.get("worktreeId")
    branch = (worktree.get("branch") or "").removeprefix("refs/heads/") or None
    op = launch.get("operationId") if isinstance(launch.get("operationId"), str) else None
    prompt = (launch.get("prompt") or {}).get("outcome") if isinstance(launch.get("prompt"), dict) else None
    if out.returncode != 0:
        return Outcome("lost", op=op, error=f"Orca exited {out.returncode} with a result")
    if prompt in DELIVERED and wid:
        return Outcome("delivered", op=op, worktree=wid, branch=branch, prompt=prompt)
    return Outcome("undelivered", op=op, worktree=wid, branch=branch, prompt=prompt or "not reported")


def current_workspace(cwd: Path) -> dict | None:
    out, _ = orca(["worktree", "current", "--json"], cwd, timeout=TIMEOUT)
    data = reply_json(out)
    if not data or data.get("ok") is False:
        return None
    worktree = (data.get("result") or {}).get("worktree")
    return worktree if isinstance(worktree, dict) and worktree.get("id") else None


def rename(worktree: str, display: str, cwd: Path) -> str:
    """Set the workspace's display name; the error, or "" once Orca confirms it."""
    out, failure = orca(["worktree", "set", "--worktree", f"id:{worktree}", "--display-name", display, "--json"],
                        cwd, timeout=TIMEOUT)
    data = reply_json(out)
    if out is not None and out.returncode == 0 and data and data.get("ok") is not False:
        return ""
    if data and isinstance(data.get("error"), dict):
        return f"{data['error'].get('code') or 'error'}: {one_line(data['error'].get('message') or '')}"
    return failure or (first_error(out) if out is not None else "no reply")


def shown(argv: list[str]) -> str:
    """The orca command for people to read, with the prompt left out."""
    words = ["<prompt>" if i and argv[i - 1] == "--prompt" else a for i, a in enumerate(argv)]
    return "orca " + " ".join(w if re.fullmatch(r"[\w@%+=:,./<>-]+", w) else json.dumps(w) for w in words)


# --- a start ----------------------------------------------------------------------------------


def read_prompt(path: str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8-sig").strip()
    except OSError as e:
        raise SystemExit(f"error: couldn't read the prompt file: {e}") from None
    if not text:
        raise SystemExit("error: the prompt file is empty")
    return text


def source(a: argparse.Namespace, cwd: Path) -> str:
    """This start's source: the merged pull request that authorized it, or the caller's workspace."""
    if a.from_pr:
        owner, repo, number = parse_ref(a.from_pr, a.repo)
        return f"pr:{owner}/{repo}#{number}"
    workspace = current_workspace(cwd)
    name = (workspace or {}).get("displayName") or Path((workspace or {}).get("path") or cwd).name
    return f"workspace:{name}"


def settle(live: Live, out: subprocess.CompletedProcess | None, failure: str, replayed: bool, cwd: Path) -> int:
    """Act on Orca's reply to this start's launch, or to its replay."""
    d = live.data
    o = classify(out, failure)
    if replayed and o.kind == "rejected":
        # A refused replay says nothing about whether the first launch ran.
        o = Outcome("lost", error=o.error)
    if o.kind == "rejected":
        d.update(kind="failed", error=o.error)
        ok, err = live.save(failed_body(d))
        note = "" if ok else (f" The Starting record at {live.url} couldn't be replaced ({err}), so it still marks "
                              "the pick as started: delete it by hand.")
        claim = f" The `{d['claim']}` label stays off." if d.get("claim") else ""
        raise Failed(f"Orca refused the launch, and nothing was created: {o.error}.{claim}{note}")
    if o.kind == "lost":
        if replayed:
            d["error"] = f"the replay failed: {o.error}"
            live.save()
            raise Unknown(f"Orca's replay of launch {d['orca_op']} failed: {o.error}",
                          f"{RERUN}; if it fails the same way, {OWNER}")
        d["error"] = o.error
        if o.op:
            d["orca_op"] = o.op
        ok, err = live.save()
        if o.op and ok:
            raise Unknown(f"Orca didn't confirm the launch: {o.error}. Its operation {o.op} is saved on {live.url}",
                          RERUN)
        if o.op:
            raise Unknown(f"Orca didn't confirm the launch: {o.error}. Its operation {o.op} couldn't be saved on "
                          f"{live.url} ({err})", f"{OWNER}, giving operation {o.op}")
        raise Unknown(f"Orca didn't confirm the launch and gave no operation to replay: {o.error}")
    if o.kind == "undelivered":
        if o.op:
            d["orca_op"] = o.op
        d["error"] = (f"Orca started the agent in {o.worktree or 'a workspace it did not name'}, but reports its "
                      f"prompt as {o.prompt}")
        live.save()
        raise Unknown(f"{d['error']}, and this never sends the prompt a second time; recorded at {live.url}")

    saved = bool(d.get("orca_op"))
    if o.op and d.get("orca_op") != o.op:
        d["orca_op"], d["error"] = o.op, None
        saved, err = live.save()
        if not saved:
            print(f"warning: couldn't save Orca's operation {o.op} on {live.url}: {err}")
    branch = o.branch or d.get("branch")
    renamed = rename(o.worktree, d["display"], cwd)
    if renamed:
        print(f"warning: the rename to {d['display']} failed, which doesn't undo the start: {renamed}")
    record = {"v": 1, "kind": "started", "op": d["op"], "pick": d["pick"], "role": d["role"], "from": d["from"],
              "workspace": d["workspace"], "display": d["display"], "branch": branch,
              "orca_workspace": o.worktree, "orca_op": o.op or d.get("orca_op"), "host": d["host"]}
    posted, err = send_body("POST", f"repos/{live.owner}/{live.repo}/issues/{live.issue}/comments",
                            started_body(record))
    if posted is None:
        raise Unknown(f"Orca confirmed the launch in {o.worktree}, but the Started record couldn't be posted: {err}",
                      RERUN if saved else f"{OWNER}: the session runs, so it only needs its Started record")
    print(f"started: {d['role']} for {d['pick']} in {d['display']} on {branch or 'an unreported branch'}, "
          f"recorded at {posted.get('html_url') or live.url}")
    return 0


def replay(live: Live, record: Record, dry_run: bool) -> int:
    """Finish this same start, run again: replay Orca's saved launch, or stop for the owner."""
    d = record.data
    if record.prose:
        raise Unknown(f"the start recorded at {record.url} was made before this script and saved no Orca operation, "
                      "so this can't tell whether it launched")
    if not d.get("orca_op"):
        raise Unknown(f"the start recorded at {record.url} saved no Orca operation, so it may or may not have "
                      "launched")
    host = d.get("host") or ""
    if host.lower() != machine().lower():
        raise Unknown(f"the start recorded at {record.url} was made on {host or 'an unnamed machine'}, and Orca "
                      "replays a launch only on the machine that made it",
                      f"{OWNER}; it can also be run again on {host or 'that machine'}")
    cwd = local_path(d.get("cwd"))
    if cwd is None or not cwd.is_dir():
        raise Unknown(f"the folder the start recorded at {record.url} ran from, {d.get('cwd')}, is gone, and Orca "
                      "replays a launch only from the same folder")
    argv = d.get("argv")
    if (not isinstance(argv, list) or not all(isinstance(x, str) for x in argv) or "--prompt" not in argv[:-1]
            or not all(isinstance(d.get(k), str) for k in ("op", "pick", "role", "from", "display", "workspace"))):
        raise Unknown(f"the start recorded at {record.url} doesn't hold the command to replay")
    if dry_run:
        print(f"dry run: would replay Orca's launch {d['orca_op']} from {cwd}, recorded at {record.url}")
        return 0
    print(f"replaying Orca's launch {d['orca_op']}, recorded at {record.url}")
    live.id, live.url, live.created, live.data = record.id, record.url, record.created, d
    out, failure = orca([*argv, "--retry-launch", d["orca_op"]], cwd)
    return settle(live, out, failure, replayed=True, cwd=cwd)


def start(a: argparse.Namespace) -> int:
    try:
        return start_pick(a)
    except ReadError as e:
        # Raised only before this run posts anything; later reads handle their own failures.
        raise Refused(f"{e}; nothing was posted or launched", "run this again") from None


def start_pick(a: argparse.Namespace) -> int:
    owner, repo = a.repo.split("/", 1)
    pick, role, cwd = a.pick, a.role, here()
    written = read_prompt(a.prompt_file)
    prompt = scrub(written)  # the record publishes the prompt, so the agent gets the same text it shows
    orca_command()  # before anything is posted, so a missing CLI leaves no record behind
    origin = source(a, cwd)
    login = whoami()
    issue = api(f"repos/{owner}/{repo}/issues/{pick.issue}", f"{owner}/{repo}#{pick.issue}")
    if issue is None:
        raise Refused(f"{owner}/{repo}#{pick.issue} doesn't exist", "check the pick")
    if issue.get("pull_request"):
        raise Refused(f"{owner}/{repo}#{pick.issue} is a pull request, not an issue", "check the pick")
    live = Live(owner, repo, pick.issue, 0, "", "", {})

    records = pick_records(owner, repo, pick, login)
    same = [r for r in records if r.kind == "starting" and r.origin == origin
            and (r.role == role or origin.startswith("pr:"))]
    # A merge's start in another role is this start; a Started line the owner posted by hand carries no op.
    ops = {r.data.get("op") for r in same if r.data.get("op")}
    roles = {role, *(r.role for r in same)}
    started = [r for r in records if r.kind == "started" and (r.role in roles or r.data.get("op") in ops)]
    if started:
        r = min(started, key=lambda x: x.order)
        print(f"already started: {r.role} for {pick} in {r.data.get('display') or 'an unnamed workspace'} on "
              f"{r.data.get('branch') or 'an unreported branch'}, recorded at {r.url}")
        return 0
    if same:
        return replay(live, min(same, key=lambda x: x.order), a.dry_run)
    owned = [r for r in records if r.kind == "starting" and r.role == role]
    if owned:
        r = min(owned, key=lambda x: x.order)
        raise Refused(f"{role} for {pick} was already started from {describe(r.origin)}, recorded at {r.url}",
                      f"report it; if that session has stopped, {OWNER}")
    if (issue.get("state") or "").lower() != "open":
        raise Refused(f"#{pick.issue} is closed", "start nothing, and report that it closed")
    if a.claim_label and (oldest := oldest_with(a.claim_label, a.repo)) != pick.issue:
        raise Refused(f"the oldest open `{a.claim_label}` issue is #{oldest}, not #{pick.issue}" if oldest else
                      f"no open issue has the `{a.claim_label}` label, so #{pick.issue} was claimed or held elsewhere",
                      "start nothing, and report it")

    topic = a.topic or f"item-{pick.item}"
    name = f"{pick.issue}-{topic}"
    branch = f"{a.type}/{name}" if role == "implementer" else None
    display = f"{role.capitalize()}: #{pick.issue} " + (f"item {pick.item}" if pick.item is not None else topic)
    argv = ["worktree", "create", "--repo", f"name:{repo}", "--name", name, *(["--branch", branch] if branch else []),
            "--base-branch", "origin/main", "--issue", str(pick.issue), "--no-parent",
            "--agent", a.agent, "--model", a.model, "--effort", a.effort, "--prompt", prompt, "--json"]
    live.data = {"v": 1, "kind": "starting", "op": secrets.token_hex(6), "pick": str(pick), "role": role,
                 "agent": a.agent, "model": a.model, "effort": a.effort, "workspace": name, "display": display,
                 "branch": branch, "host": machine(), "cwd": portable(cwd), "from": origin, "orca_op": None,
                 "claim": None, "error": None, "argv": argv}
    where = issue.get("html_url") or f"{owner}/{repo}#{pick.issue}"
    if problem := flagged(starting_body(live.data), "the Starting record", str(home())):
        raise Refused(f"orca-baseline's check found {problem}, which must not reach GitHub; nothing was posted or "
                      "launched", f"take it out of the prompt: {FIX_FLAGGED}")
    if prompt != written:
        print("note: the prompt names your home folder, so the agent gets it with ~ in its place, as the record "
              "on GitHub shows it")
    if a.dry_run:
        claim = f", remove the `{a.claim_label}` label" if a.claim_label else ""
        print(f"dry run: would record the start on {where}{claim}, and run: {shown(argv)}")
        return 0

    posted, err = send_body("POST", f"repos/{owner}/{repo}/issues/{pick.issue}/comments", starting_body(live.data))
    if posted is None:
        try:
            landed = [r for r in pick_records(owner, repo, pick, login) if r.data.get("op") == live.data["op"]]
        except ReadError as e:
            raise Unknown(f"couldn't post the Starting record on {where} ({err}), and {e}, so this can't tell "
                          "whether it landed; nothing was launched") from None
        if not landed:
            raise Refused(f"couldn't post the Starting record on {where}: {err}; nothing was launched",
                          "run this again")
        posted = {"id": landed[0].id, "html_url": landed[0].url, "created_at": landed[0].created}
    live.id, live.url, live.created = int(posted["id"]), posted.get("html_url") or where, posted.get("created_at") or ""
    print(f"recorded: Starting {role} for {pick}, {live.url}")

    try:
        records = pick_records(owner, repo, pick, login)
    except ReadError as e:
        ok, derr, _ = delete(f"repos/{owner}/{repo}/issues/comments/{live.id}")
        if ok:
            raise Refused(f"{e}, so this run removed its Starting record; nothing was launched",
                          "run this again") from None
        raise Unknown(f"{e}, and this run's Starting record at {live.url} couldn't be removed ({derr}); nothing "
                      "was launched, but a rerun will stop on that record") from None
    me = next((r for r in records if r.id == live.id), None)
    mine = me.order if me else (live.created, live.id)
    rivals = [r for r in records if r.kind in ("starting", "started") and r.role == role and r.id != live.id
              and r.order < mine]
    if rivals:
        r = min(rivals, key=lambda x: x.order)
        ok, derr, _ = delete(f"repos/{owner}/{repo}/issues/comments/{live.id}")
        tail = "" if ok else f"; this run's record at {live.url} couldn't be deleted ({derr}), so delete it by hand"
        raise Refused(f"an earlier start of {role} for {pick}, from {describe(r.origin)}, owns it ({r.url}){tail}")

    if a.claim_label:
        label = urllib.parse.quote(a.claim_label, safe="")
        removed, lerr, gone = delete(f"repos/{owner}/{repo}/issues/{pick.issue}/labels/{label}")
        if gone:
            ok, derr, _ = delete(f"repos/{owner}/{repo}/issues/comments/{live.id}")
            tail = "" if ok else f"; this run's record at {live.url} couldn't be deleted ({derr}), so delete it by hand"
            raise Refused(f"the `{a.claim_label}` label is already off #{pick.issue}, so it was claimed or held "
                          f"elsewhere{tail}", "start nothing, and report it")
        if not removed:
            live.data["error"] = f"couldn't tell whether the `{a.claim_label}` label was removed: {lerr}"
            live.save()
            raise Unknown(f"{live.data['error']}. The Starting record stays at {live.url}, so the issue can't start "
                          "twice")
        live.data["claim"] = a.claim_label
        ok, err = live.save()
        if not ok:
            print(f"warning: the claim couldn't be written into {live.url}: {err}")
        print(f"claimed: removed the `{a.claim_label}` label from #{pick.issue}")

    print(f"launching: {shown(argv)}")
    out, failure = orca(argv, cwd)
    return settle(live, out, failure, replayed=False, cwd=cwd)


# --- a continuation ---------------------------------------------------------------------------


def git_dir(cwd: Path) -> Path:
    out = run(["git", "rev-parse", "--absolute-git-dir"], cwd=cwd, timeout=TIMEOUT)
    if out.returncode != 0 or not out.stdout.strip():
        raise Refused(f"{cwd} isn't in a Git checkout, so there's nowhere to keep the receipt: {first_error(out)}",
                      "run this from the workspace the work continues in")
    return Path(out.stdout.strip())


def write_receipt(path: Path, receipt: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(receipt, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
        return True
    except OSError as e:
        print(f"warning: couldn't write the receipt {path}: {e}")
        return False


def continue_work(a: argparse.Namespace) -> int:
    link = a.handoff.strip()
    key = HANDOFF.fullmatch(link).group(4)
    prompt = read_prompt(a.prompt_file)
    orca_command()
    cwd = here()
    path = git_dir(cwd) / "orca-start" / f"continue-{key}.json"
    if path.exists():
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
            assert isinstance(receipt, dict) and isinstance(receipt.get("argv"), list)
        except (OSError, ValueError, AssertionError):
            raise Unknown(f"couldn't read the receipt {path} for the handoff at {link}") from None
        if receipt.get("state") == "confirmed":
            print(f"already started: the agent for the handoff at {link} was launched in {receipt.get('display')}, "
                  f"receipt {path}")
            return 0
        op = receipt.get("orca_op")
        if not op:
            raise Unknown(f"an earlier run for the handoff at {link} saved no Orca operation, so it may or may not "
                          f"have launched (receipt {path})")
        run_from = local_path(receipt.get("cwd")) or cwd
        if not run_from.is_dir():
            raise Unknown(f"the folder the launch for the handoff at {link} ran from, {receipt.get('cwd')}, is gone, "
                          f"and Orca replays a launch only from the same folder (receipt {path})")
        if a.dry_run:
            print(f"dry run: would replay Orca's launch {op} for the handoff at {link}")
            return 0
        print(f"replaying Orca's launch {op}, receipt {path}")
        out, failure = orca([*receipt["argv"], "--retry-launch", op], run_from)
        return settle_continue(path, receipt, out, failure, replayed=True)

    workspace = current_workspace(cwd)
    if workspace is None:
        raise Refused(f"Orca doesn't report a workspace for {cwd}", "run this from the workspace the work continues in")
    argv = ["agent", "launch", "--worktree", f"id:{workspace['id']}", "--agent", a.agent, "--model", a.model,
            "--effort", a.effort, "--prompt", prompt, "--json"]
    receipt = {"v": 1, "handoff": link, "state": "pending", "orca_op": None, "error": None, "host": machine(),
               "cwd": portable(cwd), "display": workspace.get("displayName") or workspace["id"], "argv": argv}
    if a.dry_run:
        print(f"dry run: would keep a receipt at {path} and run: {shown(argv)}")
        return 0
    if not write_receipt(path, receipt):
        raise Refused(f"couldn't write the receipt {path}, so nothing was launched", "run this again")
    print(f"launching: {shown(argv)}")
    out, failure = orca(argv, cwd)
    return settle_continue(path, receipt, out, failure, replayed=False)


def settle_continue(path: Path, receipt: dict, out: subprocess.CompletedProcess | None, failure: str,
                    replayed: bool) -> int:
    o = classify(out, failure)
    if replayed and o.kind == "rejected":
        o = Outcome("lost", error=o.error)
    if o.kind == "rejected":
        try:
            path.unlink()
        except OSError as e:
            raise Failed(f"Orca refused the launch, and nothing started: {o.error}. The pending receipt {path} "
                         f"couldn't be removed ({e}), so a rerun will stop as unknown: delete it by hand") from None
        raise Failed(f"Orca refused the launch, and nothing started: {o.error}")
    if o.kind in ("lost", "undelivered"):
        if o.op:
            receipt["orca_op"] = o.op
        receipt["error"] = o.error or f"Orca reports the prompt as {o.prompt}"
        saved = write_receipt(path, receipt)
        if o.kind == "undelivered":
            raise Unknown(f"{receipt['error']}, and this never sends the prompt a second time (receipt {path})")
        if replayed:
            raise Unknown(f"Orca's replay of launch {receipt['orca_op']} failed: {o.error}",
                          f"{RERUN}; if it fails the same way, {OWNER}")
        if o.op and saved:
            raise Unknown(f"Orca didn't confirm the launch: {o.error}. Its operation {o.op} is saved in {path}", RERUN)
        if o.op:
            raise Unknown(f"Orca didn't confirm the launch: {o.error}, and its operation {o.op} couldn't be saved",
                          f"{OWNER}, giving operation {o.op}")
        raise Unknown(f"Orca didn't confirm the launch and gave no operation to replay: {o.error}")
    receipt.update(state="confirmed", orca_op=o.op or receipt.get("orca_op"), error=None)
    write_receipt(path, receipt)
    print(f"started: the agent for the handoff at {receipt['handoff']} in {receipt['display']}, receipt {path}")
    return 0


# --- the ranking ------------------------------------------------------------------------------


def list_started(a: argparse.Namespace) -> int:
    try:
        return list_picks(a)
    except ReadError as e:
        raise Unknown(f"{e}, so the list would be incomplete", "run this again") from None


def list_picks(a: argparse.Namespace) -> int:
    owner, repo = a.repo.split("/", 1)
    login = whoami()
    issues = api_list(f"repos/{owner}/{repo}/issues?state=open&per_page=100", "the open issues")
    rows: list[tuple[tuple, str]] = []
    for issue in issues:
        number = int(issue.get("number") or 0)
        if issue.get("pull_request") or not issue.get("comments"):
            continue
        records, unreadable = issue_records(owner, repo, number, login)
        rows += [((number, -1, ""), f"#{number}: an unreadable start record, {r.url}") for r in unreadable]
        groups: dict[tuple[Pick, str], list[Record]] = {}
        for r in records:
            if r.kind in ("starting", "started") and r.pick is not None:
                groups.setdefault((r.pick, r.role), []).append(r)
        for (pick, role), group in groups.items():
            first = min(group, key=lambda x: x.order)
            done = sorted((r for r in group if r.kind == "started"), key=lambda x: x.order)
            since = first.created[:10] or "an unknown date"
            if done:
                s = done[0]
                text = (f"{pick} {role}: started in {s.data.get('display') or 'an unnamed workspace'} on "
                        f"{s.data.get('branch') or 'an unreported branch'}, since {since}, {s.url}")
            else:
                text = f"{pick} {role}: not confirmed, from {describe(first.origin)}, since {since}, {first.url}"
            rows.append(((pick.issue, pick.item if pick.item is not None else 0, role), text))
    for _, text in sorted(rows):
        print(text)
    if not rows:
        print("none")
    return 0


# --- the command line -------------------------------------------------------------------------


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--continue", dest="continue_work", action="store_true",
                      help="launch the agent in this existing workspace, keyed by --handoff, with no start record")
    mode.add_argument("--list-started", action="store_true", help="print every pick with a live start record")
    p.add_argument("--repo", help="the pick's repository: owner/repo")
    p.add_argument("--pick", help='the issue number, or "N item k" for an unfiled item of tracking issue N')
    p.add_argument("--role", choices=ROLES, help="the role the new session plays")
    p.add_argument("--topic", help="a few words joined by hyphens, which name the workspace and branch")
    p.add_argument("--type", default="feat", help="the implementer branch's type, such as feat or fix (default feat)")
    p.add_argument("--agent", help="Orca's agent id")
    p.add_argument("--model", help="the model to start the agent on")
    p.add_argument("--effort", help="the reasoning effort to start the agent on")
    p.add_argument("--prompt-file", help="a UTF-8 file holding the starter prompt")
    p.add_argument("--from-pr", help="the merged pull request whose merge reply authorized this start")
    p.add_argument("--claim-label", help="start the issue only while it's the oldest open one with this label, and "
                                         "remove the label before launching, as the claim")
    p.add_argument("--handoff", help="with --continue, the link to the handoff's task-state comment")
    p.add_argument("--dry-run", action="store_true", help="read and report, but post, claim and launch nothing")
    a = p.parse_args()

    start_only = {"--pick": a.pick, "--role": a.role, "--topic": a.topic, "--from-pr": a.from_pr,
                  "--claim-label": a.claim_label}
    launch = {"--agent": a.agent, "--model": a.model, "--effort": a.effort, "--prompt-file": a.prompt_file}
    if a.list_started:
        extra = [k for k, v in {**start_only, **launch, "--handoff": a.handoff}.items() if v is not None]
        if extra:
            p.error(f"--list-started takes only --repo, not {', '.join(extra)}")
        if not a.repo:
            p.error("--list-started needs --repo")
    elif a.continue_work:
        extra = [k for k, v in {**start_only, "--repo": a.repo}.items() if v is not None]
        if extra:
            p.error(f"--continue takes no {', '.join(extra)}: it adds no start record")
        missing = [k for k, v in {"--handoff": a.handoff, **launch}.items() if not v]
        if missing:
            p.error(f"--continue needs {', '.join(missing)}")
        if not HANDOFF.fullmatch(a.handoff.strip()):
            p.error(f"--handoff needs the link to a task-state comment, not {a.handoff.strip()!r}")
    else:
        if a.handoff is not None:
            p.error("--handoff goes with --continue")
        missing = [k for k, v in {"--repo": a.repo, "--pick": a.pick, "--role": a.role, **launch}.items() if not v]
        if missing:
            p.error(f"a start needs {', '.join(missing)}")
        a.pick = read_pick(a.pick)
        if a.pick is None:
            p.error('--pick needs an issue number, or "N item k" for an unfiled item of a tracking issue')
        if a.topic is None and a.pick.item is None:
            p.error("--topic is needed for an issue: a few words joined by hyphens, such as export-csv")
        if a.topic is not None and not TOPIC.fullmatch(a.topic):
            p.error(f"--topic needs lowercase words joined by hyphens, such as export-csv, not {a.topic!r}")
        if not re.fullmatch(r"[a-z]+", a.type):
            p.error(f"--type needs one lowercase word, such as feat or fix, not {a.type!r}")
    if a.repo is not None and not REPO.fullmatch(a.repo):
        p.error(f"--repo needs owner/repo, not {a.repo!r}")

    try:
        if a.list_started:
            return list_started(a)
        if a.continue_work:
            return continue_work(a)
        return start(a)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 2
        raise
    except Refused as e:
        print(f"not started: {e.reason}")
        print(f"next: {e.next_step}")
        return 1
    except Unknown as e:
        print(f"unknown: {e.reason}")
        print(f"next: {e.next_step}")
        return 3
    except ReadError as e:
        print(f"unknown: {e}")
        print(f"next: {OWNER}")
        return 3
    except Failed as e:
        print(f"start failed: {e.reason}")
        print(f"next: {e.next_step}")
        return 4


if __name__ == "__main__":
    sys.exit(main())
