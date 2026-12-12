---
purpose: "Choose where guidance belongs and test whether task paths read just enough context."
---

# Progressive disclosure

- Walk a common request and an applicable exceptional path from discovery to completion. Mark each fact or rule by the point where it changes the next action. Keep common decisions, scope, and early safety checks in the entrypoint. Put conditional detail at a direct link beside the condition that selects it. [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices#structure-large-skills-with-progressive-disclosure)
- Give each reference one coherent decision, a descriptive title, and enough local context to act. Combine small pieces that are consistently needed together. Split a file when its readers need different parts. A section index can help with a longer legacy file. A folder link or a stack of required cross-reference reads weakens routing. Treat size limits and suggested reference depth according to their source and host. [Agent Skills specification](https://agentskills.io/specification#progressive-disclosure) · [Claude authoring guidance](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices#avoid-deeply-nested-references)
- Prefer relative links and check both incoming links and the required path before removing or moving material. For example, optional annotated examples can move behind a named condition. An approval rule belongs where it is encountered before the write. A link opened afterward cannot carry the rule in time. [mgechev's practitioner guide](https://github.com/mgechev/skills-best-practices) · [AWS DevOps Agent guidance](https://aws.amazon.com/blogs/mt/best-practices-for-writing-aws-devops-agent-skills/)
- Compare required and unnecessary body reads on the same tasks. Start with headings or an index. Record sections or excerpts exposed to the model where observable. An inventory proves paths exist. Proving a path stayed unread needs coverage of all routes that could reveal its content. Measure outcome quality alongside reading cost. [Agent Skills evaluation guidance](https://agentskills.io/skill-creation/evaluating-skills) · [SkillsBench](https://arxiv.org/abs/2602.12670)

Sources checked 2026-12-12.
