from __future__ import annotations

from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RETRO = ROOT / "skills/skill-retro/scripts/skill_retro.py"
M2 = ROOT / "skills/m2-dispatcher/scripts/m2_preflight.py"
sys.path.insert(0, str(ROOT / "skills/skill-retro/scripts"))
from retro_core import info_flow_retro as INFO
from retro_core import outcome_ledger as OUTCOME
from retro_core import ring5_escape as RING5


def record() -> dict:
    return {
        "unit": "ring5", "node_id": "E9", "grain": "task", "scope": "cross_stage",
        "key": {"goal_id": "test-goal", "spec_sha": None, "pr": None, "release": None, "cohort": None},
        "finding": {"kind": "escape", "claim": "Record a reproduced verification failure", "evidence_refs": ["test://evidence"]},
        "attribution": {"trigger": "ring5", "contributing": [], "detect_gap": "L2", "recover_gap": None, "best_intervention_point": "ring5/L2"},
        "verdict_source": "deterministic", "confidence": "corroborated",
        "intervention": {"kind": "hard_gate", "target_path": "skills/example.py"},
        "exposure": {"min_samples": 5, "samples": 0, "as_of": None},
        "coverage": {"status": "partial", "as_of": "2026-12-09T00:00:00Z", "reason": None},
        "state_reason": "Record observed evidence before intervention",
    }


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


