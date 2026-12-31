"""Cross-script security parity contract tests (env scrubbing and git safety)."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

CANONICAL_RUNTIME_SCRUB_VARS: frozenset[str] = frozenset({
    "NODE_OPTIONS",
    "NODE_PATH",
    "PYTHONSTARTUP",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONUSERBASE",
    "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES",
    "BASH_ENV",
    "ENV",
    "GIT_SSH_COMMAND",
    "GIT_SSH",
    "GIT_ASKPASS",
    "GIT_PROXY_COMMAND",
    "GIT_TEMPLATE_DIR",
    "GIT_PAGER",
    "GIT_EDITOR",
    "GIT_SEQUENCE_EDITOR",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "GIT_EXTERNAL_DIFF",
    "GIT_EXEC_PATH",
    "GIT_REPLACE_REF_BASE",
    "GIT_GRAFT_FILE",
})
CANONICAL_GIT_SCRUB_VARS: frozenset[str] = frozenset({
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
})
ALL_CANONICAL_SCRUB_VARS: frozenset[str] = CANONICAL_RUNTIME_SCRUB_VARS | CANONICAL_GIT_SCRUB_VARS


def _load_module(name: str, path: Path) -> Any:
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_env_scrubbing_parity_across_scripts() -> None:
    safe_exec = _load_module("parity_safe_exec", REPO_ROOT / "skills/dispatch-workers/scripts/safe_exec.py")
    briefing = _load_module("parity_briefing_board", REPO_ROOT / "skills/chief-of-staff/scripts/briefing_board.py")
    gate = _load_module("parity_gate_check", REPO_ROOT / "skills/orchestrate-agents/scripts/gate_check.py")

    # Assert runtime and git sets independently so safe_exec cannot silently drop one from SCRUB_ENV_VARS.
    assert CANONICAL_RUNTIME_SCRUB_VARS <= set(safe_exec.SCRUB_ENV_VARS), (
        f"safe_exec.SCRUB_ENV_VARS missing: {sorted(CANONICAL_RUNTIME_SCRUB_VARS - set(safe_exec.SCRUB_ENV_VARS))}"
    )
    assert CANONICAL_GIT_SCRUB_VARS <= set(safe_exec._GIT_SCRUB_ENV_VARS), (
        f"safe_exec._GIT_SCRUB_ENV_VARS missing: {sorted(CANONICAL_GIT_SCRUB_VARS - set(safe_exec._GIT_SCRUB_ENV_VARS))}"
    )
    assert ALL_CANONICAL_SCRUB_VARS <= set(briefing._SCRUBBED_PROBE_ENV_VARS), (
        f"briefing_board missing: {sorted(ALL_CANONICAL_SCRUB_VARS - set(briefing._SCRUBBED_PROBE_ENV_VARS))}"
    )
    assert ALL_CANONICAL_SCRUB_VARS <= set(gate._GIT_SCRUB_ENV_VARS), (
        f"gate_check missing: {sorted(ALL_CANONICAL_SCRUB_VARS - set(gate._GIT_SCRUB_ENV_VARS))}"
    )


def test_dynamic_env_scrubbing_across_all_three_scripts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    safe_exec = _load_module("parity_safe_exec", REPO_ROOT / "skills/dispatch-workers/scripts/safe_exec.py")
    briefing = _load_module("parity_briefing_board", REPO_ROOT / "skills/chief-of-staff/scripts/briefing_board.py")
    gate = _load_module("parity_gate_check", REPO_ROOT / "skills/orchestrate-agents/scripts/gate_check.py")

    # Never spawn a live Python child with DYLD_INSERT_LIBRARIES on macOS; capture env via mocked subprocess.run.
    kv_poison_keys = ("GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")
    for key in (*ALL_CANONICAL_SCRUB_VARS, *kv_poison_keys):
        monkeypatch.setenv(key, "poison")

    # 1. gate_check._run_git strips all 32 vars + GIT_CONFIG_KEY/VALUE_n, sets GIT_NO_REPLACE_OBJECTS=1, disables fsmonitor/hooks.
    gate_captured: dict[str, Any] = {}

    def fake_gate_run(argv, **kwargs):
        gate_captured["argv"] = list(argv)
        gate_captured["env"] = dict(kwargs["env"])
        return subprocess.CompletedProcess(list(argv), 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(gate.subprocess, "run", fake_gate_run)
    gate._run_git(tmp_path, ["status"])
    for key in (*ALL_CANONICAL_SCRUB_VARS, *kv_poison_keys):
        assert key not in gate_captured["env"], f"gate_check._run_git leaked {key}"
    assert gate_captured["env"].get("GIT_NO_REPLACE_OBJECTS") == "1"
    assert "core.fsmonitor=false" in gate_captured["argv"]
    assert "core.hooksPath=/dev/null" in gate_captured["argv"]

    # 2. safe_exec._scrubbed_env() strips all 24 runtime/git-injection vars + GIT_CONFIG_KEY/VALUE_n; _run_git_safe strips all 32+.
    se_env = safe_exec._scrubbed_env()
    for key in (*CANONICAL_RUNTIME_SCRUB_VARS, *kv_poison_keys):
        assert key not in se_env, f"safe_exec._scrubbed_env leaked {key}"

    se_captured: dict[str, Any] = {}

    def fake_se_run(argv, **kwargs):
        se_captured["env"] = dict(kwargs["env"])
        return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

    monkeypatch.setattr(safe_exec.subprocess, "run", fake_se_run)
    safe_exec._run_git_safe(["git", "status"])
    for key in (*ALL_CANONICAL_SCRUB_VARS, *kv_poison_keys):
        assert key not in se_captured["env"], f"safe_exec._run_git_safe leaked {key}"
    assert se_captured["env"].get("GIT_NO_REPLACE_OBJECTS") == "1"

    # 3. briefing_board._run_readonly_cmd strips all 32 vars + GIT_CONFIG_KEY/VALUE_n + disables replace objects.
    bb_captured: dict[str, Any] = {}

    def fake_bb_run(argv, **kwargs):
        bb_captured["env"] = dict(kwargs["env"])
        return subprocess.CompletedProcess(list(argv), 0, stdout="", stderr="")

    monkeypatch.setattr(briefing.subprocess, "run", fake_bb_run)
    briefing._run_readonly_cmd(["git", "status"], timeout=5.0, cwd=tmp_path)
    for key in (*ALL_CANONICAL_SCRUB_VARS, *kv_poison_keys):
        assert key not in bb_captured["env"], f"briefing_board._run_readonly_cmd leaked {key}"
    assert bb_captured["env"].get("GIT_NO_REPLACE_OBJECTS") == "1"
