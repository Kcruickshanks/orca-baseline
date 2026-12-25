"""Tests for running the implementer's merge step again after it stopped partway, as after-merge.md says.

Run from the repo root:

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

The merge step runs three commands that change something: the merge script, the permanent checkout's update and the
start command, and then marks the workspace done. Each test runs them in after-merge.md's order, stops the run at one
point, as a usage limit, a sleeping computer or an Orca crash would, changes what the owner could change meanwhile,
and runs the whole step again from the top. Every case must end with the pull request merged once, the permanent
checkout fast-forwarded at most once, and at most the one start the owner's merge reply authorized launched.

GitHub is the fakes the two scripts' own tests use: tests/fake_gh_merge.py serves the pull request and its link,
and tests/fake_gh_start.py the issues a start is recorded on. Orca is tests/fake_orca.py. The permanent checkout and
its origin are throwaway Git repos, built once and copied for each test, so the update runs real Git and shows what a
second pull, or a pull cut off partway, really does.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

import test_merge_script as merge_tests
import test_start_script as start_tests

Crash = start_tests.Crash
REPO = "acme/widgets"
PR = merge_tests.PR  # acme/widgets#7, approved, with its checks green
CONTRACT = merge_tests.ISSUE  # acme/widgets#5, which the pull request closes
PICK, NEWER, OLDER = f"{REPO}#9", f"{REPO}#12", f"{REPO}#3"
LABEL = start_tests.LABEL
APPROVED = "Approved by the owner, 2026-12-10; start held."


GIT: dict = {}  # the throwaway repos every test copies, built once by setUpModule


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    """Real Git, with no global or system settings, so the owner's own settings can't change what it does."""
    out = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", env=GIT["env"], timeout=60)
    if check and out.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {out.stderr}")
    return out


def remove(path: Path) -> None:
    """Delete a folder, Git's read-only object files included, which Windows won't delete as they are."""
    def writable(func, target, _exc) -> None:
        os.chmod(target, 0o700)
        func(target)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=writable)
    else:
        shutil.rmtree(path, onerror=writable)


def setUpModule() -> None:
    """The permanent checkout one commit behind its origin, whose `merged` branch holds the pull request's merge."""
    root = Path(tempfile.mkdtemp(prefix="merge-step-git-")).resolve()
    unittest.addModuleCleanup(remove, root)
    (root / "gitconfig").write_text("", encoding="utf-8")
    GIT.update(root=root, template=root / "template", env={
        **os.environ, "GIT_CONFIG_GLOBAL": str(root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com", "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com", "GIT_TERMINAL_PROMPT": "0"})
    origin, seed, permanent = root / "template" / "origin.git", root / "seed", root / "template" / "permanent"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("init", "-q", "-b", "main", str(seed))
    for files, message, ref in (({"a.txt": "one\n"}, "Before the merge", "main"),
                                ({"a.txt": "two\n", "b.txt": "new\n"}, "The merge", "merged")):
        for name, text in files.items():
            (seed / name).write_text(text, encoding="utf-8")
        git("-C", str(seed), "add", "-A")
        git("-C", str(seed), "commit", "-q", "-m", message)
        git("-C", str(seed), "push", "-q", str(origin), f"HEAD:refs/heads/{ref}")
        if ref == "main":
            git("clone", "-q", str(origin), str(permanent))
            git("-C", str(permanent), "remote", "set-url", "origin", "../origin.git")  # so a copy pulls its own
    GIT["before"] = git("-C", str(origin), "rev-parse", "main").stdout.strip()
    GIT["merged"] = git("-C", str(origin), "rev-parse", "merged").stdout.strip()


class Checkout:
    """The permanent checkout on main and its origin, copied from the module's throwaway repos.

    GitHub's merge moves origin's main to its `merged` branch once the fake pull request merges, so the permanent
    checkout is one commit behind until the merge step pulls it. Step 3 takes the permanent checkout's path from
    `git worktree list`, which the test leaves out, since it gives the same path every time.
    """

    def __init__(self) -> None:
        root = Path(tempfile.mkdtemp(dir=GIT["root"])) / "git"
        shutil.copytree(GIT["template"], root)
        self.origin, self.permanent = root / "origin.git", root / "permanent"
        self.before, self.merged = GIT["before"], None

    def land(self) -> None:
        """GitHub merged the pull request: origin's main moves to the merge, once."""
        if self.merged is None:
            git("-C", str(self.origin), "update-ref", "refs/heads/main", "refs/heads/merged")
            self.merged = GIT["merged"]

    def head(self) -> str:
        return git("-C", str(self.permanent), "rev-parse", "HEAD").stdout.strip()

    def fast_forwards(self) -> int:
        log = git("-C", str(self.permanent), "reflog", "show", "main", "--format=%gs").stdout
        return sum(line.startswith("pull --ff-only: Fast-forward") for line in log.splitlines())

    def files(self) -> dict[str, str]:
        """The permanent checkout's files and Git's lock, as the next run finds them."""
        found = {p.name: p.read_text(encoding="utf-8") for p in self.permanent.iterdir() if p.is_file()}
        found["index.lock"] = str((self.permanent / ".git" / "index.lock").exists())
        return found

    def update(self, stop: str | None) -> str:
        """Step 3: pull the permanent checkout only if it's clean and on main; if it isn't, or the pull fails,
        leave it and say so. `stop` cuts the pull off partway."""
        path = str(self.permanent)
        branch = git("-C", path, "branch", "--show-current").stdout.strip()
        status = git("-C", path, "status", "--porcelain").stdout
        if branch != "main":
            return f"left: the permanent checkout is on {branch or 'a detached head'}"
        if status.strip():
            return f"left: the permanent checkout has changes: {' '.join(status.split())}"
        if stop:
            self.interrupt(Path(path), stop)
            raise Crash(f"stopped during the pull ({stop})")
        pull = git("-C", path, "pull", "--ff-only", check=False)
        if pull.returncode != 0:
            lines = pull.stderr.strip().splitlines() or [f"exit status {pull.returncode}"]
            return f"left: the pull failed: {next((l for l in lines if l.startswith(('error:', 'fatal:'))), lines[0])}"
        return "updated"

    def interrupt(self, path: Path, how: str) -> None:
        """What a pull leaves when its process dies partway."""
        if how == "fetched":  # the download finished; the fast-forward never began
            git("-C", str(path), "fetch", "-q")
            return
        (path / ".git" / "index.lock").write_text("", encoding="utf-8")  # the lock a killed Git leaves
        if how == "half-written":  # it also wrote some of the merge's files before it died
            (path / "a.txt").write_text("two\n", encoding="utf-8")
            (path / "b.txt").write_text("new\n", encoding="utf-8")


def result(out: subprocess.CompletedProcess) -> str:
    """The start command's result line: its last line before any `next:` line."""
    lines = [line for line in out.stdout.splitlines() if not line.startswith(("next: ", "warning: "))]
    return lines[-1] if lines else ""


@dataclass
class Run:
    """What one run of the merge step did, and what its report to the owner would say."""
    stopped: str | None = None
    merged: str | None = None
    checkout: str | None = None
    started: str | None = None
    starts: list[str] = field(default_factory=list)  # the result line of each run of the start command
    start_code: object = None
    done: bool = False
    asks: list[str] = field(default_factory=list)


class MergeStep:
    """One merge step, for PR #7, run as after-merge.md says, as many times as a test asks.

    `starts` is what the pull request carries: "merging" for a `Merging starts #9.` line, or "next" for a Next up
    block whose top pick is `#9 ...: Needs you to scope it`, which the owner's "merge, go" picks. The step takes the
    pick and role from nothing else, and leaves every other decision, such as whether #9 is still the oldest
    `agent-ready` issue, to the start command. It runs that again once when its `next:` line says to.
    """

    def __init__(self, starts: str) -> None:
        self.starts = starts
        self.merge_side = merge_tests.Scenario()
        self.start_side = start_tests.Scenario()
        self.git = Checkout()
        s = self.start_side
        s.gh["issues"][start_tests.ISSUE].update(state="closed", labels=[])  # the contract, which the merge closes
        s.add_issue(PICK, labels=[LABEL] if starts == "merging" else [])
        s.add_issue(NEWER, labels=[LABEL])  # a later follow-up, which this merge never starts
        self.held = False  # whether the owner's reply was "merge, hold #9"
        self.spelling = PR  # how this run types the pull request, which a rerun may type differently
        self.stop: str | None = None  # where the next run stops: after the merge, during the pull, or after the start
        self.merges = 0  # `gh pr merge` calls, across every run

    def cleanup(self) -> None:
        self.merge_side.cleanup()
        self.start_side.cleanup()

    # --- the commands ---

    def merge(self, *extra: str) -> tuple[object, str]:
        """The merge script, against the pull request's fake."""
        m = self.merge_side
        m.state["log"] = []
        m.state_path.write_text(json.dumps(m.state), encoding="utf-8")
        argv = ["--pr", self.spelling, "--contract", CONTRACT, *extra]

        def run(cmd: list[str], cwd=None, timeout=None) -> subprocess.CompletedProcess:
            out = merge_tests.fake_run(cmd, cwd, timeout)
            if cmd[2:4] == ["pr", "merge"]:
                self.merges += 1
                if self.stop == "after the merge":
                    self.stop = None
                    raise Crash("stopped after the merge")
            return out

        stdout = io.StringIO()
        env = {"REVIEWER_GH": str(merge_tests.FAKE_GH), "FAKE_GH_STATE": str(m.state_path)}
        try:
            with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["merge.py", *argv]), \
                    mock.patch.object(merge_tests.merge_script, "run", run), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
                code = merge_tests.merge_script.main()
        finally:
            m.state = json.loads(m.state_path.read_text(encoding="utf-8"))
            if m.state["prs"][PR]["state"] == "MERGED":
                self.git.land()
        return code, stdout.getvalue()

    def link(self) -> str:
        """`gh pr view <N> --repo <owner>/<repo> --json url --jq .url`, against the pull request's fake."""
        m = self.merge_side
        repo, number = self.spelling.split("#")
        m.state_path.write_text(json.dumps(m.state), encoding="utf-8")
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"FAKE_GH_STATE": str(m.state_path)}), contextlib.redirect_stdout(out):
            code = merge_tests.fake_gh.main(["pr", "view", number, "--repo", repo, "--json", "url", "--jq", ".url"])
        m.state = json.loads(m.state_path.read_text(encoding="utf-8"))
        if code != 0:
            raise AssertionError("fake gh pr view failed")
        return out.getvalue().strip()

    def orca(self, *args: str) -> None:
        s = self.start_side
        s.orca_path.write_text(json.dumps(s.orca), encoding="utf-8")
        with mock.patch.dict(os.environ, {"FAKE_ORCA_STATE": str(s.orca_path)}), \
                contextlib.redirect_stdout(io.StringIO()):
            code = start_tests.fake_orca.main(list(args), str(s.cwd))
        s.orca = json.loads(s.orca_path.read_text(encoding="utf-8"))
        if code != 0:
            raise AssertionError(f"fake orca {args} failed")

    def start(self, run: Run) -> None:
        """Step 4: start the one pick the pull request and the owner's reply name, tied to this merge."""
        s = self.start_side
        if self.starts == "merging":
            if self.held:
                run.started = "nothing: the owner held #9"
                return
            role, claim = "implementer", True
        else:
            role, claim = "coordinator", False  # the block's line says "Needs you to scope it"
        s.prompt.write_text(f"Run the {role} skill for https://github.com/{REPO}/issues/9\n", encoding="utf-8")
        args = {"pick": "9", "role": role, "topic": "follow-up", "from_pr": self.link(), "claim": claim}
        for _ in range(2):
            out = s.start(**args)
            if out.returncode == "crash":
                raise Crash("stopped inside the start command")
            run.starts.append(result(out))
            if out.stdout.strip().splitlines()[-1] != "next: run this again":
                break
        run.started, run.start_code = result(out), out.returncode
        if out.returncode in (3, 4):
            run.asks.append(out.stdout.strip().splitlines()[-1])

    # --- the step ---

    def run(self) -> Run:
        """after-merge.md's steps 1, 3, 4 and 5 in order, stopping where the test said."""
        run = Run()
        try:
            for extra in (("--dry-run",), ()):  # step 1: the dry run, then the merge
                code, out = self.merge(*extra)
                last = out.strip().splitlines()[-1]
                if code != 0 or not last.startswith(("dry run: would merge ", "merged ")):
                    raise AssertionError(f"the merge script didn't clear the merge: {out}")
            run.merged = last.removeprefix("merged ")
            run.checkout = self.git.update(self.stop if self.stop in ("fetched", "locked", "half-written") else None)
            if run.checkout != "updated":
                run.asks.append(run.checkout)
            self.start(run)
            if self.stop == "after the start":
                raise Crash("stopped after the start")
            self.orca("worktree", "set", "--worktree", f"id:{start_tests.SOURCE['id']}",
                      "--workspace-status", "completed", "--json")
            run.done = True
        except Crash as e:
            run.stopped = str(e)
            self.stop = None
        return run

    # --- reading the outcome ---

    def records(self, ref: str = PICK) -> list:
        return self.start_side.records(ref)

    def labels(self, ref: str) -> list[str]:
        return self.start_side.labels(ref)

    def launches(self) -> list[dict]:
        return self.start_side.launches()