class InfoFlowTests(unittest.TestCase):
    def test_four_deterministic_signals_hash_refs_and_private_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            email, teams, ledger, report = root / "email", root / "teams", root / "ledger.jsonl", root / "report.json"
            now = datetime(2026, 12, 9, tzinfo=timezone.utc)
            common = {"createdAt": "2026-12-01T00:00:00Z", "updatedAt": "2026-12-01T00:00:00Z"}
            rows_email = [
                {**common, "status": "Todo", "dedupKey": "reply", "messageRef": "private-ref-1", "replyRequirement": "needs_chat_reply"},
                {**common, "status": "Todo", "dedupKey": "late", "messageRef": "private-ref-2", "draft": {"deadline": "2026-12-02T00:00:00Z"}},
                {**common, "status": "Informational", "dedupKey": "summary", "messageRef": "private-ref-3", "summary": "甲负责 A", "body": "甲负责 B"},
                {**common, "status": "Informational", "dedupKey": "dupe", "messageRef": "private-ref-4",
                 "receipt": {"receiptId": "delivery-4", "deliveredAt": "2026-12-01T00:00:00Z"}},
                {**common, "status": "Informational", "dedupKey": "dupe", "sourceMessageId": "private-ref-5",
                 "receipt": {"receiptId": "delivery-5", "deliveredAt": "2026-12-01T00:30:00Z"}},
            ]
            write_jsonl(email / "items.jsonl", rows_email)
            write_jsonl(email / "decisions.jsonl", [])
            write_jsonl(teams / "items.jsonl", [{**common, "status": "Done", "dedupKey": "closed", "messageRef": "never-leak"}])
            write_jsonl(teams / "decisions.jsonl", [])
            result = INFO.scan_info_flow(email_dir=email, teams_dir=teams, ledger_path=ledger, now=now,
                                         dry_run=False, report_path=report, reply_hours=24, duplicate_hours=24)
            cats = result["counts"]["by_category"]
            self.assertEqual({name for name, count in cats.items() if count},
                             {"missed_reply", "overdue", "summary_mismatch", "duplicate_push"})
            text = report.read_text(encoding="utf-8")
            for private in ("private-ref-1", "private-ref-2", "current_user", "manager", "Do not ship"):
                self.assertNotIn(private, text)
            self.assertNotIn("anomalies", result)
            self.assertEqual(result["counts"]["by_category"]["summary_unverifiable"], 0)
            self.assertEqual(report.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(OUTCOME.list_outcomes(ledger)), 4)
            self.assertTrue(all(row["evaluation_state"] == "confirmed" for row in OUTCOME.list_outcomes(ledger)))

    def test_summary_comparison_only_compares_present_facts(self) -> None:
        row = {"summary": "Ship 4 by 2026-12-11; owner: current_user", "body": "Ship 4 by 2026-12-11; owner: current_user"}
        self.assertFalse(INFO._info_flow_summary_mismatch(row))
        row["body"] = "Do not ship 4 by 2026-12-11; owner: current_user"
        self.assertTrue(INFO._info_flow_summary_mismatch(row))

    def test_cli_returns_exit_two_when_no_new_anomalies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for source in (root / "email", root / "teams"):
                write_jsonl(source / "items.jsonl", [])
                write_jsonl(source / "decisions.jsonl", [])
            result = subprocess.run([sys.executable, str(RETRO), "info-flow-retro", "--email-dir", str(root / "email"),
                                     "--teams-dir", str(root / "teams"), "--ledger-path", str(root / "ledger.jsonl"),
                                     "--now", "2026-12-09T00:00:00Z"], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(json.loads(result.stdout)["new_anomalies"], 0)


class Ring5Tests(unittest.TestCase):
    def test_first_failed_stage_and_inconclusive_full_green(self) -> None:
        for stage in ("D1", "L1", "L2", "G2"):
            with self.subTest(stage=stage):
                values = {name: "passed" for name in ("D1", "L1", "L2", "G2", "L3", "R1")}
                values[stage] = "failed"
                out = RING5.classify_ring5_escape({"escaped": True, "stages": values}, dry_run=True)
                self.assertEqual(out["state"], "observed")
                self.assertEqual(out["attribution"]["detect_gap"], stage)
        partial = RING5.classify_ring5_escape({"escaped": True, "stages": {"D1": "failed"}}, dry_run=True)
        self.assertEqual(partial["state"], "inconclusive")
        self.assertIsNone(partial["attribution"]["detect_gap"])
        green = {name: "passed" for name in ("D1", "L1", "L2", "G2", "L3", "R1")}
        out = RING5.classify_ring5_escape({"escaped": True, "stages": green}, dry_run=True)
        self.assertEqual(out["state"], "inconclusive")
        self.assertIsNone(out["attribution"]["detect_gap"])

    def test_explicit_gap_without_event_evidence_is_inconclusive(self) -> None:
        out = RING5.classify_ring5_escape({"escaped": True, "detect_gap": "L2"}, dry_run=True)
        self.assertEqual(out["state"], "inconclusive")
        self.assertIsNone(out["attribution"]["detect_gap"])
        out = RING5.classify_ring5_escape({"escaped": True, "detect_gap": "L2", "events": {"L2": "failed"}}, dry_run=True)
        self.assertEqual(out["state"], "inconclusive")
        self.assertIsNone(out["attribution"]["detect_gap"])


class OutcomeBridgeTests(unittest.TestCase):
    def test_verify_findings_optional_recording_and_architecture_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "outcomes.jsonl"
            findings = [{"id": "contract-1", "title": "Contract mismatch", "category": "contract_breach",
                         "repro_cmd": [sys.executable, "-c", "raise SystemExit(1)"]}]
            result = subprocess.run([sys.executable, str(RETRO), "verify-findings", "--findings-json", json.dumps(findings),
                                     "--record-outcome", "--ledger-path", str(ledger)], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = OUTCOME.list_outcomes(ledger)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["evaluation_state"], "confirmed")
            self.assertEqual(json.loads(result.stdout)["recorded_outcome_ids"], [rows[0]["outcome_id"]])

    def test_record_outcome_full_state_flow_sample_lock_and_m2_bridge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "outcomes.jsonl"
            source = record()
            source.update({"intervention_id": "intervention-test", "deployment_id": "deployment-test",
                           "intervention": {"kind": "hard_gate", "intervention_id": "intervention-test"},
                           "deployment": {"deployment_id": "deployment-test", "activated_at": "2026-12-01T00:00:00Z", "version": "v2"},
                           "exposure_policy": {"min_samples": 5, "maturity_rule": {"min_samples": 5, "required_cohorts": ["cohort-test"], "observation_window_days": 0}}})
            row = OUTCOME.append_outcome(source, ledger)
            row = OUTCOME.advance_outcome(row["outcome_id"], "confirmed", path=ledger, state_reason="Advance lifecycle")
            row = OUTCOME.advance_outcome(row["outcome_id"], "intervened", path=ledger, state_reason="Advance lifecycle")
            row = OUTCOME.advance_deployment(row["outcome_id"], "change_requested", path=ledger, state_reason="Request deployment")
            row = OUTCOME.advance_deployment(row["outcome_id"], "deployed", path=ledger, state_reason="Deploy",
                                             deployment_id="deployment-test", intervention_id="intervention-test",
                                             activated_at="2026-12-01T00:00:00Z", version="v2")
            for state in ("awaiting_exposure",):
                row = OUTCOME.advance_outcome(row["outcome_id"], state, path=ledger, state_reason="Advance lifecycle")
            with self.assertRaisesRegex(ValueError, "samples are derived"):
                OUTCOME.advance_outcome(row["outcome_id"], "verified", path=ledger,
                                        state_reason="Do not trust caller samples", samples=4,
                                        exposure_as_of="2026-12-09T00:00:00Z")
            for i in range(5):
                row = OUTCOME.record_exposure(row["outcome_id"], {
                    "exposure_id": f"bridge-{i}", "intervention_id": "intervention-test",
                    "deployment_id": "deployment-test", "consumer_version": "v2",
                    "event_at": f"2026-12-0{i + 2}T00:00:00Z", "cohort": "cohort-test"}, path=ledger)
            result = subprocess.run([sys.executable, str(M2), "record-outcome", "--advance-id", row["outcome_id"],
                                     "--state", "awaiting_exposure", "--exposure-as-of", "2026-12-09T00:00:00Z",
                                     "--ledger-path", str(ledger), "--json"], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(OUTCOME.list_outcomes(ledger)[0]["evaluation_state"], "awaiting_exposure")


if __name__ == "__main__":
    unittest.main()
