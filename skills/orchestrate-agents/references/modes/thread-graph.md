# Mode: `thread-graph`

Use this mode for supervised asynchronous user-visible tasks, durable/cross-turn recovery, machine-consumed gates, or contested resources. Ordinary native subagents returning to one active parent use [the main skill's compact loop](../../SKILL.md#start-here). A configuration file is not required to select that ordinary path.

## 1. Sibling delegation & creation routing

Use [agent communication](../../../agent-communication/SKILL.md) for supplied existing identities. Call [dispatch workers](../../../dispatch-workers/SKILL.md) in `coordinator creation handoff` mode only for authorized new graph nodes. Adopt an existing coordinated child by its exact identity/evidence; never recreate it. The [creation contract](../orchestration-contract.md#creation-handoff-and-adoption) defines pending records and classification. Provider setup/wait mechanics remain in the selected provider reference.

Retain raw evidence before deriving `ready`, `queued/unmonitorable`, `indeterminate`, or proven `rejected`. A non-operable setup handle never unlocks observation or dependencies. Hold only the affected node and dependants; continue independent work. Never retry uncertain creation, invent another identity, or resolve by title/path.

## 2. Dependency gates, writer claims, and explicit contracts

Use `accepted_evidence` for a verified result and `available_artifact` when the dependant needs readable or integrated work. Formal gates preserve exact report provenance and, for artifact gates, exact post-image revision/readability under [root readiness](../orchestration-contract.md#root-contract-and-readiness). A report digest alone does not authenticate its issuer.

Honor a supplied contract's criterion IDs (including `T0–T8` when present), named stops, and exact-review requirements. Do not infer a new cold-review gate merely from a numbered criterion. Keep applicable evidence in the [existing ledger](../orchestration-contract.md#transcript-local-ledger); apply [resource admission](../orchestration-contract.md#resource-claims-and-writer-admission) for contested or durably coordinated writers.

## 3. Attention, waits, decisions, and integration

Keep the parent active for supported bounded observation. End with pending work only after explicit ownership transfer or verification of a named authorized external observer; a `Waiting:` note alone does not provide one. Follow [observation and correction](../orchestration-contract.md#observation-attention-and-correction) and [diagnosis-based recovery](../../SKILL.md#5-never-stuck).

Resolve attention within existing authority or escalate the exact owner decision under [decision rights](../../SKILL.md#2-decision-rights). Observe application of the answer before opening affected gates; accepted/uncertain delivery is never a reason to send another nudge. Integrate only under the [named lifecycle authority](../orchestration-contract.md#integration-authority); otherwise report `accepted-but-not-integrated` with the next gate.
