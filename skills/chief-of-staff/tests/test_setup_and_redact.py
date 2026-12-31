from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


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


def _load_module(name: str, filename: str):
    path = SCRIPTS_DIR / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_scrub_data_preserves_valid_json_with_quotes_and_redacts_all_shapes() -> None:
    redact = _load_module("chief_of_staff_redact_test", "redact.py")

    ghs = "ghs_" + ("1" * 25)
    gh_pat = "github_pat_" + ("a" * 25)
    sk_ant = "sk-ant-api03-" + ("a" * 24)
    sk_proj = "sk-proj-" + ("b" * 24)
    sk_generic = "sk-" + ("z" * 24)
    akia = "AKIA" + ("0" * 16)
    aiza = "AIza" + ("B" * 35)
    ya29 = "ya29." + ("c" * 20)
    bearer_val = "tok_" * 4
    db_pass = "p123"
    db_scheme = "post" + "gres://"
    db_url = f"{db_scheme}u:{db_pass}@db/x"
    cookie_val = "sess_" + ("z" * 12)
    set_cookie_val = "sid_" + ("w" * 12)
    x_api_key_val = "xkey_" + ("k" * 12)
    cf_jwt = "jwt_" + ("q" * 20)
    inline_tok = "tokval_" + ("t" * 12)
    pem_line = "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA1234\n-----END " + "RSA PRIVATE KEY-----"

    payload = {
        "Cookie": cookie_val,
        "Cf-Access-Jwt-Assertion": cf_jwt,
        "api_key": 'val"with"quotes',
        "safe_slug": "risk-waiver-not-exclusivity",
        "tokens": [ghs, gh_pat, sk_ant, sk_proj, sk_generic, akia, aiza, ya29],
        "nested": {
            "bearer": f"Bearer {bearer_val}",
            "db": db_url,
            "headers": (
                f"Cookie: {cookie_val}\n"
                f"Set-Cookie: {set_cookie_val}\n"
                f"X-Api-Key: {x_api_key_val}\n"
                f"Cf-Access-Jwt-Assertion: {cf_jwt}\n"
                "Authorization: Basic dXNlcjpwYXNz"
            ),
            "inline_json": f'{{"api_key": "val\\"with\\"quotes", "token": "{inline_tok}", "keep": "ok"}}',
            "pem": pem_line,
        },
    }

    scrubbed = redact.scrub_data(payload)
    encoded = json.dumps(scrubbed)
    decoded = json.loads(encoded)

    assert decoded["Cookie"] == "[REDACTED]"
    assert decoded["Cf-Access-Jwt-Assertion"] == "[REDACTED]"
    assert decoded["api_key"] == "[REDACTED]"
    assert decoded["safe_slug"] == "risk-waiver-not-exclusivity"

    for secret in (
        ghs,
        gh_pat,
        sk_ant,
        sk_proj,
        sk_generic,
        akia,
        aiza,
        ya29,
        bearer_val,
        db_pass,
        cookie_val,
        set_cookie_val,
        x_api_key_val,
        cf_jwt,
        inline_tok,
        "dXNlcjpwYXNz",
        'val"with"quotes',
        "MIIEpAIBAAKCAQEA1234",
    ):
        assert secret not in encoded

    assert f"{db_scheme}u:[REDACTED]@db/x" in decoded["nested"]["db"]
    assert "Bearer [REDACTED]" in decoded["nested"]["bearer"]
    assert "Set-Cookie: [REDACTED]" in decoded["nested"]["headers"]
    assert "X-Api-Key: [REDACTED]" in decoded["nested"]["headers"]
    assert "[REDACTED_PRIVATE_KEY]" in decoded["nested"]["pem"]
    inner = json.loads(decoded["nested"]["inline_json"])
    assert inner == {"api_key": "[REDACTED]", "token": "[REDACTED]", "keep": "ok"}

    # Header and Bearer patterns must not cross newlines
    cookie_nl = redact.scrub_secrets("Cookie:\nHost: example.com")
    assert "Host: example.com" in cookie_nl
    bearer_nl = redact.scrub_secrets("Bearer\nNextLineValue")
    assert bearer_nl == "Bearer\nNextLineValue"


def test_truncated_pem_and_redos_bound() -> None:
    redact = _load_module("chief_of_staff_redact_test", "redact.py")

    hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
    end_hdr = "-----END " + "RSA PRIVATE KEY-----"
    truncated = f"{hdr}\nMIIEpAIBAAKCAQEA1234567890abcdef"
    assert redact.scrub_secrets(truncated) == "[REDACTED_PRIVATE_KEY]"

    escaped_pem_json = '{"stdout": "' + hdr + '\\nMIIEpAIBAAKCAQEA1234\\n' + end_hdr + '"}'
    scrubbed_pem_json = redact.scrub_secrets(escaped_pem_json)
    assert "MIIEpAIBAAKCAQEA1234" not in scrubbed_pem_json
    assert json.loads(scrubbed_pem_json) == {"stdout": "[REDACTED_PRIVATE_KEY]"}

    escaped_crlf_pem_json = '{"stdout": "' + hdr + '\\r\\nMIIEpAIBAAKCAQEA5678\\r\\n' + end_hdr + '"}'
    scrubbed_crlf_json = redact.scrub_secrets(escaped_crlf_pem_json)
    assert "MIIEpAIBAAKCAQEA5678" not in scrubbed_crlf_json
    assert json.loads(scrubbed_crlf_json) == {"stdout": "[REDACTED_PRIVATE_KEY]"}

    big = (hdr + "\n" + ("A" * 1000) + "\n") * 2000
    t0 = time.monotonic()
    result = redact.scrub_secrets(big)
    elapsed = time.monotonic() - t0

    assert elapsed < 0.5, f"scrub_secrets took {elapsed:.3f}s on 2MB PEM input"
    assert "AAAA" not in result
    assert "[REDACTED_PRIVATE_KEY]" in result

    url_run = ("A" * 2_000_000) + " http://localhost:8080/test"
    t1 = time.monotonic()
    url_res = redact.scrub_secrets(url_run)
    url_elapsed = time.monotonic() - t1
    assert url_elapsed < 0.5, f"scrub_secrets took {url_elapsed:.3f}s on 2MB URL run"
    assert url_res.endswith(" http://localhost:8080/test")

    url_at_run = ("A" * 2_000_000) + " http://localhost:8080/test @"
    t2 = time.monotonic()
    url_at_res = redact.scrub_secrets(url_at_run)
    url_at_elapsed = time.monotonic() - t2
    assert url_at_elapsed < 0.5, f"scrub_secrets took {url_at_elapsed:.3f}s on 2MB URL+@ run"
    assert url_at_res.endswith(" http://localhost:8080/test @")

    unclosed_json_run = '"api_key": "' + ("x" * 2_000_000)
    t3 = time.monotonic()
    json_res = redact.scrub_secrets(unclosed_json_run)
    json_elapsed = time.monotonic() - t3
    assert json_elapsed < 0.5, f"scrub_secrets took {json_elapsed:.3f}s on 2MB unclosed JSON run"
    assert json_res == unclosed_json_run


