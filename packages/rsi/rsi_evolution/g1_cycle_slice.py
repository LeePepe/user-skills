"""Reusable, fail-closed RSI v4 G1 formal-cycle primitives."""
from __future__ import annotations

import hashlib, json, os, tempfile
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsi_control.spec_validator import SpecValidator
from .state_store import AtomicFlockFileStoreAdapter

_STAGES = {"problem_authenticity", "solution_feasibility", "fix_correctness"}
_NONPASSING = {"evidence_supplement", "failed", "deferred_low_confidence", "pending_human_review"}


def validate_tool_investigation(record: Mapping[str, Any]) -> dict[str, Any]:
    required = ("tool_name", "selection_rationale", "tool_version", "input_basis", "output_summary", "contribution", "cost")
    missing = [key for key in required if not record.get(key)]
    if missing:
        raise ValueError(f"missing investigation fields: {', '.join(missing)}")
    kind = record.get("execution_kind")
    if kind not in {"real_inference", "deterministic_execution", "simulation"}:
        raise ValueError("invalid execution_kind")
    cost = record.get("cost") if isinstance(record.get("cost"), Mapping) else record
    amount = cost.get("monetary_cost_usd")
    status = cost.get("cost_status")
    if kind == "real_inference" and (amount == 0 or (status and "unknown" in str(status) and amount == 0)):
        raise ValueError("unknown monetary cost must not be zero")
    if kind == "real_inference" and amount is None and status != "unknown_unit_price_not_zero":
        raise ValueError("real inference requires explicit unknown cost status")
    return dict(record)


