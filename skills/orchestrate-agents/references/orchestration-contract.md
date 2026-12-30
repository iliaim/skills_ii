# Orchestration contract

Load only for asynchronous user-visible tasks, cross-turn recovery, machine-consumed dependency gates, or contested shared resources. Live tools govern capabilities and result shapes. [Dispatch workers](../../dispatch-workers/SKILL.md) owns one-child creation; [agent communication](../../agent-communication/SKILL.md) and its [message contract](../../agent-communication/references/message-contract.md) own existing-task messaging and reconciliation.

## Root contract and readiness

Define one root outcome: included scope and non-goals, shared authority/constraints, cumulative observable parent acceptance (behavior checks, not just "tests pass"), terminal success / input-required / no-progress stops, and bounded child outcomes mapped to root criteria. Child completion is evidence; no child completes the root.

Build a shallow acyclic dependency graph where each edge names one gate:
- `accepted_evidence`: verified upstream evidence suffices; or
- `available_artifact`: dependant needs integrated or readable work.

Dispatch only when every gate is open, destination/writer plans are safe, and limits permit. For durable or machine-consumed admission, record each edge:

```text
source_child_id
source_report_revision
source_report_identity_or_digest
source_artifact_revision_or_digest (or `not_applicable` for `accepted_evidence`)
criterion
observed_at
supersedes
```

An `accepted_evidence` edge opens only for the exact source child, logical revision, and immutable identity/digest (`turn:<id>`, `event:<id>`, or `sha256:<64-hex-digest>`); its artifact field is `not_applicable` (acceptance must not invent an integration requirement). Logical `source_report_revision` is not authoritative freshness evidence. Digest admission requires pairing the canonical payload with an independently authenticated immutable provenance record (recomputation checks integrity, not issuer authenticity). An `available_artifact` edge additionally requires exact readable path and immutable revision/HEAD. Newer or contradictory evidence supersedes the record and recloses affected dependants.

## Acceptance-contract and cold-review gates

