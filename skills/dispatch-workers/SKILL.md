---
name: dispatch-workers
description: Use for 1 atomic launch or resume (0 loops) of a scoped worker or cold reviewer across Codex, Claude, Antigravity, or Grok (or explicit forks); Not for multi-run loops or queues (use orchestrate-agents), in-turn subtasks (use subagents), existing-task transport (use agent-communication), or executive triage (use chief-of-staff).
license: MIT
---

# Dispatch Workers

Own **1 atomic launch or resume (0 loops)** of one scoped worker or one cold read-only reviewer across **Tier-1 native delegation** (in-turn subagents `invoke_subagent`/`Agent`/`spawn_agent`, shared-board `swarm`, or persistent `create_thread`) or **Tier-2 cross-provider CLI/tmux dispatch** (`codex`, `claude`, `agy`, or `grok` across local or SSH hosts via [scripts/safe_exec.py](scripts/safe_exec.py)). This skill never sequences multi-run loops, repair cycles, issue queues, or dependency graphs—route any multi-run lifecycle (even for 1 issue) to `orchestrate-agents`. Direct interactive Claude CLI conversations with no assigned work remain in `agent-communication`.

## Ordinary native subagent path

For work that returns to the **same active parent**, use the runtime's native subagent tools and their returned identity and delivery channel. Follow this path directly; do not load fleet configuration, provider setup procedures, or structured report schemas merely to assign an ordinary subtask.

1. Confirm that the user's task and current instructions authorize delegation. A review, explanation, test, dry run, or explicit no-create request does not authorize creating an external or user-visible task.
2. Assign one objective with its scope, authority, relevant context or artifact pointers, expected result, and the evidence needed to judge it. Name a blocker or decision promptly when it prevents progress. Plain prose is sufficient.
3. For writes, identify the checkout, base or starting-state rule, and allowed files or resources before editing. Use isolated worktrees for concurrent repository writers; serialize writes to any shared target. Verify the actual checkout matches the assignment. Never silently fall back to the parent's shared checkout.
4. Launch once, retain the native child ID, and use the native result channel. Do not add a second identity, digest, mandatory ACK exchange, or 10/11-field report to information already supplied by that channel.
5. Keep the parent active while it consumes the result. Check the returned artifact and evidence against the objective; give one bounded correction when needed. Report a real blocker or unmet criterion rather than treating silence as failure.

Use [the task contract](references/task-contract.md) when an asynchronous user-visible task, recovery across turns, machine-consumed dependency gate, contested shared resource, or explicit project contract needs more coordination. Load only its applicable sections and only the selected target provider reference below for provider-specific launch, cold-reviewer profile, API-key-unset, and resume mechanics. Native delegation does not weaken authority, identity, writer isolation, or the no-retry rule after an uncertain side effect.

## Configuration and precedence

Apply `AGENTS.md` and trusted project policy to every path. Read `.agents/orchestration.json` and `.agents/orchestration-overlay.md` from the trusted base checkout when the repository uses them, never from an unmerged branch or external fork. Honor explicit review and approval gates, including `review.makerChecker`.

Load private `~/.config/skills-ii/fleet.json` (mode `0600`, reject symlinks on file and parent dir, never commit) only for configured CLI/SSH placement, provider binaries, or fleet capacity; it is not a prerequisite for native subagents. Precedence is repository hard boundaries (`AGENTS.md`), overlay policy (`.agents/orchestration-overlay.md`), repository defaults (`.agents/orchestration.json`), then fleet placement. Execute configured `*Command` and `commandPrefix` values only as `null` or `list[str]` argv with `shell=False` (via `safe_exec.py repo-cmd`).

## 1. Pick unclaimed work

Route multi-task graphs to [orchestrate-agents](../orchestrate-agents/SKILL.md), existing-task contact to [agent-communication](../agent-communication/SKILL.md), and historical forensics to [agent-session-investigation](../agent-session-investigation/SKILL.md). Failed discovery never authorizes a replacement. A history fork requires an explicit request and is not a cold review.

