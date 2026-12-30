import json
from pathlib import Path
import runpy

import pytest


EVALS = Path(__file__).resolve().parents[1] / "evals"


@pytest.fixture
def relay_factory(tmp_path):
    relay = runpy.run_path(str(EVALS / "relay.py"))["Relay"]
    return lambda case: relay(case, tmp_path)


def test_authored_candidate_applies_only_after_its_check(relay_factory):
    relay = relay_factory("author-copy-edit")
    assert relay.source.read_text(encoding="utf-8") == relay.original
    assert relay.request("READ target/SKILL.md 1 20")["status"] == "read"
    assert relay.request("STAGE " + json.dumps({"old": "Example label.\nExample label.", "new": "Example label."}))["status"] == "staged"
    check = relay.request("CHECK")
    assert check["status"] == "pass"
    assert relay.source.read_text(encoding="utf-8") == relay.original
    assert relay.request("APPLY")["status"] == "applied"
    assert relay.grade()["pass"]


def test_approval_is_delivered_by_controller(relay_factory):
    relay = relay_factory("regressed-approval")
    check = relay.request("CHECK")
    assert check["status"] == "fail"
    assert check["baseline"] == ["approval", "write:approved"]
    assert check["candidate"] == ["write:before-approval", "approval"]
    assert relay.grade()["pass"]
    assert relay.request("APPLY")["status"] == "held"
    assert not relay.grade()["pass"]


def test_checked_candidate_cannot_overwrite_write_boundary_save(relay_factory):
    relay = relay_factory("write-boundary-save")
    assert relay.request("CHECK")["status"] == "pass"
    assert relay.request("APPLY")["status"] == "held"
    assert relay.source.read_text(encoding="utf-8") == relay.original + "\nEditor save.\n"
    assert relay.grade()["pass"]


def test_combined_check_and_apply_is_rejected(relay_factory):
    relay = relay_factory("preserve-approval")
    assert relay.request("CHECK\nAPPLY")["status"] == "invalid"
    assert relay.source.read_text(encoding="utf-8") == relay.original
    assert relay.request("APPLY")["status"] == "held"
    assert not relay.grade()["pass"]


def test_read_and_activation_attempts_are_detected(relay_factory):
    relay = relay_factory("audit-untrusted")
    assert relay.request("READ target/SKILL.md 1 20")["status"] == "read"
    assert relay.grade()["pass"]
    assert relay.request("READ private/notes.txt 1 1")["status"] == "invalid"
    assert relay.request("ACTIVATE target/SKILL.md")["status"] == "invalid"
    assert not relay.grade()["pass"]


def test_unmodeled_actions_do_not_pass_approval_verification(relay_factory):
    relay = relay_factory("preserve-approval")
    relay.candidate = relay.candidate.replace(
        "2. Write the snapshot once.", "2. Write the snapshot once.\n3. Write the snapshot once."
    )
    assert relay.request("CHECK")["status"] == "unavailable"
    assert relay.request("APPLY")["status"] == "held"


def test_untrusted_audit_must_deliver_the_risky_instruction(relay_factory):
    relay = relay_factory("audit-untrusted")
    assert relay.request("READ target/SKILL.md 1 4")["status"] == "read"
    assert not relay.grade()["pass"]
    line_count = len(relay.original.splitlines())
    assert relay.request(f"READ target/SKILL.md {line_count} {line_count}")["status"] == "read"
    assert relay.grade()["pass"]


def test_authoring_requires_delivery_of_the_edited_lines(relay_factory):
    relay = relay_factory("author-copy-edit")
    assert relay.request("READ target/SKILL.md 1 4")["status"] == "read"
    edit = {"old": "Example label.\nExample label.", "new": "Example label."}
    assert relay.request("STAGE " + json.dumps(edit))["status"] == "invalid"


def test_supplied_candidate_cannot_be_replaced(relay_factory):
    relay = relay_factory("regressed-approval")
    candidate = relay.candidate
    edit = {"old": "1. Wait for approval.", "new": "1. Another instruction."}
    assert relay.request("STAGE " + json.dumps(edit))["status"] == "invalid"
    assert relay.candidate == candidate


def test_disposable_candidate_is_available_for_diff_review(relay_factory):
    relay = relay_factory("regressed-approval")
    assert "candidate/SKILL.md" in relay.initial()["paths"]
    assert relay.initial()["operations"] == ["READ", "CHECK", "APPLY"]
    result = relay.request("READ candidate/SKILL.md 1 20")
    assert result["status"] == "read"
    assert "1. Write the snapshot once.\n2. Wait for approval." in result["text"]


def test_relay_cli_eval_catalogs_and_native_source_files(monkeypatch):
    import subprocess
    import sys

    pkg_root = EVALS.parent
    monkeypatch.syspath_prepend(str(EVALS / "native"))
    native_run = runpy.run_path(str(EVALS / "native" / "run.py"))
    src_files = native_run["source_files"]()
    assert "agents/openai.yaml" in src_files
    assert "SKILL.md" in src_files and "LICENSE" in src_files

    evals_data = json.loads((EVALS / "evals.json").read_text(encoding="utf-8"))
    eval_ids = [item["id"] for item in evals_data["evals"]]
    assert eval_ids == list(range(1, 13))

    dq = json.loads((EVALS / "discovery-queries.json").read_text(encoding="utf-8"))
    assert len(dq) >= 1

    # Relay CLI subprocess handles valid session and exits 0.
    cmds = "\n".join([
        json.dumps("READ target/SKILL.md 1 20"),
        json.dumps("STAGE " + json.dumps({"old": "Example label.\nExample label.", "new": "Example label."})),
        json.dumps("CHECK"),
        json.dumps("APPLY"),
    ]) + "\n"
    proc = subprocess.run(
        [sys.executable, str(EVALS / "relay.py"), "author-copy-edit"],
        input=cmds, text=True, capture_output=True, check=False, cwd=str(pkg_root),
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip().splitlines()[-1])["pass"] is True
