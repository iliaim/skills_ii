---
purpose: "Compare original and candidate behavior using fixed checks and evidence that matches the edit."
---

# Regression evals

1. Define the smallest representative checks before editing, using the original as baseline:
   - Cover a routine case, relevant edges, and existing negative/safety paths.
   - For approval-gated effects, include a negative check for withheld approval and a passing check for the approved path.
   - For discovery, test positive and close near-miss prompts through the real trigger route. [Agent Skills evaluation guidance](https://agentskills.io/skill-creation/evaluating-skills) · [Description evals](https://agentskills.io/skill-creation/optimizing-descriptions)
2. Use a disposable candidate for edits affecting activation, rule visibility, decision logic, output contracts, or side effects:
   - Hold prompt, sanitized inputs, settings, capabilities, and fixed assertions steady across fresh runs.
   - Give graders observable outputs, mock state, required ordering, and delivered read ranges; keep expected answers out of evaluated context.
   - Confirm one plausible regression fails for the intended reason before trusting a new check. [Anthropic agent eval methodology](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) · [SkillsBench](https://arxiv.org/abs/2602.12670)
3. Bind every passing result to the canonical destination, captured source, candidate diff, and material callers/config consumed (recording versions or hashes where practical). Any change to candidate, destination, or material input requires rerunning affected checks; a separate precheck cannot protect a shared file changed between check and write, so use a guarded or isolated apply path.
4. Distinguish verification outcomes clearly:
   - **Preservation:** requires a passing baseline and passing candidate for the behavior at issue.
   - **Authorized correction:** document the expected baseline failure and passing candidate.
   - Report contradictory baseline behavior, candidate failure, missing observations, and harness errors separately. Repeat noisy or high-impact cases as needed; treat planned-action or synthetic runs strictly as evidence for what they actually observed. [Agent Skills evaluation guidance](https://agentskills.io/skill-creation/evaluating-skills#grading-outputs)

Sources checked 2026-12-12.
