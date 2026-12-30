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
try:
    import pwd
except ImportError:  # pragma: no cover - non-POSIX
    pwd = None  # type: ignore[assignment]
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
_DARWIN_SYS_LINKS = frozenset({Path("/tmp"), Path("/var"), Path("/etc")})  # nosec B108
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
    raw = env.get("HOME", "")
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and "\x00" not in stripped and ".." not in stripped.replace("\\", "/").split("/") and stripped.startswith("/"):
            return _norm_path(stripped).rstrip("/") or "/"
    if pwd is not None:
        try:
            pw = pwd.getpwuid(os.getuid()).pw_dir
            if isinstance(pw, str) and pw and "\x00" not in pw and ".." not in pw.replace("\\", "/").split("/") and pw.startswith("/"):
                return _norm_path(pw).rstrip("/") or "/"
        except (KeyError, OSError):
            pass
    return "/"


def _default_xdg_dir(env: Mapping[str, str], key: str, fallback_rel: str) -> Path:
    home = _validated_home(env)
    val = env.get(key, "").strip()
    if val and "\x00" not in val and ".." not in val.replace("\\", "/").split("/"):
        if not (val.startswith("~") and not (val == "~" or val.startswith("~/"))):
            exp = _norm_path(_expand_home(val, home))
            if exp.startswith("/"):
                return Path(exp)
    return Path(home) / fallback_rel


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
    raw = os.fspath(path)
    if "\x00" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise ValueError(f"Refusing parent traversal/NUL in {label}: {path}")
    if raw.startswith("~") and not (raw == "~" or raw.startswith("~/")):
        raise ValueError(f"Refusing unsupported tilde user expansion in {label}: {path}")
    if raw == "~" or raw.startswith("~/"):
        src_env = os.environ if env is None else env
        expanded = _expand_home(raw, _validated_home(src_env))
    else:
        expanded = raw
    return Path(os.path.abspath(expanded))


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
            if _GITHUB_SLUG_RE.match(slug):
                return slug
            return None
    return None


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


def _env_abs_paths(env: Mapping[str, str], keys: Sequence[str], home: str) -> list[str]:
    out: list[str] = []
    for key in keys:
        val = env.get(key, "").strip()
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


def _gemini_roots(env: Mapping[str, str], home: str) -> list[str]:
    roots: list[str] = [f"{home}/.gemini"]
    for env_root in _env_abs_paths(env, _GEMINI_ENV_VARS, home):
        for cand in (env_root, f"{env_root}/.gemini"):
            norm = _norm_path(cand)
            if norm not in roots:
                roots.append(norm)
    return roots


def _has_unsafe_symlink(path: Path) -> bool:
    abs_path = Path(os.path.abspath(os.fspath(path)))
    for cur in list(reversed(abs_path.parents)) + [abs_path]:
        try:
            if cur.is_symlink():
                if (
                    cur != abs_path
                    and sys.platform == "darwin"
                    and cur in _DARWIN_SYS_LINKS
                    and os.lstat(cur).st_uid == 0
                ):
                    continue
                return True
            if cur != abs_path and cur.exists() and not cur.is_dir():
                return True
        except OSError:
            return True
    return False


