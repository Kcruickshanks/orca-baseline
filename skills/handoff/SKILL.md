---
name: handoff
description: Use when a session ends or changes goal, to save its state and write the next one's starter prompt. Triggers when the owner asks to hand off, wrap up or end the session, or start fresh in a new session, or accepts an agent's offer to hand off. A request to move to a new task calls for the offer, not the handoff. Also covers starting a held issue when the owner asks for it, which runs only the start. Saves task state, decisions, project rules and to-dos where the next session will look, then confirms nothing important lives only in the chat.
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

Start the next session now, unless the owner said hold: asking for the handoff or accepting it is the go-ahead, so don't ask again. Use the agent id, model and effort from the starter prompt's `Start:` line; `orca agent installed` lists the ids. The coordinator, the implementer, and any session the owner asks to start held work start sessions the same way, each with its own prompt and settings.

Save the prompt's text below the `---` line to a file with your file tool, as UTF-8.

**New work for an issue**, or for an unfiled item of a tracking issue, goes through the start command in this skill's `scripts/` folder, whoever starts it. It passes the prompt to Orca without a shell, so backticks, `$` and quotes arrive intact.

```sh
uv run <this skill's folder>/scripts/start.py --repo <owner>/<repo> --pick <N> --role <implementer | coordinator> \
  --topic <topic> --agent <agent id> --model <model> --effort <effort> --prompt-file <prompt-file>
```

- `--pick` is the issue number, or `"<N> item <k>"` for an unfiled item of tracking issue `<N>`, which needs no topic. `<topic>` is a few words joined by hyphens, such as `export-csv`.
- A start that the owner's merge reply authorizes adds `--from-pr` with the merged pull request's link, and the claim of an `agent-ready` issue adds `--claim-label agent-ready`, which starts it only while it's the oldest open issue with that label (the implementer's `references/after-merge.md`). Any other start comes from your workspace.
- The new workspace starts from the latest `main` as a top-level workspace, named `<N>-<topic>`, on the branch `feat/<N>-<topic>` for an implementer (`--type fix` or another type replaces `feat`), with the display name `<Role>: #<N> <topic>`, or `Coordinator: #<N> item <k>` for an item.

It records the start on the pick's issue before it launches, refuses a second start of the same pick and role, and records whether the start was confirmed, failed or is unknown (README, "How a start is recorded"). Report its result line, the last line before any `next:` line:

- `started:` or `already started:` (exit 0): the session runs, in the workspace and on the branch it names.
- `not started:` (exit 1): it launched nothing, for the reason it gives, such as another session owning the pick or a label already gone. Its `next:` line says what to do.
- `unknown:` (exit 3): it can't tell whether the session started. If its `next:` line says to run it again on this machine, run the same command again: it replays Orca's launch rather than launching another. Otherwise tell the owner, with its output.
- `start failed:` (exit 4): Orca refused the launch and nothing was created. Report the error.

Never start the same pick another way after any of these, because that second launch is what the command prevents.

**An issue that must wait for another to merge**, when the owner approved that exact pair: `scripts/start_after_merge.py` starts it with no chat waiting. Follow its `--help`.

**Continuing the same work** in an existing workspace, such as this one, launches the agent there, keyed by the link to the task-state comment from step 2. It adds no start record, because the first start's record still covers it. Run it from that workspace; run again with the same link, it never launches a second agent, and its result lines read as above.

```sh
uv run <this skill's folder>/scripts/start.py --continue --handoff <task-state comment link> \
  --agent <agent id> --model <model> --effort <effort> --prompt-file <prompt-file>
```

**New work with no issue**, such as a quick change or a coordinator who will write an issue for a standalone idea, has nothing to record a start on, so it uses Orca directly, in a fresh workspace from the latest `main`, named for its role and topic, such as `--name <topic>` and `Coordinator: <topic>`. The display name, which Orca's sidebar shows, can hold spaces and colons; the branch and folder can't. `orca worktree create` can't set it, so `orca worktree set` does, with the id from the create's `result.worktree.id`, or from `result.launch.worktreeId` if that's missing. `--no-parent` makes the new workspace top-level, rather than a child of yours that the cleanup rules may remove first.

```sh
orca worktree create --repo name:<repo> --name <topic> [--branch <branch>] --base-branch origin/main --no-parent \
  --agent <agent id> --model <model> --effort <effort> --prompt "$(cat <prompt-file>)" --json
orca worktree set --worktree <id> --display-name "<Role>: <topic>"
```

Never paste the prompt into that command: inside double quotes, the shell runs whatever is in backticks and expands `$`. The command reads the file in a POSIX shell. In PowerShell, use `--prompt (Get-Content -Raw -Encoding UTF8 -LiteralPath <prompt-file>)` instead; without `-Encoding UTF8`, Windows PowerShell 5.1 misreads non-ASCII characters. It also drops double quotes inside a program's arguments, so leave them out of the prompt.

A `Starting` or `Started` record marks the pick it names as started, and only that pick: one for `#18 item 5` doesn't mark item 6. A `Start failed` record doesn't. A ranking of next issues leaves out a pick with one for an implementer, and a pick that needs scoping if it has one for a coordinator, using the command's `--list-started` (the implementer's `references/report.md`). It lists each pick it leaves out, so a record whose session has ended can't hide work.

If the owner said hold, start nothing, and report Next as "on hold". For an issue or an item, tell the owner to say "start #<N>", or "start #<N> item <k>", in any session when they're ready, so the start uses the settings the issue's tier picks at that moment. For a continuation or work with no issue, give them the command instead. The starter prompt stays in the task-state comment either way.

**When the owner says "start #<N>"** in any session, start that pick with the start command, and skip the rest of this skill. Read the issue with its comments. If a task-state comment holds a starter prompt for the pick, use its prompt and role. Otherwise the role is the implementer if the issue's criteria are approved, which the coordinator records under Context, or the coordinator if it needs shaping, and the prompt is `Run the <role> skill for <issue link>`. Choose the agent, model and effort from the project's Roles section for the issue's tier at that moment, then report the command's result line.

The next goal starts in a fresh session unless the owner decides otherwise.
