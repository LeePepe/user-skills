"""Append-only, version-bound outcome ledger with guarded dual-axis transitions."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
import secrets
from typing import Any, Mapping

from rsi_evolution.state_store import AtomicFlockFileStoreAdapter
from rsi_control.privacy_guard import PrivacyGuard

DEFAULT_OUTCOME_PATH = Path.home() / ".local/state/skill-retro/hub-outcomes.jsonl"
EVALUATION_STATES = ("observed", "confirmed", "intervened", "awaiting_exposure", "preliminary", "verified", "inconclusive", "no_action")
DEPLOYMENT_STATES = ("unchanged", "change_requested", "deployed", "deploy_blocked", "rollback_requested", "rollback_blocked", "reverted")
STATES = (*EVALUATION_STATES, "retired")
TRANSITIONS = {
    "observed": {"confirmed", "inconclusive", "no_action"},
    "confirmed": {"intervened", "inconclusive", "no_action"},
    "intervened": {"awaiting_exposure", "inconclusive"},
    "awaiting_exposure": {"preliminary", "verified", "inconclusive"},
    "preliminary": {"verified", "awaiting_exposure", "inconclusive"},
    "verified": {"awaiting_exposure"}, "inconclusive": {"awaiting_exposure"},
    "no_action": set(), "retired": set(),
}
DEPLOYMENT_TRANSITIONS = {
    "unchanged": {"change_requested"}, "change_requested": {"deployed", "deploy_blocked", "unchanged"},
    "deploy_blocked": {"change_requested", "unchanged"}, "deployed": {"rollback_requested"},
    "rollback_requested": {"reverted", "rollback_blocked"},
    "rollback_blocked": {"rollback_requested", "reverted"}, "reverted": {"change_requested"},
}
DETECT_STAGES = {"D1", "L1", "L2", "G2", "L3", "R1"}
CROSS_AXIS_BLOCKED_DEPLOYMENTS = {"unchanged", "change_requested", "deploy_blocked"}
UNITS = {*(f"ring{i}" for i in range(1, 8)), "info", "ops", "base"}
FINDING_KINDS = {"escape", "rework", "miss", "false_block", "stale_data", "no_op"}
INTERVENTION_KINDS = {"hard_gate", "automation", "conditional_guidance", "adr", "preference_sample", "no_action"}
ROLE_RE = re.compile(r"^(?:ring[1-7]|info|ops|base)$")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{8,}\d)(?!\w)")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _validate_zero_pii(value: Any, label: str) -> None:
    if label.endswith(".outcome_id") and isinstance(value, str) and re.fullmatch(r"oc-[0-9a-f]{12}", value):
        return
    if isinstance(value, str):
        pii_violations = PrivacyGuard(allowed_email_domains=("example.com", "example.org", "example.net")).audit_text(value).violations
        if pii_violations or PHONE_RE.search(value):
            raise ValueError(f"{label} contains restricted identifying data")
        if any(token in value.lower() for token in (".internal", ".intranet", ".corp", ".local")):
            raise ValueError(f"{label} contains a non-public hostname")
    elif isinstance(value, Mapping):
        for key, item in value.items():
            _validate_zero_pii(item, f"{label}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_zero_pii(item, f"{label}[{index}]")


def _require_text(value: Any, label: str, *, max_length: int | None = None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    result = value.strip()
    if max_length is not None and len(result) > max_length:
        raise ValueError(f"{label} exceeds {max_length} characters")
    _validate_zero_pii(result, label)
    return result


def _mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be an object")
    return dict(value)


def _legacy_state(state: str) -> tuple[str, str, str]:
    if state == "retired":
        return "no_action", "unchanged", "retired"
    if state == "reverted":
        return "inconclusive", "reverted", "active"
    if state not in EVALUATION_STATES:
        return "inconclusive", "unchanged", "active"
    return state, "unchanged", "active"


def _normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Read v1 rows through an explicit, loss-aware compatibility projection."""
    data = dict(row)
    if data.get("schema_version") == "outcome/v1" or "evaluation_state" not in data:
        evaluation, deployment_state, disposition = _legacy_state(str(data.get("state", "observed")))
        data["evaluation_state"] = evaluation
        data.setdefault("evaluation_state_reason", data.get("state_reason", "Migrated legacy outcome state"))
        data.setdefault("deployment_state", deployment_state)
        data.setdefault("deployment_state_reason", "Migrated legacy outcome state")
        data.setdefault("disposition", disposition)
    data.setdefault("control_flags", [])
    data.setdefault("scheduling_state", "idle")
    data.setdefault("next_due_at", None)
    data.setdefault("source_event_id", None)
    data.setdefault("intervention_id", (data.get("intervention") or {}).get("intervention_id"))
    data.setdefault("deployment_id", (data.get("deployment") or {}).get("deployment_id"))
    data.setdefault("bundle_id", (data.get("intervention") or {}).get("bundle_id"))
    data.setdefault("members", (data.get("intervention") or {}).get("members", []))
    data.setdefault("consumers", (data.get("intervention") or {}).get("consumers", []))
    data.setdefault("consumer_readback", (data.get("deployment") or {}).get("consumer_readback", []))
    data.setdefault("exposure_policy", {"min_samples": (data.get("exposure") or {}).get("min_samples", 5)})
    exposure = data.get("exposure") if isinstance(data.get("exposure"), Mapping) else {}
    data.setdefault("exposure", {"unique_exposure_ids": [], "samples": 0, "as_of": None, **dict(exposure)})
    attribution = data.get("attribution") if isinstance(data.get("attribution"), Mapping) else {}
    if "detect_stage" not in attribution:
        legacy = attribution.get("detect_gap")
        stage = str(legacy).split("/")[-1] if legacy else None
        data["attribution"] = {**attribution, "detect_stage": stage if stage in DETECT_STAGES else None}
    data.pop("state", None)
    data.pop("state_reason", None)
    data["schema_version"] = "outcome/v2"
    return data


