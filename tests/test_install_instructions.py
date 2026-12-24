"""Tests for how scripts/install_skills.py puts the Talking to the owner section into each tool's global instructions.

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

Each test gives the installer a throwaway home folder, so nothing outside it changes.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("install_skills", ROOT / "scripts" / "install_skills.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

SECTION_TEXT = "# Talking to the owner\n\nBefore you send a message, check it.\n\n- Big picture first.\n"
CLAUDE_RULES = "# Global Claude Code Instructions\n\n## Tool Selection\n\nPrefer the CLI.\n"
CODEX_RULES = "# Global Codex Instructions\n\n## Tool Selection\n\nPrefer the CLI.\n"


def read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as f:
        return f.read()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(text)


class InstructionCase(unittest.TestCase):
    """A throwaway home with Claude Code and Codex installed, and a section file."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="install-instructions-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.claude = self.home / ".claude" / "CLAUDE.md"
        self.codex = self.home / ".codex" / "AGENTS.md"
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".codex").mkdir(parents=True)
        self.section = self.tmp / "checkout" / "talking-to-the-owner.md"
        write(self.section, SECTION_TEXT)
        self.profiles = self.tmp / "orca" / "claude-profiles"
        self.on_path: dict[str, str] = {}
        env ={k: v for k, v in os.environ.items() if k != "CODEX_HOME"}
        for patch in (
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(installer, "SECTION", self.section),
            # These tests cover the mechanics with one section; RuleSectionTests covers the second.
            mock.patch.object(installer, "SECTIONS", (installer.OWNER,)),
            # The check's hooks have their own tests, in test_install_guard.py.
            mock.patch.object(installer, "install_guard", return_value=0),
            mock.patch.object(installer, "uninstall_guard", return_value=0),
            mock.patch.object(installer, "guard_report", return_value=([], [])),
            mock.patch.object(installer, "linked_worktree", return_value=(False, None)),
            mock.patch.object(installer, "orca_profiles_root", return_value=self.profiles),
            mock.patch.object(os.path, "expanduser", side_effect=self.expanduser),
            # No tool counts as installed through PATH unless a test says so.
            mock.patch.object(installer.shutil, "which", side_effect=lambda name: self.on_path.get(name)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def expanduser(self, path: str) -> str:
        return str(self.home) + path[1:] if path.startswith("~") else path

    def install(self, dry_run: bool = False) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            problems = installer.install_instructions(dry_run)
        return problems, out.getvalue()

    def report(self) -> list[tuple[bool, str]]:
        return installer.instruction_report()[0]

    def import_line(self) -> str:
        return "@" + self.section.as_posix().replace(" ", "\\ ")


class InstructionTests(InstructionCase):
    def test_install_adds_the_section_and_leaves_the_rest_of_each_file_unchanged(self) -> None:
        write(self.claude, CLAUDE_RULES)
        write(self.codex, CODEX_RULES)
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        claude, codex = read(self.claude), read(self.codex)
        self.assertTrue(claude.startswith(CLAUDE_RULES), claude)
        self.assertTrue(codex.startswith(CODEX_RULES), codex)
        self.assertIn("\n" + self.import_line() + "\n", claude)
        self.assertNotIn("Big picture first", claude)  # Claude imports the file rather than copying it.
        self.assertIn(SECTION_TEXT.strip(), codex)  # Codex can't import a file, so it gets the text.
        self.assertEqual(installer.without_block(claude), CLAUDE_RULES)
        self.assertEqual(installer.without_block(codex), CODEX_RULES)

    def test_a_second_run_changes_nothing(self) -> None:
        write(self.claude, CLAUDE_RULES)
        write(self.codex, CODEX_RULES)
        self.install()
        before = (read(self.claude), read(self.codex), self.claude.stat().st_mtime_ns, self.codex.stat().st_mtime_ns)
        problems, out = self.install()
        after = (read(self.claude), read(self.codex), self.claude.stat().st_mtime_ns, self.codex.stat().st_mtime_ns)
        self.assertEqual(problems, 0)
        self.assertEqual(before, after)
        self.assertIn("ok        claude instructions:", out)
        self.assertIn("ok        codex instructions:", out)

    def test_a_dry_run_reports_the_plan_and_writes_nothing(self) -> None:
        write(self.claude, CLAUDE_RULES)
        problems, out = self.install(dry_run=True)
        self.assertEqual(problems, 0)
        self.assertEqual(read(self.claude), CLAUDE_RULES)
        self.assertFalse(self.codex.exists())
        self.assertIn("add       claude instructions:", out)
        self.assertIn("add       codex instructions:", out)

    def test_an_out_of_date_block_is_replaced_in_place(self) -> None:
        write(self.claude, CLAUDE_RULES)
        write(self.codex, CODEX_RULES)
        self.install()
        trailing = "\n## Added later by hand\n\nKeep this.\n"
        write(self.codex, read(self.codex) + trailing)
        write(self.section, SECTION_TEXT + "- Ask once.\n")
        self.assertIn((False, f"codex instructions: {self.codex} holds an out-of-date copy of the section; run the installer"),
                      self.report())
        problems, out = self.install()
        codex = read(self.codex)
        self.assertEqual(problems, 0)
        self.assertIn("update    codex instructions:", out)
        self.assertTrue(codex.startswith(CODEX_RULES))
        self.assertTrue(codex.endswith(trailing))
        self.assertIn("- Ask once.", codex)
        self.assertEqual(codex.count("Big picture first"), 1)

    def test_windows_line_endings_are_kept(self) -> None:
        crlf = CODEX_RULES.replace("\n", "\r\n")
        write(self.codex, crlf)
        self.install()
        codex = read(self.codex)
        self.assertTrue(codex.startswith(crlf))
        self.assertNotIn("\n", codex.replace("\r\n", ""))  # No bare LF was added.

    def test_missing_files_are_created_only_for_installed_tools(self) -> None:
        (self.home / ".codex").rmdir()
        problems, out = self.install()
        self.assertEqual(problems, 0)
        self.assertEqual(read(self.claude).strip().splitlines()[1], self.import_line())
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".gemini").exists())
        self.assertIn("skipped   codex instructions: not installed on this machine", out)
        self.assertIn("skipped   antigravity instructions: not installed on this machine", out)
        self.assertEqual(installer.instruction_report()[1], [("codex instructions", "not installed on this machine"),
                                                              ("antigravity instructions", "not installed on this machine")])

    def test_antigravity_gets_a_copy_in_its_gemini_md(self) -> None:
        # Antigravity shows an @path line as text rather than loading the file, so it gets the section's text.
        # Orca copies ~/.gemini/GEMINI.md into the home of each Antigravity chat it starts.
        gemini = self.home / ".gemini" / "GEMINI.md"
        rules = "# Antigravity rules\n\nPrefer the CLI.\n"
        write(gemini, rules)
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertIn(f"add       antigravity instructions: {gemini}", out)
        text = read(gemini)
        self.assertTrue(text.startswith(rules), text)
        self.assertIn(SECTION_TEXT.strip(), text)
        self.assertNotIn(self.import_line(), text)
        self.assertIn((True, f"antigravity instructions: {gemini} holds the current section"), self.report())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(installer.uninstall_instructions(dry_run=False), 0)
        self.assertIn(f"remove    antigravity instructions: {gemini}", out.getvalue())
        self.assertEqual(read(gemini), rules)

    def test_agy_on_path_gets_its_skills_and_section_before_its_first_launch(self) -> None:
        self.on_path["agy"] = "/usr/local/bin/agy"
        out = io.StringIO()
        with (contextlib.redirect_stdout(out), mock.patch.object(installer, "orca_detected", return_value=False),
              mock.patch.object(installer.sys, "argv", ["install_skills.py"])):
            result = installer.main()
        self.assertEqual(result, 0, out.getvalue())
        for skill in installer.skill_dirs():
            self.assertTrue(installer.resolves_to(self.home / ".gemini" / "config" / "skills" / skill.name, skill))
        self.assertIn(SECTION_TEXT.strip(), read(self.home / ".gemini" / "GEMINI.md"))
        self.assertIn(f"ok        antigravity instructions: {self.home / '.gemini' / 'GEMINI.md'} holds the current section",
                      out.getvalue())

    def test_an_override_and_the_real_codex_home_get_the_section_too(self) -> None:
        other = self.tmp / "codex-home"
        write(other / "AGENTS.override.md", "Override rules.\n")
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(other)}):
            problems, out = self.install()
            self.assertEqual(problems, 0, out)
            # Codex reads the override when it has content, so it gets the section, after its own rules.
            override = read(other / "AGENTS.override.md")
            self.assertTrue(override.startswith("Override rules.\n"), override)
            self.assertIn("Big picture first", override)
            # AGENTS.md beside it, and the real ~/.codex/AGENTS.md that Orca copies to managed accounts.
            self.assertIn("Big picture first", read(other / "AGENTS.md"))
            self.assertIn("Big picture first", read(self.codex))
            self.assertTrue(all(ok for ok, _ in self.report()), self.report())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(installer.uninstall_instructions(dry_run=False), 0)
            self.assertEqual(read(other / "AGENTS.override.md"), "Override rules.\n")
            self.assertNotIn("Big picture first", read(other / "AGENTS.md") + read(self.codex))
        write(other / "AGENTS.override.md", " \n")
        self.assertIsNone(installer.codex_override(other))  # Codex skips an empty override.

    def test_a_write_that_fails_leaves_the_original_file(self) -> None:
        write(self.claude, CLAUDE_RULES)
        with mock.patch.object(installer, "replace_file", side_effect=OSError("disk full")):
            problems, out = self.install()
        self.assertEqual(problems, 2, out)
        self.assertIn("conflict  claude instructions:", out)
        self.assertEqual(read(self.claude), CLAUDE_RULES)
        self.assertFalse(self.codex.exists())
        leftovers = [p.name for p in (self.home / ".claude").iterdir()] + [p.name for p in (self.home / ".codex").iterdir()]
        self.assertEqual(leftovers, ["CLAUDE.md"])  # No temporary file is left behind.

    def test_a_file_named_like_a_temporary_file_is_left_alone(self) -> None:
        write(self.claude, CLAUDE_RULES)
        bystanders = [self.claude.with_name(f"CLAUDE.md.orca-baseline-{os.getpid()}.tmp"), self.claude.with_name(".CLAUDE.md.tmp")]
        for path in bystanders:
            write(path, "someone else's file\n")
        self.install()
        for path in bystanders:
            self.assertEqual(read(path), "someone else's file\n")
        self.assertIn(self.import_line(), read(self.claude))

    @unittest.skipUnless(os.name == "nt", "NTFS named streams exist only on Windows")
    def test_an_update_keeps_a_windows_files_other_data_streams(self) -> None:
        write(self.claude, CLAUDE_RULES)
        with open(str(self.claude) + ":note", "w", encoding="utf-8") as f:
            f.write("a note kept in a named stream\n")
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertIn(self.import_line(), read(self.claude))
        with open(str(self.claude) + ":note", encoding="utf-8") as f:
            self.assertEqual(f.read(), "a note kept in a named stream\n")

    def test_a_linked_instructions_file_stays_a_link(self) -> None:
        real = self.tmp / "dotfiles" / "CLAUDE.md"
        write(real, CLAUDE_RULES)
        try:
            self.claude.symlink_to(real)
        except OSError:
            self.skipTest("this host can't create a symlink without extra rights")
        self.install()
        self.assertTrue(self.claude.is_symlink())
        self.assertIn(self.import_line(), read(real))

    def test_a_tool_on_path_counts_as_installed_before_its_first_launch(self) -> None:
        (self.home / ".codex").rmdir()
        self.on_path["codex"] = "/usr/local/bin/codex"
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertIn("Big picture first", read(self.codex))

    def test_a_file_that_ends_inside_a_code_block_is_reported(self) -> None:
        unclosed = CLAUDE_RULES + "\n```sh\necho example\n"
        write(self.claude, unclosed)
        problems, out = self.install()
        self.assertEqual(problems, 1, out)
        self.assertIn("code block", out)
        self.assertEqual(read(self.claude), unclosed)
        # A block that already sits inside a code block fails the check, because Claude reads it as code.
        write(self.claude, CLAUDE_RULES + "\n```\n" + installer.with_block("", self.import_line()) + "```\n")
        ok, label = installer.holds_section("claude", self.claude, self.import_line())
        self.assertFalse(ok)
        self.assertIn("code block", label)

    @unittest.skipUnless(os.name == "nt", "ReplaceFileW is a Windows call")
    def test_a_failed_windows_swap_never_loses_the_text(self) -> None:
        target, new = self.tmp / "target.md", self.tmp / "new.md"

        def fake_kernel32(lose_original: bool):
            class ReplaceFileW:
                argtypes = restype = None

                def __call__(self, replaced, replacement, *rest):
                    if lose_original:
                        os.remove(replaced)  # As in ERROR_UNABLE_TO_MOVE_REPLACEMENT without a backup name.
                    return 0

            kernel32 = mock.Mock()
            kernel32.ReplaceFileW = ReplaceFileW()
            return kernel32

        write(target, "original\n")
        write(new, "original\nplus the block\n")
        with mock.patch.object(installer.ctypes, "WinDLL", return_value=fake_kernel32(lose_original=False)):
            with self.assertRaises(OSError):
                installer.replace_file(new, target)
        self.assertEqual(read(target), "original\n")
        with mock.patch.object(installer.ctypes, "WinDLL", return_value=fake_kernel32(lose_original=True)):
            installer.replace_file(new, target)
        self.assertEqual(read(target), "original\nplus the block\n")
        self.assertFalse(new.exists())

    def test_code_fences_follow_their_markdown_length_rules(self) -> None:
        # A four-backtick example holds a three-backtick line as content, so it's still open at the end.
        open_example = CLAUDE_RULES + "\n````md\n```sh\necho inner\n```\n"
        write(self.claude, open_example)
        problems, out = self.install()
        self.assertEqual(problems, 1, out)
        self.assertEqual(read(self.claude), open_example)
        # Closed by four backticks, it's complete, so the block goes after it.
        write(self.claude, open_example + "````\n")
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertTrue(installer.holds_section("claude", self.claude, self.import_line())[0])
        # A tilde fence isn't closed by backticks, and a closing fence can't carry an info string.
        self.assertTrue(installer.in_code_block(["~~~\n", "```\n", "x\n"], 3))
        self.assertTrue(installer.in_code_block(["```\n", "``` sh\n", "x\n"], 3))
        self.assertFalse(installer.in_code_block(["```\n", "x\n", "  ```\n"], 3))

    def test_a_profile_import_inside_a_code_block_doesnt_count(self) -> None:
        self.install()
        profile = self.profiles / "a" / "home" / "CLAUDE.md"
        write(profile, "```md\n@~/.claude/CLAUDE.md\n```\n")
        self.assertIn((False, f"orca claude profile: {profile} doesn't load {self.claude} or the section"), self.report())

    def test_a_missing_section_file_is_reported(self) -> None:
        (self.home / ".codex").rmdir()
        self.install()
        self.section.unlink()
        self.assertIn((False, f"claude instructions: the section file {self.section} is missing"), self.report())
        problems, out = self.install()
        self.assertEqual(problems, 1, out)
        self.assertIn("is missing", out)

    def test_uninstall_fails_on_broken_markers(self) -> None:
        broken = CLAUDE_RULES + "\n" + installer.BEGIN + "\nhalf a block\n"
        write(self.claude, broken)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = installer.uninstall_instructions(dry_run=False)
        self.assertEqual(result, 1)
        self.assertEqual(read(self.claude), broken)

    def test_a_first_install_before_claudes_first_launch_needs_one_run(self) -> None:
        (self.home / ".claude").rmdir()
        (self.home / ".codex").rmdir()
        self.on_path["claude"] = "/usr/local/bin/claude"
        out = io.StringIO()
        with (contextlib.redirect_stdout(out), mock.patch.object(installer, "orca_detected", return_value=False),
              mock.patch.object(installer.sys, "argv", ["install_skills.py"])):
            result = installer.main()
        self.assertEqual(result, 0, out.getvalue())
        for skill in installer.skill_dirs():
            self.assertTrue(installer.resolves_to(self.home / ".claude" / "skills" / skill.name, skill))
        self.assertIn(self.import_line(), read(self.claude))

    def test_registering_a_tool_is_enough_to_install_and_check_it(self) -> None:
        rules = self.home / ".newtool" / "RULES.md"
        (self.home / ".newtool").mkdir()
        tools = installer.instruction_tools()
        tools["newtool"] = (self.home / ".newtool", "newtool", rules, "import")
        with mock.patch.object(installer, "instruction_tools", return_value=tools):
            problems, out = self.install()
            self.assertEqual(problems, 0, out)
            self.assertIn(self.import_line(), read(rules))
            self.assertIn((True, f"newtool instructions: {rules} loads {self.section}"), self.report())

    def test_a_path_with_a_space_is_escaped_for_claude(self) -> None:
        spaced = self.tmp / "my checkout" / "talking-to-the-owner.md"
        write(spaced, SECTION_TEXT)
        with mock.patch.object(installer, "SECTION", spaced):
            self.install()
        self.assertIn("/my\\ checkout/talking-to-the-owner.md", read(self.claude))

    def test_broken_markers_are_reported_and_the_file_is_left_alone(self) -> None:
        broken = CODEX_RULES + "\n" + installer.BEGIN + "\nhalf a block\n"
        write(self.codex, broken)
        problems, out = self.install()
        self.assertEqual(problems, 1)
        self.assertEqual(read(self.codex), broken)
        self.assertIn("conflict  codex instructions:", out)
        self.assertIn("fix them by hand", out)

    def test_check_fails_until_both_files_hold_the_current_section(self) -> None:
        write(self.claude, CLAUDE_RULES)
        report = self.report()
        self.assertIn((False, f"claude instructions: {self.claude} doesn't load the section; run the installer"), report)
        self.assertIn((False, f"codex instructions: {self.codex} doesn't exist; run the installer"), report)
        self.install()
        self.assertTrue(all(ok for ok, _ in self.report()), self.report())

    def test_check_follows_each_orca_profile_to_the_section(self) -> None:
        self.install()
        good = self.profiles / "a" / "home" / "CLAUDE.md"
        bad = self.profiles / "b" / "home" / "CLAUDE.md"
        write(good, "@~/.claude/CLAUDE.md\n")
        write(bad, "Profile notes, no import.\n")
        report = self.report()
        self.assertIn((True, f"orca claude profile: {good} loads the section through {self.claude}"), report)
        self.assertIn((False, f"orca claude profile: {bad} doesn't load {self.claude} or the section"), report)

    def test_codex_prompt_input_must_hold_the_section(self) -> None:
        body = SECTION_TEXT.strip()
        self.assertTrue(installer.prompt_holds("<INSTRUCTIONS>\n" + body.replace("\n", "\r\n") + "\n</INSTRUCTIONS>", body))
        self.assertFalse(installer.prompt_holds("<INSTRUCTIONS>\nsomething else\n</INSTRUCTIONS>", body))

    def test_uninstall_removes_only_the_blocks(self) -> None:
        write(self.claude, CLAUDE_RULES)
        write(self.codex, CODEX_RULES)
        self.install()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            installer.uninstall_instructions(dry_run=False)
        self.assertEqual(read(self.claude), CLAUDE_RULES)
        self.assertEqual(read(self.codex), CODEX_RULES)
        self.assertIn("remove    claude instructions:", out.getvalue())

    def test_a_worktree_refuses_to_change_the_files(self) -> None:
        write(self.claude, CLAUDE_RULES)
        with mock.patch.object(installer, "linked_worktree", return_value=(True, self.tmp / "checkout")):
            with self.assertRaises(installer.WorktreeError):
                self.install()
            problems, _ = self.install(dry_run=True)
        self.assertEqual(problems, 0)
        self.assertEqual(read(self.claude), CLAUDE_RULES)


