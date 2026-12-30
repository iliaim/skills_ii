from __future__ import annotations

import json
import re
from collections import deque
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
REGISTRY_PATH = REPO_ROOT / "tests" / "invariants_registry.json"
CORE_WORKFLOW_SKILLS = [
    "agent-communication",
    "agent-session-investigation",
    "chief-of-staff",
    "dispatch-workers",
    "orchestrate-agents",
]
MAX_ESTIMATED_TOKENS = 5000
MAX_REFERENCE_HOP_DEPTH = 2
NON_RUNTIME_LINK_DIRS = frozenset({"research", "tests", "evals"})
INV_ID_RE = re.compile(r"^INV-\d{2,}$")
_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_INLINE_CODE_RE = re.compile(r"(`+)([^`]|(?!\1)`)*?\1")
_MARKDOWN_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)>\s]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "#", "codex://", "conversation://", "file://")


def _strip_fenced_and_inline_code(markdown_text: str) -> str:
    kept_lines: list[str] = []
    active_fence: str | None = None
    for line in markdown_text.splitlines():
        if active_fence is None:
            match = _FENCE_OPEN_RE.match(line)
            if match:
                active_fence = match.group(1)
                kept_lines.append("")
                continue
            kept_lines.append(line)
        else:
            fence_char = active_fence[0]
            if re.match(rf"^[ \t]{{0,3}}{re.escape(fence_char)}{{{len(active_fence)},}}[ \t]*$", line):
                active_fence = None
            kept_lines.append("")
    joined = "\n".join(kept_lines)
    return _INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), joined)


def _parse_frontmatter(markdown_text: str) -> dict[str, str]:
    lines = markdown_text.splitlines()
    assert lines and lines[0].strip() == "---", "SKILL.md must start with YAML frontmatter delimiter '---'"
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    assert end_idx is not None, "SKILL.md frontmatter missing closing '---'"

    fields: dict[str, str] = {}
    current_key: str | None = None
    for raw_line in lines[1:end_idx]:
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line[0].isspace() and current_key is not None:
            fields[current_key] = f"{fields[current_key]} {raw_line.strip()}".strip()
            continue
        assert ":" in raw_line, f"Malformed frontmatter line: {raw_line!r}"
        key, value = raw_line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        fields[key] = value
        current_key = key
    return fields


def compute_reference_hops(skill_dir: Path) -> dict[Path, int | None]:
    """Compute shortest relative-Markdown-link hop distance from SKILL.md to each references/**/*.md file."""
    skill_root = skill_dir.resolve()
    skill_md = (skill_root / "SKILL.md").resolve()
    refs_dir = skill_root / "references"
    if not refs_dir.is_dir():
        return {}

    dist: dict[Path, int] = {skill_md: 0}
    queue: deque[Path] = deque([skill_md])
    while queue:
        current = queue.popleft()
        cur_depth = dist[current]
        scrubbed = _strip_fenced_and_inline_code(current.read_text(encoding="utf-8"))
        for match in _MARKDOWN_LINK_RE.finditer(scrubbed):
            raw_target = match.group(1).strip()
            if not raw_target or raw_target.startswith(_EXTERNAL_SCHEMES):
                continue
            rel_part = raw_target.split("#", 1)[0].split("?", 1)[0]
            if not rel_part:
                continue
            candidate = (current.parent / rel_part).resolve()
            if (
                candidate.is_file()
                and candidate.suffix == ".md"
                and candidate.is_relative_to(skill_root)
                and candidate not in dist
            ):
                dist[candidate] = cur_depth + 1
                queue.append(candidate)

    results: dict[Path, int | None] = {}
    for ref_file in sorted(refs_dir.rglob("*.md")):
        resolved_ref = ref_file.resolve()
        results[ref_file.relative_to(skill_dir)] = dist.get(resolved_ref)
    return results


