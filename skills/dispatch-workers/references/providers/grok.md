# Provider: Grok and Label-Queued Remote Runners

Load only when dispatching work to a Grok runtime or a label-queued external/remote bot (`grok-bot` pattern). Shared ownership, prompt core, checkout gates, and setup-handle rules live in [task-contract.md](../task-contract.md).

## Dispatch modes

| Mode | When to use | Tracking / completion gate |
|---|---|---|
| Label-queued remote runner (`grok-bot`) | Task requires external dashboards, remote consoles, or host privileges unavailable locally | Terminal outcome label (`grok-bot-done` / `grok-bot-blocked`) + post-condition proof |
| Direct Grok CLI (`grok`) | Local or SSH host in `~/.config/skills-ii/fleet.json` has `grok` enabled | Exact session ID + stdout/ACP result + independent repo check |

## Label-queued external / remote bot handoff (`grok-bot`)

When a task requires privileges or consoles unavailable on local worker hosts (external cloud dashboards, DNS/registrar panels, remote host consoles, or cross-agent external administration), dispatch via the repository's label-queued issue runner (`grok-bot` or the queue label configured in `.agents/orchestration.json`):

1. **Zero secrets in issues**: Never write API keys, tokens, passwords, session cookies, or private host credentials into the issue title, body, or comments. Name only the credential store or path on the runner host where the remote bot reads them.
2. **Structured handoff issue**: Open or update an issue titled `<Runner>: <concise action>` with the queue label (`grok-bot`), including:
   - why the remote runner handoff is required;
   - exact steps or target outcome and post-condition verification checks;
   - related issue/PR links (`Refs #N`, never `Closes #N`); and
   - explicit owner-approval proof if the action falls under owner-reserved authority.
3. **Re-queuing an existing issue**: Requeue only an authorized new action/revision after prior effects are reconciled and the prior writer is terminal or has released ownership. Missing acknowledgement or outcome labels do not authorize retry. Preserve prior evidence, update the instructions, clear stale outcome labels, and remove/re-add the queue label.
4. **Outcome-label verification**: Never infer pickup or completion from free-form comment text alone. Confirm the remote runner applied its terminal outcome label (for example `grok-bot-done` vs `grok-bot-blocked`) and verify the linked post-condition before unblocking dependent work.

## Direct Grok CLI / API dispatch

When `~/.config/skills-ii/fleet.json` or `.agents/orchestration.json` enables direct `grok` CLI execution:

- **Prefer [safe_exec.py](../../scripts/safe_exec.py)** (`<skill-dir>` = directory containing `dispatch-workers/SKILL.md`; strictly non-Chief, exits `2` if `SKILLS_II_ROLE=chief`), which validates `fleet.json`, scrubs metered/role env vars (including `XAI_API_KEY` and `SKILLS_II_ROLE`), and delivers briefs with `shell=False`:

```sh
python3 <skill-dir>/scripts/safe_exec.py dispatch \
  --provider grok --role worker \
  --cwd <worktree> --brief-file <brief.txt>
```

- **Feature-detect first**: Verify the installed `grok` binary (`grok --help`, `grok agent stdio`) on the target host before first dispatch; installed flags can differ from web docs.
- **Metered spend & POSIX `unset` + heredoc fallback** (verified against `grok 1.0.13`): Always unset `XAI_API_KEY` and `SKILLS_II_ROLE` inside a POSIX subshell before every subscription/OAuth launch so metered API credits are never billed implicitly, and deliver briefs via a single-quoted heredoc `<<'SKILLS_II_BRIEF_EOF'` with `--single=` and `< /dev/null` so brief text never undergoes shell expansion and background shells never hang on stdin (require explicit owner spend authorization before any metered `XAI_API_KEY` API dispatch):

```sh
(
  unset XAI_API_KEY SKILLS_II_ROLE
  brief=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal worker brief>
SKILLS_II_BRIEF_EOF
)
  grok "--single=$brief" < /dev/null
)
```

- **Soft read-only reviewer fallback** (when soft-R0 is acceptable; for strict `R0`/`R0+split` cross-dispatch to Claude or Codex):

```sh
(
  unset XAI_API_KEY SKILLS_II_ROLE
  brief=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal review brief>
SKILLS_II_BRIEF_EOF
)
  grok --permission-mode plan --disable-web-search "--single=$brief" < /dev/null
)
```

- **Idle-only resume & pre-resume checks**: Follow [agent-communication/references/grok.md#grok-build](../../../agent-communication/references/grok.md#grok-build) before resuming — verify the session is idle and persisted, resume strictly by exact ID inside a POSIX subshell `unset`, never `--continue`, and never probe private leader sockets or start a second writer:

```sh
(
  unset XAI_API_KEY SKILLS_II_ROLE
  grok --resume <session-id>
)
# or non-interactive single-turn follow-up:
(
  unset XAI_API_KEY SKILLS_II_ROLE
  followup=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal follow-up>
SKILLS_II_BRIEF_EOF
)
  grok --resume <session-id> "--single=$followup" < /dev/null
)
```

- **Session-creation distinction**: Never treat `--session-id` as resume; local CLI `--session-id` starts a new conversation unless paired with `--fork-session`.
- **Cold review**: For strict zero-exfiltration `R0` or `R0+split` cold reviews, cross-dispatch to Claude or Codex (`safe_exec.py dispatch --provider claude|codex --role reviewer --profile R0 ...`) where verified offline/zero-MCP flags are enforced; never pass maker reasoning or reuse a writable session.
