#!/usr/bin/env python3
"""ReDoS-safe pre-JSON secret redactor and O_NOFOLLOW atomic file writer."""
from __future__ import annotations

import argparse
import os
import posixpath
import re
try:
    import pwd
except ImportError:  # pragma: no cover - non-POSIX
    pwd = None  # type: ignore[assignment]
import secrets
import stat
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

HTTP_HEADER_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "cf-access-jwt-assertion",
        "x-api-key",
        "x-auth-token",
        "x-github-token",
    }
)

SENSITIVE_KEYS: frozenset[str] = HTTP_HEADER_KEYS | frozenset(
    {
        "accesstoken",
        "access_token",
        "refreshtoken",
        "refresh_token",
        "id_token",
        "idtoken",
        "api_key",
        "apikey",
        "client_secret",
        "clientsecret",
        "private_key",
        "privatekey",
        "auth_token",
        "authtoken",
        "password",
        "secret",
        "token",
    }
)

_HTTP_HEADER_ALT = "|".join(re.escape(key) for key in sorted(HTTP_HEADER_KEYS, key=len, reverse=True))
_INLINE_JSON_KEYS_ALT = "|".join(re.escape(key) for key in sorted(SENSITIVE_KEYS, key=len, reverse=True))

RULES: tuple[tuple[tuple[str, ...], re.Pattern[str], str], ...] = (
    (
        ("gh", "github_pat_"),
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
        "[REDACTED_GH_TOKEN]",
    ),
    (
        ("sk-",),
        re.compile(r"\bsk-(?:(?:proj|svcacct|admin|ant-[a-z0-9]+)-[A-Za-z0-9_-]{20,}|[A-Za-z0-9]{20,})\b"),
        "[REDACTED_API_KEY]",
    ),
    (
        ("akia", "asia"),
        re.compile(r"\bA[KS]IA[0-9A-Z]{16}\b"),
        "[REDACTED_AWS_KEY]",
    ),
    (
        ("xai-",),
        re.compile(r"\bxai-[A-Za-z0-9_-]{20,}\b"),
        "[REDACTED_XAI_KEY]",
    ),
    (
        ("xox",),
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
        "[REDACTED_SLACK_TOKEN]",
    ),
    (
        (
            "token=", "api_key=", "apikey=", "access_token=", "accesstoken=", "auth_token=", "authtoken=",
            "client_secret=", "clientsecret=", "refresh_token=", "refreshtoken=", "private_key=", "privatekey=",
            "id_token=", "idtoken=", "secret=", "password=",
        ),
        re.compile(
            r"(?i)([?&](?:token|api_key|apikey|access_token|accesstoken|auth_token|authtoken|"
            r"client_secret|clientsecret|refresh_token|refreshtoken|private_key|privatekey|id_token|idtoken|secret|password)=)[^&\s\"'<>]+"
        ),
        r"\1[REDACTED]",
    ),
    (
        ("aiza",),
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        "[REDACTED_GOOGLE_KEY]",
    ),
    (
        ("ya29.",),
        re.compile(r"\bya29\.[0-9A-Za-z_.-]{16,}\b"),
        "[REDACTED_OAUTH_TOKEN]",
    ),
    (
        tuple(sorted(HTTP_HEADER_KEYS)),
        re.compile(rf"(?i)\b({_HTTP_HEADER_ALT})[ \t]*:[ \t]*[^\r\n]+"),
        r"\1: [REDACTED]",
    ),
    (
        ("bearer", "basic"),
        re.compile(r"(?i)\b(bearer|basic)[ \t]+[A-Za-z0-9._~+/=-]{8,}"),
        r"\1 [REDACTED]",
    ),
    (
        ("://",),
        re.compile(
            r"(?<![a-zA-Z0-9+.-])([a-zA-Z][a-zA-Z0-9+.-]{0,31}://[^/\s:@\"']{0,256}:)[^@\s/\"']{1,1024}(@)"
        ),
        r"\1[REDACTED]\2",
    ),
)

_DARWIN_SYSTEM_SYMLINKS = frozenset({Path("/tmp"), Path("/var"), Path("/etc")})  # nosec B108


