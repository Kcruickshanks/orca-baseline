# Working on orca-baseline

This repo is the owner's shared agent setup: role skills in `skills/` and two scripts. The starter files for new projects live in the separate `project-template` repo, which `scripts/new_project.py` creates repos from. A change here reaches every project on every machine, so keep changes deliberate.

- Keep skills project- and tool-neutral. Project commands, data rules and design context belong in each project's `AGENTS.md`, which the skills read. Which tool plays which role belongs in that file's Roles section.
- Start each skill description with what the skill does and when to use it, because Codex shows only about the first 100 characters. Never put ` #` in a description, because YAML reads it as a comment.
- Windows and macOS are both supported hosts. Scripts use only Python's standard library and `pathlib`, run with `uv run`, and must work on both. On Windows, links are directory junctions; never require admin rights or Developer Mode.
- After changing `scripts/install_skills.py`, run it with `--dry-run`, then for real, then with `--check`, and name the host in the handoff. If the other host is unavailable, give the exact check still needed there.
- Keep one writer per change and use a short-lived branch. Ask the owner before adding Markdown files.
