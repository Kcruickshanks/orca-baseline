"""Tests for the implementer's merge script, skills/implementer/scripts/merge.py.

Run from the repo root:

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

Each test builds a pull request's state for a fake `gh` (tests/fake_gh_merge.py)
and runs the script against it, so they need no network. Most run the script
in this process, with each gh call answered by the fake's own code, which keeps
them fast; a few run it as its own process, calling the fake as a program.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MERGE = ROOT / "skills" / "implementer" / "scripts" / "merge.py"
FAKE_GH = Path(__file__).resolve().parent / "fake_gh_merge.py"
# Markdown cases and the HTML GitHub rendered for each, from tests/fixtures/build_merge_html.py.
HTML = json.loads((Path(__file__).resolve().parent / "fixtures" / "merge-html.json").read_text(encoding="utf-8"))


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while it loads
    spec.loader.exec_module(module)
    return module


merge_script = load("merge_script", MERGE)
fake_gh = load("fake_gh_merge", FAKE_GH)


def fake_run(cmd: list[str], cwd=None, timeout=None) -> subprocess.CompletedProcess:
    """Answer one gh call with the fake's code, in this process. cmd is [python, fake_gh_merge.py, *args]."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = fake_gh.main(cmd[2:])
    return subprocess.CompletedProcess(cmd, code, out.getvalue(), err.getvalue())


def sha(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()


LOGIN = "owner-account"
PR = "acme/widgets#7"
ISSUE = "acme/widgets#5"
ISSUE_URL = "https://github.com/acme/widgets/issues/5"
HEAD, BASE, OLD = sha("head"), sha("base"), sha("old head")
OK = ("completed", "success")


class Scenario:
    """A pull request, its contract issue, review request, verdict, AGENTS.md and CI, all as the fake serves them.

    The defaults merge: an APPROVE verdict at the standard tier on the head, which
    is what the request it links names, and `ci-result` green on the head.
    """

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="merge-test-"))
        self.state_path = self.dir / "state.json"
        self.state = {"user": LOGIN, "now": "2026-12-09T12:00:00Z", "prs": {}, "reviews": {}, "comments": {},
                      "issues": {}, "files": {}, "runs": {}, "check_runs": {}, "statuses": {}, "fail": {},
                      "next_id": 1000, "log": []}
        self.add_pr(PR, HEAD)
        self.add_issue(ISSUE, "## Goal\n\nDo it.\n\n## Context\n\n- Tier: standard, because it changes skills.\n")
        self.agents("acme/widgets", "main", "# Verification\n\nRequired checks: `ci-result`\n")
        self.request_url = self.request()
        self.verdict()
        self.run_ci("acme/widgets", HEAD, [[("linux", *OK), ("ci-result", *OK)]])

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    # --- building the state ---

    def add_pr(self, ref: str, head: str, state: str = "OPEN", merge_commit: str | None = None) -> None:
        self.state["prs"][ref] = {"state": state, "head": head, "base": "main", "merge_commit": merge_commit}

    def add_issue(self, ref: str, body: str, author: str = LOGIN) -> None:
        self.state["issues"][ref] = {"body": body, "user": {"login": author}, "created_at": "2026-12-01T00:00:00Z",
                                     "html_url": f"https://github.com/{ref.replace('#', '/issues/')}"}

    def comment(self, ref: str, body: str, at: str, author: str = LOGIN, html: str | None = None) -> str:
        """Post a comment; html, when given, is what GitHub rendered for body (the fake renders plain text)."""
        self.state["next_id"] += 1
        n = self.state["next_id"]
        kind = "pull" if ref in self.state["prs"] else "issues"
        url = f"https://github.com/{ref.split('#')[0]}/{kind}/{ref.split('#')[1]}#issuecomment-{n}"
        item = {"id": n, "user": {"login": author}, "body": body, "created_at": at, "html_url": url}
        if html is not None:
            item["body_html"] = html
        self.state["comments"].setdefault(ref, []).append(item)
        return url

    def request(self, on: str = PR, tier: str = "standard", contract: str = ISSUE_URL, candidate: str = HEAD,
                at: str = "2026-12-02T10:00:00Z", lines: str | None = None) -> str:
        change = f"- Change: https://github.com/{on.replace('#', '/pull/')}\n- Base: {BASE}   Candidate: {candidate}\n"
        body = ("## Review request\n" + (lines if lines is not None else change)
                + f"- Contract: {contract}\n- Tier: {tier}\n- Verification: the tests.\n"
                + "- Self-check:\n  - **Tier:** routine, quoted here to show indented notes don't count.\n")
        return self.comment(on, body, at)

    def verdict(self, on: str = PR, outcome: str = "APPROVE", reviewed: list[tuple[str, str]] | None = None,
                request: str | None = "default", tier: str | None = "standard", commit: str = HEAD,
                at: str = "2026-12-02T11:00:00Z", author: str = LOGIN, findings: str = "none") -> None:
        reviewed = reviewed if reviewed is not None else [(on, HEAD)]
        lines = ["\ufeffVerdict: " + outcome + "  "]
        lines += [f"Reviewed: {ref} at {commit_id}  " for ref, commit_id in reviewed]
        if request is not None:
            lines.append(f"Request: {self.request_url if request == 'default' else request}")
        if tier is not None:
            lines.append(f"Tier: {tier}")
        lines += ["Summary: one sentence.", "Checked:", "- Tier: standard, as a criterion line that doesn't count.",
                  f"Blocking findings: {findings}", "Non-blocking suggestions: none"]
        reviews = self.state["reviews"].setdefault(on, [])
        reviews.append({"id": 5000 + len(reviews), "user": {"login": author}, "body": "\n".join(lines),
                        "commit_id": commit, "submitted_at": at, "state": "COMMENTED",
                        "html_url": f"https://github.com/{on.replace('#', '/pull/')}#pullrequestreview-{5000 + len(reviews)}"})

    def agents(self, repo: str, ref: str, text: str) -> None:
        self.state["files"][f"{repo}@{ref}:AGENTS.md"] = text

    def run_ci(self, repo: str, head_sha: str, attempts: list[list[tuple[str, str, str | None]]],
               event: str = "pull_request", run_id: int | None = None, created: str = "2026-12-02T09:00:00Z",
               workflow_id: int = 1, status: str | None = None, conclusion: str | None = None) -> None:
        runs = self.state["runs"].setdefault(repo, [])
        last = attempts[-1]
        done = all(s == "completed" for _, s, _ in last)
        runs.append({
            "id": run_id or 9000 + len(runs), "name": "CI", "workflow_id": workflow_id, "event": event,
            "head_sha": head_sha, "run_attempt": len(attempts), "created_at": created,
            "status": status or ("completed" if done else "in_progress"),
            "conclusion": conclusion if status else (
                ("success" if all(c in ("success", "skipped") for _, _, c in last) else "failure") if done else None),
            "attempts": {str(i + 1): [{"name": n, "status": s, "conclusion": c} for n, s, c in jobs]
                         for i, jobs in enumerate(attempts)},
        })

    # --- running ---

    def merge(self, *args: str, pr: str = PR, contract: str | None = ISSUE,
              own_process: bool = False) -> subprocess.CompletedProcess:
        """Run the script once, with a fresh log, and pick up the state the fake left."""
        self.state["log"] = []
        self.state_path.write_text(json.dumps(self.state), encoding="utf-8")
        argv = ["--pr", pr, *(["--contract", contract] if contract else []), *args]
        env = {"REVIEWER_GH": str(FAKE_GH), "FAKE_GH_STATE": str(self.state_path)}
        if own_process:
            out = subprocess.run([sys.executable, str(MERGE), *argv], capture_output=True, text=True,
                                 encoding="utf-8", env=dict(os.environ, **env), timeout=120)
        else:
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["merge.py", *argv]), \
                    mock.patch.object(merge_script, "run", fake_run), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                try:
                    code = merge_script.main()
                except SystemExit as e:
                    code = e.code
            out = subprocess.CompletedProcess(argv, code, stdout.getvalue(), stderr.getvalue())
        self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        return out

    def gh(self, *args: str) -> list[dict]:
        """Call the fake once, as the script would, and return the objects it sent back."""
        self.state_path.write_text(json.dumps(self.state), encoding="utf-8")
        with mock.patch.dict(os.environ, {"FAKE_GH_STATE": str(self.state_path)}):
            out = fake_run([sys.executable, str(FAKE_GH), *args])
        self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        if out.returncode != 0:
            raise AssertionError(f"fake gh failed: {out.stderr}")
        sent = json.loads(out.stdout)
        return sent if isinstance(sent, list) else [sent]

    def merges(self) -> list[list[str]]:
        return [c for c in self.state["log"] if c[:2] == ["pr", "merge"]]

    def posts(self) -> list[list[str]]:
        return [c for c in self.state["log"] if c[:1] == ["api"] and "POST" in c]


class MergeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.s = Scenario()
        self.addCleanup(self.s.cleanup)

    def assertMerged(self, out: subprocess.CompletedProcess) -> None:
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertRegex(out.stdout.splitlines()[-1], r"^merged [0-9a-f]{40}$")

    def assertRefused(self, out: subprocess.CompletedProcess, reason: str) -> None:
        self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
        lines = out.stdout.splitlines()
        self.assertTrue(lines[-2].startswith("refused: "), out.stdout)
        self.assertIn(reason, lines[-2])
        self.assertTrue(lines[-1].startswith("next: "), out.stdout)
        self.assertEqual(self.s.merges(), [])


