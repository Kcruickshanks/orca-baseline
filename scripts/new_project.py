# /// script
# requires-python = ">=3.12"
# ///
"""Copy the project starter into a new or existing repo, keeping files that already exist."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "template"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="folder of the new or existing repo")
    parser.add_argument("--dry-run", action="store_true", help="show the plan without copying")
    args = parser.parse_args()

    target = args.target.expanduser().resolve()
    for source in sorted(TEMPLATE.rglob("*")):
        if source.is_dir():
            continue
        destination = target / source.relative_to(TEMPLATE)
        # lexists also counts broken links, which exists() would treat as absent.
        if os.path.lexists(destination):
            print(f"keep  {destination} (already exists)")
            continue
        print(f"add   {destination}")
        if args.dry_run:
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Mode "x" creates the file only if nothing is there, not even a link,
            # including anything that appeared after the check above.
            with source.open("rb") as src, destination.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        except FileExistsError:
            print(f"keep  {destination} (appeared while copying)")

    print("\nNext: fill in '# Project specifics' in AGENTS.md, then commit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
