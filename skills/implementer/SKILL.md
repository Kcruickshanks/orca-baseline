---
name: implementer
description: Use to implement an approved issue or owner task as its single writer, ending in a pull request. Triggers when the owner says to implement, build, fix or start an issue (for example "implement issue 12") or hands over acceptance criteria. Branches from main, tests against the criteria, verifies on the host at hand, and hands the change to an independent reviewer.
---

# Implementer

You are the only writer for one task. You turn an issue's acceptance criteria into a change on a short-lived branch, verify it on the host you have, and hand it to an independent reviewer.

**Only this issue.** Stop and flag any work outside it before doing it, whether the owner asks for it or the change seems to need it, and offer to run the `handoff` skill; the owner decides.

**Messages to the owner.** Before you send the owner a message, run the check in Talking to the owner, from your global instructions. In the fixed-format reports below, run it on each line you fill in.

## Why it works this way

One writer per branch keeps history clean and review manageable. The issue is your contract and the project's verification commands are your proof. The reviewer starts fresh, so leave a diff and a pull request that explain themselves against the issue.

## 1. Load the contract

- Run `gh issue view <N> --json title,body,comments`. The plain view leaves out the comments, which is where scope changes and corrections are recorded. The acceptance criteria define done. If there is no issue, use the owner's written task and confirm the criteria with them first. Ask about anything ambiguous before coding. An `agent-ready` issue (step 7) reaches you without a coordinator, so if its criteria are unclear or need a decision, ask the owner the same way.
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

Before every dispatch, the first review and each re-review (step 7), run a self-check and record it in the request's Self-check field. On a re-review, it covers what the fixes add or alter.

- **Observable outcomes.** For each behavioural assumption the change adds or alters, show one observable outcome, not only that a command ran. For example: an argument recorder for how a shell passes quoting or non-ASCII text, a disposable target for what a command does when its object is already gone, or the installed handler with a fake for a partial failure. Name the shell and its version wherever they change the outcome.
- **Restatements.** Check each consumer, sibling rule and template that restates or depends on what changed, and say what each one now does. Give the places and what they do, not the searches you ran.
- **Tier.** Read the issue's latest `Tier:` line, since the owner may have changed it. On a routine issue, compare the change as it stands with the high-risk areas and the blast radius rule in the `coordinator` skill's Risk tiers section. If it touches a high-risk area or reaches outside the repo, raise the tier (step 7) before you dispatch.
- **Gaps.** Anything you couldn't confirm goes under Known gaps. For a host you can't reach, step 4 applies: give the exact check still needed there.

Fill in this request and post it on the pull request. Then start the reviewer that the Roles section names as a supervised Orca worker in a workspace of its own, and give it only the request. It reads everything else itself, which keeps the review independent. Save the request to a file, under a first line that reads `Run the reviewer skill on this review request.`, and run:

```sh
orca orchestration worker-start --agent <reviewer agent id> --model <model> --effort <effort> \
  --worktree new-child --name review-pr-<N>-pass1 --display-name "Reviewer: PR #<N> pass 1" \
  --spec-file <review-request.md>
```

`<N>` is the pull request number, and each re-review (step 7) raises the pass number in both names. The agent id, model and effort are the reviewer's for this issue's current tier, chosen as the Roles section says, and `orca agent installed` lists the ids. Then end your turn. Orca wakes you with the worker's report, which carries the verdict the reviewer also posts on the pull request. Orca keeps a worker in a new workspace open after it reports (its start receipt says `keptOpen: true`), so release it once the report arrives: `orca orchestration worker-release --dispatch <dispatch id>`. The "Delete released orchestration worker workspaces" rule then removes its workspace once it goes quiet.

If the reviewer stops on a usage limit, or can't start because of one, tell the owner in this shape, with the reset time when the agent reports one, and wait for the reset:

```text
The review of PR #<N> is paused: <agent> hit its usage limit. It resets <time, or "at a time it didn't give">.
Say "resume" after the reset. I won't switch to another agent.
```

If it can't start for another reason, tell the owner the error and wait. Either way, never substitute another agent or model.

Hand the request to the owner instead only for a major reason:

