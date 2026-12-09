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

Run it only from the permanent checkout, the clone that stays on main. Links
made from a git worktree would break, for every agent on the machine, once the
worktree is removed, so from a worktree it refuses to change links or files.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / "skills"
SECTION = REPO / "talking-to-the-owner.md"
WINDOWS = sys.platform == "win32"

# The lines around the section in each global instructions file. The installer
# finds a block by the start of each line, so the rest of a marker can change.
BEGIN = "<!-- orca-baseline talking-to-the-owner begin: install_skills.py writes this block; edit the section in orca-baseline -->"
END = "<!-- orca-baseline talking-to-the-owner end -->"
BEGIN_TAG = "<!-- orca-baseline talking-to-the-owner begin"
END_TAG = "<!-- orca-baseline talking-to-the-owner end"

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
    return uninstall_instructions(dry_run)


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


def instruction_files() -> dict[str, tuple[Path, str]]:
    """Each installed tool's global instructions file, with what its block should hold.

    Raises FileNotFoundError when the section file is missing.
    """
    if not SECTION.is_file():
        raise FileNotFoundError(f"the section file {SECTION} is missing")
    text = SECTION.read_text(encoding="utf-8").strip()
    hows = {name: how for name, (_, _, _, how) in instruction_tools().items()}
    return {name: (path, claude_import() if hows[name] == "import" else text) for name, path in installed_tools().items()}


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


def find_block(lines: list[str]) -> tuple[int, int] | None:
    """The indexes of the begin and end marker lines, or None if there's no block."""
    begins = [i for i, line in enumerate(lines) if line.strip().startswith(BEGIN_TAG)]
    ends = [i for i, line in enumerate(lines) if line.strip().startswith(END_TAG)]
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        raise BlockError("its orca-baseline marker lines are unmatched or repeated, so fix them by hand and rerun")
    return begins[0], ends[0]


def block_body(text: str) -> str | None:
    lines = text.splitlines()
    span = find_block(lines)
    return None if span is None else "\n".join(lines[span[0] + 1 : span[1]])


def with_block(text: str, body: str) -> str:
    """`text` with the block holding `body`, in place or added at the end. Nothing outside the block changes."""
    nl = "\r\n" if "\r\n" in text else "\n"
    block = nl.join([BEGIN, *body.split("\n"), END]) + nl
    lines = text.splitlines(keepends=True)
    span = find_block(lines)
    if in_code_block(lines, span[0] if span else len(lines)):
        raise BlockError(INSIDE_CODE)
    if span:
        return "".join(lines[: span[0]]) + block + "".join(lines[span[1] + 1 :])
    if not text:
        return block
    return text + ("" if text.endswith("\n") else nl) + nl + block


INSIDE_CODE = "the block would sit inside a fenced code block, where it's read as code, so close that block and rerun"


def without_block(text: str) -> str:
    """`text` without the block, or the blank line that with_block put before it."""
    lines = text.splitlines(keepends=True)
    span = find_block(lines)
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
    """Put the section into each installed tool's global instructions. Refuses from a linked git worktree."""
    worktree, checkout = linked_worktree()
    if worktree and not dry_run:
        where = f": {checkout}" if checkout else ", the clone that stays on main."
        raise WorktreeError(
            f"{REPO} is a git worktree. The global instructions would load the section from it until it is removed, "
            f"so nothing was changed. Run the installer from the permanent checkout{where}"
        )
    try:
        files = instruction_files()
    except FileNotFoundError as error:
        for agent, path in installed_tools().items():
            print(f"conflict  {agent} instructions: {path}: {error}")
        return len(installed_tools())
    problems = 0
    for agent in instruction_tools():
        if agent not in files:
            print(f"skipped   {agent} instructions: not installed on this machine")
            continue
        path, body = files[agent]
        try:
            old = read_kept(path) if path.exists() else ""
            new = with_block(old, body)
            if new == old:
                print(f"ok        {agent} instructions: {path}")
                continue
            print(f"{'update' if block_body(old) is not None else 'add':9s} {agent} instructions: {path}")
            if not dry_run:
                write_kept(path, new)
        except (OSError, UnicodeDecodeError, BlockError) as error:
            print(f"conflict  {agent} instructions: {path}: {error}")
            problems += 1
    return problems


