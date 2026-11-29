# Orchestration contract

Load this contract for asynchronous user-visible tasks, durable/cross-turn recovery, machine-consumed dependency gates, or contested shared resources. Ordinary native subagents returning to the same active parent use [the compact main loop](../SKILL.md#start-here), native identity/delivery, and proportionate result evidence. Do not import this contract's formal records into that path unless an explicit project gate requires them.

Live tools control current capabilities and result shapes. [Dispatch workers](../../dispatch-workers/SKILL.md) owns one-child creation and prompts; [agent communication](../../agent-communication/SKILL.md) owns supported existing-task inspection and messaging. The [message contract](../../agent-communication/references/message-contract.md) retains identity, authority, and no-retry rules without creating another graph or lifecycle owner.

## Contents

- [Root contract and readiness](#root-contract-and-readiness)
- [Acceptance-contract and cold-review gates](#acceptance-contract-and-cold-review-gates)
- [Transcript-local ledger](#transcript-local-ledger)
- [Resource claims and writer admission](#resource-claims-and-writer-admission)
- [Creation handoff and adoption](#creation-handoff-and-adoption)
- [Observation, attention, and correction](#observation-attention-and-correction)
- [Integration authority](#integration-authority)
- [Conditional modes](#conditional-modes)
- [Changed intent and terminal stops](#changed-intent-and-terminal-stops)

## Root contract and readiness

Define one root outcome with:

- included scope and explicit non-goals;
- the authority and constraints shared by the run;
- cumulative, observable parent acceptance and the strongest practical proof, stated as behaviour
  checks rather than only "tests pass";
- a terminal success rule plus input-required and no-progress stops; and
- bounded child outcomes, each mapped to a root criterion.

Do not treat a loose backlog as one orchestration. Child completion is evidence for the root; no
child may complete it.

Construct a shallow acyclic dependency graph. Every edge names one gate:

- `accepted_evidence`: verified upstream evidence is sufficient; or
- `available_artifact`: the dependant needs integrated or otherwise readable work.

Acceptance alone never satisfies an artifact edge. Dispatch a child only when every dependency gate
is open, the destination and writer plan are safe, and all applicable limits permit it. Serialize
conflicting writers in a shared destination. Isolated worktrees may overlap when a named integration
owner and conflict-resolution gate prevent either result from being treated as integrated early.

For durable or machine-consumed admission, record each dependency edge as an evidence-bound record:

```text
source_child_id
source_report_revision
source_report_identity_or_digest
source_artifact_revision_or_digest (or `not_applicable` for `accepted_evidence`)
criterion
observed_at
supersedes
```

An `accepted_evidence` edge opens only for the exact source child, logical report revision, and
immutable source report identity/digest recorded on that edge. Its artifact field is explicitly
`not_applicable`; acceptance must not invent an integration requirement. The logical
`source_report_revision` is not authoritative freshness evidence because provider revisions may be
reused, reordered, or absent. Preserve a native identity as `turn:<id>` or `event:<id>`, or a report
digest as `sha256:<64-hex-digest>`; without one, the edge remains pending/incomplete. A newer or contradictory report, artifact revision, or
observation supersedes the record and recloses every affected dependant until the edge is remapped.
The parent retains the matching raw native event/turn. A digest path is admissible only when the
canonical source-report payload is paired with an independently authenticated immutable provenance
record naming the source child, report revision, criterion, and exact digest; recomputation alone
is integrity checking, not issuer authentication. An identity-shaped label alone cannot open an edge.
An `available_artifact` edge additionally requires an exact readable path and commit/HEAD or another
immutable artifact revision. Missing, stale, ambiguous, superseded, or unacknowledged evidence never
opens a gate.

## Acceptance-contract and cold-review gates

Read any supplied acceptance contract before dispatch. Preserve every cumulative criterion, named checkpoint, stop condition, and explicit assurance requirement. Map criterion IDs individually to evidence and dependencies; a broad success summary cannot replace a required task ledger. At a named gate, inspect the fresh diff and evidence before advancing.

Use the [proportionate review rule](../SKILL.md#3a-maker-and-checker): parent evidence for ordinary work, or one exact-revision cold read-only review when the user, project policy (`review.makerChecker` included), or consequential risk requires it. Add another reviewer only for a distinct requirement. Honor explicitly required pre-implementation and phase reviews. A native reviewer may return its evidence directly to the current parent; it does not need a separate task or the structured asynchronous report unless required by the actual consumer.

A required review identifies the exact candidate revision, criteria met/unmet/unverified, grounded findings, scope drift, and unresolved blockers. Bind it to the observed native result, or to authenticated report provenance when consumed across a durable boundary. A digest or an approval-shaped label alone is insufficient.

Resolve only material run limits before dispatch: native or configured active/total child ceilings, observation/correction bounds, and repeated no-progress stops. Distinguish hard user/policy/tool ceilings from coordinator operating budgets. Never exceed a hard ceiling without revised authority. Recompute an operating budget transparently after material progress only while scope, authority, cost, and risk remain unchanged. Exhaustion otherwise suspends the affected work; time alone is an inspection signal, not an execution control.

## Transcript-local ledger

Keep one concise row per direct child. This is coordination evidence in the current transcript, not
a scheduler or durable status database. Record the logical child, root criterion, exact identity/creation evidence, relevant state, result evidence, and blocker/next gate. Add separate liveness, observation health, acceptance, availability, dependency, cursor, integration, assurance, or resource-claim fields only when they affect a decision or recovery. A machine consumer may require the full applicable schema below.

For durable/replayable messages, retain the message contract's action/role/disposition facts in this same record. Native in-turn requests use the native assignment and response identity. Assignment acceptance and actual execution remain distinct from verification of the result.

Keep raw provider evidence separate from derived state:

| Dimension | States and rules |
|---|---|
| Creation | `existing` registers the exact operable identity for its backing kind without creation; `ready` records the identity returned by creation; retain `hostId` when returned or required by the operation. `queued/unmonitorable` (creation pending) records only a non-operable `clientThreadId`; `indeterminate` records only stable correlation evidence, if any; `rejected` requires provider evidence that neither a task nor setup exists. |
| Execution | Track useful transitions such as `not_started`, `discovering`, `executing`, `verifying`, `needs_attention`, `terminal`, and `incomplete`. Transport silence or timeout is not child failure. |
| Task liveness | Independently record `live`, `not_live`, or `unknown`. A live child may have no progress. |
| Observation health | Independently record `connected`, `waiting`, `reconciling`, or `unknown`. A timeout changes this dimension only. |
| Progress | Record `phase_change`, `evidence_added`, `blocker_opened`, `blocker_cleared`, `attention_acknowledged`, `verification_complete`, or `no_change`; require a newer report/native event identity for a changed claim. |
| Acceptance | `pending` until evidence mapping, then `accepted`, `rejected`, or `incomplete`. Terminal execution is never automatic acceptance. |
| Availability | `not_required`, `pending`, `available`, or `unavailable`. Child acceptance does not prove worktree integration or artifact readability. |

Record meaningful state or evidence changes, not repeated unchanged snapshots. Map every root
criterion to accepted and, when required, available evidence or to an explicit gap. Require the [structured child fields](../../dispatch-workers/references/task-contract.md#attached-child-reporting) only for that reporting mode. Ordinary native results need relevant evidence and blockers. Child status and message delivery never substitute for acceptance evidence.

## Resource claims and writer admission

The [delegate task contract](../../dispatch-workers/references/task-contract.md) is the sole owner
of the resource-claim field schema and the child-facing declaration requirement. For contested resources or durable writer coordination, verify a complete claim for every repository or external shared resource the child may mutate. Ordinary native writing still needs assigned scope, verified checkout identity, isolated concurrent writers, and a named integration owner, without the formal claim template. Unknown or conflicting claims hold dispatch. Shared reads may overlap;
overlapping writes serialize, including worktrees, branches, generated artifacts, databases,
deployments, queues, and other shared mutable targets. Isolated worktrees may overlap only with a
named integration owner and a post-image conflict check. Observation timeout or lost routeability does
not release a claim; only the named owner may release or transfer it after terminal evidence or an
explicit transfer. These are protocol claims, not runtime locks: if no controller or provider enforces
them, the parent must fail closed or serialize procedurally and report that limitation.

## Creation handoff and adoption

Managing supplied tasks does not authorize creating new ones. Register existing exact operable identities and required host context, then use supported `agent-communication` operations. An unresolved node stays held; never replace it or match by title.

For an authorized new asynchronous node, call `dispatch-workers` in **coordinator creation handoff** mode with its objective, root criterion, scope, authority, acceptance/proof, deliverable, and stop conditions. A writer also needs its execution context, integration owner, allowed lifecycle action, and required evidence. Keep root observation mechanics and ledger details out of the child prompt. Preserve the child's pre-write and terminal checkout evidence against the same assignment before considering integration.

Before creation retain `logical_child_key`, `contract_digest`, `destination_fingerprint`, and `attempt`; record the raw response before deriving state. Dispatch applies the selected provider's bounded exact-setup recovery and returns:

| Result | Registration and dependency effect |
|---|---|
| `ready` | Register the operable native identity and required host; supported observation may begin. |
| `queued/unmonitorable` | Retain only the non-operable setup correlation after the bounded provider gate; hold this node and its dependants. |
| `indeterminate` | Preserve uncertain-side-effect evidence and any exact reconciliation route. |
| `rejected` | Retain proof that no task/setup was created; leave the node undispatched. |

Never retry creation, invent another caller token, infer failure from bounded-list absence, scrape unrelated transcripts, or create a replacement. On a later exact pending-entry resume, repeat only the supported bounded resolution for that entry. Codex `clientThreadId`, native confirmation, and wait details live in [the Codex provider reference](../../dispatch-workers/references/providers/codex.md#automatic-exact-handle-setup-resolution).

An unresolved child does not stop unrelated ready work. Its setup handle cannot be contacted, observed as a task, or used to open dependencies. When adopting a previously coordinated child, retain its exact ID/host, cursor, contract, execution evidence, acceptance, and availability; end the prior observer's responsibility without recreating the child.

## Observation, attention, and correction

After a real identity exists, route supported operations through `agent-communication` under this
root's governance:

- Batch bounded waits within the live waiter target limit. Preserve every cursor against its exact
  child and pass it only to that child's next wait.
- Record changed checkpoints; suppress unchanged timeouts. A per-target error stays correlated to
  that child and leaves its coordination incomplete while other safe observations may continue.
- When new user input interrupts a wait, answer from last observed evidence and reassess before
  waiting again. The interruption is not child progress, attention, failure, or completion.
- On `needs_attention`, hold that child and its dependants. Resolve factual or operational input only
  within existing authority; surface any human-owned policy, product, credential, destructive, or
  authority decision exactly. One blocked child does not automatically block the root while other
  ready work or root criteria can progress.
- Require the exact question, authority, blocked scope, and source identity in the attention record. After a permitted response, keep affected dependencies held until later action-bound evidence shows the applied decision and next gate. Structured reporting uses `attention_acknowledged`. A successful send is not acknowledgement, and the same answer is not resent while awaiting it.
- At terminal execution, retrieve only missing canonical evidence and map every delegated criterion.
  Recompute dependency and cumulative root gates rather than trusting the child's status.
- For a safely repairable in-scope defect or proof gap, continue the same exact child with only the
  unmet criterion, grounded finding, excluded scope, and next gate, within its correction bound.
  Before accepting the corrected revision, compare it with the reviewed one and reject any change
  that does not map to the finding (for example a widened allow-list, credential, or permission).
  Stronger contrary evidence may move acceptance back to `pending` or `rejected` and close affected
  dependency gates; preserve the raw record and mark prior derived evidence superseded.
- If a running child loses authority while still executing, hold acceptance, integration, and all
  dependent gates. Use only a supported hold/stop route; if the runtime cannot enforce the revocation,
  report the child as uncontrollable and do not treat later child claims as authorized evidence.
- When the no-progress threshold is reached without a new diagnosis or materially different
  correction, preserve the child, mark affected acceptance incomplete, and escalate instead of
  looping. A proven terminal failure may gain an explicitly authorized successor node; preserve the
  original identity and evidence and never treat the successor as a retry of uncertain creation.

Keep the parent active while it owns live observation. Bounded waits yield within that active turn; they do not establish restart recovery. Before ending with pending work, explicitly transfer ownership or verify a named authorized external observer with the exact scope/identities, next trigger/check, and terminal stop under [durable modes](advanced-modes.md#optional-durable-modes). Otherwise report observation suspended/incomplete. Notifications, visible messages, a `Waiting:` note, and hypothetical future ticks do not resume an ended parent. Apply [diagnosis-based recovery](../SKILL.md#5-never-stuck); silence never authorizes duplicate delivery or continuation.

## Integration authority

Every writable child contract names:

- the integration owner;
- the allowed integration action; and
- returned evidence such as an artifact path, diff, commit identity, or verification result.

Accepting a child's bounded result does not authorize integration. The orchestrator integrates only
when the user and repository lifecycle already grant that authority and the owning procedure permits
the action; it then uses the repository's established merge method (check recent history; for
example merge commits rather than squash). Otherwise report accepted-but-not-integrated, the
availability state, preserved evidence, and the exact next gate. Never implicitly merge, publish,
hand off, interrupt, clean, or retire work.

## Conditional modes

Read [advanced modes](advanced-modes.md) only when independent assurance, hierarchical descendants,
native goals, or a durable coordination mode is in scope. It owns the additional rules for those
cases; none applies to an ordinary bounded graph.

## Changed intent and terminal stops

When parent intent changes, stop new dispatch and preserve every existing task. Distinguish old and
new objectives, classify each child for continuing relevance, and do not interrupt, archive, hand
off, delete, clean, or silently rescope it. Require revised cumulative acceptance or explicit
ownership transfer before continuing the changed run.

Stop successfully only when every cumulative root criterion, required proof, and required artifact
availability gate passes. Stop for human input when authority, product policy, hierarchical risk,
unsupported durability, destructive/external action, a new dependency or ADR, or the objective must
change. Stop for no progress when the same material failure repeats without a new diagnosis or
materially different correction. Report the exact identities, evidence, unmet criteria, and next
authorized gate; never convert incomplete work into completion.
