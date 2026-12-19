import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from rsi_control.host_manifest import SOURCE_KINDS, bootstrap_host_manifest
from rsi_evolution import runner as rsi_runner
from rsi_evolution.g1_live_adapter import build_g1_cli_hooks
from rsi_evolution.g1_cycle_slice import (
    BranchRecoveryLedger,
    adjudicate_with_jev,
    build_verified_outcome_ledger,
    execute_formal_g1_hooks,
    evaluate_frozen_ab_experiment,
    validate_tool_investigation,
)
from rsi_warehouse import RSIWarehouse
from rsi_warehouse.collectors.copilot_cli import CopilotCLICollectorAdapter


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

    def test_rubric_requires_dimensions_and_complete_veto_rules(self):
        missing_dimensions = json.dumps({"version": 1})
        with self.assertRaises(ValueError):
            evaluate_frozen_ab_experiment(
                frozen_rubric=missing_dimensions,
                frozen_rubric_sha256=hashlib.sha256(missing_dimensions.encode()).hexdigest(),
                dev_task_families=[], holdout_task_families=[], baseline={}, candidate={},
                regression_ok=True, counterexamples_ok=True, side_effects_ok=True,
            )
        rubric = json.dumps({"version": 1, "scored_dimensions": [{"id": "quality", "weight": 1.0, "passing_floor": 0.5}], "veto_rules": [{"id": "V1", "required": True}]})
        result = evaluate_frozen_ab_experiment(
            frozen_rubric=rubric, frozen_rubric_sha256=hashlib.sha256(rubric.encode()).hexdigest(),
            dev_task_families=[], holdout_task_families=[], baseline={},
            candidate={"dimension_scores": {"quality": 1.0}, "veto_checks": {}},
            regression_ok=True, counterexamples_ok=True, side_effects_ok=True,
        )
        self.assertFalse(result["vetoes_complete"])
        self.assertFalse(result["hard_gate_passed"])
        self.assertFalse(result["passed"])

    def test_outcome_ledger_defaults_delivered_false_and_stage_transitions(self):
        transitions = [{"stageRef": "custom", "fromEvaluationState": "observed", "toEvaluationState": "confirmed", "evidenceSha256": "a" * 64, "occurredAtUtcMs": 1}]
        ledger = build_verified_outcome_ledger(candidate_id="c", fixed_commit_sha=None, evidence_bundle_id="bundle", observed_live_exposures=0, offline_effective=False, stage_transitions=transitions, bundle_lineage={"source": "test"})
        self.assertFalse(ledger["x-g1Chain"]["statusColumns"]["delivered"])
        self.assertEqual(ledger["events"][0]["x-stageRef"], "custom")
        self.assertEqual(ledger["x-g1Chain"]["bundleLineage"], {"source": "test"})

    def test_fix_correctness_failure_persists_and_resumes_without_resampling_jev1_or_jev2(self):
        investigation = {"tool_name": "probe", "selection_rationale": "r", "tool_version": "1", "input_basis": "i", "output_summary": "o", "contribution": "c", "cost": {"monetary_cost_usd": 0.0}, "execution_kind": "deterministic_execution"}
        jev_calls = []
        def jev(state, questions):
            stage = questions[0]; jev_calls.append(stage)
            if stage in {"problem_authenticity", "solution_feasibility"}:
                return {"confidence": 0.55 if state.get("proposal", {}).get("branch_id") == "B_grey" else 0.85, "answer": True}
            return {"confidence": 0.95, "answer": True}
        def run(root, fp, passed):
            hooks = {"investigate": lambda _: investigation, "jev_decide": jev, "propose": lambda *_: [{"branch_id": "B_grey"}, {"branch_id": "B_main"}], "evaluate_and_deliver": lambda *_: {"passed": passed, "status": "passed" if passed else "failed", "evidence_fingerprint": fp}}
            return execute_formal_g1_hooks([{"candidate_id": "candidate", "attributionStatus": "confirmed"}], state_root=root, hooks=hooks, recoveries=[] if fp == "fp-v1" else [{"candidate_id": "candidate", "branch_id": "B_main", "stage": "fix_correctness", "evidence_fingerprint": fp}])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run(root, "fp-v1", False)
            rows = {r["branch_id"]: r for r in BranchRecoveryLedger(root / "g1-branch-recovery.json").all()}
            self.assertEqual(rows["B_grey"]["status"], "pending_human_review")
            self.assertEqual(rows["B_main"]["status"], "failed")
            jev_calls.clear(); run(root, "fp-v2", False)
            self.assertEqual(jev_calls, [])
            rows = {r["branch_id"]: r for r in BranchRecoveryLedger(root / "g1-branch-recovery.json").all()}
            self.assertTrue(rows["B_main"]["re_executed"]); self.assertEqual(rows["B_grey"]["status"], "pending_human_review")
            jev_calls.clear(); run(root, "fp-v3", True)
            self.assertEqual(jev_calls, [])
            rows = {r["branch_id"]: r for r in BranchRecoveryLedger(root / "g1-branch-recovery.json").all()}
            self.assertEqual(rows["B_main"]["status"], "completed"); self.assertTrue(rows["B_main"]["re_executed"]); self.assertEqual(rows["B_grey"]["status"], "pending_human_review")

    def test_human_approved_solution_feasibility_resumes_directly_to_eval_then_fix_correctness_recovery(self):
        investigation = {"tool_name": "probe", "selection_rationale": "r", "tool_version": "1", "input_basis": "i", "output_summary": "o", "contribution": "c", "cost": {"monetary_cost_usd": 0.0}, "execution_kind": "deterministic_execution"}
        jev_calls = []
        hooks = {"investigate": lambda _: investigation, "jev_decide": lambda state, questions: (jev_calls.append(questions[0]) or {"confidence": 0.95, "answer": True}), "propose": lambda *_: [{"branch_id": "approved"}, {"branch_id": "unapproved"}], "evaluate_and_deliver": lambda *_: {"passed": False, "status": "failed", "evidence_fingerprint": "fp-old"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); ledger = BranchRecoveryLedger(root / "g1-branch-recovery.json")
            ledger.persist({"candidate_id": "candidate", "branch_id": "approved", "stage": "solution_feasibility", "evidence_fingerprint": "fp-old", "status": "pending_human_review"})
            ledger.persist({"candidate_id": "candidate", "branch_id": "unapproved", "stage": "solution_feasibility", "evidence_fingerprint": "fp-old", "status": "pending_human_review"})
            report = execute_formal_g1_hooks([{"candidate_id": "candidate", "attributionStatus": "confirmed"}], state_root=root, hooks=hooks, recoveries=[{"candidate_id": "candidate", "branch_id": "approved", "stage": "solution_feasibility", "human_decision": "approved_to_resume", "human_decision_ref": "m2-owned-paths-contract.md#G1-KEY", "human_decision_sha256": "a" * 64}])
            self.assertEqual(jev_calls, [])
            self.assertEqual(report["candidates"][0]["resumed_from_stage"], "solution_feasibility")
            row = {r["branch_id"]: r for r in ledger.all()}["approved"]
            self.assertEqual(row["stage"], "fix_correctness"); self.assertEqual(row["status"], "failed"); self.assertEqual(row["human_decision_ref"], "m2-owned-paths-contract.md#G1-KEY"); self.assertTrue(row["recovered"])
            jev_calls.clear()
            report = execute_formal_g1_hooks([{"candidate_id": "candidate", "attributionStatus": "confirmed"}], state_root=root, hooks={**hooks, "evaluate_and_deliver": lambda *_: {"passed": True, "status": "passed", "evidence_fingerprint": "fp-new"}}, recoveries=[{"candidate_id": "candidate", "branch_id": "approved", "stage": "fix_correctness", "evidence_fingerprint": "fp-new"}])
            self.assertEqual(jev_calls, []); self.assertEqual({r["branch_id"]: r for r in ledger.all()}["approved"]["status"], "completed")
            self.assertEqual({r["branch_id"]: r for r in ledger.all()}["unapproved"]["status"], "pending_human_review")

    def test_live_adapter_rejects_unbacked_human_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); config = root / "config.json"
            config.write_text(json.dumps({"execution_mode": "live", "recoveries": [{"human_decision": "approved_to_resume"}]}), encoding="utf-8")
            manifest = bootstrap_host_manifest("primary", device_id="test-host", runtime_root=root, state_root=root / "state", sources={k: {"enabled": False, "paths": [], "max_files_per_run": 0} for k in SOURCE_KINDS})
            with self.assertRaisesRegex(ValueError, "human_decision in live mode"):
                build_g1_cli_hooks(config, manifest)
            config.write_text(json.dumps({"execution_mode": "live", "recoveries": [{"humanDecision": "approved_to_resume"}]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "human_decision in live mode"):
                build_g1_cli_hooks(config, manifest)
            artifact = root / "decision.md"; artifact.write_text("decision G1-KEY approved", encoding="utf-8")
            config.write_text(json.dumps({"execution_mode": "live", "recoveries": [{"human_decision": "approved_to_resume", "human_decision_artifact_path": str(artifact), "human_decision_artifact_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(), "human_decision_key": "G1-KEY"}]}), encoding="utf-8")
            _, recoveries = build_g1_cli_hooks(config, manifest)
            self.assertEqual(recoveries[0]["human_decision_ref"], "decision.md#G1-KEY")
            self.assertNotIn("human_decision_artifact_path", recoveries[0])

    def test_live_adapter_resume_without_raw_jev_calls_file_hard_vetoes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); state = root / "state"; state.mkdir()
            rubric = {"version": 1, "scored_dimensions": [{"id": "quality", "weight": 1.0, "passing_floor": 0.5}], "veto_rules": []}
            rubric_path = root / "rubric.json"; rubric_path.write_text(json.dumps(rubric), encoding="utf-8")
            payload_path = root / "payload.json"
            payload_path.write_text(json.dumps({
                "frozen_rubric_path": str(rubric_path),
                "frozen_rubric_sha256": hashlib.sha256(rubric_path.read_bytes()).hexdigest(),
                "candidate": {"candidate_id": "c", "dimension_scores": {"quality": 1.0}},
                "regression_ok": False, "counterexamples_ok": True, "side_effects_ok": True,
            }), encoding="utf-8")
            config = root / "config.json"
            config.write_text(json.dumps({"execution_mode": "unit_test_double", "evaluation_payload_path": str(payload_path), "outcome_config": {"candidate_id": "c", "fixed_commit_sha": None, "evidence_bundle_id": "bundle", "observed_live_exposures": 0}}), encoding="utf-8")
            recovery_path = state / "g1-branch-recovery.json"
            recovery_path.write_text("[]\n", encoding="utf-8")
            manifest = bootstrap_host_manifest("primary", device_id="test-host", runtime_root=root, state_root=state, sources={k: {"enabled": False, "paths": [], "max_files_per_run": 0} for k in SOURCE_KINDS})
            hooks, _ = build_g1_cli_hooks(config, manifest)
            result = hooks["evaluate_and_deliver"]({}, {})
            self.assertFalse(result["passed"])
            self.assertFalse((state / "g1-raw-jev-calls.json").exists())

    def test_branch_recovery_failed_writeback_not_stuck_at_recovered_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BranchRecoveryLedger(Path(tmp) / "g1-branch-recovery.json")
            ledger.persist({"candidate_id": "c", "branch_id": "B1", "stage": "fix_correctness", "evidence_fingerprint": "a", "status": "failed"})
            ledger.recover("c", "B1", "fix_correctness", evidence_fingerprint="b")
            ledger.execute_runnable_branches([{"candidate_id": "c", "branch_id": "B1"}], lambda _: {"passed": False, "status": "failed"})
            self.assertEqual(ledger.all()[0]["status"], "failed")

    def test_copilot_receipt_collector_filters_retrospective_and_table_narration(self):
        content = "\n".join([
            "Before the fix, `feedback_guard.py pre-review-check` exit=1",
            "| `feedback_guard.py pre-review-check` | 1 |",
            "| Checklist | Result |",
            "|---|---|",
            "| `feedback_guard.py pre-review-check` | 1 |",
            "| 检查项 | 结果 |",
            "|---|---|",
            "| `feedback_guard.py pre-review-check` | 1 |",
            "| Command | Exit |",
            "|---|---|",
            "| `python3 skills/skill-contract/scripts/skill_contract.py audit --strict` | 0 |",
            "- `python3 skills/team-lead/scripts/feedback_guard.py pre-review-check` — exit=1",
        ])
        second_content = "| `feedback_guard.py pre-review-check` | 1 |"
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "receipt.jsonl"
            receipts = [
                {"schema_version": 1, "collector": "gtt", "record_type": "receipt", "privacy_tier": "public", "scope_id": "global_public", "repo": "user-skills", "goal_id": "test", "content_sha256": hashlib.sha256(content.encode()).hexdigest(), "mtime_iso": "2026-12-18T02:00:00+00:00", "content": content},
                {"schema_version": 1, "collector": "gtt", "record_type": "receipt", "privacy_tier": "public", "scope_id": "global_public", "repo": "user-skills", "goal_id": "test-2", "content_sha256": hashlib.sha256(second_content.encode()).hexdigest(), "mtime_iso": "2026-12-18T02:01:00+00:00", "content": second_content},
            ]
            source.write_text("\n".join(json.dumps(receipt) for receipt in receipts) + "\n", encoding="utf-8")
            output = CopilotCLICollectorAdapter(trusted_public_scopes=frozenset({"global_public"})).collect(source, device_id="test", now_utc_ms=1797560000000)
        self.assertEqual(len(output.tool_events), 2)
        self.assertEqual([event.exit_code for event in output.tool_events], [0, 1])
        self.assertEqual(output.tool_events[0].command_category, "shell")

    def test_formal_hooks_recovery_never_leaves_recovered_ready(self):
        investigation = {
            "tool_name": "probe", "selection_rationale": "r", "tool_version": "1",
            "input_basis": "i", "output_summary": "o", "contribution": "c",
            "cost": {"monetary_cost_usd": 0.0}, "execution_kind": "deterministic_execution",
        }
        hooks = {
            "investigate": lambda _: investigation,
            "jev_decide": lambda *_: {"confidence": 0.95, "answer": False},
            "propose": lambda *_: {"branch_id": "main"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = BranchRecoveryLedger(root / "g1-branch-recovery.json")
            ledger.persist({"candidate_id": "Jev-1", "branch_id": "main", "stage": "problem_authenticity", "evidence_fingerprint": "old", "status": "failed"})
            report = execute_formal_g1_hooks(
                [{"candidate_id": "Jev-1", "attributionStatus": "confirmed"}],
                state_root=root, hooks=hooks,
                recoveries=[{"candidate_id": "Jev-1", "branch_id": "main", "stage": "problem_authenticity", "evidence_fingerprint": "new"}],
            )
            self.assertEqual(report["recovery_ledger"][0]["status"], "failed")
            self.assertNotIn("recovered_ready", {row.get("status") for row in report["recovery_ledger"]})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = BranchRecoveryLedger(root / "g1-branch-recovery.json")
            ledger.persist({"candidate_id": "absent", "branch_id": "main", "stage": "problem_authenticity", "evidence_fingerprint": "old", "status": "failed"})
            ledger.recover("absent", "main", "problem_authenticity", evidence_fingerprint="new")
            report = execute_formal_g1_hooks([], state_root=root, hooks=hooks)
            self.assertEqual(report["recovery_ledger"][0]["status"], "evidence_supplement")
            self.assertNotIn("recovered_ready", {row.get("status") for row in report["recovery_ledger"]})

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