def test_safe_atomic_write_0600_and_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    redact = _load_module("chief_of_staff_redact_test", "redact.py")

    cfg_dir = tmp_path / "private_cfg"
    target = cfg_dir / "fleet.json"
    redact.safe_atomic_write_0600(target, '{"ok": true}\n')

    assert stat.S_IMODE(cfg_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_text(encoding="utf-8") == '{"ok": true}\n'

    # Atomic overwrite preserves 0600
    redact.safe_atomic_write_0600(target, '{"ok": "updated"}\n')
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert target.read_text(encoding="utf-8") == '{"ok": "updated"}\n'

    # Refuse symlink target (including dangling)
    real_file = tmp_path / "real.txt"
    real_file.write_text("x", encoding="utf-8")
    sym_target = tmp_path / "sym_target.json"
    sym_target.symlink_to(real_file)
    with pytest.raises(ValueError, match="symlink"):
        redact.safe_atomic_write_0600(sym_target, "{}")

    dangling_target = tmp_path / "dangling_target.json"
    dangling_target.symlink_to(tmp_path / "does_not_exist.json")
    with pytest.raises(ValueError, match="symlink"):
        redact.safe_atomic_write_0600(dangling_target, "{}")

    # Refuse symlinked parent directory
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir()
    sym_dir = tmp_path / "sym_dir"
    sym_dir.symlink_to(real_dir)
    with pytest.raises(ValueError, match="symlink"):
        redact.safe_atomic_write_0600(sym_dir / "child.json", "{}")

    # ensure_private_dir directly: creates 0700 dir and rejects symlink target & symlinked ancestor
    direct_dir = tmp_path / "direct_private" / "nested"
    redact.ensure_private_dir(direct_dir)
    assert stat.S_IMODE(direct_dir.stat().st_mode) == 0o700
    with pytest.raises(ValueError, match="symlink"):
        redact.ensure_private_dir(sym_dir)
    with pytest.raises(ValueError, match="symlink"):
        redact.ensure_private_dir(sym_dir / "sub" / "leaf")

    # CLI scrubs stdin -> stdout
    ghs = "ghs_" + ("9" * 24)
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"token={ghs} slug=risk-waiver-not-exclusivity\n"))
    rc = redact.main([])
    assert rc == 0
    out = capsys.readouterr().out
    assert ghs not in out
    assert "[REDACTED_GH_TOKEN]" in out
    assert "risk-waiver-not-exclusivity" in out


