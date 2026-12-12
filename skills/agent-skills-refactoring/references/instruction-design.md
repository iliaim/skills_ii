---
purpose: "Improve workflow instructions, defaults, examples, and output guidance using observed failure modes."
---

# Instruction design

- Trace a real request to its outcome. Keep domain facts, edge cases, and operator choices that change decisions. Turn vague instructions into an observable condition and a next action. For example, a retryable timeout can route to one bounded retry. An unknown result after a write calls for checking state first. [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices)
- Keep one owner for each rule. Before deleting or consolidating duplicates, check whether their wording sets different scope, precedence, exceptions, or permission. Resolve from documented intent and evidence. Leave a conflicting branch untouched when resolving it requires a material user decision.
- Give a default and a relevant fallback. Specify the steps closely where sequencing, permissions, or side effects are fragile. Elsewhere explain the outcome and leave room for equivalent methods. Short examples should clarify genuine ambiguity. Use reusable templates for exact or complex output shapes. [Claude authoring guidance](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices) · [mgechev's practitioner guide](https://github.com/mgechev/skills-best-practices)
- Isolate details that age on their own, such as current host parameters, behind a relevant decision or authoritative source. Simplify a stable procedure before proposing abstractions, new dependencies, or new modes. Add a module when the responsibilities have different readers or change independently. [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices#design-coherent-units) · [AWS DevOps Agent guidance](https://aws.amazon.com/blogs/mt/best-practices-for-writing-aws-devops-agent-skills/)

Sources checked 2026-12-12.
