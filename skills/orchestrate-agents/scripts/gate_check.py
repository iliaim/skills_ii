#!/usr/bin/env python3
"""Blob-safe trusted orchestration config resolver and maker-checker convergence evaluator."""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
try:
    import pwd
except ImportError:  # pragma: no cover - non-POSIX
    pwd = None  # type: ignore[assignment]
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, TypeGuard

PROTECTED_DIR_PREFIXES: tuple[str, ...] = (
    ".claude-plugin/",
    ".codex-plugin/",
    ".agents/plugins/",
    ".github/workflows/",
    ".github/actions/",
    ".claude/",
    ".codex/",
    ".gemini/",
    "skills/chief-of-staff/scripts/",
    ".agents/skills/chief-of-staff/scripts/",
    "skills/track-work/",
    ".agents/skills/track-work/",
)
PROTECTED_PATH_PREFIXES: tuple[str, ...] = (
    ".agents/orchestration",
    "skills/chief-of-staff/scripts/chief_guard",
)
PROTECTED_EXACT_PATHS: frozenset[str] = frozenset(
    {
        ".agents/hooks.json",
        "hooks.json",
        "plugin.json",
        ".mcp.json",
        ".github/CODEOWNERS",
        ".gitattributes",
        ".gitmodules",
        "skills/agent-communication/scripts/run_behavioral_evals.py",
        ".agents/skills/agent-communication/scripts/run_behavioral_evals.py",
        "skills/agent-communication/scripts/run_paired_evals.py",
        ".agents/skills/agent-communication/scripts/run_paired_evals.py",
        "skills/agent-session-investigation/scripts/inspect_jsonl.py",
        ".agents/skills/agent-session-investigation/scripts/inspect_jsonl.py",
        "skills/chief-of-staff/assets/briefing-template.html",
        ".agents/skills/chief-of-staff/assets/briefing-template.html",
        "skills/dispatch-workers/scripts/safe_exec.py",
        ".agents/skills/dispatch-workers/scripts/safe_exec.py",
        "skills/orchestrate-agents/scripts/gate_check.py",
        ".agents/skills/orchestrate-agents/scripts/gate_check.py",
        "scripts/install.py",
        "scripts/sync_manifests.py",
    }
)
_DARWIN_SYS_LINKS = frozenset({Path("/tmp"), Path("/var"), Path("/etc")})  # nosec B108
_PROTECTED_DIR_LOWER: tuple[str, ...] = tuple(p.lower() for p in PROTECTED_DIR_PREFIXES)
_PROTECTED_PATH_LOWER: tuple[str, ...] = tuple(p.lower() for p in PROTECTED_PATH_PREFIXES)
_PROTECTED_EXACT_LOWER: frozenset[str] = frozenset(p.lower() for p in PROTECTED_EXACT_PATHS)
ALLOWED_GIT_FILE_MODES: frozenset[str] = frozenset({"100644", "100755"})
_CONFIG_REL_PATH = ".agents/orchestration.json"
_REF_FORBIDDEN_RE = re.compile(r"[\s\x00]")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_ROUND_COUNT_FIELDS: tuple[str, ...] = (
    "blockingCount",
    "regressedCount",
    "newOutOfScopeBlockingCount",
    "failingTestsCount",
)


class GateCheckError(ValueError):
    """Fail-closed validation or git error resulting in exit code 2."""


def _is_strict_int(value: Any) -> TypeGuard[int]:
    return type(value) is int


def _validate_ref(ref: str, label: str) -> str:
    if not isinstance(ref, str) or not ref.strip():
        raise GateCheckError(f"{label} must be a non-empty string")
    cleaned = ref.strip()
    if cleaned.startswith("-") or _REF_FORBIDDEN_RE.search(cleaned):
        raise GateCheckError(f"Unsafe or malformed {label}: {cleaned!r}")
    return cleaned


def _validate_sha(sha: str, label: str) -> str:
    cleaned = _validate_ref(sha, label)
    if not _HEX_SHA_RE.match(cleaned):
        raise GateCheckError(f"Invalid hex SHA for {label}: {cleaned!r}")
    return cleaned.lower()


