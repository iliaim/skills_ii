#!/usr/bin/env python3
"""Synchronize shared plugin metadata from root plugin.json to provider manifests."""
from __future__ import annotations

import argparse
import copy
import difflib
import json
import sys
from pathlib import Path
from typing import Any

SHARED_CORE_FIELDS = (
    "name",
    "version",
    "description",
    "author",
    "homepage",
    "repository",
    "license",
)
SHARED_CLAUDE_FIELDS = (*SHARED_CORE_FIELDS, "keywords")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Missing manifest file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Manifest must be a JSON object: {path}")
    return data


def _serialize_json(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _sync_claude_plugin(root: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(target)
    for key in SHARED_CLAUDE_FIELDS:
        if key in root:
            updated[key] = copy.deepcopy(root[key])
    return updated


def _sync_claude_marketplace(root: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(target)
    updated["name"] = copy.deepcopy(root["name"])
    updated["description"] = copy.deepcopy(root["description"])
    if "author" in root:
        updated["owner"] = copy.deepcopy(root["author"])
    plugins = updated.get("plugins")
    if not isinstance(plugins, list) or not plugins or not isinstance(plugins[0], dict):
        raise ValueError(".claude-plugin/marketplace.json must contain a non-empty plugins[0] object")
    entry = plugins[0]
    for key in SHARED_CLAUDE_FIELDS:
        if key in root:
            entry[key] = copy.deepcopy(root[key])
    return updated


def _sync_codex_plugin(root: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(target)
    for key in SHARED_CORE_FIELDS:
        if key in root:
            updated[key] = copy.deepcopy(root[key])
    openai_ext = root.get("extensions", {}).get("com.openai", {})
    if isinstance(openai_ext, dict):
        if "hooks" in openai_ext:
            updated["hooks"] = copy.deepcopy(openai_ext["hooks"])
        if "interface" in openai_ext:
            updated["interface"] = copy.deepcopy(openai_ext["interface"])
    return updated


def _sync_universal_marketplace(root: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(target)
    updated["name"] = copy.deepcopy(root["name"])
    openai_interface = root.get("extensions", {}).get("com.openai", {}).get("interface", {})
    if isinstance(openai_interface, dict) and "displayName" in openai_interface:
        iface = updated.get("interface")
        if not isinstance(iface, dict):
            iface = {}
            updated["interface"] = iface
        iface["displayName"] = copy.deepcopy(openai_interface["displayName"])
    plugins = updated.get("plugins")
    if not isinstance(plugins, list) or not plugins or not isinstance(plugins[0], dict):
        raise ValueError(".agents/plugins/marketplace.json must contain a non-empty plugins[0] object")
    entry = plugins[0]
    for key in ("name", "version", "description"):
        if key in root:
            entry[key] = copy.deepcopy(root[key])
    return updated


TARGET_SYNCERS = (
    (".claude-plugin/plugin.json", _sync_claude_plugin),
    (".claude-plugin/marketplace.json", _sync_claude_marketplace),
    (".codex-plugin/plugin.json", _sync_codex_plugin),
    (".agents/plugins/marketplace.json", _sync_universal_marketplace),
)


def sync_manifests(repo_root: Path, *, check: bool = False) -> tuple[int, list[str], list[str]]:
    """Sync or check manifests against root plugin.json.

    Returns (exit_code, drifted_rel_paths, diff_lines).
    """
    root_path = repo_root / "plugin.json"
    root_data = _read_json(root_path)

    drifted: list[str] = []
    diffs: list[str] = []

    for rel_path, syncer in TARGET_SYNCERS:
        target_path = repo_root / rel_path
        before_text = target_path.read_text(encoding="utf-8")
        target_data = _read_json(target_path)
        synced_data = syncer(root_data, target_data)
        after_text = _serialize_json(synced_data)

        if before_text != after_text:
            drifted.append(rel_path)
            if check:
                diff = list(
                    difflib.unified_diff(
                        before_text.splitlines(keepends=True),
                        after_text.splitlines(keepends=True),
                        fromfile=f"a/{rel_path}",
                        tofile=f"b/{rel_path}",
                    )
                )
                diffs.extend(diff)
            else:
                target_path.write_text(after_text, encoding="utf-8")

    if check and drifted:
        return 1, drifted, diffs
    return 0, drifted, diffs


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Synchronize shared metadata from root plugin.json across provider manifests."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify all manifests match root plugin.json without modifying files (exit 1 on drift).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Repository root containing plugin.json (default: parent of scripts/).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = args.repo_root.expanduser().resolve() if args.repo_root else Path(__file__).resolve().parent.parent
    try:
        rc, drifted, diffs = sync_manifests(repo_root, check=args.check)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.check:
        if rc != 0:
            print(
                f"Manifest drift detected in {len(drifted)} file(s): {', '.join(drifted)}",
                file=sys.stderr,
            )
            sys.stderr.writelines(diffs)
            return 1
        print(f"All {len(TARGET_SYNCERS) + 1} manifests are in sync with plugin.json.")
        return 0

    if drifted:
        print(f"Synchronized {len(drifted)} manifest(s): {', '.join(drifted)}")
    else:
        print(f"All {len(TARGET_SYNCERS) + 1} manifests already in sync with plugin.json.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
