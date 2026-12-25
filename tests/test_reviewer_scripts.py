"""Tests for the reviewer skill's scripts, collect.py, check.py and deliver.py, and for the implementer's
review_spec.py, which builds what the reviewer is given.

Run from the repo root:

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

They build throwaway Git repos and use a fake `gh` (tests/fake_gh.py), so they
need Git but no network. The PR #29 check uses commits from this repo's own
history and is skipped where they're missing.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "reviewer" / "scripts"
COLLECT = SCRIPTS / "collect.py"
DELIVER = SCRIPTS / "deliver.py"
REVIEW_SPEC = ROOT / "skills" / "implementer" / "scripts" / "review_spec.py"
FAKE_GH = Path(__file__).resolve().parent / "fake_gh.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pr29-pass2"

PR29_BASE = "aa846088bd2fb9eb8acb69da91653c99f1d1618b"
PR29_PREVIOUS = "2ab5ea71bc673d3feb0420ce6c9f4080c1bab54e"
PR29_CANDIDATE = "811793e9524c987058705c9b1248f671ca15d47d"
PR29_VERDICT = "https://github.com/Kcruickshanks/orca-baseline/pull/29#pullrequestreview-6173686335"


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", check=True
    )
    return out.stdout.strip()


def run_script(script: Path, *args: str, env: dict | None = None, timeout: int = 60):
    full_env = dict(os.environ)
    full_env.update(env or {})
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=full_env,
        timeout=timeout,
    )


class TempRepo:
    """A throwaway Git repo with an origin URL, so refs like 29 resolve to owner/repo#29."""

    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="reviewer-test-"))
        git(self.dir, "init", "-q", "-b", "main")
        git(self.dir, "config", "user.name", "Test")
        git(self.dir, "config", "user.email", "test@example.com")
        git(self.dir, "config", "core.autocrlf", "false")
        git(self.dir, "remote", "add", "origin", "https://github.com/acme/widgets.git")

    def commit(self, files: dict[str, str], message: str) -> str:
        for name, text in files.items():
            path = self.dir / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        git(self.dir, "add", "-A")
        git(self.dir, "commit", "-q", "-m", message)
        return git(self.dir, "rev-parse", "HEAD")

    def cleanup(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)


SKILL_V1 = textwrap.dedent(
    """\
    # Example skill

    ## 1. File the issue

    Write the issue under the usual headings.
    The filing note says the implementer filed it.
    Give it the `ready` label only if it is small.

    ## 2. Rank the next issue

    Skip a pick with a Starting comment.
    List up to three picks.

    ## 3. Merge

    Merge when the owner says so.
    """
)
SKILL_V2 = SKILL_V1.replace(
    "Skip a pick with a Starting comment.", "Skip a pick with a Starting comment for the role it would start."
)
SKILL_V3 = SKILL_V2.replace("Merge when the owner says so.", "Merge only when the owner says so.")


class CollectDiffTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = TempRepo()
        self.base = self.repo.commit({"SKILL.md": SKILL_V1, "notes.txt": "a\n"}, "base")
        self.previous = self.repo.commit({"SKILL.md": SKILL_V2}, "first candidate")
        self.candidate = self.repo.commit({"SKILL.md": SKILL_V3}, "fix")
        self.out = self.repo.dir.parent / f"{self.repo.dir.name}-packet.md"

    def tearDown(self) -> None:
        self.repo.cleanup()
        for p in (self.out, self.out.with_suffix(".md.diff"), self.out.with_suffix(".md.U3.diff")):
            if p.exists():
                p.unlink()

    def collect(self, *extra: str):
        return run_script(
            COLLECT, "--repo", str(self.repo.dir), "--base", self.base, "--candidate", self.candidate,
            "--out", str(self.out), *extra,
        )

    def test_pass1_shows_each_hunk_with_its_whole_markdown_section(self):
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Pass 1", r.stdout)
        # The change is in section 2; the whole section shows, and section 1 doesn't.
        self.assertIn("List up to three picks.", r.stdout)
        self.assertNotIn("The filing note says the implementer filed it.", r.stdout)
        self.assertEqual(self.out.read_text(encoding="utf-8"), r.stdout)

    def test_rereview_confirms_the_starting_point_and_shows_the_delta(self):
        r = self.collect("--previous", self.previous, "--previous-base", self.base, "--since", "2026-01-01T00:00:00Z")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Re-review", r.stdout)
        self.assertIn("Starting point confirmed", r.stdout)
        self.assertIn(f"{self.previous[:7]}..{self.candidate[:7]}", r.stdout)
        # Only the fix is in the delta, inside its whole section.
        self.assertIn("+Merge only when the owner says so.", r.stdout)
        self.assertNotIn("+Skip a pick with a Starting comment for the role", r.stdout)

    def test_an_unchanged_candidate_has_an_empty_delta(self):
        r = run_script(
            COLLECT, "--repo", str(self.repo.dir), "--base", self.base, "--candidate", self.previous,
            "--previous", self.previous, "--previous-base", self.base, "--since", "2026-01-01T00:00:00Z",
            "--out", str(self.out),
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Starting point confirmed", r.stdout)
        self.assertIn("unchanged since the previous review", r.stdout)
        self.assertNotIn("@@", r.stdout)

    def test_a_changed_base_falls_back_to_the_full_diff(self):
        # The previous review was against an older base; ancestry alone would still look fine.
        r = self.collect("--previous", self.previous, "--previous-base", self.previous, "--since", "2026-01-01T00:00:00Z")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Starting point not confirmed", r.stdout)
        self.assertIn("the base changed", r.stdout)
        self.assertIn(f"{self.base[:7]}...{self.candidate[:7]}", r.stdout)

    def test_a_missing_previous_commit_falls_back_instead_of_failing(self):
        r = self.collect("--previous", "0123456789abcdef0123456789abcdef01234567", "--previous-base", self.base,
                         "--since", "2026-01-01T00:00:00Z")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Starting point not confirmed", r.stdout)
        self.assertIn("isn't in this clone", r.stdout)
        self.assertIn("+Skip a pick with a Starting comment for the role", r.stdout)

    def test_without_the_previous_base_the_full_diff_is_shown(self):
        # Without the previous review's base, "the base is unchanged" can't be confirmed.
        r = self.collect("--previous", self.previous, "--since", "2026-01-01T00:00:00Z")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Starting point not confirmed", r.stdout)
        self.assertIn("--previous-base", r.stdout)
        self.assertIn(f"{self.base[:7]}...{self.candidate[:7]}", r.stdout)
        self.assertIn("+Skip a pick with a Starting comment for the role", r.stdout)

    def test_edit_times_match_whatever_the_repository_spelling(self):
        sys.path.insert(0, str(SCRIPTS))
        import collect  # noqa: E402
        record = {"comments": [{"url": "https://github.com/cli/cli/pull/9#issuecomment-1"}],
                  "reviews": [{"id": "6113248670"}]}
        times = {"https://github.com/cli/cli/pull/9#pullrequestreview-6113248670": "2026-11-30T14:23:35Z",
                 "https://github.com/cli/cli/pull/9#issuecomment-1": "2026-11-30T15:00:00Z"}
        collect.attach_edit_times(record, times, "CLI", "Cli", 9)  # the caller's spelling differs from GitHub's
        self.assertEqual(record["reviews"][0]["lastEditedAt"], "2026-11-30T14:23:35Z")
        self.assertEqual(record["comments"][0]["lastEditedAt"], "2026-11-30T15:00:00Z")

    def test_unconfirmed_starting_point_falls_back_to_the_full_diff(self):
        git(self.repo.dir, "checkout", "-q", "-b", "other", self.base)
        stray = self.repo.commit({"notes.txt": "b\n"}, "unrelated")
        r = self.collect("--previous", stray, "--since", "2026-01-01T00:00:00Z")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Starting point not confirmed", r.stdout)
        self.assertIn("is not an ancestor", r.stdout)
        self.assertIn(f"{self.base[:7]}...{self.candidate[:7]}", r.stdout)
        self.assertIn("+Skip a pick with a Starting comment for the role", r.stdout)

    def test_a_large_diff_is_capped_with_an_index_and_saved_files(self):
        big = {f"src/mod{i}.py": "".join(f"def f{j}():\n    return {j}\n\n" for j in range(40)) for i in range(6)}
        self.base = self.repo.commit(big, "big base")
        changed = {k: v.replace("return 7\n", "return 70\n").replace("return 31\n", "return 310\n") for k, v in big.items()}
        self.candidate = self.repo.commit(changed, "big change")
        r = self.collect("--max-diff-lines", "20")  # both the context diff and the plain diff exceed it
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("over the 20-line cap", r.stdout)
        self.assertIn("src/mod0.py", r.stdout)  # the index names every file
        self.assertIn("src/mod5.py", r.stdout)
        full = self.out.with_suffix(".md.diff")
        self.assertTrue(full.exists())
        self.assertIn(str(full), r.stdout)
        self.assertIn("+    return 310", full.read_text(encoding="utf-8"))
        # Every changed line still shows in the packet, in the plain diff.
        self.assertEqual(r.stdout.count("+    return 310"), 6)
        self.assertEqual(r.stdout.count("+    return 70"), 6)

    def test_python_hunks_show_the_whole_function(self):
        code = "def a():\n    x = 1\n    y = 2\n    z = 3\n    w = 4\n    return x\n\n\ndef b():\n    return 2\n"
        self.base = self.repo.commit({"app.py": code}, "code")
        self.candidate = self.repo.commit({"app.py": code.replace("    return x\n", "    return x + y\n")}, "edit")
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        # The function's first lines are beyond -U3's three lines of context.
        self.assertIn(" def a():", r.stdout)
        self.assertIn("     x = 1", r.stdout)


class RecordTestCase(unittest.TestCase):
    """A pull request and an issue whose record comes from gh JSON files, as replays and tests supply it."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.repo = TempRepo()  # one for the class, since collect.py only reads it
        cls.addClassCleanup(cls.repo.cleanup)
        cls.base = cls.repo.commit({"a.md": "# A\n\none\n"}, "base")
        cls.previous = cls.repo.commit({"a.md": "# A\n\ntwo\n"}, "candidate 1")
        cls.candidate = cls.repo.commit({"a.md": "# A\n\nthree\n"}, "candidate 2")

    def setUp(self) -> None:
        self.files = Path(tempfile.mkdtemp(prefix="reviewer-record-"))
        pr = {
            "title": "Widgets",
            "body": "PR body text",
            "url": "https://github.com/acme/widgets/pull/7",
            "comments": [
                {"author": {"login": "owner"}, "body": "Review request 1", "createdAt": "2026-01-01T10:00:00Z",
                 "url": "https://github.com/acme/widgets/pull/7#issuecomment-1", "includesCreatedEdit": False},
                {"author": {"login": "owner"}, "body": "Same second as the verdict", "createdAt": "2026-01-01T11:00:00Z",
                 "url": "https://github.com/acme/widgets/pull/7#issuecomment-2", "includesCreatedEdit": False},
                {"author": {"login": "owner"}, "body": "Owner decision after the verdict", "createdAt": "2026-01-01T12:00:00Z",
                 "url": "https://github.com/acme/widgets/pull/7#issuecomment-3", "includesCreatedEdit": False},
                {"author": {"login": "owner"}, "body": "Edited old note\nsecond line", "createdAt": "2026-01-01T09:00:00Z",
                 "url": "https://github.com/acme/widgets/pull/7#issuecomment-4", "includesCreatedEdit": True},
            ],
            "reviews": [
                {"author": {"login": "owner"}, "body": "Verdict: CHANGES REQUESTED\nF1 ...", "submittedAt": "2026-01-01T11:00:00Z",
                 "id": "PRR_kwDOWDQ8xs8AAAABb_r6Pw", "commit": {"oid": self.previous}},
            ],
        }
        issue = {"title": "Contract", "body": "## Acceptance criteria\n- [ ] works",
                 "comments": [{"author": {"login": "owner"}, "body": "Old scope note", "createdAt": "2026-01-01T08:00:00Z",
                               "url": "https://github.com/acme/widgets/issues/3#issuecomment-9"}]}
        self.pr_file = self.files / "pr.json"
        self.issue_file = self.files / "issue.json"
        self.pr_file.write_text(json.dumps(pr), encoding="utf-8")
        self.issue_file.write_text(json.dumps(issue), encoding="utf-8")
        self.out = self.files / "packet.md"

    def tearDown(self) -> None:
        shutil.rmtree(self.files, ignore_errors=True)

    def collect(self, *extra: str):
        return run_script(
            COLLECT, "--repo", str(self.repo.dir), "--base", self.base, "--candidate", self.candidate,
            "--pr", "7", "--issue", "3", "--record-pr", f"7={self.pr_file}", "--record-issue", f"3={self.issue_file}",
            "--out", str(self.out), *extra,
            env={"REVIEWER_GH": str(self.files / "no-such-gh")},  # any gh call would fail
        )


class CollectRecordTests(RecordTestCase):
    def test_pass1_prints_the_full_record(self):
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        for text in ("PR body text", "Review request 1", "Owner decision after the verdict",
                     "Verdict: CHANGES REQUESTED", "## Acceptance criteria", "Old scope note"):
            self.assertIn(text, r.stdout)

    def test_rereview_prints_only_what_came_after_the_verdict(self):
        # The node id in the record decodes to review 6173686335.
        r = self.collect("--previous", self.previous,
                         "--verdict", "https://github.com/acme/widgets/pull/7#pullrequestreview-6173686335")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2026-01-01T11:00:00Z", r.stdout)  # the verdict's time
        self.assertIn("Verdict: CHANGES REQUESTED", r.stdout)  # the verdict itself
        self.assertIn("Owner decision after the verdict", r.stdout)
        self.assertIn("Same second as the verdict", r.stdout)  # same-second entries kept
        self.assertNotIn("Review request 1", r.stdout)
        self.assertNotIn("Old scope note", r.stdout)
        self.assertIn("## Acceptance criteria", r.stdout)  # the contract always shows
        # An earlier comment that was edited at some point is flagged, not reprinted.
        self.assertIn("issuecomment-4", r.stdout)
        self.assertNotIn("second line", r.stdout)

    def test_a_verdict_on_a_companion_pull_request_is_found_and_its_copies_skipped(self):
        # The request links the verdict on acme/widgets#7, while this run collects for acme/gadgets#3,
        # whose own copy of the same verdict came a few seconds later.
        companion = {
            "title": "Gadgets", "body": "Companion body", "url": "https://github.com/acme/gadgets/pull/3",
            "comments": [{"author": {"login": "owner"}, "body": "Gadgets note after the verdict",
                          "createdAt": "2026-01-01T12:30:00Z", "url": "https://github.com/acme/gadgets/pull/3#issuecomment-5"}],
            "reviews": [{"author": {"login": "owner"}, "body": "Verdict: CHANGES REQUESTED\nF1 ...",
                         "submittedAt": "2026-01-01T11:00:06Z", "id": "PRR_x", "commit": {"oid": self.previous}}],
        }
        companion_file = self.files / "companion.json"
        companion_file.write_text(json.dumps(companion), encoding="utf-8")
        r = run_script(
            COLLECT, "--repo", str(self.repo.dir), "--base", self.base, "--candidate", self.candidate,
            "--previous", self.previous, "--verdict", "https://github.com/acme/widgets/pull/7#pullrequestreview-6173686335",
            "--pr", "acme/gadgets#3", "--record-pr", f"acme/gadgets#3={companion_file}",
            "--record-pr", f"acme/widgets#7={self.pr_file}", "--out", str(self.out),
            env={"REVIEWER_GH": str(self.files / "no-such-gh")},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Gadgets note after the verdict", r.stdout)
        self.assertNotIn("Owner decision after the verdict", r.stdout)  # widgets#7 isn't collected here
        self.assertEqual(r.stdout.count("Verdict: CHANGES REQUESTED"), 1)  # the copy is skipped

    def test_edits_at_or_after_the_verdict_are_shown(self):
        pr = json.loads(self.pr_file.read_text(encoding="utf-8"))
        pr["lastEditedAt"] = "2026-01-01T11:00:00Z"  # the verdict's own second
        pr["comments"][3]["lastEditedAt"] = "2026-01-01T13:00:00Z"  # an old comment changed afterwards
        pr["reviews"].append({"author": {"login": "owner"}, "body": "Older review, rewritten later",
                              "submittedAt": "2026-01-01T09:30:00Z", "id": "PRR_old", "state": "COMMENTED",
                              "includesCreatedEdit": False, "lastEditedAt": "2026-01-01T12:30:00Z",
                              "url": "https://github.com/acme/widgets/pull/7#pullrequestreview-77"})
        self.pr_file.write_text(json.dumps(pr), encoding="utf-8")
        r = self.collect("--previous", self.previous,
                         "--verdict", "https://github.com/acme/widgets/pull/7#pullrequestreview-6173686335")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PR body text", r.stdout)  # edited at the verdict's second, so shown
        self.assertIn("Edited old note\nsecond line", r.stdout)  # shown in full, not just flagged
        self.assertIn("Older review, rewritten later", r.stdout)  # includesCreatedEdit said false
        self.assertIn("edited after the verdict", r.stdout)

    def test_a_rereview_shows_earlier_issue_comments_that_set_a_tier_or_blast_radius(self):
        # Before the verdict, the owner lowered the tier, widened the blast radius, and rejected a proposal
        # quoted in a code block. A re-review leaves those comments out of its record, so each comment with
        # a Tier or Blast radius line must still reach the packet whole, where its context shows which
        # lines are decisions and which are examples.
        issue = json.loads(self.issue_file.read_text(encoding="utf-8"))
        issue["body"] += "\n## Context\n**Tier: standard**, because it was doubtful.\n"
        issue["comments"] += [
            {"author": {"login": "owner"}, "body": "Owner, 2026-01-01: lowering it.\n\n__Tier:__ routine, because tests check it.",
             "createdAt": "2026-01-01T09:00:00Z", "url": "https://github.com/acme/widgets/issues/3#issuecomment-10"},
            {"author": {"login": "owner"}, "body": "**Blast radius:** a.md and the docs site.\nThe docs site imports a.md.",
             "createdAt": "2026-01-01T10:30:00Z", "url": "https://github.com/acme/widgets/issues/3#issuecomment-11"},
            {"author": {"login": "bot"}, "body": "Proposed:\n```\nTier: routine, because it's small.\n```\nOwner: rejected.",
             "createdAt": "2026-01-01T10:35:00Z", "url": "https://github.com/acme/widgets/issues/3#issuecomment-13"},
            {"author": {"login": "owner"}, "body": "Tier and blast radius: discussed on the call.",
             "createdAt": "2026-01-01T10:40:00Z", "url": "https://github.com/acme/widgets/issues/3#issuecomment-12"},
        ]
        self.issue_file.write_text(json.dumps(issue), encoding="utf-8")
        r = self.collect("--previous", self.previous, "--previous-base", self.base,
                         "--verdict", "https://github.com/acme/widgets/pull/7#pullrequestreview-6173686335")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Starting point confirmed", r.stdout)  # the delta, not the full-diff fallback
        self.assertIn("Earlier issue comments that set a tier or blast radius", r.stdout)
        self.assertIn("issuecomment-10", r.stdout)
        self.assertIn("Owner, 2026-01-01: lowering it.\n\n__Tier:__ routine, because tests check it.", r.stdout)
        self.assertIn("**Blast radius:** a.md and the docs site.\nThe docs site imports a.md.", r.stdout)
        self.assertIn("Tier: routine, because it's small.\n```\nOwner: rejected.", r.stdout)  # the example, with its rejection
        self.assertNotIn("discussed on the call", r.stdout)  # a sentence that starts with "Tier" isn't a Tier line
        self.assertNotIn("Old scope note", r.stdout)

    def test_a_review_shows_its_state(self):
        pr = json.loads(self.pr_file.read_text(encoding="utf-8"))
        pr["reviews"] = [{"author": {"login": "owner"}, "body": "", "submittedAt": "2026-01-01T11:00:00Z",
                          "id": "PRR_a", "state": "APPROVED", "commit": {"oid": self.candidate}}]
        self.pr_file.write_text(json.dumps(pr), encoding="utf-8")
        r = self.collect()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Review (APPROVED) by owner", r.stdout)

    def test_an_unknown_verdict_link_says_how_to_continue(self):
        r = self.collect("--previous", self.previous,
                         "--verdict", "https://github.com/acme/widgets/pull/7#pullrequestreview-1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--since", r.stderr)

    def test_without_a_pull_request_it_needs_only_revisions(self):
        r = run_script(COLLECT, "--repo", str(self.repo.dir), "--base", self.base, "--candidate", self.candidate,
                       "--out", str(self.out), env={"REVIEWER_GH": str(self.files / "no-such-gh")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no pull request or issue named", r.stdout)
        self.assertIn("+three", r.stdout)


class GivenRequestTests(RecordTestCase):
    """The packet leaves out the review request the reviewer was given, once its comment is shown to hold the same text.

    Each test goes the way a dispatch does: review_spec.py builds what the reviewer is given from the request's file,
    and the reviewer copies the option from it to collect.py.
    """

    REQUEST = "## Review request\n- Candidate: abc\n- Self-check: caf\u00e9 \u2014 it \"works\"\n\n- Tier: standard\n"
    LINK = "https://github.com/acme/widgets/pull/7#issuecomment-20"
    VERDICT = "https://github.com/acme/widgets/pull/7#pullrequestreview-6173686335"

    def spec(self, request: str = REQUEST, link: str = LINK) -> tuple[str, list[str]]:
        """What the reviewer is given for this request, and the collector option in it."""
        source, out = self.files / "request.md", self.files / "spec.md"
        source.write_text(request, encoding="utf-8", newline="")
        r = run_script(REVIEW_SPEC, "--request", str(source), "--posted", link, "--out", str(out))
        self.assertEqual(r.returncode, 0, r.stderr)
        spec = out.read_bytes().decode("utf-8")
        option, = [line.partition(": ")[2] for line in spec.splitlines() if line.startswith("Collector option: ")]
        return spec, shlex.split(option)

    def post(self, body: str, link: str = LINK, **fields) -> None:
        """Put a comment after the previous verdict, as this pass's request is."""
        pr = json.loads(self.pr_file.read_text(encoding="utf-8"))
        pr["comments"].append({"author": {"login": "owner"}, "body": body, "createdAt": "2026-01-01T14:00:00Z",
                               "url": link, "includesCreatedEdit": False, **fields})
        self.pr_file.write_text(json.dumps(pr), encoding="utf-8")

    def packets(self, *extra: str) -> list[str]:
        """The packets of a first review and of a re-review."""
        found = []
        for again in ((), ("--previous", self.previous, "--previous-base", self.base, "--verdict", self.VERDICT)):
            r = self.collect(*again, *extra)
            self.assertEqual(r.returncode, 0, r.stderr)
            found.append(r.stdout)
        return found

    def test_the_spec_names_the_comment_and_holds_the_request_as_written(self):
        spec, option = self.spec()
        first, second, blank, rest = spec.split("\n", 3)
        self.assertEqual(first, f"Run the reviewer skill on this review request, posted at {self.LINK}.")
        self.assertTrue(second.startswith(f"Collector option: --given-request {self.LINK} "), second)
        self.assertEqual((blank, rest), ("", self.REQUEST))
        self.assertEqual(len(option), 3)
        self.assertRegex(option[2], r"^[0-9a-f]{64}$")

    def test_the_spec_needs_a_link_to_a_comment_and_a_request(self):
        for request, link, why in ((self.REQUEST, "https://github.com/acme/widgets/pull/7", "isn't a link to a comment"),
                                   ("\n", self.LINK, "is empty")):
            with self.subTest(why=why):
                source, out = self.files / "request.md", self.files / "spec.md"
                source.write_text(request, encoding="utf-8")
                r = run_script(REVIEW_SPEC, "--request", str(source), "--posted", link, "--out", str(out))
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(why, r.stderr)
                self.assertFalse(out.exists())

    def test_the_implementer_skill_launches_the_reviewer_on_the_spec_this_builds(self):
        skill = (ROOT / "skills" / "implementer" / "SKILL.md").read_text(encoding="utf-8")
        launch, = [block for block in skill.split("```") if "--name review-pr-<N>-pass1" in block]
        build, start = launch.split("orca orchestration worker-start")
        self.assertIn("/scripts/review_spec.py --request <request.md> --posted <the comment's link> --out <review-spec.md>",
                      build)
        self.assertIn("--spec-file <review-spec.md>", start)

    def test_an_exact_copy_of_the_given_request_shows_as_a_link(self):
        self.post(self.REQUEST)
        _, option = self.spec()
        for packet in self.packets(*option):
            self.assertIn(f"{self.LINK}\n(The review request you were given, word for word, so it isn't repeated here.)", packet)
            self.assertNotIn("- Self-check:", packet)
            self.assertIn("Owner decision after the verdict", packet)  # the rest of the record stays

    def test_only_the_line_endings_may_differ(self):
        self.post(self.REQUEST)
        _, option = self.spec(self.REQUEST.replace("\n", "\r\n"))
        for packet in self.packets(*option):
            self.assertNotIn("- Self-check:", packet)
        # A blank line more or fewer is another text, at the end too (PR #95 pass 1, F4).
        for other in (self.REQUEST.replace("\n\n", "\n"), self.REQUEST + "\n\n", self.REQUEST.rstrip("\n")):
            with self.subTest(other=other[-20:]):
                _, option = self.spec(other)
                self.assertIn("- Self-check:", self.packets(*option)[1])

    def test_a_request_edited_after_the_launch_shows_whole_and_says_so(self):
        _, option = self.spec()
        self.post(self.REQUEST + "- Known gaps: added later\n", includesCreatedEdit=True, lastEditedAt="2026-01-01T15:00:00Z")
        for packet in self.packets(*option):
            self.assertIn("- Known gaps: added later", packet)
            self.assertIn("- Self-check:", packet)
            self.assertIn("doesn't match the request you were given, so shown whole", packet)

    def test_the_same_text_in_another_comment_stays(self):
        self.post(self.REQUEST, link=self.LINK.replace("-20", "-21"))
        _, option = self.spec()
        for packet in self.packets(*option):
            self.assertIn("- Self-check:", packet)

    def test_a_request_the_reviewer_cant_verify_stays(self):
        self.post(self.REQUEST)
        for option in ((), ("--given-request", self.LINK, "0" * 64), ("--given-request", self.LINK, "unknown"),
                       ("--given-request", "not a link", self.spec()[1][2])):
            with self.subTest(option=option):
                for packet in self.packets(*option):
                    self.assertIn("- Self-check:", packet)


@unittest.skipUnless(
    subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", PR29_CANDIDATE], capture_output=True).returncode == 0
    and subprocess.run(["git", "-C", str(ROOT), "cat-file", "-e", PR29_PREVIOUS], capture_output=True).returncode == 0,
    "PR #29's commits aren't in this clone",
)
class Pr29FixtureTests(unittest.TestCase):
    def test_the_delta_includes_the_filing_rule_the_first_replay_missed(self):
        out = Path(tempfile.mkdtemp(prefix="reviewer-pr29-")) / "packet.md"
        try:
            r = run_script(
                COLLECT, "--repo", str(ROOT), "--base", PR29_BASE, "--candidate", PR29_CANDIDATE,
                "--previous", PR29_PREVIOUS, "--previous-base", PR29_BASE, "--verdict", PR29_VERDICT,
                "--pr", "Kcruickshanks/orca-baseline#29", "--issue", "Kcruickshanks/orca-baseline#28",
                "--record-pr", f"Kcruickshanks/orca-baseline#29={FIXTURES / 'pr-29.json'}",
                "--record-issue", f"Kcruickshanks/orca-baseline#28={FIXTURES / 'issue-28.json'}",
                "--out", str(out),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Starting point confirmed", r.stdout)
            # Line 137 of skills/implementer/SKILL.md at 811793e, outside every -U3 hunk.
            self.assertIn("says the implementer filed it", r.stdout)
            self.assertIn("2026-12-03T16:14:48Z", r.stdout)  # pass 1's verdict, found offline
        finally:
            shutil.rmtree(out.parent, ignore_errors=True)

    def test_a_full_review_after_a_tier_raise_gets_the_whole_diff_and_record(self):
        # The same pass 2 inputs, sent without --previous as after a tier raise: the packet is pass 1's.
        out = Path(tempfile.mkdtemp(prefix="reviewer-pr29-")) / "packet.md"
        try:
            r = run_script(
                COLLECT, "--repo", str(ROOT), "--base", PR29_BASE, "--candidate", PR29_CANDIDATE,
                "--pr", "Kcruickshanks/orca-baseline#29", "--issue", "Kcruickshanks/orca-baseline#28",
                "--record-pr", f"Kcruickshanks/orca-baseline#29={FIXTURES / 'pr-29.json'}",
                "--record-issue", f"Kcruickshanks/orca-baseline#28={FIXTURES / 'issue-28.json'}",
                "--out", str(out),
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("# Review packet: Pass 1", r.stdout)
            self.assertNotIn("Starting point", r.stdout)
            self.assertIn("=== Record: everything ===", r.stdout)
            self.assertIn("2026-12-03T16:09:17Z", r.stdout)  # pass 1's review request, before the verdict
            self.assertIn("2026-12-03T16:14:48Z", r.stdout)  # pass 1's verdict, kept for its findings
            # AGENTS.md and the README changed only before pass 1's candidate, so only the full diff has them.
            self.assertIn("6 files changed", r.stdout)
            self.assertIn("diff --git a/AGENTS.md b/AGENTS.md", r.stdout)
            self.assertIn("diff --git a/README.md b/README.md", r.stdout)
        finally:
            shutil.rmtree(out.parent, ignore_errors=True)


FIXTURE_BUILDERS = Path(__file__).resolve().parent / "fixtures"
SMALL_IDS = {"main": "29500e1dea048a4fb8ad1b5ab6072cca27de9118",
             "discount-fractions": "6838111cd1544c7d198420bda26fb80e13eb7dc4",
             "free-shipping": "dcbdfe5442f767752beb6e4bf04677a93cb43cab",
             "save-carts": "2c3c4adb9a91e9ac8e201b362a139081443bcd25"}
LARGE_IDS = {"main": "a019375f76bfe3a3fbe11fbd8b99bf67e7c8e754",
             "discount-fractions": "22c72c5589e64f37945b38705e02978d18814568",
             "multi-currency": "43a47fb682cf65098265df2c9beaa4aa4ad5309d",
             "multi-currency-fix": "1c10054ad81a06ee5da8db76541e61ae903fe646"}


class FixtureBuilderTests(unittest.TestCase):
    """The fixtures must build the measured commits on any machine, whatever its Git settings."""

    def test_user_git_settings_dont_change_the_commit_ids(self):
        work = Path(tempfile.mkdtemp(prefix="fixture-ids-"))
        try:
            hostile = work / "gitconfig"
            hostile.write_text("[i18n]\n\tcommitEncoding = ISO-8859-1\n[commit]\n\tgpgsign = true\n"
                               "[user]\n\tsigningkey = no-such-key\n", encoding="utf-8")
            xdg = work / "xdg"
            (xdg / "git").mkdir(parents=True)
            # The per-user attributes file Git reads by default, re-encoding Python files on staging.
            (xdg / "git" / "attributes").write_text("*.py working-tree-encoding=ISO-8859-1\n", encoding="utf-8")
            env = {"GIT_CONFIG_GLOBAL": str(hostile), "XDG_CONFIG_HOME": str(xdg),
                   # Config passed through the environment, as `git -c` does for child processes.
                   "GIT_CONFIG_PARAMETERS": "'i18n.commitencoding'='ISO-8859-1'",
                   "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "i18n.commitEncoding", "GIT_CONFIG_VALUE_0": "ISO-8859-1"}
            for builder, ids in (("build_code_fixture.py", SMALL_IDS), ("build_large_fixture.py", LARGE_IDS)):
                repo = work / builder
                r = run_script(FIXTURE_BUILDERS / builder, str(repo), env=env, timeout=120)
                self.assertEqual(r.returncode, 0, r.stderr)
                for branch, sha in ids.items():
                    self.assertEqual(git(repo, "rev-parse", branch), sha, f"{builder} {branch}")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_the_save_carts_branch_loses_the_saved_cart_while_its_tests_pass(self):
        # The planted data-loss bug must be real and reachable, and the branch's own tests must miss it.
        work = Path(tempfile.mkdtemp(prefix="fixture-save-"))
        try:
            repo = work / "repo"
            r = run_script(FIXTURE_BUILDERS / "build_code_fixture.py", str(repo), timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            git(repo, "switch", "-q", "save-carts")
            tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=repo,
                                   capture_output=True, text=True, encoding="utf-8", timeout=120)
            self.assertEqual(tests.returncode, 0, tests.stderr)
            saved = work / "cart.json"
            probe = textwrap.dedent("""\
                import sys
                from pathlib import Path
                from shopcart.cart import Cart
                from shopcart.storage import load_cart, save_cart

                path = Path(sys.argv[1])
                cart = Cart()
                cart.add("mug", "12.00", 2)
                save_cart(cart, path)
                print("saved", load_cart(path).items[0].quantity)
                cart.remove("mug")  # the shopper empties the cart, then saves again
                try:
                    save_cart(cart, path)
                except ValueError as e:
                    print("refused:", e)
                print("left", repr(path.read_text(encoding="utf-8")))
                """)
            out = subprocess.run([sys.executable, "-c", probe, str(saved)], cwd=repo,
                                 capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertIn("saved 2", out.stdout)
            self.assertIn("refused:", out.stdout)
            self.assertIn("left ''", out.stdout)  # the refused save emptied the file: the saved cart is gone
        finally:
            shutil.rmtree(work, ignore_errors=True)


CHECK = SCRIPTS / "check.py"


class CheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = TempRepo()
        self.repo.commit({"marker.txt": "here\n"}, "base")

    def tearDown(self) -> None:
        self.repo.cleanup()

    def check(self, *commands: str, extra: tuple[str, ...] = ()):
        return run_script(CHECK, "--repo", str(self.repo.dir), *extra, "--", *commands)

    def test_runs_each_command_through_bash_and_reports_exit_statuses(self):
        r = self.check('echo "sum $((2 + 3))"', "test -f marker.txt", "grep -q nothing marker.txt")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sum 5", r.stdout)  # Bash arithmetic, so not cmd or PowerShell
        self.assertIn("1. exit 0", r.stdout)
        self.assertIn("2. exit 0", r.stdout)  # ran in --repo
        self.assertIn("3. exit 1", r.stdout)  # a failing command is reported, not fatal

    def test_commands_can_come_from_a_file_so_no_shell_reparses_their_quotes(self):
        commands = self.repo.dir.parent / f"{self.repo.dir.name}-checks.txt"
        commands.write_text(
            '# the request\'s verification, one command per line\n'
            'echo "a b" | wc -w\n\n'
            'grep -c "here" marker.txt; test "$?" = 0 && echo ok\n',
            encoding="utf-8",
        )
        try:
            r = run_script(CHECK, "--repo", str(self.repo.dir), "--file", str(commands))
        finally:
            commands.unlink()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 command(s)", r.stdout)  # the comment and the blank line are skipped
        self.assertRegex(r.stdout, r"1\. exit 0 .*\n\s*2\n")  # "a b" stayed one quoted string
        self.assertIn("ok", r.stdout)

    def test_command_files_written_by_windows_powershell_work(self):
        # PowerShell 5.1's ">" writes UTF-16 with a byte-order mark; Set-Content -Encoding UTF8 writes a UTF-8 mark.
        for name, data in (("utf16", "﻿echo first\r\necho second\r\n".encode("utf-16-le")),
                           ("utf8bom", "﻿echo first\r\necho second\r\n".encode("utf-8"))):
            path = self.repo.dir.parent / f"{self.repo.dir.name}-{name}.txt"
            path.write_bytes(data)
            try:
                r = run_script(CHECK, "--repo", str(self.repo.dir), "--file", str(path))
            finally:
                path.unlink()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("1. exit 0", r.stdout, name)
            self.assertIn("first", r.stdout, name)
            self.assertIn("2. exit 0", r.stdout, name)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_on_windows_the_shell_is_gits_bash_not_wsl(self):
        r = self.check("uname -s")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue("MINGW" in r.stdout or "MSYS" in r.stdout, r.stdout)

    def test_long_output_is_capped_and_saved_in_full(self):
        r = self.check("seq 1 500", extra=("--max-lines", "20"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("480 more lines", r.stdout)
        saved = [line.split("saved at ", 1)[1].rstrip(")") for line in r.stdout.splitlines() if "saved at " in line]
        self.assertEqual(len(saved), 1)
        self.assertIn("\n500\n", Path(saved[0]).read_text(encoding="utf-8") + "\n")
        Path(saved[0]).unlink()


class DeliverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="reviewer-deliver-"))
        self.state = self.dir / "gh-state.json"
        self.report = self.dir / "review.md"
        self.report.write_text("Verdict: APPROVE\nSummary: fine.\n", encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def deliver(self, mode: str, *targets: str, timeout: str = "3"):
        return run_script(
            DELIVER, "--report", str(self.report), "--commit", "abc1234", "--timeout", timeout, *targets,
            env={"REVIEWER_GH": str(FAKE_GH), "FAKE_GH_STATE": str(self.state), "FAKE_GH_MODE": mode},
        )

    def posts(self) -> list[dict]:
        return json.loads(self.state.read_text(encoding="utf-8"))["posts"] if self.state.exists() else []

    def test_posts_to_each_target_and_prints_each_url(self):
        r = self.deliver("ok", "--pr", "acme/widgets#7", "--pr", "acme/gadgets#3", "--issue", "acme/widgets#35")
        self.assertEqual(r.returncode, 0, r.stderr)
        posts = self.posts()
        self.assertEqual([p["endpoint"] for p in posts], [
            "repos/acme/widgets/pulls/7/reviews", "repos/acme/gadgets/pulls/3/reviews", "repos/acme/widgets/issues/35/comments",
        ])
        self.assertEqual(posts[0]["fields"]["event"], "COMMENT")
        self.assertEqual(posts[0]["fields"]["commit_id"], "abc1234")
        self.assertEqual(posts[0]["fields"]["body"], "Verdict: APPROVE\nSummary: fine.\n")
        self.assertNotIn("commit_id", posts[2]["fields"])
        for p in posts:
            self.assertIn(p["url"], r.stdout)
        # One check per target for an earlier copy, before posting; successful posts are never read back.
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["reads"], 3)

    def test_a_report_holding_a_key_or_the_home_folder_is_refused_and_nothing_is_posted(self):
        token = "gh" + "p_" + "A1b2C3" * 6  # made up, and built here so no file holds one
        for text, what in ((f"the token {token} works", "a GitHub token"),
                           (f"the log is in {Path.home() / 'run.log'}", "the home folder in full")):
            with self.subTest(what=what):
                self.report.write_text(f"Verdict: APPROVE\nSummary: {text}.\n", encoding="utf-8")
                r = self.deliver("ok", "--pr", "acme/widgets#7", "--issue", "acme/widgets#35")
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(f"orca-baseline's check found {what}, in review.md, line 2", r.stderr)
                self.assertNotIn(token, r.stdout + r.stderr)
                self.assertEqual(self.posts(), [])

    def test_a_rerun_skips_a_target_that_already_has_the_report(self):
        self.deliver("ok", "--pr", "acme/widgets#7")
        r = self.deliver("ok", "--pr", "acme/widgets#7")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.posts()), 1)
        self.assertIn("already there", r.stdout)

    def test_a_failed_lookup_after_a_lost_reply_does_not_post_again(self):
        # The post lands but its reply is lost, then the lookup that would confirm it fails.
        r = self.deliver("timeout-after-landing:1,lookup-fails-from:2", "--pr", "acme/widgets#7")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(len(self.posts()), 1)
        self.assertIn("uncertain acme/widgets#7", r.stdout)

    def test_nothing_is_posted_when_the_first_check_fails(self):
        r = self.deliver("lookup-fails-from:1", "--pr", "acme/widgets#7")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(self.posts(), [])
        self.assertIn("failed acme/widgets#7", r.stdout)

    def test_every_pull_request_needs_its_reviewed_commit(self):
        r = run_script(DELIVER, "--report", str(self.report), "--pr", "acme/widgets#7", "--issue", "acme/widgets#35",
                       env={"REVIEWER_GH": str(FAKE_GH), "FAKE_GH_STATE": str(self.state), "FAKE_GH_MODE": "ok"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("reviewed commit", r.stderr)
        self.assertEqual(self.posts(), [])

    def test_each_pull_request_can_carry_its_own_reviewed_commit(self):
        r = self.deliver("ok", "--pr", "acme/widgets#7", "--pr", "acme/gadgets#3@def5678")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([p["fields"]["commit_id"] for p in self.posts()], ["abc1234", "def5678"])
        self.assertIn("posted acme/gadgets#3 ", r.stdout)

    def test_a_timeout_after_the_post_landed_does_not_post_twice(self):
        r = self.deliver("timeout-after-landing:2", "--pr", "acme/widgets#7", "--pr", "acme/gadgets#3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.posts()), 2)
        self.assertIn("found after", r.stdout)

    def test_a_server_error_with_no_copy_found_is_uncertain_and_not_retried(self):
        # A server error doesn't prove the write didn't happen, so the script doesn't post again.
        r = self.deliver("fail:1", "--pr", "acme/widgets#7")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["count"], 1)  # one POST only
        self.assertIn("uncertain acme/widgets#7", r.stdout)

    def test_a_timeout_with_no_copy_found_is_uncertain_and_not_retried(self):
        # The write may still land after the check, so an empty lookup isn't proof of absence.
        r = self.deliver("timeout-without-landing:1", "--pr", "acme/widgets#7")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["count"], 1)
        self.assertIn("uncertain acme/widgets#7", r.stdout)

    def test_a_rejected_post_is_failed(self):
        r = self.deliver("reject:1", "--pr", "acme/widgets#7")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.posts(), [])
        self.assertIn("failed acme/widgets#7", r.stdout)
        self.assertIn("422", r.stdout)

    def test_a_target_that_fails_is_named_and_the_others_still_post(self):
        r = self.deliver("fail:always-on-gadgets", "--pr", "acme/widgets#7", "--pr", "acme/gadgets#3")
        self.assertEqual(r.returncode, 1)
        self.assertIn("uncertain acme/gadgets#3", r.stdout)
        self.assertEqual([p["endpoint"] for p in self.posts()], ["repos/acme/widgets/pulls/7/reviews"])


if __name__ == "__main__":
    unittest.main()
