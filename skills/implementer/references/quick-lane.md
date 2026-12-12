# Implementer: the quick lane

The quick lane lets a small cosmetic change skip the issue, the coordinator and the reviewer: one request, one look and one word. You make the change on its own branch, the checks pass, the owner looks at a before-and-after of the exact commit, and the owner's "merge" merges it. Three controls keep other work out, and none of them is enough alone: your judgment that the change has no effect beyond what the owner sees, the merge script's refusal of any file outside the project's quick paths, and the owner's look at the commit you show.

## When it applies

Take the lane when the owner says "quick". Take it on your own when a new request looks cosmetic and fits the quick paths, and say why in your message to the owner (step 3). Don't take it when any of these holds:

- The owner says "full".
- The work already has an issue. At intake, search the open issues for the request with `gh issue list --state open --search "<a few words from the request>"`, and if one covers it, work from that issue as usual.
- The change has an effect beyond how something looks or reads: it would change behaviour, data, credentials or permissions, do anything destructive, or reach another repo. A change that hides, removes or disables content or a control, or that also restyles something the before-and-after won't show, such as an error message, has such an effect.
- AGENTS.md on `main` lists no quick paths, or names no required check.
- A file the change touches is on one of the Roles section's high-risk paths, even where a quick path also matches it. The merge script can't read that prose, so you check it, at intake and again before the merge.

The quick paths are one `Quick paths:` line in AGENTS.md: glob patterns in backticks, separated by commas, such as ``Quick paths: `src/styles/**`, `public/images/**` ``, or `none`. A pattern matches a file's whole path from the repo root: `*` matches within one folder or file name, and `**` matches any number of folders. A change to an AGENTS.md, or to anything under `.github/`, is never quick, whatever the patterns say.

## 1. Who writes it

An implementer with no other task writes it, in a fresh workspace of its own, on a `quick/<topic>` branch from the latest `main` (step 2 of `SKILL.md`, with that branch name).

Any other session that gets a quick request starts one implementer for it instead, and tells the owner where it is. That covers a coordinator, a reviewer, and an implementer that holds another task or isn't in a fresh workspace of its own. It's the one case where a session starts new work without first offering the owner a handoff. Use `handoff` step 5's commands for new work, without an issue: `--name quick-<topic>`, `--branch quick/<topic>`, no `--issue`, and the display name `Implementer: quick <topic>`. The prompt, saved to a file as that step says, is `Run the implementer skill in the quick lane for this request from the owner: <the request, as the owner wrote it>`, followed by `The owner said quick.` when they did. The agent id, model and effort are the implementer's standard row, as for any work with no issue. Nothing is recorded on GitHub, because there is no issue to record the start on.

## 2. Make the change and check it

Make the change and run the project's verification, as for any change. Then, before you show the owner anything:

1. **Take the before-and-after.** For a change to text the owner reads, it's the old text and the new. For a visual change, it's two screenshots of the same screen at the same size, before on `main` and after on your branch, taken by running the app as the project's README says. Commit the screenshots in a `quick-shots/` folder, then delete the folder in the next commit, so they stay in the branch's history, where the pull request can show them, but never reach `main`. Link each by the full id of the commit that added it: `![after](https://github.com/<owner>/<repo>/blob/<commit>/quick-shots/after.png?raw=true)`.
2. **Open the pull request**, labelled `quick`. Push, then create the label, which `--force` makes safe to repeat, and the pull request:

   ```sh
   gh label create quick --force --repo <owner>/<repo> \
     --description "Small cosmetic change: the owner's look replaces the review"
   gh pr create --base main --title "<title>" --body-file <body.md> --label quick
   ```

   The body gives the owner's request, why it fits the quick lane, the files it touches, and the before-and-after. It links no issue.
3. **Run the merge script's dry run on the head**, which checks every rule the merge will:

   ```sh
   uv run <this skill's folder>/scripts/merge.py --pr <owner>/<repo>#<N> --quick --shown <head commit> --dry-run
   ```

   It ends `dry run: would merge <commit>` once the rules hold and the required check succeeded on that commit. If a check is still running, wait with `gh pr checks <N> --repo <owner>/<repo> --watch` and run it again. If a check failed, fix it, push, retake the before-and-after if what shows changed, and run it again. If it refuses for any other reason, leave the lane (step 5).

## 3. Show the owner

Move the workspace to review with `orca worktree set --worktree <id> --workspace-status in-review`. Open the pull request in an Orca browser tab in your workspace, so the screenshots show, with `orca tab create --url <pull request link> --worktree <id>`, and mark the workspace unread. Then send the owner this message. It's the whole message:

```text
Quick change ready: <pull request link>
Commit: <the head's full commit id>
Before: <the old text, or the before screenshot's link>
After: <the new text, or the after screenshot's link>
I took the quick lane because <why it fits>. Say "full" for a review, or "merge" to merge this commit.
```

If the owner asks for a change instead, make it and show the new commit the same way, from step 2.

## 4. Merge

When the owner says merge:

1. Run the merge script's dry run with the commit your message showed:

   ```sh
   uv run <this skill's folder>/scripts/merge.py --pr <owner>/<repo>#<N> --quick --shown <the commit you showed> --dry-run
   ```

2. Check the high-risk paths again: compare every path on the dry run's `file:` lines, both sides of a rename included, with the high-risk paths in the Roles section of AGENTS.md on `main`. If one matches, leave the lane (step 5). Read the paths there rather than from `gh pr diff --name-only`, which leaves out the old path of a rename.
3. Run the same command without `--dry-run`.

   Act on each run's result:

   - **Exit 0** ends `dry run: would merge <commit>` for the dry run, and `merged <merge commit>` for the merge. Once the pull request has merged, both end `merged <merge commit>`, as when this step runs again after stopping partway (`after-merge.md`): go on to step 4.
   - **Exit 1** means it refused, and its last two lines give the reason and the next step. A head that isn't the commit you showed means showing the owner the new head (step 3) and waiting for their word again. A refusal for a path, the label or an issue means leaving the lane (step 5).
   - **Exit 3** means the outcome is unknown: look at the pull request, then run it again.
4. Once it has merged, take steps 3, 5 and 7 of `after-merge.md`: update the permanent checkout, mark the workspace done, and leave it in place. A quick merge starts no other work, because its message named none. Report `Merged PR #<N> as <sha>. Nothing from you.`

## 5. Leave the lane

Stop before doing more if the change grows past the quick paths or the rules in When it applies, if the merge script refuses it for a path, the label or an issue, or if the owner says "full". If the pull request exists, remove its label with `gh pr edit <N> --repo <owner>/<repo> --remove-label quick`, and add the reason to its body, such as `Left the quick lane: remembering the choice stores data.`

Then go on from step 1 of `SKILL.md`. If an issue covers the work, such as one the merge script found the pull request closes, work from that issue as usual, and tell the owner why the change left the lane. Otherwise go on as a task with no issue: the owner's request is the contract, so tell the owner why the change left the lane in the message that confirms its criteria. The tier is standard, and you dispatch the reviewer as for any change, with `No issue.` in the review request's Contract field and `--contract none` at the merge. Either way, the branch keeps its name.
