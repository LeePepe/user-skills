import hashlib
import tempfile
import unittest
from pathlib import Path

from rsi_evolution.g1_cycle_slice import (
    BranchRecoveryLedger,
    adjudicate_with_jev,
    build_verified_outcome_ledger,
    evaluate_frozen_ab_experiment,
    validate_tool_investigation,
)


class G1VerticalSliceTests(unittest.TestCase):
    def test_tool_investigation_cost_contract(self):
        base = {"tool_name": "x", "selection_rationale": "r", "tool_version": "1", "input_basis": "i", "output_summary": "o", "contribution": "c", "cost": {"monetary_cost_usd": 0.0}, "execution_kind": "deterministic_execution"}
        validate_tool_investigation(base)
        real = {**base, "execution_kind": "real_inference", "cost": {"monetary_cost_usd": None, "cost_status": "unknown_unit_price_not_zero"}}
        validate_tool_investigation(real)
        with self.assertRaises(ValueError):
            validate_tool_investigation({**base, "execution_kind": "real_inference"})

    def test_jev_fail_closed_and_hard_veto(self):
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=None)["status"], "failed_unavailable")
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=lambda *_: {"confidence": .99}, hard_gate_passed=False)["status"], "failed")
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=lambda *_: {"confidence": .5})["status"], "pending_human_review")

    def test_branch_recovery_deduplicates_and_requires_new_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BranchRecoveryLedger(Path(tmp) / "branches.json")
            row = {"candidate_id": "c", "branch_id": "B1", "stage": "fix_correctness", "evidence_fingerprint": "a", "status": "pending_human_review"}
            ledger.persist(row); ledger.persist(row)
            self.assertEqual(len(ledger.all()), 1)
            self.assertEqual(ledger.recover("c", "B1", "fix_correctness")["status"], "pending_human_review")
            self.assertTrue(ledger.recover("c", "B1", "fix_correctness", evidence_fingerprint="b")["recovered"])

    def test_frozen_experiment_and_pending_ledger(self):
        rubric = "frozen rubric v1"
        result = evaluate_frozen_ab_experiment(frozen_rubric=rubric, frozen_rubric_sha256=hashlib.sha256(rubric.encode()).hexdigest(), dev_task_families=["a"], holdout_task_families=["b"], baseline={"score": 1}, candidate={"score": 2}, jev_decide_fn=lambda *_: {"confidence": .9, "answer": True})
        self.assertTrue(result["passed"])
        ledger = build_verified_outcome_ledger(candidate_id="c", fixed_commit_sha=None, evidence_bundle_id="bundle", observed_live_exposures=0)
        self.assertEqual(ledger["evaluationState"], "awaiting_exposure")
        self.assertEqual(ledger["x-g1Chain"]["statusColumns"]["live_exposure"], "pending_verification")
        with self.assertRaises(ValueError):
            evaluate_frozen_ab_experiment(frozen_rubric=rubric, frozen_rubric_sha256="0" * 64, dev_task_families=["a"], holdout_task_families=["a"], baseline={}, candidate={})


if __name__ == "__main__":
    unittest.main()
