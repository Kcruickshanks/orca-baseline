"""Tests for scripts/new_project.py's check on what it sends to GitHub.

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

The token is made up and built at run time, so no file in this repo holds one.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("new_project", ROOT / "scripts" / "new_project.py")
new_project = importlib.util.module_from_spec(spec)
spec.loader.exec_module(new_project)

TOKEN = "gh" + "p_" + "A1b2C3" * 6


class FirstCall(Exception):
    """Raised by the fake gh, so a run stops at its first call to GitHub."""


class DescriptionTests(unittest.TestCase):
    def run_main(self, *argv: str) -> tuple[SystemExit | None, list[tuple[str, ...]]]:
        calls: list[tuple[str, ...]] = []

        def gh(*args: str, **_: object) -> str:
            calls.append(args)
            raise FirstCall

        with mock.patch.object(sys, "argv", ["new_project.py", *argv]), mock.patch.object(new_project, "gh", side_effect=gh), \
                mock.patch.object(new_project, "GH", "gh"), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            try:
                new_project.main()
            except SystemExit as stop:
                return stop, calls
            except FirstCall:
                pass
        return None, calls

    def test_a_description_holding_a_key_stops_before_github_is_called(self) -> None:
        # Review F12: the script sends the description itself, where no agent hook sees it.
        stop, calls = self.run_main("my-project", "--description", f"Notes, token {TOKEN}", "--dry-run")
        self.assertIsNotNone(stop)
        self.assertIn("a GitHub token, in the --description text", str(stop.code))
        self.assertNotIn(TOKEN, str(stop.code))
        self.assertEqual(calls, [])

    def test_a_name_or_template_holding_a_key_stops_before_github_is_called(self) -> None:
        # Review pass 2, F12: the repo's name and its template are sent too, and a token passes the name's rules.
        for argv in ((TOKEN, "--public"), ("my-project", "--template", f"o/{TOKEN}")):
            with self.subTest(argv=argv):
                stop, calls = self.run_main(*argv, "--dry-run")
                self.assertIsNotNone(stop)
                self.assertIn("a GitHub token", str(stop.code))
                self.assertNotIn(TOKEN, str(stop.code))
                self.assertEqual(calls, [])

    def test_a_clean_description_goes_on(self) -> None:
        stop, calls = self.run_main("my-project", "--description", "Notes, kept in ~/notes", "--dry-run")
        self.assertIsNone(stop)
        self.assertEqual(calls, [("api", "user", "--jq", ".login")])  # it went on to ask GitHub who the user is


if __name__ == "__main__":
    unittest.main()
