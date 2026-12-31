from __future__ import annotations

import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install.py"
SYNC_MANIFESTS_SCRIPT = REPO_ROOT / "scripts" / "sync_manifests.py"
GUARD_PY = REPO_ROOT / "skills" / "chief-of-staff" / "scripts" / "chief_guard.py"
GUARD_HOOK_SH = REPO_ROOT / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
WAKE_HOOKS_MD = REPO_ROOT / "skills" / "chief-of-staff" / "references" / "wake-hooks.md"
EXPECTED_SKILLS = [
    "agent-communication",
    "agent-session-investigation",
    "agent-skills-refactoring",
    "chief-of-staff",
    "dispatch-workers",
    "orchestrate-agents",
]
ALLOWED_AGENT_PLUGIN_V1_ROOT_KEYS = frozenset(
    {
        "$schema",
        "name",
        "version",
        "description",
        "author",
        "homepage",
        "repository",
        "license",
        "keywords",
        "extensions",
    }
)
NON_AGY_GUARDED_TOOLS = frozenset(
    {
        "Edit",
        "Write",
        "MultiEdit",
        "NotebookEdit",
        "Bash",
        "bash",
        "Shell",
        "shell",
        "exec_command",
        "shell_command",
        "write_stdin",
    }
)


def _load_json(rel_path: str) -> dict:
    path = REPO_ROOT / rel_path
    assert path.is_file(), f"Missing manifest/hook file: {rel_path}"
    return json.loads(path.read_text(encoding="utf-8"))


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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


def _run_install(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    if env is not None:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, str(INSTALL_SCRIPT), *args],
        cwd=REPO_ROOT,
        env=run_env,
        text=True,
        capture_output=True,
        check=False,
    )