class VerdictTests(MergeTestCase):
    def test_an_approved_head_at_the_current_tier_with_its_check_green_merges(self):
        out = self.s.merge(own_process=True)
        self.assertMerged(out)
        merge, = self.s.merges()
        self.assertEqual(merge, ["pr", "merge", "7", "--repo", "acme/widgets", "--squash", "--match-head-commit", HEAD])
        self.assertIn("`ci-result` succeeded", out.stdout)
        self.assertEqual(self.s.posts(), [])

    def test_every_gh_call_names_its_repo(self):
        self.s.merge()
        for call in self.s.state["log"]:
            if call[:1] == ["pr"]:
                self.assertIn("--repo", call)
            elif call[:2] != ["api", "user"]:
                self.assertTrue(any(a.startswith("repos/acme/widgets/") for a in call), call)

    def test_names_match_without_case_and_print_as_written(self):
        out = self.s.merge("--dry-run", pr="Acme/Widgets#7", contract="ACME/widgets#5")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertIn("pull request: Acme/Widgets#7, open", out.stdout)
        self.assertIn("contract: ACME/widgets#5, standard tier", out.stdout)

    def test_a_head_that_moved_after_the_review_is_refused(self):
        self.s.state["prs"][PR]["head"] = OLD
        self.assertRefused(self.s.merge(), f"reviewed {HEAD}, but the head is {OLD}")

    def test_changes_requested_is_refused(self):
        self.s.verdict(outcome="CHANGES REQUESTED", at="2026-12-02T12:00:00Z", findings="\n1. **F1. Broken.** Text.")
        out = self.s.merge()
        self.assertRefused(out, "the verdict is CHANGES REQUESTED")
        self.assertIn("--accepted, --decision and --reason", out.stdout.splitlines()[-1])

    def test_a_routine_verdict_after_the_owner_raised_the_tier_during_the_review_is_refused(self):
        self.s.state["reviews"][PR] = []
        self.s.state["comments"][PR] = []
        self.s.request_url = self.s.request(tier="routine")
        self.s.comment(ISSUE, "Tier: standard (raised from routine), because it touches skills.", "2026-12-02T10:30:00Z")
        self.s.verdict(tier="routine")
        out = self.s.merge()
        self.assertRefused(out, "tier rose after the review: dispatch the full review")
        self.assertIn('"After a raise"', out.stdout.splitlines()[-1])

    def test_a_verdict_or_request_copied_onto_the_issue_doesnt_set_its_tier(self):
        self.s.state["reviews"][PR] = []
        self.s.state["comments"][PR] = []
        self.s.request_url = self.s.request(tier="routine")
        self.s.comment(ISSUE, "Tier: standard (raised from routine), because it touches skills.", "2026-12-02T10:30:00Z")
        self.s.verdict(tier="routine")
        self.s.comment(ISSUE, self.s.state["reviews"][PR][0]["body"], "2026-12-02T11:00:01Z")
        self.s.comment(ISSUE, "## Review request\n- Contract: x\n- Tier: routine\n", "2026-12-02T11:00:02Z")
        self.assertRefused(self.s.merge(), "tier rose after the review")

    def test_an_owners_raise_that_quotes_the_old_tier_still_counts(self):
        # Pass 1's F4 and pass 2's: the comment states the raise, then quotes the old tier in a fenced code block
        # and a quote, an indented code block, a four-backtick fence around a three-backtick example, or a lazy
        # line that continues a quote. Each comment's HTML is what GitHub rendered (tests/fixtures/merge-html.json).
        for case in ("raise-quoting-a-fenced-verdict", "raise-quoting-indented-code", "raise-quoting-a-long-fence",
                     "raise-quoting-a-lazy-quote"):
            with self.subTest(case=case):
                self.s.state["issues"][ISSUE]["body"] = "## Context\n\n- Tier: routine, because it's small.\n"
                self.s.state["reviews"][PR] = []
                self.s.state["comments"] = {PR: []}
                self.s.request_url = self.s.request(tier="routine")
                self.s.verdict(tier="routine")
                self.s.comment(ISSUE, HTML[case]["markdown"], "2026-12-02T12:00:00Z", html=HTML[case]["html"])
                self.assertRefused(self.s.merge(), "tier rose after the review")

    def test_the_fake_renderer_alone_would_have_missed_the_quotes(self):
        # A control for the test above: read as plain lines, each quoted case would lower the tier again.
        for case in ("raise-quoting-indented-code", "raise-quoting-a-long-fence", "raise-quoting-a-lazy-quote"):
            with self.subTest(case=case):
                lines = merge_script.rendered_lines(fake_gh.rendered({"body": HTML[case]["markdown"]}), "x")
                tiers = [m.group(1) for text, _ in lines if (m := merge_script.ISSUE_TIER.match(text))]
                self.assertEqual(tiers[-1], "routine")
                real = merge_script.rendered_lines({"body_html": HTML[case]["html"]}, "x")
                self.assertEqual([m.group(1) for text, _ in real if (m := merge_script.ISSUE_TIER.match(text))],
                                 ["standard"])

    def test_a_contract_issue_with_a_blank_body_reads_as_standard_and_merges(self):
        # #70: GitHub sends "body_html": null for an issue whose body is null, as on octocat/Hello-World#11889.
        self.s.state["issues"][ISSUE]["body"] = None
        issue, = self.s.gh("api", "repos/acme/widgets/issues/5", "-H", merge_script.RENDERED)
        self.assertIn("body_html", issue)
        self.assertIsNone(issue["body_html"])
        out = self.s.merge()
        self.assertMerged(out)
        self.assertIn("contract: acme/widgets#5, standard tier (acme/widgets#5 has no Tier: line, so standard)",
                      out.stdout)
        # Standard, not skipped: a routine verdict on the same blank issue is a review below its tier.
        self.s.state["prs"][PR].update(state="OPEN", merge_commit=None)
        self.s.state["reviews"][PR] = []
        self.s.state["comments"][PR] = []
        self.s.request_url = self.s.request(tier="routine")
        self.s.verdict(tier="routine")
        self.assertRefused(self.s.merge(), "tier rose after the review")

    def test_a_body_with_text_but_no_rendered_body_exits_3(self):
        self.s.state["issues"][ISSUE]["body_html"] = None
        out = self.s.merge()
        self.assertEqual(out.returncode, 3, out.stdout)
        self.assertEqual(out.stdout.splitlines()[-2],
                         "unknown: couldn't read the record on acme/widgets#5: GitHub didn't send its rendered body")
        self.assertEqual(self.s.merges(), [])

    def test_the_fake_sends_body_html_only_when_asked(self):
        # #70: GitHub adds body_html only for the full media type, so a call in merge.py that dropped
        # rendered=True would get none from the fake too, and fail here rather than only against GitHub.
        case = HTML["raise-quoting-indented-code"]
        given = self.s.comment(PR, case["markdown"], "2026-12-02T12:00:00Z", html=case["html"])
        calls = {
            "the issue": ["repos/acme/widgets/issues/5"],
            "a comment": [f"repos/acme/widgets/issues/comments/{given.rsplit('-', 1)[1]}"],
            "the comments": ["repos/acme/widgets/issues/7/comments?per_page=100"],
        }
        for what, call in calls.items():
            with self.subTest(what=what):
                plain = self.s.gh("api", *call)
                self.assertTrue(plain and all(item.get("body") for item in plain), plain)
                self.assertEqual([item for item in plain if "body_html" in item], [])
                full = self.s.gh("api", *call, "-H", merge_script.RENDERED)
                self.assertTrue(all(item.get("body_html") for item in full), full)
        stored, = [item for item in self.s.gh("api", calls["the comments"][0], "-H", merge_script.RENDERED)
                   if item["body"] == case["markdown"]]
        self.assertEqual(stored["body_html"], case["html"])

    def test_an_unfilled_verdict_line_doesnt_approve(self):
        # Pass 1's F2: the format's literal "APPROVE | CHANGES REQUESTED", left as written.
        self.s.state["reviews"][PR] = []
        self.s.verdict(outcome="APPROVE | CHANGES REQUESTED")
        self.assertRefused(self.s.merge(), "Verdict: line reads APPROVE | CHANGES REQUESTED, not APPROVE or CHANGES")

    def test_a_contract_written_as_a_markdown_link_is_read(self):
        # Pass 1's F5.
        self.s.state["comments"][PR] = []
        self.s.state["reviews"][PR] = []
        self.s.request_url = self.s.request(contract=f"[the merge check issue]({ISSUE_URL}), with its Context")
        self.s.verdict()
        self.assertMerged(self.s.merge())
        self.s.state["prs"][PR].update(state="OPEN", merge_commit=None)
        self.assertRefused(self.s.merge(contract="none"), "names the contract acme/widgets#5, not none")
        self.s.state["comments"][PR][0]["body"] = self.s.state["comments"][PR][0]["body"].replace(
            "with its Context", "and https://github.com/acme/widgets/issues/6")
        self.assertRefused(self.s.merge(), "links more than one issue in its Contract: field")

    def test_a_contract_written_as_a_reference_link_is_read(self):
        # Pass 2's F5: the link's definition sits below the request; the HTML is what GitHub rendered.
        self.s.state["comments"][PR] = []
        self.s.state["reviews"][PR] = []
        case = HTML["request-with-a-reference-link"]
        self.s.request_url = self.s.comment(PR, case["markdown"], "2026-12-02T10:00:00Z", html=case["html"])
        self.s.verdict()
        self.assertMerged(self.s.merge())
        self.s.state["prs"][PR].update(state="OPEN", merge_commit=None)
        self.assertRefused(self.s.merge(contract="none"), "names the contract acme/widgets#5, not none")

    def test_a_contract_links_label_doesnt_count_as_an_issue(self):
        # Pass 2's F5: a cross-repository link labelled #5 is one issue, the one it points to.
        self.s.add_issue("acme/other#5", "- Tier: standard, because it's shared.\n")
        self.s.state["comments"][PR] = []
        self.s.state["reviews"][PR] = []
        self.s.request_url = self.s.request(contract="[#5](https://github.com/acme/other/issues/5)")
        self.s.verdict()
        self.assertMerged(self.s.merge(contract="acme/other#5"))

    def test_a_no_issue_contract_ignores_the_issues_its_criteria_mention(self):
        # Pass 2's F9.
        self.s.state["comments"][PR] = []
        self.s.state["reviews"][PR] = []
        self.s.request_url = self.s.request(contract=f"No issue. Match the example output in {ISSUE_URL}.")
        self.s.verdict()
        self.assertMerged(self.s.merge(contract="none"))
        self.s.state["prs"][PR].update(state="OPEN", merge_commit=None)
        self.assertRefused(self.s.merge(), "names the contract none, not acme/widgets#5")

    def test_a_contract_that_links_no_issue_is_refused(self):
        self.s.state["comments"][PR] = []
        self.s.state["reviews"][PR] = []
        self.s.request_url = self.s.request(contract="issue 5, from the owner")
        self.s.verdict()
        self.assertRefused(self.s.merge(contract="none"), "links no issue in its Contract: field")

    def test_a_request_on_the_issue_instead_of_a_pull_request_is_refused(self):
        self.s.state["reviews"][PR] = []
        on_issue = self.s.request(on=ISSUE)
        self.s.verdict(request=on_issue)
        self.assertRefused(self.s.merge(), "isn't on a pull request in this change (acme/widgets#7)")

    def test_an_already_merged_pull_request_is_reported_even_if_the_account_lookup_fails(self):
        # Pass 1's F8.
        merged = sha("merge")
        self.s.add_pr(PR, HEAD, state="MERGED", merge_commit=merged)
        self.s.state["fail"]["user"] = True
        out = self.s.merge()
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(out.stdout.splitlines()[-1], f"merged {merged}")

    def test_a_tier_the_owner_lowered_after_the_verdict_still_merges(self):
        self.s.comment(ISSUE, "Tier: routine, lowered by the owner.", "2026-12-03T00:00:00Z")
        self.assertMerged(self.s.merge())

    def test_a_tier_line_from_another_account_is_ignored(self):
        self.s.state["reviews"][PR] = []
        self.s.state["comments"][PR] = []
        self.s.request_url = self.s.request(tier="routine")
        self.s.verdict(tier="routine")
        self.s.comment(ISSUE, "Tier: routine", "2026-12-03T00:00:00Z", author="someone-else")
        self.assertRefused(self.s.merge(), "tier rose after the review")
        self.s.state["comments"][ISSUE] = []
        self.s.state["issues"][ISSUE].update(body="- Tier: routine, because it's small.\n", user={"login": "someone-else"})
        self.assertRefused(self.s.merge(), "tier rose after the review")
        self.s.state["issues"][ISSUE]["user"]["login"] = LOGIN
        self.assertMerged(self.s.merge())

    def test_a_verdict_without_a_request_or_tier_line_is_refused(self):
        for missing, reason in (("request", "has no Request: line"), ("tier", "has no Tier: line")):
            with self.subTest(missing=missing):
                self.s.state["reviews"][PR] = []
                self.s.verdict(**{missing: None})
                self.assertRefused(self.s.merge(), reason)

    def test_a_request_naming_another_contract_candidate_or_tier_is_refused(self):
        cases = (
            ({"contract": "https://github.com/acme/widgets/issues/6"}, "names the contract acme/widgets#6, not acme/widgets#5"),
            ({"candidate": OLD}, f"names {OLD} as acme/widgets#7's candidate"),
            ({"tier": "routine"}, "names the routine tier, but the verdict says standard"),
        )
        for change, reason in cases:
            with self.subTest(change=change):
                self.s.state["reviews"][PR] = []
                self.s.state["comments"][PR] = []
                self.s.request_url = self.s.request(**change)
                self.s.verdict()
                self.assertRefused(self.s.merge(), reason)

    def test_with_no_contract_the_request_must_name_none_and_the_tier_is_standard(self):
        self.assertRefused(self.s.merge(contract="none"), "names the contract acme/widgets#5, not none")
        self.s.state["reviews"][PR] = []
        self.s.state["comments"][PR] = []
        self.s.request_url = self.s.request(contract="No issue. The criteria in the owner's message; Tier: standard")
        self.s.verdict()
        self.assertMerged(self.s.merge(contract="none"))

    def test_three_requests_for_one_commit_are_told_apart_by_the_verdicts_link(self):
        self.s.state["comments"][PR] = []
        first = self.s.request(tier="routine", at="2026-12-02T10:00:00Z")
        self.s.request(tier="routine", at="2026-12-02T12:00:00Z")
        third = self.s.request(tier="standard", at="2026-12-02T14:00:00Z")
        self.s.state["reviews"][PR] = []
        self.s.verdict(request=third, at="2026-12-02T15:00:00Z")
        self.assertMerged(self.s.merge())
        self.s.state["prs"][PR].update(state="OPEN", merge_commit=None)
        self.s.verdict(request=first, at="2026-12-02T16:00:00Z")
        self.assertRefused(self.s.merge(), "names the routine tier, but the verdict says standard")

    def test_a_verdict_posted_by_another_account_is_ignored(self):
        self.s.state["reviews"][PR] = []
        self.s.verdict(author="someone-else")
        self.assertRefused(self.s.merge(), f"acme/widgets#7 has no verdict from {LOGIN}")
        self.s.verdict(outcome="CHANGES REQUESTED", at="2026-12-02T12:00:00Z")
        self.s.verdict(author="someone-else", at="2026-12-02T13:00:00Z")
        self.assertRefused(self.s.merge(), "the verdict is CHANGES REQUESTED")

    def test_a_request_posted_by_another_account_is_refused(self):
        self.s.state["comments"][PR][0]["user"]["login"] = "someone-else"
        self.assertRefused(self.s.merge(), "was posted by someone-else")

    def test_a_review_not_pinned_to_its_commit_is_refused(self):
        self.s.state["reviews"][PR] = []
        self.s.verdict(commit=OLD)
        self.assertRefused(self.s.merge(), f"is pinned to {OLD}, not the commit it reviewed")

    def test_an_already_merged_pull_request_reports_its_merge(self):
        merged = sha("merge")
        self.s.add_pr(PR, HEAD, state="MERGED", merge_commit=merged)
        out = self.s.merge()
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(out.stdout.splitlines()[-1], f"merged {merged}")
        self.assertEqual(self.s.merges(), [])

    def test_a_closed_pull_request_is_refused(self):
        self.s.add_pr(PR, HEAD, state="CLOSED")
        self.assertRefused(self.s.merge(), "closed without a merge")

    def test_a_merge_whose_reply_was_lost_but_which_landed_reports_it_when_run_again(self):
        self.s.state["fail"]["merge"] = "lost-reply"
        first = self.s.merge(own_process=True)
        self.assertEqual(first.returncode, 3, first.stdout)
        self.assertTrue(first.stdout.splitlines()[-2].startswith("unknown: "), first.stdout)
        self.assertEqual(first.stdout.splitlines()[-1], "next: check the pull request, then run this again")
        self.assertEqual(len(self.s.merges()), 1)
        self.s.state["fail"] = {}
        second = self.s.merge()
        self.assertMerged(second)
        self.assertEqual(self.s.merges(), [])

    def test_dry_run_posts_and_merges_nothing(self):
        self.s.state["reviews"][PR] = []
        self.s.verdict(outcome="CHANGES REQUESTED", findings="\n1. **F1. Broken.** Text.")
        question = self.s.comment(PR, f"PR #7 isn't approved after 3 passes.\nCommit: {PR} at {HEAD}, standard tier\n",
                                  "2026-12-03T00:00:00Z")
        out = self.s.merge("--dry-run", "--accepted", HEAD, "--decision", question, "--reason", "Owner said so")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(out.stdout.splitlines()[-1], f"dry run: would merge {HEAD}")
        self.assertIn("dry run: would post: Owner accepted", out.stdout)
        self.assertEqual(self.s.posts(), [])
        self.assertEqual(self.s.merges(), [])


