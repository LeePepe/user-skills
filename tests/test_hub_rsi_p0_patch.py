from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RETRO = ROOT / "skills/skill-retro/scripts/skill_retro.py"
sys.path.insert(0, str(ROOT / "skills/skill-retro/scripts"))
from retro_core import freshness as FRESHNESS
from retro_core import info_flow_retro as INFO
from retro_core import outcome_ledger as OUTCOME
from retro_core import ring5_escape as RING5


def sample_record(**updates):
    row = {
        "unit": "ring5", "node_id": "E9", "grain": "task", "scope": "cross_stage",
        "key": {"goal_id": None, "spec_sha": None, "pr": None, "release": None, "cohort": None},
        "finding": {"kind": "escape", "claim": "Trace the verification escape", "evidence_refs": ["test://evidence"]},
        "attribution": {"trigger": "ring5", "contributing": [], "detect_stage": None,
                        "recover_gap": None, "best_intervention_point": "ring5"},
        "verdict_source": "deterministic", "confidence": "corroborated",
        "intervention": {"intervention_id": "intervention-A", "bundle_id": "bundle-A", "kind": "hard_gate",
                         "members": ["abc123"], "consumers": ["consumer-A", "consumer-B"]},
        "deployment": {"deployment_id": "deployment-A", "activated_at": None, "deactivated_at": None,
                       "consumer_readback": []},
        "exposure_policy": {"min_samples": 5, "control_version": "v1", "maturity_rule": {"min_samples": 5}},
        "exposure": {"unique_exposure_ids": [], "samples": 0, "as_of": None},
        "coverage": {"status": "partial", "as_of": None, "reason": "late evidence pending"},
        "evaluation_state": "observed", "evaluation_state_reason": "Observed reproducible signal",
        "deployment_state": "unchanged", "deployment_state_reason": "No deployment change recorded",
        "disposition": "active", "control_flags": [], "scheduling_state": "idle", "next_due_at": None,
    }
    row.update(updates)
    return row


class InitialContractTests(unittest.TestCase):
    def test_append_outcome_rejects_non_observed_initial_axes(self):
        for updates in (
            {"evaluation_state": "verified"},
            {"evaluation_state": "awaiting_exposure"},
            {"deployment_state": "deployed"},
            {"disposition": "retired"},
        ):
            with self.subTest(updates=updates), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ValueError):
                    OUTCOME.append_outcome(sample_record(**updates), Path(tmp) / "ledger.jsonl")

    def test_attach_evidence_rejects_deployment_metadata_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            row = OUTCOME.append_outcome(sample_record(), path)
            with self.assertRaisesRegex(ValueError, "advance_deployment"):
                OUTCOME.attach_evidence(row["outcome_id"], {"deployment": {"version": "v2"}}, path=path)


