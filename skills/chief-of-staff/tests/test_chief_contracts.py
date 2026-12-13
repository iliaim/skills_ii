from __future__ import annotations

import json
import re
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_ROOT.parents[1]
REGISTRY_PATH = REPO_ROOT / "tests" / "invariants_registry.json"

CORE_WORKFLOW_SKILLS = (
    "agent-communication",
    "agent-session-investigation",
    "chief-of-staff",
    "dispatch-workers",
    "orchestrate-agents",
)
MAX_DESCRIPTION_CHARS = 350
MAX_ESTIMATED_TOKENS = 5000
FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]*)(?:#([^)]+))?\)")
_STALE_SSE_PATTERNS = (
    re.compile(r"--live\b"),
    re.compile(r"LiveBriefingServer"),
    re.compile(r"--live-bootstrap-file"),
    re.compile(r"EventSource"),
    re.compile(r"\bSSE\b"),
)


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


def _heading_slug(heading: str) -> str:
    slug = heading.strip().lower()
    slug = re.sub(r"[^a-z0-9_\s-]", "", slug)
    return slug.replace(" ", "-")


def _headings_and_anchors(markdown: str) -> set[str]:
    anchors: set[str] = set()
    for line in markdown.splitlines():
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            anchors.add(_heading_slug(match.group(2)))
    return anchors


def test_all_five_skill_descriptions_are_single_sentence_within_350_chars() -> None:
    for skill_name in CORE_WORKFLOW_SKILLS:
        skill_md = REPO_ROOT / "skills" / skill_name / "SKILL.md"
        text = skill_md.read_text(encoding="utf-8")
        fm = _parse_frontmatter(text)
        assert fm.get("name") == skill_name
        assert fm.get("license") == "MIT"
        desc = fm.get("description", "")
        assert 1 <= len(desc) <= MAX_DESCRIPTION_CHARS, (
            f"{skill_name}: description length {len(desc)} exceeds {MAX_DESCRIPTION_CHARS}"
        )
        assert desc.endswith("."), f"{skill_name}: description must end with a period: {desc!r}"
        assert not re.search(r"\.\s+[A-Z]", desc), (
            f"{skill_name}: description must be a single sentence: {desc!r}"
        )
        assert "Not for " in desc, f"{skill_name}: description missing explicit negative routing ('Not for ')"
        assert len(text) // 4 <= MAX_ESTIMATED_TOKENS, (
            f"{skill_name}: estimated tokens {len(text) // 4} exceeds {MAX_ESTIMATED_TOKENS}"
        )


def test_invariants_registry_enforced_by_paths_all_resolve_on_disk() -> None:
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    repo_resolved = REPO_ROOT.resolve()
    for entry in data["invariants"]:
        inv_id = entry["id"]
        owner = REPO_ROOT / entry["owner"]
        assert owner.is_file() and owner.resolve().is_relative_to(repo_resolved), (
            f"{inv_id}: owner missing on disk: {entry['owner']}"
        )
        for target in entry["enforced_by"]:
            target_path = REPO_ROOT / target
            assert target_path.is_file() and target_path.resolve().is_relative_to(repo_resolved), (
                f"{inv_id}: enforced_by target missing on disk: {target}"
            )


def test_zero_stale_live_sse_references_in_chief_docs_and_readme() -> None:
    checked_paths = (
        SKILL_ROOT / "SKILL.md",
        SKILL_ROOT / "references" / "modes.md",
        SKILL_ROOT / "references" / "wake-hooks.md",
        REPO_ROOT / "README.md",
    )
    for path in checked_paths:
        text = path.read_text(encoding="utf-8")
        for pat in _STALE_SSE_PATTERNS:
            assert pat.search(text) is None, (
                f"Stale live/SSE reference ({pat.pattern}) found in {path.relative_to(REPO_ROOT)}"
            )


def test_chief_track_work_journal_readme_and_investigation_contracts() -> None:
    chief_skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    modes_doc = (SKILL_ROOT / "references" / "modes.md").read_text(encoding="utf-8")
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    investigation_skill = (REPO_ROOT / "skills" / "agent-session-investigation" / "SKILL.md").read_text(
        encoding="utf-8"
    )

    for token in (
        "scripts/chief_journal.py",
        "scripts/briefing_board.py",
        "scripts/setup_init.py",
        "--collect",
        "track-work",
        "ask-smart-questions",
        "[stale]",
        "[partial coverage]",
        "issue.mjs new decide",
        "issue.mjs answer",
        "maxTotalRounds",
    ):
        assert token in chief_skill, f"Missing {token!r} in chief-of-staff/SKILL.md"

    for token in (
        "ask-smart-questions",
        "track-work",
        "[stale]",
        "[partial coverage]",
        "chief_journal.py",
        "issue.mjs new decide",
        "issue.mjs answer",
        "Provider Headroom",
    ):
        assert token in modes_doc, f"Missing {token!r} in chief-of-staff/references/modes.md"

    for token in (
        "briefing_board.py --collect",
        "chief_journal.py",
        "gate_check.py",
        "safe_exec.py",
        "sync_manifests.py --check",
        "install.py --doctor",
        "track-work",
        "ask-smart-questions",
    ):
        assert token in readme, f"Missing {token!r} in README.md"

    for token in ("--tail-bytes", "--slice-lines", "--max-output-bytes", "untrusted_content_warning"):
        assert token in investigation_skill, f"Missing {token!r} in agent-session-investigation/SKILL.md"


def test_chief_docs_and_readme_anchors_resolve_on_disk() -> None:
    md_files = (
        REPO_ROOT / "README.md",
        SKILL_ROOT / "SKILL.md",
        *sorted((SKILL_ROOT / "references").rglob("*.md")),
    )
    for md_path in md_files:
        text = md_path.read_text(encoding="utf-8")
        for target, anchor in MARKDOWN_LINK_RE.findall(text):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if not target and not anchor:
                continue
            resolved = md_path if not target else (md_path.parent / target).resolve()
            assert resolved.exists(), f"Broken link {target!r} in {md_path.relative_to(REPO_ROOT)}"
            if anchor and resolved.suffix == ".md":
                target_anchors = _headings_and_anchors(resolved.read_text(encoding="utf-8"))
                assert anchor in target_anchors, (
                    f"Broken anchor #{anchor} for {target or md_path.name} in {md_path.relative_to(REPO_ROOT)}"
                )
