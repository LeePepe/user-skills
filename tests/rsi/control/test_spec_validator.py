"""Comprehensive Stage 1 + Stage 2 unit tests for SpecValidator and evidence_models."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from rsi_control.evidence_models import (
    ScorerReport,
    ScorerResult,
)
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_control.spec_models import OpenFactoryExecutionProfile
from rsi_control.spec_validator import (
    CANONICAL_GREGORIAN_YEARS,
    DEFAULT_SCHEMAS_DIR,
    SpecValidator,
    UPSTREAM_SCHEMA_SHA256,
)


def _valid_tuning_config() -> dict:
    return {
        "schemaVersion": "rsi-spec/v1",
        "configId": "default-rsi-tuning",
        "defaultDisclosureLevel": "L0",
        "jevGreyZoneBounds": {"low": 0.30, "high": 0.70, "minMargin": 0.25},
        "slowTrackSampling": {"stratifiedTargetRate": 0.25, "randomBaselineRate": 0.10},
        "shadowPolicy": {
            "minShadowDays": 7,
            "maxShadowDays": 14,
            "minShadowSamples": 5,
            "minPrecision": 0.85,
            "maxFalsePositiveRate": 0.10,
            "demoteFalsePositiveRate": 0.20,
            "demoteZeroHitDays": 30,
        },
        "greyZoneCardBudget": {"maxCardsPerBatch": 5, "cadence": "weekly"},
        "modelTierRouting": {
            "L1_deterministic": {"enabled": True, "provider": "local_script", "fallbackTier": "none"},
            "L15_jev": {"enabled": True, "provider": "local_jev", "timeoutSeconds": 2, "fallbackTier": "L1_deterministic"},
            "L2_fast_semantic": {"enabled": True, "provider": "fast_tier", "reasoningLevel": "medium", "fallbackTier": "L3_frontier_review"},
            "L3_frontier_review": {"enabled": True, "provider": "frontier_tier", "reasoningLevel": "high", "fallbackTier": "none"},
        },
    }


def _valid_gate_manifest() -> dict:
    return {
        "schemaVersion": "rsi-spec/v1",
        "manifestId": "rsi-v2-default-gates",
        "displayName": "RSI v2 Default Gate Manifest",
        "semanticJudgeMinPriority": 100,
        "trialPolicy": {
            "trialPeriodDays": 14,
            "trialStatus": "active",
            "autoMergeEnabled": False,
            "enforcedAtStage": "pre_merge",
        },
        "deterministicHardGates": [
            {
                "id": "RG-01",
                "displayName": "Zero-PII",
                "category": "zero_pii",
                "stage": "pre_ingest",
                "priority": 10,
                "enforcer": "script",
                "mandatory": True,
                "blocking": True,
                "precedesSemanticJudge": True,
                "enabled": True,
            },
            {
                "id": "RG-02",
                "displayName": "Evidence Completeness",
                "category": "evidence_completeness",
                "stage": "pre_score",
                "priority": 20,
                "enforcer": "schema",
                "mandatory": True,
                "blocking": True,
                "precedesSemanticJudge": True,
                "enabled": True,
            },
            {
                "id": "RG-03",
                "displayName": "Autonomy Redline",
                "category": "autonomy_redline",
                "stage": "pre_dispatch",
                "priority": 30,
                "enforcer": "schema",
                "mandatory": True,
                "blocking": True,
                "precedesSemanticJudge": True,
                "enabled": True,
            },
            {
                "id": "RG-04",
                "displayName": "Clean Worktree",
                "category": "clean_worktree",
                "stage": "pre_pr_open",
                "priority": 40,
                "enforcer": "script",
                "mandatory": True,
                "blocking": True,
                "precedesSemanticJudge": True,
                "enabled": True,
            },
            {
                "id": "RG-05",
                "displayName": "Trial PR Merge Lock",
                "category": "trial_pr_merge_lock",
                "stage": "pre_merge",
                "priority": 50,
                "enforcer": "ci_check",
                "mandatory": True,
                "blocking": True,
                "precedesSemanticJudge": True,
                "enabled": True,
            },
        ],
        "humanApprovalGates": [
            {
                "id": "RG-06-create",
                "displayName": "Approve New Skill",
                "actionScope": "create_new_skill",
                "stage": "pre_dispatch",
                "priority": 110,
                "enforcer": "owner_approval",
                "blocking": True,
                "enabled": True,
                "requiresHardGateIds": ["RG-01", "RG-02", "RG-03"],
            },
            {
                "id": "RG-06-retire",
                "displayName": "Approve Retire Skill",
                "actionScope": "retire_whole_skill",
                "stage": "pre_pr_open",
                "priority": 120,
                "enforcer": "owner_approval",
                "blocking": True,
                "enabled": True,
                "requiresHardGateIds": ["RG-01", "RG-04"],
            },
            {
                "id": "RG-06-merge",
                "displayName": "Approve Trial PR Merge",
                "actionScope": "trial_pr_merge",
                "stage": "pre_merge",
                "priority": 130,
                "enforcer": "owner_approval",
                "blocking": True,
                "enabled": True,
                "requiresHardGateIds": ["RG-01", "RG-04", "RG-05"],
            },
        ],
    }


def _make_automation_template(
    tid: str,
    cron: str,
    scope: str,
    stagger: int,
    bindings: dict,
    *,
    tz: str = "Asia/Shanghai",
) -> dict:
    return {
        "schemaVersion": "rsi-spec/v1",
        "id": tid,
        "displayName": tid,
        "cadence": {"kind": "cron", "cron": cron},
        "hostScope": scope,
        "buddyBindings": bindings,
        "staggerMinutes": stagger,
        "timezone": tz,
        "executionMode": "agent",
        "preRunHook": {"enabled": True, "command": "python3 scripts/precheck.py", "onFailure": "skip_run"},
        "silentWhenIdle": True,
        "budgetCap": {"maxTokensPerRun": 100000, "maxDispatchesPerRun": 3},
        "cleanWorktreeRequired": True,
        "enabled": True,
    }


class TestSpecValidator(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.validator = SpecValidator(DEFAULT_SCHEMAS_DIR)

    def test_stage1_keyword_coverage_and_12_schemas_loaded(self) -> None:
        self.assertEqual(len(self.validator.schema_validator.docs), 12)
        self.assertEqual(self.validator.schema_validator.collect_unknown_keywords(), set())

    def test_upstream_mit_schema_exact_sha256_pass_and_tamper_fail(self) -> None:
        res = self.validator.verify_upstream_schema_checksums()
        self.assertTrue(res.ok, res.messages)
        self.assertEqual(len(UPSTREAM_SCHEMA_SHA256), 4)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_schemas = Path(tmp) / "schemas"
            shutil.copytree(DEFAULT_SCHEMAS_DIR, tmp_schemas)
            # Tamper a single byte in scorer.schema.json
            scorer_path = tmp_schemas / "scorer.schema.json"
            scorer_path.write_text(scorer_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
            tampered_validator = SpecValidator(tmp_schemas)
            tampered_res = tampered_validator.verify_upstream_schema_checksums()
            self.assertFalse(tampered_res.ok)
            self.assertIn("upstream_schema_checksum_mismatch", tampered_res.error_codes)

            # Tampered registry MUST also be rejected automatically by validate_document()
            doc_res = tampered_validator.validate_document(
                _valid_tuning_config(), "rsi-tuning-config.schema.json"
            )
            self.assertFalse(doc_res.ok)
            self.assertIn("upstream_schema_checksum_mismatch", doc_res.error_codes)

    def test_non_finite_floats_nan_and_inf_rejected(self) -> None:
        cfg = _valid_tuning_config()
        for bad_val in (float("nan"), float("inf"), float("-inf")):
            bad_margin = {
                **cfg,
                "jevGreyZoneBounds": {"low": 0.30, "high": 0.70, "minMargin": bad_val},
            }
            res = self.validator.validate_document(bad_margin, "rsi-tuning-config.schema.json")
            self.assertFalse(res.ok, f"Should reject non-finite minMargin={bad_val!r}")

            bad_scorer = {
                "name": "nan-scorer",
                "scopeMode": "task",
                "labels": [
                    {"value": "pass", "score": 1.0},
                    {"value": "fail", "score": 0.0},
                ],
                "passingScore": bad_val,
            }
            res_sc = self.validator.validate_document(bad_scorer, "scorer.schema.json")
            self.assertFalse(res_sc.ok, f"Should reject non-finite passingScore={bad_val!r}")

            # Nested non-finite float inside x-* extension MUST be rejected by both validate_document and validate_syntax
            bad_ext_scorer = {
                "name": "ext-nan-scorer",
                "scopeMode": "task",
                "labels": [
                    {"value": "pass", "score": 1.0},
                    {"value": "fail", "score": 0.0},
                ],
                "passingScore": 0.8,
                "x-extra": {"nested": [{"score": bad_val}]},
            }
            res_ext_doc = self.validator.validate_document(bad_ext_scorer, "scorer.schema.json")
            self.assertFalse(res_ext_doc.ok, f"Should reject x-extra non-finite {bad_val!r}")
            self.assertIn("non_finite_number", res_ext_doc.error_codes)
            res_ext_syn = self.validator.validate_syntax(bad_ext_scorer, "scorer.schema.json")
            self.assertTrue(any(i.code == "non_finite_number" for i in res_ext_syn))

    def test_tuning_config_valid_and_semantic_negatives(self) -> None:
        cfg = _valid_tuning_config()
        self.assertTrue(self.validator.validate_document(cfg, "rsi-tuning-config.schema.json").ok)

        # Inverted low >= high
        bad_bounds = {**cfg, "jevGreyZoneBounds": {"low": 0.70, "high": 0.70, "minMargin": 0.25}}
        res_bounds = self.validator.validate_document(bad_bounds, "rsi-tuning-config.schema.json")
        self.assertFalse(res_bounds.ok)
        self.assertIn("jev_grey_low_must_be_lt_high", res_bounds.error_codes)

        # minShadowDays > maxShadowDays
        bad_days = {**cfg, "shadowPolicy": {**cfg["shadowPolicy"], "minShadowDays": 20, "maxShadowDays": 14}}
        res_days = self.validator.validate_document(bad_days, "rsi-tuning-config.schema.json")
        self.assertFalse(res_days.ok)
        self.assertIn("min_shadow_days_gt_max", res_days.error_codes)

        # maxFalsePositiveRate > demoteFalsePositiveRate
        bad_fp = {**cfg, "shadowPolicy": {**cfg["shadowPolicy"], "maxFalsePositiveRate": 0.30, "demoteFalsePositiveRate": 0.20}}
        res_fp = self.validator.validate_document(bad_fp, "rsi-tuning-config.schema.json")
        self.assertFalse(res_fp.ok)
        self.assertIn("max_fp_gt_demote_fp", res_fp.error_codes)

        # Cyclic fallback graph: L2 -> L3 -> L15 -> L2
        cyclic_routing = {
            **cfg["modelTierRouting"],
            "L15_jev": {"enabled": True, "provider": "local_jev", "fallbackTier": "L2_fast_semantic"},
            "L2_fast_semantic": {"enabled": True, "provider": "fast_tier", "fallbackTier": "L3_frontier_review"},
            "L3_frontier_review": {"enabled": True, "provider": "frontier_tier", "fallbackTier": "L15_jev"},
        }
        res_cycle = self.validator.validate_document({**cfg, "modelTierRouting": cyclic_routing}, "rsi-tuning-config.schema.json")
        self.assertFalse(res_cycle.ok)
        self.assertTrue(any(code.startswith("fallback_cycle_from_") for code in res_cycle.error_codes))

    def test_automation_4_to_7_full_31_day_zero_collision_and_collision_rejection(self) -> None:
        dual_b = {"primary": "primary_rsi_buddy", "auxiliary": "auxiliary_rsi_buddy"}
        templates = [
            _make_automation_template("fast-heal-2h", "20 */2 * * *", "dual_host", 20, dual_b),
            _make_automation_template("daily-dw-and-slow-track", "50 3 * * *", "dual_host", 20, dual_b),
            _make_automation_template("weekly-mine-prune-bench", "30 4 * * 0", "dual_host", 20, dual_b),
            _make_automation_template("monthly-whole-skill-gate", "0 9 1 * *", "primary_only", 0, {"primary": "primary_rsi_buddy"}),
        ]
        res = self.validator.validate_automation_set(templates)
        self.assertTrue(res.ok, res.messages)
        self.assertEqual(len(res.compiled_instances), 7)

        # Collision negative: monthly gate collides with fast-heal-2h::primary at 08:20 on day 1
        colliding = list(templates)
        colliding[3] = _make_automation_template(
            "monthly-whole-skill-gate", "20 8 1 * *", "primary_only", 0, {"primary": "primary_rsi_buddy"}
        )
        res_col = self.validator.validate_automation_set(colliding)
        self.assertFalse(res_col.ok)
        self.assertIn("same_buddy_cron_collision", res_col.error_codes)

        # Mismatched buddy binding rejected at Stage 1
        bad_binding = _make_automation_template(
            "bad-binding", "0 9 1 * *", "primary_only", 0, {"primary": "auxiliary_rsi_buddy"}
        )
        res_bind = self.validator.validate_document(bad_binding, "rsi-automation.schema.json")
        self.assertFalse(res_bind.ok)

    def test_schedule_day31_midnight_rollover_mixed_timezone_and_interval(self) -> None:
        dual_b = {"primary": "primary_rsi_buddy", "auxiliary": "auxiliary_rsi_buddy"}
        aux_b = {"auxiliary": "auxiliary_rsi_buddy"}
        pri_b = {"primary": "primary_rsi_buddy"}

        # 1. Day-31 collision detection (Dec 31 09:00 UTC)
        t_day31 = _make_automation_template("month-end", "0 9 31 * *", "primary_only", 0, pri_b, tz="UTC")
        t_daily = _make_automation_template("daily-9am", "0 9 * * *", "primary_only", 0, pri_b, tz="UTC")
        res_day31 = self.validator.validate_automation_set([t_day31, t_daily])
        self.assertFalse(res_day31.ok)
        self.assertIn("same_buddy_cron_collision", res_day31.error_codes)

        # 2. Sunday 23:50 + 20m stagger rolls over to Monday 00:10 (NEVER Sunday 00:10!)
        t_sun_late = _make_automation_template("sun-late", "50 23 * * 0", "dual_host", 20, dual_b, tz="UTC")
        t_sun_early_aux = _make_automation_template("sun-early-aux", "10 0 * * 0", "auxiliary_only", 0, aux_b, tz="UTC")
        res_no_false_col = self.validator.validate_automation_set([t_sun_late, t_sun_early_aux])
        self.assertTrue(res_no_false_col.ok, res_no_false_col.messages)

        # Collides with Monday 00:10 on auxiliary_rsi_buddy!
        t_mon_early_aux = _make_automation_template("mon-early-aux", "10 0 * * 1", "auxiliary_only", 0, aux_b, tz="UTC")
        res_rollover_col = self.validator.validate_automation_set([t_sun_late, t_mon_early_aux])
        self.assertFalse(res_rollover_col.ok)
        self.assertIn("same_buddy_cron_collision", res_rollover_col.error_codes)

        # 3. Mixed-timezone collision: Asia/Shanghai 09:00 == UTC 01:00
        t_shanghai = _make_automation_template("shanghai-9am", "0 9 * * *", "primary_only", 0, pri_b, tz="Asia/Shanghai")
        t_utc = _make_automation_template("utc-1am", "0 1 * * *", "primary_only", 0, pri_b, tz="UTC")
        res_tz_col = self.validator.validate_automation_set([t_shanghai, t_utc])
        self.assertFalse(res_tz_col.ok)
        self.assertIn("same_buddy_cron_collision", res_tz_col.error_codes)

        # 4. Invalid timezone rejected fail-closed
        t_bad_tz = _make_automation_template("bad-tz", "0 9 * * *", "primary_only", 0, pri_b, tz="Mars/Olympus_Mons")
        res_bad_tz = self.validator.validate_document(t_bad_tz, "rsi-automation.schema.json")
        self.assertFalse(res_bad_tz.ok)
        self.assertIn("invalid_timezone", res_bad_tz.error_codes)

        # 5. Interval cadence collision with cron on same buddy at 00:00 UTC
        t_interval = {
            **_make_automation_template("every-60m", "0 * * * *", "primary_only", 0, pri_b, tz="UTC"),
            "cadence": {"kind": "interval", "intervalMinutes": 60},
        }
        res_int_col = self.validator.validate_automation_set([t_interval, t_utc])
        self.assertFalse(res_int_col.ok)
        self.assertIn("same_buddy_cron_collision", res_int_col.error_codes)

        # 6. Full-year 366-day leap-year scan catches February-only (including Feb 29) collisions
        t_feb_15 = _make_automation_template("feb-15", "0 9 15 2 *", "primary_only", 0, pri_b, tz="UTC")
        t_feb_daily = _make_automation_template("feb-daily", "0 9 * 2 *", "primary_only", 0, pri_b, tz="UTC")
        res_feb_col = self.validator.validate_automation_set([t_feb_15, t_feb_daily])
        self.assertFalse(res_feb_col.ok)
        self.assertIn("same_buddy_cron_collision", res_feb_col.error_codes)

        t_leap_day = _make_automation_template("leap-day", "15 10 29 2 *", "primary_only", 0, pri_b, tz="UTC")
        t_feb_1015 = _make_automation_template("feb-1015", "15 10 * 2 *", "primary_only", 0, pri_b, tz="UTC")
        res_leap_col = self.validator.validate_automation_set([t_leap_day, t_feb_1015])
        self.assertFalse(res_leap_col.ok)
        self.assertIn("same_buddy_cron_collision", res_leap_col.error_codes)

        # 7. Standard POSIX dom+dow OR semantics: "0 9 15 1 1" fires on Jan 15 OR any Monday in Jan
        # In Jan 2028, Jan 15 is Saturday (not Monday), and Jan 3 is Monday (not the 15th).
        # Under AND semantics it would fire 0 times in Jan 2028; under POSIX OR semantics it collides with Jan Mondays!
        t_dom_and_dow = _make_automation_template("jan-15-or-mon", "0 9 15 1 1", "primary_only", 0, pri_b, tz="UTC")
        t_jan_mon = _make_automation_template("jan-mon", "0 9 * 1 1", "primary_only", 0, pri_b, tz="UTC")
        res_or_col = self.validator.validate_automation_set([t_dom_and_dow, t_jan_mon])
        self.assertFalse(res_or_col.ok)
        self.assertIn("same_buddy_cron_collision", res_or_col.error_codes)

        # 8. Unsupported cron syntax / impossible date (Feb 31) fails closed
        for bad_cron in ("0 9 ? * MON", "0 9 5/10 * *", "@daily"):
            t_bad = _make_automation_template("bad-cron", bad_cron, "primary_only", 0, pri_b, tz="UTC")
            self.assertFalse(
                self.validator.validate_document(t_bad, "rsi-automation.schema.json").ok,
                f"Should reject unsupported cron {bad_cron!r}",
            )
        t_feb31 = _make_automation_template("feb-31", "0 9 31 2 *", "primary_only", 0, pri_b, tz="UTC")
        res_feb31 = self.validator.validate_automation_set([t_feb31])
        self.assertFalse(res_feb31.ok)
        self.assertIn("unsupported_schedule", res_feb31.error_codes)

        # 9. All 14 unique Gregorian calendar year types are covered (7 Jan-1 weekdays x {common, leap}),
        # catching Jan 1 ("0 9 1 1 *") vs Mondays in Jan ("0 9 * 1 1") colliding on 2029-01-01!
        import calendar
        from datetime import date

        year_types = {
            (calendar.isleap(y), date(y, 1, 1).weekday()) for y in CANONICAL_GREGORIAN_YEARS
        }
        self.assertEqual(len(year_types), 14)

        t_jan_first = _make_automation_template("jan-1", "0 9 1 1 *", "primary_only", 0, pri_b, tz="UTC")
        t_jan_mondays = _make_automation_template("jan-mondays", "0 9 * 1 1", "primary_only", 0, pri_b, tz="UTC")
        res_jan_col = self.validator.validate_automation_set([t_jan_first, t_jan_mondays])
        self.assertFalse(res_jan_col.ok)
        self.assertIn("same_buddy_cron_collision", res_jan_col.error_codes)
        self.assertTrue(
            any("2029-01-01" in issue.message for issue in res_jan_col.issues),
            f"Expected collision on 2029-01-01, got {res_jan_col.messages}",
        )

        # 10. Continuous epoch-anchored interval collision across 28-year Gregorian cycle:
        # Weekly UTC interval (10080 min = 7 days) anchored at 2026-01-01T00:00:00Z (Thu)
        # MUST collide with "0 0 2 1 *" (Jan 2 midnight UTC) on 2031-01-02T00:00:00+00:00 (261 weeks later)!
        t_weekly_interval = {
            **_make_automation_template("weekly-interval", "0 0 * * *", "primary_only", 0, pri_b, tz="UTC"),
            "cadence": {"kind": "interval", "intervalMinutes": 10080},
        }
        t_jan2_midnight = _make_automation_template("jan-2-midnight", "0 0 2 1 *", "primary_only", 0, pri_b, tz="UTC")
        res_weekly_col = self.validator.validate_automation_set([t_weekly_interval, t_jan2_midnight])
        self.assertFalse(res_weekly_col.ok)
        self.assertIn("same_buddy_cron_collision", res_weekly_col.error_codes)
        self.assertTrue(
            any("2031-01-02" in issue.message for issue in res_weekly_col.issues),
            f"Expected continuous interval collision on 2031-01-02, got {res_weekly_col.messages}",
        )

        # Interval vs interval: 60m + 90m on same buddy collide at 2026-01-01T00:00:00+00:00
        t_int_90 = {
            **_make_automation_template("every-90m", "0 * * * *", "primary_only", 0, pri_b, tz="UTC"),
            "cadence": {"kind": "interval", "intervalMinutes": 90},
        }
        res_int_int_col = self.validator.validate_automation_set([t_interval, t_int_90])
        self.assertFalse(res_int_int_col.ok)
        self.assertIn("same_buddy_cron_collision", res_int_int_col.error_codes)

        # Non-colliding interval vs cron: weekly UTC interval (00:00 UTC) vs daily 00:05 UTC
        t_daily_0005 = _make_automation_template("daily-0005", "5 0 * * *", "primary_only", 0, pri_b, tz="UTC")
        res_weekly_ok = self.validator.validate_automation_set([t_weekly_interval, t_daily_0005])
        self.assertTrue(res_weekly_ok.ok, res_weekly_ok.messages)

    def test_dst_spring_forward_gap_cron_vs_interval_collision_detected(self) -> None:
        pri_b = {"primary": "primary_rsi_buddy"}
        # Exact Pass 5 reviewer counterexample:
        # "30 2 10 3 *" in America/New_York hits spring-forward gap on 2047-03-10 02:30 -> 2047-03-10T07:30:00Z,
        # colliding with UTC interval 11_143_170 minutes anchored at 2026-01-01T00:00:00Z!
        t_dst_cron = _make_automation_template(
            "ny-dst-gap-cron",
            "30 2 10 3 *",
            "primary_only",
            0,
            pri_b,
            tz="America/New_York",
        )
        t_dst_interval = {
            **_make_automation_template("utc-dst-interval", "0 0 * * *", "primary_only", 0, pri_b, tz="UTC"),
            "cadence": {"kind": "interval", "intervalMinutes": 11_143_170},
        }
        res = self.validator.validate_automation_set([t_dst_cron, t_dst_interval])
        self.assertFalse(res.ok, "Expected DST spring-forward collision on 2047-03-10T07:30:00Z to be detected")
        self.assertIn("same_buddy_cron_collision", res.error_codes)
        self.assertTrue(
            any("2047-03-10T07:30:00+00:00" in issue.message for issue in res.issues),
            f"Expected collision timestamp 2047-03-10T07:30:00+00:00, got {res.messages}",
        )

    def test_gate_manifest_id_uniqueness_and_stage_ordering(self) -> None:
        manifest = _valid_gate_manifest()
        self.assertTrue(self.validator.validate_document(manifest, "rsi-gate.schema.json").ok)

        # Duplicate gate ID across deterministic and human gates
        dup = json.loads(json.dumps(manifest))
        dup["humanApprovalGates"][0]["id"] = "RG-01"
        res_dup = self.validator.validate_document(dup, "rsi-gate.schema.json")
        self.assertFalse(res_dup.ok)
        self.assertIn("duplicate_gate_id", res_dup.error_codes)

        # Unknown requiresHardGateIds reference
        unknown_ref = json.loads(json.dumps(manifest))
        unknown_ref["humanApprovalGates"][0]["requiresHardGateIds"].append("RG-99")
        res_unk = self.validator.validate_document(unknown_ref, "rsi-gate.schema.json")
        self.assertFalse(res_unk.ok)
        self.assertIn("unknown_required_hard_gate_id", res_unk.error_codes)

        # Hard gate stage after human gate stage (RG-05 is pre_merge > pre_dispatch)
        bad_order = json.loads(json.dumps(manifest))
        bad_order["humanApprovalGates"][0]["requiresHardGateIds"].append("RG-05")
        res_order = self.validator.validate_document(bad_order, "rsi-gate.schema.json")
        self.assertFalse(res_order.ok)
        self.assertIn("hard_gate_stage_after_human_gate", res_order.error_codes)

    def test_open_factory_scorer_and_benchmark_profiles(self) -> None:
        valid_scorer = {
            "name": "skill-edit-quality",
            "scopeMode": "task",
            "labels": [
                {"value": "pass", "score": 1.0},
                {"value": "fail", "score": 0.0},
            ],
            "passingScore": 0.8,
            "runner": "local",
        }
        self.assertTrue(self.validator.validate_document(valid_scorer, "scorer.schema.json").ok)

        # Reject unknown cloud runner
        cloud_scorer = {**valid_scorer, "runner": "warp-cloud-gpu"}
        res_cloud = self.validator.validate_document(cloud_scorer, "scorer.schema.json")
        self.assertFalse(res_cloud.ok)
        self.assertIn("unsupported_runner", res_cloud.error_codes)

        # Reject unknown blueprint stage
        stage_scorer = {
            "name": "stage-scorer",
            "stages": ["mystery-blueprint-stage"],
            "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
            "passingScore": 0.7,
        }
        res_stage = self.validator.validate_document(stage_scorer, "scorer.schema.json")
        self.assertFalse(res_stage.ok)
        self.assertIn("unknown_blueprint_stage", res_stage.error_codes)

        # Benchmark task: non-empty 40-hex lowercase startingRepoRefs + deterministic fingerprint
        sha_a = "a" * 40
        sha_b = "b" * 40
        task = {
            "title": "Pin test",
            "prompt": "Run checks",
            "successCriteria": "All tests pass",
            "startingRepoRefs": [
                f"github:org/repo-b@{sha_b}",
                {"codeForge": "github", "owner": "org", "repo": "repo-a", "ref": sha_a},
            ],
        }
        res_task = self.validator.validate_document(task, "benchmark-task.schema.json")
        self.assertTrue(res_task.ok, res_task.messages)
        expected_fp = hashlib.sha256(
            f"github:org/repo-a@{sha_a}\ngithub:org/repo-b@{sha_b}".encode("utf-8")
        ).hexdigest()
        self.assertEqual(res_task.repo_refs_fingerprint_sha256, expected_fp)

        # Reject empty startingRepoRefs
        res_empty = self.validator.validate_document({**task, "startingRepoRefs": []}, "benchmark-task.schema.json")
        self.assertFalse(res_empty.ok)
        self.assertIn("missing_starting_repo_refs", res_empty.error_codes)

        # Reject uppercase hex SHA
        res_upper = self.validator.validate_document(
            {**task, "startingRepoRefs": [f"github:org/repo-a@{'A' * 40}"]},
            "benchmark-task.schema.json",
        )
        self.assertFalse(res_upper.ok)
        self.assertIn("non_lowercase_sha40_ref", res_upper.error_codes)

        # Reject unknown cloud runner in benchmark-suite
        bad_suite = {
            "name": "suite-a",
            "scopeMode": "task",
            "correctnessScorer": {"runner": "cloud-ephemeral"},
        }
        res_suite = self.validator.validate_document(bad_suite, "benchmark-suite.schema.json")
        self.assertFalse(res_suite.ok)
        self.assertIn("unsupported_runner", res_suite.error_codes)

        # Custom profile can allow a specific blueprint stage
        custom_profile = OpenFactoryExecutionProfile(allowed_blueprint_stages=frozenset({"verify-stage"}))
        ok_stage = self.validator.validate_document(
            {**stage_scorer, "stages": ["verify-stage"]},
            "scorer.schema.json",
            profile=custom_profile,
        )
        self.assertTrue(ok_stage.ok, ok_stage.messages)

        # Unregistered worker must be rejected fail-closed by default profile (scorer, suite, and suite overrides)
        worker_scorer = {
            "name": "worker-scorer",
            "workers": ["unregistered-worker"],
            "labels": [{"value": "pass", "score": 1.0}, {"value": "fail", "score": 0.0}],
            "passingScore": 0.8,
        }
        res_unreg_scorer = self.validator.validate_document(worker_scorer, "scorer.schema.json")
        self.assertFalse(res_unreg_scorer.ok)
        self.assertIn("unknown_worker_target", res_unreg_scorer.error_codes)

        # Root sub_ref spellings ("#", "", "scorer.schema.json#", "scorer.schema.json", "./scorer.schema.json#")
        # and cross-file root sub_ref MUST all enforce full Stage 2 profile & worker allowlist!
        for root_ref in ("#", "", "scorer.schema.json#", "scorer.schema.json", "./scorer.schema.json#"):
            res_root_ref = self.validator.validate_document(
                worker_scorer, "scorer.schema.json", sub_ref=root_ref
            )
            self.assertFalse(res_root_ref.ok, f"sub_ref={root_ref!r} must enforce worker allowlist")
            self.assertIn("unknown_worker_target", res_root_ref.error_codes)

        res_cross_file_ref = self.validator.validate_document(
            worker_scorer, "common.schema.json", sub_ref="scorer.schema.json#"
        )
        self.assertFalse(res_cross_file_ref.ok)
        self.assertIn("unknown_worker_target", res_cross_file_ref.error_codes)

        worker_suite = {
            "name": "worker-suite",
            "worker": "unregistered-worker",
        }
        res_unreg_suite = self.validator.validate_document(worker_suite, "benchmark-suite.schema.json")
        self.assertFalse(res_unreg_suite.ok)
        self.assertIn("unknown_worker_target", res_unreg_suite.error_codes)

        override_suite = {
            "name": "override-suite",
            "scopeMode": "task",
            "configurations": [
                {
                    "name": "cfg-a",
                    "workers": [
                        {"worker": "rogue-override-worker", "model": "fast-tier"},
                    ],
                }
            ],
        }
        res_unreg_override = self.validator.validate_document(override_suite, "benchmark-suite.schema.json")
        self.assertFalse(res_unreg_override.ok)
        self.assertIn("unknown_worker_target", res_unreg_override.error_codes)

        # Explicitly registering workers allows them
        worker_profile = OpenFactoryExecutionProfile(
            allowed_workers=frozenset({"unregistered-worker", "rogue-override-worker"})
        )
        self.assertTrue(
            self.validator.validate_document(worker_scorer, "scorer.schema.json", profile=worker_profile).ok
        )
        self.assertTrue(
            self.validator.validate_document(worker_suite, "benchmark-suite.schema.json", profile=worker_profile).ok
        )
        self.assertTrue(
            self.validator.validate_document(override_suite, "benchmark-suite.schema.json", profile=worker_profile).ok
        )

    def test_evidence_models_wire_dicts_pass_schemas_100_percent(self) -> None:
        raw_bytes = b'{"event":"read","status":"ok"}\n'
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        ptr = {
            "kind": "raw_pointer",
            "refId": "ptr-1",
            "sourceGenerationId": "gen-1",
            "contentSha256": sha256,
            "pointerUri": "rsi-source://primary-dev/gen-1/session-1.jsonl",
            "byteStart": 0,
            "byteEnd": len(raw_bytes),
        }
        draft = {
            "schemaVersion": "rsi-spec/v1",
            "draftId": "draft-1",
            "evalKind": "skill_edit_review",
            "deviceId": "primary-dev",
            "privacyTier": "public",
            "scopeId": "global_public",
            "sourceObservationIds": ["obs-1"],
            "dossier": {
                "schemaVersion": "rsi-spec/v1",
                "dossierId": "dos-1",
                "sessionKey": {
                    "deviceId": "primary-dev",
                    "agentHost": "pi",
                    "externalSessionId": "sess-1",
                },
                "privacyTier": "public",
                "scopeId": "global_public",
                "userIntent": "Verify contract compliance",
                "toolSummary": {"totalCalls": 2, "errorCalls": 0, "distinctTools": ["read", "edit"]},
                "skillExposures": [{"skillSlug": "skill-contract", "exposureCount": 1}],
                "rawPointers": [ptr],
                "zeroPiiVerified": False,
            },
            "userIntent": "Verify contract compliance",
            "toolEvents": [{"sequence": 0, "toolName": "read", "status": "ok"}],
            "skillVersions": [{"skillSlug": "skill-contract", "contentSha256": sha256}],
            "artifacts": {
                "diff": "--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n-old\n+new\n",
                "verifyOutput": "OK (3 tests)",
                "rawPointers": [ptr],
            },
            "zeroPiiVerified": False,
            "scorable": False,
            "assembledAtUtcMs": 1_760_000_000_000,
        }
        bundle = PrivacyGuard().promote_draft(
            draft,
            bundle_id="bundle-1",
            evidence_resolver=InMemoryEvidenceResolver(
                {"ptr-1": raw_bytes},
                device_id="primary-dev",
                privacy_tier="public",
                scope_id="global_public",
            ),
        )
        bundle_res = self.validator.validate_document(bundle.to_wire_dict(), "rsi-evidence-bundle.schema.json")
        self.assertTrue(bundle_res.ok, bundle_res.messages)

        report = ScorerReport(
            evidence_bundle_id=bundle.bundle_id,
            scorer_results=(
                ScorerResult(
                    scorer_slug="skill-edit-quality",
                    verdict="scored",
                    score=0.92,
                    passing_score=0.80,
                    passed=True,
                    label="pass",
                    evaluated_at_utc_ms=1_760_000_001_000,
                ),
            ),
            aggregate_status="pass",
            evaluated_at_utc_ms=1_760_000_001_000,
        )
        report_res = self.validator.validate_document(
            report.to_wire_dict(),
            "rsi-candidate.schema.json",
            sub_ref="#/$defs/scorerReport",
        )
        self.assertTrue(report_res.ok, report_res.messages)


if __name__ == "__main__":
    unittest.main()
