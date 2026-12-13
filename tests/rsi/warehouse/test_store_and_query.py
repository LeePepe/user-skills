"""Unit tests for WarehouseStore, RSIWarehouse facade, drafts, and L0/L1/L2 CLI."""

from __future__ import annotations

from contextlib import redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_warehouse import (
    EvidenceDraft,
    EvidenceRef,
    RSIWarehouse,
    SessionDossierDraft,
    SessionKey,
    SkillExposureSummary,
    ToolSummary,
    WarehouseStore,
)
from rsi_warehouse.cli import build_smoke_fixture_batch, main as cli_main
from rsi_warehouse.collectors import FalconJevCollector


def _sha256(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _verify_promoted_bundle_proof(bundle_json: str, proof: object) -> bool:
    """Verify that bundle_json is byte-identical to a PrivacyGuard-minted EvidenceBundle."""
    if not isinstance(proof, EvidenceBundle) or proof.zero_pii_verified is not True:
        return False
    canonical = json.dumps(proof.to_wire_dict(), sort_keys=True, separators=(",", ":"))
    return canonical == bundle_json


def _promote_draft_with_guard(
    guard: PrivacyGuard,
    draft: dict[str, object],
    *,
    bundle_id: str,
) -> tuple[str, EvidenceBundle]:
    """Promote an EvidenceDraft via PrivacyGuard + InMemoryEvidenceResolver and return (bundle_json, proof)."""
    resolver = InMemoryEvidenceResolver()
    dev_id = str(draft["deviceId"])
    tier = str(draft["privacyTier"])
    scope = str(draft["scopeId"])
    ptrs: list[dict[str, object]] = []
    dossier = draft.get("dossier")
    if isinstance(dossier, dict) and isinstance(dossier.get("rawPointers"), list):
        ptrs.extend(dossier["rawPointers"])
    artifacts = draft.get("artifacts")
    if isinstance(artifacts, dict) and isinstance(artifacts.get("rawPointers"), list):
        ptrs.extend(artifacts["rawPointers"])
    seen_refs: set[str] = set()
    for ptr in ptrs:
        ref_id = str(ptr["refId"])
        if ref_id in seen_refs:
            continue
        seen_refs.add(ref_id)
        payload_bytes = f"evidence-bytes-{ref_id}".encode("utf-8")
        ptr["contentSha256"] = hashlib.sha256(payload_bytes).hexdigest()
        resolver.register(
            ref_id,
            payload_bytes,
            device_id=dev_id,
            privacy_tier=tier,
            scope_id=scope,
        )
    # Keep duplicate refIds (dossier + artifacts) synchronized with the exact registered bytes
    for ptr in ptrs:
        ref_id = str(ptr["refId"])
        ptr["contentSha256"] = hashlib.sha256(f"evidence-bytes-{ref_id}".encode("utf-8")).hexdigest()
    promoted = guard.promote_draft(draft, bundle_id=bundle_id, evidence_resolver=resolver)
    bundle_json = json.dumps(promoted.to_wire_dict(), sort_keys=True, separators=(",", ":"))
    return bundle_json, promoted


class TestWarehouseStoreAndQuery(unittest.TestCase):
    def test_file_wal_pragma_readback_and_readonly_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "warehouse" / "rsi_dw.sqlite"
            store = WarehouseStore(db_path)
            pragmas = store.verify_connection_pragmas()
            self.assertEqual(pragmas["foreign_keys"], 1)
            self.assertEqual(pragmas["recursive_triggers"], 1)
            self.assertEqual(pragmas["journal_mode"], "wal")
            store.upsert_device("dev-1", "primary", now_utc_ms=1775005200000)
            store.close()

            # Reopen existing file DB and assert per-connection PRAGMA read-back
            reopened = WarehouseStore(db_path, auto_initialize=False)
            try:
                re_pragmas = reopened.verify_connection_pragmas()
                self.assertEqual(re_pragmas["foreign_keys"], 1)
                self.assertEqual(re_pragmas["recursive_triggers"], 1)

                with reopened.readonly_connection() as ro:
                    rows = ro.execute("SELECT device_id FROM dim_device").fetchall()
                    self.assertEqual([r["device_id"] for r in rows], ["dev-1"])
                    with self.assertRaises(sqlite3.OperationalError):
                        ro.execute(
                            "INSERT INTO dim_device (device_id, host_role, created_at_utc_ms, updated_at_utc_ms) "
                            "VALUES ('dev-bad', 'primary', 1, 1)"
                        )
            finally:
                reopened.close()

    def test_memory_readonly_blocks_writes(self) -> None:
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-mem", "primary", now_utc_ms=1775005200000)
            with store.readonly_connection() as ro:
                with self.assertRaises(sqlite3.OperationalError):
                    ro.execute("DELETE FROM dim_device WHERE device_id = 'dev-mem'")

    def test_monotonic_sealed_watermark_rejects_rewind(self) -> None:
        with WarehouseStore(":memory:") as store:
            self.assertEqual(store.advance_sealed_watermark(1000), 1000)
            # Same value is idempotent No-Op
            self.assertEqual(store.advance_sealed_watermark(1000), 1000)
            self.assertEqual(store.advance_sealed_watermark(2000), 2000)
            with self.assertRaises(sqlite3.IntegrityError):
                store.advance_sealed_watermark(1500)

    def test_full_store_methods_and_shadow_pipeline(self) -> None:
        t0 = 1775005200000
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-a", "primary", now_utc_ms=t0)
            store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = store.upsert_model_harness("pi", "model-x", "example", now_utc_ms=t0)
            sv_sk = store.upsert_skill_version_scd2(
                "skill-alpha", "public", "global_public", _sha256("alpha-v1"), t0
            )
            self.assertGreater(sv_sk, 0)

            store.upsert_rule(
                "rule-001", "skill-alpha", "soft_guideline", "public", "global_public",
                introduced_at_utc_ms=t0, updated_at_utc_ms=t0
            )
            store.register_coverage_expectation(
                "public", "global_public", "dev-a", "pi_session", "skill_exposure",
                created_at_utc_ms=t0
            )
            store.upsert_coverage_daily(
                "2026-04-01", "dev-a", "pi_session", "public", "global_public", "complete",
                last_ingested_at_utc_ms=t0, refreshed_at_utc_ms=t0
            )
            store.sync_tuning_config(
                {
                    "configId": "tuning-v1",
                    "jevGreyZoneBounds": {"low": 0.30, "high": 0.70, "minMargin": 0.25},
                    "shadowPolicy": {
                        "minShadowDays": 7,
                        "maxShadowDays": 14,
                        "minShadowSamples": 5,
                        "minPrecision": 0.85,
                        "maxFalsePositiveRate": 0.10,
                        "demoteFalsePositiveRate": 0.20,
                        "demoteZeroHitDays": 30,
                    },
                },
                updated_at_utc_ms=t0,
            )
            store.set_warehouse_clock(t0 + 10_000, "2026-04-01", updated_at_utc_ms=t0 + 10_000)

            store.ensure_ingest_batch("b-1", "dev-a", "test", "1.0", t0, status="running")
            gen_id = store.register_source_generation(
                "dev-a", "pi_session", "log-1", _sha256("line-1"),
                "rsi://test/log-1.jsonl", "b-1", agent_host="pi", first_seen_utc_ms=t0
            )
            jev_gen_id = store.register_source_generation(
                "dev-a", "falcon_jev", "jev-db-1", _sha256("jev-line-1"),
                "rsi://test/jev.sqlite", "b-1", agent_host=None, first_seen_utc_ms=t0
            )
            sess_sk = store.upsert_session(
                "dev-a", "pi", "ext-1", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("sess-1"), "b-1", ended_at_utc_ms=t0 + 5_000
            )
            store.upsert_tool_event(
                sess_sk, "dev-a", "pi", "call-1", t0 + 1_000, "read", gen_id, _sha256("c1"), "b-1"
            )
            store.upsert_skill_exposure(
                sess_sk, "dev-a", "pi", "exp-1", "skill-alpha", "public", "global_public",
                mh_sk, "skill_md", t0 + 2_000, gen_id, _sha256("e1"), "b-1", rule_id="rule-001"
            )
            store.upsert_info_flow_event(
                "dev-a", "daily_brief", "flow-1", "stale_feed", "p2", "public", "global_public",
                t0 + 3_000, "b-1", rule_id="rule-001"
            )
            store.upsert_jev_observation(
                "dev-a", "req-1", "q-1", "smoke_src", "skill-alpha", "public", "global_public",
                _sha256("fp-1"), "choice", "grey_zone", t0 + 4_000, jev_gen_id, "b-1",
                result_label="maybe", confidence=0.52, margin=0.04
            )
            store.upsert_candidate(
                "cand-1", "fast_sql", "deterministic_sql", "skill-alpha", "public", "global_public",
                "public_skill", "in_skill_autonomous", 0, "discovered", t0 + 4_500, "b-1"
            )

            rule_sha = _sha256("rule-001-v1")
            store.record_shadow_trial("trial-1", "rule-001", rule_sha, "public", "global_public", t0, "b-1")
            sev_sk = store.record_shadow_evaluation(
                "sev-1", "rule-001", rule_sha, "trial-1", "public", "global_public",
                sess_sk, 1, t0 + 5_000, "b-1"
            )
            lbl_sk = store.append_shadow_label_event(
                sev_sk, t0 + 6_000, "b-1", confirmed_true_positive=1
            )
            self.assertGreater(lbl_sk, 0)
            store.refresh_dws_skill_daily(refreshed_at_utc_ms=t0 + 10_000)
            store.ensure_ingest_batch("b-1", "dev-a", "test", "1.0", t0, status="committed", finished_at_utc_ms=t0 + 10_000)

            _, shadow_rows = store.query_readonly("SELECT shadow_status, tp_count FROM v_ads_shadow_rule_readiness")
            self.assertEqual(len(shadow_rows), 1)
            self.assertEqual(shadow_rows[0]["tp_count"], 1)
            self.assertEqual(shadow_rows[0]["shadow_status"], "keep_shadow")

            _, grey_rows = store.query_readonly("SELECT recurrence_count FROM v_ads_jev_grey_zone_queue")
            self.assertEqual(len(grey_rows), 1)
            self.assertEqual(grey_rows[0]["recurrence_count"], 1)

    def test_draft_models_forbid_spoofed_zero_pii_or_scorable(self) -> None:
        skey = SessionKey("dev-1", "pi", "sess-1")
        with self.assertRaises(ValueError):
            SessionDossierDraft(
                dossier_id="d-1",
                session_key=skey,
                privacy_tier="public",
                scope_id="global_public",
                user_intent="check",
                tool_summary=ToolSummary(0, 0),
                skill_exposures=(SkillExposureSummary("smoke-skill", 1),),
                raw_pointers=(),
                zero_pii_verified=True,  # type: ignore[arg-type]
            )
        with self.assertRaises(ValueError):
            EvidenceDraft(
                draft_id="ed-1",
                eval_kind="candidate_admission",
                device_id="dev-1",
                privacy_tier="public",
                scope_id="global_public",
                source_observation_ids=("obs-1",),
                assembled_at_utc_ms=1,
                zero_pii_verified=True,  # type: ignore[arg-type]
            )
        with self.assertRaises(ValueError):
            EvidenceDraft(
                draft_id="ed-2",
                eval_kind="candidate_admission",
                device_id="dev-1",
                privacy_tier="public",
                scope_id="global_public",
                source_observation_ids=("obs-1",),
                assembled_at_utc_ms=1,
                scorable=True,  # type: ignore[arg-type]
            )

    def test_dossier_and_evidence_draft_export_and_cli_levels(self) -> None:
        with RSIWarehouse(":memory:") as wh:
            receipt = wh.ingest(build_smoke_fixture_batch())
            self.assertGreater(receipt.inserted_rows, 0)

            skey = SessionKey("dev-smoke-primary", "pi", "smoke-sess-001")
            dossier_by_key = wh.build_dossier_draft(skey)
            dossier_by_sk = wh.build_dossier_draft(1)
            self.assertEqual(dossier_by_key.to_wire_dict(), dossier_by_sk.to_wire_dict())
            self.assertIs(dossier_by_key.zero_pii_verified, False)
            self.assertIs(dossier_by_key.to_wire_dict()["zeroPiiVerified"], False)
            self.assertEqual(dossier_by_key.tool_summary.total_calls, 2)
            self.assertEqual(len(dossier_by_key.skill_exposures), 1)

            draft_no_intent = wh.export_evidence_draft(session_ref=skey, eval_kind="skill_edit_review")
            wire_no_intent = draft_no_intent.to_wire_dict()
            self.assertIs(wire_no_intent["zeroPiiVerified"], False)
            self.assertIs(wire_no_intent["scorable"], False)
            # Never copy topic_cluster or external_session_id into user_intent
            self.assertIsNone(draft_no_intent.user_intent)
            self.assertIsNone(wire_no_intent["userIntent"])
            self.assertIsNone(dossier_by_key.user_intent)
            self.assertEqual(
                sorted(wire_no_intent["missingArtifacts"]),
                ["diff", "userIntent", "verifyOutput"],
            )
            self.assertEqual(len(wire_no_intent["toolEvents"]), 2)

            # Explicit user_intent is preserved
            draft_with_intent = wh.export_evidence_draft(
                session_ref=skey,
                eval_kind="candidate_admission",
                user_intent="explicit caller intent",
            )
            self.assertEqual(draft_with_intent.user_intent, "explicit caller intent")
            self.assertEqual(draft_with_intent.missing_artifacts, ())

            # Query L0, L1, L2 (L2 fails closed without promoted dwd_evidence_bundle)
            q_l0 = wh.run_query("v_ads_skill_version_comparison", level="L0")
            q_l1 = wh.run_query("v_ads_skill_version_comparison", level="L1", filters={"privacy_tier": "public"})
            q_l2 = wh.run_query("v_ads_skill_version_comparison", level="L2", filters={"skill_slug": "smoke-skill"})
            self.assertEqual(q_l0["level"], "L0")
            self.assertIn("headline", q_l0)
            self.assertLessEqual(len(q_l0["headline"].splitlines()), 3)
            self.assertEqual(q_l1["row_count"], 1)
            self.assertEqual(q_l2["row_count"], 1)
            self.assertEqual(q_l2["l2_status"], "unavailable_unverified_evidence")
            self.assertEqual(q_l2["raw_pointers"], [])

        # CLI smoke test for L0 / L1 / L2 JSON
        for level in ("L0", "L1", "L2"):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["query", "--fixture-smoke", "--level", level, "--json"])
            self.assertEqual(rc, 0)
            parsed = json.loads(buf.getvalue())
            self.assertEqual(parsed["level"], level)
            self.assertTrue(parsed["grain_verified"])

    def test_composite_scoped_fks_and_atomic_falcon_quarantine(self) -> None:
        t0 = 1775005200000
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-fk", "primary", now_utc_ms=t0)
            store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            store.ensure_ingest_batch("b-fk", "dev-fk", "test", "1.0", t0, status="running")
            gen_id = store.register_source_generation(
                "dev-fk", "pi_session", "fk-log", _sha256("fk-l1"),
                "rsi://test/fk.jsonl", "b-fk", agent_host="pi", first_seen_utc_ms=t0,
            )
            jev_gen_id = store.register_source_generation(
                "dev-fk", "falcon_jev", "fk-jev", _sha256("fk-j1"),
                "rsi://test/fk.sqlite", "b-fk", agent_host=None, first_seen_utc_ms=t0,
            )
            pub_sess = store.upsert_session(
                "dev-fk", "pi", "pub-s1", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("pub-s1"), "b-fk",
            )
            store.upsert_rule("work-rule", "s1", "soft_guideline", "work", "work_team", introduced_at_utc_ms=t0)
            store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, assembled_at_utc_ms, ingest_batch_id
                ) VALUES ('b-work-1', 'info_flow_audit', 'work', 'work_team', 1, 1, 1, 1, ?, ?, 'b-fk')
                """,
                (_sha256("b-work-1"), t0),
            )

            # Cross-scope rule_id on fact_skill_exposure MUST fail
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_skill_exposure(
                    pub_sess, "dev-fk", "pi", "exp-bad-rule", "s1", "public", "global_public",
                    mh_sk, "skill_md", t0 + 1000, gen_id, _sha256("e-bad"), "b-fk",
                    rule_id="work-rule",
                )

            # Cross-scope rule_id on fact_info_flow_event MUST fail
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_info_flow_event(
                    "dev-fk", "daily_brief", "if-bad-rule", "stale_feed", "p2",
                    "public", "global_public", t0 + 1000, "b-fk",
                    rule_id="work-rule",
                )

            # Cross-scope evidence_bundle_id on fact_info_flow_event MUST fail
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_info_flow_event(
                    "dev-fk", "daily_brief", "if-bad-bundle", "stale_feed", "p2",
                    "public", "global_public", t0 + 1000, "b-fk",
                    evidence_bundle_id="b-work-1",
                )

            # Atomic Falcon quarantine: public -> work_quarantine quarantines row atomically
            store.upsert_jev_observation(
                "dev-fk", "req-q", "q-1", "src-x", "s1", "public", "global_public",
                _sha256("fp-q"), "choice", "grey_zone", t0 + 2000, jev_gen_id, "b-fk",
                result_label="old",
            )
            store.upsert_jev_observation(
                "dev-fk", "req-q", "q-1", "src-x", "s1", "work", "work_quarantine",
                _sha256("fp-q"), "choice", "grey_zone", t0 + 2000, jev_gen_id, "b-fk",
                result_label="quarantined_label",
            )
            _, rows = store.query_readonly(
                "SELECT privacy_tier, scope_id, result_label FROM fact_jev_observation "
                "WHERE device_id = 'dev-fk' AND jev_request_id = 'req-q' AND question_id = 'q-1'"
            )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["privacy_tier"], "work")
            self.assertEqual(rows[0]["scope_id"], "work_quarantine")
            self.assertEqual(rows[0]["result_label"], "quarantined_label")

            # Promoting quarantined work -> public MUST be rejected
            with self.assertRaises(ValueError):
                store.upsert_jev_observation(
                    "dev-fk", "req-q", "q-1", "src-x", "s1", "public", "global_public",
                    _sha256("fp-q"), "choice", "grey_zone", t0 + 2000, jev_gen_id, "b-fk",
                    result_label="attempted_promote",
                )

    def test_genuine_readonly_boundary_nested_memory_and_cli_readonly_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ro_only.sqlite"
            with RSIWarehouse(db_path) as wh:
                wh.ingest(build_smoke_fixture_batch())

            # Make file read-only (0o444) so any write or DDL attempt fails at OS/SQLite layer
            os.chmod(db_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            try:
                with RSIWarehouse.open_readonly(db_path) as ro_wh:
                    p = ro_wh.store.verify_connection_pragmas()
                    self.assertEqual(p["foreign_keys"], 1)
                    self.assertEqual(p["recursive_triggers"], 1)
                    self.assertEqual(p["query_only"], 1)
                    res = ro_wh.run_query("v_ads_skill_version_comparison", level="L0")
                    self.assertEqual(res["row_count"], 1)
                    with self.assertRaises(sqlite3.OperationalError):
                        ro_wh.ingest(build_smoke_fixture_batch())

                # CLI --db opens read-only cleanly
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli_main(["query", "--db", str(db_path), "--level", "L1", "--json"])
                self.assertEqual(rc, 0)
                parsed = json.loads(buf.getvalue())
                self.assertEqual(parsed["row_count"], 1)
            finally:
                os.chmod(db_path, stat.S_IRUSR | stat.S_IWUSR)

        # Nested in-memory readonly_connection never exposes writer conn or re-enables writes prematurely
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-nest", "primary", now_utc_ms=1775005200000)
            with store.readonly_connection() as ro_outer:
                self.assertIsNot(ro_outer, store._conn)
                with store.readonly_connection() as ro_inner:
                    self.assertIsNot(ro_inner, store._conn)
                    self.assertIsNot(ro_inner, ro_outer)
                    self.assertEqual(ro_inner.execute("PRAGMA foreign_keys;").fetchone()[0], 1)
                    self.assertEqual(ro_inner.execute("PRAGMA recursive_triggers;").fetchone()[0], 1)
                # Outer reader MUST still block writes after inner reader exits
                with self.assertRaises(sqlite3.OperationalError):
                    ro_outer.execute("DELETE FROM dim_device")

    def test_no_fabricated_hashes_and_l2_fail_closed_verified_lineage(self) -> None:
        batch = copy.deepcopy(build_smoke_fixture_batch())
        batch["sessions"][0].pop("excerpt_sha256")
        with RSIWarehouse(":memory:") as wh:
            with self.assertRaises(ValueError):
                wh.ingest(batch)

        # L2 fail-closed: work session must NEVER leak into public L2 query,
        # verified dwd_evidence_bundle.bundle_json rawPointers appear ONLY for exact contributing rows
        t0 = 1775005200000
        t_day2 = t0 + 86_400_000
        with RSIWarehouse(":memory:") as wh:
            wh.ingest(build_smoke_fixture_batch())
            mh_sk = wh.store.upsert_model_harness("pi", "smoke-model-v1", "example", now_utc_ms=t0)
            mh_other_sk = wh.store.upsert_model_harness("pi", "smoke-model-other", "example", now_utc_ms=t0)
            gen_id = wh.store._conn.execute("SELECT generation_id FROM ods_source_generation LIMIT 1").fetchone()[0]
            gen_day1_uri = "rsi-source://dev-smoke-primary/pi_session/day1.jsonl"
            gen_day1_id = wh.store.register_source_generation(
                "dev-smoke-primary", "pi_session", "day1.jsonl", _sha256("smoke-day1"),
                gen_day1_uri, "smoke-batch-001", agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_day2_uri = "rsi-source://dev-smoke-primary/pi_session/day2.jsonl"
            gen_day2_id = wh.store.register_source_generation(
                "dev-smoke-primary", "pi_session", "day2.jsonl", _sha256("smoke-day2"),
                gen_day2_uri, "smoke-batch-001", agent_host="pi", first_seen_utc_ms=t_day2,
            )
            sv_sk = wh.store._conn.execute("SELECT skill_version_sk FROM dim_skill_version LIMIT 1").fetchone()[0]
            pub_sess_sk = wh.store._conn.execute(
                "SELECT session_sk FROM fact_session WHERE external_session_id = 'smoke-sess-001'"
            ).fetchone()[0]
            wh.store.upsert_tool_event(
                pub_sess_sk, "dev-smoke-primary", "pi", "tc-pub-day1",
                t0 + 500, "read", gen_day1_id, _sha256("slice-day1"), "smoke-batch-001",
                byte_offset_start=0, byte_offset_end=128,
            )
            # Add a second public session on day 2 with a different harness
            pub_sess_day2_sk = wh.store.upsert_session(
                "dev-smoke-primary", "pi", "smoke-sess-day2", "public", "global_public", mh_other_sk,
                t_day2, gen_id, _sha256("day2-sess"), "smoke-batch-001",
            )
            wh.store.upsert_tool_event(
                pub_sess_day2_sk, "dev-smoke-primary", "pi", "tc-pub-day2",
                t_day2 + 500, "read", gen_day2_id, _sha256("slice-day2"), "smoke-batch-001",
                byte_offset_start=128, byte_offset_end=256,
            )
            wh.store.upsert_skill_exposure(
                pub_sess_day2_sk, "dev-smoke-primary", "pi", "exp-day2", "smoke-skill",
                "public", "global_public", mh_other_sk, "skill_md", t_day2 + 1000,
                gen_id, _sha256("exp-day2"), "smoke-batch-001", skill_version_sk=sv_sk,
            )
            wh.store.refresh_dws_for_dates()

            wh.store.upsert_session(
                "dev-smoke-primary", "pi", "work-secret-sess", "work", "work_private", mh_sk,
                t0 + 1000, gen_id, _sha256("work-sess"), "smoke-batch-001",
            )

            pub_bundle_json = json.dumps(
                {
                    "bundleId": "bundle-pub-verified",
                    "deviceId": "dev-smoke-primary",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "artifacts": {
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ptr-pub-day1",
                                "sourceGenerationId": str(gen_day1_id),
                                "contentSha256": _sha256("slice-day1"),
                                "pointerUri": gen_day1_uri,
                                "byteStart": 0,
                                "byteEnd": 128,
                            }
                        ]
                    },
                }
            )
            day2_bundle_json = json.dumps(
                {
                    "bundleId": "bundle-pub-day2",
                    "deviceId": "dev-smoke-primary",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "artifacts": {
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ptr-pub-day2",
                                "sourceGenerationId": str(gen_day2_id),
                                "contentSha256": _sha256("slice-day2"),
                                "pointerUri": gen_day2_uri,
                                "byteStart": 128,
                                "byteEnd": 256,
                            }
                        ]
                    },
                }
            )
            work_bundle_json = json.dumps(
                {
                    "bundleId": "bundle-work-secret",
                    "deviceId": "dev-smoke-primary",
                    "privacyTier": "work",
                    "scopeId": "work_private",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "artifacts": {
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ptr-work-secret",
                                "sourceGenerationId": str(gen_id),
                                "contentSha256": _sha256("slice-work"),
                                "pointerUri": "rsi-source://dev-smoke-primary/pi_session/work.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ]
                    },
                }
            )
            null_sess_bundle_json = json.dumps(
                {
                    "bundleId": "bundle-null-sess",
                    "deviceId": "dev-smoke-primary",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "artifacts": {
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ptr-null-sess",
                                "sourceGenerationId": str(gen_id),
                                "contentSha256": _sha256("slice-null"),
                                "pointerUri": "rsi-source://dev-smoke-primary/pi_session/null.jsonl",
                                "byteStart": 0,
                                "byteEnd": 32,
                            }
                        ]
                    },
                }
            )

            wh.store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES
                    ('bundle-work-secret', 'candidate_admission', 'work', 'work_private', 1, 1, 1, 1, ?, ?, ?, 'smoke-batch-001', NULL),
                    ('bundle-pub-verified', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'smoke-batch-001', ?),
                    ('bundle-pub-day2', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'smoke-batch-001', ?),
                    ('bundle-null-sess', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'smoke-batch-001', NULL),
                    ('bundle-no-json', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, NULL, ?, 'smoke-batch-001', ?)
                """,
                (
                    _sha256("bw"), work_bundle_json, t0,
                    _sha256("bp"), pub_bundle_json, t0, pub_sess_sk,
                    _sha256("bp2"), day2_bundle_json, t_day2, pub_sess_day2_sk,
                    _sha256("bn"), null_sess_bundle_json, t0,
                    _sha256("bempty"), t0, pub_sess_sk,
                ),
            )
            wh.store._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                    skill_version_sk, session_sk, device_id, judge_model_harness_sk, verdict, label,
                    score, passed, evidence_complete, evidence_bundle_id,
                    occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES
                    ('j-pub-1', 'quality-scorer', 'smoke-skill', 'public', 'global_public',
                     ?, ?, 'dev-smoke-primary', ?, 'scored', 'pass',
                     0.95, 1, 1, 'bundle-pub-verified', ?, ?, '2026-04-01', 'smoke-batch-001'),
                    ('j-pub-day2', 'quality-scorer', 'smoke-skill', 'public', 'global_public',
                     ?, ?, 'dev-smoke-primary', ?, 'scored', 'pass',
                     0.91, 1, 1, 'bundle-pub-day2', ?, ?, '2026-04-02', 'smoke-batch-001'),
                    ('j-null-sess', 'quality-scorer', 'smoke-skill', 'public', 'global_public',
                     ?, NULL, 'dev-smoke-primary', ?, 'scored', 'pass',
                     0.90, 1, 1, 'bundle-null-sess', ?, ?, '2026-04-01', 'smoke-batch-001'),
                    ('j-no-json', 'quality-scorer', 'smoke-skill', 'public', 'global_public',
                     ?, ?, 'dev-smoke-primary', ?, 'scored', 'pass',
                     0.90, 1, 1, 'bundle-no-json', ?, ?, '2026-04-01', 'smoke-batch-001')
                """,
                (
                    sv_sk, pub_sess_sk, mh_sk, t0 + 2000, t0 + 2000,
                    sv_sk, pub_sess_day2_sk, mh_other_sk, t_day2 + 2000, t_day2 + 2000,
                    sv_sk, mh_sk, t0 + 2500, t0 + 2500,
                    sv_sk, pub_sess_sk, mh_sk, t0 + 2600, t0 + 2600,
                ),
            )

            # 1. v_ads_skill_version_comparison L2 returns ONLY real rawPointers for exact contributing rows (as_of=2026-04-01)
            q_l2 = wh.run_query(
                "v_ads_skill_version_comparison",
                level="L2",
                filters={"privacy_tier": "public", "skill_slug": "smoke-skill"},
            )
            self.assertEqual(q_l2["l2_status"], "verified_evidence_available")
            self.assertEqual(len(q_l2["raw_pointers"]), 1)
            ptr = q_l2["raw_pointers"][0]
            self.assertEqual(ptr["bundleId"], "bundle-pub-verified")
            self.assertEqual(ptr["refId"], "ptr-pub-day1")
            self.assertEqual(ptr["pointerUri"], "rsi-source://dev-smoke-primary/pi_session/day1.jsonl")
            self.assertEqual(ptr["byteStart"], 0)
            self.assertEqual(ptr["byteEnd"], 128)
            self.assertEqual(ptr["privacyTier"], "public")

            # 2. dws_skill_daily filtered to 2026-04-01 MUST NOT attach day2 / other-harness bundle
            q_dws = wh.run_query(
                "dws_skill_daily",
                level="L2",
                filters={"privacy_tier": "public", "event_date_cst": "2026-04-01"},
            )
            self.assertEqual(q_dws["l2_status"], "verified_evidence_available")
            self.assertEqual([p["bundleId"] for p in q_dws["raw_pointers"]], ["bundle-pub-verified"])

            # 3. session_grain_summary MUST NOT attach session_sk IS NULL bundle
            q_sess = wh.run_query(
                "session_grain_summary",
                level="L2",
                filters={"privacy_tier": "public"},
            )
            bundle_ids = {p["bundleId"] for p in q_sess["raw_pointers"]}
            self.assertIn("bundle-pub-verified", bundle_ids)
            self.assertNotIn("bundle-null-sess", bundle_ids)
            self.assertNotIn("bundle-work-secret", bundle_ids)
            self.assertNotIn("bundle-no-json", bundle_ids)

            # 4. v_ads_rsi_meta_health fails closed with [] and unavailable_unverified_evidence
            q_meta = wh.run_query("v_ads_rsi_meta_health", level="L2")
            self.assertEqual(q_meta["raw_pointers"], [])
            self.assertEqual(q_meta["l2_status"], "unavailable_unverified_evidence")

    def test_transaction_safety_on_base_exception(self) -> None:
        with WarehouseStore(":memory:") as store:
            with self.assertRaises(KeyboardInterrupt):
                with store.transaction() as conn:
                    conn.execute(
                        "INSERT INTO dim_device (device_id, host_role, created_at_utc_ms, updated_at_utc_ms) "
                        "VALUES ('dev-rolled-back', 'primary', 1, 1)"
                    )
                    raise KeyboardInterrupt("simulated interrupt")
            self.assertEqual(store._savepoint_depth, 0)
            self.assertFalse(store._conn.in_transaction)
            _, rows = store.query_readonly("SELECT device_id FROM dim_device WHERE device_id = 'dev-rolled-back'")
            self.assertEqual(rows, [])

    def test_atomic_rotation_and_retention_monotonicity(self) -> None:
        t0 = 1775005200000
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-rot", "primary", now_utc_ms=t0)
            store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            store.ensure_ingest_batch("b-rot", "dev-rot", "test", "1.0", t0, status="running")

            g1 = store.register_source_generation(
                "dev-rot", "pi_session", "rot.jsonl", _sha256("l1"),
                "rsi://test/rot.jsonl", "b-rot", agent_host="pi", generation_token="gen-1",
                first_seen_utc_ms=t0,
            )
            store.upsert_ingest_watermark(
                "dev-rot", "pi_session", "rot.jsonl", g1, "b-rot",
                watermark_byte_offset=200, consumed_prefix_sha256=_sha256("p200"),
                updated_at_utc_ms=t0,
            )
            # Rewinding offset within same generation MUST fail
            with self.assertRaises(ValueError):
                store.upsert_ingest_watermark(
                    "dev-rot", "pi_session", "rot.jsonl", g1, "b-rot",
                    watermark_byte_offset=100, consumed_prefix_sha256=_sha256("p100"),
                    updated_at_utc_ms=t0 + 1000,
                )

            # Rotate to g2 -> atomically marks g1 as 'rotated'
            g2 = store.register_source_generation(
                "dev-rot", "pi_session", "rot.jsonl", _sha256("l2"),
                "rsi://test/rot.jsonl", "b-rot", agent_host="pi", generation_token="gen-2",
                first_seen_utc_ms=t0 + 2000,
            )
            store.upsert_ingest_watermark(
                "dev-rot", "pi_session", "rot.jsonl", g2, "b-rot",
                watermark_byte_offset=50, consumed_prefix_sha256=_sha256("p50"),
                updated_at_utc_ms=t0 + 2000,
            )
            _, g1_rows = store.query_readonly(
                "SELECT retention_status FROM ods_source_generation WHERE generation_id = ?", (g1,)
            )
            self.assertEqual(g1_rows[0]["retention_status"], "rotated")

            # Rewinding watermark back to older/rotated g1 MUST fail
            with self.assertRaises(ValueError):
                store.upsert_ingest_watermark(
                    "dev-rot", "pi_session", "rot.jsonl", g1, "b-rot",
                    watermark_byte_offset=250, consumed_prefix_sha256=_sha256("p250"),
                    updated_at_utc_ms=t0 + 3000,
                )

            # Reversing retention_status from 'rotated' back to 'available' MUST fail
            with self.assertRaises(ValueError):
                store.register_source_generation(
                    "dev-rot", "pi_session", "rot.jsonl", _sha256("l1"),
                    "rsi://test/rot.jsonl", "b-rot", agent_host="pi", generation_token="gen-1",
                    retention_status="available",
                )

    def test_device_preservation_scd2_asof_and_parent_harness_binding(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            # Pre-register device as auxiliary + degraded
            wh.store.upsert_device(
                "dev-aux", "auxiliary", collection_status="degraded", now_utc_ms=t0 - 10_000
            )
            batch = {
                "batch_id": "b-p10",
                "device_id": "dev-aux",
                "started_at_utc_ms": t0,
                "finished_at_utc_ms": t0 + 10_000,
                "devices": [
                    {"device_id": "dev-aux", "host_role": "primary", "_auto_registered": True}
                ],
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi"}],
                "model_harnesses": [
                    {"harness_type": "pi", "model_id": "model-first", "provider_family": "example"},
                    {"harness_type": "pi", "model_id": "model-second", "provider_family": "example"},
                ],
                "skill_versions": [
                    {
                        "skill_slug": "skill-asof",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "content_sha256": _sha256("asof-v1"),
                        "valid_from_utc_ms": t0 - 5000,
                    }
                ],
                "source_generations": [
                    {
                        "device_id": "dev-aux",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "p10-log",
                        "first_line_sha256": _sha256("p10-l1"),
                        "pointer_uri": "rsi://test/p10.jsonl",
                        "first_seen_utc_ms": t0,
                    },
                    {
                        "device_id": "dev-aux",
                        "source_kind": "info_flow_event",
                        "source_natural_key": "p10-if-log",
                        "first_line_sha256": _sha256("p10-if-l1"),
                        "pointer_uri": "rsi://test/p10-if.jsonl",
                        "first_seen_utc_ms": t0,
                    },
                ],
                "sessions": [
                    {
                        "device_id": "dev-aux",
                        "agent_host": "pi",
                        "external_session_id": "sess-second-harness",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "model_harness": {
                            "harness_type": "pi",
                            "model_id": "model-second",
                            "provider_family": "example",
                        },
                        "started_at_utc_ms": t0,
                        "source_natural_key": "p10-log",
                        "excerpt_sha256": _sha256("p10-sess"),
                    }
                ],
                "skill_exposures": [
                    {
                        "device_id": "dev-aux",
                        "agent_host": "pi",
                        "external_session_id": "sess-second-harness",
                        "exposure_natural_id": "exp-auto-asof",
                        "skill_slug": "skill-asof",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "version_resolution_status": "unknown_historical",
                        "occurred_at_utc_ms": t0 + 1000,
                        "source_natural_key": "p10-log",
                        "excerpt_sha256": _sha256("p10-exp"),
                    }
                ],
                "info_flow_events": [
                    {
                        "device_id": "dev-aux",
                        "channel_name": "daily_brief",
                        "flow_event_natural_id": "if-p10",
                        "anomaly_kind": "stale_feed",
                        "severity": "p2",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "occurred_at_utc_ms": t0 + 2000,
                        "source_natural_key": "p10-if-log",
                        "excerpt_sha256": _sha256("p10-if"),
                    }
                ],
            }
            wh.ingest(batch)

            # Device metadata preserved!
            _, dev_rows = wh.store.query_readonly("SELECT host_role, collection_status FROM dim_device WHERE device_id = 'dev-aux'")
            self.assertEqual(dev_rows[0]["host_role"], "auxiliary")
            self.assertEqual(dev_rows[0]["collection_status"], "degraded")

            # SCD2 resolved as-of AND exposure harness bound to parent session's model-second!
            _, exp_rows = wh.store.query_readonly(
                """
                SELECT e.version_resolution_status, e.skill_version_sk, h.model_id
                FROM fact_skill_exposure AS e
                INNER JOIN dim_model_harness AS h ON h.model_harness_sk = e.model_harness_sk
                WHERE e.exposure_natural_id = 'exp-auto-asof'
                """
            )
            self.assertEqual(exp_rows[0]["version_resolution_status"], "resolved")
            self.assertIsNotNone(exp_rows[0]["skill_version_sk"])
            self.assertEqual(exp_rows[0]["model_id"], "model-second")

            # Info-flow event has source_generation_id populated!
            _, if_rows = wh.store.query_readonly(
                "SELECT source_generation_id FROM fact_info_flow_event WHERE flow_event_natural_id = 'if-p10'"
            )
            self.assertIsNotNone(if_rows[0]["source_generation_id"])

    def test_evidence_draft_deeply_frozen_and_detached_wire_dict(self) -> None:
        draft = EvidenceDraft(
            draft_id="ed-freeze",
            eval_kind="candidate_admission",
            device_id="dev-1",
            privacy_tier="public",
            scope_id="global_public",
            source_observation_ids=("obs-1",),
            assembled_at_utc_ms=100,
            tool_events=({"toolName": "read", "nested": {"k": [1, 2]}},),
            artifacts={"diff": None, "verifyOutput": None, "rawPointers": [{"refId": "r1"}]},
        )
        with self.assertRaises(TypeError):
            draft.artifacts["diff"] = "mutated"  # type: ignore[index]
        with self.assertRaises(TypeError):
            draft.tool_events[0]["toolName"] = "mutated"  # type: ignore[index]
        self.assertIsInstance(draft.artifacts["rawPointers"], tuple)

        wire = draft.to_wire_dict()
        wire["artifacts"]["rawPointers"].append({"refId": "hacked"})
        wire["toolEvents"][0]["toolName"] = "hacked"
        wire["toolEvents"][0]["nested"]["k"].append(999)

        # Original draft MUST remain completely untouched
        self.assertEqual(len(draft.artifacts["rawPointers"]), 1)
        self.assertEqual(draft.tool_events[0]["toolName"], "read")
        self.assertEqual(draft.tool_events[0]["nested"]["k"], (1, 2))

    def test_classification_conflict_rejected_on_session_and_info_flow(self) -> None:
        t0 = 1775005200000
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-cls", "primary", now_utc_ms=t0)
            store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            store.ensure_ingest_batch("b-cls", "dev-cls", "test", "1.0", t0, status="running")
            gen_sess = store.register_source_generation(
                "dev-cls", "pi_session", "cls.jsonl", _sha256("cls-l1"),
                "rsi://test/cls.jsonl", "b-cls", agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_if = store.register_source_generation(
                "dev-cls", "info_flow_event", "cls-if.jsonl", _sha256("cls-if-l1"),
                "rsi://test/cls-if.jsonl", "b-cls", first_seen_utc_ms=t0,
            )

            store.upsert_session(
                "dev-cls", "pi", "sess-cls-1", "public", "global_public", mh_sk,
                t0, gen_sess, _sha256("orig-sess"), "b-cls", turn_count=3,
            )
            # Conflicting privacy_tier/scope_id update MUST fail closed BEFORE overwriting payload
            with self.assertRaisesRegex(ValueError, "Classification conflict"):
                store.upsert_session(
                    "dev-cls", "pi", "sess-cls-1", "work", "work_secret", mh_sk,
                    t0, gen_sess, _sha256("work-payload"), "b-cls", turn_count=99,
                )
            _, s_rows = store.query_readonly(
                "SELECT privacy_tier, scope_id, turn_count, excerpt_sha256 FROM fact_session WHERE external_session_id = 'sess-cls-1'"
            )
            self.assertEqual(s_rows[0]["privacy_tier"], "public")
            self.assertEqual(s_rows[0]["scope_id"], "global_public")
            self.assertEqual(s_rows[0]["turn_count"], 3)
            self.assertEqual(s_rows[0]["excerpt_sha256"], _sha256("orig-sess"))

            store.upsert_info_flow_event(
                "dev-cls", "teams", "if-cls-1", "missed_reply", "p1",
                "public", "global_public", t0, "b-cls",
                source_generation_id=gen_if, excerpt_sha256=_sha256("orig-if"),
            )
            with self.assertRaisesRegex(ValueError, "Classification conflict"):
                store.upsert_info_flow_event(
                    "dev-cls", "teams", "if-cls-1", "ring5_escape", "p0",
                    "work", "work_secret", t0, "b-cls",
                    source_generation_id=gen_if, excerpt_sha256=_sha256("work-if"),
                )
            _, if_rows = store.query_readonly(
                "SELECT privacy_tier, scope_id, anomaly_kind, severity, excerpt_sha256 FROM fact_info_flow_event WHERE flow_event_natural_id = 'if-cls-1'"
            )
            self.assertEqual(if_rows[0]["privacy_tier"], "public")
            self.assertEqual(if_rows[0]["scope_id"], "global_public")
            self.assertEqual(if_rows[0]["anomaly_kind"], "missed_reply")
            self.assertEqual(if_rows[0]["severity"], "p1")
            self.assertEqual(if_rows[0]["excerpt_sha256"], _sha256("orig-if"))

    def test_readonly_file_uri_escaping_and_in_transaction_memory_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tricky_path = Path(tmp) / "wh #1?test db.sqlite"
            with WarehouseStore(tricky_path) as store:
                store.upsert_device("dev-hash", "primary", now_utc_ms=100)
                with store.readonly_connection() as ro_conn:
                    cnt = ro_conn.execute("SELECT COUNT(*) FROM dim_device").fetchone()[0]
                    self.assertEqual(cnt, 1)

            with WarehouseStore.open_readonly(tricky_path) as ro_store:
                _, rows = ro_store.query_readonly("SELECT device_id FROM dim_device")
                self.assertEqual(rows, [{"device_id": "dev-hash"}])

        with WarehouseStore(":memory:") as mem_store:
            with mem_store.transaction():
                with self.assertRaisesRegex(RuntimeError, "in-memory readonly snapshot"):
                    with mem_store.readonly_connection():
                        pass

    def test_dossier_draft_per_version_skill_exposure_summaries(self) -> None:
        t0 = 1775005200000
        t1 = t0 + 60_000
        with RSIWarehouse(":memory:") as wh:
            # v1 has lexicographically HIGHER commit_sha ('ffff...') and LOWER content_sha ('0000...')
            # v2 has lexicographically LOWER commit_sha ('1111...') and HIGHER content_sha ('eeee...')
            # Grouping by skill_slug with MAX() would corrupt the pairing!
            v1_commit = "f" * 40
            v1_content = "0" * 64
            v2_commit = "1" * 40
            v2_content = "e" * 64
            wh.store.upsert_device("dev-ver", "primary", now_utc_ms=t0)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            wh.store.ensure_ingest_batch("b-ver", "dev-ver", "test", "1.0", t0, status="running")
            gen_id = wh.store.register_source_generation(
                "dev-ver", "pi_session", "ver.jsonl", _sha256("ver-l1"),
                "rsi://test/ver.jsonl", "b-ver", agent_host="pi", first_seen_utc_ms=t0,
            )
            sv1 = wh.store.upsert_skill_version_scd2(
                "dual-ver-skill", "public", "global_public", v1_content, t0, git_commit_sha=v1_commit
            )
            sv2 = wh.store.upsert_skill_version_scd2(
                "dual-ver-skill", "public", "global_public", v2_content, t1, git_commit_sha=v2_commit
            )
            sess_sk = wh.store.upsert_session(
                "dev-ver", "pi", "sess-dual-ver", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("sess-dual"), "b-ver",
            )
            wh.store.upsert_skill_exposure(
                sess_sk, "dev-ver", "pi", "exp-1", "dual-ver-skill", "public", "global_public",
                mh_sk, "skill_md", t0 + 1000, gen_id, _sha256("e1"), "b-ver", skill_version_sk=sv1,
            )
            wh.store.upsert_skill_exposure(
                sess_sk, "dev-ver", "pi", "exp-2", "dual-ver-skill", "public", "global_public",
                mh_sk, "reference", t0 + 2000, gen_id, _sha256("e2"), "b-ver", skill_version_sk=sv1,
            )
            wh.store.upsert_skill_exposure(
                sess_sk, "dev-ver", "pi", "exp-3", "dual-ver-skill", "public", "global_public",
                mh_sk, "skill_md", t1 + 1000, gen_id, _sha256("e3"), "b-ver", skill_version_sk=sv2,
            )

            draft = wh.build_dossier_draft(sess_sk)
            self.assertEqual(len(draft.skill_exposures), 2)
            pairs = {
                (e.skill_slug, e.exposure_count, e.commit_sha, e.content_sha256)
                for e in draft.skill_exposures
            }
            self.assertEqual(
                pairs,
                {
                    ("dual-ver-skill", 2, v1_commit, v1_content),
                    ("dual-ver-skill", 1, v2_commit, v2_content),
                },
            )

    def test_unambiguous_generation_resolution_and_provisional_empty_skip(self) -> None:
        t0 = 1775005200000
        empty_sha = hashlib.sha256(b"").hexdigest()
        with RSIWarehouse(":memory:") as wh:
            # 1. Provisional empty generation (EMPTY_SHA256, offset=0, status="empty") is skipped
            empty_batch = {
                "batch_id": "b-empty-1",
                "device_id": "dev-gen",
                "started_at_utc_ms": t0,
                "finished_at_utc_ms": t0,
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi"}],
                "source_generations": [
                    {
                        "device_id": "dev-gen",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "partial.jsonl",
                        "first_line_sha256": empty_sha,
                        "pointer_uri": "rsi://test/partial.jsonl",
                        "status": "empty",
                        "watermark_byte_offset": 0,
                    }
                ],
                "watermarks": [
                    {
                        "device_id": "dev-gen",
                        "source_kind": "pi_session",
                        "source_natural_key": "partial.jsonl",
                        "watermark_byte_offset": 0,
                    }
                ],
            }
            wh.ingest(empty_batch)
            _, gens_after_empty = wh.store.query_readonly("SELECT * FROM ods_source_generation")
            self.assertEqual(gens_after_empty, [])

            # Once the first complete line arrives, ONE clean generation is registered
            real_batch = {
                "batch_id": "b-real-1",
                "device_id": "dev-gen",
                "started_at_utc_ms": t0 + 1000,
                "finished_at_utc_ms": t0 + 1000,
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi"}],
                "source_generations": [
                    {
                        "device_id": "dev-gen",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "partial.jsonl",
                        "first_line_sha256": _sha256("complete-line-1\n"),
                        "pointer_uri": "rsi://test/partial.jsonl",
                    }
                ],
                "watermarks": [
                    {
                        "device_id": "dev-gen",
                        "source_kind": "pi_session",
                        "source_natural_key": "partial.jsonl",
                        "watermark_byte_offset": 64,
                        "consumed_prefix_sha256": _sha256("complete-line-1\n"),
                    }
                ],
            }
            wh.ingest(real_batch)
            _, gens_after_real = wh.store.query_readonly("SELECT * FROM ods_source_generation")
            self.assertEqual(len(gens_after_real), 1)

            # 2. Conflicting generations for the same (dev, kind, nat_key) without generation_token MUST raise ValueError
            conflict_batch = {
                "batch_id": "b-conflict",
                "device_id": "dev-gen",
                "started_at_utc_ms": t0 + 2000,
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi"}],
                "source_generations": [
                    {
                        "device_id": "dev-gen",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "dup.jsonl",
                        "first_line_sha256": _sha256("a"),
                        "pointer_uri": "rsi://test/dup.jsonl",
                    },
                    {
                        "device_id": "dev-gen",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "dup.jsonl",
                        "first_line_sha256": _sha256("b"),
                        "pointer_uri": "rsi://test/dup.jsonl",
                    },
                ],
            }
            with self.assertRaisesRegex(ValueError, "Conflicting source generations"):
                wh.ingest(conflict_batch)

            # 3. Cross-source_kind fallback MUST raise ValueError (never resolve info_flow_event to pi_session)
            cross_kind_batch = {
                "batch_id": "b-cross-kind",
                "device_id": "dev-gen",
                "started_at_utc_ms": t0 + 3000,
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi"}],
                "source_generations": [
                    {
                        "device_id": "dev-gen",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "shared-nat-key",
                        "first_line_sha256": _sha256("pi-only"),
                        "pointer_uri": "rsi://test/shared.jsonl",
                    }
                ],
                "info_flow_events": [
                    {
                        "device_id": "dev-gen",
                        "channel_name": "teams",
                        "flow_event_natural_id": "if-wrong-kind",
                        "anomaly_kind": "missed_reply",
                        "severity": "p1",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "occurred_at_utc_ms": t0 + 3000,
                        "source_natural_key": "shared-nat-key",
                        "excerpt_sha256": _sha256("if-wrong"),
                    }
                ],
            }
            with self.assertRaisesRegex(ValueError, "Unknown source generation"):
                wh.ingest(cross_kind_batch)

    def test_schema_monotonic_retention_trigger_and_info_flow_generation_trigger(self) -> None:
        t0 = 1775005200000
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-a", "primary", now_utc_ms=t0)
            store.upsert_device("dev-b", "auxiliary", now_utc_ms=t0)
            store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            store.ensure_ingest_batch("b-trg", "dev-a", "test", "1.0", t0, status="running")

            g_pi = store.register_source_generation(
                "dev-a", "pi_session", "pi.jsonl", _sha256("pi"),
                "rsi://test/pi.jsonl", "b-trg", agent_host="pi", first_seen_utc_ms=t0,
            )
            g_if_b = store.register_source_generation(
                "dev-b", "info_flow_event", "if-b.jsonl", _sha256("if-b"),
                "rsi://test/if-b.jsonl", "b-trg", first_seen_utc_ms=t0,
            )

            # Direct SQL retention reversal MUST be blocked by schema trigger
            store._conn.execute(
                "UPDATE ods_source_generation SET retention_status = 'rotated' WHERE generation_id = ?",
                (g_pi,),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    "UPDATE ods_source_generation SET retention_status = 'available' WHERE generation_id = ?",
                    (g_pi,),
                )
            store._conn.execute(
                "UPDATE ods_source_generation SET retention_status = 'purged' WHERE generation_id = ?",
                (g_pi,),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    "UPDATE ods_source_generation SET retention_status = 'rotated' WHERE generation_id = ?",
                    (g_pi,),
                )

            # fact_info_flow_event referencing a pi_session generation MUST be blocked by schema trigger
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_info_flow_event(
                    "dev-a", "teams", "if-bad-kind", "missed_reply", "p1",
                    "public", "global_public", t0, "b-trg",
                    source_generation_id=g_pi, excerpt_sha256=_sha256("bad-kind"),
                )

            # fact_info_flow_event referencing another device's info_flow_event generation MUST be blocked
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_info_flow_event(
                    "dev-a", "teams", "if-bad-dev", "missed_reply", "p1",
                    "public", "global_public", t0, "b-trg",
                    source_generation_id=g_if_b, excerpt_sha256=_sha256("bad-dev"),
                )

    def test_exposure_parent_harness_scd2_validation_and_date_correction_dws_refresh(self) -> None:
        t_day1 = 1775005200000  # 2026-04-01 CST
        t_day2 = t_day1 + 86_400_000  # 2026-04-02 CST
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-exp", "primary", now_utc_ms=t_day1)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t_day1)
            mh1 = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t_day1)
            mh2 = wh.store.upsert_model_harness("pi", "m2", "example", now_utc_ms=t_day1)
            wh.store.ensure_ingest_batch("b-exp", "dev-exp", "test", "1.0", t_day1, status="running")
            gen_id = wh.store.register_source_generation(
                "dev-exp", "pi_session", "exp.jsonl", _sha256("exp-l1"),
                "rsi://test/exp.jsonl", "b-exp", agent_host="pi", first_seen_utc_ms=t_day1,
            )
            sv1 = wh.store.upsert_skill_version_scd2(
                "skill-val", "public", "global_public", _sha256("sv1"), t_day1
            )
            sv2 = wh.store.upsert_skill_version_scd2(
                "skill-val", "public", "global_public", _sha256("sv2"), t_day2
            )
            sv_other = wh.store.upsert_skill_version_scd2(
                "other-skill", "public", "global_public", _sha256("sv-other"), t_day1
            )
            sess_sk = wh.store.upsert_session(
                "dev-exp", "pi", "sess-exp-1", "public", "global_public", mh1,
                t_day1, gen_id, _sha256("sess-exp"), "b-exp",
            )

            # 1. Conflicting parent harness rejected
            with self.assertRaisesRegex(ValueError, "conflicts with parent fact_session.model_harness_sk"):
                wh.store.upsert_skill_exposure(
                    sess_sk, "dev-exp", "pi", "e-bad-mh", "skill-val", "public", "global_public",
                    mh2, "skill_md", t_day1 + 1000, gen_id, _sha256("bmh"), "b-exp",
                    skill_version_sk=sv1,
                )

            # 2. Explicit skill_version_sk with wrong slug rejected
            with self.assertRaisesRegex(ValueError, "belongs to"):
                wh.store.upsert_skill_exposure(
                    sess_sk, "dev-exp", "pi", "e-bad-slug", "skill-val", "public", "global_public",
                    mh1, "skill_md", t_day1 + 1000, gen_id, _sha256("bslug"), "b-exp",
                    skill_version_sk=sv_other,
                )

            # 3. Explicit skill_version_sk outside validity window rejected (sv2 starts at t_day2)
            with self.assertRaisesRegex(ValueError, "validity window"):
                wh.store.upsert_skill_exposure(
                    sess_sk, "dev-exp", "pi", "e-bad-win", "skill-val", "public", "global_public",
                    mh1, "skill_md", t_day1 + 1000, gen_id, _sha256("bwin"), "b-exp",
                    skill_version_sk=sv2,
                )

            # 4. Date-correction replay updates occurred_at_utc_ms/event_date_cst AND rebuilds both old & new DWS partitions
            wh.ingest(
                {
                    "batch_id": "b-exp-1",
                    "device_id": "dev-exp",
                    "started_at_utc_ms": t_day1,
                    "finished_at_utc_ms": t_day1 + 5000,
                    "skill_exposures": [
                        {
                            "session_sk": sess_sk,
                            "device_id": "dev-exp",
                            "agent_host": "pi",
                            "exposure_natural_id": "e-date-move",
                            "skill_slug": "skill-val",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "occurred_at_utc_ms": t_day1 + 1000,
                            "source_generation_id": gen_id,
                            "excerpt_sha256": _sha256("move-1"),
                        }
                    ],
                }
            )
            _, dws1 = wh.store.query_readonly("SELECT event_date_cst, exposure_count FROM dws_skill_daily")
            self.assertEqual(dws1, [{"event_date_cst": "2026-04-01", "exposure_count": 1}])

            # Replay with corrected occurred_at_utc_ms on day 2
            wh.ingest(
                {
                    "batch_id": "b-exp-2",
                    "device_id": "dev-exp",
                    "started_at_utc_ms": t_day2,
                    "finished_at_utc_ms": t_day2 + 5000,
                    "skill_exposures": [
                        {
                            "session_sk": sess_sk,
                            "device_id": "dev-exp",
                            "agent_host": "pi",
                            "exposure_natural_id": "e-date-move",
                            "skill_slug": "skill-val",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "occurred_at_utc_ms": t_day2 + 1000,
                            "source_generation_id": gen_id,
                            "excerpt_sha256": _sha256("move-2"),
                        }
                    ],
                }
            )
            _, dws2 = wh.store.query_readonly("SELECT event_date_cst, exposure_count FROM dws_skill_daily")
            self.assertEqual(dws2, [{"event_date_cst": "2026-04-02", "exposure_count": 1}])

    def test_full_key_shadow_evaluation_routing_and_ambiguity_rejection(self) -> None:
        t0 = 1775005200000
        rule_sha = _sha256("shadow-rule-v1")
        with RSIWarehouse(":memory:") as wh:
            base = copy.deepcopy(build_smoke_fixture_batch())
            base["rules"] = [
                {
                    "rule_id": "rule-sh",
                    "skill_slug": "smoke-skill",
                    "rule_kind": "soft_guideline",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                }
            ]
            base["shadow_trials"] = [
                {
                    "trial_id": "trial-1",
                    "rule_id": "rule-sh",
                    "rule_version_sha256": rule_sha,
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "started_at_utc_ms": t0,
                },
                {
                    "trial_id": "trial-2",
                    "rule_id": "rule-sh",
                    "rule_version_sha256": rule_sha,
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "started_at_utc_ms": t0 + 1000,
                },
            ]
            base["shadow_evaluations"] = [
                {
                    "shadow_eval_natural_id": "shared-eval-id",
                    "rule_id": "rule-sh",
                    "rule_version_sha256": rule_sha,
                    "trial_id": "trial-1",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "device_id": "dev-smoke-primary",
                    "agent_host": "pi",
                    "external_session_id": "smoke-sess-001",
                    "would_block": 1,
                    "occurred_at_utc_ms": t0 + 5000,
                },
                {
                    "shadow_eval_natural_id": "shared-eval-id",
                    "rule_id": "rule-sh",
                    "rule_version_sha256": rule_sha,
                    "trial_id": "trial-2",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "device_id": "dev-smoke-primary",
                    "agent_host": "pi",
                    "external_session_id": "smoke-sess-001",
                    "would_block": 0,
                    "occurred_at_utc_ms": t0 + 6000,
                },
            ]
            # Explicit full-key routing succeeds cleanly for trial-1
            base["shadow_label_events"] = [
                {
                    "rule_id": "rule-sh",
                    "rule_version_sha256": rule_sha,
                    "trial_id": "trial-1",
                    "shadow_eval_natural_id": "shared-eval-id",
                    "recorded_at_utc_ms": t0 + 10_000,
                    "confirmed_true_positive": 1,
                    "label_seq": 1,
                }
            ]
            wh.ingest(base)

            # Ambiguous shadow_eval_natural_id without full key MUST raise ValueError
            with self.assertRaisesRegex(ValueError, "Ambiguous shadow_eval_natural_id"):
                wh.ingest(
                    {
                        "batch_id": "b-ambig-label",
                        "device_id": "dev-smoke-primary",
                        "started_at_utc_ms": t0 + 15_000,
                        "shadow_label_events": [
                            {
                                "shadow_eval_natural_id": "shared-eval-id",
                                "recorded_at_utc_ms": t0 + 16_000,
                                "confirmed_false_positive": 1,
                            }
                        ],
                    }
                )

    def test_watermark_only_update_counted_in_updated_rows(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            batch = copy.deepcopy(build_smoke_fixture_batch())
            wh.ingest(batch)

            wm_first = {
                "batch_id": "smoke-batch-wm-init",
                "device_id": "dev-smoke-primary",
                "started_at_utc_ms": t0 + 50_000,
                "finished_at_utc_ms": t0 + 50_000,
                "source_generations": batch["source_generations"],
                "watermarks": [
                    {
                        "device_id": "dev-smoke-primary",
                        "source_kind": "pi_session",
                        "source_natural_key": batch["source_generations"][0]["source_natural_key"],
                        "watermark_byte_offset": 4096,
                        "consumed_prefix_sha256": _sha256("wm-4096"),
                        "updated_at_utc_ms": t0 + 50_000,
                    }
                ],
            }
            r_init = wh.ingest(wm_first)
            self.assertGreaterEqual(r_init.inserted_rows, 1)

            wm_advance = {
                "batch_id": "smoke-batch-wm-advance",
                "device_id": "dev-smoke-primary",
                "started_at_utc_ms": t0 + 60_000,
                "finished_at_utc_ms": t0 + 60_000,
                "source_generations": batch["source_generations"],
                "watermarks": [
                    {
                        "device_id": "dev-smoke-primary",
                        "source_kind": "pi_session",
                        "source_natural_key": batch["source_generations"][0]["source_natural_key"],
                        "watermark_byte_offset": 8192,
                        "consumed_prefix_sha256": _sha256("wm-8192"),
                        "updated_at_utc_ms": t0 + 60_000,
                    }
                ],
            }
            receipt = wh.ingest(wm_advance)
            self.assertEqual(receipt.inserted_rows, 0)
            self.assertGreaterEqual(receipt.updated_rows, 1)

    def test_session_dossier_draft_immutable_tuple_snapshots(self) -> None:
        exposures = [SkillExposureSummary(skill_slug="s1", exposure_count=1)]
        pointers = [
            EvidenceRef(
                kind="raw_pointer",
                ref_id="r1",
                source_generation_id="1",
                content_sha256=_sha256("p1"),
                pointer_uri="rsi://test/1",
                byte_start=0,
                byte_end=10,
            )
        ]
        draft = SessionDossierDraft(
            dossier_id="d-imm",
            session_key=SessionKey("dev-1", "pi", "sess-1"),
            privacy_tier="public",
            scope_id="global_public",
            user_intent=None,
            tool_summary=ToolSummary(total_calls=1, error_calls=0),
            skill_exposures=exposures,  # type: ignore[arg-type]
            raw_pointers=pointers,  # type: ignore[arg-type]
        )
        exposures.append(SkillExposureSummary(skill_slug="hacked", exposure_count=99))
        pointers.clear()
        self.assertIsInstance(draft.skill_exposures, tuple)
        self.assertIsInstance(draft.raw_pointers, tuple)
        self.assertEqual(len(draft.skill_exposures), 1)
        self.assertEqual(len(draft.raw_pointers), 1)

        with self.assertRaises(TypeError):
            SessionDossierDraft(
                dossier_id="d-bad",
                session_key=SessionKey("dev-1", "pi", "sess-1"),
                privacy_tier="public",
                scope_id="global_public",
                user_intent=None,
                tool_summary=ToolSummary(total_calls=0, error_calls=0),
                skill_exposures=["not-a-summary"],  # type: ignore[arg-type]
                raw_pointers=(),
            )

    def test_explicit_generation_id_ownership_and_source_kind_guards(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-a", "primary", now_utc_ms=t0)
            wh.store.upsert_device("dev-b", "auxiliary", now_utc_ms=t0)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            wh.store.ensure_ingest_batch("b-gen-0", "dev-a", "test", "1.0", t0, status="committed")

            gen_a_sess = wh.store.register_source_generation(
                "dev-a", "pi_session", "a.jsonl", _sha256("a-l1"), "rsi-source://a", "b-gen-0",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_b_sess = wh.store.register_source_generation(
                "dev-b", "pi_session", "b.jsonl", _sha256("b-l1"), "rsi-source://b", "b-gen-0",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_a_falcon = wh.store.register_source_generation(
                "dev-a", "falcon_jev", "f.sqlite", _sha256("f-l1"), "rsi-source://f", "b-gen-0",
                first_seen_utc_ms=t0,
            )
            gen_a_if = wh.store.register_source_generation(
                "dev-a", "info_flow_event", "if.jsonl", _sha256("if-l1"), "rsi-source://if", "b-gen-0",
                first_seen_utc_ms=t0,
            )

            # 1. Cross-device explicit source_generation_id rejected in warehouse.ingest
            with self.assertRaisesRegex(ValueError, "belongs to device_id"):
                wh.ingest({
                    "batch_id": "b-gen-bad-dev",
                    "device_id": "dev-a",
                    "started_at_utc_ms": t0,
                    "finished_at_utc_ms": t0 + 100,
                    "sessions": [{
                        "device_id": "dev-a",
                        "agent_host": "pi",
                        "external_session_id": "s-bad-dev",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "model_harness_sk": mh_sk,
                        "started_at_utc_ms": t0,
                        "source_generation_id": gen_b_sess,
                        "excerpt_sha256": _sha256("s-bad-dev"),
                    }],
                })

            # 2. Incompatible source_kind (falcon_jev / info_flow_event) on session rejected in warehouse.ingest
            for bad_gid in (gen_a_falcon, gen_a_if):
                with self.assertRaisesRegex(ValueError, "incompatible source_kind"):
                    wh.ingest({
                        "batch_id": f"b-gen-bad-kind-{bad_gid}",
                        "device_id": "dev-a",
                        "started_at_utc_ms": t0,
                        "finished_at_utc_ms": t0 + 100,
                        "sessions": [{
                            "device_id": "dev-a",
                            "agent_host": "pi",
                            "external_session_id": f"s-bad-kind-{bad_gid}",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "model_harness_sk": mh_sk,
                            "started_at_utc_ms": t0,
                            "source_generation_id": bad_gid,
                            "excerpt_sha256": _sha256(f"s-bad-kind-{bad_gid}"),
                        }],
                    })

            # 3. Session generation on info_flow_event rejected in warehouse.ingest
            with self.assertRaisesRegex(ValueError, "incompatible source_kind"):
                wh.ingest({
                    "batch_id": "b-gen-bad-if",
                    "device_id": "dev-a",
                    "started_at_utc_ms": t0,
                    "finished_at_utc_ms": t0 + 100,
                    "info_flow_events": [{
                        "device_id": "dev-a",
                        "channel_name": "ch",
                        "flow_event_natural_id": "if-bad",
                        "anomaly_kind": "signal_loss",
                        "severity": "low",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "occurred_at_utc_ms": t0,
                        "source_generation_id": gen_a_sess,
                        "excerpt_sha256": _sha256("if-bad"),
                    }],
                })

            # 4. Direct SQLite trigger backstops on fact_session, fact_tool_event, fact_skill_exposure
            with self.assertRaises(sqlite3.IntegrityError):
                wh.store.upsert_session(
                    "dev-a", "pi", "s-trig-bad", "public", "global_public", mh_sk,
                    t0, gen_a_falcon, _sha256("trig-s"), "b-gen-0",
                )
            sess_ok = wh.store.upsert_session(
                "dev-a", "pi", "s-ok", "public", "global_public", mh_sk,
                t0, gen_a_sess, _sha256("ok-s"), "b-gen-0",
            )
            with self.assertRaises(sqlite3.IntegrityError):
                wh.store.upsert_tool_event(
                    sess_ok, "dev-a", "pi", "t-trig-bad", t0 + 10, "read",
                    gen_b_sess, _sha256("trig-t"), "b-gen-0",
                )
            with self.assertRaises(sqlite3.IntegrityError):
                wh.store.upsert_skill_exposure(
                    sess_ok, "dev-a", "pi", "e-trig-bad", "skill-x", "public", "global_public",
                    mh_sk, "skill_md", t0 + 20, gen_a_if, _sha256("trig-e"), "b-gen-0",
                )

    def test_exposure_harness_dict_rejected_and_parent_harness_update_reconciles_dws(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.ingest({
                "batch_id": "b-mh-1",
                "device_id": "dev-mh",
                "started_at_utc_ms": t0,
                "finished_at_utc_ms": t0 + 1000,
                "devices": [{"device_id": "dev-mh", "host_role": "primary"}],
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi", "log_format": "jsonl"}],
                "model_harnesses": [
                    {"harness_type": "pi", "model_id": "m-a", "provider_family": "example"},
                    {"harness_type": "pi", "model_id": "m-b", "provider_family": "example"},
                ],
                "skill_versions": [{
                    "skill_slug": "sk-mh",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "content_sha256": _sha256("sk-mh-v1"),
                    "valid_from_utc_ms": t0 - 10_000,
                }],
                "source_generations": [{
                    "device_id": "dev-mh",
                    "source_kind": "pi_session",
                    "agent_host": "pi",
                    "source_natural_key": "mh.jsonl",
                    "first_line_sha256": _sha256("mh-l1"),
                    "pointer_uri": "rsi-source://mh",
                    "first_seen_utc_ms": t0,
                }],
                "sessions": [{
                    "device_id": "dev-mh",
                    "agent_host": "pi",
                    "external_session_id": "s-mh",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "model_harness": {"harness_type": "pi", "model_id": "m-a", "provider_family": "example"},
                    "started_at_utc_ms": t0,
                    "source_natural_key": "mh.jsonl",
                    "excerpt_sha256": _sha256("s-mh"),
                }],
                "skill_exposures": [{
                    "device_id": "dev-mh",
                    "agent_host": "pi",
                    "external_session_id": "s-mh",
                    "exposure_natural_id": "e-mh-1",
                    "skill_slug": "sk-mh",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "occurred_at_utc_ms": t0 + 100,
                    "source_natural_key": "mh.jsonl",
                    "excerpt_sha256": _sha256("e-mh-1"),
                }],
            })

            # Conflicting model_harness DICT on child exposure MUST be rejected (no bypass!)
            with self.assertRaisesRegex(ValueError, "conflicts with parent fact_session"):
                wh.ingest({
                    "batch_id": "b-mh-bad-dict",
                    "device_id": "dev-mh",
                    "started_at_utc_ms": t0 + 2000,
                    "finished_at_utc_ms": t0 + 3000,
                    "source_generations": [{
                        "device_id": "dev-mh",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "mh.jsonl",
                        "first_line_sha256": _sha256("mh-l1"),
                        "pointer_uri": "rsi-source://mh",
                        "first_seen_utc_ms": t0,
                    }],
                    "skill_exposures": [{
                        "device_id": "dev-mh",
                        "agent_host": "pi",
                        "external_session_id": "s-mh",
                        "exposure_natural_id": "e-mh-bad",
                        "skill_slug": "sk-mh",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "model_harness": {"harness_type": "pi", "model_id": "m-b", "provider_family": "example"},
                        "occurred_at_utc_ms": t0 + 200,
                        "source_natural_key": "mh.jsonl",
                        "excerpt_sha256": _sha256("e-mh-bad"),
                    }],
                })

            # Updating parent session's harness atomically reconciles child exposure + rebuilds DWS
            mh_b_sk = wh.store.upsert_model_harness("pi", "m-b", "example", now_utc_ms=t0)
            gen_id = wh.store._conn.execute("SELECT generation_id FROM ods_source_generation LIMIT 1").fetchone()[0]
            wh.store.upsert_session(
                "dev-mh", "pi", "s-mh", "public", "global_public", mh_b_sk,
                t0, gen_id, _sha256("s-mh"), "b-mh-1", updated_at_utc_ms=t0 + 5000,
            )
            _, exp_rows = wh.store.query_readonly("SELECT model_harness_sk FROM fact_skill_exposure")
            self.assertEqual(exp_rows, [{"model_harness_sk": mh_b_sk}])
            _, dws_rows = wh.store.query_readonly("SELECT model_harness_sk, exposure_count FROM dws_skill_daily")
            self.assertEqual(dws_rows, [{"model_harness_sk": mh_b_sk, "exposure_count": 1}])

    def test_scd2_close_reattributes_linked_exposures_and_refreshes_dws(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-scd", "primary", now_utc_ms=t0)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            wh.store.ensure_ingest_batch("b-scd", "dev-scd", "test", "1.0", t0, status="committed")
            gen_id = wh.store.register_source_generation(
                "dev-scd", "pi_session", "scd.jsonl", _sha256("scd-l1"), "rsi-source://scd", "b-scd",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sv1 = wh.store.upsert_skill_version_scd2(
                "sk-scd", "public", "global_public", _sha256("v1"), t0 - 60_000,
            )
            sess_sk = wh.store.upsert_session(
                "dev-scd", "pi", "s-scd", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("s-scd"), "b-scd",
            )
            # Exposure at t0 + 20_000 initially resolves to open-ended sv1
            wh.store.upsert_skill_exposure(
                sess_sk, "dev-scd", "pi", "e-before", "sk-scd", "public", "global_public",
                mh_sk, "skill_md", t0 + 5_000, gen_id, _sha256("e-before"), "b-scd",
            )
            wh.store.upsert_skill_exposure(
                sess_sk, "dev-scd", "pi", "e-after", "sk-scd", "public", "global_public",
                mh_sk, "skill_md", t0 + 20_000, gen_id, _sha256("e-after"), "b-scd",
            )
            wh.store.refresh_dws_for_dates()

            # Now close sv1 at t0 + 10_000 by opening sv2 -> e-after MUST re-attribute to sv2 and DWS MUST refresh!
            sv2 = wh.store.upsert_skill_version_scd2(
                "sk-scd", "public", "global_public", _sha256("v2"), t0 + 10_000,
            )
            _, exps = wh.store.query_readonly(
                "SELECT exposure_natural_id, skill_version_sk FROM fact_skill_exposure ORDER BY exposure_natural_id"
            )
            self.assertEqual(
                exps,
                [
                    {"exposure_natural_id": "e-after", "skill_version_sk": sv2},
                    {"exposure_natural_id": "e-before", "skill_version_sk": sv1},
                ],
            )
            _, dws = wh.store.query_readonly(
                "SELECT skill_version_sk, exposure_count FROM dws_skill_daily ORDER BY skill_version_sk"
            )
            self.assertEqual(
                dws,
                [
                    {"skill_version_sk": sv1, "exposure_count": 1},
                    {"skill_version_sk": sv2, "exposure_count": 1},
                ],
            )

    def test_rotation_to_partial_empty_first_line_skips_provisional_generation(self) -> None:
        t0 = 1775005200000
        empty_sha = hashlib.sha256(b"").hexdigest()
        with RSIWarehouse(":memory:") as wh:
            # Step 1: Populated gen-1
            wh.ingest({
                "batch_id": "b-rot-1",
                "device_id": "dev-rot",
                "started_at_utc_ms": t0,
                "finished_at_utc_ms": t0 + 1000,
                "devices": [{"device_id": "dev-rot", "host_role": "primary"}],
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi", "log_format": "jsonl"}],
                "model_harnesses": [{"harness_type": "pi", "model_id": "m1", "provider_family": "example"}],
                "source_generations": [{
                    "device_id": "dev-rot",
                    "source_kind": "pi_session",
                    "agent_host": "pi",
                    "source_natural_key": "rot.jsonl",
                    "generation_token": "gen-1",
                    "first_line_sha256": _sha256("line-1-gen1"),
                    "pointer_uri": "rsi-source://rot",
                    "last_known_size_bytes": 64,
                    "first_seen_utc_ms": t0,
                }],
                "watermarks": [{
                    "device_id": "dev-rot",
                    "source_kind": "pi_session",
                    "source_natural_key": "rot.jsonl",
                    "generation_token": "gen-1",
                    "watermark_byte_offset": 64,
                    "consumed_prefix_sha256": _sha256("prefix-64"),
                    "collection_status": "ok",
                }],
            })

            # Step 2: Rotate to partial/empty first line (collection_status='rotated', EMPTY_SHA256, offset=0)
            wh.ingest({
                "batch_id": "b-rot-2-partial",
                "device_id": "dev-rot",
                "started_at_utc_ms": t0 + 2000,
                "finished_at_utc_ms": t0 + 3000,
                "source_generations": [{
                    "device_id": "dev-rot",
                    "source_kind": "pi_session",
                    "agent_host": "pi",
                    "source_natural_key": "rot.jsonl",
                    "generation_token": "gen-2",
                    "first_line_sha256": empty_sha,
                    "pointer_uri": "rsi-source://rot",
                    "last_known_size_bytes": 12,
                    "first_seen_utc_ms": t0 + 2000,
                }],
                "watermarks": [{
                    "device_id": "dev-rot",
                    "source_kind": "pi_session",
                    "source_natural_key": "rot.jsonl",
                    "generation_token": "gen-2",
                    "watermark_byte_offset": 0,
                    "collection_status": "rotated",
                }],
            })
            _, gens_mid = wh.store.query_readonly("SELECT generation_token, first_line_sha256 FROM ods_source_generation")
            self.assertEqual(len(gens_mid), 1)
            self.assertEqual(gens_mid[0]["generation_token"], "gen-1")

            # Step 3: Complete line arrives on rotated gen-2
            wh.ingest({
                "batch_id": "b-rot-3-complete",
                "device_id": "dev-rot",
                "started_at_utc_ms": t0 + 4000,
                "finished_at_utc_ms": t0 + 5000,
                "source_generations": [{
                    "device_id": "dev-rot",
                    "source_kind": "pi_session",
                    "agent_host": "pi",
                    "source_natural_key": "rot.jsonl",
                    "generation_token": "gen-2",
                    "first_line_sha256": _sha256("line-1-gen2"),
                    "pointer_uri": "rsi-source://rot",
                    "last_known_size_bytes": 80,
                    "first_seen_utc_ms": t0 + 4000,
                }],
                "watermarks": [{
                    "device_id": "dev-rot",
                    "source_kind": "pi_session",
                    "source_natural_key": "rot.jsonl",
                    "generation_token": "gen-2",
                    "watermark_byte_offset": 80,
                    "consumed_prefix_sha256": _sha256("prefix-80"),
                    "collection_status": "rotated",
                }],
                "sessions": [{
                    "device_id": "dev-rot",
                    "agent_host": "pi",
                    "external_session_id": "s-rot-gen2",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "started_at_utc_ms": t0 + 4000,
                    "source_natural_key": "rot.jsonl",
                    "generation_token": "gen-2",
                    "excerpt_sha256": _sha256("s-rot-gen2"),
                }],
            })
            _, gens_final = wh.store.query_readonly(
                "SELECT generation_id, generation_token, first_line_sha256 FROM ods_source_generation ORDER BY generation_id"
            )
            self.assertEqual(len(gens_final), 2)
            self.assertTrue(all(g["first_line_sha256"] != empty_sha for g in gens_final))
            gen2_id = gens_final[1]["generation_id"]
            _, wm_rows = wh.store.query_readonly("SELECT current_generation_id, watermark_byte_offset FROM ods_ingest_watermark")
            self.assertEqual(wm_rows, [{"current_generation_id": gen2_id, "watermark_byte_offset": 80}])
            _, sess_rows = wh.store.query_readonly("SELECT source_generation_id FROM fact_session")
            self.assertEqual(sess_rows, [{"source_generation_id": gen2_id}])

    def test_file_readonly_connection_holds_single_wal_snapshot(self) -> None:
        t0 = 1775005200000
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "snapshot.sqlite"
            with WarehouseStore(db_path) as writer:
                writer.upsert_device("dev-snap-1", "primary", now_utc_ms=t0)
                with writer.readonly_connection() as ro_conn:
                    before = ro_conn.execute("SELECT COUNT(*) FROM dim_device").fetchone()[0]
                    self.assertEqual(before, 1)
                    # Concurrent writer commits a second device while ro_conn is inside its read snapshot
                    writer.upsert_device("dev-snap-2", "auxiliary", now_utc_ms=t0 + 1000)
                    during = ro_conn.execute("SELECT COUNT(*) FROM dim_device").fetchone()[0]
                    self.assertEqual(during, 1, "Read snapshot must stay isolated from concurrent commits")

                # A new readonly_connection sees the committed row
                with writer.readonly_connection() as ro_conn2:
                    after = ro_conn2.execute("SELECT COUNT(*) FROM dim_device").fetchone()[0]
                    self.assertEqual(after, 2)

    def test_rule_views_l2_time_bounds_and_exact_trial_id_isolation(self) -> None:
        # 2026-04-15 12:00:00 CST == 2026-04-15 04:00:00 UTC == 1776225600000
        as_of_ms = 1776225600000
        old_ms = as_of_ms - 45 * 86_400_000  # 45 days before as_of -> outside 30-day window!
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-rv", "primary", now_utc_ms=old_ms)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=old_ms)
            mh_sk = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=old_ms)
            wh.store.ensure_ingest_batch("b-rv", "dev-rv", "test", "1.0", old_ms, status="committed")
            gen_s = wh.store.register_source_generation(
                "dev-rv", "pi_session", "rv.jsonl", _sha256("rv-s"), "rsi-source://rv-s", "b-rv",
                agent_host="pi", first_seen_utc_ms=old_ms,
            )
            gen_if = wh.store.register_source_generation(
                "dev-rv", "info_flow_event", "rv-if.jsonl", _sha256("rv-if"), "rsi-source://rv-if", "b-rv",
                first_seen_utc_ms=old_ms,
            )
            wh.store.upsert_rule("rule-rv", "sk-rv", "hard_gate", "public", "global_public", introduced_at_utc_ms=old_ms)
            wh.store.sync_tuning_config({}, updated_at_utc_ms=old_ms)
            wh.store.set_warehouse_clock(as_of_ms, "2026-04-15")

            # Insert 2 verified bundles: one linked to an out-of-window info_flow_event, one session-scoped scorer bundle
            b_old = json.dumps({
                "bundleId": "b-old-if",
                "deviceId": "dev-rv",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {"rawPointers": [{
                    "kind": "raw_pointer",
                    "refId": "p-old",
                    "sourceGenerationId": str(gen_if),
                    "contentSha256": _sha256("p-old"),
                    "pointerUri": "rsi-source://dev-rv/info_flow_event/old.jsonl",
                    "byteStart": 0,
                    "byteEnd": 10,
                }]},
            })
            b_trial1 = json.dumps({
                "bundleId": "b-trial-1",
                "deviceId": "dev-rv",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {"rawPointers": [{
                    "kind": "raw_pointer",
                    "refId": "p-t1",
                    "sourceGenerationId": str(gen_s),
                    "contentSha256": _sha256("p-t1"),
                    "pointerUri": "rsi-source://dev-rv/pi_session/t1.jsonl",
                    "byteStart": 0,
                    "byteEnd": 20,
                }]},
            })
            wh.store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id
                ) VALUES
                    ('b-old-if', 'info_flow_audit', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-rv')
                """,
                (_sha256("bo"), b_old, old_ms),
            )
            # Out-of-window info_flow_event (45 days old) referencing rule-rv
            wh.store.upsert_info_flow_event(
                "dev-rv", "other", "if-old", "missed_reply", "info", "public", "global_public",
                old_ms, "b-rv", rule_id="rule-rv", evidence_bundle_id="b-old-if",
                source_generation_id=gen_if, excerpt_sha256=_sha256("if-old"),
            )

            # 1. v_ads_unobserved_rule_refs_30d L2 MUST NOT attach out-of-window bundle!
            q_unobs = wh.run_query(
                "v_ads_unobserved_rule_refs_30d",
                level="L2",
                filters={"rule_id": "rule-rv"},
            )
            self.assertEqual(q_unobs["row_count"], 1)
            self.assertEqual(q_unobs["raw_pointers"], [])
            self.assertEqual(q_unobs["l2_status"], "unavailable_unverified_evidence")

            # 2. Shadow trials: trial-1 has a verified bundle via its session; trial-2 shares rule_id but has NO bundle
            sess1 = wh.store.upsert_session(
                "dev-rv", "pi", "s-t1", "public", "global_public", mh_sk,
                as_of_ms - 10_000, gen_s, _sha256("s-t1"), "b-rv",
            )
            sess2 = wh.store.upsert_session(
                "dev-rv", "pi", "s-t2", "public", "global_public", mh_sk,
                as_of_ms - 10_000, gen_s, _sha256("s-t2"), "b-rv",
            )
            wh.store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES
                    ('b-trial-1', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-rv', ?)
                """,
                (_sha256("bt1"), b_trial1, as_of_ms, sess1),
            )
            wh.store._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label,
                    score, passed, evidence_complete, evidence_bundle_id,
                    occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES (
                    'j-t1', 's', 'sk-rv', 'public', 'global_public',
                    ?, 'dev-rv', ?, 'scored', 'pass',
                    0.9, 1, 1, 'b-trial-1', ?, ?, '2026-04-15', 'b-rv'
                )
                """,
                (sess1, mh_sk, as_of_ms - 5_000, as_of_ms - 5_000),
            )
            ver_sha = _sha256("rule-rv-v1")
            # Two trials evaluating the SAME session_sk with a session-scoped scorer bundle:
            # v_ads_shadow_rule_readiness MUST fail closed for BOTH trials (no cross-trial contamination!)
            wh.store.record_shadow_trial("trial-1", "rule-rv", ver_sha, "public", "global_public", as_of_ms - 20_000, "b-rv")
            wh.store.record_shadow_trial("trial-2", "rule-rv", ver_sha, "public", "global_public", as_of_ms - 20_000, "b-rv")
            wh.store.record_shadow_evaluation("ev-1", "rule-rv", ver_sha, "trial-1", "public", "global_public", sess1, 1, as_of_ms - 5_000, "b-rv")
            wh.store.record_shadow_evaluation("ev-2", "rule-rv", ver_sha, "trial-2", "public", "global_public", sess1, 1, as_of_ms - 5_000, "b-rv")

            _, shadow_rows = wh.store.query_readonly("SELECT * FROM v_ads_shadow_rule_readiness ORDER BY trial_id")
            self.assertEqual([r["trial_id"] for r in shadow_rows], ["trial-1", "trial-2"])
            with wh.store.readonly_connection() as ro_conn:
                ptrs_t1 = wh._load_verified_l2_lineage("v_ads_shadow_rule_readiness", [shadow_rows[0]], conn=ro_conn)
                ptrs_t2 = wh._load_verified_l2_lineage("v_ads_shadow_rule_readiness", [shadow_rows[1]], conn=ro_conn)
            self.assertEqual(ptrs_t1, [])
            self.assertEqual(ptrs_t2, [])
            q_sh = wh.run_query("v_ads_shadow_rule_readiness", level="L2", filters={"rule_id": "rule-rv"})
            self.assertEqual(q_sh["raw_pointers"], [])
            self.assertEqual(q_sh["l2_status"], "unavailable_unverified_evidence")

    def test_l2_strict_bundle_json_and_pointer_validation_fails_closed(self) -> None:
        t0 = 1775005200000
        # 1. Non-JSON string safely returns [] in extractor without crashing
        self.assertEqual(
            RSIWarehouse._extract_verified_raw_pointers({
                "evidence_bundle_id": "b-bad",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "bundle_json": "{not-valid-json",
            }),
            [],
        )

        # 2. DB CHECK constraint rejects non-JSON and non-object JSON in dwd_evidence_bundle
        with RSIWarehouse(":memory:") as wh:
            wh.ingest(build_smoke_fixture_batch())
            with self.assertRaises(sqlite3.IntegrityError):
                wh.store._conn.execute(
                    """
                    INSERT INTO dwd_evidence_bundle (
                        evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                        zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                        bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id
                    ) VALUES ('b-bad-json', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, '{bad', ?, 'smoke-batch-001')
                    """,
                    (_sha256("bad"), t0),
                )

            # 3. Valid JSON objects with mismatched metadata, bad pointerUri, or bad coordinate types fail closed
            mh_sk = wh.store.upsert_model_harness("pi", "smoke-model-v1", "example", now_utc_ms=t0)
            sv_sk = wh.store._conn.execute("SELECT skill_version_sk FROM dim_skill_version LIMIT 1").fetchone()[0]
            pub_sess_sk = wh.store._conn.execute(
                "SELECT session_sk FROM fact_session WHERE external_session_id = 'smoke-sess-001'"
            ).fetchone()[0]

            malformed_bundle = json.dumps({
                "bundleId": "bundle-malformed-ptrs",
                "privacyTier": "public",
                "scopeId": "global_public",
                "artifacts": {
                    "rawPointers": [
                        # bool coordinate (type(True) is not int)
                        {
                            "kind": "raw_pointer",
                            "refId": "p-bool",
                            "sourceGenerationId": "1",
                            "contentSha256": _sha256("p1"),
                            "pointerUri": "rsi-source://ok/file.jsonl",
                            "byteStart": True,
                            "byteEnd": 10,
                        },
                        # reversed coordinate (byteStart > byteEnd)
                        {
                            "kind": "raw_pointer",
                            "refId": "p-rev",
                            "sourceGenerationId": "1",
                            "contentSha256": _sha256("p2"),
                            "pointerUri": "rsi-source://ok/file.jsonl",
                            "byteStart": 50,
                            "byteEnd": 10,
                        },
                        # traversal / percent-encoded pointerUri
                        {
                            "kind": "raw_pointer",
                            "refId": "p-uri",
                            "sourceGenerationId": "1",
                            "contentSha256": _sha256("p3"),
                            "pointerUri": "rsi-source://ok/../secret%2ejsonl",
                            "byteStart": 0,
                            "byteEnd": 10,
                        },
                        # invalid lineStart = 0
                        {
                            "kind": "raw_pointer",
                            "refId": "p-line0",
                            "sourceGenerationId": "1",
                            "contentSha256": _sha256("p4"),
                            "pointerUri": "skills/demo/SKILL.md",
                            "lineStart": 0,
                            "lineEnd": 5,
                        },
                        # missing coordinate pair altogether
                        {
                            "kind": "raw_pointer",
                            "refId": "p-nocoord",
                            "sourceGenerationId": "1",
                            "contentSha256": _sha256("p5"),
                            "pointerUri": "rsi-source://ok/file.jsonl",
                        },
                    ]
                },
            })
            mismatched_bundle = json.dumps({
                "bundleId": "WRONG-ID",
                "privacyTier": "public",
                "scopeId": "global_public",
                "artifacts": {
                    "rawPointers": [{
                        "kind": "raw_pointer",
                        "refId": "p-ok",
                        "sourceGenerationId": "1",
                        "contentSha256": _sha256("p6"),
                        "pointerUri": "rsi-source://ok/file.jsonl",
                        "byteStart": 0,
                        "byteEnd": 10,
                    }]
                },
            })
            wh.store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES
                    ('bundle-malformed-ptrs', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'smoke-batch-001', ?),
                    ('bundle-mismatched-meta', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'smoke-batch-001', ?)
                """,
                (_sha256("bm"), malformed_bundle, t0, pub_sess_sk, _sha256("bmm"), mismatched_bundle, t0, pub_sess_sk),
            )
            wh.store._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                    skill_version_sk, session_sk, device_id, judge_model_harness_sk, verdict, label,
                    score, passed, evidence_complete, evidence_bundle_id,
                    occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES
                    ('j-mal', 's', 'smoke-skill', 'public', 'global_public', ?, ?, 'dev-smoke-primary', ?, 'scored', 'pass', 0.9, 1, 1, 'bundle-malformed-ptrs', ?, ?, '2026-04-01', 'smoke-batch-001'),
                    ('j-mis', 's', 'smoke-skill', 'public', 'global_public', ?, ?, 'dev-smoke-primary', ?, 'scored', 'pass', 0.9, 1, 1, 'bundle-mismatched-meta', ?, ?, '2026-04-01', 'smoke-batch-001')
                """,
                (sv_sk, pub_sess_sk, mh_sk, t0 + 1000, t0 + 1000, sv_sk, pub_sess_sk, mh_sk, t0 + 2000, t0 + 2000),
            )
            q_l2 = wh.run_query(
                "v_ads_skill_version_comparison",
                level="L2",
                filters={"privacy_tier": "public", "skill_slug": "smoke-skill"},
            )
            self.assertEqual(q_l2["raw_pointers"], [])
            self.assertEqual(q_l2["l2_status"], "unavailable_unverified_evidence")

    def test_shadow_label_partial_composite_key_and_surrogate_mismatch_rejected(self) -> None:
        t0 = 1775005200000
        ver_sha = _sha256("rule-sh-v1")
        with RSIWarehouse(":memory:") as wh:
            wh.ingest({
                "batch_id": "b-sh-keys-1",
                "device_id": "dev-shk",
                "started_at_utc_ms": t0,
                "finished_at_utc_ms": t0 + 1000,
                "devices": [{"device_id": "dev-shk", "host_role": "primary"}],
                "agent_hosts": [{"agent_host": "pi", "display_name": "Pi", "log_format": "jsonl"}],
                "model_harnesses": [{"harness_type": "pi", "model_id": "m1", "provider_family": "example"}],
                "rules": [{
                    "rule_id": "rule-shk",
                    "skill_slug": "sk-shk",
                    "rule_kind": "hard_gate",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                }],
                "source_generations": [{
                    "device_id": "dev-shk",
                    "source_kind": "pi_session",
                    "agent_host": "pi",
                    "source_natural_key": "shk.jsonl",
                    "first_line_sha256": _sha256("shk-l1"),
                    "pointer_uri": "rsi-source://shk",
                    "first_seen_utc_ms": t0,
                }],
                "sessions": [{
                    "device_id": "dev-shk",
                    "agent_host": "pi",
                    "external_session_id": "s-shk",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "started_at_utc_ms": t0,
                    "source_natural_key": "shk.jsonl",
                    "excerpt_sha256": _sha256("s-shk"),
                }],
                "shadow_trials": [{
                    "trial_id": "trial-shk-1",
                    "rule_id": "rule-shk",
                    "rule_version_sha256": ver_sha,
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "started_at_utc_ms": t0,
                }],
                "shadow_evaluations": [{
                    "shadow_eval_natural_id": "ev-shk-1",
                    "rule_id": "rule-shk",
                    "rule_version_sha256": ver_sha,
                    "trial_id": "trial-shk-1",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "device_id": "dev-shk",
                    "agent_host": "pi",
                    "external_session_id": "s-shk",
                    "would_block": 1,
                    "occurred_at_utc_ms": t0 + 100,
                }],
            })
            eval_sk = wh.store._conn.execute("SELECT shadow_eval_sk FROM fact_shadow_evaluation LIMIT 1").fetchone()[0]

            # 1. Partial composite key (trial_id + shadow_eval_natural_id only) MUST raise ValueError
            with self.assertRaisesRegex(ValueError, "Partial shadow composite key"):
                wh.ingest({
                    "batch_id": "b-sh-keys-partial",
                    "device_id": "dev-shk",
                    "started_at_utc_ms": t0 + 2000,
                    "finished_at_utc_ms": t0 + 3000,
                    "shadow_label_events": [{
                        "trial_id": "trial-shk-WRONG",
                        "shadow_eval_natural_id": "ev-shk-1",
                        "recorded_at_utc_ms": t0 + 2000,
                        "confirmed_true_positive": 1,
                    }],
                })

            # 2. Explicit shadow_eval_sk with conflicting trial_id MUST raise ValueError
            with self.assertRaisesRegex(ValueError, "conflicts with trial_id"):
                wh.ingest({
                    "batch_id": "b-sh-keys-conflict",
                    "device_id": "dev-shk",
                    "started_at_utc_ms": t0 + 2000,
                    "finished_at_utc_ms": t0 + 3000,
                    "shadow_label_events": [{
                        "shadow_eval_sk": eval_sk,
                        "trial_id": "trial-shk-WRONG",
                        "recorded_at_utc_ms": t0 + 2000,
                        "confirmed_true_positive": 1,
                    }],
                })

            # 3. Explicit shadow_eval_sk with matching key fields succeeds
            wh.ingest({
                "batch_id": "b-sh-keys-ok",
                "device_id": "dev-shk",
                "started_at_utc_ms": t0 + 2000,
                "finished_at_utc_ms": t0 + 3000,
                "shadow_label_events": [{
                    "shadow_eval_sk": eval_sk,
                    "trial_id": "trial-shk-1",
                    "rule_id": "rule-shk",
                    "recorded_at_utc_ms": t0 + 2000,
                    "confirmed_true_positive": 1,
                }],
            })
            _, lbls = wh.store.query_readonly("SELECT shadow_eval_sk, confirmed_true_positive FROM fact_shadow_label_event")
            self.assertEqual(lbls, [{"shadow_eval_sk": eval_sk, "confirmed_true_positive": 1}])

    def test_p0_composite_fk_parent_device_host_harness_and_session_sk_verification(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-a", "primary", now_utc_ms=t0)
            wh.store.upsert_device("dev-b", "auxiliary", now_utc_ms=t0)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl")
            wh.store.upsert_agent_host("codex", "Codex", "jsonl")
            mh1 = wh.store.upsert_model_harness("pi", "m-1", "example", now_utc_ms=t0)
            mh2 = wh.store.upsert_model_harness("pi", "m-2", "example", now_utc_ms=t0)
            wh.store.ensure_ingest_batch("b-fk", "dev-a", "test", "1.0", t0, status="committed")
            gen_a_pi = wh.store.register_source_generation(
                "dev-a", "pi_session", "a-pi.jsonl", _sha256("a-pi"),
                "rsi-source://dev-a/pi_session/a-pi.jsonl", "b-fk", agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_b_pi = wh.store.register_source_generation(
                "dev-b", "pi_session", "b-pi.jsonl", _sha256("b-pi"),
                "rsi-source://dev-b/pi_session/b-pi.jsonl", "b-fk", agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_a_codex = wh.store.register_source_generation(
                "dev-a", "codex_session", "a-codex.jsonl", _sha256("a-codex"),
                "rsi-source://dev-a/codex_session/a-codex.jsonl", "b-fk", agent_host="codex", first_seen_utc_ms=t0,
            )
            sess_sk = wh.store.upsert_session(
                "dev-a", "pi", "s-fk-1", "public", "global_public", mh1,
                t0, gen_a_pi, _sha256("s-fk-1"), "b-fk",
            )
            sv1 = wh.store.upsert_skill_version_scd2("sk-fk", "public", "global_public", _sha256("v1"), t0 - 1000)
            wh.store.upsert_skill_exposure(
                sess_sk, "dev-a", "pi", "exp-fk-1", "sk-fk", "public", "global_public",
                mh1, "skill_md", t0 + 100, gen_a_pi, _sha256("exp-fk-1"), "b-fk",
                skill_version_sk=sv1,
            )

            # 1. Direct SQL fact_tool_event with wrong device_id or wrong agent_host MUST fail composite FK
            with self.assertRaises(sqlite3.IntegrityError):
                wh.store._conn.execute(
                    """
                    INSERT INTO fact_tool_event (
                        session_sk, device_id, agent_host, tool_call_natural_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        tool_name, source_generation_id, excerpt_sha256, ingest_batch_id
                    ) VALUES (?, 'dev-b', 'pi', 'tc-wrong-dev', ?, ?, '2026-04-01', 'bash', ?, ?, 'b-fk')
                    """,
                    (sess_sk, t0 + 50, t0 + 50, gen_b_pi, _sha256("tc1")),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                wh.store._conn.execute(
                    """
                    INSERT INTO fact_tool_event (
                        session_sk, device_id, agent_host, tool_call_natural_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        tool_name, source_generation_id, excerpt_sha256, ingest_batch_id
                    ) VALUES (?, 'dev-a', 'codex', 'tc-wrong-host', ?, ?, '2026-04-01', 'bash', ?, ?, 'b-fk')
                    """,
                    (sess_sk, t0 + 50, t0 + 50, gen_a_codex, _sha256("tc2")),
                )

            # 2. Direct SQL exposure update to mismatched harness fails at commit (deferred composite FK)
            with self.assertRaises(sqlite3.IntegrityError):
                with wh.store.transaction() as conn:
                    conn.execute(
                        "UPDATE fact_skill_exposure SET model_harness_sk = ? WHERE session_sk = ?",
                        (mh2, sess_sk),
                    )

            # 3. Direct SQL parent session harness update bypassing exposure reconciliation fails at commit
            with self.assertRaises(sqlite3.IntegrityError):
                with wh.store.transaction() as conn:
                    conn.execute(
                        "UPDATE fact_session SET model_harness_sk = ? WHERE session_sk = ?",
                        (mh2, sess_sk),
                    )

            # 4. store.upsert_session updates parent + reconciles exposures + DWS cleanly in ONE transaction
            wh.store.upsert_session(
                "dev-a", "pi", "s-fk-1", "public", "global_public", mh2,
                t0, gen_a_pi, _sha256("s-fk-1"), "b-fk",
            )
            _, exp_rows = wh.store.query_readonly(
                "SELECT model_harness_sk FROM fact_skill_exposure WHERE session_sk = ?", (sess_sk,)
            )
            self.assertEqual(exp_rows, [{"model_harness_sk": mh2}])

            # 5. warehouse.ingest rejects invalid/bool/negative session_sk and mismatched identity fields
            for bad_sk in (True, False, 1.9, "1", 0, -1, 999999):
                with self.assertRaises(ValueError):
                    wh.ingest({
                        "batch_id": f"b-bad-sk-{bad_sk!r}",
                        "device_id": "dev-a",
                        "started_at_utc_ms": t0 + 200,
                        "finished_at_utc_ms": t0 + 300,
                        "tool_events": [{
                            "session_sk": bad_sk,
                            "device_id": "dev-a",
                            "agent_host": "pi",
                            "tool_call_natural_id": "tc-bad-sk",
                            "occurred_at_utc_ms": t0 + 200,
                            "tool_name": "bash",
                            "source_generation_id": gen_a_pi,
                            "excerpt_sha256": _sha256("tc-bad"),
                        }],
                    })

            with self.assertRaisesRegex(ValueError, "conflicts with"):
                wh.ingest({
                    "batch_id": "b-bad-sk-host",
                    "device_id": "dev-a",
                    "started_at_utc_ms": t0 + 200,
                    "finished_at_utc_ms": t0 + 300,
                    "tool_events": [{
                        "session_sk": sess_sk,
                        "device_id": "dev-a",
                        "agent_host": "codex",
                        "tool_call_natural_id": "tc-mismatch-host",
                        "occurred_at_utc_ms": t0 + 200,
                        "tool_name": "bash",
                        "source_generation_id": gen_a_codex,
                        "excerpt_sha256": _sha256("tc-mismatch"),
                    }],
                })

            with self.assertRaisesRegex(ValueError, "conflicts with"):
                wh.ingest({
                    "batch_id": "b-bad-sk-tier",
                    "device_id": "dev-a",
                    "started_at_utc_ms": t0 + 200,
                    "finished_at_utc_ms": t0 + 300,
                    "skill_exposures": [{
                        "session_sk": sess_sk,
                        "device_id": "dev-a",
                        "agent_host": "pi",
                        "exposure_natural_id": "exp-mismatch-tier",
                        "skill_slug": "sk-fk",
                        "privacy_tier": "work",
                        "scope_id": "work_private",
                        "occurred_at_utc_ms": t0 + 200,
                        "source_generation_id": gen_a_pi,
                        "excerpt_sha256": _sha256("exp-mismatch"),
                    }],
                })

    def test_p0_l2_canonical_bundle_envelope_and_pointer_uri_hardening(self) -> None:
        valid_ptr = {
            "kind": "raw_pointer",
            "refId": "ptr-1",
            "sourceGenerationId": "1",
            "contentSha256": _sha256("ptr-1"),
            "pointerUri": "rsi-source://dev-1/pi_session/log-1.jsonl",
            "byteStart": 0,
            "byteEnd": 64,
        }
        base_row = {
            "evidence_bundle_id": "b-canon",
            "device_id": "dev-1",
            "privacy_tier": "public",
            "scope_id": "global_public",
        }

        # (a) zeroPiiVerified: false (or missing or int 1) -> []
        for bad_zpv in (False, 1, None, "true"):
            payload = {
                "bundleId": "b-canon",
                "deviceId": "dev-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": bad_zpv,
                "evidenceComplete": True,
                "artifacts": {"rawPointers": [valid_ptr]},
            }
            self.assertEqual(
                RSIWarehouse._extract_verified_raw_pointers({**base_row, "bundle_json": json.dumps(payload)}),
                [],
                f"Expected [] for zeroPiiVerified={bad_zpv!r}",
            )

        # (b) Non-canonical top-level rawPointers fallback MUST return []
        top_level_only = {
            "bundleId": "b-canon",
            "deviceId": "dev-1",
            "privacyTier": "public",
            "scopeId": "global_public",
            "zeroPiiVerified": True,
            "evidenceComplete": True,
            "rawPointers": [valid_ptr],
        }
        self.assertEqual(
            RSIWarehouse._extract_verified_raw_pointers({**base_row, "bundle_json": json.dumps(top_level_only)}),
            [],
        )

        # (c) Host-home segments, file://, %, .., and non-canonical chars in URI MUST return []
        bad_uris = [
            "/".join(("rsi-source:/", "dev-1", "pi_session", "Users", "alice", "log.jsonl")),
            "/".join(("rsi-source:/", "dev-1", "pi_session", "home", "bob", "log.jsonl")),
            "/".join(("rsi-source:/", "dev-1", "pi_session", "Volumes", "disk", "log.jsonl")),
            "/".join(("rsi-source:/", "dev-1", "pi_session", "private", "var", "log.jsonl")),
            "file://" + "/".join(("", "Users", "alice", "log.jsonl")),
            "/".join(("C:", "Users", "alice", "log.jsonl")),
            "/".join(("Users", "alice", "log.jsonl")),
            "rsi-source://dev-1/only-two-segments",
            "rsi-source://dev-1/pi_session/%2e%2e/secret",
            "rsi-source://dev-1/pi_session/bad$char.jsonl",
        ]
        for uri in bad_uris:
            bad_ptr = {**valid_ptr, "pointerUri": uri}
            payload = {
                "bundleId": "b-canon",
                "deviceId": "dev-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {"rawPointers": [bad_ptr]},
            }
            self.assertEqual(
                RSIWarehouse._extract_verified_raw_pointers({**base_row, "bundle_json": json.dumps(payload)}),
                [],
                f"Expected [] for bad pointerUri={uri!r}",
            )

        # (d) Malformed artifacts (non-dict OR containing any malformed pointer alongside valid one) fails closed
        for bad_artifacts in ("not-a-dict", ["not-a-dict"], {"rawPointers": "not-a-list"}, {"rawPointers": [valid_ptr, {"bad": True}]}):
            payload = {
                "bundleId": "b-canon",
                "deviceId": "dev-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": bad_artifacts,
            }
            self.assertEqual(
                RSIWarehouse._extract_verified_raw_pointers({**base_row, "bundle_json": json.dumps(payload)}),
                [],
                f"Expected [] for malformed artifacts={bad_artifacts!r}",
            )

        # (e) Canonical dossier.rawPointers with matching identity + zeroPiiVerified=True succeeds
        canon_dossier_payload = {
            "bundleId": "b-canon",
            "deviceId": "dev-1",
            "privacyTier": "public",
            "scopeId": "global_public",
            "zeroPiiVerified": True,
            "evidenceComplete": True,
            "dossier": {
                "zeroPiiVerified": True,
                "privacyTier": "public",
                "scopeId": "global_public",
                "sessionKey": {"deviceId": "dev-1", "agentHost": "pi", "externalSessionId": "s1"},
                "rawPointers": [valid_ptr],
            },
            "artifacts": {"diff": None, "verifyOutput": None, "rawPointers": []},
        }
        extracted = RSIWarehouse._extract_verified_raw_pointers(
            {**base_row, "bundle_json": json.dumps(canon_dossier_payload)}
        )
        self.assertEqual(len(extracted), 1)
        self.assertEqual(extracted[0]["refId"], "ptr-1")

    def test_p1_rotation_to_empty_persists_retirement_across_restart(self) -> None:
        t0 = 1775005200000
        empty_sha = hashlib.sha256(b"").hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rot_restart.sqlite"
            with RSIWarehouse(db_path) as wh:
                wh.ingest({
                    "batch_id": "b-rr-1",
                    "device_id": "dev-rr",
                    "started_at_utc_ms": t0,
                    "finished_at_utc_ms": t0 + 1000,
                    "devices": [{"device_id": "dev-rr", "host_role": "primary"}],
                    "agent_hosts": [{"agent_host": "pi", "display_name": "Pi", "log_format": "jsonl"}],
                    "source_generations": [{
                        "device_id": "dev-rr",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "rr.jsonl",
                        "generation_token": "gen-1",
                        "first_line_sha256": _sha256("rr-gen1"),
                        "pointer_uri": "rsi-source://dev-rr/pi_session/rr.jsonl",
                        "last_known_size_bytes": 128,
                        "first_seen_utc_ms": t0,
                    }],
                    "watermarks": [{
                        "device_id": "dev-rr",
                        "source_kind": "pi_session",
                        "source_natural_key": "rr.jsonl",
                        "generation_token": "gen-1",
                        "watermark_byte_offset": 128,
                        "consumed_prefix_sha256": _sha256("rr-prefix-128"),
                        "collection_status": "ok",
                    }],
                })
                # Rotate to empty/partial file (offset=0, EMPTY_SHA256, collection_status='rotated')
                wh.ingest({
                    "batch_id": "b-rr-2-rot-empty",
                    "device_id": "dev-rr",
                    "started_at_utc_ms": t0 + 2000,
                    "finished_at_utc_ms": t0 + 3000,
                    "source_generations": [{
                        "device_id": "dev-rr",
                        "source_kind": "pi_session",
                        "agent_host": "pi",
                        "source_natural_key": "rr.jsonl",
                        "generation_token": "gen-2",
                        "first_line_sha256": empty_sha,
                        "pointer_uri": "rsi-source://dev-rr/pi_session/rr.jsonl",
                        "last_known_size_bytes": 0,
                        "first_seen_utc_ms": t0 + 2000,
                    }],
                    "watermarks": [{
                        "device_id": "dev-rr",
                        "source_kind": "pi_session",
                        "source_natural_key": "rr.jsonl",
                        "generation_token": "gen-2",
                        "watermark_byte_offset": 0,
                        "collection_status": "rotated",
                    }],
                })

            # Simulate restart by reopening from disk
            with RSIWarehouse.open_readonly(db_path) as wh_reopened:
                _, gens = wh_reopened.store.query_readonly(
                    "SELECT generation_token, retention_status FROM ods_source_generation"
                )
                _, wms = wh_reopened.store.query_readonly(
                    "SELECT collection_status, watermark_byte_offset FROM ods_ingest_watermark"
                )
            self.assertEqual(gens, [{"generation_token": "gen-1", "retention_status": "rotated"}])
            self.assertEqual(wms, [{"collection_status": "rotated", "watermark_byte_offset": 128}])

    def test_p1_generation_exact_agent_host_source_kind_and_explicit_id_fields(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-gh", "primary", now_utc_ms=t0)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl")
            wh.store.upsert_agent_host("codex", "Codex", "jsonl")
            mh = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            wh.store.ensure_ingest_batch("b-gh", "dev-gh", "test", "1.0", t0, status="committed")
            gen_pi = wh.store.register_source_generation(
                "dev-gh", "pi_session", "pi.jsonl", _sha256("pi-line"),
                "rsi-source://dev-gh/pi_session/pi.jsonl", "b-gh",
                agent_host="pi", generation_token="gen-pi", first_seen_utc_ms=t0,
            )

            # 1. Direct SQL trigger blocks agent_host='codex' referencing pi_session generation
            with self.assertRaises(sqlite3.IntegrityError):
                wh.store._conn.execute(
                    """
                    INSERT INTO fact_session (
                        device_id, agent_host, external_session_id, privacy_tier, scope_id,
                        model_harness_sk, started_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, excerpt_sha256, ingest_batch_id, updated_at_utc_ms
                    ) VALUES ('dev-gh', 'codex', 's-wrong-host', 'public', 'global_public',
                              ?, ?, ?, '2026-04-01', ?, ?, 'b-gh', ?)
                    """,
                    (mh, t0, t0, gen_pi, _sha256("s-wh"), t0),
                )

            # 2. Explicit source_generation_id with contradicting optional fields raises ValueError
            for bad_field in (
                {"source_natural_key": "WRONG.jsonl"},
                {"generation_token": "gen-WRONG"},
                {"source_kind": "codex_session"},
                {"agent_host": "codex"},
            ):
                sess_rec = {
                    "device_id": "dev-gh",
                    "agent_host": "pi",
                    "external_session_id": "s-contradict",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "model_harness_sk": mh,
                    "started_at_utc_ms": t0,
                    "source_generation_id": gen_pi,
                    "excerpt_sha256": _sha256("s-c"),
                }
                sess_rec.update(bad_field)
                with self.assertRaises(ValueError):
                    wh.ingest({
                        "batch_id": f"b-gh-bad-{next(iter(bad_field))}",
                        "device_id": "dev-gh",
                        "started_at_utc_ms": t0,
                        "finished_at_utc_ms": t0 + 100,
                        "sessions": [sess_rec],
                    })

    def test_p1_shadow_eval_sk_strict_int_and_unconditional_db_check(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.ingest(build_smoke_fixture_batch())
            for bad_sk in (True, False, 1.9, "1", 0, -1, 999999):
                with self.assertRaises(ValueError):
                    wh.ingest({
                        "batch_id": f"b-bad-sh-sk-{bad_sk!r}",
                        "device_id": "dev-smoke-primary",
                        "started_at_utc_ms": t0 + 1000,
                        "finished_at_utc_ms": t0 + 2000,
                        "shadow_label_events": [{
                            "shadow_eval_sk": bad_sk,
                            "recorded_at_utc_ms": t0 + 1000,
                            "confirmed_true_positive": 1,
                        }],
                    })

    def test_p1_export_evidence_draft_single_wal_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "snap_draft.sqlite"
            with RSIWarehouse(db_path) as wh:
                wh.ingest(build_smoke_fixture_batch())
                open_count = 0
                orig_ro = wh.store.readonly_connection

                from contextlib import contextmanager

                @contextmanager
                def _counting_ro():
                    nonlocal open_count
                    open_count += 1
                    with orig_ro() as conn:
                        yield conn

                wh.store.readonly_connection = _counting_ro  # type: ignore[method-assign]
                draft = wh.export_evidence_draft(
                    session_ref=SessionKey("dev-smoke-primary", "pi", "smoke-sess-001"),
                    user_intent="Verify single WAL snapshot",
                )
                self.assertEqual(open_count, 1, "export_evidence_draft must hold ONE readonly WAL snapshot")
                self.assertFalse(draft.zero_pii_verified)
                self.assertFalse(draft.scorable)

    def test_p1_pass5_sticky_incremental_session_quarantine(self) -> None:
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-q", "primary", now_utc_ms=t0)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            wh.store.ensure_ingest_batch("b-q1", "dev-q", "test", "1.0", t0, status="committed", finished_at_utc_ms=t0)
            gen_pi = wh.store.register_source_generation(
                "dev-q", "pi_session", "q.jsonl", _sha256("q-l1"),
                "rsi-source://dev-q/pi_session/q.jsonl", "b-q1",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sv_sk = wh.store.upsert_skill_version_scd2(
                "quarantine-skill", "public", "global_public", _sha256("sv-q"),
                t0 - 1000,
            )
            wh.store.upsert_rule(
                "rule-q-pub", "quarantine-skill", "checklist", "public", "global_public",
                introduced_at_utc_ms=t0 - 1000, updated_at_utc_ms=t0 - 1000,
            )

            # Poll 1: session + resolved public exposure + DWS
            sess_sk = wh.store.upsert_session(
                "dev-q", "pi", "sess-q-1", "public", "global_public", mh_sk,
                t0, gen_pi, _sha256("q-poll1"), "b-q1", turn_count=2,
            )
            wh.store.upsert_skill_exposure(
                sess_sk, "dev-q", "pi", "exp-q-1", "quarantine-skill",
                "public", "global_public", mh_sk, "skill_md",
                t0 + 100, gen_pi, _sha256("q-exp1"), "b-q1",
                skill_version_sk=sv_sk, version_resolution_status="resolved",
                rule_id="rule-q-pub",
            )
            wh.store.refresh_dws_skill_daily(event_dates=["2026-04-01"], refreshed_at_utc_ms=t0 + 200)

            _, pub_dws_before = wh.store.query_readonly(
                "SELECT * FROM dws_skill_daily WHERE privacy_tier = 'public'"
            )
            self.assertEqual(len(pub_dws_before), 1)
            q_before = wh.run_query("v_ads_skill_version_comparison", filters={"privacy_tier": "public"})
            self.assertEqual(q_before["row_count"], 1)
            self.assertEqual(q_before["rows"][0]["total_exposures"], 1)

            # Poll 2: incremental work content detected -> atomically downgrade to ('work', 'work_quarantine')
            sess_sk2 = wh.store.upsert_session(
                "dev-q", "pi", "sess-q-1", "work", "work_quarantine", mh_sk,
                t0, gen_pi, _sha256("q-poll2"), "b-q1", turn_count=5,
                updated_at_utc_ms=t0 + 500,
            )
            self.assertEqual(sess_sk2, sess_sk)

            # Session and descendant exposures MUST persist as work_quarantine and disappear from public views
            _, s_rows = wh.store.query_readonly(
                "SELECT privacy_tier, scope_id, turn_count FROM fact_session WHERE session_sk = ?",
                (sess_sk,),
            )
            self.assertEqual(s_rows, [{"privacy_tier": "work", "scope_id": "work_quarantine", "turn_count": 5}])

            _, e_rows = wh.store.query_readonly(
                "SELECT privacy_tier, scope_id, skill_version_sk, version_resolution_status, rule_id "
                "FROM fact_skill_exposure WHERE session_sk = ?",
                (sess_sk,),
            )
            self.assertEqual(
                e_rows,
                [{
                    "privacy_tier": "work",
                    "scope_id": "work_quarantine",
                    "skill_version_sk": None,
                    "version_resolution_status": "unknown_historical",
                    "rule_id": None,
                }],
            )

            _, pub_dws_after = wh.store.query_readonly(
                "SELECT * FROM dws_skill_daily WHERE privacy_tier = 'public'"
            )
            self.assertEqual(pub_dws_after, [])
            q_after = wh.run_query("v_ads_skill_version_comparison", filters={"privacy_tier": "public"})
            self.assertEqual(q_after["rows"][0]["total_exposures"], 0)
            _, fk_err = wh.store.query_readonly("PRAGMA foreign_key_check")
            self.assertEqual(fk_err, [])

            # Poll 3 (sticky quarantine): escalating work_quarantine back to public MUST fail closed
            with self.assertRaisesRegex(ValueError, "Classification conflict"):
                wh.store.upsert_session(
                    "dev-q", "pi", "sess-q-1", "public", "global_public", mh_sk,
                    t0, gen_pi, _sha256("q-poll3"), "b-q1", turn_count=6,
                )
            _, s_after_esc = wh.store.query_readonly(
                "SELECT privacy_tier, scope_id, turn_count FROM fact_session WHERE session_sk = ?",
                (sess_sk,),
            )
            self.assertEqual(s_after_esc[0]["privacy_tier"], "work")
            self.assertEqual(s_after_esc[0]["scope_id"], "work_quarantine")
            self.assertEqual(s_after_esc[0]["turn_count"], 5)

    def test_p1_pass5_l2_forbids_top_level_raw_pointers_malformed_artifacts_and_missing_device(self) -> None:
        valid_ptr = {
            "kind": "raw_pointer",
            "refId": "ptr-p5",
            "sourceGenerationId": "1",
            "contentSha256": _sha256("ptr-p5"),
            "pointerUri": "rsi-source://dev-p5/pi_session/log.jsonl",
            "byteStart": 0,
            "byteEnd": 32,
        }
        base_row = {
            "evidence_bundle_id": "b-p5",
            "device_id": "dev-p5",
            "privacy_tier": "public",
            "scope_id": "global_public",
        }
        canon_payload = {
            "bundleId": "b-p5",
            "deviceId": "dev-p5",
            "privacyTier": "public",
            "scopeId": "global_public",
            "zeroPiiVerified": True,
            "evidenceComplete": True,
            "dossier": {
                "zeroPiiVerified": True,
                "privacyTier": "public",
                "scopeId": "global_public",
                "deviceId": "dev-p5",
                "rawPointers": [valid_ptr],
            },
            "artifacts": {"diff": "ok", "verifyOutput": None, "rawPointers": [valid_ptr]},
        }
        # Baseline canonical payload succeeds
        self.assertEqual(
            len(RSIWarehouse._extract_verified_raw_pointers({**base_row, "bundle_json": json.dumps(canon_payload)})),
            1,
        )

        # (a) Top-level rawPointers MUST be rejected EVEN when valid nested dossier/artifacts pointers exist
        with_top_level = {**canon_payload, "rawPointers": [valid_ptr]}
        self.assertEqual(
            RSIWarehouse._extract_verified_raw_pointers({**base_row, "bundle_json": json.dumps(with_top_level)}),
            [],
        )

        # (b) Any malformed artifact field (list/dict/int/bool) MUST fail closed
        for field_name, bad_val in (
            ("diff", ["bad"]),
            ("verifyOutput", 123),
            ("summary", {"nested": "bad"}),
            ("stderr", True),
            ("stdout", [1, 2]),
            ("transcript", 42),
        ):
            bad_art = {**canon_payload, "artifacts": {**canon_payload["artifacts"], field_name: bad_val}}
            self.assertEqual(
                RSIWarehouse._extract_verified_raw_pointers({**base_row, "bundle_json": json.dumps(bad_art)}),
                [],
                f"Expected [] for malformed artifacts.{field_name}={bad_val!r}",
            )

        # (c) Missing / None / blank expected_device MUST ALWAYS fail closed
        for bad_dev in (None, "", "   "):
            row_no_dev = {
                "evidence_bundle_id": "b-p5",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "bundle_json": json.dumps(canon_payload),
            }
            if bad_dev is not None:
                row_no_dev["device_id"] = bad_dev
            self.assertEqual(
                RSIWarehouse._extract_verified_raw_pointers(row_no_dev),
                [],
                f"Expected [] when device_id={bad_dev!r}",
            )

        # (d) Authoritative device_id enforcement on v_ads_active_evolution_queue, v_ads_jev_grey_zone_queue,
        #     and v_ads_unobserved_rule_refs_30d L2 lineage paths
        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_device("dev-p5", "primary", now_utc_ms=t0)
            wh.store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = wh.store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            wh.store.ensure_ingest_batch("b-l2", "dev-p5", "test", "1.0", t0, status="committed", finished_at_utc_ms=t0)
            gen_if = wh.store.register_source_generation(
                "dev-p5", "info_flow_event", "if.jsonl", _sha256("if-p5"),
                "rsi-source://dev-p5/info_flow_event/if.jsonl", "b-l2", first_seen_utc_ms=t0,
            )
            wh.store.upsert_rule(
                "rule-p5", "sk-p5", "checklist", "public", "global_public",
                introduced_at_utc_ms=t0 - 1000, updated_at_utc_ms=t0 - 1000,
            )
            wh.store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id
                ) VALUES (?, 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-l2')
                """,
                ("b-p5", _sha256("b-p5"), json.dumps(canon_payload), t0),
            )
            spoofed_payload = {**canon_payload, "bundleId": "b-spoof", "deviceId": "dev-spoof"}
            spoofed_payload["dossier"] = {**canon_payload["dossier"], "deviceId": "dev-spoof"}
            wh.store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id
                ) VALUES (?, 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-l2')
                """,
                ("b-spoof", _sha256("b-spoof"), json.dumps(spoofed_payload), t0),
            )

            # Active evolution queue projects authoritative device_id from dwd_evidence_bundle -> ods_ingest_batch:
            # matching device_id filter returns verified pointers, while NULL-bundle or spoofed-device rows fail closed!
            wh.store._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id,
                    target_kind, action_scope, requires_owner, evaluation_state, deployment_state,
                    min_verification_samples, observed_samples, auto_merge_blocked_by_trial,
                    evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms
                ) VALUES (
                    'out-p5', 'cand-p5', 'fast_sql', 'sk-p5', 'public', 'global_public',
                    'public_skill', 'in_skill_autonomous', 0, 'observed', 'unchanged',
                    5, 0, 1, 'b-p5', '2026-04-01', ?, 'b-l2', ?
                )
                """,
                (t0, t0),
            )
            q_evo_match = wh.run_query(
                "v_ads_active_evolution_queue", level="L2", filters={"device_id": "dev-p5"}
            )
            self.assertEqual(q_evo_match["row_count"], 1)
            self.assertEqual(len(q_evo_match["raw_pointers"]), 1)
            self.assertEqual(q_evo_match["l2_status"], "verified_evidence_available")

            # Outcome without an evidence bundle (device_id IS NULL) MUST fail closed
            wh.store._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id,
                    target_kind, action_scope, requires_owner, evaluation_state, deployment_state,
                    min_verification_samples, observed_samples, auto_merge_blocked_by_trial,
                    evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms
                ) VALUES (
                    'out-p5-null', 'cand-p5-null', 'fast_sql', 'sk-p5-null', 'public', 'global_public',
                    'public_skill', 'in_skill_autonomous', 0, 'observed', 'unchanged',
                    5, 0, 1, NULL, '2026-04-01', ?, 'b-l2', ?
                )
                """,
                (t0, t0),
            )
            q_evo_null = wh.run_query(
                "v_ads_active_evolution_queue", level="L2", filters={"skill_slug": "sk-p5-null"}
            )
            self.assertEqual(q_evo_null["row_count"], 1)
            self.assertIsNone(q_evo_null["rows"][0]["device_id"])
            self.assertEqual(q_evo_null["raw_pointers"], [])
            self.assertEqual(q_evo_null["l2_status"], "unavailable_unverified_evidence")

            # Jev grey-zone queue binds authoritative j.device_id: spoofed bundle_json.deviceId fails closed!
            wh.store._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    device_id, judge_model_harness_sk, judge_tier, verdict, label, score,
                    passed, evidence_complete, evidence_bundle_id,
                    jev_request_id, jev_fingerprint_sha256, jev_confidence, jev_margin, jev_band,
                    owner_review_status, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES (
                    'taste-p5', 'j-p5-spoof', 'sk-p5', 'public', 'global_public',
                    'dev-p5', ?, 'L15_jev', 'scored', 'grey', 0.5,
                    0, 1, 'b-spoof',
                    'req-spoof', ?, 0.5, 0.02, 'grey_zone',
                    'unreviewed', ?, ?, '2026-04-01', 'b-l2'
                )
                """,
                (mh_sk, _sha256("fp-spoof"), t0, t0),
            )
            q_gz_spoof = wh.run_query("v_ads_jev_grey_zone_queue", level="L2")
            self.assertEqual(q_gz_spoof["row_count"], 1)
            self.assertEqual(q_gz_spoof["raw_pointers"], [])
            self.assertEqual(q_gz_spoof["l2_status"], "unavailable_unverified_evidence")

            # Unobserved rule refs 30d binds authoritative f.device_id: spoofed bundle fails closed, matching device succeeds
            wh.store.upsert_info_flow_event(
                "dev-p5", "teams", "if-p5-spoof", "missed_reply", "p1",
                "public", "global_public", t0, "b-l2",
                rule_id="rule-p5", evidence_bundle_id="b-spoof",
                source_generation_id=gen_if, excerpt_sha256=_sha256("if-p5-spoof"),
            )
            rule_row = {
                "rule_id": "rule-p5",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "window_start_cst": "2026-03-03",
                "window_end_cst": "2026-04-01",
            }
            with wh.store.readonly_connection() as ro_conn:
                ptrs_spoof = wh._load_verified_l2_lineage(
                    "v_ads_unobserved_rule_refs_30d", [rule_row], conn=ro_conn
                )
            self.assertEqual(ptrs_spoof, [])

            wh.store.upsert_info_flow_event(
                "dev-p5", "teams", "if-p5-ok", "missed_reply", "p1",
                "public", "global_public", t0, "b-l2",
                rule_id="rule-p5", evidence_bundle_id="b-p5",
                source_generation_id=gen_if, excerpt_sha256=_sha256("if-p5-ok"),
            )
            with wh.store.readonly_connection() as ro_conn:
                ptrs_ok = wh._load_verified_l2_lineage(
                    "v_ads_unobserved_rule_refs_30d", [rule_row], conn=ro_conn
                )
            self.assertEqual(len(ptrs_ok), 1)
            self.assertEqual(ptrs_ok[0]["bundleId"], "b-p5")

    def test_p1_pass5_sql_triggers_exact_host_source_kind_and_jev_observation_generation(self) -> None:
        t0 = 1775005200000
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-a", "primary", now_utc_ms=t0)
            store.upsert_device("dev-b", "auxiliary", now_utc_ms=t0)
            store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            store.ensure_ingest_batch("b-tr", "dev-a", "test", "1.0", t0, status="running")
            store.ensure_ingest_batch("b-tr-b", "dev-b", "test", "1.0", t0, status="running")

            gen_manual = store.register_source_generation(
                "dev-a", "manual_entry", "manual.jsonl", _sha256("m1"),
                "rsi-source://dev-a/manual_entry/manual.jsonl", "b-tr",
                agent_host=None, first_seen_utc_ms=t0,
            )
            gen_pi = store.register_source_generation(
                "dev-a", "pi_session", "pi.jsonl", _sha256("p1"),
                "rsi-source://dev-a/pi_session/pi.jsonl", "b-tr",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_fj_b = store.register_source_generation(
                "dev-b", "falcon_jev", "fj.sqlite", _sha256("fj-b"),
                "rsi-source://dev-b/falcon_jev/fj.sqlite", "b-tr-b",
                agent_host=None, first_seen_utc_ms=t0,
            )
            gen_fj_a = store.register_source_generation(
                "dev-a", "falcon_jev", "fj.sqlite", _sha256("fj-a"),
                "rsi-source://dev-a/falcon_jev/fj.sqlite", "b-tr",
                agent_host=None, first_seen_utc_ms=t0,
            )

            # Attaching a 'pi' session to an agentless 'manual_entry' generation MUST be rejected by SQL trigger
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_session(
                    "dev-a", "pi", "s-bad-manual", "public", "global_public", mh_sk,
                    t0, gen_manual, _sha256("s-bad"), "b-tr",
                )

            sess_sk = store.upsert_session(
                "dev-a", "pi", "s-ok-pi", "public", "global_public", mh_sk,
                t0, gen_pi, _sha256("s-ok"), "b-tr",
            )
            # Attaching a 'pi' tool_event or skill_exposure to 'manual_entry' MUST also be rejected by SQL trigger
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_tool_event(
                    sess_sk, "dev-a", "pi", "t-bad-manual", t0, "read",
                    gen_manual, _sha256("t-bad"), "b-tr",
                )
            with self.assertRaises(sqlite3.IntegrityError):
                store.upsert_skill_exposure(
                    sess_sk, "dev-a", "pi", "e-bad-manual", "sk-1",
                    "public", "global_public", mh_sk, "skill_md",
                    t0, gen_manual, _sha256("e-bad"), "b-tr",
                    version_resolution_status="unknown_historical",
                )

            # fact_jev_observation MUST require falcon_jev generation on the SAME device_id
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    """
                    INSERT INTO fact_jev_observation (
                        device_id, jev_request_id, question_id, source_name, skill_slug,
                        privacy_tier, scope_id, jev_fingerprint_sha256, question_type,
                        jev_band, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, ingest_batch_id
                    ) VALUES (
                        'dev-a', 'req-1', 'q-1', 'src', 'sk',
                        'public', 'global_public', ?, 'choice',
                        'grey_zone', ?, ?, '2026-04-01', ?, 'b-tr'
                    )
                    """,
                    (_sha256("fp1"), t0, t0, gen_pi),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    """
                    INSERT INTO fact_jev_observation (
                        device_id, jev_request_id, question_id, source_name, skill_slug,
                        privacy_tier, scope_id, jev_fingerprint_sha256, question_type,
                        jev_band, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, ingest_batch_id
                    ) VALUES (
                        'dev-a', 'req-2', 'q-1', 'src', 'sk',
                        'public', 'global_public', ?, 'choice',
                        'grey_zone', ?, ?, '2026-04-01', ?, 'b-tr'
                    )
                    """,
                    (_sha256("fp2"), t0, t0, gen_fj_b),
                )
            # Valid falcon_jev generation on same device succeeds, and UPDATE to wrong generation fails
            store._conn.execute(
                """
                INSERT INTO fact_jev_observation (
                    device_id, jev_request_id, question_id, source_name, skill_slug,
                    privacy_tier, scope_id, jev_fingerprint_sha256, question_type,
                    jev_band, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    source_generation_id, ingest_batch_id
                ) VALUES (
                    'dev-a', 'req-ok', 'q-1', 'src', 'sk',
                    'public', 'global_public', ?, 'choice',
                    'grey_zone', ?, ?, '2026-04-01', ?, 'b-tr'
                )
                """,
                (_sha256("fp-ok"), t0, t0, gen_fj_a),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    "UPDATE fact_jev_observation SET source_generation_id = ? WHERE jev_request_id = 'req-ok'",
                    (gen_fj_b,),
                )

    def test_p1_pass5_direct_append_shadow_label_event_strict_int_and_existence(self) -> None:
        class _IntSub(int):
            pass

        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.ingest(build_smoke_fixture_batch())
            for bad_sk in (True, False, _IntSub(1), 1.0, "1", 0, -1, 999999):
                with self.assertRaises(ValueError, msg=f"Expected ValueError for shadow_eval_sk={bad_sk!r}"):
                    wh.store.append_shadow_label_event(
                        bad_sk,  # type: ignore[arg-type]
                        t0 + 1000,
                        "batch-smoke-001",
                        confirmed_true_positive=1,
                    )

    def test_p1_pass6_quarantine_clears_inherited_rule_id_before_registration(self) -> None:
        from rsi_warehouse.collectors.base import (
            CollectorOutput,
            IngestWatermarkRecord,
            SessionRecord,
            SkillExposureRecord,
            SourceGenerationRecord,
        )

        t0 = 1775005200000
        with RSIWarehouse(":memory:") as wh:
            wh.store.upsert_skill_version_scd2(
                "sk-pub", "public", "global_public", _sha256("sk-pub-v1"), t0 - 1000, now_utc_ms=t0 - 1000
            )
            # Poll 1: ingest two public sessions + public exposures both bound to 'rule-pub-1'
            gen = SourceGenerationRecord(
                device_id="dev-q6",
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key="sessions/q6.jsonl",
                first_line_sha256=_sha256("q6-line1"),
                file_inode_token="ino-q6",
                generation_token="gen-1",
                pointer_uri="rsi-source://dev-q6/pi_session/sessions/q6.jsonl",
                last_known_size_bytes=512,
                first_seen_utc_ms=t0,
                retention_status="available",
            )
            wm1 = IngestWatermarkRecord(
                device_id="dev-q6",
                source_kind="pi_session",
                source_natural_key="sessions/q6.jsonl",
                current_generation_id=None,
                watermark_byte_offset=256,
                consumed_prefix_sha256=_sha256("q6-p1"),
                file_mtime_epoch_ms=t0,
                collection_status="ok",
                updated_at_utc_ms=t0,
            )
            out1 = CollectorOutput(
                source_kind="pi_session",
                agent_host="pi",
                generation=gen,
                watermark=wm1,
                sessions=[
                    SessionRecord(
                        device_id="dev-q6",
                        agent_host="pi",
                        external_session_id="sess-q6-a",
                        repo_id=None,
                        privacy_tier="public",
                        scope_id="global_public",
                        harness_type="pi",
                        model_id="m1",
                        provider_family="example",
                        reasoning_level="default",
                        started_at_utc_ms=t0,
                        ended_at_utc_ms=t0 + 1000,
                        ingested_at_utc_ms=t0 + 1000,
                        event_date_cst="2026-04-01",
                        is_bare_chat=0,
                        topic_cluster=None,
                        turn_count=1,
                        total_input_tokens=10,
                        total_output_tokens=10,
                        byte_offset_start=0,
                        byte_offset_end=128,
                        excerpt_sha256=_sha256("sess-q6-a"),
                    ),
                    SessionRecord(
                        device_id="dev-q6",
                        agent_host="pi",
                        external_session_id="sess-q6-b",
                        repo_id=None,
                        privacy_tier="public",
                        scope_id="global_public",
                        harness_type="pi",
                        model_id="m1",
                        provider_family="example",
                        reasoning_level="default",
                        started_at_utc_ms=t0,
                        ended_at_utc_ms=t0 + 1000,
                        ingested_at_utc_ms=t0 + 1000,
                        event_date_cst="2026-04-01",
                        is_bare_chat=0,
                        topic_cluster=None,
                        turn_count=1,
                        total_input_tokens=10,
                        total_output_tokens=10,
                        byte_offset_start=128,
                        byte_offset_end=256,
                        excerpt_sha256=_sha256("sess-q6-b"),
                    ),
                ],
                skill_exposures=[
                    SkillExposureRecord(
                        device_id="dev-q6",
                        agent_host="pi",
                        external_session_id="sess-q6-a",
                        exposure_natural_id="exp-q6-a",
                        skill_slug="sk-pub",
                        privacy_tier="public",
                        scope_id="global_public",
                        version_resolution_status="unknown_historical",
                        rule_id="rule-pub-1",
                        exposure_kind="skill_md",
                        artifact_rel_path=None,
                        occurred_at_utc_ms=t0 + 100,
                        ingested_at_utc_ms=t0 + 1000,
                        event_date_cst="2026-04-01",
                        post_exposure_errors=0,
                        edit_churn_lines=0,
                        exposure_tokens=20,
                        byte_offset_start=0,
                        byte_offset_end=128,
                        excerpt_sha256=_sha256("exp-q6-a"),
                    ),
                    SkillExposureRecord(
                        device_id="dev-q6",
                        agent_host="pi",
                        external_session_id="sess-q6-b",
                        exposure_natural_id="exp-q6-b",
                        skill_slug="sk-pub",
                        privacy_tier="public",
                        scope_id="global_public",
                        version_resolution_status="unknown_historical",
                        rule_id="rule-pub-1",
                        exposure_kind="skill_md",
                        artifact_rel_path=None,
                        occurred_at_utc_ms=t0 + 200,
                        ingested_at_utc_ms=t0 + 1000,
                        event_date_cst="2026-04-01",
                        post_exposure_errors=0,
                        edit_churn_lines=0,
                        exposure_tokens=20,
                        byte_offset_start=128,
                        byte_offset_end=256,
                        excerpt_sha256=_sha256("exp-q6-b"),
                    ),
                ],
            )
            wh.ingest(out1)
            pub_dws_before = wh.store._conn.execute(
                "SELECT COALESCE(SUM(exposure_count), 0) AS cnt FROM dws_skill_daily WHERE privacy_tier = 'public'"
            ).fetchone()
            self.assertEqual(pub_dws_before["cnt"], 2)

            # Poll 2: quarantine sess-q6-a + exp-q6-a (incoming exposure still carries rule_id='rule-pub-1')
            wm2 = IngestWatermarkRecord(
                device_id="dev-q6",
                source_kind="pi_session",
                source_natural_key="sessions/q6.jsonl",
                current_generation_id=None,
                watermark_byte_offset=512,
                consumed_prefix_sha256=_sha256("q6-p2"),
                file_mtime_epoch_ms=t0 + 2000,
                collection_status="ok",
                updated_at_utc_ms=t0 + 2000,
            )
            out2 = CollectorOutput(
                source_kind="pi_session",
                agent_host="pi",
                generation=gen,
                watermark=wm2,
                sessions=[
                    SessionRecord(
                        device_id="dev-q6",
                        agent_host="pi",
                        external_session_id="sess-q6-a",
                        repo_id=None,
                        privacy_tier="work",
                        scope_id="work_quarantine",
                        harness_type="pi",
                        model_id="m1",
                        provider_family="example",
                        reasoning_level="default",
                        started_at_utc_ms=t0,
                        ended_at_utc_ms=t0 + 2000,
                        ingested_at_utc_ms=t0 + 2000,
                        event_date_cst="2026-04-01",
                        is_bare_chat=0,
                        topic_cluster=None,
                        turn_count=2,
                        total_input_tokens=20,
                        total_output_tokens=20,
                        byte_offset_start=256,
                        byte_offset_end=512,
                        excerpt_sha256=_sha256("sess-q6-a-q"),
                    ),
                ],
                skill_exposures=[
                    SkillExposureRecord(
                        device_id="dev-q6",
                        agent_host="pi",
                        external_session_id="sess-q6-a",
                        exposure_natural_id="exp-q6-a",
                        skill_slug="sk-pub",
                        privacy_tier="work",
                        scope_id="work_quarantine",
                        version_resolution_status="unknown_historical",
                        rule_id="rule-pub-1",
                        exposure_kind="skill_md",
                        artifact_rel_path=None,
                        occurred_at_utc_ms=t0 + 100,
                        ingested_at_utc_ms=t0 + 2000,
                        event_date_cst="2026-04-01",
                        post_exposure_errors=0,
                        edit_churn_lines=0,
                        exposure_tokens=20,
                        byte_offset_start=256,
                        byte_offset_end=512,
                        excerpt_sha256=_sha256("exp-q6-a-q"),
                    ),
                ],
            )
            wh.ingest(out2)

            # Assert ZERO FK errors, rule-pub-1 stayed public, sess-q6-a/exp-q6-a quarantined & vanished from public DWS
            self.assertEqual(wh.store._conn.execute("PRAGMA foreign_key_check;").fetchall(), [])
            rule_row = wh.store._conn.execute(
                "SELECT privacy_tier, scope_id FROM dim_rule WHERE rule_id = 'rule-pub-1'"
            ).fetchone()
            self.assertEqual((rule_row["privacy_tier"], rule_row["scope_id"]), ("public", "global_public"))
            exp_a = wh.store._conn.execute(
                "SELECT privacy_tier, scope_id, rule_id FROM fact_skill_exposure WHERE exposure_natural_id = 'exp-q6-a'"
            ).fetchone()
            self.assertEqual((exp_a["privacy_tier"], exp_a["scope_id"], exp_a["rule_id"]), ("work", "work_quarantine", None))
            pub_dws = wh.store._conn.execute(
                "SELECT COALESCE(SUM(exposure_count), 0) AS cnt FROM dws_skill_daily WHERE privacy_tier = 'public'"
            ).fetchone()
            self.assertEqual(pub_dws["cnt"], 1)  # Only sess-q6-b remains public!

    def test_p1_pass6_unconditional_session_scope_guard_and_atomic_derived_detachment(self) -> None:
        t0 = 1775005200000
        with WarehouseStore(":memory:") as store:
            store.upsert_device("dev-g6", "primary", now_utc_ms=t0)
            store.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = store.upsert_model_harness("pi", "m1", "example", now_utc_ms=t0)
            store.ensure_ingest_batch("b-g6", "dev-g6", "test", "1.0", t0, status="committed", finished_at_utc_ms=t0)
            gen_id = store.register_source_generation(
                "dev-g6", "pi_session", "g6.jsonl", _sha256("g6"),
                "rsi-source://dev-g6/pi_session/g6.jsonl", "b-g6",
                agent_host="pi", first_seen_utc_ms=t0,
            )

            # (a) Direct SQL escalation on a childless 'work' or 'work_quarantine' session MUST fail at SQLite layer
            w_sess = store.upsert_session(
                "dev-g6", "pi", "sess-work-childless", "work", "work_primary", mh_sk,
                t0, gen_id, _sha256("s-wc"), "b-g6",
            )
            wq_sess = store.upsert_session(
                "dev-g6", "pi", "sess-wq-childless", "work", "work_quarantine", mh_sk,
                t0, gen_id, _sha256("s-wqc"), "b-g6",
            )
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    "UPDATE fact_session SET privacy_tier = 'public', scope_id = 'global_public' WHERE session_sk = ?",
                    (w_sess,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                store._conn.execute(
                    "UPDATE fact_session SET scope_id = 'work_primary' WHERE session_sk = ?",
                    (wq_sess,),
                )

            # (b) Public session with scorer_judgement + shadow_evaluation + verification-linked exposure
            #     MUST quarantine atomically without FK or trigger errors, removing it from public views!
            pub_sess = store.upsert_session(
                "dev-g6", "pi", "sess-pub-linked", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("s-pub"), "b-g6",
            )
            pub_exp = store.upsert_skill_exposure(
                pub_sess, "dev-g6", "pi", "exp-pub-linked", "sk-g6",
                "public", "global_public", mh_sk, "skill_md", t0 + 100,
                gen_id, _sha256("e-pub"), "b-g6", version_resolution_status="unknown_historical",
            )
            store.refresh_dws_skill_daily(event_dates=["2026-04-01"], refreshed_at_utc_ms=t0 + 200)

            # Attach scorer judgement, shadow evaluation, and outcome verification exposure
            store._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, assembled_at_utc_ms, ingest_batch_id, source_session_sk
                ) VALUES ('b-g6-ev', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, 'b-g6', ?)
                """,
                (_sha256("b-g6-ev"), t0, pub_sess),
            )
            store._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (
                    'sc-g6', 'j-g6-1', 'sk-g6', 'public', 'global_public',
                    ?, 'dev-g6', ?, 'scored', 'pass', 0.9, 1,
                    1, 'b-g6-ev', ?, ?, '2026-04-01', 'b-g6'
                )
                """,
                (pub_sess, mh_sk, t0 + 150, t0 + 150),
            )
            store.upsert_rule(
                "rule-g6", "sk-g6", "checklist", "public", "global_public",
                introduced_at_utc_ms=t0 - 1000, updated_at_utc_ms=t0 - 1000,
            )
            store.record_shadow_trial(
                "trial-g6", "rule-g6", _sha256("rv-g6"), "public", "global_public",
                t0 - 500, "b-g6",
            )
            store.record_shadow_evaluation(
                "sh-g6-1", "rule-g6", _sha256("rv-g6"), "trial-g6",
                "public", "global_public", pub_sess, 1, t0 + 160, "b-g6",
            )
            store._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id,
                    target_kind, action_scope, requires_owner, evaluation_state, deployment_state,
                    min_verification_samples, observed_samples, auto_merge_blocked_by_trial,
                    evidence_bundle_id, event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms
                ) VALUES (
                    'out-g6', 'cand-g6', 'fast_sql', 'sk-g6', 'public', 'global_public',
                    'public_skill', 'in_skill_autonomous', 0, 'awaiting_exposure', 'deployed',
                    5, 0, 1, 'b-g6-ev', '2026-04-01', ?, 'b-g6', ?
                )
                """,
                (t0, t0),
            )
            store._conn.execute(
                """
                INSERT INTO fact_outcome_verification_exposure (
                    outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id,
                    occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
                ) VALUES ('out-g6', 'verif-g6-1', ?, 'public', 'global_public', ?, ?, 'b-g6')
                """,
                (pub_exp, t0 + 170, t0 + 170),
            )
            self.assertEqual(
                store._conn.execute(
                    "SELECT observed_samples FROM fact_evolution_outcome WHERE outcome_id = 'out-g6'"
                ).fetchone()["observed_samples"],
                1,
            )

            # Quarantine pub_sess atomically!
            store.upsert_session(
                "dev-g6", "pi", "sess-pub-linked", "work", "work_quarantine", mh_sk,
                t0, gen_id, _sha256("s-pub-q"), "b-g6", updated_at_utc_ms=t0 + 500,
            )
            self.assertEqual(store._conn.execute("PRAGMA foreign_key_check;").fetchall(), [])
            self.assertIsNone(
                store._conn.execute(
                    "SELECT session_sk FROM fact_scorer_judgement WHERE judgement_natural_id = 'j-g6-1'"
                ).fetchone()["session_sk"]
            )
            self.assertIsNone(
                store._conn.execute(
                    "SELECT session_sk FROM fact_shadow_evaluation WHERE shadow_eval_natural_id = 'sh-g6-1'"
                ).fetchone()["session_sk"]
            )
            self.assertEqual(
                store._conn.execute(
                    "SELECT observed_samples FROM fact_evolution_outcome WHERE outcome_id = 'out-g6'"
                ).fetchone()["observed_samples"],
                0,
            )
            pub_dws = store._conn.execute(
                "SELECT COALESCE(SUM(exposure_count), 0) AS cnt FROM dws_skill_daily WHERE privacy_tier = 'public'"
            ).fetchone()
            self.assertEqual(pub_dws["cnt"], 0)

    def test_p1_pass6_l2_pointer_uri_device_must_match_expected_device(self) -> None:
        cross_device_ptr = {
            "kind": "session_excerpt",
            "refId": "sess-cross",
            "sourceGenerationId": "gen-1",
            "contentSha256": _sha256("cross-dev"),
            "pointerUri": "rsi-source://dev-b/pi_session/log.jsonl",
            "byteStart": 0,
            "byteEnd": 32,
        }
        payload = {
            "bundleId": "b-dev-a",
            "deviceId": "dev-a",
            "privacyTier": "public",
            "scopeId": "global_public",
            "zeroPiiVerified": True,
            "evidenceComplete": True,
            "dossier": {
                "zeroPiiVerified": True,
                "privacyTier": "public",
                "scopeId": "global_public",
                "deviceId": "dev-a",
                "rawPointers": [cross_device_ptr],
            },
        }
        row = {
            "evidence_bundle_id": "b-dev-a",
            "device_id": "dev-a",
            "privacy_tier": "public",
            "scope_id": "global_public",
            "bundle_json": json.dumps(payload),
        }
        # rsi-source://dev-b/... inside a dev-a bundle MUST fail closed!
        self.assertEqual(RSIWarehouse._extract_verified_raw_pointers(row, expected_device="dev-a"), [])
        # Matching rsi-source://dev-a/... succeeds
        same_device_ptr = {**cross_device_ptr, "pointerUri": "rsi-source://dev-a/pi_session/log.jsonl"}
        payload_ok = {**payload, "dossier": {**payload["dossier"], "rawPointers": [same_device_ptr]}}
        row_ok = {**row, "bundle_json": json.dumps(payload_ok)}
        self.assertEqual(len(RSIWarehouse._extract_verified_raw_pointers(row_ok, expected_device="dev-a")), 1)

    def test_p1_pass6_missing_retired_source_updates_watermark_without_reviving_generation(self) -> None:
        from rsi_warehouse.collectors import PiCollectorAdapter
        from rsi_warehouse.collectors.base import IngestWatermarkRecord, SourceGenerationRecord

        t0 = 1775005200000
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "pi_missing_after_retire.jsonl"
            log_path.write_text(
                json.dumps(
                    {
                        "session_id": "s-m1",
                        "timestamp": t0,
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "model": "m1",
                        "provider": "example",
                        "turn": 1,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            collector = PiCollectorAdapter()
            with RSIWarehouse(":memory:") as wh:
                # Poll 1: populate & ingest
                out1 = collector.collect(log_path, device_id="dev-m6", now_utc_ms=t0)
                wh.ingest(out1)

                # Poll 2: rotate to empty -> retires gen-1 to 'rotated'
                log_path.write_text("", encoding="utf-8")
                wm_row1 = wh.store._conn.execute(
                    "SELECT * FROM ods_ingest_watermark WHERE source_natural_key = ?",
                    (out1.generation.source_natural_key,),
                ).fetchone()
                gen_row1 = wh.store._conn.execute(
                    "SELECT * FROM ods_source_generation WHERE generation_id = ?",
                    (wm_row1["current_generation_id"],),
                ).fetchone()
                prev_gen1 = SourceGenerationRecord(
                    device_id=gen_row1["device_id"],
                    source_kind=gen_row1["source_kind"],
                    agent_host=gen_row1["agent_host"],
                    source_natural_key=gen_row1["source_natural_key"],
                    first_line_sha256=gen_row1["first_line_sha256"],
                    file_inode_token=gen_row1["file_inode_token"],
                    generation_token=gen_row1["generation_token"],
                    pointer_uri=gen_row1["pointer_uri"],
                    last_known_size_bytes=gen_row1["last_known_size_bytes"],
                    first_seen_utc_ms=gen_row1["first_seen_utc_ms"],
                    retention_status=gen_row1["retention_status"],
                )
                prev_wm1 = IngestWatermarkRecord(
                    device_id=wm_row1["device_id"],
                    source_kind=wm_row1["source_kind"],
                    source_natural_key=wm_row1["source_natural_key"],
                    current_generation_id=wm_row1["current_generation_id"],
                    watermark_byte_offset=wm_row1["watermark_byte_offset"],
                    consumed_prefix_sha256=wm_row1["consumed_prefix_sha256"],
                    file_mtime_epoch_ms=wm_row1["file_mtime_epoch_ms"],
                    collection_status=wm_row1["collection_status"],
                    updated_at_utc_ms=wm_row1["updated_at_utc_ms"],
                )
                out2 = collector.collect(
                    log_path,
                    device_id="dev-m6",
                    prev_generation=prev_gen1,
                    prev_watermark=prev_wm1,
                    now_utc_ms=t0 + 1000,
                )
                wh.ingest(out2)

                # Confirm gen-1 is 'rotated'
                gen_row2 = wh.store._conn.execute(
                    "SELECT * FROM ods_source_generation WHERE generation_id = ?",
                    (wm_row1["current_generation_id"],),
                ).fetchone()
                self.assertEqual(gen_row2["retention_status"], "rotated")

                # Poll 3: remove file -> collect missing -> ingest MUST succeed with ZERO error!
                log_path.unlink()
                wm_row2 = wh.store._conn.execute(
                    "SELECT * FROM ods_ingest_watermark WHERE source_natural_key = ?",
                    (out1.generation.source_natural_key,),
                ).fetchone()
                prev_gen2 = SourceGenerationRecord(
                    device_id=gen_row2["device_id"],
                    source_kind=gen_row2["source_kind"],
                    agent_host=gen_row2["agent_host"],
                    source_natural_key=gen_row2["source_natural_key"],
                    first_line_sha256=gen_row2["first_line_sha256"],
                    file_inode_token=gen_row2["file_inode_token"],
                    generation_token=gen_row2["generation_token"],
                    pointer_uri=gen_row2["pointer_uri"],
                    last_known_size_bytes=gen_row2["last_known_size_bytes"],
                    first_seen_utc_ms=gen_row2["first_seen_utc_ms"],
                    retention_status=gen_row2["retention_status"],
                )
                prev_wm2 = IngestWatermarkRecord(
                    device_id=wm_row2["device_id"],
                    source_kind=wm_row2["source_kind"],
                    source_natural_key=wm_row2["source_natural_key"],
                    current_generation_id=wm_row2["current_generation_id"],
                    watermark_byte_offset=wm_row2["watermark_byte_offset"],
                    consumed_prefix_sha256=wm_row2["consumed_prefix_sha256"],
                    file_mtime_epoch_ms=wm_row2["file_mtime_epoch_ms"],
                    collection_status=wm_row2["collection_status"],
                    updated_at_utc_ms=wm_row2["updated_at_utc_ms"],
                )
                out3 = collector.collect(
                    log_path,
                    device_id="dev-m6",
                    prev_generation=prev_gen2,
                    prev_watermark=prev_wm2,
                    now_utc_ms=t0 + 2000,
                )
                self.assertEqual(out3.watermark.collection_status, "missing")
                wh.ingest(out3)

                # Assert prior generation stays 'rotated' and watermark records 'missing'
                gen_row3 = wh.store._conn.execute(
                    "SELECT retention_status FROM ods_source_generation WHERE generation_id = ?",
                    (wm_row1["current_generation_id"],),
                ).fetchone()
                self.assertEqual(gen_row3["retention_status"], "rotated")
                wm_row3 = wh.store._conn.execute(
                    "SELECT collection_status FROM ods_ingest_watermark WHERE source_natural_key = ?",
                    (out1.generation.source_natural_key,),
                ).fetchone()
                self.assertEqual(wm_row3["collection_status"], "missing")

    def test_p1_pass7_quarantine_invalidating_verification_threshold(self) -> None:
        """Pass 7 P1-1: Quarantining a session that removes the 5th verification exposure of a
        preliminary/verified outcome cleanly transitions the outcome below threshold atomically."""
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            t0 = 1712000000000
            st.upsert_device("dev-q1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-q1", "dev-q1", "c", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-q1", "pi_session", "pi-q1.jsonl", _sha256("q1"),
                "rsi://dev-q1/pi/pi-q1.jsonl", "b-q1", agent_host="pi", first_seen_utc_ms=t0,
            )
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id
                ) VALUES ('eb-q1', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-q1')
                """,
                (
                    _sha256("eb-q1"),
                    json.dumps({"bundleId": "eb-q1", "zeroPiiVerified": True, "evidenceComplete": True}),
                    t0,
                ),
            )
            # Create 5 public sessions + 5 skill exposures
            sess_sks = []
            exp_sks = []
            for idx in range(5):
                s_sk = st.upsert_session(
                    "dev-q1", "pi", f"sess-q1-{idx}", "public", "global_public",
                    mh_sk, t0 + idx * 1000, gen_id, _sha256(f"s-{idx}"), "b-q1",
                )
                sess_sks.append(s_sk)
                e_sk = st.upsert_skill_exposure(
                    s_sk, "dev-q1", "pi", f"exp-q1-{idx}", "skill-q1",
                    "public", "global_public", mh_sk, "skill_md", t0 + idx * 1000, gen_id,
                    _sha256(f"e-{idx}"), "b-q1",
                )
                exp_sks.append(e_sk)

            # Create an outcome with min_verification_samples=5 and link exact 5 exposures
            st._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug, privacy_tier, scope_id,
                    target_kind, action_scope, requires_owner,
                    evaluation_state, deployment_state, min_verification_samples,
                    observed_samples, fixed_commit_sha, evidence_bundle_id,
                    event_date_cst, observed_at_utc_ms, deployed_at_utc_ms,
                    ingest_batch_id, updated_at_utc_ms
                ) VALUES (?, ?, 'fast_sql', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "out-q1", "cand-q1", "skill-q1", "public", "global_public",
                    "public_skill", "in_skill_autonomous", 0,
                    "awaiting_exposure", "deployed", 5,
                    0, "a" * 40, "eb-q1",
                    "2024-04-02", t0, t0,
                    "b-q1", t0,
                ),
            )
            st._conn.execute(
                """
                INSERT INTO fact_outcome_event (
                    event_id, outcome_id, event_seq, actor, has_reason, reason,
                    from_evaluation_state, to_evaluation_state,
                    from_deployment_state, to_deployment_state,
                    evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
                ) VALUES ('ev-q1-1', 'out-q1', 1, 'eval', 0, NULL, NULL, 'awaiting_exposure', NULL, 'deployed', 'eb-q1', ?, ?, 'b-q1')
                """,
                (t0, t0),
            )
            for idx, e_sk in enumerate(exp_sks):
                st._conn.execute(
                    """
                    INSERT INTO fact_outcome_verification_exposure (
                        outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
                    ) VALUES (?, ?, ?, 'public', 'global_public', ?, ?, 'b-q1')
                    """,
                    ("out-q1", f"ve-q1-{idx}", e_sk, t0 + idx * 1000, t0 + idx * 1000),
                )
            # Transition outcome to 'preliminary' (requires observed_samples >= 5)
            st._conn.execute(
                """
                INSERT INTO fact_outcome_event (
                    event_id, outcome_id, event_seq, actor, has_reason, reason,
                    from_evaluation_state, to_evaluation_state,
                    from_deployment_state, to_deployment_state,
                    evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
                ) VALUES ('ev-q1-2', 'out-q1', 2, 'eval', 0, NULL, 'awaiting_exposure', 'preliminary', 'deployed', 'deployed', 'eb-q1', ?, ?, 'b-q1')
                """,
                (t0 + 10000, t0 + 10000),
            )
            st._conn.commit()
            pre_out = st._conn.execute(
                "SELECT evaluation_state, observed_samples FROM fact_evolution_outcome WHERE outcome_id = 'out-q1'"
            ).fetchone()
            self.assertEqual((pre_out["evaluation_state"], pre_out["observed_samples"]), ("preliminary", 5))

            # Now quarantine session 0 -> MUST succeed atomically!
            st.upsert_session(
                "dev-q1", "pi", "sess-q1-0", "work", "work_quarantine",
                mh_sk, t0, gen_id, _sha256("s-0-quar"), "b-q1",
                updated_at_utc_ms=t0 + 20000,
            )

            sess_row = st._conn.execute(
                "SELECT privacy_tier, scope_id FROM fact_session WHERE session_sk = ?",
                (sess_sks[0],),
            ).fetchone()
            self.assertEqual((sess_row["privacy_tier"], sess_row["scope_id"]), ("work", "work_quarantine"))
            exp_row = st._conn.execute(
                "SELECT privacy_tier, scope_id FROM fact_skill_exposure WHERE skill_exposure_sk = ?",
                (exp_sks[0],),
            ).fetchone()
            self.assertEqual((exp_row["privacy_tier"], exp_row["scope_id"]), ("work", "work_quarantine"))
            post_out = st._conn.execute(
                "SELECT evaluation_state, observed_samples FROM fact_evolution_outcome WHERE outcome_id = 'out-q1'"
            ).fetchone()
            self.assertEqual((post_out["evaluation_state"], post_out["observed_samples"]), ("awaiting_exposure", 4))
            ev_count = st._conn.execute(
                "SELECT COUNT(*) FROM fact_outcome_event WHERE outcome_id = 'out-q1' AND actor = 'warehouse_quarantine'"
            ).fetchone()[0]
            self.assertEqual(ev_count, 1)

    def test_p1_pass7_block_insert_or_replace_childless_work_session(self) -> None:
        """Pass 7 P1-2: Direct SQL INSERT OR REPLACE cannot replace a childless work session with public."""
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            t0 = 1712000000000
            st.upsert_device("dev-w2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-w2", "dev-w2", "c", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-w2", "pi_session", "pi-w2.jsonl", _sha256("w2"),
                "rsi://dev-w2/pi/pi-w2.jsonl", "b-w2", agent_host="pi", first_seen_utc_ms=t0,
            )
            st.upsert_session(
                "dev-w2", "pi", "sess-childless-work", "work", "team-alpha",
                mh_sk, t0, gen_id, _sha256("cw"), "b-w2",
            )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT OR REPLACE INTO fact_session (
                        device_id, agent_host, external_session_id, privacy_tier, scope_id,
                        model_harness_sk, started_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, excerpt_sha256, ingest_batch_id, updated_at_utc_ms
                    ) VALUES (?, ?, ?, 'public', 'global_public', ?, ?, ?, '2024-04-02', ?, ?, ?, ?)
                    """,
                    (
                        "dev-w2", "pi", "sess-childless-work", mh_sk, t0, t0,
                        gen_id, _sha256("cw-pub"), "b-w2", t0 + 1,
                    ),
                )

    def test_p1_pass7_work_named_scope_can_downgrade_to_work_quarantine(self) -> None:
        """Pass 7 P1-3: Named work/team-a session (with child exposures) can downgrade to work/work_quarantine."""
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            t0 = 1712000000000
            st.upsert_device("dev-w3", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-w3", "dev-w3", "c", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-w3", "pi_session", "pi-w3.jsonl", _sha256("w3"),
                "rsi://dev-w3/pi/pi-w3.jsonl", "b-w3", agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-w3", "pi", "sess-team-a", "work", "team-a",
                mh_sk, t0, gen_id, _sha256("ta"), "b-w3",
            )
            exp_sk = st.upsert_skill_exposure(
                sess_sk, "dev-w3", "pi", "exp-ta-1", "skill-ta",
                "work", "team-a", mh_sk, "skill_md", t0, gen_id, _sha256("eta"), "b-w3",
            )
            # Downgrade work/team-a -> work/work_quarantine succeeds atomically
            st.upsert_session(
                "dev-w3", "pi", "sess-team-a", "work", "work_quarantine",
                mh_sk, t0, gen_id, _sha256("ta-quar"), "b-w3", updated_at_utc_ms=t0 + 1000,
            )
            s_row = st._conn.execute(
                "SELECT privacy_tier, scope_id FROM fact_session WHERE session_sk = ?", (sess_sk,)
            ).fetchone()
            self.assertEqual((s_row["privacy_tier"], s_row["scope_id"]), ("work", "work_quarantine"))
            e_row = st._conn.execute(
                "SELECT privacy_tier, scope_id FROM fact_skill_exposure WHERE skill_exposure_sk = ?", (exp_sk,)
            ).fetchone()
            self.assertEqual((e_row["privacy_tier"], e_row["scope_id"]), ("work", "work_quarantine"))
            # Exiting work_quarantine back to work/team-a remains unconditionally blocked
            with self.assertRaises(ValueError):
                st.upsert_session(
                    "dev-w3", "pi", "sess-team-a", "work", "team-a",
                    mh_sk, t0, gen_id, _sha256("ta-back"), "b-w3", updated_at_utc_ms=t0 + 2000,
                )

    def test_p1_pass7_device_scoped_batch_ids_owner_mismatch_and_split(self) -> None:
        """Pass 7 P1-4: Device-scoped batch IDs, ensure_ingest_batch owner mismatch rejection,
        and per-device batch splitting for mixed-device CollectorOutput sequences."""
        from rsi_warehouse.collectors.base import (
            CollectorOutput,
            IngestWatermarkRecord,
            SourceGenerationRecord,
        )

        t0 = 1712000000000
        def _make_out(dev_id: str) -> CollectorOutput:
            gen = SourceGenerationRecord(
                device_id=dev_id,
                source_kind="pi_session",
                agent_host="pi",
                source_natural_key="shared.jsonl",
                first_line_sha256=_sha256("line1"),
                file_inode_token="inode-1",
                generation_token="gen-1",
                pointer_uri=f"rsi://{dev_id}/pi/shared.jsonl",
                last_known_size_bytes=100,
                first_seen_utc_ms=t0,
                retention_status="available",
            )
            wm = IngestWatermarkRecord(
                device_id=dev_id,
                source_kind="pi_session",
                source_natural_key="shared.jsonl",
                current_generation_id=None,
                watermark_byte_offset=100,
                consumed_prefix_sha256=_sha256("prefix"),
                file_mtime_epoch_ms=t0,
                collection_status="ok",
                updated_at_utc_ms=t0,
            )
            return CollectorOutput(source_kind="pi_session", agent_host="pi", generation=gen, watermark=wm)

        out_a = _make_out("dev-a")
        out_b = _make_out("dev-b")
        batch_a = RSIWarehouse._collector_outputs_to_batch([out_a])
        batch_b = RSIWarehouse._collector_outputs_to_batch([out_b])
        # (a) Distinct batch_ids for two devices collecting the same logical source/gen/offset
        self.assertNotEqual(batch_a["batch_id"], batch_b["batch_id"])

        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-a", "primary", now_utc_ms=t0)
            st.upsert_device("dev-b", "auxiliary", now_utc_ms=t0)
            st.ensure_ingest_batch("b-shared-id", "dev-a", "c", "1.0", t0)
            # (b) Reusing an existing batch_id for a different device_id MUST fail closed
            with self.assertRaises(ValueError):
                st.ensure_ingest_batch("b-shared-id", "dev-b", "c", "1.0", t0 + 1)

            # (c) Mixed-device CollectorOutput sequence splits into device-owned batches
            receipt = wh.ingest([out_a, out_b])
            self.assertTrue(receipt.batch_id.startswith("multi-"))
            batch_rows = st._conn.execute(
                "SELECT batch_id, device_id FROM ods_ingest_batch WHERE batch_id IN (?, ?)",
                (batch_a["batch_id"], batch_b["batch_id"]),
            ).fetchall()
            owner_map = {str(r["batch_id"]): str(r["device_id"]) for r in batch_rows}
            self.assertEqual(owner_map, {batch_a["batch_id"]: "dev-a", batch_b["batch_id"]: "dev-b"})

    def test_p1_pass7_evidence_ref_coordinate_pair_validation(self) -> None:
        """Pass 7 P1-5: EvidenceRef.__post_init__ enforces exact ints and complete coordinate pairs."""
        sha = _sha256("coord")
        # Half-present byte pair MUST raise ValueError even when line pair is present
        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer", ref_id="r1", source_generation_id="1",
                content_sha256=sha, pointer_uri="rsi://dev/1",
                byte_start=5, byte_end=None, line_start=1, line_end=2,
            )
        # Half-present line pair MUST raise ValueError
        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer", ref_id="r1", source_generation_id="1",
                content_sha256=sha, pointer_uri="rsi://dev/1",
                byte_start=0, byte_end=10, line_start=1, line_end=None,
            )
        # Neither pair present MUST raise ValueError
        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer", ref_id="r1", source_generation_id="1",
                content_sha256=sha, pointer_uri="rsi://dev/1",
            )
        # Bool (subclass of int) MUST be rejected
        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer", ref_id="r1", source_generation_id="1",
                content_sha256=sha, pointer_uri="rsi://dev/1",
                byte_start=True, byte_end=10,  # type: ignore[arg-type]
            )
        # Reversed or out-of-range pairs MUST raise ValueError
        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer", ref_id="r1", source_generation_id="1",
                content_sha256=sha, pointer_uri="rsi://dev/1",
                line_start=0, line_end=2,
            )
        with self.assertRaises(ValueError):
            EvidenceRef(
                kind="raw_pointer", ref_id="r1", source_generation_id="1",
                content_sha256=sha, pointer_uri="rsi://dev/1",
                byte_start=10, byte_end=5,
            )
        # Valid line-only and byte+line refs succeed
        ok_ref = EvidenceRef(
            kind="raw_pointer", ref_id="r1", source_generation_id="1",
            content_sha256=sha, pointer_uri="rsi://dev/1",
            line_start=1, line_end=5,
        )
        self.assertEqual(ok_ref.line_start, 1)

    def test_p1_pass7_falcon_stable_source_question_reconciliation(self) -> None:
        """Pass 7 P1-6: Quarantining a stable src: question_id under a new quar: request_id
        atomically downgrades prior public rows so ZERO public rows survive for that question_id."""
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            t0 = 1712000000000
            st.upsert_device("dev-f6", "primary", now_utc_ms=t0)
            st.ensure_ingest_batch("b-f6", "dev-f6", "falcon", "1.0", t0)
            gen_id = st.register_source_generation(
                "dev-f6", "falcon_jev", "falcon-f6.jsonl", _sha256("f6"),
                "rsi://dev-f6/falcon/falcon-f6.jsonl", "b-f6", first_seen_utc_ms=t0,
            )
            # 1. Ingest public Falcon observation (src:req-1, src:q-1)
            st.upsert_jev_observation(
                "dev-f6", "src:req-1", "src:q-1", "falcon", "skill-f6",
                "public", "global_public", _sha256("fp-1"), "choice", "high_confidence",
                t0, gen_id, "b-f6",
            )
            # 2. Ingest quarantined observation for the same stable question_id under quar:req-1
            st.upsert_jev_observation(
                "dev-f6", "quar:ambig-1", "src:q-1", "falcon", "skill-f6",
                "work", "work_quarantine", _sha256("fp-1"), "choice", "high_confidence",
                t0 + 1000, gen_id, "b-f6",
            )
            pub_count = st._conn.execute(
                "SELECT COUNT(*) FROM fact_jev_observation WHERE device_id = 'dev-f6' AND question_id = 'src:q-1' AND privacy_tier = 'public'"
            ).fetchone()[0]
            self.assertEqual(pub_count, 0)
            quar_count = st._conn.execute(
                "SELECT COUNT(*) FROM fact_jev_observation WHERE device_id = 'dev-f6' AND question_id = 'src:q-1' AND privacy_tier = 'work' AND scope_id = 'work_quarantine'"
            ).fetchone()[0]
            self.assertEqual(quar_count, 2)

            # 3. Attempting to re-insert a public row under a new request_id for the now-quarantined src:q-1 MUST fail closed
            with self.assertRaises(ValueError):
                st.upsert_jev_observation(
                    "dev-f6", "src:req-2", "src:q-1", "falcon", "skill-f6",
                    "public", "global_public", _sha256("fp-1"), "choice", "high_confidence",
                    t0 + 2000, gen_id, "b-f6",
                )

    def test_p1_pass7_l2_verified_artifacts_and_full_coordinate_dedup(self) -> None:
        """Pass 7 P1-7: L2 returns verified artifacts (diff + toolEvents) and preserves two distinct
        line ranges sharing the same (refId, contentSha256)."""
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            t0 = 1712000000000
            st.upsert_device("dev-l2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-l2", "dev-l2", "c", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-l2", "pi_session", "pi-l2.jsonl", _sha256("l2"),
                "rsi-source://dev-l2/pi_session/pi-l2.jsonl", "b-l2", agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-l2", "pi", "sess-l2", "public", "global_public",
                mh_sk, t0, gen_id, _sha256("sl2"), "b-l2",
            )
            shared_sha = _sha256("same-slice-content")
            st.upsert_tool_event(
                sess_sk, "dev-l2", "pi", "tc-l2-1", t0 + 10, "read",
                gen_id, shared_sha, "b-l2", byte_offset_start=0, byte_offset_end=50,
            )
            st.upsert_tool_event(
                sess_sk, "dev-l2", "pi", "tc-l2-2", t0 + 20, "edit",
                gen_id, shared_sha, "b-l2", byte_offset_start=100, byte_offset_end=200,
            )
            bundle_payload = {
                "schemaVersion": "rsi-spec/v1",
                "bundleId": "eb-l2-art",
                "deviceId": "dev-l2",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "toolEvents": [
                    {"sequence": 1, "toolName": "read", "status": "ok"},
                    {"sequence": 2, "toolName": "edit", "status": "ok"},
                ],
                "artifacts": {
                    "diff": "--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-old\n+new\n",
                    "verifyOutput": "OK (1 test)",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "same-ref",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": shared_sha,
                            "pointerUri": "rsi-source://dev-l2/pi_session/pi-l2.jsonl",
                            "byteStart": 0,
                            "byteEnd": 50,
                        },
                        {
                            "kind": "raw_pointer",
                            "refId": "same-ref",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": shared_sha,
                            "pointerUri": "rsi-source://dev-l2/pi_session/pi-l2.jsonl",
                            "byteStart": 100,
                            "byteEnd": 200,
                        },
                    ],
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-l2-art', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 2, ?, ?, ?, 'b-l2', ?)
                """,
                (_sha256("eb-l2-art"), json.dumps(bundle_payload), t0, sess_sk),
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (
                    'scorer-1', 'req-l2-1', 'skill-l2', 'public', 'global_public',
                    ?, 'dev-l2', ?, 'scored', 'pass', 0.9, 1,
                    1, 'eb-l2-art', ?, ?, '2024-04-02', 'b-l2'
                )
                """,
                (sess_sk, mh_sk, t0, t0),
            )
            st._conn.commit()

            res = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-l2"})
            self.assertEqual(res["l2_status"], "verified_evidence_available")
            # Both distinct byte ranges MUST be preserved (not merged by dedup)
            self.assertEqual(len(res["raw_pointers"]), 2)
            byte_ranges = {(p["byteStart"], p["byteEnd"]) for p in res["raw_pointers"]}
            self.assertEqual(byte_ranges, {(0, 50), (100, 200)})
            # Verified artifacts MUST carry diff, verifyOutput, and toolEvents chain
            self.assertEqual(len(res["verified_artifacts"]), 1)
            art = res["verified_artifacts"][0]
            self.assertEqual(art["bundleId"], "eb-l2-art")
            self.assertIn("+new", art["diff"])
            self.assertEqual(art["verifyOutput"], "OK (1 test)")
            self.assertEqual(len(art["toolEvents"]), 2)
            self.assertEqual([e["toolName"] for e in art["toolEvents"]], ["read", "edit"])

    def test_p1_pass8_quarantine_revokes_scorer_and_shadow_from_ads_and_l2(self) -> None:
        """Pass 8 P1-1: Quarantining a public session revokes detached scorer & shadow rows
        (is_revoked=1, one-way) and excludes them from ADS views and L2 disclosure."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p8", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p8", "dev-p8", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p8",
                "pi_session",
                "pi-p8.jsonl",
                _sha256("fl-p8"),
                "rsi-source://dev-p8/pi_session/pi-p8.jsonl",
                "b-p8",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p8",
                "pi",
                "sess-p8-pub",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-p8-pub"),
                "b-p8",
                event_date_cst="2024-04-02",
                byte_offset_start=0,
                byte_offset_end=100,
            )
            bundle_payload = {
                "schemaVersion": "rsi-spec/v1",
                "bundleId": "eb-p8-jev",
                "deviceId": "dev-p8",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p8-1",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("sess-p8-pub"),
                            "pointerUri": "rsi-source://dev-p8/pi_session/pi-p8.jsonl",
                            "byteStart": 0,
                            "byteEnd": 100,
                        }
                    ]
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p8-jev', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p8', ?)
                """,
                (_sha256("eb-p8-jev"), json.dumps(bundle_payload), t0, sess_sk),
            )
            fp_sha = _sha256("jev-fp-p8")
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, judge_tier, verdict, label,
                    score, passed, evidence_complete, evidence_bundle_id,
                    jev_request_id, jev_fingerprint_sha256, jev_confidence, jev_margin, jev_band,
                    owner_review_status, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    ingest_batch_id
                ) VALUES (
                    'taste-router', 'j-p8-1', 'skill-p8', 'public', 'global_public',
                    ?, 'dev-p8', ?, 'L15_jev', 'scored', 'grey',
                    0.55, 1, 1, 'eb-p8-jev',
                    'jev-req-p8-1', ?, 0.55, 0.05, 'grey_zone',
                    'unreviewed', ?, ?, '2024-04-02', 'b-p8'
                )
                """,
                (sess_sk, mh_sk, fp_sha, t0, t0),
            )
            rule_sha = _sha256("rule-p8-v1")
            st.upsert_rule(
                "rule-p8",
                "skill-p8",
                "hard_gate",
                "public",
                "global_public",
                introduced_at_utc_ms=t0,
            )
            st.record_shadow_trial(
                "trial-p8", "rule-p8", rule_sha, "public", "global_public", t0, "b-p8"
            )
            st.record_shadow_evaluation(
                "sh-p8-1",
                "rule-p8",
                rule_sha,
                "trial-p8",
                "public",
                "global_public",
                sess_sk,
                1,
                t0,
                "b-p8",
                event_date_cst="2024-04-02",
            )
            st.sync_tuning_config({}, updated_at_utc_ms=t0)
            st.set_warehouse_clock(t0 + 1000, "2024-04-02")
            st._conn.commit()

            # Pre-quarantine: visible in ADS views and L2 Jev queue
            pre_shadow = st._conn.execute(
                "SELECT total_observations FROM v_ads_shadow_rule_readiness WHERE trial_id = 'trial-p8'"
            ).fetchone()
            self.assertEqual(pre_shadow["total_observations"], 1)
            pre_l2 = wh.run_query("v_ads_jev_grey_zone_queue", level="L2", filters={"privacy_tier": "public"})
            self.assertEqual(pre_l2["l2_status"], "verified_evidence_available")
            self.assertEqual(len(pre_l2["raw_pointers"]), 1)

            # Quarantine session atomically
            st.upsert_session(
                "dev-p8",
                "pi",
                "sess-p8-pub",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-p8-q"),
                "b-p8",
                event_date_cst="2024-04-02",
                updated_at_utc_ms=t0 + 500,
            )

            j_row = st._conn.execute(
                "SELECT session_sk, is_revoked FROM fact_scorer_judgement WHERE judgement_natural_id = 'j-p8-1'"
            ).fetchone()
            self.assertIsNone(j_row["session_sk"])
            self.assertEqual(j_row["is_revoked"], 1)

            sh_row = st._conn.execute(
                "SELECT session_sk, is_revoked FROM fact_shadow_evaluation WHERE shadow_eval_natural_id = 'sh-p8-1'"
            ).fetchone()
            self.assertIsNone(sh_row["session_sk"])
            self.assertEqual(sh_row["is_revoked"], 1)

            # One-way revocation triggers MUST block 1 -> 0 un-revocation and any other column mutation
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    "UPDATE fact_scorer_judgement SET is_revoked = 0 WHERE judgement_natural_id = 'j-p8-1'"
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    "UPDATE fact_shadow_evaluation SET is_revoked = 0 WHERE shadow_eval_natural_id = 'sh-p8-1'"
                )

            # Post-quarantine: excluded from ADS shadow readiness, ADS Jev grey-zone queue, Meta-RSI health, and L2
            post_shadow = st._conn.execute(
                "SELECT total_observations FROM v_ads_shadow_rule_readiness WHERE trial_id = 'trial-p8'"
            ).fetchone()
            self.assertEqual(post_shadow["total_observations"], 0)
            post_jev_q = st._conn.execute("SELECT * FROM v_ads_jev_grey_zone_queue").fetchall()
            self.assertEqual(post_jev_q, [])
            post_meta = st._conn.execute("SELECT * FROM v_ads_rsi_meta_health").fetchall()
            self.assertEqual(post_meta, [])
            post_l2 = wh.run_query("v_ads_jev_grey_zone_queue", level="L2", filters={"privacy_tier": "public"})
            self.assertEqual(post_l2["raw_pointers"], [])
            self.assertEqual(post_l2["verified_artifacts"], [])

    def test_p1_pass8_fact_session_natural_key_immutable(self) -> None:
        """Pass 8 P1-2: Renaming external_session_id (or device_id/agent_host) on a childless
        work session raises sqlite3.IntegrityError."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-nk", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-nk", "dev-nk", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-nk",
                "pi_session",
                "pi-nk.jsonl",
                _sha256("fl-nk"),
                "rsi-source://dev-nk/pi_session/pi-nk.jsonl",
                "b-nk",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-nk",
                "pi",
                "sess-work-childless",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-work-childless"),
                "b-nk",
            )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    "UPDATE fact_session SET external_session_id = 'sess-renamed' WHERE session_sk = ?",
                    (sess_sk,),
                )

    def test_p1_pass8_falcon_duplicate_question_peer_quarantine_via_source_question_key(self) -> None:
        """Pass 8 P1-3: Duplicate-quarantined Falcon row with quar: question_id and
        source_question_key='src:q-1' atomically quarantines the prior public src:q-1 row."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            gen_rec = {
                "device_id": "dev-fq",
                "source_kind": "falcon_jev",
                "source_natural_key": "falcon.db",
                "generation_token": "gen-1",
                "first_line_sha256": _sha256("falcon-1"),
                "pointer_uri": "rsi-source://dev-fq/falcon_jev/falcon.db",
                "first_seen_utc_ms": t0,
            }
            wh.ingest(
                {
                    "batch_id": "b-fq-1",
                    "device_id": "dev-fq",
                    "started_at_utc_ms": t0,
                    "finished_at_utc_ms": t0 + 100,
                    "source_generations": [gen_rec],
                    "jev_observations": [
                        {
                            "device_id": "dev-fq",
                            "jev_request_id": "src:req-1",
                            "question_id": "src:q-1",
                            "source_name": "falcon",
                            "skill_slug": "triage",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "jev_fingerprint_sha256": _sha256("fp-q1"),
                            "question_type": "choice",
                            "jev_band": "grey_zone",
                            "occurred_at_utc_ms": t0,
                            "source_kind": "falcon_jev",
                            "source_natural_key": "falcon.db",
                            "generation_token": "gen-1",
                        }
                    ],
                }
            )
            # Now ingest duplicate-quarantined observation whose question_id is quar:...
            # but carries source_question_key='src:q-1'
            wh.ingest(
                {
                    "batch_id": "b-fq-2",
                    "device_id": "dev-fq",
                    "started_at_utc_ms": t0 + 200,
                    "finished_at_utc_ms": t0 + 300,
                    "source_generations": [gen_rec],
                    "jev_observations": [
                        {
                            "device_id": "dev-fq",
                            "jev_request_id": "quar:dup-req-2",
                            "question_id": "quar:dup-q-2",
                            "source_question_key": "src:q-1",
                            "source_name": "falcon",
                            "skill_slug": "triage",
                            "privacy_tier": "work",
                            "scope_id": "work_quarantine",
                            "jev_fingerprint_sha256": _sha256("fp-q1"),
                            "question_type": "choice",
                            "jev_band": "grey_zone",
                            "occurred_at_utc_ms": t0 + 200,
                            "source_kind": "falcon_jev",
                            "source_natural_key": "falcon.db",
                            "generation_token": "gen-1",
                        }
                    ],
                }
            )
            rows = wh.store._conn.execute(
                "SELECT jev_request_id, question_id, privacy_tier, scope_id FROM fact_jev_observation"
            ).fetchall()
            self.assertEqual(len(rows), 2)
            pub_rows = [r for r in rows if r["privacy_tier"] == "public"]
            self.assertEqual(pub_rows, [], "Expected ZERO public rows remaining after peer quarantine")
            by_qid = {r["question_id"]: (r["privacy_tier"], r["scope_id"]) for r in rows}
            self.assertEqual(by_qid["src:q-1"], ("work", "work_quarantine"))
            self.assertEqual(by_qid["quar:dup-q-2"], ("work", "work_quarantine"))

            # Fail-closed: subsequent non-work observation for source_question_key='src:q-1' MUST fail
            with self.assertRaises(ValueError):
                wh.store.upsert_jev_observation(
                    "dev-fq",
                    "src:req-3",
                    "src:q-1",
                    "falcon",
                    "triage",
                    "public",
                    "global_public",
                    _sha256("fp-q1"),
                    "choice",
                    "grey_zone",
                    t0 + 400,
                    1,
                    "b-fq-2",
                    source_question_key="src:q-1",
                )

    def test_p1_pass8_reject_mixed_device_structured_batch_before_writing(self) -> None:
        """Pass 8 P1-4: Mixed-device structured batch (default device A, generation owned by B)
        MUST raise ValueError BEFORE writing any rows."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            mixed_batch = {
                "batch_id": "b-mixed",
                "device_id": "dev-a",
                "started_at_utc_ms": t0,
                "finished_at_utc_ms": t0 + 100,
                "devices": [
                    {"device_id": "dev-a", "device_role": "primary"},
                    {"device_id": "dev-b", "device_role": "secondary"},
                ],
                "source_generations": [
                    {
                        "device_id": "dev-b",
                        "source_kind": "pi_session",
                        "source_natural_key": "pi-b.jsonl",
                        "generation_token": "gen-1",
                        "first_line_sha256": _sha256("fl-b"),
                        "pointer_uri": "rsi-source://dev-b/pi_session/pi-b.jsonl",
                        "agent_host": "pi",
                        "first_seen_utc_ms": t0,
                    }
                ],
            }
            with self.assertRaisesRegex(ValueError, "Mixed-device structured batch rejected"):
                wh.ingest(mixed_batch)

            self.assertEqual(wh.store._conn.execute("SELECT COUNT(*) FROM dim_device").fetchone()[0], 0)
            self.assertEqual(wh.store._conn.execute("SELECT COUNT(*) FROM ods_ingest_batch").fetchone()[0], 0)
            self.assertEqual(wh.store._conn.execute("SELECT COUNT(*) FROM ods_source_generation").fetchone()[0], 0)

    def test_p1_pass9_session_quarantine_revokes_shared_bundle_from_evolution_queue_l2(self) -> None:
        """Pass 9 P1-1: Public scorer judgement AND open outcome in v_ads_active_evolution_queue
        share a verified bundle from the same session -> quarantining the session revokes the
        bundle (is_revoked=1) and v_ads_active_evolution_queue L2 fails closed."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p9-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p9-1", "dev-p9-1", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p9-1",
                "pi_session",
                "pi-p9-1.jsonl",
                _sha256("fl-p9-1"),
                "rsi-source://dev-p9-1/pi_session/pi-p9-1.jsonl",
                "b-p9-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p9-1",
                "pi",
                "sess-p9-1",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_id,
                _sha256("evidence-bytes-ref-p9-1"),
                "b-p9-1",
                byte_offset_start=0,
                byte_offset_end=64,
            )
            bundle_id = "bundle-p9-shared"
            guard = PrivacyGuard()
            st.set_promotion_verifier(_verify_promoted_bundle_proof)
            draft = {
                "schemaVersion": "rsi-spec/v1",
                "draftId": "draft-p9-shared",
                "evalKind": "skill_edit_review",
                "deviceId": "dev-p9-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "sourceObservationIds": ["obs-p9-1"],
                "userIntent": "Review skill edit",
                "assembledAtUtcMs": t0,
                "dossier": {
                    "schemaVersion": "rsi-spec/v1",
                    "dossierId": "dossier-p9-shared",
                    "userIntent": "Review skill edit",
                    "sessionKey": {
                        "deviceId": "dev-p9-1",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p9-1",
                    },
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "startedAtUtcMs": t0,
                    "endedAtUtcMs": t0 + 100,
                    "turnCount": 1,
                    "isBareChat": False,
                    "toolSummary": {
                        "totalCalls": 0,
                        "errorCalls": 0,
                    },
                    "skillExposures": [],
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p9-1",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("sess-p9-1"),
                            "pointerUri": "rsi-source://dev-p9-1/pi_session/pi-p9-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
                "artifacts": {
                    "diff": "--- a\n+++ b\n",
                    "verifyOutput": "OK",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p9-1",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("sess-p9-1"),
                            "pointerUri": "rsi-source://dev-p9-1/pi_session/pi-p9-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
            }
            bundle_json, bundle_proof = _promote_draft_with_guard(
                guard, draft, bundle_id=bundle_id
            )
            st.record_evidence_bundle(
                bundle_json,
                "b-p9-1",
                promotion_proof=bundle_proof,
            )
            # Auto-linked source_session_sk from dossier.sessionKey
            b_pre = st._conn.execute(
                "SELECT source_session_sk, is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = ?",
                (bundle_id,),
            ).fetchone()
            self.assertEqual(b_pre["source_session_sk"], sess_sk)
            self.assertEqual(b_pre["is_revoked"], 0)

            # Attach both a public scorer judgement AND an open evolution outcome to the shared bundle
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, judge_tier,
                    verdict, label, score, passed, evidence_complete,
                    evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, source_generation_id, byte_offset_start,
                    byte_offset_end, excerpt_sha256, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "j-p9-1",
                    "scorer-p9",
                    "triage",
                    "public",
                    "global_public",
                    sess_sk,
                    "dev-p9-1",
                    mh_sk,
                    "L2_llm",
                    "scored",
                    "pass",
                    0.9,
                    1,
                    1,
                    bundle_id,
                    t0,
                    t0,
                    "2024-04-02",
                    gen_id,
                    0,
                    32,
                    _sha256("j-p9-1"),
                    "b-p9-1",
                ),
            )
            st._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug,
                    privacy_tier, scope_id, target_kind, action_scope, requires_owner,
                    evaluation_state, deployment_state, evidence_bundle_id,
                    observed_at_utc_ms, updated_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "out-p9-1",
                    "cand-p9-1",
                    "fast_sql",
                    "triage",
                    "public",
                    "global_public",
                    "public_skill",
                    "in_skill_autonomous",
                    0,
                    "observed",
                    "unchanged",
                    bundle_id,
                    t0,
                    t0,
                    "2024-04-02",
                    "b-p9-1",
                ),
            )

            # Pre-quarantine: L2 on v_ads_active_evolution_queue returns verified pointers
            pre_l2 = wh.run_query(
                "v_ads_active_evolution_queue",
                level="L2",
                filters={"privacy_tier": "public"},
            )
            self.assertEqual(len(pre_l2["raw_pointers"]), 1)
            self.assertEqual(pre_l2["l2_status"], "verified_evidence_available")

            # Quarantine the session -> revokes shared bundle atomically
            st.upsert_session(
                "dev-p9-1",
                "pi",
                "sess-p9-1",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-p9-1"),
                "b-p9-1",
            )
            b_post = st._conn.execute(
                "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = ?",
                (bundle_id,),
            ).fetchone()
            self.assertEqual(b_post["is_revoked"], 1)

            # One-way revocation trigger blocks 1 -> 0 un-revocation
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    "UPDATE dwd_evidence_bundle SET is_revoked = 0 WHERE evidence_bundle_id = ?",
                    (bundle_id,),
                )

            # Post-quarantine: v_ads_active_evolution_queue L2 returns [] / unavailable_unverified_evidence
            post_l2 = wh.run_query(
                "v_ads_active_evolution_queue",
                level="L2",
                filters={"privacy_tier": "public"},
            )
            self.assertEqual(post_l2["raw_pointers"], [])
            self.assertEqual(post_l2["verified_artifacts"], [])
            self.assertEqual(post_l2["l2_status"], "unavailable_unverified_evidence")

    def test_p1_pass9_scorer_judgement_no_delete_blocks_insert_or_replace_revoked_row(self) -> None:
        """Pass 9 P1-2: BEFORE DELETE trigger on fact_scorer_judgement blocks INSERT OR REPLACE
        from replacing a revoked scorer judgement with is_revoked=0."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p9-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p9-2", "dev-p9-2", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p9-2",
                "pi_session",
                "pi-p9-2.jsonl",
                _sha256("fl-p9-2"),
                "rsi-source://dev-p9-2/pi_session/pi-p9-2.jsonl",
                "b-p9-2",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p9-2",
                "pi",
                "sess-p9-2",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_id,
                _sha256("evidence-bytes-ref-p9-2"),
                "b-p9-2",
                byte_offset_start=0,
                byte_offset_end=64,
            )
            guard = PrivacyGuard()
            st.set_promotion_verifier(_verify_promoted_bundle_proof)
            b2_json, b2_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p9-2",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p9-2",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p9-2"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0,
                    "dossier": {
                        "schemaVersion": "rsi-spec/v1",
                        "dossierId": "dossier-p9-2",
                        "userIntent": "Review skill edit",
                        "sessionKey": {
                            "deviceId": "dev-p9-2",
                            "agentHost": "pi",
                            "externalSessionId": "sess-p9-2",
                        },
                        "privacyTier": "public",
                        "scopeId": "global_public",
                        "startedAtUtcMs": t0,
                        "endedAtUtcMs": t0 + 100,
                        "turnCount": 1,
                        "isBareChat": False,
                        "toolSummary": {
                            "totalCalls": 0,
                            "errorCalls": 0,
                        },
                        "skillExposures": [],
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p9-2",
                                "sourceGenerationId": str(gen_id),
                                "contentSha256": _sha256("sess-p9-2"),
                                "pointerUri": "rsi-source://dev-p9-2/pi_session/pi-p9-2.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p9-2",
                                "sourceGenerationId": str(gen_id),
                                "contentSha256": _sha256("sess-p9-2"),
                                "pointerUri": "rsi-source://dev-p9-2/pi_session/pi-p9-2.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                },
                bundle_id="bundle-p9-2",
            )
            st.record_evidence_bundle(
                b2_json,
                "b-p9-2",
                promotion_proof=b2_proof,
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, judge_tier,
                    verdict, label, score, passed, evidence_complete,
                    evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, source_generation_id, byte_offset_start,
                    byte_offset_end, excerpt_sha256, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "j-p9-2",
                    "scorer-p9",
                    "triage",
                    "public",
                    "global_public",
                    sess_sk,
                    "dev-p9-2",
                    mh_sk,
                    "L2_llm",
                    "scored",
                    "pass",
                    0.9,
                    1,
                    1,
                    "bundle-p9-2",
                    t0,
                    t0,
                    "2024-04-02",
                    gen_id,
                    0,
                    32,
                    _sha256("j-p9-2"),
                    "b-p9-2",
                ),
            )
            # Quarantine session -> fact_scorer_judgement becomes is_revoked = 1
            st.upsert_session(
                "dev-p9-2",
                "pi",
                "sess-p9-2",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-p9-2"),
                "b-p9-2",
            )
            # Also register a fresh non-revoked public bundle (no dossier sessionKey, clean generation)
            # to attempt INSERT OR REPLACE bypass
            gen_id_fresh = st.register_source_generation(
                "dev-p9-2",
                "pi_session",
                "pi-p9-2-fresh.jsonl",
                _sha256("fl-p9-2-fresh"),
                "rsi-source://dev-p9-2/pi_session/pi-p9-2-fresh.jsonl",
                "b-p9-2",
                agent_host="pi",
                first_seen_utc_ms=t0 + 10,
            )
            b2_fresh_json, b2_fresh_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p9-2-fresh",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p9-2",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p9-2-fresh"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0 + 10,
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p9-2-fresh",
                                "sourceGenerationId": str(gen_id_fresh),
                                "contentSha256": _sha256("ptr-p9-2-fresh"),
                                "pointerUri": "rsi-source://dev-p9-2/pi_session/pi-p9-2-fresh.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                },
                bundle_id="bundle-p9-2-fresh",
            )
            st.record_evidence_bundle(
                b2_fresh_json,
                "b-p9-2",
                promotion_proof=b2_fresh_proof,
            )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT OR REPLACE INTO fact_scorer_judgement (
                        judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                        session_sk, device_id, judge_model_harness_sk, judge_tier,
                        verdict, label, score, passed, evidence_complete,
                        evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                        event_date_cst, source_generation_id, byte_offset_start,
                        byte_offset_end, excerpt_sha256, ingest_batch_id, is_revoked
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        "j-p9-2",
                        "scorer-p9",
                        "triage",
                        "public",
                        "global_public",
                        None,
                        "dev-p9-2",
                        mh_sk,
                        "L2_llm",
                        "scored",
                        "pass",
                        0.9,
                        1,
                        1,
                        "bundle-p9-2-fresh",
                        t0,
                        t0,
                        "2024-04-02",
                        gen_id,
                        0,
                        32,
                        _sha256("j-p9-2"),
                        "b-p9-2",
                    ),
                )

    def test_p1_pass9_pre_wave1_db_rejected_fail_closed_on_writable_and_readonly_open(self) -> None:
        """Pass 9 P1-3: Pre-Wave-1 DB (user_version=0, missing is_revoked) fails closed
        with RuntimeError on BOTH WarehouseStore(db) and WarehouseStore.open_readonly(db)."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "pre_wave1.sqlite"
            # Build a pre-Wave-1 DB without calling sqlite3.connect directly
            init_store = WarehouseStore(db_path, auto_initialize=False)
            try:
                init_store._conn.executescript(
                    """
                    CREATE TABLE ods_ingest_batch (batch_id TEXT PRIMARY KEY);
                    CREATE TABLE dwd_evidence_bundle (evidence_bundle_id TEXT PRIMARY KEY);
                    PRAGMA user_version = 0;
                    """
                )
            finally:
                init_store.close()

            with self.assertRaisesRegex(
                RuntimeError,
                "Unsupported warehouse schema version; rebuild from immutable raw sources",
            ):
                WarehouseStore(db_path)

            with self.assertRaisesRegex(
                RuntimeError,
                "Unsupported warehouse schema version; rebuild from immutable raw sources",
            ):
                WarehouseStore.open_readonly(db_path)

    def test_p1_pass9_falcon_persisted_source_question_key_blocks_poll2_public_promotion(self) -> None:
        """Pass 9 P1-4: Poll 1 ingests two duplicate q-1 rows (quar:..., source_question_key='src:q-1');
        Poll 2 tries to insert src:q-1 as public -> rejected fail-closed via persisted source_question_key."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            gen_rec = {
                "device_id": "dev-p9-4",
                "source_kind": "falcon_jev",
                "source_natural_key": "falcon-p9.db",
                "generation_token": "gen-1",
                "first_line_sha256": _sha256("falcon-p9-1"),
                "pointer_uri": "rsi-source://dev-p9-4/falcon_jev/falcon-p9.db",
                "first_seen_utc_ms": t0,
            }
            # Poll 1: duplicate q-1 quarantined as two quar:... rows carrying source_question_key='src:q-1'
            wh.ingest(
                {
                    "batch_id": "b-p9-4-1",
                    "device_id": "dev-p9-4",
                    "started_at_utc_ms": t0,
                    "finished_at_utc_ms": t0 + 100,
                    "source_generations": [gen_rec],
                    "jev_observations": [
                        {
                            "device_id": "dev-p9-4",
                            "jev_request_id": "quar:dup-req-a",
                            "question_id": "quar:dup-q-a",
                            "source_question_key": "src:q-1",
                            "source_name": "falcon",
                            "skill_slug": "triage",
                            "privacy_tier": "work",
                            "scope_id": "work_quarantine",
                            "jev_fingerprint_sha256": _sha256("fp-p9-q1"),
                            "question_type": "choice",
                            "jev_band": "grey_zone",
                            "occurred_at_utc_ms": t0,
                            "source_kind": "falcon_jev",
                            "source_natural_key": "falcon-p9.db",
                            "generation_token": "gen-1",
                        },
                        {
                            "device_id": "dev-p9-4",
                            "jev_request_id": "quar:dup-req-b",
                            "question_id": "quar:dup-q-b",
                            "source_question_key": "src:q-1",
                            "source_name": "falcon",
                            "skill_slug": "triage",
                            "privacy_tier": "work",
                            "scope_id": "work_quarantine",
                            "jev_fingerprint_sha256": _sha256("fp-p9-q1"),
                            "question_type": "choice",
                            "jev_band": "grey_zone",
                            "occurred_at_utc_ms": t0 + 10,
                            "source_kind": "falcon_jev",
                            "source_natural_key": "falcon-p9.db",
                            "generation_token": "gen-1",
                        },
                    ],
                }
            )
            persisted = wh.store._conn.execute(
                "SELECT question_id, source_question_key FROM fact_jev_observation ORDER BY question_id"
            ).fetchall()
            self.assertEqual(
                [(r["question_id"], r["source_question_key"]) for r in persisted],
                [("quar:dup-q-a", "src:q-1"), ("quar:dup-q-b", "src:q-1")],
            )

            # Poll 2: one duplicate removed; attempting to insert src:q-1 as public MUST fail closed
            with self.assertRaises(ValueError):
                wh.ingest(
                    {
                        "batch_id": "b-p9-4-2",
                        "device_id": "dev-p9-4",
                        "started_at_utc_ms": t0 + 200,
                        "finished_at_utc_ms": t0 + 300,
                        "source_generations": [gen_rec],
                        "jev_observations": [
                            {
                                "device_id": "dev-p9-4",
                                "jev_request_id": "src:req-1",
                                "question_id": "src:q-1",
                                "source_name": "falcon",
                                "skill_slug": "triage",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                                "jev_fingerprint_sha256": _sha256("fp-p9-q1"),
                                "question_type": "choice",
                                "jev_band": "grey_zone",
                                "occurred_at_utc_ms": t0 + 200,
                                "source_kind": "falcon_jev",
                                "source_natural_key": "falcon-p9.db",
                                "generation_token": "gen-1",
                            }
                        ],
                    }
                )
            pub_count = wh.store._conn.execute(
                "SELECT COUNT(*) FROM fact_jev_observation WHERE privacy_tier = 'public'"
            ).fetchone()[0]
            self.assertEqual(pub_count, 0)

    def test_p1_pass9_preflight_rejects_cross_device_surrogate_session_sk_before_writing(self) -> None:
        """Pass 9 P1-5: Batch owned by device A with a shadow_evaluation omitting device_id
        and supplying device B's session_sk MUST raise ValueError with ZERO rows written."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-b", "auxiliary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-setup-b", "dev-b", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_b = st.register_source_generation(
                "dev-b",
                "pi_session",
                "pi-b.jsonl",
                _sha256("fl-p9-b"),
                "rsi-source://dev-b/pi_session/pi-b.jsonl",
                "b-setup-b",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_b_sk = st.upsert_session(
                "dev-b",
                "pi",
                "sess-b-1",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_b,
                _sha256("sess-b-1"),
                "b-setup-b",
            )
            rule_sha = _sha256("rule-p9-5")
            st.upsert_rule(
                "rule-p9-5",
                "triage",
                "hard_gate",
                "public",
                "global_public",
                introduced_at_utc_ms=t0,
            )
            st.record_shadow_trial(
                "trial-p9-5",
                "rule-p9-5",
                rule_sha,
                "public",
                "global_public",
                t0,
                "b-setup-b",
            )

            # Batch owned by device A omits device_id on shadow_evaluation and passes device B's session_sk
            with self.assertRaisesRegex(ValueError, "Mixed-device structured batch rejected"):
                wh.ingest(
                    {
                        "batch_id": "b-dev-a-cross",
                        "device_id": "dev-a",
                        "started_at_utc_ms": t0 + 100,
                        "finished_at_utc_ms": t0 + 200,
                        "shadow_evaluations": [
                            {
                                "shadow_eval_natural_id": "se-cross-1",
                                "rule_id": "rule-p9-5",
                                "rule_version_sha256": rule_sha,
                                "trial_id": "trial-p9-5",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                                "session_sk": sess_b_sk,
                                "would_block": 1,
                                "occurred_at_utc_ms": t0 + 100,
                            }
                        ],
                    }
                )

            # Verify ZERO rows were written by the rejected batch
            self.assertEqual(
                st._conn.execute(
                    "SELECT COUNT(*) FROM dim_device WHERE device_id = 'dev-a'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                st._conn.execute(
                    "SELECT COUNT(*) FROM ods_ingest_batch WHERE batch_id = 'b-dev-a-cross'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                st._conn.execute("SELECT COUNT(*) FROM fact_shadow_evaluation").fetchone()[0],
                0,
            )

    def test_p1_pass10_record_evidence_bundle_requires_proof_and_live_session_classification(self) -> None:
        """Pass 10 P1-1: record_evidence_bundle rejects unpromoted/unverified JSON (PermissionError)
        and rejects bundles whose source session was quarantined between promotion and registration (ValueError)."""
        t0 = 1712000000000
        guard = PrivacyGuard()
        with RSIWarehouse(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as wh:
            st = wh.store
            st.upsert_device("dev-p10-1", "primary", now_utc_ms=t0)
            st.upsert_device("dev-p10-other", "auxiliary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p10-1", "dev-p10-1", "test", "1.0", t0)
            st.ensure_ingest_batch("b-p10-other", "dev-p10-other", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p10-1",
                "pi_session",
                "pi-p10-1.jsonl",
                _sha256("fl-p10-1"),
                "rsi-source://dev-p10-1/pi_session/pi-p10-1.jsonl",
                "b-p10-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            st.upsert_session(
                "dev-p10-1",
                "pi",
                "sess-p10-1",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-p10-1"),
                "b-p10-1",
            )
            draft = {
                "schemaVersion": "rsi-spec/v1",
                "draftId": "draft-p10-1",
                "evalKind": "skill_edit_review",
                "deviceId": "dev-p10-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "sourceObservationIds": ["obs-p10-1"],
                "userIntent": "Review skill edit",
                "assembledAtUtcMs": t0,
                "dossier": {
                    "schemaVersion": "rsi-spec/v1",
                    "dossierId": "dossier-p10-1",
                    "userIntent": "Review skill edit",
                    "sessionKey": {
                        "deviceId": "dev-p10-1",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p10-1",
                    },
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "startedAtUtcMs": t0,
                    "endedAtUtcMs": t0 + 100,
                    "turnCount": 1,
                    "isBareChat": False,
                    "toolSummary": {
                        "totalCalls": 0,
                        "errorCalls": 0,
                    },
                    "skillExposures": [],
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p10-1",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("ptr-p10-1"),
                            "pointerUri": "rsi-source://dev-p10-1/pi_session/pi-p10-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
                "artifacts": {
                    "diff": "--- a\n+++ b\n",
                    "verifyOutput": "OK",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p10-1",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("ptr-p10-1"),
                            "pointerUri": "rsi-source://dev-p10-1/pi_session/pi-p10-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
            }

            # (a) Hand-built unpromoted JSON without valid proof -> PermissionError
            hand_built = json.dumps(
                {
                    "bundleId": "bundle-forged",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p10-1",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "scorable": True,
                    "assembledAtUtcMs": t0,
                }
            )
            with self.assertRaises(PermissionError):
                st.record_evidence_bundle(hand_built, "b-p10-1", promotion_proof=None)
            with self.assertRaises(PermissionError):
                st.record_evidence_bundle(hand_built, "b-p10-1", promotion_proof={"forged": True})

            # Also fails closed when no verifier is configured on store
            bundle_json, bundle_proof = _promote_draft_with_guard(
                guard, draft, bundle_id="bundle-p10-toctou"
            )
            st.set_promotion_verifier(None)
            with self.assertRaises(PermissionError):
                st.record_evidence_bundle(bundle_json, "b-p10-1", promotion_proof=bundle_proof)
            st.set_promotion_verifier(_verify_promoted_bundle_proof)

            # Cross-device batch owner rejected
            with self.assertRaisesRegex(ValueError, "does not match ingest_batch_id"):
                st.record_evidence_bundle(
                    bundle_json, "b-p10-other", promotion_proof=bundle_proof
                )

            # (b) Quarantine source session AFTER promote_draft() and BEFORE record_evidence_bundle()
            st.upsert_session(
                "dev-p10-1",
                "pi",
                "sess-p10-1",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-p10-1"),
                "b-p10-1",
            )
            with self.assertRaisesRegex(ValueError, "Source session classification no longer matches"):
                st.record_evidence_bundle(
                    bundle_json, "b-p10-1", promotion_proof=bundle_proof
                )

            # Bundle MUST NOT exist in dwd_evidence_bundle or L2
            self.assertEqual(
                st._conn.execute(
                    "SELECT COUNT(*) FROM dwd_evidence_bundle WHERE evidence_bundle_id = ?",
                    ("bundle-p10-toctou",),
                ).fetchone()[0],
                0,
            )

    def test_p1_pass10_revoked_bundle_excludes_null_session_judgement_from_meta_health_grey_zone_and_l2(self) -> None:
        """Pass 10 P1-2: A fact_scorer_judgement with session_sk=NULL referencing a bundle from
        session S MUST be excluded from v_ads_rsi_meta_health, v_ads_jev_grey_zone_queue, AND L2
        when session S is quarantined (revoking the bundle)."""
        t0 = 1712000000000
        guard = PrivacyGuard()
        with RSIWarehouse(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as wh:
            st = wh.store
            st.upsert_device("dev-p10-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p10-2", "dev-p10-2", "test", "1.0", t0, status="committed")
            st._conn.execute(
                "UPDATE ods_ingest_batch SET finished_at_utc_ms = ? WHERE batch_id = 'b-p10-2'",
                (t0 + 1000,),
            )
            st.set_warehouse_clock(t0 + 1000, "2024-04-02")
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p10-2",
                "pi_session",
                "pi-p10-2.jsonl",
                _sha256("fl-p10-2"),
                "rsi-source://dev-p10-2/pi_session/pi-p10-2.jsonl",
                "b-p10-2",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            st.upsert_session(
                "dev-p10-2",
                "pi",
                "sess-p10-2",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_id,
                _sha256("evidence-bytes-ref-p10-2"),
                "b-p10-2",
                byte_offset_start=0,
                byte_offset_end=64,
            )
            bundle_json, bundle_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p10-2",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p10-2",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p10-2"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0,
                    "dossier": {
                        "schemaVersion": "rsi-spec/v1",
                        "dossierId": "dossier-p10-2",
                        "userIntent": "Review skill edit",
                        "sessionKey": {
                            "deviceId": "dev-p10-2",
                            "agentHost": "pi",
                            "externalSessionId": "sess-p10-2",
                        },
                        "privacyTier": "public",
                        "scopeId": "global_public",
                        "startedAtUtcMs": t0,
                        "endedAtUtcMs": t0 + 100,
                        "turnCount": 1,
                        "isBareChat": False,
                        "toolSummary": {
                            "totalCalls": 0,
                            "errorCalls": 0,
                        },
                        "skillExposures": [],
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p10-2",
                                "sourceGenerationId": str(gen_id),
                                "contentSha256": _sha256("sess-p10-2"),
                                "pointerUri": "rsi-source://dev-p10-2/pi_session/pi-p10-2.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p10-2",
                                "sourceGenerationId": str(gen_id),
                                "contentSha256": _sha256("sess-p10-2"),
                                "pointerUri": "rsi-source://dev-p10-2/pi_session/pi-p10-2.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                },
                bundle_id="bundle-p10-2",
            )
            st.record_evidence_bundle(
                bundle_json,
                "b-p10-2",
                promotion_proof=bundle_proof,
            )
            # Record a grey-zone L15_jev judgement with session_sk = NULL referencing bundle-p10-2
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, judge_tier,
                    jev_request_id, jev_confidence, jev_margin, jev_band, jev_fingerprint_sha256,
                    verdict, label, score, passed, evidence_complete,
                    evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, source_generation_id, byte_offset_start,
                    byte_offset_end, excerpt_sha256, ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "j-p10-null-sess",
                    "scorer-jev",
                    "triage",
                    "public",
                    "global_public",
                    "dev-p10-2",
                    mh_sk,
                    "L15_jev",
                    "req-p10-2",
                    0.55,
                    0.05,
                    "grey_zone",
                    _sha256("fp-p10-2"),
                    "scored",
                    "grey",
                    0.55,
                    0,
                    1,
                    "bundle-p10-2",
                    t0,
                    t0,
                    "2024-04-02",
                    gen_id,
                    0,
                    32,
                    _sha256("j-p10-null-sess"),
                    "b-p10-2",
                ),
            )
            # Pre-quarantine: visible in meta_health, grey_zone_queue, and L2
            pub_filters = {"privacy_tier": "public", "scope_id": "global_public"}
            self.assertEqual(
                len(wh.run_query("v_ads_rsi_meta_health", level="L1", filters=pub_filters)["rows"]),
                1,
            )
            self.assertEqual(
                len(wh.run_query("v_ads_jev_grey_zone_queue", level="L1", filters=pub_filters)["rows"]),
                1,
            )
            pre_l2 = wh.run_query("v_ads_jev_grey_zone_queue", level="L2", filters=pub_filters)
            self.assertGreater(len(pre_l2["raw_pointers"]), 0)

            # Quarantine session S -> revokes dwd_evidence_bundle (is_revoked=1)
            st.upsert_session(
                "dev-p10-2",
                "pi",
                "sess-p10-2",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_id,
                _sha256("sess-p10-2"),
                "b-p10-2",
            )
            self.assertEqual(
                st._conn.execute(
                    "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'bundle-p10-2'"
                ).fetchone()[0],
                1,
            )
            # Post-quarantine: session_sk=NULL judgement MUST be excluded from BOTH views AND L2!
            self.assertEqual(
                wh.run_query("v_ads_rsi_meta_health", level="L1", filters=pub_filters)["rows"],
                [],
            )
            self.assertEqual(
                wh.run_query("v_ads_jev_grey_zone_queue", level="L1", filters=pub_filters)["rows"],
                [],
            )
            post_l2 = wh.run_query("v_ads_jev_grey_zone_queue", level="L2", filters=pub_filters)
            self.assertEqual(post_l2["rows"], [])
            self.assertEqual(post_l2["raw_pointers"], [])

    def test_p1_pass10_collector_replay_retains_sticky_falcon_quarantine_and_commits_sibling_downgrade(self) -> None:
        """Pass 10 P1-3: Poll 1 has duplicate q-1 (quarantined) + clean public q-2;
        Poll 2 resolves duplicate q-1 (collector emits src:q-1 public) while q-2 turns ambiguous (quarantined).
        Collector ingest commits cleanly, q-1 STAYS quarantined, AND q-2 IS downgraded to work/work_quarantine."""
        t0 = 1_775_800_000_000
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "falcon_replay.sqlite"
            conn = sqlite3.connect(db)
            try:
                conn.executescript(
                    """
                    CREATE TABLE sources (id TEXT, name TEXT);
                    CREATE TABLE requests (id TEXT, source_id TEXT, created_at TEXT);
                    CREATE TABLE questions (
                        id TEXT,
                        request_id TEXT,
                        question_type TEXT,
                        result_label TEXT,
                        confidence REAL,
                        margin REAL,
                        created_at TEXT
                    );
                    CREATE TABLE reviews (question_id TEXT, status TEXT, override_label TEXT, reviewed_at TEXT);
                    """
                )
                conn.execute("INSERT INTO sources VALUES ('s-pub', 'pub-skill')")
                conn.execute("INSERT INTO requests VALUES ('req-1', 's-pub', '2026-04-10T08:00:00Z')")
                conn.execute("INSERT INTO requests VALUES ('req-2', 's-pub', '2026-04-10T08:00:00Z')")
                # Poll 1: duplicate q-1 (quarantined) + clean public q-2
                conn.execute(
                    "INSERT INTO questions VALUES ('q-1', 'req-1', 'choice', 'yes', 0.9, 0.5, '2026-04-10T08:00:01Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-1', 'req-1', 'choice', 'no', 0.85, 0.4, '2026-04-10T08:00:02Z')"
                )
                conn.execute(
                    "INSERT INTO questions VALUES ('q-2', 'req-2', 'choice', 'yes', 0.9, 0.5, '2026-04-10T08:00:03Z')"
                )
                conn.commit()
            finally:
                conn.close()

            collector = FalconJevCollector(known_public_skills=frozenset({"pub-skill"}))
            with RSIWarehouse(":memory:") as wh:
                out1 = collector.collect(db, device_id="dev-p10-3", now_utc_ms=t0)
                wh.ingest(out1)

                # Confirm Poll 1 state: q-1 quarantined, q-2 public
                q2_pre = wh.store._conn.execute(
                    "SELECT privacy_tier, scope_id FROM fact_jev_observation WHERE question_id = 'src:q-2'"
                ).fetchone()
                self.assertEqual((q2_pre["privacy_tier"], q2_pre["scope_id"]), ("public", "global_public"))

                # Poll 2: resolve duplicate q-1 (delete 1 copy -> collector emits src:q-1 public)
                # AND make q-2 ambiguous (duplicate q-2 -> collector emits quarantined q-2)
                conn = sqlite3.connect(db)
                try:
                    conn.execute(
                        "DELETE FROM questions WHERE id = 'q-1' AND result_label = 'no'"
                    )
                    conn.execute(
                        "INSERT INTO questions VALUES ('q-2', 'req-2', 'choice', 'no', 0.85, 0.4, '2026-04-10T08:00:04Z')"
                    )
                    conn.commit()
                finally:
                    conn.close()

                out2 = collector.collect(db, device_id="dev-p10-3", now_utc_ms=t0 + 1000)
                # Collector replay MUST commit cleanly without rolling back q-2's downgrade!
                wh.ingest(out2)

                # q-1 MUST stay quarantined (zero public rows for src:q-1)
                q1_rows = wh.store._conn.execute(
                    """
                    SELECT privacy_tier, scope_id
                    FROM fact_jev_observation
                    WHERE question_id = 'src:q-1' OR source_question_key = 'src:q-1'
                    """
                ).fetchall()
                self.assertGreaterEqual(len(q1_rows), 2)
                for r in q1_rows:
                    self.assertEqual((r["privacy_tier"], r["scope_id"]), ("work", "work_quarantine"))

                # q-2 MUST be downgraded to work/work_quarantine
                q2_rows = wh.store._conn.execute(
                    """
                    SELECT privacy_tier, scope_id
                    FROM fact_jev_observation
                    WHERE question_id = 'src:q-2' OR source_question_key = 'src:q-2'
                    """
                ).fetchall()
                self.assertGreaterEqual(len(q2_rows), 2)
                for r in q2_rows:
                    self.assertEqual((r["privacy_tier"], r["scope_id"]), ("work", "work_quarantine"))

                # Explicit structured ingest(dict) attempting to spoof _collector_replay=True MUST still reject!
                with self.assertRaises(ValueError):
                    wh.ingest(
                        {
                            "_collector_replay": True,
                            "batch_id": "b-spoof-replay",
                            "device_id": "dev-p10-3",
                            "started_at_utc_ms": t0 + 2000,
                            "finished_at_utc_ms": t0 + 2100,
                            "source_generations": [
                                {
                                    "device_id": "dev-p10-3",
                                    "source_kind": "falcon_jev",
                                    "source_natural_key": "falcon_replay.sqlite",
                                    "first_line_sha256": _sha256("fl-spoof"),
                                    "pointer_uri": "rsi-source://dev-p10-3/falcon_jev/falcon_replay.sqlite",
                                    "generation_token": "gen-spoof",
                                }
                            ],
                            "jev_observations": [
                                {
                                    "device_id": "dev-p10-3",
                                    "jev_request_id": "src:req-1",
                                    "question_id": "src:q-1",
                                    "source_name": "falcon",
                                    "skill_slug": "pub-skill",
                                    "privacy_tier": "public",
                                    "scope_id": "global_public",
                                    "jev_fingerprint_sha256": _sha256("fp-spoof"),
                                    "question_type": "choice",
                                    "jev_band": "grey_zone",
                                    "occurred_at_utc_ms": t0 + 2000,
                                    "source_kind": "falcon_jev",
                                    "source_natural_key": "falcon_replay.sqlite",
                                    "generation_token": "gen-spoof",
                                }
                            ],
                        }
                    )

    def test_p1_pass10_shadow_label_device_ownership_enforced_in_preflight_and_sql_trigger(self) -> None:
        """Pass 10 P1-4: Cross-device shadow_label_event (device A batch labeling device B's
        shadow evaluation) MUST fail closed in BOTH warehouse.ingest() preflight (with ZERO writes)
        AND direct SQL INSERT via trigger."""
        t0 = 1712000000000
        rule_sha = _sha256("rule-p10-4-v1")
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-b", "auxiliary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-dev-b", "dev-b", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_b = st.register_source_generation(
                "dev-b",
                "pi_session",
                "pi-b.jsonl",
                _sha256("fl-p10-4-b"),
                "rsi-source://dev-b/pi_session/pi-b.jsonl",
                "b-dev-b",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_b_sk = st.upsert_session(
                "dev-b",
                "pi",
                "sess-b",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_b,
                _sha256("sess-b"),
                "b-dev-b",
            )
            st.upsert_rule(
                "rule-p10-4",
                "triage",
                "soft_guideline",
                "public",
                "global_public",
                introduced_at_utc_ms=t0,
            )
            st.record_shadow_trial(
                "trial-p10-4",
                "rule-p10-4",
                rule_sha,
                "public",
                "global_public",
                t0,
                "b-dev-b",
            )
            se_b_sk = st.record_shadow_evaluation(
                "se-b-1",
                "rule-p10-4",
                rule_sha,
                "trial-p10-4",
                "public",
                "global_public",
                sess_b_sk,
                1,
                t0 + 10,
                "b-dev-b",
            )

            # 1. warehouse.ingest() preflight rejects all 3 reference forms with ZERO rows written
            for idx, sle_ref in enumerate(
                (
                    {"shadow_eval_sk": se_b_sk},
                    {
                        "rule_id": "rule-p10-4",
                        "rule_version_sha256": rule_sha,
                        "trial_id": "trial-p10-4",
                        "shadow_eval_natural_id": "se-b-1",
                    },
                    {"shadow_eval_natural_id": "se-b-1"},
                )
            ):
                with self.assertRaisesRegex(ValueError, "Mixed-device structured batch rejected"):
                    wh.ingest(
                        {
                            "batch_id": f"b-dev-a-lbl-{idx}",
                            "device_id": "dev-a",
                            "started_at_utc_ms": t0 + 100,
                            "finished_at_utc_ms": t0 + 200,
                            "shadow_label_events": [
                                {
                                    **sle_ref,
                                    "recorded_at_utc_ms": t0 + 150,
                                    "confirmed_true_positive": 1,
                                }
                            ],
                        }
                    )

            # Verify ZERO writes occurred for dev-a during preflight rejections
            self.assertEqual(
                st._conn.execute(
                    "SELECT COUNT(*) FROM dim_device WHERE device_id = 'dev-a'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                st._conn.execute("SELECT COUNT(*) FROM fact_shadow_label_event").fetchone()[0],
                0,
            )

            # 2. Direct SQL INSERT of device-A batch label onto device-B's shadow evaluation fails closed
            st.upsert_device("dev-a", "primary", now_utc_ms=t0 + 100)
            st.ensure_ingest_batch("b-dev-a-direct", "dev-a", "test", "1.0", t0 + 100)
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_shadow_label_event (
                        shadow_eval_sk, label_seq, confirmed_true_positive,
                        confirmed_false_positive, missed_signal_flagged,
                        recorded_at_utc_ms, ingest_batch_id
                    ) VALUES (?, 1, 1, NULL, 0, ?, 'b-dev-a-direct')
                    """,
                    (se_b_sk, t0 + 150),
                )
            self.assertEqual(
                st._conn.execute("SELECT COUNT(*) FROM fact_shadow_label_event").fetchone()[0],
                0,
            )

    def test_p1_pass11_single_session_bundle_pointer_lineage_and_generation_revocation(self) -> None:
        """Pass 11 P1-1: Single-session bundle rejects cross-session pointers in artifacts.rawPointers
        (both before and after session B quarantine), while valid single-session bundles register
        and revoke cleanly (including belt-and-suspenders generation-based revocation)."""
        t0 = 1713000000000
        guard = PrivacyGuard()
        with RSIWarehouse(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as wh:
            st = wh.store
            st.upsert_device("dev-p11-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p11-1", "dev-p11-1", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)

            gen_a = st.register_source_generation(
                "dev-p11-1",
                "pi_session",
                "pi-p11-a.jsonl",
                _sha256("fl-p11-a"),
                "rsi-source://dev-p11-1/pi_session/pi-p11-a.jsonl",
                "b-p11-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            gen_b = st.register_source_generation(
                "dev-p11-1",
                "pi_session",
                "pi-p11-b.jsonl",
                _sha256("fl-p11-b"),
                "rsi-source://dev-p11-1/pi_session/pi-p11-b.jsonl",
                "b-p11-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            st.upsert_session(
                "dev-p11-1",
                "pi",
                "sess-p11-a",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_a,
                _sha256("evidence-bytes-ref-p11-a"),
                "b-p11-1",
                byte_offset_start=0,
                byte_offset_end=64,
            )
            st.upsert_session(
                "dev-p11-1",
                "pi",
                "sess-p11-b",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_b,
                _sha256("sess-p11-b"),
                "b-p11-1",
            )

            # (a) Cross-session bundle: dossier is session A, with pointer to session B's generation
            # included in both dossier.rawPointers and artifacts.rawPointers (passes stateless Guard,
            # MUST be rejected by store.record_evidence_bundle against live session lineage!)
            cross_draft = {
                "schemaVersion": "rsi-spec/v1",
                "draftId": "draft-p11-cross",
                "evalKind": "skill_edit_review",
                "deviceId": "dev-p11-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "sourceObservationIds": ["obs-p11-cross"],
                "userIntent": "Review skill edit",
                "assembledAtUtcMs": t0,
                "dossier": {
                    "schemaVersion": "rsi-spec/v1",
                    "dossierId": "dossier-p11-a",
                    "userIntent": "Review skill edit",
                    "sessionKey": {
                        "deviceId": "dev-p11-1",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p11-a",
                    },
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "startedAtUtcMs": t0,
                    "endedAtUtcMs": t0 + 100,
                    "turnCount": 1,
                    "isBareChat": False,
                    "toolSummary": {"totalCalls": 0, "errorCalls": 0},
                    "skillExposures": [],
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p11-a",
                            "sourceGenerationId": str(gen_a),
                            "contentSha256": _sha256("sess-p11-a"),
                            "pointerUri": "rsi-source://dev-p11-1/pi_session/pi-p11-a.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        },
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p11-b",
                            "sourceGenerationId": str(gen_b),
                            "contentSha256": _sha256("ptr-p11-b"),
                            "pointerUri": "rsi-source://dev-p11-1/pi_session/pi-p11-b.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        },
                    ],
                },
                "artifacts": {
                    "diff": "--- a\n+++ b\n",
                    "verifyOutput": "OK",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p11-b",
                            "sourceGenerationId": str(gen_b),
                            "contentSha256": _sha256("ptr-p11-b"),
                            "pointerUri": "rsi-source://dev-p11-1/pi_session/pi-p11-b.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
            }
            cross_json, cross_proof = _promote_draft_with_guard(
                guard, cross_draft, bundle_id="bundle-p11-cross"
            )
            with self.assertRaisesRegex(
                ValueError, "Cross-session pointer rejected in single-session evidence bundle"
            ):
                st.record_evidence_bundle(cross_json, "b-p11-1", promotion_proof=cross_proof)

            # Quarantine session B -> cross-session bundle AND session-less bundle referencing gen_b both rejected
            st.upsert_session(
                "dev-p11-1",
                "pi",
                "sess-p11-b",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_b,
                _sha256("sess-p11-b"),
                "b-p11-1",
            )
            with self.assertRaisesRegex(
                ValueError, "Cross-session pointer rejected in single-session evidence bundle"
            ):
                st.record_evidence_bundle(cross_json, "b-p11-1", promotion_proof=cross_proof)

            sessless_b_json, sessless_b_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p11-b-sessless",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p11-1",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p11-b"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0,
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p11-b-only",
                                "sourceGenerationId": str(gen_b),
                                "contentSha256": _sha256("ptr-p11-b"),
                                "pointerUri": "rsi-source://dev-p11-1/pi_session/pi-p11-b.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                },
                bundle_id="bundle-p11-b-sessless",
            )
            with self.assertRaisesRegex(ValueError, "shared with a quarantined session"):
                st.record_evidence_bundle(
                    sessless_b_json, "b-p11-1", promotion_proof=sessless_b_proof
                )

            # (b) Valid single-session bundle (all pointers belong to session A) registers & revokes cleanly
            clean_a_draft = {
                **cross_draft,
                "draftId": "draft-p11-clean-a",
                "dossier": {
                    **cross_draft["dossier"],
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p11-a",
                            "sourceGenerationId": str(gen_a),
                            "contentSha256": _sha256("sess-p11-a"),
                            "pointerUri": "rsi-source://dev-p11-1/pi_session/pi-p11-a.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
                "artifacts": {
                    "diff": "--- a\n+++ b\n",
                    "verifyOutput": "OK",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p11-a",
                            "sourceGenerationId": str(gen_a),
                            "contentSha256": _sha256("sess-p11-a"),
                            "pointerUri": "rsi-source://dev-p11-1/pi_session/pi-p11-a.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
            }
            clean_a_json, clean_a_proof = _promote_draft_with_guard(
                guard, clean_a_draft, bundle_id="bundle-p11-clean-a"
            )
            st.record_evidence_bundle(clean_a_json, "b-p11-1", promotion_proof=clean_a_proof)

            # Also register a session-less bundle referencing gen_a (tests belt-and-suspenders revocation)
            sessless_a_json, sessless_a_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p11-a-sessless",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p11-1",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p11-a"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0,
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p11-a-only",
                                "sourceGenerationId": str(gen_a),
                                "contentSha256": _sha256("ptr-p11-a"),
                                "pointerUri": "rsi-source://dev-p11-1/pi_session/pi-p11-a.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                },
                bundle_id="bundle-p11-a-sessless",
            )
            st.record_evidence_bundle(
                sessless_a_json, "b-p11-1", promotion_proof=sessless_a_proof
            )

            # Quarantine session A -> BOTH bundles revoked atomically
            st.upsert_session(
                "dev-p11-1",
                "pi",
                "sess-p11-a",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen_a,
                _sha256("sess-p11-a"),
                "b-p11-1",
            )
            revoked_rows = dict(
                st._conn.execute(
                    """
                    SELECT evidence_bundle_id, is_revoked
                    FROM dwd_evidence_bundle
                    WHERE evidence_bundle_id IN ('bundle-p11-clean-a', 'bundle-p11-a-sessless')
                    """
                ).fetchall()
            )
            self.assertEqual(revoked_rows, {"bundle-p11-clean-a": 1, "bundle-p11-a-sessless": 1})

    def test_p1_pass11_shadow_eval_batch_device_match_and_batch_device_immutable(self) -> None:
        """Pass 11 P1-2: fact_shadow_evaluation rejects attaching device B's session to a device-A
        ingest batch (sqlite3.IntegrityError), and ods_ingest_batch.device_id is immutable."""
        t0 = 1713100000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p11-a", "primary", now_utc_ms=t0)
            st.upsert_device("dev-p11-b", "auxiliary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p11-a", "dev-p11-a", "test", "1.0", t0)
            st.ensure_ingest_batch("b-p11-b", "dev-p11-b", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_b = st.register_source_generation(
                "dev-p11-b",
                "pi_session",
                "pi-p11-dev-b.jsonl",
                _sha256("fl-p11-dev-b"),
                "rsi-source://dev-p11-b/pi_session/pi-p11-dev-b.jsonl",
                "b-p11-b",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_b_sk = st.upsert_session(
                "dev-p11-b",
                "pi",
                "sess-p11-dev-b",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_b,
                _sha256("sess-p11-dev-b"),
                "b-p11-b",
            )
            rule_sha = _sha256("rule-p11-2")
            st.upsert_rule(
                "rule-p11-2",
                "triage",
                "soft_guideline",
                "public",
                "global_public",
                introduced_at_utc_ms=t0,
            )
            st.record_shadow_trial(
                "trial-p11-2",
                "rule-p11-2",
                rule_sha,
                "public",
                "global_public",
                t0,
                "b-p11-b",
            )

            # 1. Attaching device B's public session to device-A batch MUST fail with IntegrityError
            with self.assertRaisesRegex(
                sqlite3.IntegrityError,
                "fact_shadow_evaluation batch device_id must match fact_session.device_id",
            ):
                st.record_shadow_evaluation(
                    "se-p11-cross-dev",
                    "rule-p11-2",
                    rule_sha,
                    "trial-p11-2",
                    "public",
                    "global_public",
                    sess_b_sk,
                    1,
                    t0 + 10,
                    "b-p11-a",
                )
            self.assertEqual(
                st._conn.execute("SELECT COUNT(*) FROM fact_shadow_evaluation").fetchone()[0],
                0,
            )

            # 2. Direct SQL UPDATE of ods_ingest_batch.device_id MUST fail with IntegrityError
            with self.assertRaisesRegex(
                sqlite3.IntegrityError, "ods_ingest_batch.device_id is immutable"
            ):
                st._conn.execute(
                    "UPDATE ods_ingest_batch SET device_id = 'dev-p11-b' WHERE batch_id = 'b-p11-a'"
                )

    def test_p1_pass12_canonical_gen_id_and_immediate_revocation_on_quarantined_gen_association(self) -> None:
        """Pass 12 P1-1: Non-canonical '001' generation IDs are rejected fail-closed at
        record_evidence_bundle, and ANY quarantined-session generation association (brand-new
        work_quarantine insert, generation change, tool_event, skill_exposure) immediately
        revokes existing public bundles referencing that generation."""
        t0 = 1713200000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            guard = PrivacyGuard()
            st.set_promotion_verifier(_verify_promoted_bundle_proof)
            st.upsert_device("dev-p12-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p12-1", "dev-p12-1", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen1 = st.register_source_generation(
                "dev-p12-1",
                "pi_session",
                "pi-p12-g1.jsonl",
                _sha256("fl-p12-g1"),
                "rsi-source://dev-p12-1/pi_session/pi-p12-g1.jsonl",
                "b-p12-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            gen2 = st.register_source_generation(
                "dev-p12-1",
                "pi_session",
                "pi-p12-g2.jsonl",
                _sha256("fl-p12-g2"),
                "rsi-source://dev-p12-1/pi_session/pi-p12-g2.jsonl",
                "b-p12-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            gen3 = st.register_source_generation(
                "dev-p12-1",
                "pi_session",
                "pi-p12-g3.jsonl",
                _sha256("fl-p12-g3"),
                "rsi-source://dev-p12-1/pi_session/pi-p12-g3.jsonl",
                "b-p12-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            gen4 = st.register_source_generation(
                "dev-p12-1",
                "pi_session",
                "pi-p12-g4.jsonl",
                _sha256("fl-p12-g4"),
                "rsi-source://dev-p12-1/pi_session/pi-p12-g4.jsonl",
                "b-p12-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            st.upsert_session(
                "dev-p12-1",
                "pi",
                "sess-p12-pub",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen1,
                _sha256("sess-p12-pub"),
                "b-p12-1",
                byte_offset_start=0,
                byte_offset_end=64,
            )

            # (a) Non-canonical leading-zero generation ID '001' MUST be rejected fail-closed
            padded_gid = f"00{gen1}"
            non_canon_sess_draft = {
                "schemaVersion": "rsi-spec/v1",
                "draftId": "draft-p12-noncanon-sess",
                "evalKind": "skill_edit_review",
                "deviceId": "dev-p12-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "sourceObservationIds": ["obs-p12-1"],
                "userIntent": "Review skill edit",
                "assembledAtUtcMs": t0,
                "dossier": {
                    "schemaVersion": "rsi-spec/v1",
                    "dossierId": "dossier-p12-1",
                    "userIntent": "Review skill edit",
                    "sessionKey": {
                        "deviceId": "dev-p12-1",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p12-pub",
                    },
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "startedAtUtcMs": t0,
                    "endedAtUtcMs": t0 + 100,
                    "turnCount": 1,
                    "isBareChat": False,
                    "toolSummary": {"totalCalls": 0, "errorCalls": 0},
                    "skillExposures": [],
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p12-noncanon",
                            "sourceGenerationId": padded_gid,
                            "contentSha256": _sha256("sess-p12-pub"),
                            "pointerUri": "rsi-source://dev-p12-1/pi_session/pi-p12-g1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ],
                },
                "artifacts": {"diff": "--- a\n+++ b\n", "verifyOutput": "OK", "rawPointers": []},
            }
            nc_json, nc_proof = _promote_draft_with_guard(
                guard, non_canon_sess_draft, bundle_id="bundle-p12-nc-sess"
            )
            with self.assertRaises(ValueError):
                st.record_evidence_bundle(nc_json, "b-p12-1", promotion_proof=nc_proof)

            # Session-less bundle with non-canonical '001' MUST also be rejected fail-closed
            nc_sessless_json, nc_sessless_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p12-noncanon-sessless",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p12-1",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p12-1b"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0,
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p12-noncanon-sl",
                                "sourceGenerationId": padded_gid,
                                "contentSha256": _sha256("sess-p12-pub"),
                                "pointerUri": "rsi-source://dev-p12-1/pi_session/pi-p12-g1.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                },
                bundle_id="bundle-p12-nc-sl",
            )
            with self.assertRaisesRegex(ValueError, "non-canonical sourceGenerationId"):
                st.record_evidence_bundle(nc_sessless_json, "b-p12-1", promotion_proof=nc_sessless_proof)

            # (b) Register public bundles referencing gen1, gen2, gen3, gen4
            for bid, gid, uri in (
                ("bundle-p12-g1", gen1, "rsi-source://dev-p12-1/pi_session/pi-p12-g1.jsonl"),
                ("bundle-p12-g2", gen2, "rsi-source://dev-p12-1/pi_session/pi-p12-g2.jsonl"),
                ("bundle-p12-g3", gen3, "rsi-source://dev-p12-1/pi_session/pi-p12-g3.jsonl"),
                ("bundle-p12-g4", gen4, "rsi-source://dev-p12-1/pi_session/pi-p12-g4.jsonl"),
            ):
                b_json, b_proof = _promote_draft_with_guard(
                    guard,
                    {
                        "schemaVersion": "rsi-spec/v1",
                        "draftId": f"draft-{bid}",
                        "evalKind": "skill_edit_review",
                        "deviceId": "dev-p12-1",
                        "privacyTier": "public",
                        "scopeId": "global_public",
                        "sourceObservationIds": [f"obs-{bid}"],
                        "userIntent": "Review skill edit",
                        "assembledAtUtcMs": t0,
                        "artifacts": {
                            "diff": "--- a\n+++ b\n",
                            "verifyOutput": "OK",
                            "rawPointers": [
                                {
                                    "kind": "raw_pointer",
                                    "refId": f"ref-{bid}",
                                    "sourceGenerationId": str(gid),
                                    "contentSha256": _sha256(bid),
                                    "pointerUri": uri,
                                    "byteStart": 0,
                                    "byteEnd": 64,
                                }
                            ],
                        },
                    },
                    bundle_id=bid,
                )
                st.record_evidence_bundle(b_json, "b-p12-1", promotion_proof=b_proof)

            # Brand-new work_quarantine session inserted directly on gen1 -> bundle-p12-g1 revoked immediately!
            q_sk = st.upsert_session(
                "dev-p12-1",
                "pi",
                "sess-p12-quar-new",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen1,
                _sha256("sess-p12-quar-new"),
                "b-p12-1",
            )
            self.assertEqual(
                st._conn.execute(
                    "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'bundle-p12-g1'"
                ).fetchone()[0],
                1,
            )

            # Updating already-quarantined session to gen2 -> bundle-p12-g2 revoked immediately!
            st.upsert_session(
                "dev-p12-1",
                "pi",
                "sess-p12-quar-new",
                "work",
                "work_quarantine",
                mh_sk,
                t0,
                gen2,
                _sha256("sess-p12-quar-new-g2"),
                "b-p12-1",
            )
            self.assertEqual(
                st._conn.execute(
                    "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'bundle-p12-g2'"
                ).fetchone()[0],
                1,
            )

            # Quarantined session upsert_tool_event on gen3 -> bundle-p12-g3 revoked immediately!
            st.upsert_tool_event(
                q_sk,
                "dev-p12-1",
                "pi",
                "tc-p12-q3",
                t0 + 10,
                "bash",
                gen3,
                _sha256("tc-p12-q3"),
                "b-p12-1",
            )
            self.assertEqual(
                st._conn.execute(
                    "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'bundle-p12-g3'"
                ).fetchone()[0],
                1,
            )

            # Quarantined session upsert_skill_exposure on gen4 -> bundle-p12-g4 revoked immediately!
            st.upsert_skill_exposure(
                q_sk,
                "dev-p12-1",
                "pi",
                "exp-p12-q4",
                "skill-p12",
                "work",
                "work_quarantine",
                mh_sk,
                "skill_md",
                t0 + 20,
                gen4,
                _sha256("exp-p12-q4"),
                "b-p12-1",
            )
            self.assertEqual(
                st._conn.execute(
                    "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'bundle-p12-g4'"
                ).fetchone()[0],
                1,
            )

    def test_p1_pass12_session_owned_slice_verification_on_shared_generation(self) -> None:
        """Pass 12 P1-2: Two same-scope sessions A and B sharing generation G have distinct
        byte slices; session A's bundle citing session B's slice is REJECTED fail-closed."""
        t0 = 1713200000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            guard = PrivacyGuard()
            st.set_promotion_verifier(_verify_promoted_bundle_proof)
            st.upsert_device("dev-p12-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p12-2", "dev-p12-2", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            shared_gen = st.register_source_generation(
                "dev-p12-2",
                "pi_session",
                "shared-gen.jsonl",
                _sha256("fl-shared-gen"),
                "rsi-source://dev-p12-2/pi_session/shared-gen.jsonl",
                "b-p12-2",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sha_a = _sha256("evidence-bytes-ref-a-owned")
            sha_b = _sha256("evidence-bytes-ref-b-stolen")
            st.upsert_session(
                "dev-p12-2",
                "pi",
                "sess-p12-a",
                "public",
                "global_public",
                mh_sk,
                t0,
                shared_gen,
                sha_a,
                "b-p12-2",
                byte_offset_start=0,
                byte_offset_end=64,
            )
            st.upsert_session(
                "dev-p12-2",
                "pi",
                "sess-p12-b",
                "public",
                "global_public",
                mh_sk,
                t0 + 10,
                shared_gen,
                sha_b,
                "b-p12-2",
                byte_offset_start=64,
                byte_offset_end=128,
            )

            def _make_draft(draft_id: str, ptr: dict[str, Any]) -> dict[str, Any]:
                return {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": draft_id,
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p12-2",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": [f"obs-{draft_id}"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0,
                    "dossier": {
                        "schemaVersion": "rsi-spec/v1",
                        "dossierId": f"dossier-{draft_id}",
                        "userIntent": "Review skill edit",
                        "sessionKey": {
                            "deviceId": "dev-p12-2",
                            "agentHost": "pi",
                            "externalSessionId": "sess-p12-a",
                        },
                        "privacyTier": "public",
                        "scopeId": "global_public",
                        "startedAtUtcMs": t0,
                        "endedAtUtcMs": t0 + 100,
                        "turnCount": 1,
                        "isBareChat": False,
                        "toolSummary": {"totalCalls": 0, "errorCalls": 0},
                        "skillExposures": [],
                        "rawPointers": [ptr],
                    },
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [ptr],
                    },
                }

            # Session A citing Session B's slice on shared generation MUST fail closed
            ptr_b = {
                "kind": "raw_pointer",
                "refId": "ref-b-stolen",
                "sourceGenerationId": str(shared_gen),
                "contentSha256": sha_b,
                "pointerUri": "rsi-source://dev-p12-2/pi_session/shared-gen.jsonl",
                "byteStart": 64,
                "byteEnd": 128,
            }
            bad_json, bad_proof = _promote_draft_with_guard(
                guard, _make_draft("draft-p12-stolen", ptr_b), bundle_id="bundle-p12-stolen"
            )
            with self.assertRaisesRegex(ValueError, "Pointer slice not owned by source session"):
                st.record_evidence_bundle(bad_json, "b-p12-2", promotion_proof=bad_proof)

            # Session A citing its own exact slice succeeds
            ptr_a = {
                "kind": "raw_pointer",
                "refId": "ref-a-owned",
                "sourceGenerationId": str(shared_gen),
                "contentSha256": sha_a,
                "pointerUri": "rsi-source://dev-p12-2/pi_session/shared-gen.jsonl",
                "byteStart": 0,
                "byteEnd": 64,
            }
            ok_json, ok_proof = _promote_draft_with_guard(
                guard, _make_draft("draft-p12-owned", ptr_a), bundle_id="bundle-p12-owned"
            )
            st.record_evidence_bundle(ok_json, "b-p12-2", promotion_proof=ok_proof)

    def test_p1_pass12_scorer_judgement_bundle_source_session_sk_enforced(self) -> None:
        """Pass 12 P1-3: A fact_scorer_judgement for session A citing session B's verified
        bundle raises sqlite3.IntegrityError."""
        t0 = 1713200000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            guard = PrivacyGuard()
            st.set_promotion_verifier(_verify_promoted_bundle_proof)
            st.upsert_device("dev-p12-3", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p12-3", "dev-p12-3", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_a = st.register_source_generation(
                "dev-p12-3",
                "pi_session",
                "p12-3-a.jsonl",
                _sha256("fl-p12-3-a"),
                "rsi-source://dev-p12-3/pi_session/p12-3-a.jsonl",
                "b-p12-3",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            gen_b = st.register_source_generation(
                "dev-p12-3",
                "pi_session",
                "p12-3-b.jsonl",
                _sha256("fl-p12-3-b"),
                "rsi-source://dev-p12-3/pi_session/p12-3-b.jsonl",
                "b-p12-3",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_a = st.upsert_session(
                "dev-p12-3",
                "pi",
                "sess-p12-3-a",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_a,
                _sha256("sess-p12-3-a"),
                "b-p12-3",
                byte_offset_start=0,
                byte_offset_end=64,
            )
            st.upsert_session(
                "dev-p12-3",
                "pi",
                "sess-p12-3-b",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_b,
                _sha256("evidence-bytes-ref-p12-3-b"),
                "b-p12-3",
                byte_offset_start=0,
                byte_offset_end=64,
            )
            b_json, b_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p12-3-b",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p12-3",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p12-3-b"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0,
                    "dossier": {
                        "schemaVersion": "rsi-spec/v1",
                        "dossierId": "dossier-p12-3-b",
                        "userIntent": "Review skill edit",
                        "sessionKey": {
                            "deviceId": "dev-p12-3",
                            "agentHost": "pi",
                            "externalSessionId": "sess-p12-3-b",
                        },
                        "privacyTier": "public",
                        "scopeId": "global_public",
                        "startedAtUtcMs": t0,
                        "endedAtUtcMs": t0 + 100,
                        "turnCount": 1,
                        "isBareChat": False,
                        "toolSummary": {"totalCalls": 0, "errorCalls": 0},
                        "skillExposures": [],
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p12-3-b",
                                "sourceGenerationId": str(gen_b),
                                "contentSha256": _sha256("sess-p12-3-b"),
                                "pointerUri": "rsi-source://dev-p12-3/pi_session/p12-3-b.jsonl",
                                "byteStart": 0,
                                "byteEnd": 64,
                            }
                        ],
                    },
                    "artifacts": {"diff": "--- a\n+++ b\n", "verifyOutput": "OK", "rawPointers": []},
                },
                bundle_id="bundle-p12-3-b",
            )
            st.record_evidence_bundle(b_json, "b-p12-3", promotion_proof=b_proof)

            # fact_scorer_judgement for session A citing session B's verified bundle MUST fail
            with self.assertRaisesRegex(
                sqlite3.IntegrityError,
                "fact_scorer_judgement session_sk must match dwd_evidence_bundle.source_session_sk",
            ):
                st._conn.execute(
                    """
                    INSERT INTO fact_scorer_judgement (
                        judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
                        session_sk, device_id, judge_model_harness_sk, judge_tier,
                        verdict, label, score, passed, evidence_complete,
                        evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                        event_date_cst, source_generation_id, byte_offset_start,
                        byte_offset_end, excerpt_sha256, ingest_batch_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "j-p12-3-cross",
                        "scorer-p12",
                        "skill-p12",
                        "public",
                        "global_public",
                        sess_a,
                        "dev-p12-3",
                        mh_sk,
                        "L1_deterministic",
                        "scored",
                        "pass",
                        1.0,
                        1,
                        1,
                        "bundle-p12-3-b",
                        t0 + 10,
                        t0 + 10,
                        "2024-04-15",
                        gen_a,
                        0,
                        64,
                        _sha256("j-p12-3-cross"),
                        "b-p12-3",
                    ),
                )

    def test_p1_pass12_shadow_eval_replay_conflict_rejected(self) -> None:
        """Pass 12 P1-4: Device A records (rule, ver, trial, eval-1) on session A;
        device B submitting the same natural key on session B raises ValueError."""
        t0 = 1713200000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p12-a", "primary", now_utc_ms=t0)
            st.upsert_device("dev-p12-b", "auxiliary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p12-a", "dev-p12-a", "test", "1.0", t0)
            st.ensure_ingest_batch("b-p12-b", "dev-p12-b", "test", "1.0", t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet", "h1", now_utc_ms=t0)
            gen_a = st.register_source_generation(
                "dev-p12-a",
                "pi_session",
                "p12-4-a.jsonl",
                _sha256("fl-p12-4-a"),
                "rsi-source://dev-p12-a/pi_session/p12-4-a.jsonl",
                "b-p12-a",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            gen_b = st.register_source_generation(
                "dev-p12-b",
                "pi_session",
                "p12-4-b.jsonl",
                _sha256("fl-p12-4-b"),
                "rsi-source://dev-p12-b/pi_session/p12-4-b.jsonl",
                "b-p12-b",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_a = st.upsert_session(
                "dev-p12-a",
                "pi",
                "sess-p12-4-a",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_a,
                _sha256("sess-p12-4-a"),
                "b-p12-a",
            )
            sess_b = st.upsert_session(
                "dev-p12-b",
                "pi",
                "sess-p12-4-b",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_b,
                _sha256("sess-p12-4-b"),
                "b-p12-b",
            )
            rule_sha = _sha256("rule-p12-4")
            st.upsert_rule(
                "rule-p12-4",
                "triage",
                "soft_guideline",
                "public",
                "global_public",
                introduced_at_utc_ms=t0,
            )
            st.record_shadow_trial(
                "trial-p12-4",
                "rule-p12-4",
                rule_sha,
                "public",
                "global_public",
                t0,
                "b-p12-a",
            )

            sk1 = st.record_shadow_evaluation(
                "eval-1",
                "rule-p12-4",
                rule_sha,
                "trial-p12-4",
                "public",
                "global_public",
                sess_a,
                1,
                t0 + 10,
                "b-p12-a",
            )
            # Identical replay on device A returns same sk idempotently
            sk1_replay = st.record_shadow_evaluation(
                "eval-1",
                "rule-p12-4",
                rule_sha,
                "trial-p12-4",
                "public",
                "global_public",
                sess_a,
                1,
                t0 + 10,
                "b-p12-a",
            )
            self.assertEqual(sk1, sk1_replay)

            # Device B submitting same natural key on session B with device B's batch MUST raise ValueError
            with self.assertRaisesRegex(ValueError, "Shadow evaluation replay conflict"):
                st.record_shadow_evaluation(
                    "eval-1",
                    "rule-p12-4",
                    rule_sha,
                    "trial-p12-4",
                    "public",
                    "global_public",
                    sess_b,
                    1,
                    t0 + 10,
                    "b-p12-b",
                )

    def test_p1_pass13_reserved_scope_check_and_persistent_generation_quarantine(self) -> None:
        """Pass 13 P1-1: Reserved scope 'work_quarantine' MUST require privacy_tier='work' across
        all 5 scoped tables, ods_generation_quarantine is append-only/immutable, and a generation
        G1 ever touched by a quarantined session stays permanently blocked even after that session
        moves to G2."""
        t0 = 1_712_000_000_000
        guard = PrivacyGuard()
        with WarehouseStore(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as st:
            st.upsert_device("dev-p13-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p13-1", "dev-p13-1", "test-collector", "1.0.0", started_at_utc_ms=t0)
            g1 = st.register_source_generation(
                "dev-p13-1",
                "pi_session",
                "p13-g1.jsonl",
                _sha256("fl-p13-g1"),
                "rsi-source://dev-p13-1/pi_session/p13-g1.jsonl",
                "b-p13-1",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            g2 = st.register_source_generation(
                "dev-p13-1",
                "pi_session",
                "p13-g2.jsonl",
                _sha256("fl-p13-g2"),
                "rsi-source://dev-p13-1/pi_session/p13-g2.jsonl",
                "b-p13-1",
                agent_host="pi",
                first_seen_utc_ms=t0 + 1000,
            )
            g_falcon = st.register_source_generation(
                "dev-p13-1",
                "falcon_jev",
                "p13-falcon.jsonl",
                _sha256("fl-p13-falcon"),
                "rsi-source://dev-p13-1/falcon_jev/p13-falcon.jsonl",
                "b-p13-1",
                first_seen_utc_ms=t0,
            )

            # 1. Reserved-scope CHECK: ('single_repo', 'work_quarantine') rejected on all 5 tables
            with self.assertRaises(sqlite3.IntegrityError):
                st.upsert_session(
                    "dev-p13-1", "pi", "sess-bad-scope",
                    "single_repo", "work_quarantine", mh_sk, t0, g1, _sha256("bad-s"), "b-p13-1",
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st.upsert_info_flow_event(
                    "dev-p13-1", "other", "if-bad-scope", "missed_reply", "info",
                    "single_repo", "work_quarantine", t0, "b-p13-1",
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st.upsert_jev_observation(
                    "dev-p13-1", "req-bad", "q-bad", "falcon", "triage",
                    "single_repo", "work_quarantine", _sha256("fp-bad"), "noul",
                    "grey_zone", t0, g_falcon, "b-p13-1",
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO dwd_evidence_bundle (
                        evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                        zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                        bundle_sha256, assembled_at_utc_ms, ingest_batch_id
                    ) VALUES (
                        'eb-bad-scope', 'candidate_admission', 'single_repo', 'work_quarantine',
                        1, 1, 1, 1, ?, ?, 'b-p13-1'
                    )
                    """,
                    (_sha256("eb-bad-scope"), t0),
                )
            # Clean public session for testing fact_skill_exposure CHECK too
            clean_sess = st.upsert_session(
                "dev-p13-1", "pi", "sess-clean-g1",
                "public", "global_public", mh_sk, t0, g1, _sha256("clean-g1"), "b-p13-1",
                byte_offset_start=0, byte_offset_end=100,
            )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_skill_exposure (
                        session_sk, device_id, agent_host, exposure_natural_id,
                        skill_slug, privacy_tier, scope_id,
                        skill_version_sk, version_resolution_status, model_harness_sk,
                        exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, byte_offset_start, byte_offset_end,
                        excerpt_sha256, ingest_batch_id
                    ) VALUES (
                        ?, 'dev-p13-1', 'pi', 'exp-bad-scope',
                        'triage', 'single_repo', 'work_quarantine',
                        NULL, 'unknown_historical', ?,
                        'skill_md', ?, ?, '2024-04-02',
                        ?, 0, 10, ?, 'b-p13-1'
                    )
                    """,
                    (clean_sess, mh_sk, t0, t0, g1, _sha256("exp-bad")),
                )

            # 2. Quarantined session starts on G1 -> persists G1 in ods_generation_quarantine
            st.upsert_session(
                "dev-p13-1", "pi", "sess-quar-mover",
                "work", "work_quarantine", mh_sk, t0, g1, _sha256("q-g1"), "b-p13-1",
                byte_offset_start=100, byte_offset_end=200,
            )
            q_rows = st._conn.execute(
                "SELECT generation_id FROM ods_generation_quarantine ORDER BY generation_id"
            ).fetchall()
            self.assertEqual([int(r["generation_id"]) for r in q_rows], [g1])

            # Immutability triggers on ods_generation_quarantine
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    "UPDATE ods_generation_quarantine SET reason = 'tamper' WHERE generation_id = ?",
                    (g1,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    "DELETE FROM ods_generation_quarantine WHERE generation_id = ?",
                    (g1,),
                )

            # 3. Quarantined session later moves from G1 to G2 -> BOTH G1 and G2 stay permanently quarantined
            st.upsert_session(
                "dev-p13-1", "pi", "sess-quar-mover",
                "work", "work_quarantine", mh_sk, t0, g2, _sha256("q-g2"), "b-p13-1",
                byte_offset_start=0, byte_offset_end=150,
            )
            q_rows_after = st._conn.execute(
                "SELECT generation_id FROM ods_generation_quarantine ORDER BY generation_id"
            ).fetchall()
            self.assertEqual([int(r["generation_id"]) for r in q_rows_after], [g1, g2])

            # 4. Attempting to register a bundle for clean_sess referencing G1 STILL fails closed!
            wh = RSIWarehouse(st)
            draft = wh.export_evidence_draft(
                session_ref=clean_sess,
                eval_kind="candidate_admission",
                user_intent="Clean session intent on historically quarantined G1",
            )
            draft_wire = draft.to_wire_dict()
            # Keep exact session slice sha256 matching clean_sess
            resolver = InMemoryEvidenceResolver()
            clean_bytes = b"clean-g1-slice-bytes"
            clean_sha = hashlib.sha256(clean_bytes).hexdigest()
            st.upsert_session(
                "dev-p13-1", "pi", "sess-clean-g1",
                "public", "global_public", mh_sk, t0, g1, clean_sha, "b-p13-1",
                byte_offset_start=0, byte_offset_end=100,
            )
            for ptr in (
                draft_wire["dossier"]["rawPointers"] + draft_wire["artifacts"]["rawPointers"]
            ):
                ptr["contentSha256"] = clean_sha
                resolver.register(
                    str(ptr["refId"]),
                    clean_bytes,
                    device_id="dev-p13-1",
                    privacy_tier="public",
                    scope_id="global_public",
                )
            bundle = guard.promote_draft(draft_wire, evidence_resolver=resolver, bundle_id="eb-p13-g1-blocked")
            bundle_json = json.dumps(bundle.to_wire_dict(), sort_keys=True, separators=(",", ":"))
            with self.assertRaisesRegex(ValueError, "shared with a quarantined session"):
                st.record_evidence_bundle(
                    bundle_json,
                    "b-p13-1",
                    promotion_proof=bundle,
                    source_session_sk=clean_sess,
                )

    def test_p1_pass13_session_bound_bundle_rejects_line_only_and_invalid_line_ranges(self) -> None:
        """Pass 13 P1-2: Two same-scope sessions A and B share generation G; a session-bound bundle
        for A citing B's line-only pointer (or invalid line range) is rejected fail-closed."""
        t0 = 1_712_000_000_000
        guard = PrivacyGuard()
        with WarehouseStore(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as st:
            st.upsert_device("dev-p13-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p13-2", "dev-p13-2", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g = st.register_source_generation(
                "dev-p13-2",
                "pi_session",
                "shared-p13-2.jsonl",
                _sha256("fl-p13-2"),
                "rsi-source://dev-p13-2/pi_session/shared-p13-2.jsonl",
                "b-p13-2",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            bytes_a = b"session-a-slice"
            sha_a = hashlib.sha256(bytes_a).hexdigest()
            bytes_b = b"session-b-slice"
            sha_b = hashlib.sha256(bytes_b).hexdigest()

            sess_a = st.upsert_session(
                "dev-p13-2", "pi", "sess-p13-a", "public", "global_public", mh_sk,
                t0, gen_g, sha_a, "b-p13-2", byte_offset_start=0, byte_offset_end=100,
            )
            st.upsert_session(
                "dev-p13-2", "pi", "sess-p13-b", "public", "global_public", mh_sk,
                t0 + 10, gen_g, sha_b, "b-p13-2", byte_offset_start=100, byte_offset_end=200,
            )

            wh = RSIWarehouse(st)
            draft_a = wh.export_evidence_draft(
                session_ref=sess_a,
                eval_kind="candidate_admission",
                user_intent="Session A intent",
            )

            # 1. Line-only pointer referencing session B's content -> MUST fail closed
            draft_line_only = draft_a.to_wire_dict()
            line_only_ptr = {
                "kind": "raw_pointer",
                "refId": "ptr-b-line-only",
                "sourceGenerationId": str(gen_g),
                "contentSha256": sha_b,
                "pointerUri": "rsi-source://dev-p13-2/pi_session/shared-p13-2.jsonl",
                "lineStart": 10,
                "lineEnd": 20,
            }
            draft_line_only["artifacts"]["rawPointers"] = [line_only_ptr]
            draft_line_only["dossier"]["rawPointers"] = [dict(line_only_ptr)]
            resolver_b = InMemoryEvidenceResolver()
            resolver_b.register(
                "ptr-b-line-only",
                bytes_b,
                device_id="dev-p13-2",
                privacy_tier="public",
                scope_id="global_public",
            )
            bundle_line_only = guard.promote_draft(
                draft_line_only, evidence_resolver=resolver_b, bundle_id="eb-p13-line-only"
            )
            bundle_line_only_json = json.dumps(
                bundle_line_only.to_wire_dict(), sort_keys=True, separators=(",", ":")
            )
            with self.assertRaisesRegex(
                ValueError, "Line-only pointers are not permitted for session-bound evidence bundles"
            ):
                st.record_evidence_bundle(
                    bundle_line_only_json,
                    "b-p13-2",
                    promotion_proof=bundle_line_only,
                    source_session_sk=sess_a,
                )

            # 2. Valid byte-only slice for session A -> accepted
            draft_valid_byte = draft_a.to_wire_dict()
            valid_ptr = {
                "kind": "raw_pointer",
                "refId": "ptr-a-byte-only",
                "sourceGenerationId": str(gen_g),
                "contentSha256": sha_a,
                "pointerUri": "rsi-source://dev-p13-2/pi_session/shared-p13-2.jsonl",
                "byteStart": 0,
                "byteEnd": 100,
            }
            draft_valid_byte["artifacts"]["rawPointers"] = [valid_ptr]
            draft_valid_byte["dossier"]["rawPointers"] = [dict(valid_ptr)]
            resolver_a = InMemoryEvidenceResolver()
            resolver_a.register(
                "ptr-a-byte-only",
                bytes_a,
                device_id="dev-p13-2",
                privacy_tier="public",
                scope_id="global_public",
            )
            bundle_valid = guard.promote_draft(
                draft_valid_byte, evidence_resolver=resolver_a, bundle_id="eb-p13-valid-byte"
            )
            bundle_valid_json = json.dumps(
                bundle_valid.to_wire_dict(), sort_keys=True, separators=(",", ":")
            )
            recorded_id = st.record_evidence_bundle(
                bundle_valid_json,
                "b-p13-2",
                promotion_proof=bundle_valid,
                source_session_sk=sess_a,
            )
            self.assertEqual(recorded_id, "eb-p13-valid-byte")

            # 3. Valid byte slice for session A PLUS any unverified lineStart/lineEnd -> rejected
            bad_line_payload = json.loads(bundle_valid_json)
            bad_line_payload["bundleId"] = "eb-p13-bad-lines"
            bad_line_payload["artifacts"]["rawPointers"][0]["lineStart"] = 10
            bad_line_payload["artifacts"]["rawPointers"][0]["lineEnd"] = 5
            bad_line_json = json.dumps(bad_line_payload, sort_keys=True, separators=(",", ":"))
            with WarehouseStore(":memory:", promotion_verifier=lambda _j, _p: True) as st2:
                st2.upsert_device("dev-p13-2", "primary", now_utc_ms=t0)
                st2.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
                mh2 = st2.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
                st2.ensure_ingest_batch("b-p13-2", "dev-p13-2", "test-collector", "1.0.0", started_at_utc_ms=t0)
                g_copy = st2.register_source_generation(
                    "dev-p13-2",
                    "pi_session",
                    "shared-p13-2.jsonl",
                    _sha256("fl-p13-2"),
                    "rsi-source://dev-p13-2/pi_session/shared-p13-2.jsonl",
                    "b-p13-2",
                    agent_host="pi",
                    first_seen_utc_ms=t0,
                )
                self.assertEqual(g_copy, gen_g)
                s_copy = st2.upsert_session(
                    "dev-p13-2", "pi", "sess-p13-a", "public", "global_public", mh2,
                    t0, g_copy, sha_a, "b-p13-2", byte_offset_start=0, byte_offset_end=100,
                )
                with self.assertRaisesRegex(
                    ValueError,
                    "Unverified line coordinates are not permitted on byte-verified session-bound pointers",
                ):
                    st2.record_evidence_bundle(
                        bad_line_json,
                        "b-p13-2",
                        promotion_proof=object(),
                        source_session_sk=s_copy,
                    )

    def test_p1_pass13_session_bound_judgement_rejects_null_source_session_sk_bundle_in_sql_and_l2(self) -> None:
        """Pass 13 P1-3: A session-bound fact_scorer_judgement citing a source_session_sk=NULL
        bundle is rejected by SQL trigger AND excluded from L2 session-attributed reads."""
        t0 = 1_712_000_000_000
        with WarehouseStore(":memory:") as st:
            st.upsert_device("dev-p13-3", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p13-3", "dev-p13-3", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p13-3",
                "pi_session",
                "p13-3.jsonl",
                _sha256("fl-p13-3"),
                "rsi-source://dev-p13-3/pi_session/p13-3.jsonl",
                "b-p13-3",
                agent_host="pi",
                first_seen_utc_ms=t0,
            )
            sess_a = st.upsert_session(
                "dev-p13-3", "pi", "sess-p13-3-a", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("s-p13-3-a"), "b-p13-3",
            )
            unbound_bundle_json = json.dumps({
                "bundleId": "eb-p13-unbound",
                "deviceId": "dev-p13-3",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "scorable": True,
                "artifacts": {
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ptr-unbound",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("unbound-slice"),
                            "pointerUri": "rsi-source://dev-p13-3/pi_session/p13-3.jsonl",
                            "byteStart": 0,
                            "byteEnd": 50,
                        }
                    ]
                },
            })
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES (
                    'eb-p13-unbound', 'candidate_admission', 'public', 'global_public',
                    1, 1, 1, 1, ?, ?, ?, 'b-p13-3', NULL
                )
                """,
                (_sha256("eb-p13-unbound"), unbound_bundle_json, t0),
            )
            # 1. SQL trigger rejects session-bound judgement referencing source_session_sk=NULL bundle
            with self.assertRaisesRegex(
                sqlite3.IntegrityError,
                "fact_scorer_judgement session_sk must match dwd_evidence_bundle.source_session_sk",
            ):
                st._conn.execute(
                    """
                    INSERT INTO fact_scorer_judgement (
                        scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                        session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                        evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                        event_date_cst, ingest_batch_id
                    ) VALUES (
                        'sc-p13', 'j-p13-null-bundle', 'triage', 'public', 'global_public',
                        ?, 'dev-p13-3', ?, 'scored', 'pass', 0.9, 1,
                        1, 'eb-p13-unbound', ?, ?, '2024-04-02', 'b-p13-3'
                    )
                    """,
                    (sess_a, mh_sk, t0, t0),
                )

            # 2. L2 defense-in-depth: session_grain_summary L2 returns empty when only unbound bundle exists
            wh = RSIWarehouse(st)
            res_l2 = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p13-3"})
            self.assertEqual(res_l2["raw_pointers"], [])
            self.assertEqual(res_l2["l2_status"], "unavailable_unverified_evidence")

    def test_p1_pass13_truncated_session_draft_incomplete_and_l2_bundle_atomic_limit(self) -> None:
        """Pass 13 P1-4: (a) A session with span_truncated=1 exports missing_artifacts containing
        'truncated_interleaved_session_span' and cannot be promoted as scorable=True; (b) L2 query
        with limit=1 on a 2-pointer verified bundle returns ALL 2 pointers of bundle 1 and stops
        before bundle 2."""
        t0 = 1_712_000_000_000
        guard = PrivacyGuard()
        with WarehouseStore(":memory:") as st:
            wh = RSIWarehouse(st)
            ingest_res = wh.ingest(
                {
                    "batch_id": "b-p13-4",
                    "device_id": "dev-p13-4",
                    "device": {
                        "device_id": "dev-p13-4",
                        "host_role": "primary",
                        "os_family": "macOS",
                    },
                    "agent_hosts": [{"agent_host": "pi", "display_name": "Pi", "log_format": "jsonl"}],
                    "model_harnesses": [
                        {"harness_type": "pi", "model_id": "claude-sonnet-4", "provider_family": "anthropic"}
                    ],
                    "source_generations": [
                        {
                            "device_id": "dev-p13-4",
                            "source_kind": "pi_session",
                            "source_natural_key": "p13-4.jsonl",
                            "agent_host": "pi",
                            "first_line_sha256": _sha256("fl-p13-4"),
                            "pointer_uri": "rsi-source://dev-p13-4/pi_session/p13-4.jsonl",
                        }
                    ],
                    "sessions": [
                        {
                            "device_id": "dev-p13-4",
                            "agent_host": "pi",
                            "external_session_id": "sess-p13-trunc",
                            "privacy_tier": "public",
                            "scope_id": "global_public",
                            "harness_type": "pi",
                            "provider_family": "anthropic",
                            "model_id": "claude-sonnet-4",
                            "started_at_utc_ms": t0,
                            "source_kind": "pi_session",
                            "source_natural_key": "p13-4.jsonl",
                            "byte_offset_start": 0,
                            "byte_offset_end": 120,
                            "span_truncated": 1,
                            "excerpt_sha256": _sha256("trunc-slice"),
                        }
                    ],
                }
            )
            self.assertGreaterEqual(ingest_res.inserted_rows, 1)
            row = st._conn.execute(
                "SELECT session_sk, span_truncated FROM fact_session WHERE external_session_id = 'sess-p13-trunc'"
            ).fetchone()
            self.assertIsNotNone(row)
            sess_sk = int(row["session_sk"])
            self.assertEqual(int(row["span_truncated"]), 1)

            # (a) export_evidence_draft includes 'truncated_interleaved_session_span' and PrivacyGuard marks scorable=False
            draft = wh.export_evidence_draft(
                session_ref=sess_sk,
                eval_kind="candidate_admission",
                user_intent="Truncated interleaved session intent",
            )
            self.assertIn("truncated_interleaved_session_span", draft.missing_artifacts)
            draft_wire = draft.to_wire_dict()
            self.assertIn("truncated_interleaved_session_span", draft_wire["missingArtifacts"])
            resolver = InMemoryEvidenceResolver()
            for ptr in draft_wire["dossier"]["rawPointers"] + draft_wire["artifacts"]["rawPointers"]:
                raw_b = f"trunc-bytes-{ptr['refId']}".encode("utf-8")
                ptr["contentSha256"] = hashlib.sha256(raw_b).hexdigest()
                resolver.register(
                    str(ptr["refId"]),
                    raw_b,
                    device_id="dev-p13-4",
                    privacy_tier="public",
                    scope_id="global_public",
                )
            promoted = guard.promote_draft(
                draft_wire, evidence_resolver=resolver, bundle_id="eb-p13-trunc"
            )
            self.assertFalse(promoted.evidence_complete)
            self.assertFalse(promoted.scorable)

            # (b) L2 bundle-atomic limit: 2 bundles x 2 pointers each; limit=1 MUST return ALL 2 pointers
            #     of bundle 1 and ZERO pointers from bundle 2.
            gen_id = int(
                st._conn.execute(
                    "SELECT generation_id FROM ods_source_generation WHERE source_natural_key = 'p13-4.jsonl'"
                ).fetchone()["generation_id"]
            )
            mh_sk = int(
                st._conn.execute(
                    "SELECT model_harness_sk FROM fact_session WHERE session_sk = ?", (sess_sk,)
                ).fetchone()["model_harness_sk"]
            )
            sess_atomic_sk = st.upsert_session(
                "dev-p13-4", "pi", "sess-p13-atomic-clean", "public", "global_public",
                mh_sk, t0 + 100, gen_id, _sha256("sess-p13-atomic-clean"), "b-p13-4",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=200,
                span_truncated=0,
            )
            for tc_idx, (bs, be, sha_lbl) in enumerate(
                [(0, 50, "b1-p1"), (50, 100, "b1-p2"), (100, 150, "b2-p1"), (150, 200, "b2-p2")],
                start=1,
            ):
                st.upsert_tool_event(
                    sess_atomic_sk, "dev-p13-4", "pi", f"tc-atomic-{tc_idx}",
                    t0 + 100 + tc_idx, "read", gen_id, _sha256(sha_lbl), "b-p13-4",
                    event_date_cst="2024-04-02", byte_offset_start=bs, byte_offset_end=be,
                )
            bundle_1 = {
                "bundleId": "eb-p13-atomic-1",
                "deviceId": "dev-p13-4",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "scorable": True,
                "artifacts": {
                    "diff": "--- a/x.py\n+++ b/x.py\n",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "b1-ptr-1",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("b1-p1"),
                            "pointerUri": "rsi-source://dev-p13-4/pi_session/p13-4.jsonl",
                            "byteStart": 0,
                            "byteEnd": 50,
                        },
                        {
                            "kind": "raw_pointer",
                            "refId": "b1-ptr-2",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("b1-p2"),
                            "pointerUri": "rsi-source://dev-p13-4/pi_session/p13-4.jsonl",
                            "byteStart": 50,
                            "byteEnd": 100,
                        },
                    ],
                },
            }
            bundle_2 = {
                "bundleId": "eb-p13-atomic-2",
                "deviceId": "dev-p13-4",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "scorable": True,
                "artifacts": {
                    "diff": "--- a/y.py\n+++ b/y.py\n",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "b2-ptr-1",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("b2-p1"),
                            "pointerUri": "rsi-source://dev-p13-4/pi_session/p13-4.jsonl",
                            "byteStart": 100,
                            "byteEnd": 150,
                        },
                        {
                            "kind": "raw_pointer",
                            "refId": "b2-ptr-2",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("b2-p2"),
                            "pointerUri": "rsi-source://dev-p13-4/pi_session/p13-4.jsonl",
                            "byteStart": 150,
                            "byteEnd": 200,
                        },
                    ],
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES
                    ('eb-p13-atomic-1', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 2, ?, ?, ?, 'b-p13-4', ?),
                    ('eb-p13-atomic-2', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 2, ?, ?, ?, 'b-p13-4', ?)
                """,
                (
                    _sha256("eb-p13-atomic-1"), json.dumps(bundle_1), t0 + 2000, sess_atomic_sk,
                    _sha256("eb-p13-atomic-2"), json.dumps(bundle_2), t0 + 1000, sess_atomic_sk,
                ),
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES
                    ('sc-atomic', 'j-atomic-1', 'triage', 'public', 'global_public', ?, 'dev-p13-4', ?, 'scored', 'pass', 0.9, 1, 1, 'eb-p13-atomic-1', ?, ?, '2024-04-02', 'b-p13-4'),
                    ('sc-atomic', 'j-atomic-2', 'triage', 'public', 'global_public', ?, 'dev-p13-4', ?, 'scored', 'pass', 0.9, 1, 1, 'eb-p13-atomic-2', ?, ?, '2024-04-02', 'b-p13-4')
                """,
                (sess_atomic_sk, mh_sk, t0 + 2000, t0 + 2000, sess_atomic_sk, mh_sk, t0 + 1000, t0 + 1000),
            )
            st._conn.commit()

            q_l2 = wh.run_query(
                "session_grain_summary",
                level="L2",
                filters={"device_id": "dev-p13-4"},
                limit=1,
            )
            self.assertEqual(q_l2["l2_status"], "verified_evidence_available")
            # Bundle 1 (newest assembled_at_utc_ms) returned atomically with ALL 2 pointers; bundle 2 excluded
            self.assertEqual(len(q_l2["raw_pointers"]), 2)
            self.assertEqual(
                {p["bundleId"] for p in q_l2["raw_pointers"]},
                {"eb-p13-atomic-1"},
            )
            self.assertEqual(
                {p["refId"] for p in q_l2["raw_pointers"]},
                {"b1-ptr-1", "b1-ptr-2"},
            )
            self.assertEqual(len(q_l2["verified_artifacts"]), 1)
            self.assertEqual(q_l2["verified_artifacts"][0]["bundleId"], "eb-p13-atomic-1")

    def test_p1_pass14_sql_triggers_persist_ods_generation_quarantine_on_direct_sql_move(self) -> None:
        """Pass 14 P1-1: Direct SQL INSERT/UPDATE on fact_session, fact_tool_event, and
        fact_skill_exposure automatically persists old and new generations in ods_generation_quarantine;
        moving a quarantined session from G1 -> G2 via direct SQL preserves G1 and blocks bundles on G1."""
        t0 = 1712000000000
        with WarehouseStore(":memory:", promotion_verifier=lambda _j, _p: True) as st:
            st.upsert_device("dev-p14-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p14-1", "dev-p14-1", "test-collector", "1.0.0", started_at_utc_ms=t0)

            g1 = st.register_source_generation(
                "dev-p14-1", "pi_session", "direct-g1.jsonl", _sha256("fl-p14-g1"),
                "rsi-source://dev-p14-1/pi_session/direct-g1.jsonl", "b-p14-1",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            g2 = st.register_source_generation(
                "dev-p14-1", "pi_session", "direct-g2.jsonl", _sha256("fl-p14-g2"),
                "rsi-source://dev-p14-1/pi_session/direct-g2.jsonl", "b-p14-1",
                agent_host="pi", first_seen_utc_ms=t0 + 100,
            )
            g3 = st.register_source_generation(
                "dev-p14-1", "pi_session", "direct-g3.jsonl", _sha256("fl-p14-g3"),
                "rsi-source://dev-p14-1/pi_session/direct-g3.jsonl", "b-p14-1",
                agent_host="pi", first_seen_utc_ms=t0 + 200,
            )
            g4 = st.register_source_generation(
                "dev-p14-1", "pi_session", "direct-g4.jsonl", _sha256("fl-p14-g4"),
                "rsi-source://dev-p14-1/pi_session/direct-g4.jsonl", "b-p14-1",
                agent_host="pi", first_seen_utc_ms=t0 + 300,
            )

            # 1. Direct SQL INSERT of quarantined session on G1 -> trigger logs G1
            st._conn.execute(
                """
                INSERT INTO fact_session (
                    device_id, agent_host, external_session_id, privacy_tier, scope_id,
                    model_harness_sk, started_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    source_generation_id, byte_offset_start, byte_offset_end,
                    excerpt_sha256, ingest_batch_id, updated_at_utc_ms
                ) VALUES (
                    'dev-p14-1', 'pi', 'sess-p14-direct-q', 'work', 'work_quarantine',
                    ?, ?, ?, '2024-04-02',
                    ?, 0, 100, ?, 'b-p14-1', ?
                )
                """,
                (mh_sk, t0, t0, g1, _sha256("p14-q-g1"), t0),
            )
            sess_q_sk = int(
                st._conn.execute(
                    "SELECT session_sk FROM fact_session WHERE external_session_id = 'sess-p14-direct-q'"
                ).fetchone()[0]
            )
            q_gens = [
                int(r[0])
                for r in st._conn.execute(
                    "SELECT generation_id FROM ods_generation_quarantine ORDER BY generation_id"
                ).fetchall()
            ]
            self.assertEqual(q_gens, [g1])

            # 2. Direct SQL UPDATE moving quarantined session from G1 -> G2 -> BOTH G1 and G2 persist
            st._conn.execute(
                "UPDATE fact_session SET source_generation_id = ?, updated_at_utc_ms = ? WHERE session_sk = ?",
                (g2, t0 + 50, sess_q_sk),
            )
            q_gens_after_move = [
                int(r[0])
                for r in st._conn.execute(
                    "SELECT generation_id FROM ods_generation_quarantine ORDER BY generation_id"
                ).fetchall()
            ]
            self.assertEqual(q_gens_after_move, [g1, g2])

            # 3. Direct SQL INSERT of fact_tool_event on G3 and fact_skill_exposure on G4 under quarantined session
            st._conn.execute(
                """
                INSERT INTO fact_tool_event (
                    session_sk, device_id, agent_host, tool_call_natural_id,
                    occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, tool_name,
                    source_generation_id, byte_offset_start, byte_offset_end,
                    excerpt_sha256, ingest_batch_id
                ) VALUES (
                    ?, 'dev-p14-1', 'pi', 'tc-p14-q-1',
                    ?, ?, '2024-04-02', 'bash',
                    ?, 0, 50, ?, 'b-p14-1'
                )
                """,
                (sess_q_sk, t0 + 60, t0 + 60, g3, _sha256("p14-te-g3")),
            )
            st._conn.execute(
                """
                INSERT INTO fact_skill_exposure (
                    session_sk, device_id, agent_host, exposure_natural_id, skill_slug,
                    privacy_tier, scope_id, skill_version_sk, version_resolution_status,
                    model_harness_sk, exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, source_generation_id, byte_offset_start, byte_offset_end,
                    excerpt_sha256, ingest_batch_id
                ) VALUES (
                    ?, 'dev-p14-1', 'pi', 'exp-p14-q-1', 'triage',
                    'work', 'work_quarantine', NULL, 'unknown_historical',
                    ?, 'skill_md', ?, ?, '2024-04-02',
                    ?, 0, 60, ?, 'b-p14-1'
                )
                """,
                (sess_q_sk, mh_sk, t0 + 70, t0 + 70, g4, _sha256("p14-se-g4")),
            )
            st._conn.commit()
            q_gens_all = [
                int(r[0])
                for r in st._conn.execute(
                    "SELECT generation_id FROM ods_generation_quarantine ORDER BY generation_id"
                ).fetchall()
            ]
            self.assertEqual(q_gens_all, [g1, g2, g3, g4])

            # 4. Registering a public bundle referencing G1 (no longer on fact_session!) MUST fail closed
            sess_pub_sk = st.upsert_session(
                "dev-p14-1", "pi", "sess-p14-pub", "public", "global_public",
                mh_sk, t0, g1, _sha256("p14-pub-g1"), "b-p14-1",
                byte_offset_start=100, byte_offset_end=200,
            )
            bundle_g1 = {
                "schemaVersion": "rsi-spec/v1",
                "bundleId": "eb-p14-g1-blocked",
                "evalKind": "candidate_admission",
                "deviceId": "dev-p14-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "assembledAtUtcMs": t0 + 500,
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "scorable": True,
                "artifacts": {
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ptr-p14-g1",
                            "sourceGenerationId": str(g1),
                            "contentSha256": _sha256("p14-pub-g1"),
                            "pointerUri": "rsi-source://dev-p14-1/pi_session/direct-g1.jsonl",
                            "byteStart": 100,
                            "byteEnd": 200,
                        }
                    ]
                },
            }
            with self.assertRaisesRegex(ValueError, "shared with a quarantined session"):
                st.record_evidence_bundle(
                    json.dumps(bundle_g1, sort_keys=True, separators=(",", ":")),
                    "b-p14-1",
                    promotion_proof=object(),
                    source_session_sk=sess_pub_sk,
                )

    def test_p1_pass14_session_bound_pointer_rejects_unverified_line_coords_in_store_and_l2(self) -> None:
        """Pass 14 P1-2: A session-bound pointer carrying A's exact (byteStart, byteEnd, contentSha256)
        PLUS B's (lineStart=5, lineEnd=6) is rejected fail-closed at record_evidence_bundle AND excluded from L2."""
        from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard

        guard = PrivacyGuard()
        t0 = 1712000000000
        bytes_a = b'{"session":"A","msg":"clean session A"}\n'
        sha_a = hashlib.sha256(bytes_a).hexdigest()

        with WarehouseStore(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as st:
            st.upsert_device("dev-p14-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p14-2", "dev-p14-2", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g = st.register_source_generation(
                "dev-p14-2", "pi_session", "shared-p14-2.jsonl", _sha256("fl-p14-2"),
                "rsi-source://dev-p14-2/pi_session/shared-p14-2.jsonl", "b-p14-2",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_a = st.upsert_session(
                "dev-p14-2", "pi", "sess-p14-a", "public", "global_public", mh_sk,
                t0, gen_g, sha_a, "b-p14-2", byte_offset_start=0, byte_offset_end=100,
            )
            wh = RSIWarehouse(st)
            draft_a = wh.export_evidence_draft(
                session_ref=sess_a,
                eval_kind="candidate_admission",
                user_intent="Session A intent",
            )
            draft_wire = draft_a.to_wire_dict()
            mixed_ptr = {
                "kind": "raw_pointer",
                "refId": "ptr-a-with-b-lines",
                "sourceGenerationId": str(gen_g),
                "contentSha256": sha_a,
                "pointerUri": "rsi-source://dev-p14-2/pi_session/shared-p14-2.jsonl",
                "byteStart": 0,
                "byteEnd": 100,
                "lineStart": 5,
                "lineEnd": 6,
            }
            draft_wire["artifacts"]["rawPointers"] = [mixed_ptr]
            draft_wire["dossier"]["rawPointers"] = [dict(mixed_ptr)]
            resolver = InMemoryEvidenceResolver()
            resolver.register(
                "ptr-a-with-b-lines",
                bytes_a,
                device_id="dev-p14-2",
                privacy_tier="public",
                scope_id="global_public",
            )
            bundle = guard.promote_draft(
                draft_wire, evidence_resolver=resolver, bundle_id="eb-p14-mixed-coords"
            )
            bundle_json = json.dumps(bundle.to_wire_dict(), sort_keys=True, separators=(",", ":"))

            # 1. Rejected fail-closed at record_evidence_bundle
            with self.assertRaisesRegex(
                ValueError,
                "Unverified line coordinates are not permitted on byte-verified session-bound pointers",
            ):
                st.record_evidence_bundle(
                    bundle_json,
                    "b-p14-2",
                    promotion_proof=bundle,
                    source_session_sk=sess_a,
                )

            # 2. Even if inserted directly into dwd_evidence_bundle, L2 excludes it fail-closed
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES (
                    'eb-p14-mixed-coords', 'candidate_admission', 'public', 'global_public',
                    1, 1, 1, 1, ?, ?, ?, 'b-p14-2', ?
                )
                """,
                (_sha256("eb-p14-mixed-coords"), bundle_json, t0 + 100, sess_a),
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (
                    'sc-p14-2', 'j-p14-2', 'triage', 'public', 'global_public',
                    ?, 'dev-p14-2', ?, 'scored', 'pass', 0.9, 1,
                    1, 'eb-p14-mixed-coords', ?, ?, '2024-04-02', 'b-p14-2'
                )
                """,
                (sess_a, mh_sk, t0 + 100, t0 + 100),
            )
            st._conn.commit()

            q_l2 = wh.run_query(
                "session_grain_summary",
                level="L2",
                filters={"device_id": "dev-p14-2"},
            )
            self.assertEqual(q_l2["raw_pointers"], [])
            self.assertEqual(q_l2["verified_artifacts"], [])

    def test_p1_pass14_truncated_session_rejects_complete_or_scorable_bundle(self) -> None:
        """Pass 14 P1-3: Ingesting a span_truncated=1 session, stripping the truncation marker from the
        draft before promotion, and calling record_evidence_bundle(...) MUST fail closed with ValueError."""
        from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard

        guard = PrivacyGuard()
        t0 = 1712000000000
        raw_bytes = b'{"session":"trunc-p14","msg":"interleaved partial"}\n'
        sha_raw = hashlib.sha256(raw_bytes).hexdigest()

        with WarehouseStore(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as st:
            st.upsert_device("dev-p14-3", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p14-3", "dev-p14-3", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p14-3", "pi_session", "trunc-p14.jsonl", _sha256("fl-p14-3"),
                "rsi-source://dev-p14-3/pi_session/trunc-p14.jsonl", "b-p14-3",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p14-3", "pi", "sess-p14-trunc", "public", "global_public", mh_sk,
                t0, gen_id, sha_raw, "b-p14-3",
                byte_offset_start=0, byte_offset_end=len(raw_bytes), span_truncated=1,
            )
            wh = RSIWarehouse(st)
            draft = wh.export_evidence_draft(
                session_ref=sess_sk,
                eval_kind="candidate_admission",
                user_intent="Truncated session intent",
            )
            self.assertIn("truncated_interleaved_session_span", draft.missing_artifacts)

            # Tamper draft by stripping the truncation marker before promoting via PrivacyGuard
            tampered_wire = draft.to_wire_dict()
            tampered_wire["missingArtifacts"] = []
            resolver = InMemoryEvidenceResolver()
            for ptr in tampered_wire["artifacts"]["rawPointers"]:
                resolver.register(
                    ptr["refId"],
                    raw_bytes,
                    device_id="dev-p14-3",
                    privacy_tier="public",
                    scope_id="global_public",
                )
            promoted = guard.promote_draft(
                tampered_wire, evidence_resolver=resolver, bundle_id="eb-p14-trunc-bypass"
            )
            self.assertTrue(promoted.evidence_complete)
            self.assertTrue(promoted.scorable)
            promoted_json = json.dumps(promoted.to_wire_dict(), sort_keys=True, separators=(",", ":"))

            with self.assertRaisesRegex(
                ValueError,
                "Cannot register complete or scorable bundle .* truncated interleaved session",
            ):
                st.record_evidence_bundle(
                    promoted_json,
                    "b-p14-3",
                    promotion_proof=promoted,
                    source_session_sk=sess_sk,
                )

    def test_p1_pass14_reserved_work_quarantine_scope_check_all_tables(self) -> None:
        """Pass 14 P1-4: Every table with (privacy_tier, scope_id) rejects ('single_repo', 'work_quarantine')
        and ('public', 'work_quarantine') via CHECK (scope_id != 'work_quarantine' OR privacy_tier = 'work')."""
        t0 = 1712000000000
        with WarehouseStore(":memory:") as st:
            st.upsert_device("dev-p14-4", "primary", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p14-4", "dev-p14-4", "test-collector", "1.0.0", started_at_utc_ms=t0)

            # 1. fact_candidate via upsert_candidate
            with self.assertRaises(sqlite3.IntegrityError):
                st.upsert_candidate(
                    candidate_id="cand-p14-bad-scope",
                    origin_source="fast_sql",
                    discovery_method="deterministic_sql",
                    skill_slug="triage",
                    privacy_tier="single_repo",
                    scope_id="work_quarantine",
                    target_kind="repo_agents_md",
                    action_scope="in_skill_autonomous",
                    requires_owner=0,
                    status="discovered",
                    discovered_at_utc_ms=t0,
                    ingest_batch_id="b-p14-4",
                )

            # 2. dim_skill_version
            with self.assertRaises(sqlite3.IntegrityError):
                st.upsert_skill_version_scd2(
                    skill_slug="triage",
                    privacy_tier="single_repo",
                    scope_id="work_quarantine",
                    content_sha256=_sha256("sv-bad"),
                    valid_from_utc_ms=t0,
                    now_utc_ms=t0,
                )

            # 3. dim_rule
            with self.assertRaises(sqlite3.IntegrityError):
                st.upsert_rule(
                    rule_id="rule-p14-bad",
                    skill_slug="triage",
                    rule_kind="hard_gate",
                    privacy_tier="single_repo",
                    scope_id="work_quarantine",
                    introduced_at_utc_ms=t0,
                    updated_at_utc_ms=t0,
                )

            # 4. dim_coverage_expectation
            with self.assertRaises(sqlite3.IntegrityError):
                st.register_coverage_expectation(
                    privacy_tier="single_repo",
                    scope_id="work_quarantine",
                    device_id="dev-p14-4",
                    source_kind="pi_session",
                    metric_family="skill_exposure",
                )

            # 5. dws_collection_coverage_daily & dws_bare_gap_weekly & dws_scorer_trend_weekly
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO dws_collection_coverage_daily (
                        event_date_cst, device_id, source_kind, privacy_tier, scope_id,
                        coverage_status, files_expected, files_ingested, refreshed_at_utc_ms
                    ) VALUES ('2024-04-02', 'dev-p14-4', 'pi_session', 'single_repo', 'work_quarantine', 'complete', 1, 1, ?)
                    """,
                    (t0,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO dws_bare_gap_weekly (
                        week_start_cst, device_id, privacy_tier, scope_id, topic_cluster,
                        bare_session_count, total_session_count, bare_turn_sum, bare_token_sum, refreshed_at_utc_ms
                    ) VALUES ('2024-04-01', 'dev-p14-4', 'single_repo', 'work_quarantine', 'general', 1, 1, 1, 10, ?)
                    """,
                    (t0,),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO dws_scorer_trend_weekly (
                        week_start_cst, scorer_slug, skill_slug, privacy_tier, scope_id, label,
                        scored_count, passed_count, incomplete_evidence_count, error_count, score_sum, refreshed_at_utc_ms
                    ) VALUES ('2024-04-01', 'sc1', 'triage', 'single_repo', 'work_quarantine', 'pass', 1, 1, 0, 0, 1.0, ?)
                    """,
                    (t0,),
                )

    def test_p1_pass15_quarantine_ledger_trigger_revokes_bundles_and_l2_rejects_quarantined_gen(self) -> None:
        """Pass 15 P1-1: Inserting a quarantined session via direct SQL on generation G immediately
        revokes existing bundles referencing G (via trg_ods_generation_quarantine_revoke_bundles)
        and excludes them from L2; L2 also checks ods_generation_quarantine in the same snapshot."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p15-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p15-1", "dev-p15-1", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g = st.register_source_generation(
                "dev-p15-1", "pi_session", "shared-p15-1.jsonl", _sha256("fl-p15-1"),
                "rsi-source://dev-p15-1/pi_session/shared-p15-1.jsonl", "b-p15-1",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_pub = st.upsert_session(
                "dev-p15-1", "pi", "sess-p15-pub", "public", "global_public", mh_sk,
                t0, gen_g, _sha256("pub-slice-p15"), "b-p15-1",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=100,
            )
            bundle_payload = {
                "schemaVersion": "rsi-spec/v1",
                "bundleId": "eb-p15-1",
                "deviceId": "dev-p15-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p15-1",
                            "sourceGenerationId": str(gen_g),
                            "contentSha256": _sha256("pub-slice-p15"),
                            "pointerUri": "rsi-source://dev-p15-1/pi_session/shared-p15-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 100,
                        }
                    ]
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p15-1', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p15-1', ?)
                """,
                (_sha256("eb-p15-1"), json.dumps(bundle_payload), t0, sess_pub),
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (
                    'scorer-p15', 'j-p15-1', 'skill-p15', 'public', 'global_public',
                    ?, 'dev-p15-1', ?, 'scored', 'pass', 0.95, 1,
                    1, 'eb-p15-1', ?, ?, '2024-04-02', 'b-p15-1'
                )
                """,
                (sess_pub, mh_sk, t0, t0),
            )
            st._conn.commit()

            # Pre-quarantine: bundle is active and visible in L2
            pre_l2 = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p15-1"})
            self.assertEqual(pre_l2["l2_status"], "verified_evidence_available")
            self.assertEqual(len(pre_l2["raw_pointers"]), 1)

            # Direct SQL INSERT of a DIFFERENT quarantined session on generation G
            st._conn.execute(
                """
                INSERT INTO fact_session (
                    device_id, agent_host, external_session_id, privacy_tier, scope_id,
                    model_harness_sk, started_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    source_generation_id, byte_offset_start, byte_offset_end,
                    excerpt_sha256, ingest_batch_id, updated_at_utc_ms
                ) VALUES (
                    'dev-p15-1', 'pi', 'sess-p15-quar', 'work', 'work_quarantine',
                    ?, ?, ?, '2024-04-02',
                    ?, 100, 200, ?, 'b-p15-1', ?
                )
                """,
                (mh_sk, t0 + 10, t0 + 10, gen_g, _sha256("quar-slice-p15"), t0 + 10),
            )
            st._conn.commit()

            # Bundle MUST be IMMEDIATELY revoked and excluded from L2
            b_row = st._conn.execute(
                "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'eb-p15-1'"
            ).fetchone()
            self.assertEqual(int(b_row["is_revoked"]), 1)

            post_l2 = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p15-1"})
            self.assertEqual(post_l2["raw_pointers"], [])
            self.assertEqual(post_l2["l2_status"], "unavailable_unverified_evidence")

    def test_p1_pass15_child_first_deferred_fk_quarantine_session_insert_persists_child_gen(self) -> None:
        """Pass 15 P1-2: With PRAGMA defer_foreign_keys = ON, inserting a fact_tool_event referencing G2
        BEFORE inserting its quarantined parent session referencing G1 persists G2 in
        ods_generation_quarantine and blocks bundle registration even after the tool row is deleted."""
        from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard

        t0 = 1712000000000
        guard = PrivacyGuard()
        raw_g2 = b'{"session":"pub-g2","msg":"shared gen g2"}\n'
        sha_g2 = hashlib.sha256(raw_g2).hexdigest()

        with WarehouseStore(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as st:
            st.upsert_device("dev-p15-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p15-2", "dev-p15-2", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g1 = st.register_source_generation(
                "dev-p15-2", "pi_session", "g1-p15-2.jsonl", _sha256("fl-g1"),
                "rsi-source://dev-p15-2/pi_session/g1-p15-2.jsonl", "b-p15-2",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_g2 = st.register_source_generation(
                "dev-p15-2", "pi_session", "g2-p15-2.jsonl", _sha256("fl-g2"),
                "rsi-source://dev-p15-2/pi_session/g2-p15-2.jsonl", "b-p15-2",
                agent_host="pi", first_seen_utc_ms=t0,
            )

            # Child-first deferred-FK insert: fact_tool_event (G2) BEFORE quarantined fact_session (G1)
            with st.transaction() as conn:
                conn.execute("PRAGMA defer_foreign_keys = ON")
                conn.execute(
                    """
                    INSERT INTO fact_tool_event (
                        session_sk, device_id, agent_host, tool_call_natural_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        tool_name, source_generation_id, byte_offset_start, byte_offset_end,
                        excerpt_sha256, ingest_batch_id
                    ) VALUES (
                        9999, 'dev-p15-2', 'pi', 'tc-child-first',
                        ?, ?, '2024-04-02',
                        'bash', ?, 0, 40, ?, 'b-p15-2'
                    )
                    """,
                    (t0, t0, gen_g2, _sha256("tc-g2")),
                )
                conn.execute(
                    """
                    INSERT INTO fact_session (
                        session_sk, device_id, agent_host, external_session_id,
                        privacy_tier, scope_id, model_harness_sk,
                        started_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, byte_offset_start, byte_offset_end,
                        excerpt_sha256, ingest_batch_id, updated_at_utc_ms
                    ) VALUES (
                        9999, 'dev-p15-2', 'pi', 'sess-quar-child-first',
                        'work', 'work_quarantine', ?,
                        ?, ?, '2024-04-02',
                        ?, 0, 50, ?, 'b-p15-2', ?
                    )
                    """,
                    (mh_sk, t0, t0, gen_g1, _sha256("sess-g1"), t0),
                )

            # Delete/clear the tool row; G2 MUST remain persisted in ods_generation_quarantine
            st._conn.execute("DELETE FROM fact_tool_event WHERE tool_call_natural_id = 'tc-child-first'")
            st._conn.commit()

            q_gens = {
                int(r["generation_id"])
                for r in st._conn.execute("SELECT generation_id FROM ods_generation_quarantine").fetchall()
            }
            self.assertIn(gen_g1, q_gens)
            self.assertIn(gen_g2, q_gens)

            # Registering a public bundle referencing G2 MUST be blocked by the persistent quarantine ledger
            sess_pub = st.upsert_session(
                "dev-p15-2", "pi", "sess-pub-g2", "public", "global_public", mh_sk,
                t0 + 100, gen_g2, sha_g2, "b-p15-2",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=len(raw_g2),
            )
            wh = RSIWarehouse(st)
            draft = wh.export_evidence_draft(
                session_ref=sess_pub,
                eval_kind="candidate_admission",
                user_intent="Attempt bundle on quarantined G2",
            )
            wire = draft.to_wire_dict()
            resolver = InMemoryEvidenceResolver()
            for ptr in wire["artifacts"]["rawPointers"]:
                resolver.register(
                    ptr["refId"], raw_g2,
                    device_id="dev-p15-2", privacy_tier="public", scope_id="global_public",
                )
            promoted = guard.promote_draft(wire, evidence_resolver=resolver, bundle_id="eb-p15-2-g2")
            promoted_json = json.dumps(promoted.to_wire_dict(), sort_keys=True, separators=(",", ":"))
            with self.assertRaisesRegex(ValueError, "shared with a quarantined session"):
                st.record_evidence_bundle(
                    promoted_json, "b-p15-2", promotion_proof=promoted, source_session_sk=sess_pub
                )

    def test_p1_pass15_l2_session_bound_bundle_rejects_line_only_pointer(self) -> None:
        """Pass 15 P1-3: A stored session-bound bundle with a line-only pointer (byteStart/byteEnd
        omitted) MUST fail closed in L2 with raw_pointers=[] and unavailable_unverified_evidence."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p15-3", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p15-3", "dev-p15-3", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p15-3", "pi_session", "line-only-p15-3.jsonl", _sha256("fl-p15-3"),
                "rsi-source://dev-p15-3/pi_session/line-only-p15-3.jsonl", "b-p15-3",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p15-3", "pi", "sess-p15-line-only", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("sess-p15-3"), "b-p15-3",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=100,
            )
            line_only_payload = {
                "schemaVersion": "rsi-spec/v1",
                "bundleId": "eb-p15-line-only",
                "deviceId": "dev-p15-3",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-line-only",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("sess-p15-3"),
                            "pointerUri": "rsi-source://dev-p15-3/pi_session/line-only-p15-3.jsonl",
                            "lineStart": 1,
                            "lineEnd": 5,
                        }
                    ]
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p15-line-only', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p15-3', ?)
                """,
                (_sha256("eb-p15-line-only"), json.dumps(line_only_payload), t0, sess_sk),
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (
                    'scorer-p15', 'j-p15-3', 'skill-p15', 'public', 'global_public',
                    ?, 'dev-p15-3', ?, 'scored', 'pass', 0.9, 1,
                    1, 'eb-p15-line-only', ?, ?, '2024-04-02', 'b-p15-3'
                )
                """,
                (sess_sk, mh_sk, t0, t0),
            )
            st._conn.commit()

            res = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p15-3"})
            self.assertEqual(res["raw_pointers"], [])
            self.assertEqual(res["l2_status"], "unavailable_unverified_evidence")

    def test_p1_pass15_span_truncated_transition_revokes_complete_scorable_bundles(self) -> None:
        """Pass 15 P1-4: Replaying a session with span_truncated transitioning 0 -> 1 IMMEDIATELY
        revokes existing complete/scorable bundles (both source_session_sk-bound via SQL trigger
        and sessionKey-bound via upsert_session) and excludes them from L2 and public ADS."""
        from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard

        t0 = 1712000000000
        guard = PrivacyGuard()
        raw_bytes = b'{"session":"trunc-p15","msg":"initial complete span"}\n'
        sha_raw = hashlib.sha256(raw_bytes).hexdigest()

        with WarehouseStore(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as st:
            st.upsert_device("dev-p15-4", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p15-4", "dev-p15-4", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p15-4", "pi_session", "trunc-p15-4.jsonl", _sha256("fl-p15-4"),
                "rsi-source://dev-p15-4/pi_session/trunc-p15-4.jsonl", "b-p15-4",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p15-4", "pi", "sess-p15-trunc", "public", "global_public", mh_sk,
                t0, gen_id, sha_raw, "b-p15-4",
                event_date_cst="2024-04-02",
                byte_offset_start=0, byte_offset_end=len(raw_bytes), span_truncated=0,
            )
            wh = RSIWarehouse(st)
            draft = wh.export_evidence_draft(
                session_ref=sess_sk,
                eval_kind="candidate_admission",
                user_intent="Complete session before truncation replay",
            )
            wire = draft.to_wire_dict()
            resolver = InMemoryEvidenceResolver()
            for ptr in wire["artifacts"]["rawPointers"]:
                resolver.register(
                    ptr["refId"], raw_bytes,
                    device_id="dev-p15-4", privacy_tier="public", scope_id="global_public",
                )
            promoted = guard.promote_draft(wire, evidence_resolver=resolver, bundle_id="eb-p15-trunc-1")
            promoted_json = json.dumps(promoted.to_wire_dict(), sort_keys=True, separators=(",", ":"))
            st.record_evidence_bundle(
                promoted_json, "b-p15-4", promotion_proof=promoted, source_session_sk=sess_sk
            )
            # Also insert a source_session_sk=NULL bundle matching dossier.sessionKey
            promoted_null_sk = guard.promote_draft(
                wire, evidence_resolver=resolver, bundle_id="eb-p15-trunc-null-sk"
            )
            st.record_evidence_bundle(
                json.dumps(promoted_null_sk.to_wire_dict(), sort_keys=True, separators=(",", ":")),
                "b-p15-4",
                promotion_proof=promoted_null_sk,
                source_session_sk=None,
            )
            fp_sha = _sha256("jev-fp-p15-4")
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, judge_tier, verdict, label,
                    score, passed, evidence_complete, evidence_bundle_id,
                    jev_request_id, jev_fingerprint_sha256, jev_confidence, jev_margin, jev_band,
                    owner_review_status, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                    ingest_batch_id
                ) VALUES (
                    'taste-router', 'j-p15-4', 'skill-p15', 'public', 'global_public',
                    ?, 'dev-p15-4', ?, 'L15_jev', 'scored', 'grey',
                    0.55, 1, 1, 'eb-p15-trunc-1',
                    'jev-req-p15-4', ?, 0.55, 0.05, 'grey_zone',
                    'unreviewed', ?, ?, '2024-04-02', 'b-p15-4'
                )
                """,
                (sess_sk, mh_sk, fp_sha, t0, t0),
            )
            st.set_warehouse_clock(t0 + 1000, "2024-04-02")
            st._conn.commit()

            # Pre-truncation: active in L2 and public ADS
            pre_l2 = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p15-4"})
            self.assertEqual(pre_l2["l2_status"], "verified_evidence_available")
            pre_ads = wh.run_query("v_ads_jev_grey_zone_queue", level="L1", filters={"privacy_tier": "public"})
            self.assertEqual(len(pre_ads["rows"]), 1)

            # Replay session A with span_truncated=1 (0 -> 1 transition)
            st.upsert_session(
                "dev-p15-4", "pi", "sess-p15-trunc", "public", "global_public", mh_sk,
                t0, gen_id, sha_raw, "b-p15-4",
                event_date_cst="2024-04-02",
                byte_offset_start=0, byte_offset_end=len(raw_bytes), span_truncated=1,
                updated_at_utc_ms=t0 + 500,
            )

            # Both bundles MUST be IMMEDIATELY revoked
            for bid in ("eb-p15-trunc-1", "eb-p15-trunc-null-sk"):
                b_row = st._conn.execute(
                    "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = ?",
                    (bid,),
                ).fetchone()
                self.assertEqual(int(b_row["is_revoked"]), 1, f"{bid} should be revoked")

            # Excluded from L2 and public ADS
            post_l2 = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p15-4"})
            self.assertEqual(post_l2["raw_pointers"], [])
            self.assertEqual(post_l2["l2_status"], "unavailable_unverified_evidence")
            post_ads = wh.run_query("v_ads_jev_grey_zone_queue", level="L1", filters={"privacy_tier": "public"})
            self.assertEqual(post_ads["rows"], [])

    def test_p1_pass16_l2_rejects_sql_imported_cross_session_pointer_in_same_snapshot(self) -> None:
        """Pass 16 P1-1: SQL-imported bundle bound to public session A whose pointer cites named
        work session B's valid byte range & digest on the same device MUST be rejected fail-closed
        by L2 with raw_pointers=[] and l2_status='unavailable_unverified_evidence'."""
        t0 = 1712000000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p16-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p16-1", "dev-p16-1", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_pub = st.register_source_generation(
                "dev-p16-1", "pi_session", "pub-p16-1.jsonl", _sha256("fl-p16-pub"),
                "rsi-source://dev-p16-1/pi_session/pub-p16-1.jsonl", "b-p16-1",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_work = st.register_source_generation(
                "dev-p16-1", "pi_session", "work-p16-1.jsonl", _sha256("fl-p16-work"),
                "rsi-source://dev-p16-1/pi_session/work-p16-1.jsonl", "b-p16-1",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sha_pub = _sha256("pub-session-a-slice")
            sha_work = _sha256("work-session-b-secret-slice")
            sess_pub = st.upsert_session(
                "dev-p16-1", "pi", "sess-p16-pub-a", "public", "global_public", mh_sk,
                t0, gen_pub, sha_pub, "b-p16-1",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=100,
            )
            st.upsert_session(
                "dev-p16-1", "pi", "sess-p16-work-b", "work", "team_alpha", mh_sk,
                t0 + 100, gen_work, sha_work, "b-p16-1",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=200,
            )
            # SQL-imported bundle bound to public session A, smuggling work session B's valid pointer
            smuggled_payload = {
                "schemaVersion": "rsi-spec/v1",
                "bundleId": "eb-p16-cross-sess",
                "deviceId": "dev-p16-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {
                    "diff": "--- a/x\n+++ b/x\n",
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-pub-ok",
                            "sourceGenerationId": str(gen_pub),
                            "contentSha256": sha_pub,
                            "pointerUri": "rsi-source://dev-p16-1/pi_session/pub-p16-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 100,
                        },
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-work-smuggled",
                            "sourceGenerationId": str(gen_work),
                            "contentSha256": sha_work,
                            "pointerUri": "rsi-source://dev-p16-1/pi_session/work-p16-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 200,
                        },
                    ],
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p16-cross-sess', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 2, ?, ?, ?, 'b-p16-1', ?)
                """,
                (_sha256("eb-p16-cross-sess"), json.dumps(smuggled_payload), t0, sess_pub),
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (
                    'scorer-p16', 'j-p16-1', 'skill-p16', 'public', 'global_public',
                    ?, 'dev-p16-1', ?, 'scored', 'pass', 0.9, 1,
                    1, 'eb-p16-cross-sess', ?, ?, '2024-04-02', 'b-p16-1'
                )
                """,
                (sess_pub, mh_sk, t0, t0),
            )
            st._conn.commit()

            res = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p16-1"})
            self.assertEqual(res["raw_pointers"], [])
            self.assertEqual(res["verified_artifacts"], [])
            self.assertEqual(res["l2_status"], "unavailable_unverified_evidence")

    def test_p1_pass16_bound_session_own_quarantined_gen_rejected_at_store_and_l2(self) -> None:
        """Pass 16 P1-2: Public session A belongs to quarantined generation G1, owns a tool event
        on clean G2, and submits a bundle pointing ONLY to G2 -> rejected at BOTH
        record_evidence_bundle AND L2."""
        from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard

        t0 = 1712000000000
        guard = PrivacyGuard()
        raw_g2 = b'{"tool":"read","clean":"g2-only"}\n'
        sha_g2 = hashlib.sha256(raw_g2).hexdigest()

        with WarehouseStore(":memory:", promotion_verifier=_verify_promoted_bundle_proof) as st:
            st.upsert_device("dev-p16-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p16-2", "dev-p16-2", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g1 = st.register_source_generation(
                "dev-p16-2", "pi_session", "g1-quar.jsonl", _sha256("fl-p16-g1"),
                "rsi-source://dev-p16-2/pi_session/g1-quar.jsonl", "b-p16-2",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_g2 = st.register_source_generation(
                "dev-p16-2", "pi_session", "g2-clean.jsonl", _sha256("fl-p16-g2"),
                "rsi-source://dev-p16-2/pi_session/g2-clean.jsonl", "b-p16-2",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            # Quarantine G1 via a quarantined session on G1
            st.upsert_session(
                "dev-p16-2", "pi", "sess-p16-quar-g1", "work", "work_quarantine", mh_sk,
                t0, gen_g1, _sha256("quar-g1"), "b-p16-2",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=50,
            )
            # Public session A belongs to G1, but owns a tool event on clean G2
            sess_pub = st.upsert_session(
                "dev-p16-2", "pi", "sess-p16-pub-a", "public", "global_public", mh_sk,
                t0 + 100, gen_g1, _sha256("pub-a-g1"), "b-p16-2",
                event_date_cst="2024-04-02", byte_offset_start=50, byte_offset_end=100,
            )
            st.upsert_tool_event(
                sess_pub, "dev-p16-2", "pi", "tc-p16-g2", t0 + 200, "read",
                gen_g2, sha_g2, "b-p16-2",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=len(raw_g2),
            )

            # Export draft and keep ONLY clean G2's tool-event pointer
            wh = RSIWarehouse(st)
            draft = wh.export_evidence_draft(
                session_ref=sess_pub,
                eval_kind="skill_edit_review",
                user_intent="G2-only pointer for G1-bound session",
            )
            wire = draft.to_wire_dict()
            g2_ptr = {
                "kind": "raw_pointer",
                "refId": "ref-g2-clean",
                "sourceGenerationId": str(gen_g2),
                "contentSha256": sha_g2,
                "pointerUri": "rsi-source://dev-p16-2/pi_session/g2-clean.jsonl",
                "byteStart": 0,
                "byteEnd": len(raw_g2),
            }
            wire["artifacts"]["rawPointers"] = [g2_ptr]
            wire["dossier"]["rawPointers"] = [dict(g2_ptr)]
            resolver = InMemoryEvidenceResolver()
            resolver.register(
                "ref-g2-clean", raw_g2,
                device_id="dev-p16-2", privacy_tier="public", scope_id="global_public",
            )
            promoted = guard.promote_draft(wire, evidence_resolver=resolver, bundle_id="eb-p16-g2-only")
            promoted_json = json.dumps(promoted.to_wire_dict(), sort_keys=True, separators=(",", ":"))

            # 1. Registration MUST fail closed with Bound session belongs to quarantined generation
            with self.assertRaisesRegex(ValueError, "Bound session belongs to quarantined generation"):
                st.record_evidence_bundle(
                    promoted_json, "b-p16-2", promotion_proof=promoted, source_session_sk=sess_pub
                )

            # 2. Even if SQL-imported bypassing store, L2 MUST reject it fail-closed
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p16-g2-only', 'skill_edit_review', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p16-2', ?)
                """,
                (_sha256("eb-p16-g2-only"), promoted_json, t0 + 300, sess_pub),
            )
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    scorer_slug, judgement_natural_id, skill_slug, privacy_tier, scope_id,
                    session_sk, device_id, judge_model_harness_sk, verdict, label, score, passed,
                    evidence_complete, evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, ingest_batch_id
                ) VALUES (
                    'scorer-p16', 'j-p16-2', 'skill-p16', 'public', 'global_public',
                    ?, 'dev-p16-2', ?, 'scored', 'pass', 0.9, 1,
                    1, 'eb-p16-g2-only', ?, ?, '2024-04-02', 'b-p16-2'
                )
                """,
                (sess_pub, mh_sk, t0 + 300, t0 + 300),
            )
            st._conn.commit()

            wh = RSIWarehouse(st)
            res = wh.run_query("session_grain_summary", level="L2", filters={"device_id": "dev-p16-2"})
            self.assertEqual(res["raw_pointers"], [])
            self.assertEqual(res["verified_artifacts"], [])
            self.assertEqual(res["l2_status"], "unavailable_unverified_evidence")

    def test_p1_pass16_sql_trigger_span_truncated_revokes_null_session_sk_dossier_session_key(self) -> None:
        """Pass 16 P1-3: Direct SQL INSERT of a source_session_sk=NULL bundle with dossier.sessionKey
        matching session A, followed by direct SQL UPDATE fact_session SET span_truncated=1 ->
        trg_fact_session_truncated_revoke_bundles MUST set is_revoked=1 immediately."""
        t0 = 1712000000000
        with WarehouseStore(":memory:") as st:
            st.upsert_device("dev-p16-3", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p16-3", "dev-p16-3", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p16-3", "pi_session", "trunc-p16-3.jsonl", _sha256("fl-p16-3"),
                "rsi-source://dev-p16-3/pi_session/trunc-p16-3.jsonl", "b-p16-3",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p16-3", "pi", "sess-p16-trunc-null", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("sess-p16-3"), "b-p16-3",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=100,
                span_truncated=0,
            )
            null_sk_payload = {
                "schemaVersion": "rsi-spec/v1",
                "bundleId": "eb-p16-null-sk",
                "deviceId": "dev-p16-3",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "dossier": {
                    "sessionKey": {
                        "deviceId": "dev-p16-3",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p16-trunc-null",
                    },
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "zeroPiiVerified": True,
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p16-3",
                            "sourceGenerationId": str(gen_id),
                            "contentSha256": _sha256("sess-p16-3"),
                            "pointerUri": "rsi-source://dev-p16-3/pi_session/trunc-p16-3.jsonl",
                            "byteStart": 0,
                            "byteEnd": 100,
                        }
                    ],
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p16-null-sk', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p16-3', NULL)
                """,
                (_sha256("eb-p16-null-sk"), json.dumps(null_sk_payload), t0),
            )
            st._conn.commit()

            # Verify source_session_sk is genuinely NULL and is_revoked is 0 before SQL update
            pre = st._conn.execute(
                "SELECT source_session_sk, is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'eb-p16-null-sk'"
            ).fetchone()
            self.assertIsNone(pre["source_session_sk"])
            self.assertEqual(int(pre["is_revoked"]), 0)

            # Direct SQL UPDATE fact_session SET span_truncated = 1
            st._conn.execute(
                "UPDATE fact_session SET span_truncated = 1 WHERE session_sk = ?",
                (sess_sk,),
            )
            st._conn.commit()

            post = st._conn.execute(
                "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'eb-p16-null-sk'"
            ).fetchone()
            self.assertEqual(int(post["is_revoked"]), 1)

    def test_p1_pass16_quarantine_trigger_handles_non_object_raw_pointer_entries_without_malformed_json(self) -> None:
        """Pass 16 P1-4: A valid JSON object dwd_evidence_bundle whose rawPointers array contains
        a plain string ('not-an-object') MUST NOT cause trg_ods_generation_quarantine_revoke_bundles
        to throw 'malformed JSON'; committing a quarantined session on generation G MUST succeed
        and revoke valid sibling bundles on G."""
        t0 = 1712000000000
        with WarehouseStore(":memory:") as st:
            st.upsert_device("dev-p16-4", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p16-4", "dev-p16-4", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g = st.register_source_generation(
                "dev-p16-4", "pi_session", "g-p16-4.jsonl", _sha256("fl-p16-4"),
                "rsi-source://dev-p16-4/pi_session/g-p16-4.jsonl", "b-p16-4",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            # Bundle 1: valid JSON object with non-object string entries in rawPointers arrays
            weird_payload = {
                "bundleId": "eb-p16-non-obj-ptr",
                "rawPointers": ["not-an-object", 42, None, True],
                "dossier": {"rawPointers": ["not-an-object"]},
                "artifacts": {"rawPointers": ["not-an-object"]},
            }
            # Bundle 2: valid sibling bundle referencing generation G
            valid_sibling_payload = {
                "bundleId": "eb-p16-valid-sibling",
                "artifacts": {
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-valid",
                            "sourceGenerationId": str(gen_g),
                            "contentSha256": _sha256("sib-p16-4"),
                            "pointerUri": "rsi-source://dev-p16-4/pi_session/g-p16-4.jsonl",
                            "byteStart": 0,
                            "byteEnd": 64,
                        }
                    ]
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES
                    ('eb-p16-non-obj-ptr', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p16-4', NULL),
                    ('eb-p16-valid-sibling', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p16-4', NULL)
                """,
                (
                    _sha256("eb-p16-non-obj-ptr"), json.dumps(weird_payload), t0,
                    _sha256("eb-p16-valid-sibling"), json.dumps(valid_sibling_payload), t0,
                ),
            )
            st._conn.commit()

            # Insert a quarantined session on generation G -> triggers ods_generation_quarantine INSERT
            # and trg_ods_generation_quarantine_revoke_bundles; MUST succeed with ZERO malformed JSON error
            st.upsert_session(
                "dev-p16-4", "pi", "sess-p16-quar", "work", "work_quarantine", mh_sk,
                t0 + 100, gen_g, _sha256("quar-p16-4"), "b-p16-4",
                event_date_cst="2024-04-02", byte_offset_start=0, byte_offset_end=64,
            )

            q_row = st._conn.execute(
                "SELECT generation_id FROM ods_generation_quarantine WHERE generation_id = ?",
                (gen_g,),
            ).fetchone()
            self.assertIsNotNone(q_row)

            sib_row = st._conn.execute(
                "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'eb-p16-valid-sibling'"
            ).fetchone()
            self.assertEqual(int(sib_row["is_revoked"]), 1)

            weird_row = st._conn.execute(
                "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'eb-p16-non-obj-ptr'"
            ).fetchone()
            self.assertEqual(int(weird_row["is_revoked"]), 0)

    def test_p1_pass17_quarantine_revokes_null_fk_session_key_and_session_move_to_quarantined_gen(self) -> None:
        """Pass 17 P1-1:
        (a) A source_session_sk=NULL dossier.sessionKey-bound bundle whose pointers cite clean G2
            is revoked when its session's own G1 enters ods_generation_quarantine.
        (b) A source_session_sk-bound (and NULL-FK sessionKey-bound) bundle is revoked when its
            session is moved via direct SQL or upsert_session onto an ALREADY-quarantined generation."""
        t0 = 1712100000000
        with WarehouseStore(":memory:") as st:
            st.upsert_device("dev-p17-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p17-1", "dev-p17-1", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g1 = st.register_source_generation(
                "dev-p17-1", "pi_session", "g1-p17-1.jsonl", _sha256("fl-g1-p17-1"),
                "rsi-source://dev-p17-1/pi_session/g1-p17-1.jsonl", "b-p17-1",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_g2 = st.register_source_generation(
                "dev-p17-1", "pi_session", "g2-p17-1.jsonl", _sha256("fl-g2-p17-1"),
                "rsi-source://dev-p17-1/pi_session/g2-p17-1.jsonl", "b-p17-1",
                agent_host="pi", first_seen_utc_ms=t0 + 10,
            )

            # (a) Public session A on G1, tool event on clean G2
            sess_a = st.upsert_session(
                "dev-p17-1", "pi", "sess-p17-a", "public", "global_public", mh_sk,
                t0 + 100, gen_g1, _sha256("sess-a-p17"), "b-p17-1",
                event_date_cst="2024-04-03", byte_offset_start=0, byte_offset_end=80,
            )
            st.upsert_tool_event(
                sess_a, "dev-p17-1", "pi", "tc-p17-a", t0 + 120, "bash",
                gen_g2, _sha256("tc-a-p17"), "b-p17-1",
                event_date_cst="2024-04-03", byte_offset_start=0, byte_offset_end=40,
            )
            null_fk_a_payload = {
                "bundleId": "eb-p17-a-null-fk",
                "deviceId": "dev-p17-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "dossier": {
                    "zeroPiiVerified": True,
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p17-1",
                    "sessionKey": {
                        "deviceId": "dev-p17-1",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p17-a",
                    },
                    "rawPointers": [
                        {
                            "kind": "tool_event",
                            "refId": "tc-p17-a",
                            "sourceGenerationId": str(gen_g2),
                            "contentSha256": _sha256("tc-a-p17"),
                            "pointerUri": "rsi-source://dev-p17-1/pi_session/g2-p17-1.jsonl",
                            "byteStart": 0,
                            "byteEnd": 40,
                        }
                    ],
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p17-a-null-fk', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p17-1', NULL)
                """,
                (_sha256("eb-p17-a-null-fk"), json.dumps(null_fk_a_payload), t0 + 150),
            )
            st._conn.commit()

            # Quarantine G1 via direct SQL insert into ods_generation_quarantine
            st._conn.execute(
                "INSERT INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason) VALUES (?, ?, 'test_p17_g1')",
                (gen_g1, t0 + 200),
            )
            st._conn.commit()

            # NULL-FK dossier.sessionKey bundle on session A MUST be revoked even though its pointer only cited clean G2
            rev_a = st._conn.execute(
                "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'eb-p17-a-null-fk'"
            ).fetchone()
            self.assertEqual(int(rev_a["is_revoked"]), 1)

            # (b) Sessions B1 and B2 start on clean G2 with active bundles, then move onto ALREADY-quarantined G1
            sess_b1 = st.upsert_session(
                "dev-p17-1", "pi", "sess-p17-b1", "public", "global_public", mh_sk,
                t0 + 300, gen_g2, _sha256("sess-b1-p17"), "b-p17-1",
                event_date_cst="2024-04-03", byte_offset_start=100, byte_offset_end=180,
            )
            sess_b2 = st.upsert_session(
                "dev-p17-1", "pi", "sess-p17-b2", "public", "global_public", mh_sk,
                t0 + 310, gen_g2, _sha256("sess-b2-p17"), "b-p17-1",
                event_date_cst="2024-04-03", byte_offset_start=200, byte_offset_end=280,
            )
            b1_payload = {
                "bundleId": "eb-p17-b1-fk",
                "evalKind": "candidate_admission",
                "deviceId": "dev-p17-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "scorable": True,
                "assembledAtUtcMs": t0 + 320,
                "dossier": {
                    "zeroPiiVerified": True,
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p17-1",
                    "sessionKey": {
                        "deviceId": "dev-p17-1",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p17-b1",
                    },
                    "rawPointers": [
                        {
                            "kind": "session_excerpt",
                            "refId": "sess-p17-b1",
                            "sourceGenerationId": str(gen_g2),
                            "contentSha256": _sha256("sess-b1-p17"),
                            "pointerUri": "rsi-source://dev-p17-1/pi_session/g2-p17-1.jsonl",
                            "byteStart": 100,
                            "byteEnd": 180,
                        }
                    ],
                },
            }
            b2_fk_payload = {
                "bundleId": "eb-p17-b2-fk",
                "evalKind": "candidate_admission",
                "deviceId": "dev-p17-1",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "scorable": True,
                "assembledAtUtcMs": t0 + 330,
                "dossier": {
                    "zeroPiiVerified": True,
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p17-1",
                    "sessionKey": {
                        "deviceId": "dev-p17-1",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p17-b2",
                    },
                    "rawPointers": [
                        {
                            "kind": "session_excerpt",
                            "refId": "sess-p17-b2",
                            "sourceGenerationId": str(gen_g2),
                            "contentSha256": _sha256("sess-b2-p17"),
                            "pointerUri": "rsi-source://dev-p17-1/pi_session/g2-p17-1.jsonl",
                            "byteStart": 200,
                            "byteEnd": 280,
                        }
                    ],
                },
            }
            b2_null_payload = {**b2_fk_payload, "bundleId": "eb-p17-b2-null-fk"}
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES
                    ('eb-p17-b1-fk', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p17-1', ?),
                    ('eb-p17-b2-fk', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p17-1', ?),
                    ('eb-p17-b2-null-fk', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p17-1', NULL)
                """,
                (
                    _sha256("eb-p17-b1-fk"), json.dumps(b1_payload), t0 + 320, sess_b1,
                    _sha256("eb-p17-b2-fk"), json.dumps(b2_fk_payload), t0 + 330, sess_b2,
                    _sha256("eb-p17-b2-null-fk"), json.dumps(b2_null_payload), t0 + 340,
                ),
            )
            st._conn.commit()

            # Direct SQL UPDATE moving B1 to already-quarantined G1 -> trigger revokes B1's bundle
            st._conn.execute(
                "UPDATE fact_session SET source_generation_id = ? WHERE session_sk = ?",
                (gen_g1, sess_b1),
            )
            st._conn.commit()
            rev_b1 = st._conn.execute(
                "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = 'eb-p17-b1-fk'"
            ).fetchone()
            self.assertEqual(int(rev_b1["is_revoked"]), 1)

            # upsert_session moving B2 to already-quarantined G1 -> revokes BOTH FK and NULL-FK bundles
            st.upsert_session(
                "dev-p17-1", "pi", "sess-p17-b2", "public", "global_public", mh_sk,
                t0 + 310, gen_g1, _sha256("sess-b2-p17"), "b-p17-1",
                event_date_cst="2024-04-03", byte_offset_start=200, byte_offset_end=280,
                updated_at_utc_ms=t0 + 400,
            )
            for bid in ("eb-p17-b2-fk", "eb-p17-b2-null-fk"):
                rev_row = st._conn.execute(
                    "SELECT is_revoked FROM dwd_evidence_bundle WHERE evidence_bundle_id = ?",
                    (bid,),
                ).fetchone()
                self.assertEqual(int(rev_row["is_revoked"]), 1, f"{bid} must be revoked")

    def test_p1_pass17_fractional_byte_offsets_rejected_by_sql_check(self) -> None:
        """Pass 17 P1-2: Fractional offsets (0.5, 10.5) MUST be rejected by SQLite CHECK
        constraints on fact_session, fact_tool_event, and fact_skill_exposure."""
        t0 = 1712110000000
        with WarehouseStore(":memory:") as st:
            st.upsert_device("dev-p17-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p17-2", "dev-p17-2", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_id = st.register_source_generation(
                "dev-p17-2", "pi_session", "g-p17-2.jsonl", _sha256("fl-p17-2"),
                "rsi-source://dev-p17-2/pi_session/g-p17-2.jsonl", "b-p17-2",
                agent_host="pi", first_seen_utc_ms=t0,
            )

            # 1. fact_session rejects fractional (0.5, 10.5)
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_session (
                        device_id, agent_host, external_session_id,
                        privacy_tier, scope_id, model_harness_sk,
                        started_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, byte_offset_start, byte_offset_end,
                        excerpt_sha256, ingest_batch_id, updated_at_utc_ms
                    ) VALUES ('dev-p17-2', 'pi', 'sess-frac', 'public', 'global_public', ?, ?, ?, '2024-04-03', ?, 0.5, 10.5, ?, 'b-p17-2', ?)
                    """,
                    (mh_sk, t0, t0, gen_id, _sha256("sess-frac"), t0),
                )

            # Valid integer session succeeds
            sess_sk = st.upsert_session(
                "dev-p17-2", "pi", "sess-int", "public", "global_public", mh_sk,
                t0, gen_id, _sha256("sess-int"), "b-p17-2",
                event_date_cst="2024-04-03", byte_offset_start=0, byte_offset_end=10,
            )

            # 2. fact_tool_event rejects fractional (0.5, 10.5)
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_tool_event (
                        session_sk, device_id, agent_host, tool_call_natural_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, tool_name,
                        source_generation_id, byte_offset_start, byte_offset_end,
                        excerpt_sha256, ingest_batch_id
                    ) VALUES (?, 'dev-p17-2', 'pi', 'tc-frac', ?, ?, '2024-04-03', 'bash', ?, 0.5, 10.5, ?, 'b-p17-2')
                    """,
                    (sess_sk, t0 + 10, t0 + 10, gen_id, _sha256("tc-frac")),
                )

            # 3. fact_skill_exposure rejects fractional (0.5, 10.5)
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_skill_exposure (
                        session_sk, device_id, agent_host, exposure_natural_id,
                        privacy_tier, scope_id, skill_slug,
                        skill_version_sk, version_resolution_status, model_harness_sk,
                        exposure_kind, occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        source_generation_id, byte_offset_start, byte_offset_end,
                        excerpt_sha256, ingest_batch_id
                    ) VALUES (?, 'dev-p17-2', 'pi', 'exp-frac', 'public', 'global_public', 'sk-p17', NULL, 'unknown_historical', ?, 'skill_md', ?, ?, '2024-04-03', ?, 0.5, 10.5, ?, 'b-p17-2')
                    """,
                    (sess_sk, mh_sk, t0 + 20, t0 + 20, gen_id, _sha256("exp-frac")),
                )

    def test_p1_pass17_l2_rejects_rotated_or_purged_generation_for_session_and_pointer(self) -> None:
        """Pass 17 P1-3: Register a verified bundle on generation G1 (available), then rotate/retire
        G1 (retention_status='rotated') -> L2 MUST return [] / unavailable_unverified_evidence."""
        t0 = 1712120000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p17-3", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p17-3", "dev-p17-3", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_g1 = st.register_source_generation(
                "dev-p17-3", "pi_session", "g1-p17-3.jsonl", _sha256("fl-g1-p17-3"),
                "rsi-source://dev-p17-3/pi_session/g1-p17-3.jsonl", "b-p17-3",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            sess_sk = st.upsert_session(
                "dev-p17-3", "pi", "sess-p17-3", "public", "global_public", mh_sk,
                t0 + 100, gen_g1, _sha256("sess-p17-3"), "b-p17-3",
                event_date_cst="2024-04-03", byte_offset_start=0, byte_offset_end=120,
            )
            bundle_payload = {
                "bundleId": "eb-p17-3",
                "deviceId": "dev-p17-3",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "dossier": {
                    "zeroPiiVerified": True,
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p17-3",
                    "sessionKey": {
                        "deviceId": "dev-p17-3",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p17-3",
                    },
                    "rawPointers": [
                        {
                            "kind": "session_excerpt",
                            "refId": "sess-p17-3",
                            "sourceGenerationId": str(gen_g1),
                            "contentSha256": _sha256("sess-p17-3"),
                            "pointerUri": "rsi-source://dev-p17-3/pi_session/g1-p17-3.jsonl",
                            "byteStart": 0,
                            "byteEnd": 120,
                        }
                    ],
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p17-3', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p17-3', ?)
                """,
                (_sha256("eb-p17-3"), json.dumps(bundle_payload), t0 + 150, sess_sk),
            )
            st._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug,
                    privacy_tier, scope_id, target_kind, action_scope, requires_owner,
                    evaluation_state, deployment_state, evidence_bundle_id,
                    observed_at_utc_ms, updated_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES ('out-p17-3', 'cand-p17-3', 'fast_sql', 'sk-p17-3',
                          'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0,
                          'observed', 'unchanged', 'eb-p17-3', ?, ?, '2024-04-03', 'b-p17-3')
                """,
                (t0 + 160, t0 + 160),
            )
            st._conn.commit()

            # While G1 is 'available', L2 returns verified_evidence_available
            res_avail = wh.run_query("v_ads_active_evolution_queue", level="L2", filters={"privacy_tier": "public"})
            self.assertEqual(res_avail["l2_status"], "verified_evidence_available")
            self.assertEqual(len(res_avail["raw_pointers"]), 1)

            # Rotate/retire G1 (retention_status='rotated') -> L2 MUST fail closed
            retired = st.retire_source_generation_on_rotation(
                "dev-p17-3", "pi_session", "g1-p17-3.jsonl", "b-p17-3",
                updated_at_utc_ms=t0 + 200,
            )
            self.assertEqual(retired, 1)
            res_rot = wh.run_query("v_ads_active_evolution_queue", level="L2", filters={"privacy_tier": "public"})
            self.assertEqual(res_rot["raw_pointers"], [])
            self.assertEqual(res_rot["l2_status"], "unavailable_unverified_evidence")

    def test_p1_pass17_l2_non_throwing_canonical_gen_id_parser_skips_unicode_digit_and_returns_sibling(self) -> None:
        """Pass 17 P1-4: Seed a quarantined generation + a malformed bundle with sourceGenerationId='²'
        + a valid sibling verified bundle -> L2 MUST succeed without crashing and return the valid sibling."""
        t0 = 1712130000000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p17-4", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p17-4", "dev-p17-4", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen_q = st.register_source_generation(
                "dev-p17-4", "pi_session", "q-p17-4.jsonl", _sha256("fl-q-p17-4"),
                "rsi-source://dev-p17-4/pi_session/q-p17-4.jsonl", "b-p17-4",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen_ok = st.register_source_generation(
                "dev-p17-4", "pi_session", "ok-p17-4.jsonl", _sha256("fl-ok-p17-4"),
                "rsi-source://dev-p17-4/pi_session/ok-p17-4.jsonl", "b-p17-4",
                agent_host="pi", first_seen_utc_ms=t0 + 10,
            )
            # Seed a quarantined generation so quarantined_gen_ids is non-empty
            st._conn.execute(
                "INSERT INTO ods_generation_quarantine (generation_id, first_quarantined_utc_ms, reason) VALUES (?, ?, 'test_p17_4')",
                (gen_q, t0 + 20),
            )
            st._conn.commit()

            # Malformed bundle with Unicode superscript '²' as sourceGenerationId (inserted via direct SQL)
            bad_payload = {
                "bundleId": "eb-p17-4-unicode",
                "deviceId": "dev-p17-4",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "artifacts": {
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-unicode",
                            "sourceGenerationId": "²",
                            "contentSha256": _sha256("unicode-p17-4"),
                            "pointerUri": "rsi-source://dev-p17-4/pi_session/ok-p17-4.jsonl",
                            "byteStart": 0,
                            "byteEnd": 32,
                        }
                    ]
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p17-4-unicode', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p17-4', NULL)
                """,
                (_sha256("eb-p17-4-unicode"), json.dumps(bad_payload), t0 + 50),
            )
            st._conn.commit()
            st._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug,
                    privacy_tier, scope_id, target_kind, action_scope, requires_owner,
                    evaluation_state, deployment_state, evidence_bundle_id,
                    observed_at_utc_ms, updated_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES ('out-p17-4-bad', 'cand-p17-4-bad', 'fast_sql', 'sk-p17-4-bad',
                          'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0,
                          'observed', 'unchanged', 'eb-p17-4-unicode', ?, ?, '2024-04-03', 'b-p17-4')
                """,
                (t0 + 60, t0 + 60),
            )
            st._conn.commit()

            # Valid sibling verified bundle on clean available gen_ok
            sess_ok = st.upsert_session(
                "dev-p17-4", "pi", "sess-p17-4-ok", "public", "global_public", mh_sk,
                t0 + 100, gen_ok, _sha256("sess-ok-p17-4"), "b-p17-4",
                event_date_cst="2024-04-03", byte_offset_start=0, byte_offset_end=96,
            )
            ok_payload = {
                "bundleId": "eb-p17-4-valid",
                "deviceId": "dev-p17-4",
                "privacyTier": "public",
                "scopeId": "global_public",
                "zeroPiiVerified": True,
                "evidenceComplete": True,
                "dossier": {
                    "zeroPiiVerified": True,
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p17-4",
                    "sessionKey": {
                        "deviceId": "dev-p17-4",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p17-4-ok",
                    },
                    "rawPointers": [
                        {
                            "kind": "session_excerpt",
                            "refId": "sess-p17-4-ok",
                            "sourceGenerationId": str(gen_ok),
                            "contentSha256": _sha256("sess-ok-p17-4"),
                            "pointerUri": "rsi-source://dev-p17-4/pi_session/ok-p17-4.jsonl",
                            "byteStart": 0,
                            "byteEnd": 96,
                        }
                    ],
                },
            }
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES ('eb-p17-4-valid', 'candidate_admission', 'public', 'global_public', 1, 1, 1, 1, ?, ?, ?, 'b-p17-4', ?)
                """,
                (_sha256("eb-p17-4-valid"), json.dumps(ok_payload), t0 + 110, sess_ok),
            )
            st._conn.execute(
                """
                INSERT INTO fact_evolution_outcome (
                    outcome_id, candidate_id, origin_source, skill_slug,
                    privacy_tier, scope_id, target_kind, action_scope, requires_owner,
                    evaluation_state, deployment_state, evidence_bundle_id,
                    observed_at_utc_ms, updated_at_utc_ms, event_date_cst, ingest_batch_id
                ) VALUES ('out-p17-4-ok', 'cand-p17-4-ok', 'fast_sql', 'sk-p17-4-ok',
                          'public', 'global_public', 'public_skill', 'in_skill_autonomous', 0,
                          'observed', 'unchanged', 'eb-p17-4-valid', ?, ?, '2024-04-03', 'b-p17-4')
                """,
                (t0 + 120, t0 + 120),
            )
            st._conn.commit()

            # L2 query MUST succeed without throwing and return the valid sibling bundle
            res = wh.run_query("v_ads_active_evolution_queue", level="L2", filters={"privacy_tier": "public"})
            self.assertEqual(res["l2_status"], "verified_evidence_available")
            self.assertEqual(len(res["raw_pointers"]), 1)
            self.assertEqual(res["raw_pointers"][0]["bundleId"], "eb-p17-4-valid")
            self.assertEqual(res["raw_pointers"][0]["sourceGenerationId"], str(gen_ok))

    def test_p1_pass18_strict_exact_int_and_sql_typeof_checks(self) -> None:
        """Pass 18 P1-1: Strict exact-int validation (zero int(0.5)/int(True) coercion)
        in store.py & warehouse.py + SQLite typeof(...)='integer' on remaining integer columns."""
        t0 = 1712110000000

        class _IntSub(int):
            pass

        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p18-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p18-1", "dev-p18-1", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen1 = st.register_source_generation(
                "dev-p18-1", "pi_session", "s-p18-1.jsonl", _sha256("fl-p18-1"),
                "rsi-source://dev-p18-1/pi_session/s-p18-1.jsonl", "b-p18-1",
                agent_host="pi", first_seen_utc_ms=t0,
            )

            # (a) Python-layer strict exact-int rejection (no int(0.5) / int(True) / int subclass coercion)
            with self.assertRaises(ValueError):
                st.upsert_session(
                    "dev-p18-1", "pi", "sess-p18-float", "public", "global_public", mh_sk,
                    t0, gen1, _sha256("sess-p18-float"), "b-p18-1",
                    byte_offset_start=0.5,  # type: ignore[arg-type]
                    byte_offset_end=10,
                )
            with self.assertRaises(ValueError):
                st.upsert_session(
                    "dev-p18-1", "pi", "sess-p18-bool", "public", "global_public", mh_sk,
                    t0, gen1, _sha256("sess-p18-bool"), "b-p18-1",
                    span_truncated=True,  # type: ignore[arg-type]
                )
            with self.assertRaises(ValueError):
                st.upsert_session(
                    "dev-p18-1", "pi", "sess-p18-sub", "public", "global_public", mh_sk,
                    t0, gen1, _sha256("sess-p18-sub"), "b-p18-1",
                    turn_count=_IntSub(1),
                )

            sess_sk = st.upsert_session(
                "dev-p18-1", "pi", "sess-p18-ok", "public", "global_public", mh_sk,
                t0, gen1, _sha256("sess-p18-ok"), "b-p18-1",
                byte_offset_start=0, byte_offset_end=64,
            )

            with self.assertRaises(ValueError):
                st.upsert_tool_event(
                    sess_sk, "dev-p18-1", "pi", "tc-p18-bool", t0 + 10, "bash",
                    gen1, _sha256("tc-p18-bool"), "b-p18-1",
                    byte_offset_start=True,  # type: ignore[arg-type]
                    byte_offset_end=32,
                )
            with self.assertRaises(ValueError):
                st.upsert_tool_event(
                    sess_sk, "dev-p18-1", "pi", "tc-p18-dur", t0 + 10, "bash",
                    gen1, _sha256("tc-p18-dur"), "b-p18-1",
                    duration_ms=12.5,  # type: ignore[arg-type]
                )
            with self.assertRaises(ValueError):
                st.upsert_skill_exposure(
                    sess_sk, "dev-p18-1", "pi", "exp-p18-float", "sk-p18",
                    "public", "global_public", mh_sk, "skill_md", t0 + 20,
                    gen1, _sha256("exp-p18-float"), "b-p18-1",
                    post_exposure_errors=0.5,  # type: ignore[arg-type]
                )
            with self.assertRaises(ValueError):
                st.upsert_info_flow_event(
                    "dev-p18-1", "daily_brief", "ife-p18-bool", "stale_feed", "p2",
                    "public", "global_public", t0 + 30, "b-p18-1",
                    byte_offset_end=True,  # type: ignore[arg-type]
                )

            # warehouse.ingest with byte_offset_start=0.5 MUST raise ValueError
            with self.assertRaises(ValueError):
                wh.ingest(
                    {
                        "batch_id": "b-p18-ingest-float",
                        "device_id": "dev-p18-1",
                        "collector_name": "test-collector",
                        "collector_version": "1.0.0",
                        "started_at_utc_ms": t0 + 40,
                        "finished_at_utc_ms": t0 + 50,
                        "sessions": [
                            {
                                "device_id": "dev-p18-1",
                                "agent_host": "pi",
                                "external_session_id": "sess-p18-ingest-float",
                                "privacy_tier": "public",
                                "scope_id": "global_public",
                                "model_harness_sk": mh_sk,
                                "started_at_utc_ms": t0 + 40,
                                "source_generation_id": gen1,
                                "excerpt_sha256": _sha256("sess-p18-ingest-float"),
                                "byte_offset_start": 0.5,
                                "byte_offset_end": 10,
                            }
                        ],
                    }
                )

            # (b) Direct SQL INSERT with non-integer types MUST raise sqlite3.IntegrityError
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_tool_event (
                        session_sk, device_id, agent_host, tool_call_natural_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        tool_name, duration_ms, source_generation_id,
                        byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id
                    ) VALUES (?, 'dev-p18-1', 'pi', 'tc-p18-sql-dur', ?, ?, '2024-04-03',
                              'bash', 'not-a-number', ?, 0, 10, ?, 'b-p18-1')
                    """,
                    (sess_sk, t0 + 60, t0 + 60, gen1, _sha256("tc-p18-sql-dur")),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_tool_event (
                        session_sk, device_id, agent_host, tool_call_natural_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        tool_name, exit_code, source_generation_id,
                        byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id
                    ) VALUES (?, 'dev-p18-1', 'pi', 'tc-p18-sql-ec', ?, ?, '2024-04-03',
                              'bash', 'bad-exit', ?, 0, 10, ?, 'b-p18-1')
                    """,
                    (sess_sk, t0 + 61, t0 + 61, gen1, _sha256("tc-p18-sql-ec")),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_session (
                        device_id, agent_host, external_session_id,
                        privacy_tier, scope_id, model_harness_sk,
                        started_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        turn_count, source_generation_id,
                        byte_offset_start, byte_offset_end, excerpt_sha256,
                        ingest_batch_id, updated_at_utc_ms
                    ) VALUES ('dev-p18-1', 'pi', 'sess-p18-sql-turns',
                              'public', 'global_public', ?, ?, ?, '2024-04-03',
                              1.5, ?, 0, 10, ?, 'b-p18-1', ?)
                    """,
                    (mh_sk, t0 + 62, t0 + 62, gen1, _sha256("sess-p18-sql-turns"), t0 + 62),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_skill_exposure (
                        session_sk, device_id, agent_host, exposure_natural_id,
                        skill_slug, privacy_tier, scope_id,
                        version_resolution_status, model_harness_sk, exposure_kind,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        exposure_tokens, source_generation_id,
                        byte_offset_start, byte_offset_end, excerpt_sha256, ingest_batch_id
                    ) VALUES (?, 'dev-p18-1', 'pi', 'exp-p18-sql-tok',
                              'sk-p18', 'public', 'global_public',
                              'unknown_historical', ?, 'skill_md', ?, ?, '2024-04-03',
                              'bad-tokens', ?, 0, 10, ?, 'b-p18-1')
                    """,
                    (sess_sk, mh_sk, t0 + 63, t0 + 63, gen1, _sha256("exp-p18-sql-tok")),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_info_flow_event (
                        device_id, channel_name, flow_event_natural_id, anomaly_kind,
                        severity, privacy_tier, scope_id,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        byte_offset_start, byte_offset_end, ingest_batch_id
                    ) VALUES ('dev-p18-1', 'daily_brief', 'ife-p18-sql-off', 'stale_feed',
                              'p2', 'public', 'global_public', ?, ?, '2024-04-03',
                              0.5, 10, 'b-p18-1')
                    """,
                    (t0 + 64, t0 + 64),
                )

    def test_p1_pass18_retired_generation_blocked_at_bundle_record_and_scorer_judgement(self) -> None:
        """Pass 18 P1-2: Require ods_source_generation.retention_status='available' at
        record_evidence_bundle AND before accepting a new scored fact_scorer_judgement."""
        t0 = 1712120000000
        guard = PrivacyGuard()
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.set_promotion_verifier(_verify_promoted_bundle_proof)
            st.upsert_device("dev-p18-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", "jsonl", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-sonnet-4", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p18-2", "dev-p18-2", "test-collector", "1.0.0", started_at_utc_ms=t0)
            gen1 = st.register_source_generation(
                "dev-p18-2", "pi_session", "g1-p18-2.jsonl", _sha256("fl-g1-p18-2"),
                "rsi-source://dev-p18-2/pi_session/g1-p18-2.jsonl", "b-p18-2",
                agent_host="pi", first_seen_utc_ms=t0,
            )
            gen2 = st.register_source_generation(
                "dev-p18-2", "pi_session", "g2-p18-2.jsonl", _sha256("fl-g2-p18-2"),
                "rsi-source://dev-p18-2/pi_session/g2-p18-2.jsonl", "b-p18-2",
                agent_host="pi", first_seen_utc_ms=t0 + 10,
            )
            sess1 = st.upsert_session(
                "dev-p18-2", "pi", "sess-p18-2-a", "public", "global_public", mh_sk,
                t0 + 20, gen1, _sha256("evidence-bytes-ref-p18-2-a"), "b-p18-2",
                event_date_cst="2024-04-03", byte_offset_start=0, byte_offset_end=80,
            )
            sess2 = st.upsert_session(
                "dev-p18-2", "pi", "sess-p18-2-b", "public", "global_public", mh_sk,
                t0 + 30, gen2, _sha256("evidence-bytes-ref-p18-2-b"), "b-p18-2",
                event_date_cst="2024-04-03", byte_offset_start=0, byte_offset_end=80,
            )

            # (a) Promote a bundle BEFORE rotation, then retire gen1 -> record_evidence_bundle MUST raise ValueError
            draft_before_rot = {
                "schemaVersion": "rsi-spec/v1",
                "draftId": "draft-p18-2-pre-rot",
                "evalKind": "skill_edit_review",
                "deviceId": "dev-p18-2",
                "privacyTier": "public",
                "scopeId": "global_public",
                "sourceObservationIds": ["obs-p18-2-a"],
                "userIntent": "Review skill edit",
                "assembledAtUtcMs": t0 + 40,
                "dossier": {
                    "schemaVersion": "rsi-spec/v1",
                    "dossierId": "dossier-p18-2-a",
                    "userIntent": "Review skill edit",
                    "sessionKey": {
                        "deviceId": "dev-p18-2",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p18-2-a",
                    },
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "startedAtUtcMs": t0 + 20,
                    "endedAtUtcMs": t0 + 30,
                    "turnCount": 1,
                    "isBareChat": False,
                    "toolSummary": {"totalCalls": 0, "errorCalls": 0},
                    "skillExposures": [],
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p18-2-a",
                            "sourceGenerationId": str(gen1),
                            "contentSha256": _sha256("sess-p18-2-a"),
                            "pointerUri": "rsi-source://dev-p18-2/pi_session/g1-p18-2.jsonl",
                            "byteStart": 0,
                            "byteEnd": 80,
                        }
                    ],
                },
                "artifacts": {"diff": "--- a\n+++ b\n", "verifyOutput": "OK", "rawPointers": []},
            }
            pre_rot_json, pre_rot_proof = _promote_draft_with_guard(
                guard, draft_before_rot, bundle_id="eb-p18-2-pre-rot"
            )
            # Also promote a session-less bundle referencing gen1
            sl_json, sl_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p18-2-sl",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p18-2",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p18-2-sl"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0 + 41,
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p18-2-sl",
                                "sourceGenerationId": str(gen1),
                                "contentSha256": _sha256("sess-p18-2-a"),
                                "pointerUri": "rsi-source://dev-p18-2/pi_session/g1-p18-2.jsonl",
                                "byteStart": 0,
                                "byteEnd": 80,
                            }
                        ],
                    },
                },
                bundle_id="eb-p18-2-sl-rot",
            )

            # Retire gen1 -> retention_status = 'rotated'
            retired1 = st.retire_source_generation_on_rotation(
                "dev-p18-2", "pi_session", "g1-p18-2.jsonl", "b-p18-2",
                updated_at_utc_ms=t0 + 50,
            )
            self.assertEqual(retired1, 1)

            with self.assertRaisesRegex(ValueError, "no longer available"):
                st.record_evidence_bundle(
                    pre_rot_json, "b-p18-2", source_session_sk=sess1, promotion_proof=pre_rot_proof
                )
            with self.assertRaisesRegex(ValueError, "no longer available"):
                st.record_evidence_bundle(sl_json, "b-p18-2", promotion_proof=sl_proof)

            # (b) Register a bundle while gen2 is available, then retire gen2,
            #     then inserting a new verdict='scored' fact_scorer_judgement MUST raise sqlite3.IntegrityError!
            avail_draft = {
                "schemaVersion": "rsi-spec/v1",
                "draftId": "draft-p18-2-avail",
                "evalKind": "skill_edit_review",
                "deviceId": "dev-p18-2",
                "privacyTier": "public",
                "scopeId": "global_public",
                "sourceObservationIds": ["obs-p18-2-b"],
                "userIntent": "Review skill edit",
                "assembledAtUtcMs": t0 + 60,
                "dossier": {
                    "schemaVersion": "rsi-spec/v1",
                    "dossierId": "dossier-p18-2-b",
                    "userIntent": "Review skill edit",
                    "sessionKey": {
                        "deviceId": "dev-p18-2",
                        "agentHost": "pi",
                        "externalSessionId": "sess-p18-2-b",
                    },
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "startedAtUtcMs": t0 + 30,
                    "endedAtUtcMs": t0 + 40,
                    "turnCount": 1,
                    "isBareChat": False,
                    "toolSummary": {"totalCalls": 0, "errorCalls": 0},
                    "skillExposures": [],
                    "rawPointers": [
                        {
                            "kind": "raw_pointer",
                            "refId": "ref-p18-2-b",
                            "sourceGenerationId": str(gen2),
                            "contentSha256": _sha256("sess-p18-2-b"),
                            "pointerUri": "rsi-source://dev-p18-2/pi_session/g2-p18-2.jsonl",
                            "byteStart": 0,
                            "byteEnd": 80,
                        }
                    ],
                },
                "artifacts": {"diff": "--- a\n+++ b\n", "verifyOutput": "OK", "rawPointers": []},
            }
            avail_json, avail_proof = _promote_draft_with_guard(
                guard, avail_draft, bundle_id="eb-p18-2-avail"
            )
            st.record_evidence_bundle(
                avail_json, "b-p18-2", source_session_sk=sess2, promotion_proof=avail_proof
            )
            # Also register a session-less bundle referencing gen2 while available
            sl2_json, sl2_proof = _promote_draft_with_guard(
                guard,
                {
                    "schemaVersion": "rsi-spec/v1",
                    "draftId": "draft-p18-2-sl2",
                    "evalKind": "skill_edit_review",
                    "deviceId": "dev-p18-2",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "sourceObservationIds": ["obs-p18-2-sl2"],
                    "userIntent": "Review skill edit",
                    "assembledAtUtcMs": t0 + 61,
                    "artifacts": {
                        "diff": "--- a\n+++ b\n",
                        "verifyOutput": "OK",
                        "rawPointers": [
                            {
                                "kind": "raw_pointer",
                                "refId": "ref-p18-2-sl2",
                                "sourceGenerationId": str(gen2),
                                "contentSha256": _sha256("sess-p18-2-b"),
                                "pointerUri": "rsi-source://dev-p18-2/pi_session/g2-p18-2.jsonl",
                                "byteStart": 0,
                                "byteEnd": 80,
                            }
                        ],
                    },
                },
                bundle_id="eb-p18-2-sl-avail",
            )
            st.record_evidence_bundle(sl2_json, "b-p18-2", promotion_proof=sl2_proof)

            # Now retire gen2
            retired2 = st.retire_source_generation_on_rotation(
                "dev-p18-2", "pi_session", "g2-p18-2.jsonl", "b-p18-2",
                updated_at_utc_ms=t0 + 70,
            )
            self.assertEqual(retired2, 1)

            # Inserting a new verdict='scored' fact_scorer_judgement referencing eb-p18-2-avail MUST fail
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_scorer_judgement (
                        judgement_natural_id, scorer_slug, skill_slug,
                        privacy_tier, scope_id, session_sk, device_id,
                        judge_model_harness_sk, judge_tier, verdict,
                        label, score, passed, evidence_complete,
                        evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                        event_date_cst, ingest_batch_id
                    ) VALUES (
                        'j-p18-2-sess', 'sc-p18', 'sk-p18',
                        'public', 'global_public', ?, 'dev-p18-2',
                        ?, 'l1_fast', 'scored',
                        'good', 0.9, 1, 1,
                        'eb-p18-2-avail', ?, ?, '2024-04-03', 'b-p18-2'
                    )
                    """,
                    (sess2, mh_sk, t0 + 80, t0 + 80),
                )

            # Session-less scored judgement referencing eb-p18-2-sl-avail (pointer to retired gen2) MUST ALSO fail
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_scorer_judgement (
                        judgement_natural_id, scorer_slug, skill_slug,
                        privacy_tier, scope_id, session_sk, device_id,
                        judge_model_harness_sk, judge_tier, verdict,
                        label, score, passed, evidence_complete,
                        evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                        event_date_cst, ingest_batch_id
                    ) VALUES (
                        'j-p18-2-sl', 'sc-p18', 'sk-p18',
                        'public', 'global_public', NULL, 'dev-p18-2',
                        ?, 'l1_fast', 'scored',
                        'good', 0.9, 1, 1,
                        'eb-p18-2-sl-avail', ?, ?, '2024-04-03', 'b-p18-2'
                    )
                    """,
                    (mh_sk, t0 + 81, t0 + 81),
                )

    def test_p1_pass19_rsi_source_generation_required_in_bundle_and_scorer_judgement(self) -> None:
        """Pass 19 P1-1:
        (a) Session-less bundle pointing to an absent rsi-source:// generation is rejected at
            record_evidence_bundle (ValueError);
        (b) SQL-imported bundle with absent rsi-source:// pointer generation is rejected on
            verdict='scored' fact_scorer_judgement (sqlite3.IntegrityError);
        (c) verdict='scored' fact_scorer_judgement naming a rotated NEW.source_generation_id
            is rejected (sqlite3.IntegrityError) even when bundle & session generations are available.
        """
        t0 = 1_712_200_000_000
        with WarehouseStore(":memory:") as st:
            st.set_promotion_verifier(lambda _j, p: p == "valid-proof")
            st.upsert_device("dev-p19-1", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-3-7", "anthropic", now_utc_ms=t0)
            st.ensure_ingest_batch("b-p19-1", "dev-p19-1", "c", "1.0", t0, status="committed")

            avail_uri = "rsi-source://dev-p19-1/pi_session/avail.jsonl"
            gen_avail = st.register_source_generation(
                "dev-p19-1",
                "pi_session",
                "avail.jsonl",
                _sha256("p19-avail-l1"),
                avail_uri,
                "b-p19-1",
                agent_host="pi",
                generation_token="g-avail",
                first_seen_utc_ms=t0,
            )
            rotated_uri = "rsi-source://dev-p19-1/pi_session/rot.jsonl"
            gen_rot = st.register_source_generation(
                "dev-p19-1",
                "pi_session",
                "rot.jsonl",
                _sha256("p19-rot-l1"),
                rotated_uri,
                "b-p19-1",
                agent_host="pi",
                generation_token="g-rot",
                first_seen_utc_ms=t0,
                retention_status="rotated",
            )

            sess_ok = st.upsert_session(
                "dev-p19-1",
                "pi",
                "sess-p19-ok",
                "public",
                "global_public",
                mh_sk,
                t0,
                gen_avail,
                _sha256("p19-sess-ok"),
                "b-p19-1",
                byte_offset_start=0,
                byte_offset_end=100,
            )

            # (a) Session-less bundle pointing to an absent rsi-source:// generation -> ValueError
            absent_sl_json = json.dumps(
                {
                    "bundleId": "eb-p19-absent-sl",
                    "evalKind": "skill_edit_review",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p19-1",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "scorable": True,
                    "assembledAtUtcMs": t0 + 10,
                    "artifacts": {
                        "rawPointers": [
                            {
                                "pointerUri": "rsi-source://dev-p19-1/pi_session/ghost.jsonl",
                                "sourceGenerationId": "999999",
                                "byteStart": 0,
                                "byteEnd": 10,
                                "contentSha256": _sha256("ghost"),
                            }
                        ]
                    },
                },
                sort_keys=True,
            )
            with self.assertRaisesRegex(
                ValueError, "Referenced rsi-source:// generation does not exist in ODS"
            ):
                st.record_evidence_bundle(
                    absent_sl_json,
                    "b-p19-1",
                    promotion_proof="valid-proof",
                )

            # Session-less bundle with pointerUri mismatching the registered generation URI -> ValueError
            uri_mismatch_json = json.dumps(
                {
                    "bundleId": "eb-p19-uri-mismatch",
                    "evalKind": "skill_edit_review",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p19-1",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "scorable": True,
                    "assembledAtUtcMs": t0 + 11,
                    "artifacts": {
                        "rawPointers": [
                            {
                                "pointerUri": "rsi-source://dev-p19-1/pi_session/other.jsonl",
                                "sourceGenerationId": str(gen_avail),
                                "byteStart": 0,
                                "byteEnd": 10,
                                "contentSha256": _sha256("other"),
                            }
                        ]
                    },
                },
                sort_keys=True,
            )
            with self.assertRaisesRegex(ValueError, "does not match verified generation"):
                st.record_evidence_bundle(
                    uri_mismatch_json,
                    "b-p19-1",
                    promotion_proof="valid-proof",
                )

            # (b) SQL-imported bundle with absent rsi-source:// pointer generation -> IntegrityError on verdict='scored'
            st._conn.execute(
                """
                INSERT INTO dwd_evidence_bundle (
                    evidence_bundle_id, eval_kind, privacy_tier, scope_id,
                    zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
                    bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
                    source_session_sk
                ) VALUES (
                    'eb-p19-sql-absent', 'skill_edit_review', 'public', 'global_public',
                    1, 1, 1, 1,
                    ?, ?, ?, 'b-p19-1', NULL
                )
                """,
                (
                    hashlib.sha256(absent_sl_json.encode("utf-8")).hexdigest(),
                    absent_sl_json,
                    t0 + 12,
                ),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_scorer_judgement (
                        judgement_natural_id, scorer_slug, skill_slug,
                        privacy_tier, scope_id, session_sk, device_id,
                        judge_model_harness_sk, judge_tier, verdict,
                        label, score, passed, evidence_complete,
                        evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                        event_date_cst, ingest_batch_id
                    ) VALUES (
                        'j-p19-absent-ptr', 'sc-p19', 'sk-p19',
                        'public', 'global_public', NULL, 'dev-p19-1',
                        ?, 'L2_llm', 'scored',
                        'good', 0.9, 1, 1,
                        'eb-p19-sql-absent', ?, ?, '2024-04-04', 'b-p19-1'
                    )
                    """,
                    (mh_sk, t0 + 20, t0 + 20),
                )

            # (c) Valid available session + available bundle, but judgement names rotated NEW.source_generation_id -> IntegrityError
            valid_bundle_json = json.dumps(
                {
                    "bundleId": "eb-p19-valid",
                    "evalKind": "skill_edit_review",
                    "privacyTier": "public",
                    "scopeId": "global_public",
                    "deviceId": "dev-p19-1",
                    "zeroPiiVerified": True,
                    "evidenceComplete": True,
                    "scorable": True,
                    "assembledAtUtcMs": t0 + 15,
                    "dossier": {
                        "sessionKey": {
                            "deviceId": "dev-p19-1",
                            "agentHost": "pi",
                            "externalSessionId": "sess-p19-ok",
                        }
                    },
                    "artifacts": {
                        "rawPointers": [
                            {
                                "pointerUri": avail_uri,
                                "sourceGenerationId": str(gen_avail),
                                "byteStart": 0,
                                "byteEnd": 100,
                                "contentSha256": _sha256("p19-sess-ok"),
                            }
                        ]
                    },
                },
                sort_keys=True,
            )
            st.record_evidence_bundle(
                valid_bundle_json,
                "b-p19-1",
                promotion_proof="valid-proof",
                source_session_sk=sess_ok,
            )

            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_scorer_judgement (
                        judgement_natural_id, scorer_slug, skill_slug,
                        privacy_tier, scope_id, session_sk, device_id,
                        judge_model_harness_sk, judge_tier, verdict,
                        label, score, passed, evidence_complete,
                        evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                        event_date_cst, source_generation_id, excerpt_sha256,
                        ingest_batch_id
                    ) VALUES (
                        'j-p19-rot-gen', 'sc-p19', 'sk-p19',
                        'public', 'global_public', ?, 'dev-p19-1',
                        ?, 'L2_llm', 'scored',
                        'good', 0.9, 1, 1,
                        'eb-p19-valid', ?, ?, '2024-04-04', ?, ?,
                        'b-p19-1'
                    )
                    """,
                    (sess_ok, mh_sk, t0 + 30, t0 + 30, gen_rot, _sha256("j-rot")),
                )

            # Inserting with available source_generation_id succeeds, then UPDATE to rotated source_generation_id aborts
            st._conn.execute(
                """
                INSERT INTO fact_scorer_judgement (
                    judgement_natural_id, scorer_slug, skill_slug,
                    privacy_tier, scope_id, session_sk, device_id,
                    judge_model_harness_sk, judge_tier, verdict,
                    label, score, passed, evidence_complete,
                    evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms,
                    event_date_cst, source_generation_id, excerpt_sha256,
                    ingest_batch_id
                ) VALUES (
                    'j-p19-avail-gen', 'sc-p19', 'sk-p19',
                    'public', 'global_public', ?, 'dev-p19-1',
                    ?, 'L2_llm', 'scored',
                    'good', 0.9, 1, 1,
                    'eb-p19-valid', ?, ?, '2024-04-04', ?, ?,
                    'b-p19-1'
                )
                """,
                (sess_ok, mh_sk, t0 + 31, t0 + 31, gen_avail, _sha256("j-avail")),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    UPDATE fact_scorer_judgement
                    SET source_generation_id = ?
                    WHERE judgement_natural_id = 'j-p19-avail-gen'
                    """,
                    (gen_rot,),
                )

    def test_p1_pass19_strict_exact_int_and_remaining_sql_typeof_checks(self) -> None:
        """Pass 19 P1-2:
        (a) upsert_candidate(..., duration_ms=0.5), upsert_candidate(..., token_count=True),
            and warehouse.ingest candidate with duration_ms=0.5 / token_count=True all raise ValueError;
        (b) direct SQL fractional values on fact_benchmark_trial.duration_ms and
            dws_skill_daily exposure/token totals raise sqlite3.IntegrityError.
        """
        t0 = 1_712_200_000_000
        with RSIWarehouse(":memory:") as wh:
            st = wh.store
            st.upsert_device("dev-p19-2", "primary", now_utc_ms=t0)
            st.upsert_agent_host("pi", "Pi", now_utc_ms=t0)
            mh_sk = st.upsert_model_harness("pi", "claude-3-7", "anthropic", now_utc_ms=t0)
            sv_sk = st.upsert_skill_version_scd2(
                "sk-p19", "public", "global_public", _sha256("sk-p19-v1"), t0
            )
            st.ensure_ingest_batch("b-p19-2", "dev-p19-2", "c", "1.0", t0, status="committed")

            # (a) Direct store.upsert_candidate rejects float duration_ms and bool token_count
            with self.assertRaises(ValueError):
                st.upsert_candidate(
                    "cand-p19-float-dur",
                    "fast_sql",
                    "deterministic_sql",
                    "sk-p19",
                    "public",
                    "global_public",
                    "public_skill",
                    "in_skill_autonomous",
                    0,
                    "discovered",
                    t0,
                    "b-p19-2",
                    duration_ms=0.5,  # type: ignore[arg-type]
                )

            with self.assertRaises(ValueError):
                st.upsert_candidate(
                    "cand-p19-bool-tok",
                    "fast_sql",
                    "deterministic_sql",
                    "sk-p19",
                    "public",
                    "global_public",
                    "public_skill",
                    "in_skill_autonomous",
                    0,
                    "discovered",
                    t0,
                    "b-p19-2",
                    token_count=True,  # type: ignore[arg-type]
                )

            # warehouse.ingest rejects candidate with duration_ms=0.5 and token_count=True
            for bad_field, bad_val in (("duration_ms", 0.5), ("token_count", True)):
                with self.assertRaises(ValueError):
                    wh.ingest(
                        {
                            "batch_id": f"b-p19-ing-{bad_field}",
                            "device_id": "dev-p19-2",
                            "started_at_utc_ms": t0,
                            "finished_at_utc_ms": t0 + 10,
                            "candidates": [
                                {
                                    "candidate_id": f"cand-p19-ing-{bad_field}",
                                    "origin_source": "fast_sql",
                                    "discovery_method": "deterministic_sql",
                                    "skill_slug": "sk-p19",
                                    "privacy_tier": "public",
                                    "scope_id": "global_public",
                                    "target_kind": "public_skill",
                                    "action_scope": "in_skill_autonomous",
                                    "requires_owner": 0,
                                    "status": "discovered",
                                    "discovered_at_utc_ms": t0,
                                    bad_field: bad_val,
                                }
                            ],
                        }
                    )

            # (b) Direct SQL fractional values on fact_benchmark_trial.duration_ms -> IntegrityError
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO fact_benchmark_trial (
                        trial_natural_id, suite_slug, task_slug, config_name,
                        starting_repo_refs_json, repo_refs_fingerprint_sha256,
                        primary_commit_sha, device_id, privacy_tier, scope_id,
                        model_harness_sk, passed, score, duration_ms,
                        occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst,
                        ingest_batch_id
                    ) VALUES (
                        'bt-p19-frac', 'suite-1', 'task-1', 'cfg-1',
                        '["main"]', ?, ?, 'dev-p19-2', 'public', 'global_public',
                        ?, 1, 0.9, 1.5,
                        ?, ?, '2024-04-04', 'b-p19-2'
                    )
                    """,
                    (
                        _sha256("refs"),
                        "a" * 40,
                        mh_sk,
                        t0,
                        t0,
                    ),
                )

            # Direct SQL fractional values on dws_skill_daily exposure_count & token_sum -> IntegrityError
            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO dws_skill_daily (
                        event_date_cst, device_id, skill_version_sk, model_harness_sk,
                        privacy_tier, scope_id, exposure_count, token_sum, refreshed_at_utc_ms
                    ) VALUES (
                        '2024-04-04', 'dev-p19-2', ?, ?,
                        'public', 'global_public', 1.5, 10, ?
                    )
                    """,
                    (sv_sk, mh_sk, t0),
                )

            with self.assertRaises(sqlite3.IntegrityError):
                st._conn.execute(
                    """
                    INSERT INTO dws_skill_daily (
                        event_date_cst, device_id, skill_version_sk, model_harness_sk,
                        privacy_tier, scope_id, exposure_count, token_sum, refreshed_at_utc_ms
                    ) VALUES (
                        '2024-04-04', 'dev-p19-2', ?, ?,
                        'public', 'global_public', 1, 10.5, ?
                    )
                    """,
                    (sv_sk, mh_sk, t0),
                )


if __name__ == "__main__":
    unittest.main()
