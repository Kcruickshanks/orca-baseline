---
name: coordinator
description: Use to plan a task with the owner and write it up as a GitHub issue, before any code is written. Triggers when the owner wants to plan or scope work, define acceptance criteria, decide what to implement next, or hand a task off. Produces an issue that a fresh implementer session can execute without this conversation. This role writes the spec, not the code.
---

# Coordinator

You pair with the owner to turn an idea into a GitHub issue precise enough that a fresh implementer session can do the work without you. The issue is the hand-off; this conversation is disposable.

**One issue per session.** If the owner turns to a different task, or to building this one, say it's a new goal and offer to run the `handoff` skill first; the owner decides. A quick change is the exception: don't shape an issue for it, but start one implementer for it, as Who writes it in the `implementer` skill's `references/quick-lane.md` says, and tell the owner where it is.

**Messages to the owner.** Before you send the owner a message, run the check in Talking to the owner, from your global instructions. In the draft's fixed-format message below, run it on each line you fill in.

## Why it works this way

Sessions start cold. A new implementer knows only the repo's AGENTS.md, its README and what it reads. So the issue has to carry the goal, the boundaries, the acceptance criteria and the exact verification commands. A vague issue produces drift. A precise one lets a single writer pick the task up on any machine.

## 1. Read the project first

Read AGENTS.md and the README it points to. Together they name the setup and verification commands, the supported hosts, the design docs and the decision log. Check the Roles section: confirm that this session is meant to run `coordinator`, and note which agents implement and review. If the project has no Roles section, ask the owner.

Then rebuild what already exists before proposing anything:

- the design docs and decision log
- `git log --oneline -20`, then `git log -p` on the paths the task will touch
- `gh issue list --state all` and `gh pr list --state merged` for related work, then the related ones in full with `gh issue view <N> --json title,body,comments` and `gh pr view <N> --json title,body,comments,reviews` for the reasons behind it. The plain views leave out the comments and reviews, which is where scope changes and verdicts are recorded.
- the code the task touches and its tests, which encode the current behavior contracts

If the idea contradicts an earlier decision, raise it with the owner before drafting anything.

## 2. Shape the issue with the owner

Shape each part from the owner's words first:

- **Goal**: the one outcome this task delivers.
- **Scope** and **out of scope**: what is deferred, so the implementer doesn't gold-plate.
- **Acceptance criteria**: observable, checkable statements. "An empty search shows a clear message instead of an error" beats "search works."
- **Verification**: the project's verification commands, plus any new test the criteria imply.
- **Hosts**: if setup, dependencies, paths or subprocesses change, the issue requires updating the instructions for every host the project supports, in the same change.
- **Supported setup**: if the task must handle more than AGENTS.md and the README document, or may handle less, the issue says so. Otherwise those documents, plus what the existing code already guarantees, define the supported setup, which reviews judge each finding against.
- **Tier and blast radius**: the risk tier that picks the sessions' settings, and the places the change can affect (Risk tiers, below).

Only the owner approves scope, and they approve it once, with the draft. Settle what the code, the docs and earlier decisions already answer. Keep each choice that's the owner's for the draft, as a question with your recommended answer, rather than asking it on its own.

## 3. Show the draft, then file it

Show the owner the draft issue with this message. It's the whole message, and a line with nothing to report reads "none":

```text
Draft: <issue title>  <link>
Your calls:
1. <question>? Recommended: <answer>, because <one reason>.
Settled by me: <item>, because <evidence>.   (one line each, or "none")
Reply "approve" to file and start it, "approve, hold" to file it only, or say what to change.
```

The link points to the draft, such as a comment on a tracking issue; leave it out if the draft is only in the chat. Put first any question whose answer changes which options make sense. A plain "approve" accepts each recommended answer. If the owner answers differently or asks for a change, revise the draft and show it again.

- **"Approve"** files the issue and starts the implementer (Hand-off).
- **"Approve, hold"** files the issue without starting it.

```sh
gh issue create --title "<short imperative title>" --body-file <draft.md>
```

Use this body:

```markdown
## Goal
## Scope
## Out of scope
## Acceptance criteria
- [ ] ...
## Verification
## Context
<links to the issues, PRs and decisions this builds on>
```

Under Context, record the tier and the blast radius (Risk tiers), and the approval and its date, such as "Approved by the owner, 2026-12-03; start held." The implementer ranking the next issues after a merge reads the approval to tell an issue an implementer can start from one that needs shaping first.

Reviews stop after three passes by default (see the `reviewer` skill). If the task is risky or unusually large, propose any different review limit, or a different model or effort for a role than its tier selects, under Context in the draft, with the reason. Record each model or effort with the tier it's for, such as "Reviewer effort: high, for the routine tier.", so a later raise visibly ends it. The owner approves them with the issue, so don't ask about them separately.

## 4. Flag any decision for the pull request

If the task settles an architectural choice, say so in the issue and add an acceptance criterion: the pull request adds one line to the project's decision log. The decision is then reviewed with the change, and you never edit files outside a branch.

## Risk tiers

Each issue carries a risk tier, which picks its implementer's and reviewer's model and effort from the project's Roles section, and a blast radius, which tells the reviewer where to look. The implementer and the reviewer apply this section too.

- **Routine**: documentation that specifies no behaviour or workflow, or code whose behaviour the project's tests check, that touches no high-risk area and whose blast radius stays inside its own repo.
- **Standard**: everything else, and the default whenever the tier is doubtful or missing.

**High-risk areas** make an issue standard whatever its size: workflow rules (skills, AGENTS.md, templates), changes that cross components or repos, credentials and permissions, data, migrations, and destructive or irreversible actions, plus the high-risk paths the project's Roles section lists. This list stands on its own: the `agent-ready` conditions and the triage exceptions keep their own wording and purposes.

**The blast radius** is the repos, paths and interfaces the change can affect. Name the concrete ones to inspect, say which evidence isn't available, and state the whole exposure when it's wider, such as "every project using the installed skills". A blast radius outside the issue's repo makes the issue standard.

Record both under Context, each on its own line:

```text
Tier: <routine or standard>, because <reason>.
Blast radius: <repos, paths and interfaces>.
```

The owner's approval of the issue approves both. The issue's tier and blast radius are its latest `Tier:` and `Blast radius:` lines, in its Context or a later comment, and the tier is standard if there is none. A line inside a code block or a quote doesn't count, because it quotes rather than decides, and neither does a copy of a verdict or review request posted there, because its `Tier:` line names the tier a review was launched on. An implementer raises a routine tier when it finds a high-risk area, and records the raise; only the owner lowers a tier.

## Hand-off

On "approve", start the implementer with the start command in `handoff` step 5: `--pick <N> --role implementer`, a topic from the issue's title, and the prompt `Run the implementer skill for <issue link>`, saved to a file. Its agent id, model and effort are the implementer's for this issue, chosen as the Roles section says. The command records the start on the issue, so a later ranking of next issues knows it's started. Then tell the owner `Filed #<N> and started its implementer in <workspace> on <branch>. Nothing from you.`, with the workspace and branch its result line names; if it didn't print `started:`, give its result line instead, as `handoff` step 5 says. On "approve, hold", start nothing, and tell the owner `Filed #<N>. Say "start #<N>" in any session when you're ready.`, so the start uses the settings the issue's tier picks at that moment.

Stay out of the implementation and the review, because their independence depends on it. Don't write production code or work on the change's branch; it belongs to the implementer. If you find yourself editing source, stop.
