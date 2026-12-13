#!/usr/bin/env python3
"""Install, link, check, or uninstall skills-ii across Antigravity, Claude Code, Codex, and universal .agents."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

PLUGIN_NAME = "skills-ii"
DEFAULT_PROVIDERS = ("antigravity", "claude", "codex")
VALID_PROVIDERS = ("all", "antigravity", "claude", "codex", "universal")
ANTIGRAVITY_RUNTIME_ENTRIES = (
    "plugin.json",
    "hooks.json",
    ".codex-plugin/hooks.json",
    "LICENSE",
    "README.md",
    "skills",
)
COPY_IGNORE_NAMES = {".git", ".pytest_cache", "__pycache__", ".venv", ".DS_Store"}


@dataclass(frozen=True)
class TargetSpec:
    provider: str
    dest: Path
    source: Path
    is_plugin: bool = False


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
    for key in ("AGY_GEMINI_ROOT", "GEMINI_ROOT", "GEMINI_HOME"):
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
    if path.is_symlink() or path.is_file():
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
    raw_target = Path(os.readlink(dest))
    resolved_target = (raw_target if raw_target.is_absolute() else dest.parent / raw_target).resolve()
    return resolved_target.is_relative_to(repo_root.resolve())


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
    targets: list[TargetSpec], repo_root: Path, *, uninstall: bool, force: bool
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
            if not _is_managed_symlink(dest, repo_root) and not force:
                raise RuntimeError(
                    f"Refusing to {verb} foreign symlink {dest} -> {os.readlink(dest)} without --force"
                )
        elif dest.exists():
            if not force:
                raise RuntimeError(
                    f"Refusing to {verb} non-symlink path {dest} without --force"
                )


def _copy_plugin_runtime(source_repo: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for item_name in ANTIGRAVITY_RUNTIME_ENTRIES:
        src = source_repo / item_name
        dst = dest / item_name
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, ignore=_ignore_copy_entries)
        else:
            shutil.copy2(src, dst)


def _install_target(spec: TargetSpec, mode: str, *, dry_run: bool) -> None:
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
        _copy_plugin_runtime(source, dest)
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
        resolved = dest.resolve()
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Install, link, check, or uninstall skills-ii across AI coding providers."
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
    action.add_argument("--uninstall", action="store_true", help="Remove installed skills-ii entries.")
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
    repo_root = Path(__file__).resolve().parent.parent
    try:
        providers = parse_providers(args.providers)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if not args.uninstall and "universal" in providers:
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
        _validate_targets(targets, repo_root, uninstall=args.uninstall, force=args.force)
        for spec in targets:
            if args.uninstall:
                _uninstall_target(spec, dry_run=args.dry_run)
            else:
                _install_target(spec, args.mode, dry_run=args.dry_run)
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
