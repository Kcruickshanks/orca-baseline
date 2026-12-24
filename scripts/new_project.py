# /// script
# requires-python = ">=3.13"
# ///
"""Create a private GitHub repo from your project template, set it up, clone it, and register it in Orca.

Uses the GitHub CLI and Orca's CLI. Before creating anything, it checks the template and the
destination, and confirms the role skills are linked on this machine, installing them with
install_skills.py if they aren't. It then creates the local folder, creates the repo from the
template, applies the settings every project uses (squash merges only, branches deleted after
merge), waits for GitHub to finish copying the template, and clones the repo into that folder.
Last, it registers the clone in Orca with origin/main as its base branch. If Orca isn't
available, or either Orca command fails, it warns and prints both commands to run later.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # Importing the installer must not write __pycache__ into the checkout, even in a dry run.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard  # noqa: E402  (the check beside this script, which keeps full paths and keys off GitHub)
import install_skills  # noqa: E402  (the installer beside this script)

SETTINGS = [
    "--enable-squash-merge",
    "--enable-merge-commit=false",
    "--enable-rebase-merge=false",
    "--delete-branch-on-merge",
]
NAME = re.compile(r"^[A-Za-z0-9._-]+$")
COPY_TIMEOUT_SECONDS = 60
GH = shutil.which("gh")
# On Linux, `orca` is usually the GNOME screen reader; Orca's CLI is `orca-ide` there.
ORCA = "orca-ide" if sys.platform.startswith("linux") else "orca"
ORCA_TIMEOUT_SECONDS = 60
BASE_REF = "origin/main"
WINDOWS = sys.platform == "win32"
# Printed commands use the host's usual shell: PowerShell on Windows, a POSIX shell elsewhere.
RUN_IN = " in PowerShell" if WINDOWS else ""
POWERSHELL_QUOTES = "'\u2018\u2019\u201a\u201b"  # PowerShell treats each of these as a single quote.
POWERSHELL_PLAIN = re.compile(r"^[A-Za-z0-9_./:\\=+-]+$")


def gh(*args: str, capture: bool = False) -> str:
    """Run a GitHub CLI command. Raise RuntimeError with its error if it fails."""
    result = subprocess.run([GH, *args], capture_output=capture, text=True, encoding="utf-8")
    if result.returncode != 0:
        detail = f": {result.stderr.strip()}" if capture and result.stderr else ""
        raise RuntimeError(f"gh {' '.join(args[:2])} failed (exit {result.returncode}){detail}")
    return result.stdout.strip() if capture else ""


def command_line(args: list[str]) -> str:
    """A command to paste into the host's shell, with each argument kept whole.

    On Windows that is PowerShell: arguments that need it go in single quotes, which keep
    everything literal, and each quote inside is doubled. Elsewhere, POSIX shell quoting.
    """
    if not WINDOWS:
        return shlex.join(args)

    def quote(arg: str) -> str:
        if POWERSHELL_PLAIN.match(arg):
            return arg
        return "'" + "".join(c * 2 if c in POWERSHELL_QUOTES else c for c in arg) + "'"

    return " ".join(quote(arg) for arg in args)


def show(prefix: str, args: list[str], cli: str = "gh") -> None:
    print(f"{prefix}: {command_line([cli, *args])}")


def check_destination(destination: Path) -> list[Path]:
    """Check, without changing anything, that destination can become a new folder here.

    Returns the folders a real run will create, outermost first. Raises ValueError if
    the path can't work on this machine.
    """
    # lexists also sees broken links and junctions, which exists() treats as absent.
    if os.path.lexists(destination):
        raise ValueError(f"{destination} already exists; choose another name or --parent.")
    isreserved = getattr(os.path, "isreserved", None)  # Windows only
    if isreserved is not None and isreserved(str(destination)):
        raise ValueError(f"{destination} uses a name this machine reserves; choose another name or --parent.")
    missing = [destination]
    probe = destination.parent
    while not os.path.lexists(probe):
        if probe.parent == probe:
            raise ValueError(f"{probe} doesn't exist on this machine; choose another --parent.")
        missing.append(probe)
        probe = probe.parent
    if not probe.is_dir():
        raise ValueError(f"{probe} is not a folder; choose another --parent.")
    return list(reversed(missing))


def git_common_dir(checkout: Path) -> Path | None:
    """The git folder a checkout shares with its worktrees, or None if its .git can't be read or followed."""
    dot_git = checkout / ".git"
    if dot_git.is_dir():
        return dot_git.resolve()
    try:
        text = dot_git.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not text.startswith("gitdir:"):
        return None
    gitdir = checkout / text.removeprefix("gitdir:").strip()  # An absolute path replaces `checkout`.
    try:
        return (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except FileNotFoundError:  # No commondir: a --separate-git-dir checkout, whose git folder is the shared one.
        return gitdir.resolve() if gitdir.is_dir() else None
    except (OSError, UnicodeDecodeError):
        return None


def is_permanent_checkout(candidate: Path, common: Path) -> bool:
    """Whether candidate is a permanent checkout, with this project's installer, of the repository whose git folder is common.

    A folder that git's layout merely suggests doesn't count. The git folder of a
    --separate-git-dir clone can sit anywhere, even in a folder named .git, so the folder that
    holds it may be no checkout at all.
    """
    return (
        (candidate / "scripts" / "install_skills.py").is_file()
        and install_skills.linked_worktree(candidate) == (False, None)
        and git_common_dir(candidate) == common
    )


def permanent_skills() -> Path | None:
    """The skills folder the links should point at, the permanent checkout's, or None if that can't be confirmed.

    From the permanent checkout, that is its own. From a linked worktree, it is where the existing
    links point, if that is a permanent checkout of this same repository (see is_permanent_checkout).
    Links into a worktree never qualify. The checkout install_skills.linked_worktree() infers from
    commondir isn't used: for a --separate-git-dir clone it can be the folder that holds the git folder.
    """
    if not install_skills.linked_worktree()[0]:
        return install_skills.SKILLS
    common = git_common_dir(install_skills.REPO)
    shared = install_skills.agent_folders()["shared"]
    if common is None or not shared.is_dir():
        return None
    for link in sorted(shared.iterdir()):
        if not install_skills.is_link(link):
            continue
        try:
            target = link.resolve(strict=True)
        except OSError:
            continue
        if target.parent.name == "skills" and (target / "SKILL.md").is_file() and is_permanent_checkout(target.parent.parent, common):
            return target.parent
    return None


def missing_skill_links() -> list[str]:
    """Each skill link install_skills.py would add or fix here, as '<agent>: <link>'.

    Empty when every link is in place. None when there is nothing confirmed to compare against:
    the permanent checkout's skills (see permanent_skills) can't be confirmed, or hold no skills.
    The worktree's own skills never stand in for them, so an unconfirmed installation can't pass
    as a complete one.
    """
    root = permanent_skills()
    skills = sorted(p for p in root.iterdir() if (p / "SKILL.md").is_file()) if root is not None and root.is_dir() else []
    if not skills:
        return None
    return [
        f"{agent}: {folder / skill.name}"
        for agent, folder in install_skills.agent_folders().items()
        for skill in skills
        if not install_skills.resolves_to(folder / skill.name, skill)
    ]


def ensure_skills(dry_run: bool) -> None:
    """Confirm the role skills are linked on this machine, and install them with install_skills.py if not.

    A dry run shows the installer's plan instead. Skips the installer's Codex catalog check,
    which is slow. Raises RuntimeError, before anything is created, if the installer refuses
    (from a git worktree), reports a conflict, or has no skills to link, or if the skills still
    aren't confirmed after it runs.
    """
    missing = missing_skill_links()
    if missing == []:
        print("checked: the role skills are installed on this machine")
        return
    if missing is None:
        print("the role skills can't be confirmed on this machine: no permanent checkout with skills to compare the links against")
    else:
        print(f"the role skills are missing {len(missing)} link(s) on this machine")
    worktree, checkout = install_skills.linked_worktree()
    if missing is None and not worktree:
        # This is the permanent checkout, but its skills folder is missing or empty: there is nothing to install.
        stop = "so a real run would stop here." if dry_run else "Nothing was created."
        raise RuntimeError(f"{install_skills.SKILLS} holds no skills to link, {stop}")
    if dry_run:
        if worktree:
            for link in missing or []:
                print(f"  missing   {link}")
            common = git_common_dir(install_skills.REPO)
            confirmed = checkout is not None and common is not None and is_permanent_checkout(checkout, common)
            where = f": {checkout}" if confirmed else ", the clone that stays on main"
            raise RuntimeError(
                f"{install_skills.REPO} is a git worktree, and the installer won't change links from one, so a real run "
                f"would stop here. Run from the permanent checkout{where}"
            )
        print("would install them; the installer's dry run:")
        problems = install_skills.install(dry_run=True, force=False)
        if problems:
            raise RuntimeError(f"The installer reported {problems} conflict(s) above, so a real run would stop here.")
        return
    print("installing them with install_skills.py:")
    try:
        problems = install_skills.install(dry_run=False, force=False)
    except install_skills.WorktreeError as error:
        raise RuntimeError(f"{error}\nNothing was created. Run new_project.py from the permanent checkout too.") from None
    except OSError as error:
        raise RuntimeError(f"The installer stopped ({error}). Nothing was created.") from None
    if problems:
        raise RuntimeError(f"The installer reported {problems} conflict(s) above. Nothing was created; fix them and rerun.")
    if missing_skill_links() != []:
        raise RuntimeError("The installer finished, but the role skills still can't be confirmed on this machine. Nothing was created.")
    print()


def create_destination(folders: list[Path]) -> list[Path]:
    """Create the folders, outermost first. Return only the ones this run created.

    A parent that another process creates meanwhile is used but not claimed, so cleanup
    never removes it. If the destination itself appears meanwhile, the run stops.
    """
    created: list[Path] = []
    for folder in folders:
        try:
            folder.mkdir()
        except FileExistsError:
            if folder != folders[-1] and folder.is_dir():
                continue
            remove_created(created)
            raise ValueError(f"{folder} appeared while preparing it; choose another name or --parent.")
        except OSError as error:
            remove_created(created)
            raise ValueError(f"Can't create the folder {folder} on this machine ({error}); choose another name or --parent.")
        created.append(folder)
    return created


def remove_created(created: list[Path]) -> None:
    """Remove folders this run created, deepest first, if they're still empty."""
    for folder in reversed(created):
        try:
            folder.rmdir()
        except OSError:
            pass


def wait_for_content(repo: str, destination: Path) -> None:
    """GitHub copies a template in the background; wait until the new repo has a commit."""
    deadline = time.monotonic() + COPY_TIMEOUT_SECONDS
    last_error = ""
    while time.monotonic() < deadline:
        result = subprocess.run(
            [GH, "api", f"repos/{repo}/commits?per_page=1", "--jq", "length"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if result.returncode == 0 and result.stdout.strip() == "1":
            return
        last_error = result.stderr.strip() or f"commits: {result.stdout.strip() or 'none'}"
        time.sleep(2)
    raise RuntimeError(
        f"Couldn't confirm {repo} has its template content after {COPY_TIMEOUT_SECONDS}s (last response: {last_error})"
    )


def orca_commands(destination: Path) -> list[list[str]]:
    """Register the clone in Orca, then start its workspaces from main on GitHub."""
    return [
        ["repo", "add", "--path", str(destination), "--kind", "git"],
        ["repo", "set-base-ref", "--repo", f"path:{destination}", "--ref", BASE_REF],
    ]


def register_in_orca(destination: Path) -> bool:
    """Run the Orca commands in order. If Orca isn't available or one fails, warn, print both, and return False."""
    commands = orca_commands(destination)
    cli = shutil.which(ORCA)
    problem = f"Orca's CLI ({ORCA}) isn't on PATH" if cli is None else ""
    for args in (commands if cli else []):
        show("run", args, ORCA)
        try:
            result = subprocess.run(
                [cli, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=ORCA_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            problem = f"{ORCA} {' '.join(args[:2])} failed ({error})"
            break
        if result.returncode != 0:
            detail = (result.stderr.strip() or result.stdout.strip())[:500]
            problem = f"{ORCA} {' '.join(args[:2])} failed (exit {result.returncode}){': ' + detail if detail else ''}"
            break
    if not problem:
        return True
    print(f"\nwarning: {problem}.")
    print(f"The project is ready, but Orca doesn't have it with its base branch yet. Once Orca is available, run{RUN_IN}:")
    for args in commands:
        print(f"  {command_line([ORCA, *args])}")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="name of the new repo, for example my-project")
    parser.add_argument("--parent", type=Path, default=Path.cwd(), help="folder to clone into (default: current folder)")
    parser.add_argument("--template", help="template repo as owner/name (default: <your account>/project-template)")
    parser.add_argument("--description", default="", help="repo description on GitHub")
    parser.add_argument("--public", action="store_true", help="create a public repo instead of a private one")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="run the read-only checks and show the plan without creating, installing or registering anything",
    )
    args = parser.parse_args()

    # Everything this script sends to GitHub, checked before it shows or sends any of it.
    sent = [(args.name, "the repo's name"), (args.template or "", "the --template text"),
            (args.description, "the --description text")]
    if found := guard.unique([f for text, where in sent for f in guard.findings(text, where)]):
        sys.exit(f"Not created: orca-baseline's check found {'; '.join(map(str, found))}, which must not reach GitHub. "
                 "Write the home folder as ~, take out each key or token, naming the variable that holds it instead, "
                 "and run this again.")
    if GH is None:
        sys.exit("The GitHub CLI (gh) isn't on PATH. Install it and sign in with `gh auth login`.")
    if not NAME.match(args.name) or args.name in {".", ".."}:
        sys.exit("Repo names may use only letters, digits, '.', '-' and '_', and can't be '.' or '..'.")

    try:
        owner = gh("api", "user", "--jq", ".login", capture=True)
        template = args.template or f"{owner}/project-template"
        if gh("repo", "view", template, "--json", "isTemplate", "--jq", ".isTemplate", capture=True) != "true":
            sys.exit(f"{template} isn't marked as a template repo on GitHub.")
    except RuntimeError as error:
        sys.exit(str(error))

    repo = f"{owner}/{args.name}"
    destination = args.parent.expanduser().resolve() / args.name
    try:
        folders = check_destination(destination)
    except ValueError as error:
        sys.exit(str(error))

    try:
        ensure_skills(args.dry_run)
    except RuntimeError as error:
        sys.exit(str(error))

    create = ["repo", "create", repo, "--template", template, "--public" if args.public else "--private"]
    if args.description:
        create += ["--description", args.description]
    edit = ["repo", "edit", repo, *SETTINGS]
    clone = ["repo", "clone", repo, str(destination)]

    if args.dry_run:
        print(f"checked: {destination} passed the read-only checks")
        print(f"would create {len(folders)} folder(s), ending with {destination}")
        show("would run", create)
        show("would run", edit)
        print(f"would wait for GitHub to copy {template}, then run: {command_line(['gh', *clone])}")
        for orca_args in orca_commands(destination):
            show("would run", orca_args, ORCA)
        if shutil.which(ORCA) is None:
            print(f"warning: Orca's CLI ({ORCA}) isn't on PATH, so a real run would print the two Orca commands to run later")
        return 0

    try:
        created = create_destination(folders)
    except ValueError as error:
        sys.exit(str(error))

    remote_created = False
    try:
        show("run", create)
        gh(*create)
        remote_created = True
        show("run", edit)
        gh(*edit)
        wait_for_content(repo, destination)
        show("run", clone)
        gh(*clone)
    except RuntimeError as error:
        remove_created(created)
        finish = ""
        if remote_created:
            finish = (
                f"\n{repo} exists on GitHub. To finish by hand, run{RUN_IN}:\n"
                f"  {command_line(['gh', *edit])}\n  {command_line(['gh', *clone])}"
            )
            finish += "".join(f"\n  {command_line([ORCA, *orca_args])}" for orca_args in orca_commands(destination))
        sys.exit(f"{error}{finish}")

    registered = register_in_orca(destination)

    print(f"\nCreated {repo} in {destination}" + (f", registered in Orca with base branch {BASE_REF}." if registered else "."))
    print("Next: fill in '# Project specifics', list high-risk paths and check the model defaults in AGENTS.md.")
    print("Complete the README and submit the changes on a short-lived branch with a pull request.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
