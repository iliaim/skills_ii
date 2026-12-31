#!/usr/bin/env python3
"""Symlink-safe /setup initializer for .agents/orchestration.json and user fleet.json."""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Sequence

_REDACT = sys.modules.get("chief_of_staff_redact")
if _REDACT is None:
    _REDACT_PATH = Path(__file__).resolve().with_name("redact.py")
    _REDACT_SPEC = importlib.util.spec_from_file_location("chief_of_staff_redact", _REDACT_PATH)
    if _REDACT_SPEC is None or _REDACT_SPEC.loader is None:
        raise ImportError(f"Unable to load redact module from {_REDACT_PATH}")
    _REDACT = importlib.util.module_from_spec(_REDACT_SPEC)
    sys.modules[_REDACT_SPEC.name] = _REDACT
    _REDACT_SPEC.loader.exec_module(_REDACT)
_redact = _REDACT

PROVIDER_NAMES: tuple[str, ...] = ("codex", "claude", "agy")
DEFAULT_WORKER_CAPS: dict[str, int] = {
    "codex": 3,
    "claude": 2,
    "agy": 2,
}


def _validated_home() -> str:
    return _redact.validated_home(os.environ)


def default_fleet_config_path() -> Path:
    return _redact.default_xdg_dir(os.environ, "XDG_CONFIG_HOME", ".config") / "skills-ii" / "fleet.json"


def _default_extra_bin_dirs() -> list[Path]:
    return [
        Path(_validated_home()) / ".local" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
    ]


def _build_search_path(extra_bin_dirs: Sequence[Path] | None = None) -> str:
    raw_path = os.environ.get("PATH", "")
    search_dirs: list[str] = [entry for entry in raw_path.split(os.pathsep) if entry]
    extras = _default_extra_bin_dirs() if extra_bin_dirs is None else list(extra_bin_dirs)
    seen = set(search_dirs)
    for directory in extras:
        text = os.fspath(directory)
        if text and text not in seen:
            search_dirs.append(text)
            seen.add(text)
    return os.pathsep.join(search_dirs)


def _filter_safe_path(raw_path: str, forbidden: Sequence[str] | None = None) -> str:
    blocked = _forbidden_track_work_roots() if forbidden is None else forbidden
    safe_dirs: list[str] = []
    for entry in raw_path.split(os.pathsep):
        if not entry or entry == "." or not os.path.isabs(entry) or _has_forbidden_root(entry, blocked):
            continue
        try:
            real_entry = str(Path(entry).resolve())
        except (OSError, RuntimeError):
            continue
        if not _has_forbidden_root(real_entry, blocked):
            safe_dirs.append(entry)
    return os.pathsep.join(safe_dirs)


def detect_providers(extra_bin_dirs: Sequence[Path] | None = None) -> dict[str, dict[str, Any]]:
    """Detect installed provider CLIs across PATH + extra_bin_dirs, recording installed flag and detected binary path."""
    forbidden = _forbidden_track_work_roots()
    search_path = _filter_safe_path(_build_search_path(extra_bin_dirs), forbidden)

    detected: dict[str, dict[str, Any]] = {}
    for name in PROVIDER_NAMES:
        found = shutil.which(name, path=search_path) if search_path else None
        if found is not None:
            abs_found = os.path.abspath(found)
            try:
                real_found = str(Path(abs_found).resolve())
            except OSError:
                real_found = abs_found
            if _has_forbidden_root(abs_found, forbidden) or _has_forbidden_root(real_found, forbidden):
                found = None
        detected[name] = {
            "installed": found is not None,
            "binary": os.path.abspath(found) if found is not None else name,
        }
    return detected


