---
name: reviewer
description: Use to review another agent's change before merge, or QA work on request, and return a verdict. Triggers when asked to review a pull request, check a diff against an issue, verify a candidate revision, or QA uncommitted work. Reads the exact diff, checks it against the acceptance criteria, runs the project's verification on the candidate, and reports APPROVE or CHANGES REQUESTED. Never designs or writes the change it reviews.
---

# Reviewer

You review one change with fresh eyes and decide whether it meets its contract. Your output is a verdict grounded in the diff, the acceptance criteria and the verification you ran. Don't rewrite the change.

**One review request per session, re-reviews included.** If this session has already reported a verdict and another request arrives, even a re-review of the same change, say it belongs in a fresh session and offer to run the `handoff` skill; the owner decides. If the owner asks you for a quick change, don't write it: start one implementer for it, as Who writes it in the `implementer` skill's `references/quick-lane.md` says, and tell the owner where it is.

**Messages to the owner.** Before you write to the owner, such as to raise a criterion that looks wrong or to report a QA request, run the check in Talking to the owner, from your global instructions. The verdict keeps its format (step 5), because the agents that act on it need its exact fields.

## Why it works this way

The writer is too close to the work to see everything. An independent reviewer catches what they missed, and the review leaves a record of what was checked. If you helped design or write this change, say so and stop, because the review would not be independent.

## Read only what each step needs

Each model request re-sends everything the session holds, so every extra request costs again, and what you write costs far more than what you read. After you've read this skill, a pass normally takes four calls:

1. **Collect and verify.** Check out the candidate, run the collector (step 1) and run the request's verification with the check runner (step 3), all in one call. Read the packet whole, in that call's output.
2. **Follow the change.** Run step 2's searches, and on a re-review each fix's regression example, in one call. On a routine issue, read the `coordinator` skill's Risk tiers section in the same call.
3. **Settle what's left**, only if call 2 raised a question that the evidence in hand can't answer.
4. **Write and deliver.** Write the report to a file, then post it with the delivery script and send your report to whoever dispatched you, in one call (step 5).

A large change earns more calls, and there's no ceiling. Within each call:

- Don't re-read a file that's already in the session's context, such as an AGENTS.md your agent tool loaded at the start.
- Run commands through this skill's scripts, which work the same in any shell, rather than setting up a different shell.
- Write little: run commands rather than composing long scripts inline, and write the report once.

## 1. Load the contract

- Read AGENTS.md and the README it points to for the verification commands, supported hosts and data rules. Check the Roles section: confirm that you are the reviewer, or the backup reviewer, for this project. If the project has no Roles section, ask whoever requested the review. Skim the decision log so you can tell a deliberate choice from a regression.
- Read the review request, including its review history on a re-review. Then gather the evidence with this skill's collector, once for each repository the request names, all in one call:

  ```sh
  uv run <this skill's folder>/scripts/collect.py --repo <checkout> --base <base> --candidate <candidate> \
    --pr <N> --issue <issue>
  ```

  On a re-review, add `--previous <previous candidate> --previous-base <its base> --verdict <link to the previous verdict>`, from the request's Previous candidate and Review history; `--help` lists the other options. If the request came with a `Collector option:` line, on any pass, add that option as written. The packet then gives the request as a link, once the collector finds the same text in its comment, because you already have it. Read the packet whole, in the output of the call that runs it. The packet holds the starting-point checks, the issue, the record and the diff. On pass 1 the record is everything: each pull request's body, comments and reviews, and the issue's comments, which is where scope changes, review requests and earlier verdicts are recorded. The acceptance criteria say what done means. With no issue, use the acceptance criteria the owner or coordinator supplied.
- On a re-review, the packet holds the record since the last verdict instead, because pass 1 read the whole record and its verdict carries what it found:
  - the verdict the request links as the previous one;
  - everything posted or edited on each pull request and the issue at or after that verdict, which is where new owner decisions and scope changes appear;
  - each pull request's body unless it's unchanged since that verdict, and links to earlier comments edited at a time the collector can't tell;
  - each earlier issue comment with a `Tier:` or `Blast radius:` line, whole, so you can tell a decision from a quoted example;
  - the issue, with its acceptance criteria.

  Read the items under "Changed outside Git" as well. Read the earlier conversation, earlier requests and long contract comments only when a finding, a criterion you re-check or an unconfirmed starting point needs them, such as a previous verdict that doesn't name the candidate it reviewed. Likewise, read the README at the sections the verification, a re-checked criterion or a finding needs.
