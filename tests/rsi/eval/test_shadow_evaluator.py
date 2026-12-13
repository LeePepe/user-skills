"""W2-B reversible soft-rule shadow trial evaluator contracts."""

from __future__ import annotations

import hashlib
from pathlib import Path
import unittest

from rsi_eval.open_factory_profile import load_and_validate_tuning_config
from rsi_eval.shadow_evaluator import WarehouseShadowTrialEvaluator
from rsi_warehouse.store import SQLiteWALStore


ROOT = Path(__file__).resolve().parents[3]


class FakeStore:
    def __init__(self, row: dict) -> None:
        self.row = dict(row)

    def query_readonly(self, sql, params=()):
        if "ods_tuning_config" in sql:
            return (["config_row_id"], [{
                "config_row_id": 1,
                "min_shadow_days": 7,
                "max_shadow_days": 14,
                "min_shadow_samples": 20,
                "min_shadow_precision": 0.85,
                "max_shadow_fp_rate": 0.05,
                "demote_fp_rate": 0.05,
                "demote_zero_hit_days": 30,
            }])
        if "v_ads_shadow_rule_readiness" in sql:
            return (list(self.row), [dict(self.row)])
        raise AssertionError(f"Unexpected query: {sql}")


class TestShadowEvaluator(unittest.TestCase):
    @staticmethod
    def _row(**overrides) -> dict:
        row = {
            "rule_id": "rule-one",
            "trial_id": "trial-one",
            "shadow_status": "keep_shadow",
            "shadow_days": 8,
            "would_block_count": 30,
            "tp_count": 29,
            "fp_count": 1,
            "precision_rate": 29 / 30,
            "false_positive_rate": 1 / 30,
            "rolling_tp_count": 29,
            "rolling_observed_days": 30,
        }
        row.update(overrides)
        return row

    @staticmethod
    def _seed_real_trial(
        store: SQLiteWALStore,
        *,
        trial_id: str,
        start_utc_ms: int,
        as_of_utc_ms: int,
        samples: list[tuple[int, str, bool]],
    ) -> None:
        load_and_validate_tuning_config(ROOT / "rsi" / "config" / "tuning.json", store)
        device_id = f"dev-{trial_id}"
        batch_id = f"batch-{trial_id}"
        rule_id = f"rule-{trial_id}"
        rule_sha = hashlib.sha256(rule_id.encode("utf-8")).hexdigest()
        store.upsert_device(device_id, now_utc_ms=start_utc_ms)
        store.upsert_agent_host("pi", "Pi", now_utc_ms=start_utc_ms)
        harness_sk = store.upsert_model_harness("pi", "test-model", "local", now_utc_ms=start_utc_ms)
        store.ensure_ingest_batch(
            batch_id,
            device_id,
            "test",
            "1.0",
            start_utc_ms,
            status="committed",
            finished_at_utc_ms=as_of_utc_ms,
        )
        generation_id = store.register_source_generation(
            device_id,
            "pi_session",
            f"session-{trial_id}.jsonl",
            hashlib.sha256(trial_id.encode("utf-8")).hexdigest(),
            f"rsi-source://{device_id}/pi/session-{trial_id}.jsonl",
            batch_id,
            agent_host="pi",
            first_seen_utc_ms=start_utc_ms,
        )
        session_sk = store.upsert_session(
            device_id,
            "pi",
            f"session-{trial_id}",
            "public",
            "global_public",
            harness_sk,
            start_utc_ms,
            generation_id,
            hashlib.sha256(f"excerpt-{trial_id}".encode("utf-8")).hexdigest(),
            batch_id,
        )
        store.upsert_rule(
            rule_id,
            f"skill-{trial_id}",
            "soft_guideline",
            "public",
            "global_public",
            introduced_at_utc_ms=start_utc_ms,
        )
        store.record_shadow_trial(
            trial_id,
            rule_id,
            rule_sha,
            "public",
            "global_public",
            start_utc_ms,
            batch_id,
        )
        for index, (day_offset, label, missed) in enumerate(sorted(samples, key=lambda item: item[0])):
            occurred = start_utc_ms + day_offset * 86_400_000 + index
            shadow_eval_sk = store.record_shadow_evaluation(
                f"eval-{trial_id}-{index}",
                rule_id,
                rule_sha,
                trial_id,
                "public",
                "global_public",
                session_sk,
                1,
                occurred,
                batch_id,
            )
            if label:
                store.append_shadow_label_event(
                    shadow_eval_sk,
                    occurred + 1,
                    batch_id,
                    confirmed_true_positive=1 if label == "tp" else 0,
                    confirmed_false_positive=1 if label == "fp" else 0,
                    missed_signal_flagged=1 if missed else 0,
                )

    def test_tuning_helper_validates_and_syncs_through_store_seam(self) -> None:
        with SQLiteWALStore(":memory:") as store:
            config = load_and_validate_tuning_config(ROOT / "rsi" / "config" / "tuning.json", store)
            self.assertEqual(config["defaultDisclosureLevel"], "L0")
            _cols, rows = store.query_readonly(
                "SELECT config_id, min_shadow_samples, max_shadow_fp_rate FROM ods_tuning_config"
            )
            self.assertEqual(rows[0]["config_id"], "canonical-zero-pii")
            self.assertEqual(rows[0]["min_shadow_samples"], 20)

    def test_promotion_requires_all_thresholds_and_hard_gate_is_impossible(self) -> None:
        evaluator = WarehouseShadowTrialEvaluator(FakeStore(self._row()))
        decision = evaluator.evaluate_shadow_trial(trial_id="trial-one")
        self.assertEqual(decision.to_tier, "deterministic_advisory")
        self.assertEqual(decision.action, "promote")
        with self.assertRaisesRegex(ValueError, "HardConstraint"):
            evaluator.evaluate_shadow_trial(
                trial_id="trial-one",
                requested_tier="hard_gate",
            )

        insufficient = WarehouseShadowTrialEvaluator(FakeStore(self._row(would_block_count=19, tp_count=19, fp_count=0)))
        self.assertEqual(
            insufficient.evaluate_shadow_trial(trial_id="trial-one").to_tier,
            "shadow_trial",
        )

    def test_real_view_blind_spot_blocks_promotion(self) -> None:
        start = 1_735_689_600_000
        samples = []
        for index in range(20):
            samples.append((index % 7, "tp", index == 19))
        with SQLiteWALStore(":memory:") as store:
            self._seed_real_trial(
                store,
                trial_id="blind-spot",
                start_utc_ms=start,
                as_of_utc_ms=start + 10 * 86_400_000,
                samples=samples,
            )
            _columns, rows = store.query_readonly(
                "SELECT * FROM v_ads_shadow_rule_readiness WHERE trial_id = ?",
                ("blind-spot",),
            )
            self.assertEqual(rows[0]["missed_signal_count"], 1)
            self.assertEqual(rows[0]["shadow_status"], "keep_shadow")
            decision = WarehouseShadowTrialEvaluator(store).evaluate_shadow_trial(trial_id="blind-spot")
            self.assertEqual((decision.action, decision.to_tier), ("keep", "shadow_trial"))

    def test_real_view_elapsed_expiry_demotes_with_low_shadow_days(self) -> None:
        start = 1_735_689_600_000
        with SQLiteWALStore(":memory:") as store:
            self._seed_real_trial(
                store,
                trial_id="expired-window",
                start_utc_ms=start,
                as_of_utc_ms=start + 20 * 86_400_000,
                samples=[(0, "", False)],
            )
            _columns, rows = store.query_readonly(
                "SELECT elapsed_calendar_days, shadow_days, shadow_status "
                "FROM v_ads_shadow_rule_readiness WHERE trial_id = ?",
                ("expired-window",),
            )
            self.assertGreater(rows[0]["elapsed_calendar_days"], 14)
            self.assertLess(rows[0]["shadow_days"], 7)
            decision = WarehouseShadowTrialEvaluator(store).evaluate_shadow_trial(trial_id="expired-window")
            self.assertEqual((decision.action, decision.to_tier), ("demote", "llm_advisory"))

    def test_real_view_day_14_demotes_ungraduated_and_promotes_graduated(self) -> None:
        start = 1_735_689_600_000
        cases = (
            (
                "ungraduated",
                [(0, "", False)],
                "demote_candidate",
                "demote",
                "llm_advisory",
                "maximum_shadow_window_exceeded",
            ),
            (
                "graduated",
                [(index % 7, "tp", False) for index in range(20)],
                "promote_ready",
                "promote",
                "deterministic_advisory",
                "all_shadow_graduation_thresholds_passed",
            ),
        )
        for trial_id, samples, status, action, tier, reason in cases:
            with self.subTest(trial_id=trial_id), SQLiteWALStore(":memory:") as store:
                self._seed_real_trial(
                    store,
                    trial_id=trial_id,
                    start_utc_ms=start,
                    as_of_utc_ms=start + 13 * 86_400_000,
                    samples=samples,
                )
                _columns, rows = store.query_readonly(
                    "SELECT elapsed_calendar_days, shadow_status "
                    "FROM v_ads_shadow_rule_readiness WHERE trial_id = ?",
                    (trial_id,),
                )
                self.assertEqual(rows[0]["elapsed_calendar_days"], 14)
                self.assertEqual(rows[0]["shadow_status"], status)
                decision = WarehouseShadowTrialEvaluator(store).evaluate_shadow_trial(trial_id=trial_id)
                self.assertEqual(decision.metrics["policy"]["maxShadowDays"], 14)
                self.assertEqual((decision.action, decision.to_tier), (action, tier))
                self.assertEqual(decision.reasons, (reason,))

    def test_real_view_deterministic_fp_demotion_waits_for_min_samples(self) -> None:
        start = 1_735_689_600_000
        with SQLiteWALStore(":memory:") as store:
            self._seed_real_trial(
                store,
                trial_id="single-fp",
                start_utc_ms=start,
                as_of_utc_ms=start + 10 * 86_400_000,
                samples=[(0, "fp", False)],
            )
            decision = WarehouseShadowTrialEvaluator(store).evaluate_shadow_trial(
                trial_id="single-fp",
                current_tier="deterministic_advisory",
            )
            self.assertEqual((decision.action, decision.to_tier), ("keep", "deterministic_advisory"))

        with SQLiteWALStore(":memory:") as store:
            samples = [(index % 7, "fp" if index < 2 else "tp", False) for index in range(20)]
            self._seed_real_trial(
                store,
                trial_id="many-fp",
                start_utc_ms=start,
                as_of_utc_ms=start + 10 * 86_400_000,
                samples=samples,
            )
            decision = WarehouseShadowTrialEvaluator(store).evaluate_shadow_trial(
                trial_id="many-fp",
                current_tier="deterministic_advisory",
            )
            self.assertEqual((decision.action, decision.to_tier), ("demote", "shadow_trial"))

    def test_deterministic_demotion_is_reversible_on_fp_or_zero_hit(self) -> None:
        fp = WarehouseShadowTrialEvaluator(
            FakeStore(self._row(tp_count=18, fp_count=2, false_positive_rate=0.10))
        )
        fp_decision = fp.evaluate_shadow_trial(
            trial_id="trial-one",
            current_tier="deterministic_advisory",
        )
        self.assertEqual((fp_decision.action, fp_decision.to_tier), ("demote", "shadow_trial"))

        zero = WarehouseShadowTrialEvaluator(
            FakeStore(self._row(rolling_tp_count=0, rolling_observed_days=30, shadow_status="demote_candidate"))
        )
        zero_decision = zero.evaluate_shadow_trial(
            trial_id="trial-one",
            current_tier="deterministic_advisory",
        )
        self.assertEqual((zero_decision.action, zero_decision.to_tier), ("demote", "llm_advisory"))


if __name__ == "__main__":
    unittest.main()
