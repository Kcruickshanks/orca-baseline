# /// script
# requires-python = ">=3.12"
# ///
"""Link this repo's skills into the folders coding agents read.

Every skill is linked into ~/.agents/skills, the shared folder. Codex, GitHub
Copilot, OpenCode and Goose read it directly, as do other tools that follow
that convention. Tools that read only their own folder are listed in SPOKES
and get a link there too, on machines where they are installed. Orca's Claude
profiles link their skills folder to ~/.claude/skills. On Windows, the
Antigravity CLI skips a linked skill but follows a linked skills folder, so
FOLDER_LINKS makes its ~/.gemini/antigravity-cli/skills one link to this
checkout's skills folder. Each link points back into this checkout, so
`git pull` updates the skills in place.

Windows gets directory junctions, created through the Windows API rather than
the Command Prompt, so paths are taken literally and neither admin rights nor
Developer Mode is needed. macOS and Linux get symlinks.

It also puts talking-to-the-owner.md, the rules for every message to the
owner, into each installed tool's global instructions, between two marker
lines, leaving the rest of the file as it was. Claude Code's ~/.claude/CLAUDE.md
gets a line that imports the file from this checkout, so `git pull` updates it.
Codex and the Antigravity CLI can't import a file that way, so Codex's
~/.codex/AGENTS.md and Antigravity's ~/.gemini/GEMINI.md get a copy of the
text, which the installer refreshes each time it runs.

It installs keep-it-off-github.md the same way, in a block of its own, and the
check that enforces it, scripts/guard.py: a pre-tool hook for Claude Code,
Codex and the Antigravity CLI, beside Orca's hooks, and a Git pre-push hook in
~/.config/orca-baseline/git-hooks, which it makes Git's global core.hooksPath.
Each other hook in that folder runs the repository's own hook of its name.

Run it only from the permanent checkout, the clone that stays on main. Links
made from a git worktree would break, for every agent on the machine, once the
worktree is removed, so from a worktree it refuses to change links or files.
"""

from __future__ import annotations

import argparse
import copy
import ctypes
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / "skills"
SECTION = REPO / "talking-to-the-owner.md"
RULE = REPO / "keep-it-off-github.md"
GUARD = REPO / "scripts" / "guard.py"
WINDOWS = sys.platform == "win32"

# The lines around the section in each global instructions file. The installer
# finds a block by the start of each line, so the rest of a marker can change.
BEGIN = "<!-- orca-baseline talking-to-the-owner begin: install_skills.py writes this block; edit the section in orca-baseline -->"
END = "<!-- orca-baseline talking-to-the-owner end -->"
BEGIN_TAG = "<!-- orca-baseline talking-to-the-owner begin"
END_TAG = "<!-- orca-baseline talking-to-the-owner end"

# The sections that go into each tool's global instructions, each in its own block: talking-to-the-owner.md, and
# keep-it-off-github.md, the rule that keeps full paths, keys and tokens off GitHub.
OWNER = "talking-to-the-owner"
GITHUB_RULE = "keep-it-off-github"
SECTIONS = (OWNER, GITHUB_RULE)


def section_file(name: str = OWNER) -> Path:
    return SECTION if name == OWNER else RULE


def markers(name: str = OWNER) -> tuple[str, str, str, str]:
    """A section's begin and end marker lines, and the start of each, by which the installer finds its block."""
    if name == OWNER:
        return BEGIN, END, BEGIN_TAG, END_TAG
    return (f"<!-- orca-baseline {name} begin: install_skills.py writes this block; edit the rule in orca-baseline -->",
            f"<!-- orca-baseline {name} end -->", f"<!-- orca-baseline {name} begin", f"<!-- orca-baseline {name} end")


def section_label(agent: str, name: str = OWNER) -> str:
    return f"{agent} instructions" if name == OWNER else f"{agent} github rule"


def section_noun(name: str = OWNER) -> str:
    return "the section" if name == OWNER else "the rule"

if WINDOWS:
    import _winapi  # CPython's own junction call. It takes literal paths; no shell is involved.

SHARED = Path(".agents") / "skills"

# Tools that read only their own skills folder: name -> (install marker, skills
# folder), both relative to the home folder. A tool gets links only when its
# marker exists. To find another tool's folder, ask Orca:
#   orca skills install --skill orchestration --agent <name> --dry-run --json
# If Orca reports ~/.agents/skills, the tool needs no entry here.
SPOKES: dict[str, tuple[Path, Path]] = {
    "claude": (Path(".claude"), Path(".claude") / "skills"),
    "cursor": (Path(".cursor"), Path(".cursor") / "skills"),
    "antigravity": (Path(".gemini"), Path(".gemini") / "config" / "skills"),
}

# Tools that skip a linked skill inside a skills folder but follow a skills folder that is itself a link:
# name -> (install marker, folder), both relative to the home folder. Each gets one link, from that folder
# to this checkout's skills folder. On Windows, the Antigravity CLI (1.5.27) skips each junction in its
# SPOKES folder, but reads ~/.gemini/antigravity-cli/skills when that folder is a junction, and Orca links
# that folder into the home of each Antigravity chat it starts.
FOLDER_LINKS: dict[str, tuple[Path, Path]] = {
    "antigravity": (Path(".gemini"), Path(".gemini") / "antigravity-cli" / "skills"),
}


def folder_links(also: frozenset[str] = frozenset()) -> dict[str, Path]:
    """The whole-folder link of each FOLDER_LINKS tool installed here, or named in `also`."""
    home = Path.home()
    return {
        name: home / folder
        for name, (marker, folder) in FOLDER_LINKS.items()
        if (home / marker).is_dir() or name in also
    }


def known_folder_links() -> dict[str, Path]:
    """Every whole-folder link this script may have made, installed or not."""
    home = Path.home()
    return {name: home / folder for name, (_, folder) in FOLDER_LINKS.items()}


def agent_folders(also: frozenset[str] = frozenset()) -> dict[str, Path]:
    """The shared folder plus the folder of each spoke tool installed here, or named in `also`."""
    home = Path.home()
    folders = {"shared": home / SHARED}
    for name, (marker, folder) in SPOKES.items():
        if (home / marker).is_dir() or name in also:
            folders[name] = home / folder
    return folders


def known_folders() -> dict[str, Path]:
    """Every folder this script may have linked into, installed or not."""
    home = Path.home()
    return {"shared": home / SHARED} | {name: home / folder for name, (_, folder) in SPOKES.items()}


def orca_profiles_root() -> Path:
    if WINDOWS:
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "orca" / "claude-profiles"


def orca_detected() -> bool:
    """True if an Orca session exported its CLI, Orca's profiles folder exists, or Orca's CLI is on PATH."""
    if os.environ.get("ORCA_CLI_COMMAND") or orca_profiles_root().is_dir():
        return True
    # On Linux, `orca` is usually the GNOME screen reader; Orca's CLI is `orca-ide` there.
    return shutil.which("orca-ide" if sys.platform.startswith("linux") else "orca") is not None


def skill_dirs() -> list[Path]:
    return sorted(p for p in SKILLS.iterdir() if (p / "SKILL.md").is_file())


def is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def resolves_to(path: Path, target: Path) -> bool:
    try:
        return path.resolve(strict=True) == target.resolve(strict=True)
    except OSError:
        return False


def link_target(link: Path) -> Path | None:
    """Where a link points, as written, or None if it isn't one."""
    try:
        raw = os.readlink(link)
    except OSError:
        return None
    return Path(raw.removeprefix("\\\\?\\"))


def points_into_repo(link: Path) -> bool:
    target = link_target(link)
    return target is not None and os.path.normcase(target.parent) == os.path.normcase(SKILLS)


def points_at_skills(link: Path) -> bool:
    target = link_target(link)
    return target is not None and os.path.normcase(target) == os.path.normcase(SKILLS)


def make_link(link: Path, target: Path) -> None:
    if WINDOWS:
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)
    if not resolves_to(link, target):
        remove_link(link)
        raise OSError(f"{link} was created but does not resolve to {target}")


def remove_link(link: Path) -> None:
    # Removes a junction or directory symlink without touching its target.
    if WINDOWS:
        os.rmdir(link)
    else:
        link.unlink()


class WorktreeError(RuntimeError):
    """Raised when asked to change links from a linked git worktree."""


