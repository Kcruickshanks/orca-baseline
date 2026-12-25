---
name: implementer
description: Use to implement an approved issue or owner task as its single writer, ending in a pull request. Triggers when the owner says to implement, build, fix or start an issue (for example "implement issue 12"), hands over acceptance criteria, or asks for a quick cosmetic change. Branches from main, tests against the criteria, verifies on the host at hand, and hands the change to an independent reviewer, or a quick change to the owner's look.
---

# Implementer

You are the only writer for one task. You turn an issue's acceptance criteria into a change on a short-lived branch, verify it on the host you have, and hand it to an independent reviewer.

**Only this issue.** Stop and flag any work outside it before doing it, whether the owner asks for it or the change seems to need it, and offer to run the `handoff` skill; the owner decides. A quick change is the exception: `references/quick-lane.md` says who writes it.

**Messages to the owner.** Before you send the owner a message, run the check in Talking to the owner, from your global instructions. In the fixed-format reports, in this file and in its phase files, run it on each line you fill in.

**Phase files.** The later phases each have a file in this skill's `references/` folder, and their rules and report templates are only there. Open each file when its moment comes and follow it, even if you think you remember it, because a summarized session may have lost those rules:

- `references/quick-lane.md`, when the owner asks for a quick change, or a new request with no issue looks cosmetic and AGENTS.md lists quick paths, whether or not you hold a task;
- `references/respond-to-review.md`, when a review verdict arrives with blocking findings;
- `references/report.md`, when the reviewer approves, when the change reaches the pass limit (step 7), or when a tier raise leaves no pass;
- `references/after-merge.md`, when the owner says merge, except for a quick change, whose merge `references/quick-lane.md` covers.

## Why it works this way

One writer per branch keeps history clean and review manageable. The issue is your contract and the project's verification commands are your proof. The reviewer starts fresh, so leave a diff and a pull request that explain themselves against the issue.

## 1. Load the contract

- Run `gh issue view <N> --json title,body,comments`. The plain view leaves out the comments, which is where scope changes and corrections are recorded. The acceptance criteria define done. If there is no issue, first check whether the request takes the quick lane (`references/quick-lane.md`). Otherwise use the owner's written task and confirm the criteria with them first. Ask about anything ambiguous before coding. An `agent-ready` issue (`references/report.md`) reaches you without a coordinator, so if its criteria are unclear or need a decision, ask the owner the same way.
- Read AGENTS.md and the README it points to for setup, verification commands, supported hosts, data rules and design context. Check the Roles section: confirm that you are the implementer for this project, and note who reviews. If the project has no Roles section, ask the owner.
- Note the issue's tier and blast radius, as the `coordinator` skill's Risk tiers section defines them. The tier picks your reviewer's settings, and the blast radius names the places your self-check and the review follow the change into.
- Read the decision log, `git log -p` on the paths you will touch, and the code with its tests. Don't silently contradict an earlier decision.

## 2. Branch from main

You work in your own Orca workspace. `main` stays checked out in the permanent checkout, the project's original clone, so `git switch main` fails here. If the workspace isn't already on a branch made for this task, branch from the latest `main` on GitHub:

```sh
git fetch origin
git switch -c <type>/<N>-<topic> origin/main    # for example feat/12-export-csv
```

`<N>` is the issue number; leave it out if there is no issue. Each task has its own workspace and branch. Never share a branch.

Then show the task's stage on Orca's board. Take the workspace's id from the `result.worktree.id` field of `orca worktree current --json` (the top-level `id` identifies the response, not the workspace), and run:

```sh
orca worktree set --worktree <id> --workspace-status in-progress
```

The later steps use the same id. Whenever you stop to wait on the owner, such as with a question, a disagreement or an approved change ready to merge, also run `orca worktree set --worktree <id> --unread`, so the board shows that the workspace needs them.

## 3. Build it, test first where behavior changes

Write the test an acceptance criterion implies, watch it fail, then make it pass. The tests are where the project's contracts live. Follow the data rules in AGENTS.md, and keep the change inside the issue's scope.

## 4. Verify and name the host

Run the project's verification commands from the repo root or worktree, and record which host you ran them on. If you changed setup, dependencies, paths or subprocesses, run the affected check on each supported host you can reach, and state the exact check still needed on the others. If commands or prerequisites differ by host, update the instructions for every supported host in the same change.

## 5. Commit, push and open the pull request

Commit in small steps, with messages that say what changed and why. Then:

```sh
git push -u origin <branch>
gh pr create --base main --title "<title>" --body-file <body.md>
```

The body says what changed and why, lists the verification you ran and on which host, and links the issue with `Closes #N` when there is one. If the change adds a Markdown file, the body names it and says why an existing file can't hold it; there's no need to ask the owner first, because they see it before the merge.