class AcceptanceTests(MergeTestCase):
    def setUp(self) -> None:
        super().setUp()
        # A routine review, then the tier rose, and no pass was left.
        self.s.state["reviews"][PR] = []
        self.s.state["comments"][PR] = []
        self.s.request_url = self.s.request(tier="routine")
        self.s.verdict(tier="routine", outcome="CHANGES REQUESTED", findings="\n1. **F3. Rare race.** Text.")
        self.s.comment(ISSUE, "Tier: standard (raised from routine), because it touches skills.", "2026-12-03T00:00:00Z")

    def question(self, tier: str, at: str, commit: str = HEAD) -> str:
        return self.s.comment(PR, f"PR #7 isn't approved after 3 passes.\nCommit: {PR} at {commit}, {tier} tier\n"
                                  "Your calls: 1. Extend the limit, or accept it?", at)

    def accept(self, link: str, commit: str = HEAD) -> subprocess.CompletedProcess:
        return self.s.merge("--accepted", commit, "--decision", link, "--reason", "The race needs a full disk.")

    def acceptances(self) -> list[dict]:
        return [c for c in self.s.state["comments"][PR] if c["body"].startswith("Owner accepted")]

    def test_a_fresh_acceptance_after_the_raise_merges_and_posts_once_across_two_runs(self):
        link = self.question("standard", "2026-12-04T00:00:00Z")
        self.s.state["runs"]["acme/widgets"] = []
        self.s.run_ci("acme/widgets", HEAD, [[("ci-result", "in_progress", None)]])
        first = self.accept(link)
        self.assertRefused(first, "`ci-result` is pending (in_progress)")
        self.s.state["runs"]["acme/widgets"] = []
        self.s.run_ci("acme/widgets", HEAD, [[("ci-result", *OK)]])
        self.assertMerged(self.accept(link))
        self.assertEqual(self.s.posts(), [])
        posted, = self.acceptances()
        self.assertEqual(posted["body"],
                         f"Owner accepted {HEAD} at the pass limit, at the standard tier, answering {link}: "
                         "The race needs a full disk. Outstanding risk: F3 open in "
                         "https://github.com/acme/widgets/pull/7#pullrequestreview-5000; no review at the standard "
                         "tier, since https://github.com/acme/widgets/pull/7#pullrequestreview-5000 came from the "
                         "routine tier.")

    def test_a_reason_with_quotes_and_other_scripts_reaches_gh_intact(self):
        # The script runs as its own process and calls the fake as a program, so the reason
        # crosses two command lines, as it does on the way to the real gh.
        link = self.question("standard", "2026-12-04T00:00:00Z")
        reason = 'Owner: "accept it" — the race needs a full disk; café 100% $HOME %PATH% & | <x>'
        out = self.s.merge("--accepted", HEAD, "--decision", link, "--reason", reason, own_process=True)
        self.assertMerged(out)
        posted, = self.acceptances()
        self.assertIn(f"answering {link}: {reason}. Outstanding risk:", posted["body"])

    def test_a_reason_holding_a_key_is_refused_and_nothing_is_posted_or_merged(self):
        link = self.question("standard", "2026-12-04T00:00:00Z")
        token = "gh" + "p_" + "A1b2C3" * 6  # made up, and built here so no file holds one
        out = self.s.merge("--accepted", HEAD, "--decision", link, "--reason", f"The token {token} still works")
        self.assertRefused(out, "orca-baseline's check found a GitHub token, in the acceptance, line 1")
        self.assertNotIn(token, out.stdout + out.stderr)
        self.assertEqual(self.acceptances(), [])
        self.assertEqual(self.s.merges(), [])

    def test_an_old_decision_link_rerun_after_a_raise_is_refused(self):
        old = self.question("routine", "2026-12-02T20:00:00Z")
        self.assertRefused(self.accept(old), "not " + HEAD + " at the current standard tier")
        # The same tier, but asked before the tier's latest change: lowered, then raised again.
        before = self.question("standard", "2026-12-03T06:00:00Z")
        self.s.comment(ISSUE, "Tier: routine", "2026-12-03T07:00:00Z")
        self.s.comment(ISSUE, "Tier: standard", "2026-12-03T08:00:00Z")
        self.assertRefused(self.accept(before), "was posted before the tier's latest change")
        self.assertEqual(self.acceptances(), [])

    def test_the_outstanding_risk_lists_only_the_open_blocking_findings(self):
        # As in PR #67's pass 3 verdict: bold headings, and Checked after the blocking findings.
        self.s.state["reviews"][PR][0]["body"] = self.s.state["reviews"][PR][0]["body"].replace(
            "Checked:\n- Tier: standard, as a criterion line that doesn't count.\n"
            "Blocking findings: \n1. **F3. Rare race.** Text.\nNon-blocking suggestions: none",
            "**Blocking findings**\n\n1. **F3. Rare race.** Text.\n2. F4 (narrower variant of F2) text.\n\n"
            "**Checked**\n- F2: fixed in abc.\n- F1. Carried forward.\n**Non-blocking suggestions:** None.")
        link = self.question("standard", "2026-12-04T00:00:00Z")
        self.assertMerged(self.accept(link))
        posted, = self.acceptances()
        self.assertIn("Outstanding risk: F3, F4 open in ", posted["body"])

    def findings(self, text: str, suggestions: str = " none") -> None:
        """Give the verdict this Blocking findings section, and these suggestions after it."""
        review = self.s.state["reviews"][PR][0]
        text = f"{text}\nNon-blocking suggestions:{suggestions}"
        review["body"] = review["body"].replace(
            "Blocking findings: \n1. **F3. Rare race.** Text.\nNon-blocking suggestions: none", text)
        self.assertIn(text, review["body"])

    def test_the_outstanding_risk_counts_each_open_id_once_with_narrower_variants(self):
        # As in PR #89's pass 3 verdict: six entries under five IDs, most of them led by "Narrower variant of", with a
        # paragraph that names IDs before them and a suggestion that names another after them.
        self.findings(
            "Blocking findings:\n\n"
            "Reachability is **yes** for each case below. F2, F4, F7 and F8 carry the security exception. F10 carries "
            "the data loss exception.\n\n"
            "- **F4 regressed.** `guard.py:953\u2013970`, criterion 2. The previous candidate stopped all three of these.\n"
            "- **Narrower variants of F4.** `guard.py:1009\u20131017`, criterion 2. Bash allowed the heredoc form.\n"
            "- **Narrower variant of F2.** `guard.py:1345`, criteria 2 and 4. Unlike in F8, a stored command passed.\n"
            "- **Narrower variant of F7.** `guard.py:1531`, criterion 3. A changed URL kept the old history.\n"
            "- **Narrower variant of F8.** `guard.py:800`, criterion 3. A fetch advanced the branch.\n"
            "- **Narrower variant of F10.** `install.py:889`, criterion 7. A custom hook disappeared.\n",
            suggestions="\n\n1. I accept F11's triage.\n2. F12 reads better in one line.")
        link = self.question("standard", "2026-12-04T00:00:00Z")
        self.assertMerged(self.accept(link))
        posted, = self.acceptances()
        self.assertIn("Outstanding risk: F2, F4, F7, F8, F10 open in https://github.com/acme/widgets/pull/7", posted["body"])

    def test_findings_it_cant_list_in_full_point_to_the_whole_section(self):
        self.findings("Blocking findings:\n- **F3. Rare race.** Text.\n- **The lock is never released.** Text.")
        link = self.question("standard", "2026-12-04T00:00:00Z")
        self.assertMerged(self.accept(link))
        posted, = self.acceptances()
        self.assertIn("Outstanding risk: every finding under Blocking findings in https://github.com/acme/widgets/pull/7"
                      "#pullrequestreview-5000", posted["body"])
        self.assertNotIn("F3", posted["body"])

    def test_an_edit_to_the_issue_after_the_question_expires_it(self):
        # Pass 1's F3: the owner edited the issue to routine and back to standard after the question.
        link = self.question("standard", "2026-12-04T00:00:00Z")
        self.s.state["issues"][ISSUE]["last_edited_at"] = "2026-12-05T00:00:00Z"
        out = self.accept(link)
        self.assertRefused(out, "was posted before an edit to acme/widgets#5's body, at 2026-12-05T00:00:00Z")
        self.assertIn("ask the owner again", out.stdout.splitlines()[-1])
        self.s.state["issues"][ISSUE]["last_edited_at"] = "2026-12-03T12:00:00Z"  # edited before the question
        self.assertMerged(self.accept(link))

    def test_an_edited_comment_after_the_question_expires_it(self):
        link = self.question("standard", "2026-12-04T00:00:00Z")
        raise_comment = self.s.state["comments"][ISSUE][-1]
        raise_comment["updated_at"] = "2026-12-05T00:00:00Z"
        self.assertRefused(self.accept(link), f"was posted before an edit to {raise_comment['html_url']}")

    def test_a_comment_edited_into_a_copy_still_expires_the_question(self):
        # Pass 2's F3: the owner lowered the tier after the question, then edited that comment into a verdict copy.
        link = self.question("standard", "2026-12-04T00:00:00Z")
        self.s.comment(ISSUE, self.s.state["reviews"][PR][0]["body"], "2026-12-04T06:00:00Z")
        lowered = self.s.state["comments"][ISSUE][-1]
        lowered["updated_at"] = "2026-12-05T00:00:00Z"
        self.assertRefused(self.accept(link), f"was posted before an edit to {lowered['html_url']}")

    def test_a_comment_repeating_the_current_tier_doesnt_expire_the_question(self):
        link = self.question("standard", "2026-12-04T00:00:00Z")
        self.s.comment(ISSUE, "Tier: standard, still.", "2026-12-05T00:00:00Z")
        self.assertMerged(self.accept(link))

    def test_a_decision_link_on_the_issue_is_refused(self):
        # Pass 1's F6: a copy of the question on the contract issue isn't the decision on the pull request.
        on_issue = self.s.comment(ISSUE, f"Commit: {PR} at {HEAD}, standard tier", "2026-12-04T00:00:00Z")
        self.assertRefused(self.accept(on_issue), "isn't on a pull request in this change (acme/widgets#7)")

    def test_an_acceptance_of_another_commit_is_refused(self):
        link = self.question("standard", "2026-12-04T00:00:00Z", commit=OLD)
        self.assertRefused(self.accept(link, commit=OLD), f"--accepted names {OLD}, but the reviewed head is {HEAD}")
        self.assertRefused(self.accept(link), f"names {OLD} at the standard tier, not {HEAD}")

    def test_a_decision_link_from_another_account_is_refused(self):
        link = self.s.comment(PR, f"Commit: {PR} at {HEAD}, standard tier", "2026-12-04T00:00:00Z", author="someone-else")
        self.assertRefused(self.accept(link), "was posted by someone-else")