def linked_worktree(repo: Path = REPO) -> tuple[bool, Path | None]:
    """Whether `repo` is a linked git worktree, and the permanent checkout's path if it can be found.

    A normal checkout has a .git folder. A linked worktree has a .git file
    naming its admin folder, <checkout>/.git/worktrees/<name>, and that folder's
    commondir file names the checkout's .git folder. A .git file whose folder
    exists but has no commondir is a submodule or a --separate-git-dir
    checkout, which is permanent. Any other .git file that can't be read or
    followed counts as a worktree, so the installer refuses rather than risk
    links that break.
    """
    dot_git = repo / ".git"
    if not dot_git.is_file():
        return False, None
    try:
        text = dot_git.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):  # Git writes UTF-8, so a file that isn't is corrupt.
        return True, None
    if not text.startswith("gitdir:"):
        return True, None
    gitdir = repo / text.removeprefix("gitdir:").strip()  # An absolute path replaces `repo`.
    try:
        common = gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return not gitdir.is_dir(), None
    except (OSError, UnicodeDecodeError):  # commondir exists but can't be read, for example while another process holds it.
        return True, None
    common = common.resolve()
    checkout = common.parent if common.name == ".git" and common.parent.is_dir() else None
    return True, checkout


def install(dry_run: bool, force: bool, also: frozenset[str] = frozenset()) -> int:
    """Link every skill into each agent folder. Refuses to change links from a linked git worktree.

    `also` names spoke tools to link for even before their folder exists, such as a tool whose command
    is on PATH but hasn't run yet.
    """
    worktree, checkout = linked_worktree()
    if worktree:
        if not dry_run:
            where = f": {checkout}" if checkout else ", the clone that stays on main."
            raise WorktreeError(
                f"{REPO} is a git worktree. Links into it would break, for every agent on this machine, "
                f"once it is removed, so no links were changed. Run the installer from the permanent checkout{where}"
            )
        print(worktree_warning(checkout))
    problems = 0
    skills = skill_dirs()
    names = {skill.name for skill in skills}
    folders = agent_folders(also)
    for name in SPOKES:
        if name not in folders:
            print(f"skipped   {name}: not installed on this machine")
    for agent, folder in folders.items():
        prune_stale(agent, folder, names, dry_run)
        for skill in skills:
            link = folder / skill.name
            if is_link(link):
                if resolves_to(link, skill):
                    print(f"ok        {agent}: {link}")
                    continue
                if not force:
                    print(f"conflict  {agent}: {link} links elsewhere; rerun with --force to replace that link")
                    problems += 1
                    continue
                print(f"replace   {agent}: {link} -> {skill}")
                if not dry_run:
                    remove_link(link)
            elif link.exists():
                print(f"conflict  {agent}: {link} is a real folder; move it aside and rerun")
                problems += 1
                continue
            else:
                print(f"link      {agent}: {link} -> {skill}")
            if not dry_run:
                folder.mkdir(parents=True, exist_ok=True)
                make_link(link, skill)
    for agent, link in folder_links(also).items():
        problems += link_folder(agent, link, dry_run, force)
    return problems


def link_folder(agent: str, link: Path, dry_run: bool, force: bool) -> int:
    """Make `link` itself a link to this checkout's skills folder. Returns 1 for a conflict, else 0.

    An empty real folder is replaced. A real folder with anything in it never is.
    """
    label = f"{agent} skills folder: {link}"
    if is_link(link):
        if resolves_to(link, SKILLS):
            print(f"ok        {label}")
            return 0
        if not force:
            print(f"conflict  {label} links elsewhere; rerun with --force to replace that link")
            return 1
        print(f"replace   {label} -> {SKILLS}")
        if not dry_run:
            remove_link(link)
    elif link.is_dir():
        if any(link.iterdir()):
            print(f"conflict  {label} is a real folder with files in it; move them aside and rerun")
            return 1
        print(f"replace   {label}, an empty folder, -> {SKILLS}")
        if not dry_run:
            link.rmdir()
    elif link.exists():
        print(f"conflict  {label} is a file; move it aside and rerun")
        return 1
    else:
        print(f"link      {label} -> {SKILLS}")
    if not dry_run:
        link.parent.mkdir(parents=True, exist_ok=True)
        make_link(link, SKILLS)
    return 0


def worktree_warning(checkout: Path | None) -> str:
    where = f" ({checkout})" if checkout else ""
    return f"warning   this is a git worktree: comparing against {SKILLS}, not the permanent checkout the links point at{where}"


def prune_stale(agent: str, folder: Path, names: set[str], dry_run: bool) -> None:
    """Remove links into this checkout whose skill was renamed or deleted."""
    if not folder.is_dir():
        return
    for link in sorted(folder.iterdir()):
        if link.name not in names and is_link(link) and points_into_repo(link):
            print(f"prune     {agent}: {link}")
            if not dry_run:
                remove_link(link)


def uninstall(dry_run: bool) -> int:
    for agent, folder in known_folders().items():
        if not folder.is_dir():
            continue
        for link in sorted(folder.iterdir()):
            if is_link(link) and points_into_repo(link):
                print(f"remove    {agent}: {link}")
                if not dry_run:
                    remove_link(link)
    for agent, link in known_folder_links().items():
        if is_link(link) and points_at_skills(link):
            print(f"remove    {agent} skills folder: {link}")
            if not dry_run:
                remove_link(link)
    instructions = uninstall_instructions(dry_run)
    hooks = uninstall_guard(dry_run)
    return 1 if instructions or hooks else 0


class BlockError(ValueError):
    """Raised when a file's marker lines don't form exactly one block."""


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_override(home: Path) -> Path | None:
    """AGENTS.override.md if it has content. Codex then reads it instead of AGENTS.md, which hides the section."""
    override = home / "AGENTS.override.md"
    try:
        return override if override.read_bytes().strip() else None
    except OSError:
        return None


def claude_import(section: Path | None = None) -> str:
    """The line that makes Claude Code load the section. Claude reads a space in an import path only when escaped."""
    return "@" + (section or SECTION).as_posix().replace(" ", "\\ ")


def instruction_tools() -> dict[str, tuple[Path, str, Path, str]]:
    """Tools whose global instructions get the section: name -> (folder, command, instructions file, how).

    `how` is "import" for a tool that loads a file named on an `@path` line, as Claude Code does, and
    "copy" for one that can't, as Codex and Antigravity can't, which gets the section's text instead.
    A tool counts as installed when its folder exists or its command is on PATH, so a new machine gets
    the section before the tool's first launch. To add a tool, add it here.
    """
    home = Path.home()
    tools = {
        "claude": (home / ".claude", "claude", home / ".claude" / "CLAUDE.md", "import"),
        "codex": (codex_home(), "codex", codex_home() / "AGENTS.md", "copy"),
        # Antigravity also reads ~/.gemini/AGENTS.md and both names under ~/.gemini/config, but Orca copies only
        # GEMINI.md into the home of each Antigravity chat it starts. It shows an @path line as text.
        "antigravity": (home / ".gemini", "agy", home / ".gemini" / "GEMINI.md", "copy"),
    }
    # Codex reads AGENTS.override.md instead of AGENTS.md when it has content, so it gets the section too.
    override = codex_override(codex_home())
    if override:
        tools["codex override"] = (codex_home(), "codex", override, "copy")
    # Orca copies the real ~/.codex/AGENTS.md into each managed Codex account's home, whatever CODEX_HOME says.
    real = home / ".codex"
    if os.path.normcase(os.path.abspath(real)) != os.path.normcase(os.path.abspath(codex_home())) and real.is_dir():
        tools["codex for orca"] = (real, "codex", real / "AGENTS.md", "copy")
    return tools


def instruction_files(section: str = OWNER) -> dict[str, tuple[Path, str]]:
    """Each installed tool's global instructions file, with what the section's block should hold.

    Raises FileNotFoundError when the section's file is missing.
    """
    source = section_file(section)
    if not source.is_file():
        raise FileNotFoundError(f"the {'section' if section == OWNER else 'rule'} file {source} is missing")
    text = source.read_text(encoding="utf-8").strip()
    hows = {name: how for name, (_, _, _, how) in instruction_tools().items()}
    return {name: (path, claude_import(source) if hows[name] == "import" else text)
            for name, path in installed_tools().items()}


def read_kept(path: Path) -> str:
    """A file's text with its line endings as they are."""
    with path.open(encoding="utf-8", newline="") as f:
        return f.read()


