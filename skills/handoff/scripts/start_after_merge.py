# /// script
# requires-python = ">=3.12"
# ///
"""Start one approved issue, once, after the issue before it merges, without a chat to wait for it.

    uv run start_after_merge.py arm --repo <owner>/<repo> --after <A> --start <B> --hours <h> --topic <topic>
      [--type <type>] --agent <id> --model <model> --effort <effort> --prompt-file <file> [--dry-run]
    uv run start_after_merge.py watch --repo <owner>/<repo> --start <B> [--every <seconds>] [--detach]
    uv run start_after_merge.py check --repo <owner>/<repo> --start <B> [--dry-run]
    uv run start_after_merge.py status [--repo <owner>/<repo> --start <B>]
    uv run start_after_merge.py cancel --repo <owner>/<repo> --start <B>

Nothing runs until you arm a plan and start a watch or a check. One plan covers one start: issue B's implementer,
after issue A, in the same repo. It never merges, never picks other work, and ends by its expiry.

To use it:

1. Opt issue B in with the `start-after-merge` label. The label alone starts nothing, and taking it off stops the plan:
     gh label create start-after-merge --force --repo <owner>/<repo> \\
       --description "May start once, after the issue its armed plan names merges"
     gh issue edit <B> --repo <owner>/<repo> --add-label start-after-merge
2. `arm` checks both issues and the launch settings, saves the plan and a copy of the prompt on this computer, and
   comments on issue A that its implementer mustn't start B. Settings are start.py's, fixed until you cancel and arm
   again, so do that if B's tier changes. --hours is at most 72. `--dry-run` shows the result and changes nothing.
3. `watch --detach` checks once, then leaves a process in the background that checks every --every seconds (120 unless
   set) and outlives the chat and terminal that started it, or warns that it may not. Without --detach it watches in the
   foreground. Or have a scheduler of your own run `check`, which checks once and needs nothing but the saved plan.
4. `status` shows each plan, its last check and whether a watcher runs. `cancel` ends a plan and its watcher.
5. To resume after a restart or a stop, run the same `watch` or `check` again. An expired, cancelled or failed plan is
   over: arm it again.

Each check starts B only if all of this holds, read afresh:

- the plan isn't cancelled or expired, and B is open, has the label, and has no start recorded;
- GitHub's latest closing event on A names a merged pull request to main in this repo, not a person or a commit;
- each check on the `Required checks:` line of AGENTS.md, as merged, succeeded on the merge commit, in the latest run of
  each workflow, so those checks must also run on pushes to main. `none` needs no check; a missing line stops it;
- Orca answers on this computer.

It then runs start.py with --from-pr, so the records on B decide what happens after an interruption: a start already
recorded is reported, a lost reply is replayed, and nothing is launched over a record. A read that fails, or a check
still running, means waiting. A definite no stops the watch, as does a start that's still uncertain at a second look.

It needs this computer on, awake and signed in, with Orca running. Sleep pauses a watch. A restart ends it, until you
or a scheduler run it again. The plan is a folder under ~/.config/orca-baseline/start-after-merge, with watch.log.

Exit codes: 0 started, already started, or done as asked (with check --dry-run, it would start); 1 stopped, nothing
launched by this run, with the reason and the next step on the last two lines; 2 a usage error; 3 unknown: the start may
have launched, and the last line says what to do; 4 Orca refused the launch, and the plan is over; 5 from check:
waiting, so check again later. REVIEWER_GH and START_ORCA replace the gh and orca commands, as in start.py.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "implementer" / "scripts")]
import merge  # noqa: E402
import start  # noqa: E402
from start import ReadError, first_error, one_line, run, utf8_output  # noqa: E402

LABEL = "start-after-merge"
ROLE = "implementer"
MAX_HOURS = 72
EVERY, MIN_EVERY = 120, 30  # seconds between a watch's checks
NAP = 3  # how soon a sleeping watcher notices that its plan was cancelled
WAITING = 5
OVER = ("started", "failed")  # what start.py settled, so no later check of the plan runs it again
AGAIN = "run this again"
# What Orca's CLI may keep from this session. The rest names the chat, which may be gone by the time of the launch.
KEEP = ("ORCA_CLI_COMMAND", "ORCA_USER_DATA_PATH")
RESULTS = {0: ("started: ", "already started: ", "dry run: "), 1: ("not started: ",), 3: ("unknown: ",),
           4: ("start failed: ",)}
CLOSED_BY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) { state
    timelineItems(last: 1, itemTypes: [CLOSED_EVENT]) { nodes { ... on ClosedEvent { closer { __typename
      ... on PullRequest { url merged baseRefName baseRepository { nameWithOwner } mergeCommit { oid } } } } } } } }
}"""


