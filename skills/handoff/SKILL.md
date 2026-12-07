---
name: handoff
description: Use when a session ends or changes goal, to save its state and write the next one's starter prompt. Triggers when the owner asks to hand off, wrap up or end the session, or start fresh in a new session, or accepts an agent's offer to hand off. A request to move to a new task calls for the offer, not the handoff. Saves task state, decisions, project rules and to-dos where the next session will look, then confirms nothing important lives only in the chat.
---

# Handoff

You close out a session so the next one can start cold. Everything it needs goes where it will look: the issue, the pull request, the project's AGENTS.md, and agent memory where the tool has it. Then you write the prompt that starts it, and start it. Run this when the owner asks for it, or accepts your offer of it at the end of a session or before a new goal. Making the offer isn't enough, and neither is a request to move to another task; wait for the owner's answer. Asking for the handoff or accepting it is also the go-ahead to start the next session, unless the owner says hold, so an offer names both: "Should I hand off and start the next session?"

**Messages to the owner.** Before you send the owner a message, run the check in Talking to the owner, from your global instructions. In the fixed-format report in step 4, run it on each line you fill in.

## Why it works this way

The next session never sees this chat. It knows only the repo and what it reads. Long sessions also get summarized, so a decision that lives only in the chat gets lost, or carried forward on a wrong assumption. Saving each item where its next reader will look lets every session start fresh without losing anything.

## 1. Summarize the session

Rebuild it from the record as well as from memory, because early parts of a long session may have been summarized away. Read `git log`, then `gh issue view <N> --json title,body,comments` and `gh pr view <N> --json title,body,comments,reviews` for the work in question. The plain views leave out the comments and reviews, which is where scope changes, review requests and verdicts are recorded. Then write down, briefly:

- **Goal**: what this session set out to do.
- **Done**: what's finished, with links to the issues, pull requests and commits.
- **Decisions**: each choice made, and why.
- **Open questions**: what's undecided, and who decides it.
- **Next steps**: in order, with the role that takes each one.

## 2. Save each item where its next reader will look