class OpenFindingsTests(unittest.TestCase):
    """The IDs read from a verdict's Blocking findings section: every open one, or none when it can't be sure."""

    AFTER = "\nNon-blocking suggestions:\n1. F90 could be shorter.\n"

    def check(self, cases: dict[str, tuple[str, list[str]]]) -> None:
        for case, (section, expected) in cases.items():
            with self.subTest(case=case):
                body = "Verdict: CHANGES REQUESTED\nChecked:\n- F91: fixed.\n\n" + section
                if "Non-blocking suggestions" not in section:
                    body += self.AFTER
                self.assertEqual(merge_script.open_findings(body), expected)

    def test_each_format_a_verdict_has_used_gives_its_ids(self):
        self.check({
            "the reviewer skill's format": (
                "Blocking findings:\n- **F1. Title.** Text.\n- **F2 (narrower variant). Title.** Text, unlike F1's.",
                ["F1", "F2"]),
            "numbered, under a bold heading": (
                "**Blocking findings**\n\n1. **F1. Title.** Text.\n2. F4 (narrower variant of F2) text.", ["F1", "F4"]),
            "a heading with a note, and dots": (
                "**Blocking findings** \u2014 all in widgets.\n- **F10 \u00b7 Title.** Text.\n- **F2 \u2014 Title.** Text.",
                ["F2", "F10"]),
            "a level-three heading": ("### Blocking findings\n1. **F1 \u00b7 Title.** Text.", ["F1"]),
            "a range that covers the entries": (
                "Blocking findings:\n\nEach is reachable, F1\u2013F3 on every host.\n\n- **F1.** Text.\n- **F2.** Text.\n- **F3.** Text.",
                ["F1", "F2", "F3"]),
            "bold paragraphs": (
                "Blocking findings:\n\n**F1. Title.** Text.\n\nI ran it.\n\n**F2. Title.** Text.\n\n"
                "This was pass 3 of 3. The decision on F2 now goes to the owner.", ["F1", "F2"]),
            "no bold": ("Blocking findings:\n- F1: `a.py:4` breaks it.\n- F2 `b.py:9` \u2014 breaks it.", ["F1", "F2"]),
            "plain paragraphs": ("Blocking findings:\nF1. Title. Text.\n\nF2: `b.py:9`. Text.", ["F1", "F2"]),
            "an open finding that isn't new": ("Blocking findings:\n1. **F2 remains open, narrower variant.** Text.", ["F2"]),
            "a title that starts with a number": ("Blocking findings:\n- **F1. 22-letter values pass.** Text.", ["F1"]),
            "evidence nested under a finding": (
                "Blocking findings:\n- **F1. Title.** Text.\n  - Bash allowed it.\n  ```yaml\n  - x: y\n  ```\n"
                "  It passed on two shells.\n- **F2. Title.** Text.", ["F1", "F2"]),
            "the next section straight after, with no blank line": (
                "Blocking findings:\n- **F1. Title.** Text.\n- **F2. Title.** Text.\nNon-blocking suggestions: none", ["F1", "F2"]),
        })

    def test_checked_may_come_after_the_findings(self):
        body = ("Blocking findings:\n- **F1. Title.** Text.\n\n**Checked**\n- F3 is resolved.\n\n"
                "**Non-blocking suggestions**\n1. F4 could be shorter.\n")
        self.assertEqual(merge_script.open_findings(body), ["F1"])

    def test_the_reviewer_skills_own_examples_give_their_ids(self):
        skill = (ROOT / "skills" / "reviewer" / "SKILL.md").read_text(encoding="utf-8")
        line, = [line for line in skill.splitlines() if line.startswith("Blocking findings: ")]
        examples = [part for part in line.split('"') if part.startswith("- ")]
        self.assertEqual(len(examples), 2, line)
        self.check({"the examples": ("Blocking findings:\n" + "\n".join(e + " Text." for e in examples), ["F1", "F2"])})

    def test_a_section_that_might_hold_more_gives_no_ids(self):
        self.check({
            "none": ("Blocking findings: none", []),
            "no IDs at all": ("Blocking findings:\n1. **Title.** Text.\n2. **Title.** Text.", []),
            "one entry without an ID": ("Blocking findings:\n- **F1. Title.** Text.\n- **Title.** Text.", []),
            "an ID that isn't first": ("Blocking findings:\n- **F1. Title.** Text.\n- **Still open: F2.** Text.", []),
            "a finding on the heading's line": ("Blocking findings: F1. Title. Text.", []),
            "a prose list on the heading's line": ("Blocking findings: F1, F2 and F3 remain open.", []),
            "a finding nested under another": ("Blocking findings:\n- **F1. Title.** Text.\n  - **F2. Title.** Text.", []),
            "groups": ("Blocking findings:\n- Installer:\n  - **F1. Title.** Text.\n- **F2. Title.** Text.", []),
            "a table": ("### Blocking findings\n| ID | Finding |\n| --- | --- |\n| **F1** | Text |", []),
            "a section for each repository": (
                "**Blocking findings** \u2014 widgets\n- **F1. Title.**\n\n**Blocking findings** \u2014 gadgets\n- **F2. Title.**",
                []),
        })

    def test_an_id_with_no_entry_of_its_own_gives_no_ids(self):
        # Whatever words or marks join them, F7 may be open too (PR #95, F1 in passes 1 and 2).
        entries = {
            "and": "**F4 and F7. Title.** Text.",
            "a comma": "**F4, F7. Title.** Text.",
            "a code span": "F4 and `F7` remain open. Text.",
            "bold of its own": "**F4** and **F7**: Text.",
            "words between": "**F4, along with the related F7.** Text.",
            "the title": "**F4. F7 too.** Text.",
            "a second finding in the item": "**F4. Title.** Text. **F7. Title.** Text.",
            "evidence": "**F4. Title.** Text. F7 also remains open.",
            "a variant of it": "F4 and the narrower variant of F7. Both fail.",
            "a variant of it, in brackets": "F4 (and the narrower variant of F7). Both fail.",
            "a wrapped label": "F4\n  and F7. Both fail.",
            "a wrapped label, not indented": "F4\nand F7. Both fail.",
            "a hyphen": "**F4-F7. All four remain open.**",
            "an en dash": "**F4\u2013F7. All four remain open.**",
            "an em dash": "**F4\u2014F7. All four remain open.**",
            "a wrapped range": "F4 to\n  F7. All four remain open.",
            "no letter": "**F4, 5 and 7. Title.** Text.",
            "no letter, as a range": "**F4-7. Title.** Text.",
            "no letter, wrapped": "F4 and\n  7. Both fail.",
            "a space in the ID": "F4 and F 7. Both fail.",
            "a lower-case ID": "F4 and f7. Both fail.",
            "the word finding": "F4 and finding 7. Both fail.",
            "code": "**F4. Title.** Text.\n  ```\n  F7: still open\n  ```",
        }
        self.check({case: (f"Blocking findings:\n- **F2. Title.** Text.\n- {entry}", []) for case, entry in entries.items()})
        self.check({
            "an unnamed one within a range": (
                "Blocking findings:\n- **F4\u2014F7. All four remain open.**\n- **F7. Title.** Text.", []),
            "a range the other way round": (
                "Blocking findings:\n- **F7. Title.** Text.\n- **F4. Title.** Text, as in F7 to F4.", []),
            "a range with an ellipsis": (
                "Blocking findings:\n- **F4. Title.** Text, like F4, \u2026, F7.\n- **F7. Title.** Text.", []),
            "a paragraph before the entries": (
                "Blocking findings:\nF2 also remains open, as pass 1 described.\n- **F1. Title.** Text.", []),
        })

    def test_a_line_that_could_be_read_two_ways_gives_no_ids(self):
        one, two = "Blocking findings:\n- **F2. Title.** Text.\n", "- **F4. Read fails.** Text."
        self.check({
            "an entry indented a little": (one + " - **Still open: F4. Read fails.** Text.", []),
            "an entry without an ID, indented a little": (one + " - **Read fails.** Text.", []),
            "a nested item that names another ID": (one + "  - **Still open: F4. Read fails.** Text.", []),
            # Pass 1, F3: a wrapped line can start with an ID that isn't open.
            "an ID that starts a wrapped line": (
                "Blocking findings:\n- **F2. Title.** It differs from the already fixed\nF1. More text.", []),
            "a bold ID that starts a wrapped line": (
                "Blocking findings:\n- **F2. Title.** It differs from the already fixed\n**F1.** More text.", []),
            "a wrapped line that looks like a bullet": (
                "Blocking findings:\n1. **F2. Title.** It differs from\n- F1, which is fixed.", []),
            "a wrapped line that looks numbered": (
                "Blocking findings:\n1. **F2. Title.** It breaks criterion\n2. F1 is fixed.\n2. **F4. Title.** Text.", []),
            "a paragraph wrapped before an ID": ("Blocking findings:\n\n**F2. Title.** It differs from\nF1. More text.", []),
            "findings on lines of their own": ("Blocking findings:\nF1. Title. Text.\nF2. Title. Text.", []),
            "a paragraph after the entries": (one + "\nThe read fails too.\n\n" + two, []),
            "a bullet that isn't Markdown's": (one + "\n\u2022 Title. Text.", []),
            "a second list": ("Blocking findings:\n\n**F1. Title.** Text.\n\n- **F2. Title.** Text.", []),
            "a bold paragraph without an ID": ("Blocking findings:\n\n**F1. Title.** Text.\n\n**Title.** Text.", []),
            "a title of its own": ("Blocking findings:\n\n**F1. Title.** Text.\n\nSuggestions:\n\n**F2. Rename it.** Text.", []),
            "a title of its own, without a colon": (
                "Blocking findings:\n\n**F1. Title.** Text.\n\nSuggestions\n\n**F2. Rename it.** Text.", []),
            "an entry that says it's closed": (one + "- F1 is now resolved.", []),
            "an entry whose title says it's closed": (one + "- **F1. Fixed.** Text.", []),
            "an item with the wrong number": ("Blocking findings:\n0. **F2. Title.** Text.\n5. **F4. Title.** Text.", []),
            "a paragraph that starts with an ID in prose": (
                "Blocking findings:\n\n**F1. Title.** Text.\n\nF2 differs from it.", []),
            "a list under a name of its own": (one + "\n**Closed so far**\n- **F4. Title.** Text.", []),
            "a code block that never ends": (one + "```\n" + two, []),
        })

    def test_the_findings_end_only_at_a_section_that_is_sure_to_be_one(self):
        # Pass 1's F2 and pass 2's: a note between findings hid one, and a suggestion counted as one.
        one, two = "Blocking findings:\n- **F2. Title.** Text.\n", "- **F4. Read fails.** Text."
        for name in ("Host", "Tier", "Request", "Summary", "Verdict", "Reviewed", "Checked", "Outside the supported setup",
                     "Checks still needed", "New issues for the owner"):
            for indent in ("", " ", "  "):
                for gap in ("", "\n"):
                    for note in (": Windows only.", " hooks stop running.", ":"):
                        self.check({f"{indent!r} {gap!r} {name}{note}": (f"{one}{gap}{indent}{name}{note}\n{gap}{two}", [])})
        rename = "\n\n1. F5. Rename the helper."
        for title in (" Non-blocking suggestions:", "  Non-blocking suggestions:", "  __Non-blocking suggestions__:",
                      "> Non-blocking suggestions:", "- Non-blocking suggestions:", "Nonblocking suggestions (optional):",
                      "Suggestions:", "## Suggestions", "Non-blocking suggestions:\n\nNon-blocking suggestions:"):
            self.check({title: (f"{one}\n{title}{rename}", [])})
        for title in ("Non-blocking suggestions:", "__Non-blocking suggestions__:", "**Non-blocking suggestions:**",
                      "### Non-blocking suggestions", "nonblocking suggestions"):
            with self.subTest(title=title):
                self.assertEqual(merge_script.open_findings(f"{one}\n{title}{rename}"), ["F2"])
        for title in ("Checked: Windows only.", "Checked.", "Non-blocking suggestions: see F2."):  # its only one
            with self.subTest(title=title):
                self.assertEqual(merge_script.open_findings(f"{one}\n{title}\n\n{two}"), [])
        self.assertEqual(merge_script.open_findings(one), [])  # cut short, or its next section has another name

    def test_a_long_run_of_dots_doesnt_stall_it(self):
        begun = time.monotonic()
        self.check({"dots": ("Blocking findings:\n- **F1. Title.** See F1" + "." * 5000 + " and more.", ["F1"])})
        self.assertLess(time.monotonic() - begun, 5)


