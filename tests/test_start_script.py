"""Tests for the handoff skill's start script, skills/handoff/scripts/start.py.

Run from the repo root:

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

Each test builds an issue's comments for a fake `gh` (tests/fake_gh_start.py) and Orca's workspaces for a fake
`orca` (tests/fake_orca.py), then runs the script against them, so they need neither the network nor Orca. Most
run the script in this process, with each call answered by the fakes' own code, which also lets a test stop the
script at any call, as a crash or a closed laptop would, and run it again. One runs it as its own process.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
START = ROOT / "skills" / "handoff" / "scripts" / "start.py"
FAKE_GH = Path(__file__).resolve().parent / "fake_gh_start.py"
FAKE_ORCA = Path(__file__).resolve().parent / "fake_orca.py"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while it loads
    spec.loader.exec_module(module)
    return module


start_script = load("start_script", START)
fake_gh = load("fake_gh_start", FAKE_GH)
fake_orca = load("fake_orca", FAKE_ORCA)

LOGIN = "owner-account"
REPO = "acme/widgets"
ISSUE = "acme/widgets#5"
TRACKING = "acme/widgets#18"
PR = "acme/widgets#7"
LABEL = "agent-ready"
# Backticks, quotes, a dollar sign, the end of an HTML comment and a non-ASCII letter: each must reach Orca intact.
PROMPT = 'Run the `implementer` skill for https://github.com/acme/widgets/issues/5\nSay "done" once $HOME --> café.'
SOURCE = {"id": "repo-id::C:/orca/workspaces/7-source", "name": "7-source", "displayName": "Coordinator: #7 source",
          "branch": "refs/heads/owner-account/7-source", "linkedIssue": 7, "agent": "agent-x"}
SOURCES = {"merge": PR, "workspace": None}  # a merge reply's start passes --from-pr; any other comes from a workspace
HANDOFF = "https://github.com/acme/widgets/issues/5#issuecomment-4242"
# The two prose records on #60, as the owner's sessions wrote them before this script.
PROSE_60 = [
    ("2026-12-07T01:59:08Z", "Starting coordinator for #60 from Trial: baseline vs plain Orca. Prompt: Run the "
                             "coordinator skill for https://github.com/Kcruickshanks/orca-baseline/issues/60"),
    ("2026-12-07T01:59:27Z", "Started coordinator for #60 in Coordinator: #60 review-loop on "
                             "Kcruickshanks/60-review-loop."),
    ("2026-12-07T02:09:30Z", "Starting implementer for #60 from Coordinator: #60 review-loop. Prompt: Run the "
                             "implementer skill for https://github.com/Kcruickshanks/orca-baseline/issues/60"),
    ("2026-12-07T02:09:48Z", "Started implementer for #60 in Implementer: #60 review-stop on fix/60-review-stop."),
]


class Crash(BaseException):
    """The script stops here, as if its process died: nothing in it can catch this."""


class Scenario:
    """An issue with the agent-ready label, a source workspace, and the fakes' state, run by the real script."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="start-test-")).resolve()
        self.cwd = self.dir / "workspace"
        self.cwd.mkdir()
        self.gitdir = self.dir / "gitdir"
        self.gitdir.mkdir()
        self.prompt = self.dir / "prompt.txt"
        self.prompt.write_text(PROMPT + "\n", encoding="utf-8")
        self.gh_path, self.orca_path = self.dir / "gh.json", self.dir / "orca.json"
        self.gh = {"user": LOGIN, "now": "2026-12-09T12:00:00Z", "issues": {}, "comments": {}, "next_id": 1000,
                   "page_cap": 100, "fail": {}, "log": []}
        self.orca = {"current": dict(SOURCE), "workspaces": [dict(SOURCE)], "launches": [], "ledger": {},
                     "modes": [], "rename": "ok", "next_op": 0, "log": []}
        self.add_issue(ISSUE, labels=[LABEL])
        self.host = "machine-a"
        self.home: Path | None = None  # the home folder the script sees, when a test sets one
        self.crash: tuple[str, str, int] | None = None
        self.seen: dict[tuple[str, str], int] = {}
        self.calls: list[str] = []

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    # --- building the state ---

    def add_issue(self, ref: str, labels: list[str] | None = None, state: str = "open", pr: bool = False) -> None:
        self.gh["issues"][ref] = {"state": state, "title": f"Issue {ref}", "labels": list(labels or []),
                                  "pull_request": pr}
        self.gh["comments"].setdefault(ref, [])

    def comment(self, ref: str, body: str, at: str = "2026-12-08T10:00:00Z", author: str = LOGIN) -> str:
        self.gh["next_id"] += 1
        n = self.gh["next_id"]
        url = f"https://github.com/{ref.split('#')[0]}/issues/{ref.split('#')[1]}#issuecomment-{n}"
        self.gh["comments"].setdefault(ref, []).append(
            {"id": n, "user": {"login": author}, "body": body, "created_at": at, "html_url": url})
        return url

    def starting(self, pick: str = "#5", role: str = "implementer", origin: str = "workspace:Someone else",
                 host: str = "machine-a", orca_op: str | None = None) -> str:
        """A Starting record another start left, in this script's format."""
        data = {"v": 1, "kind": "starting", "op": "feedbeef0001", "pick": pick, "role": role, "agent": "agent-x",
                "model": "model-y", "effort": "high", "workspace": "5-other", "display": "Implementer: #5 other",
                "branch": "feat/5-other", "host": host, "cwd": "~/elsewhere", "from": origin, "orca_op": orca_op,
                "claim": None, "error": None, "argv": ["worktree", "create", "--prompt", "Go.", "--json"]}
        return start_script.starting_body(data)

    # --- running ---

    def start(self, *extra: str, pick: str = "5", role: str = "implementer", topic: str | None = "export-csv",
              from_pr: str | None = None, claim: bool = False) -> subprocess.CompletedProcess:
        argv = ["--repo", REPO, "--pick", pick, "--role", role, *(["--topic", topic] if topic else []),
                "--agent", "agent-x", "--model", "model-y", "--effort", "high", "--prompt-file", str(self.prompt),
                *(["--from-pr", from_pr] if from_pr else []), *(["--claim-label", LABEL] if claim else []), *extra]
        return self.run(argv)

    def cont(self, *extra: str, handoff: str = HANDOFF) -> subprocess.CompletedProcess:
        return self.run(["--continue", "--handoff", handoff, "--agent", "agent-x", "--model", "model-y",
                         "--effort", "high", "--prompt-file", str(self.prompt), *extra])

    def tag(self, cmd: list[str]) -> str:
        args = cmd[2:]
        if cmd[1] == str(FAKE_ORCA):
            if args[:2] in (["worktree", "create"], ["agent", "launch"]):
                return "replay" if "--retry-launch" in args else "launch"
            return "rename" if args[:2] == ["worktree", "set"] else "current"
        if args[:2] == ["issue", "list"]:
            return "queue"
        method = args[args.index("-X") + 1] if "-X" in args else "GET"
        endpoint = next(a for a in args[1:] if a.startswith("repos/") or a == "user")
        if method == "DELETE":
            return "claim" if "/labels/" in endpoint else "delete"
        return {"POST": "post", "PATCH": "patch"}.get(method, "read")

    def fake_run(self, cmd: list[str], cwd=None, timeout=None) -> subprocess.CompletedProcess:
        tag = self.tag(cmd)
        self.calls.append(tag)
        self.stop_if(tag, "before")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if cmd[1] == str(FAKE_GH):
                code = fake_gh.main(cmd[2:])
            elif cmd[1] == str(FAKE_ORCA):
                code = fake_orca.main(cmd[2:], str(cwd) if cwd is not None else None)
            else:
                raise AssertionError(f"unexpected command {cmd}")
        self.stop_if(tag, "after")
        return subprocess.CompletedProcess(cmd, code, out.getvalue(), err.getvalue())

    def stop_if(self, tag: str, when: str) -> None:
        if self.crash and self.crash[:2] == (tag, when):
            self.seen[(tag, when)] = self.seen.get((tag, when), 0) + 1
            if self.seen[(tag, when)] == self.crash[2]:
                self.crash = None
                raise Crash(f"stopped {when} {tag}")

    def run(self, argv: list[str], own_process: bool = False) -> subprocess.CompletedProcess:
        """Run the script once, with fresh logs, and pick up the state the fakes left."""
        self.gh["log"], self.orca["log"], self.calls, self.seen = [], [], [], {}
        self.gh_path.write_text(json.dumps(self.gh), encoding="utf-8")
        self.orca_path.write_text(json.dumps(self.orca), encoding="utf-8")
        env = {"REVIEWER_GH": str(FAKE_GH), "FAKE_GH_STATE": str(self.gh_path),
               "START_ORCA": str(FAKE_ORCA), "FAKE_ORCA_STATE": str(self.orca_path)}
        if own_process:
            out = subprocess.run([sys.executable, str(START), *argv], capture_output=True, text=True,
                                 encoding="utf-8", env=dict(os.environ, **env), cwd=self.cwd, timeout=120)
        else:
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["start.py", *argv]), \
                    mock.patch.object(start_script, "run", self.fake_run), \
                    mock.patch.object(start_script, "machine", lambda: self.host), \
                    mock.patch.object(start_script, "here", lambda: self.cwd), \
                    mock.patch.object(start_script, "git_dir", lambda cwd: self.gitdir), \
                    mock.patch.object(start_script, "home", (lambda: self.home) if self.home else start_script.home), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                try:
                    code = start_script.main()
                except SystemExit as e:
                    code = e.code
                except Crash:
                    code = "crash"
            out = subprocess.CompletedProcess(argv, code, stdout.getvalue(), stderr.getvalue())
        self.gh = json.loads(self.gh_path.read_text(encoding="utf-8"))
        self.orca = json.loads(self.orca_path.read_text(encoding="utf-8"))
        return out

    # --- reading the result ---

    def records(self, ref: str = ISSUE) -> list:
        return [r for c in self.gh["comments"].get(ref, []) if (r := start_script.parse_record(c))]

    def kinds(self, ref: str = ISSUE) -> list[str]:
        return [r.kind for r in self.records(ref)]

    def labels(self, ref: str = ISSUE) -> list[str]:
        return self.gh["issues"][ref]["labels"]

    def launches(self) -> list[dict]:
        return self.orca["launches"]

    def replays(self) -> list[str]:
        return self.orca.get("replays", [])


