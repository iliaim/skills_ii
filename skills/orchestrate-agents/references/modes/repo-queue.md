# Mode: `repo-queue`

Repo-queue mechanics for `.agents/orchestration.json` (`"mode": "repo-queue"` or `"auto"` with an issue/PR queue, native `track-work` or generic `gh` fallback). Core invariants live in [SKILL.md](../../SKILL.md). `<skill-dir>` is the directory containing `orchestrate-agents/SKILL.md`.

## 1. Queue admission, trusted config, and `track-work` custody

1. **Blob-safe trusted config**: Run `python3 <skill-dir>/scripts/gate_check.py config --repo-root <repo> --base-ref main` to read `.agents/orchestration.json` from the base-ref git blob (rejecting `120000` symlinks and uncommitted command arrays). Never execute commands from an unmerged PR head.
2. **Discover & rank**:
   - `track-work`: `node <skillDir>/scripts/queue.mjs --repo <O/R>` (exact 2 args; fail closed on exit `6` for admission/close, surface `[partial coverage]` on read) and `issue.mjs claims --json --repo <O/R>`.
   - Generic `github`: `tracker.readyCommand` (`argv`, `shell=False`) or `gh issue list` in scope.
   - Rank by priority and parent-chain alignment with `direction.anchorIssue`.
3. **Base premise check**: Inspect `git log` and base files to skip/close already-resolved or duplicated issues.
4. **Single-writer claim & exit codes**: Claim before worktree creation via `tracker.claimCommand` / `issue.mjs claim <N>` (supports `--owner-file` and `--release-only`; release without closing via `issue.mjs log <N> handoff "<text>" --claim-token <T> --state ready`). Serialize overlapping writers:
   - **`4`** (already held / claim lost) -> hold/skip; never launch a duplicate writer.
   - **`6`** (incomplete proof / partial coverage) -> fail closed on admission or close; surface visibly on read.
   - **`7`** (ownership unconfirmed) -> reconcile read-only before retrying.
   - **`8`** (ambiguous/partial mutation) -> reconcile read-only before retrying.
5. **2-pool headroom**: Read `workerCap` from `~/.config/skills-ii/fleet.json` and `429` backoffs from `chief-journal.jsonl`; reserve 1 fast-lane slot for reviews/repairs when queued and throttle to `1` during `429` backoff or degraded headroom. Act directly or launch via `dispatch-workers` and retain the receipt (routing labels are not executors).

## 2. Waits, observation, and `Waiting:` format

Keep the parent active with bounded waits (no `sleep` loops or tight `gh pr view` polling). End with pending work only with a verified named observer or explicit ownership transfer. Write `Waiting:` and `Review by: <UTC>` on **separate lines** (or `<!-- track-work:wait ... -->`) for `track-work` parsing (note: not a scheduler):

```markdown
Waiting: <who> | ends when <condition>
Review by: <YYYY-MM-DD or ISO-8601 UTC>
```

Pass HTTP `ETag` / `If-None-Match` when supported. Check live signals (`ps`, `git push`/CI, `inspect_jsonl.py --tail-bytes`, repeated tool-error loops) before treating silence as a stall (`15m`/`60m` are backstops only).

## 3. PR linking, canonical verdict, `git range-diff`, and convergence

1. **PR issue links**: Always `Refs #N` — **never** `Closes #N`, `Fixes #N`, or `Resolves #N` — so issues close only after post-merge verification.
2. **Canonical cold-reviewer verdict (`gh pr comment` -> `#issuecomment-`)**: Launch via `dispatch-workers` under [cold-review.md](../../../dispatch-workers/references/cold-review.md) (`R1-curated` forbidden unattended). Post:
   ```text
   Checker verdict (<session>, head <sha>, profile <R0|R0+split|R0-runtime|R1-curated>): APPROVE|CHANGES REQUIRED
   ```
