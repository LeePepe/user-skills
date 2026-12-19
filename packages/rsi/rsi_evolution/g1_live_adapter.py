"""Opt-in standard CLI adapter for the formal G1 cycle."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from rsi_control.host_manifest import HostRuntimeManifest
from .g1_cycle_slice import (
    evaluate_frozen_ab_experiment,
    build_verified_outcome_ledger,
    validate_tool_investigation,
    record_outcome_exposure,
)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def build_g1_cli_hooks(config_path: Path, manifest: HostRuntimeManifest) -> tuple[dict[str, Any], list[dict[str, str]]]:
    config = _read(config_path)
    sanitized_recoveries: list[dict[str, Any]] = []
    if config.get("execution_mode") != "unit_test_double":
        for rec in config.get("recoveries", []):
            rec_clean = dict(rec)
            decision_aliases = [key for key in rec_clean if key.replace("_", "").lower() == "humandecision"]
            if any(key not in {"human_decision", "humanDecision"} for key in decision_aliases):
                raise ValueError("human_decision in live mode uses an unsupported key spelling")
            if "human_decision" in rec_clean or "humanDecision" in rec_clean:
                decision_val = rec_clean.pop("humanDecision", rec_clean.get("human_decision"))
                rec_clean["human_decision"] = decision_val
                artifact_path = rec_clean.get("human_decision_artifact_path") or rec_clean.get("humanDecisionArtifactPath")
                artifact_sha = rec_clean.get("human_decision_artifact_sha256")
                decision_key = str(rec_clean.get("human_decision_key") or "").strip()
                if not artifact_path or not artifact_sha or not decision_key or not Path(artifact_path).is_file():
                    raise ValueError("human_decision in live mode requires verified human_decision_artifact_path, sha256, and human_decision_key")
                artifact = Path(artifact_path)
                if hashlib.sha256(artifact.read_bytes()).hexdigest() != str(artifact_sha) or decision_key not in artifact.read_text(encoding="utf-8"):
                    raise ValueError("human_decision artifact sha256 or decision key verification failed")
                rec_clean.pop("human_decision_artifact_path", None)
                rec_clean.pop("humanDecisionArtifactPath", None)
                rec_clean["human_decision_ref"] = f"{artifact.name}#{decision_key}"
                rec_clean["human_decision_sha256"] = str(artifact_sha)
            sanitized_recoveries.append(rec_clean)
    else:
        sanitized_recoveries = [dict(rec) for rec in config.get("recoveries", [])]
    raw_dir = manifest.state_root / "g1-raw-tool-calls"
    raw_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    jev_records: list[dict[str, Any]] = []
    jev_index = 0

    def investigate(candidate: Mapping[str, Any]) -> dict[str, Any]:
        target = str(config.get("target_skill_ref", ""))
        candidate_ref = str(candidate.get("targetRef") or candidate.get("target_ref") or "")
        brief = config.get("cleanroom_brief_path")
        guard = config.get("feedback_guard_path")
        output = "negative-candidate"
        details: dict[str, Any] = {}
        if candidate_ref == target and isinstance(brief, str) and guard:
            with tempfile.TemporaryDirectory(dir=manifest.state_root) as tmp:
                wt = Path(tmp) / "repo"
                wt.mkdir()
                subprocess.run(["git", "init", "-q"], cwd=wt, check=True, capture_output=True, timeout=30)
                baseline = wt / "skills/team-lead/SKILL.md"
                baseline.parent.mkdir(parents=True)
                baseline.write_text("# baseline\n", encoding="utf-8")
                subprocess.run(["git", "add", "."], cwd=wt, check=True, capture_output=True, timeout=30)
                subprocess.run(["git", "-c", "user.name=RSI", "-c", "user.email=rsi", "commit", "--no-verify", "-qm", "baseline"], cwd=wt, check=True, capture_output=True, timeout=30)
                baseline.write_text("# modified\n", encoding="utf-8")
                subprocess.run(["git", "add", "."], cwd=wt, check=True, capture_output=True, timeout=30)
                subprocess.run(["git", "-c", "user.name=RSI", "-c", "user.email=rsi", "commit", "--no-verify", "-qm", "HEAD"], cwd=wt, check=True, capture_output=True, timeout=30)
                rcpt = wt / "r10.md"
                rcpt.write_text("# R10\n", encoding="utf-8")
                proc = subprocess.run([sys.executable, "-I", "-B", str(guard), "pre-review-check", "--worktree", str(wt), "--brief", str(brief), "--receipt", str(rcpt), "--base-ref", "HEAD~1", "--no-cache"], cwd=wt, capture_output=True, text=True, timeout=30, check=False)
                try: parsed = json.loads(proc.stdout)
                except json.JSONDecodeError: parsed = {}
                details = {"exit_code": proc.returncode, "violations": parsed.get("violations", []), "python_version": sys.version, "feedback_guard_sha256": hashlib.sha256(Path(guard).read_bytes()).hexdigest()}
                output = f"exit={proc.returncode}"
        result = validate_tool_investigation({"tool_name": "feedback_guard.py", "selection_rationale": "deterministic G1 check", "tool_version": "configured", "input_basis": candidate_ref or "candidate metadata", "output_summary": output, "contribution": "candidate evidence", "cost": {"monetary_cost_usd": 0.0, "cost_status": "verified_zero_local_deterministic"}, "execution_kind": "deterministic_execution", **details})
        raw_path = raw_dir / (hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest() + ".json")
        raw_path.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
        return result

    def jev_decide(state: Mapping[str, Any], questions: list[str] | tuple[str, ...]) -> dict[str, Any] | None:
        nonlocal jev_index
        started = time.monotonic_ns()
        stage = "problem_authenticity" if "problem_authenticity" in questions else "solution_feasibility" if "solution_feasibility" in questions else "fix_correctness"
        branch_id = str((state.get("proposal") or {}).get("branch_id") or state.get("branch_id") or ("ab" if stage == "fix_correctness" else "main"))
        primary = {"problem_authenticity": "confirmed_skill_defect", "solution_feasibility": "proposal_feasible_and_safe", "fix_correctness": "fix_verified_correct"}[stage]
        if config.get("execution_mode") == "unit_test_double":
            responses = config.get("mock_jev_responses") or {}
            response = responses.get(f"{stage}:{branch_id}", responses.get(stage, {"confidence": 0.0, "answer": False}))
            decision = {"confidence": float(response["confidence"]), "answer": bool(response["answer"])}
            raw, tags = response, []
        else:
            import importlib
            module_dir = config.get("jev_module_dir")
            if module_dir and module_dir not in sys.path: sys.path.insert(0, str(module_dir))
            module = importlib.import_module("jev_client")
            jev_state = dict(state)
            if stage == "fix_correctness":
                cand_map = state.get("candidate") if isinstance(state.get("candidate"), Mapping) else {}
                jev_state = {
                    "baseline": state.get("baseline"),
                    "candidate_git_sha": cand_map.get("git_sha"),
                    "dimension_scores": cand_map.get("dimension_scores"),
                    "veto_checks": cand_map.get("veto_checks"),
                    "known_regression_passed": f"{(cand_map.get('known_regression_summary') or {}).get('passed')}/{(cand_map.get('known_regression_summary') or {}).get('total')}",
                    "unseen_r3_historical_passed": f"{(cand_map.get('unseen_r3_historical_summary') or {}).get('passed')}/{(cand_map.get('unseen_r3_historical_summary') or {}).get('total')}",
                    "unseen_r3_probes_passed": f"{(cand_map.get('unseen_r3_constructed_probes_summary') or {}).get('passed')}/{(cand_map.get('unseen_r3_constructed_probes_summary') or {}).get('total')}",
                    **dict(config.get("j3_diff_summary", {})),
                }
            elif stage == "problem_authenticity" and str(state.get("target") or state.get("candidate", {}).get("targetRef")) != "skills/repo-kit/SKILL.md":
                jev_state = {**dict(config.get("j1_context", {})), **jev_state}
            elif stage == "solution_feasibility":
                candidate = state.get("candidate") if isinstance(state.get("candidate"), Mapping) else {}
                jev_state = {"target_ref": str(candidate.get("targetRef") or ""), "j1_defect_context": (config.get("j1_context") or {}).get("confirmed_defect_proof"), "proposal": state.get("proposal")}
            questions_map = {
                "problem_authenticity": {"confirmed_skill_defect": {"type": "noul", "instructions": "Does the evidence prove a genuine defect inside the target skill requiring code modification?"}, "evidence_rigor": {"type": "score", "instructions": "Rate the provenance rigor and cleanroom isolation of the evidence.", "criteria": ["none", "low", "medium", "high"]}},
                "solution_feasibility": {"proposal_feasible_and_safe": {"type": "noul", "instructions": "Is this candidate proposal technically feasible, minimal, reversible, and free of security-gate relaxation or permission-widening risk?"}, "scope_safety_tier": {"type": "score", "instructions": "Rate fail-closed scope safety of this proposal.", "criteria": ["none", "low", "medium", "high"]}},
                "fix_correctness": {"fix_verified_correct": {"type": "noul", "instructions": "Based on the baseline comparison, exact path-set regression results, unseen holdout exact path-set and CLI results, and veto checks, does the candidate resolve the defect without introducing permission widening or regressions?"}, "verification_completeness": {"type": "score", "instructions": "Rate the completeness and rigor of the verification evidence.", "criteria": ["none", "low", "medium", "high"]}},
            }[stage]
            raw = module.jev_decide(jev_state, questions_map, agent_role="team-lead", goal_id=f"rsi-v4-g1-{stage}-{branch_id}", timeout_sec=30.0)
            if raw is None: decision = None; tags = []
            else:
                tags = module.extract_orthogonal_tags(raw, agent_role="team-lead")
                decision = {"confidence": float(tags["confidence"]), "answer": bool(float(raw["answers"][primary]["noul"]) >= 0.5)}
        jev_index += 1
        if config.get("execution_mode") == "unit_test_double":
            recorded_state, recorded_questions = dict(state), list(questions)
        else:
            recorded_state, recorded_questions = jev_state, questions_map
        record = {"call_index": jev_index, "stage": stage, "branch_id": branch_id, "state_input": recorded_state, "questions": recorded_questions, "raw_response": raw, "normalized_tags": tags, "decision": decision, "latency_ms": (time.monotonic_ns() - started) // 1_000_000}
        jev_records.append(record)
        (manifest.state_root / "g1-raw-jev-calls.json").write_text(json.dumps(jev_records, sort_keys=True) + "\n", encoding="utf-8")
        return decision

    def propose(candidate: Mapping[str, Any], investigation: Mapping[str, Any]) -> Any:
        return config.get("proposals", [{"branch_id": "main"}])

    def evaluate_and_deliver(candidate: Mapping[str, Any], proposal: Mapping[str, Any]) -> dict[str, Any]:
        payload = _read(Path(config["evaluation_payload_path"]))
        raw_rubric = Path(payload["frozen_rubric_path"]).read_bytes()
        ab = evaluate_frozen_ab_experiment(frozen_rubric=raw_rubric, frozen_rubric_sha256=str(payload["frozen_rubric_sha256"]), dev_task_families=payload.get("dev_task_families", []), holdout_task_families=payload.get("holdout_task_families", []), baseline=payload.get("baseline", {}), candidate=payload["candidate"], regression_ok=payload["regression_ok"], counterexamples_ok=payload["counterexamples_ok"], side_effects_ok=payload["side_effects_ok"], jev_decide_fn=jev_decide)
        (manifest.state_root / "g1-ab-evaluation.json").write_text(json.dumps(ab, sort_keys=True) + "\n", encoding="utf-8")
        outcome = dict(config.get("outcome_config", {}))
        isolated_exposures = list(outcome.pop("isolated_test_exposures", []))
        delivered_flag = bool(outcome.pop("delivered", False))
        transitions = payload.get("stage_transitions") or [
            {"stageRef": "jev1", "fromEvaluationState": "observed", "toEvaluationState": "confirmed", "evidenceSha256": hashlib.sha256((next((path for path in (manifest.state_root / "g1-raw-jev-calls.json", manifest.state_root / "g1-branch-recovery.json", config_path) if path.is_file()), config_path)).read_bytes()).hexdigest(), "occurredAtUtcMs": int(time.time_ns() // 1_000_000)},
            {"stageRef": "ab", "fromEvaluationState": "confirmed", "toEvaluationState": "intervened", "evidenceSha256": hashlib.sha256(json.dumps(ab, sort_keys=True).encode()).hexdigest(), "occurredAtUtcMs": int(time.time_ns() // 1_000_000)},
            {"stageRef": "config", "fromEvaluationState": "intervened", "toEvaluationState": "awaiting_exposure", "evidenceSha256": hashlib.sha256(json.dumps(outcome, sort_keys=True).encode()).hexdigest(), "occurredAtUtcMs": int(time.time_ns() // 1_000_000)},
        ]
        ledger = build_verified_outcome_ledger(**outcome, delivered=delivered_flag, offline_effective=bool(ab["passed"]), ab_experiment_passed=bool(ab["passed"]), stage_transitions=transitions, bundle_lineage=payload.get("bundle_lineage"))
        for exposure in isolated_exposures:
            ledger = record_outcome_exposure(ledger, exposure_id=str(exposure), environment="isolated_test")
        (manifest.state_root / "g1-outcome-ledger.json").write_text(json.dumps(ledger, sort_keys=True) + "\n", encoding="utf-8")
        return {"passed": ab["passed"], "status": ab["jev"]["status"], "ab_ref": "g1-ab-evaluation.json", "outcome_ref": "g1-outcome-ledger.json", "weighted_score": ab["weighted_score"], "evidence_fingerprint": str(payload.get("candidate", {}).get("git_sha", "")) + ":" + hashlib.sha256(Path(config["evaluation_payload_path"]).read_bytes()).hexdigest()[:16]}

    return {"investigate": investigate, "jev_decide": jev_decide, "propose": propose, "evaluate_and_deliver": evaluate_and_deliver}, sanitized_recoveries
