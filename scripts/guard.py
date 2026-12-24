# /// script
# requires-python = ">=3.12"
# ///
"""Keep full paths, keys and tokens from this computer off GitHub.

    uv run guard.py check [--text <text>] [<file> ...]
    uv run guard.py hook --agent <claude | codex | antigravity>
    uv run guard.py pre-push [<remote> <url>]

It finds, in a text: the home folder in full, in each way tools write it (C:\\Users\\<you> with either slash or
with doubled backslashes as in JSON, Git Bash's /c/Users/<you>, macOS's /Users/<you>), the common key and token
formats (OpenAI, Anthropic, Google, GitHub, Slack, AWS, private keys, JSON web tokens, bearer tokens, Salesforce
session IDs), and the exact value of each secret-looking environment variable, such as GEMINI_API_KEY. It names
what it found and where, and never prints the secret itself.

`check` reports what a text or files hold, and exits 1 if it found anything. The skills' scripts and
new_project.py import `findings` and `scrub` from this file and run the same check before they post.

`hook` is an agent's pre-tool hook. It reads the tool call as JSON on stdin and stops it when a shell command
would send flagged text to GitHub: a gh command that posts (an issue, a pull request, a comment, a review, a
release, a gist, a label, a project item, a workflow run, or any gh api call), a git commit, tag or notes message,
or any call to a tool whose name holds "github", such as an MCP server's. It reads each file the command sends,
such as a --body-file. For `git push` it stops --no-verify and any change to Git's hooks path, and checks the
commits the push would send, unless the push runs the Git hook below. Claude Code and Codex are stopped with exit
code 2 and the reason on stderr; the Antigravity CLI with {"decision": "deny"} on stdout.

`pre-push` is Git's pre-push hook: it checks each commit a push would send, its message, the lines it adds, the
name of each file it adds or changes and the text of each one Git counts as binary, such as a UTF-16 file, and each
annotated tag's message, and exits 1 to refuse the push.

It reads what the shell would send: each variable it writes out, including $HOME, a bare ~, what cat, echo, printf,
heredocs and PowerShell strings feed a command, the files written earlier in the same command, and each command
inside a $(...) substitution or a PowerShell assignment. Text in single quotes counts as written. What it can't see:
what any other program run inside the command prints, and anything a script sends to GitHub itself, which is why
the skills' scripts and new_project.py run this check too.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

WINDOWS = sys.platform == "win32"
RULE = "keep-it-off-github.md"
MAX_FILE_BYTES = 5_000_000
TIMEOUT = 60
GH_OR_GIT = re.compile(r"(?<![\w.-])(?:gh|git)(?:\.exe)?(?![\w.-])", re.IGNORECASE)


# --- what counts --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Finding:
    what: str  # such as "the home folder in full" or "an OpenAI key"; never the text itself
    where: str = ""  # such as "the --body text" or "commit 1a2b3c4, notes.md"
    line: int | None = None

    def __str__(self) -> str:
        place = ", ".join(p for p in (self.where, f"line {self.line}" if self.line else "") if p)
        return f"{self.what}, in {place}" if place else self.what


def home_forms(home: str) -> list[str]:
    """Every way the home folder is commonly written, longest first. A home at a drive's or the disk's root has none.

    It reads a home written either way, so a test can pass a Windows home on any machine.
    """
    h = home.rstrip("\\/")
    if not re.search(r"[\\/][^\\/]", h):
        return []
    forward = h.replace("\\", "/")
    forms = {h, forward, h.replace("/", "\\"), forward.replace("/", "\\\\")}
    drive = re.fullmatch(r"([A-Za-z]):/(.+)", forward)
    if drive:
        rest = drive.group(2)
        forms |= {f"/{drive.group(1).lower()}/{rest}", f"/{rest}", "\\" + rest.replace("/", "\\")}
    return sorted(forms, key=len, reverse=True)


def scrub(text: str, home: str | None = None) -> str:
    """Text with the home folder written as ~, in every form home_forms() knows, so it shows no full path."""
    for form in home_forms(home if home is not None else str(Path.home())):
        text = re.sub(re.escape(form) + r"(?![\w-])", "~", text, flags=re.IGNORECASE)
    return text


# Each key or token format, as (what, pattern). The left boundary keeps a match from starting inside a longer word,
# but not after a dash, as in a file named notes-<token>.md.
B = r"(?<![A-Za-z0-9_])"
KEYS: list[tuple[str, re.Pattern]] = [(what, re.compile(pattern)) for what, pattern in [
    ("an Anthropic key", B + r"sk-ant-[A-Za-z0-9_-]{20,}"),
    ("an OpenAI key", B + r"sk-(?!ant-)(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}"),
    ("a Google API key", B + r"AIza[0-9A-Za-z_-]{35}"),
    ("a Google OAuth token", B + r"ya29\.[0-9A-Za-z_-]{20,}"),
    ("a Google OAuth client secret", B + r"GOCSPX-[0-9A-Za-z_-]{20,}"),
    ("a GitHub token", B + r"gh[pousr]_[A-Za-z0-9]{36,}"),
    ("a GitHub token", B + r"github_pat_[A-Za-z0-9_]{50,}"),
    ("a Slack token", B + r"xox[abposre]-[A-Za-z0-9-]{10,}"),
    ("a Slack app token", B + r"xapp-\d-[A-Za-z0-9-]{10,}"),
    ("a Slack webhook", r"hooks\.slack\.com/services/T[A-Za-z0-9]+/B[A-Za-z0-9]+/[A-Za-z0-9]{16,}"),
    ("an AWS access key ID", r"(?<![A-Z0-9])(?:AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}(?![A-Z0-9])"),
    ("an AWS secret key", r"(?i)aws_?secret_?access_?key[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])"),
    ("a private key", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"),
    ("a JSON web token", B + r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ("a bearer token", r"(?i)\bbearer[ \t]+(?:(?=[A-Za-z0-9._~+/-]*\d)[A-Za-z0-9._~+/-]{20,}|[A-Za-z0-9_~+/]{30,})=*"),
    ("a Salesforce session ID", B + r"00D[A-Za-z0-9]{12,15}![A-Za-z0-9._-]{40,}"),
]]

# An environment variable whose value is a secret: a name with one of these words, but not one that names a place.
SECRET_NAME = re.compile(
    r"(?:^|_)(?:API_?KEY|KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|PASS|CREDENTIALS?|SESSION(?:_?ID)?|COOKIE|AUTH|PAT)"
    r"(?:_|$)", re.IGNORECASE)
PLACE_NAME = re.compile(r"_(?:PATH|FILE|DIR|HOME|URL|HOST|PORT|SOCK|ENDPOINT|NAME|USER|MODE|TYPE)$", re.IGNORECASE)


PLAIN_WORD = re.compile(r"[A-Za-z]+")


def secret_values(env: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """(name, value) of each secret-looking environment variable worth looking for: one of at least 8 characters
    that isn't a single word such as "disabled", or a path. A passphrase of several words, or a number, counts."""
    found = []
    for name, value in (os.environ if env is None else env).items():
        value = value.strip()
        if not SECRET_NAME.search(name) or PLACE_NAME.search(name) or len(value) < 8:
            continue
        if PLAIN_WORD.fullmatch(value):
            continue
        try:
            if os.path.exists(value):
                continue
        except (OSError, ValueError):
            pass
        found.append((name, value))
    return found


