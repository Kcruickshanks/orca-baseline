"""Tests for the handoff skill's skills/handoff/scripts/start_after_merge.py.

Run from the repo root:

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

Issue #5 is armed to start after issue #4, whose pull request is #44. GitHub is tests/fake_gh_after_merge.py and Orca
is tests/fake_orca.py, so no test reaches the network or launches a workspace: in this process any other command fails
the test, and a process of its own gets a PATH where neither gh nor orca exists. Most tests run the command in this
process, with a clock of their own, and with start.py's own code behind the call that runs it, so a test can stop it at
any call, as a crash would. ProcessTests runs the real command as real processes, kills one, and starts it again.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_start_script as base

SCRIPT = base.START.with_name("start_after_merge.py")
FAKE_GH = Path(__file__).resolve().parent / "fake_gh_after_merge.py"
after = base.load("start_after_merge", SCRIPT)
fake_gh = base.load("fake_gh_after_merge", FAKE_GH)

REPO, BEFORE, NEXT = base.REPO, "acme/widgets#4", base.ISSUE
PR = "https://github.com/acme/widgets/pull/44"
SHA = "a" * 40
PLAN = ["--repo", REPO, "--start", "5"]
MERGED = {"__typename": "PullRequest", "url": PR, "merged": True, "baseRefName": "main",
          "baseRepository": {"nameWithOwner": REPO}, "mergeCommit": {"oid": SHA}}


def job(status: str = "completed", conclusion: str | None = "success", name: str = "ci-result") -> dict:
    return {"name": name, "status": status, "conclusion": conclusion}


class Scenario(base.Scenario):
    """#4 open, and #5 open with the opt-in label, both with GitHub's and Orca's state in the fakes' files."""

    def __init__(self) -> None:
        super().__init__()
        self.gh.update(closers={}, files={f"{REPO}@{SHA}:AGENTS.md": "- **Required checks:** `ci-result`\n"},
                       runs={REPO: []}, prs={}, reviews={}, check_runs={}, statuses={})
        self.gh["issues"][NEXT]["labels"] = [after.LABEL]
        self.add_issue(BEFORE)
        self.clock = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
        self.ticks = 0.0
        self.sleeps = 0
        self.asleep = {}  # the n-th sleep of a run -> what changes during it
        self.during = {}  # a call's tag -> what changes just before it, once
        self.mine = False  # whether this command runs, not an ordinary start
        self.plans = self.dir / "home" / ".config" / "orca-baseline" / "start-after-merge"
        self.folder = self.plans / "acme--widgets--5"

    # --- the world ---

    def merge(self, closer: dict | None = MERGED, **changed) -> None:
        self.gh["issues"][BEFORE]["state"] = "closed"
        self.gh["closers"].setdefault(BEFORE, []).append({**closer, **changed} if closer else closer)

    def ci(self, *jobs: dict, status: str = "completed", conclusion: str | None = "success") -> None:
        """The CI run that the push of the merge commit started."""
        self.gh["runs"][REPO] = [{"id": 900, "workflow_id": 1, "name": "CI", "event": "push", "head_sha": SHA,
                                  "created_at": "2026-12-09T12:00:00Z", "run_attempt": 1, "status": status,
                                  "conclusion": conclusion, "attempts": {"1": list(jobs)}}]

    def ready(self) -> None:
        self.merge()
        self.ci(job())

    def on_disk(self, change) -> None:
        """Change the fakes' state while the command runs, as GitHub and Orca change by themselves."""
        self.gh, self.orca = (json.loads(p.read_text(encoding="utf-8")) for p in (self.gh_path, self.orca_path))
        change()
        self.write()

    def write(self) -> None:
        self.gh_path.write_text(json.dumps(self.gh), encoding="utf-8")
        self.orca_path.write_text(json.dumps(self.orca), encoding="utf-8")

    def sleep(self, seconds: float) -> None:
        self.ticks += seconds
        self.clock += timedelta(seconds=seconds)
        self.sleeps += 1
        if change := self.asleep.pop(self.sleeps, None):
            self.on_disk(change)

    # --- running ---

    def tag(self, cmd: list[str]) -> str:
        if cmd[2:3] == ["status"]:
            return "status"
        if cmd[2:4] == ["api", "graphql"]:
            return "closer"
        return super().tag(cmd)

    def fake_run(self, cmd: list[str], cwd=None, timeout=None) -> subprocess.CompletedProcess:
        if cmd[1] == str(base.START):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(sys, "argv", cmd[1:]), mock.patch.object(after.start, "here", lambda: Path(cwd)), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = after.start.main()
            return subprocess.CompletedProcess(cmd, code, out.getvalue(), err.getvalue())
        if change := self.during.pop(self.tag(cmd), None):
            self.on_disk(change)
        if cmd[1] == str(base.FAKE_ORCA):
            chat = [n for n in os.environ if n.startswith("ORCA_") and n not in after.KEEP]
            assert not (self.mine and chat), f"Orca was called as the chat: {chat}"
            return super().fake_run(cmd, cwd, timeout)
        assert cmd[1] in (str(FAKE_GH), str(base.FAKE_GH)), f"unexpected command {cmd}"
        return super().fake_run([cmd[0], str(base.FAKE_GH), *cmd[2:]], cwd, timeout)

    def go(self, *argv: str) -> subprocess.CompletedProcess:
        """Run the command once in this process, from the state the last run left."""
        self.gh["log"], self.orca["log"], self.calls, self.seen, self.sleeps = [], [], [], {}, 0
        self.write()
        env = {"REVIEWER_GH": str(FAKE_GH), "FAKE_GH_STATE": str(self.gh_path), "START_ORCA": str(base.FAKE_ORCA),
               "FAKE_ORCA_STATE": str(self.orca_path), "ORCA_AGENT_SESSION_ID": "chat", "ORCA_USER_DATA_PATH": "kept"}
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", [str(SCRIPT), *argv]), \
                mock.patch.object(base, "fake_gh", fake_gh), \
                mock.patch.object(after.start, "run", self.fake_run), \
                mock.patch.object(after.merge, "run", self.fake_run), mock.patch.object(after, "run", self.fake_run), \
                mock.patch.object(after, "now", lambda: self.clock), \
                mock.patch.object(after, "time", SimpleNamespace(sleep=self.sleep, monotonic=lambda: self.ticks)), \
                mock.patch.object(after, "plans_folder", lambda: self.plans), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.mine = True
            try:
                code = after.main()
                assert os.environ["ORCA_USER_DATA_PATH"] == "kept"
            except SystemExit as e:
                code = e.code
            except base.Crash:
                code = "crash"
            self.mine = False
        self.gh, self.orca = (json.loads(p.read_text(encoding="utf-8")) for p in (self.gh_path, self.orca_path))
        return subprocess.CompletedProcess(argv, code, out.getvalue(), err.getvalue())

    def arm(self, *extra: str, hours: str = "10") -> subprocess.CompletedProcess:
        return self.go("arm", *PLAN, "--after", "4", "--hours", hours, "--topic", "export-csv", "--agent", "agent-x",
                       "--model", "model-y", "--effort", "high", "--prompt-file", str(self.prompt), *extra)

    def plan(self) -> dict:
        return json.loads((self.folder / "plan.json").read_text(encoding="utf-8"))

    def notices(self) -> list[str]:
        return [c["body"] for c in self.gh["comments"][BEFORE]]

    def posts(self) -> list:
        return [call for call in self.gh["log"] if "-X" in call]


