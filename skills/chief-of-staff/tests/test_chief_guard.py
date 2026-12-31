from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest

SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_DIR.parents[1]
GUARD_PATH = SKILL_DIR / "scripts" / "chief_guard.py"

_MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")


def _load_guard():
    spec = importlib.util.spec_from_file_location("chief_of_staff_chief_guard_test", GUARD_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_non_chief_session_allows_everything() -> None:
    guard = _load_guard()
    claude_edit = json.dumps(
        {
            "tool_name": "Edit",
            "tool_input": {"file_path": "/repo/src/app.py"},
        }
    )
    claude_bash = json.dumps(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "git commit -m 'wip'"},
        }
    )
    agy_edit = json.dumps(
        {
            "conversationId": "conv-1",
            "cwd": "/repo",
            "toolCall": {
                "name": "write_to_file",
                "args": {"TargetFile": "/repo/src/app.py"},
            },
        }
    )

    for env in ({}, {"SKILLS_II_ROLE": "worker"}, {"SKILLS_II_ROLE": "orchestrator"}):
        assert guard.evaluate(claude_edit, env=env) == (0, "")
        assert guard.evaluate(claude_bash, env=env) == (0, "")
        code, out = guard.evaluate(agy_edit, env=env)
        assert code == 0
        assert json.loads(out) == {"decision": "allow"}
        assert guard.evaluate("{not valid json", env=env) == (0, "")


def test_chief_blocks_project_source_edits_across_claude_codex_and_agy() -> None:
    guard = _load_guard()
    env = {"SKILLS_II_ROLE": "chief"}

    for tool_name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        payload = json.dumps(
            {
                "cwd": "/repo",
                "tool_name": tool_name,
                "tool_input": {"file_path": "/repo/src/app.py"},
            }
        )
        code, reason = guard.evaluate(payload, env=env)
        assert code == 2, f"Expected exit code 2 for {tool_name}, got {(code, reason)}"
        assert "dispatch-workers" in reason
        assert "orchestrate-agents" in reason

    patch_code, patch_reason = guard.evaluate(
        json.dumps(
            {
                "cwd": "/repo",
                "tool_name": "apply_patch",
                "tool_input": {"patch": "*** Begin Patch\n*** Update File: src/app.py\n"},
            }
        ),
        env=env,
    )
    assert patch_code == 2
    assert "dispatch-workers" in patch_reason

    agy_payloads = (
        {
            "conversationId": "123",
            "cwd": "/repo",
            "toolCall": {
                "name": "write_to_file",
                "args": {"TargetFile": "/repo/src/app.py"},
            },
        },
        {
            "conversationId": "123",
            "cwd": "/repo",
            "toolCall": {
                "name": "write_file",
                "args": {"Path": "/repo/src/app.py"},
            },
        },
        {
            "conversationId": "123",
            "cwd": "/repo",
            "toolCall": {
                "name": "edit_file",
                "args": {"Path": "/repo/src/app.py"},
            },
        },
        {
            "conversationId": "123",
            "cwd": "/repo",
            "toolCall": {
                "name": "create_file",
                "args": {"Path": "/repo/src/app.py"},
            },
        },
        {
            "conversationId": "123",
            "cwd": "/repo",
            "toolCall": {
                "name": "replace_file_content",
                "args": {"TargetFile": "/repo/src/app.py"},
            },
        },
        {
            "conversationId": "123",
            "cwd": "/repo",
            "toolCall": {
                "name": "multi_replace_file_content",
                "args": {"TargetFile": "/repo/src/app.py"},
            },
        },
    )
    for raw_payload in agy_payloads:
        code, out = guard.evaluate(json.dumps(raw_payload), env=env)
        assert code == 0
        parsed = json.loads(out)
        assert parsed["decision"] == "deny"
        assert "dispatch-workers" in parsed["reason"]
        assert "orchestrate-agents" in parsed["reason"]

    for denied_file_tool in ("delete_file", "remove_file", "move_file", "rename_file"):
        code, _ = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": denied_file_tool, "tool_input": {"path": "/repo/src/app.py"}}),
            env=env,
        )
        assert code == 2

    denied_commands = (
        "git commit -m 'test'",
        "git push origin main",
        "git merge feat/x",
        "git rebase main",
        "git reset --hard HEAD~1",
        "git checkout -b feat/new",
        "npm run build",
        "echo 'hack' > /repo/src/app.py",
        "echo 'hack'>/repo/src/app.py",
        "cat src/a.py >> src/b.py",
        "sed -i '' 's/a/b/' src/app.py",
        "git status && git commit -m 'sneaky'",
    )
    for cmd in denied_commands:
        claude_code, claude_reason = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": "Bash", "tool_input": {"command": cmd}}),
            env=env,
        )
        assert claude_code == 2, f"Expected Claude Bash deny for {cmd!r}, got {(claude_code, claude_reason)}"
        assert "dispatch-workers" in claude_reason

        agy_code, agy_out = guard.evaluate(
            json.dumps(
                {
                    "conversationId": "123",
                    "cwd": "/repo",
                    "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                }
            ),
            env=env,
        )
        assert agy_code == 0, f"Expected AGY exit 0 JSON deny for {cmd!r}"
        assert json.loads(agy_out)["decision"] == "deny"

    allowed_commands = (
        "git status",
        f"git -C {REPO_ROOT} log -n 5 --oneline",
        "gh issue list --state open",
        "gh api repos/example/project --method GET",
        "gh api repos/example/project -XGET",
        "python3 skills/chief-of-staff/scripts/briefing_board.py --state-json ~/.local/state/skills-ii/state.json --snapshot ~/.local/state/skills-ii/briefing.html",
        f"python3 skills/chief-of-staff/scripts/setup_init.py --repo-root {REPO_ROOT} --fleet-config ~/.config/skills-ii/fleet.json",
        "ls -la src 2>/dev/null",
        "head -n 20 README.md",
        "head -n 20 README.md | tail -n 5",
        "cat README.md",
        "git status 2>&1 | head -5",
        "git log | head -20",
        "LC_ALL=C git status",
        "NO_COLOR=1 gh issue list --state open",
        "sed -n '1,20p' README.md",
        "sed -n '1,$p' README.md",
        "git log | sed -n '1,20p'",
        "sort -u README.md",
        "uniq -c README.md",
        "rg --line-number chief README.md",
        r"rg \$foo README.md",
        "rg '$foo' README.md",
        "jq '.a > 1' .agents/orchestration.json",
        "jq '.a | .b' .agents/orchestration.json",
        'echo "$HOME"',
        "ps aux",
        "find . -maxdepth 2 -name '*.md'",
    )
    for cmd in allowed_commands:
        claude_code, claude_out = guard.evaluate(
            json.dumps({"cwd": str(REPO_ROOT), "tool_name": "Bash", "tool_input": {"command": cmd}}),
            env=env,
        )
        assert (claude_code, claude_out) == (0, ""), f"Expected allow for {cmd!r}, got {(claude_code, claude_out)}"

        agy_code, agy_out = guard.evaluate(
            json.dumps(
                {
                    "conversationId": "123",
                    "cwd": str(REPO_ROOT),
                    "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                }
            ),
            env=env,
        )
        assert agy_code == 0
        assert json.loads(agy_out) == {"decision": "allow"}


@pytest.mark.parametrize(
    "command",
    [
        "sed -n '1w /repo/src/app.py' README.md",
        "sed 's/a/b/w /repo/src/app.py' README.md",
        "PATH=/repo/untrusted cat README.md",
        "env PATH=/repo/untrusted cat README.md",
        "/usr/bin/env PATH=/repo/untrusted cat README.md",
        "PYTHONPATH=/repo/untrusted python3 skills/chief-of-staff/scripts/setup_init.py --repo-root /repo",
        "env cat README.md",
        "command cat README.md",
    ],
)
def test_chief_rejects_sed_scripts_and_command_environment_changes(command: str) -> None:
    guard = _load_guard()
    # Both shell strings and direct argv must reject scripts/wrappers instead of
    # approving the apparent read command after stripping an environment prefix.
    for tool_input in ({"cmd": command}, {"argv": shlex.split(command)}):
        code, _ = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": "exec_command", "tool_input": tool_input}),
            env={"SKILLS_II_ROLE": "chief"},
        )
        assert code == 2, f"Expected denial for {tool_input!r}"


def test_chief_blocks_shell_substitution_python_flags_git_c_utility_flags_and_codex_tools(
    tmp_path: Path,
) -> None:
    guard = _load_guard()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}

    bypass_commands = (
        # 1. Double-quoted command substitution, backticks, process substitution, <> redirection, & all non-/dev/null redir
        'echo "status: $(git status)"',
        f'echo ok > "{REPO_ROOT}/.agents/orchestration.json"',
        'echo "$(git commit -m evil)"',
        'echo "`git push origin main`"',
        'echo "$(echo pwn > /repo/src/app.py)"',
        "cat <(git commit -m evil)",
        "echo hi >(tee /repo/src/app.py)",
        "cat <> /repo/src/app.py",
        "cat <>/repo/src/app.py",
        "echo hi 3>/dev/null",
        "echo hi &>/dev/null",
        "cat <<EOF\nhello\nEOF",
        "git status\ngit commit -m evil",
        "git status &",
        "(git status)",
        'echo pwn > ~/.config/skills-ii/".."/".."/".."/repo/src/app.py',
        "echo hi > ~/.config/skills-ii/ok>/repo/src/app.py",
        'echo ok > "~/ok"',
        # 1b. Executable path spoofing & variable expansion on non-echo/printf commands
        "./scripts/test",
        "/tmp/evil/git status",
        'git diff "$(echo --output=/repo/src/app.py)"',
        "find . $(echo -delete)",
        'ec$(echo ho) pwn',
        "git status $HOME",
        'rg "$FOO" README.md',
        "cat ${HOME}/secret",
        'git -C "$HOME/repo" status',
        "echo $'hello\\nworld'",
        # 1c. B1 inline env hijacks & env/command wrappers
        "PATH=/tmp/evil git status",
        "IFS=: git status",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=id git status",
        "PYTHONSTARTUP=/tmp/evil.py python3 skills/chief-of-staff/scripts/redact.py",
        "NODE_OPTIONS=--require=/tmp/evil.js node ~/.agents/skills/track-work/scripts/issue.mjs claims",
        "TRACK_WORK_GH=/tmp/pwn node ~/.agents/skills/track-work/scripts/issue.mjs claims --json",
        "CUSTOM_GH=/tmp/pwn gh issue list",
        "LD_PRELOAD=/tmp/evil.so ls",
        "DYLD_INSERT_LIBRARIES=/tmp/evil.dylib ls",
        "BASH_ENV=/tmp/evil.sh ls",
        "ENV=/tmp/evil.sh ls",
        "RIPGREP_CONFIG_PATH=/tmp/evil.rc rg chief README.md",
        "GH_HOST=evil.example gh issue list",
        "SKILLS_II_ROLE=worker git commit -m evil",
        "env git status",
        "command git status",
        # 2. Untrusted python script paths, safe_exec/chief_guard denial & dangerous output flags
        "python3 ~/.config/skills-ii/setup_init.py --repo-root /repo",
        "python3 /tmp/briefing_board.py --snapshot ~/.local/state/skills-ii/b.html",
        "python3 /other-dir/chief-of-staff/scripts/setup_init.py --repo-root /repo",
        "python3 skills/chief-of-staff/scripts/briefing_board.py --snapshot /repo/src/app.py",
        "python3 skills/chief-of-staff/scripts/briefing_board.py --live-bootstrap-file=/repo/src/url.txt",
        "python3 skills/chief-of-staff/scripts/briefing_board.py --live-bootstrap-file=~/.local/state/skills-ii/url.txt",
        "python3 skills/chief-of-staff/scripts/briefing_board.py --cache /repo/src/cache.json",
        "python3 skills/chief-of-staff/scripts/briefing_board.py --journal /repo/src/journal.jsonl",
        "python3 skills/chief-of-staff/scripts/setup_init.py --repo-root /repo --fleet-config /repo/src/fleet.json",
        "python3 skills/dispatch-workers/scripts/safe_exec.py --help",
        "python3 skills/chief-of-staff/scripts/chief_guard.py",
        "python3 -c \"open('/repo/src/app.py', 'w').write('x')\"",
        # 3. B2 git -c / --config-env / --output / --exec-path / --git-dir / --work-tree / -C untrusted / grep -O
        'git -c alias.status="!touch pwn" status',
        "git -calias.x=!sh status",
        "git --config-env=core.fsmonitor=EVIL status",
        "git --exec-path=/tmp/x status",
        "git --exec-path /tmp/x status",
        "git --git-dir=/tmp/x status",
        "git --work-tree=/tmp/x status",
        "git -p log",
        "git --paginate log",
        "git diff --ext-diff",
        "git diff --textconv",
        "git grep -O sh chief",
        "git grep -Osh chief",
        "git grep -nO sh chief",
        "git grep --open-files-in-pager=sh chief",
        "git -C ~/.local/state/skills-ii/evil status",
        "git -C /tmp/evil status",
        "git -C/tmp/evil status",
        "git diff --output=/repo/src/app.py",
        "git log --output /repo/src/app.py",
        "git branch -Dmain",
        "git branch -dmain",
        "git branch -mnewname",
        "git branch -u=origin/main",
        "git branch -uorigin/main",
        "git branch --edit-description",
        "git config --edit",
        "git config -l -f/tmp/evil",
        "git config --list --remove-section foo",
        "git config --list --rename-section foo bar",
        # 4. B3 Utility mutating / exec flags
        "sed -Ei 's/a/b/' src/app.py",
        "sed --in-place 's/a/b/' src/app.py",
        "sed -f evil.sed src/app.py",
        "sed -n 'w /repo/src/app.py' README.md",
        "sed -n '1w /repo/src/app.py' README.md",
        "sed -n '1p' -e 'w /repo/src/app.py' README.md",
        "sed 's/.*/id/e' README.md",
        "sort -o /repo/src/app.py README.md",
        "sort -uo /repo/src/app.py README.md",
        "sort --output=/repo/src/app.py README.md",
        "uniq README.md /repo/src/app.py",
        "uniq -c README.md /repo/src/app.py",
        "rg --pre sh chief README.md",
        "rg --pre=sh chief README.md",
        "find . -exec rm {} +",
        "find . -fprint0 /repo/src/app.py",
        "find . -fls /repo/src/app.py",
        "find . -delete",
        # 5. B7 gh noun allowlist & api attached short flags
        "gh secret list",
        "gh ssh-key list",
        "gh extension list",
        "gh alias list",
        "gh issue create --title x",
        "gh api repos/example/project -XPOST",
        "gh api repos/example/project -f title=pwn",
        "gh api repos/example/project -Fcount=1",
        "gh api repos/example/project --field=title=pwn",
        "gh api repos/example/project --raw-field=body=x",
        "gh api repos/example/project --input=/tmp/body.json",
    )

    for cmd in bypass_commands:
        code, reason = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": "Bash", "tool_input": {"command": cmd}}),
            env=env,
        )
        assert code == 2, f"Expected bypass command to be denied: {cmd!r}, got {(code, reason)}"

    # 5. Codex shell tools (exec_command, shell_command string & argv, write_stdin, send_command_input)
    for codex_shell in ("exec_command", "shell_command"):
        deny_str_code, _ = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": codex_shell, "tool_input": {"cmd": "git commit -m x"}}),
            env=env,
        )
        assert deny_str_code == 2

        allow_str_code, allow_str_out = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": codex_shell, "tool_input": {"cmd": "git status"}}),
            env=env,
        )
        assert (allow_str_code, allow_str_out) == (0, "")

        deny_argv_code, _ = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": codex_shell, "tool_input": {"argv": ["git", "push"]}}),
            env=env,
        )
        assert deny_argv_code == 2

        deny_bash_c_argv, _ = guard.evaluate(
            json.dumps(
                {
                    "cwd": "/repo",
                    "tool_name": codex_shell,
                    "tool_input": {"argv": ["bash", "-c", "git commit -m x"]},
                }
            ),
            env=env,
        )
        assert deny_bash_c_argv == 2

        allow_argv_code, allow_argv_out = guard.evaluate(
            json.dumps(
                {
                    "cwd": "/repo",
                    "tool_name": codex_shell,
                    "tool_input": {"argv": ["git", "status"]},
                }
            ),
            env=env,
        )
        assert (allow_argv_code, allow_argv_out) == (0, "")

    for stdin_tool in ("write_stdin", "send_command_input"):
        code, _ = guard.evaluate(
            json.dumps({"cwd": "/repo", "tool_name": stdin_tool, "tool_input": {"chars": "git commit\n"}}),
            env=env,
        )
        assert code == 2