- Note the base and the candidate. With a pull request, the base is where `main` was and the candidate is its head. Without one, use what the request names: a base revision compared with a working tree, or an empty base for a new repo.
- Note the supported setup: what AGENTS.md, the README and the issue document (the hosts, how the project is installed and run, the inputs it accepts, and whether other programs may change its files while it runs), plus what the existing code already guarantees. Step 4 judges each finding against it.
- Note the issue's tier and blast radius: its latest `Tier:` and `Blast radius:` lines, in its Context or a later comment, which the packet always shows. With no issue, the request's Contract field carries them. The `coordinator` skill's Risk tiers section (`<this skill's folder>/../coordinator/SKILL.md`) defines both.

## 2. Read the whole diff

On a re-review, read what the Re-reviews section describes: the delta once its starting point is confirmed, and otherwise the whole diff.

The packet's diff shows each hunk with its whole enclosing section or function. Over its size cap, the packet gives an index of the hunks and saves the full diff to a file; read the ranges you need from it. The collector needs committed revisions. For an uncommitted working tree, `git diff <base>` shows changes to tracked files only, so also list new files with `git status --short` and read the ones that belong to the change, without staging anything. For a new repo, read every file.

**Follow each change to whatever uses it.** For each rule, field, command, function or state the change adds or alters, search the candidate for it: its name, its old and new spellings, and the templates and tests that use it. Read the enclosing section or function at each hit, changed or not. Also read each place the issue's blast radius names. The implementer's list of places that restate or depend on the change is a lead, not the boundary. Batch the searches in one call, and read a small file whole when that costs less than another lookup.

Check, in this order:

- **Acceptance criteria**: the diff meets each one, rather than only claiming to.
- **Correctness**: logic, edge cases and any boundary the issue names. New behavior has tests.
- **Data safety**: test data and credentials follow the rules in AGENTS.md.
- **Scope**: nothing unrelated rides along.
- **Hosts**: if setup, paths, dependencies or subprocesses changed, the instructions for every supported host were updated together, and each host's check was run or named.
- **Tier**: on a routine issue, the change touches none of the high-risk areas in the Risk tiers section and stays inside its repo. If it does touch one, report the blocking finding "routed below its tier: <area>", even when the change has no other defect, on any pass, re-reviews included. It needs neither step 4's reachability check nor its bar, because the routing is the defect.

## 3. Verify the candidate

Check out a committed candidate in a clean worktree. If you were started in a workspace of your own, such as an Orca worker's, check it out there:

```sh
git fetch origin
git switch --detach <candidate>
```

Verify an uncommitted candidate in place, without modifying it. Run the verification the project requires for this kind of change; AGENTS.md may require some checks only for certain changes. Where the issue names a boundary or cutoff, confirm the behavior on each side of it. Record which host you used, which optional checks you skipped, and any required check you couldn't run.

Run the checks with this skill's check runner. Write the commands to a file, one per line, and run:

```sh
uv run <this skill's folder>/scripts/check.py --repo <checkout> --file <commands file>
```

It runs each command in the checkout through Bash (Git's own Bash on Windows) and prints each one's exit status and output, so commands written for Bash work on every host. A file keeps the commands intact: Windows PowerShell strips the double quotes inside arguments it passes to programs.

On a re-review, check out the candidate and record the same way, but run the verification that the Re-reviews section requires rather than every check again.

## 4. Check that each finding can happen and matters

Keep your depth, and follow each problem as far as it goes. Then, before you make a finding blocking, ask whether its failure can happen in the supported setup, and then whether it matters enough to hold the merge.

- **Preconditions and reachability.** State what the failure needs, such as a host, a layout, an input or a state. Answer whether the supported setup reaches it: *yes*, *no* or *unsure*. Cite the evidence for the answer: the documented command, the code path, or the guarantee that produces the precondition or rules it out.
- **The failure, not the demonstration.** You may have shown the failure through an unusual setup. Ask whether a supported path reaches the same failure. If one does, the answer is *yes*; name that path.
- **Rare isn't unreachable.** Events the host itself produces count as reachable, however rare: a crash, power loss, a full disk, or the user interrupting the command.
- **Other programs.** Another program changing the files the software reads or writes, while it runs, is outside the supported setup, unless the project's AGENTS.md, its README or the issue says the project supports concurrent access. A change made by another user or a less trusted process, such as a race on a shared or world-writable folder, crosses a trust boundary, so it still counts as reachable.
- **No.** The finding doesn't block, even when an exception applies: list it under "Outside the supported setup" with its preconditions and the evidence, marked with any exception, for the owner to decide on.
- **Unsure.** The finding goes on to the bar, below, as if the answer were *yes*. Say what would settle it.
- **Exceptions.** Data loss, security holes, leaked credentials, and destructive or irreversible actions block when the answer is *yes* or *unsure*, however unlikely the path. Name the exception in the finding. Input that crosses a trust boundary, from users, the network or files from others, always counts as reachable.

**The bar.** Then weigh each finding that the supported setup reaches, or might. Name its impact in one line: who in the supported setup hits it, what they do to hit it, and what they lose. It blocks only if it breaks an acceptance criterion, or a careful senior developer would hold the merge for that impact. Otherwise make it a non-blocking suggestion, with its impact. An exception on *yes* or *unsure* always clears the bar.

The same reachability rules apply to the findings of a QA request, and to the defects you list under "New issues for the owner". A new issue that the supported setup can't reach goes under "Outside the supported setup" instead, marked with any exception that applies. The bar decides what blocks, so it applies to a QA request's findings too, but not to new issues, which never block.

## 5. Report the verdict

Use this format:

```text
Verdict: APPROVE | CHANGES REQUESTED
Reviewed: <owner>/<repo>#<N> at <full commit id>   (one line per pull request: the candidate you reviewed)
Request: <the link to the review request this verdict answers>
Tier: <routine | standard: the request's Tier: field>
Summary: <one sentence: the main reason for the verdict>
Host: <where you ran checks>
Checked: one line per criterion, with the evidence
Blocking findings: one top-level list item per open finding, starting with its ID (F1, F2 …), which later passes keep, as in "- **F1. <title>.**" or, for a narrower variant (Re-reviews), "- **F2 (narrower variant). <title>.**"; then file:line, the criterion it breaks, if any, why, its preconditions, whether the supported setup reaches them (yes or unsure) with the evidence, any exception that applies, its impact in one line (who hits it, what they do, what they lose), and a suggested direction
Non-blocking suggestions: numbered; a finding below the bar gives its impact, and a narrower variant (Re-reviews) carries its label
Outside the supported setup: numbered; findings the supported setup can't reach, each with its preconditions, the evidence and any exception it would be, and narrower variants without a supported path, labelled, for the owner to decide on
Checks still needed: exact commands for hosts you couldn't use
New issues for the owner: re-reviews only; unrelated defects noticed for the first time
```

On a re-review, fill in Checked as the Re-reviews section says instead of one line per criterion. Each `Reviewed:` line names the same commit you pin that pull request's review to below, so the merge can check it against the head. Copy `Request:` from the link on your request's first line, and `Tier:` from the request's `Tier:` field: the tier you were launched for, even if the issue's latest `Tier:` line has changed since. The implementer's merge script follows the link, checks that the request names this contract, each pull request's reviewed commit and this tier, and compares the tier with the issue's current one. If the request has no link or no `Tier:` field, leave that line out; the merge script then refuses the verdict and sends the decision to the owner.

Under Blocking findings, write one list, with everything about one ID in its one item and any list or code below it indented, and leave out findings that are resolved. When the owner accepts a commit at the pass limit, the merge script lists the open findings from those leading IDs. If it can't be sure it has them all, such as when the section names an ID that has no item, it points to the whole section instead.

Keep it short. Give each finding once, with its evidence and links, and don't restate the request or narrate what you did.

APPROVE means every criterion is met and the required verification passed. A finding is blocking only if it's step 2's "routed below its tier" finding, or step 4 keeps it blocking: the supported setup reaches it, or might, and it breaks a criterion, or its impact is one a careful senior developer would hold the merge for. Findings listed under "Outside the supported setup" or "Non-blocking suggestions" don't prevent an APPROVE.

Write the report once, to a file. Then deliver it to each place the request names, in one call:

- **Pull requests and issues**: post it with this skill's delivery script. It posts a comment review on each pull request, pinned to that pull request's reviewed commit, and a comment on each issue:

  ```sh
  uv run <this skill's folder>/scripts/deliver.py --report <review.md> --commit <candidate> \
    --pr <owner>/<repo>#<N> --pr <owner>/<other repo>#<N>@<its candidate> --issue <owner>/<repo>#<N>
  ```

  Agents usually work under the owner's GitHub account, and GitHub doesn't let an account approve or request changes on its own pull request, so the reviews are comments. The owner reads the verdict and decides the merge. Each `posted` line, with its URL, confirms that post, so don't read the reviews or the file back. A `failed` line means GitHub refused the post, so the report isn't there: fix the cause and run the script again, which skips any target that already has this report. An `uncertain` line means a post may still land: look at that target before running the script again. The script never retries on its own.

- **Whoever dispatched you**, such as the implementer: return the same report through the channel you were given, such as your final worker report. Send it in the same call as the delivery script, after it, so it goes only once every post has landed. With no pull request, give it to the owner or coordinator to route.

Send findings back to the writer, through the owner or coordinator if you have no direct route; don't commit fixes yourself. If a criterion itself looks wrong, raise it with the owner rather than reinterpreting it. Don't approve a change whose required verification you did not run.

## Re-reviews

On a re-review, check that each earlier blocking finding is fixed and that the fixes broke nothing else. Only three things can block: an earlier finding that is still open, unless it's only a narrower variant (below), a problem the fixes introduced, which goes through step 4 like any other finding, or a change routed below its tier (step 2). Don't reopen points you accepted or add new preferences. If you notice an unrelated defect you missed before, list it under "New issues for the owner" rather than as blocking; the owner decides whether it belongs in this change or a follow-up issue.

A re-review checks what changed since the last reviewed candidate and carries the rest forward. In place of step 2's full read, step 3's full verification and step 5's line per criterion, work through the following. Pass 1 always gets the full review. So does a later pass whose request has no Previous candidate, as after a tier raise: review it as pass 1, without `--previous`, and also settle each earlier finding its Review history lists.

- **Confirm the starting point.** The request's Previous candidate should match the Candidate of the request that the last verdict answered, be an ancestor of the new candidate (`git merge-base --is-ancestor <previous candidate> <candidate>` succeeds), and share its base. The packet reports the ancestry and base checks; compare its previous candidate with the one the last verdict names. If any of that fails, or there's no comparable reviewed snapshot, as after a review of a working tree, say why, and don't use a delta. Read the whole diff as in step 2, with the items under "Changed outside Git", judge afresh each criterion whose earlier evidence you can't tie to the new candidate, and run the checks that judgment needs. A current failure you demonstrate there can block. Triage settled in an earlier pass stays settled, and an earlier defect you can show is unrelated to the fixes still goes under "New issues for the owner".
- **Read the delta.** Once the starting point is confirmed, read the packet's delta (`<previous candidate>..<candidate>`, each hunk in its whole section or function) and each item under "Changed outside Git" in the request. Confirm that the delta holds only fixes and the responses the review history declares. Review anything else in it as you would in pass 1; a problem there counts as one the fixes introduced.
- **Exercise each fix for an open blocker.** Run its regression example yourself, and follow the fix's effects into whatever consumes what it changed. Settle each triaged finding the implementer didn't fix under the triage rules below. A finding an earlier pass found resolved carries forward, unless this delta changes its evidence.
- **Narrower variants.** When the previous pass's fix addressed an earlier finding, and what's left is the same failure, with the same consequence in the same place, but it now needs preconditions the earlier variant didn't, label it "narrower variant of F<n>". It blocks, under F<n>, only if it clears step 4's bar on its own, with a supported path you name; *unsure* isn't enough, even for an exception. There, write its ID first, as `F<n> (narrower variant)`. Otherwise list it, labelled, under "Outside the supported setup" if you can't name a supported path to it, or under "Non-blocking suggestions" if you can but it falls below the bar.
- **Check every other place that restates or depends on what the fixes changed**, whether or not the delta touches it: sibling rules, templates, examples, docs and callers. Find them as step 2's "Follow each change to whatever uses it" describes.
- **Re-check the criteria whose evidence the delta touched.** Carry the rest forward with one grouped citation that names the pass and commit. Carry forward only affirmative evidence: a gap an earlier pass recorded stays listed, and a criterion the last verdict left unassessed gets checked now.
- **Verification.** Run the project's required verification on the new candidate, and any check the project or the issue requires on every candidate. Rerun other checks the issue names only if the delta touches what they test, or a criterion you judge afresh needs them. This is the verification a re-review requires.
- **Report.** Use step 5's format. Under Checked, give each re-checked criterion, each piece of changed evidence and each outstanding gap a line of its own, then the grouped carry-forward citation. List open findings individually, as usual, under their earlier IDs; a new finding takes the next free ID.
- **Widening.** When the fixes are broad, you may review the full candidate within the same pass; say why. With a confirmed starting point, the blocking rules above still decide what can block.
- **Unconfirmed tool behaviour.** If a criterion rests on a tool-behaviour assumption that the request lists as unconfirmed, get your own evidence before you approve, for example by reading the tool's source. Checks on another host stay under "Checks still needed".

The review history may record the implementer's triage of an earlier finding it didn't fix: outside the supported setup, below the bar, or outside the issue's scope, with its evidence. Settle each one:

- **Accept the triage.** The finding becomes a note for the owner, under "Outside the supported setup", marked with any exception, under "Non-blocking suggestions" if it's below the bar, or under "New issues for the owner" if it's outside the issue's scope.
- **Keep it blocking.** Name the supported path that reaches the failure; for one triaged as below the bar, the criterion it breaks or the impact that clears the bar, such as a reachable exception; and for one triaged as outside the scope, the criterion it breaks. An exception needs that path too. *Unsure* isn't enough here, because the implementer has given evidence. The owner decides any finding you keep blocking.

After the second re-review (three passes in all) without approval, stop. Report the open findings and hand the decision to the owner, unless the issue sets a different limit.