def spans(text: str, home: str | None = None, env: dict[str, str] | None = None) -> list[tuple[int, int, str]]:
    """(start, end, what) for each stretch of `text` that must not reach GitHub, in order, none overlapping."""
    if not text:
        return []
    forms = home_forms(home if home is not None else str(Path.home()))
    hits: list[tuple[int, int, str]] = []
    if forms:
        pattern = re.compile("(?:" + "|".join(re.escape(f) for f in forms) + r")(?![\w-])", re.IGNORECASE)
        hits += [(m.start(), m.end(), "the home folder in full") for m in pattern.finditer(text)]
    for what, regex in KEYS:
        hits += [(m.start(), m.end(), what) for m in regex.finditer(text)]
    for name, value in secret_values(env):
        start = text.find(value)
        while start != -1:
            hits.append((start, start + len(value), f"the value of {name}"))
            start = text.find(value, start + 1)
    taken: list[tuple[int, int, str]] = []
    for start, end, what in sorted(hits, key=lambda h: (h[0], -(h[1] - h[0]))):
        if any(s <= start < e for s, e, _ in taken):
            continue  # one finding for each stretch of text, such as a JWT after "Bearer"
        taken.append((start, end, what))
    return taken


def findings(text: str, where: str = "", home: str | None = None, env: dict[str, str] | None = None) -> list[Finding]:
    """What `text` holds that must not reach GitHub, each with its line. `where` names the text, such as a file; any
    part of it that must not be shown, such as a file name holding a key, is hidden."""
    found = spans(text, home, env)
    if not found:
        return []
    where = hide(where, home, env)
    return [Finding(what, where, text.count("\n", 0, start) + 1) for start, _, what in found]


def hide(text: str, home: str | None = None, env: dict[str, str] | None = None) -> str:
    """`text` with each part that must not reach GitHub, or be shown in a reason, written as [hidden]."""
    out, last = [], 0
    for start, end, _ in spans(text, home, env):
        out += [text[last:start], "[hidden]"]
        last = end
    return "".join(out) + text[last:]


def unique(found: list[Finding]) -> list[Finding]:
    return list(dict.fromkeys(found))


def report(found: list[Finding], doing: str) -> str:
    """The reason given when something is stopped. It names each finding, but never its text."""
    lines = [f"orca-baseline's check stopped {doing}, which would send to GitHub:"]
    lines += [f"- {f}" for f in found[:20]]
    if len(found) > 20:
        lines.append(f"- and {len(found) - 20} more")
    lines.append(f"Nothing was sent. Write the home folder as ~, and take out each key, token or session ID, naming the "
                 f"variable that holds it instead. Never get around this check ({RULE}).")
    return "\n".join(lines)


# --- reading a shell command ----------------------------------------------------------------------------------


# A word's template is its value as the shell sees it, letter for letter: each $ the shell leaves alone, as in single
# quotes, is LIT, and a ~ it writes out as the home folder is TILDE. expand() turns a template into what the shell
# sends, and unmark() into the text as written.
LIT, TILDE = "\x01", "\x02"


def lit(text: str) -> str:
    return text.replace("$", LIT)


def unmark(text: str) -> str:
    return text.replace(LIT, "$").replace(TILDE, "~")


@dataclass
class Word:
    value: str  # with quotes and escapes taken out; a substitution stays as written
    start: int  # its place in the command's text
    end: int
    subs: list[str] = field(default_factory=list)  # the inner text of each $(...) or backtick substitution in it
    tmpl: str = ""  # its value as a template, the same length; "" means the same as value
    quoted: bool = False  # it starts with a quote, as a PowerShell string does

    def __post_init__(self) -> None:
        self.tmpl = self.tmpl or self.value


@dataclass
class Simple:
    """One simple command: its words, its redirections, and what a heredoc or here-string feeds its stdin."""
    words: list[Word] = field(default_factory=list)
    redirects: list[tuple[str, Word]] = field(default_factory=list)
    stdin_text: list[str] = field(default_factory=list)  # templates
    piped: bool = False  # its stdin is the output of the command before it
    start: int = 0
    end: int = 0


class ParseError(ValueError):
    pass


