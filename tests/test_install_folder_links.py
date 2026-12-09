"""Tests for the skills folders that scripts/install_skills.py links as a whole, for tools that skip a linked skill.

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

On Windows, the Antigravity CLI skips each junction inside a skills folder, but follows a skills folder that is
itself a junction. So ~/.gemini/antigravity-cli/skills gets one link, to this checkout's skills folder. Each test
gives the installer a throwaway home folder, so nothing outside it changes.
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


def remove_link(path: Path) -> None:
    """Remove a junction or symlink itself, never what it points at."""
    if os.name == "nt":
        os.rmdir(path)
    else:
        path.unlink()


class FolderLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="install-folder-links-")).resolve()
        self.addCleanup(self.cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.skills = self.tmp / "checkout" / "skills"
        for name in ("coordinator", "reviewer"):
            (self.skills / name).mkdir(parents=True)
            (self.skills / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")
        self.link = self.home / ".gemini" / "antigravity-cli" / "skills"
        self.on_path: dict[str, str] = {}
        env = {k: v for k, v in os.environ.items() if k != "CODEX_HOME"}
        for patch in (
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(installer, "SKILLS", self.skills),
            mock.patch.object(installer, "linked_worktree", return_value=(False, None)),
            mock.patch.object(installer, "orca_profiles_root", return_value=self.tmp / "no-orca"),
            mock.patch.object(installer, "orca_detected", return_value=False),
            mock.patch.object(installer.shutil, "which", side_effect=lambda name: self.on_path.get(name)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def cleanup(self) -> None:
        for path in sorted(self.home.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if installer.is_link(path):
                remove_link(path)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_quietly(self, call, *args) -> tuple[object, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = call(*args)
        return result, out.getvalue()

    def install(self, dry_run: bool = False, force: bool = False) -> tuple[int, str]:
        also = frozenset(installer.installed_tools())
        return self.run_quietly(installer.install, dry_run, force, also)

    def test_the_folder_is_linked_to_the_checkouts_skills_folder(self) -> None:
        (self.home / ".gemini").mkdir()
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertTrue(installer.is_link(self.link))
        self.assertTrue(installer.resolves_to(self.link, self.skills))
        self.assertIn(f"link      antigravity skills folder: {self.link} -> {self.skills}", out)
        # Each skill is a real folder inside it, which Antigravity reads.
        self.assertEqual(sorted(p.name for p in self.link.iterdir()), ["coordinator", "reviewer"])
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertIn(f"ok        antigravity skills folder: {self.link}", out)
        result, out = self.run_quietly(installer.check)
        self.assertIn(f"ok        antigravity skills folder: {self.link}", out)

    def test_a_dry_run_changes_nothing(self) -> None:
        (self.home / ".gemini").mkdir()
        problems, out = self.install(dry_run=True)
        self.assertEqual(problems, 0, out)
        self.assertIn(f"link      antigravity skills folder: {self.link} -> {self.skills}", out)
        self.assertFalse(self.link.exists())

    def test_agy_on_path_gets_the_link_before_its_first_launch(self) -> None:
        self.on_path["agy"] = "/usr/local/bin/agy"
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertTrue(installer.resolves_to(self.link, self.skills))

    def test_without_antigravity_nothing_is_linked_and_check_skips_it(self) -> None:
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertFalse((self.home / ".gemini").exists())
        result, out = self.run_quietly(installer.check)
        self.assertNotIn("antigravity skills folder", out)
        self.assertIn("skipped   antigravity: not installed on this machine", out)

    def test_check_fails_when_the_link_is_missing(self) -> None:
        (self.home / ".gemini").mkdir()
        result, out = self.run_quietly(installer.check)
        self.assertEqual(result, 1, out)
        self.assertIn(f"FAILED    antigravity skills folder: {self.link}", out)

    def test_an_empty_real_folder_is_replaced_and_a_full_one_is_left_alone(self) -> None:
        self.link.mkdir(parents=True)
        problems, out = self.install()
        self.assertEqual(problems, 0, out)
        self.assertTrue(installer.resolves_to(self.link, self.skills))
        remove_link(self.link)
        (self.link / "someone-elses-skill").mkdir(parents=True)
        problems, out = self.install(force=True)
        self.assertEqual(problems, 1, out)
        self.assertIn("is a real folder with files in it; move them aside and rerun", out)
        self.assertFalse(installer.is_link(self.link))
        self.assertTrue((self.link / "someone-elses-skill").is_dir())

    def test_a_link_elsewhere_is_replaced_only_with_force(self) -> None:
        other = self.tmp / "other-skills"
        other.mkdir()
        self.link.parent.mkdir(parents=True)
        installer.make_link(self.link, other)
        problems, out = self.install()
        self.assertEqual(problems, 1, out)
        self.assertIn("links elsewhere; rerun with --force to replace that link", out)
        self.assertTrue(installer.resolves_to(self.link, other))
        problems, out = self.install(force=True)
        self.assertEqual(problems, 0, out)
        self.assertTrue(installer.resolves_to(self.link, self.skills))
        self.assertTrue(other.is_dir())

    def test_uninstall_removes_only_a_link_to_this_checkout(self) -> None:
        (self.home / ".gemini").mkdir()
        self.install()
        with mock.patch.object(installer, "uninstall_instructions", return_value=0):
            result, out = self.run_quietly(installer.uninstall, False)
        self.assertEqual(result, 0, out)
        self.assertIn(f"remove    antigravity skills folder: {self.link}", out)
        self.assertFalse(self.link.exists())
        self.assertTrue((self.skills / "reviewer" / "SKILL.md").is_file())
        # A link to another folder stays.
        other = self.tmp / "other-skills"
        other.mkdir()
        installer.make_link(self.link, other)
        with mock.patch.object(installer, "uninstall_instructions", return_value=0):
            self.run_quietly(installer.uninstall, False)
        self.assertTrue(installer.resolves_to(self.link, other))


if __name__ == "__main__":
    unittest.main()
