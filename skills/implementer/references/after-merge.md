# Implementer: after the owner says merge

Merge only when the owner tells you to. For a quick change, follow step 4 of `quick-lane.md`, which uses only steps 3, 5 and 7 below. Otherwise, in order:

1. Run the merge script for each pull request in the change, first as a dry run:

   ```sh
   uv run <this skill's folder>/scripts/merge.py --pr <owner>/<repo>#<N> --contract <owner>/<repo>#<issue> --dry-run
   ```

   Use `--contract none` when there's no issue. If the owner's reply accepts the commit at the pass limit (`report.md`), add `--accepted <that commit> --decision <the link to the pass-limit report on the pull request> --reason "<the owner's reason, or the recommended reason they accepted>"`, and the script records the acceptance on the pull request once. When every dry run ends `dry run: would merge <commit>`, or `merged <merge commit>` for one already merged, run the same commands without `--dry-run`, companion pull requests first. The script merges only the reviewed head, and only once the verdict, its review request, the issue's tier and the required checks clear it (README, "What stops a bad merge"). It merges with `--match-head-commit`, so a push after its checks stops the merge.
2. Act on each run's result:
   - **Exit 0** ends `merged <merge commit>`: go on. A pull request that's already merged, such as one this step merged before it was interrupted, reports the same.
   - **Exit 1** means it refused, and its last two lines give the reason and the next step. "tier rose after the review: dispatch the full review" sends you to step 7's "After a raise" in `SKILL.md`, which dispatches the full review, or at the pass limit asks the owner. A failed or pending check means fixing it or waiting, then running the script again. A decision posted before the tier's latest change, or before an edit to the issue, means posting a new pass-limit report (`report.md`) and asking the owner again; if they accept, the new report's link goes in `--decision`. For any other reason, tell the owner the reason and wait. Don't merge another way; if the owner still wants it merged, they merge it themselves.
   - **Exit 3** means the outcome is unknown: look at the pull request, then run the script again.

   If one pull request merged and a later one didn't, tell the owner which merged.
3. Update the permanent checkout, the first entry in `git worktree list`. If it's on `main` and `git -C <path> status --porcelain` prints nothing, run `git -C <path> pull --ff-only`. Otherwise leave it and tell the owner, unless the project's AGENTS.md says what to do. Then do anything else AGENTS.md lists for after a merge.
4. Start the issue the owner's merge reply picks, at most one per merge. The pull request carries either a Merging starts line or a Next up block (`report.md`).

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
5. Mark the workspace done: `orca worktree set --worktree <id> --workspace-status completed`, with the id from step 2 of `SKILL.md`.
6. Report to the owner in this shape, with the workspace and branch the start's result names:

   ```text
   Merged PR #<N> as <sha>.
   Started: #<n> in <workspace> on <branch>   (or "nothing", and why)
   Other hosts: <exact check still needed, or "none">
   Nothing from you.
   ```

   If something needs the owner, such as a permanent checkout that step 3 left alone or a start that failed, end with that ask instead of "Nothing from you."
7. Leave the workspace in place. Orca's "Delete merged workspaces" cleanup rule removes it, with its merged branch, once it goes quiet. Removing it yourself would end this session partway through.
