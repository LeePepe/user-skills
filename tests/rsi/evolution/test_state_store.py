"""Contract and concurrency tests for all canonical StateStore adapters."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from rsi_control.privacy_guard import PrivacyGuard
from rsi_control.spec_validator import SpecValidator
from rsi_evolution.models import (
    CANDIDATE_STATUSES,
    DEPLOYMENT_STATES,
    EVALUATION_STATES,
    CandidateRecord,
    OutcomeEvent,
    OutcomeLedgerEntry,
    TrialPolicySnapshot,
)
from rsi_evolution.state_store import (
    AtomicFlockFileStoreAdapter,
    InMemoryStateStoreAdapter,
    SQLiteStateStoreAdapter,
)
from rsi_warehouse.store import SQLiteWALStore


def _candidate(index: object = 1, *, status: str = "discovered") -> CandidateRecord:
    evidence_id = None if status not in {
        "incomplete_evidence", "pending_eval", "scored_ready", "needs_owner_decision", "promoted_to_outcome"
    } else f"bundle-{index}"
    scorer = None
    if status == "incomplete_evidence":
        scorer = {
            "scorerSlug": "candidate-contract",
            "verdict": "incomplete_evidence",
            "score": None,
            "passingScore": None,
            "passed": None,
            "label": None,
        }
    elif status in ("scored_ready", "needs_owner_decision", "promoted_to_outcome"):
        scorer = {
            "scorerSlug": "candidate-contract",
            "verdict": "scored",
            "score": 0.9,
            "passingScore": 0.8,
            "passed": True,
            "label": "pass",
        }
    evaluation_input = (
        {
            "inputKind": "evidence_bundle",
            "evidenceBundleId": evidence_id,
            "requestedTier": "L1_deterministic",
            "scorerConfiguration": "pending",
        }
        if status == "pending_eval"
        else None
    )
    evidence_gaps = ("privacy_guard_rejected",) if status == "privacy_blocked" else ()
    owner = status == "needs_owner_decision"
    return CandidateRecord(
        candidate_id=f"candidate-{index}",
        origin_source="manual",
        discovery_method="human_manual",
        scope_id="global_public" if not owner else "work-scope",
        target_kind="public_skill" if not owner else "whole_skill_create",
        target_ref=f"skill-{index}",
        action_scope="in_skill_autonomous" if not owner else "create_new_skill",
        privacy_tier="public" if not owner else "work",
        requires_owner=owner,
        imperative_rule="Verify the candidate state contract",
        status=status,
        evidence_bundle_id=evidence_id,
        scorer_result=scorer,
        evidence_gaps=evidence_gaps,
        next_action="park_privacy_blocked" if status == "privacy_blocked" else "escalate_l2_daily",
        evaluation_input=evaluation_input,
        created_at_utc_ms=1000,
        updated_at_utc_ms=1000,
    )


def _outcome(
    outcome_id: str = "outcome-1",
    *,
    evaluation_state: str = "observed",
    deployment_state: str = "unchanged",
    samples: tuple[str, ...] = (),
) -> OutcomeLedgerEntry:
    evidence_needed = evaluation_state in {
        "confirmed", "intervened", "awaiting_exposure", "preliminary", "verified"
    }
    fixed = "a" * 40 if evaluation_state in ("preliminary", "verified") else None
    return OutcomeLedgerEntry(
        outcome_id=outcome_id,
        candidate_id=f"candidate-for-{outcome_id}",
        origin_source="manual",
        privacy_tier="public",
        scope_id="global_public",
        target_kind="public_skill",
        action_scope="in_skill_autonomous",
        requires_owner=False,
        evidence_bundle_id="bundle-1" if evidence_needed else None,
        evaluation_state=evaluation_state,
        deployment_state=deployment_state,
        fixed_commit_sha=fixed,
        min_verification_samples=5,
        observed_samples=len(samples),
        unique_exposure_ids=samples,
        trial_deadline="2030-01-15T00:00:00Z",
        trial_policy_snapshot=TrialPolicySnapshot(),
        created_at_utc_ms=1000,
        updated_at_utc_ms=1000,
    )


class StateStoreContractMixin:
    make_store: object

    def _save_candidate(self, store, candidate):
        return store.save_candidate(candidate)

    def _save_outcome(self, store, entry):
        return store.save_outcome(entry)

    def test_candidate_states_are_wire_aligned_and_round_trip(self) -> None:
        validator = SpecValidator()
        store = self.make_store()
        for index, state in enumerate(CANDIDATE_STATUSES, 1):
            candidate = _candidate(index, status=state)
            result = validator.validate_document(candidate.to_wire_dict(), "rsi-candidate.schema.json")
            self.assertTrue(result.ok, [issue.message for issue in result.issues])
            self.assertEqual(self._save_candidate(store, candidate), candidate)
            self.assertEqual(store.get_candidate(candidate.candidate_id), candidate)
        self.assertEqual(len(store.list_candidates()), len(CANDIDATE_STATUSES))
        self.assertEqual(store.list_candidates(status="discovered"), (store.get_candidate("candidate-1"),))

    def test_outcome_axes_are_wire_aligned_and_round_trip(self) -> None:
        validator = SpecValidator()
        store = self.make_store()
        for evaluation_state in EVALUATION_STATES:
            for deployment_state in DEPLOYMENT_STATES:
                with self.subTest(evaluation_state=evaluation_state, deployment_state=deployment_state):
                    verified = evaluation_state in ("preliminary", "verified")
                    samples = tuple(f"seed-{evaluation_state}-{i}" for i in range(5)) if verified else ()
                    if verified and deployment_state != "deployed":
                        with self.assertRaisesRegex(ValueError, "require deployed state"):
                            _outcome(evaluation_state=evaluation_state, deployment_state=deployment_state, samples=samples)
                        invalid_wire = _outcome(evaluation_state=evaluation_state, deployment_state="deployed", samples=samples).to_wire_dict()
                        invalid_wire["deploymentState"] = deployment_state
                        self.assertFalse(validator.validate_document(invalid_wire, "rsi-outcome-ledger.schema.json").ok)
                        continue
                    entry = _outcome(
                        f"outcome-{evaluation_state}-{deployment_state}",
                        evaluation_state=evaluation_state, deployment_state=deployment_state, samples=samples,
                    )
                    entry = replace(entry, events=(OutcomeEvent(
                        event_id=f"event-{entry.outcome_id}", event_seq=1, actor="contract-test",
                        from_evaluation_state=None, to_evaluation_state=evaluation_state,
                        from_deployment_state=None, to_deployment_state=deployment_state,
                        evidence_bundle_id=entry.evidence_bundle_id, occurred_at_utc_ms=1000,
                    ),))
                    result = validator.validate_document(entry.to_wire_dict(), "rsi-outcome-ledger.schema.json")
                    self.assertTrue(result.ok, [issue.message for issue in result.issues])
                    saved = self._save_outcome(store, entry)
                    self.assertEqual(saved, replace(entry, updated_at_utc_ms=saved.updated_at_utc_ms))
                    self.assertEqual(store.get_outcome(entry.outcome_id), saved)
        self.assertEqual(len(store.list_outcomes()), 44)

    def test_event_and_exposure_double_replay_is_idempotent(self) -> None:
        store = self.make_store()
        self._save_outcome(store, _outcome())
        event = OutcomeEvent(
            event_id="event-1", event_seq=1, actor="contract-test",
            from_evaluation_state=None, to_evaluation_state="observed",
            from_deployment_state=None, to_deployment_state="unchanged",
            evidence_bundle_id=None, occurred_at_utc_ms=1001,
        )
        first = store.append_outcome_event("outcome-1", event)
        second = store.append_outcome_event("outcome-1", event)
        self.assertEqual(len(first.events), 1)
        self.assertEqual(len(second.events), 1)
        for _ in range(2):
            store.record_verification_exposure("outcome-1", "exposure-1")
        final = store.get_outcome("outcome-1")
        assert final is not None
        self.assertEqual(final.unique_exposure_ids, ("exposure-1",))
        self.assertEqual(final.observed_samples, 1)

    def test_observed_outcome_accepts_first_evidence_transition(self) -> None:
        store = self.make_store()
        self._save_outcome(store, _outcome())
        event = OutcomeEvent(
            event_id="event-evidence", event_seq=1, actor="contract-test",
            from_evaluation_state=None, to_evaluation_state="confirmed",
            from_deployment_state=None, to_deployment_state="unchanged",
            evidence_bundle_id="bundle-1", occurred_at_utc_ms=1001,
        )
        result = store.append_outcome_event("outcome-1", event)
        self.assertEqual(result.evidence_bundle_id, "bundle-1")
        self.assertEqual(result.evaluation_state, "confirmed")

    def test_conflicting_event_id_replay_is_rejected(self) -> None:
        store = self.make_store()
        self._save_outcome(store, _outcome())
        event = OutcomeEvent(
            event_id="event-conflict", event_seq=1, actor="contract-test",
            from_evaluation_state=None, to_evaluation_state="observed",
            from_deployment_state=None, to_deployment_state="unchanged",
            evidence_bundle_id=None, occurred_at_utc_ms=1001,
        )
        store.append_outcome_event("outcome-1", event)
        with self.assertRaisesRegex(ValueError, "Conflicting replay"):
            store.append_outcome_event("outcome-1", replace(event, actor="different-actor"))

    def test_outcome_evidence_bundle_is_write_once(self) -> None:
        store = self.make_store()
        entry = replace(_outcome(), evidence_bundle_id="bundle-1")
        saved = self._save_outcome(store, entry)
        for evidence_id in ("bundle-2", None):
            with self.subTest(evidence_bundle_id=evidence_id):
                with self.assertRaisesRegex(ValueError, "evidence_bundle_id.*immutable"):
                    store.save_outcome(replace(saved, evidence_bundle_id=evidence_id))
                self.assertEqual(store.get_outcome(entry.outcome_id), saved)

    def test_verified_and_trial_policy_physical_invariants(self) -> None:
        with self.assertRaises(ValueError):
            _outcome(evaluation_state="verified", deployment_state="deployed")
        with self.assertRaises(ValueError):
            TrialPolicySnapshot(auto_merge_blocked_by_trial=False)
        with self.assertRaises(ValueError):
            replace(_outcome(), fixed_commit_sha="A" * 40)


class EvolutionModelValidationTests(unittest.TestCase):
    def test_candidate_wire_rejects_non_string_coercion(self) -> None:
        wire = _candidate().to_wire_dict()
        wire["candidateId"] = 123
        with self.assertRaisesRegex(TypeError, "exact string"):
            CandidateRecord.from_wire_dict(wire)

    def test_outcome_wire_rejects_non_string_and_non_int_coercion(self) -> None:
        wire = _outcome().to_wire_dict()
        wire["outcomeId"] = None
        with self.assertRaisesRegex(TypeError, "exact string"):
            OutcomeLedgerEntry.from_wire_dict(wire)
        wire = _outcome().to_wire_dict()
        wire["minVerificationSamples"] = True
        with self.assertRaisesRegex(TypeError, "exact integer"):
            OutcomeLedgerEntry.from_wire_dict(wire)

    def test_candidate_rejects_conflicting_scorer_result(self) -> None:
        candidate = _candidate(status="scored_ready")
        with self.assertRaisesRegex(ValueError, "passed must equal"):
            replace(candidate, scorer_result=dict(candidate.scorer_result or {}, passed=False))


class InMemoryStateStoreContractTests(StateStoreContractMixin, unittest.TestCase):
    def make_store(self):
        return InMemoryStateStoreAdapter()


class FileStateStoreContractTests(StateStoreContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "private" / "state.json"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def make_store(self):
        return AtomicFlockFileStoreAdapter(self.path)

    def test_file_permissions_are_strict(self) -> None:
        self.make_store().save_candidate(_candidate())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(Path(f"{self.path}.lock").stat().st_mode), 0o600)

    def test_atomic_writes_without_follow_symlinks_chmod_support(self) -> None:
        real_chmod = os.chmod

        def linux_chmod(path, mode, **kwargs):
            self.assertNotIn("follow_symlinks", kwargs)
            return real_chmod(path, mode, **kwargs)

        with patch.object(os, "supports_follow_symlinks", set()), patch.object(os, "chmod", side_effect=linux_chmod):
            raw_path = self.path.parent / "raw.bin"
            AtomicFlockFileStoreAdapter.atomic_write_bytes(raw_path, b"private bytes")
            self.assertEqual(raw_path.read_bytes(), b"private bytes")
            store = self.make_store()
            self.assertEqual(store.save_candidate(_candidate()), _candidate())
            self.assertEqual(store.get_candidate(_candidate().candidate_id), _candidate())
        for path in (raw_path, self.path, self.path.with_name(self.path.name + ".lock")):
            self.assertEqual(stat.S_IMODE(os.lstat(path).st_mode), 0o600)

    def test_symlink_state_path_is_rejected(self) -> None:
        self.path.parent.mkdir(parents=True)
        target = self.path.parent / "target.json"
        target.write_text("{}", encoding="utf-8")
        self.path.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "symlink"):
            AtomicFlockFileStoreAdapter(self.path)

    def test_symlink_lock_path_is_rejected(self) -> None:
        self.path.parent.mkdir(parents=True)
        target = self.path.parent / "target.lock"
        target.write_text("", encoding="utf-8")
        Path(f"{self.path}.lock").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "symlink"):
            AtomicFlockFileStoreAdapter(self.path)


class SQLiteStateStoreContractTests(StateStoreContractMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.warehouse = SQLiteWALStore(":memory:")
        self._seed_real_evidence_and_exposures()

    def tearDown(self) -> None:
        self.warehouse.close()

    def _seed_bundle(self, bundle_id: str, *, privacy_tier: str = "public", scope_id: str = "global_public") -> None:
        draft = {
            "schemaVersion": "rsi-spec/v1", "draftId": f"draft-{bundle_id}",
            "evalKind": "candidate_admission", "deviceId": "rsi-state-store-device",
            "privacyTier": privacy_tier, "scopeId": scope_id,
            "sourceObservationIds": [f"observation-{bundle_id}"],
            "userIntent": "Validate candidate state persistence",
            "dossier": None,
            "toolEvents": [], "skillVersions": [],
            "artifacts": {"rawPointers": []}, "zeroPiiVerified": False,
            "scorable": False, "missingArtifacts": [], "assembledAtUtcMs": 1000,
        }
        guard = PrivacyGuard()
        bundle = guard.promote_draft(draft, bundle_id=bundle_id)
        canonical, _proof = guard.issue_promotion_proof(bundle)
        with self.warehouse.transaction() as conn:
            conn.execute("""
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk, is_revoked
                ) VALUES (?, ?, ?, ?, 1, ?, ?, 0, ?, ?, ?, ?, NULL, 0)
                """, (
                    bundle.bundle_id, bundle.eval_kind, bundle.privacy_tier, bundle.scope_id,
                    int(bundle.evidence_complete), int(bundle.scorable),
                    hashlib.sha256(canonical.encode("utf-8")).hexdigest(), canonical,
                    bundle.assembled_at_utc_ms, "rsi-state-store-batch-v1",
                ))

    def _seed_real_evidence_and_exposures(self) -> None:
        self.make_store()
        for index in range(1, len(CANDIDATE_STATUSES) + 1):
            if index == 5:
                self._seed_bundle(f"bundle-{index}", privacy_tier="work", scope_id="work-scope")
            else:
                self._seed_bundle(f"bundle-{index}")
        now = 1000
        with self.warehouse.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO dim_agent_host (agent_host, display_name, log_format, supports_skill_exposure, supports_token_usage, created_at_utc_ms) VALUES ('pi', 'state-store tests', 'synthetic', 1, 0, ?)", (now,))
            conn.execute("INSERT OR IGNORE INTO dim_model_harness (harness_type, model_id, provider_family, reasoning_level, created_at_utc_ms) VALUES ('contract_test', 'model', 'local', 'none', ?)", (now,))
            harness_sk = conn.execute("SELECT model_harness_sk FROM dim_model_harness WHERE harness_type='contract_test'").fetchone()[0]
            conn.execute("INSERT INTO ods_source_generation (device_id, source_kind, agent_host, source_natural_key, first_line_sha256, file_inode_token, generation_token, pointer_uri, last_known_size_bytes, first_seen_utc_ms, retention_status, first_batch_id) VALUES ('rsi-state-store-device', 'pi_session', 'pi', 'state-store-contract', ?, 'inode-contract', 'generation-contract', 'file://state-store-contract', 0, ?, 'available', 'rsi-state-store-batch-v1')", ("a" * 64, now))
            generation_id = conn.execute("SELECT generation_id FROM ods_source_generation WHERE generation_token='generation-contract'").fetchone()[0]
            conn.execute("INSERT INTO fact_session (device_id, agent_host, external_session_id, repo_id, privacy_tier, scope_id, model_harness_sk, started_at_utc_ms, ended_at_utc_ms, ingested_at_utc_ms, event_date_cst, is_bare_chat, turn_count, total_input_tokens, total_output_tokens, source_generation_id, byte_offset_start, byte_offset_end, span_truncated, excerpt_sha256, ingest_batch_id, updated_at_utc_ms) VALUES ('rsi-state-store-device', 'pi', 'state-store-contract', NULL, 'public', 'global_public', ?, ?, ?, ?, '1970-01-01', 1, 0, 0, 0, ?, 0, 0, 0, ?, 'rsi-state-store-batch-v1', ?)", (harness_sk, now, now, now, generation_id, "b" * 64, now))
            session_sk = conn.execute("SELECT session_sk FROM fact_session WHERE external_session_id='state-store-contract'").fetchone()[0]
            exposure_ids = {"exposure-1"} | {
                f"seed-{state}-{index}" for state in ("preliminary", "verified") for index in range(5)
            }
            for index, exposure_id in enumerate(sorted(exposure_ids), 1):
                conn.execute("INSERT INTO fact_skill_exposure (session_sk, device_id, agent_host, exposure_natural_id, skill_slug, privacy_tier, scope_id, skill_version_sk, version_resolution_status, rule_id, model_harness_sk, exposure_kind, artifact_rel_path, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, post_exposure_errors, edit_churn_lines, exposure_tokens, source_generation_id, byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id) VALUES (?, 'rsi-state-store-device', 'pi', ?, 'skill-1', 'public', 'global_public', NULL, 'unknown_historical', NULL, ?, 'skill_md', 'skills/skill-1/SKILL.md', ?, ?, '1970-01-01', 0, 0, 0, ?, 0, 0, ?, 'rsi-state-store-batch-v1')", (session_sk, exposure_id, harness_sk, now + index, now + index, generation_id, f"{index:x}".zfill(64)))

    def make_store(self):
        return SQLiteStateStoreAdapter(self.warehouse)

    def _save_candidate(self, store, candidate):
        if candidate.status == "promoted_to_outcome":
            store.save_candidate(replace(candidate, status="draft_evidence"))
            store.save_outcome(replace(
                _outcome(f"outcome-for-{candidate.candidate_id}"), candidate_id=candidate.candidate_id,
            ))
        return store.save_candidate(candidate)

    def _save_outcome(self, store, entry):
        if store.get_candidate(entry.candidate_id) is None:
            store.save_candidate(replace(_candidate(), candidate_id=entry.candidate_id))
        return store.save_outcome(entry)

    def test_scored_candidate_requires_bundle_row_before_projection(self) -> None:
        store = self.make_store()
        candidate = replace(
            _candidate(987, status="scored_ready"),
            evidence_bundle_id="bundle-not-registered",
        )
        with self.assertRaisesRegex(ValueError, "requires a registered EvidenceBundle"):
            store.save_candidate(candidate)

    def test_outcome_queue_and_event_sql_projection(self) -> None:
        store = self.make_store()
        entry = _outcome()
        candidate = replace(_candidate(status="discovered"), candidate_id=entry.candidate_id,
                            target_ref="skills/skill-1/SKILL.md", imperative_rule="Verify skill-1")
        store.save_candidate(candidate)
        self.assertEqual(store.save_outcome(entry), entry)
        event = OutcomeEvent(
            event_id="event-queue", event_seq=1, actor="contract-test",
            from_evaluation_state=None, to_evaluation_state="confirmed",
            from_deployment_state=None, to_deployment_state="unchanged",
            evidence_bundle_id="bundle-1", occurred_at_utc_ms=1001,
        )
        updated = store.append_outcome_event(entry.outcome_id, event)
        self.assertEqual(updated.evaluation_state, "confirmed")
        with self.warehouse.transaction() as conn:
            queue = conn.execute("SELECT skill_slug, evaluation_state, evidence_bundle_id FROM v_ads_active_evolution_queue WHERE outcome_id = ?", (entry.outcome_id,)).fetchone()
            event_row = conn.execute("SELECT from_evaluation_state, to_evaluation_state, evidence_bundle_id FROM fact_outcome_event WHERE outcome_id = ?", (entry.outcome_id,)).fetchone()
        self.assertEqual(tuple(queue), ("skill-1", "confirmed", "bundle-1"))
        self.assertEqual(tuple(event_row), (None, "confirmed", "bundle-1"))

    def test_existing_outcome_can_transition_to_verified_with_commit_and_exposures(self) -> None:
        store = self.make_store()
        for initial in ("observed", "awaiting_exposure"):
            for terminal in ("preliminary", "verified"):
                with self.subTest(initial=initial, terminal=terminal):
                    entry = _outcome(f"outcome-upsert-{initial}-{terminal}", evaluation_state=initial)
                    initial_event = OutcomeEvent(
                        event_id=f"initial-{entry.outcome_id}", event_seq=1, actor="contract-test",
                        from_evaluation_state=None, to_evaluation_state=initial,
                        from_deployment_state=None, to_deployment_state="unchanged",
                        evidence_bundle_id=entry.evidence_bundle_id, occurred_at_utc_ms=1000,
                    )
                    saved = self._save_outcome(store, replace(entry, events=(initial_event,)))
                    self.assertIsNone(saved.fixed_commit_sha)
                    transition = OutcomeEvent(
                        event_id=f"verify-{entry.outcome_id}", event_seq=2, actor="contract-test",
                        from_evaluation_state=initial, to_evaluation_state=terminal,
                        from_deployment_state="unchanged", to_deployment_state="deployed",
                        evidence_bundle_id="bundle-1", occurred_at_utc_ms=2000,
                    )
                    samples = tuple(f"seed-{terminal}-{i}" for i in range(5))
                    incoming = replace(
                        saved, evaluation_state=terminal, deployment_state="deployed",
                        evidence_bundle_id="bundle-1", fixed_commit_sha="a" * 40,
                        observed_samples=5, unique_exposure_ids=samples,
                        events=saved.events + (transition,),
                    )
                    result = store.save_outcome(incoming)
                    self.assertEqual(result, replace(incoming, updated_at_utc_ms=result.updated_at_utc_ms))
                    self.assertEqual(store.get_outcome(entry.outcome_id), result)
                    self.assertEqual(store.save_outcome(result).events, result.events)

    def test_cross_outcome_duplicate_event_id_is_rejected(self) -> None:
        store = self.make_store()
        first = self._save_outcome(store, _outcome())
        second = self._save_outcome(store, _outcome("outcome-2"))
        event = OutcomeEvent(
            event_id="shared-event", event_seq=1, actor="contract-test",
            from_evaluation_state=None, to_evaluation_state="observed",
            from_deployment_state=None, to_deployment_state="unchanged",
            evidence_bundle_id=None, occurred_at_utc_ms=1001,
        )
        first = store.append_outcome_event(first.outcome_id, event)
        message = "Conflicting replay or cross-outcome reuse for event_id"
        with self.assertRaisesRegex(ValueError, message):
            store.append_outcome_event(second.outcome_id, event)
        with self.assertRaisesRegex(ValueError, message):
            store.save_outcome(replace(second, events=(event,)))
        self.assertEqual(store.get_outcome(second.outcome_id), second)
        self.assertEqual(store.get_outcome(first.outcome_id), first)

    def test_non_promoted_candidates_do_not_bind_existing_outcome(self) -> None:
        store = self.make_store()
        for index, status in enumerate(CANDIDATE_STATUSES, 1):
            if status == "promoted_to_outcome":
                continue
            with self.subTest(status=status):
                candidate = _candidate(index, status=status)
                store.save_candidate(replace(candidate, status="draft_evidence"))
                self._save_outcome(store, replace(
                    _outcome(f"outcome-for-{index}"), candidate_id=candidate.candidate_id,
                    privacy_tier=candidate.privacy_tier, scope_id=candidate.scope_id,
                    target_kind=candidate.target_kind, action_scope=candidate.action_scope,
                    requires_owner=candidate.requires_owner,
                ))
                self.assertEqual(store.save_candidate(candidate), candidate)
                self.assertEqual(store.get_candidate(candidate.candidate_id), candidate)
                with self.warehouse.transaction() as conn:
                    row = conn.execute("SELECT outcome_id, promoted_at_utc_ms FROM fact_candidate WHERE candidate_id = ?", (candidate.candidate_id,)).fetchone()
                self.assertEqual(tuple(row), (None, None))

    def test_promoted_candidate_without_outcome_raises_value_error(self) -> None:
        store = self.make_store()
        candidate = _candidate(6, status="promoted_to_outcome")
        with self.assertRaisesRegex(ValueError, "Cannot save promoted_to_outcome candidate without an existing outcome in fact_evolution_outcome"):
            store.save_candidate(candidate)
        self.assertIsNone(store.get_candidate(candidate.candidate_id))

    def test_candidate_milestones_are_clamped_to_original_discovery(self) -> None:
        store = self.make_store()
        for status in ("promoted_to_outcome", "expired"):
            for existing in (False, True):
                with self.subTest(status=status, existing=existing):
                    candidate = replace(
                        _candidate(f"milestone-{status}-{existing}", status=status),
                        evidence_bundle_id="bundle-6", created_at_utc_ms=2000, updated_at_utc_ms=1000,
                    )
                    if existing:
                        store.save_candidate(replace(candidate, status="draft_evidence"))
                        candidate = replace(candidate, created_at_utc_ms=500)
                    if status == "promoted_to_outcome":
                        if not existing:
                            store.save_candidate(replace(candidate, status="draft_evidence"))
                        store.save_outcome(replace(_outcome(f"outcome-{candidate.candidate_id}"), candidate_id=candidate.candidate_id))
                    store.save_candidate(candidate)
                    with self.warehouse.transaction() as conn:
                        row = conn.execute("SELECT discovered_at_utc_ms, promoted_at_utc_ms, expired_at_utc_ms FROM fact_candidate WHERE candidate_id = ?", (candidate.candidate_id,)).fetchone()
                    self.assertEqual(tuple(row), (2000, 2000, None) if status == "promoted_to_outcome" else (2000, None, 2000))
                    self.assertEqual(store.get_candidate(candidate.candidate_id), candidate)

    def test_candidate_optional_wire_fields_round_trip(self) -> None:
        store = self.make_store()
        candidate = replace(
            _candidate(4, status="scored_ready"), target_ref="skills/skill-4/SKILL.md",
            ttl_expires_at="2030-01-15T00:00:00Z", ttl_expires_at_utc_ms=1894665600000,
            created_at="1970-01-01T00:00:01Z", updated_at="1970-01-01T00:00:02Z",
            updated_at_utc_ms=2000, taste_scope="universal_taste", constraint_tier="shadow_trial",
            evidence_refs=({
                "kind": "verify_output", "refId": "synthetic-evidence",
                "sourceGenerationId": "generation-contract", "contentSha256": "a" * 64,
                "pointerUri": "synthetic://state-store/verify-output", "byteStart": 0, "byteEnd": 1,
            },),
            jev_precheck={
                "jevRequestId": "jev-contract", "jevFingerprintSha256": "a" * 64,
                "confidence": 0.9, "margin": 0.8, "band": "high_confidence",
                "greyZoneEscalated": False,
            },
        )
        self.assertTrue(SpecValidator().validate_document(candidate.to_wire_dict(), "rsi-candidate.schema.json").ok)
        store.save_candidate(candidate)
        self.assertEqual(store.get_candidate(candidate.candidate_id), candidate)
        self.assertEqual(store.list_candidates(), (candidate,))
        for created, updated in ((None, None), (1000, None), (None, 2000), (0, 0)):
            with self.subTest(created_at_utc_ms=created, updated_at_utc_ms=updated):
                nullable = replace(candidate, created_at_utc_ms=created, updated_at_utc_ms=updated, constraint_tier=None)
                store.save_candidate(nullable)
                self.assertEqual(store.get_candidate(candidate.candidate_id), nullable)
                explicit_nulls = nullable.to_wire_dict()
                explicit_nulls.update(createdAtUtcMs=created, updatedAtUtcMs=updated, constraintTier=None)
                with self.warehouse.transaction() as conn:
                    conn.execute("UPDATE fact_candidate SET wire_payload_json = ? WHERE candidate_id = ?", (json.dumps(explicit_nulls), candidate.candidate_id))
                self.assertEqual(store.get_candidate(candidate.candidate_id), nullable)

    def test_candidate_relational_fields_override_stale_wire(self) -> None:
        store = self.make_store()
        candidate = _candidate(4, status="scored_ready")
        store.save_candidate(candidate)
        stale_wire = candidate.to_wire_dict()
        stale_wire.update({
            "candidateId": "stale-candidate", "originSource": "info_flow",
            "discoveryMethod": "info_flow_scanner", "scopeId": "stale-scope",
            "targetKind": "whole_skill_create", "actionScope": "create_new_skill",
            "privacyTier": "work", "requiresOwner": True, "status": "rejected",
            "evidenceBundleId": "bundle-2", "tasteScope": "product_taste",
        })
        with self.warehouse.transaction() as conn:
            conn.execute("UPDATE fact_candidate SET wire_payload_json = ? WHERE candidate_id = ?", (json.dumps(stale_wire), candidate.candidate_id))
        self.assertEqual(store.get_candidate(candidate.candidate_id), candidate)

    def test_candidate_without_valid_wire_precheck_does_not_fabricate_one(self) -> None:
        store = self.make_store()
        candidate = _candidate()
        store.save_candidate(candidate)
        invalid_prechecks = (
            {"jevRequestId": "jev-contract", "band": "grey_zone"},
            {"jevRequestId": "jev-contract", "jevFingerprintSha256": "a" * 64,
             "confidence": 2.0, "margin": 0.8, "band": "high_confidence", "greyZoneEscalated": False},
        )
        for precheck in (None,) + invalid_prechecks:
            with self.subTest(jev_precheck=precheck):
                wire = candidate.to_wire_dict()
                wire["jevPrecheck"] = precheck
                with self.warehouse.transaction() as conn:
                    conn.execute("UPDATE fact_candidate SET wire_payload_json = ?, jev_request_id = 'jev-contract', jev_band = 'grey_zone' WHERE candidate_id = ?", (None if precheck is None else json.dumps(wire), candidate.candidate_id))
                read = store.get_candidate(candidate.candidate_id)
                self.assertIsNotNone(read)
                self.assertIsNone(read.jev_precheck)
                self.assertTrue(SpecValidator().validate_document(read.to_wire_dict(), "rsi-candidate.schema.json").ok)

    def test_missing_verification_exposure_fails_closed(self) -> None:
        store = self.make_store()
        self._save_outcome(store, _outcome())
        with self.assertRaisesRegex(ValueError, "Verification exposure does not exist in warehouse fact_skill_exposure"):
            store.record_verification_exposure("outcome-1", "missing-exposure")


def _file_stress_worker(path: str, worker_id: int, candidate_count: int) -> None:
    store = AtomicFlockFileStoreAdapter(Path(path))
    for index in range(candidate_count):
        store.save_candidate(_candidate(f"proc-{worker_id}-{index}"))
    store.record_verification_exposure("stress-outcome", f"exposure-{worker_id}")


class AtomicFlockConcurrencyTests(unittest.TestCase):
    def test_multiprocess_append_has_no_lost_writes_or_corruption(self) -> None:
        context = multiprocessing.get_context("spawn")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "nested" / "state.json"
            store = AtomicFlockFileStoreAdapter(path)
            store.save_outcome(_outcome("stress-outcome"))
            processes = [context.Process(target=_file_stress_worker, args=(str(path), worker, 8)) for worker in range(4)]
            for process in processes:
                process.start()
            for process in processes:
                process.join(30)
                self.assertEqual(process.exitcode, 0)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(len(raw["candidates"]), 32)
            self.assertEqual(len(store.list_candidates()), 32)
            outcome = store.get_outcome("stress-outcome")
            assert outcome is not None
            self.assertEqual(outcome.observed_samples, 4)
            self.assertEqual(len(set(outcome.unique_exposure_ids)), 4)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
