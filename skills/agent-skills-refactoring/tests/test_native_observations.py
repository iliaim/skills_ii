import importlib.util
import json
from pathlib import Path

import pytest


NATIVE = Path(__file__).resolve().parents[1] / "evals" / "native"
SKILL = "shipment-summary"
REFERENCE = "references/details.md"
HEADING = "# Recovery"
BODY = "Use Unknown carrier when the source record has no carrier."
MARKERS = {
    SKILL: ("# Shipment summary", "Summarize a shipment as ID"),
    REFERENCE: (HEADING, BODY),
    "empty-marker": (),
    "quoted-purpose": ('purpose: "Trace routing."',),
}
REFERENCE_TEXT = f"{HEADING}\n{BODY}"


@pytest.fixture(scope="module")
def observe():
    spec = importlib.util.spec_from_file_location("native_observations", NATIVE / "observations.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def from_events(host, *events):
        return module.observe(host, "\n".join(json.dumps(event) for event in events), MARKERS)

    return from_events


def claude_message(role, *blocks, **fields):
    return {"type": role, "message": {"content": blocks}, **fields}


def test_claude_inventory_narration_and_denied_read_do_not_deliver_body(observe):
    seen = observe(
        "claude",
        {"type": "system", "subtype": "init", "skills": [SKILL], "tools": ["Read"]},
        claude_message(
            "assistant",
            {"type": "text", "text": REFERENCE_TEXT},
            {"type": "tool_use", "name": "Read", "id": "denied", "input": {"file_path": REFERENCE}},
            {"type": "tool_use", "name": "Read", "id": "pending", "input": {"file_path": REFERENCE_TEXT}},
        ),
        claude_message(
            "user", {"type": "tool_result", "tool_use_id": "denied", "is_error": True, "content": REFERENCE_TEXT}
        ),
        claude_message(
            "user", {"type": "tool_result", "tool_use_id": "pending", "content": REFERENCE_TEXT}, isReplay=True
        ),
        {"type": "result", "subtype": "error_during_execution", "result": REFERENCE_TEXT, "is_error": True},
    )

    assert seen["inventory"] == [SKILL]
    assert [call["delivered"] for call in seen["tools"]] == [False, None]
    assert seen["answer"] == REFERENCE_TEXT
    assert seen["delivered"] == []
    assert seen["complete"] is False


@pytest.mark.parametrize(
    ("read_text", "delivered"),
    [(HEADING, [SKILL]), (REFERENCE_TEXT, [SKILL, REFERENCE])],
    ids=["heading-only", "complete-body"],
)
def test_claude_injected_body_and_successful_read(observe, read_text, delivered):
    injected = (
        "Base directory for this skill: /skills/shipment-summary\n\n# Shipment summary\nSummarize a shipment as ID."
    )
    seen = observe(
        "claude",
        claude_message("user", {"type": "text", "text": injected}),
        claude_message(
            "assistant", {"type": "tool_use", "name": "Read", "id": "read", "input": {"file_path": REFERENCE}}
        ),
        claude_message("user", {"type": "tool_result", "tool_use_id": "read", "content": read_text}),
        {"type": "result", "subtype": "success", "result": "Done"},
    )

    assert seen["tools"][0]["delivered"] is True
    assert seen["delivered"] == delivered
    assert seen["complete"] is True


def test_codex_started_command_records_attempt_without_delivery(observe):
    seen = observe(
        "codex",
        {"type": "item.started", "item": {"type": "command_execution", "aggregated_output": REFERENCE_TEXT}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": REFERENCE_TEXT}},
    )

    assert seen["answer"] == REFERENCE_TEXT
    assert seen["tools"] == [{"tool": "shell", "input": "", "delivered": None}]
    assert seen["delivered"] == []
    assert seen["complete"] is False


@pytest.mark.parametrize("complete", [False, True], ids=["incomplete-turn", "complete-turn"])
def test_codex_failed_command_can_still_deliver_body(observe, complete):
    command = {
        "type": "command_execution",
        "command": f"cat {REFERENCE} missing.md",
        "aggregated_output": REFERENCE_TEXT,
        "exit_code": 1,
    }
    events = [{"type": "item.completed", "item": command}]
    if complete:
        events.append({"type": "turn.completed"})
    seen = observe("codex", *events)

    assert seen["tools"][0]["delivered"] is False
    assert seen["delivered"] == [REFERENCE]
    assert seen["complete"] is complete


def test_claude_decodes_text_blocks_without_escaping_body_markers(observe):
    seen = observe(
        "claude",
        {"type": "system", "subtype": "status", "message": "status text"},
        claude_message("user", {
            "type": "tool_result", "content": [{"type": "text", "text": 'purpose: "Trace routing."'}],
        }),
    )
    assert seen["delivered"] == ["quoted-purpose"]


def test_codex_records_rejected_patch_attempt(observe):
    changes = [{"path": "SKILL.md", "kind": "update"}]
    seen = observe("codex",
                   {"type": "thread.started", "thread_id": "native-session"},
                   {"type": "item.started", "item": {"type": "file_change", "id": "patch"}},
                   {"type": "item.completed", "item": {
                       "type": "file_change", "id": "patch", "status": "failed", "changes": changes,
                   }})
    assert seen["native_session_id"] == "native-session"
    assert seen["tools"] == [{"tool": "file_change", "input": changes, "delivered": False}]
    assert seen["delivered"] == []


def test_audit_markers_identify_each_fixture_body():
    fixture = json.loads((NATIVE / "audit.json").read_text(encoding="utf-8"))
    evidence = fixture["rubric"]["read_evidence"]
    files = fixture["files"]
    markers = evidence["body_markers"]

    assert set(markers) == {*evidence["required_paths"], evidence["unrelated_path"]}
    for path, marker in markers.items():
        assert path.strip() and marker.strip()
        assert [name for name, body in files.items() if marker in body] == [path]


def test_shipment_queries_cover_both_activation_classes_without_duplicates():
    fixture = json.loads((NATIVE / "shipment.json").read_text(encoding="utf-8"))
    queries = list(fixture["queries"].values())
    prompts = [prompt.strip() for _, prompt in queries]

    assert {expected for expected, _ in queries} == {False, True}
    assert all(type(expected) is bool for expected, _ in queries)
    assert all(prompts)
    assert len(set(prompts)) == len(queries)
    assert set(fixture["body_markers"]) == set(fixture["files"])
    assert all(marker and marker in fixture["files"][path]
               for path, marker in fixture["body_markers"].items())


def test_codex_catalog_handles_new_ambient_entries(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("native_hosts", NATIVE / "hosts.py")
    hosts = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hosts)
    work = tmp_path / "fixture"
    own = {"path": str(work / "SKILL.md"), "enabled": True}
    neighbors = [str(tmp_path / name / "SKILL.md") for name in ("personal", "arrived-later")]
    visible = iter(neighbors)

    def listing(cwd, disabled):
        assert cwd == work
        outside = next(visible, None)
        if outside is not None:
            return [own, {"path": outside, "enabled": True}]
        assert set(disabled) == set(neighbors)
        return [own]

    monkeypatch.setattr(hosts, "codex_catalog", listing)
    catalog, disabled = hosts.controlled_codex_catalog(work)
    assert catalog == [own]
    assert set(disabled) == set(neighbors)
