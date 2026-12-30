---
purpose: "Distinguish portable skill behavior from host-specific capabilities, dependencies, and packaging rules."
---

# Portability

- Confirm which hosts the target supports. Resolve package references with portable relative links, check interpreter/case/permission/cwd requirements, and avoid dependencies between install locations. [Agent Skills specification](https://agentskills.io/specification)
- Verify provider-specific fields, routes, and capabilities against each host's docs. Preserve intentional extensions unless changing them is in scope; keep host-specific constraints with the branch that consumes them. [Codex skill authoring docs](https://learn.chatgpt.com/docs/build-skills) · [Gemini CLI Agent Skills](https://geminicli.com/docs/cli/skills/) · [VS Code Agent Skills](https://code.visualstudio.com/docs/agent-customization/agent-skills)
- Prefer a verified available capability with an explicit fallback (e.g., native discovery, else direct inspection of a user-supplied readable path). File-only access still supports findings and a proposed patch; keep missing execution or verification capabilities visible.
- Record native discovery, native invocation, direct file use, and workflow results separately per host. Test the same standalone runtime files against a separate fixture; format conformance alone does not prove host behavior. [Agent Skills description evals](https://agentskills.io/skill-creation/optimizing-descriptions)

Sources checked 2026-12-12.
