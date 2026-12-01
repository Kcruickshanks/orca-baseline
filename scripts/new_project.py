# /// script
# requires-python = ">=3.13"
# ///
"""Create a private GitHub repo from your project template, set it up, and clone it.

Uses the GitHub CLI. Before changing anything on GitHub, it checks the template and
creates the local folder, so a bad name or path stops the run early. It then creates
the repo from the template, applies the settings every project uses (squash merges
only, branches deleted after merge), waits for GitHub to finish copying the
template, and clones the repo into that folder.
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

SETTINGS = [
    "--enable-squash-merge",
    "--enable-merge-commit=false",
    "--enable-rebase-merge=false",
    "--delete-branch-on-merge",
]
NAME = re.compile(r"^[A-Za-z0-9._-]+$")
COPY_TIMEOUT_SECONDS = 60
GH = shutil.which("gh")


def gh(*args: str, capture: bool = False) -> str:
    """Run a GitHub CLI command. Raise RuntimeError with its error if it fails."""
    result = subprocess.run([GH, *args], capture_output=capture, text=True, encoding="utf-8")
    if result.returncode != 0:
        detail = f": {result.stderr.strip()}" if capture and result.stderr else ""
        raise RuntimeError(f"gh {' '.join(args[:2])} failed (exit {result.returncode}){detail}")
    return result.stdout.strip() if capture else ""


def show(prefix: str, args: list[str]) -> None:
    print(f"{prefix}: {shlex.join(['gh', *args])}")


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
        help="check everything, including that the folder can be created, and show the plan without creating anything",
    )
    args = parser.parse_args()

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

    create = ["repo", "create", repo, "--template", template, "--public" if args.public else "--private"]
    if args.description:
        create += ["--description", args.description]
    edit = ["repo", "edit", repo, *SETTINGS]
    clone = ["repo", "clone", repo, str(destination)]

    if args.dry_run:
        print(f"checked: {destination} can be created on this machine")
        print(f"would create {len(folders)} folder(s), ending with {destination}")
        show("would run", create)
        show("would run", edit)
        print(f"would wait for GitHub to copy {template}, then run: {shlex.join(['gh', *clone])}")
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
                f"\n{repo} exists on GitHub. To finish by hand, run:\n"
                f"  {shlex.join(['gh', *edit])}\n  {shlex.join(['gh', *clone])}"
            )
        sys.exit(f"{error}{finish}")

    print(f"\nCreated {repo} in {destination}.")
    print("Next: fill in '# Project specifics' and the Roles models in AGENTS.md, and the README sections,")
    print("on a short-lived branch with a pull request.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
