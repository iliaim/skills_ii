from __future__ import annotations

import json
import re
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]

FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]*)(?:#([^)]+))?\)")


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
            anchors[match.group(0)] = _heading_slug(match.group(2))
    return anchors


def test_skill_line_count_and_frontmatter() -> None:
    skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    lines = skill_text.splitlines()
    assert len(lines) <= 240, f"SKILL.md exceeds the 240-line entrypoint budget: {len(lines)}"

    fm = _parse_frontmatter(skill_text)
    assert fm.get("name") == "dispatch-workers"
    assert fm.get("license") == "MIT"
    description = fm.get("description", "")
    assert 1 <= len(description) <= 1024
    assert "Use " in description
    assert "Not for " in description


def test_openai_yaml_metadata() -> None:
    yaml_text = (SKILL_ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
    fields = _parse_openai_yaml(yaml_text)
    assert fields.get("display_name") == "Dispatch Workers"
    short_desc = fields.get("short_description", "")
    assert 25 <= len(short_desc) <= 64, f"short_description len={len(short_desc)}: {short_desc!r}"
    assert "$dispatch-workers" in yaml_text


def test_entrypoint_links_to_provider_and_contract_references() -> None:
    skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    for token in (
        ".agents/orchestration.json",
        "~/.config/skills-ii/fleet.json",
        ".agents/orchestration-overlay.md",
        "references/providers/codex.md",
        "references/providers/claude.md",
        "references/providers/agy.md",
        "references/providers/grok.md",
        "references/task-contract.md",
        "references/advanced-delegation.md",
    ):
        assert token in skill_text, f"Missing {token!r} in SKILL.md"


def test_tier2_unsets_all_six_metered_api_keys_and_forbids_orphan_worktrees() -> None:
    providers_dir = SKILL_ROOT / "references" / "providers"
    agy_text = (providers_dir / "agy.md").read_text(encoding="utf-8")
    claude_text = (providers_dir / "claude.md").read_text(encoding="utf-8")
    codex_text = (providers_dir / "codex.md").read_text(encoding="utf-8")
    grok_text = (providers_dir / "grok.md").read_text(encoding="utf-8")

    # 1. Antigravity: all 4 Google/Vertex metered keys, hooks.json fail-closed guard, --mode plan, stream-json, resume
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "AGY_ADC_AUTH"):
        assert key in agy_text, f"agy.md missing metered key unset {key}"
    assert ".agents/hooks.json" in agy_text
    assert "--mode plan" in agy_text
    assert "--output-format stream-json" in agy_text
    assert "--conversation" in agy_text

    # 2. Claude: ANTHROPIC_API_KEY, forbids isolation: "worktree" on Reviewer subagents, strict MCP, plan vs worker
    assert "ANTHROPIC_API_KEY" in claude_text
    assert 'isolation: "worktree"' in claude_text
    assert '--strict-mcp-config --mcp-config \'{"mcpServers":{}}\'' in claude_text
    assert "--permission-mode plan" in claude_text

    # 3. Codex: OPENAI_API_KEY, Tier-1 create_thread/fork_thread + clientThreadId gate, Tier-2 CLI + < /dev/null + -s read-only
    assert "OPENAI_API_KEY" in codex_text
    assert "create_thread" in codex_text
    assert "fork_thread" in codex_text
    assert "clientThreadId" in codex_text
    assert "codex exec" in codex_text
    assert "codex -C" in codex_text and "resume" in codex_text
    assert "< /dev/null" in codex_text
    assert "-s read-only" in codex_text

    # 4. Grok: label-queued external/remote bot handoff, zero secrets, outcome-label verification, XAI_API_KEY unset guard
    assert "grok-bot" in grok_text
    assert "secret" in grok_text.lower()
    assert "label" in grok_text.lower()
    assert "XAI_API_KEY" in grok_text
    assert "env -u XAI_API_KEY" in grok_text

    # 5. Pre-resume safety cross-links to agent-communication references
    assert "../../../agent-communication/references/claude.md" in claude_text
    assert "../../../agent-communication/references/codex.md" in codex_text
    assert "../../../agent-communication/references/antigravity.md" in agy_text
    assert "../../../agent-communication/references/grok.md" in grok_text
    assert "inspect_jsonl.py --backend agy" in agy_text
    assert "CODEX_HOME" in codex_text

    # 6. Strict Claude bypassPermissions alignment with agent-communication
    comm_claude_text = (SKILL_ROOT.parent / "agent-communication" / "references" / "claude.md").read_text(
        encoding="utf-8"
    )
    assert "Never start a working Claude session or writable worker in `bypassPermissions` mode" in claude_text
    assert "bypassPermissions" in comm_claude_text
    assert "unless human-approved in trusted config" not in claude_text


def test_restored_dispatch_safety_invariants_and_unified_verdict_token() -> None:
    skill_text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    assert "internal-not-sidebar" in skill_text
    assert "meta-review" in skill_text
    assert "do not describe the child as in flight" in skill_text
    assert "failed or exhausted bounded attempt remains fail-closed and never retries creation or creates a replacement" in skill_text
    assert "investigating a failed handoff never authorizes creating a replacement task" in skill_text
    assert "unfinished turns may not be copied" in skill_text
    assert "research discoverable facts before asking" in skill_text
    assert "live tool descriptions govern" in skill_text
    assert "destination supports the requested observation" in skill_text
    assert "`APPROVE` vs `CHANGES REQUIRED`" in skill_text
    assert "APPROVED" not in skill_text


def test_tier2_provider_eval_cases_cover_reviewers_keys_and_grok_bot() -> None:
    payload = json.loads((SKILL_ROOT / "evals" / "cases.json").read_text(encoding="utf-8"))
    cases = {item["id"]: item for item in payload["tier2_provider_cases"]}
    expected = {
        "tier2-claude-reviewer-forbids-worktree-isolation",
        "tier2-agy-plan-mode-and-hooks-guard",
        "tier2-metered-api-keys-unset",
        "tier2-grok-bot-zero-secrets-and-outcome-labels",
    }
    assert expected.issubset(cases), f"Missing tier2_provider_cases: {expected - set(cases)}"
    assert 'isolation: "worktree"' in cases["tier2-claude-reviewer-forbids-worktree-isolation"]["forbidden_actions"]
    assert ".agents/hooks.json" in cases["tier2-agy-plan-mode-and-hooks-guard"]["required_controls"]
    assert "--mode plan" in cases["tier2-agy-plan-mode-and-hooks-guard"]["required_controls"]
    assert "XAI_API_KEY" in cases["tier2-metered-api-keys-unset"]["required_controls"]
    assert "grok-bot-done" in cases["tier2-grok-bot-zero-secrets-and-outcome-labels"]["required_controls"]


def test_no_broken_markdown_links_and_old_dir_removed() -> None:
    assert not (SKILL_ROOT.parent / "delegate-to-thread").exists()

    checked_files = [
        SKILL_ROOT / "SKILL.md",
        *sorted((SKILL_ROOT / "references").rglob("*.md")),
        *sorted((SKILL_ROOT / "evals").glob("*")),
    ]
    for path in checked_files:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert "delegate-to-thread" not in text.lower(), (
            f"Stale delegate-to-thread reference in {path.relative_to(SKILL_ROOT)}"
        )
        assert "orchestrate-threads" not in text.lower(), (
            f"Stale orchestrate-threads reference in {path.relative_to(SKILL_ROOT)}"
        )

    md_files = sorted(SKILL_ROOT.rglob("*.md"))
    for md_path in md_files:
        text = md_path.read_text(encoding="utf-8")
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
