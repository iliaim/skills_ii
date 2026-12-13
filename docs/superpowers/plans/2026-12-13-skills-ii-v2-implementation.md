# Skills II v2 Implementation Plan

> **For agentic workers:** Implement each slice in its own isolated worktree with strictly disjoint file ownership. Slices 1, 2, and 3 have zero overlapping files and run in parallel; Slice 4 runs after Slices 1–3 land so all relative Markdown links to newly created scripts resolve cleanly on disk.

**Goal** — Deliver the Skills II v2 architecture upgrade across packaging, native `track-work` integration, stateless core primitives, mechanical security hardening, 4-profile cold review, and adaptive supervision contracts.

**Architecture** — Four strictly disjoint slices implementing the [Skills II v2 Architecture Design](../specs/2026-12-13-skills-ii-v2-architecture-design.md) in Python 3 stdlib with zero third-party runtime dependencies, zero localhost HTTP servers, and mechanical enforcement of Chief and cold-reviewer boundaries.

**Tech stack** — Python 3.14 (stdlib only for runtime scripts), POSIX `/bin/sh` hook wrappers, JSON manifests, Markdown/YAML Agent Skills, `pytest`, `agy plugin validate . --strict`, `claude plugin validate .`, and `skillevaluator validate`.

**Spec** — [Skills II v2 Architecture Design](../specs/2026-12-13-skills-ii-v2-architecture-design.md).

## Global constraints

- **Public hygiene**: Never write private user home paths, mounted volume paths, secrets, or private brand tokens anywhere in tracked files (`tests/test_public_hygiene.py`). Use `~`, `$HOME`, or `/Users/example`.
- **Link integrity**: Every relative Markdown link in `README.md`, `docs/**/*.md`, and `skills/**/*.md` must resolve on disk.
- **Standalone stdlib scripts**: Every script under `scripts/` and `skills/*/scripts/` uses Python 3 standard library only (no `pip` dependencies at runtime).
- **Strict disjoint file ownership**: Each file below belongs to **exactly one** slice. Do not modify files assigned to another slice.
- **Pinned cross-slice interfaces** (enabling parallel execution of Slices 1, 2, and 3):
  - `chief_guard.py` (Slice 3) preserves exported frozensets `_WRITE_TOOLS`, `_SHELL_TOOLS`, `_DENIED_TOOLS` with identical tool names so [tests/test_packaging_manifests.py](../../../tests/test_packaging_manifests.py) (Slice 1) stays compatible before and after Slice 3.
  - `chief_journal.py` (Slice 2) exports `append_event`, `read_events`, `compact_journal`, and `default_journal_path` and accepts `--journal PATH` on CLI; `briefing_board.py` (Slice 2) consumes it and accepts `--collect`, `--repo-root`, `--fleet-config`, `--journal`, `--cache`, `--snapshot`, `--format`.
  - `setup_init.py` (Slice 2) keeps `--repo-root` and `--fleet-config` flags; `chief_guard.py` (Slice 3) validates those exact flag names plus `--snapshot`, `--journal`, `--cache` (rejecting removed `--live-bootstrap-file` and unknown output flags) and cross-skill scripts `chief_journal.py`, `inspect_jsonl.py`, and `gate_check.py`.
  - `inspect_jsonl.py` (Slice 2) preserves the exact `_open_regular` 5-tuple return signature `(handle, descriptor_stat, absolute, directory_fd, basename)` relied upon by `test_inspect_jsonl.py`.

## Disjoint File Ownership Map