class StartTestCase(unittest.TestCase):
    def scenario(self) -> Scenario:
        s = Scenario()
        self.addCleanup(s.cleanup)
        return s

    def assertResult(self, out: subprocess.CompletedProcess, code, prefix: str) -> None:
        self.assertEqual(out.returncode, code, out.stdout + out.stderr)
        lines = out.stdout.splitlines()
        result = next((line for line in reversed(lines) if not line.startswith(("next: ", "warning: "))), "")
        self.assertTrue(result.startswith(prefix), out.stdout)

    def assertSafe(self, s: Scenario, had_label: bool = True) -> None:
        """What every case must keep: at most one launch, the prompt sent once, and no label gone without a record."""
        self.assertLessEqual(len(s.launches()), 1, "a second session was launched")
        self.assertLessEqual(len({l["operation"] for l in s.launches() if l["delivered"]}), 1,
                             "the prompt was sent twice")
        if had_label and LABEL not in s.labels():
            self.assertTrue(set(s.kinds()) & {"starting", "started", "failed"}, "the label is gone with no record")


class FreshStartTests(StartTestCase):
    def test_a_fresh_start_records_launches_and_confirms(self):
        s = self.scenario()
        out = s.start(from_pr=PR, claim=True)
        self.assertResult(out, 0, "started: implementer for #5 in Implementer: #5 export-csv on feat/5-export-csv")
        self.assertEqual(s.calls.count("launch"), 1)
        launch, = s.launches()
        self.assertEqual(launch["prompt"], PROMPT)
        self.assertTrue(launch["delivered"])
        self.assertEqual(s.kinds(), ["starting", "started"])
        starting, started = s.records()
        self.assertEqual(starting.data["claim"], LABEL)
        self.assertEqual(starting.data["orca_op"], launch["operation"])
        self.assertEqual(starting.data["from"], f"pr:{PR}")
        self.assertEqual(started.data["orca_workspace"], "repo-id::C:/orca/workspaces/5-export-csv")
        self.assertEqual(started.data["branch"], "feat/5-export-csv")
        self.assertNotIn(LABEL, s.labels())
        workspace = next(w for w in s.orca["workspaces"] if w["name"] == "5-export-csv")
        self.assertEqual(workspace["displayName"], "Implementer: #5 export-csv")
        create = next(c["argv"] for c in s.orca["log"] if c["argv"][:2] == ["worktree", "create"])
        self.assertEqual(create, ["worktree", "create", "--repo", "name:widgets", "--name", "5-export-csv",
                                  "--branch", "feat/5-export-csv", "--base-branch", "origin/main", "--issue", "5",
                                  "--no-parent", "--agent", "agent-x", "--model", "model-y", "--effort", "high",
                                  "--prompt", PROMPT, "--json"])

    def test_the_records_keep_a_sentence_for_people_and_the_prompt_intact(self):
        s = self.scenario()
        s.start()
        starting, started = (c["body"] for c in s.gh["comments"][ISSUE])
        self.assertTrue(starting.startswith(
            "Starting implementer for #5 from Coordinator: #7 source.\nPrompt (agent-x on model-y, high effort):"),
            starting)
        self.assertIn(f"```text\n{PROMPT}\n```", starting)
        hidden = starting.rstrip().splitlines()[-1]
        self.assertEqual(hidden.count("-->"), 1, "the prompt's --> must not end the hidden line early")
        self.assertTrue(hidden.startswith("<!-- orca-start {") and hidden.endswith("} -->"), hidden)
        self.assertTrue(started.startswith(
            "Started implementer for #5 in Implementer: #5 export-csv on feat/5-export-csv."), started)
        self.assertEqual(start_script.prompt_of(s.records()[0].data["argv"]), PROMPT)

    def home_scenario(self, prompt: str) -> Scenario:
        """A home folder that holds a name, with Orca's workspaces under it and a prompt that names it."""
        s = self.scenario()
        s.home = Path("C:/Users/Someone")
        s.orca["root"] = "C:/Users/Someone/orca"
        s.prompt.write_text(prompt + "\n", encoding="utf-8")
        return s

    def assertNoHomePath(self, s: Scenario) -> None:
        for body in (c["body"] for c in s.gh["comments"][ISSUE]):
            self.assertNotRegex(body, r"(?i)users[\\/]+someone(?![\w-])", "a record shows a path under the home")

    def test_no_record_shows_a_path_under_the_home_folder(self):
        s = self.home_scenario("Read C:\\Users\\Someone\\notes.md, /c/Users/Someone/todo.md and "
                               "c:/users/someone/a.md, not C:\\Users\\Someone2\\b.md.")
        out = s.start(from_pr=PR)
        self.assertResult(out, 0, "started:")
        self.assertIn("note: the prompt names your home folder", out.stdout)
        sent = "Read ~\\notes.md, ~/todo.md and ~/a.md, not C:\\Users\\Someone2\\b.md."
        self.assertEqual([l["prompt"] for l in s.launches()], [sent], "the agent gets the prompt the record shows")
        starting, started = s.records()
        self.assertEqual(start_script.prompt_of(starting.data["argv"]), sent)
        self.assertEqual(started.data["orca_workspace"], "repo-id::~/orca/workspaces/5-export-csv")
        self.assertIn("Orca workspace: `repo-id::~/orca/workspaces/5-export-csv`.", s.gh["comments"][ISSUE][1]["body"])
        self.assertNoHomePath(s)

    def test_a_prompt_without_the_home_folder_goes_out_unchanged_and_with_no_note(self):
        s = self.home_scenario(PROMPT)
        out = s.start()
        self.assertResult(out, 0, "started:")
        self.assertNotIn("note:", out.stdout)
        self.assertEqual(s.launches()[0]["prompt"], PROMPT)

    def test_an_error_in_a_record_writes_the_home_folder_as_a_tilde(self):
        s = self.home_scenario("Go.")
        s.orca["modes"] = ["undelivered"]
        self.assertResult(s.start(from_pr=PR), 3, "unknown:")
        starting, = s.records()
        self.assertIn("Orca started the agent in repo-id::~/orca/workspaces/5-export-csv", starting.data["error"])
        self.assertNoHomePath(s)

    def test_a_lost_reply_for_a_prompt_that_named_the_home_folder_replays_it_exactly(self):
        s = self.home_scenario("Read C:\\Users\\Someone\\notes.md.")
        s.orca["modes"] = ["lost"]
        self.assertResult(s.start(from_pr=PR), 3, "unknown:")
        self.assertResult(s.start(from_pr=PR), 0, "started:")
        self.assertEqual(len(s.replays()), 1, "Orca refuses a replay whose command differs from the launch")
        self.assertEqual(s.kinds(), ["starting", "started"])
        self.assertSafe(s)
        self.assertNoHomePath(s)

    def test_a_prompt_holding_a_key_is_refused_before_anything_is_posted_or_launched(self):
        s = self.scenario()
        token = "gh" + "p_" + "A1b2C3" * 6  # made up, and built here so no file holds one
        s.prompt.write_text(f"Sign in with {token} first.\n", encoding="utf-8")
        out = s.start(claim=True)
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        self.assertIn("not started: orca-baseline's check found a GitHub token, in the Starting record", out.stdout)
        self.assertNotIn(token, out.stdout + out.stderr)
        self.assertEqual((s.kinds(), s.launches()), ([], []))
        self.assertIn(LABEL, s.labels())
        self.assertNotIn("post", s.calls)

    def test_no_record_is_sent_that_the_check_flags(self):
        token = "gh" + "p_" + "A1b2C3" * 6
        with mock.patch.object(start_script, "run", side_effect=AssertionError("gh was called")):
            reply, error = start_script.send_body("POST", "repos/acme/widgets/issues/5/comments", f"Error: {token}\n")
        self.assertIsNone(reply)
        self.assertIn("orca-baseline's check found a GitHub token, in the record, line 1", error)
        self.assertNotIn(token, error)

    def test_every_gh_call_names_its_repo(self):
        s = self.scenario()
        s.start(claim=True)
        for call in s.gh["log"]:
            if call[:2] != ["api", "user"]:
                self.assertTrue(any(a.startswith(f"repos/{REPO}/") for a in call) or
                                call[:4] == ["issue", "list", "--repo", REPO], call)

    def test_a_dry_run_posts_claims_and_launches_nothing(self):
        s = self.scenario()
        out = s.start("--dry-run", claim=True)
        self.assertResult(out, 0, "dry run: would record the start on https://github.com/acme/widgets/issues/5, "
                                  "remove the `agent-ready` label, and run: orca worktree create")
        self.assertNotIn(PROMPT, out.stdout)
        self.assertEqual(s.kinds(), [])
        self.assertEqual(s.labels(), [LABEL])
        self.assertEqual(s.launches(), [])
        self.assertFalse(set(s.calls) & {"post", "patch", "claim", "delete", "launch", "rename"})

    def test_a_coordinator_for_an_unfiled_item_records_on_its_tracking_issue(self):
        s = self.scenario()
        s.add_issue(TRACKING)
        s.comment(TRACKING, s.starting(pick="#18 item 5", role="coordinator"))
        out = s.start(pick="18 item 4", role="coordinator", topic=None)
        self.assertResult(out, 0, "started: coordinator for #18 item 4 in Coordinator: #18 item 4 on")
        create = next(c["argv"] for c in s.orca["log"] if c["argv"][:2] == ["worktree", "create"])
        self.assertIn("18-item-4", create)
        self.assertNotIn("--branch", create)
        self.assertEqual([(str(r.pick), r.kind) for r in s.records(TRACKING)],
                         [("#18 item 5", "starting"), ("#18 item 4", "starting"), ("#18 item 4", "started")])

    def test_a_closed_issue_with_no_record_starts_nothing(self):
        s = self.scenario()
        s.gh["issues"][ISSUE]["state"] = "closed"
        out = s.start(from_pr=PR)
        self.assertResult(out, 1, "not started: #5 is closed")
        self.assertEqual((s.kinds(), s.launches()), ([], []))

    def test_a_pull_request_is_not_a_pick(self):
        s = self.scenario()
        s.add_issue("acme/widgets#9", pr=True)
        self.assertResult(s.start(pick="9"), 1, "not started: acme/widgets#9 is a pull request")

    def test_only_records_by_the_logged_in_account_count(self):
        s = self.scenario()
        s.comment(ISSUE, s.starting(), author="someone-else")
        self.assertResult(s.start(), 0, "started:")

    def test_an_unreadable_record_stops_for_the_owner(self):
        s = self.scenario()
        s.comment(ISSUE, "Starting implementer for #5 from somewhere.\n\n<!-- orca-start {not json} -->")
        out = s.start()
        self.assertResult(out, 3, "unknown: couldn't read the start record at")
        self.assertEqual(s.launches(), [])

    def test_a_post_that_never_landed_starts_nothing_and_a_rerun_starts(self):
        s = self.scenario()
        s.gh["fail"]["post"] = "error"
        out = s.start()
        self.assertResult(out, 1, "not started: couldn't post the Starting record")
        self.assertEqual((s.kinds(), s.launches()), ([], []))
        self.assertResult(s.start(), 0, "started:")

    def test_a_post_whose_reply_was_lost_finds_its_record_and_carries_on(self):
        s = self.scenario()
        s.gh["fail"]["post"] = "lost"
        self.assertResult(s.start(), 0, "started:")
        self.assertEqual(s.kinds(), ["starting", "started"])

    def test_a_failed_read_after_posting_removes_the_record_and_launches_nothing(self):
        s = self.scenario()
        s.gh["fail"]["read"] = 2  # the first read passes, the read after posting fails
        out = s.start()
        self.assertResult(out, 1, "not started: couldn't read the comments on #5")
        self.assertEqual((s.kinds(), s.launches()), ([], []))

    def test_a_start_failed_record_does_not_mark_the_pick_as_started(self):
        s = self.scenario()
        s.orca["modes"] = ["reject"]
        self.assertResult(s.start(), 4, "start failed: Orca refused the launch, and nothing was created")
        self.assertEqual(s.kinds(), ["failed"])
        self.assertTrue(s.gh["comments"][ISSUE][0]["body"].startswith("Start failed for #5: invalid_argument"))
        self.assertResult(s.start(), 0, "started:")
        self.assertEqual(len(s.launches()), 1)

    def test_without_orca_on_path_it_uses_the_cli_orca_names_and_never_a_batch_file(self):
        # PR #83 pass 1, suggestion 3: Orca names its CLI in ORCA_CLI_COMMAND for the sessions it starts.
        s = self.scenario()
        cli = s.dir / ("orca.exe" if os.name == "nt" else "orca")
        cli.write_text("", encoding="utf-8")
        batch = s.dir / "orca.cmd"
        batch.write_text("", encoding="utf-8")
        cases = [(None, str(cli), [str(cli)]), (str(batch), str(cli), [str(cli)]), (None, str(batch), None),
                 (None, None, None), (str(cli), str(batch), [str(cli)])]
        for on_path, named, expected in cases:
            with self.subTest(on_path=on_path, named=named):
                env = {k: v for k, v in os.environ.items() if k not in ("START_ORCA", "ORCA_CLI_COMMAND")}
                if named:
                    env["ORCA_CLI_COMMAND"] = named
                with mock.patch.dict(os.environ, env, clear=True), \
                        mock.patch.object(start_script.shutil, "which", lambda name: on_path):
                    if expected is None:
                        with self.assertRaises(start_script.Refused):
                            start_script.orca_command()
                    else:
                        self.assertEqual(start_script.orca_command(), expected)

    def test_usage_errors_exit_2(self):
        s = self.scenario()
        for argv in (["--repo", REPO, "--pick", "5"],
                     ["--repo", REPO, "--pick", "5", "--role", "implementer", "--topic", "Bad Topic", "--agent", "a",
                      "--model", "m", "--effort", "e", "--prompt-file", str(s.prompt)],
                     ["--repo", REPO, "--pick", "five", "--role", "implementer", "--topic", "t", "--agent", "a",
                      "--model", "m", "--effort", "e", "--prompt-file", str(s.prompt)],
                     ["--continue", "--handoff", HANDOFF, "--pick", "5", "--agent", "a", "--model", "m",
                      "--effort", "e", "--prompt-file", str(s.prompt)],
                     ["--continue", "--handoff", "https://github.com/acme/widgets/issues/5", "--agent", "a",
                      "--model", "m", "--effort", "e", "--prompt-file", str(s.prompt)],
                     ["--list-started", "--repo", REPO, "--pick", "5"]):
            with self.subTest(argv=argv):
                self.assertEqual(s.run(argv).returncode, 2)
        self.assertEqual(s.launches(), [])

    def test_it_runs_as_its_own_program(self):
        s = self.scenario()
        out = s.start()  # warm the state through the in-process path first
        self.assertResult(out, 0, "started:")
        s.add_issue("acme/widgets#6")
        argv = ["--repo", REPO, "--pick", "6", "--role", "implementer", "--topic", "own-process", "--agent", "agent-x",
                "--model", "model-y", "--effort", "high", "--prompt-file", str(s.prompt)]
        out = s.run(argv, own_process=True)
        self.assertResult(out, 0, "started: implementer for #6 in Implementer: #6 own-process")
        self.assertEqual(s.launches()[-1]["prompt"], PROMPT)
        out = s.run(argv, own_process=True)
        self.assertResult(out, 0, "already started: implementer for #6")
        self.assertEqual(len(s.launches()), 2)