def _has_unsafe_symlink(path: Path) -> bool:
    abs_path = Path(os.path.abspath(os.fspath(path)))
    for cur in list(reversed(abs_path.parents)) + [abs_path]:
        try:
            if cur.is_symlink():
                if cur != abs_path and sys.platform == "darwin" and cur in _DARWIN_SYS_LINKS and os.lstat(cur).st_uid == 0:
                    continue
                return True
            if cur != abs_path and cur.exists() and not cur.is_dir():
                return True
        except OSError:
            return True
    return False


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


def _expand_path_checked(path: Path, label: str) -> Path:
    raw = os.fspath(path)
    if "\x00" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise GateCheckError(f"Refusing parent traversal/NUL in {label}: {path}")
    if raw.startswith("~") and not (raw == "~" or raw.startswith("~/")):
        raise GateCheckError(f"Refusing unsupported tilde user expansion in {label}: {path}")
    if raw == "~" or raw.startswith("~/"):
        home = _validated_home()
        expanded = home if raw == "~" else f"{home.rstrip('/')}/{raw[2:]}"
    else:
        expanded = raw
    return Path(os.path.abspath(expanded))


def _validate_repo_root(repo_root: Path) -> Path:
    abs_root = _expand_path_checked(repo_root, "--repo-root")
    if repo_root.is_symlink() or abs_root.is_symlink():
        raise GateCheckError(f"Refusing symlink for --repo-root: {repo_root}")
    if _has_unsafe_symlink(abs_root):
        raise GateCheckError(f"Refusing symlink in --repo-root or parent directory: {abs_root}")
    try:
        st = os.lstat(abs_root)
    except OSError as exc:
        raise GateCheckError(f"--repo-root does not exist: {abs_root}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise GateCheckError(f"--repo-root is not a directory: {abs_root}")
    return abs_root


_GIT_SCRUB_ENV_VARS: tuple[str, ...] = (
    "NODE_OPTIONS", "NODE_PATH", "PYTHONSTARTUP", "PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE",
    "LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "BASH_ENV", "ENV", "GIT_SSH_COMMAND",
    "GIT_SSH", "GIT_ASKPASS", "GIT_PROXY_COMMAND", "GIT_TEMPLATE_DIR",
    "GIT_PAGER", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR",
    "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_EXTERNAL_DIFF",
    "GIT_EXEC_PATH", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_REPLACE_REF_BASE", "GIT_GRAFT_FILE",
)
_GIT_CONFIG_KV_RE = re.compile(r"^GIT_CONFIG_(?:KEY|VALUE)_\d+$")


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in _GIT_SCRUB_ENV_VARS and not _GIT_CONFIG_KV_RE.fullmatch(k)
    }
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            shell=False,
            timeout=15.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GateCheckError(f"git command failed: {exc}") from exc


def _rev_parse_commit(repo_root: Path, ref: str, label: str) -> str:
    safe_ref = _validate_ref(ref, label)
    proc = _run_git(repo_root, ["rev-parse", "--verify", "--end-of-options", f"{safe_ref}^{{commit}}"])
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateCheckError(f"Failed to verify {label} {safe_ref!r}: {err}")
    sha = proc.stdout.decode("utf-8", errors="replace").strip()
    if not _HEX_SHA_RE.match(sha):
        raise GateCheckError(f"Unexpected rev-parse output for {label}: {sha!r}")
    return sha.lower()


def _validate_command_fields(obj: Any, path_prefix: str = "", *, require_declarative: bool = False) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            full_key = f"{path_prefix}.{key}" if path_prefix else str(key)
            if isinstance(key, str) and (key == "commandPrefix" or key.endswith("Command")):
                is_prefix = key == "commandPrefix"
                if value is not None:
                    if not isinstance(value, list):
                        raise GateCheckError(
                            f"Field {full_key!r} must be null or list[str] argv array, got {type(value).__name__}"
                        )
                    if not is_prefix and len(value) == 0:
                        raise GateCheckError(
                            f"Field {full_key!r} must be null or a non-empty list[str] argv array"
                        )
                    if not all(isinstance(item, str) and item != "" and "\x00" not in item for item in value):
                        raise GateCheckError(
                            f"Field {full_key!r} argv elements must all be non-empty strings without NUL bytes"
                        )
                if require_declarative:
                    if is_prefix and value not in (None, []):
                        raise GateCheckError(
                            f"Uncommitted config cannot specify executable {full_key!r}"
                        )
                    if not is_prefix and value is not None:
                        raise GateCheckError(
                            f"Uncommitted config cannot specify executable {full_key!r}"
                        )
            else:
                _validate_command_fields(value, full_key, require_declarative=require_declarative)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _validate_command_fields(item, f"{path_prefix}[{idx}]", require_declarative=require_declarative)