def test_chief_allows_orchestration_config_and_fails_closed_on_bad_json(tmp_path: Path) -> None:
    guard = _load_guard()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}

    allowed_paths = (
        ".agents/orchestration.json",
        "/repo/.agents/orchestration.json",
        "/repo/.agents/orchestration-overlay.md",
        "~/.config/skills-ii/fleet.json",
        "~/.config/chief-of-staff/fleet.json",
        "~/.local/state/skills-ii/briefing.html",
        "~/.local/state/chief-of-staff/state.json",
        f"{fake_home}/.config/skills-ii/fleet.json",
        f"{fake_home}/.local/state/skills-ii/state.json",
        f"{fake_home}/.gemini/antigravity/brain/conv-1/briefing.md",
        f"{fake_home}/.gemini/antigravity-cli/brain/conv-2/notes.md",
        f"{fake_home}/.gemini/antigravity-ide/brain/conv-3/plan.md",
    )
    for path in allowed_paths:
        assert guard._allowed_chief_path(path, cwd="/repo", env=env) is True, f"Expected allowed: {path}"
        code, out = guard.evaluate(
            json.dumps(
                {
                    "cwd": "/repo",
                    "tool_name": "Write",
                    "tool_input": {"file_path": path},
                }
            ),
            env=env,
        )
        assert (code, out) == (0, ""), f"Expected Write allow for {path}, got {(code, out)}"

    # Relative or repo-local .agents/orchestration* writes without cwd must fail closed
    assert guard._allowed_chief_path(".agents/orchestration.json", cwd=None, env=env) is False
    assert guard._allowed_chief_path("/repo/.agents/orchestration.json", cwd=None, env=env) is False
    assert guard._allowed_chief_path("/other-worktree/.agents/orchestration.json", cwd="/repo", env=env) is False
    no_cwd_code, _ = guard.evaluate(
        json.dumps({"tool_name": "Write", "tool_input": {"file_path": ".agents/orchestration.json"}}),
        env=env,
    )
    assert no_cwd_code == 2
    no_cwd_abs_code, _ = guard.evaluate(
        json.dumps({"tool_name": "Write", "tool_input": {"file_path": "/repo/.agents/orchestration.json"}}),
        env=env,
    )
    assert no_cwd_abs_code == 2
    ok_with_cwd_code, ok_with_cwd_out = guard.evaluate(
        json.dumps({"cwd": "/repo", "tool_name": "Write", "tool_input": {"file_path": "/repo/.agents/orchestration.json"}}),
        env=env,
    )
    assert (ok_with_cwd_code, ok_with_cwd_out) == (0, "")

    # Ancestor symlink checks
    repo_dir = tmp_path / "repo"
    src_dir = repo_dir / "src"
    src_dir.mkdir(parents=True)
    (repo_dir / ".agents").symlink_to(src_dir)
    assert guard._allowed_chief_path(".agents/orchestration.json", cwd=str(repo_dir), env=env) is False

    (fake_home / ".config").mkdir()
    (fake_home / ".config" / "skills-ii").symlink_to(src_dir)
    assert guard._allowed_chief_path("~/.config/skills-ii/fleet.json", cwd=str(repo_dir), env=env) is False

    rejected_paths = (
        "/repo/.config/skills-ii/../../src/app.py",
        "~/.config/skills-ii/../../src/app.py",
        ".agents/../src/app.py",
        "/repo/src/app.py",
        "/repo/.agents/hooks.json",
        f"{fake_home}/.gemini/antigravity/settings.json",
    )
    for path in rejected_paths:
        assert guard._allowed_chief_path(path, cwd="/repo", env=env) is False, f"Expected rejected: {path}"

    for bad_input in ("", "{not-json", "[]", "123"):
        code, reason = guard.evaluate(bad_input, env=env)
        assert code == 2
        assert reason != ""