class Lexer:
    """Enough of bash and PowerShell to find each simple command and its words, with their places in the text.

    It runs nothing: a substitution's text stays in its word, and a heredoc's body goes to its command's stdin.
    """

    def __init__(self, text: str, dialect: str, start: int = 0):
        self.t, self.i, self.ps = text, start, dialect == "powershell"
        self.dialect = dialect

    def peek(self, k: int = 0) -> str:
        j = self.i + k
        return self.t[j] if 0 <= j < len(self.t) else ""

    def parse(self, until_paren: bool = False) -> list[Simple]:
        cmds: list[Simple] = []
        cur = Simple(start=self.i)
        pending: list[tuple[Simple, str, bool]] = []  # heredocs that start after the next newline
        piped, depth = False, 0

        def finish(pipe_next: bool = False) -> None:
            nonlocal cur, piped
            cur.end = self.i
            if cur.words or cur.redirects or cur.stdin_text:
                cur.piped = piped
                cmds.append(cur)
            piped = pipe_next
            cur = Simple(start=self.i)

        separators = ";|(){}&" if self.ps else ";|&()"
        while self.i < len(self.t):
            c = self.peek()
            if c in " \t\r":
                self.i += 1
            elif c == "\n":
                finish()
                self.i += 1
                for owner, delim, strip, quoted in pending:
                    body = self.heredoc(delim, strip)
                    owner.stdin_text.append(lit(body) if quoted else body)
                pending = []
            elif c == ("`" if self.ps else "\\") and self.peek(1) == "\n":
                self.i += 2  # a line continuation
            elif c == "#":
                while self.i < len(self.t) and self.peek() != "\n":
                    self.i += 1
            elif self.ps and c == "<" and self.peek(1) == "#":
                end = self.t.find("#>", self.i + 2)
                self.i = len(self.t) if end == -1 else end + 2
            elif self.at_redirect():
                self.redirect(cur, pending)
            elif self.ps and c == "(" and cur.words:
                cur.words.append(self.word())  # a group as a word, as in gh pr create --body (Get-Content body.md)
            elif c in separators:
                two = c + self.peek(1)
                if c == ")" and until_paren and depth == 0:
                    finish()
                    return cmds
                if c == "(":
                    depth += 1
                elif c == ")":
                    depth = max(0, depth - 1)
                if two in ("&&", "||"):
                    self.i += 2
                    finish()
                elif two == "|&" and not self.ps:
                    self.i += 2
                    finish(pipe_next=True)
                elif c == "|":
                    self.i += 1
                    finish(pipe_next=True)
                elif c == "&" and self.ps and not cur.words:
                    self.i += 1  # PowerShell's call operator, as in & "C:\Program Files\GitHub CLI\gh.exe" ...
                else:
                    self.i += 1
                    finish()
            else:
                cur.words.append(self.word())
        finish()
        if until_paren:
            raise ParseError("a $( isn't closed")
        for owner, *_ in pending:
            owner.stdin_text.append("")
        return cmds

    def at_redirect(self) -> bool:
        rest = self.t[self.i:self.i + 4]
        if self.ps:
            return re.match(r"(?:\d|\*)?>", rest) is not None
        return re.match(r"\d*[<>]|&>", rest) is not None

    def redirect(self, cur: Simple, pending: list) -> None:
        m = re.compile(r"[*\d]*(?:<<<|<<-|<<|>>|>&|<&|>\||&>>|&>|>|<)").match(self.t, self.i)
        op = m.group(0).lstrip("*0123456789")
        self.i = m.end()
        if op in (">&", "<&") and re.match(r"[\d-]", self.peek()):  # 2>&1, >&2, <&-
            while self.peek().isdigit() or self.peek() == "-":
                self.i += 1
            return
        while self.peek() in (" ", "\t"):
            self.i += 1
        if not self.peek() or self.peek() in "\n;|&":
            return
        target = self.word()
        if op == "<<<":
            cur.stdin_text.append(target.tmpl)
        elif op in ("<<", "<<-"):
            quoted = any(ch in self.t[target.start:target.end] for ch in "'\"\\")
            pending.append((cur, target.value, op == "<<-", quoted))
        else:
            cur.redirects.append((op, target))

    def heredoc(self, delim: str, strip_tabs: bool) -> str:
        lines = []
        while self.i < len(self.t):
            end = self.t.find("\n", self.i)
            line = self.t[self.i:] if end == -1 else self.t[self.i:end]
            self.i = len(self.t) if end == -1 else end + 1
            if (line.lstrip("\t") if strip_tabs else line).rstrip("\r") == delim:
                break
            lines.append(line)
        return "\n".join(lines)

    def ends_word(self, c: str) -> bool:
        if c in " \t\r\n;|":
            return True
        if self.ps:
            return c in "&(){}>"
        return c in "&()<>"

    def word(self) -> Word:
        start, out, tm, subs = self.i, [], [], []
        if self.ps and self.peek() == "@" and self.peek(1) in "\"'":
            line_end = self.t.find("\n", self.i)
            if line_end != -1 and not self.t[self.i + 2:line_end].strip():
                q = self.peek(1)
                close = self.t.find("\n" + q + "@", line_end)
                if close == -1:
                    raise ParseError("a here-string isn't closed")
                self.i = close + 3
                body = self.t[line_end + 1:close].rstrip("\r")
                return Word(body, start, self.i, subs, body if q == '"' else lit(body), True)
        quoted = self.peek() in "'\""

        def add(text: str, template: str | None = None) -> None:
            out.append(text)
            tm.append(text if template is None else template)

        while self.i < len(self.t):
            c = self.peek()
            if c == "$" and self.peek(1) == "(":
                add(self.substitution(subs))
            elif self.ps and c == "(" and not out:
                add(self.substitution(subs, 1))
            elif self.ends_word(c):
                break
            elif c == "'":
                s = self.single_quoted()
                add(s, lit(s))
            elif c == '"':
                self.i += 1
                add(*self.double_quoted(subs))
            elif c == ("`" if self.ps else "\\"):
                add(self.peek(1), lit(self.peek(1)))
                self.i += 2
            elif c == "`":
                add(self.backticks(subs))
            elif c == "~" and self.tilde_expands("".join(out)):
                # bash writes out ~, at a word's start or after an assignment's =, as the home folder, and newer
                # PowerShell does the same for a program's words
                add("~", TILDE)
                self.i += 1
            else:
                add(c)
                self.i += 1
        return Word("".join(out), start, self.i, subs, "".join(tm), quoted)

    def tilde_expands(self, before: str) -> bool:
        nxt = self.peek(1)
        return (before == "" or re.fullmatch(r"[A-Za-z_]\w*=", before) is not None) and (nxt == "/" or self.ends_word(nxt)
                                                                                         or nxt == "")

    def single_quoted(self) -> str:
        out = []
        while True:
            end = self.t.find("'", self.i + 1)
            if end == -1:
                raise ParseError("a ' isn't closed")
            out.append(self.t[self.i + 1:end])
            self.i = end + 1
            if not (self.ps and self.peek() == "'"):
                return "'".join(out)

    def double_quoted(self, subs: list[str]) -> tuple[str, str]:
        """The quoted text, and its template: the shell writes out each $ in double quotes but an escaped one."""
        out, tm = [], []
        esc = "`" if self.ps else "\\"
        while self.i < len(self.t):
            c = self.peek()
            if c == '"':
                if self.ps and self.peek(1) == '"':
                    out.append('"')
                    tm.append('"')
                    self.i += 2
                    continue
                self.i += 1
                return "".join(out), "".join(tm)
            if c == esc and self.i + 1 < len(self.t):
                nxt = self.peek(1)
                s = nxt if self.ps or nxt in '\\"$`' else ("" if nxt == "\n" else c + nxt)
                out.append(s)
                tm.append(lit(s))
                self.i += 2
            elif c == "$" and self.peek(1) == "(":
                s = self.substitution(subs)
                out.append(s)
                tm.append(s)
            elif c == "`" and not self.ps:
                s = self.backticks(subs)
                out.append(s)
                tm.append(s)
            else:
                out.append(c)
                tm.append(c)
                self.i += 1
        raise ParseError('a " isn\'t closed')

    def substitution(self, subs: list[str], opener: int = 2) -> str:
        """A $(...) substitution, or with `opener` 1 a PowerShell (...) group, whose commands run first."""
        start = self.i
        inner = Lexer(self.t, self.dialect, self.i + opener)
        inner.parse(until_paren=True)
        self.i = inner.i + 1
        subs.append(self.t[start + opener:self.i - 1])
        return self.t[start:self.i]

    def backticks(self, subs: list[str]) -> str:
        end = self.t.find("`", self.i + 1)
        if end == -1:
            raise ParseError("a ` isn't closed")
        subs.append(self.t[self.i + 1:end])
        text = self.t[self.i:end + 1]
        self.i = end + 1
        return text


def commands(text: str, dialect: str) -> list[Simple]:
    return Lexer(text, dialect).parse()


# --- what a command sends -------------------------------------------------------------------------------------


@dataclass
class Sent:
    """What one command would send to GitHub."""
    texts: list[tuple[str, Word]] = field(default_factory=list)  # (what to call it, the word)
    files: list[tuple[str, str]] = field(default_factory=list)  # (what to call it, the path as written)
    stdin: bool = False  # it sends what it reads on stdin
    blocked: list[str] = field(default_factory=list)  # reasons to stop it whatever it holds
    push: list[str] | None = None  # for git push, the words after `push`
    git_dir: str | None = None  # from git -C <dir>


def program(word: Word) -> str:
    name = re.split(r"[\\/]", word.value)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


WRAPPERS = {"env", "command", "exec", "nice", "nohup", "time", "sudo", "builtin"}
SHELLS = {"bash": "bash", "sh": "bash", "zsh": "bash", "dash": "bash", "pwsh": "powershell",
          "powershell": "powershell", "cmd": "powershell"}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=", re.DOTALL)


def own_words(words: list[Word]) -> list[Word]:
    """The command's own words, after any VAR=value assignments and wrappers such as env or time."""
    i = 0
    while i < len(words):
        if ASSIGNMENT.match(words[i].value):
            i += 1
        elif program(words[i]) in WRAPPERS:
            i += 1
            while i < len(words) and words[i].value.startswith("-"):
                i += 1
        elif program(words[i]) == "timeout" and i + 1 < len(words):
            i += 2
        else:
            break
    return words[i:]


def take(words: list[Word], i: int, names: set[str]) -> tuple[Word | None, str, int]:
    """If words[i] is one of these options: (the word holding its value, the value's template, words used); else
    (None, "", 0).

    A long option takes `--name value` or `--name=value`; a short one also takes `-nvalue`.
    """
    w, tm = words[i].value, words[i].tmpl
    for name in names:
        if w == name:
            if i + 1 < len(words):
                return words[i + 1], words[i + 1].tmpl, 2
            return words[i], "", 1
        if name.startswith("--") and w.startswith(name + "="):
            return words[i], tm[len(name) + 1:], 1
        if not name.startswith("--") and w.startswith(name) and len(w) > len(name) and not w.startswith("--"):
            return words[i], tm[len(name):], 1
    return None, "", 0


OPTION = re.compile(r"--[A-Za-z][\w-]*(?==|\Z)|-[A-Za-z]")


def option_name(word: str) -> str | None:
    """The option a word gives, such as --body for --body=x or -b for -bx, or None for text that only starts with a
    dash, such as a Markdown list item. A name never holds the option's value, so a reason can show it."""
    m = OPTION.match(word)
    return m.group(0) if m else None


