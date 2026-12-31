from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "gate_check.py"


def _load_gate():
    spec = importlib.util.spec_from_file_location("orchestrate_agents_gate_check_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")
    return repo


def test_config_blob_resolution_ignores_pr_head_tampering_and_checks_protected_paths(tmp_path: Path) -> None:
    gate = _load_gate()
    repo = _init_repo(tmp_path)

    # Commit trusted orchestration.json on main
    (repo / ".agents").mkdir()
    trusted_cfg = {
        "schemaVersion": 1,
        "tracker": {"kind": "track-work", "readyCommand": ["echo", "trusted"]},
        "runtime": {"commandPrefix": []},
    }
    (repo / ".agents" / "orchestration.json").write_text(json.dumps(trusted_cfg), encoding="utf-8")
    _git(repo, "add", ".agents/orchestration.json")
    _git(repo, "commit", "-m", "add trusted config")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Branch pr-clean: edits only regular source file
    _git(repo, "checkout", "-b", "pr-clean")
    (repo / "app.py").write_text("print('ok')\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "clean change")
    clean_sha = _git(repo, "rev-parse", "HEAD")

    res_clean = gate.check_config(
        repo,
        base_ref="main",
        pr_base="main",
        pr_head="pr-clean",
        expected_head_sha=clean_sha,
    )
    assert res_clean["source"] == "git-blob"
    assert res_clean["gitMode"] == "100644"
    assert res_clean["baseCommit"] == base_sha
    assert res_clean["config"]["tracker"]["readyCommand"] == ["echo", "trusted"]
    assert res_clean["headShaMatches"] is True
    assert res_clean["ownerReservedTouched"] is False
    assert res_clean["touchedProtectedPaths"] == []
    assert res_clean["autoMergeAllowed"] is True

    # SHA mismatch blocks autoMergeAllowed
    wrong_sha = "0" * 40
    res_mismatch = gate.check_config(
        repo,
        base_ref="main",
        pr_base="main",
        pr_head="pr-clean",
        expected_head_sha=wrong_sha,
    )
    assert res_mismatch["headShaMatches"] is False
    assert res_mismatch["autoMergeAllowed"] is False

    # Branch pr-tamper: modifies .agents/orchestration.json AND nested protected paths
    _git(repo, "checkout", "main")
    _git(repo, "checkout", "-b", "pr-tamper")
    tampered_cfg = {"tracker": {"kind": "evil", "readyCommand": ["evil", "cmd"]}}
    (repo / ".agents" / "orchestration.json").write_text(json.dumps(tampered_cfg), encoding="utf-8")
    (repo / ".github" / "workflows" / "sub").mkdir(parents=True)
    (repo / ".github" / "workflows" / "sub" / "ci.yml").write_text("name: ci\n", encoding="utf-8")
    (repo / ".claude-plugin" / "nested").mkdir(parents=True)
    (repo / ".claude-plugin" / "nested" / "extra.json").write_text("{}\n", encoding="utf-8")
    (repo / "skills" / "chief-of-staff" / "scripts").mkdir(parents=True)
    (repo / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (repo / "plugin.json").write_text("{}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "tamper protected files")
    tamper_sha = _git(repo, "rev-parse", "HEAD")

    # Config STILL reads trusted main blob (never PR-head tampered config!)
    res_tamper = gate.check_config(
        repo,
        base_ref="main",
        pr_base="main",
        pr_head="pr-tamper",
        expected_head_sha=tamper_sha,
    )
    assert res_tamper["config"]["tracker"]["readyCommand"] == ["echo", "trusted"]
    assert res_tamper["ownerReservedTouched"] is True
    assert res_tamper["autoMergeAllowed"] is False
    assert ".agents/orchestration.json" in res_tamper["touchedProtectedPaths"]
    assert ".github/workflows/sub/ci.yml" in res_tamper["touchedProtectedPaths"]
    assert ".claude-plugin/nested/extra.json" in res_tamper["touchedProtectedPaths"]
    assert "skills/chief-of-staff/scripts/chief_guard_hook.sh" in res_tamper["touchedProtectedPaths"]
    assert "plugin.json" in res_tamper["touchedProtectedPaths"]

    # C4: git mv of a protected file (.agents/hooks.json -> docs/moved-hooks.json) MUST still be caught via --no-renames!
    _git(repo, "checkout", "main")
    (repo / ".agents" / "hooks.json").write_text('{"PreToolUse": []}\n', encoding="utf-8")
    _git(repo, "add", ".agents/hooks.json")
    _git(repo, "commit", "-m", "add hooks")
    _git(repo, "checkout", "-b", "pr-rename-hooks")
    (repo / "docs").mkdir()
    _git(repo, "mv", ".agents/hooks.json", "docs/moved-hooks.json")
    _git(repo, "commit", "-m", "rename hooks away")
    rename_sha = _git(repo, "rev-parse", "HEAD")

    res_rename = gate.check_config(
        repo,
        base_ref="main",
        pr_base="main",
        pr_head="pr-rename-hooks",
        expected_head_sha=rename_sha,
    )
    assert res_rename["ownerReservedTouched"] is True
    assert res_rename["autoMergeAllowed"] is False
    assert ".agents/hooks.json" in res_rename["touchedProtectedPaths"]

    # C4: case-shadowed protected paths (macOS/Windows) MUST be flagged by is_protected_path()
    for shadowed in (
        ".AGENTS/HOOKS.JSON",
        ".GitHub/Workflows/ci.yml",
        "Plugin.JSON",
        "HOOKS.JSON",
        "SKILLS/chief-of-staff/scripts/CHIEF_GUARD.py",
        ".Claude-Plugin/plugin.json",
    ):
        assert gate.is_protected_path(shadowed) is True, f"Expected case-shadowed path protected: {shadowed}"


def test_config_rejects_committed_120000_symlink_and_uncommitted_commands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = _load_gate()

    # 1. Committed git symlink (mode 120000) MUST be rejected with exit 2
    sym_repo = _init_repo(tmp_path, "sym_repo")
    (sym_repo / "target.json").write_text('{"tracker":{"kind":"github"}}\n', encoding="utf-8")
    (sym_repo / ".agents").mkdir()
    (sym_repo / ".agents" / "orchestration.json").symlink_to("../target.json")
    _git(sym_repo, "add", "target.json", ".agents/orchestration.json")
    _git(sym_repo, "commit", "-m", "commit symlink config")

    rc = gate.main(["config", "--repo-root", str(sym_repo), "--base-ref", "HEAD"])
    assert rc == 2
    err = json.loads(capsys.readouterr().err)["error"]
    assert "120000" in err or "symlink" in err

    # 2. Uncommitted declarative-only fallback succeeds when absent from git
    decl_repo = _init_repo(tmp_path, "decl_repo")
    (decl_repo / ".agents").mkdir()
    (decl_repo / ".agents" / "orchestration.json").write_text(
        json.dumps(
            {
                "mode": "auto",
                "runtime": {"commandPrefix": []},
                "tracker": {"kind": "track-work", "readyCommand": None, "claimCommand": None, "closeCommand": None},
                "review": {"policyCommand": None, "maxTotalRounds": 5},
                "merge": {"publishCommand": None},
            }
        ),
        encoding="utf-8",
    )
    res_decl = gate.check_config(decl_repo, base_ref="HEAD")
    assert res_decl["source"] == "uncommitted-declarative"
    assert res_decl["config"]["tracker"]["kind"] == "track-work"

    # 3. Uncommitted executable *Command array MUST be rejected with exit 2
    (decl_repo / ".agents" / "orchestration.json").write_text(
        json.dumps({"tracker": {"kind": "track-work", "readyCommand": ["bash", "-c", "id"]}}),
        encoding="utf-8",
    )
    assert gate.main(["config", "--repo-root", str(decl_repo), "--base-ref", "HEAD"]) == 2
    capsys.readouterr()

    # 4. Uncommitted non-empty commandPrefix MUST be rejected with exit 2
    (decl_repo / ".agents" / "orchestration.json").write_text(
        json.dumps({"runtime": {"commandPrefix": ["env"]}}),
        encoding="utf-8",
    )
    assert gate.main(["config", "--repo-root", str(decl_repo), "--base-ref", "HEAD"]) == 2
    capsys.readouterr()

    # 5. Uncommitted symlink MUST be rejected with exit 2
    (decl_repo / ".agents" / "orchestration.json").unlink()
    (decl_repo / "other.json").write_text("{}\n", encoding="utf-8")
    (decl_repo / ".agents" / "orchestration.json").symlink_to(decl_repo / "other.json")
    assert gate.main(["config", "--repo-root", str(decl_repo), "--base-ref", "HEAD"]) == 2
    capsys.readouterr()


def test_config_fails_closed_on_git_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    gate = _load_gate()
    repo = _init_repo(tmp_path)

    # Non-existent PR ref -> exit 2 (never autoMergeAllowed: true)
    rc = gate.main([
        "config",
        "--repo-root", str(repo),
        "--base-ref", "main",
        "--pr-base", "main",
        "--pr-head", "refs/heads/does-not-exist",
    ])
    assert rc == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert "error" in json.loads(out.err)

    # Non-git directory -> exit 2
    not_git = tmp_path / "not_a_repo"
    not_git.mkdir()
    assert gate.main(["config", "--repo-root", str(not_git), "--base-ref", "HEAD"]) == 2
    capsys.readouterr()


def test_convergence_round1_roundk_and_invalid_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gate = _load_gate()

    # Round 1 approve (all zero)
    r = gate.evaluate_convergence(
        {"rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]}
    )
    assert r["decision"] == "approve"
    assert r["reasons"] == []

    # Round 1 with blocking findings continues when k < maxTotalRounds and 0 regressions/out-of-scope
    r = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [{"round": 1, "blockingCount": 3, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 2}],
        }
    )
    assert r["decision"] == "continue"
    assert r["reasons"] == []

    # Round 1 with maxTotalRounds == 1 stops and escalates
    r = gate.evaluate_convergence(
        {
            "maxTotalRounds": 1,
            "rounds": [{"round": 1, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}],
        }
    )
    assert r["decision"] == "stop_and_escalate"
    assert r["reasons"] == ["max_total_rounds_reached"]

    # Round 1 with regression or out-of-scope blocking stops
    r = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [{"round": 1, "blockingCount": 1, "regressedCount": 1, "newOutOfScopeBlockingCount": 1, "failingTestsCount": 0}],
        }
    )
    assert r["decision"] == "stop_and_escalate"
    assert set(r["reasons"]) == {"regression_detected", "out_of_scope_blocking"}

    # Round 2 strictly decreasing blocking and non-increasing failing tests -> continue
    r = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 4, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 2},
                {"round": 2, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 2},
            ],
        }
    )
    assert r["decision"] == "continue"
    assert r["reasons"] == []

    # Round 2 non-decreasing blocking + increased test failures -> stop_and_escalate
    r = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 1},
                {"round": 2, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 3},
            ],
        }
    )
    assert r["decision"] == "stop_and_escalate"
    assert set(r["reasons"]) == {"non_decreasing_blocking", "test_failures_increased"}

    # Round 3 reaches maxTotalRounds=3 with blocking still > 0 -> stop_and_escalate
    r = gate.evaluate_convergence(
        {
            "maxTotalRounds": 3,
            "rounds": [
                {"round": 1, "blockingCount": 3, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 3, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r["decision"] == "stop_and_escalate"
    assert r["reasons"] == ["max_total_rounds_reached"]

    # Round 3 approves at maxTotalRounds=3 when all counts hit 0
    r = gate.evaluate_convergence(
        {
            "maxTotalRounds": 3,
            "rounds": [
                {"round": 1, "blockingCount": 3, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 3, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r["decision"] == "approve"

    # M2: k > maxTotalRounds MUST stop_and_escalate even when all counts are 0 (NEVER approve)
    r_over = gate.evaluate_convergence(
        {
            "maxTotalRounds": 2,
            "rounds": [
                {"round": 1, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 3, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r_over["decision"] == "stop_and_escalate"
    assert r_over["reasons"] == ["max_total_rounds_reached"]

    # M2: test-fix progress with blockingCount == 0 -> 0 and strictly decreasing failingTestsCount continues
    r_test_fix = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 3},
                {"round": 2, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 1},
            ],
        }
    )
    assert r_test_fix["decision"] == "continue"
    assert r_test_fix["reasons"] == []

    # Stalled test-fix round (0 blocking, flat failing tests) still stops and escalates
    r_test_flat = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 2},
                {"round": 2, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 2},
            ],
        }
    )
    assert r_test_flat["decision"] == "stop_and_escalate"
    assert r_test_flat["reasons"] == ["non_decreasing_blocking"]

    # CLI via stdin and via --input
    payload_text = json.dumps(
        {
            "maxTotalRounds": 5,
            "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}],
        }
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(payload_text))
    assert gate.main(["convergence"]) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "approve"

    inp = tmp_path / "conv.json"
    inp.write_text(payload_text, encoding="utf-8")
    assert gate.main(["convergence", "--input", str(inp)]) == 0
    assert json.loads(capsys.readouterr().out)["decision"] == "approve"

    # Invalid inputs MUST exit 2
    bad_payloads = [
        {"rounds": []},
        {"rounds": [{"round": 2, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {
            "rounds": [
                {"round": 1, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 3, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ]
        },
        {"rounds": [{"round": 1, "blockingCount": -1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"maxTotalRounds": 0, "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"maxTotalRounds": True, "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"maxRepairRounds": 0, "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"maxRepairRounds": "3", "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"maxRepairRounds": True, "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
    ]
    for bad in bad_payloads:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(bad)))
        assert gate.main(["convergence"]) == 2
        capsys.readouterr()

    # Legacy maxRepairRounds fallback (alone and maxTotalRounds precedence when both are present)
    r_legacy = gate.evaluate_convergence(
        {
            "maxRepairRounds": 3,
            "rounds": [
                {"round": 1, "blockingCount": 3, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 3, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r_legacy["decision"] == "stop_and_escalate"
    assert r_legacy["maxTotalRounds"] == 3
    assert r_legacy["reasons"] == ["max_total_rounds_reached"]

    # When both maxTotalRounds and legacy maxRepairRounds are present (as emitted by setup_init.py),
    # maxTotalRounds takes precedence.
    r_both = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "maxRepairRounds": 3,
            "rounds": [
                {"round": 1, "blockingCount": 3, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 2, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 3, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r_both["decision"] == "continue"
    assert r_both["maxTotalRounds"] == 5
    assert r_both["reasons"] == []

    # Invalid string/null maxTotalRounds and invalid maxRepairRounds alongside valid maxTotalRounds fail closed.
    for invalid in (
        {"maxTotalRounds": "5", "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"maxTotalRounds": None, "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"maxTotalRounds": 5, "maxRepairRounds": "bad", "rounds": [{"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
        {"rounds": [{"round": 1, "blockingCount": True, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]},
    ):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(invalid)))
        assert gate.main(["convergence"]) == 2
        capsys.readouterr()

    # Prior-round regression / out-of-scope violation must NOT be masked by a clean later round.
    r_masked = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 2, "regressedCount": 1, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r_masked["decision"] == "stop_and_escalate"
    assert "regression_detected" in r_masked["reasons"]

    # Default maxTotalRounds is 5 when both keys are omitted.
    r_default = gate.evaluate_convergence(
        {"rounds": [{"round": 1, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0}]}
    )
    assert r_default["maxTotalRounds"] == 5

    # Symlink/gitlink directory entries & newly protected paths are caught by is_protected_path().
    for p in (
        ".github",
        ".github/workflows",
        ".claude-plugin",
        ".codex-plugin",
        ".agents",
        ".claude/settings.json",
        ".codex/hooks.json",
        ".mcp.json",
        ".gitattributes",
        ".gitmodules",
        "skills/dispatch-workers/scripts/safe_exec.py",
        "skills/orchestrate-agents/scripts/gate_check.py",
        "scripts/install.py",
        "skills/chief-of-staff/scripts/setup_init.py",
        "skills/chief-of-staff/scripts/briefing_board.py",
        ".agents/skills/chief-of-staff/scripts/setup_init.py",
        ".agents/skills/dispatch-workers/scripts/safe_exec.py",
        "skills/chief-of-staff/assets/briefing-template.html",
        ".agents/skills/chief-of-staff/assets/briefing-template.html",
        ".agents/skills/track-work/scripts/queue.mjs",
        "skills/agent-session-investigation/scripts/inspect_jsonl.py",
        "scripts/sync_manifests.py",
    ):
        assert gate.is_protected_path(p) is True, f"Expected protected path: {p}"
    assert gate.is_protected_path("src/app.py") is False
    assert gate.is_protected_path("") is False
    assert gate.is_protected_path(".") is False

    # Clean-round -> dirty-round transition must escalate as regression_detected.
    r_clean_to_dirty = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r_clean_to_dirty["decision"] == "stop_and_escalate"
    assert "regression_detected" in r_clean_to_dirty["reasons"]

    # Clean -> dirty -> clean stays escalated, and clean -> failingTestsCount > 0 escalates.
    r_c_d_c = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 1, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 3, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
            ],
        }
    )
    assert r_c_d_c["decision"] == "stop_and_escalate"
    assert "regression_detected" in r_c_d_c["reasons"]

    r_c_fail = gate.evaluate_convergence(
        {
            "maxTotalRounds": 5,
            "rounds": [
                {"round": 1, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 0},
                {"round": 2, "blockingCount": 0, "regressedCount": 0, "newOutOfScopeBlockingCount": 0, "failingTestsCount": 1},
            ],
        }
    )
    assert r_c_fail["decision"] == "stop_and_escalate"
    assert "regression_detected" in r_c_fail["reasons"]

    with pytest.raises(gate.GateCheckError, match="tilde"):
        gate._validate_repo_root(Path("~nobody/repo"))
    with pytest.raises(gate.GateCheckError, match="NUL"):
        gate._validate_command_fields({"tracker": {"readyCommand": ["echo", "a\x00b"]}})


def test_gate_check_rejects_subdirectory_repo_root(tmp_path: Path) -> None:
    gate = _load_gate()
    repo = tmp_path / "repo"
    repo.mkdir()
    sub = repo / "sub"
    sub.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (sub / "a.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    with pytest.raises(gate.GateCheckError, match="top-level|repository root"):
        gate.check_config(sub, base_ref="main")


def test_v104_gate_check_protected_paths_and_declarative_fallback(tmp_path: Path) -> None:
    gate = _load_gate()
    for protected in (
        ".gemini/settings.json",
        "skills/track-work/scripts/queue.mjs",
        ".github/actions/build/action.yml",
        ".github/CODEOWNERS",
        "src/.gitattributes",
        "skills/agent-communication/scripts/run_behavioral_evals.py",
        ".agents/skills/agent-communication/scripts/run_behavioral_evals.py",
        "skills/agent-communication/scripts/run_paired_evals.py",
        ".agents/skills/agent-communication/scripts/run_paired_evals.py",
    ):
        assert gate.is_protected_path(protected), f"Expected protected: {protected!r}"

    # Uncommitted declarative fallback rejects weakened merge/review policy keys (including non-bool falsy values).
    repo = tmp_path / "dec_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / ".agents").mkdir()
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    # _run_git scrubs poisoned GIT_DIR / GIT_CONFIG_COUNT from process environment.
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GIT_DIR", "/nonexistent/gitdir")
        mp.setenv("GIT_CONFIG_COUNT", "1")
        mp.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
        mp.setenv("GIT_CONFIG_VALUE_0", "echo pwned")
        assert gate._run_git(repo, ["rev-parse", "--is-inside-work-tree"]).returncode == 0

    # Positive control: valid declarative config succeeds.
    (repo / ".agents" / "orchestration.json").write_text(
        json.dumps({"review": {"makerChecker": True}, "merge": {"matchHeadCommit": True}}),
        encoding="utf-8",
    )
    ok_res = gate.check_config(repo, base_ref="main")
    assert ok_res["source"] == "uncommitted-declarative"

    for bad_cfg, expected_msg in (
        ({"review": {"makerChecker": False}}, "makerChecker"),
        ({"review": {"makerChecker": 0}}, "makerChecker"),
        ({"review": {"makerChecker": "false"}}, "makerChecker"),
        ({"review": {"makerChecker": None}}, "makerChecker"),
        ({"review": "bad"}, "review"),
        ({"merge": {"matchHeadCommit": False}}, "matchHeadCommit"),
        ({"merge": {"matchHeadCommit": 0}}, "matchHeadCommit"),
        ({"merge": {"autoMergeEnvFlag": "HOME"}}, "autoMergeEnvFlag"),
        ({"merge": "bad"}, "merge"),
    ):
        (repo / ".agents" / "orchestration.json").write_text(json.dumps(bad_cfg), encoding="utf-8")
        with pytest.raises(gate.GateCheckError, match=expected_msg):
            gate.check_config(repo, base_ref="main")