def _parse_ls_tree_single(raw: bytes, expected_path: str) -> tuple[str, str, str] | None:
    entries = [chunk for chunk in raw.split(b"\x00") if chunk]
    if not entries:
        return None
    if len(entries) != 1:
        raise GateCheckError(f"Expected single ls-tree entry for {expected_path}, got {len(entries)}")
    meta_bytes, sep, path_bytes = entries[0].partition(b"\t")
    if not sep:
        raise GateCheckError("Malformed git ls-tree output")
    rel_path = path_bytes.decode("utf-8", errors="replace")
    if rel_path != expected_path:
        raise GateCheckError(f"Unexpected ls-tree path {rel_path!r} != {expected_path!r}")
    parts = meta_bytes.decode("ascii", errors="replace").split()
    if len(parts) != 3:
        raise GateCheckError(f"Malformed git ls-tree metadata: {meta_bytes!r}")
    return parts[0], parts[1], parts[2]


def _read_uncommitted_declarative_config(repo_root: Path) -> dict[str, Any] | None:
    agents_dir = repo_root / ".agents"
    cfg_path = agents_dir / "orchestration.json"
    if agents_dir.is_symlink() or _has_unsafe_symlink(cfg_path):
        raise GateCheckError("Refusing symlinked .agents directory or uncommitted .agents/orchestration.json")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(cfg_path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if cfg_path.is_symlink():
            raise GateCheckError("Refusing symlinked uncommitted .agents/orchestration.json") from exc
        raise GateCheckError(f"Unable to open uncommitted config safely: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise GateCheckError("Uncommitted .agents/orchestration.json must be a regular file")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            raw_text = handle.read()
    finally:
        if fd != -1:
            os.close(fd)
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise GateCheckError(f"Invalid JSON in uncommitted .agents/orchestration.json: {exc}") from exc
    if not isinstance(parsed, dict):
        raise GateCheckError("Uncommitted .agents/orchestration.json must contain a JSON object")
    _validate_command_fields(parsed, "orchestration", require_declarative=True)
    review_cfg = parsed.get("review")
    if review_cfg is not None and not isinstance(review_cfg, dict):
        raise GateCheckError("Uncommitted config review section must be a JSON object")
    if isinstance(review_cfg, dict) and "makerChecker" in review_cfg and review_cfg.get("makerChecker") is not True:
        raise GateCheckError("Uncommitted config cannot disable review.makerChecker")
    merge_cfg = parsed.get("merge")
    if merge_cfg is not None and not isinstance(merge_cfg, dict):
        raise GateCheckError("Uncommitted config merge section must be a JSON object")
    if isinstance(merge_cfg, dict):
        if "matchHeadCommit" in merge_cfg and merge_cfg.get("matchHeadCommit") is not True:
            raise GateCheckError("Uncommitted config cannot disable merge.matchHeadCommit")
        if merge_cfg.get("autoMergeEnvFlag") is not None:
            raise GateCheckError("Uncommitted config cannot set merge.autoMergeEnvFlag")
    return parsed


def is_protected_path(rel_path: str) -> bool:
    """Return True if a repo-relative path touches any owner-reserved config/plugin/guard surface."""
    cleaned = rel_path.replace("\\", "/").lstrip("/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned:
        return False
    norm = posixpath.normpath(cleaned)
    if norm in ("", "."):
        return False
    norm_lower = norm.lower()
    if norm_lower == ".gitattributes" or norm_lower.endswith("/.gitattributes"):
        return True
    if any(norm_lower == p.rstrip("/") or norm_lower.startswith(p) or p.startswith(norm_lower + "/") for p in _PROTECTED_DIR_LOWER):
        return True
    if any(norm_lower.startswith(p) or p.rstrip("/").startswith(norm_lower + "/") for p in _PROTECTED_PATH_LOWER):
        return True
    if any(norm_lower == p or p.startswith(norm_lower + "/") for p in _PROTECTED_EXACT_LOWER):
        return True
    return False


def _resolve_trusted_config(
    repo_path: Path,
    base_sha: str,
) -> tuple[dict[str, Any] | None, str, str | None, str | None]:
    """Resolve .agents/orchestration.json safely from a git blob or declarative uncommitted fallback."""
    # Step 2: ls-tree -z asserting 100644/100755 (reject 120000 symlinks)
    ls_proc = _run_git(repo_path, ["ls-tree", "-z", base_sha, "--", _CONFIG_REL_PATH])
    if ls_proc.returncode != 0:
        err = ls_proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateCheckError(f"git ls-tree failed: {err}")
    entry = _parse_ls_tree_single(ls_proc.stdout, _CONFIG_REL_PATH)

    if entry is None:
        # Step 4a: declarative-only uncommitted fallback
        uncommitted = _read_uncommitted_declarative_config(repo_path)
        if uncommitted is not None:
            return uncommitted, "uncommitted-declarative", None, None
        return None, "absent", None, None

    git_mode, obj_type, blob_sha = entry
    if git_mode == "120000":
        raise GateCheckError(f"Refusing git symlink (mode 120000) for {_CONFIG_REL_PATH}")
    if git_mode not in ALLOWED_GIT_FILE_MODES or obj_type != "blob":
        raise GateCheckError(
            f"Refusing unexpected git tree entry mode={git_mode!r} type={obj_type!r} for {_CONFIG_REL_PATH}"
        )
    # Step 3: read blob bytes directly via git cat-file blob <sha>
    cat_proc = _run_git(repo_path, ["cat-file", "blob", blob_sha])
    if cat_proc.returncode != 0:
        err = cat_proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateCheckError(f"git cat-file blob failed: {err}")
    try:
        parsed = json.loads(cat_proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateCheckError(f"Invalid JSON in trusted blob {_CONFIG_REL_PATH}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise GateCheckError(f"Trusted blob {_CONFIG_REL_PATH} must contain a JSON object")
    _validate_command_fields(parsed, "orchestration", require_declarative=False)
    return parsed, "git-blob", git_mode, blob_sha


def _check_pr_diff(
    repo_path: Path,
    pr_base: str,
    pr_head: str,
    expected_head_sha: str | None,
) -> dict[str, Any]:
    """Verify exact PR HEAD SHA (when given) and check whether any protected paths were touched."""
    pr_base_sha = _rev_parse_commit(repo_path, pr_base, "--pr-base")
    pr_head_sha = _rev_parse_commit(repo_path, pr_head, "--pr-head")
    head_sha_matches = True
    if expected_head_sha is not None:
        exp = _validate_sha(expected_head_sha, "--expected-head-sha")
        head_sha_matches = pr_head_sha == exp

    diff_proc = _run_git(
        repo_path,
        ["diff", "--no-renames", "--name-only", "-z", f"{pr_base_sha}...{pr_head_sha}"],
    )
    if diff_proc.returncode != 0:
        err = diff_proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateCheckError(f"git diff failed (fail closed): {err}")

    changed_paths = [
        chunk.decode("utf-8", errors="replace")
        for chunk in diff_proc.stdout.split(b"\x00")
        if chunk
    ]
    touched = sorted({p for p in changed_paths if is_protected_path(p)})
    owner_reserved_touched = bool(touched)
    return {
        "prBaseCommit": pr_base_sha,
        "prHeadCommit": pr_head_sha,
        "headShaMatches": head_sha_matches,
        "ownerReservedTouched": owner_reserved_touched,
        "touchedProtectedPaths": touched,
        "autoMergeAllowed": (not owner_reserved_touched) and head_sha_matches,
    }


def check_config(
    repo_root: Path,
    *,
    base_ref: str = "HEAD",
    pr_base: str | None = None,
    pr_head: str | None = None,
    expected_head_sha: str | None = None,
) -> dict[str, Any]:
    """Run 4-step blob-safe trusted config resolution and optional exact-SHA/owner-reserved PR check."""
    repo_path = _validate_repo_root(repo_root)
    top_proc = _run_git(repo_path, ["rev-parse", "--show-toplevel"])
    if top_proc.returncode != 0:
        err = top_proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateCheckError(f"Failed to verify git top-level for --repo-root: {err}")
    toplevel = Path(top_proc.stdout.decode("utf-8", errors="replace").strip()).resolve()
    if toplevel != repo_path.resolve():
        raise GateCheckError(f"--repo-root must be the git repository root ({toplevel}), got {repo_path}")

    # Step 1: verify base-ref commit
    base_sha = _rev_parse_commit(repo_path, base_ref, "--base-ref")
    config_data, source, git_mode, blob_sha = _resolve_trusted_config(repo_path, base_sha)

    result: dict[str, Any] = {
        "status": "ok",
        "baseRef": base_ref,
        "baseCommit": base_sha,
        "source": source,
        "gitMode": git_mode,
        "blobSha": blob_sha,
        "config": config_data,
    }

    # Step 4b: exact HEAD SHA & owner-reserved PR diff check
    if (pr_base is None) != (pr_head is None):
        raise GateCheckError("--pr-base and --pr-head must be provided together")

    if pr_base is not None and pr_head is not None:
        result.update(_check_pr_diff(repo_path, pr_base, pr_head, expected_head_sha))
    elif expected_head_sha is not None:
        exp = _validate_sha(expected_head_sha, "--expected-head-sha")
        result["headShaMatches"] = base_sha == exp

    return result


def _parse_convergence_rounds(payload: Any) -> tuple[int, list[dict[str, int]]]:
    """Validate convergence payload round limits and sequential integer round records."""
    if not isinstance(payload, dict):
        raise GateCheckError("Convergence input must be a JSON object")

    rounds = payload.get("rounds")
    if not isinstance(rounds, list) or len(rounds) == 0:
        raise GateCheckError("'rounds' must be a non-empty list")

    max_total: int | None = None
    max_repair: int | None = None
    if "maxTotalRounds" in payload:
        raw_total = payload["maxTotalRounds"]
        if not _is_strict_int(raw_total) or raw_total < 1:
            raise GateCheckError("'maxTotalRounds' must be an integer >= 1")
        max_total = raw_total
    if "maxRepairRounds" in payload:
        raw_repair = payload["maxRepairRounds"]
        if not _is_strict_int(raw_repair) or raw_repair < 1:
            raise GateCheckError("'maxRepairRounds' must be an integer >= 1")
        max_repair = raw_repair
    if max_total is not None:
        max_total_rounds = max_total
    elif max_repair is not None:
        max_total_rounds = max_repair
    else:
        max_total_rounds = 5

    validated_rounds: list[dict[str, int]] = []
    for idx, entry in enumerate(rounds):
        if not isinstance(entry, dict):
            raise GateCheckError(f"rounds[{idx}] must be an object")
        round_num = entry.get("round")
        if not _is_strict_int(round_num) or round_num != idx + 1:
            raise GateCheckError(
                f"rounds[{idx}].round must be strictly sequential integer {idx + 1}, got {round_num!r}"
            )
        rec: dict[str, int] = {"round": round_num}
        for field in _ROUND_COUNT_FIELDS:
            val = entry.get(field)
            if not _is_strict_int(val) or val < 0:
                raise GateCheckError(
                    f"rounds[{idx}].{field} must be a non-negative integer, got {val!r}"
                )
            rec[field] = val
        validated_rounds.append(rec)
    return max_total_rounds, validated_rounds


def evaluate_convergence(payload: Any) -> dict[str, Any]:
    """Deterministically evaluate maker-checker monotonic convergence."""
    max_total_rounds, validated_rounds = _parse_convergence_rounds(payload)
    curr = validated_rounds[-1]
    k = curr["round"]

    if k > max_total_rounds:
        return {
            "decision": "stop_and_escalate",
            "round": k,
            "maxTotalRounds": max_total_rounds,
            "reasons": ["max_total_rounds_reached"],
        }

    reasons: list[str] = []
    for idx, rec in enumerate(validated_rounds):
        rk = rec["round"]
        b_i = rec["blockingCount"]
        r_i = rec["regressedCount"]
        o_i = rec["newOutOfScopeBlockingCount"]
        f_i = rec["failingTestsCount"]
        if r_i > 0 and "regression_detected" not in reasons:
            reasons.append("regression_detected")
        if o_i > 0 and "out_of_scope_blocking" not in reasons:
            reasons.append("out_of_scope_blocking")
        if idx > 0:
            prev = validated_rounds[idx - 1]
            prev_clean = (
                prev["blockingCount"] == 0
                and prev["failingTestsCount"] == 0
                and prev["regressedCount"] == 0
                and prev["newOutOfScopeBlockingCount"] == 0
            )
            test_fix_progress = (
                b_i == 0
                and prev["blockingCount"] == 0
                and f_i < prev["failingTestsCount"]
            )
            if prev_clean and (b_i > 0 or f_i > 0):
                if "regression_detected" not in reasons:
                    reasons.append("regression_detected")
            elif not prev_clean and not (b_i < prev["blockingCount"] or test_fix_progress):
                if "non_decreasing_blocking" not in reasons:
                    reasons.append("non_decreasing_blocking")
            if f_i > prev["failingTestsCount"] and "test_failures_increased" not in reasons:
                reasons.append("test_failures_increased")
        if rk == k and b_i == 0 and f_i == 0 and r_i == 0 and o_i == 0 and not reasons:
            return {
                "decision": "approve",
                "round": k,
                "maxTotalRounds": max_total_rounds,
                "reasons": [],
            }

    if k >= max_total_rounds and "max_total_rounds_reached" not in reasons:
        reasons.append("max_total_rounds_reached")

    decision = "continue" if not reasons else "stop_and_escalate"
    return {
        "decision": decision,
        "round": k,
        "maxTotalRounds": max_total_rounds,
        "reasons": reasons,
    }


def _read_json_input(path: Path | None) -> Any:
    if path is None:
        raw = sys.stdin.read()
    else:
        abs_path = _expand_path_checked(path, "--input")
        if _has_unsafe_symlink(abs_path):
            raise GateCheckError(f"Refusing symlink for --input or parent directory: {abs_path}")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(abs_path, flags)
        except OSError as exc:
            raise GateCheckError(f"Unable to read --input {abs_path}: {exc}") from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise GateCheckError(f"Expected regular file for --input: {abs_path}")
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                raw = handle.read()
        finally:
            if fd != -1:
                os.close(fd)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GateCheckError(f"Invalid JSON input: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Blob-safe trusted config gate and deterministic maker-checker convergence evaluator."
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    p_cfg = subparsers.add_parser("config", help="Resolve trusted .agents/orchestration.json and inspect PR diff.")
    p_cfg.add_argument("--repo-root", type=Path, default=Path.cwd(), help="Repository root directory.")
    p_cfg.add_argument("--base-ref", type=str, default="HEAD", help="Trusted base git ref (default: HEAD).")
    p_cfg.add_argument("--pr-base", type=str, default=None, help="PR base git ref for diff check.")
    p_cfg.add_argument("--pr-head", type=str, default=None, help="PR head git ref for diff check.")
    p_cfg.add_argument("--expected-head-sha", type=str, default=None, help="Expected exact PR head commit SHA.")

    p_conv = subparsers.add_parser(
        "convergence",
        help='Evaluate maker-checker convergence. Input JSON: {"maxTotalRounds":5,"rounds":[{"round":1,"blockingCount":0,"regressedCount":0,"newOutOfScopeBlockingCount":0,"failingTestsCount":0}]}',
    )
    p_conv.add_argument("--input", type=Path, default=None, help="JSON input file (defaults to stdin).")

    args = parser.parse_args(argv)
    try:
        if args.subcommand == "config":
            res = check_config(
                args.repo_root,
                base_ref=args.base_ref,
                pr_base=args.pr_base,
                pr_head=args.pr_head,
                expected_head_sha=args.expected_head_sha,
            )
        else:
            payload = _read_json_input(args.input)
            res = evaluate_convergence(payload)
    except GateCheckError as exc:
        sys.stderr.write(json.dumps({"error": str(exc)}) + "\n")
        return 2
    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