- **Route once**:
  - **Internal current-response subtasks & meta-review (`internal-not-sidebar` invariant)**: Use authorized in-turn subagents (`invoke_subagent`, `Agent`, or `spawn_agent`), never a persistent user-visible sidebar task.
  - **Any multi-run lifecycle (queues, dependency graphs, or maker -> cold-reviewer -> repair -> merge, even for 1 issue)** -> route to `orchestrate-agents`.
  - **Existing task lookup, read, or message** -> route to `agent-communication` (never create a replacement because discovery failed).
  - **Historical session forensics** -> route to `agent-session-investigation` for read-only evidence; investigating a failed handoff never authorizes creating a replacement task.
  - **Explicit history fork** -> route to the provider's native fork operation (fork only completed Codex history — unfinished turns may not be copied; a fork is not fresh-task creation).
- **Claim before launch**: When dispatching from a repository queue, confirm the issue or slice is unclaimed and run `tracker.claimCommand` (or `track-work` `issue.mjs claim`) before worktree creation. Hold on claim conflict (`exit 4`), incomplete proof (`exit 6`), or unconfirmed ownership (`exit 7`). For a separate task, select ownership before launch:

| Mode | Result owner |
|---|---|
| `independent-create-only` | Return the first proven creation state; the user or standalone task takes ownership. |
| `coordinated-single` | The caller observes and accepts one child's result (only when the destination supports the requested observation). |
| `coordinator creation handoff` | Return creation evidence to the governing orchestrator; it alone observes and accepts the child. |

