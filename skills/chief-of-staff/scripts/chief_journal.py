#!/usr/bin/env python3
"""Append-only 0600 executive state journal with flock safety, redaction, and auto-compaction."""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import posixpath
import stat
try:
    import pwd
except ImportError:  # pragma: no cover - non-POSIX
    pwd = None  # type: ignore[assignment]
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

_REDACT_MODULE_NAME = "chief_of_staff_redact"
_REDACT = sys.modules.get(_REDACT_MODULE_NAME)
if _REDACT is None:
    _REDACT_PATH = Path(__file__).resolve().with_name("redact.py")
    _REDACT_SPEC = importlib.util.spec_from_file_location(_REDACT_MODULE_NAME, _REDACT_PATH)
    if _REDACT_SPEC is None or _REDACT_SPEC.loader is None:
        raise ImportError(f"Unable to load redact module from {_REDACT_PATH}")
    _REDACT = importlib.util.module_from_spec(_REDACT_SPEC)
    sys.modules[_REDACT_MODULE_NAME] = _REDACT
    _REDACT_SPEC.loader.exec_module(_REDACT)

VALID_KINDS: frozenset[str] = frozenset(
    {
        "mode",
        "decision",
        "wait",
        "briefing_cursor",
        "session_pointer",
        "rate_limit",
        "relaunch",
    }
)
COMPACT_THRESHOLD_BYTES = 524_288  # 512 KiB
MAX_SESSION_POINTERS = 64
MAX_HISTORY_RECORDS = 200
_INACTIVE_STATUSES = frozenset({"ended", "closed", "done", "archived", "terminated", "resolved", "cancelled"})


def _norm_path(path_text: str) -> str:
    norm = posixpath.normpath(path_text.replace("\\", "/"))
    return "/" + norm.lstrip("/") if norm.startswith("//") else norm


def _validated_home() -> str:
    raw = os.environ.get("HOME", "").strip()
    if raw and "\x00" not in raw and ".." not in raw.replace("\\", "/").split("/") and raw.startswith("/"):
        return _norm_path(raw).rstrip("/") or "/"
    if pwd is not None:
        try:
            pw = pwd.getpwuid(os.getuid()).pw_dir
            if isinstance(pw, str) and pw and "\x00" not in pw and ".." not in pw.replace("\\", "/").split("/") and pw.startswith("/"):
                return _norm_path(pw).rstrip("/") or "/"
        except (KeyError, OSError):
            pass
    return "/"


def _expand_path_checked(path: Path | str, label: str) -> Path:
    raw = os.fspath(path)
    if "\x00" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise ValueError(f"Refusing parent traversal/NUL in {label}: {path}")
    if raw.startswith("~") and not (raw == "~" or raw.startswith("~/")):
        raise ValueError(f"Refusing unsupported tilde user expansion in {label}: {path}")
    if raw == "~" or raw.startswith("~/"):
        home = _validated_home()
        expanded = home if raw == "~" else f"{home.rstrip('/')}/{raw[2:]}"
    else:
        expanded = raw
    return Path(os.path.abspath(expanded))