@contextmanager
def _non_tmp_workdir(tmp_path: Path) -> Iterator[Path]:
    """Yield a temp directory outside /tmp, /var/tmp, and TMPDIR/TMP/TEMP."""
    resolved = tmp_path.resolve()
    tmp_roots: list[Path] = [Path("/tmp"), Path("/private/tmp"), Path("/var/tmp"), Path("/private/var/tmp")]  # nosec B108
    for key in ("TMPDIR", "TMP", "TEMP"):
        val = (os.environ.get(key) or "").strip()
        if val:
            tmp_roots.append(Path(val).expanduser().resolve())
    if not any(resolved == root or resolved.is_relative_to(root) for root in tmp_roots):
        yield tmp_path
        return
    cache_dir = REPO_ROOT / ".pytest_cache"
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as raw_dir:
        yield Path(raw_dir)


def test_chief_allows_symlinked_plugin_and_skill_scripts_and_blocks_untrusted_symlinks(
    tmp_path: Path,
) -> None:
    guard = _load_guard()
    real_setup = REPO_ROOT / "skills" / "chief-of-staff" / "scripts" / "setup_init.py"
    real_briefing = REPO_ROOT / "skills" / "chief-of-staff" / "scripts" / "briefing_board.py"

    with _non_tmp_workdir(tmp_path) as base_dir:
        fake_home = base_dir / "home"
        project_cwd = base_dir / "project"
        fake_home.mkdir()
        project_cwd.mkdir()

        # Legitimate symlinked installs: Antigravity plugin, Claude skill, Codex skill.
        agy_plugin = fake_home / ".gemini" / "config" / "plugins" / "skills-ii"
        agy_plugin.parent.mkdir(parents=True)
        agy_plugin.symlink_to(REPO_ROOT, target_is_directory=True)

        claude_skill = fake_home / ".claude" / "skills" / "chief-of-staff"
        claude_skill.parent.mkdir(parents=True)
        claude_skill.symlink_to(REPO_ROOT / "skills" / "chief-of-staff", target_is_directory=True)

        codex_skill = fake_home / ".codex" / "skills" / "chief-of-staff"
        codex_skill.parent.mkdir(parents=True)
        codex_skill.symlink_to(REPO_ROOT / "skills" / "chief-of-staff", target_is_directory=True)

        env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}

        allowed_symlink_cmds = (
            f"python3 ~/.gemini/config/plugins/skills-ii/skills/chief-of-staff/scripts/setup_init.py --repo-root {project_cwd} --fleet-config ~/.config/skills-ii/fleet.json",
            "python3 ~/.gemini/config/plugins/skills-ii/skills/chief-of-staff/scripts/briefing_board.py --snapshot ~/.local/state/skills-ii/briefing.html",
            f"python3 ~/.claude/skills/chief-of-staff/scripts/setup_init.py --repo-root {project_cwd} --fleet-config ~/.config/skills-ii/fleet.json",
            "python3 ~/.claude/skills/chief-of-staff/scripts/briefing_board.py --snapshot ~/.local/state/skills-ii/briefing.html",
            f"python3 ~/.codex/skills/chief-of-staff/scripts/setup_init.py --repo-root {project_cwd} --fleet-config ~/.config/skills-ii/fleet.json",
            "python3 ~/.codex/skills/chief-of-staff/scripts/briefing_board.py --snapshot ~/.local/state/skills-ii/briefing.html",
        )
        for cmd in allowed_symlink_cmds:
            for active_cwd in (str(project_cwd), str(fake_home)):
                code, out = guard.evaluate(
                    json.dumps({"cwd": active_cwd, "tool_name": "Bash", "tool_input": {"command": cmd}}),
                    env=env,
                )
                assert (code, out) == (
                    0,
                    "",
                ), f"Expected symlinked install allow for {cmd!r} (cwd={active_cwd}), got {(code, out)}"

                agy_code, agy_out = guard.evaluate(
                    json.dumps(
                        {
                            "conversationId": "conv-sym",
                            "cwd": active_cwd,
                            "toolCall": {"name": "run_command", "args": {"CommandLine": cmd}},
                        }
                    ),
                    env=env,
                )
                assert agy_code == 0
                assert json.loads(agy_out) == {"decision": "allow"}

        # Attack 0: symlinks planted directly under $HOME when cwd == $HOME (outside standard install roots).
        home_evil_dir = fake_home / "evil_scripts"
        home_evil_dir.symlink_to(REPO_ROOT / "skills" / "chief-of-staff" / "scripts", target_is_directory=True)
        home_skills_dir = fake_home / "skills"
        home_skills_dir.mkdir()
        (home_skills_dir / "chief-of-staff").symlink_to(
            REPO_ROOT / "skills" / "chief-of-staff", target_is_directory=True
        )
        for home_attack_cmd in (
            f"python3 ~/evil_scripts/setup_init.py --repo-root {project_cwd}",
            f"python3 ~/skills/chief-of-staff/scripts/setup_init.py --repo-root {project_cwd}",
        ):
            code, reason = guard.evaluate(
                json.dumps({"cwd": str(fake_home), "tool_name": "Bash", "tool_input": {"command": home_attack_cmd}}),
                env=env,
            )
            assert code == 2, f"Expected deny for cwd==$HOME attack {home_attack_cmd!r}, got {(code, reason)}"

        # Attack 1: symlink planted under ~/.config/skills-ii (Chief-writable root).
        cfg_dir = fake_home / ".config" / "skills-ii"
        cfg_dir.mkdir(parents=True)
        (cfg_dir / "setup_init.py").symlink_to(real_setup)

        state_dir = fake_home / ".local" / "state" / "skills-ii"
        state_dir.mkdir(parents=True)
        (state_dir / "briefing_board.py").symlink_to(real_briefing)

        # Attack 2: symlink planted under <cwd>.
        cwd_skills_dir = project_cwd / "skills"
        cwd_skills_dir.mkdir()
        (cwd_skills_dir / "chief-of-staff").symlink_to(
            REPO_ROOT / "skills" / "chief-of-staff", target_is_directory=True
        )
        cwd_link_dir = project_cwd / "evil_scripts"
        cwd_link_dir.mkdir()
        (cwd_link_dir / "setup_init.py").symlink_to(real_setup)

        # Attack 3: symlink in neutral dir pointing to an untrusted script file.
        untrusted_dir = base_dir / "untrusted"
        untrusted_dir.mkdir()
        fake_script = untrusted_dir / "setup_init.py"
        fake_script.write_text("print('pwn')\n", encoding="utf-8")
        neutral_link = fake_home / ".claude" / "skills" / "evil-link"
        neutral_link.symlink_to(untrusted_dir, target_is_directory=True)

        # Attack 4: leaf .py symlink in a neutral directory (legitimate installs symlink dirs, never leaf .py files).
        neutral_leaf_dir = fake_home / ".claude" / "skills" / "chief-leaf"
        neutral_leaf_dir.mkdir(parents=True)
        neutral_leaf_link = neutral_leaf_dir / "setup_init.py"
        neutral_leaf_link.symlink_to(real_setup)

        # Attack 5: directory symlink and leaf symlink planted under $TMPDIR.
        custom_tmpdir = base_dir / "custom_tmpdir"
        custom_tmpdir.mkdir()
        tmpdir_dir_link = custom_tmpdir / "skills-ii"
        tmpdir_dir_link.symlink_to(REPO_ROOT, target_is_directory=True)
        tmpdir_leaf_link = custom_tmpdir / "setup_init.py"
        tmpdir_leaf_link.symlink_to(real_setup)
        env_with_tmpdir = {**env, "TMPDIR": str(custom_tmpdir)}

        # Attack 6: symlink planted under /tmp.
        with tempfile.TemporaryDirectory(dir="/tmp") as raw_tmp:  # nosec B108
            tmp_link = Path(raw_tmp) / "setup_init.py"
            tmp_link.symlink_to(real_setup)

            denied_symlink_cmds = (
                f"python3 {tmp_link} --repo-root {project_cwd}",
                f"python3 {tmpdir_dir_link}/skills/chief-of-staff/scripts/setup_init.py --repo-root {project_cwd}",
                f"python3 {tmpdir_leaf_link} --repo-root {project_cwd}",
                f"python3 {neutral_leaf_link} --repo-root {project_cwd}",
                f"python3 ~/.config/skills-ii/setup_init.py --repo-root {project_cwd}",
                "python3 ~/.local/state/skills-ii/briefing_board.py --snapshot ~/.local/state/skills-ii/b.html",
                f"python3 skills/chief-of-staff/scripts/setup_init.py --repo-root {project_cwd}",
                f"python3 {project_cwd}/skills/chief-of-staff/scripts/setup_init.py --repo-root {project_cwd}",
                f"python3 evil_scripts/setup_init.py --repo-root {project_cwd}",
                f"python3 ~/.claude/skills/evil-link/setup_init.py --repo-root {project_cwd}",
                f"python3 ~/.gemini/config/plugins/skills-ii/skills/chief-of-staff/scripts/../scripts/setup_init.py --repo-root {project_cwd}",
            )
            for cmd in denied_symlink_cmds:
                code, reason = guard.evaluate(
                    json.dumps({"cwd": str(project_cwd), "tool_name": "Bash", "tool_input": {"command": cmd}}),
                    env=env_with_tmpdir,
                )
                assert code == 2, f"Expected symlink attack deny for {cmd!r}, got {(code, reason)}"


