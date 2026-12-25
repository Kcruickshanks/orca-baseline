# orca-baseline

The owner's shared setup for working with coding agents in Orca. Install it once per machine; every project uses it.

- `skills/` holds the role skills (`coordinator`, `implementer` and `reviewer`) and `handoff`, which any session runs when it ends or changes goal. One copy serves every agent tool you use, in every project.
- `talking-to-the-owner.md` holds the rules for every message an agent sends you, opening with a check the agent runs silently before it sends one. The installer loads it into each agent tool's global instructions, so every session follows it, in every project and outside any repo.
- `keep-it-off-github.md` holds the rule that keeps full paths from your computer, keys and tokens out of everything that reaches GitHub. The installer loads it the same way, and installs the check that enforces it (below).
- `scripts/` installs the skills, starts new projects, and holds that check, `guard.py`.
- New projects start from the separate private `project-template` repo, a GitHub template. The skills update every project as soon as you pull; the template is copied once, when a project starts.

## Set up a machine

You need Git, [uv](https://docs.astral.sh/uv/), the GitHub CLI signed in to your account (to clone this private repo), and the agent tools you use. From this repo's root:

```sh
uv run scripts/install_skills.py
```

The installer links each skill into `~/.agents/skills`, the shared folder that Codex, GitHub Copilot, OpenCode and Goose read directly. Tools that read only their own folder also get a link there, if they're installed: Claude Code (`~/.claude/skills`, which Orca's Claude profiles also reach), Cursor (`~/.cursor/skills`) and Antigravity (`~/.gemini/config/skills`). On Windows, Antigravity skips a skill that is a link, but follows a skills folder that is one, so the installer also makes its `~/.gemini/antigravity-cli/skills` folder a single link to this checkout's `skills` folder. Orca links that folder into each Antigravity chat it starts. On Windows the links are directory junctions, created without the Command Prompt, so they need neither admin rights nor Developer Mode. On macOS they are symlinks.

It also puts `talking-to-the-owner.md` into each installed tool's global instructions, between two marker lines, and leaves the rest of each file as it was. Claude Code's `~/.claude/CLAUDE.md` gets a line that imports the file from this checkout, and Orca's Claude profiles reach it because each profile's `CLAUDE.md` imports `~/.claude/CLAUDE.md`. Codex can't import a file, so `~/.codex/AGENTS.md` gets a copy of the text, or the same file in the folder a `CODEX_HOME` setting names. If an `AGENTS.override.md` beside it has content, Codex reads that instead, so the installer keeps the section in both. When `CODEX_HOME` names another folder, `~/.codex/AGENTS.md` gets it too, because Orca copies that file into a managed Codex account's home. The Antigravity CLI shows an `@path` line as text instead of loading the file, so its `~/.gemini/GEMINI.md` gets a copy too. Antigravity also reads `AGENTS.md` beside it and both names under `~/.gemini/config`, but Orca copies only `GEMINI.md` into the home of each Antigravity chat it starts. A tool counts as installed when its folder exists or its command is on your PATH, so a new machine gets the section, and Claude Code its skill links, before the tool's first launch. The installer writes each file to a new temporary file and swaps it in, so an interrupted run leaves the original whole; on Windows the swap also keeps the file's permissions and any other data streams.

It puts `keep-it-off-github.md` into the same files, in a block of its own, and installs the check that enforces it, which the next section describes.

The installer then checks what each tool can see: that each link resolves, that each Orca Claude profile reaches the skills and both sections, that each global file holds the current sections, that Codex lists the skills and shows the sections in its prompt, and that each hook of the check is in place and stops a made-up key. Each line reads `ok`, `FAILED` or `skipped`:

- `FAILED` means an installed tool can't see a skill, or its check couldn't run. The installer exits with an error.
- `skipped` means a tool or Orca wasn't found, so nothing about it was verified. The summary at the end lists every skipped check. If you use a skipped tool anyway, open a new session of it and confirm it lists the skills.

Start new agent sessions afterward; sessions that are already open don't pick up new skills or a changed section. On macOS, Orca's Claude profile location hasn't been confirmed yet. If that check fails or is skipped on a Mac that runs Orca, open a new Orca Claude session and confirm it lists the skills and can quote the first line of `talking-to-the-owner.md`.