class MergeStepTestCase(unittest.TestCase):
    def step(self, starts: str = "merging") -> MergeStep:
        step = MergeStep(starts)
        self.addCleanup(step.cleanup)
        return step

    def twice(self, step: MergeStep, stopped: str, between=None) -> Run:
        """Run the step until it stops, let the owner act if the test says so, and run it again from the top."""
        first = step.run()
        self.assertIsNotNone(first.stopped, "the first run was meant to stop partway")
        self.assertIn(stopped, first.stopped)
        if between:
            between(step)
        again = step.run()
        self.assertIsNone(again.stopped, again)
        self.assertTrue(again.done, again)
        self.assertOnce(step)
        return again

    def assertOnce(self, step: MergeStep) -> None:
        """What every rerun must keep: one merge, one fast-forward at most, and at most the one authorized start."""
        self.assertEqual(step.merges, 1, "the pull request was merged more than once")
        self.assertEqual(step.merge_side.state["prs"][PR]["state"], "MERGED")
        self.assertLessEqual(step.git.fast_forwards(), 1, "the permanent checkout was pulled twice")
        self.assertLessEqual(len(step.launches()), 1, "a second session was launched")
        for launch in step.launches():
            self.assertTrue(launch["worktree"].endswith("/9-follow-up"), f"a start for another pick: {launch}")
        for ref in (NEWER, OLDER):
            if ref in step.start_side.gh["issues"]:
                self.assertEqual(step.records(ref), [], f"{ref} was never authorized")
        self.assertEqual(step.labels(NEWER), [LABEL], "the later follow-up was claimed")

    def assertStarted(self, step: MergeStep, run: Run, prefix: str, role: str = "implementer") -> None:
        self.assertEqual(run.start_code, 0, run)
        self.assertTrue(run.started.startswith(f"{prefix} {role} for #9 in {role.capitalize()}: #9 follow-up"), run)
        self.assertEqual(len(step.launches()), 1)
        self.assertEqual([(r.kind, r.role) for r in step.records()], [("starting", role), ("started", role)])


