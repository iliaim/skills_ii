# Mode: `repo-queue`

Repo-queue mechanics for `.agents/orchestration.json` (`"mode": "repo-queue"` or `"auto"` with an issue/PR queue). Shared tick, decision-rights, maker-checker, delivery, and recovery invariants live in [SKILL.md](../../SKILL.md); read config and overlay only from the trusted base checkout (`main`).

## 1. Queue admission and direction ordering

1. **Discover & rank**: Run `tracker.readyCommand` (`argv`, `shell=False`) within declared scope and rank ready issues by priority and parent-chain alignment with `direction.anchorIssue`.
2. **Base premise check**: Inspect `git log` and base files to skip or close issues already resolved or duplicated by an open PR.
3. **Single-writer claim**: Run `tracker.claimCommand` before any direct write or worker launch; serialize overlapping writers per code area or shared resource.
4. **Headroom placement**: For delegated work, check applicable native/provider `workerCap` and leave headroom for review or repair; fleet placement applies only when using the configured fleet.
5. **Start, do not forward**: After queue admission, writer claim when required, and headroom check for delegation, act directly within authority or launch one eligible worker via `dispatch-workers` and keep the exact run receipt. A routing label helps choose a worker; it is not an executor or a requirement to wait for a particular agent.

## 2. Active waits and verified external observation

Keep the parent active with supported bounded waits while it owns the results; avoid `sleep` loops and tight unchanged `gh pr view` polling. A queue pause can record `Waiting: <who> | ends when <condition> | re-check <UTC>`, but that note does not schedule a check.

Before ending with pending work, verify a named authorized scheduler/controller owns the exact issue/PR/task scope, next trigger/check, and terminal stop, or explicitly transfer ownership/report observation suspended. Use supported event hooks or conditional requests (`ETag` / `If-None-Match`) to reduce redundant retrieval when the existing observer supports them; do not assume a quota or wake-up guarantee. Check active `git push`, CI, and exact worker state before diagnosing a stall.

## 3. PR review, `git range-diff`, and policy checks

1. **Verdict format**: When cold review is required by [the proportionate review rule](../../SKILL.md#3a-maker-and-checker), require:
   `Checker verdict (<session>, head <sha>): APPROVE|CHANGES REQUIRED`
2. **Repair delta audit**: On `CHANGES REQUIRED`, send only unmet findings to the maker on the same branch; on re-review, pass:
   `git range-diff <base>..<prior-head> <base>..<head>`
   so the checker verifies the repaired exact revision, relevant criteria, and scope drift. The delta focuses the review; it does not waive regressions or cumulative acceptance.
3. **Policy trigger**: Run `review.policyCommand` (if configured) on the PR diff; any match requires an extra fresh cold review (`APPROVE`) at the exact `<approved-sha>`.
4. **3-round cap & adjudicator boundary**: Stop repair loops after `review.maxRepairRounds` (default `3`); any round-3 advisory challenge must use a pre-authorized adjudicator or a current-response read-only subagent—never create an unauthorized adjudicator task.

## 4. Exact-SHA merge and 5-point unattended gate

Merge only with integration authority, parent verification and all required reviews bound to the current PR head `<approved-sha>`, required CI checks green on that revision, zero conflicts, and no unresolved `Decide:` / `needs:owner` gate. When cold review is required, `Checker verdict (<session>, head <sha>): APPROVE` must match that head. A changed head invalidates affected verification/review evidence.

For unattended auto-merge (no interactive human turn confirmation), **all 5 safety gates** must also hold:
1. `merge.autoMergeEnvFlag` is configured and explicitly truthy in the trusted runtime environment;
2. `merge.matchHeadCommit` is `true` and `--match-head-commit <approved-sha>` is passed;
3. `merge.strategy` (default `--merge`) is honored without silent squash/rebase overrides;
4. the diff touches zero owner-reserved categories; and
5. `merge.publishCommand` / post-deploy smoke verification is ready to observe.

Execute the merge using the configured `<merge.strategy>` (default `--merge`) with exact-SHA protection:

```bash
gh pr merge <pr-number> <merge.strategy> --match-head-commit <approved-sha>   # default strategy: --merge
```

If base advanced or conflict resolution changes the candidate, return the repair to the maker and verify the new combined revision; refresh any required cold review on its exact `<approved-sha>` before merging.

## 5. Issue escalation and post-merge closeout

- **Tracker escalations**: Post `Decide:` options on the issue/PR (apply `needs:owner` if used) with `Waiting: owner | ends when ANSWER: or Decide: received | re-check <UTC>`. Accept `ANSWER:` comments only after API verification of a trusted human owner and a match to the exact stream decision/scope/revision under [decision rights](../../SKILL.md#2-decision-rights). Retain and reuse that provenance; it grants no new Chief-owned decision or unrelated permission.
- **Autonomous relaunch guard**: Interruption, claim transfer, and clean-branch relaunch apply only when explicitly authorized by trusted base-checkout `.agents/orchestration.json` policy and after proving the prior worker is stopped/terminated (zero concurrent-writer risk); cap at max 2 relaunches per 7 days unless materially new evidence or a verified owner answer arrives.
- **Closeout sequence**: Confirm the merge commit on base (and `merge.publishCommand` if configured), run `tracker.closeCommand` or close the issue with the merge SHA + verification proof, then retire the maker and remove its temporary worktree/branch only under separately granted lifecycle authority and the owning cleanup procedure.
