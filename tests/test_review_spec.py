"""Tests for the implementer's review_spec.py, which checks a posted review request by the merge script's rules
and builds what the reviewer is given.

Run from the repo root:

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

They use the merge script's scenarios and its fake `gh` (tests/test_merge_script.py), so they need no network.
An earlier spec sits at --out in every test, so each refusal also shows that it can't be launched by mistake.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_merge_script as merge_tests
from test_merge_script import BASE, FAKE_GH, HEAD, HTML, ISSUE, ISSUE_URL, OLD, PR, ROOT, sha

SCRIPTS = ROOT / "skills" / "implementer" / "scripts"
REVIEW_SPEC = SCRIPTS / "review_spec.py"
# PR #96's two real requests, with the HTML GitHub rendered. The first linked two issues in its Contract field.
PR96 = json.loads((Path(__file__).resolve().parent / "fixtures" / "pr96-requests.json").read_text(encoding="utf-8"))

sys.path.insert(0, str(SCRIPTS))
review_spec = merge_tests.load("review_spec", REVIEW_SPEC)
import merge as merge_module  # noqa: E402  the copy review_spec.py imports

EARLIER = review_spec.spec_text(f"{ISSUE_URL}#issuecomment-1", "## Review request\n\nAn earlier one.\n")
OTHER, OTHER_HEAD = "acme/template#4", sha("template head")
OTHER_ISSUE = "https://github.com/acme/widgets/issues/6"


def run_spec(s: merge_tests.Scenario, *args: str, own_process: bool = False) -> subprocess.CompletedProcess:
    """Run review_spec.py once against a scenario's fake `gh`, and pick up the state the fake left."""
    s.state["log"] = []
    s.state_path.write_text(json.dumps(s.state), encoding="utf-8")
    env = {"REVIEWER_GH": str(FAKE_GH), "FAKE_GH_STATE": str(s.state_path)}
    if own_process:
        out = subprocess.run([sys.executable, str(REVIEW_SPEC), *args], capture_output=True, text=True,
                             encoding="utf-8", env=dict(os.environ, **env), timeout=120)
    else:
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["review_spec.py", *args]), \
                mock.patch.object(merge_module, "run", merge_tests.fake_run), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = review_spec.main()
            except SystemExit as e:
                code = e.code
        out = subprocess.CompletedProcess(args, code, stdout.getvalue(), stderr.getvalue())
    s.state = json.loads(s.state_path.read_text(encoding="utf-8"))
    return out


