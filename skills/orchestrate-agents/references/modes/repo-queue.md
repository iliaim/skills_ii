# Mode: `repo-queue`

Repo-queue mechanics for `.agents/orchestration.json` (`"mode": "repo-queue"` or `"auto"` with an issue/PR queue, including native `track-work` integration with generic `gh` fallback). Shared tick, decision-rights, maker-checker, delivery, and recovery invariants live in [SKILL.md](../../SKILL.md); validate trusted base-checkout configuration via [scripts/gate_check.py](../../scripts/gate_check.py).

## 1. Queue admission, trusted config, and `track-work` custody

1. **Blob-safe trusted config**: Run `python3 <skill-dir>/scripts/gate_check.py config --repo-root <repo> --base-ref main` to read `.agents/orchestration.json` from the base-ref git blob (asserting mode `100644`/`100755`, rejecting `120000` git symlinks and uncommitted command arrays). Never execute commands read from an unmerged PR head.
2. **Discover & rank**:
   - In `track-work` repos (`tracker.kind == "track-work"`): run `node <skillDir>/scripts/queue.mjs --repo <O/R>` (exact 2 args; **fail closed on exit `6`** partial/unknown coverage for admission or closeout, and surface `[partial coverage]` visibly on read) and `issue.mjs claims --json --repo <O/R>`.
   - In generic `github` repos: run `tracker.readyCommand` (`argv`, `shell=False`) or `gh issue list` within declared scope.
   - Rank ready issues by priority and parent-chain alignment with `direction.anchorIssue`.
3. **Base premise check**: Inspect `git log` and base files to skip or close issues already resolved or duplicated by an open PR.
4. **Single-writer claim & `track-work` exit codes**:
   - Run `tracker.claimCommand` / `issue.mjs claim <N>` before spawning a worker (supporting `--owner-file` custody verification and `--release-only` when acquiring a protected claim requiring `--owner-file` for release; release custody without closing via `issue.mjs log <N> handoff "<text>" --claim-token <T> --state ready`); serialize overlapping writers per code area or shared resource.
   - Respect `track-work` exit codes strictly:
     - **`4`** (claim lost / already held) -> hold/skip immediately; never launch a duplicate writer.
     - **`6`** (incomplete proof or partial coverage) -> fail closed on admission or close; surface visibly on read.
     - **`7`** (claim ownership unconfirmed) -> do **NOT** retry blindly; reconcile read-only first.
     - **`8`** (mutation outcome ambiguous or partial) -> reconcile read-only before any retry.
5. **Stateless 2-pool headroom placement & start-not-forward**: Check per-provider `workerCap` in `~/.config/skills-ii/fleet.json` and recent `429` backoffs in `chief-journal.jsonl`. Reserve **1 fast-lane slot** for cold reviews and repair passes whenever reviewable PRs or repairs are queued, allocate remaining slots to new makers, and throttle concurrency to `1` during active `429` backoff or degraded host headroom. Act directly within authority or launch one eligible worker via `dispatch-workers` and keep the exact run receipt; a routing label is not an executor.

## 2. Active waits, verified external observation, and `Waiting:` format

- Keep the parent active with supported bounded waits while it owns the results; never run `sleep` loops or tight `gh pr view` polling inside a turn. Before ending with pending work, verify a named authorized scheduler/controller owns the exact issue/PR/task scope, next trigger/check, and terminal stop, or explicitly transfer ownership/report observation suspended.
- In `repo-queue` issue bodies and comments, write `Waiting:` and `Review by: <UTC>` on **separate lines** (or a structured `<!-- track-work:wait ... -->` block) so `track-work`'s `eligibility-core.mjs` parses `reviewBy` and computes `reviewDue` accurately (note: a `Waiting:` note does not schedule a check):

```markdown
Waiting: <who> | ends when <condition>
Review by: <YYYY-MM-DD or ISO-8601 UTC>
```

- When an existing observer supports conditional requests, pass HTTP `ETag` / `If-None-Match` headers (or event payloads) to reduce redundant retrieval; do not assume a quota or wake-up guarantee.
- **Signal-first stall detection**: Check live processes (`ps`), active `git push` / CI workflow runs, transcript `turn_state` (`inspect_jsonl.py --tail-bytes`), and repeated identical tool-error loops before treating a quiet worker as stalled or hung (`15m` / `60m` windows act only as backstops after live signals confirm zero active progress).

## 3. PR linking, canonical verdict, `git range-diff`, and monotonic convergence