def test_invariants_registry_schema_unique_ids_and_existing_owners() -> None:
    assert REGISTRY_PATH.is_file(), f"Missing invariant registry: {REGISTRY_PATH}"
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert data.get("version") == 1
    invariants = data.get("invariants")
    assert isinstance(invariants, list) and len(invariants) >= 16

    repo_resolved = REPO_ROOT.resolve()
    seen_ids: set[str] = set()
    for entry in invariants:
        assert isinstance(entry, dict)
        for required_key in ("id", "category", "owner", "summary", "enforced_by"):
            assert required_key in entry, f"Invariant missing {required_key!r}: {entry}"

        inv_id = entry["id"]
        assert isinstance(inv_id, str) and INV_ID_RE.match(inv_id), f"Invalid invariant ID: {inv_id!r}"
        assert inv_id not in seen_ids, f"Duplicate invariant ID: {inv_id}"
        seen_ids.add(inv_id)

        assert isinstance(entry["category"], str) and entry["category"].strip()
        assert isinstance(entry["summary"], str) and entry["summary"].strip()

        owner = entry["owner"]
        assert isinstance(owner, str) and owner.startswith("skills/") and owner.endswith(".md"), (
            f"{inv_id}: owner must be a single canonical Markdown file under skills/, got {owner!r}"
        )
        assert ".." not in Path(owner).parts, f"{inv_id}: owner must not contain '..': {owner!r}"
        owner_path = REPO_ROOT / owner
        assert owner_path.is_file(), f"{inv_id}: owner file does not exist on disk: {owner}"
        assert owner_path.resolve().is_relative_to(repo_resolved), f"{inv_id}: owner escapes repo: {owner}"

        # Symbolic enforcement metadata; verify every path exists and stays inside repo.
        enforced_by = entry["enforced_by"]
        assert isinstance(enforced_by, list) and len(enforced_by) >= 1, (
            f"{inv_id}: enforced_by must be a non-empty list of symbolic repo paths"
        )
        for target in enforced_by:
            assert isinstance(target, str) and target.strip(), f"{inv_id}: empty enforced_by entry"
            assert not target.startswith("/") and ".." not in Path(target).parts, (
                f"{inv_id}: enforced_by must be a clean repo-relative path: {target!r}"
            )
            target_path = REPO_ROOT / target
            assert target_path.is_file() and target_path.resolve().is_relative_to(repo_resolved), (
                f"{inv_id}: enforced_by target missing on disk or escapes repo: {target}"
            )


def test_skill_frontmatter_and_upper_token_ceiling() -> None:
    skills_dir = REPO_ROOT / "skills"
    discovered = sorted(entry.name for entry in skills_dir.iterdir() if entry.is_dir())
    assert set(CORE_WORKFLOW_SKILLS).issubset(discovered)
    assert set(discovered) - set(CORE_WORKFLOW_SKILLS) == {"agent-skills-refactoring"}

    for skill_name in discovered:
        skill_md = skills_dir / skill_name / "SKILL.md"
        assert skill_md.is_file(), f"Missing {skill_md}"
        text = skill_md.read_text(encoding="utf-8")

        frontmatter = _parse_frontmatter(text)
        assert frontmatter.get("name") == skill_name, f"{skill_name}: frontmatter name mismatch"
        assert frontmatter.get("license") == "MIT", f"{skill_name}: expected license MIT"
        description = frontmatter.get("description", "")
        assert 1 <= len(description) <= 1024, (
            f"{skill_name}: description length {len(description)} out of valid range 1..1024"
        )

        estimated_tokens = len(text) // 4
        assert estimated_tokens <= MAX_ESTIMATED_TOKENS, (
            f"{skill_name}: SKILL.md estimated tokens {estimated_tokens} exceeds hard ceiling {MAX_ESTIMATED_TOKENS}"
        )


def test_reference_hop_depth_at_most_two(tmp_path: Path) -> None:
    # Verify helper detects unreachable and >2-hop references while ignoring fenced code and research/.
    sample_skill = tmp_path / "demo-skill"
    (sample_skill / "references" / "nested").mkdir(parents=True)
    (sample_skill / "research").mkdir(parents=True)
    (sample_skill / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo.\nlicense: MIT\n---\n"
        "[hop1](references/a.md)\n"
        "```markdown\n[ignored](references/orphan.md)\n```\n",
        encoding="utf-8",
    )
    (sample_skill / "references" / "a.md").write_text("[hop2](nested/b.md)\n", encoding="utf-8")
    (sample_skill / "references" / "nested" / "b.md").write_text("[hop3](c.md)\n", encoding="utf-8")
    (sample_skill / "references" / "nested" / "c.md").write_text("too deep\n", encoding="utf-8")
    (sample_skill / "references" / "orphan.md").write_text("unreachable\n", encoding="utf-8")
    (sample_skill / "research" / "archive.md").write_text("archival note excluded\n", encoding="utf-8")

    sample_hops = compute_reference_hops(sample_skill)
    assert sample_hops[Path("references/a.md")] == 1
    assert sample_hops[Path("references/nested/b.md")] == 2
    assert sample_hops[Path("references/nested/c.md")] == 3
    assert sample_hops[Path("references/orphan.md")] is None
    assert Path("research/archive.md") not in sample_hops

    # Verify all discovered skills' references/**/*.md (including agent-skills-refactoring) are reachable in <= 2 hops.
    skills_dir = REPO_ROOT / "skills"
    discovered = sorted(entry.name for entry in skills_dir.iterdir() if entry.is_dir())
    violations: list[str] = []
    for skill_name in discovered:
        skill_dir = skills_dir / skill_name
        hops = compute_reference_hops(skill_dir)
        for rel_ref, depth in hops.items():
            if depth is None:
                violations.append(f"{skill_name}/{rel_ref}: unreachable from SKILL.md")
            elif depth > MAX_REFERENCE_HOP_DEPTH:
                violations.append(
                    f"{skill_name}/{rel_ref}: hop depth {depth} exceeds max {MAX_REFERENCE_HOP_DEPTH}"
                )
    assert not violations, "Reference hop-depth violations:\n" + "\n".join(violations)


