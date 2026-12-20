#!/usr/bin/env python3
"""Strictly non-Chief stdlib execution helper for repo-cmd and provider dispatch."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

SCRUB_ENV_VARS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "AGY_ADC_AUTH",
    "XAI_API_KEY",
    "SKILLS_II_ROLE",
)
ALLOWED_REPO_CMD_KEYS = frozenset({
    "tracker.readyCommand",
    "tracker.claimCommand",
    "tracker.closeCommand",
    "review.policyCommand",
    "merge.publishCommand",
})
_DARWIN_SYS_LINKS = frozenset({Path("/tmp"), Path("/var"), Path("/etc")})  # nosec B108
_BINARY_RE = re.compile(r"^(?:[A-Za-z0-9_][A-Za-z0-9._+-]*|/[A-Za-z0-9._/+:-]+)$")
_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]*$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
_REF_FORBIDDEN_RE = re.compile(r"[\s\x00]")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_EMPTY_MCP_JSON = '{"mcpServers":{}}'


class SafeExecError(ValueError):
    """Fail-closed validation error mapped to exit code 2."""


def _assert_not_chief(env: Mapping[str, str] | None = None) -> None:
    src = env if env is not None else os.environ
    if str(src.get("SKILLS_II_ROLE", "")).strip().lower() == "chief":
        raise SafeExecError("safe_exec.py is strictly forbidden in Chief of Staff sessions (SKILLS_II_ROLE=chief).")


def _scrubbed_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    clean = dict(env if env is not None else os.environ)
    for key in SCRUB_ENV_VARS:
        clean.pop(key, None)
    return clean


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


def _read_regular_nofollow(path: Path, label: str, *, require_0600: bool = False) -> str:
    raw = os.fspath(path)
    if ".." in Path(raw).parts or "\x00" in raw:
        raise SafeExecError(f"Refusing traversal/NUL in {label}: {raw}")
    expanded = Path(os.path.abspath(os.path.expanduser(raw)))
    if _has_unsafe_symlink(expanded):
        raise SafeExecError(f"Refusing symlink in {label} or parent directory: {expanded}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(expanded, flags)
    except OSError as exc:
        raise SafeExecError(f"Cannot safely open {label}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SafeExecError(f"{label} must be a regular file: {expanded}")
        if require_0600 and (st.st_mode & 0o177) != 0:
            raise SafeExecError(f"{label} permissions too loose (require <= 0600): {oct(st.st_mode & 0o777)}")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd != -1:
            os.close(fd)


def _read_orchestration_from_git(repo_root: Path, base_ref: str) -> dict[str, Any]:
    if not isinstance(base_ref, str) or not base_ref or base_ref.startswith("-") or _REF_FORBIDDEN_RE.search(base_ref):
        raise SafeExecError(f"Invalid --base-ref: {base_ref!r}")
    rev = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}"],
        shell=False, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
    )
    commit_sha = rev.stdout.strip()
    if rev.returncode != 0 or not _HEX_SHA_RE.fullmatch(commit_sha):
        raise SafeExecError(f"Unable to resolve trusted commit for --base-ref {base_ref!r}")
    ls = subprocess.run(
        ["git", "-C", str(repo_root), "ls-tree", "-z", commit_sha, "--", ".agents/orchestration.json"],
        shell=False, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
    )
    if ls.returncode != 0 or not ls.stdout:
        raise SafeExecError(f"Unable to locate .agents/orchestration.json at {base_ref!r}")
    entries = [chunk for chunk in ls.stdout.split("\x00") if chunk]
    if len(entries) != 1:
        raise SafeExecError(f"Expected single git entry for .agents/orchestration.json, got {len(entries)}")
    header, sep, rel_path = entries[0].partition("\t")
    if not sep or rel_path != ".agents/orchestration.json":
        raise SafeExecError(f"Unexpected git ls-tree entry for .agents/orchestration.json: {entries[0]!r}")
    parts = header.split()
    if len(parts) != 3 or parts[0] not in ("100644", "100755") or parts[1] != "blob":
        raise SafeExecError(f"Rejected non-regular git entry for .agents/orchestration.json: {header!r}")
    cat = subprocess.run(
        ["git", "-C", str(repo_root), "cat-file", "blob", parts[2]],
        shell=False, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
    )
    if cat.returncode != 0:
        raise SafeExecError("Failed to read orchestration.json blob from git.")
    try:
        parsed = json.loads(cat.stdout)
    except json.JSONDecodeError as exc:
        raise SafeExecError(f"Invalid JSON in .agents/orchestration.json blob: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SafeExecError(".agents/orchestration.json must be a JSON object.")
    return parsed


def _validate_argv_array(val: Any, label: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(val, list) or (not allow_empty and not val) or not all(isinstance(x, str) and x != "" for x in val):
        raise SafeExecError(f"{label} must be a {'list[str]' if allow_empty else 'non-empty list[str]'} argv array.")
    return list(val)


def _validate_binary(binary: Any, provider: str) -> str:
    if not isinstance(binary, str) or not _BINARY_RE.fullmatch(binary) or ".." in binary.split("/"):
        raise SafeExecError(f"Unsafe binary for provider {provider!r}: {binary!r}")
    return binary


def _load_fleet(fleet_arg: Path | None, *, required: bool) -> dict[str, Any]:
    path = fleet_arg if fleet_arg is not None else Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")) / "skills-ii" / "fleet.json"
    if fleet_arg is None and not os.path.lexists(os.path.expanduser(os.fspath(path))):
        if required:
            raise SafeExecError(f"Required fleet config missing: {path}")
        return {}
    raw = _read_regular_nofollow(path, "fleet.json", require_0600=True)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SafeExecError(f"Invalid JSON in fleet.json: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SafeExecError("fleet.json must contain a JSON object.")
    return parsed


def _pos_brief(brief: str) -> list[str]:
    return ["--", brief] if brief.startswith("-") else [brief]


def _build_provider_argv(
    provider: str, binary: str, role: str, profile: str | None, cwd_str: str, brief: str,
    *, strict_r0: bool, session_id: str | None,
) -> list[str]:
    if profile == "R1-curated":
        raise SafeExecError("Profile R1-curated is interactive-attended-only and refused by safe_exec.py.")
    if role == "lookup":
        if provider == "claude":
            return [binary, "-p", "--restricted", "--permission-mode", "plan", "--tools", "WebSearch,WebFetch", "--strict-mcp-config", "--mcp-config", _EMPTY_MCP_JSON, "--", brief]
        if provider == "codex":
            return [binary, "exec", "-C", cwd_str, "--skip-git-repo-check", "-s", "read-only", "--ephemeral", "-c", 'web_search="live"', "-c", "mcp_servers={}", *_pos_brief(brief)]
        raise SafeExecError(f"--role lookup supports only claude or codex, not {provider!r}.")
    if role == "reviewer":
        eff = profile or "R0"
        if eff in ("R0", "R0+split"):
            if provider == "claude":
                return [binary, "-p", "--restricted", "--permission-mode", "plan", "--disallowed-tools", "WebSearch,WebFetch", "--strict-mcp-config", "--mcp-config", _EMPTY_MCP_JSON, "--", brief]
            if provider == "codex":
                return [binary, "exec", "-C", cwd_str, "-s", "read-only", "--ephemeral", "-c", 'web_search="disabled"', "-c", "mcp_servers={}", *_pos_brief(brief)]
            if strict_r0:
                raise SafeExecError(f"--strict-r0 refuses soft-R0 provider {provider!r}; cross-dispatch to claude or codex.")
            if provider == "agy":
                return [binary, "--mode", "plan", "--sandbox", "--output-format", "stream-json", f"-p={brief}"]
            return [binary, "--permission-mode", "plan", "--disable-web-search", f"--single={brief}"]
        if eff == "R0-runtime":
            if provider == "claude":
                return [binary, "-p", "--permission-mode", "plan", "--disallowed-tools", "WebSearch,WebFetch", "--strict-mcp-config", "--mcp-config", _EMPTY_MCP_JSON, "--", brief]
            if provider == "agy" and not strict_r0:
                return [binary, "--mode", "plan", "--sandbox", "--output-format", "stream-json", f"-p={brief}"]
            raise SafeExecError(f"Profile R0-runtime is unsupported for {provider!r} (strict_r0={strict_r0}).")
        raise SafeExecError(f"Unsupported review profile: {eff!r}")
    if role == "worker":
        if provider == "claude":
            return [binary, "-p", "--permission-mode", "acceptEdits", "--strict-mcp-config", "--mcp-config", _EMPTY_MCP_JSON, "--", brief]
        if provider == "codex":
            return [binary, "exec", "--cd", cwd_str, "--sandbox", "workspace-write", *_pos_brief(brief)]
        if provider == "agy":
            return [binary, "--output-format", "stream-json", f"-p={brief}"]
        return [binary, f"--single={brief}"]
    if role == "resume":
        if not session_id or not _SESSION_ID_RE.fullmatch(session_id):
            raise SafeExecError("--role resume requires a valid --session-id.")
        if provider == "claude":
            return [binary, "-p", "--resume", session_id, *(["--", brief] if brief else [])]
        if provider == "codex":
            return [binary, "exec", "resume", session_id, *(_pos_brief(brief) if brief else [])]
        if provider == "agy":
            return [binary, "--conversation", session_id, *([f"-p={brief}"] if brief else [])]
        return [binary, "--resume", session_id, *([f"--single={brief}"] if brief else [])]
    raise SafeExecError(f"Unsupported role: {role!r}")


def _run_repo_cmd(args: argparse.Namespace) -> int:
    _assert_not_chief()
    if args.config_key not in ALLOWED_REPO_CMD_KEYS:
        raise SafeExecError(f"Disallowed --config-key: {args.config_key!r}")
    repo_root = Path(os.path.abspath(os.path.expanduser(os.fspath(args.repo_root))))
    if ".." in Path(args.repo_root).parts or _has_unsafe_symlink(repo_root) or not repo_root.is_dir():
        raise SafeExecError(f"Invalid or symlinked --repo-root: {args.repo_root}")
    cfg = _read_orchestration_from_git(repo_root, args.base_ref)
    runtime = cfg.get("runtime") if isinstance(cfg.get("runtime"), dict) else {}
    raw_prefix = runtime.get("commandPrefix")
    prefix = [] if raw_prefix is None else _validate_argv_array(raw_prefix, "runtime.commandPrefix", allow_empty=True)
    section, field = args.config_key.split(".", 1)
    sec_obj = cfg.get(section)
    if not isinstance(sec_obj, dict) or sec_obj.get(field) is None:
        raise SafeExecError(f"{args.config_key} is not configured in .agents/orchestration.json.")
    cmd = _validate_argv_array(sec_obj[field], args.config_key)
    argv = prefix + cmd + list(args.extra_arg or [])
    if args.dry_run:
        sys.stdout.write(json.dumps({"argv": argv, "cwd": str(repo_root), "scrubbed_env_vars": list(SCRUB_ENV_VARS)}) + "\n")
        return 0
    return subprocess.run(argv, shell=False, cwd=str(repo_root), stdin=subprocess.DEVNULL, env=_scrubbed_env(), check=False).returncode


def _run_dispatch(args: argparse.Namespace) -> int:
    _assert_not_chief()
    if args.profile == "R1-curated":
        raise SafeExecError("Profile R1-curated is interactive-attended-only and refused by safe_exec.py.")
    if args.host != "local" and args.ssh_host:
        raise SafeExecError("Specify either --host or --ssh-host, not both.")
    fleet = _load_fleet(args.fleet_config, required=(args.fleet_config is not None or args.host != "local"))
    providers = fleet.get("providers") if isinstance(fleet.get("providers"), dict) else {}
    prov_cfg = providers.get(args.provider) if isinstance(providers.get(args.provider), dict) else {}
    binary = _validate_binary(prov_cfg.get("binary", args.provider), args.provider)
    ssh_target: str | None = None
    if args.ssh_host:
        ssh_target = args.ssh_host
    elif args.host != "local":
        hosts = fleet.get("hosts") if isinstance(fleet.get("hosts"), dict) else {}
        hcfg = hosts.get(args.host)
        if not isinstance(hcfg, dict):
            raise SafeExecError(f"Unknown host in fleet.json: {args.host!r}")
        if hcfg.get("transport") == "ssh":
            ssh_target = str(hcfg.get("sshTarget") or hcfg.get("sshHost") or hcfg.get("host") or args.host)
        elif hcfg.get("transport") != "local":
            raise SafeExecError(f"Unsupported host transport: {hcfg.get('transport')!r}")
    if ssh_target is not None:
        if not _SSH_HOST_RE.fullmatch(ssh_target):
            raise SafeExecError(f"Unsafe SSH target: {ssh_target!r}")
        if args.role == "lookup":
            raise SafeExecError("--role lookup must run locally in an isolated 0700 temp directory.")
    settings_path: str | None = None
    if args.agy_settings is not None:
        if args.provider != "agy":
            raise SafeExecError("--agy-settings applies only to --provider agy.")
        raw_settings = os.fspath(args.agy_settings)
        if raw_settings.startswith("-") or "\x00" in raw_settings or ".." in Path(raw_settings).parts:
            raise SafeExecError(f"Unsafe --agy-settings path: {raw_settings!r}")
        if ssh_target is None:
            try:
                if not isinstance(json.loads(_read_regular_nofollow(args.agy_settings, "--agy-settings")), dict):
                    raise SafeExecError("--agy-settings must contain a JSON object.")
            except json.JSONDecodeError as exc:
                raise SafeExecError(f"Invalid JSON in --agy-settings: {exc}") from exc
            settings_path = os.path.abspath(os.path.expanduser(raw_settings))
        elif not raw_settings.startswith("/"):
            raise SafeExecError("Remote --agy-settings must be an absolute path on the target host.")
        else:
            settings_path = raw_settings
    if args.brief_file is not None:
        brief = _read_regular_nofollow(args.brief_file, "--brief-file")
    elif args.brief_stdin:
        brief = sys.stdin.read()
    elif args.role == "resume":
        brief = ""
    else:
        raise SafeExecError(f"--role {args.role} requires --brief-file or --brief-stdin.")

    def _exec_with_cwd(run_cwd: str) -> int:
        if ssh_target is None and args.provider == "agy" and args.role == "worker":
            hooks_raw = _read_regular_nofollow(Path(run_cwd) / ".agents" / "hooks.json", ".agents/hooks.json")
            try:
                if not isinstance(json.loads(hooks_raw), dict):
                    raise SafeExecError(".agents/hooks.json must be a JSON object.")
            except json.JSONDecodeError as exc:
                raise SafeExecError(f"Invalid .agents/hooks.json: {exc}") from exc
        inner = _build_provider_argv(
            args.provider, binary, args.role, args.profile, run_cwd, brief,
            strict_r0=args.strict_r0, session_id=args.session_id,
        )
        if settings_path is not None:
            inner = [inner[0], "--settings", settings_path, *inner[1:]]
        if ssh_target is not None:
            unset_cmd = "unset " + " ".join(SCRUB_ENV_VARS)
            quoted = " ".join(shlex.quote(tok) for tok in inner)
            hooks_guard = (
                "[ -f .agents/hooks.json ] && [ ! -L .agents/hooks.json ] && "
                if (args.provider == "agy" and args.role == "worker")
                else ""
            )
            remote = f"{unset_cmd} && cd -- {shlex.quote(run_cwd)} && {hooks_guard}{quoted}"
            argv = ["ssh", "-n", "-o", "BatchMode=yes", "--", ssh_target, remote]
            proc_cwd = None
        else:
            argv, proc_cwd = inner, run_cwd
        if args.dry_run:
            sys.stdout.write(json.dumps({
                "argv": argv, "cwd": run_cwd, "ssh": ssh_target is not None, "scrubbed_env_vars": list(SCRUB_ENV_VARS),
            }) + "\n")
            return 0
        return subprocess.run(argv, shell=False, cwd=proc_cwd, stdin=subprocess.DEVNULL, env=_scrubbed_env(), check=False).returncode

    if args.role == "lookup":
        with tempfile.TemporaryDirectory(prefix="skills-ii-lookup-") as tmp_dir:
            os.chmod(tmp_dir, 0o700)
            return _exec_with_cwd(tmp_dir)
    if not args.cwd:
        raise SafeExecError(f"--role {args.role} requires --cwd.")
    if args.cwd.startswith("-"):
        raise SafeExecError(f"Unsafe leading '-' in --cwd: {args.cwd!r}")
    if ssh_target is None:
        cwd_path = Path(os.path.abspath(os.path.expanduser(args.cwd)))
        if ".." in Path(args.cwd).parts or _has_unsafe_symlink(cwd_path) or not cwd_path.is_dir():
            raise SafeExecError(f"Invalid or symlinked --cwd: {args.cwd}")
        return _exec_with_cwd(str(cwd_path))
    if ".." in args.cwd.split("/") or "\x00" in args.cwd:
        raise SafeExecError(f"Unsafe remote --cwd: {args.cwd!r}")
    return _exec_with_cwd(args.cwd)


def main(argv: list[str] | None = None) -> int:
    try:
        _assert_not_chief()
        parser = argparse.ArgumentParser(description="Non-Chief safe execution helper (repo-cmd, dispatch).")
        sub = parser.add_subparsers(dest="subcommand", required=True)

        p_repo = sub.add_parser("repo-cmd", help="Run an argv command array from .agents/orchestration.json.")
        p_repo.add_argument("--repo-root", type=Path, required=True)
        p_repo.add_argument("--config-key", required=True)
        p_repo.add_argument("--base-ref", default="HEAD")
        p_repo.add_argument("--extra-arg", action="append", default=[])
        p_repo.add_argument("--dry-run", action="store_true")

        p_disp = sub.add_parser("dispatch", help="Launch or resume a provider worker, reviewer, or lookup subprocess.")
        p_disp.add_argument("--provider", choices=("codex", "claude", "agy", "grok"), required=True)
        p_disp.add_argument("--role", choices=("worker", "reviewer", "resume", "lookup"), required=True)
        p_disp.add_argument("--profile", choices=("R0", "R0+split", "R0-runtime", "R1-curated"), default=None)
        p_disp.add_argument("--cwd", default=None)
        brief_grp = p_disp.add_mutually_exclusive_group()
        brief_grp.add_argument("--brief-file", type=Path, default=None)
        brief_grp.add_argument("--brief-stdin", action="store_true")
        p_disp.add_argument("--session-id", default=None)
        p_disp.add_argument("--fleet-config", type=Path, default=None)
        p_disp.add_argument("--host", default="local")
        p_disp.add_argument("--ssh-host", default=None)
        p_disp.add_argument("--strict-r0", action="store_true")
        p_disp.add_argument("--agy-settings", type=Path, default=None,
                            help="agy only: session-only settings JSON file (e.g. a read-only permissions.allow list).")
        p_disp.add_argument("--dry-run", action="store_true")

        args = parser.parse_args(argv)
        return _run_repo_cmd(args) if args.subcommand == "repo-cmd" else _run_dispatch(args)
    except SafeExecError as exc:
        sys.stderr.write(f"safe_exec denied: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
