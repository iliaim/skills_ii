# Provider: Codex and ChatGPT

Read only for Codex/ChatGPT launch, setup, observation, or resume mechanics. Shared authority, brief, checkout, and evidence requirements live in [task-contract.md](../task-contract.md). Feature-detect live tools and their backing-kind support; names below are conditional capabilities, not guaranteed APIs.

## Contents

- [Tier-1 native dispatch](#tier-1-native-dispatch)
- [Automatic exact-handle setup resolution](#automatic-exact-handle-setup-resolution)
- [Observation and surface reporting](#observation-and-surface-reporting)
- [Tier-2 CLI and cross-host dispatch](#tier-2-cli-and-cross-host-dispatch)
- [Guardrails](#guardrails)

## Tier-1 native dispatch

For an ordinary subtask returning to the same active parent, use exposed native collaboration tools such as `spawn_agent`, `send_message`, `followup_task`, and `wait_agent`. Retain their exact native child identity and result delivery; no user-visible creation contract or setup procedure applies. [Current-task communication](../../../agent-communication/references/codex.md#current-task-subagents) distinguishes queued context from an idle-agent trigger.

For an authorized fresh user-visible task, call the exposed `create_thread` operation once and preserve its raw result. Use `fork_thread` only for an explicitly requested history fork (forking completed Codex history — unfinished turns may not be copied); it is never a fresh or cold reviewer launch. A setup-only result must pass the gate below before task operations. Do not silently substitute a user-visible task for an unavailable native subagent.

## Automatic exact-handle setup resolution

Every setup-only `clientThreadId` result triggers this gate immediately, in every ownership mode. Repeat it when the exact pending-create entry is later resumed. The runtime owns the handle and its mapping to the eventual `threadId`; never invent a second caller token.

Prefer a runtime resolver **only if the live surface actually exposes one**. Otherwise, when available, use the narrowly scoped local binding source in [provider-specific exact setup recovery](../../../agent-communication/references/codex.md#provider-specific-exact-setup-recovery). No user diagnosis request is needed. The proposed resolver API in [design research](../../research/durable-orchestration-design.md#preferred-provider-creation-contract) is not proof that a callable resolver exists.

For each bounded attempt:

1. Resolve the exact handle to one candidate for the original create attempt.
2. Require the same host, creation window, independently observable account/app/provider identity, and the requested backing kind, destination/project, and assigned worktree when applicable.
3. Call native `read_thread` with the candidate UUID and verified `hostId`.
4. Require that read to corroborate the candidate and original request before using any other exact-ID operation.

A missing, ambiguous, stale, cross-host, or conflicting correlation fact leaves the candidate unproven. A resolver result or local binding is a lead; neither bypasses native confirmation. Use at most three resolver/binding checks: one immediate and up to two supported delayed checks. Use the runtime's finite scheduling/wait facilities where available; never busy-poll, invent a scheduler, or wait indefinitely. Stop earlier when no supported recovery route exists.

When the budget ends without proof, retain `queued/unmonitorable`, the original setup handle, raw result, and correlation gap. Use `indeterminate` when a side effect may exist without an exact reconciliation route. Never treat a bare candidate UUID as operable, use `clientThreadId` in task tools, or resolve by title, path, listing, or transcript search. Never retry creation or contact a title match. A failed confirmation keeps affected coordination suspended.

Once confirmed, use only the real `threadId` and required host context for reads, waits, and messages. Resolution does not grant create-only work unsolicited observation.

## Observation and surface reporting

For a ready Codex task, retain the active parent and use bounded `wait_threads` only when the live tool supports that task's backing kind. Pass each returned cursor as `afterCursor` inside its matching target. Read history only when the wait omitted evidence needed for acceptance. Suppress unchanged timeouts; transport errors do not establish child failure.

For a ChatGPT Work backing kind that supports status reads but no terminal/attention waiter, use an agreed finite snapshot budget. If none was supplied for accepted bounded-best-effort observation, use at most two reads and at most one unchanged result. Exhaustion remains incomplete. An older-turn pagination cursor is not a forward-observation cursor. If the user requires terminal coordination, resolve this capability gap before creating the task.

A visible `send_message_to_thread` is best-effort delivery, not a callback that wakes or resumes an ended parent. Continue only with an active observer or a verified external observer as the [shared observation contract](../task-contract.md#observation-results) requires.

Record the raw result and finish the setup gate before making execution claims. In surfaces that document created-task directives, emit `::created-thread{threadId="..."}` for the confirmed ready task, or `::created-thread{clientThreadId="..."}` for unresolved queued setup. Label a setup handle non-operable. Use no directive when the current surface does not support it. A coordinator handoff returns this evidence without starting a second observer.

## Tier-2 CLI and cross-host dispatch

Run local or SSH Codex CLI workers with `shell=False` `argv` arrays from `~/.config/skills-ii/fleet.json` and unset `OPENAI_API_KEY` so subscription/OAuth auth is used instead of metered API billing:

- **Worker launch** (isolated worktree, `< /dev/null` prevents background/tmux stdin hangs):

```sh
env -u OPENAI_API_KEY codex exec --cd <worktree> --sandbox workspace-write "<brief>" < /dev/null
```

- **Cold read-only reviewer launch** (fresh session, no maker reasoning, read-only sandbox):

```sh
env -u OPENAI_API_KEY codex exec --cd <worktree> -s read-only "<review-brief>" < /dev/null
```

- **Resume exact persisted session** (idle writer only, verified rollout under `CODEX_HOME`):
  Before resuming, run the full pre-resume safety checks in [agent-communication/references/codex.md#continue-an-idle-persisted-session](../../../agent-communication/references/codex.md#continue-an-idle-persisted-session) and [reconcile a queue when another server may own the thread](../../../agent-communication/references/codex.md#reconcile-a-queue-when-another-server-may-own-the-thread) — resolve the owning `CODEX_HOME` state root, corroborate writer-lock / owning-controller turn activity (a lock file or `notLoaded` alone is insufficient), and forbid resuming any ephemeral session, active writer, or unresolved ID:

```sh
env -u OPENAI_API_KEY codex -C <cwd> resume <session-id>
# or non-interactive single turn:
env -u OPENAI_API_KEY codex exec resume <session-id> "<follow-up>" < /dev/null
```

## Guardrails

- Check `codex --version` / `--help` on the target host before first dispatch; desktop-bundled and shell `codex` binaries may differ.
- Never run `codex exec` against the coordinator or main checkout for writable work unless `direct-local` was explicitly authorized.
- For SSH hosts, execute `codex` on the owning host over `ssh <host>` with `< /dev/null` and capture the exact thread/session ID from structured output before tracking.