class Case(unittest.TestCase):
    def scenario(self, armed: bool = True) -> Scenario:
        s = Scenario()
        self.addCleanup(s.cleanup)
        if armed:
            self.assertResult(s.arm(), 0, "armed: #5 after #4, until 2026-12-09 22:00 UTC")
        return s

    def assertResult(self, out: subprocess.CompletedProcess, code, text: str) -> None:
        self.assertEqual(out.returncode, code, out.stdout + out.stderr)
        self.assertIn(text, out.stdout)

    def assertNothingStarted(self, s: Scenario) -> None:
        self.assertEqual(s.launches(), [])
        self.assertEqual(s.kinds(), [], "a start was recorded")


class ArmTests(Case):
    def test_arming_saves_the_plan_and_tells_the_implementer_before_not_to_start_it(self):
        s = self.scenario(armed=False)
        out = s.arm()
        self.assertResult(out, 0, "armed: #5 after #4, until 2026-12-09 22:00 UTC; waiting: #4 is still open")
        self.assertIn("nothing watches it yet", out.stdout)
        plan = s.plan()
        self.assertEqual({k: plan[k] for k in ("repo", "after", "start", "topic", "type", "agent", "model", "effort")},
                         {"repo": REPO, "after": 4, "start": 5, "topic": "export-csv", "type": "feat",
                          "agent": "agent-x", "model": "model-y", "effort": "high"})
        self.assertEqual((s.folder / "prompt.md").read_text(encoding="utf-8"), base.PROMPT + "\n")
        notice, = s.notices()
        self.assertTrue(notice.startswith("Handoff armed: #5 starts by itself once this issue's pull request merges"))
        self.assertIn("until 2026-12-09 22:00 UTC. Implementer of #4: don't start #5 yourself", notice)
        self.assertNothingStarted(s)

    def test_a_dry_run_changes_nothing(self):
        s = self.scenario(armed=False)
        self.assertResult(s.arm("--dry-run"), 0, "dry run: would arm #5 after #4")
        self.assertEqual((s.plans.exists(), s.posts()), (False, []))

    def test_the_same_plan_again_changes_nothing_and_another_is_refused(self):
        s = self.scenario()
        before = (s.folder / "plan.json").read_bytes()
        self.assertResult(s.arm(), 0, "already armed: #5 after #4")
        self.assertResult(s.arm("--type", "fix"), 1, "not started: another plan is armed for #5, after #4")
        self.assertEqual(((s.folder / "plan.json").read_bytes(), len(s.notices())), (before, 1))

    def test_it_refuses_what_could_never_start(self):
        def closed_by_hand(s): s.merge(None)
        def no_label(s): s.gh["issues"][NEXT]["labels"] = []
        def no_orca(s): s.orca["stopped"] = True
        def unread(s): s.gh["fail"]["closer"] = True
        def flagged(s): s.prompt.write_text("Use " + "ghp_" + "a1B2" * 9 + "\n", encoding="utf-8")
        def elsewhere(s): s.comment(NEXT, s.starting())
        def untold(s): s.gh["fail"]["post"] = "error"
        for change, text in ((closed_by_hand, "#4 was closed without a merged pull request"),
                             (no_label, "#5 doesn't have the `start-after-merge` label"),
                             (no_orca, "Orca isn't running"), (unread, "couldn't read what closed #4"),
                             (flagged, "orca-baseline's check found"), (elsewhere, "was already started from"),
                             (untold, "couldn't tell #4's implementer not to start #5")):
            with self.subTest(change.__name__):
                s = self.scenario(armed=False)
                change(s)
                self.assertResult(s.arm(), 1, text)
                self.assertFalse((s.folder / "plan.json").exists(), "a plan was armed")
                self.assertEqual(s.launches(), [])

    def test_a_usage_error_exits_2(self):
        s = self.scenario(armed=False)
        for argv in (["arm", *PLAN], ["check"], ["watch", *PLAN, "--every", "5"], ["status", "--repo", REPO], []):
            with self.subTest(argv):
                self.assertEqual(s.go(*argv).returncode, 2)
        self.assertEqual(s.arm(hours="73").returncode, 2)
        self.assertEqual(s.arm("--after", "5").returncode, 2)