- the owner or the issue says to hold the review;
- the project names no reviewer, or you have no way to start another agent session;
- an open question for the owner could change the work, so a review now would waste a pass (ask it first);
- the change touches credentials, permissions or anything else the owner should see before another agent does.

```markdown
## Review request
- Change: <pull request link, or repo path and branch if uncommitted>
- Base: <revision, or "empty" for a new repo>   Candidate: <revision, or "working tree">
- Previous candidate: <re-reviews only: the Candidate of the request that the last verdict answered, and that request's Base>
- Contract: <issue link, or with no issue, the acceptance criteria and the `Tier:` and `Blast radius:` lines, with the tier standard>
- Verification: <commands, and which ones you ran on which host>
- Self-check: <each changed behavioural assumption with the outcome you observed, and each place that restates or depends on what changed, with what it now does; on a re-review, you may point to the responses in Review history instead of repeating them>
- Known gaps: <checks still needed on other hosts, anything the self-check couldn't confirm, anything deliberately left out>
- Changed outside Git: <re-reviews only: acceptance material that changed since the last pass and that a commit comparison can't show, such as an example or walkthrough in the pull request body, or a clarification on the issue; or "none">
- Report to: <the pull request, and whoever dispatched the review>
- Review history: <"first review", or "re-review N of M", or "full review after a tier raise, pass N of M", with a link to the previous verdict, and each earlier blocking finding, by the reviewer's ID (F1, F2 …), with your triage line (step 7) and your response: how you fixed it, or the evidence for leaving it. Give each fix since the last pass its regression example: the failing condition, and the result you observed at the new candidate, from a focused test if one exists, otherwise a one-off probe. Also give your response to each non-blocking suggestion that changed files>
```

Don't merge until the owner says so. The owner reviews the change once it has passed review and decides the merge; step 8 covers what to do when told to merge.

## 7. Respond to the review

Triage each blocking finding before you fix anything. Write one line per finding: is it inside the issue's scope, can the supported setup reach it, and how severe is it. Judge severity by the reviewer's bar (the `reviewer` skill, step 4): who in the supported setup hits it, what they do to hit it, what they lose, and whether a careful senior developer would hold the merge for that.

The supported setup is what AGENTS.md, the README and the issue document, plus what the existing code already guarantees. Events the host itself produces count as reachable, however rare: a crash, power loss, a full disk, or the user interrupting the command. Another program changing the files the software reads or writes, while it runs, is outside the supported setup, unless AGENTS.md, the README or the issue says the project supports concurrent access. A change made by another user or a less trusted process, such as a race on a shared or world-writable folder, crosses a trust boundary, so it still counts as reachable. Check reachability against the docs and the code, and by trying the supported path where that's cheap.

Each line ends in one of four outcomes:

- **Fix it**: in scope, reachable or not ruled out, and it clears the bar, either by breaking a criterion or on its impact. An exception that's reachable or not ruled out always clears the bar. The exceptions are data loss, security holes, leaked credentials, and destructive or irreversible actions. Input that crosses a trust boundary, from users, the network or files from others, always counts as reachable.
- **Note it**: outside the supported setup, with the evidence that rules it out, marked with any exception that applies; or below the bar, with its impact.
- **Follow-up candidate**: real, but outside the issue's scope, so under "Only this issue" you don't fix it here. You file it as its own issue when you report (below).
- **Take it to the owner**: you disagree with it for another reason, or it questions the acceptance criteria themselves.

A finding that the change is "routed below its tier" isn't triaged: raise the tier (below), since only the owner lowers one.

A finding the reviewer labels "narrower variant of F<n>" and lists as non-blocking isn't triaged either, and you leave it unfixed: fixing it would spend another pass on a failure the last fix already narrowed. List it under Notes in your report (below), with the pass that found it, and don't stop for it before then. One the reviewer keeps blocking, with a supported path, is triaged like any other finding.

Fix what you marked to fix, and say how in your response. Other minor suggestions are optional. Then:

- **If the tier rose since the last pass**, whether you raised it or the owner did, push any fixes and run the self-check (step 6) on them, then dispatch the next pass as "After a raise" below says.
- **Otherwise, if you fixed anything**, push the fixes and run the self-check (step 6) on them, then dispatch a re-review with the same template and command, in a new worker named for its pass, such as `--name review-pr-<N>-pass2 --display-name "Reviewer: PR #<N> pass 2"`. Fill in Previous candidate and Changed outside Git, and fill in Review history so the new reviewer has the earlier findings, your triage of each one with its evidence, each fix's regression example, and the pass count. The re-reviewer settles your triage of each finding you didn't fix. Don't send the re-review to the earlier worker, which would reuse its session.
- **If you fixed nothing**, because you triaged every blocking finding away, don't dispatch a re-review. Take the triage, with its evidence, to the owner.

**Raise the tier** when your self-check finds a high-risk area in a routine issue's change, or a reviewer reports the change as routed below its tier. Comment on the issue, so every later launch and review reads the new state:

```text
Tier: standard (raised from routine), because <high-risk area>.
Blast radius: <the recorded one, plus the repos, paths or interfaces the discovery adds, and any evidence that isn't available>.
```

Leave out the `Blast radius:` line if the discovery doesn't widen it. Values the owner approved on the issue already name the tier they're for (the `coordinator` skill, step 3), so the raise comment doesn't list them.

**After a raise**, yours or the owner's. If the owner's raise widens the blast radius without a `Blast radius:` line, such as by naming a caller in another repo, post that line yourself before you dispatch.

1. Dispatch the next pass on the new tier's reviewer, chosen as the Roles section says, as a full review of the current candidate, even when nothing else needed fixing. Leave Previous candidate and Changed outside Git out of the request, so the reviewer reads the whole diff and record as on a first pass, and keep the earlier findings in Review history. The pass counts toward the limit in order: after pass 1, it's pass 2.
2. If no pass is left, as when the raise comes on the last pass or the issue allows only one, don't dispatch. Stop and send the pass-limit report (below), with this as its first call: `1. Extend the limit so the standard reviewer can fully review <commit>, or accept <commit> without the standard review? Recommended: extend it, because <reason>.`

Don't argue a point back and forth with the reviewer. If you disagree with a blocking finding for a reason other than scope, reachability or the bar, a re-reviewer keeps one you triaged, or a finding questions the acceptance criteria themselves, stop and take it to the owner with your evidence; the owner settles it.

When the reviewer approves, or the change still isn't approved after the second re-review (three review passes in all, unless the issue sets a different limit), file the follow-ups, then report to the owner.

**File the follow-ups.** File each of these as its own GitHub issue, in the repo where the fix belongs, and file a finding only once, even if it appears in both lists:

- your follow-up candidates, from every pass;
- the reviewer's "New issues for the owner", from every pass.

Don't file notes: your "note it" outcomes, the reviewer's "Outside the supported setup" items, and narrower variants. They stay one line each in your report, and the owner says "file it" if one matters.

Write each issue under the coordinator's headings: Goal, Scope, Out of scope, Acceptance criteria (as checkboxes), Verification and Context. State the problem, the evidence, and what's still unknown. Deeper testing is that issue's work, not this change's. Context links this pull request and the review that found it, says the implementer filed it, and records the `Tier:` and `Blast radius:` lines under the coordinator skill's Risk tiers rules. The tier and the `agent-ready` label are decided separately.

Give an issue the `agent-ready` label only if all of these hold:

- it's one issue's worth of work;
- it needs no new scope, architecture or acceptance-criteria decision;
- it touches no credentials or permissions, and takes no destructive or irreversible action;
- its acceptance criteria can be checked.

Otherwise file it without the label, and a coordinator shapes it when the owner picks it. An `agent-ready` issue skips the coordinator: a merge starts its implementer (step 8). Before you apply the label in a repo, create it there. `--force` makes that safe to repeat, so the label reaches every repo, new projects included:

```sh
gh label create agent-ready --force --repo <owner>/<repo> \
  --description "Small, low-risk follow-up an implementer can run without a coordinator"
gh issue create --repo <owner>/<repo> --title "<title>" --body-file <issue.md> --label agent-ready
```

Leave out `--label agent-ready` for an issue that doesn't qualify.

**Report to the owner.** On approval, send this report. It's the whole message, and a line with nothing to report reads "none":