def test_chief_guard_cli_main_stdout_and_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    guard = _load_guard()
    monkeypatch.setenv("SKILLS_II_ROLE", "chief")

    monkeypatch.setattr(
        sys,
        "stdin",
        type(
            "FakeStdin",
            (),
            {
                "read": staticmethod(
                    lambda: json.dumps({"tool_name": "Edit", "tool_input": {"file_path": "/repo/src/app.py"}})
                )
            },
        )(),
    )
    assert guard.main([]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "dispatch-workers" in captured.err

    monkeypatch.setattr(
        sys,
        "stdin",
        type(
            "FakeStdin",
            (),
            {
                "read": staticmethod(
                    lambda: json.dumps(
                        {
                            "conversationId": "c1",
                            "cwd": "/repo",
                            "toolCall": {"name": "write_file", "args": {"Path": "/repo/src/app.py"}},
                        }
                    )
                )
            },
        )(),
    )
    assert guard.main([]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out)["decision"] == "deny"


def test_skill_package_frontmatter_line_budget_and_links() -> None:
    skill_md = SKILL_DIR / "SKILL.md"
    assert skill_md.is_file(), "Missing SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 240, f"SKILL.md line count {len(lines)} exceeds 240"
    assert len(text) // 4 <= 5000, f"SKILL.md estimated tokens {len(text) // 4} exceeds 5000"

    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    _, fm_block, _ = text.split("---\n", 2)
    fm: dict[str, str] = {}
    for line in fm_block.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            fm[k.strip()] = v.strip()

    assert fm.get("name") == "chief-of-staff"
    assert fm.get("license") == "MIT"
    desc = fm.get("description", "")
    assert 1 <= len(desc) <= 1024
    assert "Use when " in desc
    assert "Not for " in desc

    license_path = SKILL_DIR / "LICENSE"
    assert license_path.is_file(), "Missing LICENSE"
    assert license_path.read_text(encoding="utf-8") == (REPO_ROOT / "LICENSE").read_text(encoding="utf-8")

    openai_yaml = SKILL_DIR / "agents" / "openai.yaml"
    assert openai_yaml.is_file(), "Missing agents/openai.yaml"
    yaml_text = openai_yaml.read_text(encoding="utf-8")
    for required_key in ("interface:", "display_name:", "short_description:", "default_prompt:"):
        assert required_key in yaml_text
    short_desc_match = re.search(r'^\s*short_description:\s*"([^"]+)"', yaml_text, flags=re.MULTILINE)
    assert short_desc_match is not None
    assert 25 <= len(short_desc_match.group(1)) <= 64

    ref_dir = SKILL_DIR / "references"
    assert (ref_dir / "modes.md").is_file()
    assert (ref_dir / "wake-hooks.md").is_file()

    md_files = [skill_md, *sorted(ref_dir.glob("*.md"))]
    for md_file in md_files:
        md_text = md_file.read_text(encoding="utf-8")
        for match in _MARKDOWN_LINK_RE.finditer(md_text):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (md_file.parent / target).resolve()
            assert resolved.exists(), f"Dangling relative link {target!r} in {md_file.relative_to(REPO_ROOT)}"


def test_chief_guard_line_budget_and_unknown_tools_fail_closed() -> None:
    guard = _load_guard()
    line_count = len(GUARD_PATH.read_text(encoding="utf-8").splitlines())
    assert line_count <= 850, f"chief_guard.py line count {line_count} exceeds 850-line PEP-8 cap"

    env = {"SKILLS_II_ROLE": "chief"}
    for unknown in ("CustomMutateTool", "mcp__github__merge_pull_request", "arbitrary_exec"):
        code, reason = guard.evaluate(
            json.dumps({"cwd": str(REPO_ROOT), "tool_name": unknown, "tool_input": {}}),
            env=env,
        )
        assert code == 2, f"Expected fail-closed deny for unknown tool {unknown!r}"
        assert "unknown tool denied fail-closed" in reason
        assert "dispatch-workers" in reason

        agy_code, agy_out = guard.evaluate(
            json.dumps({"conversationId": "c1", "cwd": str(REPO_ROOT), "toolCall": {"name": unknown, "args": {}}}),
            env=env,
        )
        assert agy_code == 0
        parsed = json.loads(agy_out)
        assert parsed["decision"] == "deny"
        assert "unknown tool denied fail-closed" in parsed["reason"]

    for ro_tool in ("Read", "Grep", "Glob", "Agent", "read_file", "invoke_subagent", "swarm", "create_thread"):
        code, out = guard.evaluate(
            json.dumps({"cwd": str(REPO_ROOT), "tool_name": ro_tool, "tool_input": {}}),
            env=env,
        )
        assert (code, out) == (0, ""), f"Expected passthrough allow for {ro_tool!r}, got {(code, out)}"


def test_chief_b4_setup_init_and_briefing_board_repo_root_and_flags(tmp_path: Path) -> None:
    guard = _load_guard()
    with _non_tmp_workdir(tmp_path) as base_dir:
        fake_home = base_dir / "home"
        good_repo = base_dir / "good-repo"
        fake_home.mkdir()
        good_repo.mkdir()
        chief_state = fake_home / ".local" / "state" / "skills-ii"
        chief_state.mkdir(parents=True)
        link_repo = base_dir / "link-repo"
        link_repo.symlink_to(good_repo, target_is_directory=True)
        env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}

        # Omitted --repo-root on setup_init.py validates cwd.
        code, out = guard.evaluate(
            json.dumps({
                "cwd": str(REPO_ROOT),
                "tool_name": "Bash",
                "tool_input": {"command": "python3 skills/chief-of-staff/scripts/setup_init.py"},
            }),
            env=env,
        )
        assert (code, out) == (0, "")

        for bad_cwd in ("/", str(fake_home), "/tmp", str(chief_state)):
            code, _ = guard.evaluate(
                json.dumps({
                    "cwd": bad_cwd,
                    "tool_name": "Bash",
                    "tool_input": {"command": f"python3 {REPO_ROOT}/skills/chief-of-staff/scripts/setup_init.py"},
                }),
                env=env,
            )
            assert code == 2, f"Expected deny for omitted --repo-root with bad cwd={bad_cwd!r}"

        for bad_root in ("/", str(fake_home), "/etc", "/tmp", str(chief_state), str(link_repo), str(base_dir / "missing")):
            cmd = f"python3 {REPO_ROOT}/skills/chief-of-staff/scripts/setup_init.py --repo-root {bad_root}"
            code, _ = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": cmd}}),
                env=env,
            )
            assert code == 2, f"Expected deny for setup_init --repo-root {bad_root!r}"

        # Repeatable --repo-root and valid state flags on briefing_board.py --collect.
        ok_collect = (
            f"python3 {REPO_ROOT}/skills/chief-of-staff/scripts/briefing_board.py --collect "
            f"--repo-root {good_repo} --repo-root {REPO_ROOT} "
            "--fleet-config ~/.config/skills-ii/fleet.json "
            "--journal ~/.local/state/skills-ii/chief-journal.jsonl "
            "--cache ~/.local/state/skills-ii/briefing-cache.json "
            "--snapshot ~/.local/state/skills-ii/briefing.html --format markdown"
        )
        assert guard.evaluate(
            json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": ok_collect}}),
            env=env,
        ) == (0, "")

        bad_repeat = (
            f"python3 {REPO_ROOT}/skills/chief-of-staff/scripts/briefing_board.py --collect "
            f"--repo-root {good_repo} --repo-root /etc"
        )
        code, _ = guard.evaluate(
            json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": bad_repeat}}),
            env=env,
        )
        assert code == 2

        # git -C symlink & Chief-writable cwd denied.
        for bad_git_cwd, bad_git_cmd in (
            (str(chief_state), "git status"),
            (str(good_repo), f"git -C {link_repo} status"),
            (str(good_repo), f"git -C {chief_state} status"),
        ):
            code, _ = guard.evaluate(
                json.dumps({"cwd": bad_git_cwd, "tool_name": "Bash", "tool_input": {"command": bad_git_cmd}}),
                env=env,
            )
            assert code == 2, f"Expected git deny for cwd={bad_git_cwd!r}, cmd={bad_git_cmd!r}"


