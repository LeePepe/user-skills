"""CI Gate G-06 (W3): canonical dual-host schedules and non-overridable privacy gates."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from rsi_control.gate_evaluator import GateEvaluator, GateManifestError
from rsi_control.privacy_guard import PrivacyGuard
from rsi_control.scheduler_compiler import SchedulerCompiler
from rsi_control.spec_validator import SpecValidator
from rsi_evolution.cross_host_reader import AuxiliarySourcePrivacyGate, CrossHostPrivacyDeniedError
from rsi_evolution.delivery import DeliveryPolicy, DeliveryPrivacyError, PrivateWorkSkillsRepoPRAdapter


REPO_ROOT = Path(__file__).resolve().parents[3]
GATES = json.loads((REPO_ROOT / "rsi/config/gates.json").read_text(encoding="utf-8"))
AUTOMATIONS = json.loads((REPO_ROOT / "rsi/config/automations.json").read_text(encoding="utf-8"))


class TestG06W3DualHostAndPrivacy(unittest.TestCase):
    def test_canonical_4_to_7_buddy_isolation_and_zero_collisions(self):
        validator = SpecValidator()
        validation = validator.validate_automation_set(AUTOMATIONS)
        self.assertTrue(validation.ok, validation.messages)
        self.assertEqual(len(validation.compiled_instances), 7)
        plan = SchedulerCompiler(validator=validator).compile(AUTOMATIONS)
        expected_ids = (
            "fast-heal-2h::primary",
            "fast-heal-2h::auxiliary",
            "daily-dw-and-slow-track::primary",
            "daily-dw-and-slow-track::auxiliary",
            "weekly-mine-prune-bench::primary",
            "weekly-mine-prune-bench::auxiliary",
            "monthly-whole-skill-gate::primary",
        )
        self.assertEqual(tuple(instance.instance_id for instance in plan.instances), expected_ids)
        for instance in plan.instances:
            expected_buddy = f"{instance.host_role}_rsi_buddy"
            self.assertEqual(instance.buddy_role, expected_buddy)
        self.assertEqual(
            len({(instance.buddy_role, instance.cron) for instance in plan.instances}),
            len(plan.instances),
        )
        self.assertEqual(plan, SchedulerCompiler(validator=validator).compile(AUTOMATIONS))

    def test_auxiliary_source_and_private_delivery_gates_deny_at_source(self):
        class StubWarehouse:
            def __init__(self):
                self.calls = []

            def run_query(self, view_or_slice, *, level, filters, limit):
                self.calls.append((view_or_slice, level, filters, limit))
                return {"level": level, "rows": []}

        warehouse = StubWarehouse()
        gate = AuxiliarySourcePrivacyGate(warehouse)
        for level in ("L0", "L1"):
            response = gate.query("dws_collection_coverage_daily", level=level)
            self.assertEqual(response["level"], level)
        allowed_calls = len(warehouse.calls)
        for kwargs in (
            {"privacy_tier": "work"},
            {"privacy_tier": "single_repo", "scope_id": "repo-1"},
            {"level": "L2"},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(CrossHostPrivacyDeniedError):
                    gate.query("dws_collection_coverage_daily", **kwargs)
        for source_name in ("dwd_session", "fact_session", "SELECT * FROM fact_session"):
            with self.subTest(source_name=source_name):
                with self.assertRaises(CrossHostPrivacyDeniedError):
                    gate.query(source_name)
        self.assertEqual(len(warehouse.calls), allowed_calls)

        candidate = SimpleNamespace(privacy_tier="work", target_kind="private_work_skill")
        policy = DeliveryPolicy("auxiliary", "active", False)
        with self.assertRaises(DeliveryPrivacyError):
            PrivateWorkSkillsRepoPRAdapter().deliver(candidate, None, "safe patch", policy)
        public_candidate = SimpleNamespace(privacy_tier="public", target_kind="private_work_skill")
        with self.assertRaises(DeliveryPrivacyError):
            PrivateWorkSkillsRepoPRAdapter().deliver(public_candidate, None, "safe patch", policy)

    def test_manifest_set_is_zero_pii_and_trial_policy_cannot_be_overridden(self):
        guard = PrivacyGuard()
        self.assertTrue(guard.audit_payload(GATES).ok)
        self.assertTrue(guard.audit_payload(AUTOMATIONS).ok)
        validator = SpecValidator()
        self.assertTrue(validator.validate_document(GATES, "rsi-gate.schema.json").ok)
        self.assertTrue(validator.validate_automation_set(AUTOMATIONS).ok)
        policy = GATES["trialPolicy"]
        self.assertEqual(policy, {
            "trialPeriodDays": 14,
            "trialStatus": "active",
            "autoMergeEnabled": False,
            "enforcedAtStage": "pre_merge",
        })
        tampered = json.loads(json.dumps(GATES))
        tampered["trialPolicy"]["autoMergeEnabled"] = True
        with self.assertRaises(GateManifestError):
            GateEvaluator(tampered)


if __name__ == "__main__":
    unittest.main()
