"""Cross-script security parity contract tests (env scrubbing and git safety)."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

CANONICAL_RUNTIME_AND_GIT_SCRUB_VARS: frozenset[str] = frozenset({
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
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_EXTERNAL_DIFF",
    "GIT_EXEC_PATH",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_REPLACE_REF_BASE",
    "GIT_GRAFT_FILE",
})


def _load_module(name: str, path: Path) -> Any:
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

    safe_exec_vars = set(safe_exec.SCRUB_ENV_VARS) | set(safe_exec._GIT_SCRUB_ENV_VARS)
    briefing_vars = set(briefing._SCRUBBED_PROBE_ENV_VARS)
    gate_vars = set(gate._GIT_SCRUB_ENV_VARS)

    assert CANONICAL_RUNTIME_AND_GIT_SCRUB_VARS <= safe_exec_vars, (
        f"safe_exec missing: {sorted(CANONICAL_RUNTIME_AND_GIT_SCRUB_VARS - safe_exec_vars)}"
    )
    assert CANONICAL_RUNTIME_AND_GIT_SCRUB_VARS <= briefing_vars, (
        f"briefing_board missing: {sorted(CANONICAL_RUNTIME_AND_GIT_SCRUB_VARS - briefing_vars)}"
    )
    assert CANONICAL_RUNTIME_AND_GIT_SCRUB_VARS <= gate_vars, (
        f"gate_check missing: {sorted(CANONICAL_RUNTIME_AND_GIT_SCRUB_VARS - gate_vars)}"
    )


def test_gate_check_run_git_scrubs_injection_vars_and_disables_replace_objects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = _load_module("parity_gate_check_run", REPO_ROOT / "skills/orchestrate-agents/scripts/gate_check.py")
    # Avoid setting DYLD_INSERT_LIBRARIES in a live Python child process on macOS; inspect captured env instead.
    captured: dict[str, Any] = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = list(argv)
        captured["env"] = dict(kwargs["env"])
        return subprocess.CompletedProcess(list(argv), 0, stdout=b"", stderr=b"")

    poison_keys = ("LD_PRELOAD", "BASH_ENV", "GIT_SSH_COMMAND", "GIT_DIR", "PYTHONPATH", "NODE_OPTIONS", "DYLD_INSERT_LIBRARIES")
    for key in poison_keys:
        monkeypatch.setenv(key, "poison")
    monkeypatch.setattr(gate.subprocess, "run", fake_run)

    gate._run_git(tmp_path, ["status"])
    env = captured["env"]
    for key in poison_keys:
        assert key not in env, f"gate_check._run_git failed to scrub {key}"
    assert env.get("GIT_NO_REPLACE_OBJECTS") == "1"
    assert "core.fsmonitor=false" in captured["argv"]
    assert "core.hooksPath=/dev/null" in captured["argv"]