# gh's commands that post text, by group and subcommand; "*" is every subcommand.
GH_POSTS = {
    "issue": {"create", "comment", "edit", "close", "reopen"},
    "pr": {"create", "comment", "edit", "review", "merge", "close", "reopen"},
    "release": {"create", "edit", "upload"},
    "gist": {"create", "edit"},
    "repo": {"create", "edit"},
    "label": {"create", "edit"},
    "project": {"*"},
    "api": {"*"},
    "workflow": {"run"},
}
# Positional words from this one on are files gh uploads, not text: a release's assets, a gist's files.
GH_FILES_FROM = {("release", "create"): 1, ("release", "upload"): 1, ("gist", "create"): 0, ("gist", "edit"): 1}
# The options that take a value, in the groups whose positional words can be files, so a value isn't read as a file.
GH_VALUE_FLAGS = {
    "release": {"--title", "-t", "--notes", "-n", "--target", "--discussion-category", "--notes-start-tag", "--repo",
                "-R"},
    "gist": {"--desc", "-d", "--filename", "-f", "--remove", "-r", "--repo", "-R"},
}


def gh_sent(words: list[Word]) -> Sent | None:
    i = 1
    while i < len(words) and option_name(words[i].value):  # options before the command, as in gh -R o/r issue comment
        i += 2 if words[i].value in ("-R", "--repo") else 1
    words = [words[0], *words[i:]]
    if len(words) < 2:
        return None
    group = words[1].value
    sub = "*" if group == "api" else (words[2].value if len(words) > 2 else "")
    if group not in GH_POSTS or ("*" not in GH_POSTS[group] and sub not in GH_POSTS[group]):
        return None
    rest = words[2:] if group == "api" else words[3:]
    sent, positional, i, label = Sent(), [], 0, "its arguments"
    body_file = {"--notes-file", "-F"} if group == "release" else {"--body-file", "-F"}
    while i < len(rest):
        if group in ("api", "workflow"):
            w, value, n = take(rest, i, {"--field", "-F"})
            if n:
                key, _, data = value.partition("=")
                key = key if re.fullmatch(r"[\w.\[\]-]{1,40}", key) else "field"
                if data == "@-":
                    sent.stdin = True
                elif data.startswith("@"):
                    sent.files.append((f"the file in -F {key}", data[1:]))
                else:
                    sent.texts.append((f"the -F {key} text", w))
                i += n
                continue
            w, value, n = take(rest, i, {"--input"})
            if n:
                if value == "-":
                    sent.stdin = True
                else:
                    sent.files.append(("the --input file", value))
                i += n
                continue
            w, value, n = take(rest, i, {"--header", "-H"})
            if n:  # a header carries the call's own sign-in, which GitHub doesn't keep
                i += n
                continue
        if group in ("issue", "pr", "release"):
            w, value, n = take(rest, i, body_file)
            if n:
                if value == "-":
                    sent.stdin = True
                else:
                    sent.files.append((f"the {sorted(body_file)[0]} file", value))
                i += n
                continue
        if group == "repo":
            w, value, n = take(rest, i, {"--source", "-s"})  # a local folder to push from, not text
            if n:
                i += n
                continue
        if group == "gist":
            w, value, n = take(rest, i, {"--add", "-a"})
            if n:
                sent.files.append(("a gist file", value))
                i += n
                continue
        w = rest[i]
        if name := option_name(w.value):
            label = f"the {name} text"
            sent.texts.append((label, w))
            if w.value in GH_VALUE_FLAGS.get(group, ()) and i + 1 < len(rest):
                sent.texts.append((label, rest[i + 1]))
                i += 1
        else:
            positional.append((label, w))
            label = "its arguments"
        i += 1
    files_from = GH_FILES_FROM.get((group, sub))
    for k, (label, w) in enumerate(positional):
        if files_from is not None and k >= files_from:
            if w.value == "-":
                sent.stdin = True
            else:
                sent.files.append(("a file it uploads", w.tmpl.split("#", 1)[0]))
        else:
            sent.texts.append((label, w))
    return sent


GIT_OPTION_VALUES = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env",
                     "--super-prefix"}


def git_sub(words: list[Word]) -> tuple[str, list[Word], str | None]:
    """git's subcommand, the words after it, and the folder from any -C, as in git -C repo commit -m x."""
    i, git_dir = 1, None
    while i < len(words) and words[i].value.startswith("-"):
        v = words[i].value
        if v in GIT_OPTION_VALUES and i + 1 < len(words):
            if v == "-C":
                git_dir = words[i + 1].value if git_dir is None else os.path.join(git_dir, words[i + 1].value)
            i += 2
        else:
            i += 1
    if i >= len(words):
        return "", [], git_dir
    return words[i].value, words[i + 1:], git_dir


# The git commands that make commits, so a push in the same command line sends what they commit.
COMMIT_MAKERS = {"commit", "merge", "cherry-pick", "revert", "am", "rebase", "pull", "stash"}


def git_sent(words: list[Word], all_words: list[Word]) -> Sent | None:
    sub, rest, git_dir = git_sub(words)
    sent = Sent(git_dir=git_dir)
    if not sub:
        return None
    if sub == "push":
        sent.push = [w.value for w in rest]
        if any(is_no_verify(w.value) for w in rest):
            sent.blocked.append("git push --no-verify skips the check on what a push sends")
        if any("hookspath" in w.value.lower() for w in all_words):
            sent.blocked.append("a push that changes Git's hooks path skips the check on what it sends")
        return sent
    if sub not in ("commit", "tag", "notes"):
        return None
    j = 0
    while j < len(rest):
        v = rest[j].value
        if v == "--":
            break
        w, value, n = take(rest, j, {"--message", "--trailer", "--author"})
        if n:
            sent.texts.append(("the message" if v.startswith("--message") else f"the {v.split('=')[0]} text", w))
            j += n
            continue
        w, value, n = take(rest, j, {"--file"})
        if n:
            if value == "-":
                sent.stdin = True
            else:
                sent.files.append(("the message file", value))
            j += n
            continue
        cluster = re.fullmatch(r"-([A-Za-z]+)(.*)", v, re.DOTALL)
        if cluster and not v.startswith("--"):
            flags, k = cluster.group(1) + cluster.group(2), 0
            took = 1
            while k < len(flags):
                if flags[k] in "mF":
                    attached = flags[k + 1:]
                    if attached:
                        value, holder = rest[j].tmpl[len(rest[j].value) - len(attached):], rest[j]
                    elif j + 1 < len(rest):
                        value, holder, took = rest[j + 1].tmpl, rest[j + 1], 2
                    else:
                        value, holder = "", rest[j]
                    if flags[k] == "m":
                        sent.texts.append(("the message", holder))
                    elif value == "-":
                        sent.stdin = True
                    else:
                        sent.files.append(("the message file", value))
                    break
                k += 1
            j += took
            continue
        j += 1
    return sent if (sent.texts or sent.files or sent.stdin) else None


def is_no_verify(word: str) -> bool:
    """--no-verify, or an abbreviation of it, which Git also accepts."""
    return len(word) >= len("--no-ve") and "--no-verify".startswith(word)


@dataclass
class Plan:
    """What one shell command would send to GitHub, and what to check before it runs."""
    found: list[Finding] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    pushes: list[tuple[str, list[str]]] = field(default_factory=list)  # (repo folder, the words after push)
    commits: set[str] = field(default_factory=set)  # the repo folders it makes commits in, as with git commit

    def add(self, other: Plan) -> None:
        self.found += other.found
        self.blocked += other.blocked
        self.pushes += other.pushes
        self.commits |= other.commits


def resolve(path: str, cwd: str, home: str) -> Path:
    p = path.strip()
    if p == "~" or p.startswith(("~/", "~\\")):
        p = home + p[1:]
    m = re.fullmatch(r"/([A-Za-z])(/.*)?", p)
    if WINDOWS and m:
        p = f"{m.group(1)}:{m.group(2) or '/'}"  # Git Bash's /c/Users/... is C:/Users/...
    return Path(p) if os.path.isabs(p) or re.match(r"[A-Za-z]:[\\/]", p) else Path(cwd) / p