class CheckTests(MergeTestCase):
    def ci(self, *attempts, **kw) -> None:
        self.s.state["runs"]["acme/widgets"] = []
        self.s.run_ci("acme/widgets", HEAD, list(attempts), **kw)

    def test_a_required_check_that_didnt_succeed_is_refused(self):
        cases = {
            "skipped": [("ci-result", "completed", "skipped")],
            "neutral": [("ci-result", "completed", "neutral")],
            "pending": [("ci-result", "queued", None)],
            "cancelled": [("ci-result", "completed", "cancelled")],
            "failed": [("ci-result", "completed", "failure")],
            "missing": [("linux", *OK)],
        }
        for case, jobs in cases.items():
            with self.subTest(case=case):
                self.ci(jobs)
                out = self.s.merge()
                self.assertRefused(out, "didn't run" if case == "missing" else f"`ci-result` is ")
                if case == "pending":
                    self.assertIn("gh pr checks 7 --repo acme/widgets --watch", out.stdout.splitlines()[-1])

    def test_a_green_check_on_an_older_commit_only_is_refused(self):
        self.s.state["runs"]["acme/widgets"] = []
        self.s.run_ci("acme/widgets", OLD, [[("ci-result", *OK)]])
        self.assertRefused(self.s.merge(), "`ci-result` didn't run in the latest pull-request run")

    def test_a_green_rerun_after_a_failed_attempt_merges(self):
        self.ci([("ci-result", "completed", "failure")], [("ci-result", *OK)])
        self.assertMerged(self.s.merge())

    def test_a_failed_rerun_after_a_green_attempt_is_refused(self):
        self.ci([("ci-result", *OK)], [("ci-result", "completed", "failure")])
        self.assertRefused(self.s.merge(), "`ci-result` is failure in CI run 9000, attempt 2")

    def test_a_later_run_cancelled_before_the_check_started_hides_the_earlier_green_run(self):
        self.ci([("ci-result", *OK)], run_id=9000, created="2026-12-02T09:00:00Z")
        self.s.run_ci("acme/widgets", HEAD, [[("linux", "completed", "cancelled")]], run_id=9001,
                      created="2026-12-02T09:30:00Z")
        self.assertRefused(self.s.merge(), "`ci-result` didn't run in the latest pull-request run")

    def test_a_run_from_another_event_or_workflow_doesnt_count(self):
        self.ci([("ci-result", "completed", "failure")], event="push")
        self.assertRefused(self.s.merge(), "didn't run")
        self.s.run_ci("acme/widgets", HEAD, [[("ci-result", *OK)]], workflow_id=2, created="2026-12-02T08:00:00Z")
        self.assertMerged(self.s.merge())

    def test_two_named_checks_need_both(self):
        self.s.agents("acme/widgets", "main", "- **Required checks:** `ci-result`, `PostgreSQL 18 tests`\n")
        out = self.s.merge()
        self.assertRefused(out, "`PostgreSQL 18 tests` didn't run")
        self.ci([("ci-result", *OK), ("PostgreSQL 18 tests", *OK)])
        self.assertMerged(self.s.merge())

    def test_an_explicit_none_warns_and_merges(self):
        self.s.agents("acme/widgets", "main", "- **Required checks:** none <!-- the first issue sets up CI -->\n")
        self.s.state["runs"]["acme/widgets"] = []
        out = self.s.merge()
        self.assertMerged(out)
        self.assertIn("warning: AGENTS.md on main says `Required checks: none`", out.stdout)

    def test_each_documented_spelling_of_the_line_is_read(self):
        for text in ("Required checks: `ci-result`\n", "- **Required checks:** `ci-result`\n",
                     "**Required checks**: `ci-result`\n", "__Required checks:__ `ci-result` <!-- the summary job -->\n",
                     "* Required checks: `lint`, `ci-result` and `lint`\n"):
            with self.subTest(text=text):
                self.s.agents("acme/widgets", "main", text)
                self.ci([("lint", *OK), ("ci-result", *OK)])
                out = self.s.merge("--checks-only", contract=None)
                self.assertEqual(out.returncode, 0, out.stdout)
                self.assertIn("`ci-result` succeeded", out.stdout)

    def test_a_line_it_cant_read_exits_3(self):
        for text in ("Required checks: ci-result\n", "Required checks: `ci-result`, then deploy\n",
                     "Required checks: `ci-result`\nRequired checks: none\n", "Required checks:\n",
                     "Required checks: `none\n", "Required checks: none`\n", "Required checks: `ci-result\n",
                     "Required checks: none*\n", "- **Required checks:* none\n", "Required checks: `ci-result`*\n",
                     "**Required checks** none\n"):
            with self.subTest(text=text):
                self.s.agents("acme/widgets", "main", text)
                out = self.s.merge()
                self.assertEqual(out.returncode, 3, out.stdout)
                self.assertTrue(out.stdout.splitlines()[-2].startswith("unknown: "), out.stdout)
                self.assertEqual(self.s.merges(), [])

    def test_with_no_line_every_check_on_the_head_must_pass(self):
        self.s.agents("acme/widgets", "main", "# Verification\n\nRun the tests.\n")
        self.ci([("linux", *OK), ("windows", "completed", "skipped"), ("ci-result", *OK)])
        self.s.state["check_runs"][f"acme/widgets@{HEAD}"] = [
            {"name": "linux", "status": "completed", "conclusion": "failure", "app": {"slug": "github-actions"}},
            {"name": "deploy preview", "status": "completed", "conclusion": "success", "app": {"slug": "previewer"}}]
        self.s.state["statuses"][f"acme/widgets@{HEAD}"] = [{"context": "license", "state": "success"}]
        self.assertMerged(self.s.merge())

    def test_with_no_line_a_failing_check_is_refused(self):
        self.s.agents("acme/widgets", "main", "# Verification\n\nRun the tests.\n")
        cases = {
            "a job": ("jobs", [("linux", *OK), ("lint", "completed", "failure")]),
            "another app": ("check_runs", {"name": "deploy preview", "status": "completed", "conclusion": "failure",
                                           "app": {"slug": "previewer"}}),
            "a status": ("statuses", {"context": "license", "state": "pending"}),
        }
        for case, (where, item) in cases.items():
            with self.subTest(case=case):
                self.ci([("linux", *OK)])
                self.s.state["check_runs"] = {}
                self.s.state["statuses"] = {}
                if where == "jobs":
                    self.ci(item)
                else:
                    self.s.state[where][f"acme/widgets@{HEAD}"] = [item]
                self.assertRefused(self.s.merge(), " is ")

    def test_with_no_line_an_unfinished_or_cancelled_run_is_refused_even_if_its_jobs_passed(self):
        # Pass 1's F1: a run lists a job only once the jobs it waits for have finished.
        self.s.agents("acme/widgets", "main", "# Verification\n\nRun the tests.\n")
        for status, conclusion, reason in (("in_progress", None, "the CI run is pending (in_progress)"),
                                           ("completed", "cancelled", "the CI run is cancelled")):
            with self.subTest(status=status):
                self.ci([("changes", *OK), ("linux", *OK)], status=status, conclusion=conclusion)
                self.assertRefused(self.s.merge(), reason)

    def test_with_no_line_and_no_checks_it_refuses(self):
        self.s.agents("acme/widgets", "main", "# Verification\n\nRun the tests.\n")
        self.s.state["runs"]["acme/widgets"] = []
        out = self.s.merge()
        self.assertRefused(out, "this project names no required checks and none ran")
        self.assertEqual(out.stdout.splitlines()[-1],
                         "next: add a `Required checks:` line, which the owner can merge by hand")

    def test_the_base_branchs_line_applies_when_the_pull_request_edits_it(self):
        self.s.agents("acme/widgets", HEAD, "Required checks: none\n")
        self.s.agents("acme/widgets", "feat/7-change", "Required checks: none\n")
        self.ci([("ci-result", "completed", "failure")])
        self.assertRefused(self.s.merge(), "`ci-result` is failure")
        reads = [c for c in self.s.state["log"] if any("/contents/AGENTS.md" in a for a in c)]
        self.assertEqual([[a for a in c if "contents" in a] for c in reads], [["repos/acme/widgets/contents/AGENTS.md?ref=main"]])

    def test_an_unavailable_checks_api_exits_3(self):
        self.s.state["fail"]["checks"] = True
        out = self.s.merge()
        self.assertEqual(out.returncode, 3, out.stdout)
        self.assertIn("couldn't read the workflow runs: HTTP 503", out.stdout)
        self.assertEqual(self.s.merges(), [])

    def test_checks_only_on_a_green_a_red_and_a_pending_candidate(self):
        cases = {"green": (OK, 0), "red": (("completed", "failure"), 1), "pending": (("in_progress", None), 1)}
        for case, (job, code) in cases.items():
            with self.subTest(case=case):
                self.ci([("ci-result", *job)])
                self.s.state["reviews"][PR] = []  # no verdict needed: only the checks are read
                out = self.s.merge("--checks-only", contract=None)
                self.assertEqual(out.returncode, code, out.stdout + out.stderr)
                self.assertEqual(self.s.merges(), [])
                self.assertFalse(any(c[:1] == ["api"] and any("reviews" in a for a in c) for c in self.s.state["log"]))
        self.assertIn("next: wait for the checks to finish", out.stdout)


