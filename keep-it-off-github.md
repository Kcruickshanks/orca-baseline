# Keep it off GitHub

GitHub keeps what reaches it, often in public. Never put a full path from this computer, a key, a token, a password or a session ID into anything that reaches GitHub: a commit or its message, an issue, a pull request, a comment, a review, a release or a gist.

- Write the home folder as `~`, as in `~/.codex/hooks.json`, and a path inside a repo relative to the repo's root.
- Name the variable or file that holds a secret, such as `GEMINI_API_KEY`, instead of its value.
- A test that needs a key builds a made-up one at run time, so the literal never sits in a file.

A check stops a post or a push that breaks this rule and names what it found. Fix the text and try again. Never get around the check, as with `git push --no-verify`, another hooks folder, or a script that posts what it stopped.
