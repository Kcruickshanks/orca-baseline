# Working on orca-baseline

This repo is the owner's shared agent setup: the role skills and `handoff` in `skills/`, `talking-to-the-owner.md`, which holds the rules for every message to the owner and which the installer loads into each agent tool's global instructions, `keep-it-off-github.md`, the rule that keeps full paths, keys and tokens off GitHub, which it loads the same way, and three scripts: the installer, `new_project.py`, and `guard.py`, the check that enforces that rule from each agent's hooks and Git's. The starter files for new projects live in the separate `project-template` repo, which `scripts/new_project.py` creates repos from. A change here reaches every project on every machine, so keep changes deliberate.

- Keep skills project-neutral. This setup is for Orca, so skills may assume Orca and use its CLI. They never name an agent tool or model, because which tool plays each role, on which model, belongs in each project's Roles section. Project commands, data rules and design context belong in each project's `AGENTS.md`, which the skills read.
- Keep `talking-to-the-owner.md` project-neutral and at or under 600 words, because it loads into every session, in every project and outside any repo. Skills point to its check rather than restating it. `keep-it-off-github.md` loads the same way, so keep it project-neutral and short too.
- Start each skill description with what the skill does and when to use it, because Codex shows only about the first 100 characters. Never put ` #` in a description, because YAML reads it as a comment.
- Windows and macOS are both supported hosts. Scripts use only Python's standard library and `pathlib`, run with `uv run`, and must work on both. On Windows, links are directory junctions; never require admin rights or Developer Mode.
- Run `scripts/install_skills.py`, in any mode, only from the permanent checkout: the clone the skill links point at, which stays on `main`. Never run it from a git worktree, such as an Orca workspace. There it refuses to change links, and `--dry-run` and `--check` compare against the worktree instead.
- To verify a change to the installer, the implementer and the reviewer each run its checks in the permanent checkout, not in a worktree. A branch can be checked out in only one folder at a time, so check out the candidate commit there with `git switch --detach <commit>`. Run the installer with `--dry-run`, then for real, then with `--check`, then run `git switch main`. Name the host in the handoff. If the other host is unavailable, give the exact check still needed there. After the merge, the permanent checkout goes back to `main` if it isn't there, runs `git pull --ff-only`, and runs the installer again.
- Codex and the Antigravity CLI get a copy of `talking-to-the-owner.md` and `keep-it-off-github.md` rather than an import, so a change to either reaches them only when the installer runs. After merging one, the permanent checkout pulls and runs the installer, as after an installer change. A change to `scripts/guard.py` reaches every hook at once, through the checkout, so test it as you would an installer change. The hooks stop every agent's shell commands and every push while the checkout lacks that script, so never check out a commit without it there: rebase an older branch on `main` first.
- Keep one writer per change and use a short-lived branch. A pull request that adds a Markdown file names it and says why an existing file can't hold it.

## Verification

Run `uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v` from the repo root. Besides the script tests, it runs the checks reviews used to repeat by hand: each skill's frontmatter parses and its `name` matches its folder, no description contains ` #`, no file under `skills/` names an agent tool or model, `talking-to-the-owner.md` stays at or under 600 words, and `keep-it-off-github.md` at or under 200. It also runs the installer smoke run, which installs a copy of the checkout into a throwaway home and then runs `--check`, so it works from a worktree and changes no real links. In a fresh clone, first run `git fetch origin +refs/pull/29/head:refs/remotes/origin/pull/29`, or the PR #29 replay test skips. On a pull request, also run `git diff --check origin/main...HEAD`.

GitHub Actions (`.github/workflows/ci.yml`) runs the same commands on each pull request's head commit and each push to `main`. `linux` always runs, with `git diff --check` on pull requests. `windows` runs when the change touches `scripts/`, `tests/`, `skills/*/scripts/` or `.github/workflows/`. `macos` runs when it touches `.github/workflows/`, weekly, and when started with `gh workflow run ci.yml --ref <branch>`. `ci-result` is the one check a merge requires: it fails when an expected job fails, is cancelled or doesn't run. CI doesn't replace the installer protocol above: a change to `install_skills.py` still needs the live installer checks in the permanent checkout, and a `macos` run started on its branch.

The implementer's merge script reads the next line from `main`'s copy of this file, in the format the README's "What stops a bad merge" gives:

Required checks: `ci-result`

The implementer's quick lane, which lets a small cosmetic change merge on the owner's look without an issue or a review, never applies here, because a wording change in a skill changes every agent in every project:

Quick paths: none

## Roles

Each session plays one role for one task. The role skills (`coordinator`, `implementer`, `reviewer`) are this repo's own, linked on each machine by `scripts/install_skills.py` (see the README). They read this file and the README for specifics.

Whoever starts a session passes its model and reasoning effort (for an Orca worker, `--model` and `--effort`), so the session doesn't inherit whatever model an earlier chat used. Each issue records a risk tier, routine or standard, as the `coordinator` skill defines them, and the tier picks the implementer's and the reviewer's settings from this table.

| Tier | Implementer | Reviewer |
| --- | --- | --- |
| Routine | `claude-opus-5-6`, xhigh effort | `gpt-6.3-astra`, xhigh effort |
| Standard | `claude-opus-5-6`, xhigh effort | `gpt-6.3-astra`, xhigh effort |

Each of the implementer's and the reviewer's settings, the model and the effort, comes from the first of these that sets it:

1. a value the owner approved on the issue for its current tier;
2. the issue's tier row;
3. the standard row.

A Roles section with no tier table has its role settings treated as the standard row, and a routine issue in such a project uses them. Work with no issue uses the standard row. Raising an issue's tier expires the values approved for the old tier. A running session keeps the settings it started on; later launches for the same task use the recorded tier.

**High-risk paths**, which make an issue standard whatever its size: everything under `skills/`, including the reviewer's scripts, `scripts/install_skills.py`, `scripts/new_project.py` and `scripts/guard.py`, and `keep-it-off-github.md`, because each reaches every project or machine.

- **Owner / Coordinator**: the human. Sets scope, picks the next task from the agents' ranking, and decides merges, including any new documents. Agents do not self-assign work. Shapes each task into a GitHub issue with a Claude session (`claude-opus-5-6`, high effort) running `coordinator`.
- **Implementer**: Claude Code running `implementer`, on its tier's row. Works one issue on a short-lived branch from `main`. One writer per task.
- **Reviewer**: Codex running `reviewer`, on its tier's row, in a fresh session with the base and candidate revisions. Reviews the exact diff against the issue and runs the checks this file requires on the candidate. It does not help design the change it reviews.
- **Backup reviewer**: the Antigravity CLI (Orca agent id `antigravity`) running `reviewer` on `gemini-4-neon-xhigh`, for both tiers. The model name carries its xhigh effort, so it starts with no separate effort, because Orca accepts only low, medium or high as one for Antigravity. The implementer starts it only when the tier's reviewer stops on a usage limit or can't start because of one. It keeps these settings whatever the tier, because the tier table and the values approved on an issue set only the tier's reviewer. Its one calibration so far is pass 3 of PR #68, run by hand on 2026-12-09, which approved with three non-blocking suggestions for $2.10. It runs on the owner's pay-as-you-go Gemini API key, not a subscription.

## Sessions

One session, one goal. Before starting, tell the owner if a request starts a new goal: a different issue, a move from discussion to building, or new work after a hand-off. Say so too if the session has run long enough that early details may have been summarized away. Offer to run the `handoff` skill first. The owner decides; don't refuse the work. After a merge, the pull request holds the record, so don't offer a handoff or rank the issues again: the report before the merge named what comes next, and the owner's reply decided what starts.