def uninstall_instructions(dry_run: bool) -> int:
    """Remove the section's block from each tool's global instructions, from the permanent checkout only."""
    if linked_worktree()[0]:
        print("skipped   instructions: run --uninstall from the permanent checkout to remove the section")
        return 0
    problems = 0
    for agent, (_, _, path, _) in instruction_tools().items():
        try:
            old = read_kept(path) if path.is_file() else ""
            new = without_block(old)
            if new != old:
                print(f"remove    {agent} instructions: {path}")
                if not dry_run:
                    write_kept(path, new)
        except (OSError, UnicodeDecodeError, BlockError) as error:
            print(f"conflict  {agent} instructions: {path}: {error}")
            problems += 1
    return 1 if problems else 0


def holds_section(agent: str, path: Path, body: str) -> tuple[bool, str]:
    label = f"{agent} instructions: {path}"
    if not path.is_file():
        return False, f"{label} doesn't exist; run the installer"
    try:
        lines = read_kept(path).splitlines()
        span = find_block(lines)
    except (OSError, UnicodeDecodeError, BlockError) as error:
        return False, f"{label}: {error}"
    if span is None:
        return False, f"{label} doesn't load the section; run the installer"
    if "\n".join(lines[span[0] + 1 : span[1]]) != body:
        return False, f"{label} holds an out-of-date copy of the section; run the installer"
    if in_code_block(lines, span[0]):
        return False, f"{label}: {INSIDE_CODE}"
    return True, f"{label} loads {SECTION}" if body == claude_import() else f"{label} holds the current section"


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
    """Whether each installed tool's global instructions load the current section, and the checks skipped."""
    results: list[tuple[bool, str]] = []
    skipped: list[tuple[str, str]] = []
    try:
        files = instruction_files()
    except FileNotFoundError as error:
        return [(False, f"{agent} instructions: {error}") for agent in installed_tools()], skipped
    for agent in instruction_tools():
        if agent in files:
            results.append(holds_section(agent, *files[agent]))
        else:
            skipped.append((f"{agent} instructions", "not installed on this machine"))
    # Orca runs Claude Code from a profile folder whose CLAUDE.md should import ~/.claude/CLAUDE.md.
    root = orca_profiles_root()
    if "claude" in files and root.is_dir():
        claude_md, body = files["claude"]
        claude_ok = holds_section("claude", claude_md, body)[0]
        for profile in sorted(p / "home" / "CLAUDE.md" for p in root.iterdir() if (p / "home").is_dir()):
            label = f"orca claude profile: {profile}"
            try:
                text = read_kept(profile) if profile.is_file() else ""
                own = block_body(text)
            except (OSError, UnicodeDecodeError, BlockError) as error:
                results.append((False, f"{label}: {error}"))
                continue
            if own == body:
                results.append((True, f"{label} holds the section"))
            elif imports(text, claude_md):
                results.append((claude_ok, f"{label} loads the section through {claude_md}"))
            else:
                results.append((False, f"{label} doesn't load {claude_md} or the section"))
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
    try:
        files = instruction_files()
    except FileNotFoundError:
        files = {}  # instruction_report() already failed each tool for the missing section.
    if codex is None:
        skip("codex catalog", "codex is not on PATH")
        if "codex" in files:
            skip("codex prompt input", "codex is not on PATH")
    else:
        catalog, error = codex_catalog(codex)
        if error:
            report(False, f"codex catalog: {error}")
        else:
            for skill in skills:
                report(codex_lists(catalog, skill.name), f"codex catalog lists {skill.name} from {folders['shared']}")
            if "codex" in files:
                holds = prompt_holds(catalog, files["codex"][1])
                label = f"codex prompt input holds the section from {files['codex'][0]}"
                override = codex_override(codex_home())
                if not holds and override:
                    label += f" (Codex reads {override} instead; remove it or copy the section into it)"
                report(holds, label)

    print(f"\n{len(failed)} failed, {len(skipped)} skipped.")
    if skipped:
        print("Skipped checks verify nothing about those tools: " + "; ".join(skipped) + ".")
    return 1 if failed else 0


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
        description="Link this repo's skills into the folders coding agents read, and load its owner section in each tool."
    )
    parser.add_argument("--check", action="store_true", help="only report what each tool can see")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without changing anything")
    parser.add_argument("--force", action="store_true", help="replace links that point somewhere else, never real folders")
    parser.add_argument(
        "--uninstall", action="store_true", help="remove the links that point into this checkout, and the section's blocks"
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
    except WorktreeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.dry_run:
        return 1 if problems else 0
    print()
    failed = check() or problems
    print("\nStart new agent sessions to pick up the skills and the section; open sessions won't see them.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