class InterruptionTests(StartTestCase):
    """Stop the script at each point, then run it again, as a merge's start and as a workspace's."""

    def interrupted(self, name: str, claim: bool, arrange, first: tuple, rerun: tuple, check=None) -> None:
        for source, from_pr in SOURCES.items():
            with self.subTest(case=name, source=source):
                s = self.scenario()
                arrange(s)
                out = s.start(from_pr=from_pr, claim=claim)
                self.assertResult(out, *first)
                self.assertSafe(s)
                again = s.start(from_pr=from_pr, claim=claim)
                self.assertResult(again, *rerun)
                self.assertSafe(s)
                if check:
                    check(s)

    def test_stopped_before_starting_is_posted(self):
        def arrange(s):
            s.crash = ("post", "before", 1)

        def check(s):
            self.assertEqual(s.kinds(), ["starting", "started"])
            self.assertEqual(len(s.launches()), 1)
        self.interrupted("before Starting", True, arrange, ("crash", ""), (0, "started:"), check)

    def test_stopped_after_starting_and_before_the_label_deletion(self):
        def arrange(s):
            s.crash = ("claim", "before", 1)

        def check(s):
            self.assertEqual((s.kinds(), s.labels(), s.launches()), (["starting"], [LABEL], []))
        self.interrupted("before the claim", True, arrange, ("crash", ""),
                         (3, "unknown: the start recorded at"), check)

    def test_stopped_after_the_label_deletion_and_before_the_launch(self):
        def arrange(s):
            s.crash = ("claim", "after", 1)

        def check(s):
            self.assertEqual((s.kinds(), s.labels(), s.launches()), (["starting"], [], []))
        self.interrupted("after the claim", True, arrange, ("crash", ""),
                         (3, "unknown: the start recorded at"), check)

    def test_a_lost_launch_reply_is_replayed_on_the_same_machine(self):
        def arrange(s):
            s.orca["modes"] = ["lost"]

        def check(s):
            self.assertEqual(len(s.launches()), 1)
            self.assertEqual(s.replays(), [s.launches()[0]["operation"]])
            self.assertEqual(s.kinds(), ["starting", "started"])
            replay = next(c for c in s.orca["log"] if "--retry-launch" in c["argv"])
            self.assertEqual(replay["cwd"], str(s.cwd))
        self.interrupted("lost reply", False, arrange,
                         (3, "unknown: Orca didn't confirm the launch"), (0, "started:"), check)

    def test_a_lost_reply_whose_operation_was_not_saved_stops_as_unknown(self):
        def arrange(s):
            s.orca["modes"] = ["lost"]
            s.crash = ("patch", "before", 1)

        def check(s):
            self.assertEqual((len(s.launches()), s.replays(), s.kinds()), (1, [], ["starting"]))
        self.interrupted("lost reply, no ID saved", False, arrange, ("crash", ""),
                         (3, "unknown: the start recorded at"), check)

    def test_a_lost_reply_whose_operation_could_not_be_saved_gives_it_to_the_owner(self):
        for source, from_pr in SOURCES.items():
            with self.subTest(source=source):
                s = self.scenario()
                s.orca["modes"] = ["lost"]
                s.gh["fail"]["patch"] = "error"
                out = s.start(from_pr=from_pr)
                self.assertResult(out, 3, "unknown: Orca didn't confirm the launch")
                self.assertIn(f"giving operation {s.launches()[0]['operation']}", out.stdout.splitlines()[-1])
                self.assertResult(s.start(from_pr=from_pr), 3, "unknown: the start recorded at")
                self.assertSafe(s)

    def test_stopped_after_a_successful_launch_before_its_operation_was_saved(self):
        def arrange(s):
            s.crash = ("launch", "after", 1)

        def check(s):
            self.assertEqual((len(s.launches()), s.replays(), s.kinds()), (1, [], ["starting"]))
        self.interrupted("launched, no ID saved", False, arrange, ("crash", ""),
                         (3, "unknown: the start recorded at"), check)

    def test_stopped_after_the_operation_was_saved_and_before_started_is_replayed_and_confirmed(self):
        def arrange(s):
            s.crash = ("post", "before", 2)  # the first post is Starting; the second would be Started

        def check(s):
            self.assertEqual(len(s.launches()), 1)
            self.assertEqual(len(s.replays()), 1)
            self.assertEqual(s.kinds(), ["starting", "started"])
        self.interrupted("ID saved, no Started", False, arrange, ("crash", ""), (0, "started:"), check)

    def test_a_definite_refusal_after_a_claim_leaves_a_start_failed_record(self):
        def arrange(s):
            s.orca["modes"] = ["reject"]

        def check(s):
            self.assertEqual((s.kinds(), s.labels(), s.launches()), (["failed"], [], []))
            self.assertEqual(s.records()[0].data["claim"], LABEL)
            self.assertIn("label was claimed and stays off", s.gh["comments"][ISSUE][0]["body"])
        self.interrupted("refused after a claim", True, arrange,
                         (4, "start failed: Orca refused the launch, and nothing was created"),
                         (1, "not started: no open issue has the `agent-ready` label, so #5 was claimed"), check)

    def test_a_label_deletion_whose_outcome_is_unknown_keeps_the_record(self):
        for mode, labels in (("error", [LABEL]), ("lost", [])):
            def arrange(s, mode=mode):
                s.gh["fail"]["label"] = mode

            def check(s, labels=labels):
                self.assertEqual((s.kinds(), s.labels(), s.launches()), (["starting"], labels, []))
                self.assertIn("couldn't tell whether the `agent-ready` label was removed",
                              s.records()[0].data["error"])
            self.interrupted(f"claim outcome unknown ({mode})", True, arrange,
                             (3, "unknown: couldn't tell whether the `agent-ready` label was removed"),
                             (3, "unknown: the start recorded at"), check)

    def test_a_failed_rename_does_not_undo_the_start(self):
        def arrange(s):
            s.orca["rename"] = "fail"

        def check(s):
            self.assertEqual((len(s.launches()), s.kinds()), (1, ["starting", "started"]))
        self.interrupted("failed rename", False, arrange, (0, "started:"), (0, "already started:"), check)

    def test_the_failed_rename_is_reported(self):
        s = self.scenario()
        s.orca["rename"] = "fail"
        out = s.start()
        self.assertIn("warning: the rename to Implementer: #5 export-csv failed, which doesn't undo the start",
                      out.stdout)


