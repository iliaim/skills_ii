#!/usr/bin/env python3
"""Strictly non-Chief stdlib execution helper for repo-cmd and provider dispatch."""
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
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

SCRUB_ENV_VARS: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "AGY_ADC_AUTH",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "XAI_API_KEY",
    "NODE_OPTIONS",
    "NODE_PATH",
    "PYTHONSTARTUP",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONUSERBASE",
    "LD_PRELOAD",
    "DYLD_INSERT_LIBRARIES",
    "BASH_ENV",
    "ENV",
    "GIT_SSH_COMMAND",
    "GIT_SSH",
    "GIT_ASKPASS",
    "GIT_PROXY_COMMAND",
    "GIT_TEMPLATE_DIR",
    "GIT_PAGER",
    "GIT_EDITOR",
    "GIT_SEQUENCE_EDITOR",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "GIT_EXTERNAL_DIFF",
    "GIT_EXEC_PATH",
    "GIT_REPLACE_REF_BASE",
    "GIT_GRAFT_FILE",
    "SKILLS_II_ROLE",
)
_REMOTE_TRUSTED_BIN_DIRS = frozenset({
    "/bin",
    "/usr/bin",
    "/usr/local/bin",
    "/opt/homebrew/bin",
    "/opt/local/bin",
    "/snap/bin",
})
ALLOWED_REPO_CMD_KEYS = frozenset({
    "tracker.readyCommand",
    "tracker.claimCommand",
    "tracker.closeCommand",
    "review.policyCommand",
    "merge.publishCommand",
})
_DARWIN_SYS_LINKS = frozenset({Path("/tmp"), Path("/var"), Path("/etc")})  # nosec B108
_TMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")  # nosec B108
_PROVIDER_BINARIES = {"claude": "claude", "codex": "codex", "agy": "agy", "grok": "grok"}
_BINARY_RE = re.compile(r"^(?:[A-Za-z0-9_][A-Za-z0-9._+-]*|/[A-Za-z0-9._/+:-]+)$")
_SSH_HOST_RE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*@)?[A-Za-z0-9][A-Za-z0-9._:-]*$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
_REF_FORBIDDEN_RE = re.compile(r"[\s\x00]")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_EMPTY_MCP_JSON = '{"mcpServers":{}}'
_GIT_TIMEOUT_SECONDS = 15.0


class SafeExecError(ValueError):
    """Fail-closed validation error mapped to exit code 2."""


def _assert_not_chief(env: Mapping[str, str] | None = None) -> None:
    src = env if env is not None else os.environ
    if str(src.get("SKILLS_II_ROLE", "")).strip(" \t\n\r\v\f").lower() == "chief":
        raise SafeExecError("safe_exec.py is strictly forbidden in Chief of Staff sessions (SKILLS_II_ROLE=chief).")


_GIT_CONFIG_KV_RE = re.compile(r"^GIT_CONFIG_(?:KEY|VALUE)_\d+$")


def _scrubbed_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    clean = dict(env if env is not None else os.environ)
    for key in SCRUB_ENV_VARS:
        clean.pop(key, None)
    for key in [k for k in clean if _GIT_CONFIG_KV_RE.fullmatch(k)]:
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


def _sys_home() -> str:
    if pwd is not None:
        try:
            pw = pwd.getpwuid(os.getuid()).pw_dir
            if isinstance(pw, str) and pw and "\x00" not in pw and ".." not in pw.replace("\\", "/").split("/") and pw.startswith("/"):
                return _norm_path(pw).rstrip("/") or "/"
        except (KeyError, OSError):
            pass
    return "/"


def _expand_user_checked(raw: str, label: str) -> str:
    if "\x00" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise SafeExecError(f"Refusing traversal/NUL in {label}: {raw}")
    if raw.startswith("~") and not (raw == "~" or raw.startswith("~/")):
        raise SafeExecError(f"Refusing unsupported tilde user expansion in {label}: {raw}")
    if raw == "~" or raw.startswith("~/"):
        home = _validated_home()
        return home if raw == "~" else f"{home.rstrip('/')}/{raw[2:]}"
    return raw


