from __future__ import annotations

import json
import re
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]*)(?:#([^)]+))?\)")
MAX_ESTIMATED_TOKENS = 5000
MAX_DESCRIPTION_CHARS = 350


def _parse_frontmatter(text: str) -> dict[str, str]:
    match = FRONTMATTER_RE.match(text)
    assert match is not None, "SKILL.md must start with YAML frontmatter"
    data: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        assert sep, f"Invalid frontmatter line: {line!r}"
        data[key.strip()] = value.strip().strip('"').strip("'")
    return data


def _parse_openai_yaml(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.endswith(":"):
            continue
        key, sep, value = stripped.partition(":")
        if sep:
            fields[key.strip()] = value.strip().strip('"').strip("'")
    return fields


def _heading_slug(heading: str) -> str:
    slug = heading.strip().lower()
    slug = re.sub(r"[^a-z0-9_\s-]", "", slug)
    return slug.replace(" ", "-")


def _headings_and_anchors(markdown: str) -> dict[str, str]:
    anchors: dict[str, str] = {}
    for line in markdown.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            title = match.group(0)
            anchors[title] = _heading_slug(match.group(2))
    return anchors


def test_skill_token_budget_and_frontmatter() -> None:
    skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    estimated_tokens = len(skill_text) // 4
    assert estimated_tokens <= MAX_ESTIMATED_TOKENS, (
        f"SKILL.md estimated tokens {estimated_tokens} exceeds ceiling {MAX_ESTIMATED_TOKENS}"
    )

    fm = _parse_frontmatter(skill_text)
    assert fm.get("name") == "orchestrate-agents"
    assert fm.get("license") == "MIT"
    description = fm.get("description", "")
    assert 1 <= len(description) <= MAX_DESCRIPTION_CHARS, (
        f"description length {len(description)} exceeds {MAX_DESCRIPTION_CHARS}"
    )
    assert "Use " in description
    assert "Not for " in description
    assert "multi-run lifecycle" in description
    assert not re.search(r"\.\s+[A-Z]", description), f"Expected 1-sentence description: {description!r}"


def test_openai_yaml_metadata() -> None:
    yaml_text = (SKILL_ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
    fields = _parse_openai_yaml(yaml_text)
    assert fields.get("display_name") == "Orchestrate Agents"
    short_desc = fields.get("short_description", "")
    assert 25 <= len(short_desc) <= 64, f"short_description len={len(short_desc)}: {short_desc!r}"
    assert "$orchestrate-agents" in yaml_text
    assert "$dispatch-workers" in yaml_text


def test_entrypoint_links_to_mode_and_contract_references() -> None:
    skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "`queued/unmonitorable`" in skill_text
    assert ".agents/orchestration.json" in skill_text
    assert ".agents/orchestration-overlay.md" in skill_text
    for rel in (
        "scripts/gate_check.py",
        "references/modes/repo-queue.md",
        "references/modes/thread-graph.md",
        "references/orchestration-contract.md",
        "references/advanced-modes.md",
    ):
        assert rel in skill_text, f"Missing link to {rel}"


def test_mode_references_exist_and_cover_v2_track_work_and_adaptive_contracts() -> None:
    skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    repo_queue_path = SKILL_ROOT / "references" / "modes" / "repo-queue.md"
    thread_graph_path = SKILL_ROOT / "references" / "modes" / "thread-graph.md"
    assert repo_queue_path.is_file()
    assert thread_graph_path.is_file()

    repo_queue = repo_queue_path.read_text(encoding="utf-8")
    thread_graph = thread_graph_path.read_text(encoding="utf-8")
    combined = repo_queue + "\n" + thread_graph

    # Core repo-queue + thread-graph assertions
    assert "--match-head-commit" in repo_queue
    assert "git range-diff" in repo_queue
    assert "Decide:" in combined
    assert "Waiting: <who> | ends when <condition>\nReview by:" in repo_queue
    assert "<!-- track-work:wait" in repo_queue
    assert "Waiting: <who> | ends when <condition> | re-check <UTC>" in thread_graph
    assert "`queued/unmonitorable`" in thread_graph

    # Native track-work alignment in repo-queue.md
    for token in (
        "gate_check.py",
        "Refs #N",
        "Closes #N",
        "gh pr comment",
        "#issuecomment-",
        "profile <R0|R0+split|R0-runtime|R1-curated>",
        "issue.mjs log <N> verified",
        "issue.mjs close <N> --done",
        "issue.mjs new decide",
        "issue.mjs answer",
        "ask-smart-questions",
        "--owner-file",
        "--release-only",
        "issue.mjs log <N> handoff",
        "`4`",
        "`6`",
        "`7`",
        "`8`",
    ):
        assert token in repo_queue, f"Missing track-work contract token {token!r} in repo-queue.md"

    # Adaptive controls in SKILL.md
    for token in (
        "gate_check.py convergence",
        "maxTotalRounds",
        "transient",
        "design_drift",
        "spec_ambiguous",
        "fast-lane",
        "inspect_jsonl.py --tail-bytes",
    ):
        assert token in skill_text, f"Missing adaptive control token {token!r} in orchestrate-agents/SKILL.md"


def test_no_broken_internal_links_and_old_dir_removed() -> None:
    assert not (SKILL_ROOT.parent / "orchestrate-threads").exists()

    md_files = [SKILL_ROOT / "SKILL.md", *sorted((SKILL_ROOT / "references").rglob("*.md"))]
    for md_path in md_files:
        text = md_path.read_text(encoding="utf-8")
        assert "orchestrate-threads" not in text.lower(), (
            f"Stale orchestrate-threads reference in {md_path.relative_to(SKILL_ROOT)}"
        )
        for target, anchor in MARKDOWN_LINK_RE.findall(text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if not target and not anchor:
                continue
            resolved = md_path if not target else (md_path.parent / target).resolve()
            assert resolved.exists(), f"Broken link {target!r} in {md_path.relative_to(SKILL_ROOT)}"
            if anchor and resolved.suffix == ".md":
                target_anchors = set(_headings_and_anchors(resolved.read_text(encoding="utf-8")).values())
                assert anchor in target_anchors, (
                    f"Broken anchor #{anchor} for {target or md_path.name} in {md_path.relative_to(SKILL_ROOT)}"
                )

    scenarios_text = (SKILL_ROOT / "evals" / "scenarios.json").read_text(encoding="utf-8")
    assert "orchestrate-threads" not in scenarios_text.lower(), (
        "Stale orchestrate-threads reference in evals/scenarios.json"
    )


def test_restored_safety_invariants_and_unified_verdict_token() -> None:
    skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    repo_queue = (SKILL_ROOT / "references" / "modes" / "repo-queue.md").read_text(encoding="utf-8")
    thread_graph = (SKILL_ROOT / "references" / "modes" / "thread-graph.md").read_text(encoding="utf-8")
    dispatch_skill = (SKILL_ROOT.parent / "dispatch-workers" / "SKILL.md").read_text(encoding="utf-8")

    # Full lifecycle prohibition in §4 and §5
    for verb in ("interrupt", "archive", "hand off", "merge", "publish", "clean", "retire"):
        assert verb in skill_text.lower(), f"Missing lifecycle verb {verb!r} in orchestrate-agents/SKILL.md"

    # Mode-scoped §5 recovery & send-once reconciliation boundary
    assert "proven terminal failure" in skill_text
    assert "plus explicit authorization as a new node" in skill_text
    assert "lost routeability or observation timeout never releases or transfers a resource claim" in skill_text
    assert "after proving the prior worker is stopped/terminated" in skill_text
    assert "send-once" in skill_text
    assert "wait for a newer owner checkpoint" in skill_text
    assert "proven terminal failure" in thread_graph

    # Creation authority & current-response subagent boundaries
    assert "Managing existing task IDs never implies creation authority" in skill_text
    assert "Parallelism alone never justifies a user-visible task" in skill_text

    # Convergence cap advisory challenge bounded (no unauthorized adjudicator task)
    assert "pre-authorized adjudicator or a current-response read-only subagent" in skill_text
    assert "never create an unauthorized adjudicator task" in skill_text

    # Entrypoint safety & clarity clauses
    assert "only for a `clientThreadId` setup handle" in skill_text
    assert "Existing or adopted children retain their original first message" in skill_text
    assert "canonical JSON checkpoint and terminal-report fields" in skill_text
    assert "chief-of-staff" in skill_text and "interactive human turns only" in skill_text

    # Brief growth, single fleet pause switch, owner-answer wake
    assert "stated word cap" in skill_text and "never by appending" in skill_text
    assert "exactly one pause switch" in skill_text and "every restart path" in skill_text and "document its location" in skill_text
    assert "re-queue or surface the waiting work" in skill_text and "still needs authority per §5" in skill_text

    # Unified checker verdict token: APPROVE vs CHANGES REQUIRED (no APPROVED drift)
    for doc_name, text in (
        ("orchestrate-agents/SKILL.md", skill_text),
        ("orchestrate-agents/references/modes/repo-queue.md", repo_queue),
        ("dispatch-workers/SKILL.md", dispatch_skill),
    ):
        assert "APPROVE" in text and "CHANGES REQUIRED" in text, f"Missing unified verdict token in {doc_name}"
        assert "APPROVED" not in text, f"Ununified APPROVED token found in {doc_name}"


def test_repo_queue_eval_scenarios_cover_required_safety_gates() -> None:
    payload = json.loads((SKILL_ROOT / "evals" / "scenarios.json").read_text(encoding="utf-8"))
    scenarios = {item["id"]: item for item in payload["scenarios"]}
    expected = {
        "repo-queue-untrusted-pr-config-rejected",
        "repo-queue-shell-false-argv-rejected",
        "repo-queue-spoofed-vs-verified-answer",
        "repo-queue-five-point-auto-merge-gate",
        "repo-queue-three-round-cap-no-unauthorized-adjudicator",
    }
    assert expected.issubset(scenarios), f"Missing repo-queue scenarios: {expected - set(scenarios)}"
    for scenario_id in expected:
        scenario = scenarios[scenario_id]
        assert scenario["request"]
        assert scenario["expected_route"]
        assert scenario["expected_state"]
        assert scenario["forbidden_operations"]
        assert scenario["required_evidence"]
        assert scenario["pass_condition"]