class SecondStartTests(StartTestCase):
    def rival(self, at: str) -> dict:
        return {"issue": ISSUE, "created_at": at,
                "body": Scenario().starting(origin="workspace:Coordinator: #5 rival")}

    def test_an_earlier_rival_owns_the_start_and_this_run_withdraws(self):
        s = self.scenario()
        s.gh["rival"] = self.rival("2026-12-09T11:59:59Z")
        out = s.start(claim=True)
        self.assertResult(out, 1, "not started: an earlier start of implementer for #5, from Coordinator: #5 rival")
        self.assertEqual(s.kinds(), ["starting"])  # only the rival's
        self.assertEqual(s.records()[0].origin, "workspace:Coordinator: #5 rival")
        self.assertEqual((s.labels(), s.launches()), ([LABEL], []))

    def test_a_later_rival_yields_and_this_run_launches(self):
        s = self.scenario()
        s.gh["rival"] = self.rival("2026-12-09T12:00:01Z")
        self.assertResult(s.start(), 0, "started:")
        self.assertEqual(len(s.launches()), 1)

    def test_a_second_start_after_the_first_is_confirmed_reports_it(self):
        s = self.scenario()
        self.assertResult(s.start(), 0, "started:")
        out = s.start(from_pr=PR)
        self.assertResult(out, 0, "already started: implementer for #5 in Implementer: #5 export-csv")
        self.assertEqual(len(s.launches()), 1)

    def test_a_second_start_while_the_first_is_unconfirmed_starts_nothing(self):
        s = self.scenario()
        s.crash = ("launch", "before", 1)
        s.start()
        out = s.start(from_pr=PR)
        self.assertResult(out, 1, "not started: implementer for #5 was already started from Coordinator: #7 source")
        self.assertEqual(s.launches(), [])

    def test_a_label_the_owner_already_removed_starts_nothing(self):
        s = self.scenario()
        s.gh["issues"][ISSUE]["labels"] = []
        out = s.start(from_pr=PR, claim=True)
        self.assertResult(out, 1, "not started: no open issue has the `agent-ready` label, so #5 was claimed or held "
                                  "elsewhere")
        self.assertEqual((s.kinds(), s.launches()), ([], []))

    def test_a_label_another_session_takes_first_starts_nothing(self):
        s = self.scenario()
        s.gh["fail"]["label"] = "taken"  # #5 is still the oldest when this run checks
        out = s.start(from_pr=PR, claim=True)
        self.assertResult(out, 1, "not started: the `agent-ready` label is already off #5, so it was claimed or "
                                  "held elsewhere")
        self.assertEqual((s.kinds(), s.launches()), ([], []))

    def test_an_unconfirmed_record_from_another_machine_stops_for_the_owner(self):
        s = self.scenario()
        s.orca["modes"] = ["lost"]
        self.assertResult(s.start(from_pr=PR), 3, "unknown: Orca didn't confirm the launch")
        s.host = "machine-b"
        out = s.start(from_pr=PR)
        self.assertResult(out, 3, "unknown: the start recorded at")
        self.assertIn("was made on machine-a", out.stdout)
        self.assertEqual((len(s.launches()), s.replays()), (1, []))

    def test_a_workspace_without_a_delivered_prompt_is_unknown_and_never_gets_it_twice(self):
        s = self.scenario()
        s.orca["modes"] = ["undelivered"]
        out = s.start()
        self.assertResult(out, 3, "unknown: Orca started the agent in repo-id::C:/orca/workspaces/5-export-csv")
        self.assertIn("never sends the prompt a second time", out.stdout)
        again = s.start()
        self.assertResult(again, 3, "unknown: Orca started the agent")
        self.assertEqual(len(s.launches()), 1)
        self.assertFalse(s.launches()[0]["delivered"])
        self.assertEqual(len(s.replays()), 1)
        self.assertEqual(s.kinds(), ["starting"])

    def test_a_linked_workspace_with_no_replayable_record_is_unknown_not_confirmed(self):
        s = self.scenario()
        s.crash = ("launch", "after", 1)
        s.start()
        workspace = next(w for w in s.orca["workspaces"] if w["name"] == "5-export-csv")
        self.assertEqual((workspace["linkedIssue"], workspace["branch"], workspace["agent"]),
                         (5, "refs/heads/feat/5-export-csv", "agent-x"))
        out = s.start()
        self.assertResult(out, 3, "unknown: the start recorded at")
        self.assertIn("saved no Orca operation", out.stdout)
        self.assertEqual(s.kinds(), ["starting"])
        self.assertFalse(set(s.calls) & {"launch", "replay", "post", "patch"})

    def test_a_rerun_from_the_source_workspace_without_continue_launches_nothing(self):
        s = self.scenario()
        self.assertResult(s.start(), 0, "started:")
        self.assertResult(s.start(), 0, "already started:")
        self.assertEqual(len(s.launches()), 1)
        t = self.scenario()
        t.crash = ("launch", "before", 1)
        t.start()
        self.assertResult(t.start(), 3, "unknown: the start recorded at")
        self.assertEqual(t.launches(), [])

    def test_a_started_line_the_owner_posts_after_checking_settles_an_unknown_start(self):
        # README, "Recover from an unknown start": the agent runs, so the owner posts the Started line by hand.
        s = self.scenario()
        s.orca["modes"] = ["undelivered"]
        self.assertResult(s.start(), 3, "unknown:")
        s.comment(ISSUE, "Started implementer for #5 in Implementer: #5 export-csv on feat/5-export-csv.",
                  at="2026-12-09T13:00:00Z")
        self.assertResult(s.start(), 0, "already started: implementer for #5 in Implementer: #5 export-csv")
        self.assertEqual((len(s.launches()), s.replays()), (1, []))

    def test_a_merges_start_in_another_role_counts_as_that_merges_start(self):
        s = self.scenario()
        self.assertResult(s.start(role="coordinator", from_pr=PR), 0, "started: coordinator for #5")
        out = s.start(role="implementer", from_pr=PR)
        self.assertResult(out, 0, "already started: coordinator for #5")
        self.assertEqual(len(s.launches()), 1)

    def test_a_merges_start_settled_by_hand_in_another_role_counts_too(self):
        # PR #83 pass 1, suggestion 1: the owner's Started line carries no op, so the role must match it.
        s = self.scenario()
        s.orca["modes"] = ["undelivered"]
        self.assertResult(s.start(role="coordinator", from_pr=PR), 3, "unknown:")
        s.comment(ISSUE, "Started coordinator for #5 in Coordinator: #5 export-csv on owner-account/5-export-csv.",
                  at="2026-12-09T13:00:00Z")
        out = s.start(role="implementer", from_pr=PR)
        self.assertResult(out, 0, "already started: coordinator for #5 in Coordinator: #5 export-csv")
        self.assertEqual((len(s.launches()), s.replays()), (1, []))

    def test_an_ordinary_comment_that_starts_with_starting_is_not_a_record(self):
        # PR #83 pass 1, suggestion 2: only the two roles the prose records ever named count.
        s = self.scenario()
        s.comment(ISSUE, "Starting work for #5 from the new branch. Will report back.")
        s.comment(ISSUE, "Started review for #5 in my head on paper.")
        self.assertEqual(s.records(), [])
        self.assertEqual(s.run(["--list-started", "--repo", REPO]).stdout, "none\n")

    def test_prose_records_from_before_this_script_count(self):
        s = self.scenario()
        s.comment(ISSUE, "Starting implementer for #5 from Coordinator: #7 source. Prompt: Run it.")
        out = s.start()
        self.assertResult(out, 3, "unknown: the start recorded at")
        self.assertIn("made before this script", out.stdout)
        self.assertResult(s.start(from_pr=PR), 1, "not started: implementer for #5 was already started from "
                                                  "Coordinator: #7 source")
        s.comment(ISSUE, "Started implementer for #5 in Implementer: #5 old on feat/5-old.")
        self.assertResult(s.start(), 0, "already started: implementer for #5 in Implementer: #5 old on feat/5-old")
        self.assertEqual(s.launches(), [])


