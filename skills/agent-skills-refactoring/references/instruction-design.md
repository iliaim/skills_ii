---
purpose: "Improve workflow instructions, defaults, examples, and output guidance using observed failure modes."
---

# Instruction design

- Trace a real request to its outcome; keep domain facts, edge cases, and operator choices that change decisions. Turn vague rules into an observable condition → next action (e.g., retryable timeout → one bounded retry; unknown write outcome → inspect state before retrying). [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices)
- Keep one owner for each rule. Before deleting or consolidating duplicates, verify whether wording sets distinct scope, precedence, exceptions, or permission. Resolve from evidence; leave conflicting branches untouched when a material user decision is required.
- Give a default and a relevant fallback:
  - Specify exact steps where sequencing, permissions, or side effects are fragile; elsewhere state the outcome and allow equivalent methods.
  - Add short examples only for genuine ambiguity, and use reusable templates for exact or complex output shapes. [Claude authoring guidance](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices) · [mgechev's practitioner guide](https://github.com/mgechev/skills-best-practices)
- Isolate details that age independently (e.g., host parameters) behind the decision or authoritative source that uses them. Simplify a stable procedure before adding abstractions, dependencies, or modes; split a module only when responsibilities have distinct readers or change independently. [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices#design-coherent-units) · [AWS DevOps Agent guidance](https://aws.amazon.com/blogs/mt/best-practices-for-writing-aws-devops-agent-skills/)

Sources checked 2026-12-12.