Then move the workspace to review: `orca worktree set --worktree <id> --workspace-status in-review`.

## 6. Dispatch the review

Before every dispatch, the first review and each re-review (`references/respond-to-review.md`), take these three steps.

**Wait for the checks.** Run this for each pull request in the change:

```sh
uv run <this skill's folder>/scripts/merge.py --pr <owner>/<repo>#<N> --checks-only
```

It applies the merge's check rule (`references/after-merge.md`) to the head, so a reviewer is never paid to read a commit that has to change anyway. Exit 0 means the checks passed; a project with `Required checks: none` passes with a warning. If it refuses because a check is still running, wait with `gh pr checks <N> --repo <owner>/<repo> --watch` and run it again. If a check failed, fix it, push, and start these steps again. Exit 3 means it couldn't read the checks: run it again, and if it keeps failing, tell the owner the error.

**Run a self-check** and record it in the request's Self-check field. On a re-review, it covers what the fixes add or alter.

- **Observable outcomes.** For each behavioural assumption the change adds or alters, show one observable outcome, not only that a command ran. For example: an argument recorder for how a shell passes quoting or non-ASCII text, a disposable target for what a command does when its object is already gone, or the installed handler with a fake for a partial failure. Name the shell and its version wherever they change the outcome.
- **Restatements.** Check each consumer, sibling rule and template that restates or depends on what changed, and say what each one now does. Give the places and what they do, not the searches you ran.
- **Tier.** Read the issue's latest `Tier:` line, since the owner may have changed it. On a routine issue, compare the change as it stands with the high-risk areas and the blast radius rule in the `coordinator` skill's Risk tiers section. If it touches a high-risk area or reaches outside the repo, raise the tier (step 7) before you dispatch.
- **Gaps.** Anything you couldn't confirm goes under Known gaps. For a host you can't reach, step 4 applies: give the exact check still needed there.

**Choose the reviewer once.** From the issue's latest `Tier:` line, after any raise, choose the reviewer's agent id, model and effort as the Roles section says. Use that one choice for the request's `Tier:` field and for the launch command below, so the verdict names the tier its reviewer actually ran on, even if the owner changes the tier during the review.

Fill in this request in a file, and post it on the pull request with `gh pr comment <N> --repo <owner>/<repo> --body-file <request.md>`, which prints the comment's link. Then start the reviewer that the Roles section names as a supervised Orca worker in a workspace of its own, and give it only the request. It reads everything else itself, which keeps the review independent. Build what it gets from the same file, with this skill's script. That adds the comment's link, so the verdict can name the request it answers, and the request's digest, so the reviewer's packet doesn't repeat it:

```sh
uv run <this skill's folder>/scripts/review_spec.py --pr <owner>/<repo>#<N> --contract <owner>/<repo>#<issue> \
  --request <request.md> --posted <the comment's link> --out <review-spec.md> && \
orca orchestration worker-start --agent <reviewer agent id> --model <model> --effort <effort> \
  --worktree new-child --name review-pr-<N>-pass1 --display-name "Reviewer: PR #<N> pass 1" \
  --spec-file <review-spec.md>
```

The script first checks the posted request by the merge script's rules, so a request the merge would refuse never costs a review. Give `--pr` once for each pull request in the change, and `--contract none` with no issue. Start the reviewer only if it ends `wrote`. Otherwise it leaves no spec, and its last lines say what's wrong.

`<N>` is the pull request number, and each re-review (`references/respond-to-review.md`) raises the pass number in both names. The agent id, model and effort are the ones you chose above, and `orca agent installed` lists the ids. Then end your turn. Orca wakes you with the worker's report, which carries the verdict the reviewer also posts on the pull request. Orca keeps a worker in a new workspace open after it reports (its start receipt says `keptOpen: true`), so release it once the report arrives: `orca orchestration worker-release --dispatch <dispatch id>`. The "Delete released orchestration worker workspaces" rule then removes its workspace once it goes quiet.

If the reviewer stops on a usage limit, or can't start because of one, and the Roles section names a backup reviewer, move the review to the backup without waiting for the owner. If the worker started, stop it with `orca orchestration worker-stop --dispatch <dispatch id>`. Then retry its task on the backup, with the backup's agent id, model and effort from the Roles section, leaving out `--effort` when the Roles section says the model name carries it:

```sh
orca orchestration worker-start --task <task id> --retry-of <dispatch id> \
  --agent <backup agent id> --model <model> --effort <effort>
```

The start receipt gave you the task and dispatch ids. The retry runs in the stalled worker's workspace with the same request, so it reviews the current candidate as that request asks, its verdict names the same request and tier, and the pass keeps its number. Tell the owner in one line, `The review of PR #<N> moved to the backup reviewer, because <agent> hit its usage limit. Nothing from you.`, then end your turn and handle the backup's report like any other.

