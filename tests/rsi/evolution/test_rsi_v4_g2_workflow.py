from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

from rsi_control.scenario_config import ScenarioConfig, load_scenario_config
from rsi_evolution.g1_cycle_slice import BranchRecoveryLedger
from rsi_evolution.g2_workflow import G2WorkflowEngine

ROOT = Path(__file__).parents[3]
SCENARIOS = ROOT / "packages/rsi/scenarios"


def engine(name: str = "main_engineering") -> G2WorkflowEngine:
    return G2WorkflowEngine(load_scenario_config(SCENARIOS / f"{name}.json"))


class TestRsiV4G2Workflow(unittest.TestCase):
    def test_all_scenarios_load(self) -> None:
        loaded = {
            load_scenario_config(SCENARIOS / f).scenario_id
            for f in ("main_engineering.json", "pr_auto_review.json", "my_designer.json")
        }
        self.assertEqual(loaded, {"main_engineering", "pr_auto_review", "my_designer"})

    def test_main_engineering_runs_end_to_end(self) -> None:
        result = engine().run({
            "records": {
                "warehouse_sessions": [{"error": True, "family_id": "a"}, {"error": True, "family_id": "b"}],
                "handoff_units": [{"missing_structured_r10": True, "family_id": "a"}, {"missing_structured_r10": True, "family_id": "b"}],
            }
        })
        self.assertTrue(result["admitted"])
        self.assertEqual(result["ledger"]["replay_kind"], "discovery_only_no_ab")
        self.assertIs(result["ledger"]["offline_effective"], False)
        self.assertTrue(all(item["owned_paths"] for item in result["admitted"]))

    def test_real_scenario_inputs_run(self) -> None:
        par_payload = {
            "warehouse_sessions": [
                {"unit_id": "par-sess-001", "family_id": "par-fam-01", "unknown_tool_error_count": 2},
                {"unit_id": "par-sess-002", "family_id": "par-fam-02", "unknown_tool_error_count": 1},
            ],
            "state_records": [
                {"record_id": "par-state-001", "family_id": "par-fam-01", "quarantined": True, "verdict": "CONCERNS", "delivered": False},
                {"record_id": "par-state-002", "family_id": "par-fam-02", "quarantined": True, "verdict": "FAIL", "delivered": False},
            ],
            "handoff_units": [
                {"handoff_unit_id": "par-ho-01", "family_id": "par-fam-01", "missing_structured_r10": True},
                {"handoff_unit_id": "par-ho-02", "family_id": "par-fam-02", "missing_structured_r10": True},
            ],
        }
        md_payload = {
            "warehouse_sessions": [
                {"unit_id": "md-sess-001", "family_id": "md-fam-01", "view_or_edit_error_count": 2, "post_exposure_errors": 1},
                {"unit_id": "md-sess-002", "family_id": "md-fam-02", "view_or_edit_error_count": 1, "post_exposure_errors": 2},
            ],
            "ui_handoff_units": [
                {"handoff_unit_id": "md-ho-01", "family_id": "md-fam-01", "design_md_contains_prohibition_prose": True, "missing_visual_or_design_contract_receipt": True, "missing_any_r10_receipt": True},
                {"handoff_unit_id": "md-ho-02", "family_id": "md-fam-02", "design_md_contains_prohibition_prose": True, "missing_visual_or_design_contract_receipt": True, "missing_any_r10_receipt": True},
            ],
        }
        for name, payload in (("pr_auto_review", par_payload), ("my_designer", md_payload)):
            result = engine(name).run(payload)
            self.assertEqual(result["scenario_id"], name)
            self.assertGreaterEqual(len(result["admitted"]), 1)

    def test_execute_discovery_tools_bounds_timeout_and_rejects_invalid_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            artifact = Path(td) / "result.json"
            spec = {
                "tool_name": "slow-tool", "command": [sys.executable, "-c", "import time; time.sleep(2)"],
                "timeout_sec": 0.05, "output_artifact_path": str(artifact),
            }
            with self.assertRaisesRegex(RuntimeError, r"^discovery tool timed out: slow-tool$"):
                engine().execute_discovery_tools([spec])
            for timeout in (0, -1, True, float("inf"), float("-inf"), float("nan")):
                with self.subTest(timeout=timeout), self.assertRaisesRegex(ValueError, "timeout_sec must be a positive finite number"):
                    engine().execute_discovery_tools([{**spec, "timeout_sec": timeout}])

    def test_main_engineering_discovers_g2_problem_families(self) -> None:
        result = engine().discover({"records": {
            "dev_miner_events": [
                {"family_id": "miner-a", "missed_nonzero_bash_exit": True},
                {"family_id": "miner-b", "missed_nonzero_bash_exit": True},
                {"family_id": "miner-c", "confirmed_pty_or_orphan_failure": True},
                {"family_id": "miner-d", "confirmed_pty_or_orphan_failure": True},
            ],
            "agent_retro_findings": [
                {"family_id": "retro-a", "r10_variant_false_positive": True},
                {"family_id": "retro-b", "r10_variant_false_positive": True},
                {"family_id": "retro-c", "review_path_or_create_collision": True},
                {"family_id": "retro-d", "review_path_or_create_collision": True},
            ],
        }})
        self.assertEqual({item["finding_key"] for item in result["admitted"]}, {"G2-PROB-01", "G2-PROB-02", "G2-PROB-03", "G2-PROB-04"})
        waves = engine().plan_waves(result["admitted"])
        self.assertEqual({item["finding_key"] for item in waves[0]}, {"G2-PROB-01", "G2-PROB-02", "G2-PROB-03", "G2-PROB-04"})

    def test_cross_tool_dedup_and_parking(self) -> None:
        e = G2WorkflowEngine(load_scenario_config(SCENARIOS / "main_engineering.json"))
        inputs = {
            "records": {
                "warehouse_sessions": [{"error": True, "family_id": "one"}],
                "handoff_units": [{"missing_structured_r10": True, "family_id": "one"}],
            }
        }
        result = e.discover(inputs)
        self.assertTrue(result["parked"])
        self.assertEqual(result["parked"][0]["status"], "evidence_supplement")

    def test_path_overlap_and_parallel_waves(self) -> None:
        waves = engine().plan_waves([
            {"candidate_id": "a", "owned_paths": ["src/a.py"]},
            {"candidate_id": "b", "owned_paths": ["src/b.py"]},
            {"candidate_id": "c", "owned_paths": ["src"]},
        ])
        self.assertEqual({x["candidate_id"] for x in waves[0]}, {"a", "b"})
        self.assertEqual(waves[1][0]["candidate_id"], "c")

    def test_extractor_requires_tool_name(self) -> None:
        raw = json.loads((SCENARIOS / "main_engineering.json").read_text(encoding="utf-8"))
        del raw["signal_extractors"][0]["tool_name"]
        with self.assertRaises(ValueError):
            ScenarioConfig.from_mapping(raw)

    def test_overlapping_extractor_paths_are_sequential(self) -> None:
        raw = json.loads((SCENARIOS / "main_engineering.json").read_text(encoding="utf-8"))
        raw["signal_extractors"][1]["owned_paths"] = raw["signal_extractors"][0]["owned_paths"]
        custom_engine = G2WorkflowEngine(ScenarioConfig.from_mapping(raw))
        result = custom_engine.run({
            "records": {
                "warehouse_sessions": [{"error": True, "family_id": "a"}, {"error": True, "family_id": "b"}],
                "handoff_units": [{"missing_structured_r10": True, "family_id": "a"}, {"missing_structured_r10": True, "family_id": "b"}],
            }
        })
        self.assertGreaterEqual(len(result["waves"]), 2)

    def test_out_of_order_dependencies_schedule_frontier(self) -> None:
        waves = engine().plan_waves([{"candidate_id": "b", "depends_on": ["a"]}, {"candidate_id": "a"}])
        self.assertEqual([[item["candidate_id"] for item in wave] for wave in waves], [["a"], ["b"]])

    def test_direct_plan_waves_veto(self) -> None:
        with self.assertRaises(ValueError):
            engine().plan_waves([{"candidate_id": "e", "landing_dimension": "eval_judge_config", "target_round_id": "rsi-v4-g2", "independent_historical_counterexample_verified": True}])

    def test_discovery_ledger_cannot_claim_offline_effectiveness(self) -> None:
        with self.assertRaises(ValueError):
            engine().build_g2_separate_ledger(offline_effective=True, replay_kind="discovery_only_no_ab")

    def test_dependency_order_and_unknown_rejection(self) -> None:
        with self.assertRaises(ValueError):
            engine().plan_waves([{"candidate_id": "a", "depends_on": ["missing"]}])
        with self.assertRaises(ValueError):
            engine().plan_waves([
                {"candidate_id": "a", "depends_on": ["b"]},
                {"candidate_id": "b", "depends_on": ["a"]},
            ])

    def test_recovery_states_do_not_halt_independent_branch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BranchRecoveryLedger(Path(tmp) / "ledger.json")
            for status, cid in (("evidence_supplement", "a"), ("failed", "b"), ("pending_human_review", "c")):
                ledger.persist({"candidate_id": cid, "branch_id": "x", "stage": "s", "status": status, "evidence_fingerprint": "old"})
            runnable = ledger.runnable_branches([{"candidate_id": "a", "branch_id": "x"}, {"candidate_id": "z", "branch_id": "x"}])
            self.assertEqual([x["candidate_id"] for x in runnable], ["z"])
            self.assertEqual(ledger.recover("a", "x", "s", evidence_fingerprint="new")["status"], "recovered_ready")
            sha = hashlib.sha256(b"approve").hexdigest()
            self.assertEqual(
                ledger.recover("c", "x", "s", human_decision="approved_to_resume", human_decision_ref="decision", human_decision_sha256=sha)["status"],
                "recovered_ready",
            )

    def test_eval_judge_vetoes(self) -> None:
        with self.assertRaises(ValueError):
            engine().validate_candidate({
                "landing_dimension": "eval_judge_config",
                "target_round_id": "rsi-v4-g2",
                "independent_historical_counterexample_verified": True,
            })
        with self.assertRaises(ValueError):
            engine().validate_candidate({
                "landing_dimension": "eval_judge_config",
                "target_round_id": "old",
                "independent_historical_counterexample_verified": False,
            })

    def test_separate_ledger_invariants(self) -> None:
        with self.assertRaises(ValueError):
            engine().build_g2_separate_ledger(offline_effective=True, replay_kind="mixed_replay_not_live_lift")
        with self.assertRaises(ValueError):
            engine().build_g2_separate_ledger(offline_effective=False, replay_kind="real_holdout_ab", live_exposure_samples=1)
        with self.assertRaises(ValueError):
            engine().build_g2_separate_ledger(
                offline_effective=False,
                replay_kind="real_holdout_ab",
                cost={"monetary_cost_usd": 0, "cost_status": "unknown"},
            )

    def test_privacy_guard_fails_closed(self) -> None:
        synthetic_uuid = str(uuid.uuid4())
        with self.assertRaises(ValueError):
            engine().discover({"records": {}, "raw_uuid": synthetic_uuid})

    def test_discover_requires_distinct_tools(self) -> None:
        with self.assertRaisesRegex(ValueError, "insufficient distinct discovery tools"):
            engine().discover({"records": {}})
        with self.assertRaisesRegex(ValueError, "insufficient distinct discovery tools"):
            engine().discover({"records": {
                "warehouse_sessions": [{"error": True, "family_id": "a"}, {"error": True, "family_id": "b"}],
                "handoff_units": [],
            }})

    def test_recorded_invocations_are_strictly_validated(self) -> None:
        records = {"warehouse_sessions": [{"error": True, "family_id": "a"}, {"error": True, "family_id": "b"}], "handoff_units": [{"missing_structured_r10": True, "family_id": "a"}, {"missing_structured_r10": True, "family_id": "b"}]}
        base = {
            "tool_name": "structural_signals", "selection_rationale": "test", "tool_version": "v1",
            "input_basis": "warehouse_sessions", "output_summary": "test", "contribution": "test",
            "execution_kind": "deterministic_execution", "cost": {"monetary_cost_usd": 0, "cost_status": "verified_zero_local_deterministic"},
            "exit_code": 0, "output_artifact_ref": "artifact.json", "output_sha256": "a" * 64,
        }
        with self.assertRaisesRegex(ValueError, "tool_invocations are required"):
            engine().discover({"records": records}, require_recorded_invocations=True)
        for exit_code in (1, False):
            with self.assertRaisesRegex(ValueError, "tool invocation must complete successfully"):
                engine().discover({"records": records, "tool_invocations": [{**base, "tool_name": "structural_signals", "exit_code": exit_code}, {**base, "tool_name": "handoff_patterns"}]}, require_recorded_invocations=True)
        for digest in (None, "not-a-sha"):
            invocation = {**base, "tool_name": "structural_signals"}
            if digest is None:
                invocation.pop("output_sha256")
            else:
                invocation["output_sha256"] = digest
            with self.assertRaisesRegex(ValueError, "artifact ref and sha256"):
                engine().discover({"records": records, "tool_invocations": [invocation, {**base, "tool_name": "handoff_patterns"}]}, require_recorded_invocations=True)

    def test_cli_records_real_tool_invocations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outputs = [root / "one.json", root / "two.json"]
            specs = []
            payloads = [
                {"warehouse_sessions": [{"error": True, "family_id": "cli-a"}, {"error": True, "family_id": "cli-b"}]},
                {"handoff_units": [{"missing_structured_r10": True, "family_id": "cli-a"}, {"missing_structured_r10": True, "family_id": "cli-b"}]},
            ]
            names = ["structural_signals", "handoff_patterns"]
            for name, output, payload in zip(names, outputs, payloads):
                code = "import json; json.dump(" + repr(payload) + ", open(" + repr(str(output)) + ", 'w'))"
                specs.append({"tool_name": name, "command": [sys.executable, "-c", code], "output_artifact_path": str(output), "output_artifact_ref": output.name, "records_from_json_key": {next(iter(payload)): next(iter(payload))}, "selection_rationale": "CLI test", "tool_version": "test-v1", "input_basis": "synthetic records", "contribution": name})
            spec_path, input_path, out_path = root / "specs.json", root / "inputs.json", root / "result.json"
            spec_path.write_text(json.dumps(specs), encoding="utf-8")
            input_path.write_text(json.dumps({"records": {}}), encoding="utf-8")
            subprocess.run([sys.executable, "-m", "rsi_evolution.g2_workflow", "run-scenario", "--scenario", str(SCENARIOS / "main_engineering.json"), "--inputs", str(input_path), "--tool-specs", str(spec_path), "--out", str(out_path), "--require-recorded-invocations"], cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT / "packages/rsi")}, check=True)
            result = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(len(result["recorded_tool_invocations"]), 2)
            self.assertTrue(all(item["exit_code"] == 0 and len(item["output_sha256"]) == 64 for item in result["recorded_tool_invocations"]))
            self.assertTrue(result["admitted"])

    def test_atomic_cli_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            out = tmp_path / "result.json"
            inputs = tmp_path / "inputs.json"
            inputs.write_text(
                json.dumps({
                    "records": {
                        "warehouse_sessions": [{"error": True, "family_id": "a"}],
                        "handoff_units": [{"missing_structured_r10": True, "family_id": "b"}],
                    }
                }),
                encoding="utf-8",
            )
            subprocess.run(
                [sys.executable, "-m", "rsi_evolution.g2_workflow", "run-scenario", "--scenario", str(SCENARIOS / "main_engineering.json"), "--inputs", str(inputs), "--out", str(out)],
                cwd=str(ROOT),
                env={**os.environ, "PYTHONPATH": str(ROOT / "packages/rsi")},
                check=True,
            )
            self.assertTrue(out.exists())
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["scenario_id"], "main_engineering")


if __name__ == "__main__":
    unittest.main()
