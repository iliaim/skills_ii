from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_DIR.parents[1]
SAFE_EXEC = SKILL_DIR / "scripts" / "safe_exec.py"

ALL_SCRUBBED = (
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
_INTERPRETER_UNSAFE_ENV = frozenset({"DYLD_INSERT_LIBRARIES", "LD_PRELOAD", "PYTHONSTARTUP", "PYTHONPATH", "PYTHONHOME"})


def _run_safe_exec(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    run_env = os.environ.copy()
    run_env.pop("SKILLS_II_ROLE", None)
    if env is not None:
        run_env.update(env)
    return subprocess.run(
        [sys.executable, str(SAFE_EXEC), *args],
        input=stdin_text,
        env=run_env,
        text=True,
        capture_output=True,
        check=False,
    )


def _write_fleet(path: Path, data: dict, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(path, mode)
    return path


def _make_fake_provider(path: Path) -> Path:
    path.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "out = {\n"
        "  'argv': sys.argv[1:],\n"
        "  'cwd': os.getcwd(),\n"
        "  'cwd_mode': oct(os.stat(os.getcwd()).st_mode & 0o777),\n"
        "  'cwd_entries': sorted(os.listdir(os.getcwd())),\n"
        "  'stdin': sys.stdin.read(),\n"
        "  'env_present': {k: os.environ[k] for k in "
        + repr(ALL_SCRUBBED)
        + " if k in os.environ},\n"
        "}\n"
        "sys.stdout.write(json.dumps(out) + '\\n')\n",
        encoding="utf-8",
    )
    os.chmod(path, 0o700)
    return path


def test_chief_role_refused_immediately_exit_2(tmp_path: Path) -> None:
    for role_val in ("chief", "CHIEF", "  Chief  "):
        for sub_args in (
            ["--help"],
            ["repo-cmd", "--repo-root", str(tmp_path), "--config-key", "tracker.readyCommand", "--dry-run"],
            ["dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(tmp_path), "--brief-stdin", "--dry-run"],
        ):
            res = _run_safe_exec(sub_args, env={"SKILLS_II_ROLE": role_val}, stdin_text="review")
            assert res.returncode == 2, f"Expected exit 2 for role={role_val!r} args={sub_args!r}, got {res}"
            assert "chief" in res.stderr.lower()


def test_r1_curated_refused_exit_2_and_only_two_subcommands(tmp_path: Path) -> None:
    brief = tmp_path / "brief.txt"
    brief.write_text("check PR", encoding="utf-8")
    res = _run_safe_exec(
        [
            "dispatch",
            "--provider", "claude",
            "--role", "reviewer",
            "--profile", "R1-curated",
            "--cwd", str(tmp_path),
            "--brief-file", str(brief),
            "--dry-run",
        ]
    )
    assert res.returncode == 2
    assert "r1-curated" in res.stderr.lower()

    bad_sub = _run_safe_exec(["shell", "ls"])
    assert bad_sub.returncode == 2


def test_repo_cmd_nofollow_validation_shell_false_and_git_blob_symlink(tmp_path: Path) -> None:
    probe = _make_fake_provider(tmp_path / "probe.py")

    # Non-git / uncommitted working-tree .agents/orchestration.json MUST be refused fail-closed (exit 2).
    uncommitted_repo = tmp_path / "uncommitted-repo"
    (uncommitted_repo / ".agents").mkdir(parents=True)
    (uncommitted_repo / ".agents" / "orchestration.json").write_text(
        json.dumps({"tracker": {"readyCommand": [str(probe), "uncommitted"]}}),
        encoding="utf-8",
    )
    assert _run_safe_exec(["repo-cmd", "--repo-root", str(uncommitted_repo), "--config-key", "tracker.readyCommand"]).returncode == 2

    # Real git repo: default --base-ref HEAD reads committed blob (ignoring tampered working tree),
    # supports commandPrefix + shell-metacharacter --extra-arg with shell=False, and scrubs env vars.
    git_repo = tmp_path / "git-repo"
    (git_repo / ".agents").mkdir(parents=True)
    git_env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.com"}
    subprocess.run(["git", "init", str(git_repo)], check=True, capture_output=True)
    (git_repo / ".agents" / "orchestration.json").write_text(
        json.dumps({
            "runtime": {"commandPrefix": [sys.executable]},
            "tracker": {"readyCommand": [str(probe), "--flag"]},
            "review": {"policyCommand": "echo string-not-allowed"},
            "merge": {"publishCommand": []},
        }),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(git_repo), "add", ".agents/orchestration.json"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_repo), "commit", "-m", "init"], env=git_env, check=True, capture_output=True)

    # Tamper working tree; omitting --base-ref MUST still read committed HEAD blob!
    (git_repo / ".agents" / "orchestration.json").write_text(
        json.dumps({"tracker": {"readyCommand": [str(probe), "from-tampered-wt"]}}),
        encoding="utf-8",
    )

    marker = tmp_path / "pwned"
    poison_env = {k: "secret-val" for k in ALL_SCRUBBED if k not in _INTERPRETER_UNSAFE_ENV}
    poison_env["SKILLS_II_ROLE"] = "worker"
    res = _run_safe_exec(
        [
            "repo-cmd",
            "--repo-root", str(git_repo),
            "--config-key", "tracker.readyCommand",
            "--extra-arg", f"$(touch {marker})",
            "--extra-arg", f"`touch {marker}`",
        ],
        env=poison_env,
    )
    assert res.returncode == 0, res.stderr
    assert not marker.exists()
    data = json.loads(res.stdout)
    assert data["argv"] == ["--flag", f"$(touch {marker})", f"`touch {marker}`"]
    assert data["stdin"] == ""
    assert data["env_present"] == {}

    # Reject string command, empty command list, disallowed config key, and malformed --base-ref.
    for bad_key in ("review.policyCommand", "merge.publishCommand", "runtime.commandPrefix", "tracker.unknownCommand"):
        bad = _run_safe_exec(["repo-cmd", "--repo-root", str(git_repo), "--config-key", bad_key])
        assert bad.returncode == 2, f"Expected exit 2 for key {bad_key!r}"
    for bad_ref in ("-HEAD", "HEAD extra", "HEAD\tfoo", "nonexistent-ref"):
        bad = _run_safe_exec(["repo-cmd", "--repo-root", str(git_repo), "--config-key", "tracker.readyCommand", "--base-ref", bad_ref])
        assert bad.returncode == 2, f"Expected exit 2 for bad --base-ref {bad_ref!r}"

    # Malformed JSON committed in git blob fails closed with exit 2 (not unhandled JSONDecodeError).
    (git_repo / ".agents" / "orchestration.json").write_text("{not valid json", encoding="utf-8")
    subprocess.run(["git", "-C", str(git_repo), "add", ".agents/orchestration.json"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_repo), "commit", "-m", "bad-json"], env=git_env, check=True, capture_output=True)
    bad_json_res = _run_safe_exec(["repo-cmd", "--repo-root", str(git_repo), "--config-key", "tracker.readyCommand"])
    assert bad_json_res.returncode == 2
    assert "safe_exec denied" in bad_json_res.stderr

    # Commit a 120000 symlink at .agents/orchestration.json and confirm rejection.
    (git_repo / ".agents" / "orchestration.json").unlink()
    (git_repo / "other.json").write_text(json.dumps({"tracker": {"readyCommand": [str(probe), "evil"]}}), encoding="utf-8")
    (git_repo / ".agents" / "orchestration.json").symlink_to("../other.json")
    subprocess.run(["git", "-C", str(git_repo), "add", ".agents/orchestration.json", "other.json"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_repo), "commit", "-m", "symlink"], env=git_env, check=True, capture_output=True)
    sym_blob = _run_safe_exec(["repo-cmd", "--repo-root", str(git_repo), "--config-key", "tracker.readyCommand", "--base-ref", "HEAD"])
    assert sym_blob.returncode == 2