| Slice | Parallelism | Owned files (Create / Modify) |
| --- | --- | --- |
| **Slice 1** — Packaging, Manifest Sync, `--doctor`, & Invariant Registry | Parallel (Wave 2A) | `scripts/sync_manifests.py` *(new)*, `scripts/install.py`, `plugin.json`, `hooks.json`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.claude-plugin/hooks.json`, `.codex-plugin/plugin.json`, `.codex-plugin/hooks.json`, `.agents/plugins/marketplace.json`, `skills/chief-of-staff/references/wake-hooks.md`, `tests/test_packaging_manifests.py`, `tests/invariants_registry.json` *(new)*, `tests/test_invariants_registry.py` *(new)* |
| **Slice 2** — Stateless Core Primitives & `track-work` Integration | Parallel (Wave 2A) | `skills/chief-of-staff/scripts/chief_journal.py` *(new)*, `skills/chief-of-staff/scripts/setup_init.py`, `skills/chief-of-staff/scripts/briefing_board.py`, `skills/chief-of-staff/assets/briefing-template.html`, `skills/agent-session-investigation/scripts/inspect_jsonl.py`, `skills/orchestrate-agents/scripts/gate_check.py` *(new)*, `skills/chief-of-staff/tests/test_chief_journal.py` *(new)*, `skills/chief-of-staff/tests/test_setup_and_redact.py`, `skills/chief-of-staff/tests/test_briefing_board.py`, `skills/agent-session-investigation/tests/test_inspect_jsonl.py`, `skills/orchestrate-agents/tests/test_gate_check.py` *(new)* |
| **Slice 3** — Security Hardening (`chief_guard.py` & `safe_exec.py`) | Parallel (Wave 2A) | `skills/chief-of-staff/scripts/chief_guard.py`, `skills/chief-of-staff/tests/test_chief_guard.py`, `skills/dispatch-workers/scripts/safe_exec.py` *(new)*, `skills/dispatch-workers/tests/test_safe_exec.py` *(new)* |
| **Slice 4** — Skill Contracts, `R0`/`R0+split` Provider Docs, Adaptive Controls, & README | Blocked by Slices 1, 2, 3 (Wave 2B) | `skills/chief-of-staff/SKILL.md`, `skills/chief-of-staff/references/modes.md`, `skills/orchestrate-agents/SKILL.md`, `skills/orchestrate-agents/references/modes/repo-queue.md`, `skills/dispatch-workers/SKILL.md`, `skills/dispatch-workers/references/providers/claude.md`, `skills/dispatch-workers/references/providers/codex.md`, `skills/dispatch-workers/references/providers/agy.md`, `skills/dispatch-workers/references/providers/grok.md`, `skills/agent-communication/SKILL.md`, `skills/agent-session-investigation/SKILL.md`, `skills/dispatch-workers/tests/test_dispatch_contracts.py`, `skills/orchestrate-agents/tests/test_orchestrate_contracts.py`, `skills/chief-of-staff/tests/test_chief_contracts.py` *(new)*, `README.md` |

Verify disjointness: zero file paths appear in more than one row above.

## Intentional Existing Test Updates

The following existing tests check v1 behaviors that v2 intentionally replaces or tightens; each owning slice MUST update them explicitly rather than leaving stale assertions:

1. **`skills/chief-of-staff/tests/test_briefing_board.py` (Slice 2)**: Delete `LiveBriefingServer` / SSE HTTP server tests (`test_live_server_security_sse_concurrency_and_clean_shutdown`, `test_live_server_heartbeat_slow_client_drop_and_idle_shutdown`, `test_publish_state_eviction_rearms_idle_timer_without_unregister_and_preserves_rejected_symlink`) when removing the dead ~400L SSE server; keep static `0600` XSS/CSP snapshot tests and add `--collect` parallel timeout, `track-work` exit-0/exit-6 partial coverage, generic `gh` fallback, and display-only `[stale]` cache tests.
2. **`skills/chief-of-staff/tests/test_chief_guard.py` (Slice 3)**:
   - Remove the `120 <= len(lines)` floor on `chief-of-staff/SKILL.md` (replace with upper ceiling `len(lines) <= 240` and estimated token ceiling `len(text) // 4 <= 5000`).
   - Update lines 204 (`'echo "status: $(git status)"'`) and 210 (`f'echo ok > "{REPO_ROOT}/.agents/orchestration.json"'`): under v2's strict metacharacter/redirection ban, both commands are now **denied** with crisp self-correcting hints (Chief writes `.agents/orchestration.json` via `Write`/`Edit`, never shell redirection or `$()` substitution). Move them into the denied-bypass test matrix.
   - Update line 265 (`--live-bootstrap-file=/repo/src/url.txt`): keep verifying `--live-bootstrap-file` is denied (removed/unknown output flag on `briefing_board.py`) and add explicit denials for `--cache /repo/src/cache.json` and `--journal /repo/src/journal.jsonl`.
   - Add tests for all 8 closed bypasses (including `git -C` under Chief-writable roots, `git --git-dir`, `$VAR` expansion on non-`echo`/`printf`, `setup_init.py` omitted `--repo-root` with bad `cwd`, symlinked `track-work` installs vs leaf `.mjs` symlinks), read-only `track-work`, cross-skill trusted scripts (`chief_journal.py`, `inspect_jsonl.py`, `gate_check.py`), native CLI introspection, and explicit denial of `safe_exec.py` and unknown tools.
3. **`skills/dispatch-workers/tests/test_dispatch_contracts.py` (Slice 4)**:
   - Replace `120 <= len(lines) <= 240` floor with upper token ceiling (`<= 5,000` tokens) and `len(description) <= 350`.
   - Update line 142 (`assert "env -u XAI_API_KEY" in grok_text`) to assert POSIX subshell `unset` + `<<'SKILLS_II_BRIEF_EOF'` across all four `providers/*.md` files alongside `safe_exec.py` and `R0`/`R0+split` flags. Keep `< /dev/null` on non-heredoc/resume commands so existing stdin-hang protection stays verified.
4. **`skills/orchestrate-agents/tests/test_orchestrate_contracts.py` (Slice 4)**:
   - Replace `120 <= len(lines) <= 240` floor with upper token ceiling (`<= 5,000` tokens) and `len(description) <= 350`.
   - Update line 119 to verify `Waiting:` + separate `Review by: <UTC>` (or `<!-- track-work:wait ... -->`) in `repo-queue.md` while keeping single-line `Waiting: <who> | ends when <condition> | re-check <UTC>` in `thread-graph.md`.

---

### Slice 1 — Packaging, Manifest Sync, `--doctor`, & Invariant Registry

**Consumes** — Section 1 (Single-Owner Invariant Rule, token ceiling, hop depth `<= 2`) and Section 5 (Packaging Sync, Hook Hardening, `--doctor`) of the spec.

**Produces** — Single-source manifest sync (`scripts/sync_manifests.py`), hardened `.claude-plugin/hooks.json` and tightened `.codex-plugin/hooks.json`, cleaned `wake-hooks.md`, `scripts/install.py --doctor`, and the executable `INV-*` invariant registry (`tests/invariants_registry.json` + `tests/test_invariants_registry.py`).

#### Implementation steps

- [ ] **Create `scripts/sync_manifests.py`**:
  - Read canonical metadata from root `plugin.json` (`name`, `version`, `description`, `author`, `homepage`, `repository`, `license`, `keywords`, `extensions.com.openai.interface`).
  - Sync shared fields into `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.codex-plugin/plugin.json`, and `.agents/plugins/marketplace.json` preserving provider-specific keys (`$schema`, `skills`, `hooks`, `source`, `policy`, `category`).
  - Support `--check` (exits `0` if zero drift, `1` with unified diff summary if drifted) and default write mode. Run it once so all 5 manifests are normalized cleanly.