class CheckTests(Case):
    def test_a_merged_pull_request_with_its_checks_passed_starts_the_issue_once(self):
        s = self.scenario()
        s.ready()
        self.assertResult(s.go("check", *PLAN), 0, "started: implementer for #5 in Implementer: #5 export-csv on "
                                                   "feat/5-export-csv")
        launch, = s.launches()
        self.assertEqual((launch["prompt"], launch["agent"]), (base.PROMPT, "agent-x"))
        self.assertEqual(s.kinds(), ["starting", "started"])
        starting = s.records()[0].data
        self.assertEqual((starting["from"], starting["model"], starting["effort"], starting["role"]),
                         ("pr:acme/widgets#44", "model-y", "high", "implementer"))
        self.assertEqual(s.labels(), [after.LABEL])
        self.assertResult(s.go("check", *PLAN), 0, "started: implementer for #5")
        self.assertEqual(s.gh["log"], [], "a finished plan reads nothing more")
        (s.folder / "last.json").unlink()  # as if the process died before it saved the result
        self.assertResult(s.go("check", *PLAN), 0, "already started: implementer for #5")
        self.assertEqual(len(s.launches()), 1)

    def test_nothing_else_starts_it(self):
        def still_open(s): pass
        def by_a_person(s): s.merge(None)
        def by_a_commit(s): s.merge({"__typename": "Commit"})
        def unmerged(s): s.merge(merged=False)
        def other_branch(s): s.merge(baseRefName="release")
        def other_repo(s): s.merge(baseRepository={"nameWithOwner": "acme/gadgets"})
        def merged_then_closed_by_hand(s): s.ready(), s.merge(None)
        def reopened(s): s.ready(), s.gh["issues"][BEFORE].update(state="open")
        def no_event_yet(s): s.gh["issues"][BEFORE]["state"] = "closed"
        def no_merge_commit_yet(s): s.merge(mergeCommit=None)
        def closer_unread(s): s.ready(), s.gh["fail"].update(closer=True)
        def comments_unread(s): s.ready(), s.gh["fail"].update(read=1)
        def label_off(s): s.ready(), s.gh["issues"][NEXT].update(labels=["agent-ready"])
        def next_closed(s): s.ready(), s.gh["issues"][NEXT].update(state="closed")
        def no_run(s): s.merge()
        def running(s): s.merge(), s.ci(job("in_progress", None), status="in_progress", conclusion=None)
        def not_listed_yet(s): s.merge(), s.ci(job(name="linux"), status="in_progress", conclusion=None)
        def failed(s): s.merge(), s.ci(job(conclusion="failure"), conclusion="failure")
        def cancelled(s): s.merge(), s.ci(job(conclusion="cancelled"), conclusion="cancelled")
        def skipped(s): s.merge(), s.ci(job(conclusion="skipped"))
        def cancelled_before_it(s): s.merge(), s.ci(job(name="linux"), conclusion="cancelled")
        def runs_unread(s): s.ready(), s.gh["fail"].update(checks=True)
        def agents(text): return lambda s: (s.ready(), s.gh["files"].update({f"{REPO}@{SHA}:AGENTS.md": text}))
        def orca_off(s): s.ready(), s.orca.update(stopped=True)
        def expired(s): s.ready(), setattr(s, "clock", s.clock + timedelta(hours=10))
        def unreadable_record(s): s.ready(), s.comment(NEXT, "<!-- orca-start {broken -->")
        cases = {
            5: [(still_open, "#4 is still open"), (reopened, "#4 is still open"),
                (no_event_yet, "couldn't read what closed #4"), (no_merge_commit_yet, "couldn't read what closed #4"),
                (closer_unread, "couldn't read what closed #4: HTTP 502"), (comments_unread, "couldn't read the comm"),
                (no_run, "`ci-result` hasn't run yet"), (running, "`ci-result` is still running"),
                (not_listed_yet, "`ci-result` hasn't run yet"), (runs_unread, "couldn't read the workflow runs"),
                (orca_off, "Orca isn't running")],
            1: [(by_a_person, "without a merged pull request"), (by_a_commit, "without a merged pull request"),
                (unmerged, "without a merged pull request"), (merged_then_closed_by_hand, "without a merged pull"),
                (other_branch, "merged to release"), (other_repo, "in acme/gadgets, not to main"),
                (label_off, "doesn't have the `start-after-merge` label"), (next_closed, "#5 is closed"),
                (failed, "`ci-result` is failure"), (cancelled, "`ci-result` is cancelled"),
                (skipped, "`ci-result` is skipped"), (cancelled_before_it, "`ci-result` didn't run on the merge"),
                (agents("No such line.\n"), "has no `Required checks:` line"),
                (agents("Required checks: ci-result\n"), "can't read the `Required checks:` line"),
                (expired, "the plan expired")],
            3: [(unreadable_record, "couldn't read the start record")],
        }
        for code, changes in cases.items():
            for change, text in changes:
                with self.subTest(f"{change.__name__}: {text}"):
                    s = self.scenario()
                    change(s)
                    self.assertResult(s.go("check", *PLAN), code, text)
                    self.assertEqual((s.launches(), s.posts()), ([], []))

    def test_a_project_that_requires_no_checks_needs_none(self):
        s = self.scenario()
        s.merge()
        s.gh["files"][f"{REPO}@{SHA}:AGENTS.md"] = "Required checks: none\n"
        self.assertResult(s.go("check", *PLAN), 0, "started: implementer for #5")

    def test_a_withdrawal_counts_right_up_to_the_launch(self):
        def label(s): s.gh["issues"][NEXT]["labels"] = []
        def cancel(s): (s.folder / "cancelled").write_text(s.plan()["id"], encoding="utf-8")
        def expiry(s): s.clock += timedelta(hours=11)
        for change, text in ((label, "doesn't have the `start-after-merge` label"), (cancel, "the plan was cancelled"),
                             (expiry, "the plan expired")):
            with self.subTest(change.__name__):
                s = self.scenario()
                s.ready()
                s.during["status"] = lambda: change(s)  # after every other read
                self.assertResult(s.go("check", *PLAN), 1, text)
                self.assertNothingStarted(s)

    def test_a_dry_run_reads_everything_and_changes_nothing(self):
        s = self.scenario()
        files = {p.name: p.read_bytes() for p in s.folder.iterdir()}
        self.assertResult(s.go("check", *PLAN, "--dry-run"), 5, "waiting: #4 is still open")
        s.ready()
        self.assertResult(s.go("check", *PLAN, "--dry-run"), 0, "dry run: would record the start on")
        self.assertEqual(({p.name: p.read_bytes() for p in s.folder.iterdir()}, s.posts()), (files, []))
        self.assertNothingStarted(s)
        self.assertResult(s.go("check", *PLAN), 0, "started: implementer for #5")

    def test_with_nothing_armed_nothing_runs(self):
        s = self.scenario(armed=False)
        s.ready()
        for command in ("check", "watch", "cancel"):
            self.assertResult(s.go(command, *PLAN), 1, "not started: no plan is armed")
        self.assertResult(s.go("status"), 0, "none")
        self.assertEqual((s.gh["log"], s.launches()), ([], []))

    def test_an_unreadable_plan_starts_nothing_until_its_file_is_deleted(self):
        s = self.scenario()
        s.ready()
        (s.folder / "plan.json").write_text('{"id": "cut sho', encoding="utf-8")
        for out in (s.go("check", *PLAN), s.go("watch", *PLAN), s.arm()):
            self.assertResult(out, 1, "not started: couldn't read the plan")
            self.assertIn("next: delete that file, then arm the plan again", out.stdout)
        self.assertEqual((s.gh["log"], s.launches()), ([], []))
        (s.folder / "plan.json").unlink()
        self.assertResult(s.arm(), 0, "armed: #5 after #4")

    def test_only_one_check_runs_at_a_time(self):
        s = self.scenario()
        s.ready()
        with after.locked(s.folder / "check.lock"):
            self.assertResult(s.go("check", *PLAN), 5, "waiting: another check of this plan is running")
        self.assertEqual(s.gh["log"], [])
        self.assertResult(s.go("check", *PLAN), 0, "started: ")

    def test_a_start_someone_else_made_is_reported_and_not_repeated(self):
        s = self.scenario()
        s.ready()
        s.start(from_pr=PR.replace("https://github.com/", "").replace("/pull/", "#"))  # #4's implementer did it anyway
        self.assertResult(s.go("check", *PLAN), 0, "already started: implementer for #5")
        self.assertEqual(len(s.launches()), 1)

    def test_a_launch_orca_refused_ends_the_plan(self):
        s = self.scenario()
        s.ready()
        s.orca["modes"] = ["reject"]
        self.assertResult(s.go("check", *PLAN), 4, "start failed: Orca refused the launch")
        self.assertResult(s.go("check", *PLAN), 4, "start failed: Orca refused the launch")
        self.assertEqual((s.posts(), s.kinds()), ([], ["failed"]), "a scheduler's next check tried again")
        self.assertResult(s.arm(), 0, "armed: #5 after #4")
        self.assertResult(s.go("check", *PLAN), 0, "started: ")

    def test_a_crash_at_any_call_never_leads_to_a_second_launch(self):
        s = self.scenario()
        s.ready()
        s.go("check", *PLAN)
        points = {(tag, when, n + 1) for tag in set(s.calls) for n in range(s.calls.count(tag))
                  for when in ("before", "after")}
        self.assertGreater(len(points), 20)
        for point in sorted(points):
            with self.subTest(point):
                s = self.scenario()
                s.ready()
                s.crash = point
                self.assertEqual(s.go("check", *PLAN).returncode, "crash")
                again = s.go("check", *PLAN)
                self.assertIn(again.returncode, (0, 3), again.stdout)
                self.assertEqual(s.go("check", *PLAN).returncode, again.returncode)
                self.assertLessEqual(len(s.launches()), 1)
                if again.returncode == 0:
                    self.assertEqual(len(s.launches()), 1)
                    self.assertIn("started", s.kinds())
                else:
                    self.assertEqual(again.stdout.splitlines()[-1], "next: " + base.start_script.OWNER)


