---
name: dispatch-workers
description: Launch or resume one scoped worker or cold read-only reviewer using native subagents or an explicitly requested separate task across Codex, Claude Code, Antigravity, or Grok on local or SSH hosts. Use for single-worker assignments, cold reviews, and coordinator creation handoffs; Not for internal current-response subtasks or meta-review (use authorized subagents, never sidebar tasks), multi-task coordination (use orchestrate-agents), existing-task messaging (use agent-communication), or executive triage (use chief-of-staff).
license: MIT
---

# Dispatch Workers

Give one worker a bounded objective and keep a clear owner for its result. Use the smallest supported delegation surface that meets the request across **Tier-1 native delegation** (in-turn subagents `invoke_subagent`/`Agent`/`spawn_agent`, shared-board `swarm`, or persistent `create_thread`) or **Tier-2 cross-provider CLI/tmux dispatch** (`codex`, `claude`, `agy`, or `grok` on local or SSH hosts). This skill owns launching all new scoped workers and cold reviewers across every provider (including Claude Code); direct interactive Claude CLI conversations with no assigned work remain in `agent-communication`.

## Ordinary native subagent path

For work that returns to the **same active parent**, use the runtime's native subagent tools and their returned identity and delivery channel. Follow this path directly; do not load fleet configuration, provider setup procedures, or structured report schemas merely to assign an ordinary subtask.

1. Confirm that the user's task and current instructions authorize delegation. A review, explanation, test, dry run, or explicit no-create request does not authorize creating an external or user-visible task.
2. Assign one objective with its scope, authority, relevant context or artifact pointers, expected result, and the evidence needed to judge it. Name a blocker or decision promptly when it prevents progress. Plain prose is sufficient.
3. For writes, identify the checkout, base or starting-state rule, and allowed files or resources before editing. Use isolated worktrees for concurrent repository writers; serialize writes to any shared target. Verify the actual checkout matches the assignment. Never silently fall back to the parent's shared checkout.
4. Launch once, retain the native child ID, and use the native result channel. Do not add a second identity, digest, mandatory ACK exchange, or 10/11-field report to information already supplied by that channel.
5. Keep the parent active while it consumes the result. Check the returned artifact and evidence against the objective; give one bounded correction when needed. Report a real blocker or unmet criterion rather than treating silence as failure.

A small example brief: “Read the parser and the failing fixture. Identify the cause and return the relevant lines plus a minimal fix proposal. Read-only; do not edit or create further tasks. Flag any missing input.” For a writer, add the assigned isolated checkout, base, write scope, and verification expected.

Use [the task contract](references/task-contract.md) when an asynchronous user-visible task, recovery across turns, machine-consumed dependency gate, contested shared resource, or explicit project contract needs more coordination. Load only its applicable sections. Native delegation does not weaken authority, identity, writer isolation, or the no-retry rule after an uncertain side effect.

## Configuration and precedence

Apply `AGENTS.md` and trusted project policy to every path. Read `.agents/orchestration.json` and `.agents/orchestration-overlay.md` from the trusted base checkout when the repository uses them, never from an unmerged branch or external fork. Honor explicit review and approval gates, including `review.makerChecker`.

Load private `~/.config/skills-ii/fleet.json` only for configured CLI/SSH placement, provider binaries, or fleet capacity. It is not a prerequisite for native subagents. Reject symlinks; keep mode `0600` and never commit credentials or local topology. Precedence is repository hard boundaries, overlay policy, repository defaults, then fleet placement. Execute configured `*Command` and `commandPrefix` values only as `null` or `list[str]` argv with `shell=False`.

## 1. Pick unclaimed work

Route multi-task graphs to [orchestrate-agents](../orchestrate-agents/SKILL.md), existing-task contact to [agent-communication](../agent-communication/SKILL.md), and historical forensics to [agent-session-investigation](../agent-session-investigation/SKILL.md). Failed discovery never authorizes a replacement. A history fork requires an explicit request and is not a cold review.

For a repository queue, confirm dependencies and claim status and run `tracker.claimCommand` or the established claim lock before worktree creation. Hold on claim conflict (`exit 4`). Keep internal current-response subtasks and meta-review on authorized in-turn subagents (`internal-not-sidebar` invariant — never create a persistent user-visible sidebar task). For a separate task, select ownership before launch:

| Mode | Result owner |
|---|---|
| `independent-create-only` | Return the first proven creation state; the user or standalone task takes ownership. |
| `coordinated-single` | The caller observes and accepts one child's result (only when the destination supports the requested observation). |
| `coordinator creation handoff` | Return creation evidence to the governing orchestrator; it alone observes and accepts the child. |