@dataclass(frozen=True)
class Plan:
    id: str
    repo: str
    after: int
    start: int
    expires: str
    topic: str
    type: str
    agent: str
    model: str
    effort: str

    @property
    def settings(self) -> dict:
        """What a second `arm` must repeat to count as the same plan."""
        return {k: v for k, v in asdict(self).items() if k not in ("id", "expires")}


@dataclass(frozen=True)
class Result:
    code: int
    state: str  # waiting, launching, started, failed, stopped or unknown
    line: str
    next: str = ""


class Stop(Exception):
    """The check has its answer, and nothing after it runs."""

    def __init__(self, code: int, state: str, line: str, next_step: str = ""):
        super().__init__(line)
        self.result = Result(code, state, line, next_step)


class Busy(Exception):
    """Another process holds the lock."""


def no(reason: str, next_step: str) -> Stop:
    return Stop(1, "stopped", f"not started: {reason}", next_step)


def waiting(reason: str) -> Stop:
    return Stop(WAITING, "waiting", f"waiting: {reason}")


# --- the plan on this computer ----------------------------------------------------------------


def now() -> datetime:
    return datetime.now(timezone.utc)


def shown_time(text: str) -> str:
    return datetime.fromisoformat(text).strftime("%Y-%m-%d %H:%M UTC")


def plans_folder() -> Path:
    return Path.home() / ".config" / "orca-baseline" / "start-after-merge"


def plan_folder(repo: str, issue: int) -> Path:
    return plans_folder() / f"{repo.lower().replace('/', '--')}--{issue}"


@contextlib.contextmanager
def locked(path: Path, wait: float = 0) -> Iterator[None]:
    """Hold a lock that the system releases when its process ends, however it ends, so none is ever left behind."""
    with open(path, "a+b") as f:
        deadline = time.monotonic() + wait
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Busy from None
                time.sleep(0.1)
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def being_watched(folder: Path, wait: float = 0) -> bool:
    path = folder / "watch.lock"
    if not path.exists():
        return False
    try:
        with locked(path, wait):
            return False
    except Busy:
        return True


def load(folder: Path) -> Plan:
    path = folder / "plan.json"
    try:
        plan = Plan(**json.loads(path.read_text(encoding="utf-8")))
        datetime.fromisoformat(plan.expires)
        return plan
    except FileNotFoundError:
        raise no("no plan is armed for that issue on this computer", "arm one, as --help shows") from None
    except (OSError, ValueError, TypeError) as e:
        raise no(f"couldn't read the plan {path}: {one_line(e)}", "look at that file, then cancel by deleting its "
                 "folder, or arm again") from None


def last_result(folder: Path, plan: Plan) -> dict:
    """What the plan's last check saved, or {} before its first."""
    try:
        saved = json.loads((folder / "last.json").read_text(encoding="utf-8"))
        return saved if saved["id"] == plan.id and isinstance(saved["line"], str) else {}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def save(folder: Path, plan: Plan, r: Result, unsettled: bool) -> None:
    """Keep a check's result. `unsettled` says a launch may have run whose outcome no check has settled yet."""
    start.write_receipt(folder / "last.json", {"id": plan.id, "at": now().isoformat(), "state": r.state, "code": r.code,
                                               "line": r.line, "next": r.next, "unsettled": unsettled})


def ended(folder: Path, plan: Plan) -> Result | None:
    """Why the plan is over, as this computer knows it, or None while it still counts."""
    again = f"nothing, or to try again, arm a new plan for #{plan.start}"
    last = last_result(folder, plan)
    if last.get("state") in OVER:
        return Result(last["code"], last["state"], last["line"], last["next"])
    if last.get("unsettled"):
        again = f"a launch was under way, so read the start record on #{plan.start}"
    with contextlib.suppress(OSError):
        if (folder / "cancelled").read_text(encoding="utf-8").strip() == plan.id:
            return Result(1, "stopped", "not started: the plan was cancelled", again)
    if now() >= datetime.fromisoformat(plan.expires):
        return Result(1, "stopped", f"not started: the plan expired at {shown_time(plan.expires)}", again)
    return None