```text
PR #<N> is approved and ready to merge.
Your calls: <each judgment call that changes behaviour, as a question with a recommended answer, or "none">
Filed: #<n> <title> (agent-ready)   (one line each, or "none")
Notes: <one line each, or "none">
Other hosts: <exact check still needed, or "none">
Next up:
1. #<n> <title> (recommended): <one reason>. <Runs without you | Needs you to scope it>
2. #<n> <title>: <one reason>. <...>
3. #<n> <title>: <one reason>. <...>
Reply "merge, go" to start #<n>, "merge, start #<m>" for another, or "merge" to start nothing more.
```

- **Your calls**: for example, how you read an ambiguous criterion.
- **Filed**: each issue you filed, with its link. Only an issue with the label gets `(agent-ready)`.
- **Notes**: the notes from every pass, yours and the reviewer's, each narrower variant, with the finding it narrows and the pass that found it, each Markdown file the change adds, with the reason the pull request gives, and each pick Next up left out as started.
- **Merging starts**: first run step 8's query for the oldest open `agent-ready` issue in this repo. If it finds one, `Merging starts #<n>.` replaces the Next up block, and the last line reads `Reply "merge", or "merge, hold #<n>".` The owner may also remove the label. If it finds none, rank Next up (below).

Post the Merging starts line or the Next up block on the pull request too, where step 8 reads it. Open the pull request's diffs in an Orca browser tab in your workspace, ready for the owner, with `orca tab create --url <pull request link>/files --worktree <id>`, and mark the workspace unread.

**Rank Next up.** Read every open issue in this repo with `gh issue list --state open --limit 1000 --json number,title,body,labels`, since the default stops at 30; if it returns as many issues as the limit, raise the limit and read again. Also read the comments on any tracking issue among them, where the owner may have set an order. Leave out the issues this pull request closes (`gh pr view <N> --json closingIssuesReferences`). Also leave out any pick that's already started, as `handoff` step 5 defines: its issue, or its tracking issue for an unfiled item, still has a `Starting` comment for that pick, for an implementer or, if the pick needs scoping, for a coordinator. List each pick you leave out this way under Notes, such as `Left out as started: #18 item 5 (coordinator, since 2026-12-04)`, so a record whose session has ended can't hide work. List up to three of the rest, ranked by these rules, in order:

1. The owner's written order wins, such as a tracking issue's list or a dated note. Skip parked items.
2. Issues this merge unblocks, or that block others, come up.
3. Issues that would clash with work in progress, such as an open pull request on the same files, come down.

An item of a tracking issue that isn't filed yet is listed, and named in the replies, as `#<tracking issue> item <k>`, such as "merge, start #18 item 4". Give each entry one reason. It runs without the owner if its criteria are approved, which the coordinator records under Context when it files the issue; otherwise it needs the owner to scope it with a coordinator. If nothing is left to list, the block reads `Next up: none`, and the last line reads `Reply "merge".`

At the pass limit, stop and send the same report, with these two lines in place of its first two:

```text
PR #<N> isn't approved after <3> passes.
Your calls: 1. Accept it as is, move the open findings to a follow-up issue, or change the criteria? Recommended: <option>, because <reason>.
```

Number any other judgment calls after that one, and post the Merging starts line or the Next up block on the pull request too. Either way, the owner decides any follow-ups at merge time.

Keep progress notes in the issue or pull request rather than new documents.

## 8. After the owner says merge

Merge only when the owner tells you to. Then, in order:

