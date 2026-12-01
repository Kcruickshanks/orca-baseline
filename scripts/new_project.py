# /// script
# requires-python = ">=3.12"
# ///
"""Create a private GitHub repo from your project template, set it up, and clone it.

Uses the GitHub CLI: creates the repo from the template, applies the settings every
project uses (squash merges only, branches deleted after merge), waits for GitHub to
finish copying the template, then clones the repo into a new folder.
"""

from __future__ import annotations

import argparse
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


def gh(*args: str, capture: bool = False) -> str:
    """Run a GitHub CLI command, stopping with its error if it fails."""
    result = subprocess.run(["gh", *args], capture_output=capture, text=True, encoding="utf-8")
    if result.returncode != 0:
        detail = f": {result.stderr.strip()}" if capture and result.stderr else ""
        sys.exit(f"gh {' '.join(args[:2])} failed (exit {result.returncode}){detail}")
    return result.stdout.strip() if capture else ""


def change(dry_run: bool, *args: str) -> None:
    """Show a command that changes something, and run it unless this is a dry run."""
    print(f"{'would run' if dry_run else 'run'}: {shlex.join(['gh', *args])}")
    if not dry_run:
        gh(*args)


def wait_for_content(repo: str) -> None:
    """GitHub copies a template in the background; wait until the new repo has a commit."""
    deadline = time.monotonic() + COPY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["gh", "api", f"repos/{repo}/commits?per_page=1", "--jq", "length"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        if result.returncode == 0 and result.stdout.strip() == "1":
            return
        time.sleep(2)
    sys.exit(f"{repo} was created but still has no commits after {COPY_TIMEOUT_SECONDS}s; clone it later with: gh repo clone {repo}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="name of the new repo, for example my-project")
    parser.add_argument("--parent", type=Path, default=Path.cwd(), help="folder to clone into (default: current folder)")
    parser.add_argument("--template", help="template repo as owner/name (default: <your account>/project-template)")
    parser.add_argument("--description", default="", help="repo description on GitHub")
    parser.add_argument("--public", action="store_true", help="create a public repo instead of a private one")
    parser.add_argument("--dry-run", action="store_true", help="check everything and show the plan without creating anything")
    args = parser.parse_args()

    if shutil.which("gh") is None:
        sys.exit("The GitHub CLI (gh) isn't on PATH. Install it and sign in with `gh auth login`.")
    if not NAME.match(args.name):
        sys.exit("Repo names may use only letters, digits, '.', '-' and '_'.")

    owner = gh("api", "user", "--jq", ".login", capture=True)
    template = args.template or f"{owner}/project-template"
    if gh("repo", "view", template, "--json", "isTemplate", "--jq", ".isTemplate", capture=True) != "true":
        sys.exit(f"{template} isn't marked as a template repo on GitHub.")

    repo = f"{owner}/{args.name}"
    destination = args.parent.expanduser().resolve() / args.name
    if destination.exists():
        sys.exit(f"{destination} already exists; choose another name or --parent.")

    visibility = "--public" if args.public else "--private"
    create = ["repo", "create", repo, "--template", template, visibility]
    if args.description:
        create += ["--description", args.description]

    change(args.dry_run, *create)
    change(args.dry_run, "repo", "edit", repo, *SETTINGS)
    if args.dry_run:
        print(f"would wait for GitHub to copy {template}, then run: {shlex.join(['gh', 'repo', 'clone', repo, str(destination)])}")
        return 0
    wait_for_content(repo)
    change(False, "repo", "clone", repo, str(destination))

    print(f"\nCreated {repo} in {destination}.")
    print("Next: fill in '# Project specifics' and the Roles models in AGENTS.md, and the README sections,")
    print("on a short-lived branch with a pull request.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