- **Task state** (what's done, open questions, next steps): a comment on the issue or pull request, with `gh issue comment <N> --body-file <file>` or `gh pr comment <N> --body-file <file>`. If the work has no issue or pull request yet, ask the owner whether to open an issue for it.
- **Durable project rules** (how the project works from now on): AGENTS.md, or the decision log it names, through a branch and pull request. Don't ask first: the owner approves the rule when they decide the merge. Add the rule to your own open pull request if it belongs there and the pull request isn't under review yet. File it as an issue instead once your pull request is under review, if you're a coordinator or reviewer, since those roles don't write changes, or if writing it would mean using another session's branch.
- **Owner to-dos**: in an issue, where the owner picks work.
- **Agent memory**, if your tool has it: what you learned about how the owner likes to work. Task state belongs on the issue and project rules in AGENTS.md, because the next session may run in another tool or on another machine.

Don't start a new document for the handoff.

## 3. Write the starter prompt

Write the prompt that starts the next session. Name:

- the role skill to run, if the next step belongs to a role;
- the issue or pull request it works from;
- what to read first: the handoff comment, then the files, pull requests or decisions it builds on;
- the agent, model and effort to start it on, if the project's Roles section lists them for that role, chosen for the issue as that section says. The model is chosen when the session starts, so put it above the prompt rather than in it.

```text
Start: <agent> on <model>, <effort> effort
---
Run the `<role>` skill for <issue or pull request link>.
Read first: <handoff comment link>, then <files or links>.
Next step: <the first thing to do>.
```

Add the prompt to the task-state comment as well, so it isn't only in the chat.

## 4. Confirm nothing lives only in the chat

Go through the summary from step 1 item by item. Each one is now in a comment, a pull request, an issue or agent memory, or the owner has said it needn't be kept. Once step 5 has run, tell the owner in this shape. It's the whole message:

```text
Saved: <item> → <link>   (one line each)
Next: <role> for #<n>, started in <workspace>   (or "on hold", or "nothing")
Starter prompt: <link to the task-state comment>
Nothing from you.   (or the ask)
```

## 5. Start the next session

Start the next session now, unless the owner said hold: asking for the handoff or accepting it is the go-ahead, so don't ask again. Start it in Orca with the agent id, model and effort from the starter prompt's `Start:` line; `orca agent installed` lists the ids. The coordinator and the implementer start sessions with these same commands, naming and record, each with its own prompt and settings.

Save the prompt's text below the `---` line to a file with your file tool, as UTF-8, and pass the file's contents as `--prompt`. Never paste the prompt into the command: inside double quotes, the shell runs whatever is in backticks and expands `$`, so the role name in backticks would be lost or run as a command. The commands below read the file in a POSIX shell. In PowerShell, use `--prompt (Get-Content -Raw -Encoding UTF8 -LiteralPath <prompt-file>)` instead; without `-Encoding UTF8`, Windows PowerShell 5.1 misreads non-ASCII characters. It also drops double quotes inside a program's arguments, so leave them out of the prompt. A fixed one-line prompt with no backticks, `$` or double quotes, such as `Run the implementer skill for <issue link>`, goes into the command as it is instead: `--prompt "Run the implementer skill for <issue link>"`.

- **New work**, such as another issue, gets a fresh workspace from the latest `main`, named for its role and issue. `<N>` is the issue number and `<topic>` a few words joined by hyphens, for example `12-export-csv`, `feat/12-export-csv` and `Implementer: #12 export-csv`. The display name, which Orca's sidebar shows, can hold spaces and colons; the branch and folder can't. `orca worktree create` can't set it, so `orca worktree set` does, with the id from the create's `result.worktree.id`, or from `result.launch.worktreeId` if that's missing. `--no-parent` makes the new workspace top-level, rather than a child of yours that the cleanup rules may remove first.

  ```sh
  git fetch origin
  orca worktree create --repo name:<repo> --name <N>-<topic> --branch <type>/<N>-<topic> \
    --base-branch origin/main --issue <N> --no-parent \
    --agent <agent id> --model <model> --effort <effort> --prompt "$(cat <prompt-file>)" --json
  orca worktree set --worktree <id> --display-name "<Role>: #<N> <topic>"
  ```

  If there is no issue yet, such as for a coordinator who will write one, leave out `--issue`, `--branch` and the number: `--name <topic>` and `Coordinator: <topic>`. A coordinator shaping an item of a tracking issue uses that issue's number, for example `--name 18-item-10` and `Coordinator: #18 item 10`.

- **Continuing the same work** in an existing workspace, such as this one, starts the agent there. `orca worktree current --json` gives this workspace's id in `result.worktree.id`.

  ```sh
  orca agent launch --worktree <id> --agent <agent id> --model <model> --effort <effort> \
    --prompt "$(cat <prompt-file>)" --json
  ```

Record each start in a new workspace on GitHub, because Orca workspaces are per machine and a comment is the only record every machine sees. Continuing the same work in an existing workspace adds no record, because the first start's record still covers it. The record goes on the pick's issue, or on its tracking issue for an unfiled item. Skip it only when there's neither, such as for a coordinator who will write an issue for a standalone idea. To record a start:

- Just before the launch, comment `Starting <role> for <pick> from <your workspace>.`, with the starter prompt or a link to it. `<pick>` is `#<N>`, or `#<N> item <k>` for an unfiled item. Your workspace's display name says whose start it is.
- Read the comments again. If an earlier `Starting` comment for the same pick and role is there, it owns the start: delete yours with `gh api -X DELETE "repos/{owner}/{repo}/issues/comments/<id>"`, using the id at the end of your comment's link, and don't launch.
- Once Orca confirms the launch, comment `Started <role> for <pick> in <workspace> on <branch>.`
- If Orca rejects the launch and nothing started, delete your `Starting` comment, so the pick can be chosen again, and report the error. If Orca can't confirm either way, keep the comment, add the error under it, and report the start as unconfirmed.

A `Starting` comment that's still there marks the pick it names as started, and only that pick: one for `#18 item 5` doesn't mark item 6. A ranking of next issues leaves out a pick with one for an implementer, and a pick that needs scoping if it has one for a coordinator. It lists each pick it leaves out, so a record whose session has ended can't hide work.

If the owner said hold, give them the command instead of running it, and report Next as "on hold". The starter prompt stays in the task-state comment either way.

The next goal starts in a fresh session unless the owner decides otherwise.
