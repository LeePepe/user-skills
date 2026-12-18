"""Opt-in standard CLI adapter for the formal G1 cycle."""
from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

from rsi_control.host_manifest import HostRuntimeManifest
from .g1_cycle_slice import (
    evaluate_frozen_ab_experiment,
    build_verified_outcome_ledger,
    validate_tool_investigation,
)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def build_g1_cli_hooks(config_path: Path, manifest: HostRuntimeManifest) -> tuple[dict[str, Any], list[dict[str, str]]]:
    config = _read(config_path)
    raw_dir = manifest.state_root / "g1-raw-tool-calls"
    raw_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    jev_records: list[dict[str, Any]] = []
    jev_index = 0

    def investigate(candidate: Mapping[str, Any]) -> dict[str, Any]:
        target = str(config.get("target_skill_ref", ""))
        brief = config.get("cleanroom_brief_path")
        command = ["metadata-check", str(candidate.get("candidate_id", candidate.get("candidateId", "")))]
        output = "negative-candidate"
        if isinstance(brief, str) and target and brief == target:
            with tempfile.TemporaryDirectory(dir=manifest.state_root) as tmp:
                worktree = Path(tmp) / "worktree"
                subprocess.run(["git", "worktree", "add", "--detach", str(worktree), "HEAD"], cwd=manifest.runtime_root, capture_output=True, text=True, timeout=30, check=True)
                try:
                    command = [str(config.get("feedback_guard_path", "feedback_guard.py")), "pre-review-check", "--repo", str(worktree)]
                    proc = subprocess.run(command, cwd=worktree, capture_output=True, text=True, timeout=30, check=False)
                    output = f"exit={proc.returncode}"
                finally:
                    subprocess.run(["git", "worktree", "remove", "--force", str(worktree)], cwd=manifest.runtime_root, capture_output=True, text=True, timeout=30, check=False)
        result = validate_tool_investigation({"tool_name": "feedback_guard.py", "selection_rationale": "deterministic G1 check", "tool_version": "configured", "input_basis": target or "candidate metadata", "output_summary": output, "contribution": "candidate evidence", "cost": {"monetary_cost_usd": 0.0}, "execution_kind": "deterministic_execution"})
        (raw_dir / (hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest() + ".json")).write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
        return result

    def jev_decide(state: Mapping[str, Any], questions: list[str] | tuple[str, ...]) -> dict[str, Any]:
        nonlocal jev_index
        started = time.monotonic_ns()
        stage = str(state.get("stage", "fix_correctness"))
        branch_id = str(state.get("branch_id", "main"))
        response: Any = None
        if config.get("execution_mode") == "unit_test_double":
            response = (config.get("mock_jev_responses") or {}).get(stage, {"confidence": 0.0, "answer": False})
        else:
            import importlib
            module = importlib.import_module("jev_client")
            response = module.jev_decide(state=state, questions=list(questions))
        jev_index += 1
        record = {"call_index": jev_index, "stage": stage, "branch_id": branch_id, "state_input": dict(state), "questions": list(questions), "raw_response": response, "normalized_tags": [], "latency_ms": (time.monotonic_ns() - started) // 1_000_000}
        jev_records.append(record)
        (manifest.state_root / "g1-raw-jev-calls.json").write_text(json.dumps(jev_records, sort_keys=True) + "\n", encoding="utf-8")
        return response

    def propose(candidate: Mapping[str, Any], investigation: Mapping[str, Any]) -> Any:
        return config.get("proposals", [{"branch_id": "main"}])

    def evaluate_and_deliver(candidate: Mapping[str, Any], proposal: Mapping[str, Any]) -> dict[str, Any]:
        payload = _read(Path(config["evaluation_payload_path"]))
        rubric = json.dumps(payload["rubric"], sort_keys=True)
        ab = evaluate_frozen_ab_experiment(frozen_rubric=rubric, frozen_rubric_sha256=hashlib.sha256(rubric.encode()).hexdigest(), dev_task_families=payload.get("dev_task_families", []), holdout_task_families=payload.get("holdout_task_families", []), baseline=payload.get("baseline", {}), candidate=payload["candidate"], regression_ok=payload["regression_ok"], counterexamples_ok=payload["counterexamples_ok"], side_effects_ok=payload["side_effects_ok"], jev_decide_fn=jev_decide)
        (manifest.state_root / "g1-ab-evaluation.json").write_text(json.dumps(ab, sort_keys=True) + "\n", encoding="utf-8")
        outcome = config.get("outcome_config", {})
        transitions = payload.get("stage_transitions") or [{"stageRef": "fix_correctness", "evidenceSha256": hashlib.sha256(json.dumps(ab, sort_keys=True).encode()).hexdigest(), "occurredAtUtcMs": int(time.time_ns() // 1_000_000)}]
        ledger = build_verified_outcome_ledger(**outcome, delivered=bool(ab["passed"]), offline_effective=False, ab_experiment_passed=bool(ab["passed"]), stage_transitions=transitions, bundle_lineage=payload.get("bundle_lineage"))
        (manifest.state_root / "g1-outcome-ledger.json").write_text(json.dumps(ledger, sort_keys=True) + "\n", encoding="utf-8")
        return {"passed": ab["passed"], "status": ab["jev"]["status"], "ab_ref": "g1-ab-evaluation.json", "outcome_ref": "g1-outcome-ledger.json", "weighted_score": ab["weighted_score"]}

    return {"investigate": investigate, "jev_decide": jev_decide, "propose": propose, "evaluate_and_deliver": evaluate_and_deliver}, list(config.get("recoveries", []))
