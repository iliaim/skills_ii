# Tool Guard and Observer Setup

Wire [chief_guard_hook.sh](../scripts/chief_guard_hook.sh) (the ~1ms pure-shell fast-path wrapper around [chief_guard.py](../scripts/chief_guard.py)) only where the installed harness supports the shown `PreToolUse` payload and blocking semantics. Verify invocation with a harmless denied operation. `SKILLS_II_ROLE=chief` enables restrictions on recognized tools while non-chief sessions exit immediately without spawning Python; the hook is supplementary, not a filesystem sandbox or proof that every provider tool is covered. Use native execution restrictions for a hard boundary. These hooks do not schedule or wake agents.

## Behavior by `SKILLS_II_ROLE`

- **Non-chief (`SKILLS_II_ROLE` unset or `!= "chief"`)**:
  - `chief_guard_hook.sh` (and the plugin hook shell wrappers) exits `0` immediately in pure POSIX shell without starting Python.
  - Claude Code / Codex hooks return exit code `0` with empty output.
  - Antigravity hooks (`--agy`) return exit code `0` with `{"decision":"allow"}` on stdout so global plugin/hook installation never disrupts worker or orchestrator sessions.
- **Chief (`SKILLS_II_ROLE=chief`)**:
  - Plugin hooks validate that the plugin root env var (`CLAUDE_PLUGIN_ROOT` for Claude Code; `CODEX_PLUGIN_ROOT` / `CLAUDE_PLUGIN_ROOT` / `PLUGIN_ROOT` for Codex) is set to an absolute path containing `chief_guard_hook.sh` and fail closed (`exit 2`, stderr diagnostic) if unset, non-absolute, or missing — never falling back to `.`.
  - `chief_guard_hook.sh` resolves [chief_guard.py](../scripts/chief_guard.py) relative to its own directory (never falling back to `.`) and fails closed if `python3` or `chief_guard.py` is unavailable or exits unexpectedly (`{"decision":"deny",...}` + exit `0` under `--agy`; stderr + exit `2` otherwise).
  - Denies project source edits (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `write_to_file`, `write_file`, `edit_file`, `create_file`, `replace_file_content`, `multi_replace_file_content`, `apply_patch`), destructive file tools (`delete_file`, `remove_file`, `move_file`, `rename_file`), and unrecognized tools fail-closed.
  - Allows writes only to `.agents/orchestration.json`, `.agents/orchestration-overlay.md`, `~/.config/{skills-ii,chief-of-staff}/...`, `~/.local/state/{skills-ii,chief-of-staff}/...`, and `<gemini-root>/{antigravity,antigravity-cli,antigravity-ide}/brain/...`, rejecting `..` traversal and symlinks.
  - Denies mutating shell commands (`git commit/push/merge/rebase/reset/checkout`, inline env hijacks outside `LC_ALL`/`LANG`/`TZ`/`NO_COLOR`, `env`/`command` wrappers, redirections into repo files, `sed` writes/expressions outside `sed -n '<N>,<M|$>p'`, `track-work` mutations, `safe_exec.py`) and stdin injection (`write_stdin`, `send_command_input`), while allowing read-only inspection (`git status`, `gh issue list`, read-only `track-work` queries) and trusted Chief/cross-skill helper scripts (including symlinked plugin/skill installs).
  - Fails closed on malformed stdin JSON (`exit 2`).

## Claude Code (`.claude/settings.json` or `.claude-plugin/hooks.json`)

Plugin installs wire `.claude-plugin/hooks.json` automatically with a pure-shell non-chief fast path and strict absolute-path `CLAUDE_PLUGIN_ROOT` verification: non-chief sessions exit `0` without spawning Python even when `CLAUDE_PLUGIN_ROOT` is unset, while `SKILLS_II_ROLE=chief` fails closed (`exit 2`) if `CLAUDE_PLUGIN_ROOT` is unset, non-absolute, or missing `chief_guard_hook.sh`.

For manual wiring in `.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
        "hooks": [
          {
            "type": "command",
            "command": "/path/to/skills/chief-of-staff/scripts/chief_guard_hook.sh",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

## Codex (`.codex/hooks.json` or `.codex-plugin/hooks.json`)

Plugin installs wire `.codex-plugin/hooks.json` with a pure-shell non-chief fast path, strict plugin-root resolution (never falling back to `.`), and a tightened `matcher` covering every write, shell, and destructive tool so read-only Codex tools avoid shell-spawn overhead while mutations stay mechanically gated (unknown tools are not a proven read-only boundary). For manual wiring in `.codex/hooks.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|apply_patch|Bash|bash|Shell|shell|exec_command|shell_command|write_stdin|delete_file|remove_file|move_file|rename_file",
        "hooks": [
          {
            "type": "command",
            "command": "/path/to/skills/chief-of-staff/scripts/chief_guard_hook.sh",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

## Antigravity (plugin `hooks.json` or `.agents/hooks.json`)

Antigravity uses top-level named hook objects with grouped `{matcher, hooks}` entries for `PreToolUse` (no `SessionStart` or `Stop` commands are needed to install the tool guard; only add them when bound to real stateful commands, never no-ops). Plugin installs wire root `hooks.json` automatically with `skills/chief-of-staff/scripts/chief_guard_hook.sh --agy`. For standalone wiring in `.agents/hooks.json`:

```json
{
  "chief-of-staff-guard": {
    "PreToolUse": [
      {
        "matcher": "write_to_file|write_file|edit_file|create_file|replace_file_content|multi_replace_file_content|delete_file|remove_file|move_file|rename_file|apply_patch|run_command|send_command_input",
        "hooks": [
          {
            "type": "command",
            "command": "/path/to/skills/chief-of-staff/scripts/chief_guard_hook.sh --agy",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

## Diagnostics (`scripts/install.py --doctor`)

Run read-only installation diagnostics from the repository root to verify hook wiring and skill roots:

```sh
python3 scripts/install.py --doctor
python3 scripts/install.py --doctor --json
```

`--doctor` reports:
- Cross-root duplicate skill installations (for example, the same skill installed in both Antigravity or Codex and `~/.agents/skills/`).
- Inactive `chief_guard` hooks (skill-only Claude/Codex installs lacking active plugin or hook wiring, non-executable `chief_guard_hook.sh`, or missing `python3`).
- Broken or mismatched symlinks, incomplete copy-mode plugins, and legacy removed skill directories (`delegate-to-thread`, `orchestrate-threads`).
- Cross-provider manifest drift via `scripts/sync_manifests.py` (skipped gracefully when invoked from a copied standalone install without `scripts/sync_manifests.py`).

## Observation and waking

- Launch Chief with `SKILLS_II_ROLE=chief`. Verify writable workers do not inherit that role flag; environment inheritance depends on the actual launch route (non-chief sessions exit `chief_guard_hook.sh` in ~1ms without spawning Python).
- For native children returning in the current turn, keep the observation owner active and use the supported wait/completion route. A message-delivery operation may not wake an idle agent.
- Before promising work across turns, identify the existing event producer, exact receiving session, supported wake/continuation operation, and observation owner. Verify a completion event reaches an idle recipient through that route. This repository installs no such controller or provider bridge.
- Without a verified wake route, report observation as suspended with the next owner and action. Do not infer wake support from an installed hook, a notification, or a scheduled timestamp.
- On a real wake, inspect changed state once, refresh the static `/briefing`, and triage under [modes.md](modes.md). Avoid tight polling and duplicate messages; retain responsibility through any bounded live wait or explicitly authorized handoff.