class ReviewSpecTests(unittest.TestCase):
    def setUp(self) -> None:
        self.s = merge_tests.Scenario()
        self.addCleanup(self.s.cleanup)
        self.s.state["reviews"][PR] = []  # nothing has been reviewed yet
        self.file, self.out = self.s.dir / "request.md", self.s.dir / "review-spec.md"

    def body(self, link: str) -> str:
        return next(c["body"] for items in self.s.state["comments"].values() for c in items if c["html_url"] == link)

    def spec(self, link: str | None = None, prs: tuple[str, ...] = (PR,), contract: str = ISSUE,
             text: str | None = None, **how) -> subprocess.CompletedProcess:
        """Build a spec for the request posted at `link`, from a file with its text, over an earlier spec."""
        link = link or self.s.request_url
        self.file.write_bytes((self.body(link) if text is None else text).encode("utf-8"))
        self.out.write_text(EARLIER, encoding="utf-8", newline="")
        return run_spec(self.s, *(a for pr in prs for a in ("--pr", pr)), "--contract", contract,
                        "--request", str(self.file), "--posted", link, "--out", str(self.out), **how)

    def assertReady(self, out: subprocess.CompletedProcess, link: str) -> None:
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(out.stdout.splitlines()[-1], f"wrote {self.out}")
        spec = self.out.read_bytes().decode("utf-8")
        self.assertTrue(spec.startswith(f"Run the reviewer skill on this review request, posted at {link}.\n"), spec)
        self.assertTrue(spec.endswith("\n\n" + self.body(link)), spec)
        self.assertEqual(self.s.posts(), [])

    def assertRefused(self, out: subprocess.CompletedProcess, reason: str, code: int = 1) -> None:
        self.assertEqual(out.returncode, code, out.stdout + out.stderr)
        self.assertIn(reason, out.stdout + out.stderr)
        if code != 2:  # a usage error says what's wrong with the command itself
            self.assertTrue(out.stdout.splitlines()[-1].startswith("next: "), out.stdout)
        self.assertFalse(self.out.exists(), "the earlier spec is still there to launch")
        self.assertEqual(self.s.posts(), [])

    # --- PR #96 ---

    def pr96(self, name: str) -> subprocess.CompletedProcess:
        """Build a spec for one of PR #96's real requests, for both its pull requests and issue #94."""
        prs = {"Kcruickshanks/orca-baseline#96": "ad29f192de4f662c5f4163dd0d669b27f5c64739",
               "Kcruickshanks/project-template#10": "87a990af46230c6a7cc46d94fd86521c8af56a23"}
        self.s.state["user"] = "Kcruickshanks"
        for ref, head in prs.items():
            self.s.add_pr(ref, head)
        self.s.add_issue("Kcruickshanks/orca-baseline#94", "Tier: standard, because this affects workflow in every "
                         "project.\n", author="Kcruickshanks")
        self.s.state["comments"]["Kcruickshanks/orca-baseline#96"] = list(PR96.values())
        return self.spec(PR96[name]["html_url"], tuple(prs), "Kcruickshanks/orca-baseline#94")

    def test_pr_96s_first_request_is_refused_for_its_two_contract_links(self):
        out = self.pr96("first")
        self.assertRefused(out, "links more than one issue in its Contract: field")
        self.assertIn("link any other issue in another field", out.stdout)

    def test_pr_96s_corrected_request_is_ready_for_both_pull_requests(self):
        self.assertReady(self.pr96("corrected"), PR96["corrected"]["html_url"])

    # --- requests the merge accepts ---

    def test_a_request_that_becomes_a_spec_is_one_the_merge_accepts(self):
        self.assertReady(self.spec(own_process=True), self.s.request_url)
        self.s.verdict()
        out = self.s.merge()
        self.assertEqual(out.returncode, 0, out.stdout)

    def test_another_issue_may_be_linked_outside_the_contract_field(self):
        link = self.s.comment(PR, self.body(self.s.request_url) + f"- Known gaps: {OTHER_ISSUE} stays open.\n",
                              "2026-12-02T10:00:01Z")
        self.assertReady(self.spec(link), link)

    def test_a_contract_is_read_as_github_renders_it(self):
        case = HTML["request-with-a-reference-link"]
        link = self.s.comment(PR, case["markdown"], "2026-12-02T10:00:01Z", html=case["html"])
        self.assertReady(self.spec(link), link)

    def test_a_task_with_no_issue_is_ready_at_the_standard_tier_only(self):
        contract = f"No issue. Match the example in {ISSUE_URL}."
        link = self.s.request(contract=contract)
        self.assertReady(self.spec(link, contract="none"), link)
        self.assertRefused(self.spec(link), "names the contract none, not acme/widgets#5")
        self.assertRefused(self.spec(self.s.request(contract=contract, tier="routine"), contract="none"),
                           "names the routine tier, but the current tier is standard")

    def test_a_repeat_review_is_ready_beside_the_earlier_request(self):
        self.s.state["prs"][PR]["head"] = OLD
        lines = (f"- Change: https://github.com/acme/widgets/pull/7\n- Base: {BASE}   Candidate: {OLD}\n"
                 f"- Previous candidate: {HEAD}, base {BASE}\n")
        link = self.s.request(lines=lines, at="2026-12-02T12:00:00Z")
        self.assertReady(self.spec(link), link)
        self.assertRefused(self.spec(), f"names {HEAD} as acme/widgets#7's candidate, but the head is {OLD}")

    def test_only_the_line_endings_may_differ_from_the_comment(self):
        text = self.body(self.s.request_url)
        self.assertEqual(self.spec(text=text.replace("\n", "\r\n")).returncode, 0)
        self.assertRefused(self.spec(text=text + "- Known gaps: added after posting.\n"), "isn't the text in")

    # --- a change with a companion pull request ---

    def companions(self, *lines: str, count: str = "2 pull requests.") -> str:
        self.s.add_pr(OTHER, OTHER_HEAD)
        lines = lines or (f"  - https://github.com/acme/widgets/pull/7. Base: {BASE}   Candidate: {HEAD}",
                          f"  - https://github.com/acme/template/pull/4. Base: {BASE}   Candidate: {OTHER_HEAD}")
        return self.s.request(lines=f"- Change: {count}\n" + "\n".join(lines) + "\n")

    def test_every_companion_is_checked_against_its_own_head(self):
        link = self.companions()
        self.assertReady(self.spec(link, (PR, OTHER)), link)
        self.s.state["prs"][OTHER]["head"] = OLD
        self.assertRefused(self.spec(link, (PR, OTHER)),
                           f"names {OTHER_HEAD} as acme/template#4's candidate, but the head is {OLD}")

    def test_the_request_and_the_command_must_cover_the_same_pull_requests(self):
        seven = f"  - https://github.com/acme/widgets/pull/7. Base: {BASE}   Candidate: {HEAD}"
        four = f"https://github.com/acme/template/pull/4. Base: {BASE}"
        for other, reason in (
            (f"  - {four}   Candidate: {OTHER_HEAD}", "names acme/template#4, but no --pr does"),
            (f"  - {four}   Candidate: {OTHER_HEAD[:7]}", "names acme/template#4, but no --pr does"),  # pass 1's F4
            (f"  - {four}", "names acme/template#4, but no --pr does"),
            (f"- Companion: {four}", "names acme/template#4, but no --pr does"),
            ("  - the template change", "covers 2 pull requests, but the command lists 1"),
            # Pass 2's F4: a label before the link, and a second field in lower case. Then a link GitHub shows as code.
            ("  - Companion: https://github.com/acme/template/pull/4", "names acme/template#4, but no --pr does"),
            ("- change: https://github.com/acme/template/pull/4", "names acme/template#4, but no --pr does"),
            ("  - Companion: `acme/template#4`", "names acme/template#4, but no --pr does"),
        ):
            for count in ("2 pull requests.", "two pull requests.", "Two companion PRs:"):
                if "covers" in reason and count[0] != "2":
                    continue
                with self.subTest(other=other, count=count):
                    self.assertRefused(self.spec(self.companions(seven, other, count=count)), reason)
        for count in ("two pull requests.", "Two companion PRs:", "these pull requests."):
            with self.subTest(count=count):
                self.assertRefused(self.spec(self.companions(seven, count=count)), "but the command lists 1")
        only_one = self.companions(f"  - https://github.com/acme/widgets/pull/7. Base: {BASE}   Candidate: {HEAD}")
        self.assertRefused(self.spec(only_one, (PR, OTHER)), "doesn't name one full candidate commit for acme/template#4")
        twice = self.companions(f"  - https://github.com/acme/widgets/pull/7. Base: {BASE}   Candidate: {HEAD}",
                                f"  - https://github.com/acme/widgets/pull/7. Base: {BASE}   Candidate: {OLD}")
        self.assertRefused(self.spec(twice, (PR, OTHER)), "doesn't name one full candidate commit for acme/widgets#7")

    # --- requests the merge would refuse ---

    def test_a_request_the_merge_would_refuse_is_refused(self):
        cases = (
            ({"contract": OTHER_ISSUE}, "names the contract acme/widgets#6, not acme/widgets#5"),
            ({"contract": f"{ISSUE_URL} and {OTHER_ISSUE}"}, "links more than one issue in its Contract: field"),
            ({"contract": "issue 5, from the owner"}, "links no issue in its Contract: field"),
            ({"candidate": OLD}, f"names {OLD} as acme/widgets#7's candidate, but the head is {HEAD}"),
            ({"candidate": HEAD[:7]}, "doesn't name one full candidate commit for acme/widgets#7"),
            ({"tier": "routine"}, "names the routine tier, but the current tier is standard"),
            ({"tier": "to be decided"}, "has no Tier: field"),
            ({"on": ISSUE}, "isn't on a pull request in this change"),
        )
        for change, reason in cases:
            with self.subTest(change=change):
                self.assertRefused(self.spec(self.s.request(**change)), reason)
        self.assertRefused(self.spec(contract="none"), "names the contract acme/widgets#5, not none")
        no_field = self.s.comment(PR, self.body(self.s.request_url).replace("- Contract:", "- Issue:"),
                                  "2026-12-02T10:00:01Z")
        self.assertRefused(self.spec(no_field), "has no Contract: field")

    def test_a_request_that_contradicts_itself_is_refused(self):
        # Pass 1's F3. The merge reads the first Contract and Tier, and the candidate beside the pull request's link,
        # so a second value could send the reviewer elsewhere and still merge.
        body = self.body(self.s.request_url)
        for extra, reason in (
            (f"- Contract: {OTHER_ISSUE}\n", "has another Contract: line"),
            ("- Contract: No issue.\n", "has another Contract: line"),
            ("- Tier: routine\n", "names more than one tier"),
            ("- Change: https://github.com/acme/template/pull/4\n", "names acme/template#4, but no --pr does"),
            (f"- https://github.com/acme/widgets/pull/7. Candidate: {HEAD}\n- Base: {BASE}   Candidate: {OLD}\n",
             f"names {OLD} as a candidate"),
            (f"- https://github.com/acme/widgets/pull/7. Candidate: {HEAD}, was Candidate: {OLD[:7]}\n",
             f"names {OLD[:7]} as a candidate"),
        ):
            with self.subTest(extra=extra):
                self.assertRefused(self.spec(self.s.comment(PR, body + extra, "2026-12-02T10:00:01Z")), reason)

    def test_a_commit_beside_another_pull_request_is_refused(self):
        # Pass 2's F3: a companion's head on the wrong line, beside its own pull request's or on a line of its own.
        seven = f"  - https://github.com/acme/widgets/pull/7. Base: {BASE}   Candidate: {HEAD}"
        four = f"  - https://github.com/acme/template/pull/4. Base: {BASE}   Candidate: {OTHER_HEAD}"
        for lines in ((f"{seven}   Candidate: {OTHER_HEAD}", four), (seven, f"    Candidate: {OTHER_HEAD}", four),
                      (seven, f"    candidate: {OTHER_HEAD}", four)):
            with self.subTest(lines=lines):
                self.assertRefused(self.spec(self.companions(*lines), (PR, OTHER)), f"names {OTHER_HEAD} as a candidate")

    def test_the_wording_of_earlier_requests_is_accepted(self):
        # PR #53's companion request, as the merge tests keep it, and phrases other requests here have used.
        pair = merge_tests.TwoPullRequestTests("setUp")
        pair.setUp()
        self.addCleanup(pair.doCleanups)
        self.s, link = pair.s, pair.s.request_url
        self.file, self.out = self.s.dir / "request.md", self.s.dir / "review-spec.md"
        self.assertReady(self.spec(link, (PR, OTHER)), link)
        said = (f"- Known gaps: on GitHub at the candidate: 185 tests pass. Candidate: {HEAD[:7]}, as above. The other is "
                "https://github.com/acme/template/pull/9.\n")
        link = self.s.comment(PR, self.body(self.s.request()) + said, "2026-12-02T10:00:02Z")
        self.assertReady(self.spec(link), link)

    def test_repeating_the_same_values_is_not_a_contradiction(self):
        # With no issue, the Contract field carries a Tier: line of its own beside the request's.
        link = self.s.request(contract="No issue. The page loads.\nTier: standard\nBlast radius: the page.")
        self.assertReady(self.spec(link, contract="none"), link)

    def test_a_request_without_a_change_field_is_refused(self):
        link = self.s.request(lines=f"- https://github.com/acme/widgets/pull/7. Candidate: {HEAD}\n")
        self.assertRefused(self.spec(link), "has no Change: field")

    def test_a_tier_the_owner_changed_since_the_request_is_refused(self):
        self.s.comment(ISSUE, "Tier: routine, lowered by the owner.", "2026-12-02T10:30:00Z")
        self.assertRefused(self.spec(), "names the standard tier, but the current tier is routine")

    def test_a_comment_edited_since_it_was_posted_is_refused(self):
        text = self.body(self.s.request_url)
        self.s.state["comments"][PR][0]["body"] = text.replace("the tests.", "none.")
        self.assertRefused(self.spec(text=text), "isn't the text in")

    def test_another_accounts_comment_is_refused(self):
        self.s.state["comments"][PR][0]["user"]["login"] = "someone-else"
        self.assertRefused(self.spec(), "was posted by someone-else, not owner-account")

    # --- failed reads and bad input ---

    def test_a_read_that_fails_leaves_no_spec(self):
        for fail in ({"user": True}, {"view_once": True}):
            with self.subTest(fail=fail):
                self.s.state["fail"] = fail
                self.assertRefused(self.spec(), "unknown: couldn't", code=3)
        self.s.state["fail"] = {}
        self.assertRefused(self.spec(contract="acme/widgets#99", link=self.s.request_url), "acme/widgets#99 doesn't exist")
        text = self.body(self.s.request_url)
        self.s.state["comments"][PR][0]["body_html"] = None
        self.assertRefused(self.spec(text=text), "GitHub didn't send its rendered body", code=3)
        self.s.state["comments"][PR] = []
        self.assertRefused(self.spec(text=text), "doesn't exist")

    def test_bad_input_leaves_no_spec(self):
        good = {"--pr": PR, "--contract": ISSUE, "--request": str(self.file), "--posted": self.s.request_url}
        cases = (
            ({"--pr": None}, "--pr"),
            ({"--pr": "7"}, "can't tell which repository"),
            ({"--contract": None}, "--contract"),
            ({"--contract": "the issue"}, "isn't a pull request or issue reference"),
            ({"--posted": None}, "--posted"),
            ({"--posted": "https://github.com/acme/widgets/pull/7"}, "isn't a link to a comment"),
            ({"--request": None}, "--request"),
            ({"--request": str(self.s.dir / "missing.md")}, "missing.md"),
            ({"--tier": "standard"}, "--tier"),
        )
        for change, reason in cases:
            with self.subTest(change=change):
                self.file.write_text(self.body(self.s.request_url), encoding="utf-8")
                self.out.write_text(EARLIER, encoding="utf-8", newline="")
                args = [a for k, v in {**good, **change}.items() if v is not None for a in (k, v)]
                self.assertRefused(run_spec(self.s, *args, "--out", str(self.out)), reason, code=2)
        self.assertRefused(self.spec(text="\n"), "is empty", code=2)
        self.file.write_bytes(b"\xff\xfe## Review request")
        self.out.write_text(EARLIER, encoding="utf-8", newline="")
        args = [a for pair in good.items() for a in pair]
        self.assertRefused(run_spec(self.s, *args, "--out", str(self.out)), "request.md", code=2)

    def test_an_option_without_its_value_leaves_no_spec(self):
        # Pass 1's F1: an empty shell variable leaves an option with no value, wherever it falls.
        for args in (("--request", "--posted", self.s.request_url, "--out", str(self.out)),
                     ("--out", str(self.out), "--request"), (f"--out={self.out}", "--pr")):
            with self.subTest(args=args):
                self.out.write_text(EARLIER, encoding="utf-8", newline="")
                self.assertRefused(run_spec(self.s, "--contract", ISSUE, *args), "expected one argument", code=2)

    def test_help_changes_nothing_and_launches_nothing(self):
        # Pass 1's F2 and pass 2's F1: help leaves every file alone, and its exit code stops the joined launch.
        for text in (EARLIER, "my notes"):
            for flag in ("-h", "--help"):
                with self.subTest(text=text[:8], flag=flag):
                    self.out.write_text(text, encoding="utf-8", newline="")
                    out = run_spec(self.s, "--pr", PR, flag, "--out", str(self.out))
                    self.assertEqual(out.returncode, 2)
                    self.assertIn("--contract CONTRACT", out.stdout)
                    self.assertEqual(self.out.read_bytes().decode("utf-8"), text)

    def test_a_file_that_isnt_an_earlier_spec_is_kept(self):
        # Pass 1's F2: a good command, a bad one, and one whose --out is the request file itself. Pass 2's F2: a draft
        # that starts like a spec, a spec someone edited, and a spec given as the request too.
        good = ("--pr", PR, "--contract", ISSUE, "--posted", self.s.request_url)
        self.file.write_text(self.body(self.s.request_url), encoding="utf-8", newline="")
        self.out.write_text("my notes", encoding="utf-8")
        for path, args in ((self.out, (*good, "--request", str(self.file))), (self.out, good),
                           (self.file, (*good, "--request", str(self.file)))):
            with self.subTest(args=args):
                before = path.read_bytes()
                out = run_spec(self.s, *args, "--out", str(path))
                self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
                self.assertEqual(path.read_bytes(), before)
        self.assertIn("isn't an earlier spec", out.stderr)
        for draft in (EARLIER.replace("Collector option:", "Note:"), EARLIER + "- my edit\n", EARLIER):
            for path, args in ((self.out, (*good, "--request", str(self.file))), (self.file, (*good, "--request", str(self.file))),
                               (self.file, (f"--request={self.file}", "--pr"))):
                if draft == EARLIER and path == self.out:
                    continue
                with self.subTest(draft=draft[-20:], args=args):
                    path.write_text(draft, encoding="utf-8", newline="")
                    self.assertEqual(run_spec(self.s, *args, "--out", str(path)).returncode, 2)
                    self.assertEqual(path.read_bytes().decode("utf-8"), draft)

    def test_no_file_beside_the_spec_is_overwritten(self):
        # The spec is written to a temporary file first, and even a request named like one must survive.
        self.file = self.out.with_name(self.out.name + ".part")
        self.assertReady(self.spec(), self.s.request_url)
        self.assertEqual(self.file.read_bytes().decode("utf-8"), self.body(self.s.request_url))

    def test_a_write_that_fails_leaves_no_spec_and_no_temporary_file(self):
        with mock.patch.object(review_spec.os, "replace", side_effect=OSError("disk full")):
            self.assertRefused(self.spec(), "disk full", code=2)
        self.assertEqual({p.name for p in self.s.dir.iterdir()}, {self.file.name, self.s.state_path.name})

    # --- the instructions ---

    def test_the_implementer_skill_launches_the_reviewer_on_the_spec_this_builds(self):
        skill = (ROOT / "skills" / "implementer" / "SKILL.md").read_text(encoding="utf-8")
        launch, = [block for block in skill.split("```") if "--name review-pr-<N>-pass1" in block]
        build, start = launch.split("orca orchestration worker-start")
        self.assertTrue(build.rstrip().endswith("&& \\"), build)  # a failed check stops the launch (pass 1's F1)
        command = build.replace("\\\n", " ").split("/scripts/review_spec.py ")[1].split()
        self.assertEqual([a for a in command if a.startswith("--")], ["--pr", "--contract", "--request", "--posted", "--out"])
        self.assertIn("--out <review-spec.md>", build)
        self.assertIn("--spec-file <review-spec.md>", start)

    def test_every_field_of_the_skills_template_ends_the_change_field(self):
        skill = (ROOT / "skills" / "implementer" / "SKILL.md").read_text(encoding="utf-8")
        template, = [block for block in skill.split("```") if block.startswith("markdown\n## Review request")]
        fields = [line[2:].split(":")[0] for line in template.splitlines() if line.startswith("- ")]
        self.assertIn("Review history", fields)
        self.assertEqual([f for f in fields if not review_spec.NEXT_FIELD.match(f"{f}: x")], ["Change", "Base"])


if __name__ == "__main__":
    unittest.main()
