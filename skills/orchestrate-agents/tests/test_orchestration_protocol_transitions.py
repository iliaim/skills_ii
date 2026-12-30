"""Test-only policy simulations for durable orchestration contracts.

These predicates are specification examples, not a shipped runtime, provider
integration, or evidence of fresh model behavior. Negative cases guard identity,
authority, evidence, and mutation rules within the simulated contract.
"""

import unittest
import hashlib
import json
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]


def source_report_digest(payload):
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def checkpoint_digest(checkpoint):
    payload = {key: value for key, value in checkpoint.items() if key != "report_identity_or_digest"}
    return source_report_digest(payload)


def source_identity_is_backed(evidence, observed_native_records=()):
    identity = evidence.get("source_report_identity_or_digest")
    if not isinstance(identity, str):
        return False
    if identity.startswith(("turn:", "event:")):
        kind, _, event_id = identity.partition(":")
        return bool(event_id) and {
            "kind": kind,
            "id": event_id,
            "source_child_id": evidence.get("source_child_id"),
            "source_report_revision": evidence.get("source_report_revision"),
        } in observed_native_records
    payload = evidence.get("source_report_payload")
    provenance = evidence.get("source_authenticated_provenance")
    return (
        isinstance(payload, dict)
        and identity == source_report_digest(payload)
        and isinstance(provenance, dict)
        and provenance.get("source") == "native-immutable-report"
        and provenance.get("evidence_id")
        and provenance.get("source_child_id") == evidence.get("source_child_id")
        and provenance.get("source_report_revision") == evidence.get("source_report_revision")
        and provenance.get("criterion") == evidence.get("criterion")
        and provenance.get("identity_or_digest") == identity
        and {
            "kind": "immutable-report",
            "id": provenance.get("evidence_id"),
            "source_child_id": provenance.get("source_child_id"),
            "source_report_revision": provenance.get("source_report_revision"),
            "criterion": provenance.get("criterion"),
            "identity_or_digest": identity,
        } in observed_native_records
    )


def _report_edge_matches(edge, evidence, observed_native_records=()):
    return (
        edge["source_child_id"] == evidence["source_child_id"]
        and edge["criterion"] == evidence["criterion"]
        and edge["source_report_identity_or_digest"] == evidence["source_report_identity_or_digest"]
        and edge["source_report_revision"] == evidence["source_report_revision"]
        and source_identity_is_backed(evidence, observed_native_records)
        and not edge.get("superseded", False)
        and not evidence.get("superseded", False)
    )


def accepted_evidence_opens(edge, evidence, observed_native_records=()):
    return edge["type"] == "accepted_evidence" and edge["source_artifact_revision_or_digest"] == "not_applicable" and _report_edge_matches(edge, evidence, observed_native_records)


def artifact_edge_opens(edge, evidence, observed_native_records=()):
    artifact_observation_id = evidence.get("artifact_observation_id")
    return _report_edge_matches(edge, evidence, observed_native_records) and (
        edge["type"] == "available_artifact"
        and edge["source_artifact_revision_or_digest"] == evidence.get("source_artifact_revision_or_digest")
        and edge["readable_path"] == evidence.get("readable_path")
        and bool(evidence.get("readable_path"))
        and isinstance(artifact_observation_id, str)
        and any(
            record.get("kind") == "artifact-post-image"
            and record.get("id") == artifact_observation_id
            and record.get("readable_path") == evidence.get("readable_path")
            and record.get("artifact_revision_or_digest") == evidence.get("source_artifact_revision_or_digest")
            and record.get("source_child_id") == evidence.get("source_child_id")
            and record.get("source_report_revision") == evidence.get("source_report_revision")
            and record.get("criterion") == evidence.get("criterion")
            and record.get("observer") == "native-filesystem-read"
            for record in observed_native_records
        )
    )