def write_kept(path: Path, text: str) -> None:
    """Replace a file's text without risking it: write a new temporary file beside it, then swap it in.

    A failed or interrupted write leaves the original whole, and only the temporary file this call
    created is ever removed. A linked file stays linked, because the swap happens at the link's target.
    """
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".orca-baseline.tmp", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if target.exists():
            shutil.copymode(target, temporary)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temporary, 0o666 & ~umask)  # mkstemp makes it private; give a new file the usual mode.
        replace_file(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def replace_file(new: Path, target: Path) -> None:
    """Put `new` in place of `target`.

    On Windows, an existing file is swapped with ReplaceFileW, which keeps the original's permissions
    and other data streams, where a rename would drop them. If it fails, the original usually keeps its
    name and its text. In the documented failures where the original's name is gone and the new file
    still has its temporary name, the new file, which holds all of the original's text, takes the name.
    """
    if not (WINDOWS and target.exists()):
        os.replace(new, target)
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.ReplaceFileW.argtypes = [ctypes.c_wchar_p] * 3 + [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    kernel32.ReplaceFileW.restype = ctypes.c_int
    if kernel32.ReplaceFileW(str(target), str(new), None, 0, None, None):
        return
    error = ctypes.get_last_error()
    if not target.exists() and new.exists():  # Such as ERROR_UNABLE_TO_MOVE_REPLACEMENT (1176).
        os.replace(new, target)
        return
    raise ctypes.WinError(error)


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def in_code_block(lines: list[str], index: int) -> bool:
    """True when line `index` falls inside a fenced code block, where Claude Code doesn't read imports.

    Follows CommonMark: a fence is three or more backticks or tildes, indented at most three spaces.
    Only a run of the same character, at least as long and with nothing after it, closes it.
    """
    fence: tuple[str, int] | None = None
    for line in lines[:index]:
        match = FENCE.match(line.rstrip("\r\n"))
        if not match:
            continue
        run, rest = match.groups()
        if fence is None:
            if not (run[0] == "`" and "`" in rest):  # A backtick fence's info string can't hold a backtick.
                fence = (run[0], len(run))
        elif run[0] == fence[0] and len(run) >= fence[1] and not rest.strip():
            fence = None
    return fence is not None


def find_block(lines: list[str], section: str = OWNER) -> tuple[int, int] | None:
    """The indexes of the section's begin and end marker lines, or None if there's no block."""
    _, _, begin_tag, end_tag = markers(section)
    begins = [i for i, line in enumerate(lines) if line.strip().startswith(begin_tag)]
    ends = [i for i, line in enumerate(lines) if line.strip().startswith(end_tag)]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise BlockError("its orca-baseline marker lines are unmatched or repeated, so fix them by hand and rerun")
    return begins[0], ends[0]


def block_body(text: str, section: str = OWNER) -> str | None:
    lines = text.splitlines()
    span = find_block(lines, section)
    return None if span is None else "\n".join(lines[span[0] + 1 : span[1]])


def with_block(text: str, body: str, section: str = OWNER) -> str:
    """`text` with the block holding `body`, in place or added at the end. Nothing outside the block changes."""
    nl = "\r\n" if "\r\n" in text else "\n"
    begin, end, _, _ = markers(section)
    block = nl.join([begin, *body.split("\n"), end]) + nl
    lines = text.splitlines(keepends=True)
    span = find_block(lines, section)
    if in_code_block(lines, span[0] if span else len(lines)):
        raise BlockError(INSIDE_CODE)
    if span:
        return "".join(lines[: span[0]]) + block + "".join(lines[span[1] + 1 :])
    if not text:
        return block
    return text + ("" if text.endswith("\n") else nl) + nl + block


INSIDE_CODE = "the block would sit inside a fenced code block, where it's read as code, so close that block and rerun"


def without_block(text: str, section: str = OWNER) -> str:
    """`text` without the section's block, or the blank line that with_block put before it."""
    lines = text.splitlines(keepends=True)
    span = find_block(lines, section)
    if span is None:
        return text
    start, end = span
    if start and not lines[start - 1].strip():
        start -= 1
    return "".join(lines[:start]) + "".join(lines[end + 1 :])


def installed_tools() -> dict[str, Path]:
    """Each installed tool's global instructions file. See instruction_tools()."""
    return {
        name: path
        for name, (folder, command, path, _) in instruction_tools().items()
        if folder.is_dir() or shutil.which(command)
    }


def install_instructions(dry_run: bool) -> int:
    """Put each section into each installed tool's global instructions. Refuses from a linked git worktree."""
    worktree, checkout = linked_worktree()
    if worktree and not dry_run:
        where = f": {checkout}" if checkout else ", the clone that stays on main."
        raise WorktreeError(
            f"{REPO} is a git worktree. The global instructions would load the section from it until it is removed, "
            f"so nothing was changed. Run the installer from the permanent checkout{where}"
        )
    return sum(install_section(section, dry_run) for section in SECTIONS)


def install_section(section: str, dry_run: bool) -> int:
    try:
        files = instruction_files(section)
    except FileNotFoundError as error:
        for agent, path in installed_tools().items():
            print(f"conflict  {section_label(agent, section)}: {path}: {error}")
        return len(installed_tools())
    problems = 0
    for agent in instruction_tools():
        label = section_label(agent, section)
        if agent not in files:
            print(f"skipped   {label}: not installed on this machine")
            continue
        path, body = files[agent]
        try:
            old = read_kept(path) if path.exists() else ""
            new = with_block(old, body, section)
            if new == old:
                print(f"ok        {label}: {path}")
                continue
            print(f"{'update' if block_body(old, section) is not None else 'add':9s} {label}: {path}")
            if not dry_run:
                write_kept(path, new)
        except (OSError, UnicodeDecodeError, BlockError) as error:
            print(f"conflict  {label}: {path}: {error}")
            problems += 1
    return problems


def uninstall_instructions(dry_run: bool) -> int:
    """Remove each section's block from each tool's global instructions, from the permanent checkout only."""
    if linked_worktree()[0]:
        print("skipped   instructions: run --uninstall from the permanent checkout to remove the section")
        return 0
    problems = 0
    for section in SECTIONS:
        for agent, (_, _, path, _) in instruction_tools().items():
            label = section_label(agent, section)
            try:
                old = read_kept(path) if path.is_file() else ""
                new = without_block(old, section)
                if new != old:
                    print(f"remove    {label}: {path}")
                    if not dry_run:
                        write_kept(path, new)
            except (OSError, UnicodeDecodeError, BlockError) as error:
                print(f"conflict  {label}: {path}: {error}")
                problems += 1
    return 1 if problems else 0


def holds_section(agent: str, path: Path, body: str, section: str = OWNER) -> tuple[bool, str]:
    label, noun = f"{section_label(agent, section)}: {path}", section_noun(section)
    if not path.is_file():
        return False, f"{label} doesn't exist; run the installer"
    try:
        lines = read_kept(path).splitlines()
        span = find_block(lines, section)
    except (OSError, UnicodeDecodeError, BlockError) as error:
        return False, f"{label}: {error}"
    if span is None:
        return False, f"{label} doesn't load {noun}; run the installer"
    if "\n".join(lines[span[0] + 1 : span[1]]) != body:
        return False, f"{label} holds an out-of-date copy of {noun}; run the installer"
    if in_code_block(lines, span[0]):
        return False, f"{label}: {INSIDE_CODE}"
    source = section_file(section)
    return True, f"{label} loads {source}" if body == claude_import(source) else f"{label} holds the current {noun[4:]}"


def imports(text: str, target: Path) -> bool:
    """True when a line of `text`, outside any code block, is a Claude Code import of `target`."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        line = line.strip()
        if line.startswith("@") and not in_code_block(lines, index):
            path = os.path.expanduser(line[1:].replace("\\ ", " "))
            if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(target)):
                return True
    return False


def instruction_report() -> tuple[list[tuple[bool, str]], list[tuple[str, str]]]:
    """Whether each installed tool's global instructions load each current section, and the checks skipped."""
    results: list[tuple[bool, str]] = []
    skipped: list[tuple[str, str]] = []
    for section in SECTIONS:
        more, also_skipped = section_report(section)
        results += more
        skipped += also_skipped
    return results, skipped


def section_report(section: str) -> tuple[list[tuple[bool, str]], list[tuple[str, str]]]:
    results: list[tuple[bool, str]] = []
    skipped: list[tuple[str, str]] = []
    try:
        files = instruction_files(section)
    except FileNotFoundError as error:
        return [(False, f"{section_label(agent, section)}: {error}") for agent in installed_tools()], skipped
    for agent in instruction_tools():
        if agent in files:
            results.append(holds_section(agent, *files[agent], section))
        else:
            skipped.append((section_label(agent, section), "not installed on this machine"))
    # Orca runs Claude Code from a profile folder whose CLAUDE.md should import ~/.claude/CLAUDE.md.
    root = orca_profiles_root()
    noun = section_noun(section)
    if "claude" in files and root.is_dir():
        claude_md, body = files["claude"]
        claude_ok = holds_section("claude", claude_md, body, section)[0]
        for profile in sorted(p / "home" / "CLAUDE.md" for p in root.iterdir() if (p / "home").is_dir()):
            label = f"orca claude profile: {profile}" if section == OWNER else f"orca claude profile github rule: {profile}"
            try:
                text = read_kept(profile) if profile.is_file() else ""
                own = block_body(text, section)
            except (OSError, UnicodeDecodeError, BlockError) as error:
                results.append((False, f"{label}: {error}"))
                continue
            if own == body:
                results.append((True, f"{label} holds {noun}"))
            elif imports(text, claude_md):
                results.append((claude_ok, f"{label} loads {noun} through {claude_md}"))
            else:
                results.append((False, f"{label} doesn't load {claude_md} or {noun}"))
    return results, skipped


def prompt_holds(prompt: str, body: str) -> bool:
    """True when Codex's rendered prompt input holds the section's text."""
    return body.replace("\r\n", "\n") in prompt.replace("\r\n", "\n")


def check() -> int:
    """Report what each tool can see. Fail when an installed tool can't see the skills."""
    worktree, checkout = linked_worktree()
    if worktree:
        print(worktree_warning(checkout))
    skills = skill_dirs()
    failed: list[str] = []
    skipped: list[str] = []

    def report(ok: bool, label: str) -> None:
        print(f"{'ok' if ok else 'FAILED':9s} {label}")
        if not ok:
            failed.append(label)

    def skip(label: str, reason: str) -> None:
        print(f"skipped   {label}: {reason}")
        skipped.append(label)

    folders = agent_folders()
    for agent, folder in folders.items():
        for skill in skills:
            report(resolves_to(folder / skill.name, skill), f"{agent}: {folder / skill.name}")
    for name in SPOKES:
        if name not in folders:
            skip(name, "not installed on this machine")
    for agent, link in folder_links().items():
        report(resolves_to(link, SKILLS), f"{agent} skills folder: {link}")

    # Orca runs Claude Code from a profile folder whose skills folder should reach ~/.claude/skills.
    root = orca_profiles_root()
    profiles = sorted(p / "home" / "skills" for p in root.iterdir() if (p / "home").is_dir()) if root.is_dir() else []
    if profiles:
        for folder in profiles:
            for skill in skills:
                report(resolves_to(folder / skill.name, skill), f"orca claude profile: {folder / skill.name}")
    elif orca_detected():
        report(False, f"orca claude profiles: Orca is installed but no profiles were found under {root}")
    else:
        skip("orca claude profiles", f"Orca not detected (no Orca CLI on PATH and no {root})")

    # The section in each tool's global instructions, and in each Orca Claude profile.
    results, skipped_files = instruction_report()
    for ok, label in results:
        report(ok, label)
    for label, reason in skipped_files:
        skip(label, reason)

    codex = shutil.which("codex")
    sections: dict[str, dict[str, tuple[Path, str]]] = {}
    for section in SECTIONS:
        try:
            sections[section] = instruction_files(section)
        except FileNotFoundError:
            sections[section] = {}  # instruction_report() already failed each tool for the missing section.
    if codex is None:
        skip("codex catalog", "codex is not on PATH")
        if "codex" in sections[OWNER]:
            skip("codex prompt input", "codex is not on PATH")
    else:
        catalog, error = codex_catalog(codex)
        if error:
            report(False, f"codex catalog: {error}")
        else:
            for skill in skills:
                report(codex_lists(catalog, skill.name), f"codex catalog lists {skill.name} from {folders['shared']}")
            for section, files in sections.items():
                if "codex" not in files:
                    continue
                noun = section_noun(section)
                holds = prompt_holds(catalog, files["codex"][1])
                label = f"codex prompt input holds {noun} from {files['codex'][0]}"
                override = codex_override(codex_home())
                if not holds and override:
                    label += f" (Codex reads {override} instead; remove it or copy {noun} into it)"
                report(holds, label)

    # The check that keeps full paths, keys and tokens off GitHub: each agent's hook, and Git's.
    results, skipped_guard = guard_report()
    for ok, label in results:
        report(ok, label)
    for label, reason in skipped_guard:
        skip(label, reason)

    print(f"\n{len(failed)} failed, {len(skipped)} skipped.")
    if skipped:
        print("Skipped checks verify nothing about those tools: " + "; ".join(skipped) + ".")
    return 1 if failed else 0


# --- the check that keeps full paths, keys and tokens off GitHub -----------------------------------------------
#
# scripts/guard.py holds the check. The installer runs it from three places:
# - each agent's pre-tool hook, which stops a shell command that would post flagged text to GitHub, a git commit
#   whose message holds it, and git push --no-verify: Claude Code's settings.json, in ~/.claude and in each Orca
#   profile; Codex's hooks.json, with the trust entry Codex needs before it runs a hook; and the Antigravity CLI's
#   hooks.json;
# - Git's pre-push hook, in a folder the installer writes and sets as Git's global core.hooksPath, so a push from
#   any repository on this machine is checked. Each other hook in the folder runs the repository's own hook of that
#   name, so setting the path changes nothing else.
# Each entry sits beside Orca's hooks and leaves them as they are. --uninstall removes only these.

HOOK_TIMEOUT = 60  # seconds; a push's check reads every commit it sends
CLAUDE_MATCHER = "^(Bash|PowerShell|mcp__.*[Gg][Ii][Tt][Hh][Uu][Bb].*)$"
ANTIGRAVITY_GROUP = "orca-baseline-guard"
TRUST_MARK = "# orca-baseline: install_skills.py trusts its check's hook here"
GIT_HOOKS_VALUE = "~/.config/orca-baseline/git-hooks"  # written with ~, so .gitconfig shows no full path
GIT_HOOK_MARK = "# orca-baseline: install_skills.py writes this folder"
# The hooks Git runs that the folder passes on to each repository's own. Not passed on: reference-transaction and
# post-index-change, which Git runs so often that a hook for each would slow every command on Windows;
# push-to-checkout and proc-receive, whose mere presence changes what Git does; and fsmonitor-watchman, which Git
# runs only from core.fsmonitor. A repository that has one of the first four hears so from its pre-commit and
# pre-push hooks, rather than losing it unnoticed.
GIT_UNFORWARDED = ("reference-transaction", "post-index-change", "push-to-checkout", "proc-receive")
GIT_FORWARDED = (
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit", "prepare-commit-msg",
    "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-receive", "update",
    "post-receive", "post-update", "pre-auto-gc", "post-rewrite", "sendemail-validate", "p4-changelist",
    "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
)


def uv_path() -> str | None:
    """The uv that runs the check. `uv run` tells the script it starts where uv is, in UV."""
    uv = os.environ.get("UV")
    if uv and Path(uv).is_file():
        return uv
    return shutil.which("uv")


def guard_words(uv: str, *args: str) -> list[str]:
    return [uv, "run", "--quiet", "--no-project", str(GUARD), *args]


def command_line(words: list[str]) -> str:
    """`words` as one command line for the platform's shell: cmd.exe's on Windows, sh's elsewhere."""
    if not WINDOWS:
        return shlex.join(words)
    return " ".join(f'"{w}"' if not w or re.search(r'[\s&()^|<>"%!,;=]', w) else w for w in words)


def hook_handlers(uv: str) -> dict[str, dict]:
    """The hook each agent runs, by kind: Claude Code's runs uv itself, the others' run a command line."""
    codex = command_line(guard_words(uv, "hook", "--agent", "codex"))
    antigravity = command_line(guard_words(uv, "hook", "--agent", "antigravity"))
    if WINDOWS and antigravity.startswith('"'):
        antigravity = f'{os.environ.get("COMSPEC") or "cmd.exe"} /d /s /c "{antigravity}"'  # cmd.exe would strip one quote
    return {
        "claude": {"type": "command", "command": uv, "args": guard_words(uv, "hook", "--agent", "claude")[1:],
                   "timeout": HOOK_TIMEOUT},
        "codex": {"type": "command", "command": codex, "timeout": HOOK_TIMEOUT},
        "antigravity": {"type": "command", "command": antigravity, "timeout": HOOK_TIMEOUT},
    }


def hook_group(kind: str, handler: dict) -> dict:
    if kind == "claude":
        return {"matcher": CLAUDE_MATCHER, "hooks": [handler]}
    if kind == "antigravity":
        return {"matcher": "*", "hooks": [handler]}
    return {"hooks": [handler]}


# The command this installer writes for a hook, wherever its checkout or uv is: uv runs guard.py with no more words
# than these, so a hook someone else wrote that only names the same script, with options of its own, isn't ours.
OUR_HOOK = re.compile(r"""\brun(?: --[a-z-]+)* ["']?[^"']*[\\/]scripts[\\/]guard\.py["']? hook --agent """
                      r"""(?:claude|codex|antigravity)["']?$""")


def is_ours(handler: object) -> bool:
    """Whether a hook is the one this installer writes, wherever its checkout or uv is."""
    if not isinstance(handler, dict):
        return False
    args = handler.get("args") if isinstance(handler.get("args"), list) else []
    text = " ".join(str(part) for part in [handler.get("command", ""), *args]).strip()
    return OUR_HOOK.search(text) is not None


class HookFile(NamedTuple):
    label: str  # such as "claude hook" or "orca claude profile hook"
    path: Path
    kind: str  # claude, codex or antigravity


def codex_homes() -> list[Path]:
    """Codex's home, and the real ~/.codex, which Orca copies hooks from into each Codex session it starts."""
    homes = [codex_home()] if codex_home().is_dir() or shutil.which("codex") else []
    real = Path.home() / ".codex"
    if real.is_dir() and all(os.path.normcase(os.path.abspath(real)) != os.path.normcase(os.path.abspath(h))
                             for h in homes):
        homes.append(real)
    return homes


def hook_files() -> tuple[list[HookFile], list[str]]:
    """Each hooks file the check goes in, and each agent skipped because it isn't installed."""
    home, files, skipped = Path.home(), [], []
    if (home / ".claude").is_dir() or shutil.which("claude"):
        files.append(HookFile("claude hook", home / ".claude" / "settings.json", "claude"))
    else:
        skipped.append("claude hook")
    root = orca_profiles_root()
    if root.is_dir():
        for profile in sorted(p / "home" for p in root.iterdir() if (p / "home").is_dir()):
            files.append(HookFile("orca claude profile hook", profile / "settings.json", "claude"))
    homes = codex_homes()
    for codex in homes:
        files.append(HookFile("codex hook", codex / "hooks.json", "codex"))
    if not homes:
        skipped.append("codex hook")
    if (home / ".gemini").is_dir() or shutil.which("agy"):
        files.append(HookFile("antigravity hook", home / ".gemini" / "config" / "hooks.json", "antigravity"))
    else:
        skipped.append("antigravity hook")
    return files, skipped


def read_json(path: Path) -> tuple[dict, str]:
    """A JSON file's object and its text as it is; an empty object for a file that doesn't exist yet."""
    text = read_kept(path) if path.exists() else ""
    if not text.strip():
        return {}, text
    data = json.loads(text.removeprefix("\ufeff"))
    if not isinstance(data, dict):
        raise ValueError("it doesn't hold a JSON object")
    return data, text


def json_text(data: dict, old: str) -> str:
    """`data` as JSON, written the way `old` was: its indent, its line endings and its byte order mark."""
    indent = re.search(r'^([ \t]+)"', old, re.MULTILINE)
    nl = "\r\n" if "\r\n" in old else "\n"
    text = json.dumps(data, indent=indent.group(1) if indent else 2, ensure_ascii=False)
    return ("\ufeff" if old.startswith("\ufeff") else "") + text.replace("\n", nl) + nl


def pre_tool_groups(data: dict, kind: str) -> list:
    """The agent's list of PreToolUse hook groups in its hooks file, made if missing. Raises ValueError if malformed."""
    if kind == "antigravity":
        container = data.setdefault(ANTIGRAVITY_GROUP, {})
    else:
        container = data.setdefault("hooks", {})
    if not isinstance(container, dict):
        raise ValueError("its hooks aren't a JSON object")
    groups = container.setdefault("PreToolUse", [])
    if not isinstance(groups, list):
        raise ValueError("its PreToolUse hooks aren't a list")
    return groups


def our_places(groups: list) -> list[tuple[int, int]]:
    return [(g, h) for g, group in enumerate(groups) if isinstance(group, dict)
            for h, handler in enumerate(group.get("hooks") or []) if is_ours(handler)]


def holds_hook(data: dict, kind: str, group: dict) -> bool:
    """Whether the hooks file runs the check once, as `group` says, and nothing else of this check's."""
    try:
        groups = pre_tool_groups(copy.deepcopy(data), kind)
    except ValueError:
        return False
    return group in groups and len(our_places(groups)) == 1


def without_hook(data: dict, kind: str) -> dict:
    """`data` without this check's hooks, and without a list or group that held only them."""
    data = copy.deepcopy(data)
    if kind == "antigravity":
        data.pop(ANTIGRAVITY_GROUP, None)
        return data
    hooks = data.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get("PreToolUse"), list):
        return data
    kept = []
    for group in hooks["PreToolUse"]:
        if isinstance(group, dict) and isinstance(group.get("hooks"), list) and any(map(is_ours, group["hooks"])):
            group = {**group, "hooks": [h for h in group["hooks"] if not is_ours(h)]}
            if not group["hooks"]:
                continue
        kept.append(group)
    if kept:
        hooks["PreToolUse"] = kept
    else:
        del hooks["PreToolUse"]
        if not hooks:
            del data["hooks"]
    return data


def with_hook(data: dict, kind: str, group: dict) -> dict:
    if holds_hook(data, kind, group):
        return data
    data = without_hook(data, kind)
    pre_tool_groups(data, kind).append(group)
    return data


def codex_hash(event: str, group: dict) -> str:
    """The hash Codex keeps in config.toml for a hook group it trusts: SHA-256 of the group's settings as JSON."""
    handlers = [{"async": bool(h.get("async", False)), "command": h["command"], "timeout": h["timeout"], "type": "command"}
                | ({"statusMessage": h["statusMessage"]} if "statusMessage" in h else {})
                for h in group["hooks"]]
    identity = {"event_name": event, "hooks": handlers} | ({"matcher": group["matcher"]} if "matcher" in group else {})
    text = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def codex_trust(hooks_json: Path, data: dict) -> dict[str, dict]:
    """The config.toml entries that tell Codex it may run this check's hook, at the place it holds in hooks.json.

    Codex names a hook by its hooks.json path, as Codex writes it, its event, and its place in the list; on
    Windows it has written the path with each kind of slash, so each gets an entry.
    """
    groups = data.get("hooks", {}).get("PreToolUse", []) if isinstance(data.get("hooks"), dict) else []
    places = our_places(groups) if isinstance(groups, list) else []
    if not places:
        return {}
    g, h = places[0]
    trusted = {"enabled": True, "trusted_hash": codex_hash("pre_tool_use", {**groups[g], "hooks": [groups[g]["hooks"][h]]})}
    forms = dict.fromkeys([str(hooks_json), hooks_json.as_posix()] if WINDOWS else [str(hooks_json)])
    return {f"{form}:pre_tool_use:{g}:{h}": dict(trusted) for form in forms}


def toml_key(key: str) -> str:
    if "'" not in key and not re.search(r"[\x00-\x1f\x7f]", key):
        return f"'{key}'"
    return json.dumps(key, ensure_ascii=False)


def table_key(line: str) -> tuple[str, ...] | None:
    """The key a TOML table header names, such as ("hooks", "state", "<name>"), or None if it isn't a header."""
    stripped = line.strip()
    if not stripped.startswith("[") or stripped.startswith("[["):
        return None
    try:
        node: object = tomllib.loads(stripped)
    except tomllib.TOMLDecodeError:
        return None
    keys: list[str] = []
    while isinstance(node, dict) and len(node) == 1:
        key, node = next(iter(node.items()))
        keys.append(key)
    return tuple(keys) if node == {} else None


def is_boundary(line: str) -> bool:
    stripped = line.strip()
    if stripped.startswith("[["):
        try:
            tomllib.loads(stripped)
            return True
        except tomllib.TOMLDecodeError:
            return False
    return table_key(line) is not None


def trust_state(text: str) -> dict:
    try:
        state = tomllib.loads(text).get("hooks", {}).get("state", {})
    except tomllib.TOMLDecodeError:
        return {}
    return state if isinstance(state, dict) else {}


def marked_keys(lines: list[str]) -> set[str]:
    """The hooks.state entries this installer wrote, each under its marker comment."""
    keys = set()
    for i, line in enumerate(lines):
        key = table_key(line)
        if key and len(key) == 3 and key[:2] == ("hooks", "state") and i and lines[i - 1].strip() == TRUST_MARK:
            keys.add(key[2])
    return keys


def with_trust(text: str, remove: set[str], add: dict[str, dict]) -> str:
    """config.toml's text with the hooks.state entries in `remove`, and each this installer wrote, taken out, and
    those in `add` written at the end, each under the marker comment. The rest of the text stays as it is.

    Raises ValueError if the result wouldn't parse as the same settings, changed only as asked.
    """
    lines = text.splitlines(keepends=True)
    nl = "\r\n" if "\r\n" in text else "\n"
    remove = set(remove) | marked_keys([line.rstrip("\r\n") for line in lines])
    bounds = [i for i, line in enumerate(lines) if is_boundary(line)] + [len(lines)]
    drop: set[int] = set()
    for i, start in enumerate(bounds[:-1]):
        key = table_key(lines[start])
        if not (key and len(key) == 3 and key[:2] == ("hooks", "state") and key[2] in remove):
            continue
        end = bounds[i + 1]
        while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
            end -= 1  # a comment or blank line before the next table belongs to that table
        first = start
        if first and lines[first - 1].strip() == TRUST_MARK:
            first -= 1
        if first and not lines[first - 1].strip():
            first -= 1
        drop |= set(range(first, end))
    kept = "".join(line for i, line in enumerate(lines) if i not in drop)
    for key, value in add.items():
        if kept and not kept.endswith("\n"):
            kept += nl
        kept += nl + TRUST_MARK + nl + f"[hooks.state.{toml_key(key)}]" + nl
        kept += f"enabled = {'true' if value['enabled'] else 'false'}" + nl
        kept += f"trusted_hash = {json.dumps(value['trusted_hash'])}" + nl
    old = tomllib.loads(text) if text.strip() else {}
    expected = copy.deepcopy(old)
    state = expected.setdefault("hooks", {}).setdefault("state", {})
    for key in remove:
        state.pop(key, None)
    state.update(copy.deepcopy(add))
    if tomllib.loads(kept) != prune_empty(expected):
        raise ValueError("its hook settings couldn't be changed without touching others, so change them by hand")
    return kept


def prune_empty(settings: dict) -> dict:
    hooks = settings.get("hooks")
    if isinstance(hooks, dict) and hooks.get("state") == {}:
        del hooks["state"]
    if hooks == {}:
        del settings["hooks"]
    return settings


def holds_trust(text: str, trust: dict[str, dict]) -> bool:
    state = trust_state(text)
    marked = marked_keys(text.splitlines())
    return bool(trust) and all(state.get(k) == v for k, v in trust.items()) and marked <= set(trust)


def install_hooks(dry_run: bool) -> int:
    """Put the check's hook into each installed agent's hooks file, beside any hook already there."""
    files, skipped = hook_files()
    for label in skipped:
        print(f"skipped   {label}: not installed on this machine")
    if not files:
        return 0
    uv = uv_path()
    if uv is None:
        for f in files:
            print(f"conflict  {f.label}: {f.path}: uv isn't on PATH, and the hook runs the check with it")
        return len(files)
    handlers, problems = hook_handlers(uv), 0
    for f in files:
        group = hook_group(f.kind, handlers[f.kind])
        try:
            data, old = read_json(f.path)
            new = with_hook(data, f.kind, group)
            if new == data:
                print(f"ok        {f.label}: {f.path}")
            else:
                print(f"{'update' if our_places(pre_tool_groups(copy.deepcopy(data), f.kind)) else 'add':9s} "
                      f"{f.label}: {f.path}")
                if not dry_run:
                    write_kept(f.path, json_text(new, old))
            if f.kind == "codex":
                problems += install_trust(f.path, new, dry_run)
        except (OSError, UnicodeDecodeError, ValueError) as error:
            print(f"conflict  {f.label}: {f.path}: {error}")
            problems += 1
    return problems


def install_trust(hooks_json: Path, data: dict, dry_run: bool) -> int:
    config = hooks_json.with_name("config.toml")
    label = f"codex hook trust: {config}"
    try:
        old = read_kept(config) if config.exists() else ""
        trust = codex_trust(hooks_json, data)
        if holds_trust(old, trust):
            print(f"ok        {label}")
            return 0
        new = with_trust(old, set(trust), trust)
        print(f"{'update' if marked_keys(old.splitlines()) else 'add':9s} {label}")
        if not dry_run:
            write_kept(config, new)
        return 0
    except (OSError, UnicodeDecodeError, ValueError, tomllib.TOMLDecodeError) as error:
        print(f"conflict  {label}: {error}")
        return 1


def uninstall_hooks(dry_run: bool) -> int:
    files, _ = hook_files()
    problems = 0
    for f in files:
        try:
            if not f.path.is_file():
                continue
            data, old = read_json(f.path)
            new = without_hook(data, f.kind)
            if f.kind == "codex":
                config = f.path.with_name("config.toml")
                text = read_kept(config) if config.is_file() else ""
                ours = set(codex_trust(f.path, data)) & set(trust_state(text))
                if ours or marked_keys(text.splitlines()):
                    print(f"remove    codex hook trust: {config}")
                    if not dry_run:
                        write_kept(config, with_trust(text, ours, {}))
            if new != data:
                print(f"remove    {f.label}: {f.path}")
                if not dry_run:
                    write_kept(f.path, json_text(new, old))
        except (OSError, UnicodeDecodeError, ValueError, tomllib.TOMLDecodeError) as error:
            print(f"conflict  {f.label}: {f.path}: {error}")
            problems += 1
    return problems


# Git's hooks

def git_hooks_folder() -> Path:
    return Path.home() / ".config" / "orca-baseline" / "git-hooks"


def sh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


# How each hook finds the repository's own hooks folder without starting another program, which on Windows costs
# more than the rest of the hook: Git runs a hook from the top of the working tree, or from the repository itself
# when it has none, and sets GIT_DIR in a linked worktree, whose commondir file names the main repository.
FIND_OWN_HOOK = """d=${GIT_DIR:-}
if [ -z "$d" ]; then
  if [ -d .git ]; then d=.git
  elif [ -f .git ]; then read -r d < .git; d=${d#gitdir: }
  else d=.
  fi
fi
if [ -f "$d/commondir" ]; then
  read -r c < "$d/commondir"
  case $c in /*|[A-Za-z]:*) d=$c ;; *) d=$d/$c ;; esac
fi
own=$d/hooks/%s
"""
# Said from a repository's pre-commit and pre-push hooks when it has a hook the folder can't pass on.
WARN_UNFORWARDED = (f"for h in {' '.join(GIT_UNFORWARDED)}; do\n"
                    '  if [ -f "$d/hooks/$h" ] && [ -x "$d/hooks/$h" ]; then\n'
                    "    echo \"orca-baseline: this repository's own $h hook doesn't run while Git's global hooks path is "
                    "orca-baseline's. See 'Keep paths and keys off GitHub' in orca-baseline's README.\" >&2\n"
                    "  fi\n"
                    "done\n")


def git_hook_texts(uv: str) -> dict[str, str]:
    """Each file of the Git hooks folder, by name."""
    head = (f"#!/bin/sh\n{GIT_HOOK_MARK}, sets it as Git's global core.hooksPath, and rewrites it on each run.\n")
    texts = {}
    for name in GIT_FORWARDED:
        texts[name] = (head + "# This hook only runs the repository's own hook of this name, as Git would without the path.\n"
                       + FIND_OWN_HOOK % name + (WARN_UNFORWARDED if name == "pre-commit" else "")
                       + 'if [ -f "$own" ] && [ -x "$own" ] && ! [ "$own" -ef "$0" ]; then exec "$own" "$@"; fi\n'
                         "exit 0\n")
    uv_sh, guard_sh = sh_quote(Path(uv).as_posix()), sh_quote(GUARD.as_posix())
    texts["pre-push"] = (
        head + "# It checks each commit the push sends for full paths, keys and tokens, then runs the repository's\n"
        "# own pre-push hook, if it has one.\n"
        "input=$(cat)\n"
        f"uv={uv_sh}\n"
        f"guard={guard_sh}\n"
        '[ -f "$uv" ] || uv=$(command -v uv) || uv=\n'
        'if [ -z "$uv" ] || ! [ -f "$guard" ]; then\n'
        "  echo \"orca-baseline's check couldn't start, because uv or scripts/guard.py has moved, so it refused this push."
        " Run scripts/install_skills.py from orca-baseline's permanent checkout again.\" >&2\n"
        "  exit 1\n"
        "fi\n"
        'if [ -n "$input" ]; then printf \'%s\\n\' "$input"; fi | "$uv" run --quiet --no-project "$guard" pre-push "$@" '
        "|| exit 1\n"
        + FIND_OWN_HOOK % "pre-push" + WARN_UNFORWARDED
        + 'if [ -f "$own" ] && [ -x "$own" ] && ! [ "$own" -ef "$0" ]; then\n'
          '  if [ -n "$input" ]; then printf \'%s\\n\' "$input"; fi | "$own" "$@"\n'
          "  exit $?\n"
          "fi\n"
          "exit 0\n")
    return texts


def git_env() -> dict[str, str]:
    """The environment for Git, with its home where this script's is, so --global means the same file to both."""
    return {**os.environ, "HOME": str(Path.home())}


def run_git(*args: str, cwd: Path | None = None, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=git_env(), cwd=cwd, input=stdin, timeout=120)


def global_hooks_path() -> str | None:
    result = run_git("config", "--global", "--get", "core.hooksPath")
    return result.stdout.strip() or None if result.returncode == 0 else None


def is_our_hooks_path(value: str) -> bool:
    expanded = str(Path.home()) + value[1:] if value.startswith("~") else value
    return os.path.normcase(os.path.abspath(expanded)) == os.path.normcase(os.path.abspath(git_hooks_folder()))


def folder_state(folder: Path, texts: dict[str, str]) -> tuple[list[str], list[str]]:
    """The files missing or out of date, and the files of ours that no longer belong."""
    changed = []
    for name, text in texts.items():
        try:
            if read_kept(folder / name) != text:
                changed.append(name)
        except (OSError, UnicodeDecodeError):
            changed.append(name)
    stale = [p.name for p in sorted(folder.iterdir()) if p.is_file() and p.name not in texts and is_our_file(p)] \
        if folder.is_dir() else []
    return changed, stale


def is_our_file(path: Path) -> bool:
    try:
        return GIT_HOOK_MARK in read_kept(path)
    except (OSError, UnicodeDecodeError):
        return False


def install_git_hooks(dry_run: bool) -> int:
    """Write the Git hooks folder and make it Git's global hooks path, unless another folder already is."""
    if shutil.which("git") is None:
        print("skipped   git hooks: git is not on PATH")
        return 0
    folder, label = git_hooks_folder(), f"git hooks: {git_hooks_folder()}"
    uv = uv_path()
    if uv is None:
        print(f"conflict  {label}: uv isn't on PATH, and the pre-push hook runs the check with it")
        return 1
    try:
        current = global_hooks_path()
        if current is not None and not is_our_hooks_path(current):
            print(f"conflict  git hooks path: Git's global core.hooksPath is already {current}, so this machine's pushes "
                  "can't get the check's pre-push hook; see the README")
            return 1
        texts = git_hook_texts(uv)
        changed, stale = folder_state(folder, texts)
        foreign = [name for name in changed if (folder / name).exists() and not is_our_file(folder / name)]
        if foreign:
            print(f"conflict  {label}: {', '.join(foreign)} wasn't written by this installer, so it was left alone; move "
                  "it out of the folder and run the installer again")
            return 1
        if not changed and not stale:
            print(f"ok        {label}")
        else:
            print(f"{'update' if folder.is_dir() else 'add':9s} {label}")
            if not dry_run:
                folder.mkdir(parents=True, exist_ok=True)
                for name in changed:
                    write_kept(folder / name, texts[name])
                    os.chmod(folder / name, 0o755)
                for name in stale:
                    (folder / name).unlink()
        if current is None:
            print(f"set       git hooks path: Git's global core.hooksPath = {GIT_HOOKS_VALUE}")
            if not dry_run:
                result = run_git("config", "--global", "core.hooksPath", GIT_HOOKS_VALUE)
                if result.returncode != 0:
                    raise OSError(result.stderr.strip() or f"git config exited {result.returncode}")
        else:
            print(f"ok        git hooks path: Git's global core.hooksPath is {current}")
        return 0
    except (OSError, UnicodeDecodeError, subprocess.SubprocessError) as error:
        print(f"conflict  {label}: {error}")
        return 1


def uninstall_git_hooks(dry_run: bool) -> int:
    if shutil.which("git") is None:
        return 0
    folder = git_hooks_folder()
    try:
        current = global_hooks_path()
        if current is not None and is_our_hooks_path(current):
            print(f"remove    git hooks path: Git's global core.hooksPath, {current}")
            if not dry_run:
                result = run_git("config", "--global", "--unset", "core.hooksPath")
                if result.returncode != 0:
                    raise OSError(result.stderr.strip() or f"git config exited {result.returncode}")
        if folder.is_dir():
            ours = [p for p in sorted(folder.iterdir()) if p.is_file() and is_our_file(p)]
            if ours:
                print(f"remove    git hooks: {folder}")
            if not dry_run:
                for path in ours:
                    path.unlink()
                for empty in (folder, folder.parent):
                    if empty.is_dir() and not any(empty.iterdir()):
                        empty.rmdir()
        return 0
    except (OSError, subprocess.SubprocessError) as error:
        print(f"conflict  git hooks: {error}")
        return 1


def install_guard(dry_run: bool) -> int:
    """Install the check's hooks for each agent and for Git. Refuses from a linked git worktree."""
    worktree, checkout = linked_worktree()
    if worktree and not dry_run:
        where = f": {checkout}" if checkout else ", the clone that stays on main."
        raise WorktreeError(
            f"{REPO} is a git worktree. The hooks would run the check from it until it is removed, "
            f"so nothing was changed. Run the installer from the permanent checkout{where}"
        )
    return install_hooks(dry_run) + install_git_hooks(dry_run)


def uninstall_guard(dry_run: bool) -> int:
    if linked_worktree()[0]:
        print("skipped   hooks: run --uninstall from the permanent checkout to remove the check's hooks")
        return 0
    return 1 if uninstall_hooks(dry_run) + uninstall_git_hooks(dry_run) else 0


# What --check runs to see the check work, with made-up text only.

def made_up_key() -> str:
    """A token in GitHub's format that was never real, built here so no file holds one."""
    return "gh" + "p_" + "0rcaBase1ineCheck" + "0" * 19


def hook_payload(text: str) -> str:
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(Path.home()),
                       "tool_input": {"command": f'gh issue comment 1 --body "{text}"'}})


