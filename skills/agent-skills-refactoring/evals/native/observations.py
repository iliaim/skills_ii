"""Observe delivery in native JSONL. Assistant narration is never delivery evidence."""

import json

from sections import match_sections


def tool_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(block.get("text", "") for block in content
                         if isinstance(block, dict) and block.get("type") == "text")
    return ""


def observe(host, stdout, markers, *, sections=None, workspace=None):
    """Return per-file marker evidence, ordered tool observations, and the final answer."""
    attempts = {}
    tool_calls = []
    delivered_text = []
    section_responses = []
    inventory = None
    skill_sources = []
    observed_model = None
    session_id = None
    complete = False
    answer = ""
    errors = []
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            errors.append("non-JSON event")
            continue
        if not isinstance(event, dict):
            errors.append("non-object event")
            continue
        kind = event.get("type")
        item = event.get("item", {})
        if host == "claude":
            subtype = event.get("subtype")
            if kind == "system" and subtype == "init":
                inventory = event.get("skills", [])
                observed_model = event.get("model")
                session_id = event.get("session_id")
                if event.get("mcp_servers") or set(event.get("tools", [])) - {
                    "Read", "Glob", "Skill", "EndConversation"
                }:
                    errors.append("unexpected tool surface")
            message = event.get("message")
            blocks = message.get("content", []) if isinstance(message, dict) else []
            if kind == "assistant" and isinstance(blocks, list):
                for block in blocks:
                    if block.get("type") == "tool_use":
                        call = {"tool": block["name"], "input": block.get("input", {}), "delivered": None}
                        attempts[block["id"]] = call
                        tool_calls.append(call)
            if kind == "user" and isinstance(blocks, list) and not event.get("isReplay"):
                for block in blocks:
                    if block.get("type") == "tool_result":
                        call = attempts.get(block.get("tool_use_id"))
                        accepted = not block.get("is_error", False)
                        if call is not None:
                            call["delivered"] = accepted
                        if accepted:
                            payload = tool_text(block.get("content", ""))
                            delivered_text.append(payload)
                            if sections and call is not None and call["tool"] == "Read":
                                path = call["input"].get("file_path")
                                if path:
                                    section_responses.append((path, payload))
                    elif block.get("type") == "text" and block.get("text", "").startswith("Base directory for this skill:"):
                        skill_sources.append(block["text"].splitlines()[0].removeprefix("Base directory for this skill: "))
                        delivered_text.append(block["text"])
            if kind == "result":
                complete = subtype == "success" and not event.get("is_error")
                answer = event.get("result", "")
            continue
        if kind == "thread.started":
            session_id = event.get("thread_id")
        elif kind in {"item.started", "item.completed"} and item.get("type") in {"command_execution", "file_change"}:
            command = item["type"] == "command_execution"
            data = item.get("command", "") if command else item.get("changes", [])
            call = attempts.get(item.get("id"))
            if call is None:
                call = {"tool": "shell" if command else "file_change", "input": data, "delivered": None}
                tool_calls.append(call)
                if item.get("id") is not None:
                    attempts[item["id"]] = call
            if kind == "item.completed":
                call["input"] = data
                call["delivered"] = item.get("exit_code") == 0 if command else item.get("status") == "completed"
                # Failing commands can still return excerpts already read.
                if command and item.get("aggregated_output"):
                    payload = item["aggregated_output"]
                    delivered_text.append(payload)
                    if sections:
                        section_responses.append((None, payload))
        elif kind == "item.completed" and item.get("type") in {"dynamic_tool_call", "mcp_tool_call", "custom_tool_call"}:
            errors.append("unexpected tool event")
        elif kind == "item.completed" and item.get("type") == "agent_message":
            answer = item.get("text", "")
        elif kind == "turn.completed":
            complete = True
    visible = [name for name, fingerprints in markers.items()
               if fingerprints and any(all(fragment in payload for fragment in fingerprints) for payload in delivered_text)]
    return {
        "observed_model": observed_model,
        "native_session_id": session_id,
        "inventory": inventory,
        "skill_sources": skill_sources,
        "complete": complete,
        "answer": answer,
        "tools": tool_calls,
        "delivered": visible,
        "delivered_sections": match_sections(sections or {}, section_responses, workspace),
        "read_sections": match_sections(
            sections or {}, [(path, text) for path, text in section_responses if path is not None], workspace,
        ),
        "errors": errors,
    }
