"""Contract runner for skills/agent-session-investigation/evals/cases.json."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

SKILL_ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = SKILL_ROOT / "evals" / "cases.json"
SCRIPT_PATH = SKILL_ROOT / "scripts" / "inspect_jsonl.py"


def _load_inspector() -> Any:
    existing = sys.modules.get("asi_eval_inspector")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("asi_eval_inspector", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["asi_eval_inspector"] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_cases() -> list[dict[str, Any]]:
    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["skill"] == "agent-session-investigation"
    return list(data["cases"])


def _materialize_text(text: str, secret: str) -> str:
    return text.replace("{PAD_120}", "x" * 120).replace("{SYNTHETIC_API_KEY}", secret)


def _materialize_lines(lines: list[str], secret: str) -> str:
    return "\n".join(_materialize_text(line, secret) for line in lines) + "\n"


def _dotted(obj: dict[str, Any], path: str) -> Any:
    cur: Any = obj
    for part in path.split("."):
        cur = cur[part]
    return cur


@pytest.mark.parametrize("case", _load_cases(), ids=lambda c: c["id"])
def test_agent_session_investigation_eval_case(case: dict[str, Any], tmp_path: Path) -> None:
    inspector = _load_inspector()
    # Construct synthetic API key at runtime so static hygiene scanners stay clean.
    synthetic_secret = "sk-" + "proj-" + ("a1B2" * 7)
    target = tmp_path / "session.jsonl"
    target.write_text(_materialize_lines(case["lines"], synthetic_secret), encoding="utf-8")

    kind = case["kind"]
    if kind == "inspect":
        result = inspector.inspect(target, **case.get("kwargs", {}))
        for dotted_key, expected in case["expect"].items():
            assert _dotted(result, dotted_key) == expected, f"{dotted_key}: {result}"
        blob = json.dumps(result)
        for forbidden in case.get("expect_absent_substrings", []):
            assert _materialize_text(forbidden, synthetic_secret) not in blob
    elif kind == "slice":
        result = inspector.inspect_slice(target, case["start_line"], case["end_line"], **case.get("kwargs", {}))
        for dotted_key, expected in case.get("expect", {}).items():
            assert _dotted(result, dotted_key) == expected, f"{dotted_key}: {result}"
        blob = json.dumps(result)
        for forbidden in case.get("expect_absent_substrings", []):
            assert _materialize_text(forbidden, synthetic_secret) not in blob
        for required in case.get("expect_present_substrings", []):
            assert _materialize_text(required, synthetic_secret) in blob
    elif kind == "slice_error":
        with pytest.raises(ValueError, match=case["expect_error_contains"]):
            inspector.inspect_slice(target, case["start_line"], case["end_line"], **case.get("kwargs", {}))
    else:
        pytest.fail(f"Unknown eval case kind: {kind!r}")
