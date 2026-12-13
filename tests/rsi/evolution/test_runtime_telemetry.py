import unittest

from rsi_evolution.runtime_telemetry import (
    BudgetCheckpointTracker,
    CHECKPOINTS,
    classify_batch,
    deduplicate_records,
    runtime_evidence,
)


class RuntimeTelemetryTests(unittest.TestCase):
    def test_budget_checkpoints_emit_once_at_frozen_percentages(self):
        tracker = BudgetCheckpointTracker(max_seconds=100)
        self.assertEqual([], tracker.observe(elapsed_seconds=49))
        first = tracker.observe(elapsed_seconds=70, phase="execute")
        self.assertEqual([50, 70], [item["checkpoint_pct"] for item in first])
        self.assertEqual([85], [item["checkpoint_pct"] for item in tracker.observe(elapsed_seconds=85, phase="execute")])
        later = tracker.observe(elapsed_seconds=95, phase="recover")
        self.assertEqual([95], [item["checkpoint_pct"] for item in later])
        self.assertEqual([], tracker.observe(elapsed_seconds=100))

    def test_runtime_evidence_redacts_and_deduplicates_recovery_records(self):
        records = [
            {"event_id": "r1", "event": "timeout", "path": "fixture-root/private", "token": "synthetic-secret"},
            {"event_id": "r1", "event": "timeout", "path": "fixture-root/private", "token": "synthetic-secret"},
            {"event_id": "r2", "event": "requeue_recovery", "email": "alice@example.com"},
        ]
        evidence = runtime_evidence("TK2", records, status="active")
        self.assertEqual(2, evidence["summary"]["record_count"])
        self.assertEqual(1, evidence["summary"]["timeouts"])
        self.assertEqual(1, evidence["summary"]["recoveries"])
        rendered = str(evidence)
        self.assertNotIn("synthetic-secret", rendered)
        self.assertNotIn("alice@example.com", rendered)
        self.assertNotIn("fixture-root/private", rendered)
        self.assertEqual("[REDACTED]", evidence["records"][0]["path"])
        self.assertEqual("[REDACTED]", evidence["records"][0]["token"])

    def test_retry_and_requeue_evidence_is_idempotent(self):
        records = [
            {"event_id": "retry-1", "event": "retry"},
            {"event_id": "retry-1", "event": "retry"},
            {"event_id": "requeue-1", "event": "requeue"},
            {"event_id": "recovery-1", "event": "recovery"},
        ]
        self.assertEqual(3, len(deduplicate_records(records)))
        summary = runtime_evidence("TK2", records)["summary"]
        self.assertEqual({"retries": 1, "requeues": 1, "recoveries": 1}, {
            key: summary[key] for key in ("retries", "requeues", "recoveries")
        })

    def test_evidence_mode_is_validated_independently_of_lifecycle_status(self):
        for mode in ("host_measured", "simulated", "unavailable"):
            with self.subTest(mode=mode):
                evidence = runtime_evidence("task", [], status="active", evidence_mode=mode)
                self.assertEqual(mode, evidence["evidence_mode"])
                self.assertEqual("active", evidence["status"])
        self.assertEqual("unavailable", runtime_evidence("task", [])["evidence_mode"])
        for mode in ("", "measured", None):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, "invalid evidence_mode"):
                runtime_evidence("task", [], evidence_mode=mode)

    def test_legacy_dict_metrics_preserve_record_and_do_not_mutate_input(self):
        legacy = {"event_id": "legacy", "event": "timeout", "elapsed_sec": 12}
        self.assertEqual([legacy], deduplicate_records(legacy))
        evidence = runtime_evidence("task", legacy, evidence_mode="host_measured")
        self.assertEqual([legacy], evidence["records"])
        self.assertEqual(1, evidence["summary"]["timeouts"])
        self.assertEqual(12, legacy["elapsed_sec"])

    def test_jev_unavailable_or_uncertain_uses_fallback(self):
        candidates = [{"id": "a", "detail": "private alice@example.com"}]
        fallback = lambda items: [{"id": item["id"], "label": "model"} for item in items]
        unavailable = classify_batch(candidates, enabled=True, jev_batch=None, fallback=fallback)
        self.assertEqual("fallback", unavailable["source"])
        self.assertEqual("unavailable", unavailable["reason"])
        uncertain = classify_batch(
            candidates,
            enabled=True,
            jev_batch=lambda _: [{"id": "a", "uncertain": True}],
            fallback=fallback,
        )
        self.assertEqual("fallback", uncertain["source"])
        self.assertEqual("uncertain", uncertain["reason"])
        self.assertNotIn("alice@example.com", str(uncertain))

    def test_disabled_jev_and_checkpoint_contract_are_deterministic(self):
        result = classify_batch(
            [{"id": "a", "token": "secret"}],
            enabled=False,
            jev_batch=lambda _: self.fail("JEV must not be called when disabled"),
        )
        self.assertEqual(("fallback", "disabled"), (result["source"], result["reason"]))
        self.assertEqual((50, 70, 85, 95), CHECKPOINTS)


if __name__ == "__main__":
    unittest.main()