class WatchTests(Case):
    def test_it_waits_through_failed_reads_an_open_issue_and_a_running_check(self):
        s = self.scenario()
        s.gh["fail"]["closer"] = True
        s.asleep = {41: lambda: s.merge(), 81: lambda: s.ci(job("in_progress", None), status="in_progress"),
                    121: lambda: s.gh["fail"].update(checks=True),
                    161: lambda: (s.gh["fail"].clear(), s.ci(job()))}
        out = s.go("watch", *PLAN)
        self.assertResult(out, 0, "started: implementer for #5")
        said = [line.split(" ", 2)[2] for line in out.stdout.splitlines() if line.startswith("2026-")]
        for line, start in zip(said, ("waiting: couldn't read what closed #4", "waiting: #4 is still open",
                                      "waiting: `ci-result` hasn't run yet", "waiting: `ci-result` is still running",
                                      "waiting: couldn't read the workflow runs", "started: "), strict=True):
            self.assertTrue(line.startswith(start), out.stdout)
        self.assertEqual(len(s.launches()), 1)

    def test_it_stops_at_the_expiry(self):
        s = self.scenario()
        out = s.go("watch", *PLAN, "--every", "1200")
        self.assertResult(out, 1, "not started: the plan expired at 2026-12-09 22:00 UTC")
        self.assertLess(s.clock, datetime(2026, 12, 9, 22, 1, tzinfo=timezone.utc))
        self.assertEqual(s.calls.count("closer"), 30, "one check every twenty minutes for ten hours")
        self.assertNothingStarted(s)
        self.assertResult(s.go("check", *PLAN), 1, "the plan expired")
        self.assertResult(s.arm(), 0, "armed: #5 after #4, until 2026-12-10 08:00 UTC")

    def test_a_revoked_label_stops_it_and_the_same_command_resumes_it(self):
        s = self.scenario()
        s.asleep = {1: lambda: s.gh["issues"][NEXT].update(labels=[])}
        out = s.go("watch", *PLAN)
        self.assertResult(out, 1, "not started: #5 doesn't have the `start-after-merge` label")
        self.assertIn("next: if the owner approved it, add the label and run this again", out.stdout)
        s.gh["issues"][NEXT]["labels"] = [after.LABEL]
        s.asleep = {1: lambda: s.ready()}
        self.assertResult(s.go("watch", *PLAN), 0, "started: implementer for #5")
        self.assertEqual(len(s.launches()), 1)

    def test_a_lost_reply_is_replayed_and_not_launched_again(self):
        s = self.scenario()
        s.ready()
        s.orca["modes"] = ["lost"]
        self.assertResult(s.go("watch", *PLAN), 0, "started: implementer for #5")
        self.assertEqual((len(s.launches()), len(s.replays())), (1, 1))

    def test_an_uncertain_launch_stops_for_the_owner_after_a_second_look(self):
        s = self.scenario()
        s.ready()
        s.orca["modes"] = ["lost-no-id"]
        out = s.go("watch", *PLAN)
        self.assertResult(out, 3, "unknown: the start recorded at")
        self.assertEqual(out.stdout.splitlines()[-1], "next: " + base.start_script.OWNER)
        self.assertResult(s.go("watch", *PLAN), 3, "unknown: ")  # a restart is no more certain
        self.assertEqual((len(s.launches()), s.replays()), (1, []))
        self.assertResult(s.go("cancel", *PLAN), 0, "warning: a launch was under way before this")
        self.assertResult(s.arm(), 1, "was already started from the merge of acme/widgets#44")

    def test_it_reports_a_start_another_session_finishes_meanwhile(self):
        s = self.scenario()
        s.ready()
        s.comment(NEXT, s.starting(origin="pr:acme/widgets#44"))
        s.asleep = {1: lambda: s.comment(NEXT, "Started implementer for #5 in Implementer: #5 other on feat/5-other.")}
        self.assertResult(s.go("watch", *PLAN), 0, "already started: implementer for #5 in Implementer: #5 other")
        self.assertEqual(s.launches(), [])

    def test_a_watcher_ends_once_its_plan_is_cancelled_or_replaced(self):
        for replaced in (False, True):
            with self.subTest(replaced=replaced):
                s = self.scenario()
                plan = s.plan()

                def change():
                    if replaced:
                        (s.folder / "plan.json").write_text(json.dumps({**plan, "id": "new"}), encoding="utf-8")
                    else:
                        (s.folder / "cancelled").write_text(plan["id"], encoding="utf-8")
                    s.ready()

                s.asleep = {1: change}
                self.assertResult(s.go("watch", *PLAN), 1, "a newer plan replaced" if replaced else "was cancelled")
                self.assertEqual(s.sleeps, 1, "it noticed at once, not at its next check")
                self.assertNothingStarted(s)

    def test_one_plan_has_one_watcher(self):
        s = self.scenario()
        with after.locked(s.folder / "watch.lock"):
            self.assertResult(s.go("watch", *PLAN), 1, "not started: another watcher already has this plan")
            self.assertResult(s.go("watch", *PLAN, "--detach"), 0, "watching: a watcher already runs for #5")
            self.assertResult(s.go("status"), 0, "watcher: running")
        self.assertResult(s.go("status", *PLAN), 0, "watcher: none, unless a scheduler runs `check`")