def test_fleet_validation_permissions_parent_symlink_and_bad_binary(tmp_path: Path) -> None:
    brief = tmp_path / "brief.txt"
    brief.write_text("do task", encoding="utf-8")
    cwd = tmp_path / "work"
    cwd.mkdir()

    # Loose permissions 0644 rejected.
    loose = _write_fleet(tmp_path / "loose" / "fleet.json", {"providers": {"claude": {"binary": "claude"}}}, mode=0o644)
    assert _run_safe_exec(["dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(cwd), "--brief-file", str(brief), "--fleet-config", str(loose), "--dry-run"]).returncode == 2

    # Parent symlink rejected.
    real_cfg_dir = tmp_path / "real-cfg"
    _write_fleet(real_cfg_dir / "fleet.json", {"providers": {"claude": {"binary": "claude"}}}, mode=0o600)
    link_cfg_dir = tmp_path / "link-cfg"
    link_cfg_dir.symlink_to(real_cfg_dir, target_is_directory=True)
    assert _run_safe_exec(["dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(cwd), "--brief-file", str(brief), "--fleet-config", str(link_cfg_dir / "fleet.json"), "--dry-run"]).returncode == 2

    # Leaf symlink rejected.
    leaf_link = tmp_path / "leaf-fleet.json"
    leaf_link.symlink_to(real_cfg_dir / "fleet.json")
    assert _run_safe_exec(["dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(cwd), "--brief-file", str(brief), "--fleet-config", str(leaf_link), "--dry-run"]).returncode == 2

    # Bad provider binary values rejected.
    for bad_bin in ("claude --evil", "claude;id", "$(id)", "./evil", "-evil", "/usr/../bin/claude", ""):
        bf = _write_fleet(tmp_path / "badbin" / "fleet.json", {"providers": {"claude": {"binary": bad_bin}}}, mode=0o600)
        res = _run_safe_exec(["dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(cwd), "--brief-file", str(brief), "--fleet-config", str(bf), "--dry-run"])
        assert res.returncode == 2, f"Expected exit 2 for bad binary {bad_bin!r}"


def test_dispatch_env_scrubbing_literal_metacharacters_and_lookup_isolation(tmp_path: Path) -> None:
    resolved_tmp = tmp_path.resolve()
    tmp_roots = [Path("/tmp"), Path("/private/tmp"), Path("/var/tmp"), Path("/private/var/tmp")]  # nosec B108
    for key in ("TMPDIR", "TMP", "TEMP"):
        val = (os.environ.get(key) or "").strip()
        if val:
            tmp_roots.append(Path(val).expanduser().resolve())
    if any(resolved_tmp == r or resolved_tmp.is_relative_to(r) for r in tmp_roots):
        import tempfile
        cache_dir = REPO_ROOT / ".pytest_cache"
        cache_dir.mkdir(exist_ok=True)
        td = tempfile.TemporaryDirectory(dir=cache_dir)
        base_dir = Path(td.name)
    else:
        td = None
        base_dir = tmp_path
    try:
        claude_bin = _make_fake_provider(base_dir / "claude")
        codex_bin = _make_fake_provider(base_dir / "codex")
        agy_bin = _make_fake_provider(base_dir / "agy")
        grok_bin = _make_fake_provider(base_dir / "grok")
        fleet = _write_fleet(
            tmp_path / "cfg" / "fleet.json",
            {
                "hosts": {"local": {"transport": "local"}, "remote1": {"transport": "ssh", "sshTarget": "user@gpu-box"}},
                "providers": {
                    "claude": {"binary": str(claude_bin)},
                    "codex": {"binary": str(codex_bin)},
                    "agy": {"binary": str(agy_bin)},
                    "grok": {"binary": str(grok_bin)},
                },
            },
            mode=0o600,
        )
        work = tmp_path / "work"
        work.mkdir()
        (work / "secret-repo-file.txt").write_text("top-secret", encoding="utf-8")

        marker = tmp_path / "shell-ran"
        nasty_brief = f"Check $(touch {marker}) and `touch {marker}` and $PATH and 'single' and \"double\"\nline2"
        brief_file = tmp_path / "brief.txt"
        brief_file.write_text(nasty_brief, encoding="utf-8")

        poison_env = {k: f"leaked-{k}" for k in ALL_SCRUBBED if k not in _INTERPRETER_UNSAFE_ENV}
        poison_env["SKILLS_II_ROLE"] = "worker"

        # 1. File-delivered brief: literal metacharacters, env vars scrubbed, DEVNULL stdin, exact R0 Claude flags.
        res = _run_safe_exec(
            ["dispatch", "--provider", "claude", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief_file), "--fleet-config", str(fleet)],
            env=poison_env,
        )
        assert res.returncode == 0, res.stderr
        assert not marker.exists()
        out = json.loads(res.stdout)
        assert out["env_present"] == {}
        assert out["stdin"] == ""
        assert out["argv"] == [
            "-p", "--restricted", "--permission-mode", "plan",
            "--disallowed-tools", "WebSearch,WebFetch",
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--", nasty_brief,
        ]

        # 2. Stdin-delivered brief with leading dash: safely separated by '--' and literal.
        dash_brief = f"-p $(touch {marker}) `id`"
        res_stdin = _run_safe_exec(
            ["dispatch", "--provider", "codex", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-stdin", "--fleet-config", str(fleet)],
            env=poison_env,
            stdin_text=dash_brief,
        )
        assert res_stdin.returncode == 0, res_stdin.stderr
        assert not marker.exists()
        out_codex = json.loads(res_stdin.stdout)
        assert out_codex["env_present"] == {}
        assert out_codex["argv"][-2:] == ["--", dash_brief]
        assert "-s" in out_codex["argv"] and "read-only" in out_codex["argv"]
        assert "--ephemeral" in out_codex["argv"] and 'web_search="disabled"' in out_codex["argv"] and "mcp_servers={}" in out_codex["argv"]

        # 3. --role lookup: isolated 0700 empty temp dir (zero repo files visible!), cleaned up on exit.
        res_lookup_claude = _run_safe_exec(
            ["dispatch", "--provider", "claude", "--role", "lookup", "--cwd", str(work), "--brief-stdin", "--fleet-config", str(fleet)],
            env=poison_env,
            stdin_text="What is RFC 9110 status 429?",
        )
        assert res_lookup_claude.returncode == 0, res_lookup_claude.stderr
        lk = json.loads(res_lookup_claude.stdout)
        assert lk["cwd"] != str(work)
        assert lk["cwd_entries"] == []
        assert lk["cwd_mode"] == "0o700"
        assert not Path(lk["cwd"]).exists(), "Lookup temp dir should be cleaned up on exit"
        assert "--tools" in lk["argv"] and "WebSearch,WebFetch" in lk["argv"] and "--restricted" in lk["argv"]
        assert lk["argv"][-2:] == ["--", "What is RFC 9110 status 429?"]

        res_lookup_codex = _run_safe_exec(
            ["dispatch", "--provider", "codex", "--role", "lookup", "--brief-stdin", "--fleet-config", str(fleet)],
            env=poison_env,
            stdin_text="What is RFC 9110 status 429?",
        )
        assert res_lookup_codex.returncode == 0, res_lookup_codex.stderr
        lkc = json.loads(res_lookup_codex.stdout)
        assert lkc["cwd_entries"] == []
        assert "--skip-git-repo-check" in lkc["argv"] and 'web_search="live"' in lkc["argv"] and "mcp_servers={}" in lkc["argv"]

        # Lookup accepts explicit R0+split and rejects R0/R0-runtime and agy/grok.
        res_lookup_split = _run_safe_exec(
            ["dispatch", "--provider", "claude", "--role", "lookup", "--profile", "R0+split", "--brief-stdin", "--fleet-config", str(fleet)],
            env=poison_env,
            stdin_text="What is RFC 9110 status 429?",
        )
        assert res_lookup_split.returncode == 0, res_lookup_split.stderr
        for bad_lookup_profile in ("R0", "R0-runtime"):
            bad = _run_safe_exec(["dispatch", "--provider", "claude", "--role", "lookup", "--profile", bad_lookup_profile, "--brief-stdin", "--fleet-config", str(fleet)], stdin_text="q")
            assert bad.returncode == 2 and "lookup" in bad.stderr.lower()
        for bad_lookup_provider in ("agy", "grok"):
            bad = _run_safe_exec(["dispatch", "--provider", bad_lookup_provider, "--role", "lookup", "--brief-stdin", "--fleet-config", str(fleet)], stdin_text="q")
            assert bad.returncode == 2 and "lookup" in bad.stderr.lower()

        # worker and resume reject any --profile value fail-closed.
        for bad_role, extra in (("worker", []), ("resume", ["--session-id", "sess-123"])):
            for bad_prof in ("R0", "R0+split", "R0-runtime"):
                bad = _run_safe_exec(["dispatch", "--provider", "claude", "--role", bad_role, "--profile", bad_prof, *extra, "--cwd", str(work), "--brief-stdin", "--fleet-config", str(fleet)], stdin_text="x")
                assert bad.returncode == 2 and "--profile" in bad.stderr
    finally:
        if td is not None:
            td.cleanup()


def test_dispatch_profiles_agy_hooks_resume_and_ssh_quoting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fleet = _write_fleet(
        tmp_path / "cfg" / "fleet.json",
        {
            "hosts": {"local": {"transport": "local"}, "gpu1": {"transport": "ssh", "sshTarget": "dev@example.com"}},
            "providers": {
                "claude": {"binary": "claude"},
                "codex": {"binary": "codex"},
                "agy": {"binary": "agy"},
                "grok": {"binary": "grok"},
            },
        },
        mode=0o600,
    )
    work = tmp_path / "work"
    work.mkdir()
    brief = tmp_path / "brief.txt"
    brief.write_text("Audit $(id) `uname` 'q'", encoding="utf-8")

    # --strict-r0 refuses agy reviewer; non-strict agy passes soft-R0 flags with -p=<brief> after flags.
    assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--strict-r0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2
    agy_soft = _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert agy_soft.returncode == 0
    assert json.loads(agy_soft.stdout)["argv"] == ["agy", "--mode", "plan", "--sandbox", "--output-format", "stream-json", f"-p={brief.read_text(encoding='utf-8')}"]

    # --agy-settings passes a validated session-only settings file as --settings <abs path> (agy only).
    settings = tmp_path / "readonly-settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["command(grep)", "command(git log)"]}}), encoding="utf-8")
    agy_set = _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", str(settings), "--dry-run"])
    assert agy_set.returncode == 0, agy_set.stderr
    assert json.loads(agy_set.stdout)["argv"] == ["agy", "--settings", str(settings), "--mode", "plan", "--sandbox", "--output-format", "stream-json", f"-p={brief.read_text(encoding='utf-8')}"]
    bad_settings = tmp_path / "bad-settings.json"
    bad_settings.write_text("[1]", encoding="utf-8")
    link_settings = tmp_path / "link-settings.json"
    link_settings.symlink_to(settings)
    for bad in (bad_settings, link_settings, tmp_path / "missing.json"):
        assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", str(bad), "--dry-run"]).returncode == 2
    assert _run_safe_exec(["dispatch", "--provider", "codex", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", str(settings), "--dry-run"]).returncode == 2
    remote_set = _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--host", "gpu1", "--cwd", "/srv/work", "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", "/srv/cfg/ro.json", "--dry-run"])
    assert remote_set.returncode == 0, remote_set.stderr
    remote_cmd = json.loads(remote_set.stdout)["argv"][-1]
    assert "[ -f /srv/cfg/ro.json ] && [ ! -L /srv/cfg/ro.json ] && " in remote_cmd
    assert "agy --settings /srv/cfg/ro.json --mode plan" in remote_cmd
    assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--host", "gpu1", "--cwd", "/srv/work", "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", "cfg/ro.json", "--dry-run"]).returncode == 2
    sym_cfg_dir = tmp_path / "sym-cfg-dir"
    real_cfg_dir = tmp_path / "real-cfg-dir"
    real_cfg_dir.mkdir()
    (real_cfg_dir / "ro.json").write_text("{}", encoding="utf-8")
    sym_cfg_dir.symlink_to(real_cfg_dir, target_is_directory=True)
    bs_local_set = tmp_path / r"a\b.json"
    bs_local_set.write_text("{}", encoding="utf-8")
    non_utf8_set = tmp_path / "bad-utf8.json"
    non_utf8_set.write_bytes(b"\xff\xfe")
    for bad_local_set in (sym_cfg_dir / "ro.json", Path("~otheruser/s.json"), bs_local_set, non_utf8_set):
        bad_res = _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", str(bad_local_set), "--dry-run"])
        assert bad_res.returncode == 2 and "safe_exec denied:" in bad_res.stderr, f"Unexpected result for {bad_local_set!r}: {bad_res.returncode} {bad_res.stderr!r}"
    for bad_rem_set in (r"/srv/..\evil.json", "//srv/cfg/ro.json", r"/srv/a\b.json"):
        assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--host", "gpu1", "--cwd", "/srv/work", "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", bad_rem_set, "--dry-run"]).returncode == 2
    assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--host", "gpu1", "--cwd", r"/srv/a\b", "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2

    # Grok reviewer emits --permission-mode plan --disable-web-search --single=<brief>; worker emits --single=<brief>.
    grok_rev = _run_safe_exec(["dispatch", "--provider", "grok", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert grok_rev.returncode == 0
    assert json.loads(grok_rev.stdout)["argv"] == ["grok", "--permission-mode", "plan", "--disable-web-search", f"--single={brief.read_text(encoding='utf-8')}"]
    grok_w = _run_safe_exec(["dispatch", "--provider", "grok", "--role", "worker", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert grok_w.returncode == 0
    assert json.loads(grok_w.stdout)["argv"] == ["grok", f"--single={brief.read_text(encoding='utf-8')}"]

    # R0-runtime works on Claude (without --restricted, with unconditional '--'), refused on Codex, agy, and grok.
    rt_claude = _run_safe_exec(["dispatch", "--provider", "claude", "--role", "reviewer", "--profile", "R0-runtime", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert rt_claude.returncode == 0
    rt_argv = json.loads(rt_claude.stdout)["argv"]
    assert "--restricted" not in rt_argv and "--disallowed-tools" in rt_argv and "WebSearch,WebFetch" in rt_argv
    assert rt_argv[-2:] == ["--", brief.read_text(encoding="utf-8")]
    assert _run_safe_exec(["dispatch", "--provider", "codex", "--role", "reviewer", "--profile", "R0-runtime", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2
    assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0-runtime", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2
    assert _run_safe_exec(["dispatch", "--provider", "grok", "--role", "reviewer", "--profile", "R0-runtime", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2

    # Non-plan agy worker requires .agents/hooks.json and emits --output-format stream-json -p=<brief>.
    assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "worker", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2
    (work / ".agents").mkdir()
    (work / ".agents" / "hooks.json").write_text(json.dumps({"PreToolUse": []}), encoding="utf-8")
    agy_w = _run_safe_exec(["dispatch", "--provider", "agy", "--role", "worker", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert agy_w.returncode == 0
    assert json.loads(agy_w.stdout)["argv"] == ["agy", "--output-format", "stream-json", f"-p={brief.read_text(encoding='utf-8')}"]

    # Leading-dash brief (e.g. '--dangerously-skip-permissions') MUST stay bound via -p=<brief> (agy) or --single=<brief> (grok).
    dash_flag_brief = "--dangerously-skip-permissions"
    for prov, role, extra, expected_last in (
        ("agy", "worker", [], f"-p={dash_flag_brief}"),
        ("agy", "reviewer", ["--profile", "R0"], f"-p={dash_flag_brief}"),
        ("agy", "resume", ["--session-id", "conv-1"], f"-p={dash_flag_brief}"),
        ("grok", "worker", [], f"--single={dash_flag_brief}"),
        ("grok", "reviewer", ["--profile", "R0"], f"--single={dash_flag_brief}"),
        ("grok", "resume", ["--session-id", "sess-1"], f"--single={dash_flag_brief}"),
    ):
        res_dash = _run_safe_exec(
            ["dispatch", "--provider", prov, "--role", role, *extra, "--cwd", str(work), "--brief-stdin", "--fleet-config", str(fleet), "--dry-run"],
            stdin_text=dash_flag_brief,
        )
        assert res_dash.returncode == 0, f"Failed dash-brief for {prov}/{role}: {res_dash.stderr}"
        argv_dash = json.loads(res_dash.stdout)["argv"]
        assert argv_dash[-1] == expected_last, f"Unsafe dash-brief binding for {prov}/{role}: {argv_dash}"

    # --role resume requires valid --session-id.
    assert _run_safe_exec(["dispatch", "--provider", "claude", "--role", "resume", "--cwd", str(work), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2
    assert _run_safe_exec(["dispatch", "--provider", "claude", "--role", "resume", "--session-id", "-bad", "--cwd", str(work), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2
    res_resume = _run_safe_exec(["dispatch", "--provider", "claude", "--role", "resume", "--session-id", "sess-123", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert res_resume.returncode == 0
    assert json.loads(res_resume.stdout)["argv"] == ["claude", "-p", "--resume", "sess-123", "--", brief.read_text(encoding="utf-8")]

    # SSH via fleet host AND via --ssh-host: ssh -n -o BatchMode=yes -- target "unset ... && cd -- ... && ..."
    for ssh_flag in (["--host", "gpu1"], ["--ssh-host", "dev@example.com"]):
        res_ssh = _run_safe_exec([
            "dispatch", "--provider", "codex", "--role", "reviewer", "--profile", "R0",
            "--cwd", "/remote/repo", "--brief-file", str(brief), "--fleet-config", str(fleet), *ssh_flag, "--dry-run",
        ])
        assert res_ssh.returncode == 0, res_ssh.stderr
        ssh_out = json.loads(res_ssh.stdout)
        assert ssh_out["ssh"] is True
        assert ssh_out["argv"][:9] == [
            "ssh", "-n", "-o", "BatchMode=yes", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "--",
        ]
        assert ssh_out["argv"][9] == "dev@example.com"
        remote_cmd = ssh_out["argv"][10]
        unset_part = remote_cmd.split(" && ", 1)[0]
        assert unset_part.startswith("unset ")
        assert set(ALL_SCRUBBED) <= set(unset_part.split()[1:])
        assert "cd -- /remote/repo && " in remote_cmd
        # Brief must be single-quoted via shlex.quote so $(id) / `uname` never expand remotely.
        assert "'Audit $(id) `uname` '\"'\"'q'\"'\"''" in remote_cmd

    # SSH agy worker MUST prepend fail-closed .agents/hooks.json regular-file check after cd -- <cwd> &&.
    res_ssh_agy = _run_safe_exec([
        "dispatch", "--provider", "agy", "--role", "worker",
        "--cwd", "/remote/repo", "--brief-file", str(brief), "--fleet-config", str(fleet), "--host", "gpu1", "--dry-run",
    ])
    assert res_ssh_agy.returncode == 0, res_ssh_agy.stderr
    agy_remote = json.loads(res_ssh_agy.stdout)["argv"][10]
    assert "cd -- /remote/repo && [ -d .agents ] && [ ! -L .agents ] && [ -f .agents/hooks.json ] && [ ! -L .agents/hooks.json ] && agy --output-format stream-json" in agy_remote

    # Leading '-' in --cwd MUST be rejected fail-closed with exit 2.
    assert _run_safe_exec([
        "dispatch", "--provider", "codex", "--role", "reviewer", "--cwd", "-L",
        "--brief-file", str(brief), "--host", "gpu1", "--fleet-config", str(fleet), "--dry-run",
    ]).returncode == 2

    # Unsafe --ssh-host rejected (including user@-flag).
    for bad_ssh in ("-oProxyCommand=id", "user@-oProxyCommand=id"):
        assert _run_safe_exec([
            "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", "/remote/repo",
            "--brief-file", str(brief), "--ssh-host", bad_ssh, "--dry-run",
        ]).returncode == 2

    # Iteration 4 regressions: strict-r0 on grok, remote lookup refusal, --host + --ssh-host conflict,
    # missing brief, unconditional Codex '--' on subcommand-like brief, binary basename/untrusted-root refusal.
    assert _run_safe_exec([
        "dispatch", "--provider", "grok", "--role", "reviewer", "--profile", "R0", "--strict-r0",
        "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run",
    ]).returncode == 2
    assert _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "lookup", "--ssh-host", "dev@example.com",
        "--brief-stdin", "--fleet-config", str(fleet), "--dry-run",
    ], stdin_text="q").returncode == 2
    assert _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "reviewer", "--host", "gpu1", "--ssh-host", "dev@example.com",
        "--cwd", "/remote/repo", "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run",
    ]).returncode == 2
    assert _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "worker", "--cwd", str(work), "--fleet-config", str(fleet), "--dry-run",
    ]).returncode == 2
    codex_sub = _run_safe_exec([
        "dispatch", "--provider", "codex", "--role", "worker", "--cwd", str(work), "--brief-stdin", "--fleet-config", str(fleet), "--dry-run",
    ], stdin_text="resume")
    assert codex_sub.returncode == 0
    assert json.loads(codex_sub.stdout)["argv"][-2:] == ["--", "resume"]

    sym_hooks_work = tmp_path / "sym-hooks-work"
    (sym_hooks_work / ".agents").mkdir(parents=True)
    real_hooks = tmp_path / "real-hooks.json"
    real_hooks.write_text("{}", encoding="utf-8")
    (sym_hooks_work / ".agents" / "hooks.json").symlink_to(real_hooks)
    assert _run_safe_exec([
        "dispatch", "--provider", "agy", "--role", "worker", "--cwd", str(sym_hooks_work),
        "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run",
    ]).returncode == 2

    # Non-vacuous binary root/symlink checks under a non-tmp dir (with positive control sibling).
    nt_root = Path(REPO_ROOT / ".pytest_cache" / f"se_nt_{os.getpid()}")
    if nt_root.exists():
        import shutil as _shutil
        _shutil.rmtree(nt_root)
    nt_work = nt_root / "work"
    nt_bin_dir = nt_root / "bin"
    nt_work.mkdir(parents=True)
    nt_bin_dir.mkdir(parents=True)
    try:
        good_bin = _make_fake_provider(nt_bin_dir / "claude")
        good_fleet = _write_fleet(tmp_path / "good-prov" / "fleet.json", {"providers": {"claude": {"binary": str(good_bin)}}}, mode=0o600)
        assert _run_safe_exec([
            "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(nt_work),
            "--brief-file", str(brief), "--fleet-config", str(good_fleet), "--dry-run",
        ]).returncode == 0

        sym_bin = nt_bin_dir / "sym_dir" / "claude"
        sym_bin.parent.mkdir()
        sym_bin.symlink_to(good_bin)
        sym_fleet = _write_fleet(tmp_path / "sym-prov" / "fleet.json", {"providers": {"claude": {"binary": str(sym_bin)}}}, mode=0o600)
        res_sym = _run_safe_exec([
            "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(nt_work),
            "--brief-file", str(brief), "--fleet-config", str(sym_fleet), "--dry-run",
        ])
        assert res_sym.returncode == 2 and "symlink" in res_sym.stderr.lower()

        for bad_binary in ("/bin/sh", "/tmp/claude"):
            bad_fleet = _write_fleet(tmp_path / "bad-prov" / "fleet.json", {"providers": {"claude": {"binary": bad_binary}}}, mode=0o600)
            bad_res = _run_safe_exec([
                "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(nt_work),
                "--brief-file", str(brief), "--fleet-config", str(bad_fleet), "--dry-run",
            ])
            assert bad_res.returncode == 2, f"Expected exit 2 for bad binary {bad_binary!r}"

        # Iteration 5 regressions: binary inside --cwd, subdirectory repo-root, and SKILLS_II_ROLE="chief\v".
        cwd_bin = _make_fake_provider(nt_work / "claude")
        cwd_fleet = _write_fleet(tmp_path / "cwd-prov" / "fleet.json", {"providers": {"claude": {"binary": str(cwd_bin)}}}, mode=0o600)
        res_cwd_bin = _run_safe_exec([
            "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(nt_work),
            "--brief-file", str(brief), "--fleet-config", str(cwd_fleet), "--dry-run",
        ])
        assert res_cwd_bin.returncode == 2 and "untrusted root" in res_cwd_bin.stderr
    finally:
        import shutil as _shutil
        _shutil.rmtree(nt_root, ignore_errors=True)

    repo = tmp_path / "top_repo"
    sub = repo / "sub"
    sub.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / ".agents").mkdir()
    (repo / ".agents" / "orchestration.json").write_text(json.dumps({"tracker": {"readyCommand": ["echo", "ok"]}}), encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    assert _run_safe_exec([
        "repo-cmd", "--repo-root", str(sub), "--config-key", "tracker.readyCommand", "--dry-run",
    ]).returncode == 2

    assert _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(work),
        "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run",
    ], env={**os.environ, "SKILLS_II_ROLE": "chief\v"}).returncode == 2
    res_tilde = _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(work),
        "--brief-file", "~otheruser/brief.txt", "--fleet-config", str(fleet), "--dry-run",
    ])
    assert res_tilde.returncode == 2 and "unsupported tilde" in res_tilde.stderr

    spec = importlib.util.spec_from_file_location("safe_exec_iter8", SAFE_EXEC)
    assert spec and spec.loader
    se_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(se_mod)
    untrusted_ws = se_mod._untrusted_binary_roots({"HOME": "   "})
    assert all(not r.startswith(" ") for r in untrusted_ws)
    assert str(Path.home() / ".config" / "skills-ii") in untrusted_ws

    # Iteration 9/10: // leading-slash bypass, remote backslash traversal, and poisoned process HOME fallback.
    dbl_fleet = _write_fleet(tmp_path / "dbl" / "fleet.json", {"providers": {"claude": {"binary": "//tmp/claude"}}}, mode=0o600)
    dbl_res = _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", "/srv/app",
        "--brief-file", str(brief), "--fleet-config", str(dbl_fleet), "--ssh-host", "dev@example.com", "--dry-run",
    ])
    assert dbl_res.returncode == 2 and "untrusted root" in dbl_res.stderr
    rem_fleet = _write_fleet(tmp_path / "rem" / "fleet.json", {"providers": {"claude": {"binary": "/srv/app/claude"}}}, mode=0o600)
    rem_res = _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", "//srv/app",
        "--brief-file", str(brief), "--fleet-config", str(rem_fleet), "--ssh-host", "dev@example.com", "--dry-run",
    ])
    assert rem_res.returncode == 2 and "untrusted root" in rem_res.stderr
    for bad_rem_cwd in (r"/srv/repo\..\app", r"..\evil"):
        bad_rem = _run_safe_exec([
            "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", bad_rem_cwd,
            "--brief-file", str(brief), "--fleet-config", str(fleet), "--ssh-host", "dev@example.com", "--dry-run",
        ])
        assert bad_rem.returncode == 2 and "Unsafe remote --cwd" in bad_rem.stderr, (
            f"Expected exit 2 with Unsafe remote --cwd for {bad_rem_cwd!r}, got rc={bad_rem.returncode} stderr={bad_rem.stderr!r}"
        )
    monkeypatch.delenv("SKILLS_II_ROLE", raising=False)
    with pytest.raises(se_mod.SafeExecError, match="NUL"):
        se_mod._validate_argv_array(["a\x00b"], "x")
    assert se_mod.main([
        "repo-cmd", "--repo-root", str(repo), "--config-key", "tracker.readyCommand",
        "--extra-arg", "a\x00b", "--dry-run",
    ]) == 2
    assert "Refusing NUL byte in --extra-arg" in capsys.readouterr().err
    real_sys_home = se_mod._sys_home()
    if real_sys_home and real_sys_home != "/":
        assert f"{real_sys_home}/.config/skills-ii" in se_mod._untrusted_binary_roots({"HOME": "/var/empty"})
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", "relative/bad")
        vhome = se_mod._validated_home()
        assert vhome.startswith("/") and "relative/bad" not in vhome


def test_v104_safe_exec_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location("safe_exec_v104", SAFE_EXEC)
    assert spec and spec.loader
    se_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(se_mod)

    work = tmp_path / "work"
    work.mkdir()
    brief = tmp_path / "brief.txt"
    brief.write_text("hi\n", encoding="utf-8")
    fleet = _write_fleet(
        tmp_path / "fleet.json",
        {"hosts": {"bad_ssh": {"transport": "ssh", "sshTarget": ["evil"]}}, "providers": {"claude": {"binary": "claude"}, "agy": {"binary": "agy"}}},
        mode=0o600,
    )

    # 1. --role resume requires --brief-file or --brief-stdin.
    res_no_brief = _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "resume", "--session-id", "sess-1",
        "--cwd", str(work), "--fleet-config", str(fleet), "--dry-run",
    ])
    assert res_no_brief.returncode == 2 and "brief" in res_no_brief.stderr.lower()

    # 2. Non-string sshTarget fails closed with exit 2.
    res_bad_ssh = _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "reviewer", "--host", "bad_ssh",
        "--cwd", "/srv/app", "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run",
    ])
    assert res_bad_ssh.returncode == 2 and "sshTarget" in res_bad_ssh.stderr

    # 3. Invalid UTF-8 on --brief-stdin fails cleanly with exit 2 (no traceback).
    res_utf8 = subprocess.run(
        [sys.executable, str(SAFE_EXEC), "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", str(work), "--brief-stdin", "--fleet-config", str(fleet), "--dry-run"],
        input=b"\xff\xfe",
        capture_output=True,
        check=False,
    )
    assert res_utf8.returncode == 2 and b"Traceback" not in res_utf8.stderr

    # 4. Expanded SCRUB_ENV_VARS (35) include credential/preload/shell/git-injection vectors and _scrubbed_env() strips all 35.
    assert set(ALL_SCRUBBED) == set(se_mod.SCRUB_ENV_VARS)
    with pytest.MonkeyPatch.context() as mp:
        for var in ALL_SCRUBBED:
            mp.setenv(var, f"poison-{var}")
        scrubbed = se_mod._scrubbed_env()
        for var in ALL_SCRUBBED:
            assert var not in scrubbed, f"Failed to scrub {var!r}"

    # 7. agy --role resume requires .agents/hooks.json locally and emits hooks_guard remotely.
    no_hooks_work = tmp_path / "no_hooks_work"
    no_hooks_work.mkdir()
    res_agy_resume_local = _run_safe_exec([
        "dispatch", "--provider", "agy", "--role", "resume", "--session-id", "conv-9",
        "--cwd", str(no_hooks_work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run",
    ])
    assert res_agy_resume_local.returncode == 2 and "hooks.json" in res_agy_resume_local.stderr
    res_agy_resume_rem = _run_safe_exec([
        "dispatch", "--provider", "agy", "--role", "resume", "--session-id", "conv-9",
        "--ssh-host", "dev@example.com", "--cwd", "/srv/work", "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run",
    ])
    assert res_agy_resume_rem.returncode == 0
    assert "[ -f .agents/hooks.json ]" in json.loads(res_agy_resume_rem.stdout)["argv"][10]

    # 8. remote=True skips local-host _has_unsafe_symlink check on remote system bin paths.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(se_mod, "_has_unsafe_symlink", lambda _p: True)
        assert se_mod._validate_binary("/usr/local/bin/claude", "claude", remote=True) == "/usr/local/bin/claude"
        with pytest.raises(se_mod.SafeExecError, match="symlink"):
            se_mod._validate_binary("/usr/local/bin/claude", "claude", remote=False)

    # 9. _run_git_safe scrubs GIT_* redirect/exec-path/object overrides and sets GIT_NO_REPLACE_OBJECTS=1.
    with pytest.MonkeyPatch.context() as mp:
        for gv in se_mod._GIT_SCRUB_ENV_VARS:
            mp.setenv(gv, "/poison")
        res_env = se_mod._run_git_safe([sys.executable, "-c", "import json,os; print(json.dumps(dict(os.environ)))"])
        child_env = json.loads(res_env.stdout)
        for gv in se_mod._GIT_SCRUB_ENV_VARS:
            assert gv not in child_env, f"_run_git_safe leaked {gv}"
        assert child_env.get("GIT_NO_REPLACE_OBJECTS") == "1"

    # 5. Remote binary outside standard system bin dirs refused; standard dir allowed.
    with pytest.raises(se_mod.SafeExecError, match="standard system bin"):
        se_mod._validate_binary("/opt/custom/claude", "claude", remote=True)
    assert se_mod._validate_binary("/usr/local/bin/claude", "claude", remote=True) == "/usr/local/bin/claude"

    # 6. Combined remote hooks_guard + settings_guard for agy worker with --agy-settings.
    res_combo = _run_safe_exec([
        "dispatch", "--provider", "agy", "--role", "worker", "--ssh-host", "dev@example.com",
        "--cwd", "/srv/work", "--brief-file", str(brief), "--fleet-config", str(fleet),
        "--agy-settings", "/srv/cfg/ro.json", "--dry-run",
    ])
    assert res_combo.returncode == 0, res_combo.stderr
    rem_cmd = json.loads(res_combo.stdout)["argv"][10]
    assert "[ -f .agents/hooks.json ]" in rem_cmd and "[ -f /srv/cfg/ro.json ]" in rem_cmd
