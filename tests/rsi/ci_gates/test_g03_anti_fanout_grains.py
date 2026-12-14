"""CI Gate G-03: Cross-grain anti-fan-out verification across session x tool_event x skill_exposure."""

from __future__ import annotations

import hashlib
import unittest

from rsi_warehouse import RSIWarehouse


def _sha256(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


class TestG03AntiFanoutGrains(unittest.TestCase):
    def test_cross_midnight_session_multi_child_zero_fanout(self) -> None:
        # 2026-04-01 23:50:00 CST == 2026-04-01 15:50:00 UTC == 1775058600000 ms
        day1_late_ms = 1775058600000
        # 2026-04-02 00:10:00 CST == 2026-04-01 16:10:00 UTC == 1775059800000 ms
        day2_early_ms = 1775059800000

        batch = {
            "batch_id": "g03-batch-001",
            "device_id": "dev-g03",
            "collector_name": "g03_fixture",
            "collector_version": "1.0.0",
            "started_at_utc_ms": day1_late_ms,
            "finished_at_utc_ms": day2_early_ms,
            "devices": [{"device_id": "dev-g03", "host_role": "primary"}],
            "agent_hosts": [{"agent_host": "pi", "display_name": "Pi", "log_format": "jsonl"}],
            "model_harnesses": [
                {"harness_type": "pi", "model_id": "model-g03", "provider_family": "example"}
            ],
            "skill_versions": [
                {
                    "skill_slug": "anti-fanout-skill",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "content_sha256": _sha256("anti-fanout-v1"),
                    "valid_from_utc_ms": day1_late_ms - 60_000,
                }
            ],
            "coverage_expectations": [
                {
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "device_id": "dev-g03",
                    "source_kind": "pi_session",
                    "metric_family": "skill_exposure",
                    "is_required": 1,
                }
            ],
            "source_generations": [
                {
                    "device_id": "dev-g03",
                    "source_kind": "pi_session",
                    "agent_host": "pi",
                    "source_natural_key": "g03-log",
                    "first_line_sha256": _sha256("g03-line-1"),
                    "pointer_uri": "rsi://g03/pi/session.jsonl",
                    "last_known_size_bytes": 1024,
                    "first_seen_utc_ms": day1_late_ms,
                }
            ],
            # 1 session spanning midnight across 2 CST days (2026-04-01 -> 2026-04-02)
            "sessions": [
                {
                    "device_id": "dev-g03",
                    "agent_host": "pi",
                    "external_session_id": "g03-sess-midnight",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "started_at_utc_ms": day1_late_ms,
                    "ended_at_utc_ms": day2_early_ms,
                    "turn_count": 4,
                    "source_natural_key": "g03-log",
                    "byte_offset_start": 0,
                    "byte_offset_end": 1024,
                    "excerpt_sha256": _sha256("g03-sess"),
                }
            ],
            # 3 tool_events in the same session
            "tool_events": [
                {
                    "device_id": "dev-g03",
                    "agent_host": "pi",
                    "external_session_id": "g03-sess-midnight",
                    "tool_call_natural_id": f"tool-{idx}",
                    "occurred_at_utc_ms": day1_late_ms + idx * 1000,
                    "tool_name": "read",
                    "is_error": 1 if idx == 2 else 0,
                    "source_natural_key": "g03-log",
                    "excerpt_sha256": _sha256(f"g03-tool-{idx}"),
                }
                for idx in (1, 2, 3)
            ],
            # 2 skill_exposures in the same session across 2 CST days
            "skill_exposures": [
                {
                    "device_id": "dev-g03",
                    "agent_host": "pi",
                    "external_session_id": "g03-sess-midnight",
                    "exposure_natural_id": "exp-day1",
                    "skill_slug": "anti-fanout-skill",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "exposure_kind": "skill_md",
                    "occurred_at_utc_ms": day1_late_ms + 5_000,
                    "post_exposure_errors": 1,
                    "exposure_tokens": 100,
                    "source_natural_key": "g03-log",
                    "excerpt_sha256": _sha256("g03-exp-1"),
                },
                {
                    "device_id": "dev-g03",
                    "agent_host": "pi",
                    "external_session_id": "g03-sess-midnight",
                    "exposure_natural_id": "exp-day2",
                    "skill_slug": "anti-fanout-skill",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "exposure_kind": "reference",
                    "occurred_at_utc_ms": day2_early_ms - 5_000,
                    "post_exposure_errors": 0,
                    "exposure_tokens": 150,
                    "source_natural_key": "g03-log",
                    "excerpt_sha256": _sha256("g03-exp-2"),
                },
            ],
            "coverage_daily": [
                {
                    "event_date_cst": "2026-04-01",
                    "device_id": "dev-g03",
                    "source_kind": "pi_session",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "coverage_status": "complete",
                },
                {
                    "event_date_cst": "2026-04-02",
                    "device_id": "dev-g03",
                    "source_kind": "pi_session",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "coverage_status": "complete",
                },
            ],
            "warehouse_clock": {
                "as_of_utc_ms": day2_early_ms,
                "as_of_date_cst": "2026-04-02",
            },
        }

        # Independent hand-computed expected totals (1 session x 2 CST days x 3 tools x 2 exposures)
        expected = {
            "distinct_session_count": 1,
            "session_days": 2,
            "tool_events": 3,
            "total_exposures": 2,
        }

        with RSIWarehouse(":memory:") as wh:
            wh.ingest(batch)

            grain_res = wh.run_query("session_grain_summary", level="L1")
            self.assertEqual(grain_res["row_count"], 2)
            self.assertEqual({row["event_date_cst"] for row in grain_res["rows"]}, {"2026-04-01", "2026-04-02"})
            for metric, exp_val in expected.items():
                # Session identity is distinct within each date window, not additive across dates.
                actual = (
                    max(int(row[metric]) for row in grain_res["rows"])
                    if metric == "distinct_session_count"
                    else sum(int(row[metric]) for row in grain_res["rows"])
                )
                self.assertEqual(
                    actual - exp_val,
                    0,
                    f"Fan-out detected on {metric}: expected={exp_val}, actual={actual}",
                )

            ads_res = wh.run_query(
                "v_ads_skill_version_comparison",
                level="L1",
                filters={"skill_slug": "anti-fanout-skill"},
            )
            self.assertEqual(ads_res["row_count"], 1)
            ads_row = ads_res["rows"][0]
            self.assertEqual(ads_row["distinct_session_count"], 1)
            self.assertEqual(ads_row["session_days"], 2)
            self.assertEqual(ads_row["total_exposures"], 2)
            self.assertEqual(ads_row["coverage_state"], "covered")

    def test_multi_harness_multi_version_and_dws_regrouping_zero_fanout(self) -> None:
        # 2026-04-01 10:00:00 CST == 1775008800000 ms
        t0 = 1775008800000
        t1 = t0 + 60_000
        batch = {
            "batch_id": "g03-multi-001",
            "device_id": "dev-g03-multi",
            "collector_name": "g03_multi_fixture",
            "collector_version": "1.0.0",
            "started_at_utc_ms": t0,
            "finished_at_utc_ms": t1,
            "devices": [{"device_id": "dev-g03-multi", "host_role": "primary"}],
            "agent_hosts": [{"agent_host": "pi", "display_name": "Pi", "log_format": "jsonl"}],
            "model_harnesses": [
                {"harness_type": "pi", "model_id": "model-a", "provider_family": "example"},
                {"harness_type": "pi", "model_id": "model-b", "provider_family": "example"},
            ],
            "skill_versions": [
                {
                    "skill_slug": "skill-multi-ver",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "content_sha256": _sha256("multi-v1"),
                    "valid_from_utc_ms": t0 - 120_000,
                },
                {
                    "skill_slug": "skill-multi-ver",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "content_sha256": _sha256("multi-v2"),
                    "valid_from_utc_ms": t0 + 30_000,
                },
            ],
            "coverage_expectations": [
                {
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "device_id": "dev-g03-multi",
                    "source_kind": "pi_session",
                    "metric_family": "skill_exposure",
                    "is_required": 1,
                }
            ],
            "source_generations": [
                {
                    "device_id": "dev-g03-multi",
                    "source_kind": "pi_session",
                    "agent_host": "pi",
                    "source_natural_key": "g03-multi-log",
                    "first_line_sha256": _sha256("g03-multi-line"),
                    "pointer_uri": "rsi://g03/pi/multi.jsonl",
                    "last_known_size_bytes": 512,
                    "first_seen_utc_ms": t0,
                }
            ],
            "sessions": [
                {
                    "device_id": "dev-g03-multi",
                    "agent_host": "pi",
                    "external_session_id": "sess-single-day-a",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "model_harness": {
                        "harness_type": "pi",
                        "model_id": "model-a",
                        "provider_family": "example",
                    },
                    "started_at_utc_ms": t0,
                    "ended_at_utc_ms": t1,
                    "source_natural_key": "g03-multi-log",
                    "excerpt_sha256": _sha256("sess-single-day-a"),
                },
                {
                    "device_id": "dev-g03-multi",
                    "agent_host": "pi",
                    "external_session_id": "sess-single-day-b",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "model_harness": {
                        "harness_type": "pi",
                        "model_id": "model-b",
                        "provider_family": "example",
                    },
                    "started_at_utc_ms": t0 + 1_000,
                    "ended_at_utc_ms": t1,
                    "source_natural_key": "g03-multi-log",
                    "excerpt_sha256": _sha256("sess-single-day-b"),
                },
            ],
            # Two sessions on the same day across 2 harnesses:
            # - sess-single-day-a (model-a) touches v1 AND v2 (multi-version on same session)
            # - sess-single-day-b (model-b) touches v1 (2nd harness bucket in dws_skill_daily)
            "skill_exposures": [
                {
                    "device_id": "dev-g03-multi",
                    "agent_host": "pi",
                    "external_session_id": "sess-single-day-a",
                    "exposure_natural_id": "exp-v1-a",
                    "skill_slug": "skill-multi-ver",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "model_harness": {
                        "harness_type": "pi",
                        "model_id": "model-a",
                        "provider_family": "example",
                    },
                    "exposure_kind": "skill_md",
                    "occurred_at_utc_ms": t0 + 5_000,
                    "source_natural_key": "g03-multi-log",
                    "excerpt_sha256": _sha256("exp-v1-a"),
                },
                {
                    "device_id": "dev-g03-multi",
                    "agent_host": "pi",
                    "external_session_id": "sess-single-day-b",
                    "exposure_natural_id": "exp-v1-b",
                    "skill_slug": "skill-multi-ver",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "model_harness": {
                        "harness_type": "pi",
                        "model_id": "model-b",
                        "provider_family": "example",
                    },
                    "exposure_kind": "reference",
                    "occurred_at_utc_ms": t0 + 10_000,
                    "source_natural_key": "g03-multi-log",
                    "excerpt_sha256": _sha256("exp-v1-b"),
                },
                {
                    "device_id": "dev-g03-multi",
                    "agent_host": "pi",
                    "external_session_id": "sess-single-day-a",
                    "exposure_natural_id": "exp-v2-a",
                    "skill_slug": "skill-multi-ver",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "model_harness": {
                        "harness_type": "pi",
                        "model_id": "model-a",
                        "provider_family": "example",
                    },
                    "exposure_kind": "script",
                    "occurred_at_utc_ms": t0 + 40_000,
                    "source_natural_key": "g03-multi-log",
                    "excerpt_sha256": _sha256("exp-v2-a"),
                },
            ],
            "coverage_daily": [
                {
                    "event_date_cst": "2026-04-01",
                    "device_id": "dev-g03-multi",
                    "source_kind": "pi_session",
                    "privacy_tier": "public",
                    "scope_id": "global_public",
                    "coverage_status": "complete",
                }
            ],
            "warehouse_clock": {
                "as_of_utc_ms": t1,
                "as_of_date_cst": "2026-04-01",
            },
        }

        with RSIWarehouse(":memory:") as wh:
            wh.ingest(batch)

            # 1. Multi-harness across 2 sessions on 1 day: v1 has 2 sessions/2 exposures; v2 has 1 session/1 exposure
            l1 = wh.run_query(
                "v_ads_skill_version_comparison",
                level="L1",
                filters={"skill_slug": "skill-multi-ver"},
            )
            self.assertEqual(l1["row_count"], 2)
            by_sha = {r["content_sha256"]: r for r in l1["rows"]}
            v1_row = by_sha[_sha256("multi-v1")]
            v2_row = by_sha[_sha256("multi-v2")]
            self.assertEqual(v1_row["total_exposures"], 2)
            self.assertEqual(v1_row["distinct_session_count"], 2)
            self.assertEqual(v1_row["session_days"], 2)
            self.assertEqual(v2_row["total_exposures"], 1)
            self.assertEqual(v2_row["distinct_session_count"], 1)
            self.assertEqual(v2_row["session_days"], 1)

            # 2. Multi-version L0 anti-fanout: 2 distinct sessions total (sess-a touched v1+v2, sess-b touched v1)
            #    L0 MUST report 2 distinct sessions, NOT 2 + 1 = 3!
            l0 = wh.run_query(
                "v_ads_skill_version_comparison",
                level="L0",
                filters={"skill_slug": "skill-multi-ver"},
            )
            self.assertEqual(l0["metrics"]["distinct_session_count"], 2)
            self.assertEqual(l0["metrics"]["session_days"], 2)
            self.assertEqual(l0["metrics"]["total_exposures"], 3)

            # 3. Atomic DWS partition rebuild on regrouping:
            # Update sess-single-day-b's harness from model-b -> model-a; child exposure reconciles
            # and stale (date, dev, v1, model-b) DWS row MUST vanish!
            _, dws_before = wh.store.query_readonly("SELECT * FROM dws_skill_daily")
            self.assertEqual(len(dws_before), 3)

            regroup_batch = {
                "batch_id": "g03-multi-002",
                "device_id": "dev-g03-multi",
                "started_at_utc_ms": t1 + 1000,
                "finished_at_utc_ms": t1 + 2000,
                "source_generations": batch["source_generations"],
                "sessions": [
                    {
                        "device_id": "dev-g03-multi",
                        "agent_host": "pi",
                        "external_session_id": "sess-single-day-b",
                        "privacy_tier": "public",
                        "scope_id": "global_public",
                        "model_harness": {
                            "harness_type": "pi",
                            "model_id": "model-a",
                            "provider_family": "example",
                        },
                        "started_at_utc_ms": t0 + 1_000,
                        "ended_at_utc_ms": t1,
                        "source_natural_key": "g03-multi-log",
                        "excerpt_sha256": _sha256("sess-single-day-b"),
                    }
                ],
            }
            wh.ingest(regroup_batch)

            _, dws_after = wh.store.query_readonly("SELECT * FROM dws_skill_daily")
            self.assertEqual(
                len(dws_after),
                2,
                f"Expected stale orphan DWS row to be deleted on partition rebuild, got {dws_after}",
            )


if __name__ == "__main__":
    unittest.main()
