import hashlib
import json
import os
from pathlib import Path

import pytest

from rsi_control import PrivacyGuard
from rsi_evolution.g1_cycle_slice import BranchRecoveryLedger
from rsi_evolution.g2_workflow import G2WorkflowEngine
from rsi_control.scenario_config import load_scenario_config

ROOT = Path(__file__).parents[3]
SCENARIOS = ROOT / "packages/rsi/scenarios"


def engine(name="main_engineering"):
    return G2WorkflowEngine(load_scenario_config(SCENARIOS / f"{name}.json"))


def test_all_scenarios_load():
    assert {load_scenario_config(SCENARIOS / f).scenario_id for f in ("main_engineering.json", "pr_auto_review.json", "my_designer.json")} == {"main_engineering", "pr_auto_review", "my_designer"}


def test_main_engineering_runs_end_to_end():
    result = engine().run({"records": {"warehouse_sessions": [{"error": True, "family_id": "a"}, {"error": True, "family_id": "b"}], "handoff_units": [{"missing_structured_r10": True, "family_id": "a"}, {"missing_structured_r10": True, "family_id": "b"}]}})
    assert result["admitted"] and result["ledger"]["replay_kind"] == "deterministic_holdout_ab"


def test_real_scenario_inputs_run():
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
        assert result["scenario_id"] == name
        assert len(result["admitted"]) >= 1


def test_cross_tool_dedup_and_parking():
    e = engine()
    e = G2WorkflowEngine(load_scenario_config(SCENARIOS / "main_engineering.json"))
    e.scenario.signal_extractors[0]["source"] if False else None
    inputs = {"records": {"warehouse_sessions": [{"error": True, "family_id": "one"}], "handoff_units": [{"missing_structured_r10": True, "family_id": "one"}]}}
    result = e.discover(inputs)
    assert result["parked"] and result["parked"][0]["status"] == "evidence_supplement"


def test_path_overlap_and_parallel_waves():
    waves = engine().plan_waves([{"candidate_id":"a","owned_paths":["src/a.py"]},{"candidate_id":"b","owned_paths":["src/b.py"]},{"candidate_id":"c","owned_paths":["src"]}])
    assert {x["candidate_id"] for x in waves[0]} == {"a", "b"}
    assert waves[1][0]["candidate_id"] == "c"


def test_dependency_order_and_unknown_rejection():
    with pytest.raises(ValueError): engine().plan_waves([{"candidate_id":"a","depends_on":["missing"]}])
    with pytest.raises(ValueError): engine().plan_waves([{"candidate_id":"a","depends_on":["b"]},{"candidate_id":"b","depends_on":["a"]}])


def test_recovery_states_do_not_halt_independent_branch(tmp_path):
    ledger = BranchRecoveryLedger(tmp_path / "ledger.json")
    for status, cid in (("evidence_supplement", "a"), ("failed", "b"), ("pending_human_review", "c")):
        ledger.persist({"candidate_id":cid,"branch_id":"x","stage":"s","status":status,"evidence_fingerprint":"old"})
    assert [x["candidate_id"] for x in ledger.runnable_branches([{"candidate_id":"a","branch_id":"x"},{"candidate_id":"z","branch_id":"x"}])] == ["z"]
    assert ledger.recover("a", "x", "s", evidence_fingerprint="new")["status"] == "recovered_ready"
    sha = hashlib.sha256(b"approve").hexdigest()
    assert ledger.recover("c", "x", "s", human_decision="approved_to_resume", human_decision_ref="decision", human_decision_sha256=sha)["status"] == "recovered_ready"


def test_eval_judge_vetoes():
    with pytest.raises(ValueError): engine().validate_candidate({"landing_dimension":"eval_judge_config","target_round_id":"rsi-v4-g2","independent_historical_counterexample_verified":True})
    with pytest.raises(ValueError): engine().validate_candidate({"landing_dimension":"eval_judge_config","target_round_id":"old","independent_historical_counterexample_verified":False})


def test_separate_ledger_invariants():
    with pytest.raises(ValueError): engine().build_g2_separate_ledger(offline_effective=True,replay_kind="mixed_replay_not_live_lift")
    with pytest.raises(ValueError): engine().build_g2_separate_ledger(offline_effective=False,replay_kind="real_holdout_ab",live_exposure_samples=1)
    with pytest.raises(ValueError): engine().build_g2_separate_ledger(offline_effective=False,replay_kind="real_holdout_ab",cost={"monetary_cost_usd":0,"cost_status":"unknown"})


def test_privacy_guard_fails_closed():
    synthetic_uuid = "-".join(("550e8400", "e29b", "41d4", "a716", "446655440000"))
    with pytest.raises(ValueError):
        engine().discover({"records": {}, "raw_uuid": synthetic_uuid})


def test_atomic_cli_output(tmp_path):
    out = tmp_path / "result.json"
    import subprocess, sys
    inputs = tmp_path / "inputs.json"
    inputs.write_text(json.dumps({"records":{"warehouse_sessions":[{"error":True,"family_id":"a"}],"handoff_units":[{"missing_structured_r10":True,"family_id":"b"}]}}))
    subprocess.run([sys.executable,"-m","rsi_evolution.g2_workflow","run-scenario","--scenario",str(SCENARIOS/"main_engineering.json"),"--inputs",str(inputs),"--out",str(out)], cwd=str(ROOT), env={**os.environ, "PYTHONPATH": str(ROOT / "packages/rsi")}, check=True)
    assert out.exists() and json.loads(out.read_text())["scenario_id"] == "main_engineering"