def _outcome_key_coverage(row: Mapping[str, Any]) -> tuple[str, str | None]:
    key = row.get("key", {})
    scenario = key.get("scenario", "engineering")
    fields = key.get("fields", {})
    applicable = set(key.get("not_applicable", []))
    required = {
        "engineering": ("goal_id", "spec_sha", "pr", "merge_or_build_sha", "release", "deployment_id", "cohort"),
        "info_flow": ("profile", "channel", "thread_ref_key", "message_ref_key", "reminder_event_id"),
        "outbound_notice": ("action_instance_id", "draft_id", "send_confirmation_id", "delivery_receipt_id"),
    }.get(scenario, ())
    missing = [field for field in required if field not in applicable and fields.get(field) in (None, "", [], {})]
    if missing:
        return "partial", "missing_join_keys=" + ",".join(missing)
    return "complete", None


def _clean_record(raw: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(raw)
    data.pop("outcome_id", None)
    _validate_zero_pii(data, "record")
    created = _now()
    unit = str(data.get("unit") or "").strip()
    if unit not in UNITS:
        raise ValueError("unit must be a supported ring, info, ops, or base")
    finding = _mapping(data.get("finding"), "finding")
    kind = str(finding.get("kind") or "")
    if kind not in FINDING_KINDS:
        raise ValueError("finding.kind is invalid")
    refs = finding.get("evidence_refs", [])
    if not isinstance(refs, list) or any(not isinstance(item, str) for item in refs):
        raise ValueError("finding.evidence_refs must be a list of strings")
    raw_attr = _mapping(data.get("attribution", {}), "attribution")
    trigger = raw_attr.get("trigger") or unit
    if trigger not in UNITS:
        raise ValueError("attribution.trigger must use a semantic ring role")
    contributing = raw_attr.get("contributing", [])
    if not isinstance(contributing, list) or any(item not in UNITS for item in contributing):
        raise ValueError("attribution.contributing must contain semantic roles")
    detect_stage = raw_attr.get("detect_stage")
    if detect_stage is None and raw_attr.get("detect_gap"):
        possible = str(raw_attr["detect_gap"]).split("/")[-1]
        detect_stage = possible if possible in DETECT_STAGES else None
    if detect_stage is not None and detect_stage not in DETECT_STAGES:
        raise ValueError("attribution.detect_stage must be D1, L1, L2, G2, L3, R1, or null")
    recover_gap = raw_attr.get("recover_gap")
    best = raw_attr.get("best_intervention_point") or unit
    if best not in UNITS and not (isinstance(best, str) and re.fullmatch(r"ring[1-7]/(?:D1|L1|L2|G2|L3|R1)", best)):
        raise ValueError("attribution.best_intervention_point must use a semantic role")
    intervention = _mapping(data.get("intervention", {}), "intervention")
    if intervention.get("kind") not in INTERVENTION_KINDS:
        raise ValueError("intervention.kind is invalid")
    deployment = _mapping(data.get("deployment", {}), "deployment")
    policy = _mapping(data.get("exposure_policy", {}), "exposure_policy")
    exposure = _mapping(data.get("exposure", {}), "exposure")
    minimum = policy.get("min_samples", exposure.get("min_samples", 5))
    if not isinstance(minimum, int) or isinstance(minimum, bool) or minimum < 5:
        raise ValueError("exposure_policy.min_samples must be an integer >= 5")
    policy.setdefault("min_samples", minimum)
    policy.setdefault("required_cohorts", [])
    existing_ids = exposure.get("unique_exposure_ids", [])
    if not isinstance(existing_ids, list) or any(not isinstance(item, str) for item in existing_ids):
        raise ValueError("exposure.unique_exposure_ids must be a list of strings")
    if existing_ids or exposure.get("events") or exposure.get("samples", 0):
        raise ValueError("new outcomes cannot self-report exposure; use record-exposure")
    raw_key = _mapping(data.get("key", {}), "key")
    scenario = raw_key.get("scenario", "info_flow" if unit == "info" else "engineering")
    if scenario not in {"engineering", "info_flow", "outbound_notice"}:
        raise ValueError("key.scenario is invalid")
    key_fields = raw_key.get("fields")
    if key_fields is None:
        key_fields = {name: value for name, value in raw_key.items() if name not in {"scenario", "not_applicable"}}
    if not isinstance(key_fields, Mapping):
        raise ValueError("key.fields must be an object")
    not_applicable = raw_key.get("not_applicable", [])
    if not isinstance(not_applicable, list) or any(not isinstance(item, str) for item in not_applicable):
        raise ValueError("key.not_applicable must be a list of strings")
    key = {"scenario": scenario, "fields": dict(key_fields), "not_applicable": not_applicable}
    for field in ("node_id", "grain", "scope"):
        _require_text(data.get(field), field)
    if data["grain"] not in {"task", "project"} or data["scope"] not in {"single_stage", "cross_stage"}:
        raise ValueError("grain or scope is invalid")
    if data.get("verdict_source") not in {"deterministic", "model", "owner"}:
        raise ValueError("verdict_source is invalid")
    if data.get("confidence") not in {"corroborated", "correlated", "mechanism", "controlled"}:
        raise ValueError("confidence is invalid")
    claim = _require_text(finding.get("claim"), "finding.claim", max_length=200)
    cleaned_refs = [_require_text(ref, "finding.evidence_refs item", max_length=500) for ref in refs]
    reason = _require_text(data.get("state_reason", data.get("evaluation_state_reason")), "state_reason", max_length=300)
    provided_source_id = data.get("source_event_id")
    if provided_source_id is not None:
        provided_source_id = _require_text(provided_source_id, "source_event_id", max_length=500)
        parts = provided_source_id.split(":")
        if len(parts) != 4 or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", parts[0]) or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", parts[1]) or not re.fullmatch(r"[A-Za-z0-9._-]{1,160}", parts[2]) or not parts[3].isdigit() or int(parts[3]) < 1:
            raise ValueError("source_event_id must be profile:detector_version:source_event_key:episode")
    intervention_id = intervention.get("intervention_id", data.get("intervention_id"))
    deployment_id = deployment.get("deployment_id", data.get("deployment_id"))
    bundle_id = intervention.get("bundle_id", data.get("bundle_id"))
    members = intervention.get("members", data.get("members", []))
    consumers = intervention.get("consumers", data.get("consumers", []))
    for label, value in (("intervention_id", intervention_id), ("deployment_id", deployment_id), ("bundle_id", bundle_id)):
        if value is not None:
            _require_text(value, label, max_length=200)
    if not isinstance(members, list) or not isinstance(consumers, list):
        raise ValueError("members and consumers must be lists")
    requested_evaluation = data.get("evaluation_state", "observed")
    requested_deployment = data.get("deployment_state", "unchanged")
    requested_disposition = data.get("disposition", "active")
    if requested_evaluation != "observed":
        raise ValueError("append_outcome must start with evaluation_state=observed")
    if requested_deployment != "unchanged":
        raise ValueError("append_outcome must start with deployment_state=unchanged")
    if requested_disposition != "active":
        raise ValueError("append_outcome must start with disposition=active")
    if requested_evaluation not in EVALUATION_STATES or requested_deployment not in DEPLOYMENT_STATES:
        raise ValueError("invalid evaluation_state or deployment_state")
    evaluation_state = "observed"
    deployment_state = "unchanged"
    control_flags = data.get("control_flags", [])
    if not isinstance(control_flags, list) or any(flag not in {"review_required", "blocked_stale"} for flag in control_flags):
        raise ValueError("control_flags contains an unsupported flag")
    scheduling_state = data.get("scheduling_state", "idle")
    if scheduling_state not in {"idle", "wait_for_evidence"}:
        raise ValueError("scheduling_state is invalid")
    disposition = "active"
    initial_coverage = _mapping(data.get("coverage", {}), "coverage")
    if initial_coverage.get("status") not in {"complete", "partial", "unavailable"}:
        raise ValueError("coverage.status is invalid")
    derived_status, derived_reason = _outcome_key_coverage({"key": key})
    if derived_status != "complete":
        initial_coverage = {**initial_coverage, "status": derived_status, "reason": derived_reason}
    identifier_seed = json.dumps({"unit": unit, "node_id": data["node_id"], "created_at": created, "claim": claim, "source_event_id": provided_source_id}, sort_keys=True)
    identifier = f"oc-{hashlib.sha256(identifier_seed.encode()).hexdigest()[:12]}"
    return {
        "schema_version": "outcome/v2", "outcome_id": identifier, "source_event_id": provided_source_id,
        "created_at": created, "updated_at": created, "unit": unit, "node_id": data["node_id"],
        "grain": data["grain"], "scope": data["scope"], "key": key,
        "finding": {"kind": kind, "claim": claim, "evidence_refs": cleaned_refs},
        "attribution": {"trigger": trigger, "contributing": contributing, "detect_stage": detect_stage,
                        "recover_gap": recover_gap, "best_intervention_point": best},
        "verdict_source": data["verdict_source"], "confidence": data["confidence"],
        "intervention": {"intervention_id": intervention_id, "bundle_id": bundle_id,
                         "kind": intervention["kind"], "members": members, "consumers": consumers},
        "deployment": {"deployment_id": deployment_id, "activated_at": deployment.get("activated_at"),
                       "deactivated_at": deployment.get("deactivated_at"), "version": deployment.get("version"),
                       "previous_version": deployment.get("previous_version"),
                       "consumer_readback": deployment.get("consumer_readback", [])},
        "intervention_id": intervention_id, "deployment_id": deployment_id, "bundle_id": bundle_id,
        "members": members, "consumers": consumers, "consumer_readback": deployment.get("consumer_readback", []),
        "exposure_policy": policy,
        "exposure": {"unique_exposure_ids": existing_ids, "samples": len(existing_ids), "as_of": exposure.get("as_of"), "events": exposure.get("events", [])},
        "coverage": {"status": initial_coverage.get("status", "partial"),
                     "as_of": initial_coverage.get("as_of"), "reason": initial_coverage.get("reason")},
        "evaluation_state": evaluation_state, "evaluation_state_reason": reason,
        "deployment_state": deployment_state, "deployment_state_reason": data.get("deployment_state_reason", "No deployment change recorded"),
        "disposition": disposition, "control_flags": control_flags,
        "scheduling_state": scheduling_state, "next_due_at": data.get("next_due_at"),
        "pii_scan": "pass",
    }