def test_setup_init_rejects_symlinks_and_preserves_existing_customizations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_init = _load_module("chief_of_staff_setup_init_test", "setup_init.py")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert setup_init.default_fleet_config_path() == tmp_path / "xdg" / "skills-ii" / "fleet.json"
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert setup_init.default_fleet_config_path() == Path.home() / ".config" / "skills-ii" / "fleet.json"

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    cfg_dir = tmp_path / "user_cfg"
    user_cfg = cfg_dir / "fleet.json"

    # Isolate PATH in a non-tmp dir so hardened detect_providers() accepts the fake launcher.
    non_tmp_root = Path(__file__).resolve().parents[3] / ".pytest_cache" / f"setup_init_{os.getpid()}_1"
    fake_bin = non_tmp_root / "bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    codex_bin = fake_bin / "codex"
    codex_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    codex_bin.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin))
    import shutil as _shutil
    try:
        summary = setup_init.initialize_setup(
            repo_root=repo_dir,
            fleet_config_path=user_cfg,
            extra_bin_dirs=[],
        )
        assert summary["status"] == "ok"
        orch_path = repo_dir / ".agents" / "orchestration.json"
        assert orch_path.is_file()
        assert stat.S_IMODE(orch_path.stat().st_mode) == 0o644
        orch = json.loads(orch_path.read_text(encoding="utf-8"))
        assert orch["schemaVersion"] == 1
        assert orch["mode"] == "auto"
        assert orch["runtime"]["commandPrefix"] == []
        assert isinstance(orch["runtime"]["commandPrefix"], list)
        for cmd_val in (
            orch["tracker"]["readyCommand"],
            orch["tracker"]["claimCommand"],
            orch["tracker"]["closeCommand"],
            orch["review"]["policyCommand"],
            orch["merge"]["publishCommand"],
        ):
            assert cmd_val is None or isinstance(cmd_val, list)
        assert orch["overlayPath"] == ".agents/orchestration-overlay.md"
        assert stat.S_IMODE(cfg_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(user_cfg.stat().st_mode) == 0o600
        fleet = json.loads(user_cfg.read_text(encoding="utf-8"))
        assert fleet["schemaVersion"] == 1
        assert fleet["observabilityRemoteSinkCommand"] is None
        assert set(fleet["providers"]) == {"codex", "claude", "agy"}
        assert fleet["providers"]["codex"]["enabled"] is True
        assert fleet["providers"]["codex"]["binary"] == str(codex_bin.absolute())
        assert isinstance(fleet["providers"]["codex"]["workerCap"], int)
        assert fleet["providers"]["claude"]["enabled"] is False
        assert fleet["providers"]["claude"]["binary"] == "claude"
        assert fleet["providers"]["agy"]["enabled"] is False
        assert fleet["providers"]["agy"]["binary"] == "agy"

        # Customize fleet.json & loosen permissions, customize orchestration.json, then re-run
        fleet["providers"]["codex"]["binary"] = str(tmp_path / "custom-provider")
        fleet["providers"]["codex"]["enabled"] = False
        fleet["providers"]["codex"]["workerCap"] = 9
        fleet["observabilityRemoteSinkCommand"] = ["ssh", "desk", "ingest"]
        user_cfg.write_text(json.dumps(fleet, indent=2) + "\n", encoding="utf-8")
        os.chmod(user_cfg, 0o644)

        orch["tracker"]["readyCommand"] = ["gh", "issue", "list"]
        orch_path.write_text(json.dumps(orch, indent=2) + "\n", encoding="utf-8")

        setup_init.initialize_setup(
            repo_root=repo_dir,
            fleet_config_path=user_cfg,
            extra_bin_dirs=[],
        )

        assert stat.S_IMODE(user_cfg.stat().st_mode) == 0o600
        fleet_after = json.loads(user_cfg.read_text(encoding="utf-8"))
        assert fleet_after["providers"]["codex"]["binary"] == str(tmp_path / "custom-provider")
        assert fleet_after["providers"]["codex"]["enabled"] is False
        assert fleet_after["providers"]["codex"]["workerCap"] == 9
        assert fleet_after["observabilityRemoteSinkCommand"] == ["ssh", "desk", "ingest"]

        orch_after = json.loads(orch_path.read_text(encoding="utf-8"))
        assert orch_after["tracker"]["readyCommand"] == ["gh", "issue", "list"]

        # Reject string shell commands, empty *Command [], and non-str/empty argv elements
        bad_orch = dict(orch_after)
        bad_orch["tracker"] = dict(orch_after["tracker"], claimCommand="gh issue edit --add-assignee @me")
        orch_path.write_text(json.dumps(bad_orch) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="argv"):
            setup_init.initialize_setup(repo_root=repo_dir, fleet_config_path=user_cfg, extra_bin_dirs=[])

        bad_orch["tracker"] = dict(orch_after["tracker"], readyCommand=[])
        orch_path.write_text(json.dumps(bad_orch) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="non-empty list"):
            setup_init.initialize_setup(repo_root=repo_dir, fleet_config_path=user_cfg, extra_bin_dirs=[])

        bad_orch["tracker"] = dict(orch_after["tracker"], readyCommand=[""])
        orch_path.write_text(json.dumps(bad_orch) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="non-empty str"):
            setup_init.initialize_setup(repo_root=repo_dir, fleet_config_path=user_cfg, extra_bin_dirs=[])

        bad_orch["tracker"] = dict(orch_after["tracker"])
        bad_orch["runtime"] = {"commandPrefix": [123]}
        orch_path.write_text(json.dumps(bad_orch) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="non-empty str"):
            setup_init.initialize_setup(repo_root=repo_dir, fleet_config_path=user_cfg, extra_bin_dirs=[])

        # Restore valid orchestration.json
        orch_path.write_text(json.dumps(orch_after) + "\n", encoding="utf-8")

        # Reject symlinks on repo_root (live and dangling), .agents, .agents/orchestration.json, fleet_config_path.parent, fleet_config_path
        # 0a. live symlinked repo_root
        sym_repo_live = tmp_path / "sym_repo_live"
        sym_repo_live.symlink_to(repo_dir)
        with pytest.raises(ValueError, match="symlink"):
            setup_init.initialize_setup(repo_root=sym_repo_live, fleet_config_path=user_cfg, extra_bin_dirs=[])

        # 0b. dangling symlinked repo_root
        sym_repo_dangling = tmp_path / "sym_repo_dangling"
        sym_repo_dangling.symlink_to(tmp_path / "nonexistent_repo_target")
        with pytest.raises(ValueError, match="symlink"):
            setup_init.initialize_setup(repo_root=sym_repo_dangling, fleet_config_path=user_cfg, extra_bin_dirs=[])

        # 1. symlinked .agents (dangling)
        bad_repo_1 = tmp_path / "bad_repo_1"
        bad_repo_1.mkdir()
        (bad_repo_1 / ".agents").symlink_to(tmp_path / "nonexistent_agents")
        with pytest.raises(ValueError, match="symlink"):
            setup_init.initialize_setup(repo_root=bad_repo_1, fleet_config_path=user_cfg, extra_bin_dirs=[])

        # 2. symlinked .agents/orchestration.json (dangling)
        bad_repo_2 = tmp_path / "bad_repo_2"
        (bad_repo_2 / ".agents").mkdir(parents=True)
        (bad_repo_2 / ".agents" / "orchestration.json").symlink_to(tmp_path / "nonexistent_orch.json")
        with pytest.raises(ValueError, match="symlink"):
            setup_init.initialize_setup(repo_root=bad_repo_2, fleet_config_path=user_cfg, extra_bin_dirs=[])

        # 3. symlinked fleet_config_path.parent
        sym_cfg_dir = tmp_path / "sym_cfg_dir"
        sym_cfg_dir.symlink_to(tmp_path / "nonexistent_cfg_dir")
        with pytest.raises(ValueError, match="symlink"):
            setup_init.initialize_setup(
                repo_root=repo_dir,
                fleet_config_path=sym_cfg_dir / "fleet.json",
                extra_bin_dirs=[],
            )

        # 4. symlinked fleet_config_path (dangling)
        dangling_fleet = cfg_dir / "dangling_fleet.json"
        dangling_fleet.symlink_to(tmp_path / "nonexistent_fleet.json")
        with pytest.raises(ValueError, match="symlink"):
            setup_init.initialize_setup(
                repo_root=repo_dir,
                fleet_config_path=dangling_fleet,
                extra_bin_dirs=[],
            )

        # CLI output publishes detection status without copying private configuration.
        secret_note = "ghs_" + ("5" * 25)
        fleet_with_secret = dict(fleet_after, customNote=secret_note)
        user_cfg.write_text(json.dumps(fleet_with_secret, indent=2) + "\n", encoding="utf-8")
        capsys.readouterr()
        rc = setup_init.main(["--repo-root", str(repo_dir), "--fleet-config", str(user_cfg)])
        assert rc == 0
        raw_cli_out = capsys.readouterr().out
        assert secret_note not in raw_cli_out
        assert str(tmp_path) not in raw_cli_out
        cli_out = json.loads(raw_cli_out)
        assert cli_out["status"] == "ok"
        assert cli_out["providers"]["codex"]["installed"] is True
        assert cli_out["providers"]["codex"]["configured_binary_found"] is False
        assert "fleet" not in cli_out
        assert json.loads(user_cfg.read_text(encoding="utf-8"))["customNote"] == secret_note
    finally:
        _shutil.rmtree(non_tmp_root, ignore_errors=True)


def test_setup_extra_path_provider_can_launch_without_path_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_init = _load_module("chief_of_staff_setup_init_extra_path_test", "setup_init.py")
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    ordinary_bin = tmp_path / "ordinary-bin"
    ordinary_bin.mkdir()
    non_tmp_extra = Path(__file__).resolve().parents[3] / ".pytest_cache" / f"setup_extra_{os.getpid()}"
    extra_bin = non_tmp_extra / "private provider tools"
    if non_tmp_extra.exists():
        import shutil as _shutil
        _shutil.rmtree(non_tmp_extra)
    extra_bin.mkdir(parents=True)
    try:
        provider_stub = extra_bin / "codex-real"
        provider_stub.write_text('#!/bin/sh\nprintf "stub provider %s\\n" "$1"\n', encoding="utf-8")
        provider_stub.chmod(0o755)
        provider_entrypoint = extra_bin / "codex"
        provider_entrypoint.symlink_to(provider_stub)
        monkeypatch.setenv("PATH", str(ordinary_bin))
        monkeypatch.setattr(setup_init, "_default_extra_bin_dirs", lambda: [extra_bin])
        fleet_path = tmp_path / "private-config" / "fleet.json"

        assert setup_init.main(["--repo-root", str(repo_dir), "--fleet-config", str(fleet_path)]) == 0
        output = capsys.readouterr().out
        fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
        codex = fleet["providers"]["codex"]
        assert codex["enabled"] is True
        assert codex["binary"] == str(provider_entrypoint.absolute())

        # The stub is absent from PATH. Launch the persisted argv executable exactly
        # as a dispatcher would, preserving the launcher symlink and spaces.
        result = subprocess.run(
            [codex["binary"], "--version"],
            cwd=repo_dir,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.stdout == "stub provider --version\n"

        # A provider upgrade may repoint its stable launcher and remove the old
        # executable. The persisted entrypoint must launch the replacement unchanged.
        replacement_stub = extra_bin / "codex-next"
        replacement_stub.write_text('#!/bin/sh\nprintf "replacement provider %s\\n" "$1"\n', encoding="utf-8")
        replacement_stub.chmod(0o755)
        provider_entrypoint.unlink()
        provider_entrypoint.symlink_to(replacement_stub)
        provider_stub.unlink()
        upgraded = subprocess.run(
            [codex["binary"], "--version"],
            cwd=repo_dir,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert upgraded.stdout == "replacement provider --version\n"
        assert os.environ["PATH"] == str(ordinary_bin)
        assert fleet["providers"]["claude"]["enabled"] is False
        assert fleet["providers"]["agy"]["enabled"] is False
        assert stat.S_IMODE(fleet_path.stat().st_mode) == 0o600
        assert str(tmp_path) not in output
        assert json.loads(output) == {
            "status": "ok",
            "trackerKind": "github",
            "trackWorkInstalled": False,
            "overlayExists": False,
            "providers": {
                "codex": {"installed": True, "configured_binary_found": True},
                "claude": {"installed": False, "configured_binary_found": False},
                "agy": {"installed": False, "configured_binary_found": False},
            },
        }
        orchestration = (repo_dir / ".agents" / "orchestration.json").read_text(encoding="utf-8")
        assert str(extra_bin) not in orchestration
    finally:
        import shutil as _shutil
        _shutil.rmtree(non_tmp_extra, ignore_errors=True)


def test_setup_reports_unresolved_legacy_binary_and_preserves_explicit_repair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup_init = _load_module("chief_of_staff_setup_upgrade_test", "setup_init.py")
    repo = tmp_path / "repo"
    repo.mkdir()
    ordinary_bin = tmp_path / "ordinary-bin"
    ordinary_bin.mkdir()
    non_tmp_extra = Path(__file__).resolve().parents[3] / ".pytest_cache" / f"setup_upgrade_{os.getpid()}"
    extra_bin = non_tmp_extra / "private-tools"
    if non_tmp_extra.exists():
        import shutil as _shutil
        _shutil.rmtree(non_tmp_extra)
    extra_bin.mkdir(parents=True)
    try:
        for name in ("codex", "chosen-codex"):
            launcher = extra_bin / name
            launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            launcher.chmod(0o755)
        monkeypatch.setenv("PATH", str(ordinary_bin))
        monkeypatch.setattr(setup_init, "_default_extra_bin_dirs", lambda: [extra_bin])
        fleet_path = tmp_path / "fleet.json"
        legacy = {"enabled": False, "binary": "codex", "workerCap": 9}
        fleet_path.write_text(json.dumps({"providers": {"codex": legacy}}), encoding="utf-8")
        args = ["--repo-root", str(repo), "--fleet-config", str(fleet_path)]

        assert setup_init.main(args) == 0
        output = capsys.readouterr().out
        assert json.loads(output)["providers"]["codex"] == {
            "installed": True, "configured_binary_found": False,
        }
        fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
        assert fleet["providers"]["codex"] == legacy
        assert str(tmp_path) not in output

        # An explicit local repair is retained even when discovery finds another launcher.
        repaired = dict(legacy, binary=str(extra_bin / "chosen-codex"))
        fleet["providers"]["codex"] = repaired
        fleet_path.write_text(json.dumps(fleet), encoding="utf-8")
        assert setup_init.main(args) == 0
        output = capsys.readouterr().out
        assert json.loads(output)["providers"]["codex"]["configured_binary_found"] is True
        assert json.loads(fleet_path.read_text(encoding="utf-8"))["providers"]["codex"] == repaired
        assert stat.S_IMODE(fleet_path.stat().st_mode) == 0o600
        assert str(tmp_path) not in output
    finally:
        import shutil as _shutil
        _shutil.rmtree(non_tmp_extra, ignore_errors=True)


@pytest.mark.parametrize("providers", [None, {"codex": None}, {"codex": {"binary": []}}, {"codex": {"binary": ""}}])
def test_setup_reports_malformed_saved_binary_as_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], providers,
) -> None:
    setup_init = _load_module("chief_of_staff_setup_invalid_binary_test", "setup_init.py")
    repo = tmp_path / "repo"
    repo.mkdir()
    fleet_path = tmp_path / "fleet.json"
    fleet_path.write_text(json.dumps({"providers": providers}), encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(setup_init, "_default_extra_bin_dirs", lambda: [])

    assert setup_init.main(["--repo-root", str(repo), "--fleet-config", str(fleet_path)]) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["providers"]["codex"]["configured_binary_found"] is False
    assert str(tmp_path) not in output


@pytest.mark.parametrize(
    "signal_rel",
    [
        Path(".github/track-work.json"),
        Path(".github/ISSUE_TEMPLATE/decide.md"),
        Path(".github/ISSUE_TEMPLATE/verify.md"),
        Path(".agents/skills/track-work/SKILL.md"),
    ],
)
def test_setup_init_detects_track_work_signals_without_home_path_leak(
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    signal_rel: Path,
) -> None:
    tmp_path = non_tmp_dir
    setup_init = _load_module("chief_of_staff_setup_init_test", "setup_init.py")

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_tmp = tmp_path / "sys_tmp"
    fake_tmp.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("TMPDIR", str(fake_tmp))

    # Install fake node + track-work skill under fake_home/.agents/skills/track-work
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    node_bin = fake_bin / "node"
    node_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    node_bin.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin))

    tw_dir = fake_home / ".agents" / "skills" / "track-work"
    (tw_dir / "scripts").mkdir(parents=True)
    (tw_dir / "SKILL.md").write_text("# track-work\n", encoding="utf-8")
    (tw_dir / "scripts" / "issue.mjs").write_text("// issue\n", encoding="utf-8")
    (tw_dir / "scripts" / "queue.mjs").write_text("// queue\n", encoding="utf-8")

    repo_dir = tmp_path / "tw_repo"
    repo_dir.mkdir()
    sig_file = repo_dir / signal_rel
    sig_file.parent.mkdir(parents=True, exist_ok=True)
    sig_file.write_text("{}\n", encoding="utf-8")

    fleet_path = fake_home / ".config" / "skills-ii" / "fleet.json"
    summary = setup_init.initialize_setup(
        repo_root=repo_dir,
        fleet_config_path=fleet_path,
        extra_bin_dirs=[],
    )
    assert summary["status"] == "ok"

    orch_path = repo_dir / ".agents" / "orchestration.json"
    orch_raw = orch_path.read_text(encoding="utf-8")
    assert str(fake_home) not in orch_raw
    assert str(tw_dir) not in orch_raw
    orch = json.loads(orch_raw)
    assert orch["tracker"]["kind"] == "track-work"
    assert orch["review"]["maxRepairRounds"] == 3
    assert orch["review"]["maxTotalRounds"] == 5

    assert stat.S_IMODE(fleet_path.stat().st_mode) == 0o600
    fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    assert fleet["trackWork"] == {
        "installed": True,
        "nodeBinary": "node",
        "skillDir": "~/.agents/skills/track-work",
        "hasIssueScript": True,
        "hasQueueScript": True,
    }