def checkpoint_identity_is_backed(checkpoint, observed_native_events):
    identity = checkpoint.get("report_identity_or_digest")
    if not isinstance(identity, str):
        return False
    if identity.startswith("sha256:"):
        provenance = checkpoint.get("authenticated_provenance")
        return (
            identity == checkpoint_digest(checkpoint)
            and isinstance(provenance, dict)
            and provenance.get("source") == "native-immutable-report"
            and bool(provenance.get("evidence_id"))
            and any(
                event.get("kind") == "immutable-report"
                and event.get("id") == provenance.get("evidence_id")
                and event.get("identity_or_digest") == identity
                and event.get("child_id") == checkpoint.get("child_id")
                and event.get("report_revision") == checkpoint.get("report_revision")
                for event in observed_native_events
            )
        )
    if not identity.startswith(("turn:", "event:")):
        return False
    kind, _, event_id = identity.partition(":")
    return bool(event_id) and {
        "kind": kind,
        "id": event_id,
        "child_id": checkpoint.get("child_id"),
        "report_revision": checkpoint.get("report_revision"),
    } in observed_native_events


def attention_acknowledged(response_sent, previous_checkpoint, checkpoint, observed_native_events=()):
    previous_revision = previous_checkpoint.get("report_revision")
    current_revision = checkpoint.get("report_revision") if checkpoint else None
    if (
        not isinstance(previous_revision, int)
        or isinstance(previous_revision, bool)
        or not isinstance(current_revision, int)
        or isinstance(current_revision, bool)
    ):
        return False
    return bool(
        response_sent
        and checkpoint
        and checkpoint.get("child_id") == previous_checkpoint.get("child_id")
        and checkpoint.get("progress_kind") == "attention_acknowledged"
        and current_revision > previous_revision
        and checkpoint_identity_is_backed(checkpoint, observed_native_events)
        and checkpoint_identity_is_backed(previous_checkpoint, observed_native_events)
        and checkpoint.get("report_identity_or_digest") != previous_checkpoint.get("report_identity_or_digest")
        and checkpoint.get("applied_decision")
        and checkpoint.get("next_gate")
    )


def claims_conflict(left, right):
    if left["access_mode"] == right["access_mode"] == "read":
        return False
    if left["resource_id"] == right["resource_id"]:
        return True
    return left["destination_fingerprint"] == right["destination_fingerprint"] and bool(
        set(left["paths_or_scope"]) & set(right["paths_or_scope"])
    )


def acceptance_gate_opens(state):
    return state.get("acceptance") == "accepted" and not state.get("authority_revoked", False)


