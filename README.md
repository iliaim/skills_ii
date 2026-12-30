# Agent workflow skills

## Choose a skill

Skills II packages six skills (Python 3 stdlib only): five authority-tiered execution and supervision skills that compose cleanly with two external orthogonal planes by skill name and CLI `argv`/JSON/exit-code contracts — `track-work` (System of Record for issues, claim leases, and verified closure) and `ask-smart-questions` (Human Interface for framing owner-reserved `Decide:` choices) — plus the standalone `agent-skills-refactoring` skill for auditing and refactoring Agent Skill packages. Choose the skill for the work and ownership needed now; the skills are not a required sequence.

| Situation | Skill | Responsibility |
| --- | --- | --- |
| Coordinate multiple streams, `/setup` & `/briefing` | [chief-of-staff](skills/chief-of-staff/SKILL.md) | Act as the headed executive coordinator across repositories and orchestrators via parallel `/briefing --collect`, `chief_journal.py`, and human-turn `Decide:` triage without implementing code inline. |
| Supervise any multi-run lifecycle (even for 1 issue) | [orchestrate-agents](skills/orchestrate-agents/SKILL.md) | Own any multi-run workflow—repository issue queues, dependency graphs, or maker -> cold-reviewer -> repair -> merge loops—with `gate_check.py`, monotonic convergence, 2-pool concurrency, and native `track-work` custody. |
| Execute 1 atomic launch or resume (0 loops) | [dispatch-workers](skills/dispatch-workers/SKILL.md) | Own 1 atomic launch or resume of one scoped worker or cold read-only reviewer across Tier-1 native tools and Tier-2 CLI/SSH hosts via `safe_exec.py` (with 4 verified cold-reviewer profiles: `R0`, `R0+split`, `R0-runtime`, `R1-curated`), plus explicit history forks. |
| Inspect, contact or continue an existing task | [agent-communication](skills/agent-communication/SKILL.md) | Resolve the exact identity; observe, contact or continue through supported provider routes (and open an unassigned interactive Claude CLI session only on explicit request). |
| Investigate a named session and question | [agent-session-investigation](skills/agent-session-investigation/SKILL.md) | Inspect session artifacts read-only and metadata-first via `inspect_jsonl.py` (`--tail-bytes` and redacted `--slice-lines`); do not contact a live session or mutate state. |
| Audit or refactor an existing Agent Skill | [agent-skills-refactoring](skills/agent-skills-refactoring/SKILL.md) | Review the package, make scoped improvements, and verify which behaviors the evidence supports. |

Use each linked entrypoint for its detailed rules. `chief-of-staff` delegates any multi-run lifecycle to `orchestrate-agents` and 1-shot atomic launches to `dispatch-workers`; `orchestrate-agents` composes `dispatch-workers` for authorized new children with `agent-communication` for existing tasks and `agent-session-investigation` for stalled-session forensics. For an internal subtask whose result belongs in the current response, use an available subagent instead of creating a user-visible task.

The skills require the provider capabilities described in their references. Live tool descriptions control supported operations; the Python tests simulate contracts and do not establish real provider delivery.

### Ordinary native work

For a bounded subtask returning to the current active parent, use the ordinary native path in
`dispatch-workers`: give the objective, scope and authority, relevant context, and expected result/evidence.
Use native task identity and completion delivery; report meaningful blockers and the verified result.
Fleet setup, durable ledgers, and structured checkpoint/digest reports are conditional on remote placement,
asynchronous tasks, shared-resource coordination, or dependency/acceptance gates that need them.
Existing explicit user or project requirements still apply. Keep the parent active while it owns observation;
work across turns needs a named, verified observer rather than an assumed wake-up.