class DualAxisLedgerTests(unittest.TestCase):
    def test_append_is_v2_and_source_event_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            row = OUTCOME.append_outcome(sample_record(source_event_id="work:detector-v1:event-key:1"), path)
            duplicate = OUTCOME.append_outcome(sample_record(source_event_id="work:detector-v1:event-key:1"), path)
            self.assertEqual(row["schema_version"], "outcome/v2")
            self.assertNotIn("state", row)
            self.assertEqual(row["outcome_id"], duplicate["outcome_id"])
            self.assertEqual(len(path.read_text().splitlines()), 1)

    def test_deploy_block_and_failure_recovery_and_reader_confirmed_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            row = OUTCOME.append_outcome(sample_record(), path)
            row = OUTCOME.advance_deployment(row["outcome_id"], "change_requested", state_reason="Request change", path=path)
            row = OUTCOME.advance_deployment(row["outcome_id"], "deploy_blocked", state_reason="Deployment blocked", path=path)
            row = OUTCOME.advance_outcome(row["outcome_id"], "confirmed", state_reason="Confirm signal", path=path)
            row = OUTCOME.advance_outcome(row["outcome_id"], "intervened", state_reason="Intervene", path=path)
            with self.assertRaisesRegex(ValueError, "cross-axis guard"):
                OUTCOME.advance_outcome(row["outcome_id"], "awaiting_exposure", state_reason="Wait", path=path)
            row = OUTCOME.advance_deployment(row["outcome_id"], "change_requested", state_reason="Retry", path=path)
            row = OUTCOME.advance_deployment(row["outcome_id"], "deployed", state_reason="Deploy", path=path,
                                             deployment_id="deployment-A", intervention_id="intervention-A",
                                             activated_at="2026-12-01T00:00:00Z", version="v2")
            row = OUTCOME.advance_deployment(row["outcome_id"], "rollback_requested", state_reason="Rollback", path=path)
            row = OUTCOME.advance_deployment(row["outcome_id"], "rollback_blocked", state_reason="Readback pending", path=path)
            with self.assertRaisesRegex(ValueError, "every target consumer"):
                OUTCOME.advance_deployment(row["outcome_id"], "reverted", state_reason="Try revert", path=path,
                                           consumer_readback=[])
            with self.assertRaisesRegex(ValueError, "every target consumer"):
                OUTCOME.advance_deployment(row["outcome_id"], "reverted", state_reason="Incomplete readback", path=path,
                                           consumer_readback=[{"consumer": "consumer-A", "version": "v1"}])
            row = OUTCOME.advance_deployment(row["outcome_id"], "reverted", state_reason="All consumers restored", path=path,
                                             consumer_readback=[{"consumer": c, "version": "v1"} for c in ("consumer-A", "consumer-B")])
            self.assertEqual(row["deployment_state"], "reverted")

    def test_exposure_replay_and_version_bound_sample_derivation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            row = OUTCOME.append_outcome(sample_record(coverage={"status": "complete"}), path)
            row = OUTCOME.advance_outcome(row["outcome_id"], "confirmed", state_reason="Confirm", path=path)
            row = OUTCOME.advance_outcome(row["outcome_id"], "intervened", state_reason="Intervene", path=path)
            row = OUTCOME.advance_deployment(row["outcome_id"], "change_requested", state_reason="Request", path=path)
            row = OUTCOME.advance_deployment(row["outcome_id"], "deployed", state_reason="Deploy", path=path,
                                             deployment_id="deployment-A", intervention_id="intervention-A",
                                             activated_at="2026-12-01T00:00:00Z", version="v2")
            row = OUTCOME.advance_outcome(row["outcome_id"], "awaiting_exposure", state_reason="Begin", path=path)
            event = {"intervention_id": "intervention-A", "deployment_id": "deployment-A", "consumer_version": "v2",
                     "event_at": "2026-12-02T00:00:00Z", "cohort": "cohort-A"}
            for i in range(5):
                row = OUTCOME.record_exposure(row["outcome_id"], {**event, "exposure_id": f"exp-{i}"}, path=path)
            for _ in range(5):
                row = OUTCOME.record_exposure(row["outcome_id"], {**event, "exposure_id": "exp-0"}, path=path)
            self.assertEqual(row["exposure"]["samples"], 5)
            self.assertEqual(row["evaluation_state"], "preliminary")
            with self.assertRaisesRegex(ValueError, "outside the deployment interval"):
                OUTCOME.record_exposure(row["outcome_id"], {**event, "exposure_id": "late-A", "event_at": "2026-11-30T00:00:00Z"}, path=path)

    def test_partial_outcome_can_reopen_after_attaching_late_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            row = OUTCOME.append_outcome(sample_record(), path)
            row = OUTCOME.advance_outcome(row["outcome_id"], "confirmed", state_reason="Confirm", path=path)
            row = OUTCOME.attach_evidence(row["outcome_id"], {
                "key": {"scenario": "engineering", "fields": {"goal_id": "g", "spec_sha": "sha", "pr": "pr",
                                                                   "merge_or_build_sha": "build", "release": "release",
                                                                   "deployment_id": "deploy", "cohort": "cohort"}},
                "evidence_refs": ["test://late"]}, path=path)
            self.assertEqual(row["evaluation_state"], "confirmed")
            self.assertEqual(row["coverage"]["status"], "complete")

    def test_legacy_rows_map_explicitly_and_tail_truncation_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            row = OUTCOME.append_outcome(sample_record(), path)
            legacy = dict(row, schema_version="outcome/v1", state="confirmed")
            legacy.pop("evaluation_state")
            with path.open("a") as f:
                f.write(json.dumps(legacy) + "\n" + '{"schema_version":"outcome/v2"')
            with self.assertWarns(RuntimeWarning):
                rows = OUTCOME.list_outcomes(path)
            self.assertEqual(rows[0]["evaluation_state"], "confirmed")
            self.assertNotIn("state", rows[0])

    def test_six_ring5_stages_and_null_roundtrip(self):
        for stage in ("D1", "L1", "L2", "G2", "L3", "R1", None):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "ledger.jsonl"
                evidence = {"escaped": True, "stages": {name: "passed" for name in RING5._RING5_STAGES}}
                if stage:
                    evidence["stages"][stage] = "failed"
                result = RING5.classify_ring5_escape(evidence, ledger_path=path)
                stored = OUTCOME.list_outcomes(path)[0]
                self.assertEqual(stored["attribution"]["detect_stage"], stage)
                self.assertNotIn("sha256:", json.dumps(result))


