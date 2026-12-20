from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_DIR.parents[1]
SAFE_EXEC = SKILL_DIR / "scripts" / "safe_exec.py"

ALL_SCRUBBED = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_USE_VERTEXAI",
    "AGY_ADC_AUTH",
    "XAI_API_KEY",
    "SKILLS_II_ROLE",
)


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
    # supports commandPrefix + shell-metacharacter --extra-arg with shell=False, and scrubs all 8 env vars.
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
    poison_env = {k: "secret-val" for k in ALL_SCRUBBED}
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
    fake_bin = _make_fake_provider(tmp_path / "fake-cli")
    fleet = _write_fleet(
        tmp_path / "cfg" / "fleet.json",
        {
            "hosts": {"local": {"transport": "local"}, "remote1": {"transport": "ssh", "sshTarget": "user@gpu-box"}},
            "providers": {
                "claude": {"binary": str(fake_bin)},
                "codex": {"binary": str(fake_bin)},
                "agy": {"binary": str(fake_bin)},
                "grok": {"binary": str(fake_bin)},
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

    poison_env = {k: f"leaked-{k}" for k in ALL_SCRUBBED}
    poison_env["SKILLS_II_ROLE"] = "worker"

    # 1. File-delivered brief: literal metacharacters, all 8 env vars scrubbed, DEVNULL stdin, exact R0 Claude flags.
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

    # Lookup rejects agy/grok.
    assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "lookup", "--brief-stdin", "--fleet-config", str(fleet)], stdin_text="q").returncode == 2


def test_dispatch_profiles_agy_hooks_resume_and_ssh_quoting(tmp_path: Path) -> None:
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
    assert "agy --settings /srv/cfg/ro.json --mode plan" in json.loads(remote_set.stdout)["argv"][-1]
    assert _run_safe_exec(["dispatch", "--provider", "agy", "--role", "reviewer", "--profile", "R0", "--host", "gpu1", "--cwd", "/srv/work", "--brief-file", str(brief), "--fleet-config", str(fleet), "--agy-settings", "cfg/ro.json", "--dry-run"]).returncode == 2

    # Grok reviewer emits --permission-mode plan --disable-web-search --single=<brief>; worker emits --single=<brief>.
    grok_rev = _run_safe_exec(["dispatch", "--provider", "grok", "--role", "reviewer", "--profile", "R0", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert grok_rev.returncode == 0
    assert json.loads(grok_rev.stdout)["argv"] == ["grok", "--permission-mode", "plan", "--disable-web-search", f"--single={brief.read_text(encoding='utf-8')}"]
    grok_w = _run_safe_exec(["dispatch", "--provider", "grok", "--role", "worker", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert grok_w.returncode == 0
    assert json.loads(grok_w.stdout)["argv"] == ["grok", f"--single={brief.read_text(encoding='utf-8')}"]

    # R0-runtime works on Claude (without --restricted, with unconditional '--'), refused on Codex.
    rt_claude = _run_safe_exec(["dispatch", "--provider", "claude", "--role", "reviewer", "--profile", "R0-runtime", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"])
    assert rt_claude.returncode == 0
    rt_argv = json.loads(rt_claude.stdout)["argv"]
    assert "--restricted" not in rt_argv and "--disallowed-tools" in rt_argv and "WebSearch,WebFetch" in rt_argv
    assert rt_argv[-2:] == ["--", brief.read_text(encoding="utf-8")]
    assert _run_safe_exec(["dispatch", "--provider", "codex", "--role", "reviewer", "--profile", "R0-runtime", "--cwd", str(work), "--brief-file", str(brief), "--fleet-config", str(fleet), "--dry-run"]).returncode == 2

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
        assert ssh_out["argv"][:5] == ["ssh", "-n", "-o", "BatchMode=yes", "--"]
        assert ssh_out["argv"][5] == "dev@example.com"
        remote_cmd = ssh_out["argv"][6]
        for var in ALL_SCRUBBED:
            assert var in remote_cmd
        assert remote_cmd.startswith("unset ")
        assert "cd -- /remote/repo && " in remote_cmd
        # Brief must be single-quoted via shlex.quote so $(id) / `uname` never expand remotely.
        assert "'Audit $(id) `uname` '\"'\"'q'\"'\"''" in remote_cmd

    # SSH agy worker MUST prepend fail-closed .agents/hooks.json regular-file check after cd -- <cwd> &&.
    res_ssh_agy = _run_safe_exec([
        "dispatch", "--provider", "agy", "--role", "worker",
        "--cwd", "/remote/repo", "--brief-file", str(brief), "--fleet-config", str(fleet), "--host", "gpu1", "--dry-run",
    ])
    assert res_ssh_agy.returncode == 0, res_ssh_agy.stderr
    agy_remote = json.loads(res_ssh_agy.stdout)["argv"][6]
    assert "cd -- /remote/repo && [ -f .agents/hooks.json ] && [ ! -L .agents/hooks.json ] && agy --output-format stream-json" in agy_remote

    # Leading '-' in --cwd MUST be rejected fail-closed with exit 2.
    assert _run_safe_exec([
        "dispatch", "--provider", "codex", "--role", "reviewer", "--cwd", "-L",
        "--brief-file", str(brief), "--host", "gpu1", "--fleet-config", str(fleet), "--dry-run",
    ]).returncode == 2

    # Unsafe --ssh-host rejected.
    assert _run_safe_exec([
        "dispatch", "--provider", "claude", "--role", "reviewer", "--cwd", "/remote/repo",
        "--brief-file", str(brief), "--ssh-host", "-oProxyCommand=id", "--dry-run",
    ]).returncode == 2