def default_journal_path() -> Path:
    """Return default XDG state path for the Chief executive journal."""
    home = _validated_home()
    state_home = os.environ.get("XDG_STATE_HOME", "").strip()
    if state_home and "\x00" not in state_home and ".." not in state_home.replace("\\", "/").split("/"):
        if not (state_home.startswith("~") and not (state_home == "~" or state_home.startswith("~/"))):
            exp = _norm_path(home if state_home == "~" else (f"{home.rstrip('/')}/{state_home[2:]}" if state_home.startswith("~/") else state_home))
            if exp.startswith("/"):
                return Path(exp) / "skills-ii" / "chief-journal.jsonl"
    return Path(home) / ".local" / "state" / "skills-ii" / "chief-journal.jsonl"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_utc(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_journal_path(journal_path: Path | None) -> Path:
    target = default_journal_path() if journal_path is None else Path(journal_path)
    abs_target = _expand_path_checked(target, "journal path")
    if abs_target.is_symlink():
        raise ValueError(f"Refusing symlink journal path: {abs_target}")
    return abs_target


def _lock_path_for(journal_path: Path) -> Path:
    lock_path = journal_path.with_name(f"{journal_path.name}.lock")
    if lock_path.is_symlink():
        raise ValueError(f"Refusing symlink lock file: {lock_path}")
    return lock_path


@contextmanager
def _acquire_lock(journal_path: Path) -> Iterator[None]:
    _REDACT.ensure_private_dir(journal_path.parent)
    lock_path = _lock_path_for(journal_path)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError as exc:
        if lock_path.is_symlink():
            raise ValueError(f"Refusing symlink lock file: {lock_path}") from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Refusing non-regular lock file: {lock_path}")
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _read_raw_records_unlocked(journal_path: Path) -> list[dict[str, Any]]:
    if journal_path.is_symlink():
        raise ValueError(f"Refusing symlink journal path: {journal_path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(journal_path, flags)
    except FileNotFoundError:
        return []
    except OSError as exc:
        if journal_path.is_symlink():
            raise ValueError(f"Refusing symlink journal path: {journal_path}") from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Expected regular journal file: {journal_path}")
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as handle:
            fd = -1
            raw_lines = handle.readlines()
    finally:
        if fd != -1:
            os.close(fd)

    records: list[dict[str, Any]] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("kind"), str) and isinstance(obj.get("data"), dict):
            records.append(obj)
    return records


def _select_compacted_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    latest_mode_idx: int | None = None
    latest_cursor_idx: int | None = None
    session_latest: dict[tuple[Any, ...], int] = {}
    wait_indices: dict[tuple[Any, ...], int] = {}
    history_indices: list[int] = []

    for idx, rec in enumerate(records):
        kind = rec.get("kind")
        data = rec.get("data", {})
        if kind == "mode":
            latest_mode_idx = idx
        elif kind == "briefing_cursor":
            latest_cursor_idx = idx
        elif kind == "session_pointer":
            raw_key = (data.get("repo"), data.get("host"), data.get("provider"), data.get("session_id"))
            key = raw_key if any(v is not None for v in raw_key) else ("__unique__", idx)
            status = str(data.get("status", "")).strip().lower()
            if data.get("active") is False or status in _INACTIVE_STATUSES:
                session_latest.pop(key, None)
            else:
                session_latest[key] = idx
        elif kind == "wait":
            raw_key = (data.get("repo"), data.get("issue"), data.get("who"))
            key = raw_key if any(v is not None for v in raw_key) else ("__unique__", idx)
            status = str(data.get("status", "")).strip().lower()
            if data.get("resolved") is True or data.get("active") is False or status in _INACTIVE_STATUSES:
                wait_indices.pop(key, None)
            else:
                wait_indices[key] = idx
        elif kind in ("decision", "rate_limit", "relaunch"):
            history_indices.append(idx)

    keep: set[int] = set()
    if latest_mode_idx is not None:
        keep.add(latest_mode_idx)
    if latest_cursor_idx is not None:
        keep.add(latest_cursor_idx)
    active_sessions = sorted(session_latest.values())[-MAX_SESSION_POINTERS:]
    keep.update(active_sessions)
    keep.update(wait_indices.values())
    keep.update(history_indices[-MAX_HISTORY_RECORDS:])
    return [records[i] for i in sorted(keep)]


def _compact_locked(journal_path: Path) -> dict[str, Any]:
    records = _read_raw_records_unlocked(journal_path)
    kept = _select_compacted_records(records)
    payload = "".join(json.dumps(rec, separators=(",", ":"), ensure_ascii=False) + "\n" for rec in kept)
    _REDACT.safe_atomic_write_0600(journal_path, payload)
    return {
        "status": "ok",
        "path": str(journal_path),
        "before": len(records),
        "after": len(kept),
        "bytes": len(payload.encode("utf-8")),
    }


def compact_journal(journal_path: Path | None = None) -> dict[str, Any]:
    """Atomically compact the executive journal under the sibling .lock file."""
    target = _validate_journal_path(journal_path)
    with _acquire_lock(target):
        return _compact_locked(target)


def append_event(
    kind: str,
    data: dict[str, Any],
    *,
    journal_path: Path | None = None,
    ts: str | None = None,
    compact_threshold: int = COMPACT_THRESHOLD_BYTES,
) -> dict[str, Any]:
    """Scrub and append a validated event to the 0600 executive journal, auto-compacting if oversized."""
    if kind not in VALID_KINDS:
        raise ValueError(f"Unsupported event kind {kind!r}; expected one of {sorted(VALID_KINDS)}")
    if not isinstance(data, dict):
        raise ValueError(f"Event data must be a JSON object, got {type(data).__name__}")
    timestamp = _utc_now() if ts is None else ts
    _parse_utc(timestamp)

    target = _validate_journal_path(journal_path)
    record = {
        "ts": timestamp,
        "kind": kind,
        "data": _REDACT.scrub_data(data),
    }
    line = (json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")

    compacted = False
    with _acquire_lock(target):
        if target.is_symlink():
            raise ValueError(f"Refusing symlink journal path: {target}")
        flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(target, flags, 0o600)
        except OSError as exc:
            if target.is_symlink():
                raise ValueError(f"Refusing symlink journal path: {target}") from exc
            raise
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Refusing non-regular journal file: {target}")
            os.fchmod(fd, 0o600)
            view = memoryview(line)
            written = 0
            while written < len(line):
                written += os.write(fd, view[written:])
            os.fsync(fd)
            size_after = os.fstat(fd).st_size
        finally:
            os.close(fd)
        if size_after > compact_threshold:
            _compact_locked(target)
            compacted = True

    return {"status": "ok", "record": record, "compacted": compacted}


def read_events(
    journal_path: Path | None = None,
    *,
    since: str | None = None,
    kind: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Read and filter executive journal events safely without following symlinks."""
    if kind is not None and kind not in VALID_KINDS:
        raise ValueError(f"Unsupported event kind {kind!r}; expected one of {sorted(VALID_KINDS)}")
    if limit is not None and (type(limit) is not int or limit <= 0):
        raise ValueError("limit must be a positive integer")
    since_dt = _parse_utc(since) if since is not None else None

    target = _validate_journal_path(journal_path)
    for anc in list(reversed(target.parents)):
        if anc.is_symlink():
            if (
                sys.platform == "darwin"
                and anc in _REDACT._DARWIN_SYSTEM_SYMLINKS
                and os.lstat(anc).st_uid == 0
            ):
                continue
            raise ValueError(f"Refusing symlink ancestor directory: {anc}")
    records = _read_raw_records_unlocked(target)

    filtered: list[dict[str, Any]] = []
    for rec in records:
        if kind is not None and rec.get("kind") != kind:
            continue
        if since_dt is not None:
            raw_ts = rec.get("ts")
            if not isinstance(raw_ts, str):
                continue
            try:
                rec_dt = _parse_utc(raw_ts)
            except ValueError:
                continue
            if rec_dt < since_dt:
                continue
        filtered.append(rec)

    if limit is not None:
        return filtered[-limit:]
    return filtered


def _load_data_file(path: Path) -> dict[str, Any]:
    abs_path = _expand_path_checked(path, "--data-file")
    for anc in list(reversed(abs_path.parents)):
        if anc.is_symlink():
            if (
                sys.platform == "darwin"
                and anc in _REDACT._DARWIN_SYSTEM_SYMLINKS
                and os.lstat(anc).st_uid == 0
            ):
                continue
            raise ValueError(f"Refusing symlink ancestor directory: {anc}")
    if abs_path.is_symlink():
        raise ValueError(f"Refusing symlink for --data-file: {abs_path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(abs_path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Expected regular file for --data-file: {abs_path}")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            parsed = json.load(handle)
    finally:
        if fd != -1:
            os.close(fd)
    if not isinstance(parsed, dict):
        raise ValueError("--data-file must contain a JSON object")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Append-only 0600 Chief of Staff executive journal.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_append = subparsers.add_parser("append", help="Append one scrubbed event record.")
    p_append.add_argument("--kind", required=True, choices=sorted(VALID_KINDS))
    data_group = p_append.add_mutually_exclusive_group(required=True)
    data_group.add_argument("--data-json", type=str, help="Inline JSON object string.")
    data_group.add_argument("--data-file", type=Path, help="Path to JSON object file.")
    data_group.add_argument("--data-stdin", action="store_true", help="Read JSON object from stdin.")
    p_append.add_argument("--journal", type=Path, default=None, help="Journal JSONL path.")

    p_read = subparsers.add_parser("read", help="Read journal events.")
    p_read.add_argument("--since", type=str, default=None, help="Filter events at or after ISO-8601 UTC timestamp.")
    p_read.add_argument("--kind", type=str, default=None, choices=sorted(VALID_KINDS))
    p_read.add_argument("--limit", type=int, default=None, help="Return at most the last N matching events.")
    p_read.add_argument("--journal", type=Path, default=None, help="Journal JSONL path.")

    p_compact = subparsers.add_parser("compact", help="Atomically compact the journal.")
    p_compact.add_argument("--journal", type=Path, default=None, help="Journal JSONL path.")

    args = parser.parse_args(argv)
    try:
        if args.command == "append":
            if args.data_json is not None:
                data = json.loads(args.data_json)
            elif args.data_file is not None:
                data = _load_data_file(args.data_file)
            else:
                data = json.loads(sys.stdin.read())
            if not isinstance(data, dict):
                raise ValueError("Event data must be a JSON object")
            res = append_event(args.kind, data, journal_path=args.journal)
            sys.stdout.write(json.dumps(res, indent=2) + "\n")
        elif args.command == "read":
            events = read_events(args.journal, since=args.since, kind=args.kind, limit=args.limit)
            sys.stdout.write(json.dumps(events, indent=2) + "\n")
        else:
            res = compact_journal(args.journal)
            sys.stdout.write(json.dumps(res, indent=2) + "\n")
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
