# /// script
# requires-python = ">=3.12"
# ///
"""Link this repo's skills into the folders coding agents read.

Every skill is linked into ~/.agents/skills, the shared folder. Codex, GitHub
Copilot, OpenCode and Goose read it directly, as do other tools that follow
that convention. Tools that read only their own folder are listed in SPOKES
and get a link there too, on machines where they are installed. Orca's Claude
profiles link their skills folder to ~/.claude/skills. Each link points back
into this checkout, so `git pull` updates the skills in place.

Windows gets directory junctions, created through the Windows API rather than
the Command Prompt, so paths are taken literally and neither admin rights nor
Developer Mode is needed. macOS and Linux get symlinks.

Run it only from the permanent checkout, the clone that stays on main. Links
made from a git worktree would break, for every agent on the machine, once the
worktree is removed, so from a worktree it refuses to change links.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / "skills"
WINDOWS = sys.platform == "win32"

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


def agent_folders() -> dict[str, Path]:
    """The shared folder plus the folder of each spoke tool installed here."""
    home = Path.home()
    folders = {"shared": home / SHARED}
    for name, (marker, folder) in SPOKES.items():
        if (home / marker).is_dir():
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


def points_into_repo(link: Path) -> bool:
    try:
        raw = os.readlink(link)
    except OSError:
        return False
    target = Path(raw.removeprefix("\\\\?\\"))
    return os.path.normcase(target.parent) == os.path.normcase(SKILLS)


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


def install(dry_run: bool, force: bool) -> int:
    """Link every skill into each agent folder. Refuses to change links from a linked git worktree."""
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
    folders = agent_folders()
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
    return problems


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
    return 0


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

    codex = shutil.which("codex")
    if codex is None:
        skip("codex catalog", "codex is not on PATH")
    else:
        catalog, error = codex_catalog(codex)
        if error:
            report(False, f"codex catalog: {error}")
        else:
            for skill in skills:
                report(codex_lists(catalog, skill.name), f"codex catalog lists {skill.name} from {folders['shared']}")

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
    parser = argparse.ArgumentParser(description="Link this repo's skills into the folders coding agents read.")
    parser.add_argument("--check", action="store_true", help="only report what each tool can see")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without changing anything")
    parser.add_argument("--force", action="store_true", help="replace links that point somewhere else, never real folders")
    parser.add_argument("--uninstall", action="store_true", help="remove the links that point into this checkout")
    args = parser.parse_args()

    if args.check:
        return check()
    if args.uninstall:
        return uninstall(args.dry_run)
    try:
        problems = install(args.dry_run, args.force)
    except WorktreeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.dry_run:
        return 1 if problems else 0
    print()
    failed = check() or problems
    print("\nStart new agent sessions to pick up the skills; open sessions won't see them.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
