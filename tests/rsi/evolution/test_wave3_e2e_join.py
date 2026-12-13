#!/usr/bin/env python3
"""Wave 3 Join Barrier End-to-End Integration Tests (W3-A + W3-B + W3-C)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from rsi_control import PrivacyGuard, RSIControl
from rsi_control.privacy_guard import InMemoryEvidenceResolver
from rsi_eval import DeterministicRuleJudgeAdapter, JevFastJudgeAdapter, ScorerRunner
from rsi_eval.jev_fast_judge import DeterministicJevClient
from rsi_evolution import (
    AuxiliarySourcePrivacyGate,
    CrossHostPrivacyDeniedError,
    DeliveryPolicy,
    DeliveryRouter,
    EvolutionStateMachine,
    PrimaryCrossHostReader,
    PrivateWorkSkillsRepoPRAdapter,
    PublicSkillsRepoPRAdapter,
    RepoLocalAgentsMDAdapter,
    SQLiteStateStoreAdapter,
)
from rsi_evolution.models import CandidateRecord
from rsi_warehouse.collectors import PiCollectorAdapter
from rsi_warehouse.models import SessionKey
from rsi_warehouse.warehouse import RSIWarehouse


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "traces"


class TestWave3EndToEndJoin(unittest.TestCase):
    def test_w3_full_loop_control_gates_delivery_trial_lock_and_cross_host_privacy(self) -> None:
        gates_doc = json.loads((REPO_ROOT / "rsi" / "config" / "gates.json").read_text("utf-8"))
        auto_doc = json.loads((REPO_ROOT / "rsi" / "config" / "automations.json").read_text("utf-8"))
        tuning_doc = json.loads((REPO_ROOT / "rsi" / "config" / "tuning.json").read_text("utf-8"))
        templates = auto_doc["templates"] if isinstance(auto_doc, dict) and "templates" in auto_doc else auto_doc

        control = RSIControl(gates_path_or_doc=gates_doc, tuning_path_or_doc=tuning_doc)
        plan = control.compile_schedules(templates, target_host="all", dry_run=True)
        self.assertEqual(len(plan.instances), 7)
        primary_ids = {inst.instance_id for inst in plan.instances if inst.host_role == "primary"}
        aux_ids = {inst.instance_id for inst in plan.instances if inst.host_role == "auxiliary"}
        self.assertEqual(len(primary_ids), 4)
        self.assertEqual(len(aux_ids), 3)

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
                wh.store.sync_tuning_config(tuning_doc, updated_at_utc_ms=1796947200000)
                wh.store.set_warehouse_clock(1796947205000, "2026-12-11")
                receipt = wh.ingest(pi_out)
                sess = pi_out.sessions[0]
                draft = wh.export_evidence_draft(
                    session_ref=SessionKey(sess.device_id, sess.agent_host, sess.external_session_id),
                    eval_kind="candidate_admission",
                    assembled_at_utc_ms=1796947200000,
                    user_intent="End-to-end Wave 3 gate + delivery + cross-host verification",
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
                bundle = guard.promote_draft(draft_wire, bundle_id="bundle-w3-join-1", evidence_resolver=resolver)
                canonical_json, promo_proof = guard.issue_promotion_proof(bundle)
                wh.store.record_evidence_bundle(canonical_json, receipt.batch_id, promotion_proof=promo_proof)

                # Score via W2 3-tier funnel
                runner = ScorerRunner(
                    judges=(
                        DeterministicRuleJudgeAdapter(),
                        JevFastJudgeAdapter(
                            client=DeterministicJevClient({"label": "pass", "confidence": 0.91, "margin": 0.58}),
                            tuning=tuning_doc,
                        ),
                    ),
                    privacy_guard=guard,
                )
                scorer_spec = {
                    "slug": "code-structure",
                    "name": "Code Structure",
                    "passingScore": 0.70,
                    "prompt": "Check code structure.",
                    "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
                }
                report = runner.run(bundle, (scorer_spec,))
                self.assertEqual(report.aggregate_status, "pass")

                # Advance Candidate through W3-A FSM on SQLiteStateStoreAdapter
                sql_store = SQLiteStateStoreAdapter(wh.store)
                fsm = EvolutionStateMachine(sql_store)
                cand = CandidateRecord(
                    candidate_id="cand-w3-join-1",
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    privacy_tier="public",
                    scope_id="global_public",
                    target_kind="public_skill",
                    target_ref="skills/code-review/SKILL.md",
                    action_scope="in_skill_autonomous",
                    requires_owner=False,
                    imperative_rule="Always verify file:line citations.",
                    status="discovered",
                    ttl_expires_at="2026-12-25T00:00:00Z",
                    created_at_utc_ms=1796947200000,
                    updated_at_utc_ms=1796947200000,
                )
                fsm.register_discovered(cand)
                fsm.attach_draft_evidence(cand.candidate_id, bundle.bundle_id)
                scored_cand = fsm.attach_evidence_and_score(
                    cand.candidate_id,
                    bundle,
                    report.scorer_results[0],
                )
                self.assertEqual(scored_cand.status, "scored_ready")

                # Evaluate W3-C Hard/Soft + Human GateEvaluator
                decision = control.evaluate_gates(
                    scored_cand.to_wire_dict(),
                    bundle,
                    report,
                    worktree_clean=True,
                    requested_action="open_pr",
                )
                self.assertTrue(decision.allowed)
                self.assertFalse(decision.requires_human_approval)
                self.assertTrue(decision.auto_merge_blocked_by_trial)

                # Deliver via W3-B DeliveryRouter (Ready PR, auto_merge locked OFF during active trial)
                opened: list[dict] = []

                def _pr_opener(**kwargs):
                    opened.append(dict(kwargs))
                    return "https://github.com/example/user-skills/pull/999"

                router = DeliveryRouter(
                    (
                        PublicSkillsRepoPRAdapter(pr_opener=_pr_opener),
                        PrivateWorkSkillsRepoPRAdapter(pr_opener=_pr_opener),
                        RepoLocalAgentsMDAdapter(pr_opener=_pr_opener),
                    )
                )
                deliv = router.deliver(
                    scored_cand,
                    bundle,
                    "--- a/skills/code-review/SKILL.md\n+++ b/skills/code-review/SKILL.md\n+Rule\n",
                    DeliveryPolicy(
                        host_role="primary",
                        trial_status="active",
                        auto_merge_enabled=False,
                        dry_run=False,
                    ),
                )
                self.assertEqual(deliv.status, "pr_opened")
                self.assertFalse(deliv.auto_merge_enabled)
                self.assertTrue(deliv.auto_merge_blocked_by_trial)
                self.assertEqual(len(opened), 1)
                self.assertFalse(opened[0]["auto_merge"])

                # Verify W3-B AuxiliarySourcePrivacyGate serves public L0/L1 and hard-denies work & L2
                aux_gate = AuxiliarySourcePrivacyGate(wh, host_role="auxiliary")
                primary_reader = PrimaryCrossHostReader(aux_gate)
                pub_res = primary_reader.query(
                    "v_ads_skill_version_comparison",
                    level="L1",
                )
                self.assertEqual(pub_res["level"], "L1")
                with self.assertRaises(CrossHostPrivacyDeniedError):
                    aux_gate.query(
                        "v_ads_skill_version_comparison",
                        level="L1",
                        privacy_tier="work",
                        scope_id="work_primary",
                    )
                with self.assertRaises(CrossHostPrivacyDeniedError):
                    aux_gate.query(
                        "v_ads_skill_version_comparison",
                        level="L2",
                        privacy_tier="public",
                        scope_id="global_public",
                    )


if __name__ == "__main__":
    unittest.main()
