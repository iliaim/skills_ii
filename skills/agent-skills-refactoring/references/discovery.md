---
purpose: "Evaluate portable frontmatter, activation boundaries, and overlap with nearby skills."
---

# Discovery

- Check the intended host and current package identity before editing metadata. The open format requires YAML frontmatter at the start of `SKILL.md`. Its `name` matches the directory, is 1–64 characters, and uses lowercase letters, digits, and single internal hyphens. The nonempty `description` is at most 1,024 characters. License, compatibility, metadata, and experimental allowed tools are optional. Apply host extensions according to their host contract. [Agent Skills specification](https://agentskills.io/specification#frontmatter)
- Read the description as the discovery surface. Front-load the actual work, who or what it operates on, and the requests that should activate it. Use a short boundary only when a realistic neighboring request would collide. Include domain terms users actually use. “Audits existing skills for activation and structure problems” is easier to route than “Helps with agents and best practices.” [Optimizing skill descriptions](https://agentskills.io/skill-creation/optimizing-descriptions) · [AWS DevOps Agent guidance](https://aws.amazon.com/blogs/mt/best-practices-for-writing-aws-devops-agent-skills/)
- Change a misleading description when the supported trigger set is clear. Check names, paths, installed aliases, callers, and nearby descriptions before proposing a rename or expanded scope. Treat those as behavior changes. [Claude authoring guidance](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/best-practices)
- Try realistic positive prompts and close near misses without naming the skill. Observe which entrypoint the host actually activated. Test explicit invocation independently. A successful response or self-reported activation is insufficient to establish native discovery. Record unavailable telemetry and repeat ambiguous results. [Agent Skills description evals](https://agentskills.io/skill-creation/optimizing-descriptions#testing-whether-a-description-triggers)

Sources checked 2026-12-12.
