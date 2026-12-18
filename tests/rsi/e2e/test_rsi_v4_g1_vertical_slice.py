import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_evolution import runner as rsi_runner
from rsi_evolution.g1_cycle_slice import (
    BranchRecoveryLedger,
    adjudicate_with_jev,
    build_verified_outcome_ledger,
    execute_formal_g1_hooks,
    evaluate_frozen_ab_experiment,
    validate_tool_investigation,
)
from rsi_warehouse import RSIWarehouse


class G1VerticalSliceTests(unittest.TestCase):
    def _run_receipt_discovery_batch(self, records: list[dict]) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = root / "runtime"
            for slug in ("team-lead", "code-review", "skill-contract", "m2-dispatcher"):
                sd = runtime / "skills" / slug
                sd.mkdir(parents=True)
                (sd / "SKILL.md").write_text(f"# {slug}\n", encoding="utf-8")
            src = root / "sources"
            src.mkdir()
            (src / "batch.jsonl").write_text(
                "\n".join(json.dumps(r, sort_keys=True) for r in records) + "\n",
                encoding="utf-8",
            )
            sources = {
                k: {
                    "enabled": k == "copilot_cli_session",
                    "paths": [str(src)] if k == "copilot_cli_session" else [],
                    "max_files_per_run": 10 if k == "copilot_cli_session" else 0,
                }
                for k in SOURCE_KINDS
            }

            def init_wh(db_path: Path) -> None:
                tuning = json.loads(
                    (Path(__file__).resolve().parents[3] / "rsi/config/tuning.json").read_text(encoding="utf-8")
                )
                with RSIWarehouse(db_path) as wh:
                    wh.store.upsert_device("test-host", "primary", now_utc_ms=1797560000000)
                    wh.store.set_warehouse_clock(1797560000000, "2026-12-18")
                    wh.store.sync_tuning_config(tuning, updated_at_utc_ms=1797560000000)

            manifest = bootstrap_host_manifest(
                "primary",
                device_id="test-host",
                runtime_root=runtime,
                state_root=root / "state",
                sources=sources,
                warehouse_initializer=init_wh,
            )
            return rsi_runner._run(manifest, "fast-heal", max_files=10)

    def test_collector_discovers_non_team_lead_skills_without_sample_phrases(self):
        # Counterexample 1: pure English receipts (zero Chinese tokens); team-lead is 5/5 exit=0,
        # while code-review fails 3/5 (60% >= 10%). Formal runner must discover ONLY code-review.
        batch_a = [
            {
                "schema_version": 1,
                "collector": "gtt",
                "record_type": "receipt",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "repo": "user-skills",
                "goal_id": f"eng-goal-{i}",
                "content_sha256": hashlib.sha256(f"a-{i}".encode()).hexdigest(),
                "mtime_iso": "2026-12-18T02:00:00+00:00",
                "content": (
                    "- `python3 skills/team-lead/scripts/feedback_guard.py pre-review-check` (exit=0)\n"
                    "Summary note: earlier run of feedback_guard.py pre-review-check had exit=1 before fix.\n"
                    f"- `python3 skills/code-review/scripts/discover_review_context.py --summary` (exit={1 if i < 3 else 0})\n"
                ),
            }
            for i in range(5)
        ] + [
            # Non-public receipt with failing team-lead must stay quarantined and never pollute public discovery.
            {
                "schema_version": 1,
                "collector": "gtt",
                "record_type": "receipt",
                "privacy_tier": "work",
                "scope_id": "private-goal",
                "goal_id": "private-goal",
                "content_sha256": hashlib.sha256(b"priv").hexdigest(),
                "mtime_iso": "2026-12-18T02:00:00+00:00",
                "content": "- `python3 skills/team-lead/scripts/feedback_guard.py pre-review-check` (exit=1)\n",
            }
        ]
        pkt_a = self._run_receipt_discovery_batch(batch_a)
        skill_targets_a = [
            c["targetRef"]
            for c in pkt_a["actionable_candidates"]
            if c["targetKind"] == "public_skill" and c["attributionStatus"] == "confirmed"
        ]
        self.assertEqual(skill_targets_a, ["skills/code-review/SKILL.md"])

        # Counterexample 2: team-lead absent; skill-contract fails 2/5 (40%) while m2-dispatcher passes 5/5.
        batch_b = [
            {
                "schema_version": 1,
                "collector": "gtt",
                "record_type": "receipt",
                "privacy_tier": "public",
                "scope_id": "global_public",
                "repo": "user-skills",
                "goal_id": f"sc-goal-{i}",
                "content_sha256": hashlib.sha256(f"b-{i}".encode()).hexdigest(),
                "mtime_iso": "2026-12-18T03:00:00+00:00",
                "content": (
                    f"- `python3 skills/skill-contract/scripts/skill_contract.py audit --strict` (exit={1 if i < 2 else 0})\n"
                    "- `python3 skills/m2-dispatcher/scripts/m2_preflight.py facts --json` (exit=0)\n"
                ),
            }
            for i in range(5)
        ]
        pkt_b = self._run_receipt_discovery_batch(batch_b)
        skill_targets_b = [
            c["targetRef"]
            for c in pkt_b["actionable_candidates"]
            if c["targetKind"] == "public_skill" and c["attributionStatus"] == "confirmed"
        ]
        self.assertEqual(skill_targets_b, ["skills/skill-contract/SKILL.md"])
    def test_execute_formal_g1_hooks_short_circuits_and_filters_branches(self):
        investigation = {
            "tool_name": "probe", "selection_rationale": "r", "tool_version": "1",
            "input_basis": "i", "output_summary": "o", "contribution": "c",
            "cost": {"monetary_cost_usd": 0.0}, "execution_kind": "deterministic_execution",
        }
        calls = []

        def investigate(candidate):
            calls.append(("investigate", candidate["candidate_id"]))
            return investigation

        def jev_decide(state, questions):
            candidate_id = state["candidate"]["candidate_id"]
            calls.append(("jev", candidate_id, questions[0]))
            if candidate_id == "negative":
                return {"confidence": 0.95, "answer": False}
            if state.get("proposal", {}).get("branch_id") == "grey_zone":
                return {"confidence": 0.5, "answer": True}
            return {"confidence": 0.95, "answer": True}

        delivered = []
        hooks = {
            "investigate": investigate,
            "jev_decide": jev_decide,
            "propose": lambda candidate, inv: calls.append(("propose", candidate["candidate_id"])) or [
                {"branch_id": "grey_zone", "change": "park"},
                {"branch_id": "high_confidence", "change": "ship"},
            ],
            "evaluate_and_deliver": lambda candidate, proposal: delivered.append(proposal["branch_id"]) or {"passed": True},
        }
        candidates = [
            {"candidate_id": "incomplete", "status": "incomplete_evidence", "handoffDedupKey": "dedup-1"},
            {"candidate_id": "negative", "attributionStatus": "confirmed"},
            {"candidate_id": "branches", "attributionStatus": "confirmed"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            report = execute_formal_g1_hooks(candidates, state_root=Path(tmp), hooks=hooks)
        self.assertEqual(report["candidates"][0], {"candidate_id": "incomplete", "status": "parked_evidence_supplement"})
        self.assertEqual(delivered, ["high_confidence"])
        self.assertEqual([call for call in calls if call[0] == "jev" and call[1] == "negative"], [("jev", "negative", "problem_authenticity")])
        self.assertNotIn(("propose", "negative"), calls)
        self.assertIn(("propose", "branches"), calls)
        branches = {row["branch_id"]: row for row in report["candidates"] if row["candidate_id"] == "branches"}
        self.assertEqual(branches["grey_zone"]["solution_feasibility"]["status"], "pending_human_review")
        self.assertIsNone(branches["grey_zone"]["evaluate_and_deliver"])
        self.assertEqual(branches["high_confidence"]["solution_feasibility"]["status"], "passed")
        self.assertEqual(branches["high_confidence"]["evaluate_and_deliver"], {"passed": True})

    def test_tool_investigation_cost_contract(self):
        base = {"tool_name": "x", "selection_rationale": "r", "tool_version": "1", "input_basis": "i", "output_summary": "o", "contribution": "c", "cost": {"monetary_cost_usd": 0.0}, "execution_kind": "deterministic_execution"}
        validate_tool_investigation(base)
        real = {**base, "execution_kind": "real_inference", "cost": {"monetary_cost_usd": None, "cost_status": "unknown_unit_price_not_zero"}}
        validate_tool_investigation(real)
        with self.assertRaises(ValueError):
            validate_tool_investigation({**base, "execution_kind": "real_inference"})

    def test_jev_fail_closed_and_hard_veto(self):
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=None)["status"], "failed_unavailable")
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=lambda *_: {"confidence": .95})["status"], "failed_unavailable")
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=lambda *_: {"confidence": .95, "answer": "no"})["status"], "failed")
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=lambda *_: {"confidence": .99, "answer": True}, hard_gate_passed=False)["status"], "failed")
        self.assertEqual(adjudicate_with_jev("fix_correctness", {}, [], jev_decide_fn=lambda *_: {"confidence": .5, "answer": True})["status"], "pending_human_review")

    def test_branch_recovery_deduplicates_and_requires_new_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BranchRecoveryLedger(Path(tmp) / "branches.json")
            row = {"candidate_id": "c", "branch_id": "B1", "stage": "fix_correctness", "evidence_fingerprint": "a", "status": "pending_human_review"}
            ledger.persist(row); ledger.persist(row)
            self.assertEqual(len(ledger.all()), 1)
            self.assertEqual(ledger.recover("c", "B1", "fix_correctness")["status"], "pending_human_review")
            self.assertEqual(ledger.recover("c", "B1", "fix_correctness", evidence_fingerprint="b")["status"], "pending_human_review")

    def test_frozen_experiment_and_pending_ledger(self):
        rubric = json.dumps({"version": 1, "scored_dimensions": [{"id": "quality", "weight": 1.0, "passing_floor": 0.5}], "veto_rules": []})
        valid_sha = hashlib.sha256(rubric.encode()).hexdigest()
        result = evaluate_frozen_ab_experiment(frozen_rubric=rubric, frozen_rubric_sha256=valid_sha, dev_task_families=["a"], holdout_task_families=["b"], baseline={"score": 1}, candidate={"score": 2, "dimension_scores": {"quality": 1.0}}, regression_ok=True, counterexamples_ok=True, side_effects_ok=True, jev_decide_fn=lambda *_: {"confidence": .9, "answer": True})
        self.assertTrue(result["passed"])
        ledger = build_verified_outcome_ledger(candidate_id="c", fixed_commit_sha=None, evidence_bundle_id="bundle", observed_live_exposures=0, offline_effective=False)
        self.assertEqual(ledger["evaluationState"], "awaiting_exposure")
        self.assertEqual(ledger["x-g1Chain"]["statusColumns"]["live_exposure"], "pending_verification")
        with self.assertRaisesRegex(ValueError, "overlap"):
            evaluate_frozen_ab_experiment(frozen_rubric=rubric, frozen_rubric_sha256=valid_sha, dev_task_families=["a"], holdout_task_families=["a"], baseline={}, candidate={}, regression_ok=True, counterexamples_ok=True, side_effects_ok=True)
        with self.assertRaisesRegex(ValueError, "SHA mismatch"):
            evaluate_frozen_ab_experiment(frozen_rubric=rubric, frozen_rubric_sha256="0" * 64, dev_task_families=["a"], holdout_task_families=["b"], baseline={}, candidate={}, regression_ok=True, counterexamples_ok=True, side_effects_ok=True)


if __name__ == "__main__":
    unittest.main()