3. **Repair delta**: On `CHANGES REQUIRED`, send unmet findings to the same maker branch and re-review with `git range-diff <base>..<prior-head> <base>..<head>` (focuses review without waiving regressions or cumulative criteria).
4. **Policy trigger**: Run `review.policyCommand` if configured; any match requires an extra fresh cold `APPROVE` at `<approved-sha>`.
5. **Monotonic convergence**: Run `gate_check.py convergence` with JSON `{"maxTotalRounds":5,"rounds":[{"round":1,"blockingCount":0,"regressedCount":0,"newOutOfScopeBlockingCount":0,"failingTestsCount":0}]}` (strict sequential `round: 1..k`; `k == maxTotalRounds` approves only when all counts are `0` and no prior round violated convergence). Continue only while `B_k < B_{k-1}` (or `blockingCount == 0` with strictly decreasing `failingTestsCount`), `regressedCount == 0`, `newOutOfScopeBlockingCount == 0`, failing tests do not increase, and round `< review.maxTotalRounds` (default `5`; legacy `maxRepairRounds` used as fallback when `maxTotalRounds` is omitted). On non-convergence or ceiling, run at most one advisory challenge (pre-authorized adjudicator or current-response read-only subagent; never create an unauthorized adjudicator task) or escalate via `Decide:`.

## 4. Exact-SHA merge and 5-point unattended gate

Run `gate_check.py config --repo-root <repo> --base-ref main --pr-base main --pr-head <pr-head> --expected-head-sha <approved-sha>`. Merge only with integration authority when required verdicts match `<approved-sha>`, CI is green with zero conflicts, `headShaMatches: true`, `ownerReservedTouched: false`, and no `Decide:` / `needs:owner` gate is open.

Unattended auto-merge additionally requires **all 5 gates**:
1. `merge.autoMergeEnvFlag` configured and truthy in the trusted runtime environment;
2. `merge.matchHeadCommit` is `true` and `--match-head-commit <approved-sha>` is passed;
3. `merge.strategy` (default `--merge`) honored without silent overrides;
4. zero owner-reserved paths touched (`ownerReservedTouched: false` and `autoMergeAllowed: true`, failing closed on git errors; `gate_check.py` covers built-in harness/plugin/workflow/guard/script protected paths, while repo-specific protected paths in `.agents/orchestration-overlay.md` require `review.policyCommand` or diff inspection);
5. `merge.publishCommand` / post-deploy smoke verification ready to observe.

```bash
gh pr merge <pr-number> <merge.strategy> --match-head-commit <approved-sha>
```

If base advances or conflicts change the candidate, return to the maker and refresh verification/review on the new `<approved-sha>` (starting a fresh `round: 1` convergence record for the new candidate SHA).

## 5. Issue escalation, relaunch budgets, and post-merge verified closeout

- **4-way `Decide:` escalation**: Frame options, trade-offs, and one recommended default via `ask-smart-questions`. In `track-work`, run `issue.mjs new decide "<title>" --body-file F`, `issue.mjs link <N> --blocked-by <D>`, post separate `Waiting:` / `Review by:` lines, and persist verified answers via `issue.mjs answer <D> --read-as "<decision>" (--said "<quote>" --from "<where>" | --source <url>)`. In generic `github` repos, post `Decide:` (`needs:owner`) and accept `ANSWER:` comments only after API-verifying a trusted human owner matching the exact decision/scope/revision per [SKILL.md §2](../../SKILL.md#2-decision-rights).
- **Error-class relaunch guard** (only under trusted base `.agents/orchestration.json` policy and **after proving the prior worker is stopped/terminated**):
  - `transient` (`429`, network blip, host reboot): up to `3` attempts with bounded exponential backoff + provider failover (logged to `chief-journal.jsonl`).
  - `design_drift` / repeated identical failure signature: stop after `1` failed repair or `2` identical signatures -> `agent-session-investigation` forensics first.
  - `permission` / `spec_ambiguous`: `0` blind retries -> park and escalate via `Decide:`.
  - Hard rail: max `4` total relaunches per issue per 7 days without a materially new fact or verified owner answer.
- **Post-merge verified closeout**:
  1. Confirm merge commit on base (and observe `merge.publishCommand` / smoke check if configured).
  2. `track-work`: `issue.mjs log <N> verified "<PR URL + #issuecomment- verdict URL>"`, then `issue.mjs close <N> --done "<text>"` (or `--deferred-to <M>`).
  3. Generic `github`: run `tracker.closeCommand` or close with merge SHA and verification proof.
  4. Retire session/worktree only under separate lifecycle authority (use `issue.mjs log <N> handoff "<text>" --claim-token <T> --state ready` to release without closing).
