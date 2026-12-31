"""Contract runner for skills/chief-of-staff/evals/cases.json."""
from __future__ import annotations

import importlib.util
import json
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

SKILL_ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = SKILL_ROOT / "evals" / "cases.json"
SCRIPTS = SKILL_ROOT / "scripts"


def _load(name: str, filename: str) -> Any:
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_cases() -> list[dict[str, Any]]:
    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["skill"] == "chief-of-staff"
    return list(data["cases"])


@pytest.mark.parametrize("case", _load_cases(), ids=lambda c: c["id"])
def test_chief_of_staff_eval_case(case: dict[str, Any], tmp_path: Path) -> None:
    kind = case["kind"]
    if kind == "guard":
        guard = _load("cos_eval_guard", "chief_guard.py")
        # Use a unique non-/tmp repo directory (chief_guard rejects /tmp repo roots) and clean up unconditionally.
        scratch_parent = Path(__file__).resolve().parents[3] / ".pytest_cache"
        scratch_parent.mkdir(parents=True, exist_ok=True)
        repo_dir = Path(tempfile.mkdtemp(prefix="cos_eval_", dir=scratch_parent))
        try:
            payload = dict(case["payload"])
            if "toolCall" in payload:
                tc = dict(payload["toolCall"])
                args = dict(tc["args"])
                if "Path" in args:
                    args["Path"] = str(repo_dir / args["Path"])
                tc["args"] = args
                payload["toolCall"] = tc
            payload["cwd"] = str(repo_dir)
            fake_home = tmp_path / "home"
            fake_home.mkdir()
            rc, out = guard.evaluate(
                json.dumps(payload),
                env={"SKILLS_II_ROLE": case["role"], "HOME": str(fake_home), "TMPDIR": str(tmp_path)},
            )
            assert rc == case["expect_rc"]
            if "expect_stderr_contains" in case:
                assert case["expect_stderr_contains"] in out
            if "expect_json_decision" in case:
                assert json.loads(out)["decision"] == case["expect_json_decision"]
        finally:
            shutil.rmtree(repo_dir, ignore_errors=True)
    elif kind == "journal":
        journal = _load("cos_eval_journal", "chief_journal.py")
        jpath = tmp_path / "state" / "chief-journal.jsonl"
        for entry in case["entries"]:
            journal.append_event(entry["kind"], entry["data"], journal_path=jpath)
        assert stat.S_IMODE(jpath.stat().st_mode) == 0o600
        compacted = journal.compact_journal(jpath)
        assert compacted["status"] == "ok"
        assert compacted["before"] == len(case["entries"])
        assert compacted["after"] == case["expect_compacted_count"]
        assert stat.S_IMODE(jpath.stat().st_mode) == 0o600
        events = journal.read_events(jpath)
        assert [e["data"]["mode"] for e in events if e["kind"] == "mode"][-1] == case["expect_mode"]
        assert len([e for e in events if e["kind"] == "decision"]) == case["expect_decisions"]
        assert len([e for e in events if e["kind"] == "wait"]) == case["expect_waits"]
    elif kind == "briefing_render":
        board = _load("cos_eval_board", "briefing_board.py")
        md = board.render_markdown(case["state"])
        html = board.render_html(case["state"])
        for needle in case["expect_md_contains"]:
            assert needle in md
        for needle in case["expect_html_contains"]:
            assert needle in html
        for forbidden in case["expect_html_absent"]:
            assert forbidden not in html
    else:
        pytest.fail(f"Unknown eval case kind: {kind!r}")