RULE_TEXT = "# Keep it off GitHub\n\nWrite the home folder as ~.\n"


class RuleSectionTests(InstructionCase):
    """keep-it-off-github.md goes into the same files as the owner section, in a block of its own."""

    def setUp(self) -> None:
        super().setUp()
        self.rule = self.tmp / "checkout" / "keep-it-off-github.md"
        write(self.rule, RULE_TEXT)
        for patch in (mock.patch.object(installer, "RULE", self.rule),
                      mock.patch.object(installer, "SECTIONS", installer.SECTIONS)):
            patch.start()
            self.addCleanup(patch.stop)
        installer.SECTIONS = (installer.OWNER, installer.GITHUB_RULE)

    def test_each_file_gets_both_blocks_and_uninstall_removes_both(self) -> None:
        write(self.claude, CLAUDE_RULES)
        write(self.codex, CODEX_RULES)
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertIn(f"add       claude github rule: {self.claude}", out)
        self.assertIn(f"add       codex github rule: {self.codex}", out)
        claude, codex = read(self.claude), read(self.codex)
        self.assertIn("\n@" + self.rule.as_posix() + "\n", claude)  # Claude imports the rule, as it does the section.
        self.assertIn(RULE_TEXT.strip(), codex)  # Codex gets its text.
        self.assertIn("<!-- orca-baseline keep-it-off-github begin", codex)
        self.assertIn((True, f"codex github rule: {self.codex} holds the current rule"), self.report())
        self.assertIn((True, f"claude github rule: {self.claude} loads {self.rule}"), self.report())
        # Each block is found by its own markers, so updating one leaves the other alone.
        write(self.rule, RULE_TEXT + "- Name the variable.\n")
        self.assertIn((False, f"codex github rule: {self.codex} holds an out-of-date copy of the rule; run the installer"),
                      self.report())
        self.assertIn((True, f"codex instructions: {self.codex} holds the current section"), self.report())
        problems, out = self.install()
        self.assertIn(f"ok        codex instructions: {self.codex}", out)
        self.assertIn(f"update    codex github rule: {self.codex}", out)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(installer.uninstall_instructions(dry_run=False), 0)
        self.assertEqual(read(self.claude), CLAUDE_RULES)
        self.assertEqual(read(self.codex), CODEX_RULES)

    def test_an_orca_profile_loads_the_rule_through_claudes_file(self) -> None:
        self.install()
        profile = self.profiles / "a" / "home" / "CLAUDE.md"
        write(profile, "@~/.claude/CLAUDE.md\n")
        self.assertIn((True, f"orca claude profile github rule: {profile} loads the rule through {self.claude}"),
                      self.report())

    def test_a_missing_rule_file_is_reported(self) -> None:
        (self.home / ".codex").rmdir()
        self.rule.unlink()
        problems, out = self.install()
        self.assertEqual(problems, 1, out)
        self.assertIn(f"conflict  claude github rule: {self.claude}: the rule file {self.rule} is missing", out)
        self.assertIn((False, f"claude github rule: the rule file {self.rule} is missing"), self.report())


if __name__ == "__main__":
    unittest.main()