Running it again changes only what's missing and removes links left by skills you renamed or deleted. Other options:

| Option | Effect |
| --- | --- |
| `--check` | Report what each agent can see, without changing anything |
| `--dry-run` | Show the plan without changing anything |
| `--force` | Replace links that point somewhere else; real folders are never replaced |
| `--uninstall` | Remove the links that point into this checkout, the sections' blocks from the global instructions, and the check's hooks and Git hooks folder |

The links and Claude's import point at this checkout, so `git pull` updates the skills and Claude's copy of the section in place. Run the installer again after pulling a new or renamed skill or a change to `talking-to-the-owner.md` or `keep-it-off-github.md`, whose Codex and Antigravity copies only the installer refreshes, and after installing another agent tool. `--check` reports a copy that has fallen behind. To move this checkout, run `--uninstall`, move it, then install again.

Keep this checkout on `main` and run the installer only from here. Links into a git worktree, such as an Orca workspace, break once the worktree is removed, so run from one, the installer refuses to change links and exits with an error that names this checkout. `--dry-run` and `--check` still run there, with a warning that they compare against the worktree. `--uninstall` also still runs there, removing only links into that worktree, which cleans up links an older installer made from one.

The workflow also relies on these Orca settings. Orca keeps settings per machine, so set them on each one:

- **Workspace cleanup**: turn on Delete merged workspaces, Delete finished automation workspaces and Delete released orchestration worker workspaces. Turn on Delete unchanged workspaces, after 1 day.
- **Keep computer awake while agents run**: on.
- **Agent permissions** (Settings > Agents): Full access, so reviewer workers run commands and read files outside their workspace without asking. Orca then starts the Antigravity CLI with `--dangerously-skip-permissions`, so the backup reviewer needs no permission entries in Antigravity's own settings.
- **Notifications**: on for "agent needs input" and "task complete".
- **Built-in browser**: sign in to GitHub in Orca's browser, so it can show a private repo's pull requests. The implementer opens an approved change's diffs there for you.
- **Base branch**: each repo's is `origin/main`, so new workspaces start from `main` on GitHub. Run `orca repo set-base-ref --repo name:<repo> --ref origin/main` once per repo on each machine, for this repo, `project-template` and each project. `new_project.py` sets it for a new project on the machine that creates it, so a new project needs this step only on your other machines.

After each Orca update, run `orca skills update --all`, so Orca's own `orchestration` and `orca-cli` guides match its CLI.

## Keep paths and keys off GitHub

GitHub keeps what reaches it, often in public, so `keep-it-off-github.md` tells every agent never to put a full path from your computer, a key, a token, a password or a session ID into a commit, an issue, a pull request, a comment, a review, a release or a gist. A rule only asks, so `scripts/guard.py` checks, like a bouncer at each door to GitHub. It looks for your home folder in each way tools write it (`C:\Users\<you>` with either slash or with doubled backslashes as in JSON, Git Bash's `/c/Users/<you>`, macOS's `/Users/<you>`), the common key and token formats (OpenAI, Anthropic, Google, GitHub, Slack, AWS, private keys, JSON web tokens, bearer tokens, Salesforce session IDs), and the exact value of each environment variable whose name sounds secret, such as `GEMINI_API_KEY`. When it stops something, it names what it found and where, such as "a GitHub token, in the --body-file file, body.md, line 3", but never the text itself. Write the home folder as `~`, take out the key and name the variable that holds it, and try again.

The installer runs the check from four places:

- **Each agent's pre-tool hook**, which reads each shell command before it runs. It stops a `gh` command that posts (an issue, a pull request, a comment, a review, a release, a gist, a label, a project item, a workflow run, or any `gh api` call), reading each file the command sends, such as a `--body-file`, and a `git commit`, `git tag` or `git notes` message. It reads what the shell would send, so `$HOME` and a bare `~` count as your home folder, but text in single quotes counts as written. Where it can't see what a post would hold, it stops the post rather than guess: a file it can't read whole, such as one over 5 MB, what another program prints, as in `--body "$(python make_body.py)"`, and a variable nothing in the command sets, as a loop's would be. Write such text to a file in a command of its own, then post the file. It also stops `git push --no-verify` and any push that changes Git's hooks path, and a call to any tool whose name holds "github", such as an MCP server's. Claude Code's goes in `~/.claude/settings.json` and in each Orca Claude profile's `settings.json`. Codex's goes in `~/.codex/hooks.json`, or the one in the folder `CODEX_HOME` names, and the Antigravity CLI's in `~/.gemini/config/hooks.json`. Each sits beside Orca's own hooks and leaves them as they are.
- **Git's pre-push hook**, which checks every commit a push would send, merges included, its message, each line it adds and each file's name, and each tag's message. The installer writes a folder of Git hooks, `~/.config/orca-baseline/git-hooks`, and makes it Git's global `core.hooksPath`, so a push from any repository on the machine is checked, including one you type yourself. Git then reads no repository's own `.git/hooks`, so each other hook in the folder only runs the repository's own hook of that name, and the pre-push hook runs the repository's own pre-push hook after its check. A push of commits the remote already has checks nothing again. A remote with a push address of its own, set with `git remote set-url --push`, gets every commit checked, since what it fetched says nothing about where it pushes.
- **The scripts that post themselves**: the start command, the merge script, the reviewer's delivery script and `scripts/new_project.py` post through `gh` themselves, where no hook sees it, so each runs the same check on what it posts and refuses flagged text.

Codex runs a new hook only once you trust it, and keeps that trust in `config.toml`. The installer trusts the check's hook for you, the same way Codex does when you approve it, so Codex doesn't ask. Install and check the same way on Windows and macOS, from this checkout:

```sh
uv run scripts/install_skills.py
uv run scripts/install_skills.py --check
```

Then start new agent sessions. `--check` confirms each hook is in place, runs each with a made-up key to see it stopped and with `~` to see it let through, and, in a throwaway repository, pushes a commit with a made-up key to see it refused and a clean one to see it go through and run the repository's own pre-push hook. The hooks run the check from this checkout with the `uv` the installer ran under, so after moving either, run the installer again. Until then, Git's pre-push hook refuses each push and names the fix. While the check itself is missing, each agent's shell commands are stopped too, with uv's error naming the file. The same happens if this checkout is switched to a commit without `scripts/guard.py`, so before checking out such a commit here, run `--uninstall`.

The check costs a little time: each agent shell command that names `gh` or `git` waits about 0.4 seconds for it, and on Windows each commit or checkout runs a few small hooks, about half a second in all. What it can't cover:

- **A repository that sets its own `core.hooksPath`**, as Husky does, overrides the global one, so Git doesn't run the check there. An agent's `git push` there is still checked by the agent's hook, which reads the commits the push would send before it runs. So that nothing changes them first, it stops a push that shares its command with anything that could, such as `git commit && git push`, and asks for the push in a command of its own. A push you type yourself there isn't checked. `git config --show-origin core.hooksPath`, run in a clone, shows whether it sets its own.
- **A Git global `core.hooksPath` already set** to another folder. The installer reports a conflict and leaves it, so pushes on that machine don't get the check until you merge the two folders by hand.
- **Five kinds of Git hook aren't passed on** to a repository's own: `reference-transaction` and `post-index-change`, which Git runs so often that a hook for each would slow Git on Windows (measured on Windows 10: a commit from 0.56 to 1.24 seconds, a rebase of ten commits from 0.8 to 4.1 seconds), `push-to-checkout` and `proc-receive`, which run only in a repository that receives pushes and whose mere presence changes what Git does, and `fsmonitor-watchman`, which Git runs only from `core.fsmonitor`. A repository that has one of the first four gets a warning from its pre-commit and pre-push hooks. One that needs such a hook can keep all of its own by setting `git config core.hooksPath .git/hooks`, as a repository with its own hooks path does, above.
- **Other ways to post.** The hook reads `gh` and `git` commands wherever a command runs them: inside a `$(...)` substitution, a heredoc or here-string, a PowerShell group or assignment, an `if`, a loop, `eval`, `Invoke-Expression`, or another shell given the command. It follows what `cat`, `echo`, `printf`, `tee`, `Set-Content`, heredocs and PowerShell strings feed them, the files written earlier in the same command, and the variables set there. It stops what it can't follow: `gh` run through another program, such as `xargs` or `Start-Process`, and a `gh` alias or extension. It can't see a `curl` call to GitHub's API, a script that posts on its own, or text typed into a shell that's already running. It guards against mistakes, not an agent set on getting around it.
- **macOS hasn't had a live check yet.** The tests run on macOS in CI. On a Mac, after installing, have a Claude Code and a Codex session in a private repo each try a comment that names `/Users/<you>`, which should be stopped, and the same comment with `~`, which should post.

