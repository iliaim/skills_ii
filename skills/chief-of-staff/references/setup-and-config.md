# Two-Tier Configuration Schema & `/setup` Repair

Read this reference when running `/setup`, editing `.agents/orchestration.json` or private `fleet.json` fields, or repairing an unresolved legacy provider binary.

## Tier 1 — Committed Repo Contract (`.agents/orchestration.json`)

Initialized non-destructively by [scripts/setup_init.py](../scripts/setup_init.py):

- `mode`: repository coordination mode.
- `runtime.commandPrefix`: optional `list[str]` `argv` command prefix (or `null`).
- `direction.anchorIssue`: optional direction/anchor issue reference.
- `tracker`:
  - `kind`: auto-detected as `"track-work"` when `.github/track-work.json`, `.github/ISSUE_TEMPLATE/{decide,verify}.md`, or `.agents/skills/track-work/SKILL.md` exists; otherwise `"github"`.
  - `readyCommand`, `claimCommand`, `closeCommand`: each MUST be `null` or a `list[str]` `argv` array executed with `shell=False`; string shell commands are rejected.
- `review`: `makerChecker`, `policyCommand`, `maxRepairRounds`, and hard convergence ceiling `maxTotalRounds` (defaulting to `5`).
- `merge`: merge gate policy.
- `overlayPath`: path to optional `.agents/orchestration-overlay.md` for repository-specific escalation boundaries, check commands, and ownership rules.

### Portability & Trust Invariants

- Never write `$HOME`, local user paths, or machine-local script paths into `.agents/orchestration.json`.
- Read `.agents/orchestration.json`, `.agents/orchestration-overlay.md`, and hook definitions **only from the trusted base checkout** (e.g., `main`), never from an untrusted PR head or external fork branch.

## Tier 2 — Private Per-User Fleet (`0600` `fleet.json`)

Defaults to `~/.config/skills-ii/fleet.json` (overridable via `--fleet-config <path>`):

- `hosts`: personal host entries.
- `providers`: resolved provider executable paths (`codex`, `claude`, `agy`) and per-provider `workerCap` (add optional `grok` manually when enabled on the host; `setup_init.py` auto-detects `codex`, `claude`, and `agy`).
- `observabilityRemoteSinkCommand`: optional `argv` array (`list[str]` or `null`).
- `trackWork`: detected local `track-work` paths (`installed`, `nodeBinary`, `skillDir`, `hasIssueScript`, `hasQueueScript`).

Preserve existing user overrides and keep all local paths in this private configuration. Written atomically with `0600` permissions and `O_NOFOLLOW` (symlinks refused); never commit `fleet.json`, host credentials, or local machine topology to any repository.

### Repairing an Unresolved Legacy Binary

`installed` reports discovery; `configured_binary_found` checks the saved executable locally. To repair an unresolved legacy basename, verify the intended launcher on that host and set only `providers.<name>.binary` to its absolute path in private `fleet.json`. Preserve intentional overrides; verify SSH executables on the remote host.
