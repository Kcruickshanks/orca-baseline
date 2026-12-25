"""Helpers shared by the reviewer's scripts. Standard library only."""

from __future__ import annotations

import hashlib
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


def comment_key(link: str) -> tuple[str, str] | None:
    """(owner/repo, comment id) from a link to an issue or pull request comment, or None."""
    m = re.fullmatch(r"https?://github\.com/([^/\s]+/[^/\s]+)/(?:pull|issues)/\d+#issuecomment-(\d+)", link.strip())
    return (m.group(1).lower(), m.group(2)) if m else None


def text_digest(text: str) -> str:
    """The SHA-256 of a text, the same whichever line endings a file, a prompt or GitHub gives it."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def guard():
    """orca-baseline's check for full paths, keys and tokens, scripts/guard.py in the checkout these skills are in.

    Each script that posts to GitHub runs it on what it posts, because a script's own call to gh is out of reach of
    the hooks that check an agent's commands.
    """
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    try:
        import guard as module
    except ImportError:
        raise SystemExit(f"error: orca-baseline's check, {scripts / 'guard.py'}, is missing, so nothing was posted") from None
    return module


def flagged(text: str, what: str, home: str | None = None) -> str:
    """What the check finds in `text` that must not reach GitHub, as one line naming each finding and its line but
    never its text, or "" when there's nothing. `what` names the text, such as the report file."""
    module = guard()
    return "; ".join(str(f) for f in module.unique(module.findings(text, what, home)))


FIX_FLAGGED = ("write the home folder as ~, take out each key, token or session ID, naming the variable that holds "
               "it instead, and run this again")