class NormalMergeTests(MergeStepTestCase):
    def test_an_uninterrupted_merge_merges_pulls_and_starts_the_named_issue_once(self):
        step = self.step()
        run = step.run()
        self.assertEqual((run.stopped, run.checkout, run.done, run.asks), (None, "updated", True, []))
        self.assertEqual(run.merged, step.merge_side.state["prs"][PR]["merge_commit"])
        self.assertEqual((step.git.head(), step.git.fast_forwards()), (step.git.merged, 1))
        self.assertStarted(step, run, "started:")
        self.assertEqual(step.labels(PICK), [])
        workspace = next(w for w in step.start_side.orca["workspaces"] if w["id"] == start_tests.SOURCE["id"])
        self.assertEqual(workspace["workspaceStatus"], "completed")
        self.assertOnce(step)

    def test_a_finished_merge_step_run_again_changes_nothing(self):
        step = self.step()
        step.run()
        again = step.run()
        self.assertEqual((again.checkout, again.done, again.asks), ("updated", True, []))
        self.assertTrue(again.started.startswith("already started: implementer for #9"), again)
        self.assertOnce(step)
        self.assertEqual(len(step.launches()), 1)

    def test_an_older_issue_labelled_since_the_report_starts_nothing(self):
        # PR #86 pass 2, F4: as before this change, for a merge that hasn't started anything.
        step = self.step()
        step.start_side.add_issue(OLDER, labels=[LABEL])
        run = step.run()
        self.assertEqual(run.started, "not started: the oldest open `agent-ready` issue is #3, not #9")
        self.assertEqual((step.launches(), step.records(), step.labels(PICK)), ([], [], [LABEL]))
        self.assertNotIn("POST", sum(step.start_side.gh["log"], []), "the refused claim posted a record")
        self.assertOnce(step)

    def test_one_failed_read_never_starts_the_named_issue_ahead_of_an_older_one(self):
        # #87: the step's first read of #9's records fails once, while an older issue holds the label.
        step = self.step()
        step.start_side.add_issue(OLDER, labels=[LABEL])
        step.start_side.gh["fail"]["read_once"] = 1
        run = step.run()
        self.assertEqual((step.launches(), step.records(), step.labels(PICK)), ([], [], [LABEL]), run)
        self.assertTrue(run.starts[0].startswith("not started: couldn't read the comments on #9"), run)
        self.assertEqual(run.starts[1:], ["not started: the oldest open `agent-ready` issue is #3, not #9"])
        self.assertNotIn("POST", sum(step.start_side.gh["log"], []))
        self.assertOnce(step)

    def test_a_queue_that_cannot_be_read_starts_nothing_until_it_can(self):
        for older in (True, False):
            with self.subTest(older=older):
                step = self.step()
                if older:
                    step.start_side.add_issue(OLDER, labels=[LABEL])
                step.start_side.gh["fail"]["queue"] = "error"
                run = step.run()
                self.assertTrue(run.starts[0].startswith("not started: couldn't read which open `agent-ready` issue is "
                                                         "oldest"), run)
                if older:
                    self.assertEqual(run.started, "not started: the oldest open `agent-ready` issue is #3, not #9")
                    self.assertEqual((step.launches(), step.records(), step.labels(PICK)), ([], [], [LABEL]))
                else:
                    self.assertStarted(step, run, "started:")
                self.assertOnce(step)

    def test_an_issue_the_owner_held_starts_nothing(self):
        held_in_reply = self.step()
        held_in_reply.held = True
        self.assertEqual(held_in_reply.run().started, "nothing: the owner held #9")
        held_by_label = self.step()
        held_by_label.start_side.gh["issues"][PICK]["labels"] = []
        self.assertEqual(held_by_label.run().started, "not started: the oldest open `agent-ready` issue is #12, not #9")
        for step in (held_in_reply, held_by_label):
            self.assertEqual((step.launches(), step.records()), ([], []))
            self.assertNotIn("POST", sum(step.start_side.gh["log"], []))
            self.assertOnce(step)