def _chief_writable_roots(env: Mapping[str, str]) -> list[str]:
    home = _validated_home(env)
    roots: list[str] = []
    cfg_bases = _env_abs_paths(env, ("XDG_CONFIG_HOME",), home) or [f"{home}/.config"]
    state_bases = _env_abs_paths(env, ("XDG_STATE_HOME",), home) or [f"{home}/.local/state"]
    for ns in _CHIEF_NAMESPACES:
        for base in (*cfg_bases, *state_bases, f"{home}/.config", f"{home}/.local/state"):
            roots.append(f"{base}/{ns}")
    for gemini_root in _gemini_roots(env, home):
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
    if not raw_text or "\x00" in raw_text:
        raise ValueError("trackWork.skillDir is empty or contains NUL")
    if ".." in raw_text.replace("\\", "/").split("/"):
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
        shell=False,
        timeout=max(0.05, timeout),
        check=False,
    )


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

    git_base = ["git", "-C", str(repo_path), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"]
    git_deadline = min(deadline, time.monotonic() + GIT_TIMEOUT_SECONDS)
    origin_url: str | None = None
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
        git_info = _parse_git_status_porcelain(st_proc.stdout if st_proc.returncode == 0 else "")
        git_info["worktreeCount"] = _parse_worktrees(wt_proc.stdout) if wt_proc.returncode == 0 else 0
        git_info["status"] = "ok" if st_proc.returncode == 0 else "error"
        if rem_proc.returncode == 0:
            origin_url = rem_proc.stdout.strip()
        result["git"] = git_info
    except subprocess.TimeoutExpired:
        result["git"] = {"status": "timed_out", "timed_out": True}
        return result
    except OSError as exc:
        result["git"] = {"status": "error", "error": str(exc)}
        return result

    repo_slug = parse_github_remote(origin_url)
    result["repoSlug"] = repo_slug
    if repo_slug is None:
        result["tracker"] = {"status": "no-github-remote", "mode": "none"}
        return result

    orch_kind = "github"
    try:
        orch_cfg = _load_json_regular(repo_path / ".agents" / "orchestration.json", "orchestration.json", missing_ok=True, env=env)
        if isinstance(orch_cfg, dict):
            tracker_block = orch_cfg.get("tracker")
            if isinstance(tracker_block, dict) and isinstance(tracker_block.get("kind"), str):
                orch_kind = tracker_block["kind"].strip().lower()
    except (ValueError, OSError, json.JSONDecodeError):
        orch_kind = "github"

    tw_cfg = fleet_cfg.get("trackWork") if isinstance(fleet_cfg.get("trackWork"), dict) else {}
    use_track_work = False
    tw_scripts: tuple[Path, Path, Path] | None = None
    tw_validation_error: str | None = None
    if orch_kind == "track-work" and tw_cfg.get("installed") is True and tw_cfg.get("skillDir"):
        try:
            tw_scripts = validate_track_work_skill_dir(tw_cfg["skillDir"], env=env, repo_roots=repo_roots)
            use_track_work = True
        except ValueError as exc:
            tw_validation_error = str(exc)

    tracker_deadline = min(deadline, time.monotonic() + TRACKER_TIMEOUT_SECONDS)
    if use_track_work and tw_scripts is not None:
        _, queue_script, issue_script = tw_scripts
        try:
            node_bin = _validate_binary_token(tw_cfg.get("nodeBinary"), "node", env=env, repo_roots=repo_roots)
            q_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
            if q_timeout <= 0:
                result["tracker"] = {"status": "timed_out", "timed_out": True, "mode": "track-work"}
                return result
            # Exact 2 arguments after queue.mjs: --repo <O/R> (NEVER --json).
            q_proc = _run_readonly_cmd(
                [node_bin, str(queue_script), "--repo", repo_slug],
                timeout=q_timeout,
                cwd=repo_path,
            )
            if q_proc.returncode not in (0, 6):
                result["tracker"] = {
                    "status": "error",
                    "mode": "track-work",
                    "exitCode": q_proc.returncode,
                    "error": _REDACT.scrub_secrets((q_proc.stderr or q_proc.stdout).strip())[:400],
                }
                return result

            queue_data = json.loads(q_proc.stdout) if q_proc.stdout.strip() else {}
            coverage = queue_data.get("coverage") if isinstance(queue_data, dict) else None
            partial_coverage = (q_proc.returncode == 6) or (coverage not in (None, "complete"))

            c_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
            claims_data: dict[str, Any] = {}
            claims_error: str | None = None
            claims_timed_out = False
            if c_timeout <= 0:
                partial_coverage = True
                claims_timed_out = True
            else:
                try:
                    c_proc = _run_readonly_cmd(
                        [node_bin, str(issue_script), "claims", "--json", "--repo", repo_slug],
                        timeout=c_timeout,
                        cwd=repo_path,
                    )
                except subprocess.TimeoutExpired:
                    partial_coverage = True
                    claims_timed_out = True
                else:
                    if c_proc.returncode not in (0, 6):
                        partial_coverage = True
                        claims_error = _REDACT.scrub_secrets((c_proc.stderr or c_proc.stdout).strip())[:400] or f"exit {c_proc.returncode}"
                    elif not c_proc.stdout.strip():
                        partial_coverage = True
                        claims_error = "empty claims output"
                    else:
                        try:
                            claims_data = json.loads(c_proc.stdout)
                        except json.JSONDecodeError as exc:
                            partial_coverage = True
                            claims_error = f"invalid claims JSON: {exc}"
                        else:
                            if c_proc.returncode == 6:
                                partial_coverage = True
                            cov_obj = claims_data.get("coverage")
                            if isinstance(cov_obj, dict) and cov_obj.get("complete") is False:
                                partial_coverage = True

            claims_report: dict[str, Any] | None = None
            global_left = deadline - time.monotonic()
            if _has_stale_or_quiet_claims(queue_data, claims_data) and global_left >= min_stale_report_budget:
                r_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
                if r_timeout > 0:
                    try:
                        r_proc = _run_readonly_cmd(
                            [node_bin, str(issue_script), "report", "--claims-only", "--json", "--repo", repo_slug],
                            timeout=r_timeout,
                            cwd=repo_path,
                        )
                    except subprocess.TimeoutExpired:
                        partial_coverage = True
                    else:
                        if r_proc.returncode in (0, 6) and r_proc.stdout.strip():
                            try:
                                claims_report = json.loads(r_proc.stdout)
                            except json.JSONDecodeError:
                                partial_coverage = True
                            else:
                                if r_proc.returncode == 6:
                                    partial_coverage = True
                        elif r_proc.returncode not in (0, 6):
                            partial_coverage = True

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
            if claims_timed_out:
                tracker_result["claimsTimedOut"] = True
            result["tracker"] = tracker_result
        except subprocess.TimeoutExpired:
            result["tracker"] = {"status": "timed_out", "timed_out": True, "mode": "track-work"}
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            result["tracker"] = {"status": "error", "mode": "track-work", "error": str(exc)}
        return result

    # Generic GitHub fallback via gh CLI
    try:
        i_timeout = _remaining(tracker_deadline, TRACKER_TIMEOUT_SECONDS)
        if i_timeout <= 0:
            result["tracker"] = {"status": "timed_out", "timed_out": True, "mode": "github"}
            return result
        issues_proc = _run_readonly_cmd(
            [
                "gh", "issue", "list", "--repo", repo_slug,
                "--state", "open", "--limit", "50",
                "--json", "number,title,labels,updatedAt",
            ],
            timeout=i_timeout,
        )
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
        if issues_proc.returncode != 0:
            result["tracker"] = {
                "status": "error",
                "mode": "github",
                "error": _REDACT.scrub_secrets((issues_proc.stderr or issues_proc.stdout).strip())[:400],
            }
            if tw_validation_error:
                result["tracker"]["trackWorkWarning"] = tw_validation_error
            return result
        issues = json.loads(issues_proc.stdout) if issues_proc.stdout.strip() else []
        prs = (
            json.loads(prs_proc.stdout)
            if prs_proc is not None and prs_proc.returncode == 0 and prs_proc.stdout.strip()
            else []
        )
        tracker_entry: dict[str, Any] = {
            "status": "ok",
            "mode": "github",
            "issues": issues if isinstance(issues, list) else [],
            "prs": prs if isinstance(prs, list) else [],
        }
        if tw_validation_error:
            tracker_entry["trackWorkWarning"] = tw_validation_error
        result["tracker"] = tracker_entry
    except subprocess.TimeoutExpired:
        result["tracker"] = {"status": "timed_out", "timed_out": True, "mode": "github"}
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        result["tracker"] = {"status": "error", "mode": "github", "error": str(exc)}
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
    inactive = _JOURNAL._INACTIVE_STATUSES
    for idx, ev in enumerate(events):
        kind = ev.get("kind")
        data = ev.get("data", {})
        ts = ev.get("ts")
        status = str(data.get("status", "")).strip().lower()
        if kind == "mode" and isinstance(data.get("mode"), str):
            summary["mode"] = data["mode"]
        elif kind == "briefing_cursor":
            summary["briefingCursor"] = {"ts": ts, **data}
        elif kind == "decision":
            summary["decisions"].append({"ts": ts, **data})
        elif kind == "wait":
            raw_key = (data.get("repo"), data.get("issue"), data.get("who"))
            key = raw_key if any(v is not None for v in raw_key) else ("__unique__", idx)
            if data.get("resolved") is True or data.get("active") is False or status in inactive:
                waits.pop(key, None)
            else:
                waits[key] = {"ts": ts, **data}
        elif kind == "session_pointer":
            raw_key = (data.get("repo"), data.get("host"), data.get("provider"), data.get("session_id"))
            key = raw_key if any(v is not None for v in raw_key) else ("__unique__", idx)
            if data.get("active") is False or status in inactive:
                sessions.pop(key, None)
            else:
                sessions[key] = {"ts": ts, **data}
        elif kind == "rate_limit":
            summary["rateLimits"].append({"ts": ts, **data})
        elif kind == "relaunch":
            summary["relaunches"].append({"ts": ts, **data})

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
    try:
        loaded_fleet = _load_json_regular(fleet_path, "fleet.json", missing_ok=True, env=source_env)
        if isinstance(loaded_fleet, dict):
            fleet_cfg = loaded_fleet
    except (ValueError, OSError, json.JSONDecodeError):
        fleet_cfg = {}

    prior_cache = _load_prior_cache(cpath, env=source_env)
    prior_repos = prior_cache.get("repos") if isinstance(prior_cache.get("repos"), dict) else {}
    prior_providers = prior_cache.get("providers") if isinstance(prior_cache.get("providers"), dict) else {}

    t0 = time.monotonic()
    deadline = t0 + max(0.05, global_timeout)

    providers_cfg = fleet_cfg.get("providers") if isinstance(fleet_cfg.get("providers"), dict) else {}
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

    journal_info: dict[str, Any] = {
        "status": "timed_out",
        "timed_out": True,
        "mode": "attended",
        "decisions": [],
        "waits": [],
        "sessionPointers": [],
        "rateLimits": [],
        "relaunches": [],
    }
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
            journal_info = val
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

    # Merge display-only [stale] cache on per-source timeout/error; prepare fresh cache snapshot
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
            if tracker.get("error"):
                cached["lastError"] = tracker["error"]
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
                providers_out[name] = cached_p
                any_stale = True
        elif pinfo.get("status") == "ok":
            new_cache_providers[name] = pinfo

    _save_cache(
        cpath,
        {
            "updatedAt": _utc_now(),
            "repos": new_cache_repos,
            "providers": new_cache_providers,
        },
    )

    # Assemble structured briefing sections
    attention: list[dict[str, Any]] = []
    decisions_needed: list[dict[str, Any]] = []
    blocked_items: list[dict[str, Any]] = []
    in_flight: list[dict[str, Any]] = []
    shipped: list[dict[str, Any]] = []
    tree_children: list[dict[str, Any]] = []

    for repo_entry in repos_list:
        label = repo_entry.get("repoSlug") or repo_entry.get("name") or "repo"
        is_stale_repo = repo_entry.get("stale") is True
        tracker = repo_entry.get("tracker") if isinstance(repo_entry.get("tracker"), dict) else {}
        t_mode = tracker.get("mode", "none")

        if is_stale_repo:
            attention.append(
                {
                    "title": f"[{label}] [stale] Cached display-only briefing snapshot",
                    "severity": "warn",
                    "stale": True,
                    "detail": "Live probe timed out or errored; cached data is display-only and never authoritative.",
                }
            )
            blocked_items.append(
                {"repo": label, "title": "[stale] Live probe timed out or errored (display-only cache)", "stale": True}
            )
        elif tracker.get("status") in ("timed_out", "error"):
            detail = tracker.get("error") or "Tracker probe timed out"
            attention.append({"title": f"[{label}] Tracker probe {tracker.get('status')}", "severity": "danger", "detail": detail})
            blocked_items.append({"repo": label, "title": f"Tracker probe {tracker.get('status')}: {detail}"})

        if tracker.get("partialCoverage") is True:
            cov_label = tracker.get("coverage", "partial")
            attention.append(
                {
                    "title": f"[{label}] Tracker queue [partial coverage] ({cov_label})",
                    "severity": "warn",
                    "partialCoverage": True,
                    "detail": "track-work exited 6 or reported incomplete coverage; verify before admission/close.",
                }
            )
            blocked_items.append(
                {
                    "repo": label,
                    "title": f"Tracker queue [partial coverage] ({cov_label})",
                    "partialCoverage": True,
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

        repo_node: dict[str, Any] = {
            "name": label,
            "role": "repo",
            "status": "warn" if (is_stale_repo or tracker.get("partialCoverage")) else ("ok" if tracker.get("status") in ("ok", "no-github-remote") else "error"),
            "branch": repo_entry.get("git", {}).get("branch", ""),
            "children": [],
        }

        if t_mode == "track-work":
            queue_rows = (tracker.get("queue") or {}).get("rows") or []
            for row in queue_rows:
                if not isinstance(row, dict):
                    continue
                num = row.get("number")
                title = str(row.get("title", ""))
                labels = [str(lb).strip().lower() for lb in (row.get("labels") or [])]
                elig = row.get("eligibility") if isinstance(row.get("eligibility"), dict) else {}
                reasons = elig.get("reasons") or []
                reason_strs = [str(r).strip().lower() for r in reasons]
                if (
                    title.lower().startswith("decide:")
                    or "needs:owner" in labels
                    or "owner-needed" in reason_strs
                    or "decide" in labels
                    or "type:decision" in labels
                ):
                    item = {"repo": label, "issue": num, "title": title, "stale": is_stale_repo}
                    decisions_needed.append(item)
                    attention.append({"title": f"[{label}#{num}] {title}", "severity": "high", "stale": is_stale_repo})
                elif elig.get("reviewDue"):
                    decisions_needed.append({"repo": label, "issue": num, "title": f"Review due: {title}", "stale": is_stale_repo})
                elif any(_is_blocked_reason(r) for r in reasons):
                    blocked_items.append({"repo": label, "issue": num, "title": title, "reasons": reasons, "stale": is_stale_repo})

            surfaced_stale_issues: set[Any] = set()
            claims_list = (tracker.get("claims") or {}).get("claims") or []
            for cl in claims_list:
                if not isinstance(cl, dict):
                    continue
                c_num = cl.get("number")
                c_title = str(cl.get("title", ""))
                c_state = str(cl.get("state", "live")).strip().lower()
                c_item = {
                    "repo": label,
                    "issue": c_num,
                    "title": c_title,
                    "identity": cl.get("identity", ""),
                    "state": cl.get("state", "live"),
                    "stale": is_stale_repo,
                }
                in_flight.append(c_item)
                repo_node["children"].append(
                    {
                        "name": f"#{c_num} ({cl.get('identity', 'claimed')})",
                        "role": "worker",
                        "status": "running" if c_state in ("live", "active") else "waiting",
                        "provider": (cl.get("fields") or {}).get("provider", ""),
                    }
                )
                if _is_claim_stale(cl):
                    surfaced_stale_issues.add(c_num)
                    claim_label = c_state or "stale"
                    summary = f"Claim {claim_label}: {c_title}" if c_title else f"Claim {claim_label}"
                    attention.append({"title": f"[{label}#{c_num}] {summary}", "severity": "warn", "stale": is_stale_repo})
                    blocked_items.append({"repo": label, "issue": c_num, "title": summary, "stale": is_stale_repo})

            claims_report = tracker.get("claimsReport")
            if isinstance(claims_report, dict):
                for quiet_item in claims_report.get("claimedButQuiet") or []:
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
        elif t_mode == "github":
            for iss in tracker.get("issues") or []:
                if not isinstance(iss, dict):
                    continue
                num = iss.get("number")
                title = str(iss.get("title", ""))
                if title.lower().startswith("decide:"):
                    decisions_needed.append({"repo": label, "issue": num, "title": title, "stale": is_stale_repo})
                    attention.append({"title": f"[{label}#{num}] {title}", "severity": "high", "stale": is_stale_repo})
            for pr in tracker.get("prs") or []:
                if not isinstance(pr, dict):
                    continue
                in_flight.append(
                    {
                        "repo": label,
                        "pr": pr.get("number"),
                        "title": pr.get("title", ""),
                        "draft": bool(pr.get("isDraft", False)),
                        "stale": is_stale_repo,
                    }
                )
        tree_children.append(repo_node)

    for wait in journal_info.get("waits", []) or []:
        blocked_items.append(
            {
                "repo": wait.get("repo", ""),
                "issue": wait.get("issue"),
                "title": f"Waiting on {wait.get('who', 'external')}: {wait.get('ends_when', '')}",
            }
        )
    for sp in journal_info.get("sessionPointers", []) or []:
        in_flight.append(
            {
                "repo": sp.get("repo", ""),
                "issue": sp.get("issue"),
                "title": f"{sp.get('role', 'worker')} {sp.get('provider', '')}:{sp.get('session_id', '')} ({sp.get('host', 'local')})",
            }
        )
    rate_limits: list[dict[str, Any]] = []
    for rl in journal_info.get("rateLimits", []) or []:
        rate_limits.append(
            {
                "provider": rl.get("provider", "provider"),
                "statusCode": rl.get("status_code", 429),
                "backoffUntil": rl.get("backoff_until", "n/a"),
            }
        )

    quotas: dict[str, dict[str, Any]] = {}
    for pname, pinfo in providers_out.items():
        quotas[pname] = {
            "status": pinfo.get("status", "unknown"),
            "cap": pinfo.get("cap"),
            "summary": pinfo.get("summary") or pinfo.get("status", "unknown"),
            "detail": pinfo.get("error", ""),
            "stale": bool(pinfo.get("stale", False)),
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
        f"# Executive Briefing ({scrubbed.get('mode', 'attended')}){banner_suffix}",
        f"_Generated: {scrubbed.get('generatedAt', '')}_",
        "",
        "## Needs Your Decision",
    ]
    decisions = scrubbed.get("decisions") or []
    if decisions:
        for item in decisions:
            tag = " [stale]" if item.get("stale") else ""
            ref = f"#{item['issue']} " if item.get("issue") is not None else ""
            repo_pfx = f"[{item['repo']}] " if item.get("repo") else ""
            lines.append(f"- {repo_pfx}{ref}{item.get('title', '')}{tag}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Blocked / Red"])
    blocked = scrubbed.get("blocked") or []
    if blocked:
        for item in blocked:
            tags = ""
            if item.get("stale") and "[stale]" not in str(item.get("title", "")):
                tags += " [stale]"
            if item.get("partialCoverage") and "[partial coverage]" not in str(item.get("title", "")):
                tags += " [partial coverage]"
            ref = f"#{item['issue']} " if item.get("issue") is not None else ""
            repo_pfx = f"[{item['repo']}] " if item.get("repo") else ""
            lines.append(f"- {repo_pfx}{ref}{item.get('title', '')}{tags}")
    else:
        lines.append("- None.")

    lines.extend(["", "## Shipped & Verified"])
    shipped = scrubbed.get("shipped") or []
    if shipped:
        for item in shipped:
            ref = f"#{item['issue']} " if item.get("issue") is not None else ""
            repo_pfx = f"[{item['repo']}] " if item.get("repo") else ""
            lines.append(f"- {repo_pfx}{ref}{item.get('title', '')}")
    else:
        lines.append("- None.")

    lines.extend(["", "## In Flight"])
    in_flight = scrubbed.get("inFlight") or []
    if in_flight:
        for item in in_flight:
            tag = " [stale]" if item.get("stale") else ""
            repo_pfx = f"[{item['repo']}] " if item.get("repo") else ""
            if item.get("pr") is not None:
                ref = f"PR #{item['pr']} "
            elif item.get("issue") is not None:
                ref = f"#{item['issue']} "
            else:
                ref = ""
            ident = f" ({item['identity']})" if item.get("identity") else ""
            lines.append(f"- {repo_pfx}{ref}{item.get('title', '')}{ident}{tag}")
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
            cap_str = f" (cap {info['cap']})" if info.get("cap") is not None else ""
            lines.append(f"- **{name}**{cap_str}: {info.get('summary', info.get('status', 'unknown'))}{tag}")
            wrote_headroom = True
    for rl in rate_limits:
        if not isinstance(rl, dict):
            continue
        lines.append(
            f"- Rate limit {rl.get('statusCode', 429)} on {rl.get('provider', 'provider')} "
            f"(backoff until {rl.get('backoffUntil', 'n/a')})"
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
            assert state is not None
            write_snapshot(args.snapshot, state)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
