"""Tests for how scripts/install_skills.py installs the check that keeps full paths, keys and tokens off GitHub.

    uv run --no-project --with PyYAML==6.0.4 python -m unittest discover -s tests -v

Each test gives the installer a throwaway home folder, and Git a throwaway global config in it, so nothing outside
it changes. The hooks files start with made-up stand-ins for Orca's own hooks, which must survive each step.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("install_skills", ROOT / "scripts" / "install_skills.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)

REAL_WHICH = shutil.which
UV = os.environ.get("UV") if os.environ.get("UV") and Path(os.environ["UV"]).is_file() else REAL_WHICH("uv")
GIT = REAL_WHICH("git")


def uv_folder(*args: str) -> str | None:
    if UV is None:
        return None
    result = subprocess.run([UV, *args], capture_output=True, text=True, encoding="utf-8", timeout=60)
    return result.stdout.strip() or None if result.returncode == 0 else None


# The hooks run uv with the throwaway home as HOME, where uv on macOS and Linux would look for its cache and its
# Pythons, so they're named for it.
UV_FOLDERS = {name: value for name, value in (("UV_CACHE_DIR", uv_folder("cache", "dir")),
                                               ("UV_PYTHON_INSTALL_DIR", uv_folder("python", "dir"))) if value}

ORCA_CLAUDE = {"matcher": "*", "hooks": [{"type": "command", "command": "orca-agent-hook", "args": ["claude"], "timeout": 10}]}
ORCA_CODEX = {"hooks": [{"type": "command", "command": "orca-codex-hook.cmd", "timeout": 10}]}
ORCA_ANTIGRAVITY = {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "orca-pre-tool", "timeout": 30}]}]}
CONFIG_TOML = """model = "made-up"

[features]
js_repl = false

[hooks.state.'orca-codex-home:pre_tool_use:0:0']
enabled = true
trusted_hash = "sha256:made-up"