- [ ] **Harden `.claude-plugin/hooks.json`, tighten `.codex-plugin/hooks.json`, and clean `skills/chief-of-staff/references/wake-hooks.md`**:
  - Update `.claude-plugin/hooks.json` `PreToolUse` command to a pure-shell non-chief fast-path + strict absolute-path `CLAUDE_PLUGIN_ROOT` check that exits `0` immediately when `SKILLS_II_ROLE != chief` and fails closed (`exit 2`, stderr diagnostic) when `SKILLS_II_ROLE=chief` and `CLAUDE_PLUGIN_ROOT` is unset, non-absolute, or missing `chief_guard_hook.sh`.
  - Update `.codex-plugin/hooks.json` `matcher` from `"*"` to `"Edit|Write|MultiEdit|NotebookEdit|apply_patch|Bash|bash|Shell|shell|exec_command|shell_command|write_stdin|delete_file|remove_file|move_file|rename_file"` while preserving its pure-shell fast-path and unset-root fail-closed command.
  - Update `skills/chief-of-staff/references/wake-hooks.md` to remove the no-op `SessionStart` (`briefing_board.py --help >/dev/null`) and `Stop` (`true`) examples, document the hardened Claude/Codex hooks, and document `python3 scripts/install.py --doctor`.
- [ ] **Add `--doctor` to `scripts/install.py`**:
  - Add `--doctor` (mutually exclusive with `--check` and `--uninstall`) and `--json` output flag.
  - Detect and report: (1) cross-root duplicate skills across `antigravity`, `claude`, `codex`, and `universal` (`~/.agents/skills`); (2) inactive `chief_guard` hooks (skill-only Claude/Codex installs lacking active plugin/hook wiring, non-executable `chief_guard_hook.sh`, missing `python3`); (3) broken/mismatched symlinks and legacy removed skill dirs (`delegate-to-thread`, `orchestrate-threads`); and (4) manifest drift via `sync_manifests.py` logic (skipped gracefully when `scripts/sync_manifests.py` is absent, such as in a copied standalone plugin install). Exit `0` when healthy, `1` on errors/duplicates/broken installs.