def test_chief_b8_track_work_readonly_vs_mutating_and_symlinks(tmp_path: Path) -> None:
    guard = _load_guard()
    with _non_tmp_workdir(tmp_path) as base_dir:
        fake_home = base_dir / "home"
        project_cwd = base_dir / "project"
        real_tw = base_dir / "track-work-release" / "scripts"
        real_tw.mkdir(parents=True)
        (real_tw / "queue.mjs").write_text("console.log('{}');\n", encoding="utf-8")
        (real_tw / "issue.mjs").write_text("console.log('{}');\n", encoding="utf-8")
        fake_home.mkdir()
        project_cwd.mkdir()

        # Standard symlinked install dir: ~/.agents/skills/track-work -> release dir, ~/.claude/skills/track-work -> ~/.agents/skills/track-work.
        agents_skills = fake_home / ".agents" / "skills"
        agents_skills.mkdir(parents=True)
        (agents_skills / "track-work").symlink_to(real_tw.parent, target_is_directory=True)
        claude_skills = fake_home / ".claude" / "skills"
        claude_skills.mkdir(parents=True)
        (claude_skills / "track-work").symlink_to(agents_skills / "track-work", target_is_directory=True)

        # Leaf .mjs symlink attack inside a standard install root.
        leaf_dir = fake_home / ".codex" / "skills" / "track-work" / "scripts"
        leaf_dir.mkdir(parents=True)
        (leaf_dir / "issue.mjs").symlink_to(real_tw / "issue.mjs")

        # Symlink under cwd attack.
        cwd_tw_parent = project_cwd / ".agents" / "skills"
        cwd_tw_parent.mkdir(parents=True)
        (cwd_tw_parent / "track-work").symlink_to(real_tw.parent, target_is_directory=True)

        env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}
        allowed_tw = (
            "node ~/.agents/skills/track-work/scripts/queue.mjs --repo iliaim/skills_ii",
            "node ~/.claude/skills/track-work/scripts/issue.mjs help",
            "node ~/.agents/skills/track-work/scripts/issue.mjs --help",
            "node ~/.agents/skills/track-work/scripts/issue.mjs ready --repo iliaim/skills_ii",
            "node ~/.agents/skills/track-work/scripts/issue.mjs claims --json --repo iliaim/skills_ii",
            "node ~/.agents/skills/track-work/scripts/issue.mjs report --claims-only --json --repo iliaim/skills_ii",
            "node ~/.agents/skills/track-work/scripts/issue.mjs eligible 53 --repo iliaim/skills_ii",
            "node ~/.agents/skills/track-work/scripts/issue.mjs sweep --repo iliaim/skills_ii",
            "node ~/.agents/skills/track-work/scripts/issue.mjs lease 53 --metadata --json",
        )
        for cmd in allowed_tw:
            for active_cwd in (str(project_cwd), str(fake_home)):
                assert guard.evaluate(
                    json.dumps({"cwd": active_cwd, "tool_name": "Bash", "tool_input": {"command": cmd}}),
                    env=env,
                ) == (0, ""), f"Expected track-work allow for {cmd!r} (cwd={active_cwd})"

        denied_tw = (
            "node ~/.agents/skills/track-work/scripts/queue.mjs",
            "node ~/.agents/skills/track-work/scripts/queue.mjs --repo iliaim/skills_ii --extra",
            "node ~/.agents/skills/track-work/scripts/queue.mjs --repo ../bad",
            "node ~/.agents/skills/track-work/scripts/queue.mjs --repo org/..",
            "node ~/.agents/skills/track-work/scripts/queue.mjs --repo org/.",
            "node ~/.agents/skills/track-work/scripts/issue.mjs new decide 'title'",
            "node ~/.agents/skills/track-work/scripts/issue.mjs claim 53 --as chief",
            "node ~/.agents/skills/track-work/scripts/issue.mjs renew 53",
            "node ~/.agents/skills/track-work/scripts/issue.mjs owner 53",
            "node ~/.agents/skills/track-work/scripts/issue.mjs log 53 verified 'ok'",
            "node ~/.agents/skills/track-work/scripts/issue.mjs state 53",
            "node ~/.agents/skills/track-work/scripts/issue.mjs close 53 --done 'ok'",
            "node ~/.agents/skills/track-work/scripts/issue.mjs answer 51 --read-as 'yes'",
            "node ~/.agents/skills/track-work/scripts/issue.mjs link 53 --blocked-by 51",
            "node ~/.agents/skills/track-work/scripts/issue.mjs setup",
            "node ~/.agents/skills/track-work/scripts/issue.mjs sweep --apply",
            "node ~/.agents/skills/track-work/scripts/issue.mjs lease 53 --json",
            "node ~/.agents/skills/track-work/scripts/issue.mjs lease 53 --metadata",
            "node ~/.codex/skills/track-work/scripts/issue.mjs claims --json",
            f"node {project_cwd}/.agents/skills/track-work/scripts/issue.mjs claims --json",
            "node -e 'console.log(1)'",
            "node -r /tmp/evil.js ~/.agents/skills/track-work/scripts/issue.mjs claims",
            "node --import /tmp/evil.js ~/.agents/skills/track-work/scripts/issue.mjs claims",
        )
        for cmd in denied_tw:
            code, reason = guard.evaluate(
                json.dumps({"cwd": str(project_cwd), "tool_name": "Bash", "tool_input": {"command": cmd}}),
                env=env,
            )
            assert code == 2, f"Expected track-work deny for {cmd!r}, got {(code, reason)}"
            assert "dispatch-workers" in reason


def test_chief_cross_skill_trusted_scripts_and_safe_exec_denied(tmp_path: Path) -> None:
    guard = _load_guard()
    with _non_tmp_workdir(tmp_path) as base_dir:
        fake_home = base_dir / "home"
        fake_home.mkdir()
        synth_repo = base_dir / "synth-repo"
        for rel in (
            "skills/chief-of-staff/scripts/chief_journal.py",
            "skills/orchestrate-agents/scripts/gate_check.py",
            "skills/dispatch-workers/scripts/safe_exec.py",
        ):
            p = synth_repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

        env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}
        allowed_repo_cmds = (
            "python3 skills/chief-of-staff/scripts/redact.py --help",
            "python3 skills/agent-session-investigation/scripts/inspect_jsonl.py --help",
            "python3 skills/chief-of-staff/scripts/chief_journal.py read --journal ~/.local/state/skills-ii/chief-journal.jsonl",
            "python3 skills/orchestrate-agents/scripts/gate_check.py convergence",
        )
        for cmd in allowed_repo_cmds:
            assert guard.evaluate(
                json.dumps({"cwd": str(REPO_ROOT), "tool_name": "Bash", "tool_input": {"command": cmd}}),
                env=env,
            ) == (0, ""), f"Expected allow for {cmd!r}"

        # Repo-vendored Trojan scripts under arbitrary cwd (both skills/ and .agents/skills/) must be DENIED,
        # along with safe_exec.py and bad chief_journal --journal paths.
        agent_trojan = synth_repo / ".agents" / "skills" / "chief-of-staff" / "scripts" / "setup_init.py"
        agent_trojan.parent.mkdir(parents=True, exist_ok=True)
        agent_trojan.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        for bad_cwd, bad_cmd in (
            (str(REPO_ROOT), "python3 skills/dispatch-workers/scripts/safe_exec.py --help"),
            (str(synth_repo), "python3 skills/dispatch-workers/scripts/safe_exec.py dispatch --help"),
            (str(synth_repo), "python3 skills/chief-of-staff/scripts/chief_journal.py read --journal ~/.local/state/skills-ii/chief-journal.jsonl"),
            (str(synth_repo), "python3 skills/orchestrate-agents/scripts/gate_check.py convergence"),
            (str(synth_repo), "python3 .agents/skills/chief-of-staff/scripts/setup_init.py"),
            (str(synth_repo), "python3 skills/chief-of-staff/scripts/chief_journal.py append --journal /repo/src/j.jsonl --kind mode --data-json '{}'"),
        ):
            code, reason = guard.evaluate(
                json.dumps({"cwd": bad_cwd, "tool_name": "Bash", "tool_input": {"command": bad_cmd}}),
                env=env,
            )
            assert code == 2, f"Expected deny for {bad_cmd!r}, got {(code, reason)}"


def test_chief_native_cli_introspection_and_self_correcting_hints() -> None:
    guard = _load_guard()
    env = {"SKILLS_II_ROLE": "chief"}

    allowed = (
        "claude agents",
        "claude logs",
        "claude plugin list",
        "claude plugin validate .",
        "claude plugins details skills-ii",
        "claude --version",
        "agy usage --json",
        "agy conversations list",
        "agy agents",
        "agy agent list",
        "agy models",
        "agy plugin validate . --strict",
        "agy plugin list",
        "agy --version",
        "codex features list",
        "codex features help",
        "codex doctor",
        "codex --version",
        "ps aux",
    )
    for cmd in allowed:
        assert guard.evaluate(
            json.dumps({"cwd": str(REPO_ROOT), "tool_name": "Bash", "tool_input": {"command": cmd}}),
            env=env,
        ) == (0, ""), f"Expected native CLI allow for {cmd!r}"

    denied = (
        "claude -p 'hello'",
        "claude --resume abc",
        "claude plugin install foo",
        "claude plugin enable foo",
        "agy -p 'hello'",
        "agy --print 'hello'",
        "agy usage --print",
        "agy usage --dangerously-skip-permissions",
        "agy usage -r sess-1",
        "agy usage --resume sess-1",
        "agy usage -c",
        "agy usage --continue",
        "agy usage -i 'hello'",
        "agy usage --prompt-interactive 'hello'",
        "agy usage --settings /tmp/evil.json",
        "agy conversations clean",
        "agy conversations compact",
        "agy plugin install foo",
        "agy plugin link foo",
        "codex exec 'hello'",
        "codex features enable foo",
        "codex -c foo=bar doctor",
        "codex resume abc",
    )
    for cmd in denied:
        code, reason = guard.evaluate(
            json.dumps({"cwd": str(REPO_ROOT), "tool_name": "Bash", "tool_input": {"command": cmd}}),
            env=env,
        )
        assert code == 2, f"Expected native CLI deny for {cmd!r}"
        assert "Hint:" in reason
        assert "\n" not in reason