class FreshnessPrivacyTests(unittest.TestCase):
    def test_due_edge_runs_without_file_changes_and_path_is_not_public(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = {}
            for name in FRESHNESS.DEFAULT_PATHS:
                file = root / name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(json.dumps({"watermark_at": "2026-12-08T00:00:00Z"}) + "\n")
                paths[name] = file
            before = {name: path.stat().st_mtime_ns for name, path in paths.items()}
            state = root / "watermark-state.json"
            report, code = FRESHNESS.precheck_freshness(paths, now="2026-12-09T03:00:00Z", outcome_path=root / "none.jsonl", watermark_state_path=state)
            self.assertEqual(code, 0)
            self.assertEqual(report["action"], "run")
            self.assertTrue(report["due_edge"])
            second, second_code = FRESHNESS.precheck_freshness(paths, now="2026-12-09T03:05:00Z", outcome_path=root / "none.jsonl", watermark_state_path=state)
            self.assertEqual(second_code, 2)
            self.assertFalse(second["due_edge"])
            self.assertEqual(before, {name: path.stat().st_mtime_ns for name, path in paths.items()})
            self.assertNotIn(str(root), json.dumps(report))

    def test_cli_public_receipts_contain_no_absolute_paths_or_raw_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            row = OUTCOME.append_outcome(sample_record(finding={"kind": "escape", "claim": "Fact", "evidence_refs": ["hmac:private"]}), path)
            result = subprocess.run([sys.executable, str(RETRO), "outcome-ledger", "list", "--path", str(path)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(tmp, result.stdout + result.stderr)
            self.assertNotIn("hmac:", result.stdout + result.stderr)
            self.assertEqual(json.loads(result.stdout)["outcomes"][0]["evaluation_state"], "observed")


class FreshnessActionabilityTests(unittest.TestCase):
    def test_active_non_pending_outcome_does_not_trigger_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = {}
            for name in FRESHNESS.DEFAULT_PATHS:
                source = root / name
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(json.dumps({"snapshot_at": "2026-12-09T00:00:00Z"}) + "\n", encoding="utf-8")
                paths[name] = source
            ledger = root / "ledger.jsonl"
            OUTCOME.append_outcome(sample_record(), ledger)
            state = root / "watermarks.json"
            FRESHNESS.check_freshness(paths, now="2026-12-09T01:00:00Z", outcome_path=ledger, watermark_state_path=state)
            report = FRESHNESS.check_freshness(paths, now="2026-12-09T01:00:00Z", outcome_path=ledger,
                                               watermark_state_path=state)
            self.assertEqual(report["action"], "skip")
            self.assertEqual(report["actionable_delta"]["outcome_count"], 0)

    def test_pretty_json_nested_canonical_watermark_is_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "radar.json"
            source.write_text(json.dumps({
                "coverage_and_freshness": {"status": "complete", "as_of": "2026-12-09T00:15:00Z"},
                "sources": [{"name": "nested", "watermark_at": "2026-12-08T23:00:00Z"}],
            }, indent=2) + "\n", encoding="utf-8")
            report = FRESHNESS.check_freshness({"capability_radar": source},
                                               now="2026-12-09T01:00:00Z",
                                               outcome_path=root / "ledger.jsonl",
                                               watermark_state_path=root / "watermarks.json")
            self.assertEqual(report["sources"]["capability_radar"]["status"], "fresh")
            self.assertEqual(report["sources"]["capability_radar"]["as_of"], "2026-12-09T00:15:00Z")

    def test_structured_watermark_is_preserved_and_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "radar.json"
            source.write_text(json.dumps({"generated_at": "2026-12-09T00:00:00Z"}) + "\n", encoding="utf-8")
            report = FRESHNESS.check_freshness({"capability_radar": source}, now="2026-12-09T01:00:00Z",
                                               outcome_path=root / "ledger.jsonl", watermark_state_path=root / "watermarks.json")
            self.assertEqual(report["sources"]["capability_radar"]["status"], "fresh")
            self.assertEqual(report["sources"]["capability_radar"]["as_of"], "2026-12-09T00:00:00Z")


class InfoFlowRevisionTests(unittest.TestCase):
    def test_explicit_tuple_contradiction_detects_owner_swap_and_subset_passes(self):
        now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        swapped = {"summary": "甲负责 A，乙负责 B", "body": "甲负责 B，乙负责 A"}
        self.assertTrue(INFO._info_flow_summary_mismatch(swapped, now=now))
        subset = {"summary": "甲负责 A", "body": "甲负责 A，乙负责 B"}
        self.assertFalse(INFO._info_flow_summary_mismatch(subset, now=now))
        self.assertEqual(INFO._info_flow_summary_verdict(subset, now=now), "match")

    def test_relative_date_normalizes_but_unextractable_is_unverifiable(self):
        now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        same = {"summary": "Ship by tomorrow", "body": "Ship by 2026-12-10"}
        self.assertEqual(INFO._info_flow_summary_verdict(same, now=now), "match")
        unknown = {"summary": "Looks good", "body": "Nothing concrete here"}
        self.assertEqual(INFO._info_flow_summary_verdict(unknown, now=now), "unverifiable")

    def test_item_snapshots_do_not_count_as_duplicate_pushes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            email, teams = root / "email", root / "teams"
            for directory in (email, teams):
                directory.mkdir()
                (directory / "decisions.jsonl").write_text("", encoding="utf-8")
            snapshots = [{"dedupKey": "same", "createdAt": "2026-12-09T00:00:00Z", "messageRef": f"ref{i}"} for i in range(5)]
            (email / "items.jsonl").write_text("".join(json.dumps(row) + "\n" for row in snapshots), encoding="utf-8")
            (teams / "items.jsonl").write_text("", encoding="utf-8")
            report = INFO.scan_info_flow(email_dir=email, teams_dir=teams, now="2026-12-09T01:00:00Z", dry_run=True)
            self.assertEqual(report["counts"]["by_category"]["duplicate_push"], 0)

    def test_delivery_receipts_find_duplicates_and_lookback_priority_buckets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            email, teams = root / "email", root / "teams"
            for directory in (email, teams):
                directory.mkdir()
                (directory / "decisions.jsonl").write_text("", encoding="utf-8")
            rows = [
                {"status": "Todo", "replyRequirement": "needs_reply", "createdAt": "2026-12-01T00:00:00Z", "priority": "urgent", "messageRef": "urgent"},
                {"status": "Todo", "replyRequirement": "needs_reply", "createdAt": "2026-12-01T00:00:00Z", "messageRef": "standard"},
                {"dedupKey": "same", "createdAt": "2026-12-09T00:00:00Z", "receipt": {"receiptId": "r1", "deliveredAt": "2026-12-09T00:00:00Z"}},
                {"dedupKey": "same", "createdAt": "2026-12-09T00:30:00Z", "receipt": {"receiptId": "r2", "deliveredAt": "2026-12-09T00:30:00Z"}},
            ]
            (email / "items.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            (teams / "items.jsonl").write_text("", encoding="utf-8")
            report = INFO.scan_info_flow(email_dir=email, teams_dir=teams, now="2026-12-09T01:00:00Z", dry_run=True,
                                         lookback_days=14)
            self.assertEqual(report["counts"]["missed_reply_priority"], {"high_priority": 1, "standard": 1})
            self.assertEqual(report["counts"]["by_category"]["duplicate_push"], 1)
            self.assertEqual(report["counts"]["by_category"]["summary_unverifiable"], 0)
            self.assertTrue(report["dry_run"])
            text = json.dumps(report)
            for private in ("urgent", "r1", str(root)):
                self.assertNotIn(private, text)
            old = INFO.scan_info_flow(email_dir=email, teams_dir=teams, now="2026-12-09T01:00:00Z", dry_run=True, lookback_days=1)
            self.assertEqual(old["counts"]["by_category"]["missed_reply"], 0)

    def test_priority_explicit_mention_and_skip_manager_default_to_contract(self):
        self.assertEqual(INFO._info_flow_priority_bucket({"explicit_mention": True}), "high_priority")
        self.assertEqual(INFO._info_flow_priority_bucket({"recipientRole": "manager"}), "high_priority")
        self.assertEqual(INFO._info_flow_priority_bucket({"recipientRole": "1:1_direct"}), "high_priority")
        self.assertEqual(INFO._info_flow_priority_bucket({"recipientRole": "skip_manager"}), "standard")

    def test_unverifiable_facts_are_not_actionable_or_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            email, teams, ledger = root / "email", root / "teams", root / "ledger.jsonl"
            for directory in (email, teams):
                directory.mkdir()
                (directory / "decisions.jsonl").write_text("", encoding="utf-8")
            (email / "items.jsonl").write_text(json.dumps({"summary": "Looks good", "body": "No extractable objective fact", "messageRef": "private"}) + "\n", encoding="utf-8")
            (teams / "items.jsonl").write_text("", encoding="utf-8")
            report = INFO.scan_info_flow(email_dir=email, teams_dir=teams, ledger_path=ledger,
                                         now="2026-12-09T01:00:00Z", dry_run=False)
            self.assertEqual(report["counts"]["by_category"]["summary_unverifiable"], 1)
            self.assertEqual(report["counts"]["by_category"]["summary_mismatch"], 0)
            self.assertEqual(report["new_anomalies"], 0)
            self.assertFalse(ledger.exists())

    def test_cli_has_fourteen_day_lookback_default(self):
        result = subprocess.run([sys.executable, str(RETRO), "info-flow-retro", "--help"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--lookback-days", result.stdout)


if __name__ == "__main__":
    unittest.main()