def same_file(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def expand(text: str, env: dict[str, str]) -> str:
    """A template, or any text, with each variable it names and each TILDE written out, as the shell sends it."""
    lookup = {k.upper(): v for k, v in env.items()} if WINDOWS else env

    def value(m: re.Match) -> str:
        name = next(g for g in m.groups() if g)
        return lookup.get(name.upper() if WINDOWS else name, m.group(0))

    text = text.replace(TILDE, lookup.get("HOME") or "~")
    text = re.sub(r"\$\{(?:env:)?([A-Za-z_]\w*)\}|\$env:([A-Za-z_]\w*)|\$([A-Za-z_]\w*)|%([A-Za-z_]\w*)%", value, text)
    return text.replace(LIT, "$")


def decode(data: bytes) -> str | None:
    """Bytes as text, in UTF-8 or in UTF-16 as Windows PowerShell writes it, or None for a binary file."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    head = data[:8192]
    if b"\x00" not in head:
        return data.decode("utf-8-sig", errors="replace")
    pairs = len(head) // 2
    if pairs and head[1::2].count(0) * 2 > pairs:
        return data.decode("utf-16-le", errors="replace")
    if pairs and head[0::2].count(0) * 2 > pairs:
        return data.decode("utf-16-be", errors="replace")
    return None  # a binary file, such as an image: nothing to read as text


def read_text(path: Path) -> tuple[str | None, str]:
    """A file's whole text, "" for a binary file, or None and why it can't be read in full."""
    try:
        with path.open("rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None, "missing"
    text = decode(data[:MAX_FILE_BYTES])
    if text is None:
        return "", ""
    if len(data) > MAX_FILE_BYTES:
        return None, "too large"
    return text, ""


def read_file(path: Path) -> str | None:
    return read_text(path)[0]


READERS = {"cat", "type", "get-content", "gc"}
PRINTERS = {"echo", "printf", "write-output", "write-host"}
WRITERS = {"out-file", "set-content", "add-content", "tee", "tee-object", "sc", "ac"}
APPENDS = {">>", "&>>"}
OUT_REDIRECTS = {">", ">|", "&>", *APPENDS}


def output_of(c: Simple, dialect: str = "bash") -> tuple[list[str], list[str], bool]:
    """What a command prints, as far as can be seen without running it: (templates, files it prints, whether that's
    all it prints).

    cat and its kin print the files they name, or their stdin; echo and printf print their words, and PowerShell
    prints a lone string or variable. What any other program prints can't be seen.
    """
    words = own_words(c.words)
    if not words:  # a heredoc's text, or bash's $(< file)
        return list(c.stdin_text), [t.tmpl for op, t in c.redirects if op == "<"], True
    name = program(words[0])
    args = [w.tmpl for w in words[1:] if not re.fullmatch(r"-{1,2}[A-Za-z]+", w.value)]
    if name in READERS:
        return ([] if args else list(c.stdin_text)), args, True
    if name == "printf":
        return [" ".join(args), printf_text(args)], [], True
    if name in PRINTERS:
        return [" ".join(args)], [], True
    if dialect == "powershell" and (len(words) == 1 or words[0].quoted or words[0].value.startswith("$")):
        # a string or a variable, which PowerShell prints, or strings joined with +
        return ["".join(w.tmpl for w in words if w.value != "+")], [], True
    return [], [], False


def fed_to(cmds: list[Simple], k: int, dialect: str) -> tuple[list[str], list[str], bool]:
    """What the commands before cmds[k] in its pipeline print into it: (templates, files, whether that's all)."""
    texts, files, known, j = [], [], True, k
    while cmds[j].piped and j > 0:
        j -= 1
        t, f, kn = output_of(cmds[j], dialect)
        texts, files, known = texts + t, files + f, known and kn
    return texts, files, known


PRINTF_SPEC = re.compile(r"%%|%[-+ #0]*\d*(?:\.\d+)?[sbqdiouxXfFeEgGc]")
PRINTF_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"',
                  "a": "", "b": "", "f": "", "v": "", "e": ""}


def printf_text(args: list[str]) -> str:
    """What printf prints: its format, with each % spec filled from the words after it, used again while any are left."""
    if not args:
        return ""
    fmt, rest, out = args[0], list(args[1:]), []
    while True:
        used = 0

        def fill(m: re.Match) -> str:
            nonlocal used
            if m.group(0) == "%%":
                return "%"
            used += 1
            return rest[used - 1] if used <= len(rest) else ""

        text = PRINTF_SPEC.sub(fill, fmt)
        out.append(re.sub(r"\\(.)", lambda m: PRINTF_ESCAPES.get(m.group(1), "\\" + m.group(1)), text))
        rest = rest[used:]
        if not rest or not used:
            return "".join(out)


def printed(inner: str, dialect: str) -> tuple[list[str], list[str]]:
    """What a $(...) substitution prints: (templates, files), from each command in it."""
    try:
        cmds = commands(inner, dialect)
    except (ParseError, IndexError, RecursionError):
        return [inner], []
    texts, files = [], []
    for c in cmds:
        t, f, _ = output_of(c, dialect)
        texts += t
        files += f
    return texts, files


def without_subs(text: str, subs: list[str]) -> str:
    """`text` without its substitutions, whose commands aren't sent: only what they print is."""
    for inner in subs:
        text = text.replace(f"$({inner})", " ").replace(f"`{inner}`", " ").replace(f"({inner})", " ")
    return text


DECLARES = {"export", "declare", "local", "readonly", "typeset", "set-variable"}


def after_eq(w: Word, value: str) -> Word:
    """The part of `w` that holds `value`, the text after an assignment's =, with its template."""
    cut = len(w.value) - len(value)
    return Word(value, w.start, w.end, w.subs, w.tmpl[cut:])


def assignments(c: Simple, dialect: str) -> list[tuple[str, Word]] | None:
    """The variables a command only sets, as name=value in bash or $name = value in PowerShell; None if it does more."""
    words = c.words
    if dialect == "powershell" and words and words[0].value.startswith("$"):
        if len(words) == 3 and words[1].value == "=":
            return [(words[0].value[1:], words[2])]
        m = re.fullmatch(r"\$([\w:]+)=(.*)", words[0].value, re.DOTALL)
        return [(m.group(1), after_eq(words[0], m.group(2)))] if m and len(words) == 1 else None
    if words and program(words[0]) in DECLARES:
        words = [w for w in words[1:] if not w.value.startswith("-")]
    if not words or not all(ASSIGNMENT.match(w.value) for w in words):
        return None
    return [(w.value.split("=", 1)[0], after_eq(w, w.value.split("=", 1)[1])) for w in words]


def command_words(c: Simple, dialect: str) -> tuple[str | None, list[Word]]:
    """The variable a PowerShell line sets to a command's output, if any, and that command's own words, as in
    $url = gh pr create ..."""
    words, target = c.words, None
    if dialect == "powershell" and words and words[0].value.startswith("$"):
        if len(words) > 2 and words[1].value == "=":
            target, words = words[0].value[1:], words[2:]
        elif len(words) > 1 and (m := re.fullmatch(r"\$([\w:]+)=(.+)", words[0].value, re.DOTALL)):
            target, words = m.group(1), [after_eq(words[0], m.group(2)), *words[1:]]
    return target, own_words(words)


def plan_command(text: str, dialect: str, cwd: str, home: str, env: dict[str, str], depth: int = 0,
                 local: dict[str, str] | None = None) -> Plan:
    """Read a shell command as the hook does, and find what it would send to GitHub.

    It follows the variables the command sets, the files it writes before it sends them, and each command inside a
    $(...) substitution, so a text set in one part and posted in another is still read. `env` is the environment,
    whose secret-looking values count; `local` adds the variables an outer command set.
    """
    plan = Plan()
    try:
        cmds = commands(text, dialect)
    except (ParseError, IndexError, RecursionError):
        # A command this can't read: if it names gh or git, check all of its text.
        if GH_OR_GIT.search(text):
            plan.found += findings(text, "the command", home, env)
        return plan
    here, local = cwd, dict(env if local is None else local)
    local.setdefault("HOME", home)  # PowerShell sets $HOME even when the environment doesn't
    local["PWD"] = here
    heres: list[str] = []

    def scan(t: str, label: str) -> None:
        for each in dict.fromkeys((unmark(t), expand(t, local))):
            plan.found += findings(each, label, home, env)

    def writes(c: Simple, path: Path, at: str) -> tuple[bool, bool]:
        """Whether c writes the file at `path`, and whether it adds to what's there."""
        hit = [(op, w) for op, w in c.redirects if op in OUT_REDIRECTS]
        words = own_words(c.words)
        if words and program(words[0]) in WRITERS:
            append = program(words[0]) in ("add-content", "ac") or any(w.value in ("-a", "--append", "-Append")
                                                                        for w in words)
            hit += [(">>" if append else ">", w) for w in words[1:] if not option_name(w.value)]
        mine = [op for op, w in hit if same_file(resolve(expand(w.tmpl, local), at, home), path)]
        return bool(mine), any(op in APPENDS for op in mine)

    def written(j: int) -> tuple[list[str], list[str], bool]:
        c = cmds[j]
        texts, files, known = output_of(c, dialect)
        words = own_words(c.words)
        if words and program(words[0]) in WRITERS:
            texts, files, known = [w.tmpl for w in words[1:]], [], True
        if c.piped:
            t, f, kn = fed_to(cmds, j, dialect)
            texts, files, known = texts + t, files + f, known and kn
        return texts, files, known

    def file_texts(raw: str, label: str, k: int) -> tuple[list[str], list[str], str | None]:
        """What a file the command sends holds: (templates written to it earlier in this command, text already in
        files, why it can't tell)."""
        path = resolve(expand(raw, local), here, home)
        shown = hide(unmark(raw), home, env)
        tmpls, texts, keep_old, writers = [], [], True, 0
        for j in range(k):
            hit, append = writes(cmds[j], path, heres[j])
            if not hit:
                continue
            writers, keep_old = writers + 1, keep_old and append if writers else append
            t, f, known = written(j)
            if not known:
                return [], [], (f"it writes {label}, {shown}, earlier in the same command with a program whose output "
                                "the check can't see. Write the file first, then run this in a command of its own")
            tmpls += t
            for name in f:
                content, why = read_text(resolve(expand(name, local), heres[j], home))
                if content is None:
                    return [], [], f"it couldn't read a file written into {label}, {shown}"
                texts.append(content)
        if writers and not keep_old:
            return tmpls, texts, None
        content, why = read_text(path)
        if content is not None:
            texts.append(content)
        elif why == "too large":
            return [], [], f"{label}, {shown}, is larger than the {MAX_FILE_BYTES // 1_000_000} MB the check reads"
        elif not writers:
            return [], [], (f"it couldn't read {label}, {shown}, before the command runs. Write the file first, then "
                            "run this in a command of its own")
        return tmpls, texts, None

    def check_file(raw: str, label: str, k: int) -> None:
        tmpls, texts, problem = file_texts(raw, label, k)
        if problem:
            plan.blocked.append(problem)
            return
        where = f"{label}, {re.split(r'[\\/]', unmark(raw))[-1]}"
        for t in tmpls:
            scan(t, where)
        for t in texts:
            plan.found += findings(t, where, home, env)

    for k, c in enumerate(cmds):
        heres.append(here)
        if depth < 3:  # each command a substitution runs, as in url=$(gh pr create ...)
            for w in [*c.words, *(t for _, t in c.redirects)]:
                for inner in w.subs:
                    plan.add(plan_command(inner, dialect, here, home, env, depth + 1, local))
        if (sets := assignments(c, dialect)) is not None:
            for name, w in sets:
                parts = [expand(without_subs(w.tmpl, w.subs), local)]
                for inner in w.subs:
                    texts, files = printed(inner, dialect)
                    parts += [expand(t, local) for t in texts]
                    for f in files:
                        tmpls, contents, _ = file_texts(f, "a file read into a variable", k)
                        parts += [expand(t, local) for t in tmpls] + contents
                local[name.removeprefix("env:")] = " ".join(parts)
            continue
        target, words = command_words(c, dialect)
        if not words:
            continue
        if target:
            texts, files, _ = output_of(Simple(words=words, stdin_text=c.stdin_text), dialect)
            parts = [expand(t, local) for t in texts]
            for f in files:
                tmpls, contents, _ = file_texts(f, "a file read into a variable", k)
                parts += [expand(t, local) for t in tmpls] + contents
            local[target.removeprefix("env:")] = " ".join(parts)
        name = program(words[0])
        if name in ("cd", "pushd", "set-location", "sl", "chdir"):
            target_dir = next((w.tmpl for w in words[1:] if not w.value.startswith("-")), "")
            if target_dir:
                here = str(resolve(expand(target_dir, local), here, home))
                local["PWD"] = here
            continue
        if name in SHELLS and depth < 3:
            for j, w in enumerate(words[1:], start=1):
                if re.fullmatch(r"-[A-Za-z]*c|-(?i:command)|/[cC]", w.value) and j + 1 < len(words):
                    inner = " ".join(x.value for x in words[j + 1:]) if name == "cmd" else words[j + 1].value
                    plan.add(plan_command(inner, SHELLS[name], here, home, env, depth + 1, local))
                    break
            continue
        repo = here
        if name == "git":
            sub, _, git_dir = git_sub(words)
            repo = str(resolve(git_dir, here, home)) if git_dir else here
            if sub in COMMIT_MAKERS:
                plan.commits.add(repo)
        sent = gh_sent(words) if name == "gh" else git_sent(words, c.words) if name == "git" else None
        if sent is None:
            continue
        plan.blocked += sent.blocked
        if sent.push is not None:
            plan.pushes.append((repo, sent.push))
            continue
        for label, w in sent.texts:
            scan(without_subs(w.tmpl, w.subs), label)
            plan.found += findings(without_subs(text[w.start:w.end], w.subs), label, home, env)
            for inner in w.subs:
                texts, files = printed(inner, dialect)
                for t in texts:
                    scan(t, label)
                sent.files += [("a file read into it", f) for f in files]
        for label, raw in sent.files:
            check_file(raw, label, k)
        if sent.stdin:
            fed, files, _ = fed_to(cmds, k, dialect)
            for body in [*c.stdin_text, *fed]:
                scan(body, "the text it reads on stdin")
            for raw in [*files, *(t.tmpl for op, t in c.redirects if op == "<")]:
                check_file(raw, "the text it reads on stdin", k)
    plan.found = unique(plan.found)
    return plan


# --- the commits a push sends ---------------------------------------------------------------------------------

ZERO = re.compile(r"0+")
MAX_UNTRACKED = 500


def git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=TIMEOUT, input="")


