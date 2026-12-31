from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspect_jsonl.py"
spec = importlib.util.spec_from_file_location("inspect_jsonl", SCRIPT)
inspector = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules[spec.name] = inspector
spec.loader.exec_module(inspector)


def run(path: Path, **kwargs):
    return inspector.inspect(path, **kwargs)


def test_output_contains_only_allowlisted_metadata(tmp_path):
    source = tmp_path / "private-session.jsonl"
    source.write_text(json.dumps({
        "type": "SECRET_AS_TYPE",
        "method": "token_value_method",
        "message": {"role": "PERSONALITY_SECRET_ROLE", "content": [{"type": "secret block label", "text": "TRANSCRIPT SECRET"}]},
        "private-id": "PRIVATE_ID_VALUE",
    }) + "\n")
    result = run(source)
    encoded = json.dumps(result)
    for secret in ("SECRET_AS_TYPE", "token_value_method", "PERSONALITY_SECRET_ROLE", "secret block label", "TRANSCRIPT SECRET", "PRIVATE_ID_VALUE", str(source)):
        assert secret not in encoded
    assert result["backend"] == "unknown"
    assert result["categories"]["outer_types"] == {"other": 1}


def test_blanks_count_against_physical_line_cap_and_bytes(tmp_path):
    source = tmp_path / "sample.jsonl"
    source.write_bytes(b"\n  \n{\"type\":\"message\"}\n")
    result = run(source, max_records=2)
    scan = result["scan"]
    assert scan["physical_lines"] == 2
    assert scan["bytes"] == 4
    assert scan["blank_lines"] == 2
    assert scan["stopped_reason"] == "max_records"
    assert scan["complete"] is False


def test_record_cap_at_stable_eof_is_complete(tmp_path):
    source = tmp_path / "one-record.jsonl"
    source.write_text("{}\n")
    scan = run(source, max_records=1)["scan"]
    assert scan["physical_lines"] == 1
    assert scan["stopped_reason"] == "eof"
    assert scan["complete"]
    assert scan["stable"]