def find_non_runtime_markdown_links(skill_dir: Path, *, repo_root: Path = REPO_ROOT) -> list[str]:
    """Return violations for relative Markdown links from runtime docs into research/, tests/, or evals/."""
    skill_root = skill_dir.resolve()
    repo_resolved = repo_root.resolve()
    runtime_files = [skill_root / "SKILL.md"]
    refs_dir = skill_root / "references"
    if refs_dir.is_dir():
        runtime_files.extend(sorted(refs_dir.rglob("*.md")))

    violations: list[str] = []
    for md_file in runtime_files:
        if not md_file.is_file():
            continue
        scrubbed = _strip_fenced_and_inline_code(md_file.read_text(encoding="utf-8"))
        for match in _MARKDOWN_LINK_RE.finditer(scrubbed):
            raw_target = match.group(1).strip()
            if not raw_target or raw_target.startswith(_EXTERNAL_SCHEMES):
                continue
            rel_part = raw_target.split("#", 1)[0].split("?", 1)[0]
            if not rel_part:
                continue

            raw_hits = [part for part in Path(rel_part).parts if part in NON_RUNTIME_LINK_DIRS]
            resolved = (md_file.parent / rel_part).resolve()
            resolved_hits: list[str] = []
            if resolved.is_relative_to(repo_resolved):
                resolved_hits = [
                    part for part in resolved.relative_to(repo_resolved).parts if part in NON_RUNTIME_LINK_DIRS
                ]

            if raw_hits or resolved_hits:
                rel_source = md_file.relative_to(skill_root)
                violations.append(f"{skill_dir.name}/{rel_source}: non-runtime link target {raw_target!r}")
    return violations


def test_runtime_markdown_links_exclude_non_runtime_dirs(tmp_path: Path) -> None:
    # Verify helper flags links into research/, tests/, and evals/ while allowing runtime links and code blocks.
    fake_repo = tmp_path / "repo"
    sample_skill = fake_repo / "skills" / "demo-skill"
    (sample_skill / "references" / "providers").mkdir(parents=True)
    (sample_skill / "scripts").mkdir(parents=True)
    (sample_skill / "research").mkdir(parents=True)
    (fake_repo / "tests").mkdir(parents=True)
    (fake_repo / "evals").mkdir(parents=True)

    (sample_skill / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Demo.\nlicense: MIT\n---\n"
        "[ok-ref](references/contract.md)\n"
        "[bad-evals](../../evals/case.md)\n"
        "`[inline-ignored](research/design.md)`\n"
        "```markdown\n[fenced-ignored](../../tests/test_example.py)\n```\n",
        encoding="utf-8",
    )
    (sample_skill / "references" / "contract.md").write_text(
        "[ok-script](../scripts/tool.py)\n"
        "[bad-research](../research/design.md#section)\n",
        encoding="utf-8",
    )
    (sample_skill / "references" / "providers" / "codex.md").write_text(
        "[ok-parent](../contract.md)\n"
        "[bad-tests](../../../../tests/test_example.py)\n",
        encoding="utf-8",
    )
    (sample_skill / "scripts" / "tool.py").write_text("# ok\n", encoding="utf-8")
    (sample_skill / "research" / "design.md").write_text("# non-runtime\n", encoding="utf-8")
    (fake_repo / "tests" / "test_example.py").write_text("# non-runtime\n", encoding="utf-8")
    (fake_repo / "evals" / "case.md").write_text("# non-runtime\n", encoding="utf-8")

    sample_violations = find_non_runtime_markdown_links(sample_skill, repo_root=fake_repo)
    assert sample_violations == [
        "demo-skill/SKILL.md: non-runtime link target '../../evals/case.md'",
        "demo-skill/references/contract.md: non-runtime link target '../research/design.md#section'",
        "demo-skill/references/providers/codex.md: non-runtime link target '../../../../tests/test_example.py'",
    ]

    # Verify all discovered skills (including agent-skills-refactoring) keep runtime markdown links self-contained.
    skills_dir = REPO_ROOT / "skills"
    violations: list[str] = []
    for skill_dir in sorted(entry for entry in skills_dir.iterdir() if entry.is_dir()):
        violations.extend(find_non_runtime_markdown_links(skill_dir, repo_root=REPO_ROOT))
    assert not violations, "Non-runtime markdown link violations:\n" + "\n".join(violations)