def git_bytes(repo: str, *args: str) -> bytes | None:
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, timeout=TIMEOUT, input=b"")
    return out.stdout if out.returncode == 0 else None


def failed(out: subprocess.CompletedProcess, what: str) -> RuntimeError:
    return RuntimeError(f"{what} failed: {(out.stderr.strip().splitlines() or ['no message'])[0]}")


def name_findings(path: str, where: str, home: str, env: dict[str, str]) -> list[Finding]:
    """What a file's name holds, reported without the name."""
    return [Finding(what, where) for _, _, what in spans(path, home, env)]


def scan_commits(repo: str, revs: list[str], exclude: list[str], home: str, env: dict[str, str]) -> list[Finding]:
    """Each commit reachable from `revs` but not from `exclude`: its message, every line it adds, the name of each
    file it adds or changes, and the text of each such file Git counts as binary, such as one in UTF-16."""
    if not revs:
        return []
    picked = [*revs, "--not", *exclude, "--"]
    out = git(repo, "-c", "core.quotePath=false", "log", "--no-color", "--no-ext-diff", "--no-textconv", "-p", "--cc",
              "--format=%x1e%H%x1f%B%x1f", *picked)
    if out.returncode != 0:
        raise failed(out, "git log")
    found: list[Finding] = []
    for record in out.stdout.split("\x1e")[1:]:
        sha, _, rest = record.partition("\x1f")
        message, _, diff = rest.partition("\x1f")
        short = sha.strip()[:7]
        found += findings(message, f"commit {short}'s message", home, env)
        found += scan_diff(diff, f"commit {short}", home, env)
    out = git(repo, "log", "--no-renames", "--diff-filter=d", "--numstat", "-z", "--format=%x1e%H", *picked)
    if out.returncode != 0:
        raise failed(out, "git log")
    for record in out.stdout.split("\x1e")[1:]:
        sha, _, rest = record.partition("\0")
        sha = sha.strip()
        for added, path in numstat(rest):
            found += name_findings(path, f"the name of a file in commit {sha[:7]}", home, env)
            if added == "-":
                data = git_bytes(repo, "cat-file", "blob", f"{sha}:{path}")
                text = decode(data) if data is not None else None
                if text:
                    found += findings(text, f"commit {sha[:7]}, {path}", home, env)
    return found


