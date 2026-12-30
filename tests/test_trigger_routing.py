from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = REPO_ROOT / "tests" / "trigger_routing_cases.json"
SKILLS_DIR = REPO_ROOT / "skills"

CORE_WORKFLOW_SKILLS = (
    "agent-communication",
    "agent-session-investigation",
    "chief-of-staff",
    "dispatch-workers",
    "orchestrate-agents",
)
EXTERNAL_BOUNDARY_SKILLS = ("ask-smart-questions", "track-work")
VALID_CATEGORIES = ("skills_ii", "external_boundary", "non_trigger")
MAX_DESCRIPTION_CHARS = 350

LIFECYCLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "chief-of-staff": ("/setup", "/briefing", "executive"),
    "orchestrate-agents": ("multi-run", "queues", "dependency graphs", "even for 1 issue"),
    "dispatch-workers": ("1 atomic launch or resume", "0 loops", "cold reviewer"),
    "agent-communication": ("exact id", "inspecting", "messaging", "continuing"),
    "agent-session-investigation": ("read-only", "metadata-first", "forensics", "transcripts"),
}

EXPECTED_NOT_FOR_EXCLUSIONS: dict[str, tuple[str, ...]] = {
    "chief-of-staff": ("dispatch-workers", "orchestrate-agents", "agent-communication"),
    "orchestrate-agents": ("dispatch-workers", "agent-communication", "chief-of-staff"),
    "dispatch-workers": ("orchestrate-agents", "subagents", "agent-communication", "chief-of-staff"),
    "agent-communication": ("dispatch-workers", "orchestrate-agents", "agent-session-investigation"),
    "agent-session-investigation": ("agent-communication", "dispatch-workers", "orchestrate-agents"),
}


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant {token!r} is not allowed")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON key {key!r} is not allowed")
        obj[key] = value
    return obj


def _parse_frontmatter(markdown_text: str) -> dict[str, str]:
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md must begin with YAML frontmatter delimiter '---'")
    end_idx = next((idx for idx in range(1, len(lines)) if lines[idx].strip() == "---"), None)
    if end_idx is None:
        raise ValueError("SKILL.md frontmatter missing closing '---'")

    fields: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in lines[1:end_idx]:
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line[0].isspace() and current_key is not None:
            fields[current_key] = f"{fields[current_key]} {raw_line.strip()}".strip()
            continue
        if ":" not in raw_line:
            raise ValueError(f"Malformed frontmatter line: {raw_line!r}")
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        fields[key] = value
        current_key = key
    return fields


def load_skill_frontmatters(repo_root: Path = REPO_ROOT) -> dict[str, dict[str, str]]:
    """Load parsed YAML frontmatter for every skill under skills/*/SKILL.md."""
    result: dict[str, dict[str, str]] = {}
    skills_root = repo_root / "skills"
    for skill_dir in sorted(p for p in skills_root.iterdir() if p.is_dir()):
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_file():
            result[skill_dir.name] = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))
    return result