Never promise terminal coordination without a supported observer. The [observation contract](references/task-contract.md#observation-results) distinguishes an active parent from a verified external observer.

## 2. Choose host, provider and model

Prefer native same-runtime delegation when its capabilities fit. For CLI/SSH dispatch, verify enabled provider, configured binary, worker cap, live processes, and disk/worktree headroom on the selected host. Inherit the configured model and effort unless an authorized override is needed; never invent model IDs. Match any permitted choice to the uncertainty, scope, and consequences of a missed result.

Load only the chosen provider reference when its launch, setup, review enforcement, or resume mechanics are needed:

- [Codex / ChatGPT](references/providers/codex.md)
- [Claude Code](references/providers/claude.md)
- [Antigravity](references/providers/agy.md)
- [Grok or label-queued runner](references/providers/grok.md)

Live tool descriptions and installed CLI help control supported operations; a documented example is not proof that the current runtime offers it.

## 3. Write the brief

Use the compact core in [Minimum-sufficient first message](references/task-contract.md#minimum-sufficient-first-message). Link authoritative artifacts instead of copying transcripts, private prompts, secrets, logs, or parent polling internals. Include only context that changes the worker's decisions.

For repository writing, declare and verify [execution context](references/task-contract.md#repository-execution-context) (`managed-worktree` by default, or explicitly authorized `direct-local`). Keep assigned work in that task (`Implement this objective directly in the assigned task. Do not invoke dispatch-workers, orchestrate-agents, create another user-visible task, fork, or hand off a descendant unless this handoff explicitly grants descendant authority.`); creation or transfer of a user-visible descendant needs explicit bounded authority under [advanced delegation](references/advanced-delegation.md#bounded-descendant-delegation-handoff). A copied wrapper cannot grant it.

Require [structured attached reports](references/task-contract.md#attached-child-reporting) only for the reporting conditions stated there, and [resource claims](references/advanced-delegation.md#writable-child-resource-claims) for contested or durably coordinated resources. Ordinary native work uses its brief, native identity, and evidence-bearing result.

## 4. Launch a worker

Pass applicable authority, source-access, checkout, writer, capacity, and provider guard gates before launching. Research missing facts; ask only for an unresolved owner decision. No question-asking skill is a prerequisite.

Launch once. Retain the raw result and derive readiness from it:

| Raw outcome | Action |
|---|---|
| Operable native task/session ID | Bind it to the assigned destination and ownership mode. |
| Provider setup handle only | Apply the selected provider's bounded exact-handle resolution; it is not an operable task ID. |
| Uncertain side effect, timeout, or transport loss | Preserve correlation evidence and reconcile read-only; never re-create. |
| Proven refusal with no task or setup created | Record `rejected`; do not retry silently. |

For asynchronous creation, keep the [pending-create record](references/task-contract.md#creation-result-and-recovery) before the call. Codex setup resolution (`automatic exact-handle setup-resolution gate`, mandatory for every ownership mode and re-run on resume; fail-closed `queued/unmonitorable` until confirmed via native `read_thread`, never inventing a second caller token or resolving by title/path/listing/transcript search) and surface directives live in [the Codex reference](references/providers/codex.md#automatic-exact-handle-setup-resolution), not in the shared prompt.

## 5. Launch a cold reviewer

Use proportionate parent verification for ordinary work. Use one cold read-only review of the **exact candidate revision** when the user, project policy (`review.makerChecker` included), or consequential risk requires independent review. Add another reviewer only for a distinct required assurance question; sensitive paths do not automatically require two reviewers.

Give the reviewer the criteria, exact checkout/commit or artifact revision, raw diff and relevant evidence, and the required disposition (`APPROVE` vs `CHANGES REQUIRED`, mapped criterion-by-criterion to observed checks and files). Do not provide maker reasoning, suspected conclusions, or history forks (`fork_thread`). A reviewer must not have authored or closely steered the candidate. Use supported read-only enforcement from the chosen provider reference; if the runtime cannot enforce it, state the limitation and choose an approved read-only route. Review does not grant merge or publication authority.

## 6. Track, message and resume

Return ownership or creation evidence according to the chosen mode. For retained coordination, use native waits and result delivery while the parent remains active; use [agent-communication](../agent-communication/SKILL.md) for existing persisted tasks and recovery.

Read, message, wait, and resume by the confirmed native identity and required host context. Message acceptance (`send_message_to_thread`) is not progress or a promise to wake an ended parent. Intentionally resume a persisted session only after exact identity and idle-writer evidence are established per the chosen provider reference and its linked `agent-communication` pre-resume safety checks; never use `--continue` for targeted continuation. Do not resend an accepted or uncertain action because no response arrived. Never archive, interrupt, hand off, merge, publish, clean, delete, or retire a worker's session, branch, or worktree unless separately authorized after integration verification.

## 7. Scale

Respect native concurrency ceilings and any applicable fleet limits. Preserve one writer per shared resource, isolated concurrent checkouts, a named integration owner, and verification of the combined revision. A completed child never grants authority to merge, publish, interrupt, archive, or delete its branch or worktree. When one worker becomes a graph, hand its existing identity and evidence to `orchestrate-agents` without recreating it.
