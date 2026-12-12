---
purpose: "Distinguish portable skill behavior from host-specific capabilities, dependencies, and packaging rules."
---

# Portability

- Identify the hosts actually supported by the target. Resolve references from the package with portable relative links. Check runtime requirements such as interpreters, filename case, permissions, and expected working directory when they affect the workflow. Avoid creating dependencies between installation locations. [Agent Skills specification](https://agentskills.io/specification)
- Check each provider-specific field, invocation route, or capability against the intended host's documentation. A feature can be an intentional extension. Preserve its behavior unless changing it is in scope. A provider-specific constraint belongs with the branch that consumes it. [Codex skill authoring docs](https://learn.chatgpt.com/docs/build-skills) · [Gemini CLI Agent Skills](https://geminicli.com/docs/cli/skills/) · [VS Code Agent Skills](https://code.visualstudio.com/docs/agent-customization/agent-skills)
- Prefer a verified available capability with an explicit fallback. For example, use native discovery when available. When a user supplies a readable entrypoint path, inspect that copy directly. File-only access can still support review findings and a proposed patch. Keep any missing execution or verification capability visible.
- Record observed native discovery, native invocation, direct file use, and workflow results independently for each host. Test the same standalone runtime files against a separate fixture. Format conformance does not supply evidence of host behavior. [Agent Skills description evals](https://agentskills.io/skill-creation/optimizing-descriptions)

Sources checked 2026-12-12.