def run_hook_command(kind: str, handler: dict, payload: str) -> subprocess.CompletedProcess:
    """Run an installed hook the way its agent does, with `payload` on stdin."""
    run = dict(input=payload, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if kind == "claude":
        return subprocess.run([handler["command"], *handler.get("args", [])], **run)
    command = handler["command"]
    if WINDOWS:
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        line = f'{comspec} /C "{command}"' if kind == "codex" else f'{comspec} /d /s /c "{command}"'
        return subprocess.run(line, **run)
    shell = os.environ.get("SHELL") or "/bin/sh"
    return subprocess.run([shell, "-lc", command] if kind == "codex" else ["/bin/sh", "-c", command], **run)


def hook_works(kind: str, handler: dict) -> str | None:
    """None if the hook stops a comment that holds a made-up key and lets one with ~ through; else what went wrong."""
    try:
        stopped = run_hook_command(kind, handler, hook_payload(f"the token is {made_up_key()}"))
        passed = run_hook_command(kind, handler, hook_payload("the notes are in ~/notes"))
    except (OSError, subprocess.SubprocessError) as error:
        return f"it couldn't run ({error})"
    if kind == "antigravity":
        denied = lambda r: r.returncode == 0 and '"deny"' in r.stdout  # noqa: E731
        if not denied(stopped):
            return f"it didn't deny a comment holding a made-up key (exit {stopped.returncode})"
        if passed.returncode != 0 or denied(passed):
            return f"it didn't let a comment with ~ through (exit {passed.returncode})"
        return None
    if stopped.returncode != 2 or "orca-baseline's check stopped" not in stopped.stderr:
        return f"it didn't stop a comment holding a made-up key (exit {stopped.returncode}: {stopped.stderr.strip()[:200]})"
    if passed.returncode != 0:
        return f"it didn't let a comment with ~ through (exit {passed.returncode}: {passed.stderr.strip()[:200]})"
    return None


def push_works() -> str | None:
    """None if, in a throwaway repository, a push holding a made-up key is refused, and a clean one goes through
    and runs the repository's own pre-push hook; else what went wrong."""
    with tempfile.TemporaryDirectory(prefix="orca-baseline-push-check-") as tmp:
        remote, work = Path(tmp) / "remote.git", Path(tmp) / "work"
        who = ["-c", "user.name=orca-baseline check", "-c", "user.email=check@example.invalid",
               "-c", "commit.gpgsign=false"]
        steps = [(["init", "-q", "--bare", str(remote)], None), (["init", "-q", str(work)], None)]
        for args, cwd in steps:
            result = run_git(*args, cwd=cwd)
            if result.returncode != 0:
                return f"git {args[0]} failed: {result.stderr.strip()[:200]}"
        own = work / ".git" / "hooks" / "pre-push"
        own.write_text("#!/bin/sh\necho ran > own-pre-push-ran\n", encoding="utf-8", newline="\n")
        os.chmod(own, 0o755)

        def commit_and_push(name: str, text: str) -> subprocess.CompletedProcess:
            (work / name).write_text(text, encoding="utf-8")
            for args in (["add", name], [*who, "commit", "-q", "-m", f"Add {name}"]):
                result = run_git(*args, cwd=work)
                if result.returncode != 0:
                    raise OSError(f"git {args[0]} failed: {result.stderr.strip()[:200]}")
            return run_git("push", "-q", str(remote), "HEAD:refs/heads/check", cwd=work)

        try:
            clean = commit_and_push("notes.md", "The notes are in ~/notes.\n")
            if clean.returncode != 0:
                return f"it refused a clean push: {clean.stderr.strip()[:300]}"
            if not (work / "own-pre-push-ran").is_file():
                return "a clean push went through without running the repository's own pre-push hook"
            flagged = commit_and_push("token.md", f"The token is {made_up_key()}.\n")
        except (OSError, subprocess.SubprocessError) as error:
            return str(error)
        if flagged.returncode == 0:
            return "it let a push holding a made-up key through"
        if "orca-baseline's check stopped this push" not in flagged.stderr:
            return f"a push holding a made-up key failed, but not on the check: {flagged.stderr.strip()[:300]}"
    return None


def guard_report() -> tuple[list[tuple[bool, str]], list[tuple[str, str]]]:
    """Whether each agent's hook and Git's run the check, and work, and the checks skipped."""
    results: list[tuple[bool, str]] = []
    files, skipped_files = hook_files()
    skipped = [(label, "not installed on this machine") for label in skipped_files]
    uv = uv_path()
    if files and uv is None:
        results.append((False, "hooks: uv isn't on PATH, and each hook runs the check with it"))
    handlers = hook_handlers(uv) if uv else {}
    working: set[str] = set()
    for f in files:
        label = f"{f.label}: {f.path}"
        try:
            data, _ = read_json(f.path)
        except (OSError, UnicodeDecodeError, ValueError) as error:
            results.append((False, f"{label}: {error}"))
            continue
        if not handlers or not holds_hook(data, f.kind, hook_group(f.kind, handlers[f.kind])):
            results.append((False, f"{label} doesn't run the current check; run the installer"))
            continue
        results.append((True, f"{label} runs the check"))
        if f.kind == "codex":
            config = f.path.with_name("config.toml")
            try:
                text = read_kept(config) if config.is_file() else ""
            except (OSError, UnicodeDecodeError) as error:
                results.append((False, f"codex hook trust: {config}: {error}"))
            else:
                results.append((True, f"codex hook trust: {config} trusts the check's hook")
                               if holds_trust(text, codex_trust(f.path, data))
                               else (False, f"codex hook trust: {config} doesn't trust the check's hook; run the installer"))
        working.add(f.kind)
    for kind in sorted(working):
        problem = hook_works(kind, handlers[kind])
        results.append((problem is None, f"{kind} hook stops a comment holding a made-up key and lets one with ~ through"
                        if problem is None else f"{kind} hook: {problem}"))

    if shutil.which("git") is None:
        skipped.append(("git hooks", "git is not on PATH"))
        return results, skipped
    try:
        current = global_hooks_path()
    except (OSError, subprocess.SubprocessError) as error:
        results.append((False, f"git hooks path: {error}"))
        return results, skipped
    if current is None or not is_our_hooks_path(current):
        results.append((False, f"git hooks path: Git's global core.hooksPath is {current or 'not set'}, not "
                               f"{GIT_HOOKS_VALUE}; run the installer"))
        return results, skipped
    results.append((True, f"git hooks path: Git's global core.hooksPath is {current}"))
    changed, stale = folder_state(git_hooks_folder(), git_hook_texts(uv)) if uv else (["pre-push"], [])
    if changed or stale:
        results.append((False, f"git hooks: {git_hooks_folder()} is out of date; run the installer"))
        return results, skipped
    results.append((True, f"git hooks: {git_hooks_folder()} holds the current hooks"))
    problem = push_works()
    results.append((problem is None, "git pre-push hook refuses a push holding a made-up key, lets a clean one through, "
                                     "and runs the repository's own pre-push hook"
                    if problem is None else f"git pre-push hook: {problem}"))
    return results, skipped


def codex_catalog(codex: str) -> tuple[str, str]:
    """Codex's rendered prompt input as text, or an error message."""
    try:
        result = subprocess.run(
            [codex, "debug", "prompt-input"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=REPO,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return "", f"could not run codex debug prompt-input ({error})"
    if result.returncode != 0:
        return "", f"codex debug prompt-input exited {result.returncode}: {result.stderr.strip()[:200]}"
    return prompt_text(result.stdout), ""


def prompt_text(raw: str) -> str:
    """Join every string in Codex's rendered prompt input, which is JSON."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    parts: list[str] = []
    stack: list[object] = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            parts.append(node)
        elif isinstance(node, dict):
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return "\n".join(parts)


def codex_lists(catalog: str, name: str) -> bool:
    """True when Codex's skill catalog has an entry for `name` under ~/.agents/skills.

    Entries look like `(file: r0/<name>/SKILL.md)`, where the catalog maps each
    alias to its root, for example `r0` = `C:/Users/<you>/.agents/skills`.
    Matching only real entries avoids counting a mere mention of the path.
    """
    root = agent_folders()["shared"].as_posix()
    roots = [re.escape(root)]
    roots += re.findall(rf"`(r\d+)` = `{re.escape(root)}/?`", catalog, flags=re.IGNORECASE)
    entry = rf"\(file: (?:{'|'.join(roots)})/{re.escape(name)}/SKILL\.md\)"
    return re.search(entry, catalog, flags=re.IGNORECASE) is not None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Link this repo's skills into the folders coding agents read, load its two sections in each tool, "
                    "and install the check that keeps full paths, keys and tokens off GitHub."
    )
    parser.add_argument("--check", action="store_true", help="only report what each tool can see")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without changing anything")
    parser.add_argument("--force", action="store_true", help="replace links that point somewhere else, never real folders")
    parser.add_argument(
        "--uninstall", action="store_true",
        help="remove the links that point into this checkout, the sections' blocks, and the check's hooks"
    )
    args = parser.parse_args()

    if args.check:
        return check()
    if args.uninstall:
        return uninstall(args.dry_run)
    try:
        # A tool on PATH that hasn't run yet gets its skill links and its instructions in the same run.
        problems = install(args.dry_run, args.force, frozenset(installed_tools()))
        problems += install_instructions(args.dry_run)
        problems += install_guard(args.dry_run)
    except WorktreeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.dry_run:
        return 1 if problems else 0
    print()
    failed = check() or problems
    print("\nStart new agent sessions to pick up the skills, the sections and the hooks; open sessions won't see them.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