[projects.'some-project']
trust_level = "trusted"
"""


def read(path: Path) -> str:
    with path.open(encoding="utf-8", newline="") as f:
        return f.read()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(text)


class GuardInstallCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="install-guard-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.profiles = self.tmp / "orca" / "claude-profiles"
        self.on_path: dict[str, str | None] = {"git": GIT, "uv": UV}
        env = {k: v for k, v in os.environ.items() if k not in ("CODEX_HOME", "GIT_CONFIG_GLOBAL", "UV")}
        env.update({"XDG_CONFIG_HOME": str(self.home / ".config"), "GIT_CONFIG_NOSYSTEM": "1", **UV_FOLDERS})
        for patch in (
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(installer, "linked_worktree", return_value=(False, None)),
            mock.patch.object(installer, "orca_profiles_root", return_value=self.profiles),
            mock.patch.object(installer.shutil, "which", side_effect=lambda name: self.on_path.get(name)),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def quietly(self, call, *args) -> tuple[object, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = call(*args)
        return result, out.getvalue()

    def git(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return installer.run_git(*args, cwd=cwd)


@unittest.skipIf(UV is None, "uv isn't on PATH")
class AgentHookTests(GuardInstallCase):
    def setUp(self) -> None:
        super().setUp()
        self.on_path["git"] = None  # Git's hook has its own tests, below.
        self.claude = self.home / ".claude" / "settings.json"
        self.profile = self.profiles / "p1" / "home" / "settings.json"
        self.codex = self.home / ".codex" / "hooks.json"
        self.config = self.home / ".codex" / "config.toml"
        self.antigravity = self.home / ".gemini" / "config" / "hooks.json"

    def claude_settings(self) -> dict:
        return {"model": "made-up", "hooks": {"SessionStart": [ORCA_CLAUDE], "PreToolUse": [ORCA_CLAUDE]}}

    def test_the_claude_hook_goes_beside_orcas_and_uninstall_takes_out_only_it(self) -> None:
        original = json.dumps(self.claude_settings(), indent=2) + "\n"
        write(self.claude, original)
        write(self.profile, original)
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 0, out)
        self.assertIn(f"add       claude hook: {self.claude}", out)
        self.assertIn(f"add       orca claude profile hook: {self.profile}", out)
        for path in (self.claude, self.profile):
            data = json.loads(read(path))
            self.assertEqual(data["hooks"]["SessionStart"], [ORCA_CLAUDE])
            orca, ours = data["hooks"]["PreToolUse"]
            self.assertEqual(orca, ORCA_CLAUDE)
            self.assertEqual(ours["matcher"], installer.CLAUDE_MATCHER)
            self.assertEqual(ours["hooks"][0]["command"], UV)
            self.assertEqual(ours["hooks"][0]["args"][-4:], [str(installer.GUARD), "hook", "--agent", "claude"])
        self.assertTrue(read(self.claude).startswith('{\n  "model": "made-up",\n'))  # written as it was
        before = (read(self.claude), self.claude.stat().st_mtime_ns)
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertIn(f"ok        claude hook: {self.claude}", out)
        self.assertEqual((read(self.claude), self.claude.stat().st_mtime_ns), before)
        problems, out = self.quietly(installer.uninstall_hooks, False)
        self.assertEqual(problems, 0, out)
        self.assertIn(f"remove    claude hook: {self.claude}", out)
        self.assertEqual(json.loads(read(self.claude)), self.claude_settings())
        self.assertEqual(json.loads(read(self.profile)), self.claude_settings())

    def test_the_matcher_takes_shell_and_github_tools_only(self) -> None:
        import re
        matcher = re.compile(installer.CLAUDE_MATCHER)
        for tool in ("Bash", "PowerShell", "mcp__github__add_issue_comment", "mcp__plugin_github_github__create_pull_request"):
            self.assertTrue(matcher.search(tool), tool)
        for tool in ("Write", "Edit", "Read", "mcp__slack__post", "BashOutput"):
            self.assertFalse(matcher.search(tool), tool)

    def test_an_old_hook_of_ours_is_replaced_and_the_style_of_the_file_is_kept(self) -> None:
        old = {"hooks": [{"type": "command", "command": "/old/uv", "args": ["run", "/old/scripts/guard.py", "hook", "--agent",
                                                                             "claude"], "timeout": 5}]}
        data = {"hooks": {"PreToolUse": [ORCA_CLAUDE, old]}}
        write(self.claude, json.dumps(data, indent=4).replace("\n", "\r\n") + "\r\n")
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertIn(f"update    claude hook: {self.claude}", out)
        text = read(self.claude)
        self.assertTrue(text.startswith('{\r\n    "hooks": {\r\n'), text[:40])
        groups = json.loads(text)["hooks"]["PreToolUse"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0], ORCA_CLAUDE)
        self.assertNotIn("/old/uv", text)

    def test_a_hook_that_only_looks_like_ours_is_left_alone(self) -> None:
        # Review F10: another tool's hook with a similar command is neither replaced nor removed.
        other = {"hooks": [{"type": "command", "command": "python", "args": ["other-guard.py", "hook", "--agent", "claude"]}]}
        write(self.claude, json.dumps({"hooks": {"PreToolUse": [ORCA_CLAUDE, other]}}, indent=2) + "\n")
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 0, out)
        groups = json.loads(read(self.claude))["hooks"]["PreToolUse"]
        self.assertEqual(groups[:2], [ORCA_CLAUDE, other])
        self.assertEqual(len(groups), 3)
        self.quietly(installer.uninstall_hooks, False)
        self.assertEqual(json.loads(read(self.claude))["hooks"]["PreToolUse"], [ORCA_CLAUDE, other])

    def test_a_hook_that_runs_the_same_script_its_own_way_is_left_alone(self) -> None:
        # Review pass 2, F10: a hook naming orca-baseline's script, with words of its own, isn't the installer's.
        other = {"hooks": [{"type": "command", "command": "python",
                            "args": ["/x/scripts/guard.py", "hook", "--agent", "claude", "--policy", "local.json"]}]}
        write(self.claude, json.dumps({"hooks": {"PreToolUse": [ORCA_CLAUDE, other]}}, indent=2) + "\n")
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 0, out)
        self.assertEqual(json.loads(read(self.claude))["hooks"]["PreToolUse"][:2], [ORCA_CLAUDE, other])
        self.quietly(installer.uninstall_hooks, False)
        self.assertEqual(json.loads(read(self.claude))["hooks"]["PreToolUse"], [ORCA_CLAUDE, other])
        for handler in installer.hook_handlers("/u/uv").values():
            self.assertTrue(installer.is_ours(handler), handler)

    def test_the_codex_hook_is_trusted_at_its_place_and_uninstall_restores_both_files(self) -> None:
        hooks = {"hooks": {"SessionStart": [ORCA_CODEX], "PreToolUse": [ORCA_CODEX]}}
        write(self.codex, json.dumps(hooks, indent=2) + "\n")
        write(self.config, CONFIG_TOML)
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 0, out)
        self.assertIn(f"add       codex hook: {self.codex}", out)
        self.assertIn(f"add       codex hook trust: {self.config}", out)
        groups = json.loads(read(self.codex))["hooks"]["PreToolUse"]
        self.assertEqual(groups[0], ORCA_CODEX)
        ours = groups[1]
        text = read(self.config)
        self.assertTrue(text.startswith(CONFIG_TOML), "the rest of config.toml stays as it was")
        state = tomllib.loads(text)["hooks"]["state"]
        self.assertEqual(state["orca-codex-home:pre_tool_use:0:0"]["trusted_hash"], "sha256:made-up")
        forms = {str(self.codex), self.codex.as_posix()}
        for form in forms:
            self.assertEqual(state[f"{form}:pre_tool_use:1:0"],
                             {"enabled": True, "trusted_hash": installer.codex_hash("pre_tool_use", ours)})
        before = text
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertIn(f"ok        codex hook trust: {self.config}", out)
        self.assertEqual(read(self.config), before)
        problems, out = self.quietly(installer.uninstall_hooks, False)
        self.assertEqual(problems, 0, out)
        self.assertEqual(read(self.config), CONFIG_TOML)
        self.assertEqual(json.loads(read(self.codex)), hooks)

    def test_codex_hash_is_its_hooks_settings_as_sorted_json(self) -> None:
        # The recipe, checked against the entries Codex wrote for Orca's own hooks on the owner's Windows machine:
        # SHA-256 of {"event_name", "hooks": [{"async", "command", "timeout", "type"}]} with sorted keys, no spaces.
        group = {"hooks": [{"type": "command", "command": "made-up-hook.cmd", "timeout": 10}]}
        text = '{"event_name":"pre_tool_use","hooks":[{"async":false,"command":"made-up-hook.cmd","timeout":10,"type":"command"}]}'
        self.assertEqual(installer.codex_hash("pre_tool_use", group), "sha256:" + hashlib.sha256(text.encode()).hexdigest())

    def test_a_config_codex_cant_take_the_entry_in_is_left_alone(self) -> None:
        write(self.codex, "{}\n")
        inline = 'hooks = { state = {} }\n'
        write(self.config, inline)
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 1, out)
        self.assertIn(f"conflict  codex hook trust: {self.config}", out)
        self.assertEqual(read(self.config), inline)

    def test_the_antigravity_hook_is_a_group_of_its_own(self) -> None:
        data = {"orca-status": ORCA_ANTIGRAVITY}
        write(self.antigravity, json.dumps(data, indent=2) + "\n")
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 0, out)
        written = json.loads(read(self.antigravity))
        self.assertEqual(written["orca-status"], ORCA_ANTIGRAVITY)
        handler = written[installer.ANTIGRAVITY_GROUP]["PreToolUse"][0]["hooks"][0]
        self.assertIn("hook --agent antigravity", handler["command"])
        self.quietly(installer.uninstall_hooks, False)
        self.assertEqual(json.loads(read(self.antigravity)), data)

    def test_a_file_that_isnt_json_is_reported_and_left_alone(self) -> None:
        write(self.claude, "{ not json\n")
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 1, out)
        self.assertIn(f"conflict  claude hook: {self.claude}", out)
        self.assertEqual(read(self.claude), "{ not json\n")

    def test_a_dry_run_writes_nothing(self) -> None:
        write(self.claude, "{}\n")
        problems, out = self.quietly(installer.install_hooks, True)
        self.assertIn(f"add       claude hook: {self.claude}", out)
        self.assertEqual(read(self.claude), "{}\n")

    def test_each_installed_hook_runs_the_check_and_the_check_says_so(self) -> None:
        write(self.claude, json.dumps(self.claude_settings(), indent=2) + "\n")
        write(self.codex, json.dumps({"hooks": {"PreToolUse": [ORCA_CODEX]}}, indent=2) + "\n")
        write(self.config, CONFIG_TOML)
        write(self.antigravity, json.dumps({"orca-status": ORCA_ANTIGRAVITY}, indent=2) + "\n")
        results, skipped = installer.guard_report()
        self.assertIn((False, f"claude hook: {self.claude} doesn't run the current check; run the installer"), results)
        self.quietly(installer.install_hooks, False)
        results, skipped = installer.guard_report()
        self.assertTrue(all(ok for ok, _ in results), results)
        labels = [label for _, label in results]
        for kind in ("antigravity", "claude", "codex"):
            self.assertIn(f"{kind} hook stops a comment holding a made-up key and lets one with ~ through", labels)
        self.assertIn(f"codex hook trust: {self.config} trusts the check's hook", labels)
        self.assertIn(("git hooks", "git is not on PATH"), skipped)

    def test_tools_that_arent_installed_are_skipped(self) -> None:
        problems, out = self.quietly(installer.install_hooks, False)
        self.assertEqual(problems, 0, out)
        for label in ("claude hook", "codex hook", "antigravity hook"):
            self.assertIn(f"skipped   {label}: not installed on this machine", out)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_a_worktree_refuses_to_install_the_hooks(self) -> None:
        write(self.claude, "{}\n")
        with mock.patch.object(installer, "linked_worktree", return_value=(True, self.tmp / "checkout")):
            with self.assertRaises(installer.WorktreeError):
                self.quietly(installer.install_guard, False)
        self.assertEqual(read(self.claude), "{}\n")


@unittest.skipIf(GIT is None or UV is None, "git or uv isn't on PATH")
class GitHookTests(GuardInstallCase):
    def repo(self, name: str) -> Path:
        path = self.tmp / name
        result = self.git("init", "-q", str(path))
        self.assertEqual(result.returncode, 0, result.stderr)
        for key, value in (("user.name", "Made Up"), ("user.email", "made-up@example.invalid"), ("commit.gpgsign", "false")):
            self.git("config", key, value, cwd=path)
        return path

    def own_hook(self, repo: Path, name: str) -> None:
        hook = repo / ".git" / "hooks" / name
        write(hook, f"#!/bin/sh\necho ran > {name}-ran\n")
        os.chmod(hook, 0o755)

    def commit(self, repo: Path, name: str, text: str) -> subprocess.CompletedProcess:
        write(repo / name, text)
        self.git("add", name, cwd=repo)
        return self.git("commit", "-q", "-m", f"Add {name}", cwd=repo)

    def test_the_folder_checks_each_push_and_runs_each_repositorys_own_hooks(self) -> None:
        problems, out = self.quietly(installer.install_git_hooks, False)
        self.assertEqual(problems, 0, out)
        self.assertIn(f"set       git hooks path: Git's global core.hooksPath = {installer.GIT_HOOKS_VALUE}", out)
        self.assertEqual(installer.global_hooks_path(), installer.GIT_HOOKS_VALUE)
        self.assertTrue((installer.git_hooks_folder() / "pre-push").is_file())
        self.assertIsNone(installer.push_works())  # refuses a made-up key, lets ~ through, runs the repo's own hook

        # Another of the repository's own hooks still runs, in the repository and in a linked worktree of it.
        repo = self.repo("work")
        self.own_hook(repo, "post-commit")
        self.assertEqual(self.commit(repo, "a.md", "one\n").returncode, 0)
        self.assertTrue((repo / "post-commit-ran").is_file())
        tree = self.tmp / "tree"
        self.assertEqual(self.git("worktree", "add", "-q", str(tree), cwd=repo).returncode, 0)
        self.assertEqual(self.commit(tree, "b.md", "two\n").returncode, 0)
        self.assertTrue((tree / "post-commit-ran").is_file())

        results, skipped = installer.guard_report()
        self.assertTrue(all(ok for ok, _ in results), results)
        problems, out = self.quietly(installer.install_git_hooks, False)
        self.assertIn(f"ok        git hooks: {installer.git_hooks_folder()}", out)

        problems, out = self.quietly(installer.uninstall_git_hooks, False)
        self.assertEqual(problems, 0, out)
        self.assertIsNone(installer.global_hooks_path())
        self.assertFalse(installer.git_hooks_folder().exists())
        self.assertFalse(installer.git_hooks_folder().parent.exists())

    def test_a_push_holding_the_home_folder_is_refused(self) -> None:
        self.quietly(installer.install_git_hooks, False)
        remote, repo = self.tmp / "remote.git", self.repo("work")
        self.git("init", "-q", "--bare", str(remote))
        self.commit(repo, "notes.md", f"The log is in {self.home}{os.sep}run.log\n")
        # The hook takes the home folder from USERPROFILE on Windows and from HOME elsewhere: here, the throwaway one.
        env = {"USERPROFILE": str(self.home), "HOME": str(self.home)}
        with mock.patch.dict(os.environ, env):
            result = self.git("push", "-q", str(remote), "HEAD:refs/heads/main", cwd=repo)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("the home folder in full, in commit", result.stderr)

    def test_a_file_in_the_folder_this_installer_didnt_write_is_kept(self) -> None:
        # Review F10: the installer neither writes over nor removes a hook it didn't write.
        mine = installer.git_hooks_folder() / "pre-push"
        write(mine, "#!/bin/sh\necho my own check\n")
        problems, out = self.quietly(installer.install_git_hooks, False)
        self.assertEqual(problems, 1, out)
        self.assertIn("pre-push wasn't written by this installer", out)
        self.assertEqual(read(mine), "#!/bin/sh\necho my own check\n")
        self.assertIsNone(installer.global_hooks_path())
        self.quietly(installer.uninstall_git_hooks, False)
        self.assertEqual(read(mine), "#!/bin/sh\necho my own check\n")

    def test_a_repositorys_hook_the_folder_cant_pass_on_is_reported(self) -> None:
        # Review F11: a reference-transaction hook can't run under the global path, so the repository hears so.
        self.quietly(installer.install_git_hooks, False)
        repo = self.repo("work")
        self.own_hook(repo, "reference-transaction")
        result = self.commit(repo, "a.md", "one\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("this repository's own reference-transaction hook doesn't run", result.stderr)
        clean = self.repo("clean")
        self.assertNotIn("doesn't run", self.commit(clean, "a.md", "one\n").stderr)

    def test_another_global_hooks_path_is_a_conflict(self) -> None:
        self.git("config", "--global", "core.hooksPath", "~/my-hooks")
        problems, out = self.quietly(installer.install_git_hooks, False)
        self.assertEqual(problems, 1, out)
        self.assertIn("Git's global core.hooksPath is already ~/my-hooks", out)
        self.assertEqual(installer.global_hooks_path(), "~/my-hooks")
        self.assertFalse(installer.git_hooks_folder().exists())
        results, _ = installer.guard_report()
        self.assertIn(False, [ok for ok, _ in results])

    def test_a_dry_run_changes_nothing(self) -> None:
        problems, out = self.quietly(installer.install_git_hooks, True)
        self.assertEqual(problems, 0, out)
        self.assertIsNone(installer.global_hooks_path())
        self.assertFalse(installer.git_hooks_folder().exists())


if __name__ == "__main__":
    unittest.main()
