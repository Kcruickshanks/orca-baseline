"""Checks that every review used to repeat by hand, and the installer smoke run.

Run from the repo root, with the pinned YAML parser:

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

SkillChecks runs the checks on this checkout: each skill's frontmatter parses
as YAML and its name matches its folder, no description contains " #", no file
under skills/ names an agent tool or model, talking-to-the-owner.md stays
at or under 600 words, and keep-it-off-github.md, which also loads into every
session, at or under 200. CheckerTests plants each defect in a throwaway tree, so
a check that stops seeing its defect fails here instead of passing quietly.

InstallerSmokeRun runs scripts/install_skills.py for real and then with
--check against a throwaway home folder, from a copy of this checkout, so it
also runs from a git worktree, where the installer refuses to change links.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    import yaml
except ImportError:  # SkillChecks fails with the command to run instead, and the other checks still run.
    yaml = None

ROOT = Path(__file__).resolve().parent.parent
TEST_COMMAND = "uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v"

# The names the review's search covered, plus the backup reviewer's: rg -n -i "claude|codex|gemini|antigravity|opus|sonnet|neon|gpt" skills
TOOL_OR_MODEL = re.compile(r"claude|codex|gemini|antigravity|opus|sonnet|neon|gpt", re.IGNORECASE)
WORD_LIMIT = 600
RULE_WORD_LIMIT = 200


def skill_files(root: Path) -> list[Path]:
    return sorted(p / "SKILL.md" for p in (root / "skills").iterdir() if (p / "SKILL.md").is_file())


def frontmatter(text: str) -> list[str] | None:
    """The lines between the opening and closing --- lines, or None when there's no frontmatter."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return lines[1:index]
    return None


def description_source(text: str) -> str:
    """The description's value as written, found by YAML's parser however the key is spelled.

    YAML drops a " #" comment that follows a value on its line, which can cut a description short, so
    such a comment counts as part of the value. Another field after it on the line, as in a one-line
    flow mapping, doesn't. Nor does a comment on a line of its own.
    """
    node = yaml.compose(text)
    if not isinstance(node, yaml.MappingNode):
        return ""
    for key, value in node.value:
        if isinstance(key, yaml.ScalarNode) and key.value == "description":
            start, end = value.start_mark.index, value.end_mark.index
            if value.end_mark.column > 0:
                line_end = text.find("\n", end)
                rest = text[end:len(text) if line_end == -1 else line_end]
                if re.match(r"[ \t]+#", rest):
                    end += len(rest)
            return text[start:end]
    return ""


def skill_problems(root: Path) -> list[str]:
    """Each SKILL.md whose frontmatter doesn't parse, whose name isn't its folder's, or whose description has " #"."""
    problems: list[str] = []
    for path in skill_files(root):
        rel = path.relative_to(root).as_posix()
        lines = frontmatter(path.read_text(encoding="utf-8-sig"))
        if lines is None:
            problems.append(f"{rel}: no frontmatter between --- lines")
            continue
        try:
            data = yaml.safe_load("\n".join(lines))
        except yaml.YAMLError as error:
            problems.append(f"{rel}: the frontmatter isn't valid YAML: {error}")
            continue
        # YAML reads " #" as the start of a comment and drops the rest, so check the value as written.
        if re.search(r"[ \t]#", description_source("\n".join(lines))):
            problems.append(f"{rel}: the description contains ' #', which YAML reads as a comment")
        if not isinstance(data, dict):
            problems.append(f"{rel}: the frontmatter isn't a mapping")
            continue
        if data.get("name") != path.parent.name:
            problems.append(f"{rel}: name is {data.get('name')!r}, not its folder's name {path.parent.name!r}")
        if not isinstance(data.get("description"), str) or not data["description"].strip():
            problems.append(f"{rel}: no description")
    return problems