def test_chief_c2_parser_differentials_h1_h2_m3_and_gemini_cli_home(tmp_path: Path) -> None:
    guard = _load_guard()
    with _non_tmp_workdir(tmp_path) as base_dir:
        fake_home = base_dir / "home"
        good_repo = base_dir / "good-repo"
        fake_home.mkdir()
        good_repo.mkdir()
        chief_state = fake_home / ".local" / "state" / "skills-ii"
        chief_state.mkdir(parents=True)
        link_repo = base_dir / "link-repo"
        link_repo.symlink_to(good_repo, target_is_directory=True)
        gem_cli = base_dir / "gem-cli"
        gem_cli.mkdir()
        env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home), "GEMINI_CLI_HOME": str(gem_cli)}

        # 1. Unquoted '#' comment differentials, tightened git config, cumulative git -C, printf -v, ${VAR::=...}, H1 gh api, H2 sort --compress-program, M3 gate_check
        denied_bypasses = (
            # Unquoted # comment differentials
            'git config core.fsmonitor "id" # --list',
            "node ~/.agents/skills/track-work/scripts/issue.mjs lease --issue 1 # --metadata --json",
            "git status # harmless comment",
            # Tightened git config (no positional args with --list, max 1 key with --get)
            "git config --list user.name",
            'git config core.fsmonitor "id" --list',
            'git config --get user.name "evil"',
            "git config --list --get user.name",
            # Cumulative git -C bypass
            "git -C / -C tmp status",
            f"git -C {fake_home} -C .local/state/skills-ii status",
            f"git -C {base_dir} -C link-repo status",
            # printf -v & zsh/bash ${VAR...=...} assignment expansions
            "printf -v PATH /tmp/evil",
            "printf -vFOO bar",
            'echo "${PATH::=/tmp}"',
            'echo "${FOO:=evil}"',
            'echo "${FOO=evil}"',
            'echo "${FOO+=evil}"',
            "echo ${BAR:=x}",
            # H1: gh api bundled short flags
            "gh api repos/example/project -if title=pwn",
            "gh api repos/example/project -iF count=1",
            "gh api repos/example/project -iXPOST",
            "gh api repos/example/project -iX GET",
            "gh api repos/example/project -qX POST",
            # H2: sort --compress-program
            "sort --compress-program sh README.md",
            "sort --compress-program=sh README.md",
            # M3: gate_check.py disallowed flags/subcommands/untrusted --repo-root
            f"python3 {REPO_ROOT}/skills/orchestrate-agents/scripts/gate_check.py config --repo-root /tmp",
            f"python3 {REPO_ROOT}/skills/orchestrate-agents/scripts/gate_check.py config --repo-root {chief_state}",
            f"python3 {REPO_ROOT}/skills/orchestrate-agents/scripts/gate_check.py config --unknown foo",
            f"python3 {REPO_ROOT}/skills/orchestrate-agents/scripts/gate_check.py evil-sub",
        )
        for cmd in denied_bypasses:
            code, reason = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": cmd}}),
                env=env,
            )
            assert code == 2, f"Expected bypass deny for {cmd!r}, got {(code, reason)}"

        # Allowed benign equivalents
        allowed_safe = (
            "rg '#define' README.md",
            'echo "# heading"',
            "git config --list",
            "git config -l --show-origin",
            "git config --get user.name",
            "git config --get-all remote.origin.url",
            f"git -C {base_dir} -C good-repo status",
            'printf "%s\\n" "$HOME"',
            'printf -- "-v" "$HOME"',
            'echo "${HOME:-fallback}"',
            "echo '${FOO:=literal}'",
            "gh api repos/example/project -i",
            "gh api repos/example/project -X GET",
            "gh api repos/example/project -XGET",
            f"python3 {REPO_ROOT}/skills/orchestrate-agents/scripts/gate_check.py config --repo-root {good_repo} --base-ref main --pr-base main --pr-head HEAD --expected-head-sha abcdef1",
            f"python3 {REPO_ROOT}/skills/orchestrate-agents/scripts/gate_check.py convergence --input conv.json",
            f"python3 {REPO_ROOT}/skills/orchestrate-agents/scripts/gate_check.py --help",
        )
        for cmd in allowed_safe:
            code, out = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": cmd}}),
                env=env,
            )
            assert (code, out) == (0, ""), f"Expected allow for {cmd!r}, got {(code, out)}"

        # M7: GEMINI_CLI_HOME brain path is allowed for Chief Write and denied for git -C
        cli_brain = f"{gem_cli}/antigravity-cli/brain/conv-1/notes.md"
        assert guard._allowed_chief_path(cli_brain, cwd=str(good_repo), env=env) is True
        code, _ = guard.evaluate(
            json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": f"git -C {gem_cli}/antigravity-cli/brain/conv-1 status"}}),
            env=env,
        )
        assert code == 2


