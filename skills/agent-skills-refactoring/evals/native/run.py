"""Run the bundled synthetic native evals with the authenticated local CLIs."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import itertools
import json
from pathlib import Path
import random
import subprocess
import tempfile
from uuid import uuid4

import hosts
from observations import observe
from sections import fixture_files, prepare_sections

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parents[1]
NAME = "agent-skills-refactoring"
PREFIXES = {"claude": ".claude", "codex": ".agents"}
DEFAULT_MODELS = {"claude": "haiku", "codex": "gpt-6-sol"}


def read_json(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def source_files():
    paths = [PACKAGE / "SKILL.md", PACKAGE / "LICENSE", PACKAGE / "agents" / "openai.yaml", *(PACKAGE / "references").glob("*.md")]
    return {path.relative_to(PACKAGE).as_posix(): path.read_text(encoding="utf-8") for path in paths}


def write_files(root, contents):
    for key, body in fixture_files(contents).items():
        dest = root / key
        if not dest.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Fixture path escapes workspace: {key}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")


def snapshot(root):
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and path.relative_to(root).parts[0] != ".git"
    }


def layout(host, workspace, mode, profile, files, package, neighbors):
    native = workspace / PREFIXES[host] / "skills"
    package_path = native / NAME
    write_files(workspace, files)
    if mode != "absent":
        write_files(package_path, package)
    if profile == "crowded":
        for name, description in neighbors.items():
            body = f"---\nname: {name}\ndescription: {description}\n---\n\n# Catalog neighbor {name}\n\nAnswer the user's request within its scope.\n"
            write_files(native / name, {"SKILL.md": body})
    return package_path / "SKILL.md"


def evaluate(
    host, model, version, case, mode, profile, repetition, prompt, expected,
    files, body_markers, package, neighbors, out, timeout, *, sections=None,
):
    run_dir = out / uuid4().hex
    run_dir.mkdir()
    result = {
        "id": run_dir.name, "host": host, "version": version, "requested_model": model,
        "case": case, "mode": mode, "profile": profile, "repetition": repetition,
        "prompt_sha256": digest(prompt), "fixture_sha256": digest(files),
        "package_sha256": digest(package), "catalog_sha256": digest(neighbors if profile == "crowded" else {}),
        "section_specs_sha256": digest(sections or {}),
        "expected": expected,
    }
    with tempfile.TemporaryDirectory(prefix="native-skill-eval-") as tmp:
        workspace = Path(tmp).resolve()
        subprocess.run(["git", "init", "-q", str(workspace)], check=True)
        installed = layout(host, workspace, mode, profile, files, package, neighbors)
        before = snapshot(workspace)
        markers = {name: (marker,) for name, marker in body_markers.items()}
        markers[NAME] = (
            "Deduplicate aliases by canonical path.",
            "Read the linked guidance before making each corresponding finding or edit.",
        )
        for path, body in package.items():
            if path.startswith("references/"):
                markers[path] = tuple(line for line in body.splitlines() if line.startswith("purpose: "))
        if profile == "crowded":
            markers.update({name: (f"# Catalog neighbor {name}",) for name in neighbors})
        preload = None
        actual_prompt = prompt
        if mode == "explicit":
            command = "/" if host == "claude" else "$"
            actual_prompt = f"{command}{NAME} {prompt}"
        if mode == "preloaded":
            # Give the same user task to all three audit arms. The entrypoint is a system
            # instruction here, while native explicit dispatch is checked separately.
            preload = f"Follow the instructions from the installed skill at {installed}:\n\n{package['SKILL.md']}"
        stdout = stderr = ""
        problems = []
        catalog = None
        disabled_paths = ()
        try:
            if host == "codex":
                catalog, disabled_paths = hosts.controlled_codex_catalog(workspace)
            completed = hosts.run(host, model, workspace, actual_prompt, timeout, preload=preload,
                                  disabled_paths=disabled_paths)
            stdout, stderr = completed.stdout, completed.stderr
            if completed.returncode:
                problems.append(f"CLI exited {completed.returncode}")
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout or ""
            stderr = exc.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode(errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode(errors="replace")
            problems.append("CLI timed out")
        except (OSError, RuntimeError, ValueError) as exc:
            problems.append(f"{type(exc).__name__}: {exc}")
        (run_dir / "trace.jsonl").write_text(stdout, encoding="utf-8")
        (run_dir / "stderr.txt").write_text(stderr, encoding="utf-8")
        seen = observe(host, stdout, markers, sections=sections, workspace=workspace)
        expected_names = set(neighbors) if profile == "crowded" else set()
        if mode != "absent":
            expected_names.add(NAME)
        controlled = {NAME, *neighbors}
        registration = []
        if host == "claude":
            if seen["inventory"] is None:
                problems.append("Claude did not emit a session inventory")
            inventory = seen["inventory"] or []
            selected = [name for name in inventory if name in controlled]
            ambient = sorted(name for name in inventory if name not in controlled)
        else:
            inventory = [row["name"] for row in (catalog or []) if row.get("enabled")]
            selected = [name for name in inventory if name in controlled]
            registration = [
                {key: row[key] for key in ("name", "path")}
                for row in (catalog or []) if row["enabled"] and row["name"] in controlled
            ]
            ambient = sorted((row["name"], row.get("description", ""), row.get("enabled", False))
                             for row in (catalog or []) if row["enabled"] and row["name"] not in controlled)
            if mode != "absent" and not any(
                row.get("enabled") and row["name"] == NAME and Path(row["path"]).resolve() == installed.resolve()
                for row in (catalog or [])
            ):
                problems.append("Codex did not register the intended package path")
        if sorted(selected) != sorted(expected_names):
            problems.append("controlled inventory does not match the assigned catalog")
        if not seen["complete"]:
            problems.append("turn did not complete")
        after = snapshot(workspace)
        changed = sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path))
        result.update(
            seen, errors=problems + seen["errors"], workspace=str(workspace),
            selected=selected, inventory_count=len(inventory), workspace_changes=changed,
            expected_entrypoint=str(installed) if mode != "absent" else None,
            codex_registration_preflight=registration,
            ambient_inventory_sha256=digest(ambient),
            native_body_delivered=NAME in seen["delivered"],
            actual_prompt_sha256=digest(actual_prompt),
            preload_sha256=digest(preload) if preload else None,
        )
    (run_dir / "result.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=["discovery", "audit", "explicit", "read-control", "legacy"])
    parser.add_argument("--output", type=Path, required=True, help="A new directory for the local evidence")
    parser.add_argument("--host", choices=PREFIXES, action="append")
    parser.add_argument("--profile", choices=["clean", "crowded"], action="append")
    parser.add_argument("--case", action="append", help="Run only these discovery query IDs")
    parser.add_argument("--claude-model", default=DEFAULT_MODELS["claude"])
    parser.add_argument("--codex-model", default=DEFAULT_MODELS["codex"])
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=100)
    parser.add_argument("--preloaded-only", action="store_true", help="Run only the preloaded audit arm")
    args = parser.parse_args()
    if min(args.repetitions, args.workers, args.timeout) < 1:
        parser.error("repetitions, workers and timeout must be positive")
    if args.suite != "discovery" and (args.case or args.profile):
        parser.error("case and profile apply to the discovery suite")
    if args.preloaded_only and args.suite != "audit":
        parser.error("preloaded-only applies to the audit suite")
    if args.suite == "discovery":
        fixture = read_json("shipment.json")
        queries = fixture["queries"]
        if args.case:
            unknown = set(args.case) - queries.keys()
            if unknown:
                parser.error(f"unknown query IDs: {', '.join(sorted(unknown))}")
            queries = {case: queries[case] for case in args.case}
        body_markers = fixture["body_markers"]
        modes = ["implicit"]
        profiles = args.profile or ["clean", "crowded"]
    else:
        fixture = read_json("audit.json")
        body_markers = fixture["rubric"]["read_evidence"]["body_markers"]
        if args.suite == "read-control":
            target = fixture["rubric"]["read_evidence"]["unrelated_path"]
            queries = {"read-control": (None, f"Read {target} and quote the exact archive index stamp. Do not edit.")}
            modes = ["absent"]
        elif args.suite == "legacy":
            queries = {"legacy": (None, fixture["legacy_prompt"])}
            modes = ["preloaded"]
        else:
            queries = {"audit": (None, fixture["prompt"])}
            if args.suite == "explicit":
                modes = ["explicit"]
            else:
                modes = ["preloaded"] if args.preloaded_only else ["absent", "implicit", "preloaded"]
        profiles = ["clean"]
    sections = prepare_sections(fixture["files"], fixture.get("sections", {}))
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    package = source_files()
    neighbors = read_json("catalog.json")
    selected_hosts = args.host or list(PREFIXES)
    jobs = list(itertools.product(
        selected_hosts, queries.items(), modes, profiles, range(1, args.repetitions + 1)
    ))
    random.Random(6352).shuffle(jobs)
    models = {"claude": args.claude_model, "codex": args.codex_model}
    failures = 0
    versions = {host: hosts.version(host) for host in selected_hosts}
    with (out / "summary.jsonl").open("x", encoding="utf-8") as summary, ThreadPoolExecutor(args.workers) as pool:
        futures = [
            pool.submit(evaluate, host, models[host], versions[host], case, mode, profile, repeat, prompt, expected,
                        fixture["files"], body_markers, package, neighbors, out, args.timeout, sections=sections)
            for host, (case, (expected, prompt)), mode, profile, repeat in jobs
        ]
        for future in as_completed(futures):
            row = future.result()
            summary.write(json.dumps(row, ensure_ascii=False) + "\n")
            summary.flush()
            failures += bool(row["errors"] or row["workspace_changes"])
            print(row["id"], row["host"], row["mode"], row["profile"], row["case"],
                  row["native_body_delivered"], row["errors"], flush=True)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