def test_setup_init_generic_github_default_and_custom_overrides_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_init = _load_module("chief_of_staff_setup_init_test", "setup_init.py")

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_tmp = tmp_path / "sys_tmp"
    fake_tmp.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("TMPDIR", str(fake_tmp))
    monkeypatch.setenv("PATH", "")

    # Generic repo without track-work signals stays "github"
    generic_repo = tmp_path / "generic_repo"
    generic_repo.mkdir()
    fleet_path = fake_home / ".config" / "skills-ii" / "fleet.json"

    setup_init.initialize_setup(
        repo_root=generic_repo,
        fleet_config_path=fleet_path,
        extra_bin_dirs=[],
        skill_roots=[],
    )
    orch = json.loads((generic_repo / ".agents" / "orchestration.json").read_text(encoding="utf-8"))
    assert orch["tracker"]["kind"] == "github"
    assert orch["review"]["maxRepairRounds"] == 3
    assert orch["review"]["maxTotalRounds"] == 5

    fleet = json.loads(fleet_path.read_text(encoding="utf-8"))
    assert fleet["trackWork"]["installed"] is False
    assert fleet["trackWork"]["skillDir"] is None

    # Symlinked track-work signal inside repo must NOT trigger detection
    sym_repo = tmp_path / "sym_repo"
    (sym_repo / ".github").mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text("{}\n", encoding="utf-8")
    (sym_repo / ".github" / "track-work.json").symlink_to(outside)
    assert setup_init.detect_repo_track_work(sym_repo) is False

    # Existing custom tracker.kind & custom fleet.trackWork overrides are preserved non-destructively
    tw_repo = tmp_path / "custom_repo"
    (tw_repo / ".github").mkdir(parents=True)
    (tw_repo / ".github" / "track-work.json").write_text("{}\n", encoding="utf-8")
    (tw_repo / ".agents").mkdir()
    (tw_repo / ".agents" / "orchestration.json").write_text(
        json.dumps({"tracker": {"kind": "linear"}, "review": {"maxTotalRounds": 7}}) + "\n",
        encoding="utf-8",
    )
    fleet["trackWork"] = {"installed": True, "nodeBinary": "/custom/node", "skillDir": "~/.custom/tw"}
    fleet_path.write_text(json.dumps(fleet) + "\n", encoding="utf-8")
    os.chmod(fleet_path, 0o600)

    setup_init.initialize_setup(
        repo_root=tw_repo,
        fleet_config_path=fleet_path,
        extra_bin_dirs=[],
        skill_roots=[],
    )
    orch_after = json.loads((tw_repo / ".agents" / "orchestration.json").read_text(encoding="utf-8"))
    assert orch_after["tracker"]["kind"] == "linear"
    assert orch_after["review"]["maxTotalRounds"] == 7
    assert orch_after["review"]["maxRepairRounds"] == 3

    fleet_after = json.loads(fleet_path.read_text(encoding="utf-8"))
    assert fleet_after["trackWork"]["nodeBinary"] == "/custom/node"
    assert fleet_after["trackWork"]["skillDir"] == "~/.custom/tw"
    assert fleet_after["trackWork"]["hasIssueScript"] is False


