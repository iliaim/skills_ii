#!/usr/bin/env python3
"""Parallel executive /briefing collector and static 0600 strict-CSP HTML snapshot writer."""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import importlib.util
import json
import os
import posixpath
import re
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


def _load_sibling(module_name: str, filename: str) -> Any:
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    path = Path(__file__).resolve().with_name(filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load {filename} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_REDACT = _load_sibling("chief_of_staff_redact", "redact.py")
_JOURNAL = _load_sibling("chief_of_staff_journal", "chief_journal.py")

TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "assets" / "briefing-template.html"

_CSP_META_PLACEHOLDER = "<!--CSP_META-->"
_STATE_JSON_PLACEHOLDER = "<!--STATE_JSON-->"
_STATIC_SCRIPT_RE = re.compile(r"<script>(.*?)</script>", flags=re.DOTALL)
_STATIC_STYLE_RE = re.compile(r"<style>(.*?)</style>", flags=re.DOTALL)

GIT_TIMEOUT_SECONDS = 2.0
NATIVE_TIMEOUT_SECONDS = 3.0
TRACKER_TIMEOUT_SECONDS = 5.0
GLOBAL_TIMEOUT_SECONDS = 8.0
STALE_REPORT_MIN_REMAINING_SECONDS = 2.0

_GITHUB_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+$")
_GITHUB_REMOTE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^git@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"),
    re.compile(r"^ssh://(?:[^@\s/]+@)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"),
    re.compile(r"^https?://(?:[^@\s/]+@)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"),
)
_SHELL_META_RE = re.compile(r"[\s;|&$`<>()'\"\\\r\n\x00]")
_TMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")  # nosec B108
_CHIEF_NAMESPACES = ("skills-ii", "chief-of-staff")
_GEMINI_ENV_VARS = ("AGY_GEMINI_ROOT", "GEMINI_ROOT", "GEMINI_HOME", "GEMINI_CLI_HOME")
_GEMINI_BRAIN_PROFILES = ("antigravity", "antigravity-cli", "antigravity-ide")
_STALE_CLAIM_STATES = frozenset({"quiet", "stale", "expired", "escalated", "abandoned"})
_BLOCKED_REASON_EXACT = frozenset({
    "waiting",
    "invalid-wait-record",
    "unknown-dependency",
    "dependency-evidence-unknown",
    "wait-target-unknown",
})
_SYSTEM_TRUSTED_BIN_DIRS = frozenset({
    "/bin",
    "/usr/bin",
    "/usr/local/bin",
    "/opt/homebrew/bin",
    "/opt/local/bin",
    "/snap/bin",
})
_SYSTEM_TRUSTED_BIN_PREFIXES = (
    "/opt/homebrew/",
    "/usr/local/",
    "/nix/store/",
    "/Library/",
    "/Applications/",
)


def _validated_home(env: Mapping[str, str]) -> str:
    return _REDACT.validated_home(env)


def _default_xdg_dir(env: Mapping[str, str], key: str, fallback_rel: str) -> Path:
    return _REDACT.default_xdg_dir(env, key, fallback_rel)


def default_fleet_config_path(env: Mapping[str, str] | None = None) -> Path:
    source_env = os.environ if env is None else env
    return _default_xdg_dir(source_env, "XDG_CONFIG_HOME", ".config") / "skills-ii" / "fleet.json"


def default_journal_path(env: Mapping[str, str] | None = None) -> Path:
    source_env = os.environ if env is None else env
    return _default_xdg_dir(source_env, "XDG_STATE_HOME", ".local/state") / "skills-ii" / "chief-journal.jsonl"


