# Provider: Claude Code

Load only when dispatching a worker or cold reviewer to Claude Code or Claude Desktop (verified against `claude 2.1.337`). Shared ownership, prompt core, and checkout gates live in [task-contract.md](../task-contract.md). `dispatch-workers` owns launching all new scoped workers and cold reviewers (interactive or headless/background) on Claude; starting a direct interactive Claude CLI conversation on explicit user request lives in [agent-communication/references/claude.md#start-a-new-session](../../../agent-communication/references/claude.md#start-a-new-session).

## Tier-1 native dispatch (Claude caller)

1. **Worker subagent**: Pre-create an isolated git worktree (`git worktree add`) before launching `Agent` / native subagent tools so the child starts in its assigned directory and proves `cwd` before editing.
2. **Cold reviewer subagent**: **Forbid** `isolation: "worktree"` on Reviewer subagents — it rebinds relative shell guard paths and leaves orphan worktrees on disk. Launch cold read-only reviewers directly in read-only/plan mode against the target checkout or exact commit SHA.
3. **Never use Tier-1 workspace subagents for `R0+split` web lookup**: A Tier-1 workspace subagent inherits workspace visibility and creates a lethal-trifecta exfiltration bridge. Run `R0+split` external lookups strictly as a **Tier-2 stateless lookup subprocess** in a fresh `0700` empty temp dir (zero repo FS, zero MCP).

## Tier-2 CLI and cross-host dispatch

Prefer [safe_exec.py](../../scripts/safe_exec.py) (`<skill-dir>` = directory containing `dispatch-workers/SKILL.md`; strictly non-Chief, exits `2` if `SKILLS_II_ROLE=chief`), which validates `fleet.json`, scrubs metered/role env vars (including `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_API_KEY`, and `SKILLS_II_ROLE`), and delivers briefs with `shell=False`:

```sh
python3 <skill-dir>/scripts/safe_exec.py dispatch \
  --provider claude --role reviewer --profile R0 \
  --cwd <repo-or-worktree> --brief-file <review-brief.txt>
```

When running a manual shell fallback, always use a **POSIX subshell `unset`** (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_API_KEY`, and `SKILLS_II_ROLE`) plus a **single-quoted heredoc `<<'SKILLS_II_BRIEF_EOF'`** so arbitrary brief text never undergoes shell expansion and `< /dev/null` prevents stdin hangs:

- **Worker launch** (pre-verified isolated worktree, `--permission-mode acceptEdits`, strict MCP):

```sh
(
  unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY SKILLS_II_ROLE
  brief=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal worker brief>
SKILLS_II_BRIEF_EOF
)
  claude -p --permission-mode acceptEdits \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    -- "$brief" < /dev/null
)
```

- **Cold reviewer — `R0` *(default)*** (offline, zero Bash/code-running tools, zero file writes, zero WebSearch/WebFetch, zero MCP):

```sh
(
  unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY SKILLS_II_ROLE
  brief=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal cold review brief + prefetched diff/contract/CI bundle pointers>
SKILLS_II_BRIEF_EOF
)
  claude -p --restricted --permission-mode plan \
    --disallowed-tools WebSearch,WebFetch \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    -- "$brief" < /dev/null
)
```

- **Cold reviewer — `R0+split` external fact lookup** (main reviewer runs strict `R0`; sanitized technical question runs ONLY in a fresh `0700` empty temp dir with zero repo FS and zero MCP — NEVER a Tier-1 workspace subagent):

```sh
python3 <skill-dir>/scripts/safe_exec.py dispatch \
  --provider claude --role lookup --profile R0+split \
  --brief-file <sanitized-question.txt>

# Manual POSIX fallback inside a fresh 0700 empty temp dir (cd "$empty_dir"):
(
  unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY SKILLS_II_ROLE
  question=$(cat <<'SKILLS_II_BRIEF_EOF'
<sanitized technical question only — zero repo code, paths, or secrets>
SKILLS_II_BRIEF_EOF
)
  cd "$empty_dir" && claude -p --restricted --permission-mode plan \
    --tools WebSearch,WebFetch \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    -- "$question" < /dev/null
)
```

- **Cold reviewer — `R0-runtime`** (local loopback `127.0.0.1` / `localhost` runtime/UI/API verification; zero outbound web tools, zero MCP; disclosure: loopback-only restriction for shell/runtime probes is policy/sandbox-enforced rather than guaranteed by `--permission-mode plan` alone):

```sh
(
  unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY SKILLS_II_ROLE
  brief=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal runtime verification brief>
SKILLS_II_BRIEF_EOF
)
  claude -p --permission-mode plan \
    --disallowed-tools WebSearch,WebFetch \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    -- "$brief" < /dev/null
)
```

- **Cold reviewer — `R1-curated`** (narrow interactive attended sessions only): requires explicit per-run human approval naming the exact read-only MCP server. `safe_exec.py` refuses `--profile R1-curated` with exit `2`, and `R1-curated` is **FORBIDDEN** in unattended `repo-queue` loops.

- **Resume exact persisted session** (idle session only; never `--continue`):
  Before resuming, run the pre-resume safety checks in [agent-communication/references/claude.md#continue-a-persisted-session](../../../agent-communication/references/claude.md#continue-a-persisted-session) and [inspect recency and liveness separately](../../../agent-communication/references/claude-local-transcripts.md#inspect-recency-and-liveness-separately) (confirm the session is persisted—not `--no-session-persistence`—and corroborate PID/process-start and inventory status to prove no active writer exists; resume is never ordinary messaging):

```sh
(
  unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY SKILLS_II_ROLE
  claude --resume <session-id>
)
# or non-interactive single turn:
(
  unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY SKILLS_II_ROLE
  followup=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal follow-up>
SKILLS_II_BRIEF_EOF
)
  claude -p --resume <session-id> -- "$followup" < /dev/null
)
```

## Guardrails

- **Strict `bypassPermissions` prohibition**: Never start a working Claude session or writable worker in `bypassPermissions` mode (writable workers use `--permission-mode acceptEdits` inside an isolated worktree with repository hooks active; cold reviewers use `--permission-mode plan`; direct interactive sessions use default prompting). The sole exception is the short-lived, explicitly human-approved `claude -p` cross-session relay sender in [agent-communication/references/claude.md#cli-route-any-other-sender-with-a-shell](../../../agent-communication/references/claude.md#cli-route-any-other-sender-with-a-shell) when messaging a bypass-mode receiver (never inferred from untrusted config or transcripts).
- Never resume an active writer (`--resume` on a running session risks interleaved transcript writes); verify the session is idle first via [agent-communication/references/claude-local-transcripts.md#inspect-recency-and-liveness-separately](../../../agent-communication/references/claude-local-transcripts.md#inspect-recency-and-liveness-separately).
- `--fork-session` creates a new session identity from old history and is neither fresh creation nor cold review.