class CancelAndStatusTests(Case):
    def test_cancel_ends_the_plan_and_tells_the_implementer_before(self):
        s = self.scenario()
        self.assertResult(s.go("cancel", *PLAN), 0, "cancelled: #5 won't start by itself after #4")
        self.assertEqual(s.notices()[-1], "Handoff cancelled: #5 no longer starts by itself after this issue merges.\n")
        s.ready()
        self.assertResult(s.go("check", *PLAN), 1, "not started: the plan was cancelled")
        self.assertNothingStarted(s)
        self.assertResult(s.go("cancel", *PLAN), 0, "already over: the plan was cancelled")
        self.assertEqual(len(s.notices()), 2)
        self.assertResult(s.arm(), 0, "armed: #5 after #4")

    def test_cancel_after_the_start_says_so(self):
        s = self.scenario()
        s.ready()
        s.go("check", *PLAN)
        self.assertResult(s.go("cancel", *PLAN), 1, "not started: cancelled too late: started: implementer for #5")
        self.assertEqual(len(s.notices()), 1)

    def test_cancel_during_a_check_says_it_cannot_tell(self):
        s = self.scenario()
        with after.locked(s.folder / "check.lock"):
            self.assertResult(s.go("cancel", *PLAN), 3, "unknown: cancelled, but a check still running may be")
        s.ready()
        self.assertResult(s.go("check", *PLAN), 1, "not started: the plan was cancelled")

    def test_status_shows_the_plan_and_its_last_check_without_github(self):
        s = self.scenario()
        self.assertResult(s.go("status"), 0, "armed: not checked yet")
        s.go("check", *PLAN)
        out = s.go("status")
        for text in ("acme/widgets: #5 after #4, until 2026-12-09 22:00 UTC", "waiting: #4 is still open (last check "
                     "2026-12-09 12:00 UTC)", "starts: agent-x on model-y, high effort"):
            self.assertResult(out, 0, text)
        self.assertEqual(s.gh["log"], [])


