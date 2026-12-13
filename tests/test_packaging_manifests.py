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
GUARD_PY = REPO_ROOT / "skills" / "chief-of-staff" / "scripts" / "chief_guard.py"
GUARD_HOOK_SH = REPO_ROOT / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
EXPECTED_SKILLS = [
    "agent-communication",
    "agent-session-investigation",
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
    for name in EXPECTED_SKILLS:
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

    # All 3 hook configs invoke the fast-path wrapper with timeout=10 and no CWD fallback.
    agy_entry = root_hooks["chief-of-staff-guard"]["PreToolUse"][0]
    claude_entry = claude_hooks["hooks"]["PreToolUse"][0]
    codex_entry = codex_hooks["hooks"]["PreToolUse"][0]
    for label, entry in (("hooks.json", agy_entry), (".claude-plugin/hooks.json", claude_entry), (".codex-plugin/hooks.json", codex_entry)):
        hook_cmd = entry["hooks"][0]
        assert "skills/chief-of-staff/scripts/chief_guard_hook.sh" in hook_cmd["command"], label
        assert hook_cmd.get("timeout") == 10, f"{label} missing timeout=10"

    assert ":-.}" not in codex_entry["hooks"][0]["command"], "Codex hook must never fall back to '.'"
    assert not (REPO_ROOT / "hooks" / "hooks.json").exists(), "Top-level hooks/hooks.json breaks strict agy validation"

    # Antigravity matcher regex covers every Antigravity-relevant tool guarded by chief_guard.py.
    guard = _load_module("packaging_chief_guard_check", GUARD_PY)
    agy_tools = (guard._WRITE_TOOLS | guard._SHELL_TOOLS | guard._DENIED_TOOLS) - NON_AGY_GUARDED_TOOLS
    assert agy_tools, "Expected non-empty set of Antigravity guarded tools"
    matcher_re = re.compile(f"^(?:{agy_entry['matcher']})$")
    missing_from_matcher = sorted(tool for tool in agy_tools if not matcher_re.match(tool))
    assert not missing_from_matcher, f"Antigravity hooks.json matcher missing tools: {missing_from_matcher}"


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

        # 4. Chief fail-closed in Codex when plugin root env vars are unset (decoy in CWD must NOT be used).
        res = _run_shell_hook(codex_cmd, stdin_text=claude_edit_payload, cwd=outside_cwd, env=chief_env)
        assert res.returncode == 2 and res.stderr.strip() != ""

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