## Set up the backup reviewer

This repo's Roles section names the Antigravity CLI, on Gemini 4 Neon, as the backup reviewer, which takes over a review when the reviewer runs out of usage. It runs on your pay-as-you-go Gemini API key, so each backup review is billed to it: about $2 for a re-review at xhigh effort. Keep the key out of every repo. On each machine:

1. Install the CLI. On Windows, run `winget install Google.AntigravityCLI`. On macOS, run `curl -fsSL https://antigravity.google/cli/install.sh | bash`, which puts `agy` in `~/.local/bin`. `agy --version` then prints its version.
2. Give the CLI the key. Set the `GEMINI_API_KEY` environment variable to it: on Windows under Environment Variables in System Properties, and on macOS with an `export` line in your shell profile, such as `~/.zshrc`. Then set `"modelProvider": "gemini"` in `~/.gemini/antigravity-cli/settings.json`; without that line the CLI ignores the key and asks you to sign in.
3. Give Orca the key: paste it for Antigravity in Orca's Settings > AI Provider Accounts. Orca can also read `GEMINI_API_KEY`, but only after a restart, and on macOS it may not read your shell profile at all. `orca agent models --agent antigravity` then lists `gemini-4-neon`.
4. Run `uv run scripts/install_skills.py` from this checkout, so Antigravity gets the skills, both sections and the check's hook.

Orca's `worker-start` takes only low, medium or high as a separate effort for Antigravity, so the Roles section gives the backup's xhigh effort in its model name, `gemini-4-neon-xhigh`, the way `agy models` lists it, and the implementer passes no `--effort`.

## Start a new project

From this repo's root:

```sh
uv run scripts/new_project.py my-project --parent ~/Code
```

Create projects with this command, not GitHub's "Use this template" button on `project-template`. The button only copies files: it can't apply the settings, register the project in Orca or check the skills. You can also ask an agent to create a new project called my-project, and it runs this command.

The command:

1. Checks the template and the destination, and confirms the role skills are installed on this machine. If they aren't, it installs them with `install_skills.py`, skipping that script's slow Codex check. If the installer refuses (it won't change links from a git worktree) or reports a conflict, the run stops with the installer's message before creating anything.
2. Creates the local folder, then the private repo `<your account>/my-project` from `project-template` with the standard settings (squash merges only, branches deleted after merge), and clones it into `~/Code/my-project`.
3. Registers the clone in Orca with `origin/main` as its base branch, using `orca repo add` and `orca repo set-base-ref`. If Orca isn't available or either command fails, the project is still created: the run warns and prints both commands to run later.

A bad name or path stops it before anything changes on GitHub. If a later GitHub step fails, it removes the empty folder and prints the commands to finish by hand. Add `--dry-run` to run the read-only checks and see the plan, including any skill links it would add and the Orca commands, without creating, installing or registering anything. `--description`, `--public` and `--template` are also available.

On a branch, fill in `# Project specifics`, list the project's high-risk paths under Roles in `AGENTS.md`, and complete the README. Check the model and effort defaults in Roles, then open a pull request. To change what new projects start with, edit `project-template` itself.

## How the pieces fit

- Each project's `AGENTS.md` holds its specifics: setup and verification commands, data rules, design docs and the decision log. Codex reads it directly. Claude Code reads it through `CLAUDE.md`, which contains `@AGENTS.md`.
- The role skills hold the workflow: scoping a task into an issue, implementing it on a branch, and reviewing it independently. They read the project's `AGENTS.md` for specifics, so one copy serves every project.
- `talking-to-the-owner.md` holds how agents write to you, and each tool's global instructions load it, so a project's `AGENTS.md` doesn't carry a copy. Each skill that writes to you points to its check, and the skills' fixed-format reports keep their lines, so you can still scan them.
- Each role's session starts in Orca, on the model and effort the Roles section lists. For the implementer and the reviewer, the issue's risk tier selects them. The coordinator marks contained work that tests can check as routine and everything else as standard. Both tiers use the same reviewer in this repo. The owner approves an issue with one reply: "approve" files it and the coordinator starts the implementer in a fresh workspace, and "approve, hold" files it without starting it, until the owner says "start #<n>" in any session. `handoff` starts later sessions the same way, unless the owner says hold. Every start of a session for an issue goes through one command, which records it on the issue and never launches the same start twice (below). The implementer shows each stage on Orca's board (in progress, in review, completed) and marks the workspace unread when it needs the owner.
- The implementer starts the review itself once the project's required checks pass on the change, without waiting for the owner, as an Orca worker in a workspace of its own, and works through up to three passes. If the reviewer runs out of usage and the Roles section names a backup reviewer, the implementer moves the review to it and tells you in one line; otherwise the review pauses until the usage resets. The owner then reviews a change that has passed review, along with any judgment calls still open, and decides the merge, unless they already decided it in writing, such as on the issue. When the owner says merge, the implementer merges with the merge script (below), updates the permanent checkout (the project's original clone) and marks its workspace done, and Orca's "Delete merged workspaces" cleanup rule then removes the workspace. Disagreements, challenges to the criteria, and changes still open after three passes come to the owner sooner.
- A project can let small cosmetic changes take the quick lane, by listing the files they may touch on a `Quick paths:` line in its `AGENTS.md`. An implementer makes such a change on a `quick/` branch, and once its checks pass, shows you a before-and-after of the exact commit, with no issue and no reviewer. Your "merge" merges that commit, and "full" sends the change through the normal review instead. The implementer may take the lane on its own when a request looks cosmetic, and says why. This repo lists no quick paths, because every change here reaches every project.
- Real findings outside a change's scope become issues, not pull request comments. The implementer files them when it reports and labels the small, low-risk ones `agent-ready`, and each merge starts the oldest open `agent-ready` issue in its repo in a fresh implementer workspace. The report before the merge names that issue, so the owner can hold it, and it starts only while it's still the oldest. A merge the owner decided ahead of time starts nothing more unless they named it, because they haven't seen that report. When none is open, the report ranks up to three open issues instead, and the owner's merge reply picks one: "merge, go" starts the top pick, "merge, start #<n>" another, or "merge, start #18 item 4" for an unfiled item of a tracking issue, and "merge" nothing more. To see them across every repo, search `is:open is:issue label:agent-ready user:<your account>` on github.com/issues, or run `gh search issues --label agent-ready --owner <your account> --state open`.
- GitHub issues and pull requests carry each task between sessions, so every session can start fresh.
- Each session has one goal. The Sessions rule in each project's `AGENTS.md`, which comes with `project-template`, has agents tell the owner when a request starts a new goal and offer to run `handoff` first. After a merge they offer no handoff and rank nothing again, because the pull request holds the record and the report before the merge named what comes next. The owner decides. `handoff` saves the session's state where the next session will look, writes the prompt that starts it, and starts it unless the owner says hold.

## What stops a bad merge

When you say merge, the implementer runs `skills/implementer/scripts/merge.py` for each pull request in the change, rather than merging by hand. It's like a checklist at the door: it lets through only the commit that was reviewed or that you accepted, and only once its checks passed. Three things stand between a pull request and `main`.

**What GitHub enforces.** On a private repo without GitHub Pro, nothing beyond `--match-head-commit` on the merge command itself, which makes GitHub refuse the merge if anyone pushed after the script checked the head. GitHub's branch rules, which could require a check or block a direct push to `main`, need GitHub Pro on a private repo. They're free on a public repo such as this one, but none are set while #10 stays parked.

**What the merge script checks.** It counts only reviews and comments by the account `gh` is logged in as, and it refuses unless all of these hold:

- The pull request is open. If it's already merged, the script reports the merge instead, so running it again after an interruption is safe.
- The latest verdict's `Reviewed:` line names the pull request's head, and the review is pinned to that commit.
- The verdict's `Request:` line links the review request it answers, and that request names the same issue (or says "No issue."), the same commit for this pull request and the same tier as the verdict's `Tier:` line. That tier is the one its reviewer was launched for, so a raise during the review shows.
- The verdict is APPROVE at a tier no lower than the issue's current one, its latest `Tier:` line. The script reads it as GitHub renders the issue, so a line GitHub shows in a code block or a quote doesn't count, and neither does a copy of a verdict or review request. Otherwise, you accepted that exact commit at the current tier, answering a pass-limit report on one of the change's pull requests. That report must be newer than the tier's last change and than any edit to the issue or its comments, since an edit may have changed a `Tier:` line. The script then records your acceptance on the pull request, with the ID of every finding still open, or a link to the verdict's whole list if it can't be sure it read every one.
- The project's required checks succeeded on the head, in the latest pull-request run of each workflow and in that run's latest attempt, so a later cancelled or failed run outweighs an earlier green one. It reads them from the base branch's `AGENTS.md`, so a pull request can't change its own requirement.

It exits 0 once it merged, 1 when it refuses, with the reason and the next step, and 3 when it can't tell what happened. `--dry-run` runs every check and changes nothing. `--checks-only` checks only the head's required checks, which the implementer also runs before each review pass, so a reviewer never reads a commit whose checks fail. Before each pass, `review_spec.py` also checks the posted review request with the merge script's own code, so one the merge would refuse, such as a request whose Contract field links two issues, is caught before it costs a review.

A quick change has no issue and no verdict, so `--quick --shown <commit>` replaces the review checks with these, and refuses unless all of them hold:

- The head is the commit the implementer showed you.
- The pull request has the `quick` label and closes no issue, either through GitHub's links or through a closing keyword, such as "Fixes #5", in its title or a commit message, which a squash merge puts on `main`.
- Every file it adds, changes or deletes, and both sides of every rename, matches a pattern on the base branch's `Quick paths:` line. A file named `AGENTS.md` in any folder, or anything under `.github/`, never counts, whatever the patterns say.
- A required check is named, and it succeeded on the head.

The paths alone can't prove a change is cosmetic: a stylesheet can hide a warning. So the implementer's judgment that the change does nothing beyond what you see, and your look at the commit, are the other two checks.

**What is only an instruction.** The skills tell the implementer to merge only when you say so, in a reply or in writing ahead of time, and only through the script, to raise a tier when a change touches a high-risk area, and to put the tier it launched the reviewer on into the review request. They also tell it to take the quick lane only for a change with no effect beyond what you see, and never for a file on the Roles section's high-risk paths, which the script can't read. They tell the reviewer to copy the request's link and tier into its verdict. Nothing but the agents following their skills enforces these.

Every agent acts through your GitHub login, so the script can tell your account from other accounts, but not you from an agent, and an agent could still merge another way. The script guards against mistakes, not a misbehaving agent.

Each project names its required checks on one line of its `AGENTS.md`: `Required checks:` and then the check names, each in backticks and separated by commas, such as ``Required checks: `ci-result` ``. The names are the job names GitHub shows for the project's pull-request workflows. `Required checks: none` marks a project with no CI yet, and passes with a warning. A project with no such line needs every check on the head to have passed or been skipped and every workflow run on it to have finished, and the script refuses a head with no checks at all; you can still merge one like that yourself. A line the script can't read stops it, rather than counting as no checks.

The quick paths go on one line too: `Quick paths:` and then glob patterns, each in backticks and separated by commas, such as ``Quick paths: `src/styles/**`, `public/images/**` ``, or `none`, which leaves the lane off, as does no line. A pattern matches a file's whole path from the repo root: `*` and `?` match within one folder or file name, and `**`, as a whole folder name, matches any number of folders. Other glob syntax, such as `[`, `{` or a leading `/`, makes the line unreadable, and the script refuses a quick merge until it's fixed.

## How a start is recorded

Every start of a new session for an issue goes through `skills/handoff/scripts/start.py`, whoever asks for it: the coordinator's "approve", a merge reply, an `agent-ready` claim, or your "start #<n>" in any session. It works like a sign-in sheet at a door: the name goes on the sheet before anyone walks in, and whoever arrives next reads the sheet first. In order:

1. It reads the pick's issue, or the tracking issue for an unfiled item. If a `Started` comment is there for the same pick and role, it reports that start and stops.
2. For an `agent-ready` claim with no start recorded, it checks that the issue is still the oldest open one with that label, and stops if it isn't or if GitHub can't say.
3. It posts a `Starting` comment with the prompt and a hidden line that records the agent, model, effort, workspace, branch, machine, folder, and where the start came from: the merged pull request, or the workspace that ran it.
4. It reads the comments again. If an earlier start of the same pick and role is there, it deletes its own comment and stops, so the earliest record wins. That relies on GitHub giving each comment its time, and on two machines not starting the same pick at the same moment, which the owner ruled out as unrealistic.
5. For an `agent-ready` claim, it removes the label, which can succeed only once.
6. It launches the agent in a fresh workspace, saves Orca's operation ID in the `Starting` comment, and posts `Started` once Orca reports the prompt was delivered.

A `Starting` or `Started` comment marks the pick as started, so the next ranking leaves it out and lists it under Notes. A `Start failed` comment, which replaces `Starting` when Orca refused the launch and created nothing, doesn't. Only comments by the account `gh` is logged in as count, and the prose `Starting` and `Started` comments of starts made before the command count too.

The comments write your home folder as `~`, in every folder they name and in the prompt, so they never show a full path from your computer. The agent gets the prompt the same way, as `~\Documents\...` rather than the full path, and the command notes when it made that change.

The command's last lines give its result: `started:` or `already started:` (exit 0), `not started:` (exit 1, nothing launched), `unknown:` (exit 3), or `start failed:` (exit 4, nothing created). A rerun of the same start, after any interruption, finishes it or stops for you, and never launches a second session.

## Recover from an unknown start

An `unknown:` result means the command couldn't tell whether the session started. It never launches another session to find out, so it stops in one of two ways, which its `next:` line names.

**"Run this same command again on this machine."** Orca's reply was lost, but its operation ID is saved in the `Starting` comment. The agent runs the same command again on the same machine, and it re-issues the launch from the same folder with Orca's `--retry-launch`, which replays the earlier result instead of launching again. It then posts `Started` if the prompt was delivered. Orca keeps that replay only on the machine that made the launch, and only for a while.

**"Ask the owner."** You step in. This happens when the start was made on another machine or from a folder that's gone, when its comment holds no operation ID, when Orca created the workspace but reports the prompt as not delivered, or when a replay failed. A comment with no ID comes from a reply lost on a host that can't replay, a run that stopped between the launch and saving the ID, or a start made before the command.

To settle it, open the workspace the `Starting` comment names in Orca, and read the agent without typing into it:

- If the agent is running and has its prompt, the session started. Post `Started <role> for #<n> in <workspace> on <branch>.` under the `Starting` comment, so a rerun reports the start instead of stopping again.
- If the agent is running without its prompt, paste the prompt from the `Starting` comment into it yourself, then post the same `Started` line.
- If there's no workspace or no agent, nothing started. Delete the `Starting` comment so the pick can start again, put back the `agent-ready` label if the comment says it was claimed, and start it again.

A continuation, which launches an agent in an existing workspace, keeps its record in that workspace's Git folder, under `orca-start/`, rather than on GitHub. Check the workspace the same way, then delete the receipt there if nothing started.

A `Start failed` comment after a claim leaves the `agent-ready` label off, so the issue can't start twice. Put the label back to let the next merge start it.

## Start one issue after another merges

When you approve two issues in a row, a chat has to be there when the first merges, to start the second. If that chat is gone, the second waits for you. `skills/handoff/scripts/start_after_merge.py` closes that one gap. It's an alarm clock set for one appointment: it waits for the issue you name to merge, starts the one other issue you name, and is then over. Nothing uses it unless you or an agent you tell arms it.

Say #11 is in progress and you've approved #12 to follow it. Run these from any folder on the computer that runs Orca, with `<skill>` as this checkout's `skills/handoff/scripts`:

