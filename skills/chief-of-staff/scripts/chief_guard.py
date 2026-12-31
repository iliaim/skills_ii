#!/usr/bin/env python3
"""Mechanical PreToolUse guard enforcing Chief of Staff read/coordinate-only boundaries."""
from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Mapping

try:
    import pwd
except ImportError:
    pwd = None  # type: ignore[assignment]

REASON = (
    "Chief of Staff sessions (SKILLS_II_ROLE=chief) cannot modify project source, run builds/tests, "
    "or mutate git history directly. Delegate implementation and repository changes via "
    "`dispatch-workers` or `orchestrate-agents`."
)

_DARWIN_SYS_LINKS = frozenset({Path("/tmp"), Path("/var"), Path("/etc")})  # nosec B108
_TMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")  # nosec B108
_SYS_BLOCKED = ("/etc", "/usr", "/bin", "/sbin", "/System", "/Library", "/var", "/private/var", *_TMP_ROOTS)  # nosec B108
_SKILLS_ROOT = posixpath.normpath(str(Path(__file__).resolve().parents[2]))
_TRUSTED_BIN_DIRS = frozenset({"/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"})

_WRITE_TOOLS = frozenset({
    "Edit",
    "Write",
    "MultiEdit",
    "NotebookEdit",
    "write_to_file",
    "write_file",
    "edit_file",
    "create_file",
    "replace_file_content",
    "multi_replace_file_content",
})
_UNINSPECTED_WRITE_KEYS = frozenset({"patch", "input", "diff", "files", "paths", "targets", "changes"})
_SHELL_TOOLS = frozenset({"Bash", "bash", "Shell", "shell", "run_command", "exec_command", "shell_command"})
_DENIED_TOOLS = frozenset({
    "apply_patch",
    "write_stdin",
    "send_command_input",
    "delete_file",
    "remove_file",
    "move_file",
    "rename_file",
})
_READONLY_PASSTHROUGH_TOOLS = frozenset(
    "Read Glob Grep LS WebFetch WebSearch Agent Task TaskOutput TaskStop TodoRead TodoWrite AskUserQuestion Skill ToolSearch "
    "ListMcpResourcesTool ReadMcpResourceTool EnterPlanMode ExitPlanMode read_file list_dir grep_files find_by_name view_file "
    "view_file_outline view_code_item grep_search find_files search_files create_thread read_thread wait_threads "
    "send_message_to_thread fork_thread spawn_agent send_message followup_task wait_agent close_agent request_user_input "
    "update_plan read_resource list_resources search_web read_url_content invoke_subagent swarm post_message read_board "
    "swarm_wait ask_question update_focus update_steps schedule manage_task search_marketplace list_plugin_accounts "
    "browser_subagent view_content_chunk".split()
)

_ALLOWED_REPO_ORCH = frozenset({".agents/orchestration.json", ".agents/orchestration-overlay.md"})
_ALLOWED_SKILL_SCRIPTS = frozenset({
    "chief-of-staff/scripts/setup_init.py",
    "chief-of-staff/scripts/briefing_board.py",
    "chief-of-staff/scripts/chief_journal.py",
    "chief-of-staff/scripts/redact.py",
    "agent-session-investigation/scripts/inspect_jsonl.py",
    "orchestrate-agents/scripts/gate_check.py",
})
_SAFE_INLINE_ENV = frozenset({"LC_ALL", "LANG", "TZ", "NO_COLOR"})

_RO_GIT_SUBS = frozenset(
    "blame cat-file check-ignore describe diff for-each-ref grep log ls-files ls-tree "
    "merge-base name-rev rev-parse shortlog show show-ref status".split()
)
_GIT_SAFE_GLOBAL = frozenset({"--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs"})
_GIT_BAD_REST = ("--out", "--ext-d", "--textc", "--exec-p", "--git-d", "--work-t", "--config-e", "--pag", "--filt")
_GIT_BRANCH_RO = frozenset(
    "-a --all -l --list -r --remotes -v -vv --verbose --show-current --no-color --color "
    "-i --ignore-case --contains --no-contains --merged --no-merged --points-at --format --sort".split()
)
_GIT_BRANCH_VAL = frozenset({"--contains", "--no-contains", "--merged", "--no-merged", "--points-at", "--format", "--sort"})
_GIT_BRANCH_EQ = ("--contains=", "--no-contains=", "--merged=", "--no-merged=", "--points-at=", "--format=", "--sort=", "--color=", "--abbrev=")
_GIT_CFG_LIST = frozenset({"--list", "-l"})
_GIT_CFG_GET = frozenset({"--get", "--get-all"})
_GIT_CFG_RO = frozenset("--local --global --system --worktree --show-origin --show-scope --name-only --null -z --includes --no-includes".split())

