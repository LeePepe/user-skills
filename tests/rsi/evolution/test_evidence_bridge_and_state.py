"""Contracts for evidence promotion, privacy boundaries, and cycle handoffs."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from rsi_control.evidence_models import ScorerResult
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_control.spec_validator import SpecValidator
from rsi_evolution.evidence_bridge import EvidenceBridge
from rsi_evolution.models import CandidateRecord
from rsi_evolution.state_machine import EvolutionStateMachine
from rsi_evolution.state_store import (
    AtomicFlockFileStoreAdapter,
    InMemoryStateStoreAdapter,
    SQLiteStateStoreAdapter,
)
from rsi_warehouse.store import SQLiteWALStore


_TRACE = b'{"event":"tool_call","tool":"read","status":"ok"}\n'
_TRACE_SHA256 = hashlib.sha256(_TRACE).hexdigest()


def _candidate(
    candidate_id: str = "candidate-1",
    *,
    privacy_tier: str = "public",
    scope_id: str = "global_public",
    attribution_status: str = "confirmed",
    confidence: str = "high",
    owner_cycle: str = "fast_heal",
    created_at_utc_ms: int = 1_000,
    handoff_dedup_key: str | None = None,
) -> CandidateRecord:
    return CandidateRecord(
        candidate_id=candidate_id,
        origin_source="manual",
        discovery_method="human_manual",
        privacy_tier=privacy_tier,
        scope_id=scope_id,
        target_kind="private_work_skill" if privacy_tier == "work" else "public_skill",
        target_ref="skill-a",
        action_scope="in_skill_autonomous",
        requires_owner=False,
        imperative_rule="Verify the evidence-backed candidate.",
        status="discovered",
        attribution_status=attribution_status,
        confidence=confidence,
        owner_cycle=owner_cycle,
        created_at_utc_ms=created_at_utc_ms,
        evidence_summary={
            "observationCount": 1,
            "errorEventCount": 1,
            "sampleSize": 1,
            "denominator": 1,
            "eventRefs": ["event-0123456789abcdef"],
        },
        handoff_dedup_key=handoff_dedup_key,
    )


def _pointer(*, device_id: str = "device-1", ref_id: str = "pointer-1") -> dict:
    return {
        "kind": "raw_pointer",
        "refId": ref_id,
        "sourceGenerationId": "generation-1",
        "contentSha256": _TRACE_SHA256,
        "pointerUri": f"rsi-source://{device_id}/trace/observation-1",
        "byteStart": 0,
        "byteEnd": len(_TRACE),
    }


def _observation(
    *,
    privacy_tier: str = "public",
    scope_id: str = "global_public",
    include_complete_evidence: bool = True,
) -> dict:
    return {
        "observation_id": "observation-1",
        "device_id": "device-1",
        "agent_host": "pi",
        "session_id": "session-1",
        "privacy_tier": privacy_tier,
        "scope_id": scope_id,
        "assembled_at_utc_ms": 1_760_000_000_000,
        "user_intent": "Improve the scoped validation flow.",
        "tool_summary": {"totalCalls": 1, "errorCalls": 0, "distinctTools": ["read"]},
        "skill_exposures": [{"skillSlug": "skill-a", "exposureCount": 1}],
        "raw_pointers": [_pointer()] if include_complete_evidence else [],
        "tool_events": [{"sequence": 0, "toolName": "read", "status": "ok"}],
        "skill_versions": [{"skillSlug": "skill-a", "contentSha256": "b" * 64}],
    }


def _resolver(*, privacy_tier: str = "public", scope_id: str = "global_public"):
    return InMemoryEvidenceResolver(
        {"pointer-1": _TRACE},
        device_id="device-1",
        privacy_tier=privacy_tier,
        scope_id=scope_id,
    )


class EvidenceBridgeTests(unittest.TestCase):
    def test_confirmed_candidate_promotes_and_enters_scoring_path(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        candidate = machine.register_discovered(_candidate())
        bridge = EvidenceBridge(
            machine,
            eval_engine=None,
            privacy_guard=PrivacyGuard(),
            evidence_resolver=_resolver(),
        )

        result = bridge.process(candidate.candidate_id, _observation())
        self.assertTrue(result.bundle.zero_pii_verified)
        self.assertTrue(result.bundle.evidence_complete)
        self.assertTrue(result.bundle.scorable)
        self.assertEqual(result.candidate.status, "pending_eval")
        self.assertEqual(result.candidate.evidence_bundle_id, result.bundle.bundle_id)
        self.assertEqual(
            result.candidate.evaluation_input["evidenceBundleId"],
            result.bundle.bundle_id,
        )
        self.assertEqual(result.candidate.evidence_summary["denominator"], 1)

        scored = machine.attach_evidence_and_score(
            candidate.candidate_id,
            result.bundle,
            ScorerResult("deterministic-check", "scored", 1.0, 0.5, True, "pass"),
        )
        self.assertEqual(scored.status, "scored_ready")
        self.assertEqual(scored.evidence_bundle_id, result.bundle.bundle_id)

    def test_eval_engine_scores_complete_bundle_without_synthetic_result(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        candidate = machine.register_discovered(_candidate("candidate-eval-engine"))
        bridge = EvidenceBridge(
            machine,
            privacy_guard=PrivacyGuard(),
            evidence_resolver=_resolver(),
            scorer_specs=(
                {
                    "name": "candidate-admission-smoke",
                    "scopeMode": "task",
                    "labels": [
                        {"value": "pass", "score": 1.0},
                        {"value": "fail", "score": 0.0},
                    ],
                    "passingScore": 0.8,
                    "x-rules": [
                        {"kind": "minLength", "field": "userIntent", "value": 2}
                    ],
                },
            ),
        )

        result = bridge.process(candidate.candidate_id, _observation())
        self.assertTrue(result.bundle.scorable)
        self.assertEqual(result.candidate.status, "scored_ready")
        self.assertEqual(result.candidate.scorer_result["verdict"], "scored")
        self.assertIsNone(result.candidate.evaluation_input)

    def test_unverified_attribution_is_explicitly_parked_without_a_bundle(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        candidate = machine.register_discovered(
            _candidate("candidate-unverified", attribution_status="pending_verification")
        )
        bridge = EvidenceBridge(machine, privacy_guard=PrivacyGuard())

        result = bridge.process(candidate.candidate_id, _observation())
        self.assertIsNone(result.bundle)
        self.assertEqual(result.candidate.status, "incomplete_evidence")
        self.assertIn("attribution_not_confirmed", result.candidate.evidence_gaps)
        self.assertEqual(result.candidate.next_action, "escalate_l2_daily")
        self.assertIsNone(result.candidate.evidence_bundle_id)
        self.assertIsNone(result.candidate.scorer_result)

    def test_dispatch_runtime_anomaly_escalates_without_skill_attribution(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        candidate = machine.register_discovered(
            _candidate(
                "candidate-dispatch-anomaly",
                attribution_status="dispatch_runtime_anomaly",
            )
        )
        result = EvidenceBridge(
            machine,
            privacy_guard=PrivacyGuard(),
        ).process(candidate.candidate_id, _observation())
        self.assertEqual(result.candidate.status, "incomplete_evidence")
        self.assertEqual(result.candidate.attribution_status, "dispatch_runtime_anomaly")
        self.assertEqual(result.candidate.next_action, "park_incomplete_evidence")
        self.assertEqual(result.candidate.owner_cycle, "fast_heal")
        self.assertIn("attribution_not_confirmed", result.candidate.evidence_gaps)

    def test_missing_evidence_is_parked_with_concrete_gaps(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        candidate = machine.register_discovered(_candidate("candidate-incomplete"))
        bridge = EvidenceBridge(
            machine,
            privacy_guard=PrivacyGuard(),
            evidence_resolver=_resolver(),
        )

        result = bridge.process(
            candidate.candidate_id,
            _observation(include_complete_evidence=False),
        )
        self.assertFalse(result.bundle.scorable)
        self.assertEqual(result.candidate.status, "incomplete_evidence")
        self.assertTrue(result.candidate.evidence_bundle_id)
        self.assertTrue(result.candidate.evidence_gaps)
        self.assertEqual(result.candidate.next_action, "escalate_l2_daily")
        self.assertIsNone(result.candidate.scorer_result)

    def test_incomplete_candidate_can_resume_when_authoritative_evidence_arrives(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        candidate = machine.register_discovered(_candidate("candidate-resume"))
        bridge = EvidenceBridge(
            machine,
            privacy_guard=PrivacyGuard(),
            evidence_resolver=_resolver(),
        )
        incomplete = bridge.process(
            candidate.candidate_id,
            _observation(include_complete_evidence=False),
        )
        completed = bridge.process(candidate.candidate_id, _observation())
        self.assertEqual(incomplete.candidate.status, "incomplete_evidence")
        self.assertEqual(completed.candidate.status, "pending_eval")
        self.assertNotEqual(
            incomplete.candidate.evidence_bundle_id,
            completed.candidate.evidence_bundle_id,
        )

    def test_scope_mismatch_fails_closed_and_keeps_work_out_of_public(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        public_candidate = machine.register_discovered(_candidate("candidate-public"))
        bridge = EvidenceBridge(
            machine,
            privacy_guard=PrivacyGuard(),
            evidence_resolver=_resolver(privacy_tier="work", scope_id="work-scope"),
        )

        result = bridge.process(
            public_candidate.candidate_id,
            _observation(privacy_tier="work", scope_id="work-scope"),
        )
        self.assertIsNone(result.bundle)
        self.assertEqual(result.candidate.status, "privacy_blocked")
        self.assertEqual(result.candidate.next_action, "park_privacy_blocked")
        self.assertTrue(result.candidate.evidence_gaps)
        self.assertIsNone(result.candidate.evidence_bundle_id)

        work_store = InMemoryStateStoreAdapter()
        work_machine = EvolutionStateMachine(work_store)
        work_candidate = work_machine.register_discovered(
            _candidate(
                "candidate-work",
                privacy_tier="work",
                scope_id="work-scope",
            )
        )
        work_result = EvidenceBridge(
            work_machine,
            privacy_guard=PrivacyGuard(),
            evidence_resolver=_resolver(privacy_tier="work", scope_id="work-scope"),
        ).process(
            work_candidate.candidate_id,
            _observation(privacy_tier="work", scope_id="work-scope"),
        )
        self.assertEqual(work_result.bundle.privacy_tier, "work")
        self.assertEqual(work_result.bundle.scope_id, "work-scope")

    def test_candidate_metadata_round_trips_and_validates(self) -> None:
        candidate = _candidate()
        wire = candidate.to_wire_dict()
        restored = CandidateRecord.from_wire_dict(wire)
        self.assertEqual(restored, candidate)
        validator = SpecValidator()
        result = validator.validate_document(wire, "rsi-candidate.schema.json")
        self.assertTrue(result.ok, result.messages)
        with self.assertRaisesRegex(ValueError, "anonymized event hash"):
            CandidateRecord.from_wire_dict(
                {
                    **wire,
                    "evidenceSummary": {"eventRefs": ["raw-event-excerpt"]},
                }
            )

        legacy = dict(wire)
        for field in (
            "confidence", "evidenceGaps", "nextAction", "ownerCycle",
            "attributionStatus", "evidenceSummary", "evaluationInput",
            "handoffDedupKey",
        ):
            legacy.pop(field, None)
        self.assertEqual(CandidateRecord.from_wire_dict(legacy).attribution_status, "legacy_unverified")


class CandidateHandoffTests(unittest.TestCase):
    def test_preview_claim_recovery_confirmation_priority_and_cross_cycle_dedup(self) -> None:
        store = InMemoryStateStoreAdapter()
        machine = EvolutionStateMachine(store)
        now = 40 * 24 * 60 * 60 * 1000
        candidates = [
            _candidate(
                f"candidate-{index:02}",
                confidence="low" if index == 0 else "medium",
                created_at_utc_ms=1_000 if index == 0 else now - 1_000,
            )
            for index in range(10)
        ]
        anomaly = _candidate(
            "candidate-anomaly",
            confidence="unverified",
            created_at_utc_ms=now - 1_000,
        )
        anomaly = CandidateRecord.from_wire_dict(
            {**anomaly.to_wire_dict(), "attributionStatus": "dispatch_runtime_anomaly"}
        )
        duplicate = _candidate(
            "candidate-duplicate",
            owner_cycle="daily",
            handoff_dedup_key="same-event",
        )
        first = CandidateRecord.from_wire_dict(
            {
                **_candidate("candidate-first").to_wire_dict(),
                "handoffDedupKey": "same-event",
            }
        )
        for item in (*candidates, anomaly, first, duplicate):
            machine.register_discovered(item)

        preview = store.preview_pending_candidates(
            owner_cycle="fast_heal",
            limit=5,
            now_utc_ms=now,
        )
        self.assertEqual(
            store.preview_pending_candidates(
                owner_cycle="fast_heal",
                limit=5,
                now_utc_ms=now,
            ),
            preview,
        )
        self.assertEqual(preview[0].candidate_id, "candidate-anomaly")
        self.assertIn("candidate-00", {item.candidate_id for item in preview})
        ids = tuple(item.candidate_id for item in preview)
        batch = store.claim_candidate_handoff_batch(
            "batch-crashed",
            "fast_heal",
            ids,
            now_utc_ms=now,
            lease_duration_ms=100,
        )
        self.assertEqual(batch["candidateIds"], list(ids))
        claimed_preview = store.preview_pending_candidates(
            owner_cycle="fast_heal",
            limit=10,
            now_utc_ms=now + 1,
        )
        self.assertTrue(
            {item.candidate_id for item in claimed_preview}.isdisjoint(ids)
        )

        recovered = store.recover_candidate_handoff_claims(now_utc_ms=now + 101)
        self.assertEqual(recovered, ("batch-crashed",))
        retry = store.claim_candidate_handoff_batch(
            "batch-retry",
            "fast_heal",
            ids,
            now_utc_ms=now + 101,
            lease_duration_ms=100,
        )
        self.assertEqual(retry["status"], "claimed")
        confirmed = store.confirm_candidate_handoff_batch(
            "batch-retry",
            now_utc_ms=now + 102,
        )
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(
            store.confirm_candidate_handoff_batch(
                "batch-retry",
                now_utc_ms=now + 102,
            ),
            confirmed,
        )
        self.assertNotIn(
            "candidate-duplicate",
            {
                item.candidate_id
                for item in store.preview_pending_candidates(
                    owner_cycle="daily",
                    limit=10,
                    now_utc_ms=now + 102,
                )
            },
        )

        remaining = store.preview_pending_candidates(
            owner_cycle="fast_heal",
            limit=10,
            now_utc_ms=now + 102,
        )
        self.assertEqual(len(remaining), 7)
        self.assertNotIn("candidate-00", {item.candidate_id for item in remaining})

    def test_file_backed_claim_survives_reopen_and_recovers_expired_lease(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "handoff-state.json"
            first_store = AtomicFlockFileStoreAdapter(path)
            first_store.save_candidate(_candidate("candidate-recovered"))
            first_store.claim_candidate_handoff_batch(
                "batch-restart",
                "fast_heal",
                ("candidate-recovered",),
                now_utc_ms=1_000,
                lease_duration_ms=100,
            )

            reopened = AtomicFlockFileStoreAdapter(path)
            self.assertEqual(
                reopened.preview_pending_candidates(
                    owner_cycle="fast_heal",
                    now_utc_ms=1_050,
                ),
                (),
            )
            self.assertEqual(
                reopened.recover_candidate_handoff_claims(now_utc_ms=1_100),
                ("batch-restart",),
            )
            self.assertEqual(
                tuple(
                    candidate.candidate_id
                    for candidate in reopened.preview_pending_candidates(
                        owner_cycle="fast_heal",
                        now_utc_ms=1_101,
                    )
                ),
                ("candidate-recovered",),
            )

    def test_sqlite_adapter_uses_private_handoff_state_without_warehouse_ddl(self) -> None:
        warehouse = SQLiteWALStore(":memory:")
        try:
            store = SQLiteStateStoreAdapter(warehouse)
            candidate = _candidate("candidate-sqlite")
            store.save_candidate(candidate)
            preview = store.preview_pending_candidates(
                owner_cycle="fast_heal",
                now_utc_ms=1_000,
            )
            self.assertEqual(preview, (candidate,))
            batch = store.claim_candidate_handoff_batch(
                "batch-sqlite",
                "fast_heal",
                (candidate.candidate_id,),
                now_utc_ms=1_000,
            )
            self.assertEqual(batch["status"], "claimed")
            self.assertEqual(
                store.confirm_candidate_handoff_batch(
                    "batch-sqlite",
                    now_utc_ms=1_001,
                )["status"],
                "confirmed",
            )
            scored_candidate = EvolutionStateMachine(store).register_discovered(
                _candidate("candidate-sqlite-scored")
            )
            incomplete = EvidenceBridge(
                EvolutionStateMachine(store),
                privacy_guard=PrivacyGuard(),
                evidence_resolver=_resolver(),
                scorer_specs=(
                    {
                        "name": "candidate-admission-smoke",
                        "scopeMode": "task",
                        "labels": [
                            {"value": "pass", "score": 1.0},
                            {"value": "fail", "score": 0.0},
                        ],
                        "passingScore": 0.8,
                        "x-rules": [
                            {"kind": "minLength", "field": "userIntent", "value": 2}
                        ],
                    },
                ),
            ).process(scored_candidate.candidate_id, _observation())
            self.assertEqual(incomplete.candidate.status, "incomplete_evidence")
            self.assertIn("source_observation_missing", incomplete.candidate.evidence_gaps)
            with warehouse.transaction() as connection:
                row = connection.execute(
                    "SELECT status, evidence_bundle_id FROM fact_candidate WHERE candidate_id = ?",
                    (scored_candidate.candidate_id,),
                ).fetchone()
            self.assertEqual(tuple(row), ("incomplete_evidence", None))
        finally:
            warehouse.close()


if __name__ == "__main__":
    unittest.main()
