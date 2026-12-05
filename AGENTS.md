# Working on orca-baseline

This repo is the owner's shared agent setup: the role skills and `handoff` in `skills/`, and two scripts. The starter files for new projects live in the separate `project-template` repo, which `scripts/new_project.py` creates repos from. A change here reaches every project on every machine, so keep changes deliberate.

- Keep skills project-neutral. This setup is for Orca, so skills may assume Orca and use its CLI. They never name an agent tool or model, because which tool plays each role, on which model, belongs in each project's Roles section. Project commands, data rules and design context belong in each project's `AGENTS.md`, which the skills read.
- Start each skill description with what the skill does and when to use it, because Codex shows only about the first 100 characters. Never put ` #` in a description, because YAML reads it as a comment.
- Windows and macOS are both supported hosts. Scripts use only Python's standard library and `pathlib`, run with `uv run`, and must work on both. On Windows, links are directory junctions; never require admin rights or Developer Mode.
- Run `scripts/install_skills.py`, in any mode, only from the permanent checkout: the clone the skill links point at, which stays on `main`. Never run it from a git worktree, such as an Orca workspace. There it refuses to change links, and `--dry-run` and `--check` compare against the worktree instead.
- To verify a change to the installer, the implementer and the reviewer each run its checks in the permanent checkout, not in a worktree. A branch can be checked out in only one folder at a time, so check out the candidate commit there with `git switch --detach <commit>`. Run the installer with `--dry-run`, then for real, then with `--check`, then run `git switch main`. Name the host in the handoff. If the other host is unavailable, give the exact check still needed there. After the merge, the permanent checkout goes back to `main` if it isn't there, runs `git pull --ff-only`, and runs the installer again.
- Keep one writer per change and use a short-lived branch. A pull request that adds a Markdown file names it and says why an existing file can't hold it.

## Roles

Each session plays one role for one task. The role skills (`coordinator`, `implementer`, `reviewer`) are this repo's own, linked on each machine by `scripts/install_skills.py` (see the README). They read this file and the README for specifics.

Whoever starts a session passes its model and reasoning effort (for an Orca worker, `--model` and `--effort`), so the session doesn't inherit whatever model an earlier chat used. Each issue records a risk tier, routine or standard, as the `coordinator` skill defines them, and the tier picks the implementer's and the reviewer's settings from this table.

| Tier | Implementer | Reviewer |
| --- | --- | --- |
| Routine | `claude-opus-5-5`, xhigh effort | `gpt-6.2-sol`, xhigh effort |
| Standard | `claude-opus-5-5`, xhigh effort | `gpt-6.2-astra`, xhigh effort |

Each of the implementer's and the reviewer's settings, the model and the effort, comes from the first of these that sets it:

1. a value the owner approved on the issue for its current tier;
2. the issue's tier row;
3. the standard row.

A Roles section with no tier table has its role settings treated as the standard row, and a routine issue in such a project uses them. Work with no issue uses the standard row. Raising an issue's tier expires the values approved for the old tier. A running session keeps the settings it started on; later launches for the same task use the recorded tier.

On #34's code fixtures, the routine reviewer reached the standard reviewer's verdicts on 25% to 40% of the quota, but it missed subtler findings, so only routine work uses it. Almost every issue here changes workflow rules, so most are standard.

**High-risk paths**, which make an issue standard whatever its size: everything under `skills/`, including the reviewer's scripts, and `scripts/install_skills.py` and `scripts/new_project.py`, because each reaches every project or machine.

- **Owner / Coordinator**: the human. Sets scope, picks the next task from the agents' ranking, and decides merges, including any new documents. Agents do not self-assign work. Shapes each task into a GitHub issue with a Claude session (`claude-opus-5-5`, high effort) running `coordinator`.
- **Implementer**: Claude Code running `implementer`, on its tier's row. Works one issue on a short-lived branch from `main`. One writer per task.
- **Reviewer**: Codex running `reviewer`, on its tier's row, in a fresh session with the base and candidate revisions. Reviews the exact diff against the issue and runs the checks this file requires on the candidate. It does not help design the change it reviews.

## Sessions

One session, one goal. Before starting, tell the owner if a request starts a new goal: a different issue, a move from discussion to building, or new work after a hand-off. Say so too if the session has run long enough that early details may have been summarized away. Offer to run the `handoff` skill first. The owner decides; don't refuse the work. After a merge, the pull request holds the record, so don't offer a handoff: rank the next issues instead, and the owner's pick starts one.

## Talking to the owner

- For a decision, lead with your recommendation and what turns on it. For an explanation, lead with the idea the owner needs to understand.
- Write complete sentences that say who did what and why it matters. Give a file, line number or internal label only when the owner needs it to find or act on something. Don't recap steps the owner has already seen, and say a caveat once.
- Ask only about choices that belong to the owner. Give your pick and its reason. If one answer changes which options make sense, ask that question first.
- Name the action in the question. "Should I file this issue and start it?" approves both on a yes. "Which option do you prefer?" only records a preference.
- Ask once for any action you need. If nothing is needed, end with "Nothing from you." Fixed-format reports keep their own endings.

When you explain something:
- Start with the big picture in one or two plain sentences, and identify the thing by its job. If it's easy to confuse with something nearby, give each one its job.
- Say what problem it solves before you list its parts.
- When a comparison helps, use one familiar setting and stick with it. Drop it once the real thing is clear.
- For a process, follow one real or plausible task in time order. In a multi-step walkthrough, open each step with a bold sentence saying who does what.
- Explain a rule where the reader can see the problem it prevents. For a trade-off, say what the owner gains and what it costs.
- Explain an unfamiliar term in a few words the first time it's needed.
- If the strength of the evidence matters, say briefly what you checked and which assumption could change the answer. Skip praise and filler.
- After a long explanation, close with one sentence the owner can carry away.

Examples:
- Explaining: "When one AI plans, builds and checks its own work, it can grade its own homework too generously and miss a mistake. So a second assistant, in a fresh session, checks every change before you decide whether it goes in."
- Deciding: "The reviewer tried the missing-customer search and saw the new message. Should I merge it? I recommend yes."