class ProcessTests(Case):
    """The real command, start.py and the fakes, each as a process of its own."""

    def setUp(self) -> None:
        self.s = self.scenario(armed=False)
        nowhere = self.s.dir / "nowhere"
        nowhere.mkdir()
        (self.s.dir / "home").mkdir()
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("ORCA_")}, "PATH": str(nowhere),
                    "HOME": str(self.s.dir / "home"), "USERPROFILE": str(self.s.dir / "home"),
                    "REVIEWER_GH": str(FAKE_GH), "FAKE_GH_STATE": str(self.s.gh_path),
                    "START_ORCA": str(base.FAKE_ORCA), "FAKE_ORCA_STATE": str(self.s.orca_path)}
        self.s.write()
        self.assertResult(self.real("arm", "--after", "4", "--hours", "1", "--topic", "export-csv", "--agent",
                                    "agent-x", "--model", "model-y", "--effort", "high", "--prompt-file",
                                    str(self.s.prompt)), 0, "armed: #5 after #4")

    def command(self, name: str, *extra: str) -> list[str]:
        return [sys.executable, str(SCRIPT), name, *PLAN, *extra]

    def real(self, name: str, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(self.command(name, *extra), capture_output=True, text=True, encoding="utf-8",
                              env=self.env, cwd=self.s.cwd, timeout=120)

    def wait_for(self, what: str, true) -> None:
        until = time.monotonic() + 60
        while not true():
            self.assertLess(time.monotonic(), until, f"no {what} within a minute")
            time.sleep(0.1)

    def checked(self) -> bool:
        """A check has finished, so nothing touches the fakes' files until the next one, 120 seconds later."""
        return (self.s.folder / "last.json").exists() and after.being_watched(self.s.folder)

    def assertStartedOnce(self) -> None:
        self.s.on_disk(lambda: None)
        self.assertEqual((len(self.s.launches()), self.s.kinds()), (1, ["starting", "started"]))

    def test_a_killed_watcher_is_resumed_by_the_same_command_in_a_fresh_process(self):
        watcher = subprocess.Popen(self.command("watch"), env=self.env, cwd=self.s.cwd, stdout=subprocess.DEVNULL)
        try:
            self.wait_for("first check", self.checked)
        finally:
            watcher.kill()
            watcher.wait(30)
        self.wait_for("release of the killed watcher's lock", lambda: not after.being_watched(self.s.folder))
        self.assertIn("watcher: none", self.real("status").stdout)
        self.s.on_disk(self.s.ready)  # #4 merges while nothing watches
        self.assertResult(self.real("watch"), 0, "started: implementer for #5")
        self.assertStartedOnce()
        self.assertResult(self.real("watch"), 0, "started: implementer for #5")
        self.assertStartedOnce()

    def test_a_detached_watcher_outlives_its_command_until_cancelled(self):
        out = self.real("watch", "--detach")
        self.assertResult(out, 0, "watching: a watcher runs in the background for #5 after #4")
        try:
            self.assertIn("watcher: running", self.real("status").stdout)
            self.assertResult(self.real("watch", "--detach"), 0, "watching: a watcher already runs")
            self.wait_for("line in the log", lambda: "still open" in
                          (self.s.folder / "watch.log").read_text(encoding="utf-8"))
        finally:
            cancelled = self.real("cancel")
            self.wait_for("end of the watcher", lambda: not after.being_watched(self.s.folder))
        self.assertResult(cancelled, 0, "cancelled: #5 won't start by itself")
        self.assertIn("the plan was cancelled", (self.s.folder / "watch.log").read_text(encoding="utf-8"))
        self.s.on_disk(lambda: None)
        self.assertEqual(self.s.launches(), [])

    @unittest.skipUnless(os.name == "nt", "only Windows groups processes in jobs")
    def test_a_detached_watcher_its_shell_could_end_comes_with_a_warning(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32")
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))  # it lets no process leave, as Windows defaults to
        self.addCleanup(kernel.CloseHandle, job)
        gate = "import subprocess, sys; input(); sys.exit(subprocess.run(sys.argv[1:]).returncode)"
        shell = subprocess.Popen([sys.executable, "-c", gate, *self.command("watch", "--detach")], env=self.env,
                                 cwd=self.s.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertTrue(kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(shell._handle))))
        try:
            out = shell.communicate("go\n", timeout=120)[0]
        finally:
            self.real("cancel")
            self.wait_for("end of the watcher", lambda: not after.being_watched(self.s.folder))
        self.assertIn("warning: this shell keeps its processes in a group", out)
        self.assertIn("watching: a watcher runs in the background", out)

    def test_checks_at_the_same_moment_start_it_once(self):
        self.s.on_disk(self.s.ready)
        checks = [subprocess.Popen(self.command("check"), env=self.env, cwd=self.s.cwd, stdout=subprocess.PIPE,
                                   text=True, encoding="utf-8") for _ in range(4)]
        results = [(c.communicate(timeout=120)[0], c.returncode) for c in checks]
        self.assertTrue(all(code in (0, 5) for _, code in results), results)
        self.assertIn(0, [code for _, code in results], results)
        self.assertStartedOnce()


if __name__ == "__main__":
    unittest.main()
