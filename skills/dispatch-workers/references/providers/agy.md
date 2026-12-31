# Provider: Antigravity (`agy`)

Load only when dispatching a worker or cold reviewer to Antigravity (flags verified against `agy 1.6.1 --help`; headless permission behaviour below is observed on `agy 1.6.1`, not documented). Shared ownership, prompt core, and checkout gates live in [task-contract.md](../task-contract.md).

## Tier-1 native dispatch (Antigravity caller)

1. **In-session subagents**: Use `invoke_subagent` with `Workspace: "share"` or `"branch"` for writable workers and `Workspace: "inherit"` for soft read-only reviewers. Leave `Model` on `"inherit"` unless the user or trusted config specifies a tier.
2. **Swarm board workers**: Use `swarm` (`action: "add"`, `workspace: "share"` or `"branch"`) when coordinating multiple workers on a shared board; omit `fork` for cold reviewers so checker reasoning stays independent.
3. **Strict `R0` & `R0+split` cross-dispatch**: Never use a Tier-1 Antigravity workspace subagent for `R0+split` web lookup or strict zero-network `R0` reviews; cross-dispatch via Tier-2 to Claude or Codex using [safe_exec.py](../../scripts/safe_exec.py).

## Tier-2 CLI and cross-host dispatch

Prefer [safe_exec.py](../../scripts/safe_exec.py) (`<skill-dir>` = directory containing `dispatch-workers/SKILL.md`; strictly non-Chief, exits `2` if `SKILLS_II_ROLE=chief`), which enforces `.agents/hooks.json`, scrubs metered/role env vars (including `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_GENAI_USE_VERTEXAI`, `AGY_ADC_AUTH`, `GOOGLE_APPLICATION_CREDENTIALS`, and `SKILLS_II_ROLE`), and delivers briefs with `shell=False`:

```sh
python3 <skill-dir>/scripts/safe_exec.py dispatch \
  --provider agy --role worker \
  --cwd <worktree> --brief-file <brief.txt> [--agy-settings <settings.json>]
```

When running a manual shell fallback, always use a **POSIX subshell `unset`** of all five Google/Vertex auth keys plus `SKILLS_II_ROLE`, paired with a **single-quoted heredoc `<<'SKILLS_II_BRIEF_EOF'`** and `< /dev/null`:

```sh
unset GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI AGY_ADC_AUTH GOOGLE_APPLICATION_CREDENTIALS SKILLS_II_ROLE
```

### Headless permissions and model choice

- **Every headless `-p` run (worker, reviewer, resume) — observed:** `-p` cannot show a permission prompt, so any tool call that needs one is soft-denied and the run can end with **no output at all**. Pass `--settings <file>` (session-only, never saved; via `safe_exec.py dispatch --agy-settings <file>`) with a `permissions.allow` list of prefix rules, for example `{"permissions": {"allow": ["command(grep)", "command(ls)", "command(git log)", "command(git diff)"]}}`. Rules match by command prefix with no wildcards; compound commands (`;`, `&&`, `||`, pipes) do not match, so tell the worker to run one simple command per call. A reviewer's list holds read-only commands only.
- **Model:** inherit the configured model unless an authorized override applies (see [SKILL.md](../../SKILL.md)). Before launch, use `agy models` to check that the configured or override model ID exists for the current sign-in (availability depends on sign-in method and plan; `agy login --status` checks sign-in); never hardcode or invent model IDs.

### Mandatory pre-launch guard check

Before launching any non-plan `agy` worker that can edit files or run shell commands, verify `.agents/hooks.json` exists and configures the repository's fail-closed `PreToolUse` guard. `safe_exec.py --provider agy` **unconditionally** requires `<cwd>/.agents/hooks.json` for both `--role worker` and `--role resume` (distinct from a plugin-root `hooks.json`); if missing or invalid, **fail closed** and refuse non-plan worker dispatch until hooks are configured.

- **Headless worker launch** (streaming JSON events, `< /dev/null`):

```sh
(
  unset GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI AGY_ADC_AUTH GOOGLE_APPLICATION_CREDENTIALS SKILLS_II_ROLE
  brief=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal worker brief>
SKILLS_II_BRIEF_EOF
)
  agy --settings <settings.json> --output-format stream-json "-p=$brief" < /dev/null
)
```

- **Cold read-only reviewer launch — `R0-soft` disclosure & fail-closed fallback**:
  `agy 1.6.1` supports `--mode plan --sandbox`, which prevents file writes but **lacks a hard per-run web/MCP kill flag** (`R0-soft` only). A sandboxed run may also request `BypassSandbox` for some commands (for example `git` reading system paths), so treat plan+sandbox as `R0-soft`, never as a hard boundary.
  - When policy requires **strict `R0`** (zero web/MCP) or **`R0+split`** (Tier-2 empty-dir lookup), cross-dispatch to Claude or Codex via `safe_exec.py dispatch --provider claude|codex --role reviewer --profile R0 ...`.
  - `safe_exec.py --strict-r0` refuses `agy` with exit `2`. If policy requires strict `R0` and neither `claude` nor `codex` is available, **fail closed** (refuse silent downgrade to `R0-soft`) and escalate via `Decide:`.
  - When `R0-soft` is explicitly acceptable:

```sh
(
  unset GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI AGY_ADC_AUTH GOOGLE_APPLICATION_CREDENTIALS SKILLS_II_ROLE
  brief=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal review brief>
SKILLS_II_BRIEF_EOF
)
  agy --mode plan --sandbox --settings <readonly-settings.json> --output-format stream-json "-p=$brief" < /dev/null
)
```

- **Resume exact conversation** (idle conversation only; never `--continue`):
  Before resuming, run the pre-resume safety checks in [agent-communication/references/antigravity.md#local-brain-transcripts](../../../agent-communication/references/antigravity.md#local-brain-transcripts) and [caller-owned workers and exact-ID continuation](../../../agent-communication/references/antigravity.md#caller-owned-workers-and-exact-id-continuation) — verify exact-ID turn state metadata-first (via `inspect_jsonl.py --backend agy`, using `--tail-bytes` on >16 MB transcripts) alongside live process evidence to prove the conversation is idle before continuing:

```sh
(
  unset GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI AGY_ADC_AUTH GOOGLE_APPLICATION_CREDENTIALS SKILLS_II_ROLE
  agy --conversation <id>
)
# or non-interactive single-turn follow-up:
(
  unset GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_USE_VERTEXAI AGY_ADC_AUTH GOOGLE_APPLICATION_CREDENTIALS SKILLS_II_ROLE
  followup=$(cat <<'SKILLS_II_BRIEF_EOF'
<literal follow-up>
SKILLS_II_BRIEF_EOF
)
  agy --settings <settings.json> --conversation <id> "-p=$followup" < /dev/null
)
```

## Guardrails

- Multi-turn caller-owned headless streams use `--input-format stream-json --output-format stream-json`; retain the observed conversation ID from the stream header.
- Never kill an idle `agy` subagent whose workspace has unlanded changes; land or extract its diff before retiring.
