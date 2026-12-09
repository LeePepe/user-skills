"""Deterministic attribution of escaped defects across the Ring5 verification chain."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from . import outcome_ledger

_RING5_STAGES = ("D1", "L1", "L2", "G2", "L3", "R1")
_STAGE_ALIASES = {
    "d1": "D1", "design": "D1", "design_review": "D1", "requirements": "D1",
    "l1": "L1", "lint": "L1", "static": "L1", "static_analysis": "L1",
    "l2": "L2", "unit": "L2", "unit_test": "L2", "unit_tests": "L2",
    "g2": "G2", "integration": "G2", "integration_test": "G2", "integration_tests": "G2",
    "l3": "L3", "acceptance": "L3", "acceptance_test": "L3", "e2e": "L3",
    "r1": "R1", "review": "R1", "code_review": "R1", "pr_review": "R1",
}


def _ring5_stage_value(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    key = value.strip().casefold().replace("-", "_").replace(" ", "_")
    return _STAGE_ALIASES.get(key)


def _ring5_event_map(evidence: Mapping[str, Any]) -> dict[str, Any]:
    raw = evidence.get("stages", evidence.get("checks", {}))
    if isinstance(raw, Mapping):
        return {stage: raw.get(stage, raw.get(stage.casefold())) for stage in _RING5_STAGES if stage in raw or stage.casefold() in raw}
    mapped: dict[str, Any] = {}
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, Mapping):
                continue
            stage = _ring5_stage_value(item.get("stage") or item.get("name") or item.get("check"))
            if stage:
                mapped[stage] = item.get("passed", item.get("result", item.get("status")))
    return mapped


def _ring5_passes(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 0
    if not isinstance(value, str):
        return None
    status = value.strip().casefold()
    if status in {"pass", "passed", "green", "ok", "success", "succeeded", "true", "0"}:
        return True
    if status in {"fail", "failed", "red", "error", "false", "1"}:
        return False
    return None


def classify_ring5_escape(evidence: Mapping[str, Any], *, ledger_path: Path | str | None = None,
                          dry_run: bool = False, goal_id: str | None = None) -> dict[str, Any]:
    """Classify an escape only when ordered stage evidence contains a clear first failing gate."""
    if not isinstance(evidence, Mapping):
        raise ValueError("evidence must be an object")
    events = _ring5_event_map(evidence)
    escaped = bool(evidence.get("escaped", evidence.get("escape", False)))
    complete_stage_evidence = (
        set(events) == set(_RING5_STAGES)
        and all(_ring5_passes(events.get(stage)) is not None for stage in _RING5_STAGES)
    )
    all_green = complete_stage_evidence and all(_ring5_passes(events.get(stage)) is True for stage in _RING5_STAGES)
    explicit = _ring5_stage_value(evidence.get("detect_gap") or evidence.get("failed_stage") or evidence.get("escape_stage"))
    explicit_evidence = evidence.get("events", evidence.get("event_evidence"))
    corroborating_events = _ring5_event_map({"stages": explicit_evidence}) if isinstance(explicit_evidence, (Mapping, list)) else {}
    has_event_evidence = bool(corroborating_events) and (explicit is None or explicit in corroborating_events)
    if not escaped:
        state, reason, detect_gap = "inconclusive", "escape_not_explicitly_observed", None
    elif explicit and has_event_evidence and complete_stage_evidence:
        detect_gap, state, reason = explicit, "observed", f"escape_evidence_identifies_{explicit}"
    elif explicit:
        state, reason, detect_gap = "inconclusive", "explicit_detect_gap_lacks_complete_stage_evidence", None
    elif all_green:
        state, reason, detect_gap = "inconclusive", "all_stages_green_without_counterexample_attribution", None
    elif complete_stage_evidence:
        failed = [stage for stage in _RING5_STAGES if _ring5_passes(events[stage]) is False]
        if failed and all(_ring5_passes(events[stage]) is True for stage in _RING5_STAGES[:_RING5_STAGES.index(failed[0])]):
            detect_gap, state, reason = failed[0], "observed", f"first_failed_stage_{failed[0]}"
        else:
            state, reason, detect_gap = "inconclusive", "stage_evidence_incomplete_or_ambiguous", None
    else:
        state, reason, detect_gap = "inconclusive", "stage_evidence_incomplete_or_ambiguous", None

    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    ref_data = {"stages": events, "escaped": escaped, "detect_gap": detect_gap}
    evidence_hash = hashlib.sha256(json.dumps(ref_data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    private_ref = outcome_ledger.private_reference(evidence_hash, path=Path(ledger_path).expanduser() if ledger_path else None)
    record = {
        "unit": "ring5", "node_id": "E9", "grain": "task", "scope": "cross_stage",
        "key": {"goal_id": goal_id, "spec_sha": None, "pr": None, "release": None, "cohort": None},
        "source_event_id": f"local:ring5-escape-v1:{private_ref.removeprefix('hmac:')}:1",
        "finding": {"kind": "escape", "claim": "Trace the escaped defect to the earliest missed verification stage",
                    "evidence_refs": [private_ref]},
        "attribution": {"trigger": "ring5", "contributing": [], "detect_stage": detect_gap,
                        "recover_gap": None, "best_intervention_point": f"ring5/{detect_gap}" if detect_gap else "ring5"},
        "exposure_policy": {"min_samples": 5},
        "deployment_state": "unchanged", "evaluation_state": "observed",
        "evaluation_state_reason": reason, "deployment_state_reason": "No deployment change recorded",
        "verdict_source": "deterministic", "confidence": "corroborated" if detect_gap else "correlated",
        "intervention": {"kind": "hard_gate", "target_path": None},
        "exposure": {"min_samples": 5, "samples": 0, "as_of": None},
        "coverage": {"status": "partial" if events else "unavailable", "as_of": timestamp,
                     "reason": "ring5_join_keys_not_applicable" if events else "no_stage_evidence"},
        "state_reason": reason,
    }
    outcome_id = None
    if not dry_run:
        stored = outcome_ledger.append_outcome(record, Path(ledger_path).expanduser() if ledger_path else None)
        outcome_id = stored["outcome_id"]
        readback = next((row for row in outcome_ledger.list_outcomes(ledger_path) if row["outcome_id"] == outcome_id), None)
        if readback is None or readback.get("attribution", {}).get("detect_stage") != detect_gap:
            raise ValueError("Ring5 outcome readback did not match detect_stage")
    return {"schema": "ring5-escape/v1", "as_of": timestamp, "unit": "ring5", "finding_kind": "escape",
            "state": state, "state_reason": reason, "attribution": {"detect_gap": detect_gap},
            "coverage": {"status": record["coverage"]["status"], "as_of": timestamp, "reason": record["coverage"]["reason"]},
            "outcome_id": outcome_id, "dry_run": bool(dry_run)}
