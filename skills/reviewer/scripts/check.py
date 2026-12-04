# /// script
# requires-python = ">=3.12"
# ///
"""Run verification commands through Bash, in one call, and print each one's result.

    uv run check.py --repo <checkout> --file <commands.txt>
    uv run check.py --repo <checkout> -- "<command>" "<command>" ...

Prefer --file, with one command per line: Windows PowerShell 5.1 strips the
double quotes inside arguments it passes to programs, which breaks commands
such as `rg "a|b" skills`, while a file reaches Bash untouched.

Each command runs in the checkout through Bash: Git's own Bash on Windows (not
WSL's), and the system Bash on macOS and Linux. So commands written for Bash,
with pipes, `$?` or `test`, work the same on every host, whatever shell called
this script. For each command it prints the exit status, the time taken and
the output (stdout and stderr together). A failing command is reported, not
fatal: read each exit status against what the request expects, such as
"no matches" for a search that should find nothing.

Long output is cut to --max-lines lines; the full output is saved to a file
whose path the result names.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import run, utf8_output  # noqa: E402


def find_bash() -> str:
    if os.name == "nt":
        exec_path = run(["git", "--exec-path"]).stdout.strip()  # <Git>/mingw64/libexec/git-core
        if exec_path:
            candidate = Path(exec_path).parents[2] / "bin" / "bash.exe"
            if candidate.is_file():
                return str(candidate)
        found = shutil.which("bash")
        if found and "system32" not in found.lower():  # System32's bash is WSL's
            return found
        raise SystemExit("error: can't find Git's Bash; is Git for Windows installed?")
    return shutil.which("bash") or "/bin/sh"


def read_commands(path: Path) -> str:
    """The file's text, whether it's plain UTF-8 or carries a byte-order mark.

    Windows PowerShell 5.1 writes UTF-16 with a mark when you use ">", and
    UTF-8 with a mark when you use Set-Content -Encoding UTF8.
    """
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def main() -> int:
    utf8_output()
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repo", type=Path, default=Path("."), help="the checkout to run the commands in (default: here)")
    p.add_argument("--max-lines", type=int, default=40, help="lines of output to show per command (default: 40)")
    p.add_argument("--timeout", type=float, default=600, help="seconds to allow each command (default: 600)")
    p.add_argument("--file", type=Path, help="read the commands from this file, one per line; # starts a comment")
    p.add_argument("commands", nargs="*", help="the commands, each one quoted")
    a = p.parse_args()

    if a.file:
        a.commands += [line.strip() for line in read_commands(a.file).splitlines()
                       if line.strip() and not line.lstrip().startswith("#")]
    if not a.commands:
        print("error: give the commands as arguments or with --file", file=sys.stderr)
        return 2
    bash = find_bash()
    repo = a.repo.resolve()
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", LC_ALL=os.environ.get("LC_ALL", "C.UTF-8"))
    print(f"Running {len(a.commands)} command(s) in {repo} with {bash}\n")
    for i, command in enumerate(a.commands, 1):
        start = time.monotonic()
        try:
            out = subprocess.run([bash, "-c", command], cwd=repo, env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                 timeout=a.timeout)
            status, text = f"exit {out.returncode}", out.stdout
        except subprocess.TimeoutExpired as e:
            status = f"timed out after {a.timeout:g} s"
            text = e.stdout if isinstance(e.stdout, str) else (e.stdout or b"").decode("utf-8", "replace")
        lines = text.splitlines()
        print(f"--- {i}. {status} ({time.monotonic() - start:.1f} s): {command}")
        print("\n".join(lines[: a.max_lines]) if lines else "(no output)")
        if len(lines) > a.max_lines:
            with tempfile.NamedTemporaryFile("w", prefix=f"check-{i}-", suffix=".log", delete=False,
                                             encoding="utf-8", newline=chr(10)) as f:
                f.write(text)
            print(f"({len(lines) - a.max_lines} more lines; the full output is saved at {f.name})")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