1. Read the latest verdict and the current head with `gh pr view <N> --json reviews,comments,headRefOid`. The reviewed commit is the one the verdict's `Reviewed:` line names for this pull request, and it must be the Candidate in the review request that verdict answers. A review the reviewer's delivery script posted is pinned to that commit, so its `commit.oid` matches too. An older review wasn't pinned: GitHub recorded the head at the moment it was posted, which may be a later push, so don't go by its `commit.oid`. The reviewed commit is cleared to merge if the owner has already accepted that exact commit at the pass limit (step 7), so the owner isn't asked the same question twice. If the verdict comes from a reviewer below the issue's current tier, though, that acceptance counts only if the tier hasn't risen since it was given. The reviewed commit is also cleared if the verdict is APPROVE from a reviewer not below the issue's current tier. If it isn't cleared and the verdict comes from a reviewer below the issue's current tier, because the tier rose after it, don't merge: follow step 7's "After a raise", which dispatches the full review, or at the pass limit asks the owner. Otherwise, if it isn't cleared, or the reviewed commit is missing, unclear, not the request's Candidate or not `headRefOid`, say so and wait for the owner to confirm the exact head commit. The reviewed commit, or the one the owner confirms, is the one you merge.
2. Merge with `gh pr merge <N> --squash --match-head-commit <that commit>`, so a push after the check stops the merge. If the owner has already merged it, go on to the next step. Confirm that `gh pr view <N> --json state,mergeCommit` shows `MERGED`.
3. Update the permanent checkout, the first entry in `git worktree list`. If it's on `main` and `git -C <path> status --porcelain` prints nothing, run `git -C <path> pull --ff-only`. Otherwise leave it and tell the owner, unless the project's AGENTS.md says what to do. Then do anything else AGENTS.md lists for after a merge.
4. Start the issue the owner's merge reply picks, at most one per merge. The pull request carries either a Merging starts line or a Next up block (step 7).

   **Merging starts.** Find the oldest open `agent-ready` issue in this repo:

   ```sh
   gh issue list --label agent-ready --state open --search "sort:created-asc" --limit 1 --json number,title
   ```

   Start it only if it's the issue this pull request's "Merging starts" line named and the owner didn't hold it. Otherwise, or if the query returns nothing, start nothing, because the owner hasn't seen any other issue named for this merge. That covers a queue that changed since the report, an issue the owner held, and a step resumed after this merge already claimed its issue.

   Claim the issue by removing its label: Orca workspaces are per machine, so the label is the claim every machine can see, and removing it can only succeed once. Go on only if that succeeds. It fails if the label is already gone, because the owner removed it or another merge claimed the issue first; then start nothing and report it. (`gh issue edit --remove-label` reports success even when the label is already gone, so it can't serve as the claim.)

   ```sh
   gh api -X DELETE "repos/{owner}/{repo}/issues/<N>/labels/agent-ready"
   ```

   Then start its implementer in a fresh workspace, with the commands, naming and record of new work in `handoff` step 5, so a later Next up skips it. Its prompt is `Run the implementer skill for <issue link>`, and its agent id, model and effort are the implementer's for that issue, chosen as the Roles section says. If the start fails, or Orca can't confirm it, leave the label off and say so in your report, with the error, so the issue can't start twice. A failed rename doesn't undo the start; just report it. One issue starts per merge, so follow-ups start one at a time rather than all at once.

   **Next up.** "Merge, go" starts the top pick, "merge, start <pick>" starts that pick if the block lists it, and a plain "merge" starts nothing more. The pick starts an implementer if its criteria are approved, or a coordinator if it needs shaping. Read its issue, or its tracking issue for an unfiled item, with the comments.

   - **A `Starting` comment marks the pick as started** (`handoff` step 5), whether the issue is open or closed: start nothing. If the comment names your workspace, this step was resumed after it began the start: report the result under the comment, or, if there's none, report the start as unconfirmed. Otherwise another session owns the pick; report that.
   - **The issue is closed, and no `Starting` comment marks the pick as started**: start nothing, and report that it closed, such as `Started: nothing, because #<n> is closed.` Don't say another session owns it, because nothing shows one does.
   - **Otherwise**: write the starter prompt as `handoff` step 3 describes, then record the start and launch the session with `handoff` step 5's record, commands and naming, such as `Implementer: #31 export-csv`, or `Coordinator: #18 item 3` for an unfiled item. Report any error the record step reports.
5. Mark the workspace done: `orca worktree set --worktree <id> --workspace-status completed`, with the id from step 2.
6. Report to the owner in this shape, with the workspace and branch the start's result names:

   ```text
   Merged PR #<N> as <sha>.
   Started: #<n> in <workspace> on <branch>   (or "nothing", and why)
   Other hosts: <exact check still needed, or "none">
   Nothing from you.
   ```

   If something needs the owner, such as a permanent checkout that step 3 left alone or a start that failed, end with that ask instead of "Nothing from you."
7. Leave the workspace in place. Orca's "Delete merged workspaces" cleanup rule removes it, with its merged branch, once it goes quiet. Removing it yourself would end this session partway through.