# --- the evidence on GitHub -------------------------------------------------------------------


def opted_in(plan: Plan) -> None:
    """Stop unless the issue to start is open and has the label."""
    issue = start.api(f"repos/{plan.repo}/issues/{plan.start}", f"#{plan.start}")
    if issue is None or issue.get("pull_request"):
        raise no(f"#{plan.start} isn't an issue in {plan.repo}", "check the number, then arm a new plan")
    if issue.get("state") != "open":
        raise no(f"#{plan.start} is {issue.get('state')}", f"nothing, unless #{plan.start} should be open")
    if LABEL not in {(label.get("name") or "").lower() for label in issue.get("labels") or []}:
        raise no(f"#{plan.start} doesn't have the `{LABEL}` label, so its start isn't approved",
                 f"if the owner approved it, add the label and {AGAIN}")


def merged(plan: Plan) -> tuple[str, str]:
    """The link and merge commit of the pull request whose merge to main closed the issue before."""
    owner, name = plan.repo.split("/")
    out = start.gh("api", "graphql", "-f", f"query={CLOSED_BY}", "-f", f"owner={owner}", "-f", f"name={name}",
                   "-F", f"number={plan.after}")
    unread = ReadError(f"couldn't read what closed #{plan.after}: {first_error(out)}")
    if out.returncode != 0:
        raise unread
    try:
        issue = json.loads(out.stdout)["data"]["repository"]["issue"]
        if issue["state"] == "OPEN":
            raise waiting(f"#{plan.after} is still open")
        pr = issue["timelineItems"]["nodes"][-1]["closer"] or {}  # no closer: a person closed it
        if pr.get("__typename") != "PullRequest" or pr["merged"] is not True:
            raise no(f"#{plan.after} was closed without a merged pull request, so nothing shows it was finished",
                     f"start #{plan.start} yourself if it should start anyway")
        where = pr["baseRepository"]["nameWithOwner"]
        if where.lower() != plan.repo.lower() or pr["baseRefName"] != "main":
            raise no(f"#{plan.after} was closed by {pr['url']}, which merged to {pr['baseRefName']} in {where}, not to "
                     f"main in {plan.repo}", f"start #{plan.start} yourself if it should start anyway")
        return pr["url"], pr["mergeCommit"]["oid"].lower()
    except (ValueError, LookupError, TypeError, AttributeError):
        raise unread from None


def checked(plan: Plan, sha: str) -> None:
    """Stop unless each required check succeeded on the merge commit, by the merge script's own reading of both."""
    owner, name = plan.repo.split("/")
    agents = merge.Agents(merge.read_agents(owner, name, sha).text, f"AGENTS.md at {sha[:7]}")
    try:
        names = merge.required_checks(agents)
    except merge.Unknown as e:
        raise no(str(e), f"fix that line, then start #{plan.start} yourself") from None
    if names is None:
        raise no(f"{agents.where} has no `Required checks:` line, so nothing says which checks must pass",
                 f"start #{plan.start} yourself, and add the line, or `Required checks: none`, for next time")
    if not names:
        return
    jobs, runs = merge.workflow_checks(owner, name, sha, pull_request_only=False)
    fix = f"fix or rerun it, then {AGAIN}"
    for check in names:
        found = [j for j in jobs if j.name == check]
        if bad := [j for j in found if j.status == "completed" and j.conclusion != "success"]:
            raise no(f"`{check}` is {bad[0].state} on the merge commit {sha[:7]}, in {bad[0].where}", fix)
        if any(j.status != "completed" for j in found):
            raise waiting(f"`{check}` is still running on the merge commit {sha[:7]}")
        broken = [r for r in runs if r.status == "completed" and r.conclusion not in ("success", "skipped")]
        if not found and broken:
            raise no(f"`{check}` didn't run on the merge commit {sha[:7]}: {broken[0].where} is {broken[0].state}", fix)
        if not found:
            raise waiting(f"`{check}` hasn't run yet on the merge commit {sha[:7]}")


