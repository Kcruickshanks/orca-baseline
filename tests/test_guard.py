"""Tests for scripts/guard.py, the check that keeps full paths, keys and tokens off GitHub.

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

Every key, token and home folder here is made up, and each key is built at run time, so no file in this repo holds
one: GitHub's push protection and the check itself would refuse a literal. The home folder is a made-up one passed
to the check, never this machine's.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("guard", ROOT / "scripts" / "guard.py")
guard = importlib.util.module_from_spec(spec)
sys.modules["guard"] = guard  # its dataclasses look their module up by name
spec.loader.exec_module(guard)

WINDOWS_HOME = "C:\\Users\\Pat"
MAC_HOME = "/Users/pat"
NO_ENV: dict[str, str] = {}

# One made-up example of each key or token format the check knows, built here: (what the check calls it, the text).
KEYS = [
    ("an Anthropic key", "sk-" + "ant-" + "api03-" + "Ab1" * 10),
    ("an OpenAI key", "sk-" + "proj-" + "Ab1Cd2" * 6),
    ("a Google API key", "AI" + "za" + "Sy" + "A1b2C3d4E5" * 3 + "xyz"),
    ("a Google OAuth token", "ya" + "29." + "a0Ab" * 6),
    ("a Google OAuth client secret", "GOC" + "SPX-" + "Ab1" * 8),
    ("a GitHub token", "gh" + "p_" + "A1b2C3" * 6),
    ("a GitHub token", "github" + "_pat_" + "11ABCDEFG0_" + "A1b2C3d4" * 6),
    ("a Slack token", "xo" + "xb-" + "1234567890-" + "Ab1Cd2Ef3G"),
    ("a Slack app token", "xa" + "pp-1-" + "A1B2C3D4E5F6"),
    ("a Slack webhook", "https://hooks.slack" + ".com/services/T" + "A1B2C3D4/B" + "A1B2C3D4/" + "Ab1Cd2Ef3Gh4Ij5K"),
    ("an AWS access key ID", "AK" + "IA" + "A1B2C3D4E5F6G7H8"),
    ("an AWS secret key", "aws_secret_access_key" + " = " + "A1b2C3d4E5" * 4),
    ("a private key", "-----BEGIN " + "RSA PRIVATE KEY-----"),
    ("a private key", "-----BEGIN " + "OPENSSH PRIVATE KEY-----"),
    ("a JSON web token", "ey" + "JhbGciOiJIUzI1NiJ9.ey" + "JzdWIiOiIxMjM0NTY3ODkwIn0." + "dozjgNryP4J3jVmNHl0w5N"),
    ("a bearer token", "Authorization: Bearer " + "a1B2c3D4e5F6g7H8i9J0k"),
    ("a Salesforce session ID", "00D" + "5g000000AbCdE" + "!" + "AQ4AQ" + "Ab1Cd2Ef3G" * 4),
]
GITHUB_TOKEN = KEYS[5][1]


def found(text: str, home: str = WINDOWS_HOME, env: dict[str, str] = NO_ENV) -> list[str]:
    return [f.what for f in guard.findings(text, "the text", home, env)]


class WhatCountsTests(unittest.TestCase):
    def test_each_form_of_the_home_folder_is_found(self) -> None:
        for text in ("C:\\Users\\Pat\\notes.md", "C:/Users/Pat/notes.md", "c:\\users\\pat\\notes.md",
                     '{"path": "C:\\\\Users\\\\Pat\\\\notes.md"}', "/c/Users/Pat/notes.md", "\\Users\\Pat\\notes.md",
                     "/Users/Pat/notes.md", "the folder C:\\Users\\Pat"):
            with self.subTest(text=text):
                self.assertEqual(found(text), ["the home folder in full"])
        for text in ("/Users/pat/notes.md", "/Users/pat"):
            with self.subTest(text=text):
                self.assertEqual(found(text, MAC_HOME), ["the home folder in full"])

    def test_other_folders_named_like_a_home_are_not_found(self) -> None:
        for text in ("C:\\Users\\Someone\\notes.md", "C:\\Users\\runneradmin\\work", "C:\\Users\\Patrick\\notes.md",
                     "C:/Users/Pat-old/notes.md", "~/notes.md", "~\\notes.md", "Users/Pat", "/Users/patrick"):
            with self.subTest(text=text):
                self.assertEqual(found(text), [])
                self.assertEqual(found(text, MAC_HOME), [])

    def test_a_home_at_a_drives_root_has_no_forms(self) -> None:
        self.assertEqual(guard.home_forms("C:\\"), [])
        self.assertEqual(guard.home_forms("/"), [])

    def test_macos_temporary_folder_names_no_one_so_it_isnt_found(self) -> None:
        # It holds no user name, and the start command's tests on macOS keep their workspaces there.
        with mock.patch.dict(os.environ, {"TMPDIR": "/var/folders/x1/ab12cd34/T/"}):
            self.assertEqual(found("a log in /private/var/folders/x1/ab12cd34/T/run.log", MAC_HOME), [])
            self.assertEqual(found("see /var/folders/x1/ab12cd34/T/run.log", MAC_HOME), [])

    def test_each_key_format_is_found_and_never_printed(self) -> None:
        for what, key in KEYS:
            with self.subTest(what=what):
                results = guard.findings(f"Here it is: {key} (from the logs)", "the --body text", WINDOWS_HOME, NO_ENV)
                self.assertEqual([f.what for f in results], [what])
                reason = guard.report(results, "this command")
                self.assertNotIn(key, reason)
                self.assertIn(f"{what}, in the --body text, line 1", reason)

    def test_text_that_only_looks_like_a_key_is_not_found(self) -> None:
        for text in ("sk-learn is a library", "the AIza prefix", "ghp_ is a GitHub prefix", "Bearer tokens are short-lived",
                     "Bearer $TOKEN", "eyJ is base64 for {\"", "AKIA plus sixteen characters",
                     "-----BEGIN PUBLIC KEY-----", "a sha: 0123456789abcdef0123456789abcdef01234567"):
            with self.subTest(text=text):
                self.assertEqual(found(text), [])

    def test_the_exact_value_of_a_secret_looking_variable_is_found(self) -> None:
        secret = "made" + "up-" + "Q7x9Lm2Pz4"
        env = {"GEMINI_API_KEY": secret, "SOME_SESSION_ID": "s3ss10n-" + "Ab12Cd34", "EDITOR_NAME": "Q7x9Lm2Pz4" + "made",
               "SSH_AUTH_SOCK": "/tmp/agent-made-up.sock", "SHORT_TOKEN": "abc", "COUNT_TOKEN": "1234567",
               "WORD_TOKEN": "disabled", "DB_PASSWORD": "correct-" + "horse-battery-staple",
               "PIN_PASSWORD": "7392" + "0418553"}
        self.assertEqual(found(f"key={secret}", env=env), ["the value of GEMINI_API_KEY"])
        self.assertEqual(found("id s3ss10n-" + "Ab12Cd34", env=env), ["the value of SOME_SESSION_ID"])
        # A passphrase of plain words, or a long number, is still the secret its name says it is.
        self.assertEqual(found("pw correct-" + "horse-battery-staple", env=env), ["the value of DB_PASSWORD"])
        self.assertEqual(found("pin 7392" + "0418553", env=env), ["the value of PIN_PASSWORD"])
        # A variable whose name doesn't sound secret, or names a place, a short value or one word: none of them count.
        self.assertEqual(found("Q7x9Lm2Pz4" + "made /tmp/agent-made-up.sock abc 1234567 disabled", env=env), [])
        reason = guard.report(guard.findings(secret, "the text", WINDOWS_HOME, env), "this command")
        self.assertNotIn(secret, reason)
        self.assertIn("GEMINI_API_KEY", reason)

    def test_a_bearer_token_of_letters_only_is_found(self) -> None:
        self.assertEqual(found("Authorization: Bearer " + "abcdefghij" * 3), ["a bearer token"])
        self.assertEqual(found("Bearer authentication is used here"), [])

    def test_hide_writes_flagged_text_as_hidden(self) -> None:
        self.assertEqual(guard.hide(f"notes-{GITHUB_TOKEN}.md in C:\\Users\\Pat\\x", WINDOWS_HOME, NO_ENV),
                         "notes-[hidden].md in [hidden]\\x")

    def test_each_finding_names_its_line(self) -> None:
        results = guard.findings(f"one\ntwo C:\\Users\\Pat\nthree {GITHUB_TOKEN}\n", "notes.md", WINDOWS_HOME, NO_ENV)
        self.assertEqual([(f.what, f.line) for f in results], [("the home folder in full", 2), ("a GitHub token", 3)])

    def test_scrub_writes_each_form_of_the_home_folder_as_a_tilde(self) -> None:
        text = "C:\\Users\\Pat\\a, C:/Users/Pat/b, /c/Users/Pat/c, C:\\\\Users\\\\Pat\\\\d, C:\\Users\\Patrick"
        self.assertEqual(guard.scrub(text, WINDOWS_HOME), "~\\a, ~/b, ~/c, ~\\\\d, C:\\Users\\Patrick")
        self.assertEqual(guard.scrub("/Users/pat/notes", MAC_HOME), "~/notes")


def payload(command: str, tool: str = "Bash", cwd: str = ".") -> str:
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": command}, "cwd": cwd})


class HookTests(unittest.TestCase):
    """The agent hook stops a command that would post flagged text to GitHub, and lets the rest run."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="guard-hook-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def hook(self, command: str, agent: str = "claude", tool: str = "Bash", env: dict[str, str] = NO_ENV,
             home: str = WINDOWS_HOME) -> tuple[int, str, str]:
        return guard.run_hook(agent, payload(command, tool, str(self.tmp)), home, env, None)

    def assertStopped(self, command: str, what: str, **kw) -> str:
        code, out, err = self.hook(command, **kw)
        self.assertEqual(code, 2, f"{command!r} wasn't stopped")
        self.assertIn(what, err)
        return err

    def assertRuns(self, command: str, **kw) -> None:
        self.assertEqual(self.hook(command, **kw), (0, "", ""), command)

    def test_a_comment_with_the_home_folder_is_stopped_and_with_a_tilde_runs(self) -> None:
        err = self.assertStopped('gh issue comment 5 --body "The log is in C:\\Users\\Pat\\run.log"',
                                 "the home folder in full, in the --body text")
        self.assertNotIn("C:\\Users\\Pat", err)
        self.assertIn("Write the home folder as ~", err)
        self.assertRuns('gh issue comment 5 --body "The log is in ~/run.log"')

    def test_a_comment_with_a_key_is_stopped_without_printing_it(self) -> None:
        err = self.assertStopped(f"gh pr comment 7 -b 'token {GITHUB_TOKEN}'", "a GitHub token")
        self.assertNotIn(GITHUB_TOKEN, err)

    def test_each_kind_of_post_is_checked(self) -> None:
        for command in (f"gh issue create --title x --body 'C:/Users/Pat/a'",
                        f"gh pr create --fill --body 'C:/Users/Pat/a'",
                        f"gh pr review 3 --approve --body 'C:/Users/Pat/a'",
                        f"gh pr merge 3 --squash --subject 'C:/Users/Pat/a'",
                        f"gh release create v1 --notes 'C:/Users/Pat/a'",
                        f"gh api repos/o/r/issues/1/comments -f body='C:/Users/Pat/a'",
                        f"gh api graphql -F query='C:/Users/Pat/a'",
                        f"git commit -m 'Fix C:/Users/Pat/a'",
                        f"git commit -qam 'Fix C:/Users/Pat/a'",
                        f"git tag -a v1 -m 'C:/Users/Pat/a'",
                        f"/c/Program\\ Files/GitHub\\ CLI/gh.exe issue comment 1 --body 'C:/Users/Pat/a'",
                        f"FOO=1 env gh issue comment 1 --body='C:/Users/Pat/a'",
                        f"cd repo && gh issue comment 1 --body 'C:/Users/Pat/a'",
                        f"bash -c \"gh issue comment 1 --body 'C:/Users/Pat/a'\""):
            with self.subTest(command=command):
                self.assertStopped(command, "the home folder in full")

    def test_options_before_the_command_still_post(self) -> None:
        # Review F1: gh takes its repository option before the command too.
        for command in ("gh -R o/r issue comment 1 --body 'C:/Users/Pat/a'", "gh --repo o/r pr comment 1 -b 'C:/Users/Pat/a'",
                        "gh --repo=o/r issue create --title 'C:/Users/Pat/a'"):
            with self.subTest(command=command):
                self.assertStopped(command, "the home folder in full")

    def test_a_command_whose_output_is_saved_is_still_read(self) -> None:
        # Review F2: a substitution or a PowerShell assignment runs the command inside it.
        for command in ("url=$(gh issue comment 1 --body 'C:/Users/Pat/a')", 'echo "$(gh pr comment 1 -b \'C:/Users/Pat/a\')"',
                        "x=`gh issue comment 1 --body 'C:/Users/Pat/a'`"):
            with self.subTest(command=command):
                self.assertStopped(command, "the home folder in full")
        self.assertStopped("out=$(git push --no-verify origin main)", "skips the check")
        for command in ('$u = gh issue comment 1 --body "C:\\Users\\Pat\\a"', '$u=gh issue comment 1 --body "C:\\Users\\Pat\\a"',
                        '$null = gh issue comment 1 --body "C:\\Users\\Pat\\a"'):
            with self.subTest(command=command):
                self.assertStopped(command, "the home folder in full", tool="PowerShell")
        self.assertStopped("$u = git push --no-verify", "skips the check", tool="PowerShell")

    def test_what_the_shell_writes_out_is_checked_and_what_it_leaves_alone_is_not(self) -> None:
        # Review F3: PowerShell sets $HOME even when the environment has no HOME, and bash writes out a bare ~.
        self.assertStopped('gh issue comment 1 --body "see $HOME/notes"', "the home folder in full", tool="PowerShell")
        self.assertStopped('gh issue comment 1 --body "see ${HOME}/notes"', "the home folder in full")
        self.assertStopped("gh issue comment 1 --body ~/notes", "the home folder in full")
        self.assertStopped("gh issue comment 1 --body=x note=~/notes", "the home folder in full")
        self.assertStopped("gh issue comment 1 --body-file - <<EOF\nsee $HOME/notes\nEOF", "the home folder in full")
        for command in ("gh issue comment 1 --body '~/notes'", 'gh issue comment 1 --body "~/notes"',
                        "gh issue comment 1 --body 'see $HOME/notes'", 'gh issue comment 1 --body "see \\$HOME/notes"',
                        "gh issue comment 1 --body --x=~/notes", "gh issue comment 1 --body-file - <<'EOF'\nsee $HOME/notes\nEOF"):
            with self.subTest(command=command):
                self.assertRuns(command)
        self.assertRuns("gh issue comment 1 --body 'see $HOME/notes'", tool="PowerShell")
        self.assertStopped("gh issue comment 1 --body ~/notes", "the home folder in full", tool="PowerShell")
        # A string PowerShell pipes into the command is what it posts.
        self.assertStopped(f"'token {GITHUB_TOKEN}' | gh issue comment 1 --body-file -", "a GitHub token", tool="PowerShell")
        self.assertStopped(f"$b = 'token {GITHUB_TOKEN}'\n$b | gh issue comment 1 --body-file -", "a GitHub token",
                           tool="PowerShell")

    def test_text_fed_through_a_heredoc_substitution_or_a_powershell_group_is_read(self) -> None:
        (self.tmp / "notes.md").write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")
        for command, tool in (('gh issue comment 1 --body "$(< notes.md)"', "Bash"),
                              ("gh pr create --title t --body \"$(cat <<'EOF'\nThe log is in C:/Users/Pat/a\nEOF\n)\"", "Bash"),
                              ("git commit -m \"$(cat <<'EOF'\nFix C:/Users/Pat/a\nEOF\n)\"", "Bash"),
                              ("gh pr create --title t --body (Get-Content notes.md -Raw)", "PowerShell"),
                              ("gh issue comment 1 --body ('C:\\Users\\Pat' + '\\a')", "PowerShell"),
                              ("$u = (gh issue comment 1 --body 'C:\\Users\\Pat\\a')", "PowerShell")):
            with self.subTest(command=command):
                self.assertStopped(command, "orca-baseline's check stopped", tool=tool)
        self.assertRuns("gh pr create --title t --body \"$(cat <<'EOF'\nThe log is in ~/a\nEOF\n)\"")
        self.assertRuns("gh issue comment 1 --body ('see ~/a')", tool="PowerShell")

    def test_a_file_the_same_command_writes_is_read_as_written(self) -> None:
        # Review F4: a clean draft on disk, written over in the same command before it's posted.
        (self.tmp / "body.md").write_text("A clean draft.\n", encoding="utf-8")
        self.assertStopped(f"cat > body.md <<'EOF'\ntoken {GITHUB_TOKEN}\nEOF\ngh issue comment 1 --body-file body.md",
                           "a GitHub token")
        self.assertStopped(f"echo 'token {GITHUB_TOKEN}' > body.md && gh issue comment 1 --body-file body.md", "a GitHub token")
        self.assertStopped(f"printf 'token %s' {GITHUB_TOKEN} | tee body.md && gh issue comment 1 -F body.md", "a GitHub token")
        self.assertStopped(f"'token {GITHUB_TOKEN}' | Set-Content body.md; gh issue comment 1 --body-file body.md",
                           "a GitHub token", tool="PowerShell")
        self.assertStopped(f"Set-Content -Path body.md -Value 'token {GITHUB_TOKEN}'; gh issue comment 1 --body-file body.md",
                           "a GitHub token", tool="PowerShell")
        err = self.assertStopped("python make_body.py > body.md && gh issue comment 1 --body-file body.md", "can't see")
        self.assertIn("in a command of its own", err)
        self.assertRuns("cat > body.md <<'EOF'\nAll clean.\nEOF\ngh issue comment 1 --body-file body.md")
        (self.tmp / "body.md").write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")
        self.assertRuns("echo 'All clean.' > body.md && gh issue comment 1 --body-file body.md")
        self.assertStopped("echo 'More.' >> body.md && gh issue comment 1 --body-file body.md", "a GitHub token")

    def test_a_file_too_large_to_read_whole_stops_the_post(self) -> None:
        with (self.tmp / "big.md").open("w", encoding="utf-8") as f:
            f.write("x" * (guard.MAX_FILE_BYTES + 10) + f"\ntoken {GITHUB_TOKEN}\n")
        self.assertStopped("gh gist create big.md", "larger than")
        self.assertStopped("gh issue comment 1 --body-file big.md", "larger than")

    def test_a_utf16_file_is_read(self) -> None:
        (self.tmp / "body.md").write_bytes(f"token {GITHUB_TOKEN}\r\n".encode("utf-16"))  # as Windows PowerShell writes it
        self.assertStopped("gh issue comment 1 --body-file body.md", "a GitHub token")

    def test_a_reason_never_shows_what_it_found(self) -> None:
        # Review F5: text that only starts with a dash isn't an option, and a file's name can hold a key.
        for command in (f'gh issue comment 1 --body "- token {GITHUB_TOKEN}"', f'gh issue comment 1 -b "- {GITHUB_TOKEN}"',
                        f"gh api repos/o/r/issues -F '{GITHUB_TOKEN}=x' -f body=C:/Users/Pat/a"):
            with self.subTest(command=command):
                err = self.assertStopped(command, "orca-baseline's check stopped")
                self.assertNotIn(GITHUB_TOKEN, err)
        (self.tmp / f"notes-{GITHUB_TOKEN}.md").write_text("C:\\Users\\Pat\\run.log\n", encoding="utf-8")
        err = self.assertStopped(f"gh issue comment 1 --body-file notes-{GITHUB_TOKEN}.md", "the home folder in full")
        self.assertNotIn(GITHUB_TOKEN, err)
        err = self.assertStopped(f"gh issue comment 1 --body-file missing-{GITHUB_TOKEN}.md", "couldn't read")
        self.assertNotIn(GITHUB_TOKEN, err)

    def test_commands_that_post_nothing_run(self) -> None:
        for command in ("ls C:/Users/Pat", "gh issue view 5 --repo o/r", "gh pr checks 3 --watch",
                        "gh api repos/o/r/pulls/3 --jq .head.sha", "git log -p C:/Users/Pat/repo",
                        "git status", "echo C:/Users/Pat | clip", f"grep {GITHUB_TOKEN} notes.md"):
            with self.subTest(command=command):
                self.assertRuns(command)

    def test_a_body_file_is_read(self) -> None:
        body = self.tmp / "body.md"
        body.write_text(f"Done.\n\nThe key was {GITHUB_TOKEN}\n", encoding="utf-8")
        err = self.assertStopped("gh pr create --title x --body-file body.md", "a GitHub token, in the --body-file file, body.md, line 3")
        self.assertNotIn(str(self.tmp), err)
        body.write_text("Done, see ~/notes.\n", encoding="utf-8")
        self.assertRuns("gh pr create --title x --body-file body.md")
        self.assertRuns(f"gh api repos/o/r/issues/1/comments -F body=@{body.as_posix()}")

    def test_a_file_written_in_the_same_command_is_read_from_its_heredoc(self) -> None:
        self.assertStopped("cat > note.md <<'EOF'\nThe log is in C:\\Users\\Pat\\run.log\nEOF\n"
                           "gh issue comment 1 --body-file note.md", "the home folder in full")
        self.assertRuns("cat > note.md <<'EOF'\nThe log is in ~/run.log\nEOF\ngh issue comment 1 --body-file note.md")

    def test_a_file_that_cant_be_read_stops_the_post(self) -> None:
        err = self.assertStopped("gh issue comment 1 --body-file missing.md", "couldn't read")
        self.assertIn("missing.md", err)

    def test_stdin_from_a_heredoc_a_pipe_or_a_redirect_is_read(self) -> None:
        notes = self.tmp / "notes.md"
        notes.write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")
        for command in (f"gh issue comment 1 --body-file - <<'EOF'\ntoken {GITHUB_TOKEN}\nEOF",
                        "cat notes.md | gh issue comment 1 --body-file -",
                        "gh issue comment 1 --body-file - < notes.md",
                        f"echo 'token {GITHUB_TOKEN}' | gh api repos/o/r/issues/1/comments -F body=@-",
                        'gh issue comment 1 --body "$(cat notes.md)"',
                        f"git commit -F - <<'EOF'\nFix\n\n{GITHUB_TOKEN}\nEOF"):
            with self.subTest(command=command):
                self.assertStopped(command, "a GitHub token")

    def test_a_variable_the_shell_would_write_out_is_checked(self) -> None:
        env = {"HOME": WINDOWS_HOME, "GEMINI_API_KEY": "made" + "up-" + "Q7x9Lm2Pz4"}
        self.assertStopped('gh issue comment 1 --body "see $HOME/notes"', "the home folder in full", env=env)
        self.assertStopped('gh issue comment 1 --body "key $GEMINI_API_KEY"', "the value of GEMINI_API_KEY", env=env)
        self.assertRuns('gh issue comment 1 --body "name the variable: GEMINI_API_KEY"', env=env)

    def test_text_built_by_printf_or_set_in_a_variable_first_is_checked(self) -> None:
        # The live check on Windows: a token built with printf, so the command never spells it out, got through.
        for command in ("gh issue comment 9 --body \"token $(printf 'gh%s_%s' p A1b2C3A1b2C3A1b2C3A1b2C3A1b2C3A1b2C3)\"",
                        "printf 'gh%s_%s' p A1b2C3A1b2C3A1b2C3A1b2C3A1b2C3A1b2C3 | gh issue comment 9 --body-file -",
                        f"body='token {GITHUB_TOKEN}'; gh issue comment 9 --body \"$body\"",
                        f"export BODY='token {GITHUB_TOKEN}' && gh issue comment 9 --body \"$BODY\"",
                        "notes=$(cat notes.md)\ngh issue comment 9 --body \"$notes\"",
                        "f=notes.md; gh issue comment 9 --body-file \"$f\""):
            with self.subTest(command=command):
                (self.tmp / "notes.md").write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")
                self.assertStopped(command, "a GitHub token")
        self.assertStopped(f"$body = 'token {GITHUB_TOKEN}'\ngh issue comment 9 --body $body", "a GitHub token",
                           tool="PowerShell")
        self.assertStopped(f"$env:BODY='token {GITHUB_TOKEN}'; gh issue comment 9 --body \"$env:BODY\"", "a GitHub token",
                           tool="PowerShell")
        self.assertRuns("body='see ~/notes'; gh issue comment 9 --body \"$body\"")
        self.assertEqual(guard.printf_text(["%s-%s|", "a", "b", "c"]), "a-b|c-|")
        self.assertEqual(guard.printf_text(["100%% done\\n"]), "100% done\n")

    def test_a_command_the_hook_cant_read_is_checked_whole(self) -> None:
        self.assertStopped("gh issue comment 1 --body 'C:/Users/Pat/a", "the home folder in full")  # unclosed quote
        self.assertRuns("gh issue comment 1 --body 'unclosed")

    def test_git_push_no_verify_and_a_changed_hooks_path_are_stopped(self) -> None:
        for command in ("git push --no-verify", "git push --no-ver origin main", "git push origin main --no-verify",
                        "git -c core.hooksPath=/dev/null push", "git -c core.hookspath= push origin main"):
            with self.subTest(command=command):
                self.assertStopped(command, "skips the check")

    def test_powershell_commands_are_read_as_powershell(self) -> None:
        self.assertStopped('gh issue comment 5 --body "The log is in C:\\Users\\Pat\\run.log"', "the home folder in full",
                           agent="codex")
        self.assertStopped("& 'C:\\Program Files\\GitHub CLI\\gh.exe' issue comment 1 --body \"C:\\Users\\Pat\\a\"",
                           "the home folder in full", tool="PowerShell")
        self.assertStopped("gh issue comment 1 --body @\"\nThe log is in C:\\Users\\Pat\\run.log\n\"@",
                           "the home folder in full", tool="PowerShell")
        self.assertStopped("gh issue comment 1 --body \"key $env:GEMINI_API_KEY\"", "the value of GEMINI_API_KEY",
                           tool="PowerShell", env={"GEMINI_API_KEY": "made" + "up-" + "Q7x9Lm2Pz4"})
        self.assertRuns("gh issue comment 1 --body \"see ~\\notes\"", tool="PowerShell")

    def test_antigravity_gets_a_deny_decision(self) -> None:
        call = {"hookEventName": "PreToolUse", "cwd": str(self.tmp),
                "toolCall": {"id": "1", "name": "run_command",
                             "args": {"CommandLine": f"gh issue comment 1 --body '{GITHUB_TOKEN}'", "Cwd": str(self.tmp)}}}
        code, out, err = guard.run_hook("antigravity", json.dumps(call), WINDOWS_HOME, NO_ENV, None)
        self.assertEqual((code, err), (0, ""))
        decision = json.loads(out)
        self.assertEqual(decision["decision"], "deny")
        self.assertIn("a GitHub token", decision["reason"])
        self.assertNotIn(GITHUB_TOKEN, out)
        call["toolCall"]["args"]["CommandLine"] = "gh issue comment 1 --body 'see ~/notes'"
        self.assertEqual(guard.run_hook("antigravity", json.dumps(call), WINDOWS_HOME, NO_ENV, None), (0, "", ""))

    def test_a_github_tool_is_checked_whatever_its_arguments_are_called(self) -> None:
        call = json.dumps({"tool_name": "mcp__github__add_issue_comment",
                           "tool_input": {"owner": "o", "repo": "r", "issue_number": 1, "body": f"key {GITHUB_TOKEN}"}})
        code, _, err = guard.run_hook("claude", call, WINDOWS_HOME, NO_ENV, None)
        self.assertEqual(code, 2)
        self.assertIn("a GitHub token, in the mcp__github__add_issue_comment call", err)
        call = json.dumps({"tool_name": "mcp__github__add_issue_comment", "tool_input": {"body": "see ~/notes"}})
        self.assertEqual(guard.run_hook("claude", call, WINDOWS_HOME, NO_ENV, None), (0, "", ""))

    def test_a_shell_tool_by_another_name_or_with_its_command_as_words_is_checked(self) -> None:
        for tool_input in ({"command": ["bash", "-lc", f"gh issue comment 1 --body 'key {GITHUB_TOKEN}'"]},
                           {"command": ["gh", "issue", "comment", "1", "--body", f"key {GITHUB_TOKEN}"]},
                           {"cmd": f"gh issue comment 1 --body 'key {GITHUB_TOKEN}'"}):
            with self.subTest(tool_input=tool_input):
                call = json.dumps({"tool_name": "some_new_shell", "tool_input": tool_input})
                self.assertEqual(guard.run_hook("codex", call, WINDOWS_HOME, NO_ENV, None)[0], 2)

    def test_other_tools_and_bad_input_are_let_through(self) -> None:
        for stdin in ("", "not json", "[]", json.dumps({"tool_name": "Write",
                                                        "tool_input": {"content": "C:\\Users\\Pat " + GITHUB_TOKEN}})):
            with self.subTest(stdin=stdin):
                self.assertEqual(guard.run_hook("claude", stdin, WINDOWS_HOME, NO_ENV, None), (0, "", ""))

    def test_the_hook_runs_as_a_command(self) -> None:
        # As an agent runs it: the tool call as JSON on stdin, the reason on stderr and exit code 2.
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "guard.py"), "hook", "--agent", "claude"],
                                input=payload(f"gh issue comment 1 --body 'key {GITHUB_TOKEN}'"), capture_output=True,
                                text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("a GitHub token", result.stderr)
        self.assertNotIn(GITHUB_TOKEN, result.stderr + result.stdout)