def default_cache_path(env: Mapping[str, str] | None = None) -> Path:
    source_env = os.environ if env is None else env
    return _default_xdg_dir(source_env, "XDG_STATE_HOME", ".local/state") / "skills-ii" / "briefing-cache.json"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_json_for_html(state: dict[str, Any]) -> str:
    """Redact secrets and escape HTML/JS-breaking characters in single-line JSON."""
    scrubbed = _REDACT.scrub_data(state)
    encoded = json.dumps(scrubbed, separators=(",", ":"), allow_nan=False)
    return (
        encoded.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _sha256_csp_token(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    encoded = base64.b64encode(digest).decode("ascii")
    return f"'sha256-{encoded}'"


def _static_csp(template_html: str) -> str:
    """Build strict static snapshot CSP from SHA-256 digests of <script> and <style> blocks."""
    script_blocks = _STATIC_SCRIPT_RE.findall(template_html)
    style_blocks = _STATIC_STYLE_RE.findall(template_html)
    if not script_blocks:
        raise ValueError("Template is missing a static <script> block")
    if not style_blocks:
        raise ValueError("Template is missing a static <style> block")

    script_hashes = " ".join(_sha256_csp_token(block) for block in script_blocks)
    style_hashes = " ".join(_sha256_csp_token(block) for block in style_blocks)
    directives = [
        "default-src 'none'",
        f"script-src {script_hashes}",
        f"style-src {style_hashes}",
        "img-src 'self' data:",
        "base-uri 'none'",
        "form-action 'none'",
    ]
    return "; ".join(directives)


def _load_template(template_path: Path = TEMPLATE_PATH) -> str:
    return template_path.read_text(encoding="utf-8")


def render_html(state: dict[str, Any]) -> str:
    """Render portable briefing HTML with strict static SHA-256 CSP and scrubbed state."""
    if not isinstance(state, dict):
        raise ValueError(f"Briefing state must be a dict, got {type(state).__name__}")
    template_html = _load_template()
    if _CSP_META_PLACEHOLDER not in template_html or _STATE_JSON_PLACEHOLDER not in template_html:
        raise ValueError("Briefing template is missing required placeholders")

    snapshot_csp = _static_csp(template_html)
    csp_meta = f'<meta http-equiv="Content-Security-Policy" content="{snapshot_csp}">'
    rendered = template_html.replace(_CSP_META_PLACEHOLDER, csp_meta, 1)
    return rendered.replace(_STATE_JSON_PLACEHOLDER, _safe_json_for_html(state), 1)


def write_snapshot(output_path: Path, state: dict[str, Any]) -> Path:
    """Write a 0600 self-contained briefing HTML snapshot atomically without following symlinks."""
    target = Path(output_path)
    html_text = render_html(state)
    _REDACT.safe_atomic_write_0600(target, html_text)
    return target


def _expand_path_checked(path: Path | str, label: str, *, env: Mapping[str, str] | None = None) -> Path:
    return _REDACT.expand_path_checked(path, label, env=env)


def _load_json_regular(path: Path, label: str, *, missing_ok: bool = False, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    abs_path = _expand_path_checked(path, label, env=env)
    if abs_path.is_symlink() or _has_unsafe_symlink(abs_path):
        raise ValueError(f"Refusing symlink for {label}: {abs_path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(abs_path, flags)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    except OSError as exc:
        if abs_path.is_symlink():
            raise ValueError(f"Refusing symlink for {label}: {abs_path}") from exc
        if missing_ok:
            return None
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


def parse_github_remote(url: str | None) -> str | None:
    """Extract and validate GitHub owner/repo from an SSH or HTTPS origin URL."""
    if not isinstance(url, str):
        return None
    trimmed = url.strip()
    if not trimmed:
        return None
    for pattern in _GITHUB_REMOTE_PATTERNS:
        match = pattern.match(trimmed)
        if match:
            owner, repo = match.group(1), match.group(2)
            if repo in (".", "..") or ".." in repo:
                return None
            slug = f"{owner}/{repo}"
            if _GITHUB_SLUG_RE.fullmatch(slug):
                return slug
            return None
    return None


def _norm_path(path_text: str) -> str:
    return _REDACT.norm_path(path_text)


def _is_under_dir(candidate: str, base_dir: str) -> bool:
    return _REDACT.is_under_dir(candidate, base_dir)


def _expand_home(raw: str, home: str) -> str:
    return _REDACT.expand_home(raw, home)


def _env_abs_paths(env: Mapping[str, str], keys: Sequence[str], home: str) -> list[str]:
    return _REDACT.env_abs_paths(env, keys, home)


def _expand_variants(roots: Sequence[str]) -> list[str]:
    return _REDACT.expand_variants(roots)


def _gemini_roots(env: Mapping[str, str], home: str) -> list[str]:
    roots: list[str] = [f"{home}/.gemini"]
    for env_root in _env_abs_paths(env, _GEMINI_ENV_VARS, home):
        for cand in (env_root, f"{env_root}/.gemini"):
            norm = _norm_path(cand)
            if norm not in roots:
                roots.append(norm)
    return roots


def _has_unsafe_symlink(path: Path) -> bool:
    return _REDACT.has_unsafe_symlink(path)


def _chief_writable_roots(env: Mapping[str, str]) -> list[str]:
    home = _validated_home(env)
    real_home = _REDACT.sys_home()
    homes = [home]
    if real_home and real_home != "/" and real_home not in homes:
        homes.append(real_home)
    roots: list[str] = []
    cfg_bases = _env_abs_paths(env, ("XDG_CONFIG_HOME",), home) or [f"{home}/.config"]
    state_bases = _env_abs_paths(env, ("XDG_STATE_HOME",), home) or [f"{home}/.local/state"]
    for h in homes:
        for ns in _CHIEF_NAMESPACES:
            for base in (*cfg_bases, *state_bases, f"{h}/.config", f"{h}/.local/state"):
                roots.append(f"{base}/{ns}")
    gemini_roots = _gemini_roots(env, home)
    for h in homes:
        if f"{h}/.gemini" not in gemini_roots:
            gemini_roots.append(f"{h}/.gemini")
    for gemini_root in gemini_roots:
        for profile in _GEMINI_BRAIN_PROFILES:
            roots.append(f"{gemini_root}/{profile}/brain")
    return _expand_variants(roots)


def _forbidden_skill_roots(env: Mapping[str, str], repo_roots: Sequence[Path] = ()) -> list[str]:
    _ = repo_roots
    home = _validated_home(env)
    roots: list[str] = list(_TMP_ROOTS)
    roots.extend(_env_abs_paths(env, ("TMPDIR", "TMP", "TEMP"), home))
    roots.extend(_chief_writable_roots(env))
    return _expand_variants(roots)


def _trusted_standard_skill_roots(env: Mapping[str, str], forbidden: Sequence[str]) -> list[str]:
    home = _validated_home(env)
    gemini = _gemini_roots(env, home)
    std_cands = (
        [f"{g}/config/plugins" for g in gemini]
        + [f"{home}/{p}" for p in (".claude/skills", ".codex/skills", ".agents/skills")]
        + [f"{e}/skills" for e in _env_abs_paths(env, ("CLAUDE_CONFIG_DIR", "CODEX_HOME"), home)]
    )
    return [r for r in _expand_variants(std_cands) if not any(_is_under_dir(r, b) for b in forbidden)]


def validate_track_work_skill_dir(
    raw_skill_dir: Any,
    *,
    env: Mapping[str, str] | None = None,
    repo_roots: Sequence[Path] = (),
) -> tuple[Path, Path, Path]:
    """Validate trackWork.skillDir against trusted allowlist and return (skill_dir, queue_script, issue_script)."""
    if not isinstance(raw_skill_dir, (str, Path)):
        raise ValueError("trackWork.skillDir must be a string path")
    raw_text = os.fspath(raw_skill_dir).strip()
    if not raw_text or "\x00" in raw_text or "\\" in raw_text:
        raise ValueError("trackWork.skillDir is empty or contains NUL/backslash")
    if ".." in raw_text.split("/"):
        raise ValueError(f"Refusing parent traversal '..' in trackWork.skillDir: {raw_text}")

    source_env = os.environ if env is None else env
    home = _validated_home(source_env)
    if raw_text == "~" or raw_text.startswith("~/"):
        expanded = _expand_home(raw_text, home)
    elif raw_text.startswith("~"):
        raise ValueError(f"Refusing unsupported tilde user expansion in trackWork.skillDir: {raw_text}")
    else:
        expanded = raw_text

    if not expanded.startswith("/"):
        raise ValueError(f"trackWork.skillDir must be absolute or ~/...: {raw_text}")

    lexical = Path(os.path.abspath(expanded))
    lexical_norm = _norm_path(str(lexical))
    try:
        resolved = lexical.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"trackWork.skillDir does not exist or cannot be resolved: {lexical}") from exc
    resolved_norm = _norm_path(str(resolved))

    forbidden = _forbidden_skill_roots(source_env, repo_roots)
    for check_path in (lexical_norm, resolved_norm):
        for bad_root in forbidden:
            if _is_under_dir(check_path, bad_root):
                raise ValueError(f"Refusing trackWork.skillDir under forbidden root: {bad_root}")

    std_roots = _trusted_standard_skill_roots(source_env, forbidden)
    in_std = any(
        lexical_norm == f"{r}/track-work"
        or (_is_under_dir(lexical_norm, r) and lexical_norm.endswith("/skills/track-work"))
        for r in std_roots
    )

    in_repo = False
    for repo in repo_roots:
        try:
            repo_abs = _expand_path_checked(repo, "repo root", env=source_env)
        except ValueError:
            continue
        repo_norm = _norm_path(str(repo_abs))
        expected_repo_tw = f"{repo_norm}/.agents/skills/track-work"
        if lexical_norm != expected_repo_tw:
            continue
        if any(_is_under_dir(repo_norm, bad) for bad in forbidden):
            raise ValueError(f"Refusing repo-vendored trackWork.skillDir under forbidden root: {lexical}")
        if (
            repo_abs.is_symlink()
            or (repo_abs / ".agents").is_symlink()
            or (repo_abs / ".agents" / "skills").is_symlink()
            or lexical.is_symlink()
            or _has_unsafe_symlink(lexical)
        ):
            raise ValueError(f"Refusing symlink on repo-vendored trackWork.skillDir: {lexical}")
        in_repo = True
        break

    if not (in_std or in_repo):
        raise ValueError(f"Refusing trackWork.skillDir outside trusted allowlist: {lexical}")

    if not resolved.is_dir():
        raise ValueError(f"trackWork.skillDir is not a directory: {lexical}")

    scripts_dir = resolved / "scripts"
    if scripts_dir.is_symlink() or not scripts_dir.is_dir():
        raise ValueError(f"Refusing missing or symlinked scripts directory in {lexical}")

    queue_script = scripts_dir / "queue.mjs"
    issue_script = scripts_dir / "issue.mjs"
    for script_path in (queue_script, issue_script):
        try:
            st = os.lstat(script_path)
        except OSError as exc:
            raise ValueError(f"Missing track-work script: {script_path.name}") from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Refusing symlink or non-regular track-work script: {script_path.name}")

    return resolved, queue_script, issue_script


def _is_trusted_bin_dir(parent_dir: str, home: str) -> bool:
    norm_parent = _norm_path(parent_dir)
    h = home.rstrip("/")
    home_exact = {
        f"{h}/.local/bin",
        f"{h}/bin",
        f"{h}/.cargo/bin",
        f"{h}/.volta/bin",
        f"{h}/.asdf/shims",
        f"{h}/.mise/shims",
        f"{h}/.nodenv/shims",
        f"{h}/.npm-global/bin",
        f"{h}/.antigravity/antigravity/bin",
    }
    if norm_parent in _SYSTEM_TRUSTED_BIN_DIRS or norm_parent in home_exact:
        return True
    if norm_parent.endswith(("/bin", "/shims")):
        home_prefixes = (
            f"{h}/.nvm/",
            f"{h}/.fnm/",
            f"{h}/.nodenv/",
            f"{h}/.asdf/",
            f"{h}/.mise/",
            f"{h}/.local/share/",
            f"{h}/.antigravity/",
        )
        if any(norm_parent.startswith(pfx) for pfx in (*_SYSTEM_TRUSTED_BIN_PREFIXES, *home_prefixes)):
            return True
    return False


def _validate_binary_token(
    binary: Any,
    default: str,
    *,
    env: Mapping[str, str] | None = None,
    repo_roots: Sequence[Path] = (),
) -> str:
    if binary is None:
        return default
    if not isinstance(binary, str) or not binary.strip():
        raise ValueError("Invalid binary name")
    token = binary.strip()
    if _SHELL_META_RE.search(token):
        raise ValueError(f"Unsafe binary token: {token!r}")
    if ".." in token.replace("\\", "/").split("/"):
        raise ValueError(f"Refusing traversal '..' in binary token: {token!r}")
    if posixpath.basename(token) != default:
        raise ValueError(f"Binary basename must equal {default!r}, got {token!r}")
    if "/" not in token:
        return token
    if not token.startswith("/"):
        raise ValueError(f"Binary path must be bare name or absolute path: {token!r}")

    norm = _norm_path(token)
    if posixpath.basename(norm) != default:
        raise ValueError(f"Normalized binary basename must equal {default!r}, got {token!r}")
    parent = posixpath.dirname(norm)
    source_env = os.environ if env is None else env
    home = _validated_home(source_env)
    forbidden = _forbidden_skill_roots(source_env, repo_roots)
    repo_raw_norms: list[str] = []
    for r in repo_roots:
        try:
            repo_raw_norms.append(str(_expand_path_checked(r, "repo root", env=source_env)))
        except ValueError:
            continue
    repo_norms = _expand_variants(repo_raw_norms)
    blocked = [*forbidden, *repo_norms]

    check_paths = [norm, parent]
    try:
        p = Path(norm)
        if p.exists() or p.is_symlink():
            real = _norm_path(str(p.resolve()))
            check_paths.extend([real, posixpath.dirname(real)])
    except OSError:
        pass

    for check in check_paths:
        for bad_root in blocked:
            if _is_under_dir(check, bad_root):
                raise ValueError(f"Refusing binary under untrusted root {bad_root}: {token!r}")

    if not _is_trusted_bin_dir(parent, home):
        raise ValueError(f"Refusing binary outside trusted bin directories: {token!r}")
    return norm


_SCRUBBED_PROBE_ENV_VARS: tuple[str, ...] = (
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
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_EXTERNAL_DIFF",
    "GIT_EXEC_PATH",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_REPLACE_REF_BASE",
    "GIT_GRAFT_FILE",
)


_GIT_CONFIG_KV_RE = re.compile(r"^GIT_CONFIG_(?:KEY|VALUE)_\d+$")


def _scrubbed_probe_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in _SCRUBBED_PROBE_ENV_VARS:
        env.pop(key, None)
    for key in [k for k in env if _GIT_CONFIG_KV_RE.fullmatch(k)]:
        env.pop(key, None)
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    return env


def _run_readonly_cmd(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv),
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=_scrubbed_probe_env(),
        shell=False,
        timeout=max(0.05, timeout),
        check=False,
    )


def _flat_text(value: Any) -> str:
    return " ".join(str(value).splitlines()).strip()


def _proc_error_text(proc: subprocess.CompletedProcess[str]) -> str:
    raw = proc.stderr.strip() or proc.stdout.strip()
    return _REDACT.scrub_secrets(raw)[:400] or f"exit {proc.returncode}"


def _remaining(deadline: float, cap: float) -> float:
    return min(cap, max(0.0, deadline - time.monotonic()))


def _parse_git_status_porcelain(stdout: str) -> dict[str, Any]:
    branch = ""
    dirty = 0
    for line in stdout.splitlines():
        if line.startswith("## "):
            branch = line[3:].strip()
        elif line.strip():
            dirty += 1
    return {"branch": branch, "dirtyCount": dirty}


def _parse_worktrees(stdout: str) -> int:
    return sum(1 for line in stdout.splitlines() if line.startswith("worktree "))


def _is_blocked_reason(reason: Any) -> bool:
    text = str(reason).strip().lower()
    return text in _BLOCKED_REASON_EXACT or text.startswith("dependency-open:") or "blocked" in text


def _is_claim_stale(item: Mapping[str, Any]) -> bool:
    state = str(item.get("state", "live")).strip().lower()
    if state in _STALE_CLAIM_STATES:
        return True
    age = item.get("ageHours")
    if isinstance(age, (int, float)) and not isinstance(age, bool) and age >= 24:
        return True
    return item.get("stale") is True or item.get("expired") is True


def _has_stale_or_quiet_claims(
    queue_data: dict[str, Any] | None,
    claims_data: dict[str, Any] | None,
) -> bool:
    if isinstance(claims_data, dict):
        for item in claims_data.get("claims", []) or []:
            if isinstance(item, dict) and _is_claim_stale(item):
                return True
    if isinstance(queue_data, dict):
        for row in queue_data.get("rows", []) or []:
            if not isinstance(row, dict):
                continue
            cstatus = str(row.get("claimStatus", "")).strip().lower()
            if any(tok in cstatus for tok in ("stale", "expired", "quiet", "escalat", "abandon")):
                return True
            elig = row.get("eligibility")
            if isinstance(elig, dict) and elig.get("reviewDue") is True:
                return True
            active = row.get("active")
            if isinstance(active, dict):
                lease = active.get("lease")
                if isinstance(lease, dict):
                    lstate = str(lease.get("state", "")).strip().lower()
                    if lease.get("expired") is True or lease.get("escalated") is True or lstate in _STALE_CLAIM_STATES:
                        return True
    return False


def _probe_repo_git(repo_path: Path, deadline: float) -> tuple[dict[str, Any], str | None]:
    git_base = ["git", "-C", str(repo_path), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
    git_deadline = min(deadline, time.monotonic() + GIT_TIMEOUT_SECONDS)
    try:
        st_proc = _run_readonly_cmd(
            [*git_base, "status", "--porcelain=v1", "-b"],
            timeout=_remaining(git_deadline, GIT_TIMEOUT_SECONDS),
        )
        wt_proc = _run_readonly_cmd(
            [*git_base, "worktree", "list", "--porcelain"],
            timeout=_remaining(git_deadline, GIT_TIMEOUT_SECONDS),
        )
        rem_proc = _run_readonly_cmd(
            [*git_base, "remote", "get-url", "origin"],
            timeout=_remaining(git_deadline, GIT_TIMEOUT_SECONDS),
        )
    except subprocess.TimeoutExpired:
        return {"status": "timed_out", "timed_out": True}, None
    except OSError as exc:
        return {"status": "error", "error": str(exc)}, None
    git_info = _parse_git_status_porcelain(st_proc.stdout if st_proc.returncode == 0 else "")
    git_info["worktreeCount"] = _parse_worktrees(wt_proc.stdout) if wt_proc.returncode == 0 else 0
    git_info["status"] = "ok" if st_proc.returncode == 0 else "error"
    if st_proc.returncode != 0:
        git_info["error"] = _proc_error_text(st_proc)
    origin_url = rem_proc.stdout.strip() if rem_proc.returncode == 0 else None
    return git_info, origin_url


def _detect_repo_tracker_kind(repo_path: Path, env: Mapping[str, str]) -> tuple[str, str | None]:
    try:
        orch_cfg = _load_json_regular(repo_path / ".agents" / "orchestration.json", "orchestration.json", missing_ok=True, env=env)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        return "github", _REDACT.scrub_secrets(str(exc))[:300]
    if not isinstance(orch_cfg, dict):
        return "github", None
    tracker_block = orch_cfg.get("tracker")
    if isinstance(tracker_block, dict) and isinstance(tracker_block.get("kind"), str):
        return tracker_block["kind"].strip().lower(), None
    return "github", None


def _probe_track_work_claims(
    node_bin: str,
    issue_script: Path,
    repo_slug: str,
    repo_path: Path,
    tracker_deadline: float,
) -> tuple[dict[str, Any], str | None, bool, bool]:
    """Return (claims_data, claims_error, claims_timed_out, partial_coverage)."""
    c_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
    if c_timeout <= 0:
        return {}, None, True, True
    try:
        c_proc = _run_readonly_cmd(
            [node_bin, str(issue_script), "claims", "--json", "--repo", repo_slug],
            timeout=c_timeout,
            cwd=repo_path,
        )
    except subprocess.TimeoutExpired:
        return {}, None, True, True
    if c_proc.returncode not in (0, 6):
        return {}, _proc_error_text(c_proc), False, True
    if not c_proc.stdout.strip():
        return {}, "empty claims output", False, True
    try:
        claims_data = json.loads(c_proc.stdout)
    except json.JSONDecodeError as exc:
        return {}, f"invalid claims JSON: {exc}", False, True
    if not isinstance(claims_data, dict):
        return {}, "claims output must be a JSON object", False, True
    cov_obj = claims_data.get("coverage")
    partial = (c_proc.returncode == 6) or (isinstance(cov_obj, dict) and cov_obj.get("complete") is False)
    return claims_data, None, False, partial


def _probe_track_work_claims_report(
    node_bin: str,
    issue_script: Path,
    repo_slug: str,
    repo_path: Path,
    tracker_deadline: float,
) -> tuple[dict[str, Any] | None, bool]:
    r_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
    if r_timeout <= 0:
        return None, True
    try:
        r_proc = _run_readonly_cmd(
            [node_bin, str(issue_script), "report", "--claims-only", "--json", "--repo", repo_slug],
            timeout=r_timeout,
            cwd=repo_path,
        )
    except subprocess.TimeoutExpired:
        return None, True
    if r_proc.returncode not in (0, 6):
        return None, True
    if not r_proc.stdout.strip():
        return None, (r_proc.returncode == 6)
    try:
        claims_report = json.loads(r_proc.stdout)
    except json.JSONDecodeError:
        return None, True
    if not isinstance(claims_report, dict):
        return None, True
    return claims_report, (r_proc.returncode == 6)


def _probe_track_work_tracker(
    repo_path: Path,
    repo_slug: str,
    tw_cfg: dict[str, Any],
    tw_scripts: tuple[Path, Path, Path],
    tracker_deadline: float,
    global_deadline: float,
    env: Mapping[str, str],
    repo_roots: Sequence[Path],
    min_stale_report_budget: float,
) -> dict[str, Any]:
    _, queue_script, issue_script = tw_scripts
    try:
        node_bin = _validate_binary_token(tw_cfg.get("nodeBinary"), "node", env=env, repo_roots=repo_roots)
        q_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
        if q_timeout <= 0:
            return {"status": "timed_out", "timed_out": True, "mode": "track-work"}
        # Exact 2 arguments after queue.mjs: --repo <O/R> (NEVER --json).
        q_proc = _run_readonly_cmd(
            [node_bin, str(queue_script), "--repo", repo_slug],
            timeout=q_timeout,
            cwd=repo_path,
        )
        if q_proc.returncode not in (0, 6):
            return {
                "status": "error",
                "mode": "track-work",
                "exitCode": q_proc.returncode,
                "error": _proc_error_text(q_proc),
            }

        queue_error: str | None = None
        if not q_proc.stdout.strip():
            queue_data: dict[str, Any] = {}
            queue_error = "empty queue output"
            partial_coverage = True
            coverage = None
        else:
            raw_queue = json.loads(q_proc.stdout)
            if not isinstance(raw_queue, dict):
                queue_data = {}
                queue_error = "queue output must be a JSON object"
                partial_coverage = True
                coverage = None
            else:
                queue_data = raw_queue
                coverage = queue_data.get("coverage")
                partial_coverage = (q_proc.returncode == 6) or (coverage not in (None, "complete"))

        claims_data, claims_error, claims_timed_out, claims_partial = _probe_track_work_claims(
            node_bin, issue_script, repo_slug, repo_path, tracker_deadline
        )
        partial_coverage = partial_coverage or claims_partial

        claims_report: dict[str, Any] | None = None
        global_left = global_deadline - time.monotonic()
        if _has_stale_or_quiet_claims(queue_data, claims_data) and global_left >= min_stale_report_budget:
            claims_report, report_partial = _probe_track_work_claims_report(
                node_bin, issue_script, repo_slug, repo_path, tracker_deadline
            )
            partial_coverage = partial_coverage or report_partial

        effective_coverage = coverage if (not partial_coverage or coverage not in (None, "complete")) else "partial"
        tracker_result: dict[str, Any] = {
            "status": "partial" if partial_coverage else "ok",
            "mode": "track-work",
            "coverage": effective_coverage or ("partial" if partial_coverage else "complete"),
            "partialCoverage": partial_coverage,
            "exitCode": q_proc.returncode,
            "queue": queue_data,
            "claims": claims_data,
            "claimsReport": claims_report,
        }
        if claims_error is not None:
            tracker_result["claimsError"] = claims_error
        if queue_error is not None:
            tracker_result["queueError"] = queue_error
        if claims_timed_out:
            tracker_result["claimsTimedOut"] = True
        return tracker_result
    except subprocess.TimeoutExpired:
        return {"status": "timed_out", "timed_out": True, "mode": "track-work"}
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        return {"status": "error", "mode": "track-work", "error": str(exc)}


def _parse_gh_json_array(stdout: str, *, label: str, invalid_label: str) -> tuple[list[Any], str | None]:
    """Parse a gh CLI JSON array response, returning (items, error_or_none)."""
    if not stdout.strip():
        return [], None
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as exc:
        return [], f"invalid {invalid_label} JSON: {exc}"
    if isinstance(parsed, list):
        return parsed, None
    return [], f"{label} list output must be a JSON array"


def _probe_github_tracker(
    repo_slug: str,
    tracker_deadline: float,
    tw_validation_error: str | None,
) -> dict[str, Any]:
    try:
        i_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
        if i_timeout <= 0:
            return {"status": "timed_out", "timed_out": True, "mode": "github"}
        issues_proc = _run_readonly_cmd(
            [
                "gh", "issue", "list", "--repo", repo_slug,
                "--state", "open", "--limit", "50",
                "--json", "number,title,labels,updatedAt",
            ],
            timeout=i_timeout,
        )
        if issues_proc.returncode != 0:
            err_entry: dict[str, Any] = {
                "status": "error",
                "mode": "github",
                "error": _proc_error_text(issues_proc),
            }
            if tw_validation_error:
                err_entry["trackWorkWarning"] = tw_validation_error
            return err_entry
        p_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
        prs_proc = (
            _run_readonly_cmd(
                [
                    "gh", "pr", "list", "--repo", repo_slug,
                    "--state", "open", "--limit", "30",
                    "--json", "number,title,headRefOid,isDraft,reviewDecision,statusCheckRollup",
                ],
                timeout=p_timeout,
            )
            if p_timeout > 0
            else None
        )
        issues, issues_error = _parse_gh_json_array(issues_proc.stdout, label="Issue", invalid_label="issue")
        if prs_proc is None:
            prs, prs_error = [], "PR list probe timed out"
        elif prs_proc.returncode != 0:
            prs, prs_error = [], _proc_error_text(prs_proc)
        else:
            prs, prs_error = _parse_gh_json_array(prs_proc.stdout, label="PR", invalid_label="PR")
        partial = (prs_error is not None) or (issues_error is not None)
        tracker_entry: dict[str, Any] = {
            "status": "partial" if partial else "ok",
            "mode": "github",
            "issues": issues,
            "prs": prs,
        }
        if partial:
            tracker_entry["partialCoverage"] = True
            tracker_entry["coverage"] = "partial"
            if issues_error:
                tracker_entry["issuesError"] = issues_error
            if prs_error:
                tracker_entry["prsError"] = prs_error
        if tw_validation_error:
            tracker_entry["trackWorkWarning"] = tw_validation_error
        return tracker_entry
    except subprocess.TimeoutExpired:
        return {"status": "timed_out", "timed_out": True, "mode": "github"}
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        return {"status": "error", "mode": "github", "error": str(exc)}


def _probe_repo(
    repo_root: Path,
    fleet_cfg: dict[str, Any],
    deadline: float,
    env: Mapping[str, str],
    repo_roots: Sequence[Path],
    *,
    min_stale_report_budget: float = STALE_REPORT_MIN_REMAINING_SECONDS,
) -> dict[str, Any]:
    try:
        repo_path = _expand_path_checked(repo_root, "repo root", env=env)
    except ValueError as exc:
        return {
            "repoRoot": os.fspath(repo_root),
            "name": Path(os.fspath(repo_root)).name,
            "git": {"status": "error", "error": str(exc)},
            "tracker": {"status": "skipped", "mode": "none"},
        }
    result: dict[str, Any] = {
        "repoRoot": str(repo_path),
        "name": repo_path.name,
        "git": {"status": "ok"},
        "tracker": {"status": "skipped", "mode": "none"},
    }
    if repo_path.is_symlink() or _has_unsafe_symlink(repo_path) or not repo_path.is_dir():
        result["git"] = {"status": "error", "error": "invalid or symlinked repo root"}
        return result
    try:
        repo_resolved = _norm_path(str(repo_path.resolve(strict=True)))
    except (OSError, RuntimeError):
        result["git"] = {"status": "error", "error": "invalid or unreadable repo root"}
        return result
    forbidden_roots = _forbidden_skill_roots(env, repo_roots)
    if any(_is_under_dir(cand, bad) for cand in (_norm_path(str(repo_path)), repo_resolved) for bad in forbidden_roots):
        result["git"] = {"status": "error", "error": "refusing repo root inside untrusted or Chief-writable path"}
        return result

    git_info, origin_url = _probe_repo_git(repo_path, deadline)
    result["git"] = git_info
    if git_info.get("status") != "ok":
        return result

    repo_slug = parse_github_remote(origin_url)
    result["repoSlug"] = repo_slug
    if repo_slug is None:
        result["tracker"] = {"status": "no-github-remote", "mode": "none"}
        return result

    orch_kind, orch_warning = _detect_repo_tracker_kind(repo_path, env)
    raw_tw = fleet_cfg.get("trackWork")
    tw_cfg = raw_tw if isinstance(raw_tw, dict) else {}
    tw_scripts: tuple[Path, Path, Path] | None = None
    tw_validation_error: str | None = None
    if orch_kind == "track-work" and tw_cfg.get("installed") is True and tw_cfg.get("skillDir"):
        try:
            tw_scripts = validate_track_work_skill_dir(tw_cfg["skillDir"], env=env, repo_roots=[repo_root])
        except ValueError as exc:
            tw_validation_error = str(exc)

    tracker_deadline = min(deadline, time.monotonic() + TRACKER_TIMEOUT_SECONDS)
    if tw_scripts is not None:
        result["tracker"] = _probe_track_work_tracker(
            repo_path,
            repo_slug,
            tw_cfg,
            tw_scripts,
            tracker_deadline,
            deadline,
            env,
            [repo_root],
            min_stale_report_budget,
        )
    else:
        result["tracker"] = _probe_github_tracker(repo_slug, tracker_deadline, tw_validation_error)
    if orch_warning:
        result["tracker"]["orchestrationWarning"] = orch_warning
    return result


def _probe_native_provider(
    name: str,
    cfg: dict[str, Any],
    deadline: float,
    *,
    env: Mapping[str, str] | None = None,
    repo_roots: Sequence[Path] = (),
) -> dict[str, Any]:
    cap = cfg.get("workerCap")
    entry: dict[str, Any] = {
        "provider": name,
        "enabled": bool(cfg.get("enabled", False)),
        "cap": cap if isinstance(cap, int) else None,
        "status": "disabled",
    }
    if not entry["enabled"]:
        return entry
    try:
        binary = _validate_binary_token(cfg.get("binary"), name, env=env, repo_roots=repo_roots)
    except ValueError as exc:
        entry["status"] = "error"
        entry["error"] = str(exc)
        return entry

    if name == "agy":
        argv = [binary, "usage"]
    elif name == "claude":
        argv = [binary, "agents", "--json"]
    elif name == "codex":
        argv = [binary, "--version"]
    elif name == "grok":
        argv = [binary, "--version"]
    else:
        entry["status"] = "unsupported"
        return entry

    timeout = _remaining(deadline, NATIVE_TIMEOUT_SECONDS)
    if timeout <= 0:
        entry["status"] = "timed_out"
        entry["timed_out"] = True
        return entry
    try:
        proc = _run_readonly_cmd(argv, timeout=timeout)
        entry["status"] = "ok" if proc.returncode == 0 else "error"
        summary_line = next((ln.strip() for ln in proc.stdout.splitlines() if ln.strip()), "")
        if name == "claude" and proc.returncode == 0 and proc.stdout.strip():
            try:
                parsed_agents = json.loads(proc.stdout)
                if isinstance(parsed_agents, list):
                    summary_line = f"{len(parsed_agents)} active session(s)"
            except json.JSONDecodeError:
                pass
        if summary_line:
            entry["summary"] = _REDACT.scrub_secrets(summary_line)[:240]
        if proc.returncode != 0:
            err_line = next((ln.strip() for ln in proc.stderr.splitlines() if ln.strip()), "")
            if err_line:
                entry["error"] = _REDACT.scrub_secrets(err_line)[:240]
    except subprocess.TimeoutExpired:
        entry["status"] = "timed_out"
        entry["timed_out"] = True
    except OSError as exc:
        entry["status"] = "error"
        entry["error"] = str(exc)
    return entry


def _journal_key(values: tuple[Any, ...], idx: int) -> tuple[Any, ...]:
    if any(isinstance(v, (dict, list, set)) for v in values):
        return ("__unique__", idx)
    return values if any(v is not None for v in values) else ("__unique__", idx)


def _apply_journal_event(
    summary: dict[str, Any],
    sessions: dict[tuple[Any, ...], dict[str, Any]],
    waits: dict[tuple[Any, ...], dict[str, Any]],
    idx: int,
    ev: dict[str, Any],
    inactive: frozenset[str],
) -> None:
    kind = ev.get("kind")
    data = ev.get("data", {})
    ts = ev.get("ts")
    status = str(data.get("status", "")).strip().lower()
    if kind == "mode" and isinstance(data.get("mode"), str):
        summary["mode"] = data["mode"]
        return
    if kind == "briefing_cursor":
        summary["briefingCursor"] = {"ts": ts, **data}
        return
    if kind == "decision":
        summary["decisions"].append({"ts": ts, **data})
        return
    if kind == "rate_limit":
        summary["rateLimits"].append({"ts": ts, **data})
        return
    if kind == "relaunch":
        summary["relaunches"].append({"ts": ts, **data})
        return
    if kind == "wait":
        key = _journal_key((data.get("repo"), data.get("issue"), data.get("who")), idx)
        if data.get("resolved") is True or data.get("active") is False or status in inactive:
            waits.pop(key, None)
        else:
            waits[key] = {"ts": ts, **data}
        return
    if kind == "session_pointer":
        key = _journal_key((data.get("repo"), data.get("host"), data.get("provider"), data.get("session_id")), idx)
        if data.get("active") is False or status in inactive:
            sessions.pop(key, None)
        else:
            sessions[key] = {"ts": ts, **data}


def _probe_journal(journal_path: Path) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "status": "ok",
        "mode": "attended",
        "briefingCursor": None,
        "decisions": [],
        "waits": [],
        "sessionPointers": [],
        "rateLimits": [],
        "relaunches": [],
    }
    try:
        events = _JOURNAL.read_events(journal_path)
    except (ValueError, OSError) as exc:
        summary["status"] = "error"
        summary["error"] = str(exc)
        return summary

    sessions: dict[tuple[Any, ...], dict[str, Any]] = {}
    waits: dict[tuple[Any, ...], dict[str, Any]] = {}
    inactive = _JOURNAL.INACTIVE_STATUSES
    for idx, ev in enumerate(events):
        _apply_journal_event(summary, sessions, waits, idx, ev, inactive)

    summary["waits"] = list(waits.values())
    summary["sessionPointers"] = list(sessions.values())[-64:]
    summary["decisions"] = summary["decisions"][-20:]
    summary["rateLimits"] = summary["rateLimits"][-10:]
    summary["relaunches"] = summary["relaunches"][-10:]
    return summary


def _load_prior_cache(cache_path: Path, *, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    try:
        loaded = _load_json_regular(cache_path, "briefing-cache.json", missing_ok=True, env=env)
        return loaded if isinstance(loaded, dict) else {}
    except (ValueError, OSError, json.JSONDecodeError):
        return {}


def _save_cache(cache_path: Path, cache_payload: dict[str, Any]) -> None:
    try:
        scrubbed = _REDACT.scrub_data(cache_payload)
        _REDACT.safe_atomic_write_0600(cache_path, json.dumps(scrubbed, indent=2) + "\n")
    except (ValueError, OSError):
        pass


def _merge_cached_results(
    repos_by_idx: dict[int, dict[str, Any]],
    providers_out: dict[str, dict[str, Any]],
    prior_repos: dict[str, Any],
    prior_providers: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], bool, bool]:
    """Merge display-only [stale] cache on per-source timeout/error; return updated cache snapshots."""
    any_stale = False
    any_partial = False
    new_cache_repos: dict[str, Any] = dict(prior_repos)
    new_cache_providers: dict[str, Any] = dict(prior_providers)
    repos_list: list[dict[str, Any]] = []

    for idx in sorted(repos_by_idx):
        repo_entry = repos_by_idx[idx]
        rkey = repo_entry["repoRoot"]
        tracker = repo_entry.get("tracker", {})
        git_info = repo_entry.get("git", {})
        failed_or_timeout = (
            repo_entry.get("timed_out") is True
            or git_info.get("status") in ("timed_out", "error")
            or tracker.get("status") in ("timed_out", "error")
        )
        if failed_or_timeout and rkey in prior_repos and isinstance(prior_repos[rkey], dict):
            cached = dict(prior_repos[rkey])
            cached["stale"] = True
            cached["displayOnly"] = True
            cached["timed_out"] = bool(
                repo_entry.get("timed_out")
                or git_info.get("timed_out")
                or tracker.get("timed_out")
            )
            last_err = tracker.get("error") or git_info.get("error")
            if last_err:
                cached["lastError"] = last_err
            repo_entry = cached
            any_stale = True
        elif not failed_or_timeout:
            new_cache_repos[rkey] = repo_entry

        if repo_entry.get("tracker", {}).get("partialCoverage") is True:
            any_partial = True
        repos_list.append(repo_entry)

    for name, pinfo in list(providers_out.items()):
        if pinfo.get("status") in ("timed_out", "error"):
            if name in prior_providers and isinstance(prior_providers[name], dict):
                cached_p = dict(prior_providers[name])
                cached_p["stale"] = True
                cached_p["displayOnly"] = True
                cached_p["timed_out"] = bool(pinfo.get("timed_out"))
                if pinfo.get("error"):
                    cached_p["lastError"] = pinfo["error"]
                providers_out[name] = cached_p
                any_stale = True
        elif pinfo.get("status") == "ok":
            new_cache_providers[name] = pinfo

    return repos_list, new_cache_repos, new_cache_providers, any_stale, any_partial


def _collect_track_work_items(
    label: str,
    is_stale_repo: bool,
    tracker: dict[str, Any],
    repo_node: dict[str, Any],
    attention: list[dict[str, Any]],
    decisions_needed: list[dict[str, Any]],
    blocked_items: list[dict[str, Any]],
    in_flight: list[dict[str, Any]],
) -> None:
    queue_obj = tracker.get("queue")
    raw_rows = queue_obj.get("rows") if isinstance(queue_obj, dict) else None
    queue_rows = raw_rows if isinstance(raw_rows, list) else []
    for row in queue_rows:
        if not isinstance(row, dict):
            continue
        num = row.get("number")
        title = str(row.get("title", ""))
        raw_labels = row.get("labels")
        labels = [str(lb).strip().lower() for lb in raw_labels] if isinstance(raw_labels, list) else []
        raw_elig = row.get("eligibility")
        elig = raw_elig if isinstance(raw_elig, dict) else {}
        raw_reasons = elig.get("reasons")
        reasons = raw_reasons if isinstance(raw_reasons, list) else []
        reason_strs = [str(r).strip().lower() for r in reasons]
        if (
            title.lower().startswith("decide:")
            or "needs:owner" in labels
            or "owner-needed" in reason_strs
            or "decide" in labels
            or "type:decision" in labels
        ):
            decisions_needed.append({"repo": label, "issue": num, "title": title, "stale": is_stale_repo})
            attention.append({"title": f"[{label}#{num}] {title}", "severity": "high", "stale": is_stale_repo})
        elif elig.get("reviewDue"):
            decisions_needed.append({"repo": label, "issue": num, "title": f"Review due: {title}", "stale": is_stale_repo})
        elif any(_is_blocked_reason(r) for r in reasons):
            blocked_items.append({"repo": label, "issue": num, "title": title, "reasons": reasons, "stale": is_stale_repo})

    surfaced_stale_issues: set[Any] = set()
    claims_obj = tracker.get("claims")
    raw_claims = claims_obj.get("claims") if isinstance(claims_obj, dict) else None
    claims_list = raw_claims if isinstance(raw_claims, list) else []
    for cl in claims_list:
        if not isinstance(cl, dict):
            continue
        c_num = cl.get("number")
        c_title = str(cl.get("title", ""))
        c_state = str(cl.get("state", "live")).strip().lower()
        raw_fields = cl.get("fields")
        cl_fields = raw_fields if isinstance(raw_fields, dict) else {}
        in_flight.append(
            {
                "repo": label,
                "issue": c_num,
                "title": c_title,
                "identity": cl.get("identity", ""),
                "state": cl.get("state", "live"),
                "stale": is_stale_repo,
            }
        )
        repo_node["children"].append(
            {
                "name": f"#{c_num} ({cl.get('identity', 'claimed')})",
                "role": "worker",
                "status": "running" if c_state in ("live", "active") else "waiting",
                "provider": cl_fields.get("provider", ""),
            }
        )
        if _is_claim_stale(cl):
            surfaced_stale_issues.add(c_num)
            claim_label = c_state or "stale"
            summary = f"Claim {claim_label}: {c_title}" if c_title else f"Claim {claim_label}"
            attention.append({"title": f"[{label}#{c_num}] {summary}", "severity": "warn", "stale": is_stale_repo})
            blocked_items.append({"repo": label, "issue": c_num, "title": summary, "stale": is_stale_repo})

    claims_report = tracker.get("claimsReport")
    if not isinstance(claims_report, dict):
        return
    raw_quiet = claims_report.get("claimedButQuiet")
    quiet_items = raw_quiet if isinstance(raw_quiet, list) else []
    for quiet_item in quiet_items:
        if not isinstance(quiet_item, dict):
            continue
        q_num = quiet_item.get("number")
        if q_num in surfaced_stale_issues:
            continue
        surfaced_stale_issues.add(q_num)
        q_title = str(quiet_item.get("title", "")).strip()
        summary = f"Claimed but quiet: {q_title}" if q_title else "Claimed but quiet"
        attention.append({"title": f"[{label}#{q_num}] {summary}", "severity": "warn", "stale": is_stale_repo})
        blocked_items.append({"repo": label, "issue": q_num, "title": summary, "stale": is_stale_repo})


def _pr_has_failing_check(pr: dict[str, Any]) -> bool:
    rollup = pr.get("statusCheckRollup")
    if not isinstance(rollup, list):
        return False
    for chk in rollup:
        if not isinstance(chk, dict):
            continue
        conclusion = str(chk.get("conclusion", "")).upper()
        state = str(chk.get("state", "")).upper()
        if conclusion in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED") or state in ("FAILURE", "ERROR"):
            return True
    return False


def _collect_github_items(
    label: str,
    is_stale_repo: bool,
    tracker: dict[str, Any],
    repo_node: dict[str, Any],
    attention: list[dict[str, Any]],
    decisions_needed: list[dict[str, Any]],
    blocked_items: list[dict[str, Any]],
    in_flight: list[dict[str, Any]],
) -> None:
    raw_issues = tracker.get("issues")
    issues = raw_issues if isinstance(raw_issues, list) else []
    for iss in issues:
        if not isinstance(iss, dict):
            continue
        num = iss.get("number")
        title = str(iss.get("title", ""))
        raw_labels = iss.get("labels")
        labels = [
            str(lb.get("name", lb) if isinstance(lb, dict) else lb).strip().lower()
            for lb in (raw_labels if isinstance(raw_labels, list) else [])
        ]
        if (
            title.lower().startswith("decide:")
            or "needs:owner" in labels
            or "decide" in labels
            or "type:decision" in labels
        ):
            decisions_needed.append({"repo": label, "issue": num, "title": title, "stale": is_stale_repo})
            attention.append({"title": f"[{label}#{num}] {title}", "severity": "high", "stale": is_stale_repo})

    raw_prs = tracker.get("prs")
    prs = raw_prs if isinstance(raw_prs, list) else []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        pr_num = pr.get("number")
        pr_title = str(pr.get("title", ""))
        is_draft = bool(pr.get("isDraft", False))
        changes_req = str(pr.get("reviewDecision", "")).upper() == "CHANGES_REQUESTED"
        failing_ci = _pr_has_failing_check(pr)
        in_flight.append(
            {
                "repo": label,
                "pr": pr_num,
                "title": pr_title,
                "draft": is_draft,
                "stale": is_stale_repo,
            }
        )
        repo_node["children"].append(
            {
                "name": f"PR #{pr_num}: {pr_title}",
                "role": "pr",
                "status": "error" if failing_ci else ("warn" if changes_req else ("draft" if is_draft else "open")),
            }
        )
        if failing_ci or changes_req:
            why = "failing CI" if failing_ci else "changes requested"
            if failing_ci and changes_req:
                why = "failing CI, changes requested"
            summary = f"PR #{pr_num} ({why}): {pr_title}"
            attention.append({"title": f"[{label}] {summary}", "severity": "warn", "stale": is_stale_repo})
            blocked_items.append({"repo": label, "title": summary, "stale": is_stale_repo})


def _collect_repo_briefing_items(
    repo_entry: dict[str, Any],
    attention: list[dict[str, Any]],
    decisions_needed: list[dict[str, Any]],
    blocked_items: list[dict[str, Any]],
    in_flight: list[dict[str, Any]],
) -> dict[str, Any]:
    label = repo_entry.get("repoSlug") or repo_entry.get("name") or "repo"
    is_stale_repo = repo_entry.get("stale") is True
    raw_git = repo_entry.get("git")
    git_info = raw_git if isinstance(raw_git, dict) else {}
    raw_tracker = repo_entry.get("tracker")
    tracker = raw_tracker if isinstance(raw_tracker, dict) else {}
    t_mode = tracker.get("mode", "none")

    if is_stale_repo:
        last_err = str(repo_entry.get("lastError", "")).strip()
        detail = "Live probe timed out or errored; cached data is display-only and never authoritative."
        title_suffix = f" ({last_err})" if last_err else ""
        if last_err:
            detail = f"{detail} Last error: {last_err}"
        attention.append(
            {
                "title": f"[{label}] [stale] Cached display-only briefing snapshot",
                "severity": "warn",
                "stale": True,
                "detail": detail,
            }
        )
        blocked_items.append(
            {"repo": label, "title": f"[stale] Live probe timed out or errored (display-only cache){title_suffix}", "stale": True}
        )
    elif git_info.get("status") in ("timed_out", "error"):
        g_detail = str(git_info.get("error") or f"Git probe {git_info.get('status')}")
        attention.append({"title": f"[{label}] Git probe {git_info.get('status')}", "severity": "danger", "detail": g_detail})
        blocked_items.append({"repo": label, "title": f"Git probe {git_info.get('status')}: {g_detail}"})
    elif tracker.get("status") in ("timed_out", "error"):
        detail = str(tracker.get("error") or f"Tracker probe {tracker.get('status')}")
        attention.append({"title": f"[{label}] Tracker probe {tracker.get('status')}", "severity": "danger", "detail": detail})
        blocked_items.append({"repo": label, "title": f"Tracker probe {tracker.get('status')}: {detail}"})

    if tracker.get("partialCoverage") is True:
        cov_label = tracker.get("coverage", "partial")
        detail_parts = [
            str(tracker[k])
            for k in ("issuesError", "prsError", "queueError", "claimsError")
            if tracker.get(k)
        ]
        if tracker.get("claimsTimedOut") is True:
            detail_parts.append("claims probe timed out")
        p_detail = "; ".join(detail_parts) or "Incomplete tracker coverage; verify before admission/close."
        attention.append(
            {
                "title": f"[{label}] Tracker queue [partial coverage] ({cov_label})",
                "severity": "warn",
                "partialCoverage": True,
                "detail": str(p_detail),
            }
        )
        blocked_items.append(
            {
                "repo": label,
                "title": f"Tracker queue [partial coverage] ({cov_label})",
                "partialCoverage": True,
            }
        )

    if tracker.get("orchestrationWarning"):
        attention.append(
            {
                "title": f"[{label}] .agents/orchestration.json invalid; fell back to github",
                "severity": "warn",
                "detail": str(tracker["orchestrationWarning"]),
            }
        )
    if tracker.get("trackWorkWarning"):
        attention.append(
            {
                "title": f"[{label}] track-work skillDir rejected; fell back to generic gh",
                "severity": "warn",
                "detail": str(tracker["trackWorkWarning"]),
            }
        )

    has_git_err = git_info.get("status") in ("timed_out", "error")
    repo_status = (
        "warn" if (is_stale_repo or tracker.get("partialCoverage"))
        else ("error" if has_git_err or tracker.get("status") not in ("ok", "no-github-remote") else "ok")
    )
    repo_node: dict[str, Any] = {
        "name": label,
        "role": "repo",
        "status": repo_status,
        "branch": git_info.get("branch", ""),
        "children": [],
    }
    if t_mode == "track-work":
        _collect_track_work_items(label, is_stale_repo, tracker, repo_node, attention, decisions_needed, blocked_items, in_flight)
    elif t_mode == "github":
        _collect_github_items(label, is_stale_repo, tracker, repo_node, attention, decisions_needed, blocked_items, in_flight)
    return repo_node


def _run_parallel_probes(
    roots: Sequence[Path],
    fleet_cfg: dict[str, Any],
    jpath: Path,
    deadline: float,
    source_env: Mapping[str, str],
    *,
    min_stale_report_budget: float,
) -> tuple[dict[str, Any], dict[int, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Run bounded parallel journal, repo, and native provider probes until deadline."""
    raw_providers_cfg = fleet_cfg.get("providers")
    providers_cfg = raw_providers_cfg if isinstance(raw_providers_cfg, dict) else {}
    max_workers = max(4, len(roots) + len(providers_cfg) + 2)
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    futures: dict[concurrent.futures.Future[Any], tuple[str, str]] = {}
    try:
        futures[pool.submit(_probe_journal, jpath)] = ("journal", "journal")
        for idx, repo in enumerate(roots):
            try:
                repo_key = str(_expand_path_checked(repo, "repo root", env=source_env))
            except ValueError:
                raw_repo = os.fspath(repo)
                repo_key = raw_repo if "\x00" in raw_repo else str(Path(os.path.abspath(raw_repo)))
            fut = pool.submit(
                _probe_repo,
                repo,
                fleet_cfg,
                deadline,
                source_env,
                roots,
                min_stale_report_budget=min_stale_report_budget,
            )
            futures[fut] = ("repo", f"{idx}:{repo_key}")
        for name, cfg in providers_cfg.items():
            if isinstance(cfg, dict):
                fut = pool.submit(
                    _probe_native_provider,
                    str(name),
                    cfg,
                    deadline,
                    env=source_env,
                    repo_roots=roots,
                )
                futures[fut] = ("provider", str(name))

        done, not_done = concurrent.futures.wait(
            futures.keys(),
            timeout=max(0.0, deadline - time.monotonic()),
        )
        for fut in not_done:
            fut.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    journal_defaults: dict[str, Any] = {
        "mode": "attended",
        "decisions": [],
        "waits": [],
        "sessionPointers": [],
        "rateLimits": [],
        "relaunches": [],
    }
    journal_info: dict[str, Any] = {**journal_defaults, "status": "timed_out", "timed_out": True}
    repos_by_idx: dict[int, dict[str, Any]] = {}
    providers_out: dict[str, dict[str, Any]] = {}

    for fut, (kind, ident) in futures.items():
        if fut in done and not fut.cancelled():
            try:
                val = fut.result()
            except Exception as exc:
                val = {"status": "error", "error": str(exc)}
        else:
            val = {"status": "timed_out", "timed_out": True}

        if kind == "journal":
            if isinstance(val, dict):
                journal_info = {**journal_defaults, **val}
        elif kind == "repo":
            idx_str, repo_key = ident.split(":", 1)
            idx = int(idx_str)
            if "repoRoot" not in val:
                val = {
                    "repoRoot": repo_key,
                    "name": Path(repo_key).name,
                    "git": {"status": "timed_out", "timed_out": True},
                    "tracker": {"status": "timed_out", "timed_out": True, "mode": "unknown"},
                    "timed_out": True,
                }
            repos_by_idx[idx] = val
        elif kind == "provider":
            if "provider" not in val:
                val["provider"] = ident
            providers_out[ident] = val

    return journal_info, repos_by_idx, providers_out


def _collect_journal_briefing_items(
    journal_info: Mapping[str, Any],
    blocked_items: list[dict[str, Any]],
    in_flight: list[dict[str, Any]],
    tree_children: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Populate blocked waits, session-pointer nodes, and rate-limit records from journal state."""
    for wait in journal_info.get("waits", []) or []:
        blocked_items.append(
            {
                "repo": wait.get("repo", ""),
                "issue": wait.get("issue"),
                "title": f"Waiting on {wait.get('who', 'external')}: {wait.get('ends_when', '')}",
            }
        )
    sp_nodes: list[dict[str, Any]] = []
    for sp in journal_info.get("sessionPointers", []) or []:
        sp_title = f"{sp.get('role', 'worker')} {sp.get('provider', '')}:{sp.get('session_id', '')} ({sp.get('host', 'local')})"
        in_flight.append({"repo": sp.get("repo", ""), "issue": sp.get("issue"), "title": sp_title})
        sp_nodes.append(
            {
                "name": sp_title,
                "role": str(sp.get("role", "worker")),
                "status": str(sp.get("status", "running")),
                "provider": str(sp.get("provider", "")),
            }
        )
    if sp_nodes:
        tree_children.append({"name": "Session Pointers", "role": "sessions", "status": "active", "children": sp_nodes})
    return [
        {
            "provider": rl.get("provider", "provider"),
            "statusCode": rl.get("status_code", 429),
            "backoffUntil": rl.get("backoff_until", "n/a"),
        }
        for rl in (journal_info.get("rateLimits", []) or [])
    ]


def collect_briefing(
    repo_roots: Sequence[Path] | None = None,
    *,
    fleet_config_path: Path | None = None,
    journal_path: Path | None = None,
    cache_path: Path | None = None,
    env: Mapping[str, str] | None = None,
    global_timeout: float = GLOBAL_TIMEOUT_SECONDS,
    min_stale_report_budget: float = STALE_REPORT_MIN_REMAINING_SECONDS,
) -> dict[str, Any]:
    """Collect parallel bounded git, tracker, native CLI, and journal briefing state."""
    source_env = os.environ if env is None else env
    roots = [Path.cwd()] if not repo_roots else [Path(r) for r in repo_roots]
    fleet_path = _expand_path_checked(default_fleet_config_path(source_env) if fleet_config_path is None else fleet_config_path, "fleet.json", env=source_env)
    jpath = _expand_path_checked(default_journal_path(source_env) if journal_path is None else journal_path, "journal", env=source_env)
    cpath = _expand_path_checked(default_cache_path(source_env) if cache_path is None else cache_path, "cache", env=source_env)

    fleet_cfg: dict[str, Any] = {}
    fleet_error: str | None = None
    try:
        loaded_fleet = _load_json_regular(fleet_path, "fleet.json", missing_ok=True, env=source_env)
        if isinstance(loaded_fleet, dict):
            fleet_cfg = loaded_fleet
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        fleet_cfg = {}
        fleet_error = _REDACT.scrub_secrets(str(exc))[:300]

    prior_cache = _load_prior_cache(cpath, env=source_env)
    raw_prior_repos = prior_cache.get("repos")
    prior_repos = raw_prior_repos if isinstance(raw_prior_repos, dict) else {}
    raw_prior_providers = prior_cache.get("providers")
    prior_providers = raw_prior_providers if isinstance(raw_prior_providers, dict) else {}

    t0 = time.monotonic()
    deadline = t0 + max(0.05, global_timeout)
    journal_info, repos_by_idx, providers_out = _run_parallel_probes(
        roots,
        fleet_cfg,
        jpath,
        deadline,
        source_env,
        min_stale_report_budget=min_stale_report_budget,
    )

    repos_list, new_cache_repos, new_cache_providers, any_stale, any_partial = _merge_cached_results(
        repos_by_idx, providers_out, prior_repos, prior_providers
    )
    _save_cache(
        cpath,
        {
            "updatedAt": _utc_now(),
            "repos": new_cache_repos,
            "providers": new_cache_providers,
        },
    )

    attention: list[dict[str, Any]] = []
    decisions_needed: list[dict[str, Any]] = []
    blocked_items: list[dict[str, Any]] = []
    in_flight: list[dict[str, Any]] = []
    shipped: list[dict[str, Any]] = []
    if fleet_error:
        attention.append({"title": "fleet.json failed to load", "severity": "danger", "detail": fleet_error})
        blocked_items.append({"repo": "", "title": f"fleet.json error: {fleet_error}"})
    tree_children = [
        _collect_repo_briefing_items(repo_entry, attention, decisions_needed, blocked_items, in_flight)
        for repo_entry in repos_list
    ]
    rate_limits = _collect_journal_briefing_items(journal_info, blocked_items, in_flight, tree_children)

    quotas: dict[str, dict[str, Any]] = {
        pname: {
            "status": pinfo.get("status", "unknown"),
            "cap": pinfo.get("cap"),
            "summary": pinfo.get("summary") or pinfo.get("status", "unknown"),
            "detail": pinfo.get("error") or pinfo.get("lastError") or "",
            "stale": bool(pinfo.get("stale", False)),
        }
        for pname, pinfo in providers_out.items()
    }

    state: dict[str, Any] = {
        "generatedAt": _utc_now(),
        "mode": journal_info.get("mode", "attended"),
        "goal": f"Fleet briefing across {len(repos_list)} repo(s)",
        "stale": any_stale,
        "partialCoverage": any_partial,
        "elapsedSeconds": round(time.monotonic() - t0, 3),
        "attention": attention,
        "decisions": decisions_needed,
        "blocked": blocked_items,
        "shipped": shipped,
        "inFlight": in_flight,
        "rateLimits": rate_limits,
        "quotas": quotas,
        "providers": providers_out,
        "repos": repos_list,
        "journal": journal_info,
        "tree": {"name": "Chief", "role": "chief", "status": "active", "children": tree_children},
    }
    if fleet_error:
        state["fleetError"] = fleet_error
    return _REDACT.scrub_data(state)


def render_markdown(state: dict[str, Any]) -> str:
    """Render concise priority-ordered inline Markdown executive briefing delta."""
    scrubbed = _REDACT.scrub_data(state)
    banners: list[str] = []
    if scrubbed.get("stale"):
        banners.append("[stale]")
    if scrubbed.get("partialCoverage"):
        banners.append("[partial coverage]")
    banner_suffix = (" " + " ".join(banners)) if banners else ""

    lines: list[str] = [
        f"# Executive Briefing ({_flat_text(scrubbed.get('mode', 'attended'))}){banner_suffix}",
        f"_Generated: {_flat_text(scrubbed.get('generatedAt', ''))}_",
        "",
        "## Needs Your Decision",
    ]
    decisions = scrubbed.get("decisions") or []
    if decisions:
        for item in decisions:
            tag = " [stale]" if item.get("stale") else ""
            ref = f"#{_flat_text(item['issue'])} " if item.get("issue") is not None else ""
            repo_pfx = f"[{_flat_text(item['repo'])}] " if item.get("repo") else ""
            lines.append(f"- {repo_pfx}{ref}{_flat_text(item.get('title', ''))}{tag}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Blocked / Red"])
    blocked = scrubbed.get("blocked") or []
    if blocked:
        for item in blocked:
            title = _flat_text(item.get("title", ""))
            tags = ""
            if item.get("stale") and "[stale]" not in title:
                tags += " [stale]"
            if item.get("partialCoverage") and "[partial coverage]" not in title:
                tags += " [partial coverage]"
            ref = f"#{_flat_text(item['issue'])} " if item.get("issue") is not None else ""
            repo_pfx = f"[{_flat_text(item['repo'])}] " if item.get("repo") else ""
            lines.append(f"- {repo_pfx}{ref}{title}{tags}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Shipped & Verified"])
    shipped = scrubbed.get("shipped") or []
    if shipped:
        for item in shipped:
            ref = f"#{_flat_text(item['issue'])} " if item.get("issue") is not None else ""
            repo_pfx = f"[{_flat_text(item['repo'])}] " if item.get("repo") else ""
            lines.append(f"- {repo_pfx}{ref}{_flat_text(item.get('title', ''))}")
    else:
        lines.append("- None.")

    lines.extend(["", "## In Flight"])
    in_flight = scrubbed.get("inFlight") or []
    if in_flight:
        for item in in_flight:
            draft_tag = " [draft]" if item.get("draft") else ""
            tag = " [stale]" if item.get("stale") else ""
            repo_pfx = f"[{_flat_text(item['repo'])}] " if item.get("repo") else ""
            if item.get("pr") is not None:
                ref = f"PR #{_flat_text(item['pr'])} "
            elif item.get("issue") is not None:
                ref = f"#{_flat_text(item['issue'])} "
            else:
                ref = ""
            ident = f" ({_flat_text(item['identity'])})" if item.get("identity") else ""
            lines.append(f"- {repo_pfx}{ref}{_flat_text(item.get('title', ''))}{draft_tag}{ident}{tag}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Provider Headroom"])
    quotas = scrubbed.get("quotas") or {}
    rate_limits = scrubbed.get("rateLimits") or []
    wrote_headroom = False
    if isinstance(quotas, dict) and quotas:
        for name, info in sorted(quotas.items()):
            if not isinstance(info, dict):
                continue
            tag = " [stale]" if info.get("stale") else ""
            cap_str = f" (cap {_flat_text(info['cap'])})" if info.get("cap") is not None else ""
            summary = _flat_text(info.get("summary", info.get("status", "unknown")))
            detail = _flat_text(info.get("detail", ""))
            detail_suffix = f" — {detail}" if detail else ""
            lines.append(f"- **{_flat_text(name)}**{cap_str}: {summary}{detail_suffix}{tag}")
            wrote_headroom = True
    for rl in rate_limits:
        if not isinstance(rl, dict):
            continue
        lines.append(
            f"- Rate limit {_flat_text(rl.get('statusCode', 429))} on {_flat_text(rl.get('provider', 'provider'))} "
            f"(backoff until {_flat_text(rl.get('backoffUntil', 'n/a'))})"
        )
        wrote_headroom = True
    if not wrote_headroom:
        lines.append("- No providers configured in fleet.json.")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Collect parallel executive /briefing deltas and/or write a static 0600 strict-CSP HTML snapshot."
    )
    parser.add_argument(
        "--collect",
        action="store_true",
        help="Run parallel read-only briefing collection (2s git / 3s native / 5s tracker / 8s global ceiling).",
    )
    parser.add_argument(
        "--repo-root",
        action="append",
        type=Path,
        default=None,
        help="Repository root to inspect (repeatable; defaults to current working directory).",
    )
    parser.add_argument(
        "--fleet-config",
        type=Path,
        default=None,
        help="Path to private fleet.json (defaults to ~/.config/skills-ii/fleet.json).",
    )
    parser.add_argument(
        "--journal",
        type=Path,
        default=None,
        help="Path to chief-journal.jsonl (defaults to ~/.local/state/skills-ii/chief-journal.jsonl).",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=None,
        help="Path to display-only 0600 briefing-cache.json.",
    )
    parser.add_argument(
        "--state-json",
        type=Path,
        default=None,
        help="Path to JSON state object file for static snapshot mode (symlinks refused).",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=None,
        help="Write a 0600 portable HTML snapshot to this path.",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="Output format for --collect stdout (default: markdown).",
    )
    args = parser.parse_args(argv)

    if not args.collect and args.snapshot is None:
        sys.stderr.write("Error: specify --collect and/or --snapshot.\n")
        return 2

    try:
        if args.collect:
            state = collect_briefing(
                repo_roots=args.repo_root,
                fleet_config_path=args.fleet_config,
                journal_path=args.journal,
                cache_path=args.cache,
            )
            if args.snapshot is not None:
                write_snapshot(args.snapshot, state)
            if args.format == "json":
                sys.stdout.write(json.dumps(state, indent=2) + "\n")
            else:
                sys.stdout.write(render_markdown(state))
        else:
            state = _load_json_regular(args.state_json, "--state-json") if args.state_json is not None else {}
            if state is None:
                raise ValueError("Missing briefing state payload.")
            write_snapshot(args.snapshot, state)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