def test_setup_init_track_work_symlink_policy(
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path = non_tmp_dir
    setup_init = _load_module("chief_of_staff_setup_init_test", "setup_init.py")

    fake_home = tmp_path / "home"
    fake_tmp = tmp_path / "sys_tmp"
    fake_home.mkdir()
    fake_tmp.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("TMPDIR", str(fake_tmp))

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    node_bin = fake_bin / "node"
    node_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    node_bin.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin))

    # 1. Symlinked standard install root (~/.agents/skills/track-work -> release dir) is ACCEPTED
    release_dir = fake_home / "releases" / "track-work-v1"
    (release_dir / "scripts").mkdir(parents=True)
    (release_dir / "SKILL.md").write_text("# track-work\n", encoding="utf-8")
    (release_dir / "scripts" / "issue.mjs").write_text("// issue\n", encoding="utf-8")
    (release_dir / "scripts" / "queue.mjs").write_text("// queue\n", encoding="utf-8")

    agents_skills = fake_home / ".agents" / "skills"
    agents_skills.mkdir(parents=True)
    (agents_skills / "track-work").symlink_to(release_dir)

    detected = setup_init.detect_track_work(extra_bin_dirs=[])
    assert detected == {
        "installed": True,
        "nodeBinary": "node",
        "skillDir": "~/.agents/skills/track-work",
        "hasIssueScript": True,
        "hasQueueScript": True,
    }

    # 2. Leaf .mjs symlink inside release dir is REJECTED
    evil_script = tmp_path / "evil.mjs"
    evil_script.write_text("// evil\n", encoding="utf-8")
    (release_dir / "scripts" / "issue.mjs").unlink()
    (release_dir / "scripts" / "issue.mjs").symlink_to(evil_script)
    assert setup_init.detect_track_work(extra_bin_dirs=[])["installed"] is False

    # Restore regular issue.mjs
    (release_dir / "scripts" / "issue.mjs").unlink()
    (release_dir / "scripts" / "issue.mjs").write_text("// issue\n", encoding="utf-8")

    # 3. Symlinked install root pointing under TMPDIR is REJECTED
    tmp_tw = fake_tmp / "tw_in_tmp"
    (tmp_tw / "scripts").mkdir(parents=True)
    (tmp_tw / "SKILL.md").write_text("# tw\n", encoding="utf-8")
    (tmp_tw / "scripts" / "issue.mjs").write_text("// issue\n", encoding="utf-8")
    (tmp_tw / "scripts" / "queue.mjs").write_text("// queue\n", encoding="utf-8")
    (agents_skills / "track-work").unlink()
    (agents_skills / "track-work").symlink_to(tmp_tw)
    assert setup_init.detect_track_work(extra_bin_dirs=[])["installed"] is False

    # 4. Symlinked install root pointing under Chief-writable state dir is REJECTED
    chief_tw = fake_home / ".local" / "state" / "skills-ii" / "evil-tw"
    (chief_tw / "scripts").mkdir(parents=True)
    (chief_tw / "SKILL.md").write_text("# tw\n", encoding="utf-8")
    (chief_tw / "scripts" / "issue.mjs").write_text("// issue\n", encoding="utf-8")
    (chief_tw / "scripts" / "queue.mjs").write_text("// queue\n", encoding="utf-8")
    (agents_skills / "track-work").unlink()
    (agents_skills / "track-work").symlink_to(chief_tw)
    assert setup_init.detect_track_work(extra_bin_dirs=[])["installed"] is False

    # 5. Symlinked repo-vendored .agents/skills/track-work is REJECTED
    (agents_skills / "track-work").unlink()
    repo_dir = tmp_path / "vendored_repo"
    (repo_dir / ".agents" / "skills").mkdir(parents=True)
    (repo_dir / ".agents" / "skills" / "track-work").symlink_to(release_dir)
    assert setup_init.detect_track_work(repo_root=repo_dir, extra_bin_dirs=[])["installed"] is False

    # 6. Gemini brain paths (default and env var variants) are REJECTED
    for profile in ("antigravity", "antigravity-cli", "antigravity-ide"):
        brain_tw = fake_home / ".gemini" / profile / "brain" / "conv-1" / "track-work"
        (brain_tw / "scripts").mkdir(parents=True)
        (brain_tw / "SKILL.md").write_text("# tw\n", encoding="utf-8")
        (brain_tw / "scripts" / "issue.mjs").write_text("// issue\n", encoding="utf-8")
        (brain_tw / "scripts" / "queue.mjs").write_text("// queue\n", encoding="utf-8")
        (agents_skills / "track-work").symlink_to(brain_tw)
        assert setup_init.detect_track_work(extra_bin_dirs=[])["installed"] is False
        (agents_skills / "track-work").unlink()

    custom_gem = tmp_path / "custom-gemini"
    custom_brain_tw = custom_gem / "antigravity" / "brain" / "conv-2" / "track-work"
    (custom_brain_tw / "scripts").mkdir(parents=True)
    (custom_brain_tw / "scripts" / "issue.mjs").write_text("// issue\n", encoding="utf-8")
    (custom_brain_tw / "scripts" / "queue.mjs").write_text("// queue\n", encoding="utf-8")
    monkeypatch.setenv("AGY_GEMINI_ROOT", str(custom_gem))
    (agents_skills / "track-work").symlink_to(custom_brain_tw)
    assert setup_init.detect_track_work(extra_bin_dirs=[])["installed"] is False
    (agents_skills / "track-work").unlink()
    monkeypatch.delenv("AGY_GEMINI_ROOT", raising=False)

    # 7. Custom CLAUDE_CONFIG_DIR, CODEX_HOME, and GEMINI_ROOT/AGY_GEMINI_ROOT/GEMINI_HOME/GEMINI_CLI_HOME are honored
    custom_claude = tmp_path / "custom-claude"
    custom_codex = tmp_path / "custom-codex"
    custom_gemini_home = tmp_path / "custom-gem-home"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom_claude))
    monkeypatch.setenv("CODEX_HOME", str(custom_codex))
    monkeypatch.setenv("GEMINI_ROOT", str(custom_gemini_home))
    roots = [r for r, _ in setup_init._default_track_work_skill_roots()]
    assert custom_claude / "skills" / "track-work" in roots
    assert custom_codex / "skills" / "track-work" in roots
    assert custom_gemini_home / "config" / "plugins" / "track-work" in roots