def test_codex_and_claude_vocabulary_is_counted_without_absent_fields(tmp_path):
    codex = tmp_path / "codex.jsonl"
    codex.write_text(json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n")
    codex.write_text(codex.read_text() + json.dumps({"type": "response_item", "payload": {"type": "user_message", "content": [{"type": "input_text"}]}}) + "\n")
    codex.write_text(codex.read_text() + json.dumps({"type": "session_meta"}) + "\n")
    codex.write_text(codex.read_text() + json.dumps({"message": {"content": [{"text": "content without a type"}]}}) + "\n")
    codex_categories = run(codex, backend="codex")["categories"]
    assert codex_categories["outer_types"] == {"event_msg": 1, "response_item": 1, "session_meta": 1}
    assert codex_categories["payload_types"] == {"task_started": 1, "user_message": 1}
    assert codex_categories["block_types"] == {"input_text": 1}
    assert "roles" not in codex_categories

    claude = tmp_path / "claude.jsonl"
    claude.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text"}]}}) + "\n")
    claude_categories = run(claude, backend="claude")["categories"]
    assert claude_categories["outer_types"] == {"assistant": 1}
    assert claude_categories["roles"] == {"assistant": 1}
    assert claude_categories["block_types"] == {"text": 1}


def test_huge_line_drain_stops_at_total_budget(tmp_path):
    source = tmp_path / "huge.jsonl"
    source.write_bytes(b"x" * 100_000 + b"\n{}\n")
    result = run(source, max_line_bytes=64, max_total_bytes=1024)
    scan = result["scan"]
    assert scan["bytes"] == 1024
    assert scan["oversized_count"] == 1
    assert scan["oversized_positions"] == [{"line": 1, "byte": 1}]
    assert scan["stopped_reason"] == "max_total_bytes"
    assert not scan["complete"]


@pytest.mark.parametrize("budget,line_limit", [(1, 64), (1024, 64), (9000, 10000)])
def test_byte_budget_caps_underlying_io_not_just_reported_bytes(tmp_path, monkeypatch, budget, line_limit):
    source = tmp_path / "large.jsonl"
    source.write_bytes(b"x" * 100_000 + b"\n{}\n")
    real_open = inspector._open_regular
    positions = []

    class ObservedReader:
        def __init__(self, handle):
            self.handle = handle

        def readline(self, limit):
            result = self.handle.readline(limit)
            positions.append(os.lseek(self.handle.fileno(), 0, os.SEEK_CUR))
            return result

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

    def observed_open(*args, **kwargs):
        handle, *metadata = real_open(*args, **kwargs)
        return ObservedReader(handle), *metadata

    monkeypatch.setattr(inspector, "_open_regular", observed_open)
    scan = run(source, max_total_bytes=budget, max_line_bytes=line_limit)["scan"]
    assert scan["bytes"] <= budget
    assert positions and max(positions) <= budget
    assert not scan["complete"]


@pytest.mark.parametrize("failure", ["readline", "fstat", "stability"])
def test_inspection_error_closes_file_and_parent_descriptors(tmp_path, monkeypatch, failure):
    source = tmp_path / "error.jsonl"
    source.write_text("{}\n")
    real_open = inspector._open_regular
    real_fstat = inspector.os.fstat
    descriptors = []

    class FailingReader:
        def __init__(self, handle):
            self.handle = handle

        def readline(self, limit):
            if failure == "readline":
                raise OSError("synthetic read failure")
            return self.handle.readline(limit)

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

    def failing_open(*args, **kwargs):
        handle, before, absolute, parent_fd, basename = real_open(*args, **kwargs)
        descriptors.extend([handle.fileno(), parent_fd])
        return FailingReader(handle), before, absolute, parent_fd, basename

    def failing_fstat(fd):
        if failure == "fstat" and descriptors and fd == descriptors[0]:
            raise OSError("synthetic stat failure")
        return real_fstat(fd)

    def failing_stability(*args):
        raise OSError("synthetic stability failure")

    monkeypatch.setattr(inspector, "_open_regular", failing_open)
    monkeypatch.setattr(inspector.os, "fstat", failing_fstat)
    if failure == "stability":
        monkeypatch.setattr(inspector, "_stable", failing_stability)
    with pytest.raises(OSError):
        run(source)
    assert len(descriptors) == 2
    for fd in descriptors:
        try:
            with pytest.raises(OSError):
                real_fstat(fd)
        finally:
            # Keep the deliberately failing old-code run from leaking test fds.
            try:
                os.close(fd)
            except OSError:
                pass


def test_exact_byte_cap_at_eof_is_complete(tmp_path):
    source = tmp_path / "exact.jsonl"
    source.write_bytes(b'{"type":"message"}\n')
    result = run(source, max_total_bytes=source.stat().st_size)
    assert result["scan"]["bytes"] == source.stat().st_size
    assert result["scan"]["complete"]
    assert result["scan"]["stable"]
    assert result["scan"]["stopped_reason"] == "eof"


@pytest.mark.parametrize("data", [b"{bad}\n", b"\xff\n", b"[]\n", b"[" * 5000 + b"]\n"])
def test_malformed_utf8_nonobject_and_deep_json_are_parse_gaps(tmp_path, data):
    source = tmp_path / "bad.jsonl"
    source.write_bytes(data)
    result = run(source)
    scan = result["scan"]
    assert scan["malformed_count"] == 1
    assert scan["malformed_positions"] == [{"line": 1, "byte": 1}]
    assert not scan["complete"]
    assert scan["stopped_reason"] == "parse_gaps"
    assert scan["parsed_records"] == 0


def test_stable_malformed_final_line_is_not_called_truncated(tmp_path):
    source = tmp_path / "tail.jsonl"
    source.write_bytes(b"{}\n{bad")
    scan = run(source)["scan"]
    assert scan["malformed_count"] == 1
    assert scan["malformed_positions"] == [{"line": 2, "byte": 4}]
    assert not scan["complete"]
    assert scan["stopped_reason"] == "parse_gaps"


def test_positions_are_capped(tmp_path):
    source = tmp_path / "many.jsonl"
    source.write_bytes(b"{bad}\n" * 25)
    positions = run(source)["scan"]["malformed_positions"]
    assert len(positions) == 20


@pytest.mark.parametrize("target", ["file", "parent"])
def test_symlink_components_are_rejected(tmp_path, target):
    realdir = tmp_path / "real"
    realdir.mkdir()
    source = realdir / "data.jsonl"
    source.write_text("{}\n")
    if target == "file":
        selected = tmp_path / "link.jsonl"
        selected.symlink_to(source)
    else:
        selected_dir = tmp_path / "linked"
        selected_dir.symlink_to(realdir, target_is_directory=True)
        selected = selected_dir / "data.jsonl"
    with pytest.raises(inspector.UnsafeInput):
        run(selected)


@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_non_regular_files_are_rejected_without_blocking(tmp_path, kind):
    path = tmp_path / "nonregular"
    if kind == "directory":
        path.mkdir()
    else:
        os.mkfifo(path)
    with pytest.raises(inspector.UnsafeInput):
        run(path)


def test_parent_traversal_cannot_hide_a_symlink_and_select_another_file(tmp_path):
    selected_dir = tmp_path / "selected"
    other_dir = tmp_path / "other" / "nested"
    selected_dir.mkdir()
    other_dir.mkdir(parents=True)
    (selected_dir / "target.jsonl").write_text('{"type":"assistant"}\n')
    (other_dir.parent / "target.jsonl").write_text('{"type":"user"}\n')
    (selected_dir / "link").symlink_to(other_dir, target_is_directory=True)
    supplied = selected_dir / "link" / ".." / "target.jsonl"
    # The chosen source and a lexical normalization have different content.
    assert supplied.read_text() != (selected_dir / "target.jsonl").read_text()
    with pytest.raises(inspector.UnsafeInput):
        run(supplied)


@pytest.mark.parametrize("mutation", ["append", "replace"])
def test_path_change_during_scan_marks_snapshot_unstable(tmp_path, monkeypatch, mutation):
    source = tmp_path / "data.jsonl"
    source.write_text("{}\n")
    real_stat = inspector.os.stat
    checked = 0

    def mocked_stat(path, *args, **kwargs):
        nonlocal checked
        result = real_stat(path, *args, **kwargs)
        if os.fspath(path) == os.fspath(source) and kwargs.get("follow_symlinks") is False:
            checked += 1
        if os.fspath(path) == os.fspath(source) and kwargs.get("follow_symlinks") is False and checked == 1:
            if mutation == "append":
                source.write_text("{}\n{}\n")
            else:
                replacement = tmp_path / "replacement"
                replacement.write_text("{}\n")
                replacement.replace(source)
            result = real_stat(path, *args, **kwargs)
        return result

    monkeypatch.setattr(inspector.os, "stat", mocked_stat)
    scan = run(source)["scan"]
    assert not scan["stable"]
    assert not scan["complete"]


def test_cli_invalid_path_does_not_disclose_path_or_os_error(tmp_path):
    missing = tmp_path / "SECRET_PATH_COMPONENT"
    proc = subprocess.run([sys.executable, str(SCRIPT), str(missing)], capture_output=True, text=True, check=False)
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert json.loads(proc.stderr) == {"error": "invalid or unsafe input"}
    assert str(missing) not in proc.stderr


def test_invalid_limits_are_rejected_by_cli_without_source_echo(tmp_path):
    source = tmp_path / "private.jsonl"
    source.write_text("{}\n")
    proc = subprocess.run([sys.executable, str(SCRIPT), str(source), "--max-records", "0"], capture_output=True, text=True, check=False)
    assert proc.returncode == 2
    assert str(source) not in proc.stderr


def test_inspection_does_not_mutate_source(tmp_path):
    source = tmp_path / "read-only.jsonl"
    content = b'{"type":"message"}\n'
    source.write_bytes(content)
    before = source.stat()
    run(source)
    after = source.stat()
    assert source.read_bytes() == content
    assert (before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (after.st_size, after.st_mtime_ns, after.st_ctime_ns)


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def test_agy_mid_turn_when_planner_response_has_tool_calls(tmp_path: Path):
    log = _write_jsonl(
        tmp_path / "agy-mid.jsonl",
        [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-11-23T20:00:00Z"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-11-23T20:00:05Z", "tool_calls": [{"name": "run_command"}]},
            {"step_index": 2, "source": "SYSTEM", "type": "GENERIC", "status": "DONE", "created_at": "2026-11-23T20:00:10Z"},
        ],
    )
    report = run(log, backend="agy")
    assert report["backend"] == "agy"
    assert report["turn_state"] == "mid-turn"
    assert report["categories"]["outer_types"]["PLANNER_RESPONSE"] == 1
    assert report["categories"]["outer_types"]["USER_INPUT"] == 1
    assert report["categories"]["outer_types"]["GENERIC"] == 1


def test_agy_ended_only_when_complete_and_no_tool_calls(tmp_path: Path):
    ended_log = _write_jsonl(
        tmp_path / "agy-ended.jsonl",
        [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-11-23T20:00:00Z"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": "2026-11-23T20:00:05Z", "tool_calls": []},
        ],
    )
    report = run(ended_log, backend="agy")
    assert report["turn_state"] == "ended"

    r_auto = run(ended_log)
    assert r_auto["backend"] == "agy"
    assert r_auto["turn_state"] == "ended"

    err_type_log = _write_jsonl(
        tmp_path / "agy-err-type.jsonl",
        [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"},
            {"step_index": 1, "source": "SYSTEM", "type": "ERROR_MESSAGE", "status": "DONE"},
        ],
    )
    assert run(err_type_log, backend="agy")["turn_state"] == "ended"
    assert run(err_type_log, backend="agy")["categories"]["outer_types"]["ERROR_MESSAGE"] == 1

    err_status_log = _write_jsonl(
        tmp_path / "agy-err-status.jsonl",
        [
            {"step_index": 0, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "ERROR", "tool_calls": [{"name": "run_command"}]},
        ],
    )
    assert run(err_status_log, backend="agy")["turn_state"] == "ended"

    user_last_log = _write_jsonl(
        tmp_path / "agy-user-last.jsonl",
        [
            {"step_index": 0, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE"},
            {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"},
        ],
    )
    assert run(user_last_log, backend="agy")["turn_state"] == "user-last"

    sys_msg_log = _write_jsonl(
        tmp_path / "agy-sys-msg.jsonl",
        [
            {"step_index": 0, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE"},
            {"step_index": 1, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE"},
        ],
    )
    assert run(sys_msg_log, backend="agy")["turn_state"] == "user-last"

    running_log = _write_jsonl(
        tmp_path / "agy-running.jsonl",
        [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "RUNNING"},
        ],
    )
    assert run(running_log, backend="agy")["turn_state"] == "mid-turn"

    cli_proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(ended_log), "--backend", "agy"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli_proc.returncode == 0
    cli_report = json.loads(cli_proc.stdout)
    assert cli_report["backend"] == "agy"
    assert cli_report["turn_state"] == "ended"

    non_agy_log = _write_jsonl(
        tmp_path / "non-agy.jsonl",
        [{"type": "PLANNER_RESPONSE", "status": "DONE"}],
    )
    non_agy_report = run(non_agy_log)
    assert non_agy_report["backend"] == "unknown"
    assert "turn_state" not in non_agy_report


def test_agy_truncated_scan_reports_unknown_turn_state(tmp_path: Path, monkeypatch):
    log = _write_jsonl(
        tmp_path / "agy-trunc.jsonl",
        [
            {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE"},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE"},
            {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "RUNNING"},
        ],
    )
    report = run(log, backend="agy", max_records=2)
    assert report["scan"]["complete"] is False
    assert report["turn_state"] == "unknown"

    monkeypatch.setattr(inspector, "_stable", lambda *args: False)
    ended_log = _write_jsonl(
        tmp_path / "agy-unstable.jsonl",
        [{"step_index": 0, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE"}],
    )
    unstable_report = run(ended_log, backend="agy")
    assert unstable_report["scan"]["stable"] is False
    assert unstable_report["turn_state"] == "unknown"


def test_tail_bytes_window_and_agy_turn_state_classification(tmp_path: Path):
    log = tmp_path / "large-agy.jsonl"
    # Build > 50 KB of early records + final ended record at tail
    early_line = json.dumps({"step_index": 0, "type": "PLANNER_RESPONSE", "status": "RUNNING", "pad": "a" * 500}) + "\n"
    tail_rows = [
        {"step_index": 98, "type": "USER_INPUT", "status": "DONE"},
        {"step_index": 99, "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": []},
    ]
    log.write_text((early_line * 120) + "".join(json.dumps(r) + "\n" for r in tail_rows), encoding="utf-8")
    file_size = log.stat().st_size

    report = run(log, backend="agy", tail_bytes=2048)
    scan = report["scan"]
    assert scan["window"] == "tail"
    assert scan["file_size_bytes"] == file_size
    assert scan["start_byte_offset"] == file_size - 2048
    assert scan["line_range"] is None
    assert scan["window_line_range"] == [1, scan["physical_lines"]]
    assert scan["complete"] is False
    assert scan["tail_complete"] is True
    assert scan["stable"] is True
    assert report["turn_state"] == "ended"
    assert report["turn_state_window"] == "tail"

    # Full-file tail (start_byte_offset == 0) keeps file-absolute line_range and omits window_line_range
    small_tail = run(log, backend="agy", tail_bytes=file_size + 1024)
    assert small_tail["scan"]["start_byte_offset"] == 0
    assert small_tail["scan"]["line_range"] == [1, small_tail["scan"]["physical_lines"]]
    assert "window_line_range" not in small_tail["scan"]

    # Auto-tail activates when file_size > max_total_bytes and max_total_bytes >= DEFAULT_TAIL_BYTES
    big_log = tmp_path / "auto-tail.jsonl"
    big_pad = json.dumps({"step_index": 0, "type": "GENERIC", "status": "DONE", "pad": "b" * 4000}) + "\n"
    # ~4.2 MB file (> 4_000_000)
    big_log.write_text((big_pad * 1050) + json.dumps({"step_index": 1050, "type": "PLANNER_RESPONSE", "status": "RUNNING"}) + "\n", encoding="utf-8")
    assert big_log.stat().st_size > inspector.DEFAULT_TAIL_BYTES

    auto_report = run(big_log, backend="agy", max_total_bytes=inspector.DEFAULT_TAIL_BYTES)
    assert auto_report["scan"]["window"] == "tail"
    assert auto_report["scan"]["start_byte_offset"] > 0
    assert auto_report["scan"]["complete"] is False
    assert auto_report["scan"]["tail_complete"] is True
    assert auto_report["turn_state"] == "mid-turn"
    assert auto_report["turn_state_window"] == "tail"

    # --tail-bytes 0 explicitly disables auto-tail
    head_only = run(big_log, backend="agy", max_total_bytes=inspector.DEFAULT_TAIL_BYTES, tail_bytes=0)
    assert head_only["scan"]["window"] == "full"
    assert head_only["scan"]["start_byte_offset"] == 0
    assert head_only["scan"]["complete"] is False
    assert head_only["turn_state"] == "unknown"

    # Single giant line exceeding tail_bytes cannot yield a complete tail or turn_state
    giant_line = tmp_path / "giant-one-line.jsonl"
    giant_line.write_bytes(b'{"step_index":0,"type":"PLANNER_RESPONSE","status":"DONE","pad":"' + b"x" * 10_000 + b'"}')
    giant_report = run(giant_line, backend="agy", tail_bytes=2048)
    assert giant_report["scan"]["window"] == "tail"
    assert giant_report["scan"]["tail_complete"] is False
    assert giant_report["turn_state"] == "unknown"


def test_tail_mode_enforces_budgeted_file_underlying_io_cap(tmp_path: Path, monkeypatch):
    source = tmp_path / "tail-budget.jsonl"
    source.write_bytes((b'{"type":"message","pad":"' + b"x" * 200 + b'"}\n') * 300)
    file_size = source.stat().st_size
    tail_budget = 2048
    expected_start = file_size - tail_budget
    real_open = inspector._open_regular
    offsets: list[int] = []

    class ObservedTailReader:
        def __init__(self, handle):
            self.handle = handle

        def readline(self, limit):
            result = self.handle.readline(limit)
            offsets.append(os.lseek(self.handle.fileno(), 0, os.SEEK_CUR))
            return result

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

    def observed_open(*args, **kwargs):
        handle, before_fd, absolute, parent_fd, basename = real_open(*args, **kwargs)
        return ObservedTailReader(handle), before_fd, absolute, parent_fd, basename

    monkeypatch.setattr(inspector, "_open_regular", observed_open)
    report = run(source, tail_bytes=tail_budget)
    assert report["scan"]["window"] == "tail"
    assert report["scan"]["start_byte_offset"] == expected_start
    assert offsets
    assert min(offsets) >= expected_start
    assert max(offsets) - expected_start <= tail_budget


def test_slice_lines_redaction_byte_cap_and_mutual_exclusion(tmp_path: Path, monkeypatch):
    source = tmp_path / "slice-secret.jsonl"
    fake_gh = "ghp_" + ("a" * 24)
    fake_sk = "sk-proj-" + ("b" * 24)
    rows = [
        {"line": 1, "text": "hello line one"},
        {"line": 2, "text": f"leak {fake_gh} and {fake_sk}", "api_key": "raw-api-secret"},
        {"line": 3, "text": "bearer Bearer supersecrettoken12345"},
        {"line": 4, "text": "long " + ("z" * 400)},
    ]
    _write_jsonl(source, rows)

    # CLI slice extraction with sibling redact.py
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(source), "--slice-lines", "2:3", "--max-output-bytes", "32768"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["provenance"]["window"] == "full"
    assert payload["provenance"]["line_range"] == [2, 3]
    assert payload["provenance"]["stable"] is True
    assert payload["provenance"]["truncated"] is False
    assert payload["untrusted_content_warning"] == inspector.UNTRUSTED_CONTENT_WARNING
    assert len(payload["lines"]) == 2
    assert payload["lines"][0]["line"] == 2
    assert payload["lines"][1]["line"] == 3
    encoded = json.dumps(payload)
    assert fake_gh not in encoded
    assert fake_sk not in encoded
    assert "raw-api-secret" not in encoded
    assert "supersecrettoken12345" not in encoded
    assert str(source) not in encoded

    # Fallback standalone scrubber (when sibling redact.py is unavailable)
    monkeypatch.setattr(inspector, "_load_sibling_scrubber", lambda: None)
    fallback_res = inspector.inspect_slice(source, 2, 3)
    fallback_encoded = json.dumps(fallback_res)
    assert fake_gh not in fallback_encoded
    assert fake_sk not in fallback_encoded
    assert "raw-api-secret" not in fallback_encoded
    assert "supersecrettoken12345" not in fallback_encoded

    # Byte cap truncates strictly at max_output_bytes
    capped = inspector.inspect_slice(source, 1, 4, max_output_bytes=80)
    assert capped["provenance"]["truncated"] is True
    total_text_bytes = sum(len(item["text"].encode("utf-8")) for item in capped["lines"])
    assert total_text_bytes <= 80

    # Mutual exclusion: --slice-lines + --tail-bytes > 0 exits 2 without leaking path
    conflict = subprocess.run(
        [sys.executable, str(SCRIPT), str(source), "--slice-lines", "1:2", "--tail-bytes", "1024"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert conflict.returncode == 2
    assert json.loads(conflict.stderr) == {"error": "invalid or unsafe input"}
    assert str(source) not in conflict.stderr

    # --slice-lines + --tail-bytes 0 is allowed
    ok_zero = subprocess.run(
        [sys.executable, str(SCRIPT), str(source), "--slice-lines", "1:1", "--tail-bytes", "0"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_zero.returncode == 0

    # Malformed ranges & over-cap --max-output-bytes fail closed with exit 2
    for bad_args in (
        ["--slice-lines", "0:2"],
        ["--slice-lines", "3:1"],
        ["--slice-lines", "abc"],
        ["--slice-lines", "1:2", "--max-output-bytes", "131073"],
    ):
        bad = subprocess.run(
            [sys.executable, str(SCRIPT), str(source), *bad_args],
            capture_output=True,
            text=True,
            check=False,
        )
        assert bad.returncode == 2, f"Expected exit 2 for {bad_args}"
        assert json.loads(bad.stderr) == {"error": "invalid or unsafe input"}
        assert str(source) not in bad.stderr


def test_slice_fallback_redos_escaped_json_truncation_and_caps(tmp_path: Path, monkeypatch):
    import time

    # 1. ReDoS time bound on 100 KB unclosed JSON quote in standalone fallback.
    t0 = time.monotonic()
    big = '"token": "' + ("x" * 100_000)
    assert inspector._fallback_scrub_secrets(big) == big
    assert time.monotonic() - t0 < 0.5

    # 2. JSON-escaped secret, Basic auth, and truncated unclosed line redaction.
    escaped = r'{\"api_key\": \"esc-val-999\", \"note\": \"ok\"}'
    scrubbed_esc = inspector._fallback_scrub_secrets(escaped)
    assert "esc-val-999" not in scrubbed_esc and "ok" in scrubbed_esc
    assert "dXNlcjpwYXNz" not in inspector._fallback_scrub_secrets("Authorization: Basic dXNlcjpwYXNz")
    assert "Basic [REDACTED]" in inspector._fallback_scrub_secrets("Basic dXNlcjpwYXNz")
    assert "prefix-secret" not in inspector._fallback_scrub_secrets('"api_key": "prefix-secret', redact_unclosed=True)

    # 3. Silent mid-line truncation via max_total_bytes sets provenance.truncated = True.
    source = tmp_path / "midline.jsonl"
    source.write_text('{"a": 1}\n{"msg": "' + ("m" * 200) + '"}\n{"tail": 3}\n', encoding="utf-8")
    cut = inspector.inspect_slice(source, 1, 2, max_total_bytes=40)
    assert cut["provenance"]["truncated"] is True

    # 4. JSON framing overhead is counted against max_output_bytes on empty lines.
    empties = tmp_path / "empties.jsonl"
    empties.write_text("\n" * 500, encoding="utf-8")
    capped = inspector.inspect_slice(empties, 1, 500, max_output_bytes=120)
    assert capped["provenance"]["truncated"] is True
    assert len(capped["lines"]) <= 5

    # 5. Upper scan limits fail closed.
    with pytest.raises(ValueError, match="maximum allowed caps"):
        inspector.inspect(source, max_records=inspector.MAX_ALLOWED_RECORDS + 1)
    with pytest.raises(ValueError, match="maximum allowed caps"):
        inspector.inspect_slice(source, 1, 2, max_total_bytes=inspector.MAX_ALLOWED_TOTAL_BYTES + 1)

    # 6. inspect_slice rejects symlink and '..' traversal.
    sym = tmp_path / "sym.jsonl"
    sym.symlink_to(source)
    with pytest.raises(inspector.UnsafeInput):
        inspector.inspect_slice(sym, 1, 1)
    with pytest.raises(inspector.UnsafeInput):
        inspector.inspect_slice(tmp_path / "sub" / ".." / "midline.jsonl", 1, 1)


def test_iter5_double_escaped_pem_long_unclosed_and_non_ascii_budget(tmp_path: Path):
    pem_double = (
        "-----BEGIN " + "PRIVATE KEY-----\\\\n"
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj\\\\n"
        "-----END " + "PRIVATE KEY-----"
    )
    scrubbed_pem = inspector._fallback_scrub_secrets(pem_double)
    assert "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj" not in scrubbed_pem
    assert scrubbed_pem == "[REDACTED_PRIVATE_KEY]"

    long_unclosed = '"api_key": "' + ("s" * 20_000)
    scrubbed_long = inspector._fallback_scrub_secrets(long_unclosed, redact_unclosed=True)
    assert scrubbed_long == '"api_key": "[REDACTED]'

    non_ascii = tmp_path / "unicode.jsonl"
    non_ascii.write_text('{"text": "' + ("é" * 80) + '"}\n' + '{"text": "' + ("é" * 80) + '"}\n', encoding="utf-8")
    max_out = 100
    sliced = inspector.inspect_slice(non_ascii, 1, 2, max_output_bytes=max_out)
    assert len(sliced["lines"]) == 1
    assert sliced["provenance"]["truncated"] is True
    emitted_bytes = len(json.dumps(sliced["lines"], sort_keys=True).encode("utf-8")) - 2
    assert emitted_bytes <= max_out

    # Multi-line non-ASCII slice respects 2-byte ", " separator.
    small_uni = tmp_path / "uni_multi.jsonl"
    small_uni.write_text("é\né\né\né\n", encoding="utf-8")
    multi_max = 120
    multi = inspector.inspect_slice(small_uni, 1, 4, max_output_bytes=multi_max)
    assert len(multi["lines"]) >= 2
    assert len(json.dumps(multi["lines"], sort_keys=True).encode("utf-8")) - 2 <= multi_max

    # Large non-ASCII line truncates via binary search in well under 0.2s.
    import time
    big_uni = tmp_path / "big_uni.jsonl"
    big_uni.write_text('{"text": "' + ("é" * 20_000) + '"}\n', encoding="utf-8")
    t0 = time.monotonic()
    big_sliced = inspector.inspect_slice(big_uni, 1, 1, max_output_bytes=4096)
    assert time.monotonic() - t0 < 0.2
    assert len(big_sliced["lines"]) == 1
    assert big_sliced["provenance"]["truncated"] is True
    assert len(json.dumps(big_sliced["lines"], sort_keys=True).encode("utf-8")) - 2 <= 4096


def test_v104_inspect_slice_utf8_secret_truncation_and_rotation(tmp_path: Path) -> None:
    secret_tok = "sk-" + ("Z" * 32)
    f = tmp_path / "mix.jsonl"
    f.write_text('{"msg": "' + ("é" * 20) + " " + secret_tok + '"}\n', encoding="utf-8")
    res = inspector.inspect_slice(f, 1, 1, max_output_bytes=80)
    assert len(res["lines"]) == 1 and res["provenance"]["truncated"] is True
    assert len(json.dumps(res["lines"], sort_keys=True).encode("utf-8")) - 2 <= 80

    # Non-vacuous secret redaction check: budget fits redacted token before truncation.
    f_vis = tmp_path / "vis.jsonl"
    f_vis.write_text('{"msg": "éé ' + secret_tok + '"}\n', encoding="utf-8")
    res_vis = inspector.inspect_slice(f_vis, 1, 1, max_output_bytes=160)
    vis_dump = json.dumps(res_vis["lines"])
    assert secret_tok not in vis_dump and "[REDACTED_API_KEY]" in vis_dump

    # Unclosed v1.0.4 sensitive key (privateKey) redacted even when sibling redact.py is loaded.
    unclosed_scrub = inspector._scrub_text('{"privateKey": "supersecret_tail_999', redact_unclosed=True)
    assert "supersecret_tail_999" not in unclosed_scrub and unclosed_scrub.endswith("[REDACTED]")

    # Compact no-underscore query-param names synced into _fallback_scrub_secrets.
    compact_fb = inspector._fallback_scrub_secrets("https://ex.test/?accesstoken=ZZ11&clientsecret=YY22&privatekey=XX33&private_key=WW44&idtoken=VV55")
    for tok in ("ZZ11", "YY22", "XX33", "WW44", "VV55"):
        assert tok not in compact_fb

    # Sequential replacement between calls produces consistent line_range and stable provenance.
    rotated = tmp_path / "rot.jsonl"
    rotated.write_text('{"a": 1}\n{"a": 2}\n', encoding="utf-8")
    res1 = inspector.inspect_slice(rotated, 1, 2)
    assert res1["provenance"]["line_range"] == [1, 2]
    assert res1["provenance"]["stable"] is True
    rotated.write_text('{"a": 99}\n', encoding="utf-8")
    res2 = inspector.inspect_slice(rotated, 1, 2)
    assert res2["provenance"]["line_range"] == [1, 1]
    assert res2["provenance"]["stable"] is True
    assert len(res2["lines"]) == 1 and res2["lines"][0]["text"] == '{"a": 99}'
