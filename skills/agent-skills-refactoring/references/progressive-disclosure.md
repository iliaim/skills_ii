---
purpose: "Choose where guidance belongs and test whether task paths read just enough context."
---

# Progressive disclosure

- Walk both a common request and an exceptional path from discovery to completion:
  - Place each fact or rule at the point where it changes the next action.
  - Keep common decisions, scope, and early safety checks in `SKILL.md`; link conditional detail directly beside the condition that selects it. [Agent Skills authoring guidance](https://agentskills.io/skill-creation/best-practices#structure-large-skills-with-progressive-disclosure)
- Structure references for clean one-hop routing:
  - Give each reference one coherent decision, a descriptive title, and enough local context to act. Combine small pieces always needed together; split files when readers need different parts.
  - Use a section index only for a longer legacy file. Avoid folder links and stacks of cross-reference reads. Apply size/depth limits according to their source and host. [Agent Skills specification](https://agentskills.io/specification#progressive-disclosure) · [Claude authoring guidance](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices#avoid-deeply-nested-references)
- Use relative links and check both incoming links and required paths before moving or deleting material. Move optional examples behind a named condition; keep approval rules where encountered *before* the write (a post-write link arrives too late). [mgechev's practitioner guide](https://github.com/mgechev/skills-best-practices) · [AWS DevOps Agent guidance](https://aws.amazon.com/blogs/mt/best-practices-for-writing-aws-devops-agent-skills/)
- Measure required vs. unnecessary body reads alongside outcome quality:
  - Start with headings or an index; record sections or excerpts exposed to the model where observable.
  - An inventory proves paths exist; proving a path stayed unread requires covering every route that could reveal its content. [Agent Skills evaluation guidance](https://agentskills.io/skill-creation/evaluating-skills) · [SkillsBench](https://arxiv.org/abs/2602.12670)

Sources checked 2026-12-12.