@unittest.skipIf(shutil.which("git") is None, "git isn't on PATH")
class PushTests(unittest.TestCase):
    """What a push would send: each commit's message and the lines it adds, but not what the remote already has."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="guard-push-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        config = self.tmp / "gitconfig"
        config.write_text("[user]\n\tname = Made Up\n\temail = made-up@example.invalid\n[commit]\n\tgpgsign = false\n"
                          "[init]\n\tdefaultBranch = main\n", encoding="utf-8")
        patch = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"})
        patch.start()
        self.addCleanup(patch.stop)
        self.remote, self.work = self.tmp / "remote.git", self.tmp / "work"
        self.git("init", "-q", "--bare", str(self.remote), cwd=self.tmp)
        self.git("init", "-q", str(self.work), cwd=self.tmp)
        self.git("remote", "add", "origin", str(self.remote))

    def git(self, *args: str, cwd: Path | None = None) -> str:
        result = subprocess.run(["git", *args], cwd=cwd or self.work, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self, name: str, text: str, message: str = "Add a file") -> str:
        (self.work / name).write_text(text, encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def lines(self, ref: str = "refs/heads/main") -> list[str]:
        sha = self.git("rev-parse", "HEAD")
        return [f"{ref} {sha} {ref} {'0' * 40}"]

    def test_the_lines_a_commit_adds_and_its_message_are_checked(self) -> None:
        self.commit("a.md", "one\ntwo\n")
        sha = self.commit("b.md", f"one\n\ntoken {GITHUB_TOKEN}\n", message="Note C:\\Users\\Pat\\run.log")
        results = guard.pre_push(str(self.work), "origin", self.lines(), WINDOWS_HOME, NO_ENV)
        self.assertEqual([str(f) for f in results], [f"the home folder in full, in commit {sha[:7]}'s message, line 1",
                                                     f"a GitHub token, in commit {sha[:7]}, b.md, line 3"])
        self.assertNotIn(GITHUB_TOKEN, guard.report(results, "this push"))

    def test_a_line_a_commit_takes_out_is_not_checked(self) -> None:
        self.commit("a.md", "C:\\Users\\Pat\\run.log\n")
        self.git("push", "-q", "--no-verify", "origin", "main")
        self.git("fetch", "-q", "origin")
        self.commit("a.md", "~\\run.log\n")
        self.assertEqual(guard.pre_push(str(self.work), "origin", self.lines(), WINDOWS_HOME, NO_ENV), [])

    def test_commits_the_remote_already_has_are_not_checked(self) -> None:
        self.commit("a.md", f"token {GITHUB_TOKEN}\n")
        self.git("push", "-q", "--no-verify", "origin", "main")
        self.git("fetch", "-q", "origin")
        self.commit("b.md", "clean\n")
        self.assertEqual(guard.pre_push(str(self.work), "origin", self.lines(), WINDOWS_HOME, NO_ENV), [])
        # A push to a remote that has none of them, such as a new public one, checks them all.
        self.git("remote", "add", "public", str(self.tmp / "public.git"))
        self.assertEqual(len(guard.pre_push(str(self.work), "public", self.lines(), WINDOWS_HOME, NO_ENV)), 1)

    def test_a_deletion_sends_nothing(self) -> None:
        self.commit("a.md", f"token {GITHUB_TOKEN}\n")
        lines = [f"(delete) {'0' * 40} refs/heads/old {'1' * 40}"]
        self.assertEqual(guard.pre_push(str(self.work), "origin", lines, WINDOWS_HOME, NO_ENV), [])

    def test_an_annotated_tags_message_is_checked(self) -> None:
        self.commit("a.md", "clean\n")
        self.git("tag", "-a", "v1", "-m", f"Release, token {GITHUB_TOKEN}")
        tag = self.git("rev-parse", "v1")
        lines = [f"refs/tags/v1 {tag} refs/tags/v1 {'0' * 40}"]
        self.assertEqual([f.what for f in guard.pre_push(str(self.work), "origin", lines, WINDOWS_HOME, NO_ENV)],
                         ["a GitHub token"])

    def test_the_agent_hook_checks_what_git_push_would_send(self) -> None:
        self.commit("a.md", f"token {GITHUB_TOKEN}\n")
        call = payload("git push -u origin main", cwd=str(self.work))
        code, _, err = guard.run_hook("claude", call, WINDOWS_HOME, NO_ENV, None)
        self.assertEqual(code, 2, err)
        self.assertIn("a GitHub token, in commit", err)
        for command in ("git push", "git push origin HEAD", "git push --all origin", f"git -C {self.work.as_posix()} push"):
            with self.subTest(command=command):
                self.assertEqual(guard.run_hook("claude", payload(command, cwd=str(self.work)), WINDOWS_HOME, NO_ENV,
                                                None)[0], 2)
        self.assertEqual(guard.run_hook("claude", payload("git push origin --delete old", cwd=str(self.work)),
                                        WINDOWS_HOME, NO_ENV, None), (0, "", ""))

    def test_the_agent_hook_leaves_a_push_to_git_when_gits_hook_checks_it(self) -> None:
        self.commit("a.md", f"token {GITHUB_TOKEN}\n")
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        (hooks / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
        call = payload("git push origin main", cwd=str(self.work))
        self.assertEqual(guard.run_hook("claude", call, WINDOWS_HOME, NO_ENV, hooks)[0], 2)  # the path isn't set
        self.git("config", "core.hooksPath", hooks.as_posix())
        self.assertEqual(guard.run_hook("claude", call, WINDOWS_HOME, NO_ENV, hooks), (0, "", ""))
        # A repository whose own setting points elsewhere, as Husky's does, gets the hook's check instead.
        self.git("config", "core.hooksPath", ".husky")
        self.assertEqual(guard.run_hook("claude", call, WINDOWS_HOME, NO_ENV, hooks)[0], 2)

    def test_a_utf16_file_and_a_files_name_are_checked(self) -> None:
        # Review F6: Git counts a UTF-16 file as binary, and a file's name is sent too.
        (self.work / "log.txt").write_bytes(f"token {GITHUB_TOKEN}\r\n".encode("utf-16"))
        (self.work / f"key-{GITHUB_TOKEN}.txt").write_text("clean\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Add logs")
        results = guard.pre_push(str(self.work), "origin", self.lines(), WINDOWS_HOME, NO_ENV)
        sha = self.git("rev-parse", "--short=7", "HEAD")
        self.assertEqual(sorted(str(f) for f in results), [f"a GitHub token, in commit {sha}, log.txt, line 1",
                                                           f"a GitHub token, in the name of a file in commit {sha}"])
        self.assertNotIn(GITHUB_TOKEN, guard.report(results, "this push"))
        (self.work / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00" + GITHUB_TOKEN.encode())
        self.git("rm", "-q", "--cached", "log.txt", f"key-{GITHUB_TOKEN}.txt")
        self.git("add", "image.png")
        self.git("commit", "-q", "-m", "Swap the logs for an image")
        lines = self.lines()
        self.assertEqual(len(guard.pre_push(str(self.work), "origin", lines, WINDOWS_HOME, NO_ENV)), 2)  # the first commit's

    def test_a_push_to_a_new_address_checks_what_another_remote_has(self) -> None:
        # Review F7: commits fetched from one remote are new to a repository pushed to by its address.
        other = self.tmp / "other"
        self.git("init", "-q", str(other), cwd=self.tmp)
        self.git("commit", "-q", "--allow-empty", "-m", f"token {GITHUB_TOKEN}", cwd=other)
        self.git("remote", "add", "upstream", str(other))
        self.git("fetch", "-q", "upstream")
        self.git("checkout", "-q", "-b", "main", "upstream/main")
        fresh = self.tmp / "fresh.git"
        self.git("init", "-q", "--bare", str(fresh), cwd=self.tmp)
        self.assertEqual([f.what for f in guard.pre_push(str(self.work), str(fresh), self.lines(), WINDOWS_HOME, NO_ENV)],
                         ["a GitHub token"])
        code, _, err = guard.run_hook("claude", payload(f"git push {fresh.as_posix()} main", cwd=str(self.work)),
                                      WINDOWS_HOME, NO_ENV, None)
        self.assertEqual(code, 2, err)
        # Pushed back to where it came from, by name or by address, it sends nothing new.
        self.assertEqual(guard.pre_push(str(self.work), "upstream", self.lines(), WINDOWS_HOME, NO_ENV), [])
        self.assertEqual(guard.pre_push(str(self.work), str(other), self.lines(), WINDOWS_HOME, NO_ENV), [])

    def test_a_commit_made_in_the_same_command_as_the_push_is_checked(self) -> None:
        # Review F8: where Git's hook doesn't run, as with a repository's own hooks path, the agent hook reads what
        # the commit will hold before either runs.
        self.commit("a.md", "clean\n")
        (self.work / "staged.md").write_text(f"token {GITHUB_TOKEN}\n", encoding="utf-8")
        self.git("add", "staged.md")
        for command in ("git commit -m 'Add notes' && git push origin main", "git commit -qm x; git push"):
            with self.subTest(command=command):
                code, _, err = guard.run_hook("claude", payload(command, cwd=str(self.work)), WINDOWS_HOME, NO_ENV, None)
                self.assertEqual(code, 2, err)
                self.assertIn("a GitHub token, in the changes it commits, staged.md, line 1", err)
        self.git("rm", "-q", "--cached", "staged.md")
        command = "git add -A && git commit -m 'Add notes' && git push origin main"
        code, _, err = guard.run_hook("claude", payload(command, cwd=str(self.work)), WINDOWS_HOME, NO_ENV, None)
        self.assertEqual(code, 2, err)
        self.assertIn("a GitHub token, in the changes it commits, staged.md", err)
        (self.work / "staged.md").unlink()
        self.git("push", "-q", "--no-verify", "origin", "main")
        self.git("fetch", "-q", "origin")
        self.assertEqual(guard.run_hook("claude", payload(command, cwd=str(self.work)), WINDOWS_HOME, NO_ENV, None),
                         (0, "", ""))

    def test_pre_push_runs_as_gits_hook(self) -> None:
        self.commit("a.md", f"token {GITHUB_TOKEN}\n")
        result = subprocess.run([sys.executable, str(ROOT / "scripts" / "guard.py"), "pre-push", "origin", "url"],
                                input="\n".join(self.lines()) + "\n", cwd=self.work, capture_output=True, text=True,
                                encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 1)
        self.assertIn("orca-baseline's check stopped this push", result.stderr)
        self.assertNotIn(GITHUB_TOKEN, result.stderr)


if __name__ == "__main__":
    unittest.main()