def _ensure_private_file(path: Path) -> int:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("refusing symlinked outcome ledger")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.fchmod(fd, 0o600)
    return fd


def _read_latest(path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    latest: dict[str, dict[str, Any]] = {}
    path = path.expanduser()
    if not path.exists():
        return records, latest
    if path.is_symlink():
        raise ValueError("refusing symlinked outcome ledger")
    raw = path.read_bytes()
    lines = raw.splitlines(keepends=True)
    for index, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            if index == len(lines) and not line.endswith((b"\n", b"\r")):
                warnings.warn("isolated truncated outcome ledger tail; rebuild from complete records", RuntimeWarning)
                break
            raise ValueError(f"invalid outcome ledger JSON at line {index}") from exc
        if not isinstance(row, dict) or row.get("schema_version") not in {"outcome/v1", "outcome/v2"} or not row.get("outcome_id"):
            raise ValueError(f"invalid outcome ledger row at line {index}")
        normalized = _normalize_row(row)
        records.append(normalized)
        if normalized.get("evaluation_state") in EVALUATION_STATES:
            latest[str(row["outcome_id"])] = normalized
    return records, latest


def _outcome_isolate_truncated_tail(path: Path, fd: int) -> None:
    raw = path.read_bytes()
    if not raw or raw.endswith(b"\n"):
        return
    split = raw.rfind(b"\n") + 1
    tail = raw[split:]
    try:
        json.loads(tail)
        os.lseek(fd, 0, os.SEEK_END)
        os.write(fd, b"\n")
        os.fsync(fd)
        return
    except (json.JSONDecodeError, UnicodeDecodeError):
        pass
    quarantine = path.with_name(path.name + ".tail-quarantine")
    if quarantine.is_symlink():
        raise ValueError("refusing symlinked outcome tail quarantine")
    qfd = os.open(quarantine, os.O_CREAT | os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(qfd, 0o600)
        os.write(qfd, tail + b"\n")
    finally:
        os.close(qfd)
    os.ftruncate(fd, split)
    os.fsync(fd)
    warnings.warn("isolated truncated outcome ledger tail to private quarantine", RuntimeWarning)


def _write_snapshot(fd: int, row: Mapping[str, Any], path: Path) -> None:
    os.lseek(fd, 0, os.SEEK_END)
    os.write(fd, (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
    os.fsync(fd)
    _write_index(path, row)


def _write_index(path: Path, row: Mapping[str, Any] | None = None) -> None:
    _, latest = _read_latest(path)
    payload = {"schema": "outcome-index/v1", "as_of": _now(), "outcomes": latest}
    target = path.with_name(path.name + ".index.json")
    if target.is_symlink():
        raise ValueError("refusing symlinked outcome index")
    fd = os.open(target, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def append_outcome(raw: Mapping[str, Any], path: Path | None = None) -> dict[str, Any]:
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    row = _clean_record(raw)
    fd = _ensure_private_file(target)
    lock = AtomicFlockFileStoreAdapter.file_lock(target)
    lock.__enter__()
    try:
        _outcome_isolate_truncated_tail(target, fd)
        _, latest = _read_latest(target)
        source_id = row.get("source_event_id")
        if source_id:
            prior = next((item for item in latest.values() if item.get("source_event_id") == source_id), None)
            if prior is not None:
                return prior
        if row["outcome_id"] in latest:
            raise ValueError("outcome_id collision; retry append")
        _write_snapshot(fd, row, target)
    finally:
        lock.__exit__(None, None, None)
        os.close(fd)
    return row


def _append_update(outcome_id: str, updated: dict[str, Any], target: Path, fd: int) -> dict[str, Any]:
    _, latest = _read_latest(target)
    prior = latest.get(outcome_id, {})
    merged = json.loads(json.dumps(prior))
    merged.update(updated)
    updated = merged
    updated["updated_at"] = _now()
    _validate_zero_pii(updated, "updated_record")
    _write_snapshot(fd, updated, target)
    return updated


def advance_outcome(outcome_id: str, target_state: str, *, state_reason: str, path: Path | None = None,
                    owner: bool = False, samples: int | None = None, min_samples: int | None = None,
                    exposure_as_of: str | None = None) -> dict[str, Any]:
    """Advance the evaluation axis; legacy ``retired`` is an explicit disposition update."""
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    fd = _ensure_private_file(target)
    lock = AtomicFlockFileStoreAdapter.file_lock(target)
    lock.__enter__()
    try:
        _outcome_isolate_truncated_tail(target, fd)
        _, latest = _read_latest(target)
        current = latest.get(outcome_id)
        if current is None:
            raise ValueError(f"outcome not found: {outcome_id}")
        updated = json.loads(json.dumps(current))
        if target_state == "retired":
            if not owner:
                raise ValueError("retired transition requires --owner")
            updated["disposition"] = "retired"
            updated["evaluation_state_reason"] = _require_text(state_reason, "state_reason", max_length=300)
            result = _append_update(outcome_id, updated, target, fd)
            result["state"] = "retired"
            return result
        if target_state == "reverted":
            target_state = "inconclusive"
            state_reason = f"Legacy reverted disposition: {state_reason}"
        if target_state not in EVALUATION_STATES:
            raise ValueError(f"unknown evaluation state: {target_state}")
        old = updated["evaluation_state"]
        if target_state in {"awaiting_exposure", "preliminary", "verified"} and updated["deployment_state"] in CROSS_AXIS_BLOCKED_DEPLOYMENTS:
            raise ValueError("cross-axis guard: exposure evaluation requires an active deployment")
        if target_state not in TRANSITIONS.get(old, set()):
            raise ValueError(f"illegal transition: {old} -> {target_state}")
        exposure = updated["exposure"]
        policy = updated["exposure_policy"]
        minimum = int(policy.get("min_samples", 5))
        if min_samples is not None:
            if not isinstance(min_samples, int) or isinstance(min_samples, bool) or min_samples < minimum:
                raise ValueError("min_samples may only be raised")
            policy["min_samples"] = minimum = min_samples
        if samples is not None:
            raise ValueError("samples are derived from record-exposure and cannot be set directly")
        if target_state in {"preliminary", "verified"} and len(exposure.get("unique_exposure_ids", [])) < minimum:
            raise ValueError(f"sample lock: at least {minimum} unique exposures required")
        if target_state == "verified" and not _maturity_satisfied(updated):
            raise ValueError("maturity lock: exposure policy has not matured")
        if target_state == "verified" and updated["coverage"].get("status") != "complete":
            raise ValueError("verified requires complete coverage")
        if exposure_as_of:
            _validate_zero_pii(exposure_as_of, "exposure_as_of")
            exposure["as_of"] = exposure_as_of
        updated["evaluation_state"] = target_state
        updated["evaluation_state_reason"] = _require_text(state_reason, "state_reason", max_length=300)
        deadline = _parse_time(policy.get("trial_deadline"))
        now = datetime.now(timezone.utc)
        if target_state == "inconclusive" and deadline and now >= deadline and updated["deployment_state"] == "deployed":
            updated["deployment_state"] = "rollback_requested"
            updated["deployment_state_reason"] = "Trial deadline reached without conclusive evidence"
        result = _append_update(outcome_id, updated, target, fd)
        result["state"] = result["evaluation_state"]
        return result
    finally:
        lock.__exit__(None, None, None)
        os.close(fd)


def _maturity_satisfied(row: Mapping[str, Any]) -> bool:
    policy = row.get("exposure_policy", {})
    exposure = row.get("exposure", {})
    rule = policy.get("maturity_rule")
    if not rule:
        return False
    if isinstance(rule, Mapping):
        window_days = rule.get("observation_window_days", policy.get("observation_window_days"))
        required_cohorts = rule.get("required_cohorts", policy.get("required_cohorts", []))
    else:
        window_days = policy.get("observation_window_days")
        required_cohorts = policy.get("required_cohorts", [])
    events = exposure.get("events", [])
    if not events or (window_days is None and not required_cohorts):
        return False
    if required_cohorts:
        seen = {event.get("cohort") for event in events}
        if not set(required_cohorts).issubset(seen):
            return False
    if window_days is not None:
        first = min((_parse_time(item.get("event_at")) for item in events if _parse_time(item.get("event_at"))), default=None)
        if first is None or datetime.now(timezone.utc) < first + timedelta(days=float(window_days)):
            return False
    return True


def advance_deployment(outcome_id: str, target_state: str, *, state_reason: str, path: Path | None = None,
                       deployment_id: str | None = None, intervention_id: str | None = None,
                       activated_at: str | None = None, deactivated_at: str | None = None,
                       version: str | None = None, consumer_readback: list[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    if target_state not in DEPLOYMENT_STATES:
        raise ValueError(f"unknown deployment state: {target_state}")
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    fd = _ensure_private_file(target)
    lock = AtomicFlockFileStoreAdapter.file_lock(target)
    lock.__enter__()
    try:
        _outcome_isolate_truncated_tail(target, fd)
        _, latest = _read_latest(target)
        current = latest.get(outcome_id)
        if current is None:
            raise ValueError(f"outcome not found: {outcome_id}")
        updated = json.loads(json.dumps(current))
        old = updated["deployment_state"]
        if target_state not in DEPLOYMENT_TRANSITIONS.get(old, set()):
            raise ValueError(f"illegal deployment transition: {old} -> {target_state}")
        if target_state == "deployed":
            actual_deployment = deployment_id or updated.get("deployment_id")
            actual_intervention = intervention_id or updated.get("intervention_id")
            if not actual_deployment or not actual_intervention or not activated_at or not version:
                raise ValueError("deployed requires deployment_id, intervention_id, activated_at, and version")
            if updated.get("deployment_id") and updated["deployment_id"] != actual_deployment:
                raise ValueError("deployment_id is immutable; create a new outcome for a new deployment")
            if updated.get("intervention_id") and updated["intervention_id"] != actual_intervention:
                raise ValueError("intervention_id is immutable")
            if not _parse_time(activated_at):
                raise ValueError("activated_at must be an ISO-8601 timestamp")
            updated["deployment_id"] = actual_deployment
            updated["intervention_id"] = actual_intervention
            updated["deployment"]["deployment_id"] = actual_deployment
            updated["deployment"]["activated_at"] = activated_at
            updated["deployment"]["deactivated_at"] = None
            updated["deployment"]["version"] = version
            updated["intervention"]["intervention_id"] = actual_intervention
        if target_state == "reverted":
            readbacks = consumer_readback if consumer_readback is not None else updated.get("consumer_readback", [])
            consumers = set(updated.get("consumers", []))
            old_version = updated.get("deployment", {}).get("previous_version") or updated.get("exposure_policy", {}).get("control_version")
            if not consumers or not old_version:
                raise ValueError("reverted requires declared consumers and a control_version")
            acknowledged = {item.get("consumer") for item in readbacks if isinstance(item, Mapping) and item.get("version") == old_version}
            if not consumers.issubset(acknowledged):
                raise ValueError("reverted requires every target consumer to read back the control version")
            updated["consumer_readback"] = list(readbacks)
            updated["deployment"]["consumer_readback"] = list(readbacks)
            updated["deployment"]["deactivated_at"] = deactivated_at or _now()
        updated["deployment_state"] = target_state
        updated["deployment_state_reason"] = _require_text(state_reason, "state_reason", max_length=300)
        return _append_update(outcome_id, updated, target, fd)
    finally:
        lock.__exit__(None, None, None)
        os.close(fd)


def record_exposure(outcome_id: str, exposure: Mapping[str, Any] | None = None, *, path: Path | None = None,
                    exposure_id: str | None = None, intervention_id: str | None = None,
                    deployment_id: str | None = None, consumer_version: str | None = None,
                    event_at: str | None = None, cohort: str | None = None) -> dict[str, Any]:
    item = dict(exposure or {})
    item.update({key: value for key, value in {"exposure_id": exposure_id, "intervention_id": intervention_id,
              "deployment_id": deployment_id, "consumer_version": consumer_version, "event_at": event_at,
              "cohort": cohort}.items() if value is not None})
    required = ("exposure_id", "intervention_id", "deployment_id", "consumer_version", "event_at")
    for name in required:
        _require_text(item.get(name), f"exposure.{name}", max_length=300)
    timestamp = _parse_time(item["event_at"])
    if timestamp is None:
        raise ValueError("exposure.event_at must be an ISO-8601 timestamp")
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    fd = _ensure_private_file(target)
    lock = AtomicFlockFileStoreAdapter.file_lock(target)
    lock.__enter__()
    try:
        _outcome_isolate_truncated_tail(target, fd)
        _, latest = _read_latest(target)
        current = latest.get(outcome_id)
        if current is None:
            raise ValueError(f"outcome not found: {outcome_id}")
        updated = json.loads(json.dumps(current))
        if updated["deployment_state"] not in {"deployed", "reverted"}:
            raise ValueError("exposure requires a deployed or recently reverted candidate")
        if item["intervention_id"] != updated.get("intervention_id") or item["deployment_id"] != updated.get("deployment_id"):
            raise ValueError("exposure version binding does not match the candidate deployment")
        deployment = updated["deployment"]
        start, end = _parse_time(deployment.get("activated_at")), _parse_time(deployment.get("deactivated_at"))
        expected_version = deployment.get("version")
        if start is None or timestamp < start or (end is not None and timestamp > end):
            raise ValueError("exposure event_at is outside the deployment interval")
        if updated["deployment_state"] == "reverted" and end is None:
            raise ValueError("reverted candidate has no closed deployment interval")
        if item["consumer_version"] != expected_version:
            raise ValueError("exposure consumer_version does not match the deployed candidate")
        exposures = updated["exposure"]
        prior = next((event for event in exposures.get("events", []) if event.get("exposure_id") == item["exposure_id"]), None)
        normalized = {name: item.get(name) for name in (*required, "cohort")}
        if prior:
            if prior != normalized:
                raise ValueError("exposure_id already exists with conflicting event data")
            return updated
        exposures.setdefault("events", []).append(normalized)
        ids = list(dict.fromkeys([*exposures.get("unique_exposure_ids", []), item["exposure_id"]]))
        exposures["unique_exposure_ids"] = ids
        exposures["samples"] = len(ids)
        exposures["as_of"] = item["event_at"]
        threshold = int(updated["exposure_policy"].get("min_samples", 5))
        state = updated["evaluation_state"]
        if len(ids) >= threshold and state == "awaiting_exposure":
            updated["evaluation_state"] = "preliminary"
            updated["evaluation_state_reason"] = "Minimum unique exposure threshold reached; awaiting maturity policy"
        elif state in {"inconclusive", "verified"}:
            updated["evaluation_state"] = "awaiting_exposure"
            updated["evaluation_state_reason"] = "New version-bound exposure reopened evaluation"
        if (len(ids) >= threshold and updated["coverage"].get("status") == "complete"
                and _maturity_satisfied(updated)):
            updated["evaluation_state"] = "verified"
            updated["evaluation_state_reason"] = "Registered exposure maturity policy satisfied"
        return _append_update(outcome_id, updated, target, fd)
    finally:
        lock.__exit__(None, None, None)
        os.close(fd)


def attach_evidence(outcome_id: str, evidence: Mapping[str, Any], *, path: Path | None = None) -> dict[str, Any]:
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    fd = _ensure_private_file(target)
    lock = AtomicFlockFileStoreAdapter.file_lock(target)
    lock.__enter__()
    try:
        _outcome_isolate_truncated_tail(target, fd)
        _, latest = _read_latest(target)
        current = latest.get(outcome_id)
        if current is None:
            raise ValueError(f"outcome not found: {outcome_id}")
        updated = json.loads(json.dumps(current))
        _validate_zero_pii(evidence, "evidence")
        if isinstance(evidence.get("key"), Mapping):
            incoming_key = evidence["key"]
            if "fields" in incoming_key or "scenario" in incoming_key or "not_applicable" in incoming_key:
                for name in ("scenario", "not_applicable"):
                    if name in incoming_key:
                        if name == "scenario" and updated["key"].get(name) != incoming_key[name]:
                            raise ValueError("key.scenario is immutable")
                        updated["key"][name] = incoming_key[name]
                additions = incoming_key.get("fields", {})
            else:
                additions = incoming_key
            if not isinstance(additions, Mapping):
                raise ValueError("key.fields must be an object")
            for field, value in additions.items():
                current_value = updated["key"]["fields"].get(field)
                if current_value not in (None, "", [], {}) and current_value != value:
                    raise ValueError(f"key.fields.{field} is already bound and cannot be replaced")
                updated["key"]["fields"][field] = value
        if isinstance(evidence.get("coverage"), Mapping):
            supplied_coverage = evidence["coverage"]
            if supplied_coverage.get("status") == "unavailable":
                updated["coverage"].update(supplied_coverage)
            elif "as_of" in supplied_coverage:
                updated["coverage"]["as_of"] = supplied_coverage["as_of"]
        derived_status, derived_reason = _outcome_key_coverage(updated)
        if updated["coverage"].get("status") != "unavailable":
            updated["coverage"]["status"] = derived_status
            updated["coverage"]["reason"] = derived_reason
        if isinstance(evidence.get("deployment"), Mapping):
            raise ValueError("deployment metadata must be changed through advance_deployment")
        if isinstance(evidence.get("exposure_policy"), Mapping):
            raise ValueError("exposure_policy is immutable after outcome creation")
        finding = updated["finding"]
        refs = evidence.get("evidence_refs", [])
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise ValueError("evidence_refs must be a list of strings")
        finding["evidence_refs"] = list(dict.fromkeys([*finding.get("evidence_refs", []), *refs]))
        for field in ("intervention_id", "deployment_id", "bundle_id"):
            value = evidence.get(field)
            if value is not None and updated.get(field) not in {None, value}:
                raise ValueError(f"{field} is immutable")
            if value is not None:
                updated[field] = value
        if updated["coverage"].get("status") == "complete" and updated["evaluation_state"] in {"inconclusive", "observed"}:
            updated["evaluation_state"] = "confirmed" if updated["finding"].get("evidence_refs") else "observed"
            updated["evaluation_state_reason"] = "Late evidence attached; coverage recomputed"
        return _append_update(outcome_id, updated, target, fd)
    finally:
        lock.__exit__(None, None, None)
        os.close(fd)


def list_outcomes(path: Path | None = None, *, state: str | None = None,
                  evaluation_state: str | None = None, deployment_state: str | None = None) -> list[dict[str, Any]]:
    _, latest = _read_latest(path or DEFAULT_OUTCOME_PATH)
    values = list(latest.values())
    wanted = evaluation_state or state
    if wanted:
        if wanted == "retired":
            values = [row for row in values if row.get("disposition") == "retired"]
        else:
            values = [row for row in values if row.get("evaluation_state") == wanted]
    if deployment_state:
        values = [row for row in values if row.get("deployment_state") == deployment_state]
    return sorted(values, key=lambda row: (str(row.get("created_at")), str(row.get("outcome_id"))))


def rebuild_index(path: Path | None = None) -> dict[str, Any]:
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    _, latest = _read_latest(target)
    payload = {"schema": "outcome-index/v1", "as_of": _now(), "outcomes": latest}
    index_path = target.with_name(target.name + ".index.json")
    if index_path.is_symlink():
        raise ValueError("refusing symlinked outcome index")
    fd = os.open(index_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    finally:
        os.close(fd)
    return {"schema": payload["schema"], "outcome_count": len(latest), "status": "rebuilt"}


def private_reference(value: str, *, profile: str = "default", path: Path | None = None) -> str:
    """Return a stable per-profile keyed reference; raw event identifiers never leave local storage."""
    if not isinstance(value, str) or not value:
        raise ValueError("reference value must be non-empty")
    root = (path or DEFAULT_OUTCOME_PATH).expanduser().parent
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", profile):
        raise ValueError("profile must be a short semantic identifier")
    key_path = root / f".{profile}-reference.key"
    if key_path.is_symlink():
        raise ValueError("refusing symlinked reference key")
    try:
        fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.write(fd, secrets.token_bytes(32))
        finally:
            os.close(fd)
    except FileExistsError:
        pass
    fd = os.open(key_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fchmod(fd, 0o600)
        key = os.read(fd, 64)
    finally:
        os.close(fd)
    if len(key) < 32:
        raise ValueError("invalid private reference key")
    return "hmac:" + hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def precheck_exposure(path: Path | None = None) -> dict[str, Any]:
    pending = list_outcomes(path, evaluation_state="awaiting_exposure")
    as_of = _now()
    if not pending:
        return {"action": "skip", "reason": "no_awaiting_exposure", "as_of": as_of,
                "coverage": {"status": "complete", "as_of": as_of, "reason": "no_awaiting_exposure"}}
    return {"action": "run", "pending_count": len(pending), "as_of": as_of,
            "coverage": {"status": "complete", "as_of": as_of, "reason": None}}