def _is_regular_file_no_symlink(base: Path, *rel_parts: str) -> bool:
    """Return True iff every component under base is non-symlink and the leaf is a regular file."""
    current = base
    try:
        if current.is_symlink() or not stat.S_ISDIR(os.lstat(current).st_mode):
            return False
        for idx, part in enumerate(rel_parts):
            if part in ("", ".", ".."):
                return False
            current = current / part
            st = os.lstat(current)
            if stat.S_ISLNK(st.st_mode):
                return False
            if idx < len(rel_parts) - 1:
                if not stat.S_ISDIR(st.st_mode):
                    return False
            elif not stat.S_ISREG(st.st_mode):
                return False
    except OSError:
        return False
    return True


def detect_repo_track_work(repo_root: Path) -> bool:
    """Detect whether repo_root contains committed track-work signals (symlink-safe)."""
    signals = (
        (".github", "track-work.json"),
        (".github", "ISSUE_TEMPLATE", "decide.md"),
        (".github", "ISSUE_TEMPLATE", "verify.md"),
        (".agents", "skills", "track-work", "SKILL.md"),
    )
    return any(_is_regular_file_no_symlink(repo_root, *parts) for parts in signals)


_TMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")  # nosec B108
_CHIEF_NAMESPACES = ("skills-ii", "chief-of-staff")
_GEMINI_ENV_VARS = ("AGY_GEMINI_ROOT", "GEMINI_ROOT", "GEMINI_HOME", "GEMINI_CLI_HOME")
_GEMINI_BRAIN_PROFILES = ("antigravity", "antigravity-cli", "antigravity-ide")


def _norm_path(path_text: str) -> str:
    return _redact.norm_path(path_text)


def _is_under_dir(candidate: str, base_dir: str) -> bool:
    return _redact.is_under_dir(candidate, base_dir)


def _expand_home(raw: str, home: str) -> str:
    return _redact.expand_home(raw, home)


def _env_abs_paths(keys: Sequence[str], home: str) -> list[str]:
    return _redact.env_abs_paths(os.environ, keys, home)


def _expand_variants(roots: Sequence[str]) -> list[str]:
    return _redact.expand_variants(roots)


def _gemini_roots(home: str) -> list[str]:
    roots: list[str] = [f"{home}/.gemini"]
    for env_root in _env_abs_paths(_GEMINI_ENV_VARS, home):
        for cand in (env_root, f"{env_root}/.gemini"):
            norm = _norm_path(cand)
            if norm not in roots:
                roots.append(norm)
    return roots


def _forbidden_track_work_roots() -> list[str]:
    home = _validated_home()
    real_home = _redact.sys_home()
    homes = [home]
    if real_home and real_home != "/" and real_home not in homes:
        homes.append(real_home)
    roots: list[str] = list(_TMP_ROOTS)
    roots.extend(_env_abs_paths(("TMPDIR", "TMP", "TEMP"), home))
    cfg_bases = _env_abs_paths(("XDG_CONFIG_HOME",), home) or [f"{home}/.config"]
    state_bases = _env_abs_paths(("XDG_STATE_HOME",), home) or [f"{home}/.local/state"]
    for h in homes:
        for ns in _CHIEF_NAMESPACES:
            for base in (*cfg_bases, *state_bases, f"{h}/.config", f"{h}/.local/state"):
                roots.append(f"{base}/{ns}")
    gemini_roots = _gemini_roots(home)
    for h in homes:
        if f"{h}/.gemini" not in gemini_roots:
            gemini_roots.append(f"{h}/.gemini")
    for gemini_root in gemini_roots:
        for profile in _GEMINI_BRAIN_PROFILES:
            roots.append(f"{gemini_root}/{profile}/brain")
    return _expand_variants(roots)