_RO_GH_NOUNS = frozenset("issue pr run workflow release repo label milestone project status".split())
_RO_GH_VERBS = frozenset({"list", "view", "status", "checks", "diff"})
_TW_RO_SUBS = frozenset({"help", "--help", "ready", "claims", "report", "eligible", "sweep", "lease"})
_RO_SHELL = frozenset(
    "[ basename cat cmp cut date diff dirname echo egrep false fgrep file find grep head id jq ls md5 "
    "printf ps pwd readlink realpath rg sed sha256sum shasum sort stat tail test tr true uname uniq wc which whoami".split()
)
_SAFE_FILE_FLAGS = frozenset({"-b", "-i", "-I", "-L", "-h", "--brief", "--mime", "--mime-type", "--mime-encoding"})
_BAD_JQ_FLAGS = ("-f", "--from-file", "--argfile", "--slurpfile", "--rawfile")
_JQ_ENV_RE = re.compile(r"(?<![A-Za-z0-9_])(?:env|\$ENV)(?![A-Za-z0-9_])")
_JQ_MOD_RE = re.compile(r'\b(?:import|include)\s*"')

_PATH_KEYS = ("file_path", "path", "Path", "TargetFile", "target_file", "notebook_path", "destination", "filename")
_CMD_KEYS = ("command", "CommandLine", "cmd", "script")
_ENV_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=.*$")
_SED_RANGE_RE = re.compile(r"^\d+(?:,(?:\d+|\$))?p$")
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+$")
_HARMLESS_REDIR_RE = re.compile(r"(?:[12]?>[ \t]*/dev/null|[12]>&[12])(?=$|[ \t|&;])")
_SAFE_BRACE_RE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*(?::-[^$`\\\"'{}()@=]*)?\}")
_PY_EXE_RE = re.compile(r"^python(?:3(?:\.\d+)?)?$")
_VAR_NEXT = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_{@*#?$!-")
_SYS_HOME_UNTRUSTED_RELS = (
    ".config/skills-ii",
    ".config/chief-of-staff",
    ".local/state/skills-ii",
    ".local/state/chief-of-staff",
    ".gemini/antigravity/brain",
    ".gemini/antigravity-cli/brain",
    ".gemini/antigravity-ide/brain",
)
_SCRIPT_SPECS = {
    "setup_init.py": ({"--fleet-config"}, {"--repo-root"}, set(), {"-h", "--help"}),
    "briefing_board.py": ({"--fleet-config", "--snapshot", "--journal", "--cache"}, {"--repo-root"}, {"--state-json", "--format"}, {"-h", "--help", "--collect"}),
    "chief_journal.py": ({"--journal"}, set(), {"--kind", "--data-json", "--data-file", "--since", "--limit"}, {"-h", "--help", "--data-stdin"}),
    "gate_check.py": (set(), {"--repo-root"}, {"--base-ref", "--pr-base", "--pr-head", "--expected-head-sha", "--input"}, {"-h", "--help"}),
}


def _norm(p: str) -> str:
    n = posixpath.normpath(p.replace("\\", "/"))
    return "/" + n.lstrip("/") if n.startswith("//") else n


def _has_trav(p: str) -> bool:
    return ".." in p.replace("\\", "/").split("/")


def _exp_home(p: str, h: str) -> str:
    if p == "~":
        return h
    if p.startswith("~/"):
        return f"{h.rstrip('/')}/{p[2:]}"
    return p


def _under(cand: str, base: str) -> bool:
    b = base.rstrip("/")
    return cand == "/" if not b else (cand == b or cand.startswith(b + "/"))


def _expand_variants(roots: list[str]) -> list[str]:
    out: list[str] = []
    for r in roots:
        n = _norm(r)
        if n not in out:
            out.append(n)
        try:
            p = Path(n)
            if p.exists():
                real = _norm(str(p.resolve()))
                if real not in out:
                    out.append(real)
        except OSError:
            pass
    return out


def _env_paths(src: Mapping[str, str], keys: tuple[str, ...], home: str) -> list[str]:
    out: list[str] = []
    for k in keys:
        v = src.get(k)
        if not isinstance(v, str) or not v.strip() or "\x00" in v or _has_trav(v):
            continue
        expanded = _norm(_exp_home(v.strip(), home))
        if expanded.startswith("/"):
            out.append(expanded)
    return out


def _sys_home() -> str:
    if pwd is None:
        return "/"
    try:
        pw = pwd.getpwuid(os.getuid()).pw_dir
    except (KeyError, OSError):
        return "/"
    if isinstance(pw, str) and pw and "\x00" not in pw and not _has_trav(pw) and pw.startswith("/"):
        return _norm(pw).rstrip("/") or "/"
    return "/"


def _env_roots(env: Mapping[str, str] | None) -> tuple[str, list[str], list[str], list[str]]:
    src = env if env is not None else os.environ
    raw_home = src.get("HOME")
    if isinstance(raw_home, str) and raw_home.strip() and "\x00" not in raw_home and not _has_trav(raw_home) and raw_home.strip().startswith("/"):
        home = _norm(raw_home.strip()).rstrip("/") or "/"
    else:
        home = _sys_home()
    gemini = [f"{home}/.gemini"] + [
        p
        for g in _env_paths(src, ("AGY_GEMINI_ROOT", "GEMINI_ROOT", "GEMINI_HOME", "GEMINI_CLI_HOME"), home)
        for p in (g, f"{g}/.gemini")
    ]
    bases = [f"{home}/.config", f"{home}/.local/state"] + _env_paths(src, ("XDG_CONFIG_HOME", "XDG_STATE_HOME"), home)
    chief = (
        [f"{b}/{ns}" for b in bases for ns in ("skills-ii", "chief-of-staff")]
        + [f"{g}/{prof}/brain" for g in gemini for prof in ("antigravity", "antigravity-cli", "antigravity-ide")]
    )
    sh = _sys_home()
    sys_u = [] if sh in ("", "/", home) else [f"{sh}/{rel}" for rel in _SYS_HOME_UNTRUSTED_RELS]
    untrusted = _expand_variants(chief + sys_u + list(_TMP_ROOTS) + _env_paths(src, ("TMPDIR", "TMP", "TEMP"), home))
    std_cands = (
        [f"{g}/config/plugins" for g in gemini]
        + [f"{home}/{p}" for p in (".claude/skills", ".codex/skills", ".agents/skills")]
        + [f"{e}/skills" for e in _env_paths(src, ("CLAUDE_CONFIG_DIR", "CODEX_HOME"), home)]
    )
    std = [r for r in _expand_variants(std_cands) if not any(_under(r, b) for b in untrusted)]
    return home, [_norm(r) for r in chief], untrusted, std


def _resolve_path(raw: str | None, cwd: str | None, env: Mapping[str, str] | None) -> str | None:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw or "\\" in raw or _has_trav(raw):
        return None
    exp = _exp_home(raw.strip(), _env_roots(env)[0])
    if exp.startswith("~"):
        return None
    if exp.startswith("/"):
        norm = _norm(exp)
    elif cwd is not None and (c := _resolve_path(cwd, None, env)) is not None:
        norm = _norm(f"{c}/{exp}")
    else:
        return None
    return None if _has_trav(norm) else norm


def _has_symlink(abs_path: str, forbidden: list[str] | None = None, exempt: list[str] | tuple[str, ...] = ()) -> bool:
    target = Path(abs_path)
    for cur in list(reversed(target.parents)) + [target]:
        try:
            if cur.is_symlink():
                if cur != target and sys.platform == "darwin" and cur in _DARWIN_SYS_LINKS and os.lstat(cur).st_uid == 0:
                    continue
                cn = _norm(str(cur))
                in_forb = forbidden is None or any(_under(cn, r) for r in forbidden)
                is_ex = bool(exempt) and any(_under(cn, e) and cn != e for e in exempt)
                if in_forb and not is_ex:
                    return True
            elif cur != target and cur.exists() and not cur.is_dir():
                return True
        except OSError:
            return True
    return False


def _allowed_chief_path(raw_path: str, cwd: str | None = None, env: Mapping[str, str] | None = None) -> bool:
    norm = _resolve_path(raw_path, cwd, env)
    if norm is None or _has_symlink(norm):
        return False
    cn = _resolve_path(cwd, None, env)
    if cn is not None and not _has_symlink(cn) and any(norm == f"{cn}/{r}" for r in _ALLOWED_REPO_ORCH):
        return True
    return any(_under(norm, r) and norm != r for r in _env_roots(env)[1])


def _valid_repo_root(raw: str | None, cwd: str | None, env: Mapping[str, str] | None) -> bool:
    if not raw:
        return False
    norm = _resolve_path(raw, cwd, env)
    if norm is None or _has_symlink(norm):
        return False
    home, _, untrusted, _ = _env_roots(env)
    homes = _expand_variants([home])
    blocked = _expand_variants(list(_SYS_BLOCKED)) + untrusted
    try:
        p = Path(norm)
        if not p.is_dir() or p.is_symlink():
            return False
        real = _norm(str(p.resolve(strict=True)))
    except (OSError, RuntimeError):
        return False
    return all(c != "/" and c not in homes and not any(_under(c, b) for b in blocked) for c in (norm, real))


def _scan_shell(cmd: str) -> tuple[list[tuple[str, bool]] | None, str]:
    if not isinstance(cmd, str) or not cmd.strip() or any(c in cmd for c in ("\x00", "\n", "\r", "\v", "\f")):
        return (None, "use single-line read-only commands without newlines or control characters.")
    segs: list[tuple[str, bool]] = []
    buf: list[str] = []
    in_s = in_d = esc = has_var = False
    i, n = 0, len(cmd)
    redir_msg = "use Write/Edit on allowed Chief paths instead of shell redirection or substitution."
    while i < n:
        ch = cmd[i]
        if esc:
            buf.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_s:
            esc = (not in_d) or (i + 1 < n and cmd[i + 1] in ("$", "`", '"', "\\"))
            buf.append(ch)
            i += 1
            continue
        if ch == "'" and not in_d:
            in_s = not in_s
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_s:
            in_d = not in_d
            buf.append(ch)
            i += 1
            continue
        if not in_s:
            if ch == "`" or (ch == "$" and i + 1 < n and (cmd[i + 1] in ("(", "[") or (not in_d and cmd[i + 1] in ("'", '"')))):
                return (None, redir_msg)
            if ch == "$" and i + 1 < n and cmd[i + 1] == "{":
                m = _SAFE_BRACE_RE.match(cmd, i + 1)
                if not m:
                    return (None, redir_msg)
                has_var = True
                buf.append("$" + m.group(0))
                i = m.end()
                continue
            if ch == "$" and i + 1 < n and cmd[i + 1] in _VAR_NEXT:
                has_var = True
        if not in_s and not in_d:
            if ch in ("*", "?", "[", "]"):
                return (None, "unquoted shell globs (*, ?, [...]) are denied in Chief mode; quote literal patterns.")
            if ch == "#" and (i == 0 or cmd[i - 1] in " \t|&;"):
                return (None, "shell comments (#) are denied in Chief mode.")
            if ch in ("(", ")", "<", "{", "}") or cmd.startswith(("<<", "<>", "&>"), i):
                return (None, redir_msg)
            if ch == ">" or (ch in ("1", "2") and i + 1 < n and cmd[i + 1] == ">" and (i == 0 or cmd[i - 1] in " \t|&;")):
                if ch == ">" and i > 0 and cmd[i - 1].isdigit() and (i == 1 or cmd[i - 2] in " \t|&;"):
                    return (None, redir_msg)
                m = _HARMLESS_REDIR_RE.match(cmd, i)
                if m:
                    buf.append(" ")
                    i = m.end()
                    continue
                return (None, redir_msg)
            if ch in ("|", ";") or (ch == "&" and i + 1 < n and cmd[i + 1] == "&"):
                seg = "".join(buf).strip()
                if not seg:
                    return (None, "malformed shell pipeline or chain.")
                segs.append((seg, has_var))
                buf.clear()
                has_var = False
                i += 2 if (ch in ("|", "&") and i + 1 < n and cmd[i + 1] == ch) else 1
                continue
            if ch == "&":
                return (None, "background shell execution (&) is denied in Chief mode.")
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if in_s or in_d or esc or not tail:
        return (None, "unbalanced quotes or trailing operator in shell command.")
    segs.append((tail, has_var))
    return (segs, "")


def _bad_dir(norm: str, untrusted: list[str]) -> bool:
    if _has_symlink(norm) or any(_under(norm, b) for b in untrusted):
        return True
    try:
        return Path(norm).exists() and any(_under(_norm(str(Path(norm).resolve())), b) for b in untrusted)
    except OSError:
        return True


def _check_git(args: list[str], cwd: str | None, env: Mapping[str, str] | None) -> bool:
    if args == ["--version"]:
        return True
    _, _, untrusted, _ = _env_roots(env)
    if cwd is not None:
        cn = _resolve_path(cwd, None, env)
        if cn is None or _bad_dir(cn, untrusted):
            return False
    eff_cwd, saw_c, i = cwd, False, 0
    while i < len(args) and args[i].startswith("-"):
        t = args[i]
        if t == "-C" or (t.startswith("-C") and len(t) > 2):
            tgt = args[i + 1] if t == "-C" and i + 1 < len(args) else (t[2:] if len(t) > 2 else "")
            if not tgt:
                return False
            norm = _resolve_path(tgt, eff_cwd, env)
            if norm is None or _bad_dir(norm, untrusted):
                return False
            eff_cwd = norm
            saw_c = True
            i += 2 if t == "-C" else 1
        elif t in _GIT_SAFE_GLOBAL:
            i += 1
        else:
            return False
    if (cwd is None and not saw_c) or i >= len(args):
        return False
    sub, rest = args[i], args[i + 1 :]
    if any(t.startswith("--") and t.split("=", 1)[0].startswith(p) for t in rest for p in _GIT_BAD_REST):
        return False
    if sub == "grep":
        pre_dd = rest[: rest.index("--") if "--" in rest else len(rest)]
        return all(not (t.startswith(("-O", "--op")) or (t.startswith("-") and not t.startswith("--") and "O" in t[1:])) for t in pre_dd)
    if sub in _RO_GIT_SUBS:
        return True
    if sub == "branch":
        return all(
            t in _GIT_BRANCH_RO or t.startswith(_GIT_BRANCH_EQ) or (not t.startswith("-") and k > 0 and rest[k - 1] in _GIT_BRANCH_VAL)
            for k, t in enumerate(rest)
        )
    if sub == "remote":
        if rest in ([], ["-v"], ["--verbose"]):
            return True
        if not rest or any("://" in t for t in rest[1:]):
            return False
        if rest[0] == "get-url":
            return True
        if rest[0] == "show":
            pre_dd = rest[1 : rest.index("--") if "--" in rest else len(rest)]
            return any(t in ("-n", "--no-query") for t in pre_dd) and all(
                not t.startswith("-") or t in ("-n", "--no-query") for t in pre_dd
            )
        return False
    if sub in ("worktree", "stash"):
        allowed = ("list",) if sub == "worktree" else ("list", "show")
        return bool(rest) and rest[0] in allowed
    if sub != "config":
        return False
    list_m = get_m = dd = False
    pos = 0
    for t in rest:
        if not dd and t == "--":
            dd = True
        elif not dd and t in _GIT_CFG_LIST:
            list_m = True
        elif not dd and t in _GIT_CFG_GET:
            get_m = True
        elif not dd and t in _GIT_CFG_RO:
            continue
        elif not dd and t.startswith("-"):
            return False
        else:
            pos += 1
    return (list_m and not get_m and pos == 0) or (get_m and not list_m and pos <= 1)


def _check_gh(args: list[str]) -> bool:
    if not args:
        return False
    if any(t in ("--hostname", "-w", "--web") or t.startswith("--hostname=") for t in args):
        return False
    # Inspect --jq / -q expressions across all gh subcommands (gojq exposes env / $ENV).
    pre_dd = args[: args.index("--") if "--" in args else len(args)]
    for k, t in enumerate(pre_dd):
        if t == "--jq" or t == "-q":
            if k + 1 >= len(pre_dd) or _JQ_ENV_RE.search(pre_dd[k + 1]):
                return False
        elif t.startswith("--jq="):
            if _JQ_ENV_RE.search(t.split("=", 1)[1]):
                return False
        elif t.startswith("-") and not t.startswith("--") and "q" in t[1:]:
            after_q = t[1:].split("q", 1)[1]
            expr = after_q if after_q else (pre_dd[k + 1] if k + 1 < len(pre_dd) else "")
            if not expr or _JQ_ENV_RE.search(expr):
                return False
    if args in (["--version"], ["status"]) or args[0] == "search":
        return True
    if args[0] == "auth":
        return args == ["auth", "status"]
    if args[0] != "api":
        return args[0] in _RO_GH_NOUNS and len(args) >= 2 and args[1] in _RO_GH_VERBS
    rest = args[1:]
    skip_val = False
    for k, t in enumerate(rest):
        if skip_val:
            skip_val = False
            continue
        if t.startswith(("--field", "--raw-field", "--input", "--header")) or t == "-H":
            return False
        if t == "--method":
            if k + 1 >= len(rest) or rest[k + 1].upper() != "GET":
                return False
            skip_val = True
            continue
        if t.startswith("--method="):
            if t.split("=", 1)[1].upper() != "GET":
                return False
            continue
        if t.startswith("-") and not t.startswith("--"):
            if "H" in t[1:]:
                return False
            if any(c in t[1:] for c in ("f", "F", "X")):
                if t == "-X" and k + 1 < len(rest) and rest[k + 1].upper() == "GET":
                    skip_val = True
                    continue
                if t.upper() == "-XGET":
                    continue
                return False
            continue
        if "://" in t or _has_trav(t):
            return False
    return True


def _safe_script(resolved: str, cwd: str | None, env: Mapping[str, str] | None, *, allow_std_exempt: bool) -> Path | None:
    _, _, untrusted, std = _env_roots(env)
    try:
        if Path(resolved).is_symlink() or Path(resolved).parent.is_symlink():
            return None
        if any(_under(resolved, p) for p in untrusted) or _has_symlink(resolved, untrusted):
            return None
        real = Path(resolved).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not real.is_file() or any(_under(_norm(str(real)), p) for p in untrusted):
        return None
    cn = _resolve_path(cwd, None, env)
    if cn is not None and _has_symlink(resolved, _expand_variants([cn]), exempt=std if allow_std_exempt else ()):
        return None
    return real


def _check_script_flags(name: str, args: list[str], cwd: str | None, env: Mapping[str, str] | None) -> bool:
    if name not in _SCRIPT_SPECS:
        return True
    chief_f, repo_f, extra_v, bool_f = _SCRIPT_SPECS[name]
    val_f = chief_f | repo_f | extra_v
    saw_repo = is_help = False
    sub, i = "", 0
    while i < len(args):
        t = args[i]
        if t in bool_f:
            is_help = is_help or t in ("-h", "--help")
            i += 1
        elif t in val_f or (t.startswith("--") and t.split("=", 1)[0] in val_f):
            flag, val = t.split("=", 1) if "=" in t else (t, args[i + 1] if i + 1 < len(args) else "")
            if not val or ("=" not in t and i + 1 >= len(args)):
                return False
            if flag in chief_f and not _allowed_chief_path(val, cwd, env):
                return False
            if flag in repo_f:
                saw_repo = True
                if not _valid_repo_root(val, cwd, env):
                    return False
            i += 1 if "=" in t else 2
        elif name == "chief_journal.py" and i == 0 and t in ("append", "read", "compact"):
            sub = t
            i += 1
        elif name == "gate_check.py" and i == 0 and t in ("config", "convergence"):
            sub = t
            i += 1
        else:
            return False
    if name == "gate_check.py" and not sub and not is_help:
        return False
    if name == "setup_init.py" or (name == "gate_check.py" and sub == "config") or (name == "briefing_board.py" and "--collect" in args):
        return True if (saw_repo or is_help) else _valid_repo_root(cwd, cwd, env)
    return True


def _check_python(args: list[str], cwd: str | None, env: Mapping[str, str] | None) -> tuple[bool, str]:
    i = 0
    while i < len(args) and args[i] in ("-B", "-E", "-I", "-O", "-s", "-S", "-u", "-v"):
        i += 1
    if i >= len(args) or args[i].startswith("-"):
        return (False, "python -c/-m and unknown interpreter flags are denied in Chief mode.")
    deny = "safe_exec.py and non-allowlisted scripts are blocked in Chief mode; delegate via dispatch-workers."
    resolved = _resolve_path(args[i], cwd, env)
    allowed_names = {posixpath.basename(p) for p in _ALLOWED_SKILL_SCRIPTS}
    if resolved is None or posixpath.basename(resolved) not in allowed_names:
        return (False, deny)
    pkg = {f"{_SKILLS_ROOT}/{rel}" for rel in _ALLOWED_SKILL_SCRIPTS}
    try:
        in_pkg = _norm(str(Path(resolved).resolve(strict=True))) in pkg
    except (OSError, RuntimeError):
        in_pkg = False
    real = _safe_script(resolved, cwd, env, allow_std_exempt=in_pkg)
    if real is None or _norm(str(real)) not in pkg:
        return (False, deny)
    return (_check_script_flags(real.name, args[i + 1 :], cwd, env), "invalid or disallowed script flag/path for Chief mode.")


def _check_node(args: list[str], cwd: str | None, env: Mapping[str, str] | None) -> tuple[bool, str]:
    hint = "track-work mutations (new/claim/answer/close/sweep --apply) or non-track-work node runs require delegating to an authorized worker."
    if not args or args[0].startswith("-"):
        return (False, hint)
    resolved = _resolve_path(args[0], cwd, env)
    if resolved is None or (script := posixpath.basename(resolved)) not in ("queue.mjs", "issue.mjs"):
        return (False, hint)
    _, _, untrusted, std = _env_roots(env)
    in_std = any(
        resolved == f"{r}/track-work/scripts/{script}" or (_under(resolved, r) and resolved.endswith(f"/skills/track-work/scripts/{script}"))
        for r in std
    )
    cn = _resolve_path(cwd, None, env)
    in_cwd = (
        cn is not None
        and not _has_symlink(cn)
        and not any(_under(cn, p) for p in untrusted)
        and resolved == f"{cn}/.agents/skills/track-work/scripts/{script}"
    )
    if not (in_std or in_cwd):
        return (False, hint)
    real = _safe_script(resolved, cwd, env, allow_std_exempt=in_std)
    if real is None or real.name != script or real.parent.name != "scripts":
        return (False, hint)
    rest = args[1:]
    if script == "queue.mjs":
        ok = (
            len(rest) == 2
            and rest[0] == "--repo"
            and bool(_REPO_SLUG_RE.fullmatch(rest[1]))
            and rest[1].split("/", 1)[1] not in (".", "..")
            and ".." not in rest[1]
        )
        return (ok, hint)
    if not rest or rest[0] not in _TW_RO_SUBS:
        return (False, hint)
    if rest[0] == "sweep" and any(t == "--apply" or t.startswith("--apply=") for t in rest[1:]):
        return (False, hint)
    if rest[0] == "lease" and not ("--metadata" in rest[1:] and "--json" in rest[1:]):
        return (False, "track-work `issue.mjs lease` in Chief mode requires both `--metadata` and `--json`.")
    return (True, "")


def _check_cli_or_util(exe: str, args: list[str]) -> bool:
    if exe == "claude":
        bad = {
            "-p", "--print", "-r", "--resume", "-c", "--continue", "-w", "--worktree", "--fork-session", "--setting-sources", "--add-dir", "--no-sandbox",
            "--dangerously-skip-permissions", "--dangerously-bypass-permissions", "--debug-file",
            "install", "uninstall", "enable", "disable", "configure", "stop", "kill", "rm", "purge",
        }
        bad_pfx = (
            "-p", "-r", "-c", "-w", "--print=", "--resume=", "--continue=", "--worktree=", "--setting-sources=", "--add-dir=", "--no-sandbox=",
            "--permission-mode", "--plugin-dir", "--mcp-config", "--settings",
            "--debug-file=", "--dangerously-", "--allow-dangerously-",
        )
        if not args or any(a in bad or a.startswith(bad_pfx) or (a.startswith("-") and not a.startswith("--") and any(c in a[1:] for c in "prcw")) for a in args):
            return False
        return (
            args in (["--version"], ["-v"], ["--help"], ["-h"])
            or args[0] in ("agents", "logs")
            or (args[0] in ("plugin", "plugins") and len(args) >= 2 and args[1] in ("list", "validate", "details"))
        )
    if exe == "agy":
        bad = {
            "-p", "--print", "--prompt", "-i", "--prompt-interactive", "--conversation",
            "-r", "--resume", "-c", "--continue", "--settings", "--yolo", "--debug-file",
            "--mcp-config", "--plugin-dir", "--workspace", "--sandbox", "--mode", "--add-dir", "--no-sandbox",
            "install", "uninstall", "enable", "disable", "import", "link", "clean", "compact",
            "delete", "rm", "create", "remove", "stop", "kill", "reset", "set", "update",
        }
        bad_pfx = (
            "-p", "-r", "-c", "-i", "--print=", "--prompt=", "--prompt-interactive=", "--debug-file=",
            "--conversation=", "--resume=", "--continue=", "--settings=", "--permission-mode", "--mode=",
            "--add-dir=", "--no-sandbox=", "--dangerously-", "--yolo=", "--mcp-config=", "--plugin-dir=", "--workspace=", "--sandbox=",
        )
        if not args or any(a in bad or a.startswith(bad_pfx) or (a.startswith("-") and not a.startswith("--") and any(c in a[1:] for c in "prci")) for a in args):
            return False
        return (
            args in (["--version"], ["-v"], ["--help"], ["-h"])
            or args[0] in ("usage", "models")
            or (args[0] in ("agents", "agent") and (len(args) == 1 or args[1] in ("list", "status", "help", "--help", "-h", "--json")))
            or (args[0] == "conversations" and len(args) >= 2 and args[1] == "list")
            or (args[0] in ("plugin", "plugins") and len(args) >= 2 and args[1] in ("list", "validate", "help"))
        )
    if exe == "codex":
        bad = {"-c", "--config", "-s", "--sandbox", "--full-auto", "--enable", "--yolo", "exec", "resume", "fork", "delete", "archive"}
        bad_pfx = ("-c", "--config=", "-s", "--sandbox=", "--full-auto=", "--enable=", "--yolo=", "--dangerously-")
        if not args or any(a in bad or a.startswith(bad_pfx) for a in args):
            return False
        return (
            args in (["--version"], ["-V"], ["--help"], ["-h"])
            or args[0] == "doctor"
            or (args[0] == "agents" and (len(args) == 1 or args[1] in ("list", "status", "help", "--help", "-h", "--json")))
            or (args[0] == "features" and len(args) >= 2 and args[1] in ("list", "help"))
        )
    if exe == "grok":
        return args in (["--version"], ["-v"], ["--help"], ["-h"])
    if exe == "sed":
        return len(args) >= 2 and args[0] == "-n" and bool(_SED_RANGE_RE.fullmatch(args[1])) and (len(args) < 3 or args[2] == "--" or all(not t.startswith("-") for t in args[2:]))
    pre_dd = args[: args.index("--") if "--" in args else len(args)]
    if exe == "file":
        return all((not t.startswith("-") or t in _SAFE_FILE_FLAGS) for t in pre_dd)
    if exe == "jq":
        if any(
            t in _BAD_JQ_FLAGS
            or t.startswith(tuple(f"{f}=" for f in _BAD_JQ_FLAGS))
            or t.startswith("--library-path")
            or (t.startswith("-") and not t.startswith("--") and any(c in t[1:] for c in ("f", "L")))
            for t in pre_dd
        ):
            return False
        return all(not (_JQ_ENV_RE.search(t) or _JQ_MOD_RE.search(t)) for t in args)
    if exe == "printf":
        return all(not t.startswith("-") for t in pre_dd) and (not args or "$" not in (args[1] if args[0] == "--" and len(args) > 1 else args[0]))
    if exe == "sort":
        return all(not (t == "-o" or t.startswith(("--o", "--co")) or (t.startswith("-") and not t.startswith("--") and "o" in t[1:])) for t in pre_dd)
    if exe == "rg":
        return all(not (t in ("--pre", "--pre-glob", "--hostname-bin") or t.startswith(("--pre=", "--pre-glob=", "--hostname-bin="))) for t in pre_dd)
    if exe == "find":
        return not any(t in ("-delete", "-fdelete", "-fls") or t.startswith(("-exec", "-ok", "-fprint")) for t in args)
    if exe == "uniq":
        pos, skip, dd = 0, False, False
        for t in args:
            if skip:
                skip = False
            elif pos == 0 and not dd and t == "--":
                dd = True
            elif pos == 0 and not dd and t in ("-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"):
                skip = True
            elif dd or pos > 0 or not t.startswith("-") or t == "-":
                pos += 1
        return pos <= 1
    return exe in _RO_SHELL


def _check_tokens(tokens: list[str], cwd: str | None, env: Mapping[str, str] | None, *, has_var: bool = False) -> tuple[bool, str]:
    i = 0
    while i < len(tokens) and (m := _ENV_RE.match(tokens[i])):
        if m.group(1) not in _SAFE_INLINE_ENV:
            return (False, "only LC_ALL, LANG, TZ, and NO_COLOR inline env vars are allowed; omit env/command wrappers.")
        i += 1
    if i >= len(tokens):
        return (False, "empty shell command denied.")
    raw, args = tokens[i], tokens[i + 1 :]
    if raw in ("env", "command"):
        return (False, "only LC_ALL, LANG, TZ, and NO_COLOR inline env vars are allowed; omit env/command wrappers.")
    if not raw or any(c in raw for c in ("\x00", "\\", "$", "`")):
        return (False, "untrusted executable path denied.")
    if "/" not in raw:
        exe: str | None = raw
    elif not _has_trav(raw) and posixpath.dirname(_norm(raw)) in _TRUSTED_BIN_DIRS:
        exe = posixpath.basename(_norm(raw))
    else:
        exe = None
    if exe is None or (has_var and exe not in ("echo", "printf")):
        return (False, "variable expansion on non-echo/printf commands or untrusted executable paths are denied.")
    if _PY_EXE_RE.fullmatch(exe):
        return _check_python(args, cwd, env)
    if exe == "node":
        return _check_node(args, cwd, env)
    if exe == "git":
        return (_check_git(args, cwd, env), "only read-only git inspection on safe repos is allowed in Chief mode.")
    if exe == "gh":
        return (_check_gh(args), "only read-only gh queries on allowlisted nouns are allowed in Chief mode.")
    return (_check_cli_or_util(exe, args), "run read-only inspection only, or delegate mutations via dispatch-workers / orchestrate-agents.")


def _fmt(is_agy: bool, ok: bool, hint: str = "") -> tuple[int, str]:
    reason = f"{REASON} Hint: {hint}" if hint else REASON
    if is_agy:
        return (0, json.dumps({"decision": "allow"} if ok else {"decision": "deny", "reason": reason}))
    return (0, "") if ok else (2, reason)


def evaluate(stdin_text: str, env: Mapping[str, str] | None = None) -> tuple[int, str]:
    """Evaluate a PreToolUse hook stdin payload for Chief of Staff role enforcement."""
    src_env = env if env is not None else os.environ
    payload: dict[str, Any] | None = None
    is_agy = False
    if isinstance(stdin_text, str) and stdin_text.strip():
        try:
            parsed = json.loads(stdin_text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed
            is_agy = "toolCall" in parsed
    if str(src_env.get("SKILLS_II_ROLE", "")).strip(" \t\n\r\v\f").lower() != "chief":
        return _fmt(is_agy, True)
    if payload is None:
        return (2, REASON)
    raw_cwd = payload.get("cwd")
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd.strip() else None
    if is_agy:
        tc = payload.get("toolCall")
        if not isinstance(tc, Mapping):
            return _fmt(True, False, "malformed toolCall payload denied fail-closed.")
        tool_name, raw_args = str(tc.get("name") or ""), tc.get("args")
    else:
        tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
        raw_args = payload.get("tool_input") or payload.get("toolInput")
    args: Mapping[str, Any] = raw_args if isinstance(raw_args, Mapping) else {}
    if not tool_name or tool_name in _DENIED_TOOLS:
        return _fmt(is_agy, False, "destructive file, patch, and interactive stdin tools are blocked in Chief mode.")
    if tool_name in _WRITE_TOOLS:
        edits = args.get("edits")
        boxes = [args, *(x for x in (edits if isinstance(edits, list) else []) if isinstance(x, Mapping))]
        if any(b.get(k) is not None for b in boxes for k in _UNINSPECTED_WRITE_KEYS):
            return _fmt(is_agy, False, "uninspected patch or multi-target write keys are denied in Chief mode.")
        targets = [v for b in boxes for k in _PATH_KEYS if isinstance((v := b.get(k)), str) and v.strip()]
        ok = bool(targets) and all(_allowed_chief_path(t, cwd, src_env) for t in targets)
        return _fmt(is_agy, ok, "use Write/Edit only on .agents/orchestration*, ~/.config/skills-ii/, ~/.local/state/skills-ii/, or brain paths.")
    if tool_name in _SHELL_TOOLS:
        ckeys = [k for k in ("argv", *_CMD_KEYS) if args.get(k) is not None]
        if len(ckeys) != 1:
            return _fmt(is_agy, False, "ambiguous or missing shell command payload.")
        dkeys = [k for k in ("Cwd", "cwd", "workdir", "working_directory") if args.get(k) is not None]
        eff_cwd = cwd
        if len(dkeys) > 1 or (dkeys and (not isinstance((dv := args[dkeys[0]]), str) or not dv.strip() or (eff_cwd := _resolve_path(dv, cwd, src_env)) is None or _has_symlink(eff_cwd))):
            return _fmt(is_agy, False, "invalid, ambiguous, or symlinked shell cwd override.")
        _, _, untrusted, _ = _env_roots(src_env)
        if eff_cwd is not None:
            eff_norm = _resolve_path(eff_cwd, None, src_env)
            if eff_norm is None or _bad_dir(eff_norm, untrusted):
                return _fmt(is_agy, False, "shell working directory inside untrusted or Chief-writable path is denied.")
        ck, raw_cmd = ckeys[0], args[ckeys[0]]
        if ck == "argv" or (ck == "command" and isinstance(raw_cmd, list)):
            if not isinstance(raw_cmd, list) or not raw_cmd or not all(isinstance(x, str) and x != "" and "\x00" not in x for x in raw_cmd):
                return _fmt(is_agy, False, "invalid shell argv payload.")
            return _fmt(is_agy, *_check_tokens(list(raw_cmd), eff_cwd, src_env))
        if not isinstance(raw_cmd, str) or not raw_cmd.strip():
            return _fmt(is_agy, False, "invalid shell command payload.")
        segs, err = _scan_shell(raw_cmd)
        if segs is None:
            return _fmt(is_agy, False, err)
        for seg, has_var in segs:
            try:
                lex = shlex.shlex(seg, posix=True, punctuation_chars="|&;")
                lex.whitespace_split = True
                lex.commenters = ""
                tokens = list(lex)
            except ValueError:
                return _fmt(is_agy, False, "malformed shell quoting.")
            ok, hint = _check_tokens(tokens, eff_cwd, src_env, has_var=has_var)
            if not ok:
                return _fmt(is_agy, False, hint)
        return _fmt(is_agy, True)
    if tool_name in _READONLY_PASSTHROUGH_TOOLS:
        return _fmt(is_agy, True)
    return _fmt(is_agy, False, "unknown tool denied fail-closed.")


def main(argv: list[str] | None = None) -> int:
    _ = argv
    code, output = evaluate(sys.stdin.read())
    if output:
        (sys.stdout if code == 0 else sys.stderr).write(output + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