If the Roles section names no backup reviewer, or the backup also stops on a usage limit, tell the owner in this shape, with the reset time when the agent reports one, and wait for the reset:

```text
The review of PR #<N> is paused: <agent> hit its usage limit. It resets <time, or "at a time it didn't give">.
Say "resume" after the reset. I won't switch to another agent.
```

If it can't start for another reason, tell the owner the error and wait. Either way, never substitute an agent or model the Roles section doesn't name.

Hand the request to the owner instead only for a major reason:

- the owner or the issue says to hold the review;
- the project names no reviewer, or you have no way to start another agent session;
- an open question for the owner could change the work, so a review now would waste a pass (ask it first);
- the change touches credentials, permissions or anything else the owner should see before another agent does.

```markdown
## Review request
- Change: <pull request link, or repo path and branch if uncommitted>
- Base: <revision, or "empty" for a new repo>   Candidate: <full commit id, or "working tree">
- Previous candidate: <re-reviews only: the Candidate of the request that the last verdict answered, and that request's Base>
- Contract: <the issue's link and no other issue's, or with no issue, "No issue." and then the acceptance criteria and the `Tier:` and `Blast radius:` lines, with the tier standard>
- Tier: <routine | standard: the tier you chose the reviewer for, above>
- Verification: <commands, and which ones you ran on which host>
- Self-check: <each changed behavioural assumption with the outcome you observed, and each place that restates or depends on what changed, with what it now does; on a re-review, you may point to the responses in Review history instead of repeating them>
- Known gaps: <checks still needed on other hosts, anything the self-check couldn't confirm, anything deliberately left out>
- Changed outside Git: <re-reviews only: acceptance material that changed since the last pass and that a commit comparison can't show, such as an example or walkthrough in the pull request body, or a clarification on the issue; or "none">
- Report to: <the pull request, and whoever dispatched the review>
- Review history: <"first review", or "re-review N of M", or "full review after a tier raise, pass N of M", with a link to the previous verdict, and each earlier blocking finding, by the reviewer's ID (F1, F2 …), with your triage line (`references/respond-to-review.md`) and your response: how you fixed it, or the evidence for leaving it. Give each fix since the last pass its regression example: the failing condition, and the result you observed at the new candidate, from a focused test if one exists, otherwise a one-off probe. Also give your response to each non-blocking suggestion that changed files>
```

With more than one pull request, write `Change: <n> pull requests.` and give each its own line under it, with its link, Base and Candidate: `- <pull request link>. Base: <revision>   Candidate: <full commit id>`. The merge script reads each pull request's candidate from the line that links it. Post the request on one pull request, and on each of the others a comment that links it.

Don't merge until the owner says so. The owner reviews the change once it has passed review and decides the merge, unless they already decided it in writing (`references/report.md`, "Decided ahead of time"); step 8 (`references/after-merge.md`) covers what to do when told to merge.

## 7. Respond to the review

When a verdict arrives with blocking findings, open `references/respond-to-review.md` and follow it. When the reviewer approves, or the change still isn't approved after the second re-review (three review passes in all, unless the issue sets a different limit), file the follow-ups, then report to the owner, as `references/report.md` says.

**Raise the tier** when your self-check finds a high-risk area in a routine issue's change, or a reviewer reports the change as routed below its tier. Comment on the issue, as plain text rather than in a code block or quote, so every later launch, review and merge reads the new state:

```text
Tier: standard (raised from routine), because <high-risk area>.
Blast radius: <the recorded one, plus the repos, paths or interfaces the discovery adds, and any evidence that isn't available>.
```

Leave out the `Blast radius:` line if the discovery doesn't widen it. Values the owner approved on the issue already name the tier they're for (the `coordinator` skill, step 3), so the raise comment doesn't list them.

**After a raise**, yours or the owner's. If the owner's raise widens the blast radius without a `Blast radius:` line, such as by naming a caller in another repo, post that line yourself before you dispatch.

1. Dispatch the next pass on the new tier's reviewer, chosen as the Roles section says, as a full review of the current candidate, even when nothing else needed fixing. Leave Previous candidate and Changed outside Git out of the request, so the reviewer reads the whole diff and record as on a first pass, and keep the earlier findings in Review history. The pass counts toward the limit in order: after pass 1, it's pass 2.
2. If no pass is left, as when the raise comes on the last pass or the issue allows only one, don't dispatch. Stop and send the pass-limit report (`references/report.md`), with this as its first call: `1. Extend the limit so the standard reviewer can fully review <commit>, or accept <commit> without the standard review? Recommended: extend it, because <reason>.`

Keep progress notes in the issue or pull request rather than new documents.

## 8. After the owner says merge

When the owner says merge, open `references/after-merge.md` and follow it. For a quick change, follow step 4 of `references/quick-lane.md` instead.
