#!/usr/bin/env python3
"""Symlink-safe /setup initializer for .agents/orchestration.json and user fleet.json."""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
try:
    import pwd
except ImportError:  # pragma: no cover - non-POSIX
    pwd = None  # type: ignore[assignment]
import posixpath
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Sequence

_REDACT_PATH = Path(__file__).resolve().with_name("redact.py")
_REDACT_SPEC = importlib.util.spec_from_file_location("chief_of_staff_redact", _REDACT_PATH)
if _REDACT_SPEC is None or _REDACT_SPEC.loader is None:
    raise ImportError(f"Unable to load redact module from {_REDACT_PATH}")
_redact = importlib.util.module_from_spec(_REDACT_SPEC)
sys.modules[_REDACT_SPEC.name] = _redact
_REDACT_SPEC.loader.exec_module(_redact)

PROVIDER_NAMES: tuple[str, ...] = ("codex", "claude", "agy")
DEFAULT_WORKER_CAPS: dict[str, int] = {
    "codex": 3,
    "claude": 2,
    "agy": 2,
}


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


def default_fleet_config_path() -> Path:
    home = _validated_home()
    config_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if config_home and "\x00" not in config_home and ".." not in config_home.replace("\\", "/").split("/"):
        if not (config_home.startswith("~") and not (config_home == "~" or config_home.startswith("~/"))):
            exp = _norm_path(_expand_home(config_home, home))
            if exp.startswith("/"):
                return Path(exp) / "skills-ii" / "fleet.json"
    return Path(home) / ".config" / "skills-ii" / "fleet.json"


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


def detect_providers(extra_bin_dirs: Sequence[Path] | None = None) -> dict[str, dict[str, Any]]:
    """Detect installed provider CLIs across PATH + extra_bin_dirs, recording installed flag and detected binary path."""
    search_path = _build_search_path(extra_bin_dirs)

    detected: dict[str, dict[str, Any]] = {}
    for name in PROVIDER_NAMES:
        found = shutil.which(name, path=search_path) if search_path else None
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
    norm = posixpath.normpath(path_text.replace("\\", "/"))
    return "/" + norm.lstrip("/") if norm.startswith("//") else norm


def _is_under_dir(candidate: str, base_dir: str) -> bool:
    base = _norm_path(base_dir).rstrip("/")
    cand = _norm_path(candidate)
    return bool(base) and (cand == base or cand.startswith(base + "/"))


def _expand_home(raw: str, home: str) -> str:
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return f"{home.rstrip('/')}/{raw[2:]}"
    return raw


def _env_abs_paths(keys: Sequence[str], home: str) -> list[str]:
    out: list[str] = []
    for key in keys:
        val = os.environ.get(key, "").strip()
        if not val or "\x00" in val or ".." in val.replace("\\", "/").split("/"):
            continue
        expanded = _norm_path(_expand_home(val, home))
        if expanded.startswith("/") and expanded not in out:
            out.append(expanded)
    return out


def _expand_variants(roots: Sequence[str]) -> list[str]:
    out: list[str] = []
    for root in roots:
        norm = _norm_path(root)
        if norm not in out:
            out.append(norm)
        try:
            p = Path(norm)
            if p.exists():
                real = _norm_path(str(p.resolve()))
                if real not in out:
                    out.append(real)
        except OSError:
            pass
    return out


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
    roots: list[str] = list(_TMP_ROOTS)
    roots.extend(_env_abs_paths(("TMPDIR", "TMP", "TEMP"), home))
    cfg_bases = _env_abs_paths(("XDG_CONFIG_HOME",), home) or [f"{home}/.config"]
    state_bases = _env_abs_paths(("XDG_STATE_HOME",), home) or [f"{home}/.local/state"]
    for ns in _CHIEF_NAMESPACES:
        for base in (*cfg_bases, *state_bases, f"{home}/.config", f"{home}/.local/state"):
            roots.append(f"{base}/{ns}")
    for gemini_root in _gemini_roots(home):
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
    search_path = _build_search_path(extra_bin_dirs)
    node_found = shutil.which("node", path=search_path) is not None if search_path else False
    forbidden = _forbidden_track_work_roots()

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
    raw = os.fspath(path)
    if "\x00" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise ValueError(f"Refusing parent traversal/NUL in {label}: {path}")
    if raw.startswith("~") and not (raw == "~" or raw.startswith("~/")):
        raise ValueError(f"Refusing unsupported tilde user expansion in {label}: {path}")
    expanded = _expand_home(raw, _validated_home()) if (raw == "~" or raw.startswith("~/")) else raw
    return Path(os.path.abspath(expanded))


def _has_unsafe_symlink(path: Path) -> bool:
    abs_path = Path(os.path.abspath(os.fspath(path)))
    for cur in list(reversed(abs_path.parents)) + [abs_path]:
        try:
            if cur.is_symlink():
                if (
                    cur != abs_path
                    and sys.platform == "darwin"
                    and cur in _redact._DARWIN_SYSTEM_SYMLINKS
                    and os.lstat(cur).st_uid == 0
                ):
                    continue
                return True
            if cur != abs_path and cur.exists() and not cur.is_dir():
                return True
        except OSError:
            return True
    return False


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
        public_summary = {"status": summary["status"], "providers": {}}
        providers = summary["fleet"].get("providers")
        for name, info in summary["providers"].items():
            configured = providers.get(name) if isinstance(providers, dict) else None
            binary = configured.get("binary") if isinstance(configured, dict) else None
            public_summary["providers"][name] = {
                "installed": info["installed"],
                "configured_binary_found": (
                    isinstance(binary, str)
                    and bool(binary)
                    and "\x00" not in binary
                    and shutil.which(binary) is not None
                ),
            }
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2
    sys.stdout.write(json.dumps(public_summary, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
