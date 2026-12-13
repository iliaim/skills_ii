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


@pytest.fixture
def observe(monkeypatch):
    monkeypatch.syspath_prepend(str(NATIVE))
    spec = importlib.util.spec_from_file_location("native_observations", NATIVE / "observations.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def from_events(host, *events, **kwargs):
        return module.observe(host, "\n".join(json.dumps(event) for event in events), MARKERS, **kwargs)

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


@pytest.fixture
def governing_section(monkeypatch):
    monkeypatch.syspath_prepend(str(NATIVE))
    from sections import prepare_sections

    return prepare_sections(
        {REFERENCE: REFERENCE_TEXT + "\nKeep any supplied carrier."},
        {"recovery-rule": {"path": REFERENCE, "excerpt": BODY + "\nKeep any supplied carrier."}},
    )


@pytest.mark.parametrize("invalid", ["missing", "drifted", "duplicate", "heading-only"])
def test_required_excerpt_preflight_rejects_invalid_fixture(monkeypatch, invalid):
    monkeypatch.syspath_prepend(str(NATIVE))
    from sections import prepare_sections

    files = {REFERENCE: REFERENCE_TEXT}
    path = "missing.md" if invalid == "missing" else REFERENCE
    if invalid == "duplicate":
        files["second.md"] = REFERENCE_TEXT
    excerpt = {
        "drifted": "Use Pending when there is no carrier.",
        "heading-only": HEADING,
    }.get(invalid, BODY)

    with pytest.raises(ValueError, match="Section 'recovery-rule'"):
        prepare_sections(files, {"recovery-rule": {"path": path, "excerpt": excerpt}})


def test_claude_section_requires_correct_read_path_and_complete_excerpt(observe, governing_section):
    content = f"2\t{BODY}\n3\tKeep any supplied carrier."
    events = [
        claude_message("assistant", {"type": "tool_use", "name": "Read", "id": "one",
                                    "input": {"file_path": f"/fixture/{REFERENCE}"}}),
        claude_message("user", {"type": "tool_result", "tool_use_id": "one", "content": content}),
    ]
    assert observe("claude", *events, sections=governing_section, workspace="/fixture")[
        "delivered_sections"
    ] == ["recovery-rule"]
    assert observe("claude", *events, sections=governing_section, workspace="/different")[
        "delivered_sections"
    ] == []
    events[1]["message"]["content"][0]["is_error"] = True
    assert observe("claude", *events, sections=governing_section, workspace="/fixture")[
        "delivered_sections"
    ] == []


def test_codex_section_distinguishes_partial_matches_from_actual_excerpt(observe, governing_section):
    event = {"type": "item.completed", "item": {
        "type": "command_execution", "command": f"rg carrier {REFERENCE}", "exit_code": 1,
        "aggregated_output": f"{REFERENCE}:2:{BODY}\n{REFERENCE}:3:Keep any supplied carrier.",
    }}
    assert observe("codex", event, sections=governing_section)["delivered_sections"] == ["recovery-rule"]

    event["item"]["aggregated_output"] = f"{REFERENCE}:1:{HEADING}\n{REFERENCE}:2:{BODY}"
    assert observe("codex", event, sections=governing_section)["delivered_sections"] == []
    event["item"]["aggregated_output"] = f"{BODY}\n[output truncated]\nKeep any supplied carrier."
    assert observe("codex", event, sections=governing_section)["delivered_sections"] == []

    event["item"]["aggregated_output"] = f"{REFERENCE}:2:{BODY}\n{REFERENCE}:19:Keep any supplied carrier."
    assert observe("codex", event, sections=governing_section)["delivered_sections"] == []
    event["item"]["aggregated_output"] = f"another.md:2:{BODY}\nanother.md:3:Keep any supplied carrier."
    assert observe("codex", event, sections=governing_section)["delivered_sections"] == []


@pytest.mark.parametrize(("files", "error"), [
    ({"a.md": BODY, "./a.md": "other"}, "Duplicate fixture path"),
    ({"../a.md": BODY}, "Unsafe fixture path"),
])
def test_excerpt_preflight_rejects_conflicting_or_escaping_paths(monkeypatch, files, error):
    monkeypatch.syspath_prepend(str(NATIVE))
    from sections import prepare_sections

    with pytest.raises(ValueError, match=error):
        prepare_sections(files, {"rule": {"path": "a.md", "excerpt": BODY}})


def test_codex_literal_output_exposes_excerpt_without_proving_read(observe, governing_section):
    event = {"type": "item.completed", "item": {
        "type": "command_execution", "command": "printf literal-output", "exit_code": 0,
        "aggregated_output": f"{BODY}\nKeep any supplied carrier.",
    }}
    seen = observe("codex", event, sections=governing_section)

    assert seen["delivered_sections"] == ["recovery-rule"]
    assert seen["read_sections"] == []


def test_excerpt_preflight_rejects_setext_heading(monkeypatch):
    monkeypatch.syspath_prepend(str(NATIVE))
    from sections import prepare_sections

    files = {REFERENCE: "Recovery\n--------\n\n" + BODY}
    with pytest.raises(ValueError, match="substantive source line"):
        prepare_sections(files, {"heading": {"path": REFERENCE, "excerpt": "Recovery"}})


@pytest.mark.parametrize("registry", [".agents", ".claude"])
def test_excerpt_preflight_rejects_native_registry_fixtures(monkeypatch, registry):
    monkeypatch.syspath_prepend(str(NATIVE))
    from sections import prepare_sections

    path = f"{registry}/skills/agent-skills-refactoring/SKILL.md"
    with pytest.raises(ValueError, match="outside native skill registries"):
        prepare_sections({path: BODY}, {})
