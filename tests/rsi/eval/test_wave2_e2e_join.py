#!/usr/bin/env python3
"""Wave 2 Join Barrier End-to-End Integration Tests (W2-A + W2-B + W2-C)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from rsi_control.spec_models import OpenFactoryExecutionProfile
from rsi_control.spec_validator import SpecValidator
from rsi_eval import (
    DeterministicRuleJudgeAdapter,
    JevFastJudgeAdapter,
    JevTasteClassifier,
    LLMJudgeAdapter,
    OpenFactoryLocalProfile,
    PrivacyGuard,
    ScorerRunner,
    WarehouseShadowTrialEvaluator,
    load_and_validate_tuning_config,
)
from rsi_eval.jev_fast_judge import DeterministicJevClient
from rsi_eval.privacy_guard import InMemoryEvidenceResolver
from rsi_evolution.models import CandidateRecord, OutcomeEvent, OutcomeLedgerEntry, TrialPolicySnapshot
from rsi_evolution.state_store import AtomicFlockFileStoreAdapter, SQLiteStateStoreAdapter
from rsi_warehouse.collectors import PiCollectorAdapter
from rsi_warehouse.models import SessionKey
from rsi_warehouse.warehouse import RSIWarehouse


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "traces"


class TestWave2EndToEndJoin(unittest.TestCase):
    def test_w2_full_pipeline_warehouse_jev_funnel_taste_shadow_and_state_stores(self) -> None:
        tuning_path = REPO_ROOT / "rsi" / "config" / "tuning.json"
        tuning = load_and_validate_tuning_config(tuning_path)
        self.assertEqual(tuning["defaultDisclosureLevel"], "L0")

        # Validate smoke benchmark + soft scorers against Open-Factory local profile
        profile = OpenFactoryLocalProfile(
            execution_profile=OpenFactoryExecutionProfile(
                allowed_runners=frozenset({"local", "local-worktree"}),
                allowed_workers=frozenset({"local-pi", "local-codex"}),
                allowed_blueprint_stages=frozenset(),
                supported_scope_modes=frozenset({"task"}),
            )
        )
        suite_doc = json.loads((REPO_ROOT / "benchmarks" / "rsi-smoke" / "suite.json").read_text("utf-8"))
        task_doc = json.loads((REPO_ROOT / "benchmarks" / "rsi-smoke" / "tasks" / "smoke-task.json").read_text("utf-8"))
        profile.validate_benchmark_suite(suite_doc)
        _refs, fp = profile.validate_task_and_repo_refs(task_doc)
        self.assertEqual(len(fp), 64)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pi_src = FIXTURES_DIR / "pi.jsonl"
            pi_raw = pi_src.read_bytes()
            pi_out = PiCollectorAdapter(
                known_public_skills=frozenset({"code-review", "skill-contract"}),
                trusted_public_repos=frozenset({"user-skills", "repo-public"}),
                trusted_public_scopes=frozenset({"global_public"}),
            ).collect(pi_src, device_id="dev-primary", now_utc_ms=1796947200000)

            guard = PrivacyGuard()
            with RSIWarehouse(tmp / "wh.db", promotion_verifier=guard.verify_promotion_proof) as wh:
                wh.store.sync_tuning_config(tuning, updated_at_utc_ms=1796947200000)
                receipt = wh.ingest(pi_out)
                sess = pi_out.sessions[0]
                draft = wh.export_evidence_draft(
                    session_ref=SessionKey(sess.device_id, sess.agent_host, sess.external_session_id),
                    eval_kind="candidate_admission",
                    assembled_at_utc_ms=1796947200000,
                    user_intent="Verify Wave 2 end-to-end funnel and state store integration",
                )
                draft_wire = draft.to_wire_dict()
                resolver = InMemoryEvidenceResolver()
                for ptr in list(draft_wire["dossier"]["rawPointers"]) + list(draft_wire["artifacts"]["rawPointers"]):
                    slice_bytes = pi_raw[ptr["byteStart"]:ptr["byteEnd"]]
                    self.assertEqual(hashlib.sha256(slice_bytes).hexdigest(), ptr["contentSha256"])
                    resolver.register(
                        ptr["refId"],
                        slice_bytes,
                        device_id=draft_wire["deviceId"],
                        privacy_tier=draft_wire["privacyTier"],
                        scope_id=draft_wire["scopeId"],
                    )
                bundle = guard.promote_draft(draft_wire, bundle_id="bundle-w2-join-1", evidence_resolver=resolver)
                self.assertTrue(bundle.scorable)
                canonical_json, promo_proof = guard.issue_promotion_proof(bundle)
                wh.store.record_evidence_bundle(
                    canonical_json,
                    receipt.batch_id,
                    promotion_proof=promo_proof,
                )

                # 3-Tier Funnel with REAL W2-A JevFastJudgeAdapter wired into W2-B ScorerRunner:
                # Case A: high-confidence L1.5 -> L2 MUST NOT be invoked!
                l2_calls: list[str] = []

                def _l2_judge(b, spec):
                    l2_calls.append(spec["slug"])
                    ref_id = b.artifacts.raw_pointers[0].ref_id
                    return {
                        "label": "pass",
                        "score": 0.9,
                        "citations": [ref_id],
                        "rationale": f"Verified by L2 with evidence={ref_id}.",
                    }

                fast_high = JevFastJudgeAdapter(
                    client=DeterministicJevClient({"label": "pass", "confidence": 0.92, "margin": 0.60}),
                    tuning=tuning,
                )
                runner_high = ScorerRunner(
                    judges=(DeterministicRuleJudgeAdapter(), fast_high, LLMJudgeAdapter(_l2_judge)),
                    privacy_guard=guard,
                )
                scorer_spec = {
                    "slug": "owner-taste",
                    "name": "Owner Taste",
                    "passingScore": 0.70,
                    "prompt": "Check universal taste alignment.",
                    "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
                }
                report_high = runner_high.run(bundle, (scorer_spec,))
                self.assertEqual(report_high.aggregate_status, "pass")
                self.assertEqual(l2_calls, [], "High-confidence L1.5 MUST NOT escalate to L2")

                # Case B: grey-zone L1.5 -> MUST escalate to L2!
                fast_grey = JevFastJudgeAdapter(
                    client=DeterministicJevClient({"label": "uncertain", "confidence": 0.52, "margin": 0.10}),
                    tuning=tuning,
                )
                runner_grey = ScorerRunner(
                    judges=(DeterministicRuleJudgeAdapter(), fast_grey, LLMJudgeAdapter(_l2_judge)),
                    privacy_guard=guard,
                )
                report_grey = runner_grey.run(bundle, (scorer_spec,))
                self.assertEqual(report_grey.aggregate_status, "pass")
                self.assertEqual(l2_calls, ["owner-taste"], "Grey-zone L1.5 MUST escalate to L2")

                # TasteClassifier 3-bucket check
                tc = JevTasteClassifier(
                    client=DeterministicJevClient({"label": "universal_taste", "confidence": 0.91, "margin": 0.55}),
                    tuning=tuning,
                )
                t_res = tc.classify("Keep deep modules small and cohesive.", domain="architecture_code")
                self.assertEqual(t_res.bucket, "universal_taste")
                self.assertTrue(t_res.persistable_as_rubric)
                rubric = tc.build_rubric_document(
                    rubric_id="deep-module-taste",
                    display_name="Deep Module Taste",
                    classification=t_res,
                    principles=("Prefer deep modules with narrow interfaces.",),
                    jev_questions=(),
                )
                self.assertTrue(SpecValidator().validate_document(rubric, "rsi-taste-rubric.schema.json").ok)

                # Shadow evaluator refuses hard_gate promotion
                shadow_eval = WarehouseShadowTrialEvaluator(wh.store, tuning_path=tuning_path)
                with self.assertRaises(ValueError):
                    shadow_eval.evaluate_shadow_trial(
                        trial_id="t-1",
                        current_tier="shadow_trial",
                        requested_tier="hard_gate",
                    )

                # W2-C StateStore (AtomicFlockFileStoreAdapter + SQLiteStateStoreAdapter) schema-valid persistence
                cand = CandidateRecord(
                    candidate_id="cand-w2-join-1",
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    privacy_tier="public",
                    scope_id="global_public",
                    target_kind="public_skill",
                    target_ref="skills/code-review/SKILL.md",
                    action_scope="in_skill_autonomous",
                    requires_owner=False,
                    imperative_rule="Always cite file:line findings.",
                    status="scored_ready",
                    evidence_bundle_id=bundle.bundle_id,
                    scorer_result=report_high.scorer_results[0].to_wire_dict(),
                    ttl_expires_at="2026-12-25T00:00:00Z",
                    created_at_utc_ms=1796947200000,
                    updated_at_utc_ms=1796947200000,
                )
                self.assertTrue(SpecValidator().validate_document(cand.to_wire_dict(), "rsi-candidate.schema.json").ok)

                file_store = AtomicFlockFileStoreAdapter(tmp / "state.json")
                file_store.save_candidate(cand)
                self.assertEqual(file_store.get_candidate(cand.candidate_id).status, "scored_ready")

                outcome = OutcomeLedgerEntry(
                    outcome_id="out-w2-join-1",
                    candidate_id=cand.candidate_id,
                    origin_source="fast_sql",
                    privacy_tier="public",
                    scope_id="global_public",
                    target_kind="public_skill",
                    action_scope="in_skill_autonomous",
                    requires_owner=False,
                    evidence_bundle_id=bundle.bundle_id,
                    evaluation_state="awaiting_exposure",
                    deployment_state="pr_opened",
                    fixed_commit_sha="a" * 40,
                    min_verification_samples=5,
                    observed_samples=1,
                    unique_exposure_ids=("exp-1",),
                    trial_deadline="2026-12-25T00:00:00Z",
                    trial_policy_snapshot=TrialPolicySnapshot(auto_merge_blocked_by_trial=True),
                    events=(
                        OutcomeEvent(
                            event_id="evt-1",
                            event_seq=1,
                            actor="rsi_eval",
                            from_evaluation_state=None,
                            to_evaluation_state="awaiting_exposure",
                            from_deployment_state=None,
                            to_deployment_state="pr_opened",
                            evidence_bundle_id=bundle.bundle_id,
                            occurred_at_utc_ms=1796947200000,
                            reason="Ready PR opened during active 2-week trial",
                        ),
                    ),
                )
                self.assertTrue(SpecValidator().validate_document(outcome.to_wire_dict(), "rsi-outcome-ledger.schema.json").ok)
                file_store.save_outcome(outcome)
                loaded = file_store.get_outcome(outcome.outcome_id)
                self.assertTrue(loaded.trial_policy_snapshot.auto_merge_blocked_by_trial)

                # Confirm SQLiteStateStoreAdapter uses SQLiteWALStore cleanly
                sql_store = SQLiteStateStoreAdapter(wh.store)
                sql_store.save_candidate(cand)
                self.assertEqual(sql_store.get_candidate(cand.candidate_id).candidate_id, cand.candidate_id)


if __name__ == "__main__":
    unittest.main()