def name_problems(root: Path) -> list[str]:
    """Each line of a file under skills/, hidden ones included, that names an agent tool or model, case-insensitive."""
    problems: list[str] = []
    for folder, dirs, files in os.walk(root / "skills"):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")  # Python's bytecode cache, never committed
        for name in sorted(files):
            path = Path(folder) / name
            data = path.read_bytes()
            if b"\0" in data:  # rg skips binary files
                continue
            for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
                for match in TOOL_OR_MODEL.finditer(line):
                    problems.append(f"{path.relative_to(root).as_posix()}:{number}: names {match.group(0)!r}")
    return problems


def word_count(path: Path) -> int:
    """Whitespace-separated words, as wc -w counts them. A Unicode space, such as a non-breaking one, also separates words."""
    return len(path.read_text(encoding="utf-8-sig").split())


class SkillChecks(unittest.TestCase):
    def test_each_skill_frontmatter_parses_and_its_name_matches_its_folder(self) -> None:
        if yaml is None:
            self.fail(f"PyYAML isn't installed, so the frontmatter can't be checked. Run the tests with: {TEST_COMMAND}")
        self.assertTrue(skill_files(ROOT), "no skills/*/SKILL.md found")
        self.assertEqual(skill_problems(ROOT), [])

    def test_no_file_under_skills_names_an_agent_tool_or_model(self) -> None:
        self.assertEqual(name_problems(ROOT), [])

    def test_talking_to_the_owner_stays_within_its_word_limit(self) -> None:
        count = word_count(ROOT / "talking-to-the-owner.md")
        self.assertLessEqual(count, WORD_LIMIT, f"talking-to-the-owner.md has {count} words, over the limit of {WORD_LIMIT}")

    def test_keep_it_off_github_stays_short(self) -> None:
        # It loads into every session too, beside talking-to-the-owner.md.
        count = word_count(ROOT / "keep-it-off-github.md")
        self.assertLessEqual(count, RULE_WORD_LIMIT, f"keep-it-off-github.md has {count} words, over {RULE_WORD_LIMIT}")


GOOD_SKILL = "---\nname: {name}\ndescription: Use to do a thing. Triggers when asked.\n---\n\n# A skill\n"


needs_yaml = unittest.skipIf(yaml is None, f"PyYAML isn't installed; SkillChecks fails with the command to run: {TEST_COMMAND}")