Preserve every supplied cumulative criterion, checkpoint, stop condition, and assurance requirement individually. Follow [the proportionate review rule](../SKILL.md#3a-maker-and-checker) and [cold-review.md](../../dispatch-workers/references/cold-review.md); bind required reviews to exact candidate revision, criteria met/unmet/unverified, grounded findings, scope drift, and observed native or authenticated report provenance. Resolve material limits (active/total ceilings, observation/correction bounds, no-progress stops) before dispatch; never exceed hard ceilings without revised authority.

## Transcript-local ledger

Keep one row per direct child (logical child, root criterion, exact identity/creation evidence, state, result evidence, blocker/next gate). Keep raw provider evidence separate from derived state:

| Dimension | States and rules |
| --- | --- |
| Creation | `existing` (operable identity registered without creation), `ready` (created identity; retain `hostId` if returned/required), `queued/unmonitorable` (non-operable `clientThreadId` only), `indeterminate` (stable correlation only), `rejected` (proof nothing was created). |
| Execution | `not_started`, `discovering`, `executing`, `verifying`, `needs_attention`, `terminal`, `incomplete`. Silence/timeout is not failure. |
| Task liveness | `live`, `not_live`, or `unknown`. Live does not imply progress. |
| Observation health | `connected`, `waiting`, `reconciling`, or `unknown`. Timeout changes this dimension only. |
| Progress | `phase_change`, `evidence_added`, `blocker_opened`, `blocker_cleared`, `attention_acknowledged`, `verification_complete`, or `no_change` (requires newer report/native identity). |
| Acceptance | `pending`, `accepted`, `rejected`, or `incomplete`. Terminal execution is never automatic acceptance. |
| Availability | `not_required`, `pending`, `available`, or `unavailable`. Acceptance does not prove integration or readability. |

Map every root criterion to accepted (and required available) evidence or an explicit gap. Require [structured child fields](../../dispatch-workers/references/task-contract.md#attached-child-reporting) only in that reporting mode.

## Resource claims and writer admission

The [delegate task contract](../../dispatch-workers/references/task-contract.md) is the sole owner of the resource-claim schema. Verify complete claims for contested resources or cross-turn writes; unknown/conflicting claims hold dispatch. Shared reads overlap; overlapping writes serialize (isolated worktrees need a named integration owner and post-image conflict check). Timeout or lost routeability never releases a claim; only the named owner releases/transfers after terminal evidence or explicit transfer. Without enforcing controllers, fail closed or serialize procedurally and disclose the limitation.

## Creation handoff and adoption

Managing supplied tasks grants no creation authority. For authorized new async nodes, invoke `dispatch-workers` in **coordinator creation handoff** mode (keeping ledger/observation internals out of the child prompt) and retain `logical_child_key`, `contract_digest`, `destination_fingerprint`, and `attempt` before calling. Preserve the child's pre-write and terminal checkout evidence against the same assignment before integration. Record raw evidence before deriving (canonical contract: [creation result and recovery](../../dispatch-workers/references/task-contract.md#creation-result-and-recovery)):

| Result | Registration and dependency effect |
| --- | --- |
| `ready` | Register operable native identity and required host; observation may begin. |
| `queued/unmonitorable` | Retain only the non-operable setup correlation after the bounded provider gate; hold this node and its dependants. |
| `indeterminate` | Preserve uncertain-side-effect evidence and any exact reconciliation route. |
| `rejected` | Retain proof that no task/setup was created; leave the node undispatched. |

Never retry creation, invent a second token, infer failure from bounded-list absence, scrape unrelated transcripts, or replace a child. Repeat bounded setup resolution only on exact pending-entry resume (Codex `clientThreadId` mechanics live in [the Codex provider reference](../../dispatch-workers/references/providers/codex.md#automatic-exact-handle-setup-resolution)). A setup handle cannot be contacted, observed as a task, or used to open dependencies. When adopting a coordinated child, retain its exact ID/host, cursor, contract, evidence, acceptance, and availability, ending the prior observer without recreating it.

## Observation, attention, and correction

- Batch bounded waits within live waiter limits, keeping each cursor bound to its exact child. Suppress unchanged timeouts; isolate per-target errors.
- New user input interrupting a wait is not child progress, attention, failure, or completion; answer from last observed evidence and reassess.
- On `needs_attention`, hold that child and dependants; record exact question, authority, blocked scope, and source identity. Resolve facts in scope; escalate owner decisions. Keep dependants held until action-bound evidence (`attention_acknowledged` in structured mode) confirms application — delivery alone never acknowledges, and missing ACK never justifies resend.
- At terminal execution, retrieve only missing canonical evidence and recompute gates.
- Return repairable in-scope defects to the same child with unmet criterion, grounded finding, excluded scope, and next gate; compare the repaired revision against the reviewed one and reject unmapped changes (e.g., widened allow-lists, credentials, permissions). Contrary evidence recloses affected gates.
- If a running child loses authority, hold acceptance, integration, and dependants; use only supported hold/stop routes (or report uncontrollable if unsupported).
- At no-progress threshold without a new diagnosis or materially different correction, preserve the child and escalate. Only a proven terminal failure may get an explicitly authorized successor node.

Keep the parent active while owning live observation. End with pending work only after explicit ownership transfer or a verified named external observer under [durable modes](advanced-modes.md#optional-durable-modes); otherwise report observation suspended/incomplete. Notifications, messages, `Waiting:` notes, and future ticks do not resume an ended parent. Apply [diagnosis-based recovery](../SKILL.md#5-never-stuck).

## Integration authority

Every writable contract names the integration owner, allowed integration action, and returned evidence. Accepting a child result does not authorize integration; integrate only with lifecycle authority using the repo's established merge method. Otherwise report `accepted-but-not-integrated` with exact evidence and next gate. Never implicitly merge, publish, hand off, interrupt, clean, or retire work.

## Conditional modes

Read [advanced modes](advanced-modes.md) only when independent assurance, hierarchical descendants, native goals, or durable coordination modes are in scope.

## Changed intent and terminal stops

On changed intent, stop new dispatch, preserve existing tasks, classify continuing relevance, and require revised cumulative acceptance or ownership transfer before continuing. Stop successfully only when every cumulative criterion, proof, and artifact availability gate passes; stop for human input on authority/policy/scope/durability/ADR changes; stop for no progress on repeated identical failures without a new diagnosis. Report exact identities, evidence, unmet criteria, and next gate.
