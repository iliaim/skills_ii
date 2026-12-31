# Tool Guard Hooks and Install Diagnostics

Wire [chief_guard_hook.sh](../scripts/chief_guard_hook.sh) (the ~1ms pure-shell fast-path wrapper around [chief_guard.py](../scripts/chief_guard.py)) only where the installed harness supports the shown `PreToolUse` payload and blocking semantics. Verify invocation with a harmless denied operation. `SKILLS_II_ROLE=chief` enables restrictions on recognized tools while non-chief sessions exit immediately without spawning Python; the hook is supplementary, not a filesystem sandbox or proof that every provider tool is covered. Use native execution restrictions for a hard boundary. These hooks do not schedule or wake agents.

## Behavior by `SKILLS_II_ROLE`

- **Non-chief (`SKILLS_II_ROLE` unset or `!= "chief"`)**:
  - `chief_guard_hook.sh` (and the plugin hook shell wrappers) exits `0` immediately in pure POSIX shell without starting Python.
  - Claude Code / Codex hooks return exit code `0` with empty output.
  - Antigravity hooks (`--agy`) return exit code `0` with `{"decision":"allow"}` on stdout so global plugin/hook installation never disrupts worker or orchestrator sessions.
- **Chief (`SKILLS_II_ROLE=chief`)**:
  - Plugin hooks validate that the plugin root env var (`CLAUDE_PLUGIN_ROOT` for Claude Code; `CODEX_PLUGIN_ROOT` / `CLAUDE_PLUGIN_ROOT` / `PLUGIN_ROOT` for Codex) is set to an absolute path containing `chief_guard_hook.sh` and fail closed (`exit 2`, stderr diagnostic) if unset, non-absolute, or missing — never falling back to `.`.
  - `chief_guard_hook.sh` resolves [chief_guard.py](../scripts/chief_guard.py) relative to its own directory (never falling back to `.`) and fails closed if `python3` or `chief_guard.py` is unavailable or exits unexpectedly (`{"decision":"deny",...}` + exit `0` under `--agy`; stderr + exit `2` otherwise).
  - Denies project source edits, destructive file tools, mutating shell/git/`track-work` commands, `safe_exec.py`, stdin injection, inline env hijacks (outside locale/color vars), multi-line shell commands, unquoted globs (`*`, `?`, `[...]`), `#` comments, unquoted `<`/`{`/`}` redirection or brace expansion, `..` traversal, symlinks, malformed stdin JSON (`exit 2`), and unknown tools fail-closed.
  - Allows writes only to trusted base `.agents/orchestration{.json,-overlay.md}`, config/state roots (`${XDG_CONFIG_HOME:-~/.config}/{skills-ii,chief-of-staff}/...`, `${XDG_STATE_HOME:-~/.local/state}/{skills-ii,chief-of-staff}/...`), and `<gemini-root>/{antigravity,antigravity-cli,antigravity-ide}/brain/...` (honoring `AGY_GEMINI_ROOT`, `GEMINI_ROOT`, `GEMINI_HOME`, `GEMINI_CLI_HOME`), plus read-only inspection and the six trusted scripts. See [scripts/chief_guard.py](../scripts/chief_guard.py) as the authoritative allow/deny source.

## Claude Code (`.claude/settings.json` or `.claude-plugin/hooks.json`)

Plugin installs wire `.claude-plugin/hooks.json` automatically with a pure-shell non-chief fast path and strict absolute-path `CLAUDE_PLUGIN_ROOT` verification: non-chief sessions exit `0` without spawning Python even when `CLAUDE_PLUGIN_ROOT` is unset, while `SKILLS_II_ROLE=chief` fails closed (`exit 2`) if `CLAUDE_PLUGIN_ROOT` is unset, non-absolute, or missing `chief_guard_hook.sh`.

For manual wiring in `.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash|mcp__.*",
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
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|apply_patch|write_file|edit_file|create_file|Bash|bash|Shell|shell|exec_command|shell_command|run_command|send_command_input|local_shell|write_stdin|delete_file|remove_file|move_file|rename_file|mcp__.*",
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
        "matcher": "write_to_file|write_file|edit_file|create_file|replace_file_content|multi_replace_file_content|delete_file|remove_file|move_file|rename_file|apply_patch|run_command|send_command_input|write_stdin|exec_command|shell_command|call_mcp_tool|mcp_.*",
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