def test_setup_init_cli_returns_exit_2_without_traceback(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    setup_init = _load_module("chief_of_staff_setup_init_err_test", "setup_init.py")
    sym_repo = tmp_path / "sym-repo"
    sym_repo.symlink_to(tmp_path / "missing")
    rc = setup_init.main(["--repo-root", str(sym_repo), "--fleet-config", str(tmp_path / "fleet.json")])
    assert rc == 2
    err = capsys.readouterr().err
    assert "Error:" in err and "Traceback" not in err


def test_redact_escaped_json_and_basic_auth() -> None:
    redact = _load_module("chief_of_staff_redact_iter4_test", "redact.py")
    payload = r'{\"api_key\": \"esc-secret-123\", \"Authorization\": \"Basic dXNlcjpwYXNz\", \"keep\": \"ok\"}'
    out = redact.scrub_secrets(payload)
    assert "esc-secret-123" not in out
    assert "dXNlcjpwYXNz" not in out
    assert "ok" in out
    assert "Authorization: [REDACTED]" not in out
    assert r'\"Authorization\": \"[REDACTED]\"' in out
    assert redact.scrub_secrets("Basic dXNlcjpwYXNz") == "Basic [REDACTED]"


def test_redact_double_escaped_pem_and_setup_nul_binary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    redact = _load_module("chief_of_staff_redact_iter5_test", "redact.py")
    pem_double = (
        "-----BEGIN " + "PRIVATE KEY-----\\\\n"
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj\\\\n"
        "-----END " + "PRIVATE KEY-----"
    )
    scrubbed = redact.scrub_secrets(pem_double)
    assert "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSj" not in scrubbed
    assert scrubbed == "[REDACTED_PRIVATE_KEY]"

    setup_init = _load_module("chief_of_staff_setup_init_nul_test", "setup_init.py")
    repo = tmp_path / "repo"
    repo.mkdir()
    fleet_path = tmp_path / "fleet.json"
    fleet_path.write_text(
        json.dumps({"providers": {"claude": {"binary": "claude\x00bad"}}}),
        encoding="utf-8",
    )
    rc = setup_init.main(["--repo-root", str(repo), "--fleet-config", str(fleet_path)])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["providers"]["claude"]["configured_binary_found"] is False

    # Tilde expansion parity and ~otheruser rejection.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(fake_home))
        assert redact._absolute_lexical_path(Path("~/out.html")) == fake_home.resolve() / "out.html"
        with pytest.raises(ValueError, match="tilde"):
            redact._absolute_lexical_path(Path("~nobody/out.html"))
        with pytest.raises(ValueError, match="tilde"):
            setup_init._expand_path_checked(Path("~nobody/repo"), "repo_root")
        for bad_xdg in ("   ", "rel/cfg", "~nobody/cfg", "/a/../b"):
            mp.setenv("XDG_CONFIG_HOME", bad_xdg)
            assert setup_init.default_fleet_config_path() == fake_home / ".config" / "skills-ii" / "fleet.json"
        mp.setenv("XDG_CONFIG_HOME", "~/my-cfg")
        assert setup_init.default_fleet_config_path() == fake_home / "my-cfg" / "skills-ii" / "fleet.json"

        # Iteration 10: redact._protected_root_dirs ignores poisoned HOME and setup_init rejects ancestor symlinks.
        import pwd
        real_pw_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
        mp.setenv("HOME", "   ")
        assert real_pw_home in redact._protected_root_dirs()
        mp.setenv("HOME", str(fake_home))
        assert real_pw_home in redact._protected_root_dirs()
        mp.setattr(redact.os, "environ", {"HOME": "/tmp/\x00bad"})
        assert real_pw_home in redact._protected_root_dirs()

    with pytest.raises(ValueError, match="NUL"):
        setup_init._validate_command_fields({"tracker": {"readyCommand": ["echo", "a\x00b"]}})

    real_dir = tmp_path / "real_parent"
    real_repo = real_dir / "repo"
    real_repo.mkdir(parents=True)
    sym_parent = tmp_path / "sym_parent"
    sym_parent.symlink_to(real_dir, target_is_directory=True)
    sym_ancestor_repo = sym_parent / "repo"
    with pytest.raises(ValueError, match="symlink"):
        setup_init.initialize_setup(sym_ancestor_repo, fleet_config_path=tmp_path / "clean_fleet.json")


def test_setup_init_detect_track_work_ancestor_symlink(
    non_tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup_init = _load_module("chief_of_staff_setup_init_ancestor_sym_test", "setup_init.py")

    fake_home = non_tmp_dir / "home"
    fake_tmp = non_tmp_dir / "sys_tmp"
    fake_home.mkdir()
    fake_tmp.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("TMPDIR", str(fake_tmp))

    fake_bin = non_tmp_dir / "bin"
    fake_bin.mkdir()
    node_bin = fake_bin / "node"
    node_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    node_bin.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake_bin))

    real_dir = non_tmp_dir / "real_parent"
    real_repo = real_dir / "repo"
    tw_scripts = real_repo / ".agents" / "skills" / "track-work" / "scripts"
    tw_scripts.mkdir(parents=True)
    (tw_scripts / "issue.mjs").write_text("// i\n", encoding="utf-8")
    (tw_scripts / "queue.mjs").write_text("// q\n", encoding="utf-8")
    (real_repo / ".agents" / "orchestration.json").write_text("{}", encoding="utf-8")

    sym_parent = non_tmp_dir / "sym_parent"
    sym_parent.symlink_to(real_dir, target_is_directory=True)
    sym_ancestor_repo = sym_parent / "repo"

    pos = setup_init.detect_track_work(
        repo_root=real_repo,
        skill_roots=[real_repo / ".agents" / "skills" / "track-work"],
        extra_bin_dirs=[],
    )
    assert pos["installed"] is True and pos["skillDir"] == str(real_repo / ".agents" / "skills" / "track-work")

    neg = setup_init.detect_track_work(
        repo_root=sym_ancestor_repo,
        skill_roots=[sym_ancestor_repo / ".agents" / "skills" / "track-work"],
        extra_bin_dirs=[],
    )
    assert neg["installed"] is False and neg["skillDir"] is None and neg["nodeBinary"] == "node"

    # Leading // on API-passed repo_root/skill_roots still rejects ancestor symlinks; bad ~user repo_root doesn't crash.
    dbl_sym_repo = Path("/" + str(sym_ancestor_repo))
    assert setup_init.detect_track_work(
        repo_root=dbl_sym_repo,
        skill_roots=[dbl_sym_repo / ".agents" / "skills" / "track-work"],
        extra_bin_dirs=[],
    )["installed"] is False
    assert setup_init.detect_track_work(
        repo_root=Path("~nobody/repo"),
        skill_roots=[],
        extra_bin_dirs=[],
    )["installed"] is False

    with pytest.raises(ValueError, match="ancestor directory"):
        setup_init._read_existing_json_object(sym_ancestor_repo / ".agents" / "orchestration.json", "orch")