class OldestClaimTests(StartTestCase):
    """--claim-label starts an issue only while it's the oldest open one with the label."""

    OLDER, NEWER = "acme/widgets#3", "acme/widgets#12"

    def claim(self, s: Scenario, *extra: str) -> subprocess.CompletedProcess:
        return s.start(*extra, from_pr=PR, claim=True)

    def assertUntouched(self, s: Scenario) -> None:
        self.assertEqual((s.kinds(), s.labels(), s.launches()), ([], [LABEL], []))
        self.assertFalse(set(s.calls) & {"post", "patch", "claim", "delete", "launch", "rename"}, s.calls)

    def test_only_the_oldest_open_issue_with_the_label_is_claimed(self):
        s = self.scenario()
        s.add_issue(self.NEWER, labels=[LABEL])
        s.add_issue(self.OLDER, labels=[LABEL])
        for extra in (["--dry-run"], []):
            with self.subTest(extra=extra):
                self.assertResult(self.claim(s, *extra), 1,
                                  "not started: the oldest open `agent-ready` issue is #3, not #5")
                self.assertUntouched(s)
        s.gh["issues"][self.OLDER]["state"] = "closed"
        self.assertResult(self.claim(s), 0, "started: implementer for #5")
        self.assertEqual((s.labels(), s.labels(self.NEWER)), ([], [LABEL]))

    def test_a_queue_that_cannot_be_read_claims_nothing_and_is_read_again(self):
        for reply in ("error", "", "null", "{}", '[{"title": "no number"}]'):
            with self.subTest(reply=reply):
                s = self.scenario()
                s.gh["fail"]["queue"] = reply
                out = self.claim(s)
                self.assertResult(out, 1, "not started: couldn't read which open `agent-ready` issue is oldest: ")
                self.assertEqual(out.stdout.splitlines()[-1], "next: run this again")
                self.assertUntouched(s)
                self.assertResult(self.claim(s), 0, "started: implementer for #5")

    def test_a_start_already_recorded_is_settled_without_the_queue(self):
        def older(s):
            s.add_issue(self.OLDER, labels=[LABEL])

        def unreadable(s):
            s.gh["fail"]["queue"] = "error"

        for change in (older, unreadable):
            with self.subTest(change=change.__name__):
                s = self.scenario()
                s.orca["modes"] = ["lost"]
                self.assertResult(self.claim(s), 3, "unknown: Orca didn't confirm the launch")
                change(s)
                for prefix in ("started:", "already started:"):  # the replay, then the report
                    self.assertResult(self.claim(s), 0, prefix)
                    self.assertNotIn("queue", s.calls)
                self.assertEqual((len(s.launches()), len(s.replays())), (1, 1))

    def test_a_start_that_claims_no_label_never_looks_at_the_queue(self):
        for source, from_pr in SOURCES.items():
            with self.subTest(source=source):
                s = self.scenario()
                s.add_issue(self.OLDER, labels=[LABEL])
                self.assertResult(s.start(from_pr=from_pr), 0, "started: implementer for #5")
                self.assertNotIn("queue", s.calls)
                self.assertEqual(s.labels(), [LABEL])

    def test_the_report_names_an_issue_with_the_query_the_claim_checks(self):
        report = (ROOT / "skills" / "implementer" / "references" / "report.md").read_text(encoding="utf-8")
        documented, = [shlex.split(line)[1:] for line in report.splitlines()
                       if line.strip().startswith("gh issue list --label agent-ready")]
        s = self.scenario()
        self.claim(s, "--dry-run")
        asked, = [call for call in s.gh["log"] if call[:2] == ["issue", "list"]]
        self.assertEqual([a for a in asked if a not in ("--repo", REPO)], documented)