def evidence(plan: Plan) -> str:
    """The merged pull request's link, once GitHub shows everything the start needs."""
    owner, name = plan.repo.split("/")
    records = start.pick_records(owner, name, start.Pick(plan.start), start.whoami())
    if done := [r for r in records if r.kind == "started" and r.role == ROLE]:
        raise Stop(0, "started", f"already started: {ROLE} for #{plan.start} in "
                   f"{done[0].data.get('display') or 'an unnamed workspace'}, recorded at {done[0].url}")
    opted_in(plan)
    link, sha = merged(plan)
    checked(plan, sha)
    return link


def orca_problem() -> str:
    """Why Orca can't launch here now, or "". A launch sent while it isn't running is refused, which ends the plan."""
    out, failure = start.orca(["status", "--json"], Path.home(), timeout=start.TIMEOUT)
    reply = start.reply_json(out) or {}
    with contextlib.suppress(KeyError, TypeError):
        if reply["result"]["runtime"]["reachable"] is True:
            return ""
    return "Orca isn't running on this computer" + (f": {failure}" if failure else "")


# --- one check --------------------------------------------------------------------------------


def run_start(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return run([sys.executable, str(HERE / "start.py"), *args], cwd=cwd)


def start_args(plan: Plan, prompt: Path) -> list[str]:
    return ["--repo", plan.repo, "--pick", str(plan.start), "--role", ROLE, "--topic", plan.topic, "--type", plan.type,
            "--agent", plan.agent, "--model", plan.model, "--effort", plan.effort, "--prompt-file", str(prompt)]


def read_start(out: subprocess.CompletedProcess, issue: int) -> Result:
    """start.py's result, from the exit code and last lines its help promises. Anything else is unknown."""
    lines = [line for line in out.stdout.splitlines() if line.strip()]
    step = lines.pop().removeprefix("next: ") if lines and lines[-1].startswith("next: ") else ""
    line = lines[-1] if lines else ""
    if out.returncode == 2:  # refused before it read or changed anything
        return Result(1, "stopped", f"not started: start.py refused its arguments: {first_error(out)}",
                      "cancel, then arm a new plan")
    if not line.startswith(RESULTS.get(out.returncode, ("\0",))):
        return Result(3, "unknown", f"unknown: start.py ended without a result ({first_error(out)})",
                      f"read the start record on #{issue}, then {AGAIN}")
    if out.returncode == 1 and step == AGAIN:  # it couldn't read or post, and launched nothing
        return Result(WAITING, "waiting", f"waiting: {line.removeprefix('not started: ')}")
    return Result(out.returncode, {0: "started", 1: "stopped", 3: "unknown", 4: "failed"}[out.returncode], line, step)


def attempt(folder: Path, plan: Plan, dry_run: bool) -> Result:
    try:
        if over := ended(folder, plan):
            return over
        link = evidence(plan)
        if problem := orca_problem():
            raise waiting(problem)
        opted_in(plan)  # again, and then the plan, so that a withdrawal counts right up to the launch
        if over := ended(folder, plan):
            return over
        if not dry_run:
            save(folder, plan, Result(3, "launching", f"unknown: a launch of #{plan.start} was under way",
                                      f"{AGAIN}: it reads the start record on #{plan.start} first"), unsettled=True)
        return read_start(run_start([*start_args(plan, folder / "prompt.md"), "--from-pr", link,
                                     *(["--dry-run"] if dry_run else [])], folder), plan.start)
    except Stop as e:
        return e.result
    except (ReadError, merge.Unknown) as e:
        return Result(WAITING, "waiting", f"waiting: {e}")
    except start.Refused as e:
        return Result(1, "stopped", f"not started: {e.reason}", e.next_step)
    except start.Unknown as e:
        return Result(3, "unknown", f"unknown: {e.reason}", e.next_step)


def one_check(folder: Path, plan: Plan, dry_run: bool = False) -> Result:
    """Check once, alone: the lock keeps two checks on this computer from both going on to a launch."""
    try:
        with contextlib.nullcontext() if dry_run else locked(folder / "check.lock"):
            if load(folder).id != plan.id:
                return Result(1, "stopped", "not started: a newer plan replaced this one", "nothing")
            unsettled = last_result(folder, plan).get("unsettled", False)
            result = attempt(folder, plan, dry_run)
            if not dry_run:
                save(folder, plan, result, result.state == "unknown" or (unsettled and result.state not in OVER))
            return result
    except Busy:
        return Result(WAITING, "waiting", "waiting: another check of this plan is running")
    except Stop as e:
        return e.result


def report(r: Result) -> int:
    print(r.line)
    if r.next:
        print(f"next: {r.next}")
    return r.code


# --- the commands -----------------------------------------------------------------------------


def tell(plan: Plan, body: str) -> str:
    """Comment on the issue before, whose implementer reads it at the merge; the error, or "" once it's posted."""
    return start.send_body("POST", f"repos/{plan.repo}/issues/{plan.after}/comments", body + "\n")[1]


def arm(a: argparse.Namespace) -> int:
    folder = plan_folder(a.repo, a.start)
    plan = Plan(secrets.token_hex(6), a.repo, a.after, a.start, (now() + timedelta(hours=a.hours)).isoformat(),
                a.topic, a.type, a.agent, a.model, a.effort)
    prompt = start.read_prompt(a.prompt_file) + "\n"

    def armed() -> Plan | None:
        """The plan already armed for this issue, if it still counts."""
        old = load(folder) if (folder / "plan.json").exists() else None
        if old is None or ended(folder, old):
            return None
        if old.settings != plan.settings or (folder / "prompt.md").read_text(encoding="utf-8") != prompt:
            raise no(f"another plan is armed for #{a.start}, after #{old.after}", "cancel it, then arm this one")
        return old

    def already(old: Plan) -> int:
        print(f"already armed: #{a.start} after #{a.after}, until {shown_time(old.expires)}")
        return 0

    if old := armed():
        return already(old)
    try:
        evidence(plan)
        news = "everything it waits for has happened, so the first check starts it"
    except Stop as e:
        if e.result.code != WAITING:
            raise
        news = e.result.line
    except (ReadError, merge.Unknown) as e:
        raise no(str(e), AGAIN) from None
    if problem := orca_problem():
        raise no(problem, f"start Orca, then {AGAIN}")
    tried = read_start(run_start([*start_args(plan, Path(a.prompt_file).resolve()), "--dry-run"], Path.cwd()), a.start)
    if not tried.line.startswith("dry run: would record"):
        raise Stop(tried.code or 1, tried.state, tried.line, tried.next or "settle that start first")
    if a.dry_run:
        print(tried.line)
        print(f"dry run: would arm #{a.start} after #{a.after}, until {shown_time(plan.expires)}; {news}")
        return 0
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with locked(folder / "check.lock", wait=NAP):
            if old := armed():
                return already(old)
            (folder / "prompt.md").write_text(prompt, encoding="utf-8", newline="\n")
            if not start.write_receipt(folder / "plan.json", asdict(plan)):
                raise no(f"couldn't save the plan in {folder}", AGAIN)
    except OSError as e:
        raise no(f"couldn't save the plan in {folder}: {e}", AGAIN) from None
    if err := tell(plan, f"Handoff armed: #{a.start} starts by itself once this issue's pull request merges to `main` "
                         f"and its checks pass, until {shown_time(plan.expires)}. Implementer of #{a.after}: don't "
                         f"start #{a.start} yourself, even if the merge reply names it."):
        (folder / "plan.json").unlink(missing_ok=True)
        raise no(f"couldn't tell #{a.after}'s implementer not to start #{a.start}: {err}; nothing is armed", AGAIN)
    print(f"armed: #{a.start} after #{a.after}, until {shown_time(plan.expires)}; {news}")
    print("next: run `watch --detach`, or have your scheduler run `check`; nothing watches it yet")
    return 0


def nap(folder: Path, plan: Plan, seconds: float) -> None:
    """Sleep until the next check, or until the plan is over or replaced, whichever comes first."""
    until = time.monotonic() + seconds
    while (left := until - time.monotonic()) > 0:
        time.sleep(min(NAP, left))
        with contextlib.suppress(Stop):
            if load(folder).id == plan.id and not ended(folder, plan):
                continue
        return


def watch(a: argparse.Namespace) -> int:
    folder = plan_folder(a.repo, a.start)
    plan = load(folder)
    if a.detach:
        return detach(folder, plan, a.every)
    try:
        with locked(folder / "watch.lock", wait=2 * NAP):
            said, looked_again = "", False
            while True:
                r = one_check(folder, plan)
                if r.line != said:
                    print(f"{now():%Y-%m-%d %H:%M:%S} {r.line}", flush=True)
                    said = r.line
                if r.code not in (WAITING, 3) or (r.code == 3 and looked_again):
                    return report(r)
                # start.py never launches over a record, so one more look is safe: it replays a lost reply, or finds
                # that another session finished the start. After that, it's the owner's to settle.
                looked_again = looked_again or r.code == 3
                nap(folder, plan, a.every)
    except Busy:
        raise no("another watcher already has this plan", "nothing; `status` shows it") from None


def background(cmd: list[str], cwd: Path, log: Path) -> tuple[subprocess.Popen, bool]:
    """Start a process that this shell's end doesn't end, and whether that couldn't be made sure."""
    with open(log, "ab") as out:
        own = {"cwd": cwd, "stdin": subprocess.DEVNULL, "stdout": out, "stderr": out}
        if os.name != "nt":
            return subprocess.Popen(cmd, start_new_session=True, **own), False
        # A console of its own that nobody sees, so that closing this one can't end it, and outside this shell's job, a
        # group of processes that Windows may end together. A job can refuse that, or let it leave only an inner job.
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        try:
            child = subprocess.Popen(cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **own)
        except PermissionError:
            child = subprocess.Popen(cmd, creationflags=flags, **own)
    import ctypes
    from ctypes import wintypes
    held = wintypes.BOOL()
    known = ctypes.WinDLL("kernel32").IsProcessInJob(wintypes.HANDLE(int(child._handle)), None, ctypes.byref(held))
    return child, not known or bool(held.value)


def detach(folder: Path, plan: Plan, every: int) -> int:
    """Check once here, so a plan that can't go on says so, then leave the watch to a process of its own."""
    log = folder / "watch.log"

    def watching(what: str) -> int:
        print(f"watching: {what} for #{plan.start} after #{plan.after}, until {shown_time(plan.expires)}; log {log}")
        return 0

    if being_watched(folder, wait=2 * NAP):  # long enough for the watcher of an earlier plan to end
        return watching("a watcher already runs")
    r = one_check(folder, plan)
    if r.code != WAITING:
        return report(r)
    print(r.line)
    cmd = [sys.executable, str(HERE / Path(__file__).name), "watch", "--repo", plan.repo, "--start", str(plan.start),
           "--every", str(every)]
    child, held = background(cmd, folder, log)
    until = time.monotonic() + 30
    while child.poll() is None and time.monotonic() < until:
        if being_watched(folder):
            if held:
                print("warning: this shell keeps its processes in a group, so closing it may end the watcher. Watch "
                      "from another terminal instead, or have a scheduler run `check`")
            return watching("a watcher runs in the background")
        time.sleep(0.2)
    if over := ended(folder, plan):  # it finished before this looked
        return report(over)
    raise no("the watcher didn't start, or already stopped", f"read {log} and `status`, then {AGAIN}")


def status(a: argparse.Namespace) -> int:
    folders = ([plan_folder(a.repo, a.start)] if a.repo else
               sorted(p.parent for p in plans_folder().glob("*/plan.json")))
    for folder in folders:
        try:
            plan = load(folder)
        except Stop as e:
            report(e.result)
            continue
        last, over = last_result(folder, plan), ended(folder, plan)
        r = over or Result(0, "", last.get("line") or "armed: not checked yet", last.get("next") or "")
        seen = f" (last check {shown_time(last['at'])})" if last else ""
        running = "running" if being_watched(folder) else "none" if over else "none, unless a scheduler runs `check`"
        print(f"{plan.repo}: #{plan.start} after #{plan.after}, until {shown_time(plan.expires)}")
        print(f"  {r.line}{seen}" + (f"\n  next: {r.next}" if r.next else ""))
        print(f"  watcher: {running}")
        print(f"  starts: {plan.agent} on {plan.model}, {plan.effort} effort, prompt {folder / 'prompt.md'}")
    if not folders:
        print("none")
    return 0


def cancel(a: argparse.Namespace) -> int:
    folder = plan_folder(a.repo, a.start)
    plan = load(folder)
    over = ended(folder, plan)
    if over and over.state not in OVER:
        print(f"already over: {over.line.removeprefix('not started: ')}")
        return 0
    if not over:
        try:
            (folder / "cancelled").write_text(plan.id, encoding="utf-8")
            # A check that began before the cancellation may be past its last look at the plan, so let it finish.
            with locked(folder / "check.lock", wait=30):
                over = ended(folder, plan)
        except OSError as e:
            raise Stop(3, "unknown", f"unknown: couldn't record the cancellation: {e}", AGAIN) from None
        except Busy:
            raise Stop(3, "unknown", f"unknown: cancelled, but a check still running may be launching #{plan.start}",
                       "run `status` in a few minutes") from None
    if over and over.state in OVER:
        raise no(f"cancelled too late: {over.line}", "nothing: the plan is over")
    err = tell(plan, f"Handoff cancelled: #{plan.start} no longer starts by itself after this issue merges.")
    print(f"cancelled: #{plan.start} won't start by itself after #{plan.after}")
    if last_result(folder, plan).get("unsettled"):
        print(f"warning: a launch was under way before this, so read the start record on #{plan.start}")
    if err:
        print(f"warning: couldn't say so on #{plan.after}, where its implementer is still told not to start it: {err}")
    return 0


def main() -> int:
    utf8_output()
    for name in [n for n in os.environ if n.startswith("ORCA_") and n not in KEEP]:
        del os.environ[name]
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True, metavar="arm | watch | check | status | cancel")
    subs = {f.__name__: commands.add_parser(f.__name__) for f in (arm, watch, status, cancel)}
    subs["check"] = commands.add_parser("check")
    for name, s in subs.items():
        s.add_argument("--repo", required=name != "status", help="the repository of both issues: owner/repo")
        s.add_argument("--start", type=int, required=name != "status", help="the issue to start")
        if name in ("arm", "check"):
            s.add_argument("--dry-run", action="store_true", help="read and report, but change nothing")
    s = subs["arm"]
    s.add_argument("--after", type=int, required=True, help="the issue whose merge the start waits for")
    s.add_argument("--hours", type=float, required=True, help=f"how long the plan counts, at most {MAX_HOURS}")
    s.add_argument("--type", default="feat", help="the branch's type, as in start.py (default feat)")
    for option in ("--topic", "--agent", "--model", "--effort", "--prompt-file"):
        s.add_argument(option, required=True, help="as in start.py")
    s = subs["watch"]
    s.add_argument("--every", type=int, default=EVERY, help=f"seconds between checks, at least {MIN_EVERY}")
    s.add_argument("--detach", action="store_true", help="watch from a background process that outlives this shell")
    a = p.parse_args()

    if a.repo is not None and not re.fullmatch(start.REPO, a.repo):
        p.error(f"--repo needs owner/repo, not {a.repo!r}")
    if a.command == "status" and (a.repo is None) != (a.start is None):
        p.error("--repo and --start go together")
    if a.command == "arm" and a.after == a.start:
        p.error("--after and --start need two different issues")
    if a.command == "arm" and not 0 < a.hours <= MAX_HOURS:
        p.error(f"--hours needs a number above 0 and at most {MAX_HOURS}")
    if a.command == "watch" and a.every < MIN_EVERY:
        p.error(f"--every needs at least {MIN_EVERY} seconds")

    try:
        if a.command == "check":
            folder = plan_folder(a.repo, a.start)
            return report(one_check(folder, load(folder), a.dry_run))
        return {"arm": arm, "watch": watch, "status": status, "cancel": cancel}[a.command](a)
    except Stop as e:
        return report(e.result)
    except start.Refused as e:
        return report(Result(1, "stopped", f"not started: {e.reason}", e.next_step))
    except start.Unknown as e:
        return report(Result(3, "unknown", f"unknown: {e.reason}", e.next_step))
    except KeyboardInterrupt:
        print("interrupted: run the same command again to resume")
        return 130
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    sys.exit(main())