def numstat(rest: str) -> list[tuple[str, str]]:
    """(lines added, or "-" for a binary file, path) from git's --numstat -z output."""
    rows = []
    for entry in rest.split("\0"):
        parts = entry.lstrip("\n").split("\t", 2)
        if len(parts) == 3 and parts[2]:
            rows.append((parts[0], parts[2]))
    return rows


def scan_diff(diff: str, where: str, home: str, env: dict[str, str]) -> list[Finding]:
    """The findings in the lines a diff adds, each with its file and its line in the new file. `where` names what
    the diff belongs to, such as a commit."""
    found: list[Finding] = []
    path, line, width, header = "", 0, 1, True
    added: list[tuple[int, str]] = []

    def flush() -> None:
        if added and path:
            for f in findings("\n".join(t for _, t in added), "", home, env):
                found.append(Finding(f.what, f"{where}, {hide(path, home, env)}", added[f.line - 1][0]))
        added.clear()

    for row in diff.split("\n"):
        if row.startswith(("diff --git ", "diff --cc ", "diff --combined ")):
            flush()
            m = re.match(r"diff --(?:cc|combined) (.+)$", row)
            path, header = (m.group(1) if m else ""), True
        elif m := re.match(r"(@@+) .*?\+(\d+)", row):
            width, line, header = len(m.group(1)) - 1, int(m.group(2)), False
        elif header:
            if row.startswith("+++ ") and row[4:] != "/dev/null":
                path = row[6:] if row.startswith("+++ b/") else row[4:]
        elif path and row and not row.startswith("\\"):
            prefix = row[:width]
            if "-" in prefix:
                continue
            if "+" in prefix:
                added.append((line, row[width:]))
            line += 1
    flush()
    return found


def scan_tag(repo: str, sha: str, home: str, env: dict[str, str]) -> list[Finding]:
    if git(repo, "cat-file", "-t", sha).stdout.strip() != "tag":
        return []
    body = git(repo, "cat-file", "tag", sha).stdout
    return findings(body.split("\n\n", 1)[1] if "\n\n" in body else "", f"tag {sha[:7]}'s message", home, env)


def remote_name(repo: str, remote: str) -> str | None:
    """The configured remote a push goes to, given its name or its address, or None for an address no remote has."""
    names = git(repo, "remote").stdout.split()
    if remote in names:
        return remote
    for name in names:
        urls = git(repo, "remote", "get-url", "--all", name).stdout.split()
        urls += git(repo, "remote", "get-url", "--push", "--all", name).stdout.split()
        if remote and remote in urls:
            return name
    return None


def known_to(repo: str, remote: str) -> list[str]:
    """What the destination already has, to leave out: its remote-tracking branches, or nothing for a new address."""
    name = remote_name(repo, remote)
    return [f"--remotes={name}"] if name else []


def default_remote(repo: str) -> str:
    """The remote a bare `git push` goes to."""
    branch = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip()
    for key in (f"branch.{branch}.pushRemote", "remote.pushDefault", f"branch.{branch}.remote"):
        value = git(repo, "config", "--get", key).stdout.strip() if branch or "branch." not in key else ""
        if value:
            return value
    return "origin"


def pre_push(repo: str, remote: str, lines: list[str], home: str, env: dict[str, str]) -> list[Finding]:
    """What a push sends, from the lines Git gives its pre-push hook: <local ref> <sha> <remote ref> <sha>."""
    exclude = known_to(repo, remote)
    found: list[Finding] = []
    for row in lines:
        parts = row.split()
        if len(parts) != 4 or ZERO.fullmatch(parts[1]):
            continue  # a deletion sends nothing
        local, theirs = parts[1], parts[3]
        known = not ZERO.fullmatch(theirs) and git(repo, "cat-file", "-e", theirs).returncode == 0
        found += scan_tag(repo, local, home, env)
        found += scan_commits(repo, [local], exclude + ([theirs] if known else []), home, env)
    return unique(found)


def push_findings(repo: str, words: list[str], home: str, env: dict[str, str]) -> list[Finding]:
    """What `git push <words>` would send from `repo`, as near as its words tell."""
    if git(repo, "rev-parse", "--git-dir").returncode != 0:
        return []  # not a repository, so the push sends nothing
    with_value = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
    positional, flags, i = [], set(), 0
    while i < len(words):
        w = words[i]
        if w in with_value:
            i += 2
            continue
        if w.startswith("-") and len(w) > 1:
            flags.add(w.split("=", 1)[0])
            if not w.startswith("--"):
                flags |= {f"-{ch}" for ch in w[1:]}
        else:
            positional.append(w)
        i += 1
    if flags & {"--delete", "-d"}:
        return []
    exclude = known_to(repo, positional[0] if positional else default_remote(repo))
    revs = [s for s in (spec.lstrip("+").split(":", 1)[0] for spec in positional[1:]) if s]
    revs = [r for r in revs if git(repo, "rev-parse", "--verify", "--quiet", r).returncode == 0]
    found: list[Finding] = []
    for rev in revs:
        found += scan_tag(repo, git(repo, "rev-parse", rev).stdout.strip(), home, env)
    if flags & {"--all", "--branches", "--mirror"}:
        revs.append("--branches")
    if flags & {"--tags", "--follow-tags", "--mirror"}:
        revs.append("--tags")
    if not revs and not positional[1:]:
        revs = ["HEAD"]
    return unique(found + scan_commits(repo, revs, exclude, home, env))


