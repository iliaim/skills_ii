from __future__ import annotations

import concurrent.futures
import importlib.util
import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


def _load_journal():
    path = SCRIPTS_DIR / "chief_journal.py"
    spec = importlib.util.spec_from_file_location("chief_of_staff_journal_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_default_path_permissions_and_secret_scrubbing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journal = _load_journal()

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg_state"))
    assert journal.default_journal_path() == tmp_path / "xdg_state" / "skills-ii" / "chief-journal.jsonl"
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    assert journal.default_journal_path() == Path.home() / ".local" / "state" / "skills-ii" / "chief-journal.jsonl"

    jpath = tmp_path / "private_state" / "chief-journal.jsonl"
    fake_gh = "ghp_" + ("x" * 24)
    fake_sk = "sk-ant-api03-" + ("y" * 24)
    res = journal.append_event(
        "decision",
        {
            "repo": "example/repo",
            "issue": 42,
            "choice": f"Use token {fake_gh} and {fake_sk}",
            "api_key": "raw-secret-value",
            "source": "human_turn",
        },
        journal_path=jpath,
        ts="2026-12-13T10:00:00Z",
    )
    assert res["status"] == "ok"
    assert res["compacted"] is False

    assert stat.S_IMODE(jpath.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(jpath.stat().st_mode) == 0o600
    lock_file = jpath.with_name(f"{jpath.name}.lock")
    assert lock_file.is_file()
    assert stat.S_IMODE(lock_file.stat().st_mode) == 0o600

    raw = jpath.read_text(encoding="utf-8")
    assert fake_gh not in raw
    assert fake_sk not in raw
    assert "raw-secret-value" not in raw
    assert "[REDACTED_GH_TOKEN]" in raw
    assert "[REDACTED_API_KEY]" in raw

    events = journal.read_events(jpath)
    assert len(events) == 1
    assert events[0]["kind"] == "decision"
    assert events[0]["data"]["api_key"] == "[REDACTED]"


def test_refuses_symlinks_traversal_and_invalid_kinds(tmp_path: Path) -> None:
    journal = _load_journal()

    real_file = tmp_path / "real.jsonl"
    real_file.write_text("", encoding="utf-8")
    sym_file = tmp_path / "sym.jsonl"
    sym_file.symlink_to(real_file)

    with pytest.raises(ValueError, match="symlink"):
        journal.append_event("mode", {"mode": "quiet"}, journal_path=sym_file)
    with pytest.raises(ValueError, match="symlink"):
        journal.read_events(sym_file)

    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        journal.append_event("mode", {"mode": "away"}, journal_path=sym_dir / "chief-journal.jsonl")

    # Symlinked sibling .lock file must be refused
    guarded = tmp_path / "guarded" / "chief-journal.jsonl"
    guarded.parent.mkdir(mode=0o700)
    lock_sym = guarded.with_name(f"{guarded.name}.lock")
    lock_sym.symlink_to(real_file)
    with pytest.raises(ValueError, match="symlink"):
        journal.append_event("mode", {"mode": "attended"}, journal_path=guarded)

    with pytest.raises(ValueError, match="traversal"):
        journal.append_event("mode", {"mode": "attended"}, journal_path=tmp_path / ".." / "escape.jsonl")

    with pytest.raises(ValueError, match="Unsupported event kind"):
        journal.append_event("issue_cache", {"id": 1}, journal_path=tmp_path / "ok" / "j.jsonl")


def test_read_filtering_concurrent_appends_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    journal = _load_journal()
    jpath = tmp_path / "state" / "chief-journal.jsonl"

    journal.append_event("mode", {"mode": "attended", "reason": "start"}, journal_path=jpath, ts="2026-12-13T08:00:00Z")
    journal.append_event("wait", {"repo": "o/r", "issue": 1, "who": "ci"}, journal_path=jpath, ts="2026-12-13T09:00:00Z")
    journal.append_event("rate_limit", {"provider": "claude", "status_code": 429}, journal_path=jpath, ts="2026-12-13T10:00:00Z")

    assert len(journal.read_events(jpath, since="2026-12-13T09:00:00Z")) == 2
    assert len(journal.read_events(jpath, kind="wait")) == 1
    assert len(journal.read_events(jpath, limit=2)) == 2

    # Concurrent appends via threads (exercising sibling .lock flock serialization)
    def _worker(i: int) -> None:
        journal.append_event(
            "relaunch",
            {"repo": "o/r", "issue": i, "error_class": "transient", "attempt": 1},
            journal_path=jpath,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(_worker, i) for i in range(40)]
        for f in futs:
            f.result()

    all_events = journal.read_events(jpath)
    assert len(all_events) == 43
    relaunch_issues = {e["data"]["issue"] for e in all_events if e["kind"] == "relaunch"}
    assert relaunch_issues == set(range(40))

    # CLI append (--data-json, --data-file, --data-stdin), read, compact
    assert journal.main(["append", "--kind", "mode", "--data-json", '{"mode":"quiet"}', "--journal", str(jpath)]) == 0
    capsys.readouterr()

    data_file = tmp_path / "payload.json"
    data_file.write_text('{"last_briefed_at":"2026-12-13T11:00:00Z","snapshot_sha256":"abc"}', encoding="utf-8")
    assert journal.main(["append", "--kind", "briefing_cursor", "--data-file", str(data_file), "--journal", str(jpath)]) == 0
    capsys.readouterr()

    monkeypatch.setattr(sys, "stdin", io.StringIO('{"provider":"codex","status_code":429}'))
    assert journal.main(["append", "--kind", "rate_limit", "--data-stdin", "--journal", str(jpath)]) == 0
    capsys.readouterr()

    assert journal.main(["read", "--kind", "mode", "--journal", str(jpath)]) == 0
    modes = json.loads(capsys.readouterr().out)
    assert len(modes) == 2

    assert journal.main(["compact", "--journal", str(jpath)]) == 0
    comp = json.loads(capsys.readouterr().out)
    assert comp["status"] == "ok"
    assert len(journal.read_events(jpath, kind="mode")) == 1
    assert journal.read_events(jpath, kind="mode")[0]["data"]["mode"] == "quiet"


def test_auto_compaction_above_512_kib_retains_required_records(tmp_path: Path) -> None:
    journal = _load_journal()
    jpath = tmp_path / "compact_state" / "chief-journal.jsonl"

    # Seed > 512 KiB of records directly, then trigger auto-compaction on append
    jpath.parent.mkdir(parents=True, mode=0o700)
    lines: list[str] = []
    lines.append(json.dumps({"ts": "2026-12-13T01:00:00Z", "kind": "mode", "data": {"mode": "attended"}}))
    lines.append(json.dumps({"ts": "2026-12-13T02:00:00Z", "kind": "mode", "data": {"mode": "away"}}))
    lines.append(json.dumps({"ts": "2026-12-13T02:01:00Z", "kind": "briefing_cursor", "data": {"last_briefed_at": "2026-12-13T02:01:00Z"}}))
    lines.append(json.dumps({"ts": "2026-12-13T02:02:00Z", "kind": "briefing_cursor", "data": {"last_briefed_at": "2026-12-13T02:02:00Z"}}))
    # 70 distinct active session pointers -> should compact to 64
    for i in range(70):
        lines.append(json.dumps({
            "ts": f"2026-12-13T03:{i // 60:02d}:{i % 60:02d}Z",
            "kind": "session_pointer",
            "data": {"repo": "o/r", "host": "local", "provider": "codex", "session_id": f"s-{i}", "issue": i, "role": "worker"},
        }))
    # 1 resolved wait + 1 active wait
    lines.append(json.dumps({"ts": "2026-12-13T04:00:00Z", "kind": "wait", "data": {"repo": "o/r", "issue": 10, "who": "alice", "ends_when": "reply"}}))
    lines.append(json.dumps({"ts": "2026-12-13T04:01:00Z", "kind": "wait", "data": {"repo": "o/r", "issue": 10, "who": "alice", "resolved": True}}))
    lines.append(json.dumps({"ts": "2026-12-13T04:02:00Z", "kind": "wait", "data": {"repo": "o/r", "issue": 11, "who": "bob", "ends_when": "merge"}}))
    # 250 history records padded to exceed 512 KiB
    pad = "x" * 2400
    for i in range(250):
        lines.append(json.dumps({
            "ts": "2026-12-13T05:00:00Z",
            "kind": "decision",
            "data": {"repo": "o/r", "issue": i, "choice": pad},
        }))

    jpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(jpath, 0o600)
    assert jpath.stat().st_size > journal.COMPACT_THRESHOLD_BYTES

    res = journal.append_event(
        "relaunch",
        {"repo": "o/r", "issue": 999, "error_class": "transient", "attempt": 1},
        journal_path=jpath,
        ts="2026-12-13T06:00:00Z",
    )
    assert res["compacted"] is True
    assert stat.S_IMODE(jpath.stat().st_mode) == 0o600

    kept = journal.read_events(jpath)
    modes = [e for e in kept if e["kind"] == "mode"]
    cursors = [e for e in kept if e["kind"] == "briefing_cursor"]
    sessions = [e for e in kept if e["kind"] == "session_pointer"]
    waits = [e for e in kept if e["kind"] == "wait"]
    history = [e for e in kept if e["kind"] in ("decision", "rate_limit", "relaunch")]

    assert len(modes) == 1 and modes[0]["data"]["mode"] == "away"
    assert len(cursors) == 1 and cursors[0]["data"]["last_briefed_at"] == "2026-12-13T02:02:00Z"
    assert len(sessions) == 64
    assert sessions[0]["data"]["session_id"] == "s-6"
    assert sessions[-1]["data"]["session_id"] == "s-69"
    assert len(waits) == 1 and waits[0]["data"]["issue"] == 11
    assert len(history) == 200
    assert history[-1]["kind"] == "relaunch" and history[-1]["data"]["issue"] == 999


def test_journal_inactive_status_compaction_corrupt_lines_and_symlink_data_file(tmp_path: Path) -> None:
    journal = _load_journal()
    jpath = tmp_path / "j.jsonl"
    journal.append_event("session_pointer", {"repo": "o/r", "host": "local", "provider": "claude", "session_id": "s1"}, journal_path=jpath)
    journal.append_event("session_pointer", {"repo": "o/r", "host": "local", "provider": "claude", "session_id": "s1", "status": "resolved"}, journal_path=jpath)
    journal.append_event("wait", {"repo": "o/r", "issue": 2, "who": "owner"}, journal_path=jpath)
    journal.append_event("wait", {"repo": "o/r", "issue": 2, "who": "owner", "status": "cancelled"}, journal_path=jpath)
    with jpath.open("a", encoding="utf-8") as fh:
        fh.write("{corrupt json line\n")
    res = journal.compact_journal(jpath)
    assert res["after"] == 0
    assert journal.read_events(jpath) == []

    real_data = tmp_path / "data.json"
    real_data.write_text('{"mode": "quiet"}', encoding="utf-8")
    sym_data = tmp_path / "sym-data.json"
    sym_data.symlink_to(real_data)
    assert journal.main(["append", "--kind", "mode", "--data-file", str(sym_data), "--journal", str(jpath)]) == 2

    # Tilde expansion parity and ~otheruser rejection.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(fake_home))
        assert journal._validate_journal_path(Path("~/j.jsonl")) == fake_home.resolve() / "j.jsonl"
        with pytest.raises(ValueError, match="tilde"):
            journal._validate_journal_path(Path("~nobody/j.jsonl"))


def test_v104_compact_journal_handles_unhashable_keys(tmp_path: Path) -> None:
    journal = _load_journal()
    jpath = tmp_path / "unhash.jsonl"
    journal.append_event("session_pointer", {"repo": ["o/r"], "host": {"h": 1}, "provider": "claude", "session_id": "s1"}, journal_path=jpath)
    journal.append_event("wait", {"repo": "o/r", "issue": {"n": 2}, "who": ["owner"]}, journal_path=jpath)
    res = journal.compact_journal(jpath)
    assert res["after"] == 2
    assert len(journal.read_events(jpath)) == 2