def _default_track_work_skill_roots(repo_root: Path | None = None) -> list[tuple[Path, bool]]:
    home_str = _validated_home()
    home = Path(home_str)
    roots: list[tuple[Path, bool]] = []
    seen: set[str] = set()

    def _add(candidate: Path, allow_symlink: bool) -> None:
        key = _norm_path(os.path.abspath(os.fspath(candidate)))
        if key not in seen:
            seen.add(key)
            roots.append((candidate, allow_symlink))

    _add(home / ".agents" / "skills" / "track-work", True)
    for custom_claude in _env_abs_paths(("CLAUDE_CONFIG_DIR",), home_str):
        _add(Path(custom_claude) / "skills" / "track-work", True)
    _add(home / ".claude" / "skills" / "track-work", True)
    for custom_codex in _env_abs_paths(("CODEX_HOME",), home_str):
        _add(Path(custom_codex) / "skills" / "track-work", True)
    _add(home / ".codex" / "skills" / "track-work", True)
    for env_gemini in _env_abs_paths(_GEMINI_ENV_VARS, home_str):
        _add(Path(env_gemini) / "config" / "plugins" / "track-work", True)
        _add(Path(env_gemini) / ".gemini" / "config" / "plugins" / "track-work", True)
    _add(home / ".gemini" / "config" / "plugins" / "track-work", True)
    if repo_root is not None:
        _add(repo_root / ".agents" / "skills" / "track-work", False)
    return roots


def _format_portable_skill_dir(candidate: Path) -> str:
    abs_candidate = Path(os.path.abspath(os.fspath(candidate)))
    home_abs = Path(os.path.abspath(_validated_home()))
    try:
        rel = abs_candidate.relative_to(home_abs)
        return f"~/{rel.as_posix()}" if rel.parts else "~"
    except ValueError:
        return str(abs_candidate)


def _has_forbidden_root(path_text: str, forbidden: Sequence[str]) -> bool:
    return any(_is_under_dir(path_text, bad_root) for bad_root in forbidden)


def detect_track_work(
    repo_root: Path | None = None,
    extra_bin_dirs: Sequence[Path] | None = None,
    skill_roots: Sequence[Path] | None = None,
) -> dict[str, Any]:
    """Probe local node binary and track-work skill installation for Tier-2 fleet.json."""
    forbidden = _forbidden_track_work_roots()
    search_path = _filter_safe_path(_build_search_path(extra_bin_dirs), forbidden)
    node_path = shutil.which("node", path=search_path) if search_path else None
    if node_path is not None:
        abs_node = os.path.abspath(node_path)
        try:
            real_node = str(Path(abs_node).resolve())
        except OSError:
            real_node = abs_node
        if _has_forbidden_root(abs_node, forbidden) or _has_forbidden_root(real_node, forbidden):
            node_path = None
    node_found = node_path is not None

    home = _validated_home()
    repo_abs_checked: Path | None = None
    repo_vendored_abs: Path | None = None
    if repo_root is not None:
        try:
            checked = _expand_path_checked(repo_root, "repo_root")
            repo_abs_checked = Path(_norm_path(str(checked)))
            repo_vendored_abs = Path(_norm_path(str(repo_abs_checked / ".agents" / "skills" / "track-work")))
        except ValueError:
            repo_abs_checked = None
            repo_vendored_abs = None

    if skill_roots is None:
        candidates = _default_track_work_skill_roots(repo_abs_checked)
    else:
        candidates = []
        for root in skill_roots:
            raw_r = os.fspath(root)
            if "\x00" in raw_r or ".." in raw_r.replace("\\", "/").split("/"):
                continue
            if raw_r.startswith("~") and not (raw_r == "~" or raw_r.startswith("~/")):
                continue
            expanded_r = _expand_home(raw_r, home) if (raw_r == "~" or raw_r.startswith("~/")) else raw_r
            abs_r = Path(_norm_path(os.path.abspath(expanded_r)))
            allow_sym = repo_vendored_abs is None or abs_r != repo_vendored_abs
            candidates.append((root, allow_sym))

    for candidate, allow_root_symlink in candidates:
        raw_cand = os.fspath(candidate)
        if "\x00" in raw_cand or ".." in raw_cand.replace("\\", "/").split("/"):
            continue
        if raw_cand.startswith("~") and not (raw_cand == "~" or raw_cand.startswith("~/")):
            continue
        expanded_cand = _expand_home(raw_cand, home) if (raw_cand == "~" or raw_cand.startswith("~/")) else raw_cand
        abs_cand = Path(_norm_path(os.path.abspath(expanded_cand)))
        try:
            if not allow_root_symlink:
                if _has_unsafe_symlink(abs_cand):
                    continue
                if repo_abs_checked is not None:
                    repo_abs = repo_abs_checked
                    if (
                        _has_unsafe_symlink(repo_abs)
                        or (repo_abs / ".agents").is_symlink()
                        or (repo_abs / ".agents" / "skills").is_symlink()
                        or abs_cand.is_symlink()
                    ):
                        continue
                elif abs_cand.is_symlink():
                    continue
                resolved = abs_cand.resolve(strict=True)
            else:
                resolved = abs_cand.resolve()
        except (OSError, RuntimeError):
            continue

        if _has_forbidden_root(str(abs_cand), forbidden) or _has_forbidden_root(str(resolved), forbidden):
            continue
        if not resolved.is_dir():
            continue

        scripts_dir = resolved / "scripts"
        if scripts_dir.is_symlink():
            continue
        issue_path = scripts_dir / "issue.mjs"
        queue_path = scripts_dir / "queue.mjs"
        if issue_path.is_symlink() or queue_path.is_symlink():
            continue

        has_skill = _is_regular_file_no_symlink(resolved, "SKILL.md")
        has_issue = _is_regular_file_no_symlink(resolved, "scripts", "issue.mjs")
        has_queue = _is_regular_file_no_symlink(resolved, "scripts", "queue.mjs")
        if has_skill or has_issue or has_queue:
            return {
                "installed": bool(node_found and (has_issue or has_queue)),
                "nodeBinary": "node" if node_found else None,
                "skillDir": _format_portable_skill_dir(abs_cand),
                "hasIssueScript": has_issue,
                "hasQueueScript": has_queue,
            }

    return {
        "installed": False,
        "nodeBinary": "node" if node_found else None,
        "skillDir": None,
        "hasIssueScript": False,
        "hasQueueScript": False,
    }