def norm_path(path_text: str) -> str:
    norm = posixpath.normpath(path_text.replace("\\", "/"))
    return "/" + norm.lstrip("/") if norm.startswith("//") else norm


def is_under_dir(candidate: str, base_dir: str) -> bool:
    base = norm_path(base_dir).rstrip("/")
    cand = norm_path(candidate)
    return bool(base) and (cand == base or cand.startswith(base + "/"))


def expand_home(raw: str, home: str) -> str:
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return f"{home.rstrip('/')}/{raw[2:]}"
    return raw


def sys_home() -> str:
    if pwd is not None:
        try:
            pw = pwd.getpwuid(os.getuid()).pw_dir
            if isinstance(pw, str) and pw and "\x00" not in pw and ".." not in pw.replace("\\", "/").split("/") and pw.startswith("/"):
                return norm_path(pw).rstrip("/") or "/"
        except (KeyError, OSError):
            pass
    return ""


def validated_home(env: Mapping[str, str] | None = None) -> str:
    src = os.environ if env is None else env
    raw = src.get("HOME", "")
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped and "\x00" not in stripped and ".." not in stripped.replace("\\", "/").split("/") and stripped.startswith("/"):
            return norm_path(stripped).rstrip("/") or "/"
    return sys_home() or "/"


def default_xdg_dir(env: Mapping[str, str] | None, key: str, fallback_rel: str) -> Path:
    src = os.environ if env is None else env
    home = validated_home(src)
    val = src.get(key, "").strip()
    if val and "\x00" not in val and ".." not in val.replace("\\", "/").split("/"):
        if not (val.startswith("~") and not (val == "~" or val.startswith("~/"))):
            exp = norm_path(expand_home(val, home))
            if exp.startswith("/"):
                return Path(exp)
    return Path(home) / fallback_rel


def expand_path_checked(path: Path | str, label: str, *, env: Mapping[str, str] | None = None) -> Path:
    raw = os.fspath(path)
    if "\x00" in raw or ".." in raw.replace("\\", "/").split("/"):
        raise ValueError(f"Refusing parent traversal/NUL in {label}: {path}")
    if raw.startswith("~") and not (raw == "~" or raw.startswith("~/")):
        raise ValueError(f"Refusing unsupported tilde user expansion in {label}: {path}")
    expanded = expand_home(raw, validated_home(env)) if (raw == "~" or raw.startswith("~/")) else raw
    return Path(os.path.abspath(expanded))


def has_unsafe_symlink(path: Path) -> bool:
    abs_path = Path(os.path.abspath(os.fspath(path)))
    for cur in list(reversed(abs_path.parents)) + [abs_path]:
        try:
            if cur.is_symlink():
                if (
                    cur != abs_path
                    and sys.platform == "darwin"
                    and cur in _DARWIN_SYSTEM_SYMLINKS
                    and os.lstat(cur).st_uid == 0
                ):
                    continue
                return True
            if cur != abs_path and cur.exists() and not cur.is_dir():
                return True
        except OSError:
            return True
    return False


def env_abs_paths(env: Mapping[str, str] | None, keys: Sequence[str], home: str) -> list[str]:
    src = os.environ if env is None else env
    out: list[str] = []
    for key in keys:
        val = src.get(key, "").strip()
        if not val or "\x00" in val or ".." in val.replace("\\", "/").split("/"):
            continue
        expanded = norm_path(expand_home(val, home))
        if expanded.startswith("/") and expanded not in out:
            out.append(expanded)
    return out


def expand_variants(roots: Sequence[str]) -> list[str]:
    out: list[str] = []
    for root in roots:
        norm = norm_path(root)
        if norm not in out:
            out.append(norm)
        try:
            p = Path(norm)
            if p.exists():
                real = norm_path(str(p.resolve()))
                if real not in out:
                    out.append(real)
        except OSError:
            pass
    return out


def _protected_root_dirs() -> frozenset[Path]:
    roots = {
        Path("/"),
        Path("/tmp"),  # nosec B108
        Path("/var"),
        Path("/var/tmp"),  # nosec B108
        Path("/etc"),
        Path("/private"),
        Path("/private/tmp"),  # nosec B108
        Path("/private/var"),
        Path("/private/var/tmp"),  # nosec B108
        Path("/private/etc"),
        Path("/Users"),
        Path("/home"),
    }
    for home_str in (validated_home(), sys_home()):
        if not home_str:
            continue
        home = Path(home_str)
        roots.add(Path(os.path.abspath(os.fspath(home))))
        try:
            roots.add(home.resolve())
        except OSError:
            pass
    return frozenset(roots)


