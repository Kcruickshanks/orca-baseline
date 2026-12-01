# Engineering instructions

- Start with the README for setup and verification. The owner's current task defines the approved scope.
- Keep one writer per task and use a short-lived branch from `main`. Prefer CLI tools, including Git and `gh`.
- Treat Windows and macOS as supported development hosts. Prefer repo-relative paths and cross-platform tooling. When a change needs different commands or prerequisites on each host, update both README entries in the same change.
- Validate on the host you have and name it in the handoff. For changes to setup, dependencies, paths or subprocesses, run the affected check on both hosts when available. If one is unavailable, give the exact check still needed there.
- Keep credentials and downloaded binaries out of Git. Use synthetic data in tests.
- Update a maintained document only when its reader needs different information. Ask the owner before adding Markdown files and explain why an existing file cannot serve the purpose. Put progress updates in the current chat, issue or pull request.

# Project specifics

The role skills read this section. Fill it in when the project starts.

- **Setup:** <!-- README section for each host -->
- **Verification:** <!-- exact commands that prove a change works -->
- **Design context:** <!-- spec or architecture documents -->
- **Decision log:** <!-- where architectural decisions are recorded -->

# Roles

Each session plays one role for one task. The role skills (`coordinator`, `implementer`, `reviewer`) come from the owner's `orca-baseline` repo, installed once per machine for Claude Code and Codex. They read this file for project specifics.

Add the model and reasoning effort each role runs on, for example "Codex (`<model>`, xhigh effort)". Whoever starts a session passes them, so the session doesn't inherit whatever model an earlier chat used. An issue can set a different model or effort for a role in its task: each value the issue sets takes precedence, and this section supplies any value it leaves out.

- **Owner / Coordinator**: the human. Sets scope, picks the next task, approves new documents and decides merges. Agents do not self-assign work. Shapes each task into a GitHub issue with a Claude session running `coordinator`.
- **Implementer**: Claude Code running `implementer`. Works one issue on a short-lived branch from `main`. One writer per task.
- **Reviewer**: Codex running `reviewer` in a fresh session with the base and candidate revisions. Reviews the exact diff against the issue and runs the verification on the candidate. It does not help design the change it reviews.
