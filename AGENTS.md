# Working on orca-baseline

This repo is the owner's shared agent setup: the role skills and `handoff` in `skills/`, and two scripts. The starter files for new projects live in the separate `project-template` repo, which `scripts/new_project.py` creates repos from. A change here reaches every project on every machine, so keep changes deliberate.

- Keep skills project-neutral. This setup is for Orca, so skills may assume Orca and use its CLI. They never name an agent tool or model, because which tool plays each role, on which model, belongs in each project's Roles section. Project commands, data rules and design context belong in each project's `AGENTS.md`, which the skills read.
- Start each skill description with what the skill does and when to use it, because Codex shows only about the first 100 characters. Never put ` #` in a description, because YAML reads it as a comment.
- Windows and macOS are both supported hosts. Scripts use only Python's standard library and `pathlib`, run with `uv run`, and must work on both. On Windows, links are directory junctions; never require admin rights or Developer Mode.
- Run `scripts/install_skills.py`, in any mode, only from the permanent checkout: the clone the skill links point at, which stays on `main`. Never run it from a git worktree, such as an Orca workspace. There it refuses to change links, and `--dry-run` and `--check` compare against the worktree instead.
- To verify a change to the installer, the implementer and the reviewer each run its checks in the permanent checkout, not in a worktree. A branch can be checked out in only one folder at a time, so check out the candidate commit there with `git switch --detach <commit>`. Run the installer with `--dry-run`, then for real, then with `--check`, then run `git switch main`. Name the host in the handoff. If the other host is unavailable, give the exact check still needed there. After the merge, the permanent checkout goes back to `main` if it isn't there, runs `git pull --ff-only`, and runs the installer again.
- Keep one writer per change and use a short-lived branch. Ask the owner before adding Markdown files.

## Roles

Each session plays one role for one task. The role skills (`coordinator`, `implementer`, `reviewer`) are this repo's own, linked on each machine by `scripts/install_skills.py` (see the README). They read this file and the README for specifics.

Each role lists its model and reasoning effort. Whoever starts a session passes them (for an Orca worker, `--model` and `--effort`), so the session doesn't inherit whatever model an earlier chat used. An issue can set a different model or effort for a role in its task: each value the issue sets takes precedence, and this section supplies any value it leaves out.

- **Owner / Coordinator**: the human. Sets scope, picks the next task, approves new documents and decides merges. Agents do not self-assign work. Shapes each task into a GitHub issue with a Claude session (`claude-opus-5-5`, high effort) running `coordinator`.
- **Implementer**: Claude Code (`claude-opus-5-5`, xhigh effort) running `implementer`. Works one issue on a short-lived branch from `main`. One writer per task.
- **Reviewer**: Codex (`gpt-6.2-astra`, xhigh effort) running `reviewer` in a fresh session with the base and candidate revisions. Reviews the exact diff against the issue and runs the checks this file requires on the candidate. It does not help design the change it reviews.

## Sessions

One session, one goal. Before starting, tell the owner if a request starts a new goal: a different issue, a move from discussion to building, or new work after a merge or hand-off. Say so too if the session has run long enough that early details may have been summarized away. Offer to run the `handoff` skill first. The owner decides; don't refuse the work.
