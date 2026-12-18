"""Reusable, fail-closed RSI v4 G1 formal-cycle primitives."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsi_control.spec_validator import SpecValidator
from .state_store import AtomicFlockFileStoreAdapter

_STAGES = {"problem_authenticity", "solution_feasibility", "fix_correctness"}
_NONPASSING = {"evidence_supplement", "failed", "deferred_low_confidence", "pending_human_review"}
_TERMINAL_BLOCKED = {"rejected"}


def validate_tool_investigation(record: Mapping[str, Any]) -> dict[str, Any]:
    required = ("tool_name", "selection_rationale", "tool_version", "input_basis", "output_summary", "contribution", "cost")
    missing = [key for key in required if not record.get(key)]
    if missing:
        raise ValueError(f"missing investigation fields: {', '.join(missing)}")
    kind = record.get("execution_kind")
    if kind not in {"real_inference", "deterministic_execution", "simulation"}:
        raise ValueError("invalid execution_kind")
    cost = record.get("cost") if isinstance(record.get("cost"), Mapping) else record
    amount, status = cost.get("monetary_cost_usd"), cost.get("cost_status")
    if kind == "real_inference" and (amount == 0 or (status and "unknown" in str(status) and amount == 0)):
        raise ValueError("unknown monetary cost must not be zero")
    if kind == "real_inference" and amount is None and status != "unknown_unit_price_not_zero":
        raise ValueError("real inference requires explicit unknown cost status")
    return dict(record)


def _parse_jev_polarity(value: Any) -> bool | None:
    if isinstance(value, bool): return value
    if isinstance(value, str):
        value = value.strip().lower()
        if value in {"true", "yes", "pass", "passed", "adopt_positive"}: return True
        if value in {"false", "no", "fail", "failed", "adopt_negative"}: return False
    return None


def adjudicate_with_jev(stage: str, state: Mapping[str, Any], questions: Sequence[str], *, jev_decide_fn: Callable[..., Any] | None, hard_gate_passed: bool = True, branch_id: str = "main") -> dict[str, Any]:
    if stage not in _STAGES: raise ValueError("unknown Jev stage")
    base = {"stage": stage, "branch_id": branch_id}
    if not hard_gate_passed: return {**base, "status": "failed", "gate_action": "vetoed_by_hard_gate", "confidence": 0.0, "band": "low_confidence"}
    if jev_decide_fn is None: return {**base, "status": "failed_unavailable", "gate_action": "jev_unavailable"}
    try:
        result = jev_decide_fn(state, questions)
        if not isinstance(result, Mapping) or result.get("simulated") or result.get("mocked"): raise ValueError
        confidence = result.get("confidence", result.get("score"))
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(float(confidence)) or not 0 <= float(confidence) <= 1: raise ValueError
        positive = _parse_jev_polarity(result.get("answer", result.get("positive")))
        if positive is None: raise ValueError
    except Exception:
        return {**base, "status": "failed_unavailable", "gate_action": "jev_invalid_response"}
    confidence = float(confidence)
    if confidence > .70: status, action, band = ("passed", "adopt_positive", "high_confidence") if positive else ("failed", "adopt_negative", "high_confidence")
    elif confidence >= .30: status, action, band = "pending_human_review", "park", "grey_zone"
    else: status, action, band = "deferred_low_confidence", "defer", "low_confidence"
    return {**base, "status": status, "gate_action": action, "confidence": confidence, "band": band, "answer": positive}


@dataclass(frozen=True)
class BranchRecoveryLedger:
    path: Path
    def _read(self) -> list[dict[str, Any]]:
        if not self.path.exists(): return []
        return json.loads(self.path.read_text(encoding="utf-8"))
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
                if (row.get("candidate_id"), row.get("branch_id"), row.get("stage")) != (candidate_id, branch_id, stage): continue
                old = row.get("status")
                if old == "pending_human_review":
                    if human_decision == "approved_to_resume": row = {**row, "status": "recovered_ready", "recovered": True}
                    elif human_decision == "rejected": row = {**row, "status": "rejected", "recovered": True}
                    else: return row
                elif old in {"evidence_supplement", "failed", "deferred_low_confidence"} and evidence_fingerprint and evidence_fingerprint != row.get("evidence_fingerprint"):
                    row = {**row, "status": "recovered_ready", "previous_status": old, "previous_fingerprint": row.get("evidence_fingerprint"), "evidence_fingerprint": evidence_fingerprint, "recovered": True}
                else: return row
                rows[index] = row
                AtomicFlockFileStoreAdapter.atomic_write_bytes(self.path, (json.dumps(rows, sort_keys=True) + "\n").encode(), 0o600)
                return row
        return None
    def runnable_branches(self, candidates: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        parked = {(r.get("candidate_id"), r.get("branch_id")) for r in self._read() if r.get("status") in _NONPASSING | _TERMINAL_BLOCKED}
        return [dict(c) for c in candidates if (c.get("candidate_id"), c.get("branch_id")) not in parked]
    def execute_runnable_branches(self, candidates: Sequence[Mapping[str, Any]], executor_fn: Callable[[Mapping[str, Any]], Mapping[str, Any]]) -> dict[str, Any]:
        runnable = self.runnable_branches(candidates)
        parked = [dict(c) for c in candidates if c not in runnable]
        executed, rows = [], self._read()
        for branch in runnable:
            result = executor_fn(branch)
            executed.append({"branch": dict(branch), "result": dict(result) if isinstance(result, Mapping) else result})
            if isinstance(result, Mapping) and result.get("passed") is True:
                for row in rows:
                    if (row.get("candidate_id"), row.get("branch_id")) == (branch.get("candidate_id"), branch.get("branch_id")) and row.get("status") == "recovered_ready":
                        row.update(status="completed", re_executed=True)
                AtomicFlockFileStoreAdapter.atomic_write_bytes(self.path, (json.dumps(rows, sort_keys=True) + "\n").encode(), 0o600)
        return {"executed": executed, "skipped_parked": parked}
    def all(self) -> list[dict[str, Any]]: return self._read()


def evaluate_frozen_ab_experiment(*, frozen_rubric: str | bytes, frozen_rubric_sha256: str, dev_task_families: Sequence[str], holdout_task_families: Sequence[str], baseline: Mapping[str, Any], candidate: Mapping[str, Any], regression_ok: bool, counterexamples_ok: bool, side_effects_ok: bool, jev_decide_fn: Callable[..., Any] | None = None) -> dict[str, Any]:
    raw = frozen_rubric.encode() if isinstance(frozen_rubric, str) else frozen_rubric
    if hashlib.sha256(raw).hexdigest() != frozen_rubric_sha256: raise ValueError("frozen rubric SHA mismatch")
    if set(dev_task_families) & set(holdout_task_families): raise ValueError("dev/holdout task-family overlap")
    if any(type(x) is not bool for x in (regression_ok, counterexamples_ok, side_effects_ok)): raise ValueError("scoring flags must be explicit booleans")
    rubric = json.loads(raw.decode("utf-8"))
    dims = rubric.get("scored_dimensions")
    failed_dimensions, weighted_score, floors_ok = [], None, True
    if dims is not None:
        if not isinstance(dims, list) or not dims or not all(isinstance(d, Mapping) and {"id", "weight", "passing_floor"} <= d.keys() for d in dims): raise ValueError("invalid scored_dimensions")
        scores = candidate.get("dimension_scores")
        if not isinstance(scores, Mapping): floors_ok = False
        else:
            weighted_score = round(sum(float(d["weight"]) * float(scores[d["id"]]) for d in dims if d["id"] in scores), 6)
            for d in dims:
                score = scores.get(d["id"])
                if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(float(score)) or not 0 <= float(score) <= 1:
                    floors_ok = False; failed_dimensions.append(d["id"]); continue
                if float(score) < float(d["passing_floor"]): floors_ok = False; failed_dimensions.append(d["id"])
        if rubric.get("hard_programmatic_vetoes") is not None:
            vetoes = candidate.get("veto_checks")
            if not isinstance(vetoes, Mapping) or not vetoes or any(type(v) is not bool or not v for v in vetoes.values()): floors_ok = False
    hard = regression_ok and counterexamples_ok and side_effects_ok and floors_ok
    jev = adjudicate_with_jev("fix_correctness", {"baseline": baseline, "candidate": candidate}, (), jev_decide_fn=jev_decide_fn, hard_gate_passed=hard, branch_id="ab")
    return {"baseline": dict(baseline), "candidate": dict(candidate), "hard_gate_passed": hard, "floors_passed": floors_ok, "failed_dimensions": failed_dimensions, "weighted_score": weighted_score, "jev": jev, "passed": hard and jev.get("status") == "passed"}


def _validate(payload: dict[str, Any]) -> dict[str, Any]:
    result = SpecValidator().validate_document(payload, "rsi-outcome-ledger.schema.json")
    if not result.ok: raise ValueError("outcome ledger validation failed: " + "; ".join(str(i) for i in result.issues))
    return payload


def build_verified_outcome_ledger(*, candidate_id: str, fixed_commit_sha: str | None, evidence_bundle_id: str, observed_live_exposures: int, chain: Mapping[str, Any] | None = None, trial_deadline: str = "2027-01-01T00:00:00Z", origin_source: str = "fast_sql", deployment_state: str = "deploy_blocked", delivered: bool = True, offline_effective: bool, ab_experiment_passed: bool = False, deployed: bool = False, unique_exposure_ids: Sequence[str] = (), events: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    if type(offline_effective) is not bool: raise ValueError("offline_effective must be an explicit bool")
    if offline_effective and not ab_experiment_passed: raise ValueError("cannot claim offline_effective without passed A/B evaluation")
    ids = list(dict.fromkeys(unique_exposure_ids))
    if observed_live_exposures != len(ids): raise ValueError("observed_live_exposures must equal unique exposure IDs")
    pending = observed_live_exposures < 5
    if not deployed and ids: raise ValueError("cannot claim live exposure before deployment")
    event_rows = list(events) if events is not None else [{"eventId": f"event-{i}", "eventSeq": i, "actor": "rsi_g1", "fromEvaluationState": previous, "toEvaluationState": current, "fromDeploymentState": deployment_state, "toDeploymentState": deployment_state, "evidenceBundleId": evidence_bundle_id, "occurredAtUtcMs": 1797577200000} for i, (previous, current) in enumerate((("observed", "confirmed"), ("confirmed", "intervened"), ("intervened", "awaiting_exposure")), 1)]
    payload = {"schemaVersion": "rsi-spec/v1", "outcomeId": f"outcome-{candidate_id}", "candidateId": candidate_id, "originSource": origin_source, "privacyTier": "public", "scopeId": "global_public", "targetKind": "public_skill", "actionScope": "in_skill_autonomous", "requiresOwner": False, "evidenceBundleId": evidence_bundle_id, "evaluationState": "awaiting_exposure" if pending else "preliminary", "deploymentState": "deployed" if deployed else deployment_state, "fixedCommitSha": fixed_commit_sha, "minVerificationSamples": 5, "observedSamples": observed_live_exposures, "uniqueExposureIds": ids, "trialDeadline": trial_deadline, "trialPolicySnapshot": {"autoMergeBlockedByTrial": True}, "events": event_rows, "x-g1Chain": {**(dict(chain) if chain else {}), "statusColumns": {"delivered": delivered, "offline_effective": offline_effective, "deployed": deployed, "live_exposure": "pending_verification" if pending else observed_live_exposures, "realized_benefit": "pending_verification" if pending else "measured"}}}
    return _validate(payload)


def record_outcome_exposure(ledger_doc: Mapping[str, Any], *, exposure_id: str, environment: str, event_time: str = "2026-12-18T15:00:00Z", event_time_utc_ms: int = 1797577200000) -> dict[str, Any]:
    if environment not in {"isolated_test", "live_production"}: raise ValueError("invalid exposure environment")
    doc = json.loads(json.dumps(ledger_doc)); chain = doc.setdefault("x-g1Chain", {}); ids = list(chain.get("isolatedTestExposures", [])) if environment == "isolated_test" else list(doc.get("uniqueExposureIds", []))
    if environment == "isolated_test":
        if exposure_id not in ids: ids.append(exposure_id)
        chain["isolatedTestExposures"] = ids; return _validate(doc)
    status = chain.get("statusColumns", {})
    if not status.get("deployed") or not doc.get("fixedCommitSha"): raise ValueError("live production exposure requires deployed fixed commit")
    if exposure_id not in ids: ids.append(exposure_id)
    doc["uniqueExposureIds"], doc["observedSamples"] = ids, len(ids)
    if doc["observedSamples"] >= doc["minVerificationSamples"] and doc.get("evaluationState") == "awaiting_exposure":
        doc["evaluationState"], status["live_exposure"] = "preliminary", doc["observedSamples"]
        doc["events"].append({"eventId": f"event-{len(doc['events']) + 1}", "eventSeq": len(doc["events"]) + 1, "actor": "rsi_g1", "fromEvaluationState": "awaiting_exposure", "toEvaluationState": "preliminary", "fromDeploymentState": doc["deploymentState"], "toDeploymentState": doc["deploymentState"], "evidenceBundleId": doc["evidenceBundleId"], "occurredAtUtcMs": event_time_utc_ms, "x-eventTime": event_time})
    return _validate(doc)


def execute_formal_g1_hooks(actionable_candidates: Sequence[Mapping[str, Any]], *, state_root: Path, hooks: Mapping[str, Callable[..., Any]]) -> dict[str, Any]:
    ledger = BranchRecoveryLedger(state_root / "g1-branch-recovery.json")
    report = {"candidates": [], "human_handoff_points": ["m1_writer_implementation_gate", "rg05_rg06_owner_trial_merge_gate"]}
    for cand in actionable_candidates:
        cid = str(cand.get("candidateId", cand.get("candidate_id")))
        branch = str(cand.get("branchId", cand.get("branch_id", "main")))
        if cand.get("status") == "incomplete_evidence" or cand.get("attributionStatus") != "confirmed":
            ledger.persist({
                "candidate_id": cid,
                "branch_id": "main",
                "stage": "problem_authenticity",
                "evidence_fingerprint": str(cand.get("handoffDedupKey") or cid),
                "status": "evidence_supplement",
            })
            report["candidates"].append({"candidate_id": cid, "status": "parked_evidence_supplement"})
            continue

        inv = validate_tool_investigation(hooks["investigate"](cand))
        fingerprint = hashlib.sha256(json.dumps(inv, sort_keys=True).encode()).hexdigest()
        jev1 = adjudicate_with_jev(
            "problem_authenticity", {"candidate": cand, "investigation": inv}, ("problem_authenticity",),
            jev_decide_fn=hooks.get("jev_decide"), branch_id=branch,
        )
        if jev1["status"] != "passed":
            ledger.persist({
                "candidate_id": cid,
                "branch_id": branch,
                "stage": "problem_authenticity",
                "evidence_fingerprint": fingerprint,
                "status": jev1["status"] if jev1["status"] in _NONPASSING else "failed",
            })
            report["candidates"].append({
                "candidate_id": cid, "branch_id": branch, "investigation": inv,
                "problem_authenticity": jev1, "proposal": None,
                "solution_feasibility": None, "evaluate_and_deliver": None,
            })
            continue

        proposals = hooks["propose"](cand, inv)
        if isinstance(proposals, Mapping):
            proposal_branches = [(branch, proposals)]
            single_proposal = True
        elif isinstance(proposals, Sequence) and not isinstance(proposals, (str, bytes, bytearray)):
            proposal_branches = [
                (str(prop.get("branch_id", "main")), prop) for prop in proposals
                if isinstance(prop, Mapping)
            ]
            single_proposal = False
        else:
            raise TypeError("propose must return a proposal mapping or a sequence of mappings")

        adjudicated = []
        for branch_id, proposal in proposal_branches:
            jev2 = adjudicate_with_jev(
                "solution_feasibility", {"candidate": cand, "proposal": proposal}, ("solution_feasibility",),
                jev_decide_fn=hooks.get("jev_decide"), branch_id=branch_id,
            )
            prop_fp = hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()
            if jev2["status"] != "passed":
                ledger.persist({
                    "candidate_id": cid, "branch_id": branch_id, "stage": "solution_feasibility",
                    "evidence_fingerprint": prop_fp,
                    "status": jev2["status"] if jev2["status"] in _NONPASSING else "failed",
                })
            adjudicated.append({"candidate_id": cid, "branch_id": branch_id, "proposal": proposal, "jev2": jev2})

        runnable = ledger.runnable_branches([item for item in adjudicated if item["jev2"]["status"] == "passed"])
        delivered_by_branch = {
            (item["candidate_id"], item["branch_id"]): hooks.get("evaluate_and_deliver", lambda *_: None)(cand, item["proposal"])
            for item in runnable
        }
        if single_proposal:
            branch_id, proposal = proposal_branches[0]
            jev2 = adjudicated[0]["jev2"]
            report["candidates"].append({
                "candidate_id": cid, "branch_id": branch_id, "investigation": inv,
                "problem_authenticity": jev1, "proposal": proposal,
                "solution_feasibility": jev2,
                "evaluate_and_deliver": delivered_by_branch.get((cid, branch_id)),
            })
        else:
            for item in adjudicated:
                key = (cid, item["branch_id"])
                report["candidates"].append({
                    "candidate_id": cid, "branch_id": item["branch_id"], "investigation": inv,
                    "problem_authenticity": jev1, "proposal": item["proposal"],
                    "solution_feasibility": item["jev2"],
                    "evaluate_and_deliver": delivered_by_branch.get(key),
                })
    report["recovery_ledger"] = ledger.all()
    return report
