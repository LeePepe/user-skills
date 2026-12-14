"""Historical attribution rebuild safety and rollback tests."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from rsi_warehouse.cli import build_smoke_fixture_batch, main as cli_main
from rsi_warehouse.rebuild import (
    _recompute,
    activate_attribution_version,
    execute_isolated_rebuild,
    get_trusted_attribution_dws,
    is_attribution_trusted_for_auto_heal,
    plan_rebuild,
    rollback_attribution_version,
    trusted_attribution_version,
    verify_rebuild,
)
from rsi_warehouse.collectors.copilot_cli import CopilotCLICollectorAdapter
from rsi_warehouse.warehouse import RSIWarehouse


_T0 = 1775005200000
_PRIOR_VERSION = "tk2-prior-version"
_PRIOR_RUN_ID = "run-historical-prior"
_TARGET_VERSION = "tk2-rebuild-v1"
_RUN_ID = "run-historical-rebuild-001"


def _sha256(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _make_contaminated_warehouse() -> RSIWarehouse:
    wh = RSIWarehouse(":memory:")
    wh.ingest(build_smoke_fixture_batch())
    store = wh.store

    exposure = store._conn.execute(
        "SELECT * FROM fact_skill_exposure WHERE exposure_natural_id = 'exp-1'"
    ).fetchone()
    assert exposure is not None
    session_sk = int(exposure["session_sk"])
    store._conn.execute(
        """
        UPDATE fact_skill_exposure
        SET exposure_evidence_kind = 'skill_invocation',
            attribution_version = 'legacy_bad',
            attribution_status = 'verified',
            attributable_error_count = 0,
            unconfirmed_error_count = 0,
            artifact_rel_path = 'skills/smoke-skill/scripts/check.py',
            post_exposure_errors = 64
        WHERE skill_exposure_sk = ?
        """,
        (exposure["skill_exposure_sk"],),
    )

    store.upsert_skill_exposure(
        session_sk,
        str(exposure["device_id"]),
        str(exposure["agent_host"]),
        "legacy-missing-evidence",
        str(exposure["skill_slug"]),
        str(exposure["privacy_tier"]),
        str(exposure["scope_id"]),
        int(exposure["model_harness_sk"]),
        "reference",
        _T0 + 15_000,
        int(exposure["source_generation_id"]),
        str(exposure["excerpt_sha256"]),
        "smoke-batch-001",
        skill_version_sk=int(exposure["skill_version_sk"]),
        artifact_rel_path=None,
        byte_offset_start=0,
        byte_offset_end=0,
        exposure_evidence_kind="text_mention",
        attribution_version="legacy_bad",
        attribution_status="unknown",
        post_exposure_errors=5,
    )
    verification_exposures: list[tuple[str, int]] = []
    for index in range(5):
        natural_id = f"verified-outcome-evidence-{index}"
        exposure_sk = store.upsert_skill_exposure(
            session_sk,
            str(exposure["device_id"]),
            str(exposure["agent_host"]),
            natural_id,
            str(exposure["skill_slug"]),
            str(exposure["privacy_tier"]),
            str(exposure["scope_id"]),
            int(exposure["model_harness_sk"]),
            "reference",
            _T0 + 16_000 + index,
            int(exposure["source_generation_id"]),
            str(exposure["excerpt_sha256"]),
            "smoke-batch-001",
            skill_version_sk=int(exposure["skill_version_sk"]),
            byte_offset_start=0,
            byte_offset_end=0,
            exposure_evidence_kind="text_mention",
            attribution_version="legacy_bad",
            attribution_status="unknown",
        )
        verification_exposures.append((natural_id, exposure_sk))
    store._conn.execute(
        """
        UPDATE fact_tool_event
        SET is_error = 1,
            target_artifact = 'skills/smoke-skill/scripts/check.py',
            failure_category = 'execution_failure',
            attribution_relation = 'direct_execution',
            attributed_skill_slug = 'smoke-skill',
            attribution_reason = 'explicit tool target',
            attribution_version = 'tk1-attribution-v2'
        WHERE tool_call_natural_id = 'call-1'
        """
    )
    store.refresh_dws_skill_daily(refreshed_at_utc_ms=_T0 + 20_000)

    session = store._conn.execute(
        "SELECT * FROM fact_session WHERE session_sk = ?", (session_sk,)
    ).fetchone()
    assert session is not None
    source_gen_id = int(exposure["source_generation_id"])
    bundle_id = "bundle-historical-preservation"
    bundle_payload = {
        "bundleId": bundle_id,
        "deviceId": "dev-smoke-primary",
        "privacyTier": "public",
        "scopeId": "global_public",
        "zeroPiiVerified": True,
        "evidenceComplete": True,
        "artifacts": {
            "rawPointers": [
                {
                    "kind": "raw_pointer",
                    "refId": "ptr-historical-preservation",
                    "sourceGenerationId": str(source_gen_id),
                    "contentSha256": _sha256("historical-preservation"),
                    "pointerUri": "rsi-source://dev-smoke-primary/pi_session/smoke.jsonl",
                    "byteStart": 0,
                    "byteEnd": 128,
                }
            ]
        },
    }
    bundle_json = json.dumps(bundle_payload, sort_keys=True, separators=(",", ":"))
    store._conn.execute(
        """
        INSERT INTO dwd_evidence_bundle (
            evidence_bundle_id, eval_kind, privacy_tier, scope_id,
            zero_pii_verified, evidence_complete, scorable, raw_pointer_count,
            bundle_sha256, bundle_json, assembled_at_utc_ms, ingest_batch_id,
            source_session_sk
        ) VALUES (?, 'candidate_admission', 'public', 'global_public',
                  1, 1, 1, 1, ?, ?, ?, 'smoke-batch-001', ?)
        """,
        (
            bundle_id,
            _sha256(bundle_json),
            bundle_json,
            _T0 + 21_000,
            session_sk,
        ),
    )
    store._conn.execute(
        """
        INSERT INTO fact_scorer_judgement (
            judgement_natural_id, scorer_slug, skill_slug, privacy_tier, scope_id,
            skill_version_sk, session_sk, device_id, judge_model_harness_sk,
            verdict, label, score, passed, evidence_complete, evidence_bundle_id,
            owner_review_status, owner_agreed, owner_reviewed_at_utc_ms,
            occurred_at_utc_ms, ingested_at_utc_ms, event_date_cst, ingest_batch_id
        ) VALUES (
            'judgement-historical-preservation', 'quality-scorer', 'smoke-skill',
            'public', 'global_public', ?, ?, 'dev-smoke-primary', ?,
            'scored', 'pass', 0.95, 1, 1, ?,
            'confirmed', 1, ?, ?, ?, '2026-04-01', 'smoke-batch-001'
        )
        """,
        (
            exposure["skill_version_sk"],
            session_sk,
            session["model_harness_sk"],
            bundle_id,
            _T0 + 22_000,
            _T0 + 22_000,
            _T0 + 22_000,
        ),
    )
    store._conn.execute(
        """
        INSERT INTO fact_evolution_outcome (
            outcome_id, candidate_id, origin_source, skill_slug,
            privacy_tier, scope_id, target_kind, action_scope, requires_owner,
            evaluation_state, deployment_state, min_verification_samples,
            fixed_commit_sha, evidence_bundle_id,
            event_date_cst, observed_at_utc_ms, ingest_batch_id, updated_at_utc_ms
        ) VALUES (
            'outcome-historical-preservation', 'candidate-historical-preservation',
            'fast_sql', 'smoke-skill', 'public', 'global_public',
            'public_skill', 'in_skill_autonomous', 0,
            'observed', 'deployed', 5, ?, ?, '2026-04-01', ?,
            'smoke-batch-001', ?
        )
        """,
        ("a" * 40, bundle_id, _T0 + 23_000, _T0 + 23_000),
    )
    for index, (natural_id, exposure_sk) in enumerate(verification_exposures):
        store._conn.execute(
            """
            INSERT INTO fact_outcome_verification_exposure (
                outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id,
                occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
            ) VALUES (
                'outcome-historical-preservation', ?, ?, 'public', 'global_public',
                ?, ?, 'smoke-batch-001'
            )
            """,
            (natural_id, exposure_sk, _T0 + 24_000 + index, _T0 + 24_000 + index),
        )
    store.upsert_candidate(
        "candidate-historical-preservation",
        "fast_sql",
        "deterministic_sql",
        "smoke-skill",
        "public",
        "global_public",
        "public_skill",
        "in_skill_autonomous",
        0,
        "promoted_to_outcome",
        _T0 + 23_000,
        "smoke-batch-001",
        owner_decision="approved",
        evidence_bundle_id=bundle_id,
        outcome_id="outcome-historical-preservation",
        owner_decided_at_utc_ms=_T0 + 23_000,
        promoted_at_utc_ms=_T0 + 23_000,
    )
    store._conn.execute(
        """
        INSERT INTO fact_outcome_event (
            event_id, outcome_id, event_seq, actor, has_reason, reason,
            from_evaluation_state, to_evaluation_state,
            from_deployment_state, to_deployment_state,
            evidence_bundle_id, occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
        ) VALUES (
            'event-historical-preservation', 'outcome-historical-preservation', 1,
            'owner', 1, 'Preserved before rebuild', NULL, 'verified',
            NULL, 'deployed', ?, ?, ?, 'smoke-batch-001'
        )
        """,
        (bundle_id, _T0 + 23_000, _T0 + 23_000),
    )
    return wh


def _table_rows(conn: sqlite3.Connection, table: str) -> list[tuple[object, ...]]:
    return [
        tuple(row)
        for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    ]


class TestHistoricalAttributionRebuild(unittest.TestCase):
    def test_rebuild_keeps_raw_error_count_separate_from_failed_execution_count(self) -> None:
        exposure = {
            "skill_exposure_sk": 1,
            "session_sk": 7,
            "device_id": "device",
            "skill_slug": "smoke-skill",
            "privacy_tier": "work",
            "scope_id": "repo",
            "skill_version_sk": 3,
            "model_harness_sk": 4,
            "exposure_kind": "script",
            "exposure_evidence_kind": "script_execution",
            "attribution_version": "v1",
            "artifact_rel_path": "scripts/check.py",
            "event_date_cst": "2026-04-01",
            "edit_churn_lines": 0,
            "exposure_tokens": 0,
            "source_generation_id": 1,
            "byte_offset_start": 0,
            "byte_offset_end": 32,
            "excerpt_sha256": _sha256("exposure"),
            "source_quarantined": 0,
        }
        tool_events = [
            {
                "session_sk": 7,
                "tool_call_natural_id": f"failed-call-{index}",
                "is_error": 1,
                "target_artifact": "/repo/skills/smoke-skill/scripts/check.py",
                "attribution_relation": "direct_execution",
                "attributed_skill_slug": "smoke-skill",
                "attribution_version": "v1",
                "source_generation_id": 1,
                "byte_offset_start": 0,
                "byte_offset_end": 32,
                "excerpt_sha256": _sha256(f"tool-{index}"),
                "source_quarantined": 0,
            }
            for index in range(2)
        ]

        snapshots, dws_rows, _ = _recompute([exposure], tool_events)

        self.assertEqual(snapshots[0]["verified_execution_count"], 1)
        self.assertEqual(snapshots[0]["failed_execution_count"], 1)
        self.assertEqual(snapshots[0]["error_count"], 2)
        self.assertEqual(dws_rows[0]["verified_execution_count"], 1)
        self.assertEqual(dws_rows[0]["failed_execution_count"], 1)
        self.assertEqual(dws_rows[0]["error_count"], 2)

    def test_owned_chain_and_parent_child_rebuild_failures_require_provenance(self) -> None:
        exposure = {
            "skill_exposure_sk": 1,
            "session_sk": 7,
            "device_id": "device",
            "skill_slug": "smoke-skill",
            "privacy_tier": "work",
            "scope_id": "repo",
            "skill_version_sk": 3,
            "model_harness_sk": 4,
            "exposure_kind": "script",
            "exposure_evidence_kind": "script_execution",
            "attribution_version": "v1",
            "artifact_rel_path": "scripts/check.py",
            "event_date_cst": "2026-04-01",
            "edit_churn_lines": 0,
            "exposure_tokens": 0,
            "source_generation_id": 1,
            "byte_offset_start": 0,
            "byte_offset_end": 32,
            "excerpt_sha256": _sha256("exposure"),
            "source_quarantined": 0,
        }
        common = {
            "session_sk": 7,
            "attribution_version": "v1",
            "attributed_skill_slug": "smoke-skill",
            "source_generation_id": 1,
            "byte_offset_start": 0,
            "byte_offset_end": 32,
            "source_quarantined": 0,
        }
        tool_events = [
            {
                **common,
                "tool_call_natural_id": "raw:4:work:4:repo:owned-call",
                "is_error": 1,
                "target_artifact": None,
                "execution_scope": "skill:smoke-skill",
                "parent_call_id": None,
                "attribution_relation": "owned_chain",
                "excerpt_sha256": _sha256("owned"),
            },
            {
                **common,
                "tool_call_natural_id": "raw:4:work:4:repo:child-call",
                "is_error": 1,
                "target_artifact": None,
                "execution_scope": None,
                "parent_call_id": "owned-call",
                "attribution_relation": "parent_child_task",
                "excerpt_sha256": _sha256("child"),
            },
        ]
        snapshots, dws_rows, _ = _recompute([exposure], tool_events)
        self.assertEqual(snapshots[0]["failed_execution_count"], 1)
        self.assertEqual(snapshots[0]["error_count"], 2)
        self.assertEqual(dws_rows[0]["failed_execution_count"], 1)
        self.assertEqual(dws_rows[0]["error_count"], 2)

        tool_events[1]["parent_call_id"] = "missing-parent"
        unowned_snapshots, _, _ = _recompute([exposure], tool_events)
        self.assertEqual(unowned_snapshots[0]["failed_execution_count"], 1)
        self.assertEqual(unowned_snapshots[0]["error_count"], 1)

    def test_collector_ingested_rebuild_resolves_raw_parent_and_canonical_script_path(self) -> None:
        with tempfile.TemporaryDirectory() as workdir:
            source = Path(workdir) / "copilot.jsonl"
            parent_id = "collector:script:call"
            rows = [
                {"toolName": "bash", "toolCallId": parent_id, "success": True, "exitCode": 0,
                 "arguments": {"command": "python skills/smoke-skill/scripts/check.py"}},
                {"toolName": "subagent", "toolCallId": "collector-child", "parentCallId": parent_id,
                 "success": False, "exitCode": 2, "error": {"type": "runtime_error"}},
            ]
            source.write_text("".join(json.dumps({
                "type": "tool.execution_complete", "timestamp_utc_ms": _T0 + idx,
                "privacy_tier": "work", "scope_id": "repo",
                "data": {"sessionId": "collector-rebuild", **row},
            }) + "\n" for idx, row in enumerate(rows)), encoding="utf-8")
            output = CopilotCLICollectorAdapter().collect(
                source, device_id="dev-rebuild", now_utc_ms=_T0 + 1_000
            )

        warehouse = RSIWarehouse(":memory:")
        try:
            store = warehouse.store
            store.upsert_skill_version_scd2(
                "smoke-skill",
                "work",
                "repo",
                _sha256("smoke-skill-v1"),
                _T0 - 1_000,
                now_utc_ms=_T0 - 1_000,
            )
            warehouse.ingest(output)
            source_paths = store._conn.execute(
                """
                SELECT e.artifact_rel_path, t.target_artifact, t.attribution_relation,
                       e.attributable_error_count, t.parent_call_id, t.is_error
                FROM fact_skill_exposure AS e
                JOIN fact_tool_event AS t USING (session_sk)
                WHERE e.skill_slug = 'smoke-skill'
                ORDER BY t.is_error
                """
            ).fetchall()
            parent, child = source_paths
            self.assertEqual(parent["artifact_rel_path"], "scripts/check.py")
            self.assertEqual(
                parent["target_artifact"],
                "skills/smoke-skill/scripts/check.py",
            )
            self.assertEqual(parent["attribution_relation"], "direct_execution")
            self.assertEqual(parent["is_error"], 0)
            self.assertEqual(child["parent_call_id"], parent_id)
            self.assertEqual(child["attribution_relation"], "parent_child_task")
            self.assertEqual(child["attributable_error_count"], 1)

            result = execute_isolated_rebuild(
                store,
                target_version="collector-path-rebuild",
                run_id="run-collector-path-rebuild",
                now_utc_ms=_T0 + 2_000,
            )
            self.assertEqual(result["verified_count"], 1)
            self.assertEqual(result["failed_execution_count"], 1)
            self.assertEqual(result["dws_error_count"], 1)
        finally:
            warehouse.close()

    def test_legacy_pollution_is_quarantined_and_provable_rows_rebuild_in_isolation(self) -> None:
        wh = _make_contaminated_warehouse()
        try:
            store = wh.store
            legacy_dws = _table_rows(store._conn, "dws_skill_daily")
            self.assertEqual(legacy_dws[0][15], 69)
            self.assertFalse(is_attribution_trusted_for_auto_heal(store))
            self.assertIsNone(trusted_attribution_version(store))
            self.assertIsNone(get_trusted_attribution_dws(store))

            plan = plan_rebuild(store, target_version=_TARGET_VERSION)
            self.assertEqual(plan["exposure_count"], 7)
            self.assertEqual(plan["legacy_unverified_count"], 6)

            result = execute_isolated_rebuild(
                store,
                target_version=_TARGET_VERSION,
                run_id=_RUN_ID,
                now_utc_ms=_T0 + 30_000,
            )
            self.assertEqual(result["verified_count"], 1)
            self.assertEqual(result["legacy_unverified_count"], 6)
            self.assertEqual(result["ambiguous_count"], 0)
            self.assertEqual(result["failed_execution_count"], 1)
            self.assertEqual(result["dws_error_count"], 1)
            self.assertEqual(_table_rows(store._conn, "dws_skill_daily"), legacy_dws)
            self.assertIsNone(get_trusted_attribution_dws(store))

            snapshots = store._conn.execute(
                """
                SELECT e.exposure_natural_id, s.attribution_status, s.verification_reason,
                       s.verified_execution_count, s.failed_execution_count
                FROM rsi_attribution_rebuild_snapshot AS s
                JOIN fact_skill_exposure AS e USING (skill_exposure_sk)
                WHERE s.target_attribution_version = ?
                  AND e.exposure_natural_id IN ('exp-1', 'legacy-missing-evidence')
                ORDER BY exposure_natural_id
                """,
                (_TARGET_VERSION,),
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in snapshots],
                [
                    ("exp-1", "verified", None, 1, 1),
                    ("legacy-missing-evidence", "unknown", "legacy_unverified", 0, 0),
                ],
            )
            self.assertTrue(
                store._conn.execute(
                    """
                    SELECT 1 FROM rsi_attribution_rebuild_lineage
                    WHERE run_id = ? AND target_attribution_version = ?
                      AND legacy_attribution_version = 'legacy_bad'
                    """,
                    (_RUN_ID, _TARGET_VERSION),
                ).fetchone()
            )
        finally:
            wh.close()

    def test_ambiguous_targets_do_not_fan_out_a_failed_call(self) -> None:
        wh = _make_contaminated_warehouse()
        try:
            store = wh.store
            duplicate = store._conn.execute(
                """
                SELECT skill_exposure_sk FROM fact_skill_exposure
                WHERE exposure_natural_id = 'legacy-missing-evidence'
                """
            ).fetchone()
            self.assertIsNotNone(duplicate)
            store._conn.execute(
                """
                UPDATE fact_skill_exposure
                SET exposure_evidence_kind = 'skill_invocation',
                    artifact_rel_path = 'skills/smoke-skill/scripts/check.py',
                    byte_offset_end = 128
                WHERE skill_exposure_sk = ?
                """,
                (duplicate["skill_exposure_sk"],),
            )
            result = execute_isolated_rebuild(
                store,
                target_version="tk2-ambiguous-target",
                run_id="run-ambiguous-target",
                now_utc_ms=_T0 + 33_000,
            )
            self.assertEqual(result["ambiguous_count"], 2)
            self.assertEqual(result["failed_execution_count"], 0)
            self.assertEqual(result["dws_error_count"], 0)
            target_rows = store._conn.execute(
                """
                SELECT e.exposure_natural_id, s.attribution_status,
                       s.verification_reason, s.failed_execution_count
                FROM rsi_attribution_rebuild_snapshot AS s
                JOIN fact_skill_exposure AS e USING (skill_exposure_sk)
                WHERE s.target_attribution_version = ?
                  AND e.artifact_rel_path = 'skills/smoke-skill/scripts/check.py'
                ORDER BY e.exposure_natural_id
                """,
                ("tk2-ambiguous-target",),
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in target_rows],
                [
                    ("exp-1", "unknown", "ambiguous_target", 0),
                    ("legacy-missing-evidence", "unknown", "ambiguous_target", 0),
                ],
            )
        finally:
            wh.close()

    def test_rebuild_is_idempotent_preserves_outcomes_and_rolls_back_active_version(self) -> None:
        wh = _make_contaminated_warehouse()
        try:
            store = wh.store
            protected_before = {
                table: _table_rows(store._conn, table)
                for table in (
                    "fact_skill_exposure",
                    "fact_tool_event",
                    "dws_skill_daily",
                    "fact_candidate",
                    "fact_evolution_outcome",
                    "fact_outcome_event",
                    "fact_outcome_verification_exposure",
                    "fact_scorer_judgement",
                    "dwd_evidence_bundle",
                )
            }
            self.assertEqual(
                store._conn.execute(
                    "SELECT evaluation_state FROM fact_evolution_outcome WHERE outcome_id = ?",
                    ("outcome-historical-preservation",),
                ).fetchone()[0],
                "verified",
            )
            execute_isolated_rebuild(
                store,
                target_version=_PRIOR_VERSION,
                run_id=_PRIOR_RUN_ID,
                now_utc_ms=_T0 + 29_000,
            )
            activate_attribution_version(
                store,
                target_version=_PRIOR_VERSION,
                run_id=_PRIOR_RUN_ID,
                now_utc_ms=_T0 + 29_500,
            )
            first = execute_isolated_rebuild(
                store,
                target_version=_TARGET_VERSION,
                run_id=_RUN_ID,
                now_utc_ms=_T0 + 30_000,
            )
            second = execute_isolated_rebuild(
                store,
                target_version=_TARGET_VERSION,
                run_id=_RUN_ID,
                now_utc_ms=_T0 + 31_000,
            )
            self.assertEqual(first, second)
            self.assertEqual(
                store._conn.execute(
                    "SELECT COUNT(*) FROM rsi_attribution_rebuild_snapshot WHERE target_attribution_version = ?",
                    (_TARGET_VERSION,),
                ).fetchone()[0],
                7,
            )
            self.assertEqual(verify_rebuild(store, run_id=_RUN_ID), first)
            for table, rows in protected_before.items():
                self.assertEqual(_table_rows(store._conn, table), rows, table)

            activate_attribution_version(store, target_version=_TARGET_VERSION, run_id=_RUN_ID)
            self.assertTrue(is_attribution_trusted_for_auto_heal(store))
            trusted_dws = get_trusted_attribution_dws(store)
            self.assertIsNotNone(trusted_dws)
            self.assertEqual(sum(row["error_count"] for row in trusted_dws or []), 1)
            self.assertEqual(trusted_attribution_version(store), _TARGET_VERSION)
            for table, rows in protected_before.items():
                self.assertEqual(_table_rows(store._conn, table), rows, table)
            rollback_attribution_version(store, run_id=_RUN_ID, now_utc_ms=_T0 + 32_000)
            self.assertTrue(
                is_attribution_trusted_for_auto_heal(store, target_version=_PRIOR_VERSION)
            )
            self.assertEqual(trusted_attribution_version(store), _PRIOR_VERSION)

            for table, rows in protected_before.items():
                self.assertEqual(_table_rows(store._conn, table), rows, table)
            active = store._conn.execute(
                "SELECT active_attribution_version, active_run_id FROM rsi_attribution_active_version"
            ).fetchone()
            self.assertEqual(active["active_attribution_version"], _PRIOR_VERSION)
            self.assertEqual(active["active_run_id"], _PRIOR_RUN_ID)
            self.assertTrue(
                store._conn.execute(
                    """
                    SELECT 1 FROM rsi_attribution_rebuild_lineage
                    WHERE run_id = ? AND legacy_attribution_version = 'legacy_bad'
                    """,
                    (_RUN_ID,),
                ).fetchone()
            )
        finally:
            wh.close()

    def test_cli_requires_explicit_database_and_verify_only_does_not_mutate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "explicit-warehouse.sqlite"
            with RSIWarehouse(db_path) as wh:
                wh.ingest(build_smoke_fixture_batch())
            with self.assertRaises(SystemExit) as missing_db:
                cli_main(["rebuild-attribution", "--verify-only"])
            self.assertEqual(missing_db.exception.code, 2)
            with RSIWarehouse(db_path) as wh:
                before = _table_rows(wh.store._conn, "fact_skill_exposure")
                rebuild_tables_before = wh.store._conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'rsi_attribution_rebuild_%'"
                ).fetchone()[0]

            self.assertEqual(
                cli_main(
                    [
                        "rebuild-attribution",
                        "--verify-only",
                        "--db",
                        str(db_path),
                        "--target-version",
                        _TARGET_VERSION,
                    ]
                ),
                0,
            )
            with RSIWarehouse(db_path) as wh:
                self.assertEqual(_table_rows(wh.store._conn, "fact_skill_exposure"), before)
                self.assertEqual(
                    wh.store._conn.execute(
                        "SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'rsi_attribution_rebuild_%'"
                    ).fetchone()[0],
                    rebuild_tables_before,
                )
            self.assertEqual(
                cli_main(
                    [
                        "rebuild-attribution",
                        "--apply",
                        "--db",
                        str(db_path),
                        "--target-version",
                        _TARGET_VERSION,
                        "--run-id",
                        _RUN_ID,
                    ]
                ),
                0,
            )
            self.assertEqual(
                cli_main(
                    [
                        "rebuild-attribution",
                        "--verify-only",
                        "--db",
                        str(db_path),
                        "--run-id",
                        _RUN_ID,
                    ]
                ),
                0,
            )
            self.assertEqual(
                cli_main(
                    [
                        "rebuild-attribution",
                        "--rollback",
                        "--db",
                        str(db_path),
                        "--run-id",
                        _RUN_ID,
                    ]
                ),
                0,
            )
            with RSIWarehouse(db_path) as wh:
                active = wh.store.get_active_attribution_version()
                self.assertIsNone(active["active_attribution_version"])
                self.assertEqual(_table_rows(wh.store._conn, "fact_skill_exposure"), before)


if __name__ == "__main__":
    unittest.main()
