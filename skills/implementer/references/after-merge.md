# Implementer: after the owner says merge

Merge only when the owner tells you to, in a reply or ahead of time (`report.md`, "Decided ahead of time"). For a quick change, follow step 4 of `quick-lane.md`, which uses only steps 3, 5 and 7 below. Otherwise, take the steps below in order.

**If the merge step stopped partway**, such as on a usage limit, a computer that slept or restarted, or an Orca crash, run it again from its first step, here or in `quick-lane.md`, rather than from where you think it stopped, because a command can finish after its reply is lost. Each step is safe to repeat. The merge script reports a pull request that's already merged. Step 3 pulls only a clean checkout on `main`, and a second pull changes nothing. Step 4 asks for the same start each time, and the start command finishes or reports the start this merge recorded; when it can't tell whether that start launched, it stops for the owner rather than launching another.

1. Run the merge script for each pull request in the change, first as a dry run:

   ```sh
   uv run <this skill's folder>/scripts/merge.py --pr <owner>/<repo>#<N> --contract <owner>/<repo>#<issue> --dry-run
   ```

   Use `--contract none` when there's no issue. If the owner's reply accepts the commit at the pass limit (`report.md`), add `--accepted <that commit> --decision <the link to the pass-limit report on the pull request> --reason "<the owner's reason, or the recommended reason they accepted>"`, and the script records the acceptance on the pull request once. When every dry run ends `dry run: would merge <commit>`, or `merged <merge commit>` for one already merged, run the same commands without `--dry-run`, companion pull requests first. The script merges only the reviewed head, and only once the verdict, its review request, the issue's tier and the required checks clear it (README, "What stops a bad merge"). It merges with `--match-head-commit`, so a push after its checks stops the merge.
2. Act on each run's result:
   - **Exit 0** ends `merged <merge commit>`: go on. A pull request that's already merged reports the same.
   - **Exit 1** means it refused, and its last two lines give the reason and the next step. "tier rose after the review: dispatch the full review" sends you to step 7's "After a raise" in `SKILL.md`, which dispatches the full review, or at the pass limit asks the owner. A failed or pending check means fixing it or waiting, then running the script again. A decision posted before the tier's latest change, or before an edit to the issue, means posting a new pass-limit report (`report.md`) and asking the owner again; if they accept, the new report's link goes in `--decision`. For any other reason, tell the owner the reason and wait. Don't merge another way; if the owner still wants it merged, they merge it themselves.
   - **Exit 3** means the outcome is unknown: look at the pull request, then run the script again.

   If one pull request merged and a later one didn't, tell the owner which merged.
3. Update the permanent checkout, the first entry in `git worktree list`. If it's on `main` and `git -C <path> status --porcelain` prints nothing, run `git -C <path> pull --ff-only`. If it isn't, or the pull fails, such as on the lock file a Git command leaves when it's cut off, which `status` doesn't show, leave it and tell the owner, unless the project's AGENTS.md says what to do. Then do anything else AGENTS.md lists for after a merge.
4. Start the issue the owner's merge reply picks, at most one per merge, with the start command in `handoff` step 5. The pull request carries either a Merging starts line or a Next up block (`report.md`). The pick and its role come from that and the owner's reply alone, never from a new ranking or the issue's state now, so every run of this step asks for the same start. If the owner decided the merge ahead of time, that decision is the reply, and unless it names a pick, start nothing. Pass `--from-pr` with this pull request's link, as `gh pr view <N> --repo <owner>/<repo> --json url --jq .url` prints it. That ties the start to this merge, and GitHub spells the link the same way every time, which the start command needs to find the record this merge left.

   **Merging starts.** If the owner's reply held the issue the "Merging starts" line named, start nothing. Otherwise run the start command for that issue's implementer, first with `--dry-run`. If the dry run's result line starts `dry run: would record the start`, no start of the issue is recorded yet, so check that the queue still matches the report. Find the oldest open `agent-ready` issue in this repo:

   ```sh
   gh issue list --label agent-ready --state open --search "sort:created-asc" --limit 1 --json number,title
   ```

   Run the command without `--dry-run` only if that's the named issue. Otherwise, or if the query returns nothing, start nothing, because the owner hasn't seen any other issue named for this merge, or removed the named issue's label to hold it. If its result line is anything else, such as `already started:` or `dry run: would replay`, run the command without `--dry-run` straight away: it finishes, reports or stops on the start already recorded, or says why it starts nothing.

   Both runs pass `--claim-label agent-ready`. Once the start is recorded, the command claims the issue by removing its label: Orca workspaces are per machine, so the label is the claim every machine can see, and removing it can only succeed once. If the label is already gone, because the owner removed it or another merge claimed the issue first, it starts nothing and says so. Its prompt is `Run the implementer skill for <issue link>`, and its agent id, model and effort are the implementer's for that issue, chosen as the Roles section says. Once claimed, the label stays off whatever happens next, so the issue can't start twice; report the result, with the error if there is one. One issue starts per merge, so follow-ups start one at a time rather than all at once.

   **Next up.** "Merge, go" starts the top pick, "merge, start <pick>" starts that pick if the block lists it, and a plain "merge" starts nothing more. The pick starts the role its line in the block names: an implementer for "Runs without you", or a coordinator for "Needs you to scope it", even if its issue was scoped or approved since, because an approval given with "approve, hold" since then mustn't become an implementer start. Read its issue, or its tracking issue for an unfiled item, with the comments, write the starter prompt as `handoff` step 3 describes, and run the start command with that role. The command starts nothing if a start record already marks the pick as started, whether the issue is open or closed, or if the issue is closed; report the result in step 6, such as `Started: nothing, because #<n> is closed.`
5. Mark the workspace done: `orca worktree set --worktree <id> --workspace-status completed`, with the id from step 2 of `SKILL.md`.
6. Report to the owner in this shape, with the workspace and branch the start's result names:

   ```text
   Merged PR #<N> as <sha>.
   Started: #<n> in <workspace> on <branch>   (or "nothing", and why)
   Other hosts: <exact check still needed, or "none">
   Nothing from you.
   ```

   For a merge the owner decided ahead of time, add `Report: <the link to the approval report>` before the last line, because they haven't seen it yet.

   If something needs the owner, such as a permanent checkout that step 3 left alone, or a start that failed or is unknown, end with that ask instead of "Nothing from you."
7. Leave the workspace in place. Orca's "Delete merged workspaces" cleanup rule removes it, with its merged branch, once it goes quiet. Removing it yourself would end this session partway through.
