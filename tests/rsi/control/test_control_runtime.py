"""W3-C runtime tests for hard/soft gates, 4-to-7 schedules, and the facade."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import tempfile
import unittest

from rsi_control.control import RSIControl
from rsi_control.evidence_models import EvidenceBundle, ScorerReport, ScorerResult
from rsi_control.gate_evaluator import GateEvaluator, GateManifestError
from rsi_control.privacy_guard import InMemoryEvidenceResolver, PrivacyGuard
from rsi_control.scheduler_compiler import SchedulerCompiler, _shift_cron
from rsi_control.spec_validator import SpecValidator
from rsi_control.worktree_manager import CleanWorktreeManager


REPO_ROOT = Path(__file__).resolve().parents[3]
GATES_PATH = REPO_ROOT / "rsi" / "config" / "gates.json"
AUTOMATIONS_PATH = REPO_ROOT / "rsi" / "config" / "automations.json"


def _promoted_bundle():
    raw = b'{"event":"read","status":"ok"}\n'
    digest = hashlib.sha256(raw).hexdigest()
    pointer = {
        "kind": "raw_pointer",
        "refId": "pointer-1",
        "sourceGenerationId": "generation-1",
        "contentSha256": digest,
        "pointerUri": "rsi-source://primary-device/generation-1/session-1.jsonl",
        "byteStart": 0,
        "byteEnd": len(raw),
    }
    draft = {
        "schemaVersion": "rsi-spec/v1",
        "draftId": "draft-1",
        "evalKind": "skill_edit_review",
        "deviceId": "primary-device",
        "privacyTier": "public",
        "scopeId": "global_public",
        "sourceObservationIds": ["observation-1"],
        "dossier": {
            "schemaVersion": "rsi-spec/v1",
            "dossierId": "dossier-1",
            "sessionKey": {"deviceId": "primary-device", "agentHost": "pi", "externalSessionId": "session-1"},
            "privacyTier": "public",
            "scopeId": "global_public",
            "userIntent": "Verify runtime gates",
            "toolSummary": {"totalCalls": 1, "errorCalls": 0},
            "skillExposures": [{"skillSlug": "skill-contract", "exposureCount": 1}],
            "rawPointers": [pointer],
            "zeroPiiVerified": False,
        },
        "userIntent": "Verify runtime gates",
        "toolEvents": [{"sequence": 0, "toolName": "read", "status": "ok"}],
        "skillVersions": [{"skillSlug": "skill-contract", "contentSha256": digest}],
        "artifacts": {"diff": "+sanitized", "verifyOutput": "OK", "rawPointers": [pointer]},
        "zeroPiiVerified": False,
        "scorable": False,
        "assembledAtUtcMs": 1,
    }
    return PrivacyGuard().promote_draft(
        draft,
        bundle_id="bundle-1",
        evidence_resolver=InMemoryEvidenceResolver(
            {"pointer-1": raw},
            device_id="primary-device",
            privacy_tier="public",
            scope_id="global_public",
        ),
    )


def _candidate(
    action="in_skill_autonomous",
    target="public_skill",
    tier="public",
    owner=False,
    *,
    scope_id=None,
    evidence_bundle_id=None,
    target_ref="skills/sample/SKILL.md",
    imperative_rule="Keep the rule deterministic.",
):
    candidate = {
        "targetKind": target,
        "targetRef": target_ref,
        "actionScope": action,
        "privacyTier": tier,
        "scopeId": scope_id or ("global_public" if tier == "public" else "work-scope"),
        "requiresOwner": owner,
        "imperativeRule": imperative_rule,
    }
    if evidence_bundle_id is not None:
        candidate["evidenceBundleId"] = evidence_bundle_id
    return candidate


def _git_repo(path: Path) -> str:
    path.mkdir()
    subprocess.run(["git", "init", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "RSI Test"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "test@example.com"], check=True)
    (path / "README.md").write_text("ok\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True)
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class TestControlRuntime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gates = json.loads(GATES_PATH.read_text(encoding="utf-8"))
        cls.automations = json.loads(AUTOMATIONS_PATH.read_text(encoding="utf-8"))
        cls.evaluator = GateEvaluator()
        cls.bundle = _promoted_bundle()

    def test_canonical_manifests_validate_and_gate_manifest_is_fail_closed(self):
        validator = SpecValidator()
        self.assertTrue(validator.validate_document(self.gates, "rsi-gate.schema.json").ok)
        self.assertTrue(validator.validate_automation_set(self.automations).ok)
        bad = copy.deepcopy(self.gates)
        bad["deterministicHardGates"][0]["enabled"] = False
        with self.assertRaises(GateManifestError):
            GateEvaluator(bad)

    def test_track_a_short_circuits_rg01_through_rg05(self):
        incomplete = copy.copy(self.bundle)
        object.__setattr__(incomplete, "evidence_complete", False)
        object.__setattr__(incomplete, "scorable", False)
        object.__setattr__(incomplete, "missing_artifacts", ("missing",))
        cases = (
            ({"zeroPiiVerified": False, "evidenceComplete": True, "scorable": True}, _candidate(), True, "RG-01", "blocked"),
            (incomplete, _candidate(), True, "RG-02", "incomplete_evidence"),
            (self.bundle, _candidate(action="create_new_skill", target="public_skill", tier="public"), True, "RG-03", "blocked"),
            (self.bundle, _candidate(), False, "RG-04", "blocked"),
        )
        for bundle, candidate, clean, gate_id, status in cases:
            with self.subTest(gate_id=gate_id):
                decision = self.evaluator.evaluate(candidate, bundle, worktree_clean=clean)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.blocking_gate_ids, (gate_id,))
                self.assertEqual(decision.status, status)
                self.assertFalse(decision.requires_human_approval)
        policy_bad = copy.deepcopy(self.gates)
        policy_bad["trialPolicy"]["autoMergeEnabled"] = True
        with self.assertRaises(GateManifestError):
            GateEvaluator(policy_bad)

        # A validated evaluator also fails closed if its in-memory top-level
        # policy is tampered after construction: RG-05 is the final Track A gate.
        evaluator = GateEvaluator()
        assert isinstance(evaluator.manifest, dict)
        evaluator.manifest["trialPolicy"]["autoMergeEnabled"] = True
        decision = evaluator.evaluate(_candidate(), self.bundle, worktree_clean=True)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.blocking_gate_ids, ("RG-05",))

    def test_rg01_requires_exact_promoted_bundle_and_audits_candidate(self):
        wire_bundle = self.bundle.to_wire_dict()
        rejected_mapping = self.evaluator.evaluate(_candidate(), wire_bundle, worktree_clean=True)
        self.assertFalse(rejected_mapping.allowed)
        self.assertEqual(rejected_mapping.blocking_gate_ids, ("RG-01",))

        class SpoofedEvidenceBundle(EvidenceBundle):
            pass

        spoofed = object.__new__(SpoofedEvidenceBundle)
        for field_name in self.bundle.__dataclass_fields__:
            object.__setattr__(spoofed, field_name, getattr(self.bundle, field_name))
        rejected_subclass = self.evaluator.evaluate(_candidate(), spoofed, worktree_clean=True)
        self.assertFalse(rejected_subclass.allowed)
        self.assertEqual(rejected_subclass.blocking_gate_ids, ("RG-01",))

        pii_candidate = _candidate(
            target_ref="/".join(("", "Users", "private", "SKILL.md")),
            imperative_rule="Apply " + "/".join(("", "Users", "private", "rule.md")),
        )
        rejected_pii = self.evaluator.evaluate(pii_candidate, self.bundle, worktree_clean=True)
        self.assertFalse(rejected_pii.allowed)
        self.assertEqual(rejected_pii.blocking_gate_ids, ("RG-01",))

    def test_rg03_enforces_scope_and_bundle_candidate_match(self):
        work_bundle = copy.copy(self.bundle)
        object.__setattr__(work_bundle, "privacy_tier", "work")
        object.__setattr__(work_bundle, "scope_id", "work-scope")

        mismatched_scope = self.evaluator.evaluate(_candidate(), work_bundle, worktree_clean=True)
        self.assertEqual(mismatched_scope.blocking_gate_ids, ("RG-03",))
        invalid_scope = self.evaluator.evaluate(
            _candidate(tier="work", scope_id="global_public"), self.bundle, worktree_clean=True
        )
        self.assertEqual(invalid_scope.blocking_gate_ids, ("RG-03",))
        invalid_quarantine = self.evaluator.evaluate(
            _candidate(scope_id="work_quarantine"), self.bundle, worktree_clean=True
        )
        self.assertEqual(invalid_quarantine.blocking_gate_ids, ("RG-03",))
        mismatched_bundle_id = self.evaluator.evaluate(
            _candidate(evidence_bundle_id="other-bundle"), self.bundle, worktree_clean=True
        )
        self.assertEqual(mismatched_bundle_id.blocking_gate_ids, ("RG-03",))
        matched_bundle_id = self.evaluator.evaluate(
            _candidate(evidence_bundle_id=self.bundle.bundle_id), self.bundle, worktree_clean=True
        )
        self.assertTrue(matched_bundle_id.allowed)

    def test_rg04_accepts_receipt_or_live_verification_without_boolean_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            target = Path(tmp) / "wt"
            sha = _git_repo(root)
            manager = CleanWorktreeManager()
            receipt = manager.provision(root, sha, target)
            try:
                by_receipt = self.evaluator.evaluate(
                    _candidate(), self.bundle, worktree_receipt=receipt
                )
                self.assertTrue(by_receipt.allowed)
                by_report = self.evaluator.evaluate(
                    _candidate(), self.bundle, worktree_receipt=receipt.cleanliness
                )
                self.assertTrue(by_report.allowed)
                by_live_check = self.evaluator.evaluate(
                    _candidate(), self.bundle, worktree_dir=target, worktree_manager=manager
                )
                self.assertTrue(by_live_check.allowed)

                contradictory = self.evaluator.evaluate(
                    _candidate(), self.bundle, worktree_clean=False, worktree_receipt=receipt
                )
                self.assertEqual(contradictory.blocking_gate_ids, ("RG-04",))
                dirty_report = copy.copy(receipt.cleanliness)
                assert dirty_report is not None
                object.__setattr__(dirty_report, "is_detached", False)
                rejected_report = self.evaluator.evaluate(
                    _candidate(), self.bundle, worktree_receipt=dirty_report
                )
                self.assertEqual(rejected_report.blocking_gate_ids, ("RG-04",))
            finally:
                manager.teardown(root, target, force=True)

            dry_receipt = manager.provision(root, sha, Path(tmp) / "dry-wt", dry_run=True)
            rejected_dry_run = self.evaluator.evaluate(
                _candidate(), self.bundle, worktree_receipt=dry_receipt
            )
            self.assertEqual(rejected_dry_run.blocking_gate_ids, ("RG-04",))

    def test_validate_automation_list_and_lossless_cron_stagger(self):
        control = RSIControl()
        self.assertTrue(control.validate_spec(AUTOMATIONS_PATH, "rsi-automation.schema.json").ok)
        self.assertTrue(control.validate_spec(self.automations, "rsi-automation.schema.json").ok)
        with self.assertRaisesRegex(ValueError, "cannot be represented losslessly"):
            _shift_cron("50 * * * 0", 20)
        self.assertEqual(_shift_cron("50 3 * * *", 20), "10 4 * * *")
        self.assertEqual(_shift_cron("50 23 * * 0", 20), "10 0 * * 1")

    def test_soft_advice_never_blocks_and_track_c_is_restricted(self):
        failing_report = ScorerReport(
            evidence_bundle_id="bundle-1",
            scorer_results=(
                ScorerResult(
                    scorer_slug="owner-taste",
                    verdict="scored",
                    score=0.10,
                    passing_score=0.90,
                    passed=False,
                    label="advisory-fail",
                ),
            ),
            aggregate_status="fail",
            evaluated_at_utc_ms=1,
        )
        autonomous = self.evaluator.evaluate(
            _candidate(), self.bundle, failing_report, worktree_clean=True
        )
        self.assertTrue(autonomous.allowed)
        self.assertFalse(autonomous.requires_human_approval)
        self.assertEqual(autonomous.soft_advisory_results[0].advisory_status, "below_threshold")
        for candidate in (
            _candidate("create_new_skill", "whole_skill_create", "public", True),
            _candidate("retire_whole_skill", "whole_skill_retire", "public", True),
        ):
            decision = self.evaluator.evaluate(candidate, self.bundle, worktree_clean=True)
            self.assertTrue(decision.allowed)
            self.assertTrue(decision.requires_human_approval)
        merge = self.evaluator.evaluate(
            _candidate(), self.bundle, worktree_clean=True, requested_action="trial_pr_merge"
        )
        self.assertTrue(merge.requires_human_approval)
        self.assertTrue(merge.auto_merge_blocked_by_trial)

    def test_scheduler_exact_4_to_7_filters_rollover_dry_run_and_snapshot(self):
        compiler = SchedulerCompiler()
        plan = compiler.compile(self.automations, dry_run=True)
        expected = (
            ("fast-heal-2h::primary", "20 */2 * * *", "primary", "primary_rsi_buddy"),
            ("fast-heal-2h::auxiliary", "40 */2 * * *", "auxiliary", "auxiliary_rsi_buddy"),
            ("daily-dw-and-slow-track::primary", "50 3 * * *", "primary", "primary_rsi_buddy"),
            ("daily-dw-and-slow-track::auxiliary", "10 4 * * *", "auxiliary", "auxiliary_rsi_buddy"),
            ("weekly-mine-prune-bench::primary", "30 4 * * 0", "primary", "primary_rsi_buddy"),
            ("weekly-mine-prune-bench::auxiliary", "50 4 * * 0", "auxiliary", "auxiliary_rsi_buddy"),
            ("monthly-whole-skill-gate::primary", "0 9 1 * *", "primary", "primary_rsi_buddy"),
        )
        self.assertEqual(
            tuple((x.instance_id, x.cron, x.host_role, x.buddy_role) for x in plan.instances),
            expected,
        )
        self.assertTrue(plan.dry_run)
        self.assertEqual(len(compiler.compile(self.automations, "primary").instances), 4)
        self.assertEqual(len(compiler.compile(self.automations, "auxiliary").instances), 3)
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = Path(tmp) / "nested" / "rollback.json"
            receipt = compiler.export_rollback_snapshot(snapshot, plan.instances)
            self.assertEqual(receipt.mode, 0o600)
            self.assertEqual(receipt.sha256, hashlib.sha256(snapshot.read_bytes()).hexdigest())
            self.assertEqual(json.loads(snapshot.read_text(encoding="utf-8"))["existingSchedules"], [x.to_wire_dict() for x in plan.instances])

    def test_facade_worktree_delegation_dry_run_and_real(self):
        control = RSIControl()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            target = Path(tmp) / "wt"
            sha = _git_repo(root)
            dry = control.provision_worktree(root, target, sha, dry_run=True)
            self.assertTrue(dry.dry_run)
            self.assertFalse(target.exists())
            live = control.provision_worktree(root, target, sha)
            self.assertTrue(target.is_dir())
            self.assertTrue(live.cleanliness.is_clean)
            subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", str(target)], check=True)


if __name__ == "__main__":
    unittest.main()
