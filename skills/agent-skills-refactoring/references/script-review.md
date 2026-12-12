---
purpose: "Assess executable helpers, their side effects, and the least risky way to verify them."
---

# Script review

- Trace where the script is called and inspect its interface, inputs, dependencies, outputs, exit codes, and writes or network calls. Check failure, retry, and partial effects if callers depend on them. A successful exit alone need not establish the expected output or state. [Agent Skills specification](https://agentskills.io/specification#scripts)
- Verify the entrypoint's execution boundary before running unfamiliar content. Inspect activation-time directives, hooks, and subprocesses as well as top-level scripts. Some hosts expand dynamic context by running commands during activation, before the model receives the skill. Prefer a reviewed input fixture and a mock at the external action boundary. Observe actual outputs, writes, and failure states. When the boundary cannot be enforced, report code-inspection evidence and which actual runtime claim remains open. [Claude Code dynamic context](https://code.claude.com/docs/en/skills#inject-dynamic-context) · [OpenAI skill security guidance](https://developers.openai.com/api/docs/guides/tools-skills) · [Anthropic agent eval methodology](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)
- Keep a helper when it makes repeated or fragile work measurably more reliable. Prefer existing project code for shared behavior. For a changed helper, exercise caller-visible inputs, outputs, errors, and side effects directly. A command that can retry a partial write needs a tested consistency story. A transformation already covered by a standard tool may need only the tool invocation and expected result. [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices#bundling-reusable-scripts) · [mgechev's practitioner guide](https://github.com/mgechev/skills-best-practices)

Sources checked 2026-12-12.
