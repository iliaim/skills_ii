---
purpose: "Evaluate portable frontmatter, activation boundaries, and overlap with nearby skills."
---

# Discovery

- Check intended host and package identity before editing metadata; apply host extensions per host contract.
  - Open format requires YAML frontmatter at the start of `SKILL.md`: `name` (1–64 chars, matches directory, lowercase letters/digits/single internal hyphens) and nonempty `description` (≤1,024 chars).
  - Optional fields: `license`, `compatibility` (1–500 chars), string-to-string `metadata` map, and experimental space-separated `allowed-tools`. [Agent Skills specification](https://agentskills.io/specification#frontmatter)
- Treat `description` as the discovery surface:
  - Front-load the actual work, target, and triggering requests using real user terms (“Audits existing skills for activation and structure problems”, not “Helps with agents and best practices”).
  - Add a short boundary only when a realistic neighboring request would collide. [Optimizing skill descriptions](https://agentskills.io/skill-creation/optimizing-descriptions) · [AWS DevOps Agent guidance](https://aws.amazon.com/blogs/mt/best-practices-for-writing-aws-devops-agent-skills/)
- Change a misleading description when the supported trigger set is clear. Check names, paths, installed aliases, callers, and nearby descriptions before proposing a rename or expanded scope; treat those as behavior changes. [Claude authoring guidance](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices)
- Test discovery through the real activation route:
  - First confirm the intended copy wins host precedence, is registered, and is eligible for the invocation mode (including workspace trust and implicit-invocation settings).
  - Run positive prompts and close near misses without naming the skill (after reviewing embedded execution); observe which entrypoint actually activated. Test explicit invocation separately.
  - Self-reported activation does not prove native discovery; record unavailable telemetry and repeat ambiguous results. [Agent Skills description evals](https://agentskills.io/skill-creation/optimizing-descriptions#testing-whether-a-description-triggers) · [Gemini CLI precedence](https://geminicli.com/docs/cli/skills/#precedence-and-aliases)

Sources checked 2026-12-12.
