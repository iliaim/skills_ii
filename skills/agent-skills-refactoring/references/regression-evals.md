---
purpose: "Compare original and candidate behavior using fixed checks and evidence that matches the edit."
---

# Regression evals

1. Pick the smallest representative cases for affected behavior. Use the original as the baseline. Cover a routine case, relevant edge conditions, and existing negative or safety paths. For discovery, test positive and close near-miss prompts through the real trigger route. Write the checks before edits. [Agent Skills evaluation guidance](https://agentskills.io/skill-creation/evaluating-skills) · [Description evals](https://agentskills.io/skill-creation/optimizing-descriptions)
2. Hold the prompt, sanitized inputs, settings, capabilities, and assertions steady across fresh runs. Give graders access to observable outputs, mock state, required ordering, and delivered read ranges. Keep expected answers out of the evaluated context. Make one plausible regression fail for the intended reason before trusting a new check. [Anthropic agent eval methodology](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) · [SkillsBench](https://arxiv.org/abs/2602.12670)
3. Tie each result to the canonical destination, captured source, candidate diff, and material callers or configuration that the check consumed. Record versions or hashes where practical. A changed candidate, destination, or material input requires the affected check again. A separate precheck cannot protect a shared file changed between check and write. Use the entrypoint's guarded or isolated apply path.
4. For preservation, require a passing baseline and candidate for the behavior at issue. For an authorized correction, document the expected baseline failure and passing candidate. Record contradictory baseline behavior, candidate failure, missing observations, and harness errors distinctly. Repeat noisy or high-impact cases as needed. Treat a planned action or synthetic run as evidence only for the action decision or modeled behavior that it actually observed. [Agent Skills evaluation guidance](https://agentskills.io/skill-creation/evaluating-skills#grading-outputs)

Sources checked 2026-12-12.
