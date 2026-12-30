---
purpose: "Assess executable helpers, their side effects, and the least risky way to verify them."
---

# Script review

- Trace callers and inspect each script's interface, inputs, dependencies, outputs, exit codes, writes, and network calls. Check failure, retry, and partial-effect paths; a zero exit code alone need not prove the expected state. [Agent Skills specification](https://agentskills.io/specification#scripts)
- Verify the entrypoint's execution boundary before running unfamiliar content:
  - Inspect activation-time directives, hooks, and subprocesses as well as top-level scripts (some hosts execute dynamic context commands during activation before the model sees the skill).
  - Prefer a reviewed input fixture and a mock at the external action boundary; observe real outputs, writes, and failure states.
  - When the boundary cannot be enforced, report code-inspection evidence and which runtime claims remain open. [Claude Code dynamic context](https://code.claude.com/docs/en/skills#inject-dynamic-context) · [OpenAI skill security guidance](https://developers.openai.com/api/docs/guides/tools-skills) · [Anthropic agent eval methodology](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)
- Keep a helper only when it makes repeated or fragile work measurably more reliable; prefer existing project code or standard tools where sufficient. Exercise changed helpers directly on caller-visible inputs, outputs, errors, and side effects; require a tested consistency story for any command that retries a partial write. [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices#bundling-reusable-scripts) · [mgechev's practitioner guide](https://github.com/mgechev/skills-best-practices)

Sources checked 2026-12-12.