def _read_regular_nofollow(path: Path, label: str, *, require_0600: bool = False) -> str:
    raw = os.fspath(path)
    expanded = Path(os.path.abspath(_expand_user_checked(raw, label)))
    if _has_unsafe_symlink(expanded):
        raise SafeExecError(f"Refusing symlink in {label} or parent directory: {expanded}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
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
    except UnicodeDecodeError as exc:
        raise SafeExecError(f"Invalid UTF-8 in {label}: {exc}") from exc
    finally:
        if fd != -1:
            os.close(fd)


_GIT_SCRUB_ENV_VARS: tuple[str, ...] = (
    "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_EXTERNAL_DIFF",
    "GIT_EXEC_PATH", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_REPLACE_REF_BASE", "GIT_GRAFT_FILE",
)


def _run_git_safe(argv: list[str]) -> subprocess.CompletedProcess[str]:
    env = _scrubbed_env()
    for key in _GIT_SCRUB_ENV_VARS:
        env.pop(key, None)
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    try:
        return subprocess.run(
            argv,
            shell=False, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            env=env, timeout=_GIT_TIMEOUT_SECONDS, check=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        raise SafeExecError(f"git command failed: {exc}") from exc


def _read_orchestration_from_git(repo_root: Path, base_ref: str) -> dict[str, Any]:
    if not isinstance(base_ref, str) or not base_ref or base_ref.startswith("-") or _REF_FORBIDDEN_RE.search(base_ref):
        raise SafeExecError(f"Invalid --base-ref: {base_ref!r}")
    git_base = ["git", "-C", str(repo_root), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
    top = _run_git_safe([*git_base, "rev-parse", "--show-toplevel"])
    if top.returncode != 0 or not top.stdout.strip():
        raise SafeExecError("Failed to verify git top-level for --repo-root.")
    if Path(top.stdout.strip()).resolve() != repo_root.resolve():
        raise SafeExecError(f"--repo-root must be the git repository root ({top.stdout.strip()}), got {repo_root}")
    rev = _run_git_safe([*git_base, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}"])
    commit_sha = rev.stdout.strip()
    if rev.returncode != 0 or not _HEX_SHA_RE.fullmatch(commit_sha):
        raise SafeExecError(f"Unable to resolve trusted commit for --base-ref {base_ref!r}")
    ls = _run_git_safe([*git_base, "ls-tree", "-z", commit_sha, "--", ".agents/orchestration.json"])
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
    cat = _run_git_safe([*git_base, "cat-file", "blob", parts[2]])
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
    if not isinstance(val, list) or (not allow_empty and not val) or not all(isinstance(x, str) and x != "" and "\x00" not in x for x in val):
        raise SafeExecError(f"{label} must be a {'list[str]' if allow_empty else 'non-empty list[str]'} argv array without NUL bytes.")
    return list(val)


def _norm_path(path_text: str) -> str:
    norm = posixpath.normpath(path_text.replace("\\", "/"))
    return "/" + norm.lstrip("/") if norm.startswith("//") else norm


def _validated_home(src: Mapping[str, str] | None = None) -> str:
    raw = (os.environ if src is None else src).get("HOME", "")
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and "\x00" not in stripped and ".." not in stripped.replace("\\", "/").split("/") and stripped.startswith("/"):
            return _norm_path(stripped).rstrip("/") or "/"
    return _sys_home()


def _env_abs_paths(src: Mapping[str, str], keys: Sequence[str], home: str) -> list[str]:
    out: list[str] = []
    for k in keys:
        v = src.get(k, "").strip()
        if not v or "\x00" in v or ".." in v.replace("\\", "/").split("/"):
            continue
        if v.startswith("~") and not (v == "~" or v.startswith("~/")):
            continue
        exp = home if v == "~" else (f"{home.rstrip('/')}/{v[2:]}" if v.startswith("~/") else v)
        norm = _norm_path(exp)
        if norm.startswith("/"):
            out.append(norm)
    return out


def _untrusted_binary_roots(env: Mapping[str, str] | None = None) -> list[str]:
    src = env if env is not None else os.environ
    home = _validated_home(src)
    homes = [home]
    real_home = _sys_home()
    if real_home and real_home != "/" and real_home not in homes:
        homes.append(real_home)
    roots = list(_TMP_ROOTS) + _env_abs_paths(src, ("TMPDIR", "TMP", "TEMP"), home)
    cfg_bases = [f"{h}/.config" for h in homes] + [f"{h}/.local/state" for h in homes] + _env_abs_paths(src, ("XDG_CONFIG_HOME", "XDG_STATE_HOME"), home)
    for base in cfg_bases:
        for ns in ("skills-ii", "chief-of-staff"):
            roots.append(f"{base}/{ns}")
    gemini_roots = [f"{h}/.gemini" for h in homes]
    for g in _env_abs_paths(src, ("AGY_GEMINI_ROOT", "GEMINI_ROOT", "GEMINI_HOME", "GEMINI_CLI_HOME"), home):
        gemini_roots.extend((g, f"{g}/.gemini"))
    for g in gemini_roots:
        for profile in ("antigravity", "antigravity-cli", "antigravity-ide"):
            roots.append(f"{g}/{profile}/brain")
    out: list[str] = []
    for r in roots:
        norm = _norm_path(r)
        if norm not in out:
            out.append(norm)
        try:
            if Path(norm).exists():
                real = _norm_path(str(Path(norm).resolve()))
                if real not in out:
                    out.append(real)
        except OSError:
            pass
    return out


def _validate_binary(
    binary: Any,
    provider: str,
    *,
    extra_untrusted_roots: Sequence[str] = (),
    remote: bool = False,
) -> str:
    if not isinstance(binary, str) or not _BINARY_RE.fullmatch(binary) or ".." in binary.split("/") or "\x00" in binary:
        raise SafeExecError(f"Unsafe binary for provider {provider!r}: {binary!r}")
    expected_name = _PROVIDER_BINARIES.get(provider)
    if expected_name is None or Path(binary).name != expected_name:
        raise SafeExecError(f"Binary basename for provider {provider!r} must equal {expected_name!r}, got {binary!r}")
    if "/" in binary:
        norm_bin = _norm_path(binary)
        bin_path = Path(norm_bin)
        if not remote and _has_unsafe_symlink(bin_path):
            raise SafeExecError(f"Refusing symlinked binary or parent dir: {binary!r}")
        untrusted = _untrusted_binary_roots()
        for raw_extra in extra_untrusted_roots:
            norm = _norm_path(os.path.abspath(raw_extra))
            if norm not in untrusted:
                untrusted.append(norm)
            try:
                if Path(norm).exists():
                    real = _norm_path(str(Path(norm).resolve()))
                    if real not in untrusted:
                        untrusted.append(real)
            except OSError:
                pass
        candidates = [_norm_path(os.path.abspath(norm_bin))]
        if not remote:
            try:
                if bin_path.exists():
                    candidates.append(_norm_path(str(bin_path.resolve())))
            except OSError:
                pass
        for cand in candidates:
            for bad in untrusted:
                b = bad.rstrip("/")
                if b and (cand == b or cand.startswith(b + "/")):
                    raise SafeExecError(f"Refusing binary under untrusted root {bad}: {binary!r}")
        if remote and posixpath.dirname(norm_bin) not in _REMOTE_TRUSTED_BIN_DIRS:
            raise SafeExecError(f"Refusing remote binary outside standard system bin directories: {binary!r}")
        return norm_bin
    return binary


def _load_fleet(fleet_arg: Path | None, *, required: bool) -> dict[str, Any]:
    if fleet_arg is not None:
        path = fleet_arg
    else:
        home = _validated_home()
        xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        base = Path(home) / ".config"
        if xdg and "\x00" not in xdg and ".." not in xdg.replace("\\", "/").split("/"):
            if not (xdg.startswith("~") and not (xdg == "~" or xdg.startswith("~/"))):
                exp = _norm_path(home if xdg == "~" else (f"{home.rstrip('/')}/{xdg[2:]}" if xdg.startswith("~/") else xdg))
                if exp.startswith("/"):
                    base = Path(exp)
        path = base / "skills-ii" / "fleet.json"
    if fleet_arg is None and not os.path.lexists(_norm_path(os.path.abspath(_expand_user_checked(os.fspath(path), "fleet.json")))):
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
    return ["--", brief]


def _build_provider_argv(
    provider: str, binary: str, role: str, profile: str | None, cwd_str: str, brief: str,
    *, strict_r0: bool, session_id: str | None,
) -> list[str]:
    if profile == "R1-curated":
        raise SafeExecError("Profile R1-curated is interactive-attended-only and refused by safe_exec.py.")
    if role == "lookup":
        if profile not in (None, "R0+split"):
            raise SafeExecError(f"--role lookup accepts only --profile R0+split (or omitted), not {profile!r}.")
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
            raise SafeExecError(f"Profile R0-runtime is supported only on claude (not {provider!r}; strict_r0={strict_r0}).")
        raise SafeExecError(f"Unsupported review profile: {eff!r}")
    if role == "worker":
        if profile is not None:
            raise SafeExecError(f"--profile {profile!r} is only valid for reviewer/lookup roles, not --role worker.")
        if provider == "claude":
            return [binary, "-p", "--permission-mode", "acceptEdits", "--strict-mcp-config", "--mcp-config", _EMPTY_MCP_JSON, "--", brief]
        if provider == "codex":
            return [binary, "exec", "--cd", cwd_str, "--sandbox", "workspace-write", *_pos_brief(brief)]
        if provider == "agy":
            return [binary, "--output-format", "stream-json", f"-p={brief}"]
        return [binary, f"--single={brief}"]
    if role == "resume":
        if profile is not None:
            raise SafeExecError(f"--profile {profile!r} is only valid for reviewer/lookup roles, not --role resume.")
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
    raw_repo_root = os.fspath(args.repo_root)
    repo_root = Path(os.path.abspath(_expand_user_checked(raw_repo_root, "--repo-root")))
    if _has_unsafe_symlink(repo_root) or not repo_root.is_dir():
        raise SafeExecError(f"Invalid or symlinked --repo-root: {args.repo_root}")
    cfg = _read_orchestration_from_git(repo_root, args.base_ref)
    raw_runtime = cfg.get("runtime")
    runtime = raw_runtime if isinstance(raw_runtime, dict) else {}
    raw_prefix = runtime.get("commandPrefix")
    prefix = [] if raw_prefix is None else _validate_argv_array(raw_prefix, "runtime.commandPrefix", allow_empty=True)
    section, field = args.config_key.split(".", 1)
    sec_obj = cfg.get(section)
    if not isinstance(sec_obj, dict) or sec_obj.get(field) is None:
        raise SafeExecError(f"{args.config_key} is not configured in .agents/orchestration.json.")
    cmd = _validate_argv_array(sec_obj[field], args.config_key)
    extra_args = list(args.extra_arg or [])
    if any("\x00" in item for item in extra_args):
        raise SafeExecError("Refusing NUL byte in --extra-arg.")
    argv = prefix + cmd + extra_args
    if args.dry_run:
        sys.stdout.write(json.dumps({"argv": argv, "cwd": str(repo_root), "scrubbed_env_vars": list(SCRUB_ENV_VARS)}) + "\n")
        return 0
    return subprocess.run(argv, shell=False, cwd=str(repo_root), stdin=subprocess.DEVNULL, env=_scrubbed_env(), check=False).returncode


def _resolve_ssh_target(args: argparse.Namespace, fleet: dict[str, Any]) -> str | None:
    if args.host != "local" and args.ssh_host:
        raise SafeExecError("Specify either --host or --ssh-host, not both.")
    ssh_target: str | None = None
    if args.ssh_host:
        ssh_target = args.ssh_host
    elif args.host != "local":
        raw_hosts = fleet.get("hosts")
        hosts = raw_hosts if isinstance(raw_hosts, dict) else {}
        hcfg = hosts.get(args.host)
        if not isinstance(hcfg, dict):
            raise SafeExecError(f"Unknown host in fleet.json: {args.host!r}")
        if hcfg.get("transport") == "ssh":
            chosen: str | None = None
            for field in ("sshTarget", "sshHost", "host"):
                val = hcfg.get(field)
                if val is None:
                    continue
                if not isinstance(val, str) or not val:
                    raise SafeExecError(f"Invalid {field!r} for host {args.host!r}")
                chosen = val
                break
            ssh_target = chosen if chosen is not None else args.host
        elif hcfg.get("transport") != "local":
            raise SafeExecError(f"Unsupported host transport: {hcfg.get('transport')!r}")
    if ssh_target is not None:
        if not _SSH_HOST_RE.fullmatch(ssh_target):
            raise SafeExecError(f"Unsafe SSH target: {ssh_target!r}")
        if args.role == "lookup":
            raise SafeExecError("--role lookup must run locally in an isolated 0700 temp directory.")
    return ssh_target


def _validate_agy_settings(args: argparse.Namespace, ssh_target: str | None) -> str | None:
    if args.agy_settings is None:
        return None
    if args.provider != "agy":
        raise SafeExecError("--agy-settings applies only to --provider agy.")
    raw_settings = os.fspath(args.agy_settings)
    if (
        not raw_settings
        or raw_settings.startswith("-")
        or "\x00" in raw_settings
        or "\\" in raw_settings
        or ".." in raw_settings.split("/")
    ):
        raise SafeExecError(f"Unsafe --agy-settings path: {raw_settings!r}")
    if ssh_target is not None:
        if not raw_settings.startswith("/") or raw_settings.startswith("//"):
            raise SafeExecError("Remote --agy-settings must be an absolute path on the target host.")
        return _norm_path(raw_settings)
    settings_abs = Path(os.path.abspath(_expand_user_checked(raw_settings, "--agy-settings")))
    try:
        if not isinstance(json.loads(_read_regular_nofollow(settings_abs, "--agy-settings")), dict):
            raise SafeExecError("--agy-settings must contain a JSON object.")
    except json.JSONDecodeError as exc:
        raise SafeExecError(f"Invalid JSON in --agy-settings: {exc}") from exc
    return str(settings_abs)


def _read_dispatch_brief(args: argparse.Namespace) -> str:
    """Read and validate dispatch brief text from --brief-file or strict UTF-8 --brief-stdin."""
    if args.brief_file is not None:
        brief = _read_regular_nofollow(args.brief_file, "--brief-file")
    elif args.brief_stdin:
        try:
            buf = getattr(sys.stdin, "buffer", None)
            brief = buf.read().decode("utf-8", errors="strict") if buf is not None else sys.stdin.read()
        except UnicodeDecodeError as exc:
            raise SafeExecError(f"Invalid UTF-8 on --brief-stdin: {exc}") from exc
    else:
        raise SafeExecError(f"--role {args.role} requires --brief-file or --brief-stdin.")
    if "\x00" in brief:
        raise SafeExecError("Refusing NUL byte in brief payload.")
    return brief


def _build_remote_ssh_argv(
    ssh_target: str,
    run_cwd: str,
    inner: list[str],
    *,
    needs_hooks_guard: bool,
    settings_path: str | None,
) -> list[str]:
    """Build hardened non-interactive SSH argv with remote env scrubbing and path guards."""
    unset_cmd = "unset " + " ".join(SCRUB_ENV_VARS)
    quoted = " ".join(shlex.quote(tok) for tok in inner)
    hooks_guard = (
        "[ -d .agents ] && [ ! -L .agents ] && [ -f .agents/hooks.json ] && [ ! -L .agents/hooks.json ] && "
        if needs_hooks_guard
        else ""
    )
    settings_guard = (
        f"[ -f {shlex.quote(settings_path)} ] && [ ! -L {shlex.quote(settings_path)} ] && "
        if settings_path is not None
        else ""
    )
    remote = f"{unset_cmd} && cd -- {shlex.quote(run_cwd)} && {hooks_guard}{settings_guard}{quoted}"
    return ["ssh", "-n", "-o", "BatchMode=yes", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "--", ssh_target, remote]


def _run_dispatch(args: argparse.Namespace) -> int:
    _assert_not_chief()
    if args.profile == "R1-curated":
        raise SafeExecError("Profile R1-curated is interactive-attended-only and refused by safe_exec.py.")
    fleet = _load_fleet(args.fleet_config, required=(args.fleet_config is not None or args.host != "local"))
    raw_providers = fleet.get("providers")
    providers = raw_providers if isinstance(raw_providers, dict) else {}
    raw_prov_cfg = providers.get(args.provider)
    prov_cfg = raw_prov_cfg if isinstance(raw_prov_cfg, dict) else {}
    ssh_target = _resolve_ssh_target(args, fleet)
    extra_untrusted: list[str] = []
    validated_local_cwd: str | None = None
    if args.role != "lookup" and args.cwd and "\x00" not in args.cwd and not args.cwd.startswith("-"):
        if ssh_target is None:
            cwd_cand = Path(os.path.abspath(_expand_user_checked(args.cwd, "--cwd")))
            if not _has_unsafe_symlink(cwd_cand) and cwd_cand.is_dir():
                validated_local_cwd = str(cwd_cand)
                extra_untrusted.append(validated_local_cwd)
        elif args.cwd.startswith("/") and "\\" not in args.cwd and ".." not in args.cwd.split("/"):
            extra_untrusted.append(_norm_path(os.path.abspath(args.cwd)))
    binary = _validate_binary(
        prov_cfg.get("binary", args.provider),
        args.provider,
        extra_untrusted_roots=extra_untrusted,
        remote=(ssh_target is not None),
    )
    settings_path = _validate_agy_settings(args, ssh_target)
    brief = _read_dispatch_brief(args)
    needs_hooks_guard = args.provider == "agy" and args.role in ("worker", "resume")

    def _exec_with_cwd(run_cwd: str) -> int:
        if ssh_target is None and needs_hooks_guard:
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
            argv = _build_remote_ssh_argv(
                ssh_target, run_cwd, inner, needs_hooks_guard=needs_hooks_guard, settings_path=settings_path
            )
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
    if "\x00" in args.cwd:
        raise SafeExecError("Refusing NUL byte in --cwd.")
    if args.cwd.startswith("-"):
        raise SafeExecError(f"Unsafe leading '-' in --cwd: {args.cwd!r}")
    if ssh_target is None:
        if validated_local_cwd is None:
            raise SafeExecError(f"Invalid or symlinked --cwd: {args.cwd}")
        return _exec_with_cwd(validated_local_cwd)
    if "\\" in args.cwd or ".." in args.cwd.split("/") or "\x00" in args.cwd:
        raise SafeExecError(f"Unsafe remote --cwd: {args.cwd!r}")
    return _exec_with_cwd(_norm_path(args.cwd) if args.cwd.startswith("/") else args.cwd)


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