def _parse_jev_polarity(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in {"true", "yes", "pass", "passed", "adopt_positive"}:
            return True
        if norm in {"false", "no", "fail", "failed", "adopt_negative"}:
            return False
    return None


def adjudicate_with_jev(stage: str, state: Mapping[str, Any], questions: Sequence[str], *, jev_decide_fn: Callable[..., Any] | None, hard_gate_passed: bool = True, branch_id: str = "main") -> dict[str, Any]:
    if stage not in _STAGES:
        raise ValueError("unknown Jev stage")
    base = {"stage": stage, "branch_id": branch_id}
    if not hard_gate_passed:
        return {**base, "status": "failed", "gate_action": "vetoed_by_hard_gate", "confidence": 0.0, "band": "low_confidence"}
    if jev_decide_fn is None:
        return {**base, "status": "failed_unavailable", "gate_action": "jev_unavailable"}
    try:
        result = jev_decide_fn(state, questions)
        if not isinstance(result, Mapping) or result.get("simulated") or result.get("mocked"):
            return {**base, "status": "failed_unavailable", "gate_action": "jev_unavailable"}
        raw_conf = result.get("confidence", result.get("score"))
        if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
            return {**base, "status": "failed_unavailable", "gate_action": "jev_invalid_response"}
        confidence = float(raw_conf)
        if confidence != confidence or not 0.0 <= confidence <= 1.0:
            return {**base, "status": "failed_unavailable", "gate_action": "jev_invalid_response"}
        raw_ans = result["answer"] if "answer" in result else result.get("positive")
        positive = _parse_jev_polarity(raw_ans)
        if positive is None:
            return {**base, "status": "failed_unavailable", "gate_action": "jev_invalid_response"}
    except Exception:
        return {**base, "status": "failed_unavailable", "gate_action": "jev_error"}
    if confidence > 0.70:
        status = "passed" if positive else "failed"
        action = "adopt_positive" if positive else "adopt_negative"
        band = "high_confidence"
    elif confidence >= 0.30:
        status, action, band = "pending_human_review", "park", "grey_zone"
    else:
        status, action, band = "deferred_low_confidence", "defer", "low_confidence"
    return {**base, "status": status, "gate_action": action, "confidence": confidence, "band": band, "answer": positive}


@dataclass(frozen=True)
class BranchRecoveryLedger:
    path: Path
    def _read(self) -> list[dict[str, Any]]:
        if not self.path.exists(): return []
        return json.loads(self.path.read_text())
    def persist(self, record: Mapping[str, Any]) -> dict[str, Any]:
        if record.get("status") not in _NONPASSING: raise ValueError("only parked branch states may be persisted")
        key = tuple(record.get(k) for k in ("candidate_id", "branch_id", "stage", "evidence_fingerprint"))
        with AtomicFlockFileStoreAdapter.file_lock(self.path):
            rows = self._read()
            if not any(tuple(row.get(k) for k in ("candidate_id", "branch_id", "stage", "evidence_fingerprint")) == key for row in rows):
                rows.append(dict(record)); AtomicFlockFileStoreAdapter.atomic_write_bytes(self.path, (json.dumps(rows, sort_keys=True) + "\n").encode(), 0o600)
        return dict(record)
    def recover(self, candidate_id: str, branch_id: str, stage: str, *, evidence_fingerprint: str | None = None, human_decision: str | None = None) -> dict[str, Any] | None:
        with AtomicFlockFileStoreAdapter.file_lock(self.path):
            rows = self._read()
            for index, row in enumerate(rows):
                if row.get("candidate_id") == candidate_id and row.get("branch_id") == branch_id and row.get("stage") == stage:
                    changed = human_decision is not None or (evidence_fingerprint and evidence_fingerprint != row.get("evidence_fingerprint"))
                    if changed:
                        row = {**row, "status": human_decision or "evidence_supplement", "recovered": True}
                        if evidence_fingerprint:
                            row["evidence_fingerprint"] = evidence_fingerprint
                        rows[index] = row
                        AtomicFlockFileStoreAdapter.atomic_write_bytes(self.path, (json.dumps(rows, sort_keys=True) + "\n").encode(), 0o600)
                    return row
        return None
    def runnable_branches(self, candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        parked = {(row.get("candidate_id"), row.get("branch_id")) for row in self._read() if row.get("status") in _NONPASSING}
        return [dict(candidate) for candidate in candidates if (candidate.get("candidate_id"), candidate.get("branch_id")) not in parked]
    def all(self) -> list[dict[str, Any]]: return self._read()


def evaluate_frozen_ab_experiment(*, frozen_rubric: str | bytes, frozen_rubric_sha256: str, dev_task_families: Sequence[str], holdout_task_families: Sequence[str], baseline: Mapping[str, Any], candidate: Mapping[str, Any], regression_ok: bool = True, counterexamples_ok: bool = True, side_effects_ok: bool = True, jev_decide_fn: Callable[..., Any] | None = None) -> dict[str, Any]:
    raw = frozen_rubric.encode() if isinstance(frozen_rubric, str) else frozen_rubric
    if hashlib.sha256(raw).hexdigest() != frozen_rubric_sha256: raise ValueError("frozen rubric SHA mismatch")
    if set(dev_task_families) & set(holdout_task_families): raise ValueError("dev/holdout task-family overlap")
    hard = regression_ok and counterexamples_ok and side_effects_ok
    jev = adjudicate_with_jev("fix_correctness", {"baseline": baseline, "candidate": candidate}, (), jev_decide_fn=jev_decide_fn, hard_gate_passed=hard, branch_id="ab")
    return {"baseline": dict(baseline), "candidate": dict(candidate), "hard_gate_passed": hard, "jev": jev, "passed": hard and jev.get("status") == "passed"}


def build_verified_outcome_ledger(*, candidate_id: str, fixed_commit_sha: str | None, evidence_bundle_id: str, observed_live_exposures: int, chain: Mapping[str, Any] | None = None, trial_deadline: str = "2027-01-01T00:00:00Z", origin_source: str = "fast_sql", deployment_state: str = "deploy_blocked", delivered: bool = True, offline_effective: bool = True, deployed: bool = False, unique_exposure_ids: Sequence[str] = ()) -> dict[str, Any]:
    pending = observed_live_exposures < 5
    if not deployed and unique_exposure_ids:
        raise ValueError("cannot claim live exposure before deployment")
    payload = {"schemaVersion": "rsi-spec/v1", "outcomeId": f"outcome-{candidate_id}", "candidateId": candidate_id, "originSource": origin_source, "privacyTier": "public", "scopeId": "global_public", "targetKind": "public_skill", "actionScope": "in_skill_autonomous", "requiresOwner": False, "evidenceBundleId": evidence_bundle_id, "evaluationState": "awaiting_exposure" if pending else "preliminary", "deploymentState": deployment_state, "fixedCommitSha": fixed_commit_sha, "minVerificationSamples": 5, "observedSamples": observed_live_exposures, "uniqueExposureIds": list(unique_exposure_ids), "trialDeadline": trial_deadline, "trialPolicySnapshot": {"autoMergeBlockedByTrial": True}, "events": [], "x-g1Chain": {**(dict(chain) if chain else {}), "statusColumns": {"delivered": delivered, "offline_effective": offline_effective, "deployed": deployed, "live_exposure": "pending_verification" if pending else observed_live_exposures, "realized_benefit": "pending_verification" if pending else "measured"}}}
    result = SpecValidator().validate_document(payload, "rsi-outcome-ledger.schema.json")
    if not result.ok: raise ValueError("outcome ledger validation failed: " + "; ".join(str(issue) for issue in result.issues))
    return payload

if __name__ == "__main__":
    print(json.dumps({"module": "rsi_evolution.g1_cycle_slice", "status": "ready"}))