class RerunTests(MergeStepTestCase):
    """Stop the merge step at each point, then run it again from the top."""

    def test_stopped_after_the_merge(self):
        step = self.step()
        step.stop = "after the merge"
        again = self.twice(step, "after the merge")
        self.assertEqual(again.checkout, "updated")
        self.assertStarted(step, again, "started:")

    def test_stopped_during_the_pull_after_its_download(self):
        step = self.step()
        step.stop = "fetched"
        again = self.twice(step, "during the pull (fetched)")
        self.assertEqual((again.checkout, step.git.head(), again.asks), ("updated", step.git.merged, []))
        self.assertStarted(step, again, "started:")

    def test_stopped_during_the_pull_with_its_lock_left_behind(self):
        # The checkout looks clean, because `git status` reads past the lock, so only the pull's failure shows it.
        step = self.step()
        step.stop = "locked"
        first = step.run()
        self.assertIn("during the pull (locked)", first.stopped)
        found = step.git.files()
        again = step.run()
        self.assertTrue(again.checkout.startswith("left: the pull failed: "), again)
        self.assertIn("index.lock", again.checkout)
        self.assertEqual(again.asks[0], again.checkout)
        self.assertEqual((step.git.head(), step.git.files()), (step.git.before, found), "the checkout was changed")
        self.assertStarted(step, again, "started:")
        self.assertOnce(step)

    def test_stopped_during_the_pull_with_some_files_written(self):
        step = self.step()
        step.stop = "half-written"
        first = step.run()
        self.assertIn("half-written", first.stopped)
        found = step.git.files()
        again = step.run()
        self.assertEqual(again.checkout, "left: the permanent checkout has changes: M a.txt ?? b.txt")
        self.assertEqual(again.asks[0], again.checkout)
        self.assertEqual((step.git.head(), step.git.files()), (step.git.before, found), "the checkout was changed")
        self.assertStarted(step, again, "started:")
        self.assertOnce(step)

    def test_stopped_after_the_starting_record(self):
        step = self.step()
        step.start_side.crash = ("post", "after", 1)
        again = self.twice(step, "inside the start command")
        self.assertEqual(again.start_code, 3, again)
        self.assertTrue(again.started.startswith("unknown: the start recorded at"), again)
        self.assertIn("ask the owner", again.asks[-1])
        self.assertEqual((step.launches(), step.labels(PICK)), ([], [LABEL]))
        self.assertEqual([r.kind for r in step.records()], ["starting"])

    def test_stopped_after_the_label_deletion(self):
        # #9's label is gone, so only this merge's record shows the claim was its own.
        step = self.step()
        step.start_side.crash = ("claim", "after", 1)
        again = self.twice(step, "inside the start command")
        self.assertEqual(again.start_code, 3, again)
        self.assertTrue(again.started.startswith("unknown: the start recorded at"), again)
        self.assertEqual((step.launches(), step.labels(PICK)), ([], []))
        self.assertEqual([r.kind for r in step.records()], ["starting"])

    def test_stopped_after_the_launch_before_its_operation_was_saved(self):
        step = self.step()
        step.start_side.crash = ("launch", "after", 1)
        again = self.twice(step, "inside the start command")
        self.assertEqual(again.start_code, 3, again)
        self.assertIn("saved no Orca operation", again.started)
        self.assertEqual((len(step.launches()), step.start_side.replays()), (1, []))

    def test_stopped_after_the_launch_before_started_was_posted(self):
        step = self.step()
        step.start_side.crash = ("post", "before", 2)  # the first post is Starting; the second would be Started
        again = self.twice(step, "inside the start command")
        self.assertStarted(step, again, "started:")
        self.assertEqual(len(step.start_side.replays()), 1, "the launch is replayed, not repeated")

    def test_stopped_after_the_start_before_the_workspace_was_marked_done(self):
        step = self.step()
        step.stop = "after the start"
        again = self.twice(step, "after the start")
        self.assertStarted(step, again, "already started:")

    def test_an_older_label_put_back_while_stopped_does_not_hide_this_merges_start(self):
        # PR #86 pass 1, F3: the README tells the owner to put a claimed label back after a failed start.
        def put_back(step: MergeStep) -> None:
            step.start_side.add_issue(OLDER, labels=[LABEL])

        after_launch = self.step()
        after_launch.start_side.crash = ("post", "before", 2)
        again = self.twice(after_launch, "inside the start command", between=put_back)
        self.assertStarted(after_launch, again, "started:")
        self.assertEqual(len(after_launch.start_side.replays()), 1)
        after_claim = self.step()
        after_claim.start_side.crash = ("claim", "after", 1)
        again = self.twice(after_claim, "inside the start command", between=put_back)
        self.assertEqual(again.start_code, 3, again)
        self.assertIn("ask the owner", again.asks[-1])
        for step in (after_launch, after_claim):
            self.assertEqual(step.labels(OLDER), [LABEL])

    def test_a_rerun_that_types_the_pull_request_differently_finds_this_merges_record(self):
        # PR #86 pass 1, F2: the start command matches this merge's record by the exact spelling of --from-pr,
        # so the step passes the link GitHub gives, however the run typed the pull request.
        def retype(step: MergeStep) -> None:
            step.spelling = "acme/widgets#7"

        for starts, role in (("merging", "implementer"), ("next", "coordinator")):
            with self.subTest(starts=starts):
                step = self.step(starts)
                step.spelling = "Acme/Widgets#7"
                step.start_side.crash = ("post", "before", 2)
                again = self.twice(step, "inside the start command", between=retype)
                self.assertStarted(step, again, "started:", role=role)
                self.assertEqual(len(step.start_side.replays()), 1)
                self.assertEqual({r.origin for r in step.records()}, {f"pr:{PR}"})