For message reliability, distinguish transport delivery, receiver receipt, `accepted|held|refused`
disposition, observed execution and verified completion. See the
[ACK/disposition table](skills/agent-communication/references/message-contract.md#receipt-and-acknack),
[bounded observation](skills/agent-communication/references/message-contract.md#bound-the-observation-before-sending),
and [transport selection matrix](skills/agent-communication/references/message-contract.md#transport-selection-matrix).
On live-task surfaces that expose them, `send_message` does not start an idle subagent;
`followup_task` can trigger its next turn. Persisted tasks use their own provider route and authority.

## Core v2 Primitives & Native `track-work` Integration

Skills II v2 runs entirely on Python 3 stdlib scripts with zero localhost HTTP servers and zero third-party runtime dependencies:

1. **Two-tier `/setup` ([setup_init.py](skills/chief-of-staff/scripts/setup_init.py))**:

   ```sh
   python3 skills/chief-of-staff/scripts/setup_init.py \
     --repo-root /path/to/repo \
     --fleet-config ~/.config/skills-ii/fleet.json
   ```

   - **Committed repo contract** (`.agents/orchestration.json` + optional `.agents/orchestration-overlay.md`): auto-detects `track-work` repositories (`tracker.kind: "track-work"`, else `"github"`), sets `review.maxTotalRounds: 5`, stores `shell=False` `argv` command arrays, and never records machine-local user paths. Read only from a trusted base checkout.
   - **Private user fleet** (`~/.config/skills-ii/fleet.json`, mode `0600`): stores personal local/SSH host topology, resolved CLI executable paths (`codex`, `claude`, `agy`; optional manual `grok`), per-provider `workerCap`, optional `observabilityRemoteSinkCommand`, and local `trackWork` probe metadata. Existing user overrides are preserved. Never commit `fleet.json`.

2. **Parallel `/briefing` & Executive Journal ([briefing_board.py](skills/chief-of-staff/scripts/briefing_board.py), [chief_journal.py](skills/chief-of-staff/scripts/chief_journal.py))**:
   - `briefing_board.py --collect` runs bounded parallel read-only probes (2s git, 3s native CLI, 5s tracker, **8.0s global ceiling**) against `track-work` (`queue.mjs --repo O/R` handling exit `0` and exit `6` `[partial coverage]`, `issue.mjs claims --json`, conditional stale-claim report) or generic `gh` fallback, ingests `chief-journal.jsonl`, merges prior `0600` cache strictly as display-only `[stale]` on timeout, and emits a concise inline Markdown delta plus an optional `0600` strict-CSP static HTML snapshot (zero network listeners).
   - `chief_journal.py` persists only non-derivable executive state (`mode`, `decision`, `wait`, `briefing_cursor`, `session_pointer`, `rate_limit`, `relaunch`) in a `0600` `O_NOFOLLOW` `flock`-locked JSONL file with secret redaction and automatic >512 KiB compaction.

3. **Trusted Config, Convergence & Non-Chief Execution ([gate_check.py](skills/orchestrate-agents/scripts/gate_check.py), [safe_exec.py](skills/dispatch-workers/scripts/safe_exec.py))**:
   - `gate_check.py config` reads `.agents/orchestration.json` from the base-ref git blob (rejecting `120000` symlinks and uncommitted executable commands) and verifies exact HEAD SHA parity plus protected owner-reserved PR paths; `gate_check.py convergence` evaluates monotonic maker-checker convergence mechanically.
   - `safe_exec.py` (strictly non-Chief: exits `2` when `SKILLS_II_ROLE=chief` and never allowlisted in [chief_guard.py](skills/chief-of-staff/scripts/chief_guard.py)) exposes `repo-cmd` and `dispatch`, scrubbing all 8 metered/role env vars, delivering briefs with `shell=False` and zero shell expansion, and enforcing verified `R0` / `R0+split` (Tier-2 empty-dir lookup) / `R0-runtime` cold-reviewer flags while refusing headless `R1-curated`.

4. **Manifest Sync & Install Diagnostics ([sync_manifests.py](scripts/sync_manifests.py), [install.py](scripts/install.py))**:
   - `python3 scripts/sync_manifests.py --check` verifies root [plugin.json](plugin.json) stays synchronized across Claude, Codex, and universal marketplace manifests.
   - `python3 scripts/install.py --doctor` checks for cross-root duplicate skills, inactive `chief_guard` hooks, broken symlinks, legacy removed skill directories, and manifest drift.

The Chief tool hook is a supplementary guard for recognized operations, not a filesystem sandbox.
Use provider-native restrictions for a hard execution boundary. Hook installation does not install a
scheduler or wake a coordinator; see [observer setup](skills/chief-of-staff/references/modes.md#observation-and-waking).

## Installation and updates

Install all six packaged skill directories together (the five coordinated workflow skills plus standalone `agent-skills-refactoring`) to preserve relative cross-skill references. These are
instructions and local helper scripts; installation does not start a background daemon, queue consumer,
or unattended watcher on its own. Changes here do not automatically update external repositories that vendor copies of these skills.

### 1. Universal Skills CLI (`npx skills`)

For any agent supporting the [Agent Skills](https://agentskills.io) standard (Claude Code, Codex, Antigravity, Cursor, and others):

```sh
npx skills add iliaim/skills_ii --all -g
npx skills update
```

Use `--all` so all six packaged skills (the five coordinated workflow skills with their relative cross-skill references, plus standalone `agent-skills-refactoring`) are installed together. (`npx skills` installs skill folders only; configure [wake hooks](skills/chief-of-staff/references/wake-hooks.md) separately if you use `SKILLS_II_ROLE=chief`.)

### 2. Native plugin marketplaces (skills + `chief_guard` hook)

The repository publishes native plugin and marketplace manifests synchronized from root [plugin.json](plugin.json) for atomic installs and updates:

- **Claude Code** ([.claude-plugin/marketplace.json](.claude-plugin/marketplace.json)):
  ```sh
  claude plugin marketplace add iliaim/skills_ii
  claude plugin install skills-ii@skills-ii
  claude plugin update skills-ii@skills-ii
  ```
  (You can also install in one step via `claude plugin install skills-ii --marketplace iliaim/skills_ii`, or load a local checkout directly with `claude --plugin-dir .`.)
- **Codex** ([.agents/plugins/marketplace.json](.agents/plugins/marketplace.json), [.codex-plugin/plugin.json](.codex-plugin/plugin.json)):
  ```sh
  codex plugin marketplace add iliaim/skills_ii
  codex plugin add skills-ii@skills-ii
  codex plugin marketplace upgrade
  ```
- **Antigravity** ([plugin.json](plugin.json), [hooks.json](hooks.json)):
  ```sh
  agy plugin validate . --strict
  ```
  Install or symlink the repository into `~/.gemini/config/plugins/skills-ii` (see local checkout below). Avoid installing the six packaged skills into both `~/.gemini/config/plugins/skills-ii` (or `$CODEX_HOME/skills/`) and `~/.agents/skills/` so Antigravity and Codex do not discover duplicates.

### 3. Local checkout / live development

Use [install.py](scripts/install.py) to symlink (or `--mode copy`) the Antigravity plugin and all six packaged skills from a local checkout:

```sh
python3 scripts/install.py              # symlink Antigravity plugin + Claude & Codex skills
python3 scripts/install.py --check      # verify all targets resolve cleanly
python3 scripts/install.py --doctor     # diagnose duplicates, inactive hooks, broken links & drift
python3 scripts/install.py --mode copy  # standalone copy instead of symlinks
python3 scripts/install.py --uninstall  # remove installed entries
```

`scripts/install.py` wires Antigravity plugin hooks ([hooks.json](hooks.json)) automatically, while Claude Code and Codex skill-symlink/copy installs wire skill directories only—use plugin mode (such as `claude --plugin-dir .`) or follow [wake-hooks.md](skills/chief-of-staff/references/wake-hooks.md) for mechanical `chief_guard` enforcement. If you have a pre-existing standalone `~/.claude/skills/chief-of-staff` directory, move it outside `~/.claude/skills/` before running `scripts/install.py` so the symlink install does not conflict.

### 4. Standalone `agent-skills-refactoring` discovery & audit

In this checkout, Claude Code and Codex discover `agent-skills-refactoring` through project links to the same [canonical package](skills/agent-skills-refactoring/SKILL.md). Check the host's skill list if it is missing. For another workspace, another host, or a checkout without symlink support, place `SKILL.md`, `references/`, `agents/openai.yaml`, and `LICENSE` together in a folder named `agent-skills-refactoring` in the host's skill directory. With ordinary file access, you can also open its `SKILL.md` by path and ask it to audit or refactor a named skill.

> Audit the existing Agent Skill at `path/to/skill/SKILL.md` for unnecessary reference reads. Report the findings, the smallest safe fix, and how to verify it. Leave the files untouched.

To select the installed skill explicitly, start the request with `/agent-skills-refactoring` in Claude Code or select `$agent-skills-refactoring` in Codex and append the same request. With file access alone, ask the agent to open [the refactoring entrypoint](skills/agent-skills-refactoring/SKILL.md) and follow it for the audit.

## Offline validation

Run from the repository root with Python 3.14 (the version used by CI):

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -r requirements-dev.txt
python3 scripts/sync_manifests.py --check
python3 -m pytest -q tests skills
shellcheck -s sh skills/chief-of-staff/scripts/chief_guard_hook.sh
python3 skills/agent-communication/scripts/run_behavioral_evals.py --list
python3 skills/agent-communication/scripts/run_paired_evals.py --list
python3 scripts/install.py --mode link --dry-run
(
  for skill_entrypoint in skills/*/SKILL.md; do
    skillevaluator validate "${skill_entrypoint%/SKILL.md}" --tiers 1 --skip security -r cli || exit 1
  done
)
```

Host-local CLI checks (not run in GitHub Actions):

```sh
agy plugin validate . --strict
claude plugin validate .
python3 scripts/install.py --check
python3 scripts/install.py --doctor
```

Dependency installation needs package-source access. Both `pytest` and the `skillevaluator` Tier 1 static gate run without LLM credentials or API spend (`--skip security` omits only the optional `SkillSpector` wheel whose `yara-python` C extension lacks Python 3.14 wheels, while schema, PII, license, Bandit code-risk, Gitleaks secret detection, dead-link integrity, unicode smuggling, quality scoring, script lint, and harness checks all execute). Root-level `unittest discover` does not collect this suite; use the `pytest` command above. GitHub Actions runs the first block above with read-only repository permissions.

## Behavioral evaluations

The agent communication harness requires a compatible, authenticated Codex CLI. See its [evaluation methodology](skills/agent-communication/evals/methodology.md) for commands, feature preflight, safety boundaries, exit codes, and mutation controls. CI runs only the offline suite.

The refactoring skill's [eval protocol](skills/agent-skills-refactoring/evals/protocol.md) covers controlled reads, behavior comparisons, and native discovery. It can use any host that provides the required observation or isolation.

Ordinary sender/receiver behavior follows the [message contract](skills/agent-communication/references/message-contract.md).
The separate [paired evaluations](skills/agent-communication/evals/methodology.md#paired-senderreceiver-evaluations)
exercise fresh model exchanges and independently observed scratch effects; the older planned-call
evaluations remain policy simulations. Neither harness establishes native provider delivery reliability. See the
[ownership evaluation](docs/research/thread-ownership-evaluation.md) for retained synthetic results
and reproducible checks.

See the [standards review](docs/research/standards-review.md) for source research, findings, improvement decisions, and verification limits.

## License

This repository's skills, scripts and documentation are licensed under the [MIT License](LICENSE).
Copyright (c) 2026 Ilia Imerlishvili.
Each skill package includes a copy of the license for standalone installation.

## Contributions

By submitting a contribution, you agree to license it under the same [MIT License](LICENSE).
You retain copyright in your original contributions; no copyright assignment is required.