def _run_shell_hook(
    command: str,
    *,
    stdin_text: str,
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/sh", "-c", command],
        input=stdin_text,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_canonical_skills_and_no_legacy_refs() -> None:
    skills_dir = REPO_ROOT / "skills"
    actual = sorted(d.name for d in skills_dir.iterdir() if d.is_dir())
    assert actual == EXPECTED_SKILLS
    for name in actual:
        assert (skills_dir / name / "SKILL.md").is_file()

    for rel in (
        "skills/agent-communication/evals/result.schema.json",
        "skills/agent-communication/evals/scenarios.json",
        "skills/agent-communication/scripts/run_behavioral_evals.py",
    ):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8").lower()
        assert "delegate-to-thread" not in text, f"Legacy delegate-to-thread in {rel}"
        assert "orchestrate-threads" not in text, f"Legacy orchestrate-threads in {rel}"


def test_manifests_and_hooks_are_consistent() -> None:
    root_plugin = _load_json("plugin.json")
    root_hooks = _load_json("hooks.json")
    claude_plugin = _load_json(".claude-plugin/plugin.json")
    claude_hooks = _load_json(".claude-plugin/hooks.json")
    claude_marketplace = _load_json(".claude-plugin/marketplace.json")
    codex_plugin = _load_json(".codex-plugin/plugin.json")
    codex_hooks = _load_json(".codex-plugin/hooks.json")
    codex_marketplace = _load_json(".agents/plugins/marketplace.json")

    # Strict agent-plugins.org v1.0.0 schema compliance.
    assert root_plugin["$schema"] == "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    extra_keys = set(root_plugin.keys()) - ALLOWED_AGENT_PLUGIN_V1_ROOT_KEYS
    assert not extra_keys, f"Unexpected non-v1.0.0 root keys in plugin.json: {sorted(extra_keys)}"

    expected_version = root_plugin["version"]
    for label, manifest in (
        ("plugin.json", root_plugin),
        (".claude-plugin/plugin.json", claude_plugin),
        (".claude-plugin/marketplace.json", claude_marketplace),
        (".codex-plugin/plugin.json", codex_plugin),
        (".agents/plugins/marketplace.json", codex_marketplace),
    ):
        assert manifest["name"] == "skills-ii", f"{label} name mismatch"

    for label, manifest in (
        (".claude-plugin/plugin.json", claude_plugin),
        (".codex-plugin/plugin.json", codex_plugin),
        (".claude-plugin/marketplace.json[0]", claude_marketplace["plugins"][0]),
        (".agents/plugins/marketplace.json[0]", codex_marketplace["plugins"][0]),
    ):
        assert manifest["version"] == expected_version, f"{label} version mismatch"

    for rel_target in (
        claude_plugin["skills"],
        claude_plugin["hooks"],
        codex_plugin["skills"],
        codex_plugin["hooks"],
        root_plugin["extensions"]["com.openai"]["hooks"],
        claude_marketplace["plugins"][0]["source"],
        codex_marketplace["plugins"][0]["source"]["path"],
    ):
        resolved = (REPO_ROOT / rel_target).resolve()
        assert resolved.exists(), f"Relative manifest target does not exist: {rel_target}"

    # Wrapper exists and is executable.
    assert GUARD_HOOK_SH.is_file()
    assert GUARD_HOOK_SH.stat().st_mode & stat.S_IXUSR

    # Plugin icon exists as a square 512..2048px PNG under 2 MB.
    icon_path = REPO_ROOT / ".claude-plugin" / "icon.png"
    assert icon_path.is_file(), "Missing .claude-plugin/icon.png"
    icon_bytes = icon_path.read_bytes()
    assert icon_bytes[:8] == b"\x89PNG\r\n\x1a\n" and icon_bytes[12:16] == b"IHDR"
    icon_w = int.from_bytes(icon_bytes[16:20], "big")
    icon_h = int.from_bytes(icon_bytes[20:24], "big")
    assert icon_w == icon_h and 512 <= icon_w <= 2048, f"Invalid icon dimensions: {icon_w}x{icon_h}"
    assert len(icon_bytes) < 2 * 1024 * 1024, f"Icon exceeds 2 MB: {len(icon_bytes)} bytes"

    # All 3 hook configs invoke the fast-path wrapper with timeout=10 and no CWD fallback.
    agy_entry = root_hooks["chief-of-staff-guard"]["PreToolUse"][0]
    claude_entry = claude_hooks["hooks"]["PreToolUse"][0]
    codex_entry = codex_hooks["hooks"]["PreToolUse"][0]
    for label, entry in (("hooks.json", agy_entry), (".claude-plugin/hooks.json", claude_entry), (".codex-plugin/hooks.json", codex_entry)):
        hook_cmd = entry["hooks"][0]
        assert "skills/chief-of-staff/scripts/chief_guard_hook.sh" in hook_cmd["command"], label
        assert hook_cmd.get("timeout") == 10, f"{label} missing timeout=10"

    assert ":-.}" not in claude_entry["hooks"][0]["command"], "Claude hook must never fall back to '.'"
    assert ":-.}" not in codex_entry["hooks"][0]["command"], "Codex hook must never fall back to '.'"
    assert not (REPO_ROOT / "hooks" / "hooks.json").exists(), "Top-level hooks/hooks.json breaks strict agy validation"

    # Antigravity matcher regex covers every Antigravity-relevant tool guarded by chief_guard.py.
    guard = _load_module("packaging_chief_guard_check", GUARD_PY)
    agy_tools = (guard._WRITE_TOOLS | guard._SHELL_TOOLS | guard._DENIED_TOOLS) - NON_AGY_GUARDED_TOOLS
    assert agy_tools, "Expected non-empty set of Antigravity guarded tools"
    matcher_re = re.compile(f"^(?:{agy_entry['matcher']})$")
    missing_from_matcher = sorted(tool for tool in agy_tools if not matcher_re.match(tool))
    assert not missing_from_matcher, f"Antigravity hooks.json matcher missing tools: {missing_from_matcher}"

    # Claude matcher is tightened (not wildcard '*') and covers Claude write/shell tools only.
    claude_matcher = claude_entry["matcher"]
    assert claude_matcher != "*", "Claude hooks.json matcher must be tightened instead of '*'"
    claude_re = re.compile(f"^(?:{claude_matcher})$")
    for required_claude in ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"):
        assert claude_re.match(required_claude), f"Claude matcher missing tool {required_claude}"
    for readonly_tool in ("Read", "Grep", "Glob", "WebFetch"):
        assert not claude_re.match(readonly_tool), f"Claude matcher should not match read-only tool {readonly_tool}"

    # Codex matcher is tightened (not wildcard '*') and covers all guarded write/shell/destructive tools.
    codex_matcher = codex_entry["matcher"]
    assert codex_matcher != "*", "Codex hooks.json matcher must be tightened instead of '*'"
    codex_re = re.compile(f"^(?:{codex_matcher})$")
    expected_codex_tools = NON_AGY_GUARDED_TOOLS | {
        "apply_patch",
        "delete_file",
        "remove_file",
        "move_file",
        "rename_file",
    }
    missing_codex = sorted(tool for tool in expected_codex_tools if not codex_re.match(tool))
    assert not missing_codex, f"Codex hooks.json matcher missing tools: {missing_codex}"
    for readonly_tool in ("Read", "Grep", "Glob", "WebFetch"):
        assert not codex_re.match(readonly_tool), f"Codex matcher should not match read-only tool {readonly_tool}"

    # wake-hooks.md omits no-op SessionStart/Stop snippets and documents --doctor.
    wake_text = WAKE_HOOKS_MD.read_text(encoding="utf-8")
    assert "briefing_board.py --help" not in wake_text, "Remove no-op SessionStart snippet from wake-hooks.md"
    assert '"command": "true"' not in wake_text, "Remove no-op Stop snippet from wake-hooks.md"
    assert "install.py --doctor" in wake_text, "wake-hooks.md must document install.py --doctor"


def test_hook_configs_execute_in_real_subprocesses(tmp_path: Path) -> None:
    root_hooks = _load_json("hooks.json")
    claude_hooks = _load_json(".claude-plugin/hooks.json")
    codex_hooks = _load_json(".codex-plugin/hooks.json")

    agy_raw_cmd = root_hooks["chief-of-staff-guard"]["PreToolUse"][0]["hooks"][0]["command"]
    # Antigravity resolves relative hook commands against the plugin root.
    agy_cmd = agy_raw_cmd.replace(
        "skills/chief-of-staff/scripts/chief_guard_hook.sh",
        f'"{REPO_ROOT / "skills/chief-of-staff/scripts/chief_guard_hook.sh"}"',
    )
    claude_cmd = claude_hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    codex_cmd = codex_hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"]

    with _non_tmp_workdir(tmp_path) as base_dir:
        outside_cwd = base_dir / "outside_project"
        outside_cwd.mkdir()

        # Plant a decoy hook in outside_cwd to prove none of the 3 hooks ever fall back to CWD '.'.
        decoy = outside_cwd / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
        decoy.parent.mkdir(parents=True)
        decoy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        decoy.chmod(0o755)

        fake_home = base_dir / "home"
        fake_home.mkdir()
        base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(fake_home)}

        # Empty PATH directory without python3 to prove non-chief fast path never spawns Python
        # and chief path fails closed when python3 is unavailable.
        no_py_bin = base_dir / "no_py_bin"
        no_py_bin.mkdir()
        no_py_env = {"PATH": str(no_py_bin), "HOME": str(fake_home)}

        agy_edit_payload = json.dumps(
            {
                "conversationId": "c-1",
                "cwd": str(outside_cwd),
                "toolCall": {"name": "write_file", "args": {"Path": str(outside_cwd / "src/app.py")}},
            }
        )
        agy_git_status = json.dumps(
            {
                "conversationId": "c-1",
                "cwd": str(outside_cwd),
                "toolCall": {"name": "run_command", "args": {"CommandLine": "git status"}},
            }
        )
        claude_edit_payload = json.dumps(
            {
                "cwd": str(outside_cwd),
                "tool_name": "Edit",
                "tool_input": {"file_path": str(outside_cwd / "src/app.py")},
            }
        )
        claude_git_status = json.dumps(
            {"cwd": str(outside_cwd), "tool_name": "Bash", "tool_input": {"command": "git status"}}
        )
        codex_git_status = json.dumps(
            {"cwd": str(outside_cwd), "tool_name": "exec_command", "tool_input": {"cmd": "git status"}}
        )

        # 1. Non-chief fast allow across all 3 configs (even with no python3 in PATH and unset Codex root).
        res = _run_shell_hook(agy_cmd, stdin_text=agy_edit_payload, cwd=outside_cwd, env=no_py_env)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout) == {"decision": "allow"}

        res = _run_shell_hook(
            claude_cmd,
            stdin_text=claude_edit_payload,
            cwd=outside_cwd,
            env={**no_py_env, "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT)},
        )
        assert res.returncode == 0 and res.stdout == "" and res.stderr == ""

        # Non-chief fast allow in Claude even when CLAUDE_PLUGIN_ROOT is completely unset.
        res = _run_shell_hook(claude_cmd, stdin_text=claude_edit_payload, cwd=outside_cwd, env=no_py_env)
        assert res.returncode == 0 and res.stdout == "" and res.stderr == ""

        res = _run_shell_hook(codex_cmd, stdin_text=claude_edit_payload, cwd=outside_cwd, env=no_py_env)
        assert res.returncode == 0 and res.stdout == "" and res.stderr == ""

        # 2. Chief deny on project source edit across all 3 configs.
        chief_env = {**base_env, "SKILLS_II_ROLE": "chief"}
        res = _run_shell_hook(agy_cmd, stdin_text=agy_edit_payload, cwd=outside_cwd, env=chief_env)
        assert res.returncode == 0, res.stderr
        parsed = json.loads(res.stdout)
        assert parsed["decision"] == "deny" and "dispatch-workers" in parsed["reason"]

        res = _run_shell_hook(
            claude_cmd,
            stdin_text=claude_edit_payload,
            cwd=outside_cwd,
            env={**chief_env, "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT)},
        )
        assert res.returncode == 2 and "dispatch-workers" in res.stderr

        res = _run_shell_hook(
            codex_cmd,
            stdin_text=claude_edit_payload,
            cwd=outside_cwd,
            env={**chief_env, "CODEX_PLUGIN_ROOT": str(REPO_ROOT)},
        )
        assert res.returncode == 2 and "dispatch-workers" in res.stderr

        # Codex PLUGIN_ROOT fallback env var works too.
        res = _run_shell_hook(
            codex_cmd,
            stdin_text=claude_edit_payload,
            cwd=outside_cwd,
            env={**chief_env, "PLUGIN_ROOT": str(REPO_ROOT)},
        )
        assert res.returncode == 2 and "dispatch-workers" in res.stderr

        # 3. Chief allow on read-only git status across all 3 configs.
        res = _run_shell_hook(agy_cmd, stdin_text=agy_git_status, cwd=outside_cwd, env=chief_env)
        assert res.returncode == 0 and json.loads(res.stdout) == {"decision": "allow"}

        res = _run_shell_hook(
            claude_cmd,
            stdin_text=claude_git_status,
            cwd=outside_cwd,
            env={**chief_env, "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT)},
        )
        assert res.returncode == 0 and res.stdout == "" and res.stderr == ""

        res = _run_shell_hook(
            codex_cmd,
            stdin_text=codex_git_status,
            cwd=outside_cwd,
            env={**chief_env, "CODEX_PLUGIN_ROOT": str(REPO_ROOT)},
        )
        assert res.returncode == 0 and res.stdout == "" and res.stderr == ""

        # 4. Chief fail-closed in Claude & Codex when plugin root env vars are unset/non-absolute/missing hook
        # (decoy in CWD must NOT be used).
        for bad_claude_env in (
            chief_env,
            {**chief_env, "CLAUDE_PLUGIN_ROOT": ""},
            {**chief_env, "CLAUDE_PLUGIN_ROOT": "."},
            {**chief_env, "CLAUDE_PLUGIN_ROOT": "relative/path"},
            {**chief_env, "CLAUDE_PLUGIN_ROOT": str(base_dir / "missing-plugin-root")},
        ):
            res = _run_shell_hook(claude_cmd, stdin_text=claude_edit_payload, cwd=outside_cwd, env=bad_claude_env)
            assert res.returncode == 2 and res.stderr.strip() != "", (
                f"Expected Claude hook fail-closed exit 2 for env={bad_claude_env}, got {res}"
            )

        for bad_codex_env in (
            chief_env,
            {**chief_env, "CODEX_PLUGIN_ROOT": ""},
            {**chief_env, "CODEX_PLUGIN_ROOT": "."},
            {**chief_env, "CODEX_PLUGIN_ROOT": "relative/path"},
            {**chief_env, "CODEX_PLUGIN_ROOT": str(base_dir / "missing-plugin-root")},
            {**chief_env, "PLUGIN_ROOT": ""},
            {**chief_env, "PLUGIN_ROOT": "relative/path"},
        ):
            res = _run_shell_hook(codex_cmd, stdin_text=claude_edit_payload, cwd=outside_cwd, env=bad_codex_env)
            assert res.returncode == 2 and res.stderr.strip() != "", (
                f"Expected Codex hook fail-closed exit 2 for env={bad_codex_env}, got {res}"
            )

        # 5. Chief fail-closed in wrapper when python3 is unavailable.
        chief_no_py = {**no_py_env, "SKILLS_II_ROLE": "chief"}
        res = _run_shell_hook(agy_cmd, stdin_text=agy_edit_payload, cwd=outside_cwd, env=chief_no_py)
        assert res.returncode == 0
        assert json.loads(res.stdout) == {
            "decision": "deny",
            "reason": "Chief of Staff guard unavailable or failed closed.",
        }

        res = _run_shell_hook(
            claude_cmd,
            stdin_text=claude_edit_payload,
            cwd=outside_cwd,
            env={**chief_no_py, "CLAUDE_PLUGIN_ROOT": str(REPO_ROOT)},
        )
        assert res.returncode == 2 and "failed closed" in res.stderr.lower()

        # 5b. Chief fail-closed in --agy mode on malformed or empty stdin JSON (must emit deny JSON + exit 0).
        for bad_stdin in ("{not valid json", ""):
            res = _run_shell_hook(agy_cmd, stdin_text=bad_stdin, cwd=outside_cwd, env=chief_env)
            assert res.returncode == 0, f"Expected exit 0 JSON deny for malformed --agy stdin {bad_stdin!r}, got {res}"
            assert json.loads(res.stdout) == {
                "decision": "deny",
                "reason": "Chief of Staff guard unavailable or failed closed.",
            }

        # 6. Symlinked plugin & skill invocation of setup_init.py via real hook subprocesses.
        agy_plugin = fake_home / ".gemini" / "config" / "plugins" / "skills-ii"
        agy_plugin.parent.mkdir(parents=True)
        agy_plugin.symlink_to(REPO_ROOT, target_is_directory=True)

        claude_skill = fake_home / ".claude" / "skills" / "chief-of-staff"
        claude_skill.parent.mkdir(parents=True)
        claude_skill.symlink_to(REPO_ROOT / "skills" / "chief-of-staff", target_is_directory=True)

        agy_setup_payload = json.dumps(
            {
                "conversationId": "c-2",
                "cwd": str(outside_cwd),
                "toolCall": {
                    "name": "run_command",
                    "args": {
                        "CommandLine": (
                            f"python3 ~/.gemini/config/plugins/skills-ii/skills/chief-of-staff/scripts/setup_init.py "
                            f"--repo-root {outside_cwd} --fleet-config ~/.config/skills-ii/fleet.json"
                        )
                    },
                },
            }
        )
        symlink_agy_cmd = f'"{agy_plugin / "skills/chief-of-staff/scripts/chief_guard_hook.sh"}" --agy'
        res = _run_shell_hook(symlink_agy_cmd, stdin_text=agy_setup_payload, cwd=outside_cwd, env=chief_env)
        assert res.returncode == 0, res.stderr
        assert json.loads(res.stdout) == {"decision": "allow"}

        claude_setup_payload = json.dumps(
            {
                "cwd": str(outside_cwd),
                "tool_name": "Bash",
                "tool_input": {
                    "command": (
                        f"python3 ~/.claude/skills/chief-of-staff/scripts/setup_init.py "
                        f"--repo-root {outside_cwd} --fleet-config ~/.config/skills-ii/fleet.json"
                    )
                },
            }
        )
        res = _run_shell_hook(
            claude_cmd,
            stdin_text=claude_setup_payload,
            cwd=outside_cwd,
            env={**chief_env, "CLAUDE_PLUGIN_ROOT": str(agy_plugin)},
        )
        assert res.returncode == 0 and res.stdout == "" and res.stderr == ""


def test_install_script_link_copy_check_force_and_uninstall(tmp_path: Path) -> None:
    agy_dir = tmp_path / "agy-plugins"
    claude_dir = tmp_path / "claude-skills"
    codex_dir = tmp_path / "codex-skills"
    common = [
        "--antigravity-plugins-dir", str(agy_dir),
        "--claude-skills-dir", str(claude_dir),
        "--codex-skills-dir", str(codex_dir),
    ]

    # Dry-run creates nothing and check reports missing.
    dry = _run_install([*common, "--dry-run"])
    assert dry.returncode == 0, dry.stderr
    assert not agy_dir.exists()
    assert _run_install([*common, "--check"]).returncode != 0

    # Symlink install + check + hook wiring note for Claude/Codex.
    link_res = _run_install([*common, "--mode", "link"])
    assert link_res.returncode == 0, link_res.stderr
    assert "wake-hooks.md" in link_res.stdout and "--plugin-dir" in link_res.stdout
    assert (agy_dir / "skills-ii").is_symlink()
    for name in EXPECTED_SKILLS:
        assert (claude_dir / name).is_symlink()
        assert (codex_dir / name).is_symlink()
    check_link = _run_install([*common, "--check"])
    assert check_link.returncode == 0, check_link.stdout + check_link.stderr

    # Uninstall symlinks cleanly.
    rm_res = _run_install([*common, "--uninstall"])
    assert rm_res.returncode == 0, rm_res.stderr
    assert not (agy_dir / "skills-ii").exists()
    assert _run_install([*common, "--check"]).returncode != 0

    # Copy mode + plugin integrity (no dangling relative paths in copied plugin.json).
    copy_res = _run_install([*common, "--mode", "copy"])
    assert copy_res.returncode == 0, copy_res.stderr
    copied_plugin = agy_dir / "skills-ii"
    assert (copied_plugin / "plugin.json").is_file()
    assert (copied_plugin / "hooks.json").is_file()
    assert (copied_plugin / ".codex-plugin" / "hooks.json").is_file()
    assert not (copied_plugin / ".git").exists()
    copied_manifest = json.loads((copied_plugin / "plugin.json").read_text(encoding="utf-8"))
    codex_hook_rel = copied_manifest["extensions"]["com.openai"]["hooks"]
    assert (copied_plugin / codex_hook_rel).is_file(), f"Dangling relative path in copied plugin.json: {codex_hook_rel}"
    for name in EXPECTED_SKILLS:
        assert (copied_plugin / "skills" / name / "SKILL.md").is_file()
        assert (copied_plugin / "skills" / name / "LICENSE").is_file()
        assert (copied_plugin / "skills" / name / "agents" / "openai.yaml").is_file()
        for non_runtime in ("tests", "evals", "research"):
            assert not (copied_plugin / "skills" / name / non_runtime).exists(), (
                f"Copy mode should omit non-runtime {name}/{non_runtime}"
            )
    assert (copied_plugin / "skills" / "chief-of-staff" / "assets" / "briefing-template.html").is_file()
    assert (copied_plugin / "skills" / "dispatch-workers" / "references" / "cold-review.md").is_file()
    assert (copied_plugin / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh").stat().st_mode & stat.S_IXUSR
    assert _run_install([*common, "--check"]).returncode == 0

    # Non-symlink directory blocks overwrite/uninstall without --force, succeeds with --force.
    assert _run_install([*common, "--mode", "link"]).returncode != 0
    assert _run_install([*common, "--uninstall"]).returncode != 0
    assert _run_install([*common, "--mode", "link", "--force"]).returncode == 0
    assert (agy_dir / "skills-ii").is_symlink()


def test_install_script_universal_warnings_and_provider_validation(tmp_path: Path) -> None:
    agy_dir = tmp_path / "agy-plugins"
    codex_dir = tmp_path / "codex-skills"
    univ_dir = tmp_path / "universal-skills"

    # Universal install, check, and uninstall.
    res = _run_install(["--providers", "universal", "--universal-skills-dir", str(univ_dir)])
    assert res.returncode == 0, res.stderr
    for name in EXPECTED_SKILLS:
        assert (univ_dir / name).is_symlink()
    assert _run_install(["--providers", "universal", "--universal-skills-dir", str(univ_dir), "--check"]).returncode == 0
    assert _run_install(["--providers", "universal", "--universal-skills-dir", str(univ_dir), "--uninstall"]).returncode == 0

    # Duplicate warnings for both antigravity+universal AND codex+universal.
    warn_agy = _run_install(
        [
            "--providers", "antigravity,universal",
            "--antigravity-plugins-dir", str(agy_dir),
            "--universal-skills-dir", str(univ_dir),
            "--dry-run",
        ]
    )
    assert warn_agy.returncode == 0
    assert "antigravity" in warn_agy.stderr.lower() and "duplicate" in warn_agy.stderr.lower()

    warn_codex = _run_install(
        [
            "--providers", "codex,universal",
            "--codex-skills-dir", str(codex_dir),
            "--universal-skills-dir", str(univ_dir),
            "--dry-run",
        ]
    )
    assert warn_codex.returncode == 0
    assert "codex" in warn_codex.stderr.lower() and "duplicate" in warn_codex.stderr.lower()

    # Empty or invalid --providers must fail with exit code 2 (never silently fall back to all).
    for bad_providers in ("", ",", " , ", "nonexistent"):
        bad = _run_install(["--providers", bad_providers, "--dry-run"])
        assert bad.returncode == 2, f"Expected exit 2 for --providers {bad_providers!r}, got {bad.returncode}"


def test_install_script_env_vars_and_check_failure_modes(tmp_path: Path) -> None:
    install_mod = _load_module("packaging_install_mod_test", INSTALL_SCRIPT)

    # Environment variable resolution: CLAUDE_CONFIG_DIR, CODEX_HOME, AGY_GEMINI_ROOT / GEMINI_ROOT / GEMINI_HOME.
    claude_cfg = tmp_path / "custom-claude"
    codex_home = tmp_path / "custom-codex"
    agy_root = tmp_path / "custom-gemini"
    dirs = install_mod.default_provider_dirs(
        {
            "CLAUDE_CONFIG_DIR": str(claude_cfg),
            "CODEX_HOME": str(codex_home),
            "AGY_GEMINI_ROOT": str(agy_root),
        }
    )
    assert dirs["claude"] == claude_cfg / "skills"
    assert dirs["codex"] == codex_home / "skills"
    assert dirs["antigravity"] == agy_root / "config" / "plugins"

    # GEMINI_HOME containing a .gemini subdir resolves to <root>/.gemini/config/plugins.
    home_with_dot_gemini = tmp_path / "fake-home"
    (home_with_dot_gemini / ".gemini").mkdir(parents=True)
    dirs2 = install_mod.default_provider_dirs({"GEMINI_HOME": str(home_with_dot_gemini)})
    assert dirs2["antigravity"] == home_with_dot_gemini / ".gemini" / "config" / "plugins"

    # GEMINI_CLI_HOME is honored with parity across install.py and chief-of-staff scripts.
    cli_gem = tmp_path / "cli-gemini"
    dirs3 = install_mod.default_provider_dirs({"GEMINI_CLI_HOME": str(cli_gem)})
    assert dirs3["antigravity"] == cli_gem / "config" / "plugins"

    # End-to-end subprocess honors env vars.
    res = _run_install(
        ["--providers", "claude,codex,antigravity", "--mode", "link"],
        env={
            "CLAUDE_CONFIG_DIR": str(claude_cfg),
            "CODEX_HOME": str(codex_home),
            "GEMINI_ROOT": str(agy_root),
            "AGY_GEMINI_ROOT": "",
        },
    )
    assert res.returncode == 0, res.stderr
    assert (agy_root / "config" / "plugins" / "skills-ii").is_symlink()
    assert (claude_cfg / "skills" / "chief-of-staff").is_symlink()
    assert (codex_home / "skills" / "chief-of-staff").is_symlink()

    # --check failure modes: broken, mismatch, incomplete.
    check_dir = tmp_path / "check-cases"
    agy_plugins = check_dir / "agy"
    claude_skills = check_dir / "claude"
    agy_plugins.mkdir(parents=True)
    claude_skills.mkdir(parents=True)

    # Broken symlink.
    (agy_plugins / "skills-ii").symlink_to(tmp_path / "does-not-exist", target_is_directory=True)
    broken = _run_install(["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_plugins), "--check"])
    assert broken.returncode == 1 and "[broken]" in broken.stdout

    # Mismatch symlink (points to existing wrong directory).
    wrong_target = tmp_path / "wrong-target"
    wrong_target.mkdir()
    (agy_plugins / "skills-ii").unlink()
    (agy_plugins / "skills-ii").symlink_to(wrong_target, target_is_directory=True)
    mismatch = _run_install(["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_plugins), "--check"])
    assert mismatch.returncode == 1 and "[mismatch]" in mismatch.stdout

    # Incomplete copy-mode plugin (missing hooks.json, then missing a skill SKILL.md).
    (agy_plugins / "skills-ii").unlink()
    assert _run_install(
        ["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_plugins), "--mode", "copy"]
    ).returncode == 0
    (agy_plugins / "skills-ii" / "hooks.json").unlink()
    inc1 = _run_install(["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_plugins), "--check"])
    assert inc1.returncode == 1 and "[incomplete]" in inc1.stdout and "hooks.json" in inc1.stdout

    assert _run_install(
        ["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_plugins), "--mode", "copy", "--force"]
    ).returncode == 0
    (agy_plugins / "skills-ii" / "skills" / "chief-of-staff" / "SKILL.md").unlink()
    inc2 = _run_install(["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_plugins), "--check"])
    assert inc2.returncode == 1 and "[incomplete]" in inc2.stdout and "chief-of-staff/SKILL.md" in inc2.stdout


def test_install_script_foreign_symlink_self_overwrite_and_atomicity(tmp_path: Path) -> None:
    install_mod = _load_module("packaging_install_safety_test", INSTALL_SCRIPT)

    # 1. Foreign symlink refusal (both install & uninstall) without --force, allowed with --force.
    agy_dir = tmp_path / "agy-foreign"
    agy_dir.mkdir()
    foreign_target = tmp_path / "some-other-plugin"
    foreign_target.mkdir()
    (agy_dir / "skills-ii").symlink_to(foreign_target, target_is_directory=True)

    res_inst = _run_install(["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_dir)])
    assert res_inst.returncode == 1 and "foreign symlink" in res_inst.stderr.lower()
    assert (agy_dir / "skills-ii").resolve() == foreign_target.resolve()

    res_rm = _run_install(["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_dir), "--uninstall"])
    assert res_rm.returncode == 1 and "foreign symlink" in res_rm.stderr.lower()
    assert (agy_dir / "skills-ii").is_symlink()

    res_force = _run_install(["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_dir), "--force"])
    assert res_force.returncode == 0, res_force.stderr
    assert (agy_dir / "skills-ii").resolve() == REPO_ROOT.resolve()

    # 2. Self-overwrite / parent-child overlap refused even with --force.
    # dest == source (claude skills dir pointing directly at REPO_ROOT/skills)
    self_eq = _run_install(
        ["--providers", "claude", "--claude-skills-dir", str(REPO_ROOT / "skills"), "--force"]
    )
    assert self_eq.returncode == 1 and "overlaps" in self_eq.stderr.lower()

    # dest inside source (antigravity plugin dir pointing at REPO_ROOT itself)
    self_child = _run_install(
        ["--providers", "antigravity", "--antigravity-plugins-dir", str(REPO_ROOT), "--force"]
    )
    assert self_child.returncode == 1 and "overlaps" in self_child.stderr.lower()

    # dest ancestor of source (verified directly via _check_no_overlap)
    with pytest.raises(RuntimeError, match="overlaps"):
        install_mod._check_no_overlap(REPO_ROOT.parent, REPO_ROOT, REPO_ROOT)

    # 3. Atomic pre-validation: if a later target conflicts, earlier targets are NOT mutated.
    atomic_agy = tmp_path / "atomic-agy"
    atomic_claude = tmp_path / "atomic-claude"
    blocker = atomic_claude / EXPECTED_SKILLS[-1]
    blocker.mkdir(parents=True)
    (blocker / "sentinel.txt").write_text("keep", encoding="utf-8")

    res_atomic = _run_install(
        [
            "--providers", "antigravity,claude",
            "--antigravity-plugins-dir", str(atomic_agy),
            "--claude-skills-dir", str(atomic_claude),
        ]
    )
    assert res_atomic.returncode == 1
    assert not (atomic_agy / "skills-ii").exists(), "Antigravity target was created despite later conflict"
    for earlier_skill in EXPECTED_SKILLS[:-1]:
        assert not (atomic_claude / earlier_skill).exists(), f"Earlier target {earlier_skill} was created despite conflict"
    assert (blocker / "sentinel.txt").read_text(encoding="utf-8") == "keep"


def test_sync_manifests_check_drift_and_write_mode(tmp_path: Path) -> None:
    assert SYNC_MANIFESTS_SCRIPT.is_file()
    assert SYNC_MANIFESTS_SCRIPT.stat().st_mode & stat.S_IXUSR

    # 1. Clean repository passes --check with exit 0.
    clean = subprocess.run(
        [sys.executable, str(SYNC_MANIFESTS_SCRIPT), "--check"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert clean.returncode == 0, clean.stdout + clean.stderr

    # 2. Isolated copy with drifted fields fails --check with exit 1 + unified diff, then syncs cleanly.
    sandbox = tmp_path / "repo"
    for rel in (
        "plugin.json",
        ".claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        ".codex-plugin/plugin.json",
        ".agents/plugins/marketplace.json",
    ):
        dst = sandbox / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text((REPO_ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")

    # Introduce drift in root plugin.json and verify all 4 downstream manifests are flagged & synced
    # while preserving provider-specific keys ($schema, skills, hooks, source, policy, category).
    root_manifest = json.loads((sandbox / "plugin.json").read_text(encoding="utf-8"))
    root_manifest["version"] = "2.1.0"
    root_manifest["extensions"]["com.openai"]["interface"]["displayName"] = "Skills II Pro"
    (sandbox / "plugin.json").write_text(json.dumps(root_manifest, indent=2) + "\n", encoding="utf-8")

    drifted = subprocess.run(
        [sys.executable, str(SYNC_MANIFESTS_SCRIPT), "--check", "--repo-root", str(sandbox)],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert drifted.returncode == 1
    for rel in (
        ".claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        ".codex-plugin/plugin.json",
        ".agents/plugins/marketplace.json",
    ):
        assert rel in drifted.stderr, f"Expected {rel} in drift diff stderr: {drifted.stderr}"

    synced = subprocess.run(
        [sys.executable, str(SYNC_MANIFESTS_SCRIPT), "--repo-root", str(sandbox)],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert synced.returncode == 0, synced.stdout + synced.stderr

    recheck = subprocess.run(
        [sys.executable, str(SYNC_MANIFESTS_SCRIPT), "--check", "--repo-root", str(sandbox)],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert recheck.returncode == 0, recheck.stdout + recheck.stderr

    # Provider-specific keys preserved and shared fields updated.
    claude_mp = json.loads((sandbox / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    assert "$schema" in claude_mp
    assert claude_mp["plugins"][0]["source"] == "./"
    assert claude_mp["plugins"][0]["version"] == "2.1.0"

    codex_p = json.loads((sandbox / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
    assert codex_p["skills"] == "./skills/"
    assert codex_p["hooks"] == "./.codex-plugin/hooks.json"
    assert codex_p["version"] == "2.1.0"
    assert codex_p["interface"]["displayName"] == "Skills II Pro"

    univ_mp = json.loads((sandbox / ".agents/plugins/marketplace.json").read_text(encoding="utf-8"))
    assert univ_mp["interface"]["displayName"] == "Skills II Pro"
    assert univ_mp["plugins"][0]["version"] == "2.1.0"
    assert univ_mp["plugins"][0]["policy"]["installation"] == "AVAILABLE"
    assert univ_mp["plugins"][0]["category"] == "Developer Tools"


def test_install_doctor_detects_duplicates_inactive_hooks_broken_links_legacy_and_standalone(tmp_path: Path) -> None:
    install_mod = _load_module("packaging_install_doctor_test", INSTALL_SCRIPT)

    agy_plugins = tmp_path / "gemini" / "config" / "plugins"
    claude_home = tmp_path / "claude"
    claude_skills = claude_home / "skills"
    codex_home = tmp_path / "codex"
    codex_skills = codex_home / "skills"
    univ_skills = tmp_path / "agents" / "skills"

    base_args = [
        "--antigravity-plugins-dir", str(agy_plugins),
        "--claude-skills-dir", str(claude_skills),
        "--codex-skills-dir", str(codex_skills),
        "--universal-skills-dir", str(univ_skills),
    ]

    # Mutually exclusive flags and --json validation.
    assert _run_install(["--doctor", "--check"]).returncode == 2
    assert _run_install(["--check", "--json"]).returncode == 2

    # 1. Install default providers (antigravity, claude, codex) without hook wiring for claude/codex.
    assert _run_install([*base_args[:6], "--mode", "link"]).returncode == 0
    doc_unwired = _run_install([*base_args, "--doctor", "--json"])
    assert doc_unwired.returncode == 0, doc_unwired.stdout + doc_unwired.stderr
    report = json.loads(doc_unwired.stdout)
    assert report["healthy"] is True
    assert report["manifest_sync"] == "ok"
    unwired_providers = {
        f["provider"] for f in report["findings"] if f["code"] == "inactive_chief_guard_hook"
    }
    assert unwired_providers == {"claude", "codex"}

    # 2. Wire Claude settings.json & Codex hooks.json -> inactive hook warnings clear cleanly.
    (claude_home / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"command": "chief_guard_hook.sh"}]}}),
        encoding="utf-8",
    )
    (codex_home / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"command": "chief_guard_hook.sh"}]}}),
        encoding="utf-8",
    )
    doc_wired = _run_install([*base_args, "--doctor", "--json"])
    assert doc_wired.returncode == 0, doc_wired.stdout + doc_wired.stderr
    wired_report = json.loads(doc_wired.stdout)
    assert wired_report["healthy"] is True
    assert wired_report["error_count"] == 0
    assert wired_report["warning_count"] == 0

    # 3. Cross-root duplicate skills (antigravity/codex/claude + universal) -> exit 1.
    assert _run_install(["--providers", "universal", "--universal-skills-dir", str(univ_skills)]).returncode == 0
    doc_dup = _run_install([*base_args, "--doctor", "--json"])
    assert doc_dup.returncode == 1
    dup_report = json.loads(doc_dup.stdout)
    dup_findings = [f for f in dup_report["findings"] if f["code"] == "duplicate_skill_root"]
    assert any("antigravity+universal" == f["provider"] for f in dup_findings)
    assert any("codex+universal" == f["provider"] for f in dup_findings)
    assert _run_install(["--providers", "universal", "--universal-skills-dir", str(univ_skills), "--uninstall"]).returncode == 0

    # 4. Legacy removed skill directory + broken symlink -> exit 1.
    (claude_skills / "delegate-to-thread").mkdir()
    (codex_skills / "orchestrate-threads").mkdir()
    (claude_skills / "chief-of-staff").unlink()
    (claude_skills / "chief-of-staff").symlink_to(tmp_path / "does-not-exist", target_is_directory=True)
    doc_bad = _run_install([*base_args, "--doctor", "--json"])
    assert doc_bad.returncode == 1
    bad_codes = {f["code"] for f in json.loads(doc_bad.stdout)["findings"]}
    assert "legacy_skill_dir" in bad_codes
    assert "broken_symlink" in bad_codes

    # Clean up legacy dirs & restore link.
    (claude_skills / "delegate-to-thread").rmdir()
    (codex_skills / "orchestrate-threads").rmdir()
    assert _run_install(["--providers", "claude", "--claude-skills-dir", str(claude_skills), "--force"]).returncode == 0

    # 5. Non-executable chief_guard_hook.sh in copied Antigravity plugin -> exit 1.
    assert _run_install(
        ["--providers", "antigravity", "--antigravity-plugins-dir", str(agy_plugins), "--mode", "copy", "--force"]
    ).returncode == 0
    copied_hook = agy_plugins / "skills-ii" / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
    copied_hook.chmod(0o644)
    doc_noexec = _run_install([*base_args, "--doctor", "--json"])
    assert doc_noexec.returncode == 1
    assert any(f["code"] == "non_executable_guard_hook" for f in json.loads(doc_noexec.stdout)["findings"])
    copied_hook.chmod(0o755)

    # 6. Missing python3 on PATH -> error reported via run_doctor.
    dirs = {
        "antigravity": agy_plugins,
        "claude": claude_skills,
        "codex": codex_skills,
        "universal": univ_skills,
    }
    rc_nopy, rep_nopy = install_mod.run_doctor(
        REPO_ROOT, list(install_mod.ALL_DOCTOR_PROVIDERS), dirs, env={"PATH": str(tmp_path / "empty-bin")}
    )
    assert rc_nopy == 1
    assert any(f["code"] == "missing_python3" for f in rep_nopy["findings"])

    # 7. Standalone copied plugin without scripts/sync_manifests.py skips manifest sync gracefully.
    standalone_root = agy_plugins / "skills-ii"
    assert not (standalone_root / "scripts" / "sync_manifests.py").exists()
    rc_standalone, rep_standalone = install_mod.run_doctor(
        standalone_root, ["antigravity"], {"antigravity": agy_plugins}
    )
    assert rc_standalone == 0, rep_standalone
    assert rep_standalone["manifest_sync"] == "skipped"


def test_install_doctor_claude_and_codex_hooks_plugins_overlap_and_malformed_configs(tmp_path: Path) -> None:
    def _doctor_json(claude_home: Path, codex_home: Path, *, providers: str = "claude,codex") -> tuple[int, dict, str]:
        res = _run_install(
            [
                "--providers", providers,
                "--claude-skills-dir", str(claude_home / "skills"),
                "--codex-skills-dir", str(codex_home / "skills"),
                "--doctor",
                "--json",
            ]
        )
        assert res.returncode in (0, 1), res.stderr
        return res.returncode, json.loads(res.stdout), res.stdout

    def _doctor_text(claude_home: Path, codex_home: Path, *, providers: str = "claude,codex") -> subprocess.CompletedProcess[str]:
        return _run_install(
            [
                "--providers", providers,
                "--claude-skills-dir", str(claude_home / "skills"),
                "--codex-skills-dir", str(codex_home / "skills"),
                "--doctor",
            ]
        )

    # 1. Claude settings.json PreToolUse wired (nested real schema + chief_guard.py) -> 0 warnings.
    c1 = tmp_path / "case1_claude"
    x1 = tmp_path / "case1_codex"
    assert _run_install(["--providers", "claude", "--claude-skills-dir", str(c1 / "skills"), "--mode", "link"]).returncode == 0
    (c1 / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash|mcp__.*",
                            "hooks": [{"type": "command", "command": "/opt/plugins/skills-ii/chief_guard_hook.sh"}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c1, x1, providers="claude")
    assert rc == 0 and rep["error_count"] == 0 and rep["warning_count"] == 0, rep

    # PostToolUse-only mention does NOT suppress inactive_chief_guard_hook.
    (c1 / "settings.json").write_text(
        json.dumps({"hooks": {"PostToolUse": [{"hooks": [{"command": "chief_guard_hook.sh"}]}]}}),
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c1, x1, providers="claude")
    assert rc == 0 and [f["code"] for f in rep["findings"]] == ["inactive_chief_guard_hook"]

    # settings.local.json referencing chief_guard.py suppresses warning cleanly.
    (c1 / "settings.local.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"hooks": [{"command": "python3 /opt/chief_guard.py"}]}]}}),
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c1, x1, providers="claude")
    assert rc == 0 and rep["warning_count"] == 0, rep

    def _populate_mock_plugin(plugin_dir: Path, provider: str) -> Path:
        manifest_dir = plugin_dir / f".{provider}-plugin"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        (manifest_dir / "hooks.json").write_text(
            (REPO_ROOT / f".{provider}-plugin" / "hooks.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        hook_script = plugin_dir / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
        hook_script.parent.mkdir(parents=True, exist_ok=True)
        hook_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        hook_script.chmod(0o755)
        hook_script.with_name("chief_guard.py").write_text("# stub\n", encoding="utf-8")
        return plugin_dir

    # 2. Claude installed_plugins.json native plugin (dict-keyed real schema & list schema).
    c2 = tmp_path / "case2_claude"
    x2 = tmp_path / "case2_codex"
    c2_plug = _populate_mock_plugin(tmp_path / "case2_claude_plugin", "claude")
    (c2 / "plugins").mkdir(parents=True)
    (c2 / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    "skills-ii@skills-ii": [
                        {"scope": "user", "installPath": str(c2_plug), "version": "2.0.0"}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    # Plugin only (no bare skills) -> 0 warnings.
    rc, rep, _ = _doctor_json(c2, x2, providers="claude")
    assert rc == 0 and rep["error_count"] == 0 and rep["warning_count"] == 0, rep

    # Adding bare skill symlinks alongside native plugin -> duplicate_plugin_and_skills warning (no inactive_chief_guard_hook).
    assert _run_install(["--providers", "claude", "--claude-skills-dir", str(c2 / "skills"), "--mode", "link"]).returncode == 0
    rc, rep, _ = _doctor_json(c2, x2, providers="claude")
    assert rc == 0
    codes = [(f["severity"], f["code"], f.get("provider")) for f in rep["findings"]]
    assert codes == [("warning", "duplicate_plugin_and_skills", "claude")], rep
    text_out = _doctor_text(c2, x2, providers="claude")
    assert text_out.returncode == 0 and "[warn] duplicate_plugin_and_skills (claude)" in text_out.stdout

    # List-format installed_plugins.json with installPath also detected cleanly.
    (c2 / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"plugins": [{"name": "skills-ii", "version": "2.0.0", "installPath": str(c2_plug)}]}),
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c2, x2, providers="claude")
    assert rc == 0 and [f["code"] for f in rep["findings"]] == ["duplicate_plugin_and_skills"], rep

    # Explicit enabledPlugins: false disables native plugin detection.
    (c2 / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"skills-ii": False}}),
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c2, x2, providers="claude")
    assert rc == 0 and [f["code"] for f in rep["findings"]] == ["inactive_chief_guard_hook"], rep

    # 3. Codex hooks.json PreToolUse wired -> 0 warnings; PostToolUse-only still warns.
    c3 = tmp_path / "case3_claude"
    x3 = tmp_path / "case3_codex"
    assert _run_install(["--providers", "codex", "--codex-skills-dir", str(x3 / "skills"), "--mode", "link"]).returncode == 0
    (x3 / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Edit|Write|MultiEdit|NotebookEdit|apply_patch|write_file|edit_file|create_file|Bash|bash|Shell|shell|exec_command|shell_command|run_command|send_command_input|local_shell|write_stdin|delete_file|remove_file|move_file|rename_file|mcp__.*",
                            "hooks": [{"type": "command", "command": "/opt/skills-ii/chief_guard_hook.sh"}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c3, x3, providers="codex")
    assert rc == 0 and rep["error_count"] == 0 and rep["warning_count"] == 0, rep

    (x3 / "hooks.json").write_text(
        json.dumps({"hooks": {"PostToolUse": [{"hooks": [{"command": "chief_guard.py"}]}]}}),
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c3, x3, providers="codex")
    assert rc == 0 and [f["code"] for f in rep["findings"]] == ["inactive_chief_guard_hook"], rep

    # 4. Codex native plugin enabled (.tmp/marketplaces/skills-ii + config.toml) -> 0 warnings alone, overlap warning with bare skills.
    c4 = tmp_path / "case4_claude"
    x4 = tmp_path / "case4_codex"
    _populate_mock_plugin(x4 / ".tmp" / "marketplaces" / "skills-ii", "codex")
    (x4 / "config.toml").write_text(
        '[plugins."skills-ii@skills-ii"]\nenabled = true\n',
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c4, x4, providers="codex")
    assert rc == 0 and rep["error_count"] == 0 and rep["warning_count"] == 0, rep

    # Adding bare Codex skill symlinks alongside native plugin -> duplicate_plugin_and_skills (codex).
    assert _run_install(["--providers", "codex", "--codex-skills-dir", str(x4 / "skills"), "--mode", "link"]).returncode == 0
    rc, rep, _ = _doctor_json(c4, x4, providers="codex")
    assert rc == 0
    codes = [(f["severity"], f["code"], f.get("provider")) for f in rep["findings"]]
    assert codes == [("warning", "duplicate_plugin_and_skills", "codex")], rep
    text_out = _doctor_text(c4, x4, providers="codex")
    assert text_out.returncode == 0 and "[warn] duplicate_plugin_and_skills (codex)" in text_out.stdout

    # Disabling Codex plugin in config.toml reverts to inactive_chief_guard_hook (no false overlap).
    (x4 / "config.toml").write_text(
        '[plugins."skills-ii@skills-ii"]\nenabled = false\n',
        encoding="utf-8",
    )
    rc, rep, _ = _doctor_json(c4, x4, providers="codex")
    assert rc == 0 and [f["code"] for f in rep["findings"]] == ["inactive_chief_guard_hook"], rep

    # 5. Codex plugins/cache/<marketplace>/skills-ii directory detected cleanly without config.toml.
    c5 = tmp_path / "case5_claude"
    x5 = tmp_path / "case5_codex"
    _populate_mock_plugin(x5 / "plugins" / "cache" / "local-marketplace" / "skills-ii", "codex")
    rc, rep, _ = _doctor_json(c5, x5, providers="codex")
    assert rc == 0 and rep["warning_count"] == 0, rep

    # 6. Malformed JSON and TOML files never crash --doctor.
    c6 = tmp_path / "case6_claude"
    x6 = tmp_path / "case6_codex"
    assert _run_install(
        [
            "--providers", "claude,codex",
            "--claude-skills-dir", str(c6 / "skills"),
            "--codex-skills-dir", str(x6 / "skills"),
            "--mode", "link",
        ]
    ).returncode == 0
    (c6 / "plugins").mkdir(parents=True)
    (c6 / "settings.json").write_text("{not valid json", encoding="utf-8")
    (c6 / "plugins" / "installed_plugins.json").write_text("[broken", encoding="utf-8")
    (x6 / "hooks.json").write_text("{broken json", encoding="utf-8")
    (x6 / "config.toml").write_text("[plugins.unclosed\nenabled = !!!\n", encoding="utf-8")
    rc, rep, _ = _doctor_json(c6, x6, providers="claude,codex")
    assert rc == 0 and rep["healthy"] is True
    assert {f["provider"] for f in rep["findings"] if f["code"] == "inactive_chief_guard_hook"} == {"claude", "codex"}


def test_all_skills_have_consistent_openai_yaml_metadata() -> None:
    for skill_name in EXPECTED_SKILLS:
        yaml_path = REPO_ROOT / "skills" / skill_name / "agents" / "openai.yaml"
        assert yaml_path.is_file(), f"Missing {yaml_path}"
        text = yaml_path.read_text(encoding="utf-8")
        assert "display_name:" in text, f"{skill_name}: missing display_name"
        short_match = re.search(r'^\s*short_description:\s*"([^"]+)"', text, flags=re.MULTILINE)
        assert short_match is not None, f"{skill_name}: missing quoted short_description"
        short_len = len(short_match.group(1))
        assert 25 <= short_len <= 64, f"{skill_name}: short_description len={short_len}"
        assert f"${skill_name}" in text, f"{skill_name}: default_prompt must mention ${skill_name}"
        assert re.search(r"^\s*allow_implicit_invocation:\s*true\s*$", text, flags=re.MULTILINE), (
            f"{skill_name}: missing policy.allow_implicit_invocation: true"
        )


def test_offline_validation_ci_workflow_gates() -> None:
    workflow_path = REPO_ROOT / ".github" / "workflows" / "offline-validation.yml"
    assert workflow_path.is_file(), f"Missing CI workflow: {workflow_path}"
    text = workflow_path.read_text(encoding="utf-8")

    # Preserve read-only permissions and pinned action SHAs.
    assert "contents: read" in text
    assert re.search(r"uses:\s+actions/checkout@[0-9a-f]{40}\b", text)
    assert re.search(r"uses:\s+actions/setup-python@[0-9a-f]{40}\b", text)

    # Required offline gates.
    for required_cmd in (
        "pytest -q tests skills",
        "sync_manifests.py --check",
        "shellcheck -s sh skills/chief-of-staff/scripts/chief_guard_hook.sh",
        "run_behavioral_evals.py --list",
        "run_paired_evals.py --list",
        "install.py --mode link --dry-run",
        "skillevaluator validate",
    ):
        assert required_cmd in text, f"Missing required CI step command: {required_cmd}"

    # Verify YAML syntax parses cleanly when PyYAML is available.
    try:
        import yaml  # type: ignore[import-untyped]
    except ModuleNotFoundError:
        yaml = None
    if yaml is not None:
        parsed = yaml.safe_load(text)
        assert isinstance(parsed, dict)
        assert parsed.get("permissions") == {"contents": "read"}
        jobs = parsed["jobs"]
        matrix_job = jobs["contracts-matrix"]
        agg_job = jobs["contracts"]
        assert agg_job.get("needs") == ["contracts-matrix"]
        assert agg_job.get("if") == "always()"
        steps = matrix_job["steps"]
        run_blocks = "\n".join(str(step.get("run", "")) for step in steps if isinstance(step, dict))
        for required_cmd in (
            "sync_manifests.py --check",
            "shellcheck -s sh skills/chief-of-staff/scripts/chief_guard_hook.sh",
            "run_behavioral_evals.py --list",
            "run_paired_evals.py --list",
            "install.py --mode link --dry-run",
            "ruff check",
            "pyright ",
            "bandit -q -ll",
        ):
            assert required_cmd in run_blocks


def test_doctor_rejects_comment_only_and_readonly_matcher_hooks(tmp_path: Path) -> None:
    install = _load_module("install_doctor_hardening_test", REPO_ROOT / "scripts" / "install.py")
    bad_comment = tmp_path / "comment.json"
    bad_comment.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash", "hooks": [{"type": "command", "command": "true # chief_guard_hook.sh"}]}]}}), encoding="utf-8")
    assert install._has_pre_tool_use_guard(bad_comment, provider="claude") is False

    bad_matcher = tmp_path / "matcher.json"
    bad_matcher.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Read|Grep", "hooks": [{"type": "command", "command": "/opt/chief_guard_hook.sh"}]}]}}), encoding="utf-8")
    assert install._has_pre_tool_use_guard(bad_matcher, provider="claude") is False

    good_agy = tmp_path / "agy-hooks.json"
    good_agy.write_text(
        json.dumps(
            {
                "chief-of-staff-guard": {
                    "PreToolUse": [
                        {
                            "matcher": "write_to_file|write_file|edit_file|create_file|replace_file_content|multi_replace_file_content|delete_file|remove_file|move_file|rename_file|apply_patch|run_command|send_command_input|write_stdin|exec_command|shell_command|call_mcp_tool|mcp_.*",
                            "hooks": [{"type": "command", "command": "skills/chief-of-staff/scripts/chief_guard_hook.sh --agy"}],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    assert install._has_pre_tool_use_guard(good_agy, provider="antigravity") is True

    empty_agy = tmp_path / "empty-agy.json"
    empty_agy.write_text("{}", encoding="utf-8")
    assert install._has_pre_tool_use_guard(empty_agy, provider="antigravity") is False

    # Disabled marketplace plugin ID disables bare plugins/skills-ii fallback in Claude.
    c_home = tmp_path / "claude-home"
    (c_home / "plugins" / "skills-ii").mkdir(parents=True)
    (c_home / "settings.json").write_text(json.dumps({"enabledPlugins": {"skills-ii@skills-ii": False}}), encoding="utf-8")
    assert install._has_claude_native_plugin(c_home) is False


def test_plugin_hooks_handle_whitespace_roles_and_copy_rejects_escaping_symlinks(tmp_path: Path) -> None:
    # 1. Both plugin hooks fail closed (exit 2) on chief\r, chief\v, chief\f.
    for manifest_rel, root_env in (
        (".claude-plugin/hooks.json", "CLAUDE_PLUGIN_ROOT"),
        (".codex-plugin/hooks.json", "CODEX_PLUGIN_ROOT"),
    ):
        data = json.loads((REPO_ROOT / manifest_rel).read_text(encoding="utf-8"))
        cmd = data["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        assert "unset IFS" not in cmd
        assert '[ -L "$hook" ]' in cmd
        for role_ws in ("chief\r", "chief\v", "chief\f", "\rchief", "\vchief", "\fchief", " \rchief", "chief\r\r", "chief\v\f", "chief\r \r"):
            res = subprocess.run(
                cmd,
                shell=True,
                input=json.dumps({"cwd": str(REPO_ROOT), "tool_name": "Edit", "tool_input": {"file_path": str(REPO_ROOT / "README.md")}}),
                text=True,
                capture_output=True,
                env={**os.environ, "SKILLS_II_ROLE": role_ws, root_env: str(REPO_ROOT)},
                check=False,
            )
            assert res.returncode == 2, f"{manifest_rel} bypassed for {role_ws!r}: rc={res.returncode}"
            assert "dispatch-workers" in res.stderr, f"{manifest_rel} missing dispatch-workers hint for {role_ws!r}: {res.stderr!r}"

        # E2E: symlinked chief_guard_hook.sh fails closed with exit 2.
        sym_plug = tmp_path / f"sym_plug_{root_env}"
        (sym_plug / "skills" / "chief-of-staff" / "scripts").mkdir(parents=True, exist_ok=True)
        (sym_plug / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh").symlink_to(
            REPO_ROOT / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
        )
        res_sym = subprocess.run(
            cmd,
            shell=True,
            input=json.dumps({"cwd": str(REPO_ROOT), "tool_name": "Edit", "tool_input": {"file_path": str(REPO_ROOT / "README.md")}}),
            text=True,
            capture_output=True,
            env={**os.environ, "SKILLS_II_ROLE": "chief", root_env: str(sym_plug)},
            check=False,
        )
        assert res_sym.returncode == 2, f"{manifest_rel} allowed symlinked hook: {res_sym.returncode} {res_sym.stderr!r}"

    # Root hooks.json executes verbatim from REPO_ROOT and matches MCP while ignoring Read/Grep/Glob/WebFetch.
    root_hooks = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
    root_entry = root_hooks["chief-of-staff-guard"]["PreToolUse"][0]
    root_matcher = root_entry["matcher"]
    for must_match in ("call_mcp_tool", "mcp_github_merge", "write_file", "run_command", "apply_patch"):
        assert re.fullmatch(root_matcher, must_match), f"root hooks.json missed {must_match!r}"
    for must_skip in ("Read", "Grep", "Glob", "WebFetch"):
        assert not re.fullmatch(root_matcher, must_skip), f"root hooks.json unexpectedly matched {must_skip!r}"
    res_root = subprocess.run(
        root_entry["hooks"][0]["command"],
        shell=True,
        cwd=str(REPO_ROOT),
        input=json.dumps({"cwd": str(REPO_ROOT), "tool_name": "write_file", "tool_input": {"Path": str(REPO_ROOT / "README.md")}}),
        text=True,
        capture_output=True,
        env={**os.environ, "SKILLS_II_ROLE": "chief"},
        check=False,
    )
    assert res_root.returncode == 0 and json.loads(res_root.stdout)["decision"] == "deny"

    # 2. _matcher_covers_provider enforces full gated write+shell+MCP tool coverage.
    install = _load_module("install_iter5_test", REPO_ROOT / "scripts" / "install.py")
    assert install._matcher_covers_provider("Edit|Write|MultiEdit|NotebookEdit|Bash|mcp__.*", "claude") is True
    assert install._matcher_covers_provider("Edit|Write|MultiEdit|NotebookEdit|Bash", "claude") is False
    assert install._matcher_covers_provider("Edit|Write|Bash", "claude") is False
    assert install._matcher_covers_provider("Edit|Bash", "claude") is False
    full_codex = "Edit|Write|MultiEdit|NotebookEdit|apply_patch|write_file|edit_file|create_file|Bash|bash|Shell|shell|exec_command|shell_command|run_command|send_command_input|local_shell|write_stdin|delete_file|remove_file|move_file|rename_file|mcp__.*"
    assert install._matcher_covers_provider(full_codex, "codex") is True
    assert install._matcher_covers_provider("Edit|Write|MultiEdit|NotebookEdit|apply_patch|Bash|bash|Shell|shell|exec_command|shell_command|write_stdin|delete_file|remove_file|move_file|rename_file", "codex") is False
    assert install._matcher_covers_provider("exec_command|apply_patch", "codex") is False
    assert install._matcher_covers_provider("Edit|Write|Bash", "codex") is False
    full_agy = "write_to_file|write_file|edit_file|create_file|replace_file_content|multi_replace_file_content|delete_file|remove_file|move_file|rename_file|apply_patch|run_command|send_command_input|write_stdin|exec_command|shell_command|call_mcp_tool|mcp_.*"
    assert install._matcher_covers_provider(full_agy, "antigravity") is True
    assert install._matcher_covers_provider("write_file|run_command", "antigravity") is False

    # 3. --force does not crash on a looping symlink at destination.
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    spec_loop = install.TargetSpec(provider="claude", dest=loop_a, source=REPO_ROOT / "skills" / "chief-of-staff")
    install._validate_targets([spec_loop], REPO_ROOT, uninstall=False, force=True)

    # 4. --mode copy rejects escaping symlinks on top-level file, nested dir, and skill dir symlink
    #    without deleting a preexisting target.
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text("secret", encoding="utf-8")

    fake_repo = tmp_path / "fake_repo"
    (fake_repo / "skills" / "demo").mkdir(parents=True)
    (fake_repo / "skills" / "demo" / "SKILL.md").write_text("# demo\n", encoding="utf-8")
    (fake_repo / "plugin.json").write_text("{}", encoding="utf-8")
    (fake_repo / "hooks.json").symlink_to(outside_file)
    dest_dir = tmp_path / "existing_dest"
    dest_dir.mkdir()
    sentinel = dest_dir / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    spec_file = install.TargetSpec(provider="antigravity", dest=dest_dir, source=fake_repo, is_plugin=True)
    with pytest.raises(RuntimeError, match="escaping repo root"):
        install._install_target(spec_file, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()

    (fake_repo / "hooks.json").unlink()
    (fake_repo / "hooks.json").write_text("{}", encoding="utf-8")
    (fake_repo / ".codex-plugin").symlink_to(outside)
    with pytest.raises(RuntimeError, match="escaping repo root"):
        install._install_target(spec_file, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()

    (fake_repo / ".codex-plugin").unlink()
    esc_skill = fake_repo / "skills" / "esc"
    esc_skill.symlink_to(outside)
    spec_skill = install.TargetSpec(provider="claude", dest=dest_dir, source=esc_skill, is_plugin=False)
    with pytest.raises(RuntimeError, match="escaping repo root"):
        install._install_target(spec_skill, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()

    # 5. Iteration 6: reject in-repo dir symlink pointing into COPY_IGNORE_NAMES (tests/)
    #    containing an escaping symlink, internal cyclic dir symlink, and mismatched prefix.
    (fake_repo / "tests").mkdir()
    (fake_repo / "tests" / "leak.txt").symlink_to(outside_file)
    (fake_repo / "skills" / "demo" / "data").symlink_to(fake_repo / "tests")
    spec_demo = install.TargetSpec(provider="claude", dest=dest_dir, source=fake_repo / "skills" / "demo", is_plugin=False)
    with pytest.raises(RuntimeError, match="ignored directory"):
        install._install_target(spec_demo, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()

    (fake_repo / "skills" / "demo" / "data").unlink()
    (fake_repo / "shared").mkdir()
    (fake_repo / "shared" / "escape.txt").symlink_to(outside_file)
    (fake_repo / "skills" / "demo" / "shared_link").symlink_to(fake_repo / "shared")
    with pytest.raises(RuntimeError, match="escaping repo root"):
        install._install_target(spec_demo, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()

    (fake_repo / "skills" / "demo" / "shared_link").unlink()
    (fake_repo / "skills" / "demo" / "a").mkdir()
    (fake_repo / "skills" / "demo" / "a" / "b").symlink_to(fake_repo / "skills" / "demo" / "a")
    with pytest.raises(RuntimeError, match="cyclic symlink"):
        install._install_target(spec_demo, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()

    (fake_repo / "skills" / "demo" / "a" / "b").unlink()
    (fake_repo / "skills" / "demo" / "loop").symlink_to(fake_repo / "skills" / "demo")
    with pytest.raises(RuntimeError, match="cyclic symlink"):
        install._install_target(spec_demo, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()

    (fake_repo / "skills" / "demo" / "loop").unlink()
    (fake_repo / "skills" / "demo" / "mod.pyc").write_bytes(b"pyc")
    (fake_repo / "skills" / "demo" / "bad_link").symlink_to(fake_repo / "skills" / "demo" / "mod.pyc")
    with pytest.raises(RuntimeError, match="bytecode file"):
        install._install_target(spec_demo, "copy", dry_run=False, repo_root=fake_repo)
    assert sentinel.is_file()
    (fake_repo / "skills" / "demo" / "bad_link").unlink()
    (fake_repo / "skills" / "demo" / "mod.pyc").unlink()
    prefix_link = tmp_path / "repo_alias"
    prefix_link.symlink_to(fake_repo)
    # Resolved src vs symlinked repo_root prefix still catches escaping symlink under skills/.
    with pytest.raises(RuntimeError, match="escaping repo root"):
        install._assert_no_escaping_symlinks(fake_repo.resolve() / "skills" / "esc", prefix_link)


def test_v104_doctor_codex_hooks_native_universal_dup_and_inventory(tmp_path: Path) -> None:
    # 1. Codex plugins/cache/local/skills-ii WITHOUT hooks.json must NOT suppress inactive_chief_guard_hook.
    c1 = tmp_path / "c1"
    x1 = tmp_path / "x1"
    u1 = tmp_path / "u1"
    cache_plug = x1 / "plugins" / "cache" / "local" / "skills-ii"
    cache_plug.mkdir(parents=True)
    assert _run_install(["--providers", "codex", "--codex-skills-dir", str(x1 / "skills"), "--mode", "link"]).returncode == 0
    res_no_hooks = _run_install([
        "--providers", "codex",
        "--codex-skills-dir", str(x1 / "skills"),
        "--universal-skills-dir", str(u1),
        "--doctor", "--json",
    ])
    rep_no_hooks = json.loads(res_no_hooks.stdout)
    assert res_no_hooks.returncode == 0
    assert sorted(f["code"] for f in rep_no_hooks["findings"]) == ["duplicate_plugin_and_skills", "inactive_chief_guard_hook"], rep_no_hooks

    # config.toml enabled = true WITHOUT hooks.json must STILL warn inactive_chief_guard_hook (AND duplicate_plugin_and_skills).
    (x1 / "config.toml").write_text('[plugins."skills-ii@skills-ii"]\nenabled = true\n', encoding="utf-8")
    res_cfg_no_hooks = _run_install([
        "--providers", "codex",
        "--codex-skills-dir", str(x1 / "skills"),
        "--universal-skills-dir", str(u1),
        "--doctor", "--json",
    ])
    assert res_cfg_no_hooks.returncode == 0
    assert sorted(f["code"] for f in json.loads(res_cfg_no_hooks.stdout)["findings"]) == ["duplicate_plugin_and_skills", "inactive_chief_guard_hook"]
    (x1 / "config.toml").unlink()

    # Adding .codex-plugin/hooks.json + regular hook wrapper enables guard verification (drops inactive_chief_guard_hook).
    (cache_plug / ".codex-plugin").mkdir()
    (cache_plug / ".codex-plugin" / "hooks.json").write_text(
        (REPO_ROOT / ".codex-plugin" / "hooks.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    hook_file = cache_plug / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
    hook_file.parent.mkdir(parents=True, exist_ok=True)
    hook_file.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    hook_file.chmod(0o755)
    hook_file.with_name("chief_guard.py").write_text("# stub\n", encoding="utf-8")
    res_with_hooks = _run_install([
        "--providers", "codex",
        "--codex-skills-dir", str(x1 / "skills"),
        "--universal-skills-dir", str(u1),
        "--doctor", "--json",
    ])
    rep_with_hooks = json.loads(res_with_hooks.stdout)
    assert res_with_hooks.returncode == 0
    assert [f["code"] for f in rep_with_hooks["findings"]] == ["duplicate_plugin_and_skills"], rep_with_hooks
    assert rep_with_hooks["inventory"]["codex"] == "native-plugin+skills (6/6)", rep_with_hooks

    # 2. Native Claude plugin + universal ~/.agents/skills emits duplicate_skill_root error.
    (c1 / "plugins").mkdir(parents=True)
    (c1 / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {"skills-ii@skills-ii": [{"scope": "user", "installPath": "/opt/skills-ii", "version": "1.0.5"}]}}),
        encoding="utf-8",
    )
    assert _run_install(["--providers", "universal", "--universal-skills-dir", str(u1), "--mode", "link"]).returncode == 0
    res_dup = _run_install([
        "--providers", "claude,universal",
        "--claude-skills-dir", str(c1 / "skills"),
        "--universal-skills-dir", str(u1),
        "--doctor", "--json",
    ])
    assert res_dup.returncode == 1
    rep_dup = json.loads(res_dup.stdout)
    assert any(f["severity"] == "error" and f["code"] == "duplicate_skill_root" for f in rep_dup["findings"]), rep_dup
    assert "inventory" in rep_dup and rep_dup["inventory"]["claude"] == "native-plugin"

    # 3. Text --doctor prints [inventory] line.
    res_txt = _run_install([
        "--providers", "claude,universal",
        "--claude-skills-dir", str(c1 / "skills"),
        "--universal-skills-dir", str(u1),
        "--doctor",
    ])
    assert "[inventory]" in res_txt.stdout


def test_v105_claude_guard_parity_versioned_cache_and_symlinked_hook_file(tmp_path: Path) -> None:
    install = _load_module("install_v105_test", REPO_ROOT / "scripts" / "install.py")

    def _make_plugin(plugin_dir: Path, provider: str, *, symlink_hook: bool = False) -> Path:
        manifest_dir = plugin_dir / f".{provider}-plugin"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        (manifest_dir / "hooks.json").write_text(
            (REPO_ROOT / f".{provider}-plugin" / "hooks.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        hook_script = plugin_dir / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
        hook_script.parent.mkdir(parents=True, exist_ok=True)
        if symlink_hook:
            target = tmp_path / f"real_{provider}_hook.sh"
            target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            target.chmod(0o755)
            hook_script.symlink_to(target)
        else:
            hook_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            hook_script.chmod(0o755)
        hook_script.with_name("chief_guard.py").write_text("# stub\n", encoding="utf-8")
        return plugin_dir

    # 1. Hookless Claude plugin dir + bare skills emits BOTH duplicate_plugin_and_skills AND inactive_chief_guard_hook.
    c_home = tmp_path / "claude_home"
    hookless_dir = tmp_path / "hookless_claude"
    hookless_dir.mkdir()
    (c_home / "plugins").mkdir(parents=True)
    (c_home / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {"skills-ii@skills-ii": [{"installPath": str(hookless_dir)}]}}),
        encoding="utf-8",
    )
    assert _run_install(["--providers", "claude", "--claude-skills-dir", str(c_home / "skills"), "--mode", "link"]).returncode == 0
    res_hookless = _run_install(["--providers", "claude", "--claude-skills-dir", str(c_home / "skills"), "--doctor", "--json"])
    assert res_hookless.returncode == 0
    rep_hookless = json.loads(res_hookless.stdout)
    assert sorted(f["code"] for f in rep_hookless["findings"]) == ["duplicate_plugin_and_skills", "inactive_chief_guard_hook"], rep_hookless
    assert rep_hookless["inventory"]["claude"] == "native-plugin+skills (6/6)", rep_hookless

    # 2. Symlinked chief_guard_hook.sh inside Claude or Codex plugin dir fails _plugin_dir_has_guard.
    sym_claude = _make_plugin(tmp_path / "sym_claude_plug", "claude", symlink_hook=True)
    sym_codex = _make_plugin(tmp_path / "sym_codex_plug", "codex", symlink_hook=True)
    assert install._plugin_dir_has_guard(sym_claude, provider="claude") is False
    assert install._plugin_dir_has_guard(sym_codex, provider="codex") is False
    assert install._plugin_dir_has_guard(_make_plugin(tmp_path / "ok_claude_plug", "claude"), provider="claude") is True

    # 3. Versioned Codex cache plugins/cache/mp/skills-ii/1.0.5/ with valid hooks passes with 0 warnings.
    x_home = tmp_path / "codex_home"
    _make_plugin(x_home / "plugins" / "cache" / "mp" / "skills-ii" / "1.0.5", "codex")
    res_ver = _run_install(["--providers", "codex", "--codex-skills-dir", str(x_home / "skills"), "--doctor", "--json"])
    assert res_ver.returncode == 0
    rep_ver = json.loads(res_ver.stdout)
    assert rep_ver["error_count"] == 0 and rep_ver["warning_count"] == 0, rep_ver
    assert rep_ver["inventory"]["codex"] == "native-plugin", rep_ver

    # 4. Hookless native-plugin-only installs STILL emit inactive_chief_guard_hook (and are NOT masked by stale cache).
    c_only = tmp_path / "claude_only_hookless"
    stale_cache = _make_plugin(c_only / "plugins" / "cache" / "mp" / "skills-ii" / "0.9.0", "claude")
    assert stale_cache.is_dir()
    hookless_active = tmp_path / "claude_active_hookless"
    hookless_active.mkdir()
    (c_only / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {"skills-ii@mp": [{"installPath": str(hookless_active)}]}}),
        encoding="utf-8",
    )
    res_c_only = _run_install(["--providers", "claude", "--claude-skills-dir", str(c_only / "skills"), "--doctor", "--json"])
    assert res_c_only.returncode == 0
    assert [f["code"] for f in json.loads(res_c_only.stdout)["findings"]] == ["inactive_chief_guard_hook"]

    # Relative installPath '.' must NOT be accepted AND must NOT fall back to stale guarded cache.
    assert install._claude_enabled_install_paths(c_only / "plugins", {}) == [hookless_active]
    (c_only / "plugins" / "installed_plugins.json").write_text(
        json.dumps({"version": 2, "plugins": {"skills-ii@mp": [{"installPath": "."}]}}),
        encoding="utf-8",
    )
    assert install._claude_enabled_install_paths(c_only / "plugins", {}) == []
    res_rel_only = _run_install(["--providers", "claude", "--claude-skills-dir", str(c_only / "skills"), "--doctor", "--json"])
    assert res_rel_only.returncode == 0
    assert [f["code"] for f in json.loads(res_rel_only.stdout)["findings"]] == ["inactive_chief_guard_hook"]

    # Hookless Codex plugin-only install emits inactive_chief_guard_hook.
    x_only = tmp_path / "codex_only_hookless"
    (x_only / "plugins" / "cache" / "mp" / "skills-ii").mkdir(parents=True)
    res_x_only = _run_install(["--providers", "codex", "--codex-skills-dir", str(x_only / "skills"), "--doctor", "--json"])
    assert res_x_only.returncode == 0
    assert [f["code"] for f in json.loads(res_x_only.stdout)["findings"]] == ["inactive_chief_guard_hook"]

    # Symlinked cache dir skipped; missing chief_guard.py or non-+x hook fails _plugin_dir_has_guard.
    sym_cache_root = tmp_path / "sym_cache_root" / "cache"
    sym_cache_root.mkdir(parents=True)
    (sym_cache_root / "skills-ii").symlink_to(tmp_path / "ok_claude_plug")
    assert install._iter_plugin_cache_candidates(sym_cache_root) == []

    no_py = _make_plugin(tmp_path / "no_py_plug", "claude")
    (no_py / "skills" / "chief-of-staff" / "scripts" / "chief_guard.py").unlink()
    assert install._plugin_dir_has_guard(no_py, provider="claude") is False

    no_exec = _make_plugin(tmp_path / "no_exec_plug", "claude")
    (no_exec / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh").chmod(0o644)
    assert install._plugin_dir_has_guard(no_exec, provider="claude") is False


def test_wake_hooks_manual_matchers_sync_with_plugin_hooks(tmp_path: Path) -> None:
    install = _load_module("install_wake_hooks_doc_parity", REPO_ROOT / "scripts" / "install.py")
    wake_doc = (REPO_ROOT / "skills" / "chief-of-staff" / "references" / "wake-hooks.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```json\n(.*?)\n```", wake_doc, flags=re.DOTALL)
    assert len(blocks) == 3, f"Expected 3 JSON hook examples in wake-hooks.md, found {len(blocks)}"
    claude_doc, codex_doc, agy_doc = (json.loads(block) for block in blocks)

    claude_plugin = json.loads((REPO_ROOT / ".claude-plugin" / "hooks.json").read_text(encoding="utf-8"))
    codex_plugin = json.loads((REPO_ROOT / ".codex-plugin" / "hooks.json").read_text(encoding="utf-8"))
    agy_plugin = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))

    assert claude_doc["hooks"]["PreToolUse"][0]["matcher"] == claude_plugin["hooks"]["PreToolUse"][0]["matcher"]
    assert codex_doc["hooks"]["PreToolUse"][0]["matcher"] == codex_plugin["hooks"]["PreToolUse"][0]["matcher"]
    assert (
        agy_doc["chief-of-staff-guard"]["PreToolUse"][0]["matcher"]
        == agy_plugin["chief-of-staff-guard"]["PreToolUse"][0]["matcher"]
    )

    claude_settings = tmp_path / "claude_settings.json"
    codex_hooks = tmp_path / "codex_hooks.json"
    agy_hooks = tmp_path / "agy_hooks.json"
    claude_settings.write_text(json.dumps(claude_doc), encoding="utf-8")
    codex_hooks.write_text(json.dumps(codex_doc), encoding="utf-8")
    agy_hooks.write_text(json.dumps(agy_doc), encoding="utf-8")
    assert install._has_pre_tool_use_guard(claude_settings, provider="claude") is True
    assert install._has_pre_tool_use_guard(codex_hooks, provider="codex") is True
    assert install._has_pre_tool_use_guard(agy_hooks, provider="antigravity") is True


def test_dispatch_workers_docs_match_safe_exec_contract() -> None:
    safe_exec = _load_module("safe_exec_doc_parity", REPO_ROOT / "skills" / "dispatch-workers" / "scripts" / "safe_exec.py")
    dw_skill = (REPO_ROOT / "skills" / "dispatch-workers" / "SKILL.md").read_text(encoding="utf-8")
    agy_doc = (REPO_ROOT / "skills" / "dispatch-workers" / "references" / "providers" / "agy.md").read_text(encoding="utf-8")
    claude_doc = (REPO_ROOT / "skills" / "dispatch-workers" / "references" / "providers" / "claude.md").read_text(encoding="utf-8")
    codex_doc = (REPO_ROOT / "skills" / "dispatch-workers" / "references" / "providers" / "codex.md").read_text(encoding="utf-8")
    ac_agy_doc = (REPO_ROOT / "skills" / "agent-communication" / "references" / "antigravity.md").read_text(encoding="utf-8")

    assert "8 metered" not in dw_skill
    assert "SCRUB_ENV_VARS" in dw_skill
    ssh_argv = safe_exec._build_remote_ssh_argv("dev@example.com", "/srv/app", ["claude"], needs_hooks_guard=False, settings_path=None)
    for flag in ("ForwardAgent=no", "ClearAllForwardings=yes"):
        assert flag in ssh_argv
        assert flag in dw_skill and flag in codex_doc

    guard_section = agy_doc.split("### Mandatory pre-launch guard check", 1)[1].split("\n\n```", 1)[0]
    assert "--role worker" in guard_section and "--role resume" in guard_section

    agy_vars = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "AGY_ADC_AUTH", "GOOGLE_APPLICATION_CREDENTIALS", "SKILLS_II_ROLE")
    claude_vars = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_API_KEY", "SKILLS_II_ROLE")
    assert set(agy_vars) <= set(safe_exec.SCRUB_ENV_VARS)
    assert set(claude_vars) <= set(safe_exec.SCRUB_ENV_VARS)
    for var in agy_vars:
        assert var in ac_agy_doc
    agy_unsets = [line for line in agy_doc.splitlines() if line.strip().startswith("unset ")]
    claude_unsets = [line for line in claude_doc.splitlines() if line.strip().startswith("unset ")]
    assert len(agy_unsets) == 5 and all(all(v in ln.split() for v in agy_vars) for ln in agy_unsets)
    assert len(claude_unsets) == 6 and all(all(v in ln.split() for v in claude_vars) for ln in claude_unsets)
