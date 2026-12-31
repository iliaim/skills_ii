---
name: dispatch-workers
description: Use for 1 atomic launch or resume (0 loops) of a scoped worker or cold reviewer across Codex, Claude, Antigravity, or Grok (or explicit forks); Not for multi-run loops or queues (use orchestrate-agents), in-turn subtasks (use subagents), existing-task transport (use agent-communication), or executive triage (use chief-of-staff).
license: MIT
---

# Dispatch Workers

Own **1 atomic launch or resume (0 loops)** of one scoped worker or one cold read-only reviewer across Tier-1 native delegation (`invoke_subagent`/`Agent`/`spawn_agent`, `swarm`, `create_thread`) or Tier-2 CLI/tmux/SSH dispatch (`codex`, `claude`, `agy`, `grok` via [scripts/safe_exec.py](scripts/safe_exec.py)). Route any multi-run lifecycle (even for 1 issue) to [orchestrate-agents](../orchestrate-agents/SKILL.md) and unassigned interactive Claude CLI chats to [agent-communication](../agent-communication/SKILL.md).

`<skill-dir>` below means the directory containing this `SKILL.md` (e.g., `skills/dispatch-workers` in-repo or the installed skill path).

## Ordinary native subagent path

For work returning to the **same active parent**, use native subagent tools directly without fleet config or structured schemas:

1. Confirm authorization; review, explanation, test, dry-run, or no-create requests never authorize external user-visible tasks.
2. Assign one objective, scope, authority, artifact pointers, expected result, and verification evidence in plain prose.
3. For writes, set checkout, starting state, and allowed files before editing; use isolated worktrees for concurrent writers, serialize shared targets, and verify checkout identity (never silently fall back to the parent checkout).
4. Launch once, retain the native child ID, and consume results through the native channel (no extra identity, digest, ACK loop, or 10/11-field report).
5. Keep the parent active while consuming the result; check evidence against the objective and report real blockers rather than inferring failure from silence.

Load [task-contract.md](references/task-contract.md) only for asynchronous user-visible/durable tasks, cross-turn recovery, machine dependency gates, contested resources, or explicit project contracts.

## Configuration and precedence

Apply `AGENTS.md` and read `.agents/orchestration.json` / `.agents/orchestration-overlay.md` from the trusted base checkout only (never an unmerged branch or fork). Load private `~/.config/skills-ii/fleet.json` (`0600`, no symlinks, never commit) only for CLI/SSH placement, provider binaries, or worker caps. Precedence: `AGENTS.md` -> overlay -> `.agents/orchestration.json` -> `fleet.json`. Execute configured `*Command`/`commandPrefix` strictly as `null` or `list[str]` `argv` with `shell=False` via `safe_exec.py repo-cmd --base-ref <trusted-base-ref>` (`--base-ref` defaults to `HEAD`, so PR checkouts must pass `--base-ref main` or the trusted base branch).

## 1. Pick unclaimed work

- **Route once**:
  - Internal current-response subtasks & meta-review (`internal-not-sidebar`): use in-turn subagents, never a user-visible sidebar task.
  - Any multi-run lifecycle (queues, dependency graphs, maker -> cold-reviewer -> repair -> merge, even for 1 issue) -> `orchestrate-agents`.
  - Existing task lookup/read/message -> `agent-communication` (failed discovery never authorizes a replacement).
  - Historical forensics -> [agent-session-investigation](../agent-session-investigation/SKILL.md) (investigating a failed handoff never authorizes creating a replacement task).
  - Explicit history fork -> native fork op (completed Codex history only — unfinished turns may not be copied; never a cold review).
- **Claim before launch**: For repository queues, run `tracker.claimCommand` / `issue.mjs claim` before creating a worktree; hold on exit `4` (conflict), `6` (incomplete proof), `7` (unconfirmed ownership), or `8` (ambiguous/partial mutation — reconcile read-only first). Choose ownership before launching a separate task:

| Mode | Result owner |
| --- | --- |
| `independent-create-only` | Return first proven creation state; user/standalone task owns the rest. |
| `coordinated-single` | Caller observes/accepts one child (only when destination supports the requested observation). |
| `coordinator creation handoff` | Return creation evidence to the governing orchestrator; it alone observes/accepts. |

## 2. Choose host, provider and model

Prefer native same-runtime delegation when capable. For CLI/SSH dispatch, verify enabled provider, binary, worker cap, live processes, and disk/worktree headroom. Inherit configured model/effort unless overridden; never invent model IDs.