- [ ] **Create `tests/invariants_registry.json` & `tests/test_invariants_registry.py` and expand `tests/test_packaging_manifests.py`**:
  - Register canonical `INV-01`..`INV-16` invariants in `tests/invariants_registry.json` (each with unique `id`, `category`, single existing canonical Markdown `owner` file under `skills/*/SKILL.md` or existing `references/*.md` — NEVER a Slice 2/3 script, `summary`, and symbolic `enforced_by`).
  - In `tests/test_invariants_registry.py`, assert unique IDs, single existing `owner` file per invariant (treating `enforced_by` as symbolic metadata in Slice 1 so Wave 2A passes in parallel; Slice 4's `test_chief_contracts.py` asserts every `enforced_by` path resolves on disk), upper token ceiling `len(text) // 4 <= 5000` on all 5 `skills/*/SKILL.md` files, valid YAML frontmatter (`name`, `license: MIT`, `1 <= len(description) <= 1024`), and reference hop depth `<= 2` scoped explicitly to `skills/*/references/**/*.md` (excluding archival `dispatch-workers/research/*.md`). (Strict `<= 350`-char description enforcement runs in Slice 4 once all 5 `SKILL.md` descriptions are tightened.)
  - In `tests/test_packaging_manifests.py`, add tests for `sync_manifests.py --check`, unset `CLAUDE_PLUGIN_ROOT` fail-closed (Chief -> exit `2`; non-Chief -> exit `0`), tightened Codex matcher coverage against `NON_AGY_GUARDED_TOOLS | {"apply_patch", "delete_file", "remove_file", "move_file", "rename_file"}`, and `install.py --doctor` catching synthetic duplicate roots and inactive hooks.

#### Acceptance criteria (Slice 1)
- [ ] AC1: `python3 scripts/sync_manifests.py --check` exits `0` on the repo and exits `1` when any manifest field drifts from `plugin.json`.
- [ ] AC2: `.claude-plugin/hooks.json` passes fast (`exit 0`, no Python) for non-Chief and fails closed (`exit 2`) for `SKILLS_II_ROLE=chief` when `CLAUDE_PLUGIN_ROOT` is unset; `.codex-plugin/hooks.json` tightens matcher to all guarded write/shell/destructive tools without breaking non-Chief fast path or unset-root fail-closed.
- [ ] AC3: `python3 scripts/install.py --doctor` detects cross-root duplicate skills, inactive `chief_guard` hooks, broken symlinks, and legacy skill dirs in isolated temp-dir tests.
- [ ] AC4: `tests/invariants_registry.json` + `tests/test_invariants_registry.py` enforce single-owner `INV-*` records, `<= 5,000`-token `SKILL.md` ceiling, and `<= 2` reference hop depth; `agy plugin validate . --strict` and `claude plugin validate .` pass.

#### Verification (Slice 1)
```sh
python3 scripts/sync_manifests.py --check
python3 -m pytest -q tests/test_packaging_manifests.py tests/test_invariants_registry.py tests/test_public_hygiene.py
agy plugin validate . --strict
claude plugin validate .
```

---

### Slice 2 — Stateless Core Primitives & `track-work` Integration

**Consumes** — Section 2 (`setup_init.py`, `chief_journal.py`, `briefing_board.py --collect`) and Section 3 (`inspect_jsonl.py` tail/slice, `gate_check.py`) of the spec.

**Produces** — `chief_journal.py`, upgraded `setup_init.py`, SSE-free `briefing_board.py` with `--collect` + cleaned `briefing-template.html`, upgraded `inspect_jsonl.py` with `--tail-bytes`/`--slice-lines`, `gate_check.py`, and full offline unit test coverage.

#### Implementation steps

- [ ] **Create `skills/chief-of-staff/scripts/chief_journal.py` + `skills/chief-of-staff/tests/test_chief_journal.py`**:
  - Implement ~120L stdlib-only append-only JSONL journal at `${XDG_STATE_HOME:-~/.local/state}/skills-ii/chief-journal.jsonl`.
  - Enforce `0700` dir, `0600` file, `O_NOFOLLOW`, sibling `.lock` file with `fcntl.flock(LOCK_EX)`, `redact.scrub_data()` scrubbing on every write, strict event kind allowlist (`mode`, `decision`, `wait`, `briefing_cursor`, `session_pointer`, `rate_limit`, `relaunch`), and atomic auto-compaction when size exceeds `512 KiB`.
  - Test secret scrubbing, symlink/traversal refusal, `0600` mode, concurrent append safety, `read --since/--kind`, and >512 KiB auto-compaction.
- [ ] **Upgrade `skills/chief-of-staff/scripts/setup_init.py` + `skills/chief-of-staff/tests/test_setup_and_redact.py`**:
  - Auto-detect repo `track-work` signals (`.github/track-work.json`, `.github/ISSUE_TEMPLATE/{decide,verify}.md`, or `.agents/skills/track-work/SKILL.md`) to set `"tracker.kind": "track-work"` in `.agents/orchestration.json` (never writing user home paths into Tier-1 config; non-`track-work` repos remain `"github"`). Add `"review.maxTotalRounds": 5` default while keeping `"review.maxRepairRounds"` intact.
  - Probe local `node` + `track-work` skill installation (`installed`, `nodeBinary`, `skillDir`, `hasIssueScript`, `hasQueueScript`) into Tier-2 private `0600` `fleet.json` under `"trackWork"`.
  - Add unit tests verifying both `track-work` and generic `github` repos, zero home-path leakage in `.agents/orchestration.json`, and non-destructive preservation of custom overrides.
- [ ] **Refactor `skills/chief-of-staff/scripts/briefing_board.py`, clean `assets/briefing-template.html`, & update `tests/test_briefing_board.py`**:
  - Delete `LiveBriefingServer`, `_BriefingRequestHandler`, `_parse_cookie_value`, `--live-bootstrap-file`, `--max-sse-clients`, `--idle-timeout-seconds`, the `EventSource("./events")` block in `briefing-template.html`, and the now-unneeded `connect-src 'self'` directive from `_static_csp`.
  - Keep `render_html(state)` and `write_snapshot(output_path, state)` with strict SHA-256 CSP `<meta>` and `0600` `O_NOFOLLOW` writes; support `[stale]` and `[partial coverage]` status badges in `briefing-template.html`.
  - Add `--collect` parallel collector (`ThreadPoolExecutor`: 2s git, 3s native, 5s tracker, **8s hard global ceiling**):
    - Parse GitHub `origin` remote (SSH + HTTPS + `O/R` regex; gracefully degrade without failing when no GitHub remote exists). Validate `fleet.json` `trackWork.skillDir` (expand `~`, reject `..`/leaf symlinks/Chief-writable/`/tmp` roots) before invoking scripts.
    - In `track-work` mode: run `node <skillDir>/scripts/queue.mjs --repo O/R` (exact 2 args; handle exit `0` AND exit `6`, surfacing exit-6 `partial`/`population-unknown` coverage visibly!), `issue.mjs claims --json --repo O/R`, and conditional `issue.mjs report --claims-only --json --repo O/R` when stale/quiet claims appear and `>= 2s` budget remains.
    - In generic `github` mode: fall back cleanly to `gh issue list` + `gh pr list`.
    - Ingest `chief-journal.jsonl`, merge prior `0600` cache entries strictly as display-only `[stale]` on per-source timeout/error, scrub via `redact.scrub_data`, and emit inline Markdown delta (or `--format json`) + optional `--snapshot` HTML.
  - Update `test_briefing_board.py`: remove deleted SSE server tests; keep XSS/CSP/0600 snapshot tests (and verify `connect-src` is absent from snapshot CSP); add mocked subprocess tests covering SSH/HTTPS `origin` parsing + no-remote degradation, `trackWork.skillDir` symlink rejection, `track-work` exit-0, exit-6 partial-coverage visibility, conditional stale-claim report, generic `gh` fallback, 8s global ceiling timeout + `[stale]` display-only cache, and zero secret leakage.
- [ ] **Upgrade `skills/agent-session-investigation/scripts/inspect_jsonl.py` + `tests/test_inspect_jsonl.py`**:
  - Preserve the exact `_open_regular` 5-tuple return signature `(handle, descriptor_stat, absolute, directory_fd, basename)` monkeypatched by existing unit tests.
  - Add `--tail-bytes` (default `4_000_000`; auto-activates on files > `max_total_bytes` when `max_total_bytes >= DEFAULT_TAIL_BYTES`, or whenever `--tail-bytes N` is explicitly passed; `--tail-bytes 0` disables tail mode) while keeping `_BudgetedFile` hard OOM caps and 100% backward compatibility with all existing small-budget head tests. Emit `scan.window` (`"full"` | `"tail"`), `scan.file_size_bytes`, `scan.start_byte_offset`, and `turn_state` from stable complete tail scans.
  - Add `--slice-lines START:END --max-output-bytes 32768` (capped at `131_072`, mutually exclusive with `--tail-bytes > 0` -> exit `2`, always scanning `"full"` from byte 0 for exact 1-based physical line coordinates) with `untrusted_content_warning`, physical line/byte provenance, and redaction via sibling `redact.py` + self-contained stdlib fallback scrubber.
  - Add unit tests for tail-window `turn_state` classification, `_BudgetedFile` cap enforcement in tail mode, `--slice-lines` mutual exclusion with `--tail-bytes > 0`, range validation, output byte cap, and secret redaction.
- [ ] **Create `skills/orchestrate-agents/scripts/gate_check.py` + `skills/orchestrate-agents/tests/test_gate_check.py`**:
  - Implement `config` subcommand: 4-step blob-safe trusted `.agents/orchestration.json` resolution (`git ls-tree -z` asserting `100644`/`100755`, rejecting `120000` symlinks; `git cat-file blob`; declarative-only uncommitted fallback rejecting uncommitted `*Command`/`commandPrefix`; exact `--expected-head-sha` check; and owner-reserved PR diff check using directory-prefix matching for `.claude-plugin/`, `.codex-plugin/`, `.agents/plugins/`, `.github/workflows/`, prefix `.agents/orchestration`, exact `.agents/hooks.json`, `hooks.json`, `plugin.json`, and prefix `skills/chief-of-staff/scripts/chief_guard`, failing closed on any git command error).
  - Implement `convergence` subcommand: deterministic monotonic convergence evaluator (`k == 1` with blocking/failing tests -> `continue` when `k < maxTotalRounds`, `0` regressed, `0` out-of-scope; `k >= 2` requires `B_k < B_{k-1}`, `0` regressed, `0` new out-of-scope blocking, non-increasing failing tests, `k < maxTotalRounds`; exit `2` on empty/malformed/non-sequential rounds or negative counts).
  - Test against real temporary `git init` repositories (normal blob, committed `120000` symlink rejection, PR-head config tampering ignored, uncommitted declarative-only vs executable command rejection, nested protected-path PR detection, git command error fail-closed, exact SHA mismatch, and every convergence transition including Round-1 continue and malformed-input exit `2`).

#### Acceptance criteria (Slice 2)
- [ ] AC1: `chief_journal.py` enforces `0600`/`O_NOFOLLOW`/`flock` via sibling `.lock`, scrubs secrets, and auto-compacts >512 KiB; `setup_init.py` auto-detects `track-work` repos into Tier-1 `tracker.kind` without leaking home paths and records Tier-2 `fleet.json` `trackWork`.
- [ ] AC2: `briefing_board.py` deletes `LiveBriefingServer` completely, preserves strict-CSP `0600` HTML snapshots, and implements `--collect` (2s/3s/5s/8s) handling `track-work` exit-0/exit-6 partial coverage, generic `gh` fallback, journal ingestion, and display-only `[stale]` cache.
- [ ] AC3: `inspect_jsonl.py` preserves `_BudgetedFile` caps and all existing tests while supporting `--tail-bytes` (`scan.window = "tail"|"full"`) for >16 MB `turn_state` classification and redacted `--slice-lines START:END --max-output-bytes 32768`.
- [ ] AC4: `gate_check.py` rejects committed `120000` symlinks and uncommitted command arrays, flags owner-reserved PR config edits + HEAD SHA mismatches, and evaluates maker-checker convergence deterministically.

#### Verification (Slice 2)
```sh
python3 -m pytest -q \
  skills/chief-of-staff/tests/test_chief_journal.py \
  skills/chief-of-staff/tests/test_setup_and_redact.py \
  skills/chief-of-staff/tests/test_briefing_board.py \
  skills/agent-session-investigation/tests/test_inspect_jsonl.py \
  skills/orchestrate-agents/tests/test_gate_check.py \
  tests/test_public_hygiene.py
```

---

### Slice 3 — Security Hardening (`chief_guard.py` & `safe_exec.py`)

**Consumes** — Section 3 (`safe_exec.py`) and Section 4 (`chief_guard.py` refactor closing all 8 bypasses + read-only `track-work`/cross-skill/native CLI allowlists) of the spec.

**Produces** — ~220–260L hardened `chief_guard.py` + updated `test_chief_guard.py`, and standalone non-Chief `safe_exec.py` + `test_safe_exec.py`.

#### Implementation steps

- [ ] **Refactor & harden `skills/chief-of-staff/scripts/chief_guard.py` (~240–280L, hard cap `<= 320`L)**:
  - Keep exact public API (`evaluate`, `main`, `_WRITE_TOOLS`, `_SHELL_TOOLS`, `_DENIED_TOOLS`) for full compatibility with `chief_guard_hook.sh` and `tests/test_packaging_manifests.py`.
  - Add `_READONLY_PASSTHROUGH_TOOLS` and **fail closed on unknown tool names**.
  - Replace the ~500L POSIX substitution/redirection parser with a quote-aware metacharacter & expansion ban (reject unquoted/double-quoted `` ` ``, `$(`, `<(`, `>(`, unquoted/double-quoted `$` variable expansion on all non-`echo`/`printf` commands while preserving escaped `\$` as in `rg \$foo`, newlines, `<<`, and unquoted `<>`, `&>`, `>`, `>>` except exact `2>/dev/null`, `>/dev/null`, `2>&1` while preserving single-quoted `>` in `jq`/`rg`) + `shlex.shlex(..., posix=True, punctuation_chars="|&;")` flat segment validation.
  - Close all 8 bypasses:
    1. Reject `env`/`command` wrappers; allow inline `VAR=val` ONLY for `{LC_ALL, LANG, TZ, NO_COLOR}` (blocking `PATH`, `IFS`, `GIT_*`, `PYTHON*`, `NODE_*`, `TRACK_WORK_*`, `*_GH`, `LD_*`, `DYLD_*`, `BASH_ENV`, `ENV`, `RIPGREP_CONFIG_PATH`, `GH_*`, etc.).
    2. Block `git --exec-path*`, `--git-dir*`, `--work-tree*`, `--ext-diff`, `--textconv`, `--paginate`, `-p`, `-c*`, `--config-env*`, `--output*`, `git grep -O*`/`--open-files-in-pager*`, AND validate every `git -C <dir>` target is not under Chief-writable or `/tmp`/`$TMPDIR` roots and has no unsafe symlinks.
    3. Restrict `sed` strictly to `sed -n '<range>p' [--] <file>...`.
    4. Validate **every** `--repo-root` on `setup_init.py` / `briefing_board.py` (including repeatable `--repo-root`) AND validate `cwd` when `--repo-root` is omitted on `setup_init.py` (no `..`, no unsafe symlinks, `!= "/"`, `!= "$HOME"`, not under `/etc`, `/usr`, `/bin`, `/sbin`, `/System`, `/Library`, `/var`, `/private/var`, `/tmp`, `/private/tmp`, `$TMPDIR`/`$TMP`/`$TEMP`, or Chief-writable roots, existing directory). Validate all Chief output/state flags (`--fleet-config`, `--snapshot`, `--journal`, `--cache`) via `_allowed_chief_path` and reject removed/unknown output flags (e.g., `--live-bootstrap-file`) on `briefing_board.py`.
    5. Restrict `gh` read-only verbs to explicit noun allowlist (`issue`, `pr`, `run`, `workflow`, `release`, `repo`, `label`, `milestone`, `project`, `status`) + `search` + `auth status` + GET-only `api`.
    6. Allow `node` ONLY on canonical `track-work` scripts mirroring `_is_trusted_chief_script`'s symlink policy (directory symlinks inside standard install roots allowed; leaf `.mjs` symlinks and symlinks under Chief-writable/`/tmp`/`cwd` denied): `queue.mjs --repo O/R` exact 2 args; `issue.mjs {help,--help,ready,claims,report,eligible,sweep [no --apply],lease --metadata --json}`, keeping `new`, `claim`, `owner`, `log`, `close`, `answer`, `link`, `setup`, `sweep --apply`, and bare `lease` DENIED.
    7. Anchor trusted Python scripts to `_SKILLS_ROOT` (6 scripts: `setup_init.py`, `briefing_board.py`, `chief_journal.py`, `redact.py`, `inspect_jsonl.py`, `gate_check.py`) — explicitly NEVER allowlisting `safe_exec.py` or `chief_guard.py`.
    8. Allow strictly read-only native CLI introspection (`claude agents|logs|plugin list/validate/details|--version`, `agy usage|conversations list|agents|agent|models|plugin list/validate/help|--version`, `codex features list/help|doctor|--version`, `ps`) and emit crisp 1-line self-correcting deny hints preserving `dispatch-workers`/`orchestrate-agents` text.
- [ ] **Update `skills/chief-of-staff/tests/test_chief_guard.py`**:
  - Remove `120 <=` floor in `test_skill_package_frontmatter_line_budget_and_links` (keep `len(lines) <= 240` and `len(text) // 4 <= 5000`).
  - Move former lines 204 (`echo "status: $(git status)"`) and 210 (`echo ok > ".../.agents/orchestration.json"`) into the denied suite with assertions on the new self-correcting hints; keep line 265 (`--live-bootstrap-file`) denied and add `--cache`/`--journal` path-escape denials.
  - Add exhaustive security regression tests for all 8 bypasses (including `git -C` under Chief-writable dir, `git --git-dir`, `$VAR` expansion on non-`echo`/`printf`, `jq '.a > 1'` single-quoted `>` allowed, `setup_init.py` omitted `--repo-root` with bad `cwd`, symlinked `track-work` dir vs leaf `.mjs` symlink), unknown tools fail-closed, read-only vs mutating `track-work` commands (including `lease` with/without `--metadata --json` and `sweep` with/without `--apply`), all 6 cross-skill trusted scripts, explicit denial of `safe_exec.py`, and read-only vs mutating `claude`/`agy`/`codex` subcommands.
- [ ] **Create `skills/dispatch-workers/scripts/safe_exec.py` + `skills/dispatch-workers/tests/test_safe_exec.py`**:
  - Implement self-contained stdlib-only script exiting `2` immediately when `SKILLS_II_ROLE=chief`.
  - Implement `repo-cmd` (`O_NOFOLLOW`, optional git-blob `--base-ref` check rejecting `120000` symlinks, `shell=False` for `runtime.commandPrefix` + `*Command` argv arrays).
  - Implement `dispatch` (`--role worker|reviewer|lookup`, refuses `--profile R1-curated` with exit `2`, symlink-checks `fleet.json` and its parent dir + `0600` regular file, validates `binary` is a single basename/absolute path with zero whitespace/metacharacters, scrubs all 8 metered/role env vars `ANTHROPIC_API_KEY`/`OPENAI_API_KEY`/`GEMINI_API_KEY`/`GOOGLE_API_KEY`/`GOOGLE_GENAI_USE_VERTEXAI`/`AGY_ADC_AUTH`/`XAI_API_KEY`/`SKILLS_II_ROLE`, passes brief via stdin/file/argv with zero shell expansion, `DEVNULL` when stdin unused, `ssh -n` + remote `unset` + `shlex.quote` for SSH hosts, enforces `R0` (`claude --restricted --permission-mode plan --disallowed-tools WebSearch,WebFetch --strict-mcp-config --mcp-config '{"mcpServers":{}}'`, `codex exec -C <cwd> -s read-only --ephemeral -c web_search="disabled" -c mcp_servers={}`), `R0+split` `--role lookup` in a fresh `0700` empty temp dir with `--skip-git-repo-check -c web_search="live"` for Codex or `--tools WebSearch,WebFetch` for Claude, `R0-runtime` with `--disallowed-tools WebSearch,WebFetch`, `--strict-r0` refusal for `agy`, and `.agents/hooks.json` check for non-plan `agy` workers).
  - Test Chief refusal (`exit 2`), `R1-curated` refusal (`exit 2`), `repo-cmd` symlink/string-command rejection & `shell=False` execution, `fleet.json` parent-symlink and bad-binary rejection, `dispatch --dry-run` and mocked subprocess execution verifying env scrubbing, brief containing shell metacharacters (`$(id)`, `` `touch pwn` ``, `' " $PATH`) never expands, SSH command construction, and `R0`/`R0+split` `--role lookup`/`R0-runtime`/`--strict-r0` flag assembly.

#### Acceptance criteria (Slice 3)
- [ ] AC1: `chief_guard.py` is <= 320 lines (target ~240–280L), preserves `_WRITE_TOOLS`/`_SHELL_TOOLS`/`_DENIED_TOOLS`, closes all 8 cold-review bypasses (including `git -C`/`--git-dir` RCE, `$VAR` expansion, omitted `--repo-root` `cwd`), fails closed on unknown tools, and emits crisp 1-line self-correcting deny hints.
- [ ] AC2: `chief_guard.py` allows read-only `track-work` (`queue.mjs --repo O/R`, `issue.mjs` read-only subset incl. `lease --metadata --json`, supporting symlinked standard install dirs while blocking leaf `.mjs` symlinks), the 6 `_SKILLS_ROOT`-anchored scripts, and read-only `claude`/`agy`/`codex`/`ps` introspection while denying `new decide`, `answer`, `sweep --apply`, bare `lease`, and `safe_exec.py`.
- [ ] AC3: `safe_exec.py` exits `2` when `SKILLS_II_ROLE=chief` or `--profile R1-curated`, exposes ONLY `repo-cmd` and `dispatch`, validates `fleet.json` parent/binary, scrubs all metered API keys + `SKILLS_II_ROLE`, supports `--role lookup` in an empty `0700` temp dir, and delivers arbitrary metacharacter-laden briefs with zero shell expansion.
- [ ] AC4: `test_chief_guard.py`, `test_safe_exec.py`, and `test_packaging_manifests.py` all pass cleanly.

#### Verification (Slice 3)
```sh
python3 -m pytest -q \
  skills/chief-of-staff/tests/test_chief_guard.py \
  skills/dispatch-workers/tests/test_safe_exec.py \
  tests/test_packaging_manifests.py \
  tests/test_public_hygiene.py
```

---

### Slice 4 — Skill Contracts, `R0`/`R0+split` Provider Docs, Adaptive Controls, & README

**Depends on** — Slices 1, 2, and 3 (all new scripts referenced by relative Markdown links must exist on disk so `test_public_hygiene.py` and skill contract link checks pass).

**Consumes** — Full spec (Sections 1, 2, 3, 4, 5) and all landed scripts from Slices 1–3.

**Produces** — Tightened `<= 350`-char 1-sentence descriptions across all 5 `SKILL.md` files, mutually exclusive `dispatch-workers` vs `orchestrate-agents` boundaries, `track-work` + `ask-smart-questions` composition contracts, `R0`/`R0+split`/`R0-runtime`/`R1-curated` provider references with POSIX subshell `unset` + `<<'SKILLS_II_BRIEF_EOF'` fallbacks, adaptive supervision rules, updated `README.md`, and updated contract tests (zero line floors).

#### Preserved safety assertions (MUST NOT regress)
- In `chief-of-staff/SKILL.md`: preserve `"Use when "` and `"Not for "` in frontmatter `description` (`test_chief_guard.py:673-674`).
- In `orchestrate-agents/SKILL.md`: preserve `"Use "` and `"Not for "` in frontmatter `description` (`test_orchestrate_contracts.py:64-65`), all lifecycle verbs (`interrupt`, `archive`, `hand off`, `merge`, `publish`, `clean`, `retire`), `proven terminal failure`, `plus explicit authorization as a new node`, `lost routeability or observation timeout never releases or transfers a resource claim`, `after proving the prior worker is stopped/terminated`, `send-once`, `wait for a newer owner checkpoint`, `Managing existing task IDs never implies creation authority`, `Parallelism alone never justifies a user-visible task`, `pre-authorized adjudicator or a current-response read-only subagent`, `never create an unauthorized adjudicator task`, `only for a \`clientThreadId\` setup handle`, `Existing or adopted children retain their original first message`, `canonical JSON checkpoint and terminal-report fields`, `chief-of-staff` + `interactive human turns only`, `` `queued/unmonitorable` ``, `APPROVE` / `CHANGES REQUIRED` (zero `APPROVED`).
- In `dispatch-workers/SKILL.md` and `references/providers/*.md`: preserve `"Use "` and `"Not for "` in frontmatter `description` (`test_dispatch_contracts.py:63-64`), canonical headings `#1..#7`, lazy reference links, `internal-not-sidebar`, `meta-review`, `do not describe the child as in flight`, `failed or exhausted bounded attempt remains fail-closed and never retries creation or creates a replacement`, `investigating a failed handoff never authorizes creating a replacement task`, `unfinished turns may not be copied`, `research discoverable facts before asking`, `live tool descriptions govern`, `destination supports the requested observation`, `automatic exact-handle setup-resolution gate`, `mandatory for every ownership mode`, `managed-worktree`, `direct-local`, `Implement this objective directly`, `descendant authority`, `` `APPROVE` vs `CHANGES REQUIRED` `` (zero `APPROVED`); in `claude.md` preserve `isolation: "worktree"`, `--strict-mcp-config --mcp-config '{"mcpServers":{}}'`, `--permission-mode plan`, the exact sentence `Never start a working Claude session or writable worker in \`bypassPermissions\` mode`, and absence of `unless human-approved in trusted config` (`test_dispatch_contracts.py:123-125,156,158`); in `codex.md` preserve `< /dev/null` (`test_dispatch_contracts.py:134`).
- In `agent-communication/SKILL.md`: preserve `task_liveness`, `observation_health`, `progress_changed`, `native turn/event identity`, `A successful send is not that checkpoint`, and `exact-id-observations.md` routing.

#### Implementation steps

- [ ] **Tighten all 5 `SKILL.md` frontmatter descriptions (`<= 350` chars, 1 sentence) & lifecycle boundaries**:
  - `skills/chief-of-staff/SKILL.md`: remove `/briefing --live` SSE references; document `--collect` inline Markdown delta + static `0600` HTML snapshot, `chief_journal.py`, `track-work` read-only introspection & `setup_init.py` auto-detection, 4-way `Decide:` alignment with `ask-smart-questions` and `track-work`, and link to `scripts/chief_journal.py`.
  - `skills/chief-of-staff/references/modes.md`: align `Decide:` capture with `ask-smart-questions` framing and `track-work` (`new decide`, `link --blocked-by`, `answer --read-as`), note `[stale]`/`[partial coverage]` surfacing in briefing deltas, and remove any SSE references.
  - `skills/orchestrate-agents/SKILL.md` & `references/modes/repo-queue.md`: codify the mutually exclusive boundary (`any multi-run lifecycle, even for 1 issue`), link `scripts/gate_check.py`, replace brittle hardcoded caps with adaptive monotonic convergence (`gate_check.py convergence`, `maxTotalRounds: 5`), error-class-aware relaunch budgets, stateless 2-pool signal-sensing concurrency, and signal-first stall detection; align `repo-queue.md` with `track-work` (`Waiting:` + separate `Review by: <UTC>` or `<!-- track-work:wait ... -->`, `Refs #N` never `Closes #N`, canonical `Checker verdict (<session>, head <sha>, profile <R0|R0+split|R0-runtime|R1-curated>): APPROVE|CHANGES REQUIRED` via `gh pr comment`, post-merge `log N verified` + `close N --done`, exit codes `4/6/7/8`, `--owner-file`, `--release-only`, and 4-way `Decide:`).
  - `skills/dispatch-workers/SKILL.md` & `references/providers/{claude,codex,agy,grok}.md`: codify the mutually exclusive boundary (`1 atomic launch or resume, 0 loops`), link `scripts/safe_exec.py`, document the 4 cold-reviewer profiles (`R0`, `R0+split` with Tier-2 empty-dir zero-FS zero-MCP lookup — NEVER Tier-1 workspace subagent, `R0-runtime`, `R1-curated`) with exact verified flags for `claude 2.1.337`, `codex-cli 0.177.4`, and `agy 1.5.30` (`R0-soft` disclosure + fail-closed fallback), and upgrade all 4 `providers/*.md` manual shell fallbacks to POSIX subshell `unset` + single-quoted heredoc `<<'SKILLS_II_BRIEF_EOF'`.
  - `skills/agent-communication/SKILL.md` & `skills/agent-session-investigation/SKILL.md`: tighten frontmatter descriptions (`<= 350` chars, 1 sentence) and document `inspect_jsonl.py --tail-bytes` + `--slice-lines` in `agent-session-investigation/SKILL.md`.
- [ ] **Update `README.md`**:
  - Update the skill table for the crisp `dispatch-workers` (1 atomic launch/resume) vs `orchestrate-agents` (any multi-run lifecycle) boundary and 5+2 composition with `track-work` and `ask-smart-questions`.
  - Remove `/briefing --live` SSE wording; document `/briefing` (`briefing_board.py --collect`), `chief_journal.py`, `gate_check.py`, `safe_exec.py`, `scripts/sync_manifests.py --check`, and `scripts/install.py --doctor`.
- [ ] **Update contract tests (zero line floors) & add `skills/chief-of-staff/tests/test_chief_contracts.py`**:
  - Update `skills/dispatch-workers/tests/test_dispatch_contracts.py`: remove `120 <=` floor (use upper token ceiling `<= 5,000` and `len(description) <= 350`), assert `safe_exec.py`, POSIX subshell `unset`, `<<'SKILLS_II_BRIEF_EOF'`, and `R0`/`R0+split`/`--restricted`/`--ephemeral` flags across `providers/*.md`.
  - Update `skills/orchestrate-agents/tests/test_orchestrate_contracts.py`: remove `120 <=` floor (use upper token ceiling `<= 5,000` and `len(description) <= 350`), assert `gate_check.py`, `Waiting:` + `Review by:`, `Refs #`, `profile`, `log` verified + `close --done`, and adaptive convergence/relaunch controls.
  - Create `skills/chief-of-staff/tests/test_chief_contracts.py`: assert `len(description) <= 350` and single-sentence frontmatter across **all 5** `skills/*/SKILL.md` files, verify every `enforced_by` path in `tests/invariants_registry.json` now resolves on disk, assert zero `/briefing --live` / `LiveBriefingServer` / SSE references in `chief-of-staff` docs and `README.md`, and assert `chief_journal.py` + `track-work` + `ask-smart-questions` contract coverage.

#### Acceptance criteria (Slice 4)
- [ ] AC1: All 5 `skills/*/SKILL.md` files have 1-sentence descriptions `<= 350` chars, pass upper token ceiling `<= 5,000` tokens with zero `120..240` line floors, and encode the mutually exclusive `dispatch-workers` (1 atomic launch/resume) vs `orchestrate-agents` (any multi-run lifecycle) boundary.
- [ ] AC2: `orchestrate-agents` and `chief-of-staff` docs align cleanly with `track-work` (`Waiting:` + `Review by:`, `Refs #N` never `Closes #N`, canonical `Checker verdict` with `profile`, post-merge `log verified` + `close --done`, exit codes `4/6/7/8`, 4-way `Decide:`) and adaptive controls without regressing any preserved safety invariants.
- [ ] AC3: `dispatch-workers` and all 4 `providers/*.md` files document `safe_exec.py`, POSIX subshell `unset` + `<<'SKILLS_II_BRIEF_EOF'` fallbacks, and the 4 cold-reviewer profiles (`R0`, `R0+split` Tier-2-only lookup, `R0-runtime`, `R1-curated`) with verified CLI flags.
- [ ] AC4: Full offline verification suite passes across the entire repository (`pytest -q tests skills`, `sync_manifests.py --check`, `agy plugin validate . --strict`, `claude plugin validate .`, `skillevaluator validate` on all 5 skills).

#### Verification (Slice 4 — Full Release Gate)
```sh
python3 scripts/sync_manifests.py --check
python3 -m pytest -q tests skills
python3 skills/agent-communication/scripts/run_behavioral_evals.py --list
agy plugin validate . --strict
claude plugin validate .
for skill in skills/*/; do
  skillevaluator validate "$skill" --tiers 1 --skip security -r cli
done
```