_PEM_HEADER_RE = re.compile(r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----")
_PEM_BODY_CHARS_RE = re.compile(r"[A-Za-z0-9+/=\r\n \t:,-]*")
_PEM_FOOTER_RE = re.compile(r"-----END [A-Z0-9 ]{0,32}PRIVATE KEY-----")
_PEM_MAX_BODY_CHARS = 16384
_INLINE_JSON_KEY_RE = re.compile(rf'(?i)(\\?"(?:{_INLINE_JSON_KEYS_ALT})\\?"\s*:\s*)(\\?")')
_INLINE_JSON_MAX_CHARS = 16384


def _scrub_pem_blocks(text: str) -> str:
    """Redact bounded PEM private key blocks in linear C-speed time without lookahead per byte."""
    if "-----BEGIN " not in text:
        return text
    parts: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        hdr = _PEM_HEADER_RE.search(text, pos)
        if hdr is None:
            parts.append(text[pos:])
            break
        parts.append(text[pos:hdr.start()])
        body_start = hdr.end()
        stop = min(length, body_start + _PEM_MAX_BODY_CHARS)
        next_begin = text.find("-----BEGIN ", body_start, stop)
        if next_begin != -1:
            stop = next_begin
        next_end = text.find("-----END ", body_start, stop)
        if next_end != -1:
            stop = next_end
        body_end = body_start
        while body_end < stop:
            body_match = _PEM_BODY_CHARS_RE.match(text, body_end, stop)
            if body_match is not None:
                body_end = body_match.end()
            k = body_end
            while k < stop and text[k] == "\\":
                k += 1
            if k > body_end and k < stop and text[k] in ("r", "n"):
                body_end = k + 1
            else:
                break
        footer_match = _PEM_FOOTER_RE.match(text, body_end)
        full_end = footer_match.end() if footer_match is not None else body_end
        parts.append("[REDACTED_PRIVATE_KEY]")
        pos = full_end
    return "".join(parts)


def _scrub_inline_json(text: str, *, redact_unclosed: bool = False) -> str:
    """Redact bounded inline JSON string secret values in linear time without regex backtracking."""
    if '"' not in text:
        return text
    parts: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        match = _INLINE_JSON_KEY_RE.search(text, pos)
        if match is None:
            parts.append(text[pos:])
            break
        parts.append(text[pos:match.end()])
        opener = match.group(2)
        is_escaped = opener == '\\"'
        scan = match.end()
        limit = min(length, scan + _INLINE_JSON_MAX_CHARS)
        close_idx = -1
        while scan < limit:
            quote_idx = text.find('"', scan, limit)
            if quote_idx == -1:
                break
            backslashes = 0
            check = quote_idx - 1
            while check >= match.end() and text[check] == "\\":
                backslashes += 1
                check -= 1
            if (is_escaped and backslashes % 4 == 1) or (not is_escaped and backslashes % 2 == 0):
                close_idx = quote_idx
                break
            scan = quote_idx + 1
        if close_idx != -1:
            parts.append(f"[REDACTED]{opener}")
            pos = close_idx + 1
        elif redact_unclosed:
            parts.append("[REDACTED]")
            pos = length
        else:
            pos = match.end()
    return "".join(parts)


def scrub_secrets(text: str, *, redact_unclosed: bool = False) -> str:
    """Redact known credential patterns from plain text in bounded time."""
    if not text:
        return text
    result = _scrub_pem_blocks(text)
    lowered = result.lower()
    for needles, pattern, replacement in RULES:
        if not needles or any(needle in lowered for needle in needles):
            result, count = pattern.subn(replacement, result)
            if count:
                lowered = result.lower()
    return _scrub_inline_json(result, redact_unclosed=redact_unclosed)


def scrub_data(value: Any) -> Any:
    """Recursively redact sensitive dict keys and inline secret strings before JSON serialization."""
    if isinstance(value, str):
        return scrub_secrets(value)
    if isinstance(value, dict):
        scrubbed: dict[Any, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and key.strip().lower() in SENSITIVE_KEYS:
                scrubbed[key] = None if item is None else "[REDACTED]"
            else:
                new_key = scrub_secrets(key) if isinstance(key, str) else key
                scrubbed[new_key] = scrub_data(item)
        return scrubbed
    if isinstance(value, list):
        return [scrub_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(scrub_data(item) for item in value)
    return value


def _absolute_lexical_path(path: Path) -> Path:
    return expand_path_checked(path, "path")


def ensure_directory_no_symlinks(directory: Path, *, mode: int = 0o700, chmod_existing: bool = True) -> Path:
    """Create directory without traversing symlinks; optionally enforce mode on owned non-system dirs."""
    abs_dir = _absolute_lexical_path(directory)
    protected = _protected_root_dirs()
    uid = os.geteuid()

    ancestors = list(reversed(abs_dir.parents)) + [abs_dir]
    for current in ancestors:
        if current.is_symlink():
            if (
                current != abs_dir
                and sys.platform == "darwin"
                and current in _DARWIN_SYSTEM_SYMLINKS
                and os.lstat(current).st_uid == 0
            ):
                continue
            kind = "directory" if current == abs_dir else "ancestor directory"
            raise ValueError(f"Refusing symlink {kind}: {current}")
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current, mode)
            if current.is_symlink():
                raise ValueError(f"Refusing symlink created at: {current}") from None
            os.chmod(current, mode)
            continue
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"Expected directory at {current}")
        if chmod_existing and current == abs_dir and st.st_uid == uid and current not in protected:
            os.chmod(current, mode)
    return abs_dir


def ensure_private_dir(directory: Path) -> None:
    """Ensure directory exists with 0700 permissions and no symlinked target or ancestors."""
    ensure_directory_no_symlinks(directory, mode=0o700, chmod_existing=True)


def safe_atomic_write(
    path: Path,
    data: str,
    *,
    file_mode: int = 0o600,
    dir_mode: int = 0o700,
    chmod_existing_dir: bool = True,
) -> None:
    """Atomically write text to a regular file via O_CREAT|O_EXCL|O_NOFOLLOW temp + os.replace."""
    abs_path = _absolute_lexical_path(path)
    if abs_path.is_symlink():
        raise ValueError(f"Refusing symlink target: {abs_path}")

    parent = ensure_directory_no_symlinks(
        abs_path.parent,
        mode=dir_mode,
        chmod_existing=chmod_existing_dir,
    )

    if abs_path.is_symlink():
        raise ValueError(f"Refusing symlink target: {abs_path}")
    try:
        existing_st = os.lstat(abs_path)
    except FileNotFoundError:
        existing_st = None
    if existing_st is not None and not stat.S_ISREG(existing_st.st_mode):
        raise ValueError(f"Refusing non-regular target file: {abs_path}")

    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    tmp_path: Path | None = None
    for _ in range(16):
        candidate = parent / f".{abs_path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
        try:
            fd = os.open(candidate, open_flags, file_mode)
            tmp_path = candidate
            break
        except FileExistsError:
            continue
    if fd is None or tmp_path is None:
        raise OSError(f"Failed to allocate unique temporary file in {parent}")

    payload = data.encode("utf-8")
    try:
        os.fchmod(fd, file_mode)
        view = memoryview(payload)
        written = 0
        while written < len(payload):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        os.close(fd)
        fd = None

        if abs_path.is_symlink() or parent.is_symlink() or tmp_path.is_symlink():
            raise ValueError(f"Refusing symlink during atomic replace: {abs_path}")
        os.replace(tmp_path, abs_path)
        tmp_path = None
        try:
            dir_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass


def safe_atomic_write_0600(path: Path, data: str) -> None:
    """Atomically write data to path with 0700 parent directory and 0600 file mode."""
    safe_atomic_write(path, data, file_mode=0o600, dir_mode=0o700, chmod_existing_dir=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scrub secrets from stdin and write to stdout.")
    parser.parse_args(argv)
    sys.stdout.write(scrub_secrets(sys.stdin.read()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
