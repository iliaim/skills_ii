#!/usr/bin/env python3
"""Blob-safe trusted orchestration config resolver and maker-checker convergence evaluator."""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

PROTECTED_DIR_PREFIXES: tuple[str, ...] = (
    ".claude-plugin/",
    ".codex-plugin/",
    ".agents/plugins/",
    ".github/workflows/",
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
    }
)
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


def _is_strict_int(value: Any) -> bool:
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


def _validate_repo_root(repo_root: Path) -> Path:
    if ".." in repo_root.parts:
        raise GateCheckError(f"Refusing parent traversal '..' in --repo-root: {repo_root}")
    if repo_root.is_symlink():
        raise GateCheckError(f"Refusing symlink for --repo-root: {repo_root}")
    abs_root = Path(os.path.abspath(os.fspath(repo_root)))
    if abs_root.is_symlink():
        raise GateCheckError(f"Refusing symlink for --repo-root: {abs_root}")
    try:
        st = os.lstat(abs_root)
    except OSError as exc:
        raise GateCheckError(f"--repo-root does not exist: {abs_root}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise GateCheckError(f"--repo-root is not a directory: {abs_root}")
    return abs_root


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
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
                    if not all(isinstance(item, str) and item != "" for item in value):
                        raise GateCheckError(
                            f"Field {full_key!r} argv elements must all be non-empty strings"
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
    if agents_dir.is_symlink():
        raise GateCheckError("Refusing symlinked .agents directory")
    if cfg_path.is_symlink():
        raise GateCheckError("Refusing symlinked uncommitted .agents/orchestration.json")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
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
    return parsed


def is_protected_path(rel_path: str) -> bool:
    """Return True if a repo-relative path touches any owner-reserved config/plugin/guard surface."""
    norm = rel_path.replace("\\", "/").lstrip("/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm_lower = norm.lower()
    if norm_lower in _PROTECTED_EXACT_LOWER:
        return True
    if any(norm_lower.startswith(prefix) for prefix in _PROTECTED_DIR_LOWER):
        return True
    if any(norm_lower.startswith(prefix) for prefix in _PROTECTED_PATH_LOWER):
        return True
    return False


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

    # Step 1: verify base-ref commit
    base_sha = _rev_parse_commit(repo_path, base_ref, "--base-ref")

    # Step 2: ls-tree -z asserting 100644/100755 (reject 120000 symlinks)
    ls_proc = _run_git(repo_path, ["ls-tree", "-z", base_sha, "--", _CONFIG_REL_PATH])
    if ls_proc.returncode != 0:
        err = ls_proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateCheckError(f"git ls-tree failed: {err}")
    entry = _parse_ls_tree_single(ls_proc.stdout, _CONFIG_REL_PATH)

    config_data: dict[str, Any] | None
    source: str
    blob_sha: str | None = None
    git_mode: str | None = None

    if entry is not None:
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
        config_data = parsed
        source = "git-blob"
    else:
        # Step 4a: declarative-only uncommitted fallback
        uncommitted = _read_uncommitted_declarative_config(repo_path)
        if uncommitted is not None:
            config_data = uncommitted
            source = "uncommitted-declarative"
        else:
            config_data = None
            source = "absent"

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
        result.update(
            {
                "prBaseCommit": pr_base_sha,
                "prHeadCommit": pr_head_sha,
                "headShaMatches": head_sha_matches,
                "ownerReservedTouched": owner_reserved_touched,
                "touchedProtectedPaths": touched,
                "autoMergeAllowed": (not owner_reserved_touched) and head_sha_matches,
            }
        )
    elif expected_head_sha is not None:
        exp = _validate_sha(expected_head_sha, "--expected-head-sha")
        result["headShaMatches"] = base_sha == exp

    return result


def evaluate_convergence(payload: Any) -> dict[str, Any]:
    """Deterministically evaluate maker-checker monotonic convergence."""
    if not isinstance(payload, dict):
        raise GateCheckError("Convergence input must be a JSON object")

    rounds = payload.get("rounds")
    if not isinstance(rounds, list) or len(rounds) == 0:
        raise GateCheckError("'rounds' must be a non-empty list")

    max_total_rounds = payload.get("maxTotalRounds", 5)
    if not _is_strict_int(max_total_rounds) or max_total_rounds < 1:
        raise GateCheckError("'maxTotalRounds' must be an integer >= 1")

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

    curr = validated_rounds[-1]
    k = curr["round"]
    b_k = curr["blockingCount"]
    r_k = curr["regressedCount"]
    o_k = curr["newOutOfScopeBlockingCount"]
    f_k = curr["failingTestsCount"]

    if k > max_total_rounds:
        return {
            "decision": "stop_and_escalate",
            "round": k,
            "maxTotalRounds": max_total_rounds,
            "reasons": ["max_total_rounds_reached"],
        }

    if b_k == 0 and f_k == 0 and r_k == 0 and o_k == 0:
        return {
            "decision": "approve",
            "round": k,
            "maxTotalRounds": max_total_rounds,
            "reasons": [],
        }

    reasons: list[str] = []
    if k == 1:
        if r_k > 0:
            reasons.append("regression_detected")
        if o_k > 0:
            reasons.append("out_of_scope_blocking")
        if k >= max_total_rounds:
            reasons.append("max_total_rounds_reached")
    else:
        prev = validated_rounds[-2]
        test_fix_progress = (
            b_k == 0
            and prev["blockingCount"] == 0
            and f_k < prev["failingTestsCount"]
        )
        if not (b_k < prev["blockingCount"] or test_fix_progress):
            reasons.append("non_decreasing_blocking")
        if r_k > 0:
            reasons.append("regression_detected")
        if o_k > 0:
            reasons.append("out_of_scope_blocking")
        if f_k > prev["failingTestsCount"]:
            reasons.append("test_failures_increased")
        if k >= max_total_rounds:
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
        if ".." in path.parts:
            raise GateCheckError(f"Refusing parent traversal '..' in --input: {path}")
        abs_path = Path(os.path.abspath(os.fspath(path)))
        if abs_path.is_symlink():
            raise GateCheckError(f"Refusing symlink for --input: {abs_path}")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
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

    p_conv = subparsers.add_parser("convergence", help="Evaluate maker-checker monotonic convergence.")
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