```sh
gh label create start-after-merge --force --repo <owner>/<repo> --description "May start once, after the issue its armed plan names merges"
gh issue edit 12 --repo <owner>/<repo> --add-label start-after-merge
uv run <skill>/start_after_merge.py arm --repo <owner>/<repo> --after 11 --start 12 --hours 24 --topic <topic> \
  --agent <agent id> --model <model> --effort <effort> --prompt-file <prompt-file>
uv run <skill>/start_after_merge.py watch --repo <owner>/<repo> --start 12 --detach
```

Add `--dry-run` to `arm` first to see what it would do. `status` shows the plan, its last check and whether a watcher runs, and `cancel --repo <owner>/<repo> --start 12` ends it; so does taking the label off. After a restart, run the same `watch` line again: the plan is saved on the computer, so no chat needs to remember it. `--help` gives the rest, including `check`, a single check for a scheduler of your own.

It starts #12 only when GitHub shows that a pull request merged to `main` closed #11 and that the project's required checks passed on the merge commit, and while #12 is open with its label. #11 closed by hand, a failed or cancelled check, or a missing label stops it with the reason. The start itself goes through the start command above, so a rerun never launches #12 twice. Arming comments on #11, which tells its implementer to leave #12 alone.

Its limits:

- The computer must be on, awake and signed in, with Orca running. Nothing can start #12 from a computer that's off.
- It tells nobody when it stops early. `status` and the plan's `watch.log` say why.
- The required checks must also run on pushes to `main`. If a later merge cancels #11's run there, rerun that run, then run `watch` again.
- The launch settings are the ones you armed. If #12's tier changes, cancel and arm again.

## Change a skill

Edit `skills/<name>/SKILL.md`, commit, push, and pull on your other machines. A skill can carry scripts in its own folder, as the reviewer's, the implementer's and `handoff`'s `scripts/` do; they follow the same rules as `scripts/`, and their tests in `tests/` run with `uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v`, which also runs the skill checks. Keep skills project-neutral. This setup is for Orca, so skills may assume Orca and use its CLI. They never name an agent tool or model, because which tool plays each role, on which model, belongs in each project's Roles section. Project commands belong in each project's `AGENTS.md`.

Start each description with what the skill does and when to use it, because Codex shows only about the first 100 characters. Never put ` #` in a description: YAML reads it as the start of a comment and drops the rest.

GitHub runs the same tests and checks on every pull request, and AGENTS.md lists which job runs when. If a pull request's `ci-result` check fails, `gh pr checks <N>` shows which job failed, with a link to it. The number after `/runs/` in that link is the run id, and `gh run view <run id> --log-failed` prints the output of each failed step.

## Add an agent tool

1. Install the tool.
2. Ask Orca where it reads skills: `orca skills install --skill orchestration --agent <name> --dry-run --json`. If it reports `~/.agents/skills`, the tool already sees the skills. Otherwise add its folder to `SPOKES` in `scripts/install_skills.py`.
3. If the tool has a global instructions file, add it to `instruction_tools()` in `scripts/install_skills.py`: its folder, its command, the file, and `import` if it loads a file named on an `@path` line, as Claude Code does, or `copy` otherwise, as for Codex and the Antigravity CLI. Test that by putting an `@path` line in the file and asking a fresh session to quote what it loaded. The installer, `--check` and `--uninstall` then cover it, so the tool's sessions load `talking-to-the-owner.md`.
4. If the tool has a pre-tool hook, add its hooks file to `hook_files()` in `scripts/install_skills.py`, with how it runs a hook, so `scripts/guard.py` checks its shell commands before they post. A tool with none can still post a full path, so name that gap under "Keep paths and keys off GitHub" above.
5. Run `uv run scripts/install_skills.py` on each machine.
6. If the tool doesn't read `AGENTS.md`, add a one-line file that imports it to each project that uses the tool and to `project-template`, the way `CLAUDE.md` contains `@AGENTS.md`. The Antigravity CLI reads `AGENTS.md` itself, so projects need no `GEMINI.md`.
7. To give the tool a role, name it in the project's Roles section, with the model and reasoning effort it should run on for each tier. Whoever starts that role passes them, so the tool doesn't fall back on whatever model it last used. The skills never name a tool or a model, so they stay as they are.
