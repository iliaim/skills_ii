# Provider: Claude Code

Load only when dispatching a worker or cold reviewer to Claude Code or Claude Desktop. Shared ownership, prompt core, and checkout gates live in [task-contract.md](../task-contract.md). `dispatch-workers` owns launching all new scoped workers and cold reviewers (interactive or headless/background) on Claude; starting a direct interactive Claude CLI conversation on explicit user request lives in [agent-communication/references/claude.md#start-a-new-session](../../../agent-communication/references/claude.md#start-a-new-session).

## Tier-1 native dispatch (Claude caller)

1. **Worker subagent**: Pre-create an isolated git worktree (`git worktree add`) before launching `Agent` / native subagent tools so the child starts in its assigned directory and proves `cwd` before editing.
2. **Cold reviewer subagent**: **Forbid** `isolation: "worktree"` on Reviewer subagents — it rebinds relative shell guard paths and leaves orphan worktrees on disk. Launch cold read-only reviewers directly in read-only/plan mode against the target checkout or exact commit SHA.

## Tier-2 CLI and cross-host dispatch

Unset `ANTHROPIC_API_KEY` before every launch so Claude uses subscription/OAuth auth rather than metered API credits, and lock down MCP surfaces with `--strict-mcp-config --mcp-config '{"mcpServers":{}}'` unless the task contract explicitly names a required server:

- **Worker launch** (pre-verified worktree, interactive or headless `-p` with `< /dev/null`):

```sh
env -u ANTHROPIC_API_KEY claude -p --permission-mode acceptEdits \
  --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
  "<brief>" < /dev/null
```

- **Cold read-only reviewer launch** (`--permission-mode plan`, zero write permissions, strict MCP):

```sh
env -u ANTHROPIC_API_KEY claude -p --permission-mode plan \
  --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
  "<review-brief>" < /dev/null
```

- **Resume exact persisted session** (idle session only; never `--continue`):
  Before resuming, run the pre-resume safety checks in [agent-communication/references/claude.md#continue-a-persisted-session](../../../agent-communication/references/claude.md#continue-a-persisted-session) and [inspect recency and liveness separately](../../../agent-communication/references/claude.md#inspect-recency-and-liveness-separately) (confirm the session is persisted—not `--no-session-persistence`—and corroborate PID/process-start and inventory status to prove no active writer exists; resume is never ordinary messaging):

```sh
env -u ANTHROPIC_API_KEY claude --resume <session-id>
# or non-interactive single turn:
env -u ANTHROPIC_API_KEY claude -p --resume <session-id> "<follow-up>" < /dev/null
```

## Guardrails

- **Strict `bypassPermissions` prohibition**: Never start a working Claude session or writable worker in `bypassPermissions` mode (writable workers use `--permission-mode acceptEdits` inside an isolated worktree with repository hooks active; cold reviewers use `--permission-mode plan`; direct interactive sessions use default prompting). The sole exception is the short-lived, explicitly human-approved `claude -p` cross-session relay sender in [agent-communication/references/claude.md#cli-route-any-other-sender-with-a-shell](../../../agent-communication/references/claude.md#cli-route-any-other-sender-with-a-shell) when messaging a bypass-mode receiver (never inferred from untrusted config or transcripts).
- Never resume an active writer (`--resume` on a running session risks interleaved transcript writes); verify the session is idle first via [agent-communication/references/claude.md#inspect-recency-and-liveness-separately](../../../agent-communication/references/claude.md#inspect-recency-and-liveness-separately).
- `--fork-session` creates a new session identity from old history and is neither fresh creation nor cold review.