class ApproveHoldTests(MergeStepTestCase):
    """PR #29's final review: a Next up pick that needed shaping, approved with "approve, hold" before the rerun.

    The step takes the coordinator role from the Next up block, so the approval changes nothing it asks for.
    """

    def approve_and_hold(self, step: MergeStep) -> None:
        """A coordinator scopes #9, and the owner approves it with "approve, hold", which the issue records."""
        step.start_side.gh["issues"][PICK]["body"] = f"## Context\n\n- {APPROVED}\n"

    def test_a_hold_given_before_this_merge_recorded_a_start_launches_nothing_more(self):
        # PR #86 pass 1, F1: while the step is stopped after the merge, the owner says "start #9" in another
        # session, whose coordinator scopes #9, and approves it with "approve, hold".
        def elsewhere(step: MergeStep) -> None:
            s = step.start_side
            s.prompt.write_text(f"Run the coordinator skill for https://github.com/{REPO}/issues/9\n", encoding="utf-8")
            self.assertEqual(s.start(pick="9", role="coordinator", topic="follow-up").returncode, 0)
            self.approve_and_hold(step)

        step = self.step("next")
        step.stop = "after the merge"
        again = self.twice(step, "after the merge", between=elsewhere)
        self.assertEqual(again.start_code, 0, again)
        self.assertTrue(again.started.startswith("already started: coordinator for #9"), again)
        self.assertEqual(len(step.launches()), 1, "only the owner's coordinator runs")
        self.assertEqual([(r.kind, r.role) for r in step.records()], [("starting", "coordinator"),
                                                                       ("started", "coordinator")])

    def test_a_rerun_after_the_launch_finishes_the_coordinator_and_starts_no_implementer(self):
        step = self.step("next")
        step.start_side.crash = ("post", "before", 2)
        again = self.twice(step, "inside the start command", between=self.approve_and_hold)
        self.assertStarted(step, again, "started:", role="coordinator")
        self.assertEqual(len(step.start_side.replays()), 1)

    def test_a_rerun_after_the_start_reports_the_coordinator_and_starts_no_implementer(self):
        step = self.step("next")
        step.stop = "after the start"
        again = self.twice(step, "after the start", between=self.approve_and_hold)
        self.assertStarted(step, again, "already started:", role="coordinator")

    def test_a_rerun_before_the_launch_stops_for_the_owner_and_starts_no_implementer(self):
        step = self.step("next")
        step.start_side.crash = ("launch", "before", 1)
        again = self.twice(step, "inside the start command", between=self.approve_and_hold)
        self.assertEqual(again.start_code, 3, again)
        self.assertEqual(step.launches(), [])
        self.assertEqual([(r.kind, r.role) for r in step.records()], [("starting", "coordinator")])


if __name__ == "__main__":
    unittest.main()