For Tier-2 CLI/tmux/SSH dispatch, prefer `<skill-dir>/scripts/safe_exec.py` (`repo-cmd`, `dispatch`; strictly non-Chief — exits `2` on `SKILLS_II_ROLE=chief`). It validates `fleet.json`, scrubs credential, runtime/preload, shell, git-injection, and role env vars (`SCRUB_ENV_VARS`), passes briefs via `--brief-file`/`--brief-stdin` with `shell=False`, and quotes SSH via `ssh -n -o BatchMode=yes -o ForwardAgent=no -o ClearAllForwardings=yes` + remote `unset`. Manual fallbacks use POSIX `unset` + `<<'SKILLS_II_BRIEF_EOF'`. Load only the chosen provider reference:

- [Codex / ChatGPT](references/providers/codex.md)
- [Claude Code](references/providers/claude.md)
- [Antigravity](references/providers/agy.md)
- [Grok or label-queued runner](references/providers/grok.md)

Live tool descriptions govern callable behavior; verify installed CLI `--help` on the target host.

## 3. Write the brief

Use [Minimum-sufficient first message](references/task-contract.md#minimum-sufficient-first-message): link artifacts instead of copying transcripts, secrets, logs, or parent polling internals. For writing, verify [repository execution context](references/task-contract.md#repository-execution-context) (`managed-worktree` default, or authorized `direct-local`). Keep execution inside the assigned task:

`Implement this objective directly in the assigned task. Do not invoke dispatch-workers, orchestrate-agents, create another user-visible task, fork, or hand off a descendant unless this handoff explicitly grants descendant authority.`

Require [attached-child reporting](references/task-contract.md#attached-child-reporting) only for durable/machine-gate cases, and [advanced-delegation.md](references/advanced-delegation.md) only for contested resource claims or authorized descendant envelopes.

## 4. Launch a worker

Pass authority, source-access, checkout, writer, capacity, and provider guards first: live tool descriptions govern, research discoverable facts before asking, refresh stale metadata after pauses, and escalate only unresolved owner decisions (`Decide:`). For async creation, keep the [pending-create record](references/task-contract.md#creation-result-and-recovery) before calling. Launch once and classify raw output:

| Raw outcome | Action |
| --- | --- |
| Operable native task/session ID | Bind to destination and ownership mode. |
| Provider setup handle only | Non-operable; run provider's bounded exact-handle gate. |
| Timeout / uncertain side effect | Preserve correlation evidence and reconcile read-only; never re-create. |
| Proven refusal (nothing created) | Record `rejected`; do not retry silently. |

Provider setup handles (such as Codex `clientThreadId`) are non-operable until confirmed by the provider's bounded exact-handle gate — never describe an unresolved setup handle as in flight, retry creation, or create a replacement. For Codex setup resolution and directives, load [the Codex reference](references/providers/codex.md#automatic-exact-handle-setup-resolution).

## 5. Launch a cold reviewer

Use one cold read-only review of the exact candidate revision when user, policy (`review.makerChecker`), or consequential risk (security, permissions, destructive ops, shared state, integration, or ambiguous evidence) requires it; otherwise verify directly. Do not stack reviewers merely because policy and risk both apply.

- **Cold context only**: Never use `fork_thread`/session forks, share maker reasoning/desired conclusions, or review code you authored or closely steered. Review grants no merge, publish, or cleanup authority.
- **Unified verdict token**: `` `APPROVE` vs `CHANGES REQUIRED` `` mapped criterion-by-criterion to observed evidence, declaring the profile used.
- **Isolation profiles**: Read [cold-review.md](references/cold-review.md) before launching — covers `R0` (default offline/zero-MCP), `R0+split` (Tier-2 lookup subprocess in a fresh `0700` empty temp dir, zero repo FS, zero MCP; never Tier-1 workspace subagent), `R0-runtime` (loopback only; Claude only in `safe_exec.py`), `R1-curated` (explicit per-run human approval; exit `2` in `safe_exec.py` and forbidden unattended), and `--strict-r0` fail-closed fallback.

## 6. Track, message and resume

Keep the parent active with native waits while owning coordination; use `agent-communication` for persisted tasks and recovery. Intentionally resume a persisted session only after confirming exact identity and an idle writer per the provider reference and its linked `agent-communication` pre-resume checks; never use `--continue` for targeted continuation and never resend an accepted/uncertain action due to silence.

## 7. Scale

Respect native/fleet concurrency ceilings, isolated concurrent writers, and a named integration owner. Completion never authorizes merge, publish, interrupt, archive, or worktree deletion. When a `coordinated-single` worker expands into a multi-run repair cycle, wave, or dependency graph, hand its exact ID, host, cursor, and evidence to `orchestrate-agents` without recreating it.
