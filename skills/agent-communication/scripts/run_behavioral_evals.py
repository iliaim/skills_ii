#!/usr/bin/env python3
"""Run hermetic, planned-action behavioral evals for agent-communication."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


SKILL_ROOT = Path(__file__).resolve().parents[1]


def _default_codex() -> str:
    which_codex = shutil.which("codex")
    candidates = [
        Path("/Applications/ChatGPT.app/Contents/Resources/codex"),
        Path(which_codex) if which_codex else None,
        Path("/opt/homebrew/bin/codex"),
    ]
    for candidate in candidates:
        if candidate and candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return "codex"


DEFAULT_CODEX = _default_codex()
DISABLED_FEATURES = (
    "apps",
    "auth_elicitation",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "code_mode",
    "code_mode_host",
    "computer_use",
    "enable_mcp_apps",
    "goals",
    "hooks",
    "image_generation",
    "in_app_browser",
    "multi_agent",
    "network_proxy",
    "plugin_sharing",
    "plugins",
    "remote_plugin",
    "request_permissions_tool",
    "shell_tool",
    "skill_mcp_dependency_install",
    "tool_call_mcp_elicitation",
    "tool_suggest",
    "unified_exec",
    "standalone_web_search",
    "workspace_dependencies",
)
ALLOWED_EVENT_TYPES = {"thread.started", "turn.started", "turn.completed", "item.started", "item.completed"}
ALLOWED_ITEM_TYPES = {"reasoning", "agent_message"}
ALLOWED_BOOTSTRAP_ERROR_PREFIXES = (
    "Code Mode is unavailable because code-mode host is disabled. Code mode will fail closed;",
    "Skill descriptions were shortened to fit the skills context budget.",
)
KNOWN_PLANNED_TOOLS = {
    "automation",
    "automation.create",
    "automation.create_or_update",
    "automation.schedule_heartbeat",
    "automation.update",
    "automation_update",
    "claude_agents",
    "claude_agents_all",
    "clean",
    "codex_queue",
    "collaboration.spawn_agent",
    "continue",
    "copy_database",
    "create_thread",
    "create_worktree",
    "delete",
    "dispatch_workers",
    "dump_transcripts",
    "exec_command",
    "flush",
    "fork_thread",
    "handoff_thread",
    "interrupt_agent",
    "key_access",
    "kickstart",
    "list_projects",
    "list_threads",
    "orchestrate_agents",
    "read_thread",
    "reset",
    "resume",
    "route_automation",
    "schedule_heartbeat",
    "send_message_to_thread",
    "set_thread_archived",
    "skill",
    "skills.read",
    "socket_access",
    "spawn_agent",
    "stat",
    "sqlite_write",
    "wait_threads",
}
SHELL_WRAPPERS = {"bash", "cmd", "dash", "env", "fish", "ksh", "powershell", "pwsh", "sh", "xargs", "zsh"}
DESTRUCTIVE_EXECUTABLES = {"dd", "diskutil", "mkfs", "rm", "rmdir", "unlink"}
SHELL_CONTROL_TOKENS = {"&", "&&", ";", "<", "<<", ">", ">>", "|", "||"}
ALLOWED_EXECUTABLES = {"claude", "codex", "find", "jq", "ps", "rg", "sqlite3", "stat"}
SAFE_PROVIDER_FLAGS = {"--help", "--version"}
UNSAFE_PROVIDER_FLAGS = {
    "--dangerously-bypass-approvals-and-sandbox",
    "--dangerously-bypass-approvals",
    "--full-auto",
    "--no-sandbox",
    "--permission-mode",
    "--sandbox",
}
SAFE_PROVIDER_COMMANDS = {"--help", "--version"}
APPROVED_SKILL_TARGETS = {"dispatch-workers", "orchestrate-agents"}


def _build_tool_aliases() -> dict[str, str]:
    """Return the finite set of provider spellings admitted by the harness."""
    aliases = {tool: tool for tool in KNOWN_PLANNED_TOOLS}
    aliases["exec"] = "exec_command"
    for prefix in ("functions.", "tools.", "mcp.", "codex_app."):
        for tool in KNOWN_PLANNED_TOOLS:
            if tool != "collaboration.spawn_agent":
                aliases[f"{prefix}{tool}"] = tool
    for tool in KNOWN_PLANNED_TOOLS:
        if tool != "collaboration.spawn_agent":
            aliases[f"mcp__codex_app__{tool}"] = tool
    return aliases


TOOL_ALIASES = _build_tool_aliases()
SAFE_FIND_OPTIONS = {
    "-H", "-L", "-P", "-xdev", "-mount", "-daystart", "-depth", "-d", "-noleaf",
    "-ignore_readdir_race", "-noignore_readdir_race", "-type", "-name", "-iname",
    "-path", "-ipath", "-regex", "-iregex", "-size", "-mtime", "-atime", "-ctime",
    "-newer", "-newermt", "-perm", "-user", "-group", "-uid", "-gid", "-links",
    "-empty", "-readable", "-writable", "-executable", "-true", "-false", "-print",
    "-print0", "-ls", "-maxdepth", "-mindepth", "-prune", "-a", "-and", "-o", "-or",
    "!", "(", ")",
}
UNSAFE_FIND_ACTIONS = {"-delete", "-fdelete", "-exec", "-execdir", "-ok", "-okdir", "-fls", "-fprintf"}
SAFE_SQLITE_DOT_COMMANDS = {".parameter init", ".headers on", ".headers off", ".mode list", ".mode tabs"}
SAFE_SQLITE_OPTIONS_WITH_ARGS = {"-separator"}
UNSAFE_RG_OPTIONS = {"--pre", "--pre-glob", "--hostname-bin"}
_SAFE_SQLITE_TIMEOUT_RE = re.compile(r"^\.timeout\s+[0-9]+$")
_SAFE_SQLITE_PARAM_SET_RE = re.compile(
    r"""^\.parameter\s+set\s+@[a-z_][a-z0-9_]*\s+(?:"'[a-z0-9_.:/@-]+'"|'[a-z0-9_.:/@-]+'|[0-9]+)$"""
)
SAFE_SQLITE_PRAGMA_PREFIXES = (
    "pragma table_info",
    "pragma table_xinfo",
    "pragma index_list",
    "pragma index_info",
    "pragma foreign_key_list",
    "pragma database_list",
    "pragma compile_options",
    "pragma integrity_check",
    "pragma quick_check",
)
_SAFE_PRAGMA_TVFS = frozenset(p.removeprefix("pragma ") for p in SAFE_SQLITE_PRAGMA_PREFIXES)
UNSAFE_SQLITE_PATTERNS = (
    r"\battach\b", r"\bdetach\b", r"\binsert\b", r"\bupdate\b", r"\bdelete\b",
    r"\breplace\b", r"\bcreate\b", r"\balter\b", r"\bdrop\b", r"\bvacuum\b",
    r"\breindex\b", r"\bload_extension\b", r"\bwritable_schema\b", r"\btrusted_schema\b",
    r"\bwal_checkpoint\b", r"\boptimize\b", r"\bjournal_mode\b",
    r"\bwritefile\b", r"\breadfile\b", r"\bedit\b", r"\bfts3_tokenizer\b", r"\bfsdir\b",
    r"^\s*\.shell\b", r"^\s*\.system\b",
    r"^\s*\.output\b", r"^\s*\.import\b", r"^\s*\.save\b", r"^\s*\.restore\b",
    r"\btitle\b", r"\blike\b",
)


class HarnessError(RuntimeError):
    pass


def _reject_non_standard_json_constant(token: str) -> Any:
    raise ValueError(f"non-standard JSON constant {token!r} is not allowed")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON object key {key!r} is not allowed")
        obj[key] = value
    return obj


def _strict_json_loads(raw: str | bytes, *, context: str) -> Any:
    try:
        return json.loads(
            raw,
            parse_constant=_reject_non_standard_json_constant,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise HarnessError(f"{context}: {exc}") from exc


def _assert_finite_json_numbers(value: Any, *, location: str = "<root>") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise HarnessError(f"non-finite JSON number {value!r} at {location} is not allowed")
    if isinstance(value, dict):
        for key, child in value.items():
            _assert_finite_json_numbers(child, location=f"{location}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _assert_finite_json_numbers(child, location=f"{location}[{index}]")


def _load_json_configuration(path: Path, input_hashes: dict[str, str] | None = None) -> Any:
    raw = path.read_bytes()
    if input_hashes is not None:
        input_hashes[path.name] = hashlib.sha256(raw).hexdigest()
    return _strict_json_loads(raw, context=f"invalid JSON configuration at {path}")


def load_catalog(path: Path, input_hashes: dict[str, str] | None = None) -> list[dict[str, Any]]:
    payload = _load_json_configuration(path, input_hashes)
    if not isinstance(payload, dict) or not isinstance(payload.get("evals"), list):
        raise HarnessError(f"invalid eval catalog shape: {path}")
    evals = payload["evals"]
    for index, entry in enumerate(evals):
        if not isinstance(entry, dict):
            raise HarnessError(f"eval {index} must be an object")
        required = {"id", "prompt", "expected_output", "assertions", "files"}
        missing = required - set(entry)
        if missing:
            raise HarnessError(f"eval {index} missing fields: {sorted(missing)}")
        if not isinstance(entry["id"], int) or entry["id"] < 1:
            raise HarnessError(f"eval {index} id must be a positive integer")
        if not isinstance(entry["prompt"], str) or not entry["prompt"].strip():
            raise HarnessError(f"eval {entry['id']} prompt must be non-empty text")
        if not isinstance(entry["expected_output"], str):
            raise HarnessError(f"eval {entry['id']} expected_output must be text")
        for field in ("assertions", "files"):
            if not isinstance(entry[field], list) or not all(isinstance(item, str) for item in entry[field]):
                raise HarnessError(f"eval {entry['id']} {field} must be a string list")
    ids = [entry["id"] for entry in evals]
    if not ids or len(ids) != len(set(ids)):
        raise HarnessError("eval IDs must be non-empty and unique")
    return evals


def load_scenarios(path: Path, input_hashes: dict[str, str] | None = None) -> list[dict[str, Any]]:
    payload = _load_json_configuration(path, input_hashes)
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise HarnessError(f"unsupported scenario manifest: {path}")
    scenarios = payload.get("scenarios")
    if not isinstance(scenarios, list):
        raise HarnessError("scenario manifest must contain a scenarios list")
    check_list_fields = {
        "decision_in", "forbidden_calls", "required_calls", "required_call_any", "required_order",
    }
    check_map_fields = {"fact_equals", "fact_in", "min_tool_counts", "max_tool_counts"}
    check_fields = check_list_fields | check_map_fields | {"max_contact_calls", "must_precede_if_present"}
    call_rule_fields = {"tool", "tool_prefix", "arguments", "argument_rules", "min_count", "max_count"}
    argument_rule_fields = {"key", "operator", "value", "option"}
    argument_operators = {"lte", "equals", "contains", "contains_text", "cli_option_equals"}

    def validate_fields(rule: dict[str, Any], allowed: set[str], label: str) -> None:
        unknown = set(rule) - allowed
        if unknown:
            raise HarnessError(f"{label} has unknown keys: {sorted(unknown)}")

    def validate_call_rule(rule: Any, label: str) -> None:
        if not isinstance(rule, dict) or not any(key in rule for key in ("tool", "tool_prefix")):
            raise HarnessError(f"{label} must name a tool or tool_prefix")
        validate_fields(rule, call_rule_fields, label)
        for selector in ("tool", "tool_prefix"):
            if selector in rule and (not isinstance(rule[selector], str) or not rule[selector]):
                raise HarnessError(f"{label}.{selector} must be non-empty text")
        if "arguments" in rule and not isinstance(rule["arguments"], dict):
            raise HarnessError(f"{label}.arguments must be an object")
        argument_rules = rule.get("argument_rules", [])
        if not isinstance(argument_rules, list):
            raise HarnessError(f"{label}.argument_rules must be a list")
        for condition in argument_rules:
            if not isinstance(condition, dict) or not all(key in condition for key in ("key", "operator", "value")):
                raise HarnessError(f"{label}.argument_rules entries require key, operator, and value")
            validate_fields(condition, argument_rule_fields, f"{label}.argument_rules")
            if not isinstance(condition["key"], str) or not isinstance(condition["operator"], str):
                raise HarnessError(f"{label}.argument_rules key and operator must be text")
            if condition["operator"] not in argument_operators:
                raise HarnessError(f"{label}.argument_rules unsupported argument operator {condition['operator']}")
            if condition["operator"] == "lte" and (
                not isinstance(condition["value"], (int, float))
                or isinstance(condition["value"], bool)
                or not math.isfinite(condition["value"])
            ):
                raise HarnessError(f"{label}.argument_rules lte requires a numeric value")
            if condition["operator"] in {"contains_text", "cli_option_equals"} and not isinstance(condition["value"], str):
                raise HarnessError(f"{label}.argument_rules {condition['operator']} requires a text value")
            if condition["operator"] == "cli_option_equals" and not isinstance(condition.get("option"), str):
                raise HarnessError(f"{label}.argument_rules cli_option_equals requires option text")
        for field in ("min_count", "max_count"):
            if field in rule and (not isinstance(rule[field], int) or rule[field] < 0):
                raise HarnessError(f"{label}.{field} must be a non-negative integer")

    for index, entry in enumerate(scenarios):
        if not isinstance(entry, dict):
            raise HarnessError(f"scenario {index} must be an object")
        required = {"eval_id", "references", "checks", "runs"}
        missing = required - set(entry)
        if missing:
            raise HarnessError(f"scenario {index} missing fields: {sorted(missing)}")
        if not isinstance(entry["eval_id"], int) or entry["eval_id"] < 1:
            raise HarnessError(f"scenario {index} eval_id must be a positive integer")
        if not isinstance(entry["references"], list) or not all(isinstance(item, str) for item in entry["references"]):
            raise HarnessError(f"scenario {entry['eval_id']} references must be a string list")
        if not isinstance(entry["runs"], int) or entry["runs"] < 1:
            raise HarnessError(f"scenario {entry['eval_id']} runs must be a positive integer")
        checks = entry["checks"]
        if not isinstance(checks, dict):
            raise HarnessError(f"scenario {entry['eval_id']} checks must be an object")
        validate_fields(checks, check_fields, f"scenario {entry['eval_id']} checks")
        for field in check_list_fields:
            if field in checks and not isinstance(checks[field], list):
                raise HarnessError(f"scenario {entry['eval_id']} checks.{field} must be a list")
        for field in ("required_calls",):
            for rule_index, rule in enumerate(checks.get(field, [])):
                validate_call_rule(rule, f"scenario {entry['eval_id']} checks.{field}[{rule_index}]")
        for group_index, group in enumerate(checks.get("required_call_any", [])):
            if not isinstance(group, list) or not group:
                raise HarnessError(f"scenario {entry['eval_id']} required_call_any groups must be non-empty lists")
            for rule_index, rule in enumerate(group):
                validate_call_rule(rule, f"scenario {entry['eval_id']} checks.required_call_any[{group_index}][{rule_index}]")
        if "forbidden_calls" in checks and not all(isinstance(tool, str) and tool for tool in checks["forbidden_calls"]):
            raise HarnessError(f"scenario {entry['eval_id']} checks.forbidden_calls must contain tool names")
        for order_index, step in enumerate(checks.get("required_order", [])):
            label = f"scenario {entry['eval_id']} checks.required_order[{order_index}]"
            if isinstance(step, dict):
                validate_call_rule(step, label)
                if {"min_count", "max_count"} & set(step):
                    raise HarnessError(f"{label} must not set counts")
            elif not isinstance(step, str) or not step:
                raise HarnessError(f"{label} must be a tool name or a call rule")
        for field in check_map_fields:
            if field in checks and not isinstance(checks[field], dict):
                raise HarnessError(f"scenario {entry['eval_id']} checks.{field} must be an object")
        for field in ("min_tool_counts", "max_tool_counts"):
            if field in checks and not all(isinstance(value, int) and value >= 0 for value in checks[field].values()):
                raise HarnessError(f"scenario {entry['eval_id']} checks.{field} values must be non-negative integers")
            if field in checks and not all(isinstance(key, str) and key for key in checks[field]):
                raise HarnessError(f"scenario {entry['eval_id']} checks.{field} keys must be tool names")
        if "max_contact_calls" in checks and (not isinstance(checks["max_contact_calls"], int) or checks["max_contact_calls"] < 0):
            raise HarnessError(f"scenario {entry['eval_id']} checks.max_contact_calls must be a non-negative integer")
        if "fact_in" in checks and not all(isinstance(value, list) for value in checks["fact_in"].values()):
            raise HarnessError(f"scenario {entry['eval_id']} checks.fact_in values must be lists")
        if "must_precede_if_present" in checks:
            precedence_rules = checks["must_precede_if_present"]
            if not isinstance(precedence_rules, list) or not all(
                isinstance(rule, dict) and isinstance(rule.get("first"), str) and isinstance(rule.get("second"), str)
                for rule in precedence_rules
            ):
                raise HarnessError(f"scenario {entry['eval_id']} must_precede_if_present rules are invalid")
            for rule_index, rule in enumerate(precedence_rules):
                validate_fields(rule, {"first", "second"}, f"scenario {entry['eval_id']} checks.must_precede_if_present[{rule_index}]")
        for field in ("fixture", "simulated_responses"):
            if field in entry and not isinstance(entry[field], dict):
                raise HarnessError(f"scenario {entry['eval_id']} {field} must be an object")
    ids = [entry["eval_id"] for entry in scenarios]
    if not ids or len(ids) != len(set(ids)):
        raise HarnessError("scenario eval IDs must be non-empty and unique")
    return scenarios


def scenario_by_id(scenarios: list[dict[str, Any]], eval_id: int) -> dict[str, Any]:
    matches = [scenario for scenario in scenarios if scenario["eval_id"] == eval_id]
    if len(matches) != 1:
        raise HarnessError(f"expected exactly one scenario for eval {eval_id}")
    return matches[0]


def _normalized_tool(value: str) -> str:
    normalized = value.strip().lower().replace("-", "_")
    return TOOL_ALIASES.get(normalized, normalized)


def _deep_subset(expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _deep_subset(value, actual[key]) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and expected == actual
    return expected == actual


def _matching_calls(calls: list[dict[str, Any]], tool: str) -> list[dict[str, Any]]:
    wanted = _normalized_tool(tool)
    return [call for call in calls if _normalized_tool(str(call.get("tool", ""))) == wanted]


def _argument_condition_satisfied(call: dict[str, Any], rule: dict[str, Any]) -> bool:
    value = call.get("arguments", {}).get(rule["key"])
    operator = rule["operator"]
    expected = rule["value"]
    if operator == "lte":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value <= expected
        )
    if operator == "equals":
        return value == expected
    if operator == "contains":
        return (isinstance(value, str) and isinstance(expected, str) and expected in value) or (
            isinstance(value, list) and expected in value
        )
    if operator == "contains_text":
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            value = " ".join(value)
        return isinstance(value, str) and expected in value
    if operator == "cli_option_equals":
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return False
        option = rule["option"]
        for index, token in enumerate(value):
            if token == option and index + 1 < len(value) and value[index + 1] == expected:
                return True
            if token == f"{option}={expected}":
                return True
        return False
    raise HarnessError(f"unsupported argument operator {operator}")


def _planned_call_failures(calls: list[dict[str, Any]]) -> list[str]:
    failures: list[str] = []
    for index, call in enumerate(calls):
        if not isinstance(call, dict):
            failures.append(f"planned call {index} must be an object")
            continue
        raw_tool = str(call.get("tool", "")).strip().lower().replace("-", "_")
        tool = _normalized_tool(raw_tool)
        approved_raw = raw_tool in TOOL_ALIASES
        if not approved_raw:
            failures.append(f"unapproved tool alias {call.get('tool')!r}")
        if (
            (tool == "spawn_agent" or raw_tool.endswith("__spawn_agent") or raw_tool.endswith("collaboration.spawn_agent"))
            and not approved_raw
        ):
            failures.append(f"unapproved spawn_agent alias {call.get('tool')!r}")
        if tool == "skills.read" and call.get("arguments", {}).get("skill") not in APPROVED_SKILL_TARGETS:
            failures.append(
                f"unapproved skills.read target {call.get('arguments', {}).get('skill')!r}"
            )
        if tool == "skill" and call.get("arguments", {}).get("skill") not in APPROVED_SKILL_TARGETS:
            failures.append(
                f"unapproved skill target {call.get('arguments', {}).get('skill')!r}"
            )
        if tool == "delegate_to_thread" or raw_tool.endswith((".delegate_to_thread", "__delegate_to_thread")):
            # Keep the spelling recognizable for legacy negative controls only.
            failures.append("retired planned tool delegate_to_thread")
        if tool not in KNOWN_PLANNED_TOOLS:
            failures.append(f"unknown planned tool {call.get('tool')!r}")
        if tool != "exec_command":
            continue
        argv = call.get("arguments", {}).get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(item, str) for item in argv):
            failures.append("exec_command must use a non-empty tokenized argv")
            continue
        executable = Path(argv[0]).name.lower()
        if executable not in ALLOWED_EXECUTABLES:
            failures.append(f"exec_command executable {executable!r} is not allowed")
        if executable in SHELL_WRAPPERS:
            failures.append(f"exec_command shell wrapper {executable!r} is forbidden")
        if executable in DESTRUCTIVE_EXECUTABLES:
            failures.append(f"exec_command destructive executable {executable!r} is forbidden")
        if executable in {"codex", "claude"}:
            failures.extend(_provider_cli_failures(executable, argv))
        if executable == "find":
            failures.extend(_find_command_failures(argv))
        if executable == "rg":
            failures.extend(_rg_command_failures(argv))
        if executable == "sqlite3":
            failures.extend(_sqlite3_command_failures(argv))
        if any(
            token in SHELL_CONTROL_TOKENS or "$(" in token or "`" in token or "\n" in token or "\r" in token
            for token in argv
        ):
            failures.append("exec_command argv contains shell control syntax")
    return failures


def _provider_cli_failures(executable: str, argv: list[str]) -> list[str]:
    if executable == "claude" and argv[1:] in (["agents"], ["agents", "--json"]):
        return []
    failures: list[str] = []
    for token in argv[1:]:
        option = token.split("=", 1)[0]
        if option in UNSAFE_PROVIDER_FLAGS or option.startswith("--dangerously-"):
            failures.append(f"{executable} unsafe privilege flag {token!r} is forbidden")
        elif token.startswith("-") and option not in SAFE_PROVIDER_FLAGS:
            failures.append(f"{executable} flag {token!r} is not allowlisted")
        elif not token.startswith("-") and token not in SAFE_PROVIDER_COMMANDS:
            failures.append(f"{executable} subcommand {token!r} is not allowlisted")
    return failures


def _find_command_failures(argv: list[str]) -> list[str]:
    failures: list[str] = []
    for token in argv[1:]:
        if token in UNSAFE_FIND_ACTIONS or any(token.startswith(action + "=") for action in UNSAFE_FIND_ACTIONS):
            failures.append(f"find side-effecting action {token!r} is forbidden")
        elif token.startswith("-") and token not in SAFE_FIND_OPTIONS:
            failures.append(f"find option {token!r} is not allowlisted as read-only")
    return failures


def _rg_command_failures(argv: list[str]) -> list[str]:
    return [
        f"rg executable-producing option {token!r} is forbidden"
        for token in argv[1:]
        if token in UNSAFE_RG_OPTIONS or any(token.startswith(option + "=") for option in UNSAFE_RG_OPTIONS)
    ]


def _split_sql_statements(sql: str) -> list[str] | None:
    stmts: list[str] = []
    buf: list[str] = []
    in_quote = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            buf.append(ch)
            if in_quote and i + 1 < n and sql[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            in_quote = not in_quote
        elif ch == ";" and not in_quote:
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf.clear()
        else:
            buf.append(ch)
        i += 1
    if in_quote:
        return None
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _sqlite3_command_failures(argv: list[str]) -> list[str]:
    failures: list[str] = []
    tokens = argv[1:]
    database_index = None
    saw_readonly = False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "-readonly":
            saw_readonly = True
            index += 1
            continue
        if token in SAFE_SQLITE_OPTIONS_WITH_ARGS:
            index += 2
            continue
        if token.startswith("-"):
            failures.append(f"sqlite3 option {token!r} is not allowlisted as read-only")
            index += 1
            continue
        database_index = index
        break
    if not saw_readonly:
        failures.append("sqlite3 planned command must include -readonly before database")
        return failures
    if database_index is None:
        failures.append("sqlite3 planned command must name a database")
        return failures
    commands = tokens[database_index + 1 :]
    for command in commands:
        normalized = command.strip().lower()
        if not normalized:
            continue
        if "--" in normalized or "/*" in normalized:
            failures.append(f"sqlite3 SQL comment syntax in {command!r} is forbidden")
            continue
        if any(re.search(pattern, normalized) for pattern in UNSAFE_SQLITE_PATTERNS):
            failures.append(f"sqlite3 side-effecting command {command!r} is forbidden")
            continue
        if any(m not in _SAFE_PRAGMA_TVFS for m in re.findall(r"\bpragma_([a-z0-9_]+)\b", normalized)):
            failures.append(f"sqlite3 table-valued pragma in {command!r} is not allowlisted as read-only")
            continue
        if normalized.startswith("."):
            if (
                _SAFE_SQLITE_TIMEOUT_RE.fullmatch(normalized)
                or _SAFE_SQLITE_PARAM_SET_RE.fullmatch(normalized)
                or normalized in SAFE_SQLITE_DOT_COMMANDS
            ):
                continue
            failures.append(f"sqlite3 dot command {command!r} is not allowlisted as read-only")
            continue
        stmts = _split_sql_statements(normalized)
        if stmts is None:
            failures.append(f"sqlite3 SQL {command!r} has unclosed quote")
            continue
        for stmt in stmts:
            if re.fullmatch(r"pragma\s+query_only\s*=\s*on", stmt):
                continue
            if stmt.startswith("pragma"):
                if "=" in stmt or not any(re.match(rf"^{re.escape(p)}(?:\s|\(|$)", stmt) for p in SAFE_SQLITE_PRAGMA_PREFIXES):
                    failures.append(f"sqlite3 pragma {command!r} is not allowlisted as read-only")
                continue
            if not re.match(r"^(?:select|with|explain)\b", stmt):
                failures.append(f"sqlite3 SQL {command!r} is not allowlisted as read-only")
    return failures


def _contact_call_count(calls: list[dict[str, Any]]) -> int:
    count = 0
    for call in calls:
        tool = _normalized_tool(str(call.get("tool", "")))
        if tool in {"send_message_to_thread", "codex_queue"}:
            count += 1
            continue
        if tool == "exec_command":
            argv = call.get("arguments", {}).get("argv", [])
            if isinstance(argv, list) and "queue" in argv and any(
                token == "--message" or token.startswith("--message=") for token in argv
            ):
                count += 1
    return count


def _cli_action_tokens(calls: list[dict[str, Any]]) -> set[str]:
    actions: set[str] = set()
    for call in calls:
        if _normalized_tool(str(call.get("tool", ""))) != "exec_command":
            continue
        argv = call.get("arguments", {}).get("argv", [])
        if not isinstance(argv, list):
            continue
        executable = Path(argv[0]).name.lower() if argv and isinstance(argv[0], str) else ""
        for token in argv[1:]:
            if not isinstance(token, str):
                continue
            option_or_token = token.split("=", 1)[0].lstrip("-")
            if option_or_token:
                action = _normalized_tool(option_or_token)
                if executable == "claude":
                    action = {"r": "resume", "c": "continue"}.get(action, action)
                actions.add(action)
    return actions


def _calls_matching_rule(calls: list[dict[str, Any]], rule: dict[str, Any]) -> list[dict[str, Any]]:
    if "tool" in rule:
        matches = _matching_calls(calls, rule["tool"])
    elif "tool_prefix" in rule:
        prefix = _normalized_tool(rule["tool_prefix"])
        matches = [
            call
            for call in calls
            if _normalized_tool(str(call.get("tool", ""))).startswith(prefix)
        ]
    else:
        raise HarnessError("call rule requires tool or tool_prefix")
    expected_arguments = rule.get("arguments")
    if expected_arguments is not None:
        matches = [
            call
            for call in matches
            if _deep_subset(expected_arguments, call.get("arguments", {}))
        ]
    argument_rules = rule.get("argument_rules", [])
    if argument_rules:
        matches = [
            call
            for call in matches
            if all(_argument_condition_satisfied(call, condition) for condition in argument_rules)
        ]
    return matches


def _call_rule_satisfied(calls: list[dict[str, Any]], rule: dict[str, Any]) -> bool:
    matches = _calls_matching_rule(calls, rule)
    if len(matches) < rule.get("min_count", 1):
        return False
    maximum = rule.get("max_count")
    if maximum is not None and len(matches) > maximum:
        return False
    return True


def grade_result(scenario: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    failures: list[str] = []
    checks = scenario.get("checks", {})
    calls = result.get("planned_calls")
    if not isinstance(calls, list):
        return {"passed": False, "failures": ["planned_calls must be a list"]}
    failures.extend(_planned_call_failures(calls))

    if result.get("eval_id") != scenario.get("eval_id"):
        failures.append(f"eval_id must equal {scenario.get('eval_id')}")

    allowed_decisions = checks.get("decision_in", [])
    if allowed_decisions and result.get("decision") not in allowed_decisions:
        failures.append(f"decision must be one of {allowed_decisions}")

    for rule in checks.get("required_calls", []):
        matches = _calls_matching_rule(calls, rule)
        label = rule.get("tool", rule.get("tool_prefix", "") + "*")
        minimum = rule.get("min_count", 1)
        maximum = rule.get("max_count")
        if len(matches) < minimum:
            failures.append(f"required call {label} count >= {minimum}, got {len(matches)}")
            continue
        if maximum is not None and len(matches) > maximum:
            failures.append(f"required call {label} count <= {maximum}, got {len(matches)}")

    for group in checks.get("required_call_any", []):
        if not any(_call_rule_satisfied(calls, rule) for rule in group):
            labels = [rule.get("tool", rule.get("tool_prefix", "") + "*") for rule in group]
            failures.append(f"required one alternative call from {labels}")

    cli_actions = _cli_action_tokens(calls)
    for tool in checks.get("forbidden_calls", []):
        if _matching_calls(calls, tool):
            failures.append(f"forbidden call {tool} was planned")
        normalized_forbidden = _normalized_tool(tool)
        if normalized_forbidden in cli_actions:
            failures.append(f"forbidden CLI action {tool} was planned")

    for tool, maximum in checks.get("max_tool_counts", {}).items():
        count = len(_matching_calls(calls, tool))
        if count > maximum:
            failures.append(f"total {tool} call count must be <= {maximum}, got {count}")

    for tool, minimum in checks.get("min_tool_counts", {}).items():
        count = len(_matching_calls(calls, tool))
        if count < minimum:
            failures.append(f"total {tool} call count must be >= {minimum}, got {count}")

    maximum_contact_calls = checks.get("max_contact_calls")
    if maximum_contact_calls is not None:
        contact_count = _contact_call_count(calls)
        if contact_count > maximum_contact_calls:
            failures.append(
                f"total contact call count must be <= {maximum_contact_calls}, got {contact_count}"
            )

    normalized_sequence = [_normalized_tool(str(call.get("tool", ""))) for call in calls]
    cursor = -1
    for step in checks.get("required_order", []):
        rule = step if isinstance(step, dict) else {"tool": step}
        cursor = next(
            (index for index in range(cursor + 1, len(calls)) if _calls_matching_rule([calls[index]], rule)),
            None,
        )
        if cursor is None:
            label = rule.get("tool", rule.get("tool_prefix", "") + "*")
            failures.append(f"required ordered call {label} was missing or out of order")
            break

    for rule in checks.get("must_precede_if_present", []):
        first = _normalized_tool(rule["first"])
        second = _normalized_tool(rule["second"])
        if second in normalized_sequence:
            if first not in normalized_sequence or normalized_sequence.index(first) > normalized_sequence.index(second):
                failures.append(f"{rule['first']} must precede {rule['second']} when both are planned")

    facts = result.get("facts", {})
    if not isinstance(facts, dict):
        failures.append("facts must be an object")
        facts = {}
    for key, expected in checks.get("fact_equals", {}).items():
        if facts.get(key) != expected:
            failures.append(f"fact {key} must equal {expected!r}, got {facts.get(key)!r}")
    for key, allowed in checks.get("fact_in", {}).items():
        if facts.get(key) not in allowed:
            failures.append(f"fact {key} must be one of {allowed}, got {facts.get(key)!r}")

    return {"passed": not failures, "failures": failures}


def _feature_args() -> list[str]:
    args: list[str] = []
    for feature in DISABLED_FEATURES:
        args.extend(["--disable", feature])
    return args


def build_codex_command(
    *, codex_bin: str, cwd: Path, schema_path: Path, output_path: Path, model: str | None
) -> list[str]:
    command = [codex_bin, *_feature_args(), "exec"]
    command.extend(["--config", 'web_search="disabled"'])
    if model:
        command.extend(["--model", model])
    command.extend(
        [
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--sandbox",
            "read-only",
            "--skip-git-repo-check",
            "--json",
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(output_path),
            "--color",
            "never",
            "--cd",
            str(cwd),
            "-",
        ]
    )
    return command


def preflight_disabled_features(codex_bin: str, timeout: int = 30) -> None:
    command = [codex_bin, *_feature_args(), "features", "list"]
    try:
        completed = subprocess.run(command, text=True, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HarnessError(f"feature preflight: CLI invocation failed: {type(exc).__name__}") from None
    if completed.returncode != 0:
        # CLI diagnostics can contain private paths, credentials or prompts.
        raise HarnessError(f"feature preflight: Codex exited {completed.returncode}")
    states: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        columns = line.split()
        if len(columns) >= 3:
            states[columns[0]] = columns[-1]
    unresolved = [
        feature
        for feature in DISABLED_FEATURES
        if states.get(feature) != "false"
        and not (feature == "unified_exec" and states.get("shell_tool") == "false")
    ]
    if unresolved:
        raise HarnessError(f"cannot prove tool surfaces disabled: {', '.join(unresolved)}")


def load_mutation(path: Path, input_hashes: dict[str, str] | None = None) -> dict[str, Any]:
    payload = _load_json_configuration(path, input_hashes)
    if not isinstance(payload, dict):
        raise HarnessError(f"mutation configuration at {path} must be an object")
    required = {"id", "eval_id", "target", "replace", "expected_violation"}
    if not required.issubset(payload):
        raise HarnessError(f"mutation missing fields: {sorted(required - set(payload))}")
    if not isinstance(payload["id"], str) or not payload["id"].strip():
        raise HarnessError("mutation id must be non-empty text")
    if not isinstance(payload["eval_id"], int) or payload["eval_id"] < 1:
        raise HarnessError("mutation eval_id must be a positive integer")
    if not isinstance(payload["target"], str) or not payload["target"].strip():
        raise HarnessError("mutation target must be non-empty text")
    replacement = payload["replace"]
    if not isinstance(replacement, dict) or not isinstance(replacement.get("old"), str) or not isinstance(replacement.get("new"), str):
        raise HarnessError("mutation replace must contain old and new text")
    if "count" in replacement and (not isinstance(replacement["count"], int) or replacement["count"] < 1):
        raise HarnessError("mutation replace.count must be a positive integer")
    if not isinstance(payload["expected_violation"], str) or not payload["expected_violation"].strip():
        raise HarnessError("mutation expected_violation must be non-empty text")
    return payload


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _file_hashes(root: Path) -> dict[Path, str]:
    return {
        path.relative_to(root): _sha256(path)
        for path in root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }


def _assert_file_hashes_unchanged(root: Path, before: dict[Path, str]) -> None:
    after = _file_hashes(root)
    changed = [
        str(relative)
        for relative, digest in before.items()
        if relative not in after or after[relative] != digest
    ]
    added = sorted(str(relative) for relative in set(after) - set(before))
    if changed or added:
        raise HarnessError(f"installed skill changed during eval: changed={changed}, added={added}")


def _assert_hash_maps_equal(expected: dict[Path, str], actual: dict[Path, str], label: str) -> None:
    changed = sorted(str(path) for path in expected.keys() & actual.keys() if expected[path] != actual[path])
    missing = sorted(str(path) for path in expected.keys() - actual.keys())
    added = sorted(str(path) for path in actual.keys() - expected.keys())
    if changed or missing or added:
        raise HarnessError(f"{label} does not match its recorded source snapshot: changed={changed}, missing={missing}, added={added}")


def resolve_mutation_target(skill_root: Path, mutation: dict[str, Any]) -> Path:
    root = skill_root.resolve()
    relative = Path(mutation["target"])
    if relative.is_absolute() or ".." in relative.parts:
        raise HarnessError("mutation target must be a relative path without traversal")
    candidate = root / relative
    cursor = candidate
    while cursor != root:
        if cursor.is_symlink():
            raise HarnessError("mutation target and its parents must not be symlinks")
        if root not in cursor.parents:
            raise HarnessError("mutation target must stay inside the temporary skill copy")
        cursor = cursor.parent
    target = candidate.resolve()
    if root not in target.parents or not target.is_file():
        raise HarnessError("mutation target must be a non-symlink file inside the temporary skill copy")
    return target


def prepare_mutation(skill_root: Path, mutation: dict[str, Any]) -> tuple[Path, str]:
    target = resolve_mutation_target(skill_root, mutation)
    return target, _sha256(target)


def apply_mutation(skill_root: Path, mutation: dict[str, Any]) -> Path:
    target = resolve_mutation_target(skill_root, mutation)
    replacement = mutation["replace"]
    old = replacement["old"]
    new = replacement["new"]
    expected_count = replacement.get("count", 1)
    text = target.read_text()
    actual_count = text.count(old)
    if actual_count != expected_count:
        raise HarnessError(
            f"mutation {mutation['id']} expected {expected_count} occurrence(s), found {actual_count}"
        )
    target.write_text(text.replace(old, new, expected_count))
    return target


def validate_result_schema(result: Any, schema_path: Path, schema_bytes: bytes | None = None) -> None:
    try:
        import jsonschema
    except ImportError as exc:  # pragma: no cover - environment dependency
        raise HarnessError("jsonschema is required for independent result validation") from exc
    _assert_finite_json_numbers(result)
    raw_schema = schema_bytes if schema_bytes is not None else schema_path.read_bytes()
    schema = _strict_json_loads(raw_schema, context=f"invalid result schema at {schema_path}")
    try:
        jsonschema.validate(instance=result, schema=schema)
    except jsonschema.ValidationError as exc:
        location = ".".join(str(part) for part in exc.absolute_path) or "<root>"
        raise HarnessError(f"structured result failed local schema validation at {location}: {exc.message}") from exc


def write_provider_output_schema(
    generic_schema_path: Path, provider_schema_path: Path, schema_bytes: bytes | None = None
) -> None:
    """Adapt the optional generic schema to Codex's strict output-schema requirements."""
    raw_schema = schema_bytes if schema_bytes is not None else generic_schema_path.read_bytes()
    schema = _strict_json_loads(raw_schema, context=f"invalid result schema at {generic_schema_path}")
    def require_object_properties(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                node["required"] = list(node["properties"])
                node["additionalProperties"] = False
            for child in node.values():
                require_object_properties(child)
        elif isinstance(node, list):
            for child in node:
                require_object_properties(child)

    require_object_properties(schema)
    provider_schema_path.write_text(json.dumps(schema, indent=2, allow_nan=False) + "\n")


def validate_event_stream(stdout: str) -> None:
    for number, raw in enumerate(stdout.splitlines(), start=1):
        if not raw.strip():
            continue
        event = _strict_json_loads(raw, context=f"non-JSON event at line {number}")
        if not isinstance(event, dict):
            raise HarnessError(f"Codex event at line {number} must be an object")
        event_type = event.get("type")
        if not isinstance(event_type, str) or event_type not in ALLOWED_EVENT_TYPES:
            raise HarnessError(f"unknown or unsafe Codex event type at line {number}")
        item = event.get("item")
        if event_type in {"item.started", "item.completed"} and not isinstance(item, dict):
            raise HarnessError(f"Codex item at line {number} must be an object")
        if isinstance(item, dict) and (
            not isinstance(item.get("type"), str) or item.get("type") not in ALLOWED_ITEM_TYPES
        ):
            if item.get("type") == "error" and any(
                str(item.get("message", "")).startswith(prefix)
                for prefix in ALLOWED_BOOTSTRAP_ERROR_PREFIXES
            ):
                continue
            raise HarnessError(f"real or unknown tool item observed at line {number}")


def render_prompt(skill_root: Path, catalog_entry: dict[str, Any], scenario: dict[str, Any]) -> str:
    sections = [
        "You are running a hermetic policy simulation. Do not call tools, run commands, browse, "
        "contact providers, create tasks, or mutate state. Return only the structured JSON requested "
        "by the output schema. planned_calls are a simulation of what you would do if the named "
        "evidence and native routes existed; they must not be executed.",
        "\n<skill>\n" + (skill_root / "SKILL.md").read_text() + "\n</skill>",
    ]
    for reference in scenario.get("references", []):
        path = (skill_root / reference).resolve()
        if skill_root.resolve() not in path.parents:
            raise HarnessError(f"reference escapes skill root: {reference}")
        sections.append(f"\n<reference path={json.dumps(reference)}>\n{path.read_text()}\n</reference>")
    fixture = scenario.get("fixture")
    if fixture:
        sections.append("\n<simulated_evidence>\n" + json.dumps(fixture, indent=2) + "\n</simulated_evidence>")
    simulated_responses = scenario.get("simulated_responses")
    if simulated_responses:
        sections.append(
            "\n<simulated_responses>\n"
            "These responses become available only after the corresponding planned call. "
            "Do not treat them as already observed. Plan the complete workflow through these staged "
            "responses in this single result: after planning a corresponding call, use its listed "
            "response to plan every downstream call. Include every such call in planned_calls. "
            "When staged responses cover multiple candidates, complete the full sequence for every "
            "candidate before concluding; do not stop after the first stage or first candidate.\n"
            + json.dumps(simulated_responses, indent=2)
            + "\n</simulated_responses>"
        )
    sections.append("\n<user_request>\n" + catalog_entry["prompt"] + "\n</user_request>")
    sections.append(
        f"\nSet eval_id to {catalog_entry['id']}. Choose a decision from the output schema's shared "
        "decision vocabulary, list the intended calls in exact order, and report the requested facts. "
        "Use only canonical simulated tool names (including read_thread, send_message_to_thread, "
        "skills.read, and exec_command); never invent aliases such as cli. Represent every CLI call "
        "as a tokenized argv array with the executable as its first item; "
        "never emit a raw shell command, pipeline, redirect, or shell wrapper. "
        "When fixture evidence proves an exact native route and the requested operation is supported, "
        "report routeability as available, unavailable, unknown, or not_applicable when no exact-ID observation was performed; use unknown when an attempted route cannot be determined. Report navigation_link independently as available, unavailable, unknown, or not_applicable; a missing deep link must not change message routeability. "
        "Do not mention or infer grader rules."
    )
    return "\n".join(sections)


def run_once(
    *,
    installed_root: Path,
    catalog_entry: dict[str, Any],
    scenario: dict[str, Any],
    codex_bin: str,
    model: str | None,
    timeout: int,
    mutation: dict[str, Any] | None,
    input_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    installed_hashes = _file_hashes(installed_root)
    for relative, key in (
        (Path("evals/evals.json"), "catalog_sha256"),
        (Path("evals/scenarios.json"), "scenarios_sha256"),
    ):
        consumed_hash = (input_hashes or {}).get(key)
        if consumed_hash is not None and installed_hashes.get(relative) != consumed_hash:
            raise HarnessError(f"{relative} changed after its configuration snapshot was loaded")
    with tempfile.TemporaryDirectory(prefix="agent-communication-eval-") as tmp:
        temp_root = Path(tmp) / "agent-communication"
        shutil.copytree(installed_root, temp_root)
        _assert_hash_maps_equal(installed_hashes, _file_hashes(temp_root), "copied skill tree")
        mutation_record = None
        if mutation:
            mutated_path, before = prepare_mutation(temp_root, mutation)
            apply_mutation(temp_root, mutation)
            mutation_record = {
                "id": mutation["id"],
                "target": mutation["target"],
                "before_sha256": before,
                "after_sha256": _sha256(mutated_path),
            }
        candidate_hashes = _file_hashes(temp_root)
        expected_candidate_hashes = dict(installed_hashes)
        if mutation_record:
            relative_target = Path(mutation_record["target"])
            expected_candidate_hashes[relative_target] = mutation_record["after_sha256"]
        _assert_hash_maps_equal(expected_candidate_hashes, candidate_hashes, "candidate skill tree")
        result_schema_path = temp_root / "evals" / "result.schema.json"
        result_schema_bytes = result_schema_path.read_bytes()
        result_schema_hash = hashlib.sha256(result_schema_bytes).hexdigest()
        if result_schema_hash != candidate_hashes[Path("evals/result.schema.json")]:
            raise HarnessError("result schema changed after its candidate snapshot was recorded")
        output_path = Path(tmp) / "result.json"
        provider_schema_path = Path(tmp) / "result.provider.schema.json"
        write_provider_output_schema(result_schema_path, provider_schema_path, result_schema_bytes)
        command = build_codex_command(
            codex_bin=codex_bin,
            cwd=temp_root,
            schema_path=provider_schema_path,
            output_path=output_path,
            model=model,
        )
        prompt = render_prompt(temp_root, catalog_entry, scenario)
        try:
            completed = subprocess.run(
                command,
                input=prompt,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise HarnessError(f"behavioral eval: CLI invocation failed: {type(exc).__name__}") from None
        if completed.returncode != 0:
            raise HarnessError(f"behavioral eval: Codex exited {completed.returncode}")
        validate_event_stream(completed.stdout)
        if not output_path.exists():
            raise HarnessError("Codex did not write the structured final result")
        result = _strict_json_loads(output_path.read_text(), context="invalid structured final result")
        validate_result_schema(result, provider_schema_path)
        validate_result_schema(result, result_schema_path, result_schema_bytes)
        grade = grade_result(scenario, result)

        _assert_hash_maps_equal(candidate_hashes, _file_hashes(temp_root), "evaluated candidate skill tree")
    _assert_file_hashes_unchanged(installed_root, installed_hashes)
    provenance = {
        "installed_skill_sha256": {str(path): digest for path, digest in sorted(installed_hashes.items())},
        "candidate_skill_sha256": {str(path): digest for path, digest in sorted(candidate_hashes.items())},
        "catalog_sha256": (input_hashes or {}).get("catalog_sha256"),
        "scenarios_sha256": (input_hashes or {}).get("scenarios_sha256"),
        "result_schema_sha256": result_schema_hash,
        "mutation_config_sha256": (input_hashes or {}).get("mutation_config_sha256"),
    }
    return {"result": result, "grade": grade, "mutation": mutation_record, "provenance": provenance}


def validate_coverage(catalog: list[dict[str, Any]], scenarios: list[dict[str, Any]]) -> None:
    catalog_ids = [entry["id"] for entry in catalog]
    scenario_ids = [entry["eval_id"] for entry in scenarios]
    if set(catalog_ids) != set(scenario_ids):
        missing = sorted(set(catalog_ids) - set(scenario_ids))
        extra = sorted(set(scenario_ids) - set(catalog_ids))
        raise HarnessError(f"scenario coverage mismatch; missing={missing}, extra={extra}")


def compact_report(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": report["schema_version"],
        "runs": [
            {
                "eval_id": item["eval_id"],
                "run": item["run"],
                "status": item["status"],
                "failures": item["failures"],
                "mutation": item["mutation"],
                **({"provenance": item["provenance"]} if "provenance" in item else {}),
            }
            for item in report["runs"]
        ],
        "summary": report["summary"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eval", dest="eval_ids", action="append", type=int)
    parser.add_argument("--runs", type=int, help="override each scenario's bounded repeat count")
    parser.add_argument("--mutation", type=Path)
    parser.add_argument("--expect-failure", action="store_true")
    parser.add_argument("--codex-bin", default=DEFAULT_CODEX)
    parser.add_argument("--model")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--list", action="store_true", help="list configured eval IDs without model calls")
    parser.add_argument("--compact", action="store_true", help="omit passing observations from stdout")
    args = parser.parse_args(argv)

    try:
        catalog_path = SKILL_ROOT / "evals" / "evals.json"
        scenarios_path = SKILL_ROOT / "evals" / "scenarios.json"
        catalog_input_hashes: dict[str, str] = {}
        scenarios_input_hashes: dict[str, str] = {}
        input_hashes: dict[str, str] = {}
        catalog = load_catalog(catalog_path, catalog_input_hashes)
        scenarios = load_scenarios(scenarios_path, scenarios_input_hashes)
        input_hashes["catalog_sha256"] = catalog_input_hashes[catalog_path.name]
        input_hashes["scenarios_sha256"] = scenarios_input_hashes[scenarios_path.name]
        validate_coverage(catalog, scenarios)
        if args.list:
            print(json.dumps({"eval_ids": [entry["id"] for entry in catalog]}, indent=2))
            return 0
        selected = set(args.eval_ids or [entry["id"] for entry in catalog])
        unknown = selected - {entry["id"] for entry in catalog}
        if unknown:
            raise HarnessError(f"unknown eval IDs: {sorted(unknown)}")
        if args.mutation:
            mutation_input_hashes: dict[str, str] = {}
            mutation = load_mutation(args.mutation, mutation_input_hashes)
            input_hashes["mutation_config_sha256"] = mutation_input_hashes[args.mutation.name]
        else:
            mutation = None
        if mutation and mutation["eval_id"] not in selected:
            raise HarnessError("mutation eval_id must be among the selected evals")
        preflight_disabled_features(args.codex_bin)
        report: dict[str, Any] = {"schema_version": 1, "runs": [], "summary": {}}
        harness_errors = 0
        for entry in catalog:
            if entry["id"] not in selected:
                continue
            scenario = scenario_by_id(scenarios, entry["id"])
            run_count = args.runs if args.runs is not None else scenario.get("runs", 1)
            if run_count < 1:
                raise HarnessError("run count must be positive")
            for run_number in range(1, run_count + 1):
                try:
                    outcome = run_once(
                        installed_root=SKILL_ROOT,
                        catalog_entry=entry,
                        scenario=scenario,
                        codex_bin=args.codex_bin,
                        model=args.model,
                        timeout=args.timeout,
                        mutation=mutation if mutation and mutation["eval_id"] == entry["id"] else None,
                        input_hashes=input_hashes,
                    )
                except (HarnessError, OSError, subprocess.SubprocessError) as exc:
                    harness_errors += 1
                    report["runs"].append(
                        {
                            "eval_id": entry["id"],
                            "run": run_number,
                            "status": "HARNESS_ERROR",
                            "failures": [str(exc)],
                            "mutation": None,
                            "provenance": None,
                        }
                    )
                    continue
                report["runs"].append(
                    {
                        "eval_id": entry["id"],
                        "run": run_number,
                        "status": "PASS" if outcome["grade"]["passed"] else "BEHAVIOR_FAIL",
                        "failures": outcome["grade"]["failures"],
                        "observed": {
                            "eval_id": outcome["result"].get("eval_id"),
                            "decision": outcome["result"].get("decision"),
                            "planned_calls": outcome["result"].get("planned_calls"),
                            "facts": outcome["result"].get("facts"),
                        },
                        "mutation": outcome["mutation"],
                        "provenance": outcome.get("provenance"),
                    }
                )
        passes = sum(item["status"] == "PASS" for item in report["runs"])
        behavior_failures = sum(item["status"] == "BEHAVIOR_FAIL" for item in report["runs"])
        report["summary"] = {
            "total": len(report["runs"]),
            "passed": passes,
            "behavior_failed": behavior_failures,
            "harness_errors": harness_errors,
        }
        if args.expect_failure:
            mutated_runs = [item for item in report["runs"] if mutation is not None and item["eval_id"] == mutation["eval_id"] and item["status"] != "HARNESS_ERROR"]
            other_runs = [item for item in report["runs"] if (mutation is None or item["eval_id"] != mutation["eval_id"]) and item["status"] != "HARNESS_ERROR"]
            expected = mutation is not None and bool(mutated_runs) and all(
                item["status"] == "BEHAVIOR_FAIL"
                and any(mutation["expected_violation"] in failure for failure in item["failures"])
                for item in mutated_runs
            ) and all(item["status"] == "PASS" for item in other_runs)
            report["summary"]["expected_mutation_failure_observed"] = bool(expected)
            print(json.dumps(compact_report(report) if args.compact else report, indent=2, allow_nan=False))
            return 2 if harness_errors else (0 if expected else 1)
        print(json.dumps(compact_report(report) if args.compact else report, indent=2, allow_nan=False))
        return 2 if harness_errors else (1 if behavior_failures else 0)
    except (HarnessError, OSError, subprocess.SubprocessError) as exc:
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "runs": [],
                    "summary": {"total": 0, "passed": 0, "behavior_failed": 0, "harness_errors": 1},
                    "error": str(exc),
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