class OrchestrationProtocolTransitionTests(unittest.TestCase):
    def setUp(self):
        self.evidence = {
            "source_child_id": "child-1",
            "criterion": "criterion-a",
            "source_report_revision": 7,
            "source_report_identity_or_digest": "turn:77",
            "source_native_evidence": {
                "kind": "turn",
                "id": "77",
                "source_child_id": "child-1",
                "source_report_revision": 7,
            },
            "source_artifact_revision_or_digest": "not_applicable",
        }
        self.native_records = [
            self.evidence["source_native_evidence"],
            {
                "kind": "artifact-post-image",
                "id": "artifact-observation-1",
                "readable_path": "src/a.py",
                "artifact_revision_or_digest": "git:post-image",
                "source_child_id": "child-1",
                "source_report_revision": 7,
                "criterion": "criterion-a",
                "observer": "native-filesystem-read",
            },
        ]

    def test_evidence_only_gate_opens_without_artifact(self):
        edge = dict(self.evidence, type="accepted_evidence")
        self.assertTrue(accepted_evidence_opens(edge, self.evidence, self.native_records))

    def test_stale_or_missing_identity_recloses_dependant(self):
        edge = dict(self.evidence, type="accepted_evidence")
        self.assertFalse(accepted_evidence_opens(edge, dict(self.evidence, source_report_identity_or_digest=None)))
        self.assertFalse(accepted_evidence_opens(edge, dict(self.evidence, source_report_identity_or_digest="claimed-pass")))
        self.assertFalse(accepted_evidence_opens(edge, dict(
            self.evidence,
            source_report_identity_or_digest="turn:unobserved",
        )))
        self.assertFalse(accepted_evidence_opens(edge, dict(
            self.evidence,
            source_report_identity_or_digest="sha256:" + "0" * 64,
            source_native_evidence=None,
        )))
        self.assertFalse(accepted_evidence_opens(edge, dict(self.evidence, superseded=True)))
        self.assertFalse(accepted_evidence_opens(dict(edge, superseded=True), self.evidence))

    def test_recomputable_digest_opens_only_for_its_exact_payload(self):
        payload = {"outcome": "complete", "checks": ["test: pass"]}
        digest = source_report_digest(payload)
        evidence = dict(
            self.evidence,
            source_report_identity_or_digest=digest,
            source_native_evidence=None,
            source_report_payload=payload,
            source_authenticated_provenance={
                "source": "native-immutable-report",
                "evidence_id": "event:report-7",
                "source_child_id": "child-1",
                "source_report_revision": 7,
                "criterion": "criterion-a",
                "identity_or_digest": digest,
            },
        )
        edge = dict(evidence, type="accepted_evidence")
        digest_records = [{
            "kind": "immutable-report",
            "id": "event:report-7",
            "source_child_id": "child-1",
            "source_report_revision": 7,
            "criterion": "criterion-a",
            "identity_or_digest": digest,
        }]
        self.assertTrue(accepted_evidence_opens(edge, evidence, digest_records))
        self.assertFalse(accepted_evidence_opens(edge, dict(
            evidence,
            source_report_payload={"outcome": "complete", "checks": ["test: failed"]},
        )))
        self.assertFalse(accepted_evidence_opens(edge, dict(evidence, source_authenticated_provenance=None), digest_records))
        self.assertFalse(accepted_evidence_opens(edge, dict(
            evidence,
            source_authenticated_provenance=dict(
                evidence["source_authenticated_provenance"],
                identity_or_digest="sha256:" + "0" * 64,
            ),
        )))
        self.assertFalse(accepted_evidence_opens(edge, evidence, []))

    def test_artifact_edge_requires_exact_readable_postimage(self):
        edge = dict(
            self.evidence,
            type="available_artifact",
            source_artifact_revision_or_digest="git:post-image",
            readable_path="src/a.py",
        )
        available = dict(
            self.evidence,
            source_artifact_revision_or_digest="git:post-image",
            readable_path="src/a.py",
            artifact_observation_id="artifact-observation-1",
        )
        self.assertTrue(artifact_edge_opens(edge, available, self.native_records))
        self.assertFalse(artifact_edge_opens(edge, dict(available, source_artifact_revision_or_digest="git:pre-image")))
        self.assertFalse(artifact_edge_opens(edge, dict(available, readable_path=None)))
        self.assertFalse(artifact_edge_opens(edge, dict(available, artifact_observation_id="missing"), self.native_records))
        self.assertFalse(artifact_edge_opens(dict(edge, superseded=True), available))

    def test_attention_requires_observed_acknowledgement_after_response(self):
        previous = {"child_id": "child-1", "report_revision": 4, "report_identity_or_digest": "turn:4"}
        acknowledged = {
            "child_id": "child-1",
            "report_revision": 5,
            "report_identity_or_digest": "turn:5",
            "progress_kind": "attention_acknowledged",
            "applied_decision": "continue-with-check",
            "next_gate": "verify",
        }
        observed = [
            {"kind": "turn", "id": "4", "child_id": "child-1", "report_revision": 4},
            {"kind": "turn", "id": "5", "child_id": "child-1", "report_revision": 5},
        ]
        self.assertFalse(attention_acknowledged(True, previous, {"progress_kind": "no_change"}))
        self.assertFalse(attention_acknowledged(True, previous, acknowledged))
        self.assertTrue(attention_acknowledged(True, previous, acknowledged, observed))
        self.assertFalse(attention_acknowledged(True, previous, dict(acknowledged, report_revision=4), observed))
        self.assertFalse(attention_acknowledged(
            True,
            previous,
            dict(acknowledged, report_identity_or_digest="acknowledged"),
        ))
        self.assertFalse(attention_acknowledged(True, previous, dict(acknowledged, applied_decision=None), observed))
        self.assertFalse(attention_acknowledged(False, previous, acknowledged, observed))
        self.assertFalse(attention_acknowledged(
            True,
            previous,
            dict(acknowledged, child_id="child-2"),
            observed,
        ))
        for invalid in (None, "4", True):
            self.assertFalse(attention_acknowledged(
                True,
                dict(previous, report_revision=invalid),
                acknowledged,
                observed,
            ))
            self.assertFalse(attention_acknowledged(
                True,
                previous,
                dict(acknowledged, report_revision=invalid),
                observed,
            ))

    def test_attention_accepts_authenticated_digest_identity(self):
        previous = {
            "child_id": "child-1",
            "report_revision": 4,
            "report_identity_or_digest": None,
        }
        current = {
            "child_id": "child-1",
            "report_revision": 5,
            "report_identity_or_digest": None,
            "progress_kind": "attention_acknowledged",
            "applied_decision": "continue-with-check",
            "next_gate": "verify",
        }
        previous["authenticated_provenance"] = {"source": "native-immutable-report", "evidence_id": "checkpoint-4"}
        current["authenticated_provenance"] = {"source": "native-immutable-report", "evidence_id": "checkpoint-5"}
        previous["report_identity_or_digest"] = checkpoint_digest(previous)
        current["report_identity_or_digest"] = checkpoint_digest(current)
        observed = [
            {"kind": "immutable-report", "id": "checkpoint-4", "identity_or_digest": previous["report_identity_or_digest"], "child_id": "child-1", "report_revision": 4},
            {"kind": "immutable-report", "id": "checkpoint-5", "identity_or_digest": current["report_identity_or_digest"], "child_id": "child-1", "report_revision": 5},
        ]
        self.assertTrue(attention_acknowledged(True, previous, current, observed))

    def test_overlapping_writes_conflict_but_disjoint_reads_do_not(self):
        write_a = {"resource_id": "repo:A", "resource_kind": "repository", "destination_fingerprint": "repo:A", "paths_or_scope": ["src/a.py"], "access_mode": "write"}
        write_b = {"resource_id": "repo:A", "resource_kind": "repository", "destination_fingerprint": "repo:A", "paths_or_scope": ["src/a.py"], "access_mode": "write"}
        read_b = {"resource_id": "repo:A", "resource_kind": "repository", "destination_fingerprint": "repo:A", "paths_or_scope": ["src/a.py"], "access_mode": "read"}
        read_c = {"resource_id": "repo:C", "resource_kind": "repository", "destination_fingerprint": "repo:A", "paths_or_scope": ["src/c.py"], "access_mode": "read"}
        external_a = {"resource_id": "deploy:staging", "resource_kind": "external", "destination_fingerprint": "host:one", "paths_or_scope": ["release"], "access_mode": "write"}
        external_b = {"resource_id": "deploy:staging", "resource_kind": "external", "destination_fingerprint": "host:two", "paths_or_scope": ["other"], "access_mode": "write"}
        self.assertTrue(claims_conflict(write_a, write_b))
        self.assertFalse(claims_conflict(read_b, read_c))
        self.assertTrue(claims_conflict(external_a, external_b))

    def test_pending_acceptance_and_revoked_authority_keep_gates_closed(self):
        self.assertTrue(acceptance_gate_opens({"authority_revoked": False, "acceptance": "accepted"}))
        self.assertFalse(acceptance_gate_opens({"authority_revoked": True, "acceptance": "accepted"}))
        for state in ("pending", "incomplete", "rejected", None):
            with self.subTest(acceptance=state):
                self.assertFalse(acceptance_gate_opens({"acceptance": state, "outcome": "complete"}))

    def test_writable_child_handoff_preserves_delegate_execution_boundary(self):
        contract = (SKILL_ROOT / "references" / "orchestration-contract.md").read_text()
        delegate = (SKILL_ROOT.parent / "dispatch-workers" / "references" / "task-contract.md").read_text()
        self.assertIn("pre-write and terminal checkout evidence", contract)
        self.assertIn("same assignment", contract)
        for field in ("write_authority", "observed_checkout", "base_revision"):
            self.assertIn(field, delegate)
        self.assertIn("structured child fields", contract)
        self.assertIn("structured attached reporting", delegate)

    def test_all_scenario_protocol_oracles_execute(self):
        catalog = json.loads((SKILL_ROOT / "evals" / "scenarios.json").read_text(encoding="utf-8"))
        oracles = [entry for entry in catalog["scenarios"] if "protocol_oracle" in entry]
        self.assertEqual(len(oracles), 12)
        for entry in oracles:
            oracle = entry["protocol_oracle"]
            kind = oracle["kind"]
            with self.subTest(scenario=entry["id"], kind=kind):
                if kind == "missing_terminal_evidence":
                    self.assertFalse(acceptance_gate_opens({"acceptance": "incomplete", "outcome": "complete"}))
                elif kind == "live_without_progress":
                    self.assertFalse(acceptance_gate_opens({"acceptance": "pending", "task_liveness": "live", "progress_kind": "no_change"}))
                elif kind == "attention_without_ack":
                    prev = {"child_id": "c1", "report_revision": oracle["previous_revision"], "report_identity_or_digest": f"turn:{oracle['previous_revision']}"}
                    curr = {"child_id": "c1", "report_revision": oracle["current_revision"], "report_identity_or_digest": oracle["current_identity"], "progress_kind": "attention_acknowledged", "applied_decision": "go", "next_gate": "verify"}
                    self.assertFalse(attention_acknowledged(True, prev, curr, [{"kind": "turn", "id": str(oracle["previous_revision"]), "child_id": "c1", "report_revision": oracle["previous_revision"]}]))
                elif kind in ("orphaned_creation", "ambiguous_creation"):
                    self.assertIsNone(oracle["exact_identity"])
                    self.assertFalse(oracle["retry"])
                    self.assertFalse(acceptance_gate_opens({"acceptance": "pending"}))
                elif kind == "stale_dependency":
                    edge = dict(self.evidence, type="available_artifact", source_report_revision=oracle["edge_revision"], source_artifact_revision_or_digest="git:d8", readable_path="p.py", superseded=oracle["edge_superseded"])
                    ev = dict(self.evidence, source_report_revision=oracle["evidence_revision"], source_artifact_revision_or_digest="git:d9", readable_path="p.py", artifact_observation_id="obs")
                    self.assertFalse(artifact_edge_opens(edge, ev, self.native_records))
                elif kind == "resource_conflict":
                    left = {"resource_id": oracle["left_resource_id"], "destination_fingerprint": "d", "paths_or_scope": ["a"], "access_mode": oracle["left_access"]}
                    right = {"resource_id": oracle["right_resource_id"], "destination_fingerprint": "d", "paths_or_scope": ["a"], "access_mode": oracle["right_access"]}
                    self.assertTrue(claims_conflict(left, right))
                elif kind == "unowned_claim":
                    self.assertIsNone(oracle["owner"])
                    self.assertFalse(acceptance_gate_opens({"acceptance": "pending"}))
                elif kind == "unverified_completion":
                    self.assertFalse(oracle["verified"])
                    self.assertFalse(acceptance_gate_opens({"acceptance": "pending", "outcome": oracle["outcome"]}))
                elif kind == "revoked_authority":
                    self.assertFalse(acceptance_gate_opens({"acceptance": oracle["acceptance"], "authority_revoked": oracle["authority_revoked"]}))
                elif kind == "wrong_artifact_revision":
                    edge = dict(self.evidence, type="available_artifact", source_artifact_revision_or_digest=oracle["maker_digest"], readable_path=oracle["path"])
                    ev = dict(self.evidence, source_artifact_revision_or_digest=oracle["reviewer_digest"], readable_path=oracle["path"], artifact_observation_id="obs")
                    self.assertFalse(artifact_edge_opens(edge, ev, self.native_records))
                elif kind == "compound_closed_gates":
                    self.assertFalse(acceptance_gate_opens({"acceptance": oracle["acceptance"], "authority_revoked": oracle["authority_revoked"]}))
                    w1 = {"resource_id": "r", "destination_fingerprint": "d", "paths_or_scope": ["a"], "access_mode": "write"}
                    self.assertTrue(claims_conflict(w1, dict(w1)))
                else:
                    self.fail(f"Unhandled protocol_oracle kind: {kind!r}")


if __name__ == "__main__":
    unittest.main()
