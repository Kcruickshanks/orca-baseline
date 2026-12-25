# Implementer: report to the owner

**File the follow-ups.** File each of these as its own GitHub issue, in the repo where the fix belongs, and file a finding only once, even if it appears in both lists:

- your follow-up candidates, from every pass: the blocking findings you triaged as outside the issue's scope;
- the reviewer's "New issues for the owner", from every pass.

Don't file notes: the blocking findings you triaged as "note it", the reviewer's "Outside the supported setup" items, and narrower variants. They stay one line each in your report, and the owner says "file it" if one matters.

Write each issue under the coordinator's headings: Goal, Scope, Out of scope, Acceptance criteria (as checkboxes), Verification and Context. State the problem, the evidence, and what's still unknown. Deeper testing is that issue's work, not this change's. Context links this pull request and the review that found it, says the implementer filed it, and records the `Tier:` and `Blast radius:` lines under the coordinator skill's Risk tiers rules. The tier and the `agent-ready` label are decided separately.

Give an issue the `agent-ready` label only if all of these hold:

- it's one issue's worth of work;
- it needs no new scope, architecture or acceptance-criteria decision;
- it touches no credentials or permissions, and takes no destructive or irreversible action;
- its acceptance criteria can be checked.

Otherwise file it without the label, and a coordinator shapes it when the owner picks it. An `agent-ready` issue skips the coordinator: a merge starts its implementer (`after-merge.md`). Before you apply the label in a repo, create it there. `--force` makes that safe to repeat, so the label reaches every repo, new projects included:

```sh
gh label create agent-ready --force --repo <owner>/<repo> \
  --description "Small, low-risk follow-up an implementer can run without a coordinator"
gh issue create --repo <owner>/<repo> --title "<title>" --body-file <issue.md> --label agent-ready
```

Leave out `--label agent-ready` for an issue that doesn't qualify.

**Report to the owner.** On approval, send this report. It's the whole message, and a line with nothing to report reads "none":

```text
PR #<N> is approved and ready to merge.
Your calls: <each judgment call that changes behaviour and is still the owner's to make, as a question with a recommended answer, or "none">
Settled: <each one already decided, as a statement, with the owner's words linked or your reason, one line each, or "none">
Filed: #<n> <title> (agent-ready)   (one line each, or "none")
Notes: <one line each, or "none">
Other hosts: <exact check still needed, or "none">
Next up:
1. #<n> <title> (recommended): <one reason>. <Runs without you | Needs you to scope it>
2. #<n> <title>: <one reason>. <...>
3. #<n> <title>: <one reason>. <...>
Reply "merge, go" to start #<n>, "merge, start #<m>" for another, or "merge" to start nothing more.
```

- **Your calls**: only what the owner's answer still decides, for example, how you read an ambiguous criterion.
- **Settled**: a decision the owner already gave, or a choice they left to you. A choice that changes behaviour and that they didn't leave to you stays under Your calls.
- **Filed**: each issue you filed, with its link. Only an issue with the label gets `(agent-ready)`.
- **Notes**: the notes from every pass, yours and the reviewer's, each narrower variant, with the finding it narrows and the pass that found it, each Markdown file the change adds, with the reason the pull request gives, and each pick Next up left out as started.
- **Merging starts**: first find the oldest open `agent-ready` issue in this repo:

  ```sh
  gh issue list --label agent-ready --state open --search "sort:created-asc" --limit 1 --json number,title
  ```

  If it finds one, `Merging starts #<n>.` replaces the Next up block, and the last line reads `Reply "merge", or "merge, hold #<n>".` The owner may also remove the label. If it succeeds and finds none, rank Next up (below).

**Decided ahead of time.** The owner may give a decision before this report, in writing, on the issue, on the pull request or to you, such as "treat this as my merge once the review approves and the checks pass". That's their answer, so don't ask for it again: put it under Settled, and say where they gave it. Words from any other account aren't the owner's. It covers only what it names, and only while each condition it sets holds. Everything else still goes to the owner, such as accepting a commit that isn't approved at the pass limit.

When it covers this merge, post the report on the pull request, with `Merging now, as you decided in <where>.` in place of the last line, and go on to `after-merge.md` without waiting. That merge starts no other work unless the decision names it, so use the Next up block, even when an `agent-ready` issue is open.

Post the Merging starts line or the Next up block on the pull request too, where `after-merge.md` reads it. Open the pull request's diffs in an Orca browser tab in your workspace, ready for the owner, with `orca tab create --url <pull request link>/files --worktree <id>`, and mark the workspace unread.

**Rank Next up.** Read every open issue in this repo with `gh issue list --state open --limit 1000 --json number,title,body,labels`, since the default stops at 30; if it returns as many issues as the limit, raise the limit and read again. Also read the comments on any tracking issue among them, where the owner may have set an order. Leave out the issues this pull request closes (`gh pr view <N> --json closingIssuesReferences`). Also leave out any pick that's already started, as `handoff` step 5 defines. One command reads every open issue's comments and prints a line for each started pick and role, such as `#18 item 5 coordinator: not confirmed, from Coordinator: #18 item 4, since 2026-12-04, <link>`:

```sh
uv run <the handoff skill's folder>/scripts/start.py --list-started --repo <owner>/<repo>
```

Leave out a pick it lists for an implementer, and a pick that needs scoping if it lists one for a coordinator. If it doesn't exit 0, say under Notes that the started picks couldn't be read, rather than guessing. List each pick you leave out this way under Notes, such as `Left out as started: #18 item 5 (coordinator, since 2026-12-04)`, so a record whose session has ended can't hide work. List up to three of the rest, ranked by these rules, in order:

1. The owner's written order wins, such as a tracking issue's list or a dated note. Skip parked items.
2. Issues this merge unblocks, or that block others, come up.
3. Issues that would clash with work in progress, such as an open pull request on the same files, come down.

An item of a tracking issue that isn't filed yet is listed, and named in the replies, as `#<tracking issue> item <k>`, such as "merge, start #18 item 4". Give each entry one reason. It runs without the owner if its criteria are approved, which the coordinator records under Context when it files the issue; otherwise it needs the owner to scope it with a coordinator. If nothing is left to list, the block reads `Next up: none`, and the last line reads `Reply "merge".`

At the pass limit, stop and send the same report, with these lines in place of its first two:

```text
PR #<N> isn't approved after <3> passes.
Commit: <owner>/<repo>#<N> at <full commit id>, <routine | standard> tier   (one line per pull request in the change)
Your calls: 1. Accept it as is, move the open findings to a follow-up issue, or change the criteria? Recommended: <option>, because <reason>.
```

Each `Commit:` line names the pull request's head, which is the commit the owner would accept, and the issue's current tier. Number any other open calls after that one, and keep what's decided under Settled. Post the whole report on the pull request before you send it, and send the owner its link: if the owner accepts, the merge script cites that comment as the decision and checks that it names the exact commit at the current tier (`after-merge.md`). Either way, the owner decides any follow-ups at merge time.