1. **PR issue links (`Refs #N`, NEVER `Closes #N`)**: Every PR description MUST link its issue with `Refs #N` — **never** `Closes #N`, `Fixes #N`, or `Resolves #N` — so GitHub does not auto-close the issue before post-merge verification completes.
2. **Canonical cold-reviewer verdict via `gh pr comment` (`#issuecomment-`)**: When cold review is required by [the proportionate review rule](../../SKILL.md#3a-maker-and-checker), launch cold reviewers via `dispatch-workers` under profile `R0` (default), `R0+split` (Tier-2 empty-dir lookup), or `R0-runtime` (**`R1-curated` is FORBIDDEN in unattended `repo-queue` loops**). Post the verdict on the PR as an issue comment (`gh pr comment <pr>`) producing an `#issuecomment-<id>` URL with exact format:
   ```text
   Checker verdict (<session>, head <sha>, profile <R0|R0+split|R0-runtime|R1-curated>): APPROVE|CHANGES REQUIRED
   ```
3. **Repair delta audit**: On `CHANGES REQUIRED`, send only unmet findings to the maker on the same branch; on re-review, pass:
   `git range-diff <base>..<prior-head> <base>..<head>`
   so the checker verifies the repaired exact revision, relevant criteria, and scope drift. The delta focuses the review; it does not waive regressions or cumulative acceptance.
4. **Policy trigger**: Run `review.policyCommand` (if configured) on the PR diff; any match requires an extra fresh cold review (`APPROVE`) at the exact `<approved-sha>`.
5. **Monotonic convergence & hard backstop**: Evaluate repair rounds mechanically via [scripts/gate_check.py](../../scripts/gate_check.py) (`gate_check.py convergence`). Continue only when blocking findings strictly decrease (`B_k < B_{k-1}`), `regressedCount == 0`, `newOutOfScopeBlockingCount == 0`, failing tests do not increase, and round `< review.maxTotalRounds` (default `5`; `review.maxRepairRounds` remains supported for legacy configs). On non-convergence or ceiling, stop looping: run at most one advisory challenge using a pre-authorized adjudicator or a current-response read-only subagent—never create an unauthorized adjudicator task—or escalate via `Decide:`.

## 4. Exact-SHA merge and 5-point unattended gate

Run `gate_check.py config --repo-root <repo> --base-ref main --pr-base main --pr-head <pr-head> --expected-head-sha <approved-sha>` to confirm exact HEAD SHA parity and verify zero protected owner-reserved paths were touched (`.claude-plugin/`, `.codex-plugin/`, `.agents/plugins/`, `.github/workflows/`, `.agents/orchestration*`, `.agents/hooks.json`, `hooks.json`, `plugin.json`, `skills/chief-of-staff/scripts/chief_guard*`).

Merge only with integration authority when parent verification and required reviews (`Checker verdict (<session>, head <sha>, profile <R0|R0+split|R0-runtime>): APPROVE` and any `review.policyCommand` extra review) match the current PR head `<approved-sha>`, required CI checks are green with zero conflicts, `gate_check.py config` reports `headShaMatches: true` and `ownerReservedTouched: false`, and no `Decide:` / `needs:owner` gate is open. A changed head invalidates affected verification/review evidence.

For unattended auto-merge (no interactive human turn confirmation), **all 5 safety gates** must also hold:
1. `merge.autoMergeEnvFlag` is configured and explicitly truthy in the trusted runtime environment;
2. `merge.matchHeadCommit` is `true` and `--match-head-commit <approved-sha>` is passed;
3. `merge.strategy` (default `--merge`) is honored without silent squash/rebase overrides;
4. the diff touches zero owner-reserved categories (`gate_check.py config` confirms `ownerReservedTouched: false` and `autoMergeAllowed: true`, failing closed on any git error); and
5. `merge.publishCommand` / post-deploy smoke verification is ready to observe.

Execute the merge using the configured `<merge.strategy>` (default `--merge`) with exact-SHA protection:

```bash
gh pr merge <pr-number> <merge.strategy> --match-head-commit <approved-sha>   # default strategy: --merge
```

If base advanced or conflict resolution changes the candidate, return the repair to the maker and verify the new combined revision; refresh any required cold review on its exact `<approved-sha>` before merging.

## 5. Issue escalation, relaunch budgets, and post-merge verified closeout

- **4-way `Decide:` escalation**: Frame options, trade-offs, and one recommended default via `ask-smart-questions`. In `track-work` repos, open the decision issue with `issue.mjs new decide "<title>" --body-file F`, block the affected issue via `issue.mjs link <N> --blocked-by <D>`, post separate `Waiting:` and `Review by: <UTC>` lines, and record verified owner decisions with `issue.mjs answer <D> --read-as "<decision>" (--said "<quote>" --from "<where>" | --source <url>)`. In generic `github` repos, post `Decide:` options (apply `needs:owner`) with separate `Waiting:` and `Review by: <UTC>` lines and accept `ANSWER:` comments only after API verification of a trusted human owner and a match to the exact stream decision/scope/revision per [SKILL.md#2-decision-rights](../../SKILL.md#2-decision-rights); retain and reuse that provenance without granting new Chief-owned decisions.
- **Error-class-aware relaunch guard**: Interruption, claim transfer, and clean-branch relaunch apply only when explicitly authorized by trusted base-checkout `.agents/orchestration.json` policy and **after proving the prior worker is stopped/terminated** (zero concurrent-writer risk):
  - `transient` (`429`, network blip, host reboot): up to `3` attempts with bounded exponential backoff + provider failover (logged to `chief-journal.jsonl`).
  - `design_drift` / repeated identical failure signature: stop after `1` failed repair or `2` identical signatures -> require `agent-session-investigation` forensics before relaunch.
  - `permission` / `spec_ambiguous`: `0` blind retries -> immediately park and escalate via `Decide:`.
  - Hard safety rail: max `4` total relaunches per issue per 7 days without a materially new fact or verified owner answer.
- **Post-merge verified closeout**:
  1. Confirm the merge commit on base (and observe `merge.publishCommand` / post-deploy smoke check if configured).
  2. In `track-work` repos: run `issue.mjs log <N> verified "<summary linking merged PR URL + #issuecomment- verdict URL>"` followed by `issue.mjs close <N> --done "<text>"` (or `--deferred-to <M>` when follow-up verification is explicitly deferred).
  3. In generic `github` repos: run `tracker.closeCommand` or close the issue with the merge SHA and verification proof.
  4. Retire the maker session and remove its temporary worktree/branch only under separately granted lifecycle authority and the owning cleanup procedure (using `issue.mjs log <N> handoff "<text>" --claim-token <T> --state ready` if releasing custody without closing).
