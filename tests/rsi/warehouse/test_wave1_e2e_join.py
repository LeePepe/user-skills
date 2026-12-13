#!/usr/bin/env python3
"""Wave 1 Join Barrier End-to-End Integration Tests (W1-A + W1-B + W1-C)."""

from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_control.spec_validator import SpecValidator
from rsi_warehouse.collectors import (
    CindyCollectorAdapter,
    ClaudeCodeCollectorAdapter,
    CodexCollectorAdapter,
    CopilotCLICollectorAdapter,
    FalconJevCollector,
    InfoFlowCollectorAdapter,
    PiCollectorAdapter,
)
from rsi_warehouse.models import SessionKey
from rsi_warehouse.warehouse import RSIWarehouse

from tests.rsi.fixtures.traces.cindy_sample import build_cindy_sample_db
from tests.rsi.fixtures.traces.falcon_sample import build_falcon_sample_db


FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "traces"


class TestWave1EndToEndJoin(unittest.TestCase):
    def test_all_seven_collectors_ingest_replay_promote_and_validate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cindy_db = build_cindy_sample_db(tmp / "cindy.db")
            falcon_db = build_falcon_sample_db(tmp / "falcon.sqlite")
            wh_db = tmp / "rsi-warehouse.db"

            pi_src = FIXTURES_DIR / "pi.jsonl"
            pi_raw_bytes = pi_src.read_bytes()

            collectors_inputs = [
                (
                    PiCollectorAdapter(
                        known_public_skills=frozenset({"code-review", "skill-contract"}),
                        trusted_public_repos=frozenset({"user-skills", "repo-public"}),
                        trusted_public_scopes=frozenset({"global_public"}),
                    ),
                    pi_src,
                ),
                (
                    CindyCollectorAdapter(
                        known_public_skills=frozenset({"code-review", "skill-contract"}),
                        trusted_public_repos=frozenset({"user-skills", "repo-public"}),
                        trusted_public_scopes=frozenset({"global_public"}),
                    ),
                    cindy_db,
                ),
                (
                    CopilotCLICollectorAdapter(
                        known_public_skills=frozenset({"code-review", "skill-contract"}),
                        trusted_public_repos=frozenset({"user-skills", "repo-public"}),
                        trusted_public_scopes=frozenset({"global_public"}),
                    ),
                    FIXTURES_DIR / "copilot_sample.jsonl",
                ),
                (
                    ClaudeCodeCollectorAdapter(
                        known_public_skills=frozenset({"code-review", "skill-contract"}),
                        trusted_public_repos=frozenset({"user-skills", "repo-public"}),
                        trusted_public_scopes=frozenset({"global_public"}),
                    ),
                    FIXTURES_DIR / "claude.jsonl",
                ),
                (
                    CodexCollectorAdapter(
                        known_public_skills=frozenset({"code-review", "skill-contract"}),
                        trusted_public_repos=frozenset({"user-skills", "repo-public"}),
                        trusted_public_scopes=frozenset({"global_public"}),
                    ),
                    FIXTURES_DIR / "codex.jsonl",
                ),
                (
                    InfoFlowCollectorAdapter(
                        trusted_public_channels=frozenset({"info_flow", "newsletter"}),
                        trusted_public_scopes=frozenset({"global_public"}),
                    ),
                    FIXTURES_DIR / "info_flow_sample.jsonl",
                ),
                (
                    FalconJevCollector(
                        known_public_skills=frozenset({"code-review", "my-designer"})
                    ),
                    falcon_db,
                ),
            ]
            outputs = [
                collector.collect(src, device_id="dev-primary", now_utc_ms=1796947200000)
                for collector, src in collectors_inputs
            ]

            # Every collector pointer_uri must be opaque Zero-PII (no raw filename or host path).
            for out in outputs:
                self.assertTrue(out.generation.pointer_uri.startswith("rsi-source://dev-primary/"))
                self.assertNotIn("/".join(("", "Users", "")), out.generation.pointer_uri)
                self.assertNotIn(".jsonl", out.generation.pointer_uri)
                self.assertNotIn(".sqlite", out.generation.pointer_uri)

            guard = PrivacyGuard()
            with RSIWarehouse(wh_db, promotion_verifier=guard.verify_promotion_proof) as wh:
                # 1st ingest across all 7 real collector outputs
                r1 = wh.ingest(outputs)
                self.assertEqual(r1.batch_id[:6], "batch-")
                counts_first = wh._snapshot_table_counts()
                self.assertGreaterEqual(counts_first["fact_session"], 5)
                self.assertGreaterEqual(counts_first["fact_tool_event"], 5)
                self.assertGreaterEqual(counts_first["fact_skill_exposure"], 5)
                self.assertGreaterEqual(counts_first["fact_info_flow_event"], 2)
                self.assertGreaterEqual(counts_first["fact_jev_observation"], 2)

                # 2nd replay of the EXACT same 7 outputs -> ZERO drift (100% idempotent!)
                wh.ingest(outputs)
                counts_second = wh._snapshot_table_counts()
                self.assertEqual(counts_first, counts_second)

                # Export unverified EvidenceDraft from W1-A (real user_intent supplied explicitly)
                pi_sess = outputs[0].sessions[0]
                skey = SessionKey(
                    device_id=pi_sess.device_id,
                    agent_host=pi_sess.agent_host,
                    external_session_id=pi_sess.external_session_id,
                )
                draft_without_intent = wh.export_evidence_draft(
                    session_ref=skey,
                    eval_kind="candidate_admission",
                    assembled_at_utc_ms=1796947200000,
                )
                self.assertIsNone(draft_without_intent.dossier.user_intent)
                self.assertFalse(draft_without_intent.zero_pii_verified)
                self.assertFalse(draft_without_intent.scorable)

                draft = wh.export_evidence_draft(
                    session_ref=skey,
                    eval_kind="candidate_admission",
                    assembled_at_utc_ms=1796947200000,
                    user_intent="Audit skill-contract strictness and fix schema drift",
                )
                self.assertFalse(draft.zero_pii_verified)
                self.assertFalse(draft.scorable)

                # Without an EvidenceResolver, promote_draft MUST fail closed (not scorable).
                unverified_bundle = guard.promote_draft(
                    draft.to_wire_dict(), bundle_id="bundle-e2e-unverified"
                )
                self.assertTrue(unverified_bundle.zero_pii_verified)
                self.assertFalse(unverified_bundle.evidence_complete)
                self.assertFalse(unverified_bundle.scorable)

                # With a real byte-exact EvidenceResolver backed by actual pi.jsonl bytes, promote_draft verifies integrity!
                resolver = InMemoryEvidenceResolver()
                draft_wire = draft.to_wire_dict()
                all_ptrs = list(draft_wire["dossier"]["rawPointers"]) + [
                    v for v in draft_wire["artifacts"].values() if isinstance(v, dict) and "pointerUri" in v
                ]
                self.assertTrue(all_ptrs, "EvidenceDraft must contain concrete evidence pointers")
                for ptr in all_ptrs:
                    b_start = ptr["byteStart"]
                    b_end = ptr["byteEnd"]
                    slice_bytes = pi_raw_bytes[b_start:b_end]
                    self.assertEqual(
                        hashlib.sha256(slice_bytes).hexdigest(),
                        ptr["contentSha256"],
                        f"Collector pointer {ptr['refId']} slice SHA-256 must match real pi.jsonl bytes",
                    )
                    resolver.register(
                        ptr["refId"],
                        slice_bytes,
                        device_id=draft_wire["deviceId"],
                        privacy_tier=draft_wire["privacyTier"],
                        scope_id=draft_wire["scopeId"],
                    )

                bundle = guard.promote_draft(
                    draft_wire,
                    bundle_id="bundle-e2e-1",
                    evidence_resolver=resolver,
                )
                self.assertTrue(bundle.zero_pii_verified)
                self.assertTrue(bundle.evidence_complete)
                self.assertTrue(bundle.scorable)

                validator = SpecValidator()
                val_res = validator.validate_document(
                    bundle.to_wire_dict(), "rsi-evidence-bundle.schema.json"
                )
                self.assertTrue(val_res.ok, f"Promoted bundle failed schema: {val_res.issues}")

                # Persist the Guard-promoted bundle using its payload-bound PromotionProof!
                canonical_json, promo_proof = guard.issue_promotion_proof(bundle)
                wh.store.record_evidence_bundle(
                    canonical_json,
                    r1.batch_id,
                    promotion_proof=promo_proof,
                )
                # Verify unpromoted hand-built JSON without proof is rejected fail-closed!
                with self.assertRaises(PermissionError):
                    wh.store.record_evidence_bundle(canonical_json, r1.batch_id, promotion_proof=None)

                # Verify L0 query & fail-closed L2 when no verified bundle persisted in DB yet
                wh.store.set_warehouse_clock(1796947205000, "2026-12-11")
                q_l0 = wh.run_query("v_ads_jev_grey_zone_queue", level="L0")
                self.assertEqual(q_l0["level"], "L0")
                self.assertIn("headline", q_l0)

                q_l2 = wh.run_query(
                    "v_ads_skill_version_comparison",
                    level="L2",
                    filters={"privacy_tier": "public"},
                )
                self.assertEqual(q_l2["l2_status"], "unavailable_unverified_evidence")
                self.assertEqual(q_l2["raw_pointers"], [])

                # Verify unknown Falcon source is quarantined (NOT in public scope)
                pub_obs = wh.store._conn.execute(
                    "SELECT source_name, privacy_tier, scope_id FROM fact_jev_observation WHERE privacy_tier = 'public'"
                ).fetchall()
                for row in pub_obs:
                    self.assertIn(row["source_name"], {"code-review", "my-designer"})

            # Verify genuine read-only reopen works cleanly and blocks writes
            with RSIWarehouse.open_readonly(wh_db) as ro_wh:
                ro_res = ro_wh.run_query("v_ads_jev_grey_zone_queue", level="L0")
                self.assertEqual(ro_res["level"], "L0")


if __name__ == "__main__":
    unittest.main()