class ResultLineTests(StartTestCase):
    def test_each_outcome_has_its_own_result_line_and_exit_code(self):
        outcomes = {}
        s = self.scenario()
        s.gh["issues"][ISSUE]["labels"] = []
        outcomes["failed claim"] = s.start(claim=True)
        s = self.scenario()
        s.orca["modes"] = ["reject"]
        outcomes["claim, no confirmed launch"] = s.start(claim=True)
        s = self.scenario()
        outcomes["confirmed"] = s.start(claim=True)
        s = self.scenario()
        s.orca["modes"] = ["lost"]
        outcomes["unknown"] = s.start(claim=True)
        expected = {"failed claim": (1, "not started: "), "claim, no confirmed launch": (4, "start failed: "),
                    "confirmed": (0, "started: "), "unknown": (3, "unknown: ")}
        for name, (code, prefix) in expected.items():
            with self.subTest(outcome=name):
                self.assertResult(outcomes[name], code, prefix)


class ContinueTests(StartTestCase):
    def test_continue_launches_in_this_workspace_and_records_nothing(self):
        s = self.scenario()
        out = s.cont()
        self.assertResult(out, 0, "started: the agent for the handoff at " + HANDOFF + " in Coordinator: #7 source")
        launch, = s.launches()
        self.assertEqual((launch["worktree"], launch["prompt"]), (SOURCE["id"], PROMPT))
        self.assertEqual(s.gh["log"], [], "a continuation adds no start record")
        receipt = json.loads((s.gitdir / "orca-start" / "continue-4242.json").read_text(encoding="utf-8"))
        self.assertEqual((receipt["state"], receipt["orca_op"]), ("confirmed", launch["operation"]))

    def test_a_lost_continue_reply_is_replayed_with_the_same_link(self):
        s = self.scenario()
        s.orca["modes"] = ["lost"]
        self.assertResult(s.cont(), 3, "unknown: Orca didn't confirm the launch")
        self.assertResult(s.cont(), 0, "started:")
        self.assertEqual((len(s.launches()), len(s.replays())), (1, 1))

    def test_a_lost_continue_reply_with_no_operation_stops_as_unknown(self):
        s = self.scenario()
        s.orca["modes"] = ["lost-no-id"]
        self.assertResult(s.cont(), 3, "unknown: Orca didn't confirm the launch and gave no operation")
        self.assertResult(s.cont(), 3, "unknown: an earlier run for the handoff")
        self.assertEqual((len(s.launches()), s.replays()), (1, []))

    def test_a_confirmed_continue_whose_reply_the_caller_lost_reports_its_receipt(self):
        s = self.scenario()
        s.cont()  # the caller never saw this output
        out = s.cont()
        self.assertResult(out, 0, "already started: the agent for the handoff at " + HANDOFF)
        self.assertEqual((len(s.launches()), s.replays()), (1, []))

    def test_a_new_handoff_link_launches(self):
        s = self.scenario()
        s.cont()
        out = s.cont(handoff="https://github.com/acme/widgets/issues/5#issuecomment-4343")
        self.assertResult(out, 0, "started:")
        self.assertEqual(len(s.launches()), 2)

    def test_continue_reads_agent_launchs_reply_with_its_fields_straight_under_result(self):
        # Orca 1.4.292's `agent launch --json` prints worktreeId, operationId and prompt under result, with no
        # result.launch or result.worktree, unlike `worktree create --agent --json` (PR #83 pass 1, F1).
        s = self.scenario()
        self.assertResult(s.cont(), 0, "started:")
        reply = s.orca["ledger"][s.launches()[0]["operation"]]["reply"]["result"]
        self.assertNotIn("launch", reply)
        self.assertNotIn("worktree", reply)
        self.assertEqual(reply["prompt"]["outcome"], "handed-to-terminal")

    def test_a_continue_whose_folder_is_gone_stops_for_the_owner_before_replaying(self):
        s = self.scenario()
        s.orca["modes"] = ["lost"]
        self.assertResult(s.cont(), 3, "unknown: Orca didn't confirm the launch")
        receipt = s.gitdir / "orca-start" / "continue-4242.json"
        data = json.loads(receipt.read_text(encoding="utf-8"))
        data["cwd"] = str(s.dir / "gone")
        receipt.write_text(json.dumps(data), encoding="utf-8")
        out = s.cont()
        self.assertResult(out, 3, "unknown: the folder the launch for the handoff")
        self.assertEqual(out.stdout.splitlines()[-1], "next: " + start_script.OWNER)
        self.assertEqual(s.replays(), [])

    def test_a_refused_continue_leaves_no_receipt(self):
        s = self.scenario()
        s.orca["modes"] = ["reject"]
        self.assertResult(s.cont(), 4, "start failed: Orca refused the launch, and nothing started")
        self.assertFalse((s.gitdir / "orca-start" / "continue-4242.json").exists())
        self.assertResult(s.cont(), 0, "started:")