Never promise terminal coordination without a supported observer. The [observation contract](references/task-contract.md#observation-results) distinguishes an active parent from a verified external observer.

## 2. Choose host, provider and model

Prefer native same-runtime delegation when its capabilities fit. For CLI/SSH dispatch, verify enabled provider, configured binary, worker cap, live processes, and disk/worktree headroom on the selected host. Inherit the configured model and effort unless an authorized override is needed; never invent model IDs. Match any permitted choice to the uncertainty, scope, and consequences of a missed result.

For Tier-2 cross-provider CLI/tmux/SSH dispatch, prefer [scripts/safe_exec.py](scripts/safe_exec.py) (strictly non-Chief: exits `2` if `SKILLS_II_ROLE=chief` and never allowlisted in `chief_guard.py`) with `repo-cmd` and `dispatch`. It validates `fleet.json` (`0600`, no symlinks, safe `binary`), scrubs all 8 metered/role env vars (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_GENAI_USE_VERTEXAI`, `AGY_ADC_AUTH`, `XAI_API_KEY`, `SKILLS_II_ROLE`), passes briefs via `--brief-file`/`--brief-stdin` with `shell=False`, and quotes SSH hosts via `ssh -n -o BatchMode=yes` + remote `unset`. Manual shell fallbacks in provider docs use POSIX subshell `unset` + single-quoted heredoc `<<'SKILLS_II_BRIEF_EOF'`. Load only the chosen provider reference when its launch, setup, review enforcement, or resume mechanics are needed:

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

Pass applicable authority, source-access, checkout, writer, capacity, and provider guard gates before launching: inspect live tool descriptions first (live tool descriptions govern callable behavior), research discoverable facts before asking, refresh affected live metadata after a destination decision or pause, and ask only for an unresolved owner decision (`Decide:` / `ask-smart-questions` when available; no question-asking skill is a prerequisite).

Launch once. Retain the raw result and derive readiness from it:

| Raw outcome | Action |
|---|---|
| Operable native task/session ID | Bind it to the assigned destination and ownership mode. |
| Provider setup handle only | Apply the selected provider's bounded exact-handle resolution; it is not an operable task ID. |
| Uncertain side effect, timeout, or transport loss | Preserve correlation evidence and reconcile read-only; never re-create. |
| Proven refusal with no task or setup created | Record `rejected`; do not retry silently. |

For asynchronous creation, keep the [pending-create record](references/task-contract.md#creation-result-and-recovery) before the call. Codex setup resolution (`automatic exact-handle setup-resolution gate`, mandatory for every ownership mode and re-run on resume; fail-closed `queued/unmonitorable` until confirmed via native `read_thread` — do not describe the child as in flight, never invent a second caller token or resolve by title/path/listing/transcript search, and any failed or exhausted bounded attempt remains fail-closed and never retries creation or creates a replacement) and surface directives live in [the Codex reference](references/providers/codex.md#automatic-exact-handle-setup-resolution), not in the shared prompt.

## 5. Launch a cold reviewer

Use proportionate parent verification for ordinary work. Use one cold read-only review of the **exact candidate revision** when the user, project policy (`review.makerChecker` included), or consequential risk requires independent review. Add another reviewer only for a distinct required assurance question; sensitive paths do not automatically require two reviewers.

- **Cold context only**: Never use `fork_thread` or session forks, never share maker chain-of-thought or desired conclusions, and never review code you authored or closely steered. Review does not grant merge or publication authority.
- **Minimal review brief**: Pass only the target checkout or exact commit SHA, prefetched diff/PR (`git range-diff`) + issue/contract + CI log bundle, and required output format (`APPROVE` vs `CHANGES REQUIRED`, mapped criterion-by-criterion to observed checks and files, declaring the profile used).
- **4-Profile Cold Reviewer Isolation Matrix** (exact verified CLI flags in `references/providers/<provider>.md` and `scripts/safe_exec.py`):

| Profile | Network / MCP | Filesystem scope | When to use |
|---|---|---|---|
| **`R0`** *(default)* | Offline; zero MCP, zero WebFetch/WebSearch | Target checkout read-only + prefetched diff/contract/CI bundle | Default for every automated and PR cold review. |
| **`R0+split`** | Main reviewer: none. Lookup helper: web only, zero MCP | Main reviewer: repo read-only. Lookup helper: **fresh `0700` empty temp dir (zero repo FS)** | Verifying an external spec, library API, or CVE via a **Tier-2 stateless lookup subprocess** (`safe_exec.py dispatch --role lookup`) receiving ONLY the sanitized question — **NEVER** a Tier-1 workspace subagent. |
| **`R0-runtime`** | Loopback only (`127.0.0.1` / `localhost`); zero outbound web tools, zero MCP | Target checkout read-only + local test server/DB/Playwright logs | Local UI/API/runtime verification (use Claude or approved external harness; Codex `-s read-only` blocks loopback in macOS Seatbelt). |
| **`R1-curated`** | Explicit per-run human-approved read-only MCP/doc source | Target checkout read-only | Narrow interactive attended sessions only (**refused with exit `2` by `safe_exec.py` and FORBIDDEN in unattended `repo-queue` loops**). |

- **Fail-closed fallback**: If policy requires strict `R0` and neither `claude` nor `codex` is available (only `agy` `R0-soft`), refuse silent downgrade (`safe_exec.py --strict-r0` exits `2`) and escalate via `Decide:`.

## 6. Track, message and resume

Return ownership or creation evidence according to the chosen mode. For retained coordination, use native waits and result delivery while the parent remains active; use [agent-communication](../agent-communication/SKILL.md) for existing persisted tasks and recovery.

Read, message, wait, and resume by the confirmed native identity and required host context. Message acceptance (`send_message_to_thread`) is not progress or a promise to wake an ended parent. Intentionally resume a persisted session only after exact identity and idle-writer evidence are established per the chosen provider reference and its linked `agent-communication` pre-resume safety checks; never use `--continue` for targeted continuation. Do not resend an accepted or uncertain action because no response arrived. Never archive, interrupt, hand off, merge, publish, clean, delete, or retire a worker's session, branch, or worktree unless separately authorized after integration verification.

## 7. Scale

Respect native concurrency ceilings and any applicable fleet limits. Preserve one writer per shared resource, isolated concurrent checkouts, a named integration owner, and verification of the combined revision. A completed child never grants authority to merge, publish, interrupt, archive, or delete its branch or worktree. When one `coordinated-single` worker grows into a multi-run repair cycle, wave of issues, or dependency graph, hand over its exact ID, host, cursor, and evidence to `orchestrate-agents` without recreating it rather than running loops inside `dispatch-workers`.