def load_trigger_routing_cases(path: Path = CASES_PATH) -> dict[str, Any]:
    """Load and strictly validate trigger-routing eval cases for offline or live model runs."""
    raw = path.read_text(encoding="utf-8")
    payload = json.loads(
        raw,
        parse_constant=_reject_json_constant,
        object_pairs_hook=_reject_duplicate_keys,
    )
    if not isinstance(payload, dict):
        raise ValueError(f"{path}: top-level document must be a JSON object")
    if payload.get("schema_version") != 1:
        raise ValueError(f"{path}: unsupported schema_version {payload.get('schema_version')!r}")

    skills_ii = payload.get("skills_ii_skills")
    external = payload.get("external_boundary_skills")
    cases = payload.get("cases")
    if not isinstance(skills_ii, list) or not all(isinstance(s, str) and s for s in skills_ii):
        raise ValueError(f"{path}: skills_ii_skills must be a list of non-empty strings")
    if not isinstance(external, list) or not all(isinstance(s, str) and s for s in external):
        raise ValueError(f"{path}: external_boundary_skills must be a list of non-empty strings")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{path}: cases must be a non-empty list")

    allowed_targets = set(skills_ii) | set(external) | {"none"}
    allowed_confused = set(skills_ii) | set(external)
    seen_ids: set[str] = set()

    for idx, case in enumerate(cases):
        if not isinstance(case, dict):
            raise ValueError(f"{path}: case[{idx}] must be an object")
        required = {"id", "category", "expected_skill", "confused_with", "prompt", "rationale"}
        missing = required - set(case)
        unknown = set(case) - required
        if missing or unknown:
            raise ValueError(f"{path}: case[{idx}] field mismatch missing={sorted(missing)} unknown={sorted(unknown)}")
        case_id = case["id"]
        if not isinstance(case_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", case_id):
            raise ValueError(f"{path}: case[{idx}] invalid id {case_id!r}")
        if case_id in seen_ids:
            raise ValueError(f"{path}: duplicate case id {case_id!r}")
        seen_ids.add(case_id)

        category = case["category"]
        if category not in VALID_CATEGORIES:
            raise ValueError(f"{path}: case {case_id} invalid category {category!r}")

        expected_skill = case["expected_skill"]
        if expected_skill not in allowed_targets:
            raise ValueError(f"{path}: case {case_id} unknown expected_skill {expected_skill!r}")
        if category == "skills_ii" and expected_skill not in skills_ii:
            raise ValueError(f"{path}: case {case_id} category 'skills_ii' requires a Skills_II expected_skill")
        if category == "external_boundary" and expected_skill not in external:
            raise ValueError(f"{path}: case {case_id} category 'external_boundary' requires an external expected_skill")
        if category == "non_trigger" and expected_skill != "none":
            raise ValueError(f"{path}: case {case_id} category 'non_trigger' requires expected_skill == 'none'")

        confused = case["confused_with"]
        if not isinstance(confused, list) or not all(isinstance(s, str) and s in allowed_confused for s in confused):
            raise ValueError(f"{path}: case {case_id} confused_with must list known skill names")
        if expected_skill in confused:
            raise ValueError(f"{path}: case {case_id} confused_with must not contain expected_skill")

        for text_field in ("prompt", "rationale"):
            if not isinstance(case[text_field], str) or not case[text_field].strip():
                raise ValueError(f"{path}: case {case_id} {text_field} must be non-empty text")

    return payload


def iter_routing_cases(path: Path = CASES_PATH) -> list[dict[str, Any]]:
    """Return validated routing cases ready for offline checks or live model evaluation."""
    return list(load_trigger_routing_cases(path)["cases"])


def route_prompt_offline(prompt: str) -> str:
    """Deterministic offline rule/keyword baseline router reflecting Skills_II boundaries."""
    lower = prompt.lower()
    # Ignore negated boundary disclaimers ("without running a multi-run loop", "(not a scoped worker...)")
    # so positive capability keywords do not fire on explicit exclusions.
    positive = re.sub(r"\bwithout\b[^.;,)]*", "", lower)
    positive = re.sub(r"\(\s*not\b[^)]*\)", "", positive)

    # 1. External plane: track-work (explicit tracker CLI or issue-claim/close maintenance)
    if re.search(r"\b(?:issue\.mjs|queue\.mjs)\b", positive):
        return "track-work"

    # 2. External plane: ask-smart-questions (user-facing option framing / clarification requests)
    if re.search(
        r"\b(?:frame the trade-offs|recommended default|clarification request|recommended option)\b",
        positive,
    ) and not re.search(r"\b(?:/setup|/briefing|chief of staff|executive)\b", positive):
        return "ask-smart-questions"

    # 3. chief-of-staff: headed executive coordination, /setup, /briefing, overlay updates, cross-stream triage
    if re.search(
        r"(?:/setup|/briefing|\bchief of staff\b|\bexecutive coordinator\b|\bexecutive triage\b"
        r"|\bexecutive session\b|\borchestration-overlay\.md\b|\bdecide:\b)",
        positive,
    ):
        return "chief-of-staff"

    # 4. agent-session-investigation: read-only metadata-first forensics / historical transcript corroboration
    if re.search(
        r"\b(?:forensics|forensic audit|post-mortem|inspect_jsonl\.py|turn_state|historical transcript"
        r"|corroborate\b.+\brollout|metadata-first|inspect metadata)\b",
        positive,
    ) and re.search(r"\b(?:read-only|jsonl|transcript|forensic|post-mortem|historical|rollout)\b", positive):
        return "agent-session-investigation"

    # 5. orchestrate-agents: any multi-run lifecycle (queues, dependency graphs, waves, maker-reviewer-repair-merge)
    if re.search(
        r"\b(?:issue queue|dependency graph|maker-reviewer-repair-merge|multi-run|two-wave|multi-wave"
        r"|repo-queue|repair rounds|stall recovery|fast-lane slot|merge each verified pr)\b",
        positive,
    ):
        return "orchestrate-agents"

    # 6. agent-communication: exact-ID existing-task lookup/messaging/continuation or direct interactive Claude chat
    if re.search(
        r"\b(?:by exact id|direct interactive claude cli|advisory handoff message"
        r"|continue existing idle|existing (?:codex|claude|antigravity|grok|automation) (?:task|session|thread))\b",
        positive,
    ):
        return "agent-communication"

    # 7. dispatch-workers: 1 atomic launch/resume (0 loops), single cold reviewer, or explicit thread fork
    if re.search(
        r"\b(?:atomic launch|atomic resume|cold read-only\b|explicitly fork|single-run|scoped (?:codex|claude|antigravity|grok) worker)\b",
        positive,
    ):
        return "dispatch-workers"

    # 8. Routine single-file coding, refactoring, or conceptual questions -> no Skills_II skill
    return "none"


def test_trigger_routing_dataset_schema_balance_and_uniqueness() -> None:
    payload = load_trigger_routing_cases(CASES_PATH)
    cases = payload["cases"]

    assert tuple(sorted(payload["skills_ii_skills"])) == CORE_WORKFLOW_SKILLS
    assert tuple(sorted(payload["external_boundary_skills"])) == EXTERNAL_BOUNDARY_SKILLS
    assert len(cases) >= 25, f"Expected >= 25 routing cases, found {len(cases)}"

    counts = Counter(case["expected_skill"] for case in cases)
    for skill in CORE_WORKFLOW_SKILLS:
        assert counts[skill] >= 3, f"Expected >= 3 cases for {skill}, got {counts[skill]}"

    negative_and_external = [case for case in cases if case["category"] in {"external_boundary", "non_trigger"}]
    assert len(negative_and_external) >= 4, (
        f"Expected >= 4 negative/external-boundary cases, found {len(negative_and_external)}"
    )
    assert counts["none"] >= 2, "Expected >= 2 non-trigger ('none') coding/question cases"
    for ext_skill in EXTERNAL_BOUNDARY_SKILLS:
        assert counts[ext_skill] >= 1, f"Expected >= 1 external boundary case for {ext_skill}"

    # Verify iter_routing_cases returns the same validated list for future live model-routing runs.
    assert len(iter_routing_cases(CASES_PATH)) == len(cases)


def test_loader_rejects_non_standard_json_and_schema_errors(tmp_path: Path) -> None:
    nan_file = tmp_path / "nan.json"
    nan_file.write_text('{"schema_version": NaN}', encoding="utf-8")
    with pytest.raises(ValueError, match="non-standard JSON constant"):
        load_trigger_routing_cases(nan_file)

    dup_file = tmp_path / "dup.json"
    dup_file.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_trigger_routing_cases(dup_file)

    bad_case = tmp_path / "bad_case.json"
    bad_case.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "skills_ii_skills": list(CORE_WORKFLOW_SKILLS),
                "external_boundary_skills": list(EXTERNAL_BOUNDARY_SKILLS),
                "cases": [
                    {
                        "id": "dup-id",
                        "category": "non_trigger",
                        "expected_skill": "chief-of-staff",
                        "confused_with": [],
                        "prompt": "Mismatch between category and expected_skill.",
                        "rationale": "Should fail loader validation.",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="category 'non_trigger' requires expected_skill == 'none'"):
        load_trigger_routing_cases(bad_case)


def test_skill_frontmatter_description_discipline_and_boundaries() -> None:
    frontmatters = load_skill_frontmatters(REPO_ROOT)
    assert set(CORE_WORKFLOW_SKILLS).issubset(frontmatters)
    assert set(frontmatters) - set(CORE_WORKFLOW_SKILLS) == {"agent-skills-refactoring"}
    core_frontmatters = {name: frontmatters[name] for name in CORE_WORKFLOW_SKILLS}

    for skill_name, fields in core_frontmatters.items():
        assert fields.get("name") == skill_name
        desc = fields.get("description", "")
        assert desc, f"{skill_name}: missing description"
        assert len(desc) <= MAX_DESCRIPTION_CHARS, (
            f"{skill_name}: description length {len(desc)} exceeds {MAX_DESCRIPTION_CHARS} chars"
        )
        assert "\n" not in desc, f"{skill_name}: description must be single-line"
        assert desc.endswith("."), f"{skill_name}: description must end with a period"
        assert ". " not in desc[:-1], f"{skill_name}: description must be a single sentence"

        use_match = re.search(r"\bUse\b", desc)
        not_for_match = re.search(r"\bNot for\b", desc)
        assert use_match is not None, f"{skill_name}: description missing 'Use' clause"
        assert not_for_match is not None, f"{skill_name}: description missing 'Not for' clause"
        assert use_match.start() < not_for_match.start(), (
            f"{skill_name}: 'Use' clause must precede 'Not for' clause"
        )

        desc_lower = desc.lower()
        for keyword in LIFECYCLE_KEYWORDS[skill_name]:
            assert keyword in desc_lower, (
                f"{skill_name}: description missing lifecycle disambiguation keyword {keyword!r}"
            )

        not_for_clause = desc[not_for_match.start() :].lower()
        for excluded in EXPECTED_NOT_FOR_EXCLUSIONS[skill_name]:
            assert excluded in not_for_clause, (
                f"{skill_name}: 'Not for' clause must explicitly exclude {excluded!r}"
            )

        # External planes must never be claimed as owned in Skills_II frontmatter descriptions.
        for ext_skill in EXTERNAL_BOUNDARY_SKILLS:
            assert ext_skill not in desc_lower, (
                f"{skill_name}: frontmatter must not claim external plane {ext_skill!r}"
            )

    # Verify external planes and opt-in non-trigger boundary are explicitly documented in owning SKILL.md bodies.
    chief_body = (SKILLS_DIR / "chief-of-staff" / "SKILL.md").read_text(encoding="utf-8").lower()
    orch_body = (SKILLS_DIR / "orchestrate-agents" / "SKILL.md").read_text(encoding="utf-8").lower()
    for ext_skill in EXTERNAL_BOUNDARY_SKILLS:
        assert ext_skill in chief_body, f"chief-of-staff/SKILL.md must document external plane {ext_skill}"
        assert ext_skill in orch_body, f"orchestrate-agents/SKILL.md must document external plane {ext_skill}"
    assert "never hijack routine single-file coding" in chief_body


def test_negative_and_boundary_cases_align_with_frontmatter_exclusions() -> None:
    frontmatters = load_skill_frontmatters(REPO_ROOT)
    cases = iter_routing_cases(CASES_PATH)

    for case in cases:
        expected = case["expected_skill"]
        if expected in CORE_WORKFLOW_SKILLS:
            for sibling in case["confused_with"]:
                if sibling in EXPECTED_NOT_FOR_EXCLUSIONS and expected in EXPECTED_NOT_FOR_EXCLUSIONS[sibling]:
                    sibling_desc = frontmatters[sibling]["description"]
                    not_for_part = sibling_desc[sibling_desc.index("Not for") :].lower()
                    assert expected in not_for_part, (
                        f"Case {case['id']}: {sibling} frontmatter 'Not for' must exclude {expected}"
                    )


def test_offline_deterministic_router_matches_all_routing_cases() -> None:
    cases = iter_routing_cases(CASES_PATH)
    mismatches: list[str] = []
    for case in cases:
        predicted = route_prompt_offline(case["prompt"])
        if predicted != case["expected_skill"]:
            mismatches.append(
                f"{case['id']}: expected={case['expected_skill']!r}, got={predicted!r} | prompt={case['prompt']!r}"
            )
    assert not mismatches, "Offline trigger-routing mismatches:\n" + "\n".join(mismatches)


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("Write a Python function to reverse a linked list in src/list.py.", "none"),
        ("What does HTTP 429 Too Many Requests mean?", "none"),
        ("Run /briefing across repos to triage blocked executive streams.", "chief-of-staff"),
        ("Run a maker-reviewer-repair-merge loop on issue #7 until verified.", "orchestrate-agents"),
        ("Do 1 atomic launch of a scoped Codex worker with 0 loops.", "dispatch-workers"),
        ("Inspect existing Claude session sess-99 by exact ID.", "agent-communication"),
        ("Run read-only forensics on session-42.jsonl with inspect_jsonl.py.", "agent-session-investigation"),
        ("Claim issue #12 with issue.mjs claim and check queue.mjs.", "track-work"),
        ("Frame the trade-offs into options with one recommended default before asking the user.", "ask-smart-questions"),
    ],
)
def test_offline_router_generalizes_beyond_fixture_prompts(prompt: str, expected: str) -> None:
    assert route_prompt_offline(prompt) == expected


def test_agent_skills_refactoring_description_and_routing_boundary() -> None:
    text = (SKILLS_DIR / "agent-skills-refactoring" / "SKILL.md").read_text(encoding="utf-8")
    fm = _parse_frontmatter(text)
    desc = fm.get("description", "")
    assert 1 <= len(desc) <= MAX_DESCRIPTION_CHARS
    assert "audit or refactor" in desc and "SKILL.md" in desc
    assert "Not for " in desc
    for near_miss in (
        "Author a brand-new skill from scratch for deploying Terraform modules.",
        "Fix the off-by-one bug in src/parser.py and run pytest tests/test_parser.py.",
    ):
        assert route_prompt_offline(near_miss) == "none"