class TwoPullRequestTests(MergeTestCase):
    """One change in two repos, one review request and one verdict, as with PR #53 and project-template PR #4."""

    def setUp(self) -> None:
        super().setUp()
        self.other, self.other_head = "acme/template#4", sha("template head")
        self.s.add_pr(self.other, self.other_head)
        self.s.agents("acme/template", "main", "- **Required checks:** none\n")
        self.s.state["comments"][PR] = []
        self.s.state["reviews"][PR] = []
        lines = ("- Change: two pull requests.\n"
                 f"  - https://github.com/acme/widgets/pull/7 (branch `feat/5-x`). Base: `{BASE}`   Candidate: `{HEAD}`\n"
                 f"  - https://github.com/acme/template/pull/4 (branch `feat/5-x`). Base: `{BASE}`   "
                 f"Candidate: `{self.other_head}`, unchanged since pass 1.\n"
                 "- Base / Candidate: as above, per pull request.\n"
                 f"- Previous candidate: widgets `{OLD}`\n")
        self.s.request_url = self.s.request(lines=lines)
        self.s.comment(self.other, f"Review request for this pull request and {PR}: {self.s.request_url}",
                       "2026-12-02T10:00:01Z")
        reviewed = [(PR, HEAD), (self.other, self.other_head)]
        self.s.verdict(on=PR, reviewed=reviewed, commit=HEAD)
        self.s.verdict(on=self.other, reviewed=reviewed, commit=self.other_head)

    def test_each_pull_request_is_checked_against_its_own_reviewed_line_and_repo(self):
        out = self.s.merge(pr=self.other)
        self.assertMerged(out)
        self.assertIn("warning: AGENTS.md on main says `Required checks: none`", out.stdout)
        self.assertEqual(self.s.merges()[0][3:5], ["--repo", "acme/template"])
        self.assertIn(self.other_head, self.s.merges()[0])
        self.assertMerged(self.s.merge(pr=PR))
        self.assertEqual(self.s.merges()[0][3:5], ["--repo", "acme/widgets"])
        self.assertIn(HEAD, self.s.merges()[0])

    def test_a_moved_head_on_one_pull_request_refuses_only_that_one(self):
        self.s.state["prs"][self.other]["head"] = OLD
        self.assertRefused(self.s.merge(pr=self.other), f"reviewed {self.other_head}, but the head is {OLD}")
        self.assertMerged(self.s.merge(pr=PR))

    def test_a_request_without_this_pull_requests_candidate_is_refused(self):
        self.s.state["comments"][PR][0]["body"] = self.s.state["comments"][PR][0]["body"].replace(
            "https://github.com/acme/template/pull/4", "the template change")
        self.assertRefused(self.s.merge(pr=self.other), "doesn't name one full candidate commit for acme/template#4")