def _default_orchestration_config(tracker_kind: str = "github") -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "mode": "auto",
        "runtime": {
            "commandPrefix": [],
        },
        "direction": {
            "anchorIssue": None,
        },
        "tracker": {
            "kind": tracker_kind,
            "readyCommand": None,
            "claimCommand": None,
            "closeCommand": None,
        },
        "review": {
            "makerChecker": True,
            "policyCommand": None,
            "maxRepairRounds": 3,
            "maxTotalRounds": 5,
        },
        "merge": {
            "strategy": "--merge",
            "matchHeadCommit": True,
            "autoMergeEnvFlag": None,
            "publishCommand": None,
        },
        "overlayPath": ".agents/orchestration-overlay.md",
    }


def _default_fleet_config(
    detected: dict[str, dict[str, Any]],
    track_work: dict[str, Any] | None = None,
) -> dict[str, Any]:
    providers: dict[str, dict[str, Any]] = {}
    for name in PROVIDER_NAMES:
        info = detected[name]
        providers[name] = {
            "enabled": bool(info["installed"]),
            "binary": info["binary"],
            "workerCap": DEFAULT_WORKER_CAPS[name],
        }
    return {
        "schemaVersion": 1,
        "hosts": {
            "local": {
                "transport": "local",
            }
        },
        "providers": providers,
        "trackWork": track_work if track_work is not None else {
            "installed": False,
            "nodeBinary": None,
            "skillDir": None,
            "hasIssueScript": False,
            "hasQueueScript": False,
        },
        "observabilityRemoteSinkCommand": None,
    }