class CheckerTests(unittest.TestCase):
    """Each check reports the defect it exists to catch, in a throwaway tree."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="repo-checks-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.add("good", GOOD_SKILL.format(name="good"))

    def add(self, folder: str, text: str, name: str = "SKILL.md") -> Path:
        path = self.root / "skills" / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")  # as written, with no newline translation
        return path

    @needs_yaml
    def test_a_clean_tree_has_no_problems(self) -> None:
        self.add("reviewer", "---\r\nname: reviewer\r\ndescription: >-\r\n  Use to review. Folded\r\n  over two lines.\r\n---\r\n")
        self.assertEqual(skill_problems(self.root), [])
        self.assertEqual(name_problems(self.root), [])

    @needs_yaml
    def test_a_description_with_space_hash_is_reported(self) -> None:
        self.add("hashed", GOOD_SKILL.format(name="hashed").replace("Triggers when asked.", "See issue #12 first."))
        self.add("quoted", "---\nname: quoted\ndescription: \"Quoted, so YAML keeps it: #12\"\n---\n")
        self.add("folded", "---\nname: folded\ndescription: >-\n  Use to fold.\n  Then read #12.\nother: value\n---\n")
        problems = skill_problems(self.root)
        self.assertEqual(len(problems), 3, problems)
        for folder in ("hashed", "quoted", "folded"):
            self.assertTrue(any(p.startswith(f"skills/{folder}/") and "' #'" in p for p in problems), problems)

    @needs_yaml
    def test_a_space_hash_is_reported_however_yaml_spells_the_key(self) -> None:
        # Both are valid YAML for the description key, and YAML reads both values as "See issue".
        self.add("spaced", "---\nname: spaced\ndescription : See issue #12\n---\n")
        self.add("quoted-key", "---\nname: quoted-key\n\"description\": See issue #12\n---\n")
        self.add("trailing", "---\nname: trailing\ndescription: Use it. # a note YAML drops\n---\n")
        problems = skill_problems(self.root)
        self.assertEqual(len(problems), 3, problems)
        for folder in ("spaced", "quoted-key", "trailing"):
            self.assertTrue(any(p.startswith(f"skills/{folder}/") and "' #'" in p for p in problems), problems)

    @needs_yaml
    def test_a_space_hash_in_a_later_field_on_the_descriptions_line_is_allowed(self) -> None:
        # YAML reads this description whole, as "Use to coordinate."; the " #" belongs to metadata.
        self.add("flow", '---\n{name: flow, description: "Use to coordinate.", metadata: {source: "Issue #11"}}\n---\n')
        self.add("flow-hash", '---\n{name: flow-hash, description: "See issue #12", metadata: {source: x}}\n---\n')
        self.assertEqual(skill_problems(self.root),
                         ["skills/flow-hash/SKILL.md: the description contains ' #', which YAML reads as a comment"])

    @needs_yaml
    def test_a_yaml_comment_on_its_own_line_after_the_description_is_allowed(self) -> None:
        self.add("commented", "---\nname: commented\ndescription: Use to do a thing.\n  # an indented comment line\n"
                              "# and one at the margin\n---\n")
        self.assertEqual(skill_problems(self.root), [])

    @needs_yaml
    def test_a_hash_without_a_space_before_it_is_allowed(self) -> None:
        self.add("tagged", GOOD_SKILL.format(name="tagged").replace("Triggers when asked.", "Mentions C# code."))
        self.assertEqual(skill_problems(self.root), [])

    @needs_yaml
    def test_a_name_that_does_not_match_its_folder_is_reported(self) -> None:
        self.add("implementer", GOOD_SKILL.format(name="implementor"))
        self.assertEqual(skill_problems(self.root),
                         ["skills/implementer/SKILL.md: name is 'implementor', not its folder's name 'implementer'"])

    @needs_yaml
    def test_frontmatter_that_is_missing_or_invalid_is_reported(self) -> None:
        self.add("bare", "# No frontmatter\n")
        self.add("broken", "---\nname: broken\ndescription: [unclosed\n---\n")
        problems = skill_problems(self.root)
        self.assertTrue(any(p.startswith("skills/bare/SKILL.md: no frontmatter") for p in problems), problems)
        self.assertTrue(any(p.startswith("skills/broken/SKILL.md: the frontmatter isn't valid YAML") for p in problems), problems)

    def test_a_skill_that_names_a_tool_or_model_is_reported(self) -> None:
        self.add("coordinator", "---\nname: coordinator\ndescription: Use to plan.\n---\n\nRun it on Sonnet.\n")
        self.add("reviewer", "print('from codex')\n", name="scripts/check.py")
        self.add("reviewer", "\0binary claude\n", name="scripts/cache.bin")  # rg skips binary files, so this does too
        self.assertEqual(name_problems(self.root), [
            "skills/coordinator/SKILL.md:6: names 'Sonnet'",
            "skills/reviewer/scripts/check.py:1: names 'codex'",
        ])

    def test_a_hidden_folder_or_file_in_a_skill_is_searched_too(self) -> None:
        self.add("example", "Run it on Sonnet.\n", name=".config/instructions.md")
        self.add("example", "Ask Gemini.\n", name=".notes.md")
        self.assertEqual(sorted(name_problems(self.root)), [
            "skills/example/.config/instructions.md:1: names 'Sonnet'",
            "skills/example/.notes.md:1: names 'Gemini'",
        ])

    def test_each_tool_and_model_name_is_caught_in_any_case(self) -> None:
        for word in ("Claude", "CODEX", "gemini", "Antigravity", "Opus", "sonnet", "NEON", "GPT-6"):
            with self.subTest(word=word):
                self.assertTrue(TOOL_OR_MODEL.search(f"Run it on {word}."))

    def test_the_word_count_counts_whitespace_separated_words(self) -> None:
        path = self.root / "talking-to-the-owner.md"
        path.write_bytes(b"# Title\r\n\r\n" + b"word " * (WORD_LIMIT - 4) + b"\tlast  two\n")
        self.assertEqual(word_count(path), WORD_LIMIT)  # at the limit
        path.write_bytes(path.read_bytes() + b"over\n")
        self.assertEqual(word_count(path), WORD_LIMIT + 1)  # over it


spec = importlib.util.spec_from_file_location("install_skills_for_smoke", ROOT / "scripts" / "install_skills.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def snapshot(paths: list[Path]) -> dict[str, object]:
    """Whether each folder exists, and each link's or file's target, time and size, so any change to them shows.

    A folder's other entries aren't compared, because the tools add and change their own files while they run.
    """
    state: dict[str, object] = {}
    for path in paths:
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            state[str(path)] = None
            continue
        if path.is_dir() and not is_link(path):
            state[str(path)] = "folder"
        else:
            state[str(path)] = (os.readlink(path) if is_link(path) else None, st.st_mtime_ns, st.st_size)
    return state


def entries(folder: Path) -> list[Path]:
    """Everything under `folder`, without following a link or junction into what it points at."""
    found: list[Path] = []
    for child in sorted(folder.iterdir()):
        found.append(child)
        if child.is_dir() and not is_link(child):
            found += entries(child)
    return found


def installer_targets() -> list[Path]:
    """Every path the installer could create or change, as this machine's real environment names them.

    That's each agent folder, each skill's link in it, each tool's global instructions file, and each
    skills folder the installer links as a whole. The
    installer removes only links into its own checkout, which here is the throwaway copy.
    """
    skills = [p.name for p in (ROOT / "skills").iterdir() if (p / "SKILL.md").is_file()]
    folders = list(installer.known_folders().values())
    files = [path for (_, _, path, _) in installer.instruction_tools().values()]
    files.append(installer.codex_home() / "AGENTS.override.md")
    # The check's hooks files, Git's global config and the Git hooks folder. Codex's config.toml isn't here,
    # because Codex rewrites it while it runs.
    home = Path.home()
    files += [home / ".claude" / "settings.json", installer.codex_home() / "hooks.json", home / ".codex" / "hooks.json",
              home / ".gemini" / "config" / "hooks.json", home / ".gitconfig", home / ".config" / "git" / "config"]
    hooks = installer.git_hooks_folder()
    files += [hooks] + [hooks / name for name in (*installer.GIT_FORWARDED, "pre-push")]
    links = list(installer.known_folder_links().values())
    return folders + [folder / name for folder in folders for name in skills] + files + links


class SnapshotTests(unittest.TestCase):
    """The real-home snapshot sees what the installer could change, and not what the tools change themselves."""

    def test_only_the_installers_own_paths_count(self) -> None:
        home = Path(tempfile.mkdtemp(prefix="snapshot-home-"))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k != "CODEX_HOME"}
        with mock.patch.object(Path, "home", return_value=home), mock.patch.dict(os.environ, env, clear=True):
            (home / ".codex").mkdir()
            (home / ".codex" / "AGENTS.md").write_text("rules\n", encoding="utf-8")
            (home / ".agents" / "skills").mkdir(parents=True)
            targets = installer_targets()
            before = snapshot(targets)
            # Codex records its own activity beside AGENTS.md, and another tool installs its own skill.
            (home / ".codex" / "state_5.sqlite-wal").write_text("activity", encoding="utf-8")
            (home / ".agents" / "skills" / "another-tools-skill").mkdir()
            self.assertEqual(snapshot(targets), before)
            # A skill's link, a new agent folder and a changed instructions file each show.
            for change in (lambda: (home / ".agents" / "skills" / "reviewer").mkdir(),
                           lambda: (home / ".cursor" / "skills").mkdir(parents=True),
                           lambda: (home / ".codex" / "AGENTS.md").write_text("rules, changed\n", encoding="utf-8")):
                change()
                self.assertNotEqual(snapshot(targets), before)
                before = snapshot(targets)


class InstallerSmokeRun(unittest.TestCase):
    """The installer, run for real against a throwaway home, links every skill and changes nothing else."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="installer-smoke-")).resolve()
        self.addCleanup(self.cleanup)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.repo = self.tmp / "repo"
        shutil.copytree(ROOT, self.repo, ignore=shutil.ignore_patterns(".git", "__pycache__", ".venv"))
        empty = self.tmp / "empty-path"
        empty.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("CODEX_HOME", "ORCA_CLI_COMMAND")}
        env.update({
            "HOME": str(self.home),  # Path.home() on macOS and Linux
            "USERPROFILE": str(self.home),  # Path.home() on Windows
            "APPDATA": str(self.home / "AppData" / "Roaming"),  # where Orca's profiles live on Windows
            "XDG_CONFIG_HOME": str(self.home / ".config"),  # and on Linux
            # No agent tool or Orca CLI on PATH, so every machine sees what a CI runner sees.
            "PATH": str(empty),
        })
        self.env = env

    def cleanup(self) -> None:
        shared = self.home / ".agents" / "skills"
        if shared.is_dir():
            for link in shared.iterdir():
                if is_link(link):  # remove each link itself, never what it points at
                    if os.name == "nt":
                        os.rmdir(link)
                    else:
                        link.unlink()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_installer(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(self.repo / "scripts" / "install_skills.py"), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=self.env, timeout=120,
        )

    def show(self, title: str, result: subprocess.CompletedProcess) -> None:
        """Print the installer's own lines into a CI log, where they show each link it made."""
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"\n--- {title}, home {self.home} ---\n{result.stdout}{result.stderr}", file=sys.stderr, flush=True)

    def git_status(self) -> str:
        return subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True,
                              encoding="utf-8", check=True).stdout

    def test_install_then_check_links_every_skill_and_skips_the_missing_tools(self) -> None:
        targets = installer_targets()
        before, status_before = snapshot(targets), self.git_status()

        installed = self.run_installer()
        self.show("install_skills.py", installed)
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        checked = self.run_installer("--check")
        self.show("install_skills.py --check", checked)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("\n0 failed, ", checked.stdout)

        # Every skill has a link in the shared folder: a junction on Windows, a symlink elsewhere.
        skills = sorted(p.name for p in (self.repo / "skills").iterdir() if (p / "SKILL.md").is_file())
        shared = self.home / ".agents" / "skills"
        self.assertEqual(sorted(p.name for p in shared.iterdir()), skills)
        for name in skills:
            link = shared / name
            if os.name == "nt":
                self.assertTrue(link.is_junction(), f"{link} isn't a directory junction")
            else:
                self.assertTrue(link.is_symlink(), f"{link} isn't a symlink")
            self.assertEqual(link.resolve(strict=True), (self.repo / "skills" / name).resolve(strict=True))
            self.assertIn(f"ok        shared: {link}", checked.stdout)

        # The agent tools this run can't see show as skipped, in both runs, and so does Git, which isn't on PATH.
        for line in ("skipped   claude: not installed on this machine",
                     "skipped   cursor: not installed on this machine",
                     "skipped   antigravity: not installed on this machine",
                     "skipped   claude instructions: not installed on this machine",
                     "skipped   codex instructions: not installed on this machine",
                     "skipped   antigravity instructions: not installed on this machine",
                     "skipped   claude github rule: not installed on this machine",
                     "skipped   claude hook: not installed on this machine",
                     "skipped   codex hook: not installed on this machine",
                     "skipped   antigravity hook: not installed on this machine",
                     "skipped   git hooks: git is not on PATH",
                     "skipped   codex catalog: codex is not on PATH"):
            self.assertIn(line, installed.stdout)
            self.assertIn(line, checked.stdout)
        self.assertIn("skipped   orca claude profiles: Orca not detected", checked.stdout)

        # The run wrote only the shared folder and its links inside the throwaway home.
        made = sorted(p.relative_to(self.home).as_posix() for p in entries(self.home))
        self.assertEqual(made, [".agents", ".agents/skills"] + [f".agents/skills/{name}" for name in skills])
        # And nothing outside it: not this machine's real agent folders and global instructions, nor this checkout.
        self.assertEqual(snapshot(targets), before)
        self.assertEqual(self.git_status(), status_before)


if __name__ == "__main__":
    unittest.main()
