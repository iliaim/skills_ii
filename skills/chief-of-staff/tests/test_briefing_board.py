from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
_GH_SSH = "git" + "@" + "github.com"
_BB_SSH = "git" + "@" + "bitbucket.org"


@pytest.fixture
def non_tmp_dir(tmp_path: Path) -> Iterator[Path]:
    """Yield a temp directory outside /tmp, /var/tmp, and TMPDIR/TMP/TEMP."""
    resolved = tmp_path.resolve()
    tmp_roots: list[Path] = [Path("/tmp"), Path("/private/tmp"), Path("/var/tmp"), Path("/private/var/tmp")]  # nosec B108
    for key in ("TMPDIR", "TMP", "TEMP"):
        val = (os.environ.get(key) or "").strip()
        if val:
            tmp_roots.append(Path(val).expanduser().resolve())
    if not any(resolved == root or resolved.is_relative_to(root) for root in tmp_roots):
        yield tmp_path
        return
    cache_dir = REPO_ROOT / ".pytest_cache"
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as raw_dir:
        yield Path(raw_dir)


def _load_board():
    path = SCRIPTS_DIR / "briefing_board.py"
    spec = importlib.util.spec_from_file_location("chief_of_staff_briefing_board_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _load_journal():
    path = SCRIPTS_DIR / "chief_journal.py"
    spec = importlib.util.spec_from_file_location("chief_of_staff_journal_for_board_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _fake_completed(argv: list[str], stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=argv, returncode=returncode, stdout=stdout, stderr=stderr)


def test_live_sse_server_completely_removed() -> None:
    board = _load_board()
    assert not hasattr(board, "LiveBriefingServer")
    assert not hasattr(board, "_BriefingRequestHandler")
    assert not hasattr(board, "_parse_cookie_value")
    template_text = (ASSETS_DIR / "briefing-template.html").read_text(encoding="utf-8")
    assert "EventSource" not in template_text
    assert "./events" not in template_text
    assert "Live SSE" not in template_text


def test_snapshot_0600_escapes_script_and_matches_exact_static_csp_hashes(tmp_path: Path) -> None:
    board = _load_board()
    fake_tok = "sk-ant-api03-" + ("z" * 24)
    state = {
        "goal": "</script><script>alert(1)</script>&\u2028\u2029",
        "stale": True,
        "partialCoverage": True,
        "attention": [{"title": f'Leak "quoted" {fake_tok}', "stale": True, "partialCoverage": True}],
        "tree": {
            "name": "Chief",
            "role": "chief",
            "children": [
                {
                    "name": "Orchestrator-1",
                    "role": "orchestrator",
                    "children": [{"name": "Worker-A", "role": "worker", "status": "running"}],
                }
            ],
        },
        "quotas": {"codex": {"remaining": 3, "cap": 3, "stale": True}},
    }

    out = tmp_path / "briefing.html"
    board.write_snapshot(out, state)

    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    html_text = out.read_text(encoding="utf-8")

    assert "</script><script>" not in html_text
    assert "\\u003c/script\\u003e" in html_text
    assert "\\u0026" in html_text
    assert "\u2028" not in html_text
    assert "\u2029" not in html_text
    assert fake_tok[:10] not in html_text
    assert "[REDACTED_API_KEY]" in html_text
    assert "frame-ancestors" not in html_text
    assert "connect-src" not in html_text
    assert "innerHTML" not in html_text

    meta_match = re.search(
        r'<meta\s+http-equiv="Content-Security-Policy"\s+content="([^"]+)"\s*/?>',
        html_text,
    )
    assert meta_match is not None, "Missing Content-Security-Policy meta tag in snapshot"
    csp = meta_match.group(1)
    assert "connect-src" not in csp
    assert "default-src 'none'" in csp

    style_blocks = re.findall(r"<style>(.*?)</style>", html_text, flags=re.DOTALL)
    script_blocks = re.findall(r"<script>(.*?)</script>", html_text, flags=re.DOTALL)
    assert style_blocks, "Expected at least one static <style> block"
    assert script_blocks, "Expected at least one static <script> block"

    for block in style_blocks:
        digest = base64.b64encode(hashlib.sha256(block.encode("utf-8")).digest()).decode("ascii")
        assert f"'sha256-{digest}'" in csp

    for block in script_blocks:
        digest = base64.b64encode(hashlib.sha256(block.encode("utf-8")).digest()).decode("ascii")
        assert f"'sha256-{digest}'" in csp

    state_match = re.search(
        r'<script id="briefing-state" type="application/json">(.*?)</script>',
        html_text,
        flags=re.DOTALL,
    )
    assert state_match is not None
    embedded = json.loads(state_match.group(1))
    assert embedded["goal"] == "</script><script>alert(1)</script>&\u2028\u2029"
    assert embedded["attention"][0]["title"] == 'Leak "quoted" [REDACTED_API_KEY]'
    assert embedded["stale"] is True
    assert embedded["partialCoverage"] is True


def test_cli_snapshot_mode(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    board = _load_board()
    state_path = tmp_path / "state.json"
    snap_path = tmp_path / "out" / "briefing.html"
    state_path.write_text(
        json.dumps(
            {
                "goal": "Ship unified orchestration",
                "attention": [],
                "tree": {"name": "Chief", "children": []},
                "quotas": {},
            }
        ),
        encoding="utf-8",
    )

    rc = board.main(["--state-json", str(state_path), "--snapshot", str(snap_path)])
    assert rc == 0
    assert stat.S_IMODE(snap_path.stat().st_mode) == 0o600
    assert "Ship unified orchestration" in snap_path.read_text(encoding="utf-8")

    # Symlinked --state-json and non-dict JSON are rejected cleanly
    sym_state = tmp_path / "sym-state.json"
    sym_state.symlink_to(state_path)
    bad_snap = tmp_path / "bad.html"
    assert board.main(["--state-json", str(sym_state), "--snapshot", str(bad_snap)]) != 0
    assert not bad_snap.exists()

    list_state = tmp_path / "list-state.json"
    list_state.write_text('["not", "a", "dict"]', encoding="utf-8")
    assert board.main(["--state-json", str(list_state), "--snapshot", str(bad_snap)]) != 0
    assert not bad_snap.exists()

    # Removed --live-bootstrap-file flag fails argparse
    with pytest.raises(SystemExit) as exc_info:
        board.main(["--live-bootstrap-file", str(tmp_path / "url.txt")])
    assert exc_info.value.code == 2
    capsys.readouterr()


def test_parse_github_remote_and_skill_dir_validation(non_tmp_dir: Path) -> None:
    tmp_path = non_tmp_dir
    board = _load_board()

    assert board.parse_github_remote(f"{_GH_SSH}:org-1/repo.name.git") == "org-1/repo.name"
    assert board.parse_github_remote(f"{_GH_SSH}:org-1/repo_2") == "org-1/repo_2"
    assert board.parse_github_remote(f"ssh://{_GH_SSH}/org-1/repo.git") == "org-1/repo"
    assert board.parse_github_remote("https://github.com/org-1/repo.git") == "org-1/repo"
    assert board.parse_github_remote("https://github.com/org-1/repo/") == "org-1/repo"
    assert board.parse_github_remote("https://gitlab.com/org/repo.git") is None
    assert board.parse_github_remote(f"{_BB_SSH}:org/repo.git") is None
    assert board.parse_github_remote("https://github.com/org/..") is None
    assert board.parse_github_remote("") is None

    fake_home = tmp_path / "home"
    fake_tmp = tmp_path / "sys_tmp"
    fake_tmp.mkdir()
    tw = fake_home / ".agents" / "skills" / "track-work"
    (tw / "scripts").mkdir(parents=True)
    (tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")

    env = {"HOME": str(fake_home), "TMPDIR": str(fake_tmp)}
    resolved, q_script, i_script = board.validate_track_work_skill_dir("~/.agents/skills/track-work", env=env)
    assert resolved == tw.resolve()
    assert q_script.name == "queue.mjs"
    assert i_script.name == "issue.mjs"

    # Reject traversal
    with pytest.raises(ValueError, match="traversal"):
        board.validate_track_work_skill_dir("~/.agents/skills/../track-work", env=env)

    # Reject under TMPDIR
    bad_tmp_tw = fake_tmp / "tw"
    (bad_tmp_tw / "scripts").mkdir(parents=True)
    (bad_tmp_tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (bad_tmp_tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    with pytest.raises(ValueError, match="forbidden"):
        board.validate_track_work_skill_dir(str(bad_tmp_tw), env=env)

    # Reject under Chief-writable state root
    chief_tw = fake_home / ".local" / "state" / "skills-ii" / "evil-tw"
    (chief_tw / "scripts").mkdir(parents=True)
    (chief_tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (chief_tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    with pytest.raises(ValueError, match="forbidden"):
        board.validate_track_work_skill_dir(str(chief_tw), env=env)

    # Reject under Gemini brain roots (default and env var variants)
    for brain_tw, brain_env in (
        (fake_home / ".gemini" / "antigravity" / "brain" / "conv-1" / "track-work", env),
        (fake_home / ".gemini" / "antigravity-cli" / "brain" / "conv-2" / "track-work", env),
        (fake_home / ".gemini" / "antigravity-ide" / "brain" / "conv-3" / "track-work", env),
        (tmp_path / "custom-gem" / "antigravity" / "brain" / "conv-4" / "track-work", {**env, "AGY_GEMINI_ROOT": str(tmp_path / "custom-gem")}),
        (tmp_path / "custom-gem-cli" / "antigravity-cli" / "brain" / "conv-5" / "track-work", {**env, "GEMINI_CLI_HOME": str(tmp_path / "custom-gem-cli")}),
    ):
        (brain_tw / "scripts").mkdir(parents=True)
        (brain_tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
        (brain_tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
        with pytest.raises(ValueError, match="forbidden"):
            board.validate_track_work_skill_dir(str(brain_tw), env=brain_env)

    # Reject path outside trusted allowlist (arbitrary dir or wrong skill basename)
    arbitrary_tw = fake_home / "random-dir" / "track-work"
    (arbitrary_tw / "scripts").mkdir(parents=True)
    (arbitrary_tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (arbitrary_tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    with pytest.raises(ValueError, match="allowlist"):
        board.validate_track_work_skill_dir(str(arbitrary_tw), env=env)

    # Accept verified non-symlink <repo>/.agents/skills/track-work, reject symlinked variant
    good_repo = tmp_path / "good-repo"
    repo_tw = good_repo / ".agents" / "skills" / "track-work"
    (repo_tw / "scripts").mkdir(parents=True)
    (repo_tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (repo_tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    res_repo_tw, _, _ = board.validate_track_work_skill_dir(str(repo_tw), env=env, repo_roots=[good_repo])
    assert res_repo_tw == repo_tw.resolve()

    sym_repo = tmp_path / "sym-repo"
    (sym_repo / ".agents" / "skills").mkdir(parents=True)
    (sym_repo / ".agents" / "skills" / "track-work").symlink_to(tw, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        board.validate_track_work_skill_dir(str(sym_repo / ".agents" / "skills" / "track-work"), env=env, repo_roots=[sym_repo])

    # Reject leaf .mjs symlink inside an allowlisted standard install root
    real_evil = tmp_path / "evil.mjs"
    real_evil.write_text("// evil\n", encoding="utf-8")
    sym_tw = fake_home / ".claude" / "skills" / "track-work"
    (sym_tw / "scripts").mkdir(parents=True)
    (sym_tw / "scripts" / "queue.mjs").symlink_to(real_evil)
    (sym_tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    with pytest.raises(ValueError, match="symlink"):
        board.validate_track_work_skill_dir(str(sym_tw), env=env)

    # _validate_binary_token: allow bare expected names and trusted bin dirs; reject mismatch/traversal/untrusted
    assert board._validate_binary_token("node", "node", env=env) == "node"
    assert board._validate_binary_token("/usr/bin/node", "node", env=env) == "/usr/bin/node"
    assert board._validate_binary_token("/opt/homebrew/bin/claude", "claude", env=env) == "/opt/homebrew/bin/claude"
    assert board._validate_binary_token(f"{fake_home}/.local/bin/agy", "agy", env=env) == f"{fake_home}/.local/bin/agy"
    assert board._validate_binary_token(f"{fake_home}/.nvm/versions/node/v22.0.0/bin/node", "node", env=env) == f"{fake_home}/.nvm/versions/node/v22.0.0/bin/node"

    for bad_bin, expected in (
        ("/bin/sh", "codex"),
        ("/usr/bin/python3", "node"),
        ("./node", "node"),
        ("/usr/bin/../bin/node", "node"),
        ("/tmp/node", "node"),  # nosec B108
        (f"{fake_tmp}/bin/node", "node"),
        (f"{fake_home}/.config/skills-ii/node", "node"),
        (f"{fake_home}/.local/state/skills-ii/bin/claude", "claude"),
        (f"{fake_home}/.gemini/antigravity/brain/conv-1/codex", "codex"),
        (f"{good_repo}/bin/node", "node"),
        (f"{fake_home}/random-dir/node", "node"),
    ):
        with pytest.raises(ValueError):
            board._validate_binary_token(bad_bin, expected, env=env, repo_roots=[good_repo])


def _setup_tw_env(tmp_path: Path) -> tuple[Path, Path, Path, Path, Path, dict[str, str]]:
    fake_home = tmp_path / "home"
    fake_tmp = tmp_path / "sys_tmp"
    fake_tmp.mkdir()
    tw = fake_home / ".agents" / "skills" / "track-work"
    (tw / "scripts").mkdir(parents=True)
    (tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / ".agents").mkdir(parents=True)
    (repo / ".agents" / "orchestration.json").write_text(
        json.dumps({"tracker": {"kind": "track-work"}}) + "\n",
        encoding="utf-8",
    )

    fleet_path = fake_home / ".config" / "skills-ii" / "fleet.json"
    fleet_path.parent.mkdir(parents=True, mode=0o700)
    fleet_path.write_text(
        json.dumps(
            {
                "providers": {"codex": {"enabled": True, "binary": "codex", "workerCap": 3}},
                "trackWork": {
                    "installed": True,
                    "nodeBinary": "node",
                    "skillDir": "~/.agents/skills/track-work",
                    "hasIssueScript": True,
                    "hasQueueScript": True,
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.chmod(fleet_path, 0o600)

    journal_path = fake_home / ".local" / "state" / "skills-ii" / "chief-journal.jsonl"
    cache_path = fake_home / ".local" / "state" / "skills-ii" / "briefing-cache.json"
    env = {"HOME": str(fake_home), "TMPDIR": str(fake_tmp)}
    return repo, fleet_path, journal_path, cache_path, tw, env


def test_collect_track_work_exit0_exit6_and_conditional_stale_report(
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path = non_tmp_dir
    board = _load_board()
    journal = _load_journal()
    repo, fleet_path, journal_path, cache_path, _, env = _setup_tw_env(tmp_path)

    journal.append_event("mode", {"mode": "quiet", "reason": "focus"}, journal_path=journal_path)
    journal.append_event(
        "wait",
        {"repo": "acme/demo", "issue": 9, "who": "release", "ends_when": "CI green"},
        journal_path=journal_path,
    )

    calls: list[list[str]] = []
    tw_cwds: list[Path | None] = []
    secret_tok = "ghp_" + ("9" * 24)

    def mock_run_exit0(argv, *, timeout, cwd=None):
        cmd = list(argv)
        calls.append(cmd)
        if cmd[0] == "git" and "status" in cmd:
            return _fake_completed(cmd, stdout="## main\n M a.py\n")
        if cmd[0] == "git" and "worktree" in cmd:
            return _fake_completed(cmd, stdout="worktree /r\n")
        if cmd[0] == "git" and "remote" in cmd:
            return _fake_completed(cmd, stdout=f"{_GH_SSH}:acme/demo.git\n")
        if cmd[0] == "node" and cmd[1].endswith("queue.mjs"):
            tw_cwds.append(cwd)
            # Assert exact 2 args after script, NEVER --json
            assert cmd[2:] == ["--repo", "acme/demo"]
            return _fake_completed(
                cmd,
                stdout=json.dumps(
                    {
                        "repo": "acme/demo",
                        "coverage": "complete",
                        "rows": [
                            {"number": 7, "title": f"Decide: ship key {secret_tok}", "labels": ["type:decision"], "eligibility": {"eligible": False, "reasons": [], "reviewDue": False}},
                            {"number": 8, "title": "Choose auth provider", "labels": ["needs:owner"], "eligibility": {"eligible": False, "reasons": ["owner-needed"], "reviewDue": False}},
                            {"number": 9, "title": "Blocked on dep", "labels": [], "eligibility": {"eligible": False, "reasons": ["dependency-open:#4"], "reviewDue": False}},
                            {"number": 10, "title": "Waiting on upstream", "labels": [], "eligibility": {"eligible": False, "reasons": ["waiting"], "reviewDue": False}},
                            {"number": 11, "title": "Bad wait metadata", "labels": [], "eligibility": {"eligible": False, "reasons": ["invalid-wait-record"], "reviewDue": False}},
                        ],
                    }
                ),
                returncode=0,
            )
        if cmd[0] == "node" and cmd[1].endswith("issue.mjs") and cmd[2] == "claims":
            tw_cwds.append(cwd)
            return _fake_completed(
                cmd,
                stdout=json.dumps(
                    {
                        "claims": [
                            {"number": 12, "title": "Build feature", "identity": "worker-1", "state": "live", "ageHours": 1},
                            {"number": 13, "title": "Idle worker", "identity": "worker-2", "state": "idle", "ageHours": 2},
                        ],
                        "coverage": {"complete": True},
                    }
                ),
                returncode=0,
            )
        if cmd[0] == "codex":
            return _fake_completed(cmd, stdout="codex-cli 0.177.4\n")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run_exit0)
    state = board.collect_briefing(
        [repo],
        fleet_config_path=fleet_path,
        journal_path=journal_path,
        cache_path=cache_path,
        env=env,
    )
    assert state["mode"] == "quiet"
    assert state["partialCoverage"] is False
    assert state["stale"] is False
    assert state["repos"][0]["tracker"]["mode"] == "track-work"
    assert tw_cwds == [Path(os.path.abspath(os.fspath(repo))), Path(os.path.abspath(os.fspath(repo)))]
    assert not any("report" in c for c in calls), "report --claims-only should not run when claims are live/idle"
    assert any(d.get("issue") == 8 for d in state["decisions"]), "needs:owner / owner-needed should surface as decision"
    blocked_nums = {b.get("issue") for b in state["blocked"]}
    assert {9, 10, 11}.issubset(blocked_nums), f"Real track-work blocked reasons missing: {state['blocked']}"
    md = board.render_markdown(state)
    assert secret_tok not in md
    assert "[REDACTED_GH_TOKEN]" in md
    assert "## Needs Your Decision" in md
    assert "## In Flight" in md
    assert "Build feature" in md

    # Now test exit 6 (partial coverage) + stale claim triggering report --claims-only
    calls.clear()
    tw_cwds.clear()

    def mock_run_exit6_stale(argv, *, timeout, cwd=None):
        cmd = list(argv)
        calls.append(cmd)
        if cmd[0] == "git" and "status" in cmd:
            return _fake_completed(cmd, stdout="## main\n")
        if cmd[0] == "git" and "worktree" in cmd:
            return _fake_completed(cmd, stdout="worktree /r\n")
        if cmd[0] == "git" and "remote" in cmd:
            return _fake_completed(cmd, stdout="https://github.com/acme/demo.git\n")
        if cmd[0] == "node" and cmd[1].endswith("queue.mjs"):
            tw_cwds.append(cwd)
            assert cmd[2:] == ["--repo", "acme/demo"]
            return _fake_completed(
                cmd,
                stdout=json.dumps({"repo": "acme/demo", "coverage": "partial", "rows": []}),
                returncode=6,
            )
        if cmd[0] == "node" and cmd[1].endswith("issue.mjs") and cmd[2] == "claims":
            tw_cwds.append(cwd)
            return _fake_completed(
                cmd,
                stdout=json.dumps(
                    {
                        "claims": [{"number": 15, "title": "Quiet task", "identity": "w-old", "state": "quiet", "ageHours": 30}],
                        "coverage": {"complete": True},
                    }
                ),
                returncode=0,
            )
        if cmd[0] == "node" and cmd[1].endswith("issue.mjs") and cmd[2] == "report":
            tw_cwds.append(cwd)
            assert cmd[2:] == ["report", "--claims-only", "--json", "--repo", "acme/demo"]
            return _fake_completed(
                cmd,
                stdout=json.dumps({"auditScope": "quiet-claims", "claimedButQuiet": [{"number": 15}, {"number": 16, "title": "Silent claim"}]}),
                returncode=0,
            )
        if cmd[0] == "codex":
            return _fake_completed(cmd, stdout="codex-cli 0.177.4\n")
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run_exit6_stale)
    state6 = board.collect_briefing(
        [repo],
        fleet_config_path=fleet_path,
        journal_path=journal_path,
        cache_path=cache_path,
        env=env,
    )
    assert tw_cwds == [Path(os.path.abspath(os.fspath(repo)))] * 3
    assert state6["partialCoverage"] is True
    assert state6["repos"][0]["tracker"]["partialCoverage"] is True
    assert state6["repos"][0]["tracker"]["claimsReport"]["claimedButQuiet"] == [{"number": 15}, {"number": 16, "title": "Silent claim"}]
    assert any("[partial coverage]" in item["title"] for item in state6["attention"])
    assert any("#15]" in item["title"] for item in state6["attention"])
    assert any("#16]" in item["title"] for item in state6["attention"])
    assert {15, 16}.issubset({b.get("issue") for b in state6["blocked"]})
    assert "[partial coverage]" in board.render_markdown(state6)
    snap = tmp_path / "partial.html"
    board.write_snapshot(snap, state6)
    assert "[partial coverage]" in snap.read_text(encoding="utf-8")

    # Malformed JSON from secondary report --claims-only degrades to partialCoverage without failing tracker probe
    def mock_run_bad_report_json(argv, *, timeout, cwd=None):
        cmd = list(argv)
        if cmd[0] == "node" and cmd[1].endswith("queue.mjs"):
            return _fake_completed(cmd, stdout=json.dumps({"repo": "acme/demo", "coverage": "complete", "rows": []}), returncode=0)
        if cmd[0] == "node" and cmd[1].endswith("issue.mjs") and cmd[2] == "report":
            return _fake_completed(cmd, stdout="{not-json", returncode=0)
        return mock_run_exit6_stale(argv, timeout=timeout, cwd=cwd)

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run_bad_report_json)
    state_bad_report = board.collect_briefing(
        [repo],
        fleet_config_path=fleet_path,
        journal_path=journal_path,
        cache_path=cache_path,
        env=env,
    )
    assert state_bad_report["repos"][0]["tracker"]["status"] == "partial"
    assert state_bad_report["partialCoverage"] is True
    assert state_bad_report["repos"][0]["tracker"]["claimsReport"] is None

    # Restore mock_run_exit6_stale for tight budget check
    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run_exit6_stale)

    # When remaining budget is below 2.0s threshold, skip report --claims-only
    calls.clear()
    state_tight = board.collect_briefing(
        [repo],
        fleet_config_path=fleet_path,
        journal_path=journal_path,
        cache_path=cache_path,
        env=env,
        global_timeout=1.5,
        min_stale_report_budget=2.0,
    )
    assert state_tight["partialCoverage"] is True
    assert not any("report" in c for c in calls)


def test_collect_track_work_claims_failure_and_timeout_surface_partial_coverage(
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path = non_tmp_dir
    board = _load_board()
    repo, fleet_path, journal_path, cache_path, _, env = _setup_tw_env(tmp_path)

    def make_mock(claims_behavior: str):
        def _mock(argv, *, timeout, cwd=None):
            cmd = list(argv)
            if cmd[0] == "git" and "remote" in cmd:
                return _fake_completed(cmd, stdout=f"{_GH_SSH}:acme/demo.git\n")
            if cmd[0] == "git":
                return _fake_completed(cmd, stdout="## main\n")
            if cmd[0] == "node" and cmd[1].endswith("queue.mjs"):
                return _fake_completed(
                    cmd,
                    stdout=json.dumps({"repo": "acme/demo", "coverage": "complete", "rows": []}),
                    returncode=0,
                )
            if cmd[0] == "node" and cmd[1].endswith("issue.mjs") and cmd[2] == "claims":
                if claims_behavior == "fail":
                    return _fake_completed(cmd, stderr="rate limit exceeded", returncode=1)
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
            if cmd[0] == "codex":
                return _fake_completed(cmd, stdout="codex-cli 0.177.4\n")
            raise AssertionError(f"Unexpected command: {cmd}")
        return _mock

    # 1. issue.mjs claims non-zero exit must surface partialCoverage + claimsError
    monkeypatch.setattr(board, "_run_readonly_cmd", make_mock("fail"))
    state_fail = board.collect_briefing(
        [repo],
        fleet_config_path=fleet_path,
        journal_path=journal_path,
        cache_path=cache_path,
        env=env,
    )
    tracker_fail = state_fail["repos"][0]["tracker"]
    assert state_fail["partialCoverage"] is True
    assert tracker_fail["status"] == "partial"
    assert tracker_fail["partialCoverage"] is True
    assert tracker_fail["coverage"] != "complete"
    assert "rate limit exceeded" in tracker_fail["claimsError"]
    assert any("[partial coverage]" in item["title"] for item in state_fail["attention"])
    assert "[partial coverage]" in board.render_markdown(state_fail)

    # 2. issue.mjs claims TimeoutExpired must surface partialCoverage + claimsTimedOut
    monkeypatch.setattr(board, "_run_readonly_cmd", make_mock("timeout"))
    state_to = board.collect_briefing(
        [repo],
        fleet_config_path=fleet_path,
        journal_path=journal_path,
        cache_path=cache_path,
        env=env,
    )
    tracker_to = state_to["repos"][0]["tracker"]
    assert state_to["partialCoverage"] is True
    assert tracker_to["status"] == "partial"
    assert tracker_to["partialCoverage"] is True
    assert tracker_to["claimsTimedOut"] is True
    assert any("[partial coverage]" in item["title"] for item in state_to["attention"])
    assert "[partial coverage]" in board.render_markdown(state_to)


def test_collect_cli_json_and_snapshot(
    tmp_path: Path,
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    board = _load_board()
    repo = non_tmp_dir / "cli_repo"
    repo.mkdir()
    snap = tmp_path / "out" / "cli-briefing.html"
    cache_path = tmp_path / "state" / "cache.json"

    def mock_run(argv, *, timeout, cwd=None):
        cmd = list(argv)
        if cmd[0] == "git" and "remote" in cmd:
            return _fake_completed(cmd, stdout="", returncode=2)
        return _fake_completed(cmd, stdout="## main\n")

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run)
    rc = board.main(
        [
            "--collect",
            "--repo-root", str(repo),
            "--fleet-config", str(tmp_path / "missing.json"),
            "--journal", str(tmp_path / "missing.jsonl"),
            "--cache", str(cache_path),
            "--snapshot", str(snap),
            "--format", "json",
        ]
    )
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["repos"][0]["tracker"]["status"] == "no-github-remote"
    assert snap.is_file()
    assert stat.S_IMODE(snap.stat().st_mode) == 0o600
    assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600


def test_collect_generic_gh_fallback_and_no_github_remote(
    tmp_path: Path,
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = _load_board()
    repo_gh = non_tmp_dir / "generic_repo"
    repo_gh.mkdir()
    repo_local = non_tmp_dir / "local_only_repo"
    repo_local.mkdir()

    def mock_run(argv, *, timeout, cwd=None):
        cmd = list(argv)
        if cmd[0] == "git" and str(repo_gh) in cmd:
            if "remote" in cmd:
                return _fake_completed(cmd, stdout=f"ssh://{_GH_SSH}/org/generic.git\n")
            return _fake_completed(cmd, stdout="## main\n")
        if cmd[0] == "git" and str(repo_local) in cmd:
            if "remote" in cmd:
                return _fake_completed(cmd, stdout="", returncode=2)
            return _fake_completed(cmd, stdout="## main\n")
        if cmd[0] == "gh" and cmd[1] == "issue":
            return _fake_completed(cmd, stdout=json.dumps([{"number": 3, "title": "Decide: auth flow"}]))
        if cmd[0] == "gh" and cmd[1] == "pr":
            return _fake_completed(cmd, stdout=json.dumps([{"number": 4, "title": "Add auth", "isDraft": False}]))
        raise AssertionError(f"Unexpected command: {cmd}")

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run)
    state = board.collect_briefing(
        [repo_gh, repo_local],
        fleet_config_path=tmp_path / "missing_fleet.json",
        journal_path=tmp_path / "missing_journal.jsonl",
        cache_path=tmp_path / "state" / "cache.json",
    )
    assert state["repos"][0]["tracker"]["mode"] == "github"
    assert len(state["repos"][0]["tracker"]["issues"]) == 1
    assert len(state["repos"][0]["tracker"]["prs"]) == 1
    assert state["repos"][1]["tracker"]["status"] == "no-github-remote"
    assert state["stale"] is False


def test_collect_global_timeout_merges_display_only_stale_cache(
    tmp_path: Path,
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = _load_board()
    repo = non_tmp_dir / "slow_repo"
    repo.mkdir()
    cache_path = tmp_path / "state" / "briefing-cache.json"
    cache_path.parent.mkdir(parents=True, mode=0o700)
    cache_path.write_text(
        json.dumps(
            {
                "updatedAt": "2026-12-13T09:00:00Z",
                "repos": {
                    str(repo.resolve()): {
                        "repoRoot": str(repo.resolve()),
                        "name": "slow_repo",
                        "repoSlug": "acme/slow",
                        "git": {"status": "ok", "branch": "main", "dirtyCount": 0},
                        "tracker": {"status": "ok", "mode": "github", "issues": [], "prs": [{"number": 99, "title": "Cached PR"}]},
                    }
                },
                "providers": {},
            }
        ),
        encoding="utf-8",
    )
    os.chmod(cache_path, 0o600)

    def slow_run(argv, *, timeout, cwd=None):
        time.sleep(1.5)
        return _fake_completed(list(argv), stdout="")

    monkeypatch.setattr(board, "_run_readonly_cmd", slow_run)
    t0 = time.monotonic()
    state = board.collect_briefing(
        [repo],
        fleet_config_path=tmp_path / "none.json",
        journal_path=tmp_path / "none.jsonl",
        cache_path=cache_path,
        global_timeout=0.25,
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0, f"Global ceiling failed to return promptly: {elapsed:.2f}s"
    assert state["stale"] is True
    assert state["repos"][0]["stale"] is True
    assert state["repos"][0]["displayOnly"] is True
    assert any("[stale]" in item["title"] for item in state["attention"])
    md = board.render_markdown(state)
    assert "[stale]" in md
    assert "Cached PR" in md


def test_native_probes_inactive_status_parity_and_rate_limits(
    tmp_path: Path,
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = _load_board()
    journal = _load_journal()
    jpath = tmp_path / "journal.jsonl"
    journal.append_event("wait", {"repo": "o/r", "issue": 1, "who": "a", "ends_when": "ci"}, journal_path=jpath)
    journal.append_event("wait", {"repo": "o/r", "issue": 1, "who": "a", "status": "resolved"}, journal_path=jpath)
    journal.append_event("session_pointer", {"repo": "o/r", "host": "local", "provider": "codex", "session_id": "s1"}, journal_path=jpath)
    journal.append_event("session_pointer", {"repo": "o/r", "host": "local", "provider": "codex", "session_id": "s1", "status": "cancelled"}, journal_path=jpath)
    journal.append_event("rate_limit", {"provider": "claude", "status_code": 429, "backoff_until": "2026-12-29T20:00:00Z"}, journal_path=jpath)
    jinfo = board._probe_journal(jpath)
    assert jinfo["waits"] == []
    assert jinfo["sessionPointers"] == []
    assert len(jinfo["rateLimits"]) == 1

    calls: list[list[str]] = []

    def mock_run(argv, *, timeout, cwd=None):
        cmd = list(argv)
        calls.append(cmd)
        if cmd == ["claude", "agents", "--json"]:
            return _fake_completed(cmd, stdout='[{"id": "s1"}, {"id": "s2"}]')
        if cmd == ["grok", "--version"]:
            return _fake_completed(cmd, stdout="grok 1.0.13\n")
        if cmd == ["agy", "usage"]:
            return _fake_completed(cmd, stdout="Gemini Models\t87%\n")
        raise AssertionError(f"Unexpected cmd: {cmd}")

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run)
    deadline = time.monotonic() + 5.0
    c_res = board._probe_native_provider("claude", {"enabled": True, "binary": "claude"}, deadline)
    assert c_res["status"] == "ok" and c_res["summary"] == "2 active session(s)"
    g_res = board._probe_native_provider("grok", {"enabled": True, "binary": "grok"}, deadline)
    assert g_res["status"] == "ok" and "grok 1.0.13" in g_res["summary"]
    a_res = board._probe_native_provider("agy", {"enabled": True, "binary": "agy"}, deadline)
    assert a_res["status"] == "ok"
    u_res = board._probe_native_provider("unknown-cli", {"enabled": True, "binary": "unknown-cli"}, deadline)
    assert u_res["status"] == "unsupported"

    # Rate limits render under Provider Headroom (not Blocked / Red).
    state = board.collect_briefing(
        [non_tmp_dir],
        fleet_config_path=tmp_path / "missing.json",
        journal_path=jpath,
        cache_path=tmp_path / "cache.json",
    )
    assert state["blocked"] == [] or not any("Rate limit" in b.get("title", "") for b in state["blocked"])
    md = board.render_markdown(state)
    headroom_part = md.split("## Provider Headroom", 1)[1]
    assert "Rate limit 429 on claude" in headroom_part


def test_probe_repo_hardening_and_scrub_before_slice(
    tmp_path: Path,
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = _load_board()
    fake_home = non_tmp_dir / "home"
    chief_repo = fake_home / ".config" / "skills-ii" / "evil-repo"
    chief_repo.mkdir(parents=True)
    env = {"HOME": str(fake_home), "TMPDIR": str(tmp_path)}

    res_chief = board._probe_repo(chief_repo, {}, time.monotonic() + 5.0, env, [chief_repo])
    assert res_chief["git"]["status"] == "error"
    assert "Chief-writable" in res_chief["git"]["error"]

    # /tmp and TMPDIR repo roots rejected, and ~/ expands against HOME rather than <cwd>/~/.
    called_probe: list[list[str]] = []

    def _boom_run(argv, *, timeout, cwd=None):
        called_probe.append(list(argv))
        raise AssertionError(f"_run_readonly_cmd should not be invoked for rejected repo root: {argv}")

    monkeypatch.setattr(board, "_run_readonly_cmd", _boom_run)
    res_tmp = board._probe_repo(tmp_path, {}, time.monotonic() + 5.0, env, [tmp_path])
    assert res_tmp["git"]["status"] == "error" and "untrusted or Chief-writable" in res_tmp["git"]["error"]
    res_other = board._probe_repo(Path("~nobody/repo"), {}, time.monotonic() + 5.0, env, [])
    assert res_other["git"]["status"] == "error" and "tilde" in res_other["git"]["error"]

    real_repo = non_tmp_dir / "real_repo"
    real_repo.mkdir()
    sym_repo = non_tmp_dir / "sym_repo"
    sym_repo.symlink_to(real_repo)
    res_sym = board._probe_repo(sym_repo, {}, time.monotonic() + 5.0, env, [sym_repo])
    assert res_sym["git"]["status"] == "error" and "symlinked" in res_sym["git"]["error"]
    assert called_probe == []

    monkeypatch.undo()
    tilde_repo = fake_home / "tilde_repo"
    tilde_repo.mkdir()
    res_tilde = board._probe_repo(Path("~/tilde_repo"), {}, time.monotonic() + 5.0, env, [tilde_repo])
    assert res_tilde["repoRoot"] == str(tilde_repo.resolve())

    seen_argvs: list[list[str]] = []
    secret_tok = "sk-" + ("A" * 32)

    def mock_run(argv, *, timeout, cwd=None):
        cmd = list(argv)
        seen_argvs.append(cmd)
        if cmd[0] == "git":
            return _fake_completed(cmd, stdout="## main\n")
        return _fake_completed(cmd, returncode=1, stderr=f"failed token={secret_tok}" + ("x" * 300))

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_run)
    board._probe_repo(real_repo, {}, time.monotonic() + 5.0, env, [real_repo])
    assert len(seen_argvs) == 3
    for argv in seen_argvs:
        assert argv[:5] == ["git", "-C", str(real_repo), "-c", "core.fsmonitor=false"]
        assert "core.hooksPath=/dev/null" in argv

    prov = board._probe_native_provider("codex", {"enabled": True, "binary": "codex"}, time.monotonic() + 5.0, env=env)
    assert prov["status"] == "error"
    assert secret_tok not in prov.get("error", "")
    assert "REDACTED" in prov.get("error", "")

    # Iteration 7: XDG_* validation/expansion on default_*_path and whitespace-only HOME fallback.
    assert board.default_fleet_config_path({"HOME": str(fake_home), "XDG_CONFIG_HOME": "   "}) == fake_home / ".config" / "skills-ii" / "fleet.json"
    assert board.default_journal_path({"HOME": str(fake_home), "XDG_STATE_HOME": "rel/state"}) == fake_home / ".local" / "state" / "skills-ii" / "chief-journal.jsonl"
    assert board.default_cache_path({"HOME": str(fake_home), "XDG_STATE_HOME": "~/custom-state"}) == fake_home / "custom-state" / "skills-ii" / "briefing-cache.json"
    assert board.default_fleet_config_path({"HOME": str(fake_home), "XDG_CONFIG_HOME": "~otheruser/cfg"}) == fake_home / ".config" / "skills-ii" / "fleet.json"
    ws_roots = board._chief_writable_roots({"HOME": "   "})
    assert all(not r.startswith(" ") for r in ws_roots)

    # Iteration 8: leading '//' normalization parity and _validated_home inside validate_track_work_skill_dir.
    assert board._norm_path("//opt/homebrew") == "/opt/homebrew"
    assert board.default_cache_path({"HOME": "/", "XDG_STATE_HOME": "~/custom-state"}) == Path("/custom-state/skills-ii/briefing-cache.json")
    root_writable = board._chief_writable_roots({"HOME": "/"})
    assert "/.config/skills-ii" in root_writable
    assert all(not r.startswith("//") for r in root_writable)
    for bad_home in (f"{fake_home}\x00", f"/tmp/../{fake_home.name}"):
        with pytest.raises(ValueError, match="outside trusted allowlist|does not exist") as exc_info:
            board.validate_track_work_skill_dir("~/.agents/skills/nonexistent-tw-iter8", env={"HOME": bad_home})
        assert f"/{fake_home.name}/.agents" not in str(exc_info.value)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", "relative/bad")
        assert board._validated_home(os.environ).startswith("/")
        assert "relative/bad" not in board._validated_home(os.environ)

    # R1 Cold-Review Regressions:
    # 1. Non-zero git status exits early without calling tracker CLIs and stores redacted git["error"].
    tracker_calls: list[list[str]] = []

    def mock_git_status_fail(argv, *, timeout, cwd=None):
        cmd = list(argv)
        if cmd[0] == "git" and "status" in cmd:
            return _fake_completed(cmd, returncode=128, stderr=f"fatal: dubious ownership token={secret_tok}")
        if cmd[0] == "git" and "remote" in cmd:
            return _fake_completed(cmd, stdout=f"{_GH_SSH}:acme/demo.git\n")
        if cmd[0] == "git":
            return _fake_completed(cmd, stdout="")
        tracker_calls.append(cmd)
        return _fake_completed(cmd, stdout="{}")

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_git_status_fail)
    fail_res = board._probe_repo(real_repo, {}, time.monotonic() + 5.0, env, [real_repo])
    assert fail_res["git"]["status"] == "error"
    assert secret_tok not in fail_res["git"].get("error", "")
    assert "[REDACTED_API_KEY]" in fail_res["git"].get("error", "")
    assert fail_res["tracker"]["status"] == "skipped"
    assert tracker_calls == []

    # 2. validate_track_work_skill_dir rejects POSIX literal backslashes.
    bs_tw = fake_home / r".agents\skills" / "track-work"
    (bs_tw / "scripts").mkdir(parents=True)
    (bs_tw / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (bs_tw / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    with pytest.raises(ValueError, match="backslash"):
        board.validate_track_work_skill_dir(str(bs_tw), env=env)

    # 3. Non-dict JSON from issue.mjs claims --json degrades cleanly to partialCoverage without crashing.
    tw_real = fake_home / ".agents" / "skills" / "track-work"
    (tw_real / "scripts").mkdir(parents=True)
    (tw_real / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (tw_real / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    def mock_claims_list(argv, *, timeout, cwd=None):
        cmd = list(argv)
        if cmd[1].endswith("queue.mjs"):
            return _fake_completed(cmd, stdout=json.dumps({"coverage": "complete", "rows": []}))
        return _fake_completed(cmd, stdout="[]")

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_claims_list)
    tw_res = board._probe_track_work_tracker(
        real_repo,
        "acme/demo",
        {"nodeBinary": "node"},
        (tw_real, tw_real / "scripts" / "queue.mjs", tw_real / "scripts" / "issue.mjs"),
        time.monotonic() + 5.0,
        time.monotonic() + 8.0,
        env,
        [real_repo],
        2.0,
    )
    assert tw_res["partialCoverage"] is True
    assert "JSON object" in tw_res.get("claimsError", "")

    # Empty queue.mjs stdout on exit 0 marks partialCoverage=True with queueError="empty queue output".
    def mock_empty_queue(argv, *, timeout, cwd=None):
        cmd = list(argv)
        if cmd[1].endswith("queue.mjs"):
            return _fake_completed(cmd, stdout="   \n")
        return _fake_completed(cmd, stdout=json.dumps({"claims": []}))

    monkeypatch.setattr(board, "_run_readonly_cmd", mock_empty_queue)
    tw_empty = board._probe_track_work_tracker(
        real_repo, "acme/demo", {"nodeBinary": "node"},
        (tw_real, tw_real / "scripts" / "queue.mjs", tw_real / "scripts" / "issue.mjs"),
        time.monotonic() + 5.0, time.monotonic() + 8.0, env, [real_repo], 2.0,
    )
    assert tw_empty["partialCoverage"] is True and tw_empty.get("queueError") == "empty queue output"

    # _scrubbed_probe_env scrubs GIT_*/shell/preload vars and disables replace objects.
    with pytest.MonkeyPatch.context() as mp:
        for k in ("GIT_DIR", "GIT_EXEC_PATH", "PYTHONPATH", "BASH_ENV"):
            mp.setenv(k, "poison")
        penv = board._scrubbed_probe_env()
        for k in ("GIT_DIR", "GIT_EXEC_PATH", "PYTHONPATH", "BASH_ENV"):
            assert k not in penv
        assert penv.get("GIT_NO_REPLACE_OBJECTS") == "1"


def test_v104_briefing_error_surfacing_github_items_and_html_cards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board = _load_board()
    assert board._proc_error_text(_fake_completed(["git"], returncode=1, stdout="", stderr="")) == "exit 1"

    # Cross-repo track-work isolation: repo_b's vendored track-work rejected when probing repo_a.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    env = {"HOME": str(fake_home), "TMPDIR": str(tmp_path)}
    nt_base = Path(__file__).resolve().parents[3] / ".pytest_cache" / f"bb_v104_{os.getpid()}"
    if nt_base.exists():
        import shutil as _shutil
        _shutil.rmtree(nt_base)
    repo_a = nt_base / "repo_a"
    repo_b = nt_base / "repo_b"
    repo_a.mkdir(parents=True)
    tw_b = repo_b / ".agents" / "skills" / "track-work"
    (tw_b / "scripts").mkdir(parents=True)
    (tw_b / "scripts" / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (tw_b / "scripts" / "issue.mjs").write_text("// i\n", encoding="utf-8")
    try:
        with pytest.raises(ValueError):
            board.validate_track_work_skill_dir(str(tw_b), repo_roots=[repo_a], env=env)

        # GitHub mode: gh pr list failure -> partialCoverage + prsError; healthy run surfaces failing checks,
        # CHANGES_REQUESTED, [draft], and decision labels.
        def mock_pr_fail(argv, *, timeout, cwd=None):
            cmd = list(argv)
            if cmd[0] == "git" and "status" in cmd:
                return _fake_completed(cmd, stdout="## main\n")
            if cmd[0] == "git" and "worktree" in cmd:
                return _fake_completed(cmd, stdout="")
            if cmd[0] == "git" and "get-url" in cmd:
                return _fake_completed(cmd, stdout="https://github.com/acme/demo.git\n")
            if cmd[0] == "gh" and cmd[1] == "issue":
                return _fake_completed(cmd, stdout=json.dumps([{"number": 7, "title": "Need decision\nline2", "labels": [{"name": "needs:owner"}]}]))
            if cmd[0] == "gh" and cmd[1] == "pr":
                return _fake_completed(cmd, returncode=1, stderr="gh rate limited")
            return _fake_completed(cmd, stdout="")

        monkeypatch.setattr(board, "_run_readonly_cmd", mock_pr_fail)
        bad_fleet = tmp_path / "bad_fleet.json"
        bad_fleet.write_text("{broken json", encoding="utf-8")
        (repo_a / ".agents").mkdir()
        (repo_a / ".agents" / "orchestration.json").write_text("{bad orch", encoding="utf-8")

        state = board.collect_briefing(
            repo_roots=[repo_a],
            fleet_config_path=bad_fleet,
            journal_path=tmp_path / "j.jsonl",
            cache_path=tmp_path / "cache.json",
            env=env,
        )
        assert state.get("fleetError")
        assert state.get("partialCoverage") is True
        assert state["repos"][0]["tracker"].get("orchestrationWarning")
        assert state["repos"][0]["tracker"].get("prsError") == "gh rate limited"
        md = board.render_markdown(state)
        assert "Blocked / Red" in md and "In Flight" in md
        assert "line2" in md and "\nline2" not in md

        # GitHub healthy PR with CHANGES_REQUESTED + failing check + draft surfaces cleanly.
        def mock_pr_ok(argv, *, timeout, cwd=None):
            cmd = list(argv)
            if cmd[0] == "git" and "status" in cmd:
                return _fake_completed(cmd, stdout="## main\n")
            if cmd[0] == "git" and "worktree" in cmd:
                return _fake_completed(cmd, stdout="")
            if cmd[0] == "git" and "get-url" in cmd:
                return _fake_completed(cmd, stdout="https://github.com/acme/demo.git\n")
            if cmd[0] == "gh" and cmd[1] == "issue":
                return _fake_completed(cmd, stdout=json.dumps([]))
            if cmd[0] == "gh" and cmd[1] == "pr":
                return _fake_completed(
                    cmd,
                    stdout=json.dumps([
                        {
                            "number": 42,
                            "title": "Fix bug",
                            "isDraft": True,
                            "reviewDecision": "CHANGES_REQUESTED",
                            "statusCheckRollup": [{"conclusion": "FAILURE"}],
                        }
                    ]),
                )
            return _fake_completed(cmd, stdout="")

        monkeypatch.setattr(board, "_run_readonly_cmd", mock_pr_ok)
        (repo_a / ".agents" / "orchestration.json").write_text(json.dumps({"tracker": {"kind": "github"}}), encoding="utf-8")
        good_fleet = tmp_path / "good_fleet.json"
        good_fleet.write_text(json.dumps({"providers": {}}), encoding="utf-8")
        good_fleet.chmod(0o600)
        state_ok = board.collect_briefing(
            repo_roots=[repo_a],
            fleet_config_path=good_fleet,
            journal_path=tmp_path / "j2.jsonl",
            cache_path=tmp_path / "cache2.json",
            env=env,
        )
        md_ok = board.render_markdown(state_ok)
        assert "[draft]" in md_ok
        assert any("failing CI, changes requested" in str(item.get("title", "")) for item in state_ok.get("blocked", []))

        # claimsError + claimsTimedOut + concurrent issuesError/prsError all surface together in attention detail.
        att: list[dict] = []
        board._collect_repo_briefing_items(
            {
                "name": "demo",
                "git": {"status": "ok"},
                "tracker": {
                    "mode": "track-work",
                    "status": "partial",
                    "partialCoverage": True,
                    "queueError": "queue boom",
                    "claimsError": "claims boom",
                    "claimsTimedOut": True,
                },
            },
            att, [], [], [],
        )
        assert any(
            "queue boom" in str(item.get("detail", ""))
            and "claims boom" in str(item.get("detail", ""))
            and "claims probe timed out" in str(item.get("detail", ""))
            for item in att
        )

        # GitHub non-list issues JSON sets partialCoverage=True and issuesError alongside prsError.
        def mock_issues_bad_and_pr_fail(argv, *, timeout, cwd=None):
            cmd = list(argv)
            if cmd[0] == "gh" and cmd[1] == "issue":
                return _fake_completed(cmd, stdout="{}")
            if cmd[0] == "gh" and cmd[1] == "pr":
                return _fake_completed(cmd, returncode=1, stderr="pr down")
            return _fake_completed(cmd, stdout="")

        monkeypatch.setattr(board, "_run_readonly_cmd", mock_issues_bad_and_pr_fail)
        gh_both = board._probe_github_tracker("acme/demo", time.monotonic() + 5.0, None)
        assert gh_both["partialCoverage"] is True
        assert "JSON array" in gh_both.get("issuesError", "")
        assert gh_both.get("prsError") == "pr down"
        att_gh: list[dict] = []
        board._collect_repo_briefing_items({"name": "demo", "git": {"status": "ok"}, "tracker": gh_both}, att_gh, [], [], [])
        assert any("JSON array" in str(item.get("detail", "")) and "pr down" in str(item.get("detail", "")) for item in att_gh)

        # render_markdown flattens newlines in mode, generatedAt, issue, pr, and cap.
        nl_md = board.render_markdown({
            "mode": "attended\nINJECT_MODE",
            "generatedAt": "2026-01-01\nINJECT_GEN",
            "decisions": [{"repo": "a/b", "issue": "1\nINJECT_ISS", "title": "t"}],
            "inFlight": [{"repo": "a/b", "pr": "2\nINJECT_PR", "title": "p"}],
            "quotas": {"claude": {"cap": "3\nINJECT_CAP", "summary": "ok"}},
        })
        for needle in ("\nINJECT_MODE", "\nINJECT_GEN", "\nINJECT_ISS", "\nINJECT_PR", "\nINJECT_CAP"):
            assert needle not in nl_md, f"Unflattened newline leaked: {needle!r}"

        # HTML template renders Blocked / Red & In Flight cards with zero 'unsafe-inline' in CSP.
        html_out = board.render_html(state_ok)
        assert "Blocked / Red" in html_out and "In Flight" in html_out
        assert "'unsafe-inline'" not in html_out

        # Journal timeout/ok/error preserve default schema keys without leaking timed_out=True.
        import threading as _threading
        default_keys = ("decisions", "waits", "sessionPointers", "rateLimits", "relaunches")
        monkeypatch.setattr(board, "_probe_repo", lambda *_a, **_kw: {"repoRoot": str(repo_a), "name": "repo_a", "git": {"status": "ok"}, "tracker": {"status": "ok", "mode": "none"}})

        release = _threading.Event()
        def slow_journal(_jpath):
            release.wait(timeout=2.0)
            return {"status": "ok", "mode": "unattended"}

        monkeypatch.setattr(board, "_probe_journal", slow_journal)
        try:
            j_to, _, _ = board._run_parallel_probes(
                [repo_a], {}, tmp_path / "journal.jsonl", time.monotonic() + 0.05, env, min_stale_report_budget=0.01
            )
        finally:
            release.set()
        assert j_to["status"] == "timed_out" and j_to["timed_out"] is True
        assert j_to["mode"] == "attended"
        for key in default_keys:
            assert j_to[key] == []

        monkeypatch.setattr(board, "_probe_journal", lambda _jp: {"status": "ok", "mode": "unattended"})
        j_ok, _, _ = board._run_parallel_probes(
            [repo_a], {}, tmp_path / "journal.jsonl", time.monotonic() + 2.0, env, min_stale_report_budget=0.01
        )
        assert j_ok["status"] == "ok" and j_ok.get("timed_out") is not True
        assert j_ok["mode"] == "unattended"
        for key in default_keys:
            assert j_ok[key] == []

        def boom_journal(_jp):
            raise RuntimeError("journal boom")

        monkeypatch.setattr(board, "_probe_journal", boom_journal)
        j_err, _, _ = board._run_parallel_probes(
            [repo_a], {}, tmp_path / "journal.jsonl", time.monotonic() + 2.0, env, min_stale_report_budget=0.01
        )
        assert j_err["status"] == "error" and j_err.get("timed_out") is not True
        assert j_err["mode"] == "attended" and "journal boom" in j_err.get("error", "")
        for key in default_keys:
            assert j_err[key] == []
    finally:
        import shutil as _shutil
        _shutil.rmtree(nt_base, ignore_errors=True)
