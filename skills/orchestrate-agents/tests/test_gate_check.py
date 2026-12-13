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
    ]
    for bad in bad_payloads:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(bad)))
        assert gate.main(["convergence"]) == 2
        capsys.readouterr()