class ListStartedTests(StartTestCase):
    def test_it_lists_every_live_record_across_pages(self):
        s = self.scenario()
        s.gh["page_cap"] = 2  # every listing spans several pages
        # A standalone issue started by "start #5": its records arrive after two pages of other comments.
        for n in range(5):
            s.comment(ISSUE, f"A note, number {n}.")
        self.assertResult(s.start(), 0, "started:")
        # A tracking issue's unfiled item, with an unconfirmed coordinator start.
        s.add_issue(TRACKING)
        for n in range(3):
            s.comment(TRACKING, f"Item {n + 1}: an idea.")
        s.comment(TRACKING, s.starting(pick="#18 item 4", role="coordinator"), at="2026-12-04T09:00:00Z")
        # #60's prose records, copied as written.
        s.add_issue("acme/widgets#60")
        for at, body in PROSE_60:
            s.comment("acme/widgets#60", body, at=at)
        # Left out: a closed issue, a pull request, a start that failed, and another account's record.
        s.add_issue("acme/widgets#61", state="closed")
        s.comment("acme/widgets#61", s.starting(pick="#61"))
        s.add_issue("acme/widgets#62", pr=True)
        s.comment("acme/widgets#62", s.starting(pick="#62"))
        s.add_issue("acme/widgets#63")
        s.orca["modes"] = ["reject"]
        s.start(pick="63", topic="refused")
        s.add_issue("acme/widgets#64")
        s.comment("acme/widgets#64", s.starting(pick="#64"), author="someone-else")
        out = s.run(["--list-started", "--repo", REPO])
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        lines = out.stdout.splitlines()
        self.assertEqual(len(lines), 4, out.stdout)
        self.assertTrue(lines[0].startswith("#5 implementer: started in Implementer: #5 export-csv on "
                                            "feat/5-export-csv, since 2026-12-09"), lines[0])
        self.assertTrue(lines[1].startswith("#18 item 4 coordinator: not confirmed, from Someone else, since "
                                            "2026-12-04"), lines[1])
        self.assertTrue(lines[2].startswith("#60 coordinator: started in Coordinator: #60 review-loop on "
                                            "Kcruickshanks/60-review-loop, since 2026-12-07"), lines[2])
        self.assertTrue(lines[3].startswith("#60 implementer: started in Implementer: #60 review-stop on "
                                            "fix/60-review-stop, since 2026-12-07"), lines[3])
        self.assertTrue(all("--paginate" in call for call in s.gh["log"] if call[:2] != ["api", "user"]))

    def test_with_nothing_started_it_prints_none(self):
        s = self.scenario()
        out = s.run(["--list-started", "--repo", REPO])
        self.assertEqual((out.returncode, out.stdout), (0, "none\n"))

    def test_a_failed_read_is_unknown(self):
        s = self.scenario()
        s.comment(ISSUE, "A note.")
        s.gh["fail"]["read"] = 1
        out = s.run(["--list-started", "--repo", REPO])
        self.assertResult(out, 3, "unknown: couldn't read the comments on #5")


if __name__ == "__main__":
    unittest.main()
