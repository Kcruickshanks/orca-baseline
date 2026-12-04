"""Helpers shared by the reviewer's scripts. Standard library only."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


def utf8_output() -> None:
    """Print UTF-8 whatever the console's code page, so no character stops a run."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def run(cmd: list[str], cwd: Path | None = None, timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run a command from an argument list, never through a shell."""
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
    )


def gh_command() -> list[str]:
    """The GitHub CLI to call. REVIEWER_GH overrides it, which the tests use for a fake."""
    override = os.environ.get("REVIEWER_GH")
    if override:
        return [sys.executable, override] if override.endswith(".py") else [override]
    found = shutil.which("gh")
    if not found:
        raise SystemExit("error: the GitHub CLI (gh) isn't on PATH")
    return [found]


def repo_slug(repo: Path) -> str | None:
    """owner/repo from the checkout's origin URL, or None."""
    out = run(["git", "-C", str(repo), "remote", "get-url", "origin"])
    m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", out.stdout.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def parse_ref(ref: str, default_slug: str | None) -> tuple[str, str, int]:
    """Read `29`, `#29`, `owner/repo#29` or a GitHub pull request or issue URL as (owner, repo, number)."""
    ref = ref.strip()
    m = re.fullmatch(r"https?://github\.com/([^/]+)/([^/]+)/(?:pull|issues)/(\d+)(?:[/#?].*)?", ref)
    if m:
        return m.group(1), m.group(2), int(m.group(3))
    m = re.fullmatch(r"([^/\s#]+)/([^/\s#]+)#(\d+)", ref)
    if m:
        return m.group(1), m.group(2), int(m.group(3))
    m = re.fullmatch(r"#?(\d+)", ref)
    if m:
        if not default_slug:
            raise SystemExit(f"error: can't tell which repository {ref!r} is in; write it as owner/repo#{m.group(1)}")
        owner, repo = default_slug.split("/", 1)
        return owner, repo, int(m.group(1))
    raise SystemExit(f"error: {ref!r} isn't a pull request or issue reference")


def label(owner: str, repo: str, number: int) -> str:
    return f"{owner}/{repo}#{number}"