def _deep_merge_defaults(existing: dict[str, Any], defaults: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = copy.deepcopy(existing)
    for key, default_val in defaults.items():
        if key not in merged:
            merged[key] = copy.deepcopy(default_val)
        elif isinstance(default_val, dict) and isinstance(merged[key], dict):
            merged[key] = _deep_merge_defaults(merged[key], default_val)
    return merged


def _validate_command_fields(obj: Any, path_prefix: str = "") -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            full_key = f"{path_prefix}.{key}" if path_prefix else str(key)
            if isinstance(key, str) and (key == "commandPrefix" or key.endswith("Command")):
                is_prefix = key == "commandPrefix"
                if value is not None:
                    if not isinstance(value, list):
                        raise ValueError(
                            f"Field {full_key!r} must be None or a list[str] argv array, got {type(value).__name__}"
                        )
                    if not is_prefix and len(value) == 0:
                        raise ValueError(
                            f"Field {full_key!r} must be None or a non-empty list[str] argv array, got empty list"
                        )
                    if not all(isinstance(item, str) and item != "" and "\x00" not in item for item in value):
                        raise ValueError(
                            f"Field {full_key!r} argv elements must all be non-empty str without NUL bytes"
                        )
            else:
                _validate_command_fields(value, full_key)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _validate_command_fields(item, f"{path_prefix}[{idx}]")


def _expand_path_checked(path: Path, label: str) -> Path:
    return _redact.expand_path_checked(path, label, env=os.environ)


def _has_unsafe_symlink(path: Path) -> bool:
    return _redact.has_unsafe_symlink(path)


def _reject_symlink(path: Path, label: str) -> None:
    if "\x00" in os.fspath(path) or ".." in os.fspath(path).replace("\\", "/").split("/"):
        raise ValueError(f"Refusing parent traversal/NUL in {label}: {path}")
    if path.is_symlink():
        raise ValueError(f"Refusing symlink for {label}: {path}")


def _read_existing_json_object(path: Path, label: str) -> dict[str, Any] | None:
    abs_path = _expand_path_checked(path, label)
    _reject_symlink(abs_path, label)
    if _has_unsafe_symlink(abs_path):
        raise ValueError(f"Refusing symlink in {label} or ancestor directory: {abs_path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(abs_path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if abs_path.is_symlink():
            raise ValueError(f"Refusing symlink for {label}: {abs_path}") from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Expected regular file for {label}: {abs_path}")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            raw = handle.read()
    finally:
        if fd != -1:
            os.close(fd)
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object in {label}: {abs_path}")
    return parsed


def initialize_setup(
    repo_root: Path,
    fleet_config_path: Path | None = None,
    extra_bin_dirs: Sequence[Path] | None = None,
    skill_roots: Sequence[Path] | None = None,
) -> dict[str, Any]:
    """Initialize or non-destructively update repo orchestration.json and private fleet.json."""
    repo_path = _expand_path_checked(repo_root, "repo_root")
    _reject_symlink(repo_root, "repo_root")
    _reject_symlink(repo_path, "repo_root")
    if _has_unsafe_symlink(repo_path):
        raise ValueError(f"Refusing symlink in repo_root or ancestor directory: {repo_path}")
    if not repo_path.exists():
        raise ValueError(f"repo_root does not exist: {repo_path}")
    if not stat.S_ISDIR(os.lstat(repo_path).st_mode):
        raise ValueError(f"repo_root is not a directory: {repo_path}")

    agents_dir = repo_path / ".agents"
    orch_path = agents_dir / "orchestration.json"
    _reject_symlink(agents_dir, ".agents")
    _reject_symlink(orch_path, ".agents/orchestration.json")

    raw_fleet = default_fleet_config_path() if fleet_config_path is None else fleet_config_path
    _reject_symlink(raw_fleet.parent, "fleet_config_path.parent")
    _reject_symlink(raw_fleet, "fleet_config_path")
    fleet_path = _expand_path_checked(raw_fleet, "fleet_config_path")
    _reject_symlink(fleet_path.parent, "fleet_config_path.parent")
    _reject_symlink(fleet_path, "fleet_config_path")
    if _has_unsafe_symlink(fleet_path):
        raise ValueError(f"Refusing symlink in fleet_config_path or ancestor directory: {fleet_path}")

    detected = detect_providers(extra_bin_dirs=extra_bin_dirs)
    repo_has_track_work = detect_repo_track_work(repo_path)
    host_track_work = detect_track_work(
        repo_root=repo_path,
        extra_bin_dirs=extra_bin_dirs,
        skill_roots=skill_roots,
    )

    orch_defaults = _default_orchestration_config(
        tracker_kind="track-work" if repo_has_track_work else "github"
    )
    existing_orch = _read_existing_json_object(orch_path, ".agents/orchestration.json")
    merged_orch = orch_defaults if existing_orch is None else _deep_merge_defaults(existing_orch, orch_defaults)
    _validate_command_fields(merged_orch, "orchestration")

    fleet_defaults = _default_fleet_config(detected, track_work=host_track_work)
    existing_fleet = _read_existing_json_object(fleet_path, "fleet_config_path")
    merged_fleet = fleet_defaults if existing_fleet is None else _deep_merge_defaults(existing_fleet, fleet_defaults)
    _validate_command_fields(merged_fleet, "fleet")

    _redact.safe_atomic_write(
        orch_path,
        json.dumps(merged_orch, indent=2) + "\n",
        file_mode=0o644,
        dir_mode=0o755,
        chmod_existing_dir=False,
    )
    _redact.safe_atomic_write_0600(
        fleet_path,
        json.dumps(merged_fleet, indent=2) + "\n",
    )

    return {
        "status": "ok",
        "repoConfigPath": str(orch_path),
        "fleetConfigPath": str(fleet_path),
        "providers": detected,
        "trackWork": host_track_work,
        "orchestration": merged_orch,
        "fleet": merged_fleet,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Initialize repo .agents/orchestration.json and private fleet.json."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path.cwd(),
        help="Repository root directory (defaults to current working directory).",
    )
    parser.add_argument(
        "--fleet-config",
        type=Path,
        default=None,
        help="Path to private fleet.json (defaults to ~/.config/skills-ii/fleet.json).",
    )
    args = parser.parse_args(argv)
    try:
        summary = initialize_setup(
            repo_root=args.repo_root,
            fleet_config_path=args.fleet_config,
        )
        # Publish local status flags without invoking binaries or exposing configuration.
        orch_cfg = summary.get("orchestration") if isinstance(summary.get("orchestration"), dict) else {}
        tracker_cfg = orch_cfg.get("tracker") if isinstance(orch_cfg.get("tracker"), dict) else {}
        tw_cfg = summary["fleet"].get("trackWork") if isinstance(summary["fleet"].get("trackWork"), dict) else {}
        overlay_path = Path(summary["repoConfigPath"]).parent / "orchestration-overlay.md"
        public_summary: dict[str, Any] = {
            "status": summary["status"],
            "trackerKind": tracker_cfg.get("kind"),
            "trackWorkInstalled": bool(tw_cfg.get("installed")),
            "overlayExists": overlay_path.is_file(),
            "providers": {},
        }
        forbidden = _forbidden_track_work_roots()
        safe_env_path = _filter_safe_path(os.environ.get("PATH", ""), forbidden)
        providers = summary["fleet"].get("providers")
        for name, info in summary["providers"].items():
            configured = providers.get(name) if isinstance(providers, dict) else None
            binary = configured.get("binary") if isinstance(configured, dict) else None
            if isinstance(binary, str) and binary and "\x00" not in binary:
                if "/" in binary:
                    found = shutil.which(binary) if os.path.isabs(binary) else None
                else:
                    found = shutil.which(binary, path=safe_env_path) if safe_env_path else None
                if found is not None:
                    abs_found = os.path.abspath(found)
                    try:
                        real_found = str(Path(abs_found).resolve())
                    except (OSError, RuntimeError):
                        found = None
                    else:
                        if _has_forbidden_root(abs_found, forbidden) or _has_forbidden_root(real_found, forbidden):
                            found = None
                found_ok = found is not None
            else:
                found_ok = False
            public_summary["providers"][name] = {
                "installed": info["installed"],
                "configured_binary_found": found_ok,
            }
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2
    sys.stdout.write(json.dumps(public_summary, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
