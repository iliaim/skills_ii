#!/usr/bin/env python3
"""Install, link, check, doctor, or uninstall skills-ii across Antigravity, Claude Code, Codex, and universal .agents."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    tomllib = None  # type: ignore[assignment]

PLUGIN_NAME = "skills-ii"
GUARD_HOOK_NEEDLES = ("chief_guard_hook.sh", "chief_guard.py")
_PROVIDER_GUARD_PROBES: dict[str, tuple[str, ...]] = {
    "claude": ("Edit", "Write", "MultiEdit", "NotebookEdit", "Bash", "mcp__filesystem__write_file"),
    "codex": (
        "Edit",
        "Write",
        "MultiEdit",
        "NotebookEdit",
        "apply_patch",
        "write_file",
        "edit_file",
        "create_file",
        "Bash",
        "bash",
        "Shell",
        "shell",
        "exec_command",
        "shell_command",
        "run_command",
        "send_command_input",
        "local_shell",
        "write_stdin",
        "delete_file",
        "remove_file",
        "move_file",
        "rename_file",
        "mcp__filesystem__write_file",
    ),
    "antigravity": (
        "write_to_file",
        "write_file",
        "edit_file",
        "create_file",
        "replace_file_content",
        "multi_replace_file_content",
        "delete_file",
        "remove_file",
        "move_file",
        "rename_file",
        "apply_patch",
        "run_command",
        "send_command_input",
        "write_stdin",
        "exec_command",
        "shell_command",
        "call_mcp_tool",
        "mcp_github_merge",
    ),
}
DEFAULT_PROVIDERS = ("antigravity", "claude", "codex")
ALL_DOCTOR_PROVIDERS = ("antigravity", "claude", "codex", "universal")
VALID_PROVIDERS = ("all", "antigravity", "claude", "codex", "universal")
LEGACY_SKILLS = ("delegate-to-thread", "orchestrate-threads")
ANTIGRAVITY_RUNTIME_ENTRIES = (
    "plugin.json",
    "hooks.json",
    ".codex-plugin/hooks.json",
    "LICENSE",
    "README.md",
    "skills",
)
COPY_IGNORE_NAMES = {".git", ".pytest_cache", "__pycache__", ".venv", ".DS_Store", "tests", "evals", "research"}


@dataclass(frozen=True)
class TargetSpec:
    provider: str
    dest: Path
    source: Path
    is_plugin: bool = False


@dataclass(frozen=True)
class DoctorFinding:
    severity: str  # "error" | "warning"
    code: str
    message: str
    provider: str | None = None
    path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "severity": self.severity,
            "code": self.code,
            "message": self.message,
        }
        if self.provider is not None:
            payload["provider"] = self.provider
        if self.path is not None:
            payload["path"] = self.path
        return payload


def discover_skills(repo_root: Path) -> list[Path]:
    """Discover canonical skill directories containing SKILL.md under skills/."""
    skills_dir = repo_root / "skills"
    if not skills_dir.is_dir():
        raise FileNotFoundError(f"Missing skills directory: {skills_dir}")
    skills = sorted(
        entry for entry in skills_dir.iterdir()
        if entry.is_dir() and (entry / "SKILL.md").is_file()
    )
    if not skills:
        raise FileNotFoundError(f"No skills with SKILL.md found under: {skills_dir}")
    return skills


def parse_providers(raw_values: list[str] | None) -> list[str]:
    """Parse repeatable or comma-separated --providers values preserving order."""
    if raw_values is None:
        return list(DEFAULT_PROVIDERS)
    selected: list[str] = []
    for chunk in raw_values:
        for item in chunk.split(","):
            name = item.strip().lower()
            if not name:
                continue
            if name not in VALID_PROVIDERS:
                raise ValueError(f"Unknown provider {name!r}; expected one of: {', '.join(VALID_PROVIDERS)}")
            expanded = DEFAULT_PROVIDERS if name == "all" else (name,)
            for prov in expanded:
                if prov not in selected:
                    selected.append(prov)
    if not selected:
        raise ValueError(f"Empty --providers value; expected one of: {', '.join(VALID_PROVIDERS)}")
    return selected


def _resolve_antigravity_plugins_dir(source_env: dict[str, str] | os._Environ[str]) -> Path:
    for key in ("AGY_GEMINI_ROOT", "GEMINI_ROOT", "GEMINI_HOME", "GEMINI_CLI_HOME"):
        raw = (source_env.get(key) or "").strip()
        if not raw:
            continue
        root = Path(raw).expanduser()
        if root.name == ".gemini":
            return root / "config" / "plugins"
        if (root / ".gemini").is_dir() and not (root / "config").is_dir():
            return root / ".gemini" / "config" / "plugins"
        return root / "config" / "plugins"
    return Path("~/.gemini/config/plugins").expanduser()


def default_provider_dirs(env: dict[str, str] | None = None) -> dict[str, Path]:
    """Resolve default destination parent directories per provider."""
    source_env = env if env is not None else os.environ
    claude_home = Path((source_env.get("CLAUDE_CONFIG_DIR") or "").strip() or "~/.claude").expanduser()
    codex_home = Path((source_env.get("CODEX_HOME") or "").strip() or "~/.codex").expanduser()
    return {
        "antigravity": _resolve_antigravity_plugins_dir(source_env),
        "claude": claude_home / "skills",
        "codex": codex_home / "skills",
        "universal": Path("~/.agents/skills").expanduser(),
    }


def build_targets(repo_root: Path, providers: list[str], dirs: dict[str, Path]) -> list[TargetSpec]:
    """Build ordered target specifications for the selected providers."""
    skills = discover_skills(repo_root)
    targets: list[TargetSpec] = []
    for provider in providers:
        base_dir = dirs[provider]
        if provider == "antigravity":
            targets.append(TargetSpec(provider=provider, dest=base_dir / PLUGIN_NAME, source=repo_root, is_plugin=True))
        else:
            for skill in skills:
                targets.append(TargetSpec(provider=provider, dest=base_dir / skill.name, source=skill, is_plugin=False))
    return targets


def _ignore_copy_entries(_src: str, names: list[str]) -> set[str]:
    return {name for name in names if name in COPY_IGNORE_NAMES or name.endswith((".pyc", ".pyo"))}


def _remove_path(path: Path) -> None:
    if path.is_symlink() or (os.path.lexists(path) and not path.is_dir()):
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _dest_entry_path(dest: Path) -> Path:
    """Resolve destination path without following a final symlink leaf."""
    if dest.is_symlink():
        return dest.parent.resolve() / dest.name
    return dest.resolve()


def _is_managed_symlink(dest: Path, repo_root: Path) -> bool:
    """Return True only when symlink `dest` points inside (or directly to) `repo_root`."""
    try:
        raw_target = Path(os.readlink(dest))
        resolved_target = (raw_target if raw_target.is_absolute() else dest.parent / raw_target).resolve()
        return resolved_target.is_relative_to(repo_root.resolve())
    except (OSError, RuntimeError):
        return False


def _check_no_overlap(dest: Path, source: Path, repo_root: Path) -> None:
    """Reject self-overwrite or parent/child path overlap even when --force is passed."""
    dest_entry = _dest_entry_path(dest)
    for protected in (source.resolve(), repo_root.resolve()):
        if (
            dest_entry == protected
            or protected.is_relative_to(dest_entry)
            or dest_entry.is_relative_to(protected)
        ):
            raise RuntimeError(
                f"Refusing to modify target {dest} because it overlaps source path {protected}"
            )


def _validate_targets(
    targets: list[TargetSpec], repo_root: Path, *, uninstall: bool, force: bool, mode: str = "link"
) -> None:
    """Pre-validate all targets before touching disk so conflicts fail atomically."""
    verb = "remove" if uninstall else "overwrite"
    seen_dests: dict[Path, str] = {}
    for spec in targets:
        _check_no_overlap(spec.dest, spec.source, repo_root)
        dest_key = spec.dest.parent.resolve() / spec.dest.name
        if dest_key in seen_dests:
            raise RuntimeError(
                f"Conflicting target path {spec.dest} shared by providers "
                f"{seen_dests[dest_key]!r} and {spec.provider!r}"
            )
        seen_dests[dest_key] = spec.provider

        dest = spec.dest
        if dest.is_symlink():
            if not force and not _is_managed_symlink(dest, repo_root):
                raise RuntimeError(
                    f"Refusing to {verb} foreign symlink {dest} -> {os.readlink(dest)} without --force"
                )
        elif dest.exists():
            if not force:
                raise RuntimeError(
                    f"Refusing to {verb} non-symlink path {dest} without --force"
                )
        if not uninstall and mode == "copy":
            _validate_copy_source(spec, repo_root)


def _check_symlink_in_repo(cand: Path, root_resolved: Path) -> Path:
    try:
        resolved = cand.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(f"Refusing broken/looping symlink during copy: {cand}") from exc
    if not resolved.is_relative_to(root_resolved):
        raise RuntimeError(f"Refusing symlink escaping repo root during copy: {cand} -> {resolved}")
    rel_parts = resolved.relative_to(root_resolved).parts
    if any(part in COPY_IGNORE_NAMES for part in rel_parts):
        raise RuntimeError(f"Refusing symlink into ignored directory during copy: {cand} -> {resolved}")
    if resolved.name.endswith((".pyc", ".pyo")):
        raise RuntimeError(f"Refusing symlink to ignored bytecode file during copy: {cand} -> {resolved}")
    return resolved


def _check_prefix_symlinks(src_abs: Path, root_abs: Path, root_resolved: Path) -> None:
    for base in (root_abs, root_resolved):
        if src_abs.is_relative_to(base):
            cur = base
            for part in src_abs.relative_to(base).parts:
                cur = cur / part
                if cur.is_symlink():
                    _check_symlink_in_repo(cur, root_resolved)
            return
    if src_abs.is_symlink():
        _check_symlink_in_repo(src_abs, root_resolved)


def _walk_dir_no_escaping_symlinks(
    src_abs: Path,
    src_real: Path,
    repo_root: Path,
    root_resolved: Path,
    visited: set[Path],
    clean_dirs: set[Path],
) -> None:
    for dirpath, dirnames, filenames in os.walk(src_abs, followlinks=False):
        dirnames[:] = [
            d for d in dirnames
            if d not in COPY_IGNORE_NAMES and not d.endswith((".pyc", ".pyo"))
        ]
        for entry in (*dirnames, *filenames):
            if entry in COPY_IGNORE_NAMES or entry.endswith((".pyc", ".pyo")):
                continue
            cand = Path(dirpath) / entry
            if not cand.is_symlink():
                continue
            resolved = _check_symlink_in_repo(cand, root_resolved)
            if not resolved.is_dir():
                continue
            if resolved in visited or src_real.is_relative_to(resolved):
                raise RuntimeError(f"Refusing cyclic symlink directory during copy: {cand} -> {resolved}")
            _assert_no_escaping_symlinks(resolved, repo_root, _visited=visited, _clean_dirs=clean_dirs)


def _assert_no_escaping_symlinks(
    src: Path,
    repo_root: Path,
    _visited: set[Path] | None = None,
    _clean_dirs: set[Path] | None = None,
) -> None:
    visited = set() if _visited is None else _visited
    clean_dirs = set() if _clean_dirs is None else _clean_dirs
    root_resolved = repo_root.resolve()
    root_abs = Path(os.path.abspath(os.fspath(repo_root)))
    src_abs = Path(os.path.abspath(os.fspath(src)))
    _check_prefix_symlinks(src_abs, root_abs, root_resolved)
    if not os.path.lexists(src_abs) or not src_abs.is_dir():
        return
    try:
        src_real = src_abs.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError(f"Refusing broken/looping directory during copy: {src_abs}") from exc
    if src_real in visited:
        raise RuntimeError(f"Refusing cyclic symlink directory during copy: {src_abs} -> {src_real}")
    if src_real in clean_dirs:
        return
    visited.add(src_real)
    try:
        _walk_dir_no_escaping_symlinks(src_abs, src_real, repo_root, root_resolved, visited, clean_dirs)
        clean_dirs.add(src_real)
    finally:
        visited.discard(src_real)


def _validate_copy_source(spec: TargetSpec, repo_root: Path) -> None:
    if spec.is_plugin:
        for item_name in ANTIGRAVITY_RUNTIME_ENTRIES:
            _assert_no_escaping_symlinks(spec.source / item_name, spec.source)
    else:
        _assert_no_escaping_symlinks(spec.source, repo_root)


def _copy_plugin_runtime(source_repo: Path, dest: Path, *, validated: bool = False) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for item_name in ANTIGRAVITY_RUNTIME_ENTRIES:
        src = source_repo / item_name
        dst = dest / item_name
        if not validated:
            _assert_no_escaping_symlinks(src, source_repo)
        if not os.path.lexists(src):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=_ignore_copy_entries)
        else:
            shutil.copy2(src, dst)


def _install_target(
    spec: TargetSpec,
    mode: str,
    *,
    dry_run: bool,
    repo_root: Path | None = None,
    validate_copy: bool = True,
) -> None:
    eff_repo_root = repo_root if repo_root is not None else (spec.source if spec.is_plugin else spec.source.parent.parent)
    if mode == "copy" and validate_copy:
        _validate_copy_source(spec, eff_repo_root)
    dest, source = spec.dest, spec.source.resolve()
    dest_exists = dest.is_symlink() or dest.exists()
    if dest_exists:
        if dry_run:
            print(f"[dry-run] replace {dest}")
        else:
            _remove_path(dest)

    if dry_run:
        verb = "symlink" if mode == "link" else "copy"
        print(f"[dry-run] {verb} {dest} <- {source}")
        return

    dest.parent.mkdir(parents=True, exist_ok=True)
    if mode == "link":
        dest.symlink_to(source, target_is_directory=True)
        print(f"[linked] {spec.provider}: {dest} -> {source}")
    elif spec.is_plugin:
        _copy_plugin_runtime(spec.source, dest, validated=True)
        print(f"[copied] {spec.provider}: {dest} <- {source} (runtime files)")
    else:
        shutil.copytree(source, dest, ignore=_ignore_copy_entries)
        print(f"[copied] {spec.provider}: {dest} <- {source}")


def _uninstall_target(spec: TargetSpec, *, dry_run: bool) -> None:
    dest = spec.dest
    if not dest.is_symlink() and not dest.exists():
        print(f"[absent] {spec.provider}: {dest}")
        return
    if dry_run:
        print(f"[dry-run] remove {dest}")
        return
    _remove_path(dest)
    print(f"[removed] {spec.provider}: {dest}")


def _check_target(spec: TargetSpec) -> tuple[bool, str]:
    dest, expected = spec.dest, spec.source.resolve()
    if dest.is_symlink():
        if not dest.exists():
            return False, f"[broken] {spec.provider}: {dest} -> {os.readlink(dest)}"
        try:
            resolved = dest.resolve()
        except RuntimeError:
            return False, f"[broken] {spec.provider}: {dest} -> {os.readlink(dest)} (symlink loop)"
        if resolved != expected:
            return False, f"[mismatch] {spec.provider}: {dest} -> {resolved} (expected {expected})"
        return True, f"[ok:link] {spec.provider}: {dest} -> {resolved}"
    if dest.is_dir():
        if spec.is_plugin:
            required = ["plugin.json", "hooks.json"]
            if (expected / ".codex-plugin/hooks.json").is_file():
                required.append(".codex-plugin/hooks.json")
            for skill in discover_skills(expected):
                required.append(f"skills/{skill.name}/SKILL.md")
            missing = [rel for rel in required if not (dest / rel).is_file()]
            if missing:
                return False, f"[incomplete] {spec.provider}: {dest} missing {', '.join(missing)}"
            return True, f"[ok:copy] {spec.provider}: {dest}"
        if (dest / "SKILL.md").is_file():
            return True, f"[ok:copy] {spec.provider}: {dest}"
        return False, f"[incomplete] {spec.provider}: {dest} missing SKILL.md"
    if dest.exists():
        return False, f"[invalid] {spec.provider}: {dest} is not a directory or symlink"
    return False, f"[missing] {spec.provider}: {dest}"


def _load_json_safe(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def _load_toml_safe(path: Path) -> dict[str, Any] | None:
    if tomllib is None or not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _is_skills_ii_plugin_id(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    normalized = value.strip()
    return normalized == PLUGIN_NAME or normalized.startswith(f"{PLUGIN_NAME}@")


def _strip_unquoted_shell_comment(cmd: str) -> str:
    lines_out: list[str] = []
    for line in cmd.splitlines():
        in_s = in_d = esc = False
        cut = len(line)
        for i, ch in enumerate(line):
            if esc:
                esc = False
                continue
            if ch == "\\" and not in_s:
                esc = True
                continue
            if ch == "'" and not in_d:
                in_s = not in_s
                continue
            if ch == '"' and not in_s:
                in_d = not in_d
                continue
            if ch == "#" and not in_s and not in_d and (i == 0 or line[i - 1] in " \t;|&\n"):
                cut = i
                break
        lines_out.append(line[:cut])
    return "\n".join(lines_out)


def _matcher_covers_provider(matcher: Any, provider: str | None) -> bool:
    if provider is None or matcher is None or matcher == "" or matcher == "*":
        return True
    if not isinstance(matcher, str):
        return False
    try:
        rx = re.compile(matcher)
    except re.error:
        return False
    probes = _PROVIDER_GUARD_PROBES.get(provider, ())
    return all(rx.fullmatch(p) is not None for p in probes)


def _contains_guard_command(node: Any, *, provider: str | None = None) -> bool:
    if isinstance(node, list):
        return any(_contains_guard_command(item, provider=provider) for item in node)
    if isinstance(node, dict):
        if node.get("enabled") is False:
            return False
        if "hooks" in node:
            if not _matcher_covers_provider(node.get("matcher"), provider):
                return False
            return _contains_guard_command(node.get("hooks"), provider=provider)
        hook_type = node.get("type")
        if hook_type is not None and hook_type != "command":
            return False
        cmd = node.get("command")
        if isinstance(cmd, str):
            uncommented = _strip_unquoted_shell_comment(cmd)
            if any(needle in uncommented for needle in GUARD_HOOK_NEEDLES):
                return True
    return False


def _has_pre_tool_use_guard(path: Path, *, provider: str | None = None) -> bool:
    data = _load_json_safe(path)
    if not isinstance(data, dict):
        return False
    hooks = data.get("hooks")
    if isinstance(hooks, dict) and isinstance(hooks.get("PreToolUse"), list):
        if _contains_guard_command(hooks["PreToolUse"], provider=provider):
            return True
    if provider == "antigravity":
        for val in data.values():
            if isinstance(val, dict) and isinstance(val.get("PreToolUse"), list):
                if _contains_guard_command(val["PreToolUse"], provider=provider):
                    return True
    return False


def _extract_skills_ii_plugin_ids(data: Any) -> list[str]:
    """Return active skills-ii plugin IDs from dict-keyed or list-based plugin registries."""
    if data is None:
        return []
    entries = data.get("plugins") if isinstance(data, dict) else data
    matched: list[str] = []

    if isinstance(entries, dict):
        for key, value in entries.items():
            if not _is_skills_ii_plugin_id(key):
                continue
            if isinstance(value, list):
                active = any(
                    (isinstance(item, dict) and item.get("enabled") is not False)
                    or (isinstance(item, str) and bool(item.strip()))
                    or (item is True)
                    for item in value
                )
            elif isinstance(value, dict):
                active = value.get("enabled") is not False
            elif isinstance(value, bool):
                active = value
            else:
                active = bool(value)
            if active:
                matched.append(key.strip())
    elif isinstance(entries, list):
        for item in entries:
            if isinstance(item, str):
                if _is_skills_ii_plugin_id(item):
                    matched.append(item.strip())
            elif isinstance(item, dict):
                if item.get("enabled") is False:
                    continue
                for field in ("id", "name", "plugin", "pluginId"):
                    candidate = item.get(field)
                    if _is_skills_ii_plugin_id(candidate):
                        matched.append(candidate.strip())
                        break
    return matched


def _claude_enabled_plugins_map(claude_home: Path) -> dict[str, bool]:
    merged: dict[str, bool] = {}
    for settings_name in ("settings.json", "settings.local.json"):
        data = _load_json_safe(claude_home / settings_name)
        if not isinstance(data, dict):
            continue
        enabled = data.get("enabledPlugins")
        if isinstance(enabled, dict):
            for key, value in enabled.items():
                if isinstance(key, str) and isinstance(value, bool):
                    merged[key.strip()] = value
    return merged


def _has_claude_settings_hook(claude_home: Path) -> bool:
    for settings_name in ("settings.json", "settings.local.json"):
        if _has_pre_tool_use_guard(claude_home / settings_name, provider="claude"):
            return True
    return False


def _iter_plugin_cache_candidates(cache_dir: Path) -> list[Path]:
    """Yield non-symlink plugin candidate directories under cache/, including one version subdirectory level."""
    candidates: list[Path] = []
    if cache_dir.is_symlink():
        return candidates
    direct = cache_dir / PLUGIN_NAME
    if direct.is_dir() and not direct.is_symlink():
        candidates.append(direct)
        try:
            for ver_dir in sorted(direct.iterdir()):
                if ver_dir.is_dir() and not ver_dir.is_symlink():
                    candidates.append(ver_dir)
        except OSError:
            pass
    if cache_dir.is_dir():
        try:
            for marketplace_dir in sorted(cache_dir.iterdir()):
                if not marketplace_dir.is_dir() or marketplace_dir.is_symlink():
                    continue
                mp_plugin = marketplace_dir / PLUGIN_NAME
                if mp_plugin.is_dir() and not mp_plugin.is_symlink():
                    candidates.append(mp_plugin)
                    try:
                        for ver_dir in sorted(mp_plugin.iterdir()):
                            if ver_dir.is_dir() and not ver_dir.is_symlink():
                                candidates.append(ver_dir)
                    except OSError:
                        pass
        except OSError:
            pass
    return candidates


def _plugin_dir_has_guard(candidate: Path, *, provider: str) -> bool:
    """Verify plugin dir has no symlink components, valid hooks manifest, +x hook wrapper, and regular chief_guard.py."""
    if not candidate.is_dir() or candidate.is_symlink():
        return False
    scripts_parts = ("skills", "chief-of-staff", "scripts")
    cur = candidate
    for part in scripts_parts:
        cur = cur / part
        if cur.is_symlink() or not cur.is_dir():
            return False
    hook_script = cur / "chief_guard_hook.sh"
    guard_py = cur / "chief_guard.py"
    if not hook_script.is_file() or hook_script.is_symlink():
        return False
    if not guard_py.is_file() or guard_py.is_symlink():
        return False
    try:
        if not (hook_script.stat().st_mode & stat.S_IXUSR):
            return False
    except OSError:
        return False
    plugin_meta = candidate / f".{provider}-plugin"
    meta_hooks = plugin_meta / "hooks.json"
    root_hooks = candidate / "hooks.json"
    meta_ok = (
        not plugin_meta.is_symlink()
        and not meta_hooks.is_symlink()
        and _has_pre_tool_use_guard(meta_hooks, provider=provider)
    )
    root_ok = not root_hooks.is_symlink() and _has_pre_tool_use_guard(root_hooks, provider=provider)
    return meta_ok or root_ok


def _claude_enabled_install_paths(plugins_dir: Path, enabled_map: Mapping[str, bool]) -> list[Path]:
    """Extract absolute installPath dirs for enabled skills-ii entries in Claude installed_plugins.json."""
    data = _load_json_safe(plugins_dir / "installed_plugins.json")
    paths: list[Path] = []
    if not isinstance(data, dict):
        return paths
    plugins = data.get("plugins")
    if isinstance(plugins, dict):
        for key, val in plugins.items():
            if not _is_skills_ii_plugin_id(key) or enabled_map.get(key.strip(), True) is False:
                continue
            entries = val if isinstance(val, list) else [val]
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("enabled") is False:
                    continue
                ip = entry.get("installPath")
                if isinstance(ip, str) and ip.strip():
                    cand = Path(ip.strip())
                    if cand.is_absolute():
                        paths.append(cand)
    elif isinstance(plugins, list):
        for item in plugins:
            if not isinstance(item, dict) or item.get("enabled") is False:
                continue
            matched_id: str | None = None
            for field in ("id", "name", "plugin", "pluginId"):
                cand = item.get(field)
                if _is_skills_ii_plugin_id(cand):
                    matched_id = cand.strip()
                    break
            if matched_id and enabled_map.get(matched_id, True) is not False:
                ip = item.get("installPath")
                if isinstance(ip, str) and ip.strip():
                    cand = Path(ip.strip())
                    if cand.is_absolute():
                        paths.append(cand)
    return paths


def _has_claude_native_plugin_installed(claude_home: Path) -> bool:
    """Return True if a Claude skills-ii native plugin is installed (regardless of hook health)."""
    plugins_dir = claude_home / "plugins"
    enabled_map = _claude_enabled_plugins_map(claude_home)
    skills_ii_states = [v for k, v in enabled_map.items() if _is_skills_ii_plugin_id(k)]

    installed_ids = _extract_skills_ii_plugin_ids(_load_json_safe(plugins_dir / "installed_plugins.json"))
    if installed_ids and any(enabled_map.get(pid, True) is not False for pid in installed_ids):
        return True

    if (not skills_ii_states or any(skills_ii_states)):
        if (plugins_dir / PLUGIN_NAME).is_dir():
            return True
        if _iter_plugin_cache_candidates(plugins_dir / "cache"):
            return True

    return False


def _has_claude_native_plugin(claude_home: Path) -> bool:
    """Return True only if a Claude skills-ii native plugin is enabled AND has verified PreToolUse hook wiring."""
    plugins_dir = claude_home / "plugins"
    enabled_map = _claude_enabled_plugins_map(claude_home)
    skills_ii_states = [v for k, v in enabled_map.items() if _is_skills_ii_plugin_id(k)]

    installed_ids = _extract_skills_ii_plugin_ids(_load_json_safe(plugins_dir / "installed_plugins.json"))
    install_paths = _claude_enabled_install_paths(plugins_dir, enabled_map)
    if installed_ids and any(enabled_map.get(pid, True) is not False for pid in installed_ids):
        if install_paths:
            return any(p.is_dir() and _plugin_dir_has_guard(p, provider="claude") for p in install_paths)

    if not skills_ii_states or any(skills_ii_states):
        if (plugins_dir / PLUGIN_NAME).is_dir() and _plugin_dir_has_guard(plugins_dir / PLUGIN_NAME, provider="claude"):
            return True
        for cand in _iter_plugin_cache_candidates(plugins_dir / "cache"):
            if _plugin_dir_has_guard(cand, provider="claude"):
                return True

    return False


def _has_codex_hooks_json(codex_home: Path) -> bool:
    return _has_pre_tool_use_guard(codex_home / "hooks.json", provider="codex")


def _has_codex_native_plugin_installed(codex_home: Path) -> bool:
    """Return True if a Codex skills-ii plugin installation exists (regardless of hook health)."""
    config = _load_toml_safe(codex_home / "config.toml")
    if isinstance(config, dict):
        plugins_cfg = config.get("plugins")
        if isinstance(plugins_cfg, dict):
            saw_match = config_enabled = config_disabled = False
            for key, value in plugins_cfg.items():
                if not _is_skills_ii_plugin_id(key):
                    continue
                saw_match = True
                if value is True or (isinstance(value, dict) and value.get("enabled") is True):
                    config_enabled = True
                elif value is False or (isinstance(value, dict) and value.get("enabled") is False):
                    config_disabled = True
            if saw_match and config_enabled:
                return True
            if saw_match and config_disabled:
                return False

    plugins_dir = codex_home / "plugins"
    if (plugins_dir / PLUGIN_NAME).is_dir():
        return True
    if _iter_plugin_cache_candidates(plugins_dir / "cache"):
        return True
    if plugins_dir.is_dir():
        try:
            for manifest in sorted(plugins_dir.glob("*.json")):
                if _extract_skills_ii_plugin_ids(_load_json_safe(manifest)):
                    return True
        except OSError:
            pass
    return False


def _has_codex_native_plugin(codex_home: Path) -> bool:
    """Return True only if a Codex skills-ii native plugin is enabled AND has verified PreToolUse hook wiring."""
    config = _load_toml_safe(codex_home / "config.toml")
    config_enabled = False
    config_disabled = False
    if isinstance(config, dict):
        plugins_cfg = config.get("plugins")
        if isinstance(plugins_cfg, dict):
            saw_match = False
            for key, value in plugins_cfg.items():
                if not _is_skills_ii_plugin_id(key):
                    continue
                saw_match = True
                if value is True or (isinstance(value, dict) and value.get("enabled") is True):
                    config_enabled = True
                elif value is False or (isinstance(value, dict) and value.get("enabled") is False):
                    config_disabled = True
            if saw_match and config_disabled and not config_enabled:
                return False

    if config_enabled:
        if _has_codex_hooks_json(codex_home):
            return True
        mp_dir = codex_home / ".tmp" / "marketplaces" / PLUGIN_NAME
        if mp_dir.is_dir():
            return _plugin_dir_has_guard(mp_dir, provider="codex")

    plugins_dir = codex_home / "plugins"
    if (plugins_dir / PLUGIN_NAME).is_dir() and _plugin_dir_has_guard(plugins_dir / PLUGIN_NAME, provider="codex"):
        return True

    for cand in _iter_plugin_cache_candidates(plugins_dir / "cache"):
        if _plugin_dir_has_guard(cand, provider="codex"):
            return True

    if plugins_dir.is_dir():
        try:
            for manifest in sorted(plugins_dir.glob("*.json")):
                if _extract_skills_ii_plugin_ids(_load_json_safe(manifest)) and _has_codex_hooks_json(codex_home):
                    return True
        except OSError:
            pass

    return False


def _run_manifest_sync_check(repo_root: Path) -> tuple[str, DoctorFinding | None]:
    sync_script = repo_root / "scripts" / "sync_manifests.py"
    if not sync_script.is_file() or not (repo_root / "plugin.json").is_file():
        return "skipped", None
    try:
        spec = importlib.util.spec_from_file_location("_skills_ii_sync_manifests", sync_script)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load {sync_script}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        rc, drifted, _diffs = module.sync_manifests(repo_root, check=True)
    except Exception as exc:  # noqa: BLE001
        return "error", DoctorFinding(
            severity="error",
            code="manifest_drift",
            message=f"Manifest sync check failed: {exc}",
            path=str(sync_script),
        )
    if rc != 0:
        return "drifted", DoctorFinding(
            severity="error",
            code="manifest_drift",
            message=(
                f"Manifest drift detected in {', '.join(drifted)}; "
                "run `python3 scripts/sync_manifests.py` to synchronize."
            ),
            path=str(repo_root / "plugin.json"),
        )
    return "ok", None


def _doctor_check_installed_targets(
    repo_root: Path,
    providers: list[str],
    dirs: dict[str, Path],
    canonical_names: list[str],
    findings: list[DoctorFinding],
) -> tuple[dict[str, dict[str, Path]], Path | None]:
    """Inspect installed entries for broken/mismatched symlinks, incomplete installs, and partial roots."""
    installed_by_root: dict[str, dict[str, Path]] = {}
    for provider in providers:
        targets = build_targets(repo_root, [provider], dirs)
        present_skills: dict[str, Path] = {}
        missing_skills: list[str] = []
        for spec in targets:
            exists = spec.dest.is_symlink() or spec.dest.exists()
            if not exists:
                if not spec.is_plugin:
                    missing_skills.append(spec.dest.name)
                continue
            ok, message = _check_target(spec)
            if not ok:
                if message.startswith("[broken]"):
                    code = "broken_symlink"
                elif message.startswith("[mismatch]"):
                    code = "mismatched_symlink"
                elif message.startswith("[incomplete]"):
                    code = "incomplete_install"
                else:
                    code = "invalid_install"
                findings.append(
                    DoctorFinding(
                        severity="error",
                        code=code,
                        provider=provider,
                        path=str(spec.dest),
                        message=message,
                    )
                )
            if spec.is_plugin:
                if spec.dest.is_dir():
                    for skill_name in canonical_names:
                        skill_path = spec.dest / "skills" / skill_name
                        if skill_path.exists():
                            present_skills[skill_name] = skill_path
            else:
                present_skills[spec.dest.name] = spec.dest
        installed_by_root[provider] = present_skills
        if provider != "antigravity" and present_skills and missing_skills:
            findings.append(
                DoctorFinding(
                    severity="warning",
                    code="partial_install",
                    provider=provider,
                    path=str(dirs[provider]),
                    message=(
                        f"{provider} has {len(present_skills)}/{len(canonical_names)} skills-ii skills "
                        f"installed (missing: {', '.join(missing_skills)})"
                    ),
                )
            )

    # Also check sibling Antigravity standalone skills dir (~/.gemini/config/skills) if distinct.
    agy_standalone_dir = dirs["antigravity"].parent / "skills" if "antigravity" in providers else None
    other_resolved_dirs = {
        dirs[p].resolve() for p in providers if p != "antigravity" and dirs[p].exists()
    }
    if (
        agy_standalone_dir is not None
        and agy_standalone_dir.is_dir()
        and agy_standalone_dir.resolve() not in other_resolved_dirs
    ):
        installed_by_root["antigravity_standalone"] = {
            name: agy_standalone_dir / name
            for name in canonical_names
            if (agy_standalone_dir / name).is_symlink() or (agy_standalone_dir / name).exists()
        }
    return installed_by_root, agy_standalone_dir


def _doctor_check_duplicates_and_legacy(
    providers: list[str],
    dirs: dict[str, Path],
    installed_by_root: dict[str, dict[str, Path]],
    agy_standalone_dir: Path | None,
    findings: list[DoctorFinding],
) -> None:
    """Detect cross-root duplicate skills and legacy removed skill directories."""
    overlap_pairs = (
        ("antigravity", "universal", "Antigravity discovers both plugin and ~/.agents/skills"),
        ("codex", "universal", "Codex discovers both $CODEX_HOME/skills and ~/.agents/skills"),
        ("claude", "universal", "Skills installed in both $CLAUDE_CONFIG_DIR/skills and ~/.agents/skills"),
        ("antigravity", "antigravity_standalone", "Antigravity discovers both plugin and standalone skills dir"),
    )
    for left, right, detail in overlap_pairs:
        dups = sorted(set(installed_by_root.get(left, {})) & set(installed_by_root.get(right, {})))
        if not dups:
            continue
        left_root = dirs[left] / PLUGIN_NAME if left == "antigravity" else dirs[left]
        right_root = agy_standalone_dir if right == "antigravity_standalone" else dirs[right]
        findings.append(
            DoctorFinding(
                severity="error",
                code="duplicate_skill_root",
                provider=f"{left}+{right}",
                path=f"{left_root} | {right_root}",
                message=f"Duplicate skills ({', '.join(dups)}) across {left} ({left_root}) and {right} ({right_root}): {detail}.",
            )
        )

    # Native plugin + ~/.agents/skills duplicate check for Claude and Codex.
    univ_skills = sorted(installed_by_root.get("universal", {}))
    if univ_skills:
        for prov, has_plugin in (
            ("claude", "claude" in providers and _has_claude_native_plugin_installed(dirs["claude"].parent)),
            ("codex", "codex" in providers and _has_codex_native_plugin_installed(dirs["codex"].parent)),
        ):
            if has_plugin and not installed_by_root.get(prov):
                findings.append(
                    DoctorFinding(
                        severity="error",
                        code="duplicate_skill_root",
                        provider=f"{prov}+universal",
                        path=f"{dirs[prov].parent}/plugins | {dirs['universal']}",
                        message=(
                            f"Duplicate skills ({', '.join(univ_skills)}) across native {prov} plugin "
                            f"and universal ({dirs['universal']}); remove one install root to avoid duplicate loading."
                        ),
                    )
                )

    legacy_scan_dirs: list[tuple[str, Path]] = []
    seen_scan_dirs: set[Path] = set()
    for provider in providers:
        candidates = (
            [dirs["antigravity"].parent / "skills", dirs["antigravity"] / PLUGIN_NAME / "skills"]
            if provider == "antigravity"
            else [dirs[provider]]
        )
        for cand in candidates:
            if not cand.is_dir():
                continue
            resolved_cand = cand.resolve()
            if resolved_cand in seen_scan_dirs:
                continue
            seen_scan_dirs.add(resolved_cand)
            legacy_scan_dirs.append((provider, cand))

    for provider, scan_dir in legacy_scan_dirs:
        for legacy_name in LEGACY_SKILLS:
            legacy_path = scan_dir / legacy_name
            if legacy_path.is_symlink() or legacy_path.exists():
                findings.append(
                    DoctorFinding(
                        severity="error",
                        code="legacy_skill_dir",
                        provider=provider,
                        path=str(legacy_path),
                        message=f"Legacy removed skill '{legacy_name}' found at {legacy_path}; remove it to prevent stale routing.",
                    )
                )


def _doctor_check_guard_hooks(
    repo_root: Path,
    providers: list[str],
    dirs: dict[str, Path],
    installed_by_root: dict[str, dict[str, Path]],
    source_env: Mapping[str, str],
    findings: list[DoctorFinding],
) -> None:
    """Check guard prerequisites and inactive chief_guard hooks across providers."""
    env_path = source_env["PATH"] if "PATH" in source_env else os.environ.get("PATH", "")
    if not shutil.which("python3", path=env_path):
        findings.append(
            DoctorFinding(
                severity="error",
                code="missing_python3",
                message="python3 was not found on PATH; chief_guard_hook.sh will fail closed for SKILLS_II_ROLE=chief.",
            )
        )

    repo_hook = repo_root / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
    if not repo_hook.is_file():
        findings.append(
            DoctorFinding(
                severity="error",
                code="missing_guard_hook",
                path=str(repo_hook),
                message=f"Missing chief_guard hook wrapper at {repo_hook}.",
            )
        )
    elif not (repo_hook.stat().st_mode & stat.S_IXUSR):
        findings.append(
            DoctorFinding(
                severity="error",
                code="non_executable_guard_hook",
                path=str(repo_hook),
                message=f"Hook wrapper is not executable (missing +x): {repo_hook}.",
            )
        )

    if "antigravity" in providers:
        agy_plugin = dirs["antigravity"] / PLUGIN_NAME
        if agy_plugin.is_dir():
            inst_hook = agy_plugin / "skills" / "chief-of-staff" / "scripts" / "chief_guard_hook.sh"
            same_as_repo = repo_hook.is_file() and inst_hook.exists() and inst_hook.resolve() == repo_hook.resolve()
            if not same_as_repo:
                if not inst_hook.is_file():
                    findings.append(
                        DoctorFinding(
                            severity="error",
                            code="missing_guard_hook",
                            provider="antigravity",
                            path=str(inst_hook),
                            message=f"Installed Antigravity plugin is missing chief_guard_hook.sh at {inst_hook}.",
                        )
                    )
                elif not (inst_hook.stat().st_mode & stat.S_IXUSR):
                    findings.append(
                        DoctorFinding(
                            severity="error",
                            code="non_executable_guard_hook",
                            provider="antigravity",
                            path=str(inst_hook),
                            message=f"Installed Antigravity chief_guard_hook.sh is not executable: {inst_hook}.",
                        )
                    )
            agy_hooks_json = agy_plugin / "hooks.json"
            if not _has_pre_tool_use_guard(agy_hooks_json, provider="antigravity"):
                findings.append(
                    DoctorFinding(
                        severity="error",
                        code="inactive_chief_guard_hook",
                        provider="antigravity",
                        path=str(agy_hooks_json),
                        message=f"Installed Antigravity hooks.json does not wire chief_guard_hook.sh for PreToolUse: {agy_hooks_json}.",
                    )
                )

    if "claude" in providers:
        claude_home = dirs["claude"].parent
        claude_skills_present = installed_by_root.get("claude", {})
        claude_native_plugin = _has_claude_native_plugin(claude_home)
        claude_native_installed = _has_claude_native_plugin_installed(claude_home)
        claude_settings_hook = _has_claude_settings_hook(claude_home)
        if claude_native_installed and claude_skills_present:
            findings.append(
                DoctorFinding(
                    severity="warning",
                    code="duplicate_plugin_and_skills",
                    provider="claude",
                    path=str(dirs["claude"]),
                    message=(
                        f"Claude has both a native {PLUGIN_NAME} plugin and bare skill entries "
                        f"({', '.join(sorted(claude_skills_present))}) in {dirs['claude']}; "
                        "remove the redundant bare skill symlinks (`python3 scripts/install.py --providers claude --uninstall`) "
                        "to avoid duplicate skill loading."
                    ),
                )
            )
        if ("chief-of-staff" in claude_skills_present or claude_native_installed) and not (claude_native_plugin or claude_settings_hook):
            claude_msg = (
                "Claude has a native skills-ii plugin install without verified active chief_guard hook wiring; "
                "ensure .claude-plugin/hooks.json and regular executable chief_guard_hook.sh / chief_guard.py are present."
                if claude_native_installed and "chief-of-staff" not in claude_skills_present
                else (
                    "Claude has a skill-only install without active chief_guard hook wiring; "
                    "install the native plugin, run Claude with `--plugin-dir .`, or wire chief_guard_hook.sh in settings.json "
                    "(see skills/chief-of-staff/references/wake-hooks.md)."
                )
            )
            findings.append(
                DoctorFinding(
                    severity="warning",
                    code="inactive_chief_guard_hook",
                    provider="claude",
                    path=str(dirs["claude"].parent / "plugins" if claude_native_installed and "chief-of-staff" not in claude_skills_present else dirs["claude"]),
                    message=claude_msg,
                )
            )

    if "codex" in providers:
        codex_home = dirs["codex"].parent
        codex_skills_present = installed_by_root.get("codex", {})
        codex_native_plugin = _has_codex_native_plugin(codex_home)
        codex_native_installed = _has_codex_native_plugin_installed(codex_home)
        codex_hooks_json = _has_codex_hooks_json(codex_home)
        if codex_native_installed and codex_skills_present:
            findings.append(
                DoctorFinding(
                    severity="warning",
                    code="duplicate_plugin_and_skills",
                    provider="codex",
                    path=str(dirs["codex"]),
                    message=(
                        f"Codex has both a native {PLUGIN_NAME} plugin and bare skill entries "
                        f"({', '.join(sorted(codex_skills_present))}) in {dirs['codex']}; "
                        "remove the redundant bare skill symlinks (`python3 scripts/install.py --providers codex --uninstall`) "
                        "to avoid duplicate skill loading."
                    ),
                )
            )
        if ("chief-of-staff" in codex_skills_present or codex_native_installed) and not (codex_native_plugin or codex_hooks_json):
            codex_msg = (
                "Codex has a native skills-ii plugin install without verified active chief_guard hook wiring; "
                "ensure .codex-plugin/hooks.json and regular executable chief_guard_hook.sh / chief_guard.py are present."
                if codex_native_installed and "chief-of-staff" not in codex_skills_present
                else (
                    "Codex has a skill-only install without active chief_guard hook wiring; "
                    "enable the Codex plugin or wire chief_guard_hook.sh in $CODEX_HOME/hooks.json "
                    "(see skills/chief-of-staff/references/wake-hooks.md)."
                )
            )
            findings.append(
                DoctorFinding(
                    severity="warning",
                    code="inactive_chief_guard_hook",
                    provider="codex",
                    path=str(dirs["codex"].parent / "plugins" if codex_native_installed and "chief-of-staff" not in codex_skills_present else dirs["codex"]),
                    message=codex_msg,
                )
            )


def run_doctor(
    repo_root: Path,
    providers: list[str],
    dirs: dict[str, Path],
    *,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run read-only diagnostics across skill roots, hooks, symlinks, legacy dirs, and manifests."""
    source_env = env if env is not None else os.environ
    findings: list[DoctorFinding] = []
    canonical_names = [s.name for s in discover_skills(repo_root)]

    installed_by_root, agy_standalone_dir = _doctor_check_installed_targets(
        repo_root, providers, dirs, canonical_names, findings
    )
    _doctor_check_duplicates_and_legacy(providers, dirs, installed_by_root, agy_standalone_dir, findings)
    _doctor_check_guard_hooks(repo_root, providers, dirs, installed_by_root, source_env, findings)

    # Manifest sync parity (gracefully skipped when sync_manifests.py is absent).
    manifest_sync_status, manifest_finding = _run_manifest_sync_check(repo_root)
    if manifest_finding is not None:
        findings.append(manifest_finding)

    error_count = sum(1 for item in findings if item.severity == "error")
    warning_count = sum(1 for item in findings if item.severity == "warning")
    report = {
        "healthy": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "manifest_sync": manifest_sync_status,
        "checked_providers": list(providers),
        "inventory": {
            p: (
                "plugin" if (p == "antigravity" and (dirs[p] / PLUGIN_NAME).is_dir())
                else (
                    f"native-plugin+skills ({len(installed_by_root.get(p, {}))}/{len(canonical_names)})"
                    if (
                        (p == "claude" and _has_claude_native_plugin_installed(dirs[p].parent) and installed_by_root.get(p))
                        or (p == "codex" and _has_codex_native_plugin_installed(dirs[p].parent) and installed_by_root.get(p))
                    )
                    else (
                        "native-plugin" if (
                            (p == "claude" and _has_claude_native_plugin_installed(dirs[p].parent))
                            or (p == "codex" and _has_codex_native_plugin_installed(dirs[p].parent))
                        )
                        else (
                            f"skills ({len(installed_by_root.get(p, {}))}/{len(canonical_names)})"
                            if installed_by_root.get(p)
                            else "none"
                        )
                    )
                )
            )
            for p in providers
        },
        "findings": [item.to_dict() for item in findings],
    }
    return (0 if error_count == 0 else 1), report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Install, link, check, doctor, or uninstall skills-ii across AI coding providers."
    )
    parser.add_argument(
        "--providers",
        action="append",
        help="Comma-separated or repeatable: all, antigravity, claude, codex, universal (default: all).",
    )
    parser.add_argument(
        "--mode",
        choices=("link", "copy"),
        default="link",
        help="Install via symlinks for live edits (link) or standalone copies (copy). Default: link.",
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Verify installed targets without modifying anything.")
    action.add_argument(
        "--doctor",
        action="store_true",
        help="Run read-only diagnostics for duplicate roots, inactive hooks, broken links, legacy dirs, and manifest drift.",
    )
    action.add_argument("--uninstall", action="store_true", help="Remove installed skills-ii entries.")
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output (supported with --doctor).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print planned filesystem changes without applying them.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow replacing or removing non-symlink directories or foreign symlinks.",
    )
    parser.add_argument(
        "--antigravity-plugins-dir",
        type=Path,
        help="Override Antigravity plugins dir (default: $AGY_GEMINI_ROOT/$GEMINI_ROOT/$GEMINI_HOME or ~/.gemini/config/plugins).",
    )
    parser.add_argument("--claude-skills-dir", type=Path, help="Override $CLAUDE_CONFIG_DIR/skills.")
    parser.add_argument("--codex-skills-dir", type=Path, help="Override $CODEX_HOME/skills.")
    parser.add_argument("--universal-skills-dir", type=Path, help="Override ~/.agents/skills.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.json and not args.doctor:
        print("Error: --json is only supported with --doctor.", file=sys.stderr)
        return 2

    repo_root = Path(__file__).resolve().parent.parent
    try:
        if args.doctor and args.providers is None:
            providers = list(ALL_DOCTOR_PROVIDERS)
        else:
            providers = parse_providers(args.providers)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not args.uninstall and not args.doctor and "universal" in providers:
        if "antigravity" in providers:
            print(
                "Warning: both 'antigravity' (~/.gemini/config/plugins/skills-ii) and "
                "'universal' (~/.agents/skills/*) are selected; Antigravity discovers both "
                "locations and will see duplicate skills.",
                file=sys.stderr,
            )
        if "codex" in providers:
            print(
                "Warning: both 'codex' ($CODEX_HOME/skills/*) and "
                "'universal' (~/.agents/skills/*) are selected; Codex discovers both "
                "locations and will see duplicate skills.",
                file=sys.stderr,
            )

    dirs = default_provider_dirs()
    overrides = {
        "antigravity": args.antigravity_plugins_dir,
        "claude": args.claude_skills_dir,
        "codex": args.codex_skills_dir,
        "universal": args.universal_skills_dir,
    }
    for key, override in overrides.items():
        if override is not None:
            dirs[key] = override.expanduser()

    if args.doctor:
        rc, report = run_doctor(repo_root, providers, dirs)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            for item in report["findings"]:
                tag = "error" if item["severity"] == "error" else "warn"
                prov = f" ({item['provider']})" if "provider" in item else ""
                print(f"[{tag}] {item['code']}{prov}: {item['message']}")
            status = "OK" if report["healthy"] else "FAILED"
            inv = ", ".join(f"{k}: {v}" for k, v in report.get("inventory", {}).items())
            if inv:
                print(f"[inventory] {inv}")
            print(
                f"[doctor] {status} "
                f"({report['error_count']} error(s), {report['warning_count']} warning(s); "
                f"manifests: {report['manifest_sync']})"
            )
        return rc

    targets = build_targets(repo_root, providers, dirs)

    if args.check:
        all_ok = True
        for spec in targets:
            ok, message = _check_target(spec)
            print(message)
            if not ok:
                all_ok = False
        return 0 if all_ok else 1

    try:
        _validate_targets(targets, repo_root, uninstall=args.uninstall, force=args.force, mode=args.mode)
        for spec in targets:
            if args.uninstall:
                _uninstall_target(spec, dry_run=args.dry_run)
            else:
                _install_target(spec, args.mode, dry_run=args.dry_run, repo_root=repo_root, validate_copy=False)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if not args.uninstall:
        skill_only = [p for p in ("claude", "codex") if p in providers]
        if skill_only:
            joined = " and ".join(skill_only)
            print(
                f"[note] {joined} skill installs wire skill directories only; chief_guard hooks "
                "require native plugin mode (e.g. `claude --plugin-dir .`) or manual hook wiring "
                "(see skills/chief-of-staff/references/wake-hooks.md)."
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