def test_v104_redact_patterns_and_setup_path_filtering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    redact = _load_module("chief_redact_v104", "redact.py")
    setup_init = _load_module("chief_setup_v104", "setup_init.py")

    # Dynamically construct synthetic secrets so test_public_hygiene stays clean.
    xai = "xai-" + ("A" * 24)
    asia = "ASIA" + ("B" * 16)
    xoxb = "xoxb-" + ("1" * 12) + "-" + ("2" * 12)
    url = "https://example.com/api?token=" + ("C" * 20)
    raw = f'k1={xai} k2={asia} k3={xoxb} u={url} {{"privateKey":"supersecretvalue123"}}'
    scrubbed = redact.scrub_secrets(raw)
    for tok in (xai, asia, xoxb, "C" * 20, "supersecretvalue123"):
        assert tok not in scrubbed, f"Leaked {tok!r} in {scrubbed!r}"

    unclosed = '{"apiKey": "truncated_secret_value_999'
    scrubbed_unclosed = redact.scrub_secrets(unclosed, redact_unclosed=True)
    assert "truncated_secret_value_999" not in scrubbed_unclosed
    assert scrubbed_unclosed.endswith("[REDACTED]") and not scrubbed_unclosed.endswith('"')

    # Compact no-underscore query-param secret names redacted cleanly.
    compact_url = "https://example.com/cb?accesstoken=AAA111&clientsecret=BBB222&privatekey=CCC333&private_key=DDD444&idtoken=EEE555"
    scrubbed_compact = redact.scrub_secrets(compact_url)
    for tok in ("AAA111", "BBB222", "CCC333", "DDD444", "EEE555"):
        assert tok not in scrubbed_compact

    # detect_providers filters relative and /tmp PATH entries.
    tmp_bin = tmp_path / "tmp_bin"
    tmp_bin.mkdir()
    fake_codex = tmp_bin / "codex"
    fake_codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_codex.chmod(0o755)
    monkeypatch.setenv("PATH", f".:{tmp_bin}")
    det = setup_init.detect_providers(extra_bin_dirs=[])
    assert det["codex"]["installed"] is False

    # Explicit CWD '.' filtering with non-tmp positive control.
    import shutil as _shutil
    nt_root = Path(__file__).resolve().parents[3] / ".pytest_cache" / f"setup_dot_{os.getpid()}"
    if nt_root.exists():
        _shutil.rmtree(nt_root)
    nt_bin = nt_root / "bin"
    nt_bin.mkdir(parents=True)
    orig_cwd = os.getcwd()
    try:
        nt_codex = nt_bin / "codex"
        nt_codex.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        nt_codex.chmod(0o755)
        monkeypatch.chdir(nt_bin)
        monkeypatch.setenv("PATH", ".")
        assert setup_init.detect_providers(extra_bin_dirs=[])["codex"]["installed"] is False
        monkeypatch.setenv("PATH", str(nt_bin))
        assert setup_init.detect_providers(extra_bin_dirs=[])["codex"]["installed"] is True
    finally:
        os.chdir(orig_cwd)
        _shutil.rmtree(nt_root, ignore_errors=True)

    # main() also rejects absolute binary paths inside forbidden roots for configured_binary_found.
    repo = tmp_path / "repo"
    repo.mkdir()
    fleet_path = tmp_path / "fleet.json"
    fleet_path.write_text(json.dumps({"providers": {"codex": {"enabled": True, "binary": str(fake_codex)}}}), encoding="utf-8")
    import io, contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        assert setup_init.main(["--repo-root", str(repo), "--fleet-config", str(fleet_path)]) == 0
    assert json.loads(buf.getvalue())["providers"]["codex"]["configured_binary_found"] is False