def uncommitted_findings(repo: str, home: str, env: dict[str, str]) -> tuple[list[Finding], list[str]]:
    """What a commit made in the same command as a push could send, read before either runs: every change to a
    tracked file, staged or not, and every untracked file Git doesn't ignore. (findings, reasons to stop it)"""
    if git(repo, "rev-parse", "--git-dir").returncode != 0:
        return [], []
    head = git(repo, "rev-parse", "--verify", "--quiet", "HEAD")
    base = head.stdout.strip() if head.returncode == 0 else git(repo, "hash-object", "-t", "tree", "--stdin").stdout.strip()
    top = git(repo, "rev-parse", "--show-toplevel").stdout.strip() or repo
    where = "the changes it commits"
    out = git(repo, "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff", "--no-textconv", base, "--")
    if out.returncode != 0:
        raise failed(out, "git diff")
    found = scan_diff(out.stdout, where, home, env)
    stat = git(repo, "diff", "--no-renames", "--diff-filter=d", "--numstat", "-z", base, "--")
    files = numstat(stat.stdout)
    untracked = [p for p in git(repo, "ls-files", "--others", "--exclude-standard", "-z", "--full-name",
                                ":/").stdout.split("\0") if p]
    if len(untracked) > MAX_UNTRACKED:
        return found, [f"it commits and pushes in one go with {len(untracked)} untracked files, more than the check "
                       f"reads; commit first, then push in a command of its own"]
    files += [("-", p) for p in untracked]
    for added, path in files:
        found += name_findings(path, f"the name of a file in {where}", home, env)
        if added == "-":
            text, why = read_text(Path(top) / path)
            if why == "too large":
                return found, [f"a file it commits is larger than the {MAX_FILE_BYTES // 1_000_000} MB the check reads"]
            found += findings(text or "", f"{where}, {path}", home, env)
    return found, []


def hooks_folder() -> Path:
    """The folder of Git hooks the installer writes, and sets as Git's global hooks path."""
    return Path.home() / ".config" / "orca-baseline" / "git-hooks"


def runs_our_hook(repo: str, hooks: Path | None) -> bool:
    """Whether a push from `repo` runs the Git hook this setup installs, so the agent hook can leave it to that."""
    if hooks is None:
        return False
    out = git(repo, "config", "--get", "core.hooksPath")
    value = out.stdout.strip()
    if out.returncode != 0 or not value:
        return False
    same = os.path.normcase(os.path.abspath(os.path.expanduser(value))) == os.path.normcase(os.path.abspath(hooks))
    return same and (hooks / "pre-push").is_file()


# --- the hook -------------------------------------------------------------------------------------------------


def strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings(v)]
    return []


def tool_call(payload: dict) -> tuple[str, dict, str]:
    """(tool name, tool input, folder) from a hook's payload, however the agent names them."""
    call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    name = payload.get("tool_name") or payload.get("toolName") or call.get("name") or call.get("toolName") or ""
    args = payload.get("tool_input")
    if not isinstance(args, dict):
        args = call.get("args") or call.get("arguments") or call.get("input") or payload.get("toolInput") or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"command": args}
    if not isinstance(args, dict):
        args = {}
    folder = args.get("Cwd") or args.get("cwd") or args.get("workdir") or payload.get("cwd") or os.getcwd()
    return str(name), args, str(folder)


SHELL_TOOLS = {"bash", "powershell", "run_command", "run_shell_command", "shell", "exec_command", "local_shell"}
# The input that holds a shell command, in each agent's tools. Any tool whose input has one counts as a shell.
COMMAND_KEYS = ("command", "CommandLine", "commandLine", "Command", "cmd")


def dialect_for(agent: str, tool: str) -> str:
    if tool == "powershell":
        return "powershell"
    if agent == "claude":
        return "bash"  # Claude Code's Bash tool runs Git Bash on Windows
    return "powershell" if WINDOWS else "bash"  # Codex and the Antigravity CLI use PowerShell on Windows


def decide(agent: str, payload: dict, home: str, env: dict[str, str], hooks: Path | None) -> str | None:
    """Why to stop this tool call, or None to let it run."""
    name, args, cwd = tool_call(payload)
    tool = name.lower()
    if "github" in tool:
        found = unique(findings("\n".join(strings(args)), f"the {name} call", home, env))
        return report(found, f"this {name} call") if found else None
    command = next((args[k] for k in COMMAND_KEYS if isinstance(args.get(k), (str, list))), None)
    dialect = dialect_for(agent, tool)
    if isinstance(command, list):  # a command given as its words, such as ["bash", "-lc", "gh ..."]
        command, dialect = shlex.join(str(w) for w in command), "bash"
    if command is None:
        if tool not in SHELL_TOOLS:
            return None  # not a shell, and no command to read
        command = "\n".join(strings(args))
    if not GH_OR_GIT.search(command):
        return None
    plan = plan_command(command, dialect, cwd, home, env)
    reasons, found = list(dict.fromkeys(plan.blocked)), list(plan.found)
    commits = {os.path.normcase(os.path.abspath(r)) for r in plan.commits}
    for repo, words in plan.pushes:
        if runs_our_hook(repo, hooks):
            continue  # Git's pre-push hook checks this push, when it runs, after any commit before it
        try:
            found += push_findings(repo, words, home, env)
            if os.path.normcase(os.path.abspath(repo)) in commits:
                more, why = uncommitted_findings(repo, home, env)  # a commit made earlier in this same command
                found, reasons = found + more, reasons + why
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            reasons.append(f"it couldn't check what the push sends ({hide(str(e), home, env)})")
    if found:
        return report(unique(found), "this command") + "".join(f"\nAlso, {r}." for r in reasons)
    if reasons:
        return f"orca-baseline's check stopped this command: {'; '.join(reasons)}. Nothing was sent ({RULE})."
    return None


def run_hook(agent: str, stdin: str, home: str, env: dict[str, str], hooks: Path | None) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) for the agent's hook runner."""
    try:
        payload = json.loads(stdin) if stdin.strip() else {}
    except json.JSONDecodeError:
        return 0, "", ""
    if not isinstance(payload, dict):
        return 0, "", ""
    try:
        reason = decide(agent, payload, home, env, hooks)
    except Exception as e:  # noqa: BLE001 - a check that breaks on a post stops the post
        name, args, _ = tool_call(payload)
        if "github" not in name.lower() and not GH_OR_GIT.search("\n".join(strings(args))):
            return 0, "", ""
        reason = (f"orca-baseline's check couldn't read this command ({type(e).__name__}: {hide(str(e), home, env)}), "
                  "so it stopped it.")
    if reason is None:
        return 0, "", ""
    if agent == "antigravity":
        return 0, json.dumps({"decision": "deny", "reason": reason}), ""
    return 2, "", reason + "\n"


# --- the command line -----------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    modes = p.add_subparsers(dest="mode", required=True)
    c = modes.add_parser("check", help="report what a text or files hold")
    c.add_argument("--text", help="a text to check")
    c.add_argument("files", nargs="*", help="files to check")
    h = modes.add_parser("hook", help="an agent's pre-tool hook: reads the tool call on stdin")
    h.add_argument("--agent", required=True, choices=["claude", "codex", "antigravity"])
    pp = modes.add_parser("pre-push", help="Git's pre-push hook: reads the refs on stdin")
    pp.add_argument("remote", nargs="?", default="")
    pp.add_argument("url", nargs="?", default="")
    a = p.parse_args(argv)
    home, env = str(Path.home()), dict(os.environ)

    if a.mode == "check":
        found = findings(a.text, "the text", home, env) if a.text else []
        for f in a.files:
            content = read_file(Path(f))
            if content is None:
                print(f"error: couldn't read {f}", file=sys.stderr)
                return 2
            found += findings(content, Path(f).name, home, env)
        for f in found:
            print(f)
        print(f"{len(found)} found" if found else "nothing found")
        return 1 if found else 0

    stdin = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    if a.mode == "hook":
        code, out, err = run_hook(a.agent, stdin, home, env, hooks_folder())
        if out:
            print(out)
        if err:
            sys.stderr.write(err)
        return code

    try:
        found = pre_push(os.getcwd(), a.remote, stdin.splitlines(), home, env)
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        print(f"orca-baseline's check couldn't read what this push sends ({hide(str(e), home, env)}), so it refused "
              "the push.", file=sys.stderr)
        return 1
    if found:
        print(report(found, "this push"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
