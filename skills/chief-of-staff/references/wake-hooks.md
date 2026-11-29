# Tool Guard and Observer Setup

Wire [chief_guard.py](../scripts/chief_guard.py) only where the installed harness supports the shown
`PreToolUse` payload and blocking semantics. Verify invocation with a harmless denied operation.
`SKILLS_II_ROLE=chief` enables restrictions on recognized tools; the hook is supplementary, not a
filesystem sandbox or proof that every provider tool is covered. Use native execution restrictions for
a hard boundary. Non-chief sessions pass through untouched. These hooks do not schedule or wake agents.

## Behavior by `SKILLS_II_ROLE`

- **Non-chief (`SKILLS_II_ROLE` unset or `!= "chief"`)**:
  - Claude Code / Codex payloads return exit code `0` with empty output.
  - Antigravity camelCase payloads (`"toolCall"` present) return exit code `0` with `{"decision":"allow"}` on stdout so global hook installation never disrupts worker or orchestrator sessions.
- **Chief (`SKILLS_II_ROLE=chief`)**:
  - Denies project source edits (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`, `write_to_file`, `write_file`, `edit_file`, `replace_file_content`, `multi_replace_file_content`, `apply_patch`).
  - Allows writes only to `.agents/orchestration.json`, `.agents/orchestration-overlay.md`, `~/.config/{skills-ii,chief-of-staff}/...`, `~/.local/state/{skills-ii,chief-of-staff}/...`, and `<gemini-root>/{antigravity,antigravity-cli,antigravity-ide}/brain/...`, rejecting `..` traversal and symlinks.
  - Restricts recognized shell commands: denies git mutations, builds, project-file redirections, all `sed` invocations, inline Python, and command-local environment overrides/wrappers. Allows supported inspection (`git status`, `gh issue list`) and scoped Chief helper scripts.
  - Fails closed on malformed stdin JSON (`exit 2`).

## Claude Code (`.claude/settings.json`)

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/skills/chief-of-staff/scripts/chief_guard.py"
          }
        ]
      }
    ]
  }
}
```

## Codex (`.codex/hooks.json`)

Use `"matcher": "*"` to send all hook-supported tools through the guard. It recognizes the listed
file-mutation and shell payloads (`Edit`, `Write`, `MultiEdit`, `Bash`, `exec_command`, `shell_command`,
`apply_patch`, `write_stdin`); unknown tools are not a proven read-only boundary:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/skills/chief-of-staff/scripts/chief_guard.py"
          }
        ]
      }
    ]
  }
}
```

## Antigravity (`.agents/hooks.json`)

For an Antigravity installation supporting named hook objects, use grouped `{matcher, hooks}` entries
for `PreToolUse`. No `SessionStart` or `Stop` commands are needed to install the tool guard:

```json
{
  "chief-of-staff-guard": {
    "PreToolUse": [
      {
        "matcher": "write_to_file|write_file|edit_file|replace_file_content|multi_replace_file_content|run_command",
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/skills/chief-of-staff/scripts/chief_guard.py",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

## Observation and waking

- Launch Chief with `SKILLS_II_ROLE=chief`. Verify writable workers do not inherit that role flag;
  environment inheritance depends on the actual launch route.
- For native children returning in the current turn, keep the observation owner active and use the
  supported wait/completion route. A message-delivery operation may not wake an idle agent.
- Before promising work across turns, identify the existing event producer, exact receiving session,
  supported wake/continuation operation, and observation owner. Verify a completion event reaches an
  idle recipient through that route. This repository installs no such controller or provider bridge.
- Without a verified wake route, report observation as suspended with the next owner and action.
  Do not infer wake support from an installed hook, a notification, or a scheduled timestamp.
- On a real wake, inspect changed state once, refresh the static `/briefing`, and triage under
  [modes.md](modes.md). Avoid tight polling and duplicate messages; retain responsibility through any
  bounded live wait or explicitly authorized handoff.