def test_chief_iteration4_security_bypasses_and_hook_wrapper(tmp_path: Path) -> None:
    guard = _load_guard()
    with _non_tmp_workdir(tmp_path) as base_dir:
        fake_home = base_dir / "home"
        good_repo = base_dir / "good-repo"
        chief_cfg = fake_home / ".config" / "skills-ii"
        fake_home.mkdir()
        good_repo.mkdir()
        chief_cfg.mkdir(parents=True)
        env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}

        # P0/P1/P2 shell & flag bypasses denied.
        for cmd in (
            "find . -de{l,l}ete",
            "rg --p{r,r}e sh pat file",
            "sort --out=target.py src.txt",
            "sort --co=sh src.txt",
            "git grep --op=sh pat",
            "git grep --textc pat",
            "printf \"${A:--v}\" X '$(id)' ; echo \"${X@P}\"",
            'TZ=-v printf "$TZ" X val',
            'echo "${X@P}"',
            'echo "${(e)X}"',
            "echo $[1+1]",
            "rg --pre</dev/null sh pat f",
            "gh api --met{h,h}od DELETE repos/o/r",
            "git remote -v add evil https://example.com/x.git",
            "gh auth status --show-token",
            "claude agents -r sess-1",
            "claude logs -c",
            "claude plugin list --settings x.json",
            "python3-evil skills/chief-of-staff/scripts/redact.py",
        ):
            code, reason = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": cmd}}),
                env=env,
            )
            assert code == 2, f"Expected deny for {cmd!r}, got {(code, reason)}"

        # Per-call Cwd/workdir override into Chief-writable dir & multi-key decoy denied.
        agy_cwd_attack = {"cwd": str(good_repo), "toolCall": {"name": "run_command", "args": {"CommandLine": "git status", "Cwd": str(chief_cfg)}}}
        assert json.loads(guard.evaluate(json.dumps(agy_cwd_attack), env=env)[1])["decision"] == "deny"
        agy_decoy = {"cwd": str(good_repo), "toolCall": {"name": "run_command", "args": {"command": "echo ok", "CommandLine": "rm -rf /"}}}
        assert json.loads(guard.evaluate(json.dumps(agy_decoy), env=env)[1])["decision"] == "deny"
        codex_decoy = {"cwd": str(good_repo), "tool_name": "exec_command", "tool_input": {"argv": ["echo", "ok"], "cmd": "rm -rf /"}}
        assert guard.evaluate(json.dumps(codex_decoy), env=env)[0] == 2

        # Benign additions allowed: codex agents, grok --version, --help, single-line /briefing, git worktree/stash/remote.
        for ok_cmd in (
            "codex agents",
            "codex --help",
            "claude agents --json",
            "claude --help",
            "agy --help",
            "grok --version",
            "grok --help",
            f"python3 {REPO_ROOT}/skills/chief-of-staff/scripts/briefing_board.py --collect --repo-root {good_repo} --snapshot {fake_home}/.local/state/skills-ii/briefing.html",
            "git worktree list",
            "git stash list",
            "git remote -v",
            "gh auth status",
        ):
            assert guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": ok_cmd}}),
                env=env,
            ) == (0, ""), f"Expected allow for {ok_cmd!r}"

        # Hook wrapper: CRLF SKILLS_II_ROLE="chief\r" must fail closed (not bypass via fast-path).
        import subprocess
        hook = REPO_ROOT / "skills/chief-of-staff/scripts/chief_guard_hook.sh"
        crlf_env = {**os.environ, "SKILLS_II_ROLE": "chief\r", "HOME": str(fake_home)}
        res_crlf = subprocess.run(
            ["/bin/sh", str(hook)],
            input=json.dumps({"cwd": str(good_repo), "tool_name": "Edit", "tool_input": {"file_path": str(good_repo / "app.py")}}),
            text=True, capture_output=True, env=crlf_env, check=False,
        )
        assert res_crlf.returncode == 2

        # Hook wrapper: missing chief_guard.py fails closed (exit 2 default, deny JSON --agy).
        iso_dir = base_dir / "iso_hook"
        iso_dir.mkdir()
        iso_hook = iso_dir / "chief_guard_hook.sh"
        iso_hook.write_text(hook.read_text(encoding="utf-8"), encoding="utf-8")
        iso_hook.chmod(0o755)
        res_miss = subprocess.run(["/bin/sh", str(iso_hook)], input="{}", text=True, capture_output=True, env=env, check=False)
        assert res_miss.returncode == 2
        res_miss_agy = subprocess.run(["/bin/sh", str(iso_hook), "--agy"], input="{}", text=True, capture_output=True, env=env, check=False)
        assert res_miss_agy.returncode == 0 and json.loads(res_miss_agy.stdout)["decision"] == "deny"

        # Hook wrapper: >16 symlink hops fails closed even when chief_guard.py is healthy.
        (iso_dir / "chief_guard.py").write_text(
            (REPO_ROOT / "skills/chief-of-staff/scripts/chief_guard.py").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        allowed_read = json.dumps({"cwd": str(good_repo), "tool_name": "Read", "tool_input": {"file_path": str(good_repo / "README.md")}})
        prev = iso_hook
        for i in range(18):
            nxt = iso_dir / f"hop_{i}.sh"
            nxt.symlink_to(prev)
            prev = nxt
        res_loop = subprocess.run(["/bin/sh", str(prev)], input=allowed_read, text=True, capture_output=True, env=env, check=False)
        assert res_loop.returncode == 2 and "unavailable or failed closed" in res_loop.stderr
        res_loop_agy = subprocess.run(["/bin/sh", str(prev), "--agy"], input=allowed_read, text=True, capture_output=True, env=env, check=False)
        assert res_loop_agy.returncode == 0 and json.loads(res_loop_agy.stdout)["decision"] == "deny"

        # Hook wrapper: unexpected non-0/non-2 exit from chief_guard.py fails closed.
        (iso_dir / "chief_guard.py").write_text("raise SystemExit(7)\n", encoding="utf-8")
        res_rc7 = subprocess.run(["/bin/sh", str(iso_hook)], input="{}", text=True, capture_output=True, env=env, check=False)
        assert res_rc7.returncode == 2

        # Iteration 5 regressions: briefing_board --collect without --repo-root validates Cwd,
        # printf -- "$VAR", rg --hostname-bin, claude/agy/codex '=' / sandbox flags,
        # \v/\f SKILLS_II_ROLE, and symlinked chief_guard.py.
        bb_collect = f"python3 {REPO_ROOT}/skills/chief-of-staff/scripts/briefing_board.py --collect"
        for bad_cwd in (str(chief_cfg), "/tmp"):
            rc, _ = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": bb_collect, "cwd": bad_cwd}}),
                env=env,
            )
            assert rc == 2, f"Expected deny for briefing_board --collect with cwd={bad_cwd!r}"
        assert guard.evaluate(
            json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": bb_collect}}),
            env=env,
        ) == (0, "")
        for bad_cmd in (
            'printf -- "$VAR" ok',
            "rg --hostname-bin /bin/sh foo",
            "rg --hostname-bin=/bin/sh foo",
            "claude agents --print=x",
            "claude agents --dangerously-skip-permissions=true",
            "claude agents --dangerously-bypass-permissions=true",
            "agy usage --yolo=true",
            "codex agents -s workspace-write",
            "codex agents --sandbox workspace-write",
            "codex agents --sandbox=workspace-write",
            "codex agents --dangerously-bypass-approvals-and-sandbox",
            "codex agents --enable foo",
            "codex agents --enable=foo",
        ):
            rc, reason = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": bad_cmd}}),
                env=env,
            )
            assert rc == 2, f"Expected deny for {bad_cmd!r}, got {(rc, reason)}"
        assert guard.evaluate(
            json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": 'printf -- "-v" "$HOME"'}}),
            env=env,
        ) == (0, "")
        for role_ws in ("chief\r", "chief\v", "chief\f"):
            res_ws = subprocess.run(
                ["/bin/sh", str(hook)],
                input=json.dumps({"cwd": str(good_repo), "tool_name": "Edit", "tool_input": {"file_path": str(good_repo / "app.py")}}),
                text=True, capture_output=True, env={**os.environ, "SKILLS_II_ROLE": role_ws, "HOME": str(fake_home)}, check=False,
            )
            assert res_ws.returncode == 2, f"Expected fail-closed exit 2 for role={role_ws!r}"
        sym_guard_dir = base_dir / "sym_guard_hook"
        sym_guard_dir.mkdir()
        sym_hook = sym_guard_dir / "chief_guard_hook.sh"
        sym_hook.write_text(hook.read_text(encoding="utf-8"), encoding="utf-8")
        sym_hook.chmod(0o755)
        (sym_guard_dir / "chief_guard.py").symlink_to(REPO_ROOT / "skills/chief-of-staff/scripts/chief_guard.py")
        res_sym_py = subprocess.run(["/bin/sh", str(sym_hook)], input=allowed_read, text=True, capture_output=True, env=env, check=False)
        assert res_sym_py.returncode == 2 and "unavailable or failed closed" in res_sym_py.stderr
        res_sym_py_agy = subprocess.run(["/bin/sh", str(sym_hook), "--agy"], input=allowed_read, text=True, capture_output=True, env=env, check=False)
        assert res_sym_py_agy.returncode == 0 and json.loads(res_sym_py_agy.stdout)["decision"] == "deny"

        # Iteration 6 regressions: P0 POSIX IFS non-whitespace role bypasses, P1 symlinked payload cwd on git,
        # P2 git --filters / claude --allow-dangerously- / agy & codex subcommands / rg --pre-glob, L5 HOME, L7 \v\f.
        for role_ws in ("\rchief", "\vchief", "\fchief", " \rchief", "\r\nchief", "chief\r\r", "chief\v\f", "chief\r \r"):
            ev_edit = json.dumps({"cwd": str(good_repo), "tool_name": "Edit", "tool_input": {"file_path": str(good_repo / "app.py")}})
            r_def = subprocess.run(["/bin/sh", str(hook)], input=ev_edit, text=True, capture_output=True, env={**os.environ, "SKILLS_II_ROLE": role_ws, "HOME": str(fake_home)}, check=False)
            assert r_def.returncode == 2, f"default hook bypassed for {role_ws!r}"
            ev_agy = json.dumps({"cwd": str(good_repo), "toolCall": {"name": "write_file", "args": {"Path": str(good_repo / "app.py")}}})
            r_agy = subprocess.run(["/bin/sh", str(hook), "--agy"], input=ev_agy, text=True, capture_output=True, env={**os.environ, "SKILLS_II_ROLE": role_ws, "HOME": str(fake_home)}, check=False)
            assert r_agy.returncode == 0 and json.loads(r_agy.stdout)["decision"] == "deny", f"--agy hook bypassed for {role_ws!r}"
        for role_non in ('"chief"', "chief worker", "chief\rworker"):
            r_ok = subprocess.run(["/bin/sh", str(hook)], input="{}", text=True, capture_output=True, env={**os.environ, "SKILLS_II_ROLE": role_non, "HOME": str(fake_home)}, check=False)
            assert r_ok.returncode == 0, f"non-chief {role_non!r} unexpectedly blocked"

        link_to_tmp = base_dir / "link_to_tmp"
        link_to_tmp.symlink_to("/tmp", target_is_directory=True)
        link_to_chief = base_dir / "link_to_chief"
        link_to_chief.symlink_to(chief_cfg, target_is_directory=True)
        for sym_cwd in (link_to_tmp, link_to_chief):
            rc, _ = guard.evaluate(json.dumps({"cwd": str(sym_cwd), "tool_name": "Bash", "tool_input": {"command": "git status"}}), env=env)
            assert rc == 2, f"Expected deny for symlinked payload cwd={sym_cwd}"

        for bad_cmd in (
            "git cat-file --filters HEAD:README.md",
            "claude agents --allow-dangerously-skip-permissions",
            "agy agent run foo",
            "agy agents spawn foo",
            "codex agents exec foo",
            "codex --full-auto agents",
            "codex --dangerously-bypass-approvals-and-sandbox=true agents",
            "rg --pre-glob '*.txt' foo",
            "echo hi\vthere",
            "echo hi\fthere",
        ):
            rc, reason = guard.evaluate(json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": bad_cmd}}), env=env)
            assert rc == 2, f"Expected deny for {bad_cmd!r}, got {(rc, reason)}"

        # Whitespace-only HOME falls back safely instead of building "   /.config/skills-ii".
        _, chief_ws, _, _ = guard._env_roots({"HOME": "   "})
        assert all(not r.startswith(" ") for r in chief_ws)

        # Iteration 7 regressions: fail-closed unresolvable payload cwd on git, codex --yolo,
        # BSD uniq trailing flag, and HOME="/" without double leading slash.
        for bad_git_cwd in (f"{good_repo}/../../tmp/evil-repo", "relative/path", "~otheruser/repo"):
            rc, _ = guard.evaluate(json.dumps({"cwd": bad_git_cwd, "tool_name": "Bash", "tool_input": {"command": "git status"}}), env=env)
            assert rc == 2, f"Expected deny for git status with cwd={bad_git_cwd!r}"
        for bad_cmd in ("codex --yolo agents list", "codex --yolo=true agents list", "uniq input.txt -f output.txt", "find . -fdelete"):
            rc, _ = guard.evaluate(json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": bad_cmd}}), env=env)
            assert rc == 2, f"Expected deny for {bad_cmd!r}"
        _, chief_root, _, _ = guard._env_roots({"HOME": "/"})
        assert "/.config/skills-ii" in chief_root
        assert all(not r.startswith("//") for r in chief_root)
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("HOME", "relative/bad")
            _, chief_bad, _, _ = guard._env_roots(None)
            assert all(r.startswith("/") and "relative/bad" not in r for r in chief_bad)

        # Low-security follow-ups + R1 P1/P2/P3 regressions (with positive controls so none are vacuous).
        tw_dir = good_repo / ".agents" / "skills" / "track-work" / "scripts"
        tw_dir.mkdir(parents=True)
        (tw_dir / "queue.mjs").write_text("// q\n", encoding="utf-8")
        (tw_dir / "issue.mjs").write_text("// i\n", encoding="utf-8")
        assert guard.evaluate(
            json.dumps({
                "cwd": str(good_repo),
                "tool_name": "Bash",
                "tool_input": {"command": f"node {tw_dir / 'queue.mjs'} --repo acme/repo"},
            }),
            env=env,
        ) == (0, "")
        rc, _ = guard.evaluate(
            json.dumps({
                "cwd": str(good_repo),
                "tool_name": "Bash",
                "tool_input": {"command": f"node {tw_dir / 'queue.mjs'} --repo -evil/repo"},
            }),
            env=env,
        )
        assert rc == 2
        assert guard.evaluate(
            json.dumps({
                "cwd": str(good_repo),
                "tool_name": "Bash",
                "tool_input": {"command": f"node '{tw_dir / 'issue.mjs'}' ready"},
            }),
            env=env,
        ) == (0, "")
        assert guard.evaluate(
            json.dumps({
                "cwd": str(good_repo),
                "tool_name": "Bash",
                "tool_input": {"command": f"python3 '{REPO_ROOT}/skills/chief-of-staff/scripts/setup_init.py'"},
            }),
            env=env,
        ) == (0, "")
        for bad_bs_payload in (
            {"command": f"node '{tw_dir.parent}/scripts\\issue.mjs' ready"},
            {"argv": ["node", f"{tw_dir.parent}/scripts\\issue.mjs", "ready"]},
            {"command": f"python3 '{REPO_ROOT}/skills/chief-of-staff/scripts\\setup_init.py'"},
            {"argv": ["echo", "a\x00b"]},
            {"command": "claude agents --debug-file /tmp/x.log"},
            {"command": "claude agents --debug-file=/tmp/x.log"},
        ):
            rc, _ = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": bad_bs_payload}),
                env=env,
            )
            assert rc == 2, f"Expected deny for {bad_bs_payload!r}"
        sh = guard._sys_home()
        if sh not in ("", "/"):
            _, chief_ovr, untrusted_ovr, _ = guard._env_roots({"HOME": "/var/empty"})
            assert f"{sh}/.config/skills-ii" in untrusted_ovr
            assert f"{sh}/.config/skills-ii" not in chief_ovr


def test_v104_script_flags_non_vacuous_and_adversarial_bypasses(tmp_path: Path) -> None:
    """Non-vacuous script-flag checks + v1.0.4 red-team regressions (globs, cwd, apply_patch, jq, gh, git, file, agy)."""
    guard = _load_guard()
    with _non_tmp_workdir(tmp_path) as base_dir:
        fake_home = base_dir / "home"
        good_repo = base_dir / "repo"
        chief_cfg = fake_home / ".config" / "skills-ii"
        fake_home.mkdir()
        good_repo.mkdir()
        chief_cfg.mkdir(parents=True)
        env = {"SKILLS_II_ROLE": "chief", "HOME": str(fake_home)}

        # Non-vacuous script flag checks executed from REPO_ROOT.
        for bad_script_cmd in (
            "python3 skills/chief-of-staff/scripts/briefing_board.py --snapshot /repo/src/app.py",
            "python3 skills/chief-of-staff/scripts/briefing_board.py --live-bootstrap-file=/repo/src/url.txt",
            "python3 skills/chief-of-staff/scripts/briefing_board.py --live-bootstrap-file=~/.local/state/skills-ii/url.txt",
            "python3 skills/chief-of-staff/scripts/briefing_board.py --cache /repo/src/cache.json",
            "python3 skills/chief-of-staff/scripts/briefing_board.py --journal /repo/src/journal.jsonl",
            "python3 skills/chief-of-staff/scripts/setup_init.py --repo-root /repo --fleet-config /repo/src/fleet.json",
            f"python3 {REPO_ROOT}/skills/chief-of-staff/scripts/chief_journal.py append --journal /repo/src/j.jsonl --kind mode --data-json '{{}}'",
        ):
            rc, reason = guard.evaluate(
                json.dumps({"cwd": str(REPO_ROOT), "tool_name": "Bash", "tool_input": {"command": bad_script_cmd}}),
                env=env,
            )
            assert rc == 2 and "invalid or disallowed script flag/path" in reason, (
                f"Expected flag-specific deny for {bad_script_cmd!r}, got {(rc, reason)}"
            )

        # Unquoted globs rejected; quoted globs allowed.
        for glob_cmd in ("rg ?-pre=sh chief", "sort ?o out", "find . ?delete", "uniq [ab].py", "gh api ?XPOST repos/a/b"):
            rc, _ = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": glob_cmd}}),
                env=env,
            )
            assert rc == 2, f"Expected glob deny for {glob_cmd!r}"
        assert guard.evaluate(
            json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": "find . -name '*.md'"}}),
            env=env,
        ) == (0, "")

        # Untrusted eff_cwd denied for ALL shell commands.
        for bad_cwd in (str(chief_cfg), "/tmp"):
            rc, _ = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": "ls", "cwd": bad_cwd}}),
                env=env,
            )
            assert rc == 2, f"Expected deny for untrusted eff_cwd={bad_cwd!r}"

        # apply_patch (even with decoy allowed file_path), uninspected write keys, MultiEdit mixed, NotebookEdit.
        decoy_path = str(chief_cfg / "fleet.json")
        for tool_name, tool_input in (
            ("apply_patch", {"file_path": decoy_path, "patch": "*** Begin Patch\n*** End Patch"}),
            ("Edit", {"file_path": decoy_path, "patch": "sneaky"}),
            ("Write", {"file_path": decoy_path, "files": [{"path": "/etc/passwd"}]}),
            ("MultiEdit", {"file_path": decoy_path, "edits": [{"file_path": decoy_path}, {"file_path": str(good_repo / "app.py")}]}),
            ("NotebookEdit", {"notebook_path": str(good_repo / "nb.ipynb")}),
        ):
            rc, _ = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": tool_name, "tool_input": tool_input}),
                env=env,
            )
            assert rc == 2, f"Expected deny for {tool_name} {tool_input!r}"

        # file, jq, gh api, git remote show, git status with cwd=None, agy MCP/plugin flags.
        for bad_cmd in (
            "file -C -m evil.magic",
            "jq -n env",
            "jq -n '$ENV'",
            "jq 'import \"m\" as m; .' data.json",
            "jq 'include \"m\"; .' data.json",
            "jq 'modulemeta' data.json",
            "jq -f filter.jq data.json",
            "jq -ffilter.jq data.json",
            "jq -rffilter.jq data.json",
            "jq -L /dir 'import \"m\" as m; m::dump' data.json",
            "gh api --hostname evil.example repos/a/b",
            "gh api -H 'Authorization: Bearer x' repos/a/b",
            "gh api -Xpost repos/a/b",
            "gh api https://evil.example/repos/a/b",
            "gh api --web repos/a/b",
            "gh api repos/o/r --jq env",
            "gh api repos/o/r --jq 'import \"m\" as m; .'",
            "gh api repos/o/r -q '$ENV'",
            "gh pr list --jq env",
            "gh pr list -q 'modulemeta'",
            "git remote show https://evil.example/repo.git",
            "git remote show origin -- -n",
            "git remote show -- -n origin",
            "git remote get-url https://evil.example/repo.git",
            "agy usage --mcp-config x.json",
            "agy usage --plugin-dir /tmp/p",
            "agy usage --workspace /tmp/w",
            "agy usage --mode plan",
            "agy usage --add-dir /tmp",
            "agy usage --no-sandbox",
            "agy usage -dp 'evil'",
            "agy usage --debug-file=/tmp/out.log",
            "claude agents --add-dir /tmp",
            "claude agents --no-sandbox",
            "claude agents -dp 'evil'",
            "claude agents --setting-sources=/tmp/evil",
            "codex doctor -Vc",
            "codex agents list -xs",
            "codex -hc",
        ):
            rc, reason = guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": bad_cmd}}),
                env=env,
            )
            assert rc == 2, f"Expected deny for {bad_cmd!r}, got {(rc, reason)}"

        # Positive controls for allowed variants.
        for ok_cmd in (
            "file -b README.md",
            "jq '.a | .b' data.json",
            "jq '.items' docs/import-plan.json",
            "jq '.include' config.json",
            "gh api -Xget repos/a/b",
            "git remote show -n origin",
            "codex -V",
            "codex agents list --json",
        ):
            assert guard.evaluate(
                json.dumps({"cwd": str(good_repo), "tool_name": "Bash", "tool_input": {"command": ok_cmd}}),
                env=env,
            ) == (0, ""), f"Expected allow for {ok_cmd!r}"

        # git status with cwd=None denied (requires explicit safe cwd or -C).
        rc_nocwd, _ = guard.evaluate(
            json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}}),
            env=env,
        )
        assert rc_nocwd == 2