def changed(path: str, status: str = "modified", previous: str | None = None) -> dict:
    """One entry of a pull request's file listing, as GitHub's pulls/<N>/files sends it."""
    return {"filename": path, "status": status, **({"previous_filename": previous} if previous else {})}


# 84 characters, with "fixes" across the 69th, where GitHub's GraphQL API cuts a long subject line.
LONG_SUBJECT = "Make the page heading bigger so it matches the logo's new size and fixes #5 for good"
QUICK_AGENTS = ("# Project specifics\n\n- **Required checks:** `ci-result`\n"
                "- **Quick paths:** `src/styles/**`, `public/images/*.png` <!-- cosmetic only -->\n")


class QuickTests(MergeTestCase):
    """Quick mode: a labelled pull request with no issue and no verdict, judged by the base branch's quick paths.

    The defaults merge: the `quick` label, one stylesheet changed inside the quick
    paths, no issue closed, `ci-result` green on the head, and that head shown.
    """

    def setUp(self) -> None:
        super().setUp()
        self.s.state["reviews"][PR] = []
        self.s.state["comments"][PR] = []
        self.s.agents("acme/widgets", "main", QUICK_AGENTS)
        self.s.state["prs"][PR].update(
            labels=["quick"], title="Make the heading bigger", files=[changed("src/styles/heading.css")],
            commits=[{"sha": HEAD, "message": "Make the heading bigger"}])

    def quick(self, *args: str, shown: str = HEAD, **kw) -> subprocess.CompletedProcess:
        return self.s.merge("--quick", "--shown", shown, *args, contract=None, **kw)

    def files(self, *files: dict) -> None:
        self.s.state["prs"][PR]["files"] = list(files)

    def test_a_change_inside_the_quick_paths_with_its_check_green_merges(self):
        self.files(changed("src/styles/heading.css"), changed("src/styles/themes/dark.css", "added"),
                   changed("public/images/logo.png", "removed"),
                   changed("src/styles/title.css", "renamed", previous="src/styles/heading-old.css"))
        out = self.quick(own_process=True)
        self.assertMerged(out)
        merge, = self.s.merges()
        self.assertEqual(merge, ["pr", "merge", "7", "--repo", "acme/widgets", "--squash", "--match-head-commit", HEAD])
        self.assertIn("quick paths: `src/styles/**`, `public/images/*.png`", out.stdout)
        self.assertIn("file: renamed src/styles/heading-old.css -> src/styles/title.css", out.stdout)
        self.assertIn("`ci-result` succeeded", out.stdout)
        # No verdict, review request or issue is read.
        self.assertFalse(any(any("/reviews" in a or "/comments" in a or "/issues/" in a for a in c)
                             for c in self.s.state["log"]), self.s.state["log"])

    def test_a_path_outside_the_quick_paths_is_refused_whether_changed_added_or_deleted(self):
        cases = {
            "modified": "it changes src/app/state.js, which isn't in the quick paths",
            "added": "it adds src/app/state.js, which isn't in the quick paths",
            "removed": "it deletes src/app/state.js, which isn't in the quick paths",
        }
        for status, reason in cases.items():
            with self.subTest(status=status):
                self.files(changed("src/styles/heading.css"), changed("src/app/state.js", status))
                out = self.quick()
                self.assertRefused(out, reason)
                self.assertIn("leave the quick lane", out.stdout.splitlines()[-1])

    def test_a_pattern_matches_the_whole_path_and_star_stays_in_one_folder(self):
        for path in ("public/images/icons/logo.png", "src/stylesheet.css", "src/styles", "public/images/logo.svg",
                     "lib/src/styles/a.css"):
            with self.subTest(path=path):
                self.files(changed(path))
                self.assertRefused(self.quick(), f"it changes {path}, which isn't in the quick paths")

    def test_a_rename_with_either_side_outside_the_quick_paths_is_refused(self):
        cases = (("src/styles/state.css", "src/app/state.js"), ("src/app/heading.css", "src/styles/heading.css"))
        for new, old in cases:
            with self.subTest(old=old, new=new):
                self.files(changed(new, "renamed", previous=old))
                outside = new if new.startswith("src/app/") else old
                self.assertRefused(self.quick(), f"it renames {old} to {new}, and {outside} isn't in the quick paths")

    def test_agents_md_or_github_is_refused_even_when_the_quick_paths_include_them(self):
        self.s.agents("acme/widgets", "main", "Required checks: `ci-result`\n"
                                              "Quick paths: `**`, `AGENTS.md`, `.github/**`, `docs/**`\n")
        cases = {
            "AGENTS.md": "it changes AGENTS.md, and a quick change never touches an AGENTS.md",
            "docs/agents.md": "it changes docs/agents.md, and a quick change never touches an AGENTS.md",
            ".github/workflows/ci.yml": "it changes .github/workflows/ci.yml, and a quick change never touches "
                                        "anything under .github/",
        }
        for path, reason in cases.items():
            with self.subTest(path=path):
                self.files(changed("src/styles/heading.css"), changed(path))
                self.assertRefused(self.quick(), reason)
        with self.subTest(path="a rename out of .github/"):
            self.files(changed("docs/ci.yml", "renamed", previous=".github/workflows/ci.yml"))
            self.assertRefused(self.quick(), "it renames .github/workflows/ci.yml to docs/ci.yml, and a quick "
                                             "change never touches anything under .github/")

    def test_a_pull_request_that_widens_the_quick_paths_in_its_own_agents_md_is_judged_by_the_base_branchs_line(self):
        widened = QUICK_AGENTS.replace("`src/styles/**`", "`src/**`")
        self.s.agents("acme/widgets", HEAD, widened)
        self.s.agents("acme/widgets", "quick/bigger-heading", widened)
        self.files(changed("AGENTS.md"), changed("src/app/state.js"))
        out = self.quick()
        # Both problems are named: the base branch's `src/styles/**` doesn't cover src/app/state.js.
        self.assertRefused(out, "it changes AGENTS.md, and a quick change never touches an AGENTS.md; "
                                "it changes src/app/state.js, which isn't in the quick paths")
        reads = [a for c in self.s.state["log"] for a in c if "/contents/AGENTS.md" in a]
        self.assertEqual(reads, ["repos/acme/widgets/contents/AGENTS.md?ref=main"])

    def test_a_quick_paths_line_it_cant_read_is_refused(self):
        cases = {
            "Quick paths: src/styles/**": "it names no pattern in backticks",
            "Quick paths:": "it names no pattern in backticks",
            "Quick paths: ``": "a pattern is empty",
            "- **Quick paths:** `src/styles/**`, then docs": "it has text outside the backticks",
            "Quick paths: `/src/styles/**`": "`/src/styles/**` starts with /",
            "Quick paths: `src\\styles\\**`": "uses \\",
            "Quick paths: `src/styles/`": "`src/styles/` has an empty folder name",
            "Quick paths: `src//styles/*`": "has an empty folder name",
            "Quick paths: `src/../app/**`": "`src/../app/**` uses . or ..",
            "Quick paths: `src/**.css`": "uses ** inside a name",
            "Quick paths: `src/[ab]/*.css`": "uses [, ], {, } or !",
            "Quick paths: `src/{a,b}/*.css`": "uses [, ], {, } or !",
            "Quick paths: ` src/styles/**`": "has a space at either end",
            "**Quick paths** `src/styles/**`": "its label isn't written as `Quick paths:`",
            "Quick paths: `src/styles/**`\nQuick paths: none": "has 2 `Quick paths:` lines; it needs exactly one",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                self.s.agents("acme/widgets", "main", f"Required checks: `ci-result`\n{line}\n")
                out = self.quick()
                self.assertRefused(out, reason)
                self.assertIn("Quick paths:", out.stdout.splitlines()[-2])

    def test_no_quick_paths_turns_the_lane_off(self):
        cases = {
            "Required checks: `ci-result`\nQuick paths: none\n": "says `Quick paths: none`, so the quick lane is off",
            "- **Required checks:** `ci-result`\n- **Quick paths:** `none` <!-- off -->\n": "says `Quick paths: none`",
            "Required checks: `ci-result`\n": "has no `Quick paths:` line, so the quick lane is off",
        }
        for text, reason in cases.items():
            with self.subTest(text=text):
                self.s.agents("acme/widgets", "main", text)
                self.assertRefused(self.quick(), reason)
        with self.subTest(text="no AGENTS.md"):
            del self.s.state["files"]["acme/widgets@main:AGENTS.md"]
            self.assertRefused(self.quick(), "has no `Quick paths:` line, so the quick lane is off")

    def test_a_pull_request_that_closes_an_issue_is_refused(self):
        self.s.state["prs"][PR]["closes"] = [ISSUE_URL]
        out = self.quick()
        self.assertRefused(out, f"acme/widgets#7 closes {ISSUE_URL}, and a quick change closes no issue")
        self.assertIn("leave the quick lane", out.stdout.splitlines()[-1])

    def test_a_closing_keyword_in_the_title_or_a_commit_message_is_refused(self):
        # GitHub's own list of the issues a pull request closes may leave out a keyword in the title or a commit
        # message, but a squash merge puts both on main, where the keyword closes the issue it names.
        cases = {
            "title": ("title", "Make the heading bigger, fixes acme/widgets#5",
                      "the title says \"fixes acme/widgets#5\""),
            "subject": ("message", "Closes #5", f"commit {HEAD[:7]}'s message says \"Closes #5\""),
            "body": ("message", "Make the heading bigger\n\nResolved: https://github.com/acme/widgets/issues/5",
                     "says \"Resolved: https://github.com/acme/widgets/issues/5\""),
            # Pass 1's F1: GitHub's GraphQL cuts this 84-character subject after "fi", so only the whole
            # message, from the REST API, shows the keyword.
            "long subject": ("message", LONG_SUBJECT, "message says \"fixes #5\""),
        }
        for case, (where, text, reason) in cases.items():
            with self.subTest(case=case):
                self.setUp()
                pr = self.s.state["prs"][PR]
                if where == "title":
                    pr["title"] = text
                else:
                    pr["commits"][0][where] = text
                self.assertRefused(self.quick(), reason)
        with self.subTest(case="a number that isn't an issue reference"):
            self.setUp()
            self.s.state["prs"][PR]["title"] = "Fix the heading's #3 spacing token, close to the logo"
            self.assertMerged(self.quick())

    def test_the_fake_cuts_a_long_subject_where_github_does(self):
        # A control for the long-subject case above: through `gh pr view --json commits`, the keyword is split.
        message = LONG_SUBJECT
        self.assertGreater(len(message), 72)
        self.s.state["prs"][PR]["commits"] = [{"sha": HEAD, "message": message}]
        view, = self.s.gh("pr", "view", "7", "--repo", "acme/widgets", "--json", "commits")
        commit, = view["commits"]
        self.assertEqual(commit["messageHeadline"], message[:69] + "…")
        self.assertTrue(commit["messageBody"].startswith("…" + message[69:]))
        joined = f"{commit['messageHeadline']}\n{commit['messageBody']}"
        self.assertIsNone(merge_script.CLOSING.search(joined))
        self.assertIsNotNone(merge_script.CLOSING.search(message))

    def test_more_commits_than_github_lists_is_refused(self):
        # GitHub lists at most 250 of a pull request's commits; a keyword in one it left out couldn't be read.
        self.s.state["prs"][PR]["commits"] = [{"sha": sha(f"c{i}"), "message": f"Step {i}"} for i in range(251)]
        self.assertRefused(self.quick(), "GitHub listed 250 of the 251 commits in acme/widgets#7")

    def test_a_pull_request_without_the_quick_label_is_refused(self):
        self.s.state["prs"][PR]["labels"] = ["design"]
        self.assertRefused(self.quick(), "acme/widgets#7 isn't labelled `quick`")
        self.s.state["prs"][PR]["labels"] = ["Quick"]
        self.assertMerged(self.quick())

    def test_a_project_with_no_required_check_is_refused(self):
        cases = {
            "- **Required checks:** none\n": "AGENTS.md on acme/widgets's main branch says `Required checks: none`",
            "# Verification\n": "AGENTS.md on acme/widgets's main branch has no `Required checks:` line",
        }
        for text, reason in cases.items():
            with self.subTest(text=text):
                self.s.agents("acme/widgets", "main", text + "Quick paths: `src/styles/**`\n")
                out = self.quick()
                self.assertRefused(out, reason)
                self.assertIn("so the quick lane is off", out.stdout.splitlines()[-2])

    def test_a_required_check_that_didnt_succeed_is_refused(self):
        self.s.state["runs"]["acme/widgets"] = []
        self.s.run_ci("acme/widgets", HEAD, [[("ci-result", "in_progress", None)]])
        out = self.quick()
        self.assertRefused(out, "`ci-result` is pending (in_progress)")
        self.assertIn("gh pr checks 7 --repo acme/widgets --watch", out.stdout.splitlines()[-1])

    def test_a_head_that_isnt_the_shown_commit_is_refused(self):
        out = self.quick(shown=OLD)
        self.assertRefused(out, f"the head is {HEAD}, but the owner was shown {OLD}")
        self.assertIn("show the owner the head", out.stdout.splitlines()[-1])
        self.assertMerged(self.quick(shown=HEAD.upper()))

    def test_a_listing_shorter_than_the_changed_file_count_is_refused(self):
        # GitHub lists at most 3,000 files; anything it leaves out can't be checked.
        self.s.state["prs"][PR]["changed_files"] = 3001
        self.assertRefused(self.quick(), "GitHub listed 1 of the 3001 files acme/widgets#7 changes")

    def test_dry_run_merges_nothing_and_a_merged_pull_request_reports_its_merge(self):
        out = self.quick("--dry-run")
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(out.stdout.splitlines()[-1], f"dry run: would merge {HEAD}")
        self.assertEqual(self.s.merges(), [])
        merged = sha("merge")
        self.s.add_pr(PR, HEAD, state="MERGED", merge_commit=merged)
        out = self.quick(shown=OLD)
        self.assertEqual(out.returncode, 0, out.stdout)
        self.assertEqual(out.stdout.splitlines()[-1], f"merged {merged}")

    def test_quick_path_patterns_match_whole_paths(self):
        cases = {
            "src/styles/**": (["src/styles/a.css", "src/styles/x/y/z.css"], ["src/styles", "src/stylesheet/a.css"]),
            "public/images/*.png": (["public/images/a.png", "public/images/.png"],
                                    ["public/images/x/a.png", "public/images/a.png.js"]),
            "**/*.css": (["a.css", "x/y/a.css"], ["a.scss", "x/a.css.map"]),
            "src/**/theme.css": (["src/theme.css", "src/a/b/theme.css"], ["src/a/theme.css.bak", "theme.css"]),
            "docs/?.md": (["docs/a.md"], ["docs/ab.md", "docs//.md"]),
            "a+b (1)/*.txt": (["a+b (1)/x.txt"], ["aab (1)/x.txt"]),
        }
        for pattern, (yes, no) in cases.items():
            with self.subTest(pattern=pattern):
                regex = merge_script.quick_regex(pattern)
                self.assertEqual([p for p in yes if not regex.fullmatch(p)], [])
                self.assertEqual([p for p in no if regex.fullmatch(p)], [])


class ArgumentTests(unittest.TestCase):
    def run_merge(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(MERGE), *args], capture_output=True, text=True, encoding="utf-8",
                              env=dict(os.environ, REVIEWER_GH=str(FAKE_GH), FAKE_GH_STATE="unused"), timeout=60)

    def test_quick_mode_takes_a_full_shown_commit_and_nothing_from_the_review_path(self):
        cases = (
            (["--quick"], "--quick needs --shown"),
            (["--shown", HEAD], "--shown goes with --quick"),
            (["--quick", "--shown", HEAD[:7]], "--shown needs a full 40-character commit id"),
            (["--quick", "--shown", HEAD, "--contract", ISSUE], "--quick takes no --contract"),
            (["--quick", "--shown", HEAD, "--contract", "none"], "--quick takes no --contract"),
            (["--quick", "--shown", HEAD, "--accepted", HEAD, "--decision", "x", "--reason", "y"],
             "--quick takes no --accepted, --decision or --reason"),
            (["--quick", "--shown", HEAD, "--checks-only"], "--quick and --checks-only don't go together"),
        )
        for args, message in cases:
            with self.subTest(args=args):
                out = self.run_merge("--pr", PR, *args)
                self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
                self.assertIn(message, out.stderr)

    def test_the_contract_is_required_except_for_checks_only(self):
        out = self.run_merge("--pr", PR)
        self.assertEqual(out.returncode, 2)
        self.assertIn("--contract is required", out.stderr)

    def test_the_acceptance_flags_go_together(self):
        out = self.run_merge("--pr", PR, "--contract", ISSUE, "--accepted", HEAD)
        self.assertEqual(out.returncode, 2)
        self.assertIn("--accepted, --decision and --reason go together", out.stderr)

    def test_a_pull_request_must_name_its_repo(self):
        out = self.run_merge("--pr", "7", "--contract", ISSUE)
        self.assertEqual(out.returncode, 2)
        self.assertIn("owner/repo#7", out.stderr)


if __name__ == "__main__":
    unittest.main()
