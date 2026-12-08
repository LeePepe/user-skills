"""Append-only outcome ledger with guarded state transitions."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any, Mapping

DEFAULT_OUTCOME_PATH = Path.home() / ".local/state/skill-retro/hub-outcomes.jsonl"
STATES = (
    "observed", "confirmed", "intervened", "awaiting_exposure", "verified",
    "reverted", "inconclusive", "no_action", "retired",
)
TRANSITIONS = {
    "observed": {"confirmed", "inconclusive", "no_action"},
    "confirmed": {"intervened", "retired"},
    "intervened": {"awaiting_exposure"},
    "awaiting_exposure": {"verified", "reverted", "inconclusive"},
    "no_action": {"retired"},
    "verified": {"retired"},
    "reverted": {"retired"},
    "inconclusive": {"retired"},
    "retired": set(),
}
UNITS = {*(f"ring{i}" for i in range(1, 8)), "info", "ops", "base"}
FINDING_KINDS = {"escape", "rework", "miss", "false_block", "stale_data", "no_op"}
INTERVENTION_KINDS = {"hard_gate", "automation", "conditional_guidance", "adr", "preference_sample", "no_action"}
ROLE_RE = re.compile(r"^(?:ring[1-7]|info|ops|base|L[0-9]|G[0-9])$")
EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{8,}\d)(?!\w)")
ABSOLUTE_PATH_RE = re.compile(r'^(?:/' + 'Users/|/home/|/private/var/|[A-Za-z]:[\\/])')


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _validate_zero_pii(value: Any, label: str) -> None:
    if isinstance(value, str):
        if EMAIL_RE.search(value) or PHONE_RE.search(value) or ABSOLUTE_PATH_RE.search(value):
            raise ValueError(f"{label} contains restricted identifying data")
        lowered = value.lower()
        if any(token in lowered for token in (".internal", ".intranet", ".corp", ".local")):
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
    raw_attribution = _mapping(data.get("attribution", {}), "attribution")
    attribution = {
        key: raw_attribution.get(key)
        for key in ("trigger", "contributing", "detect_gap", "recover_gap", "best_intervention_point")
    }
    for key in ("trigger", "detect_gap", "recover_gap", "best_intervention_point"):
        value = attribution.get(key)
        if value is not None and (not isinstance(value, str) or (value and not ROLE_RE.fullmatch(value.split("/")[0]))):
            raise ValueError(f"attribution.{key} must use a semantic role")
        if key == "recover_gap" and value is None:
            continue
        if value is None:
            raise ValueError(f"attribution.{key} is required")
    if attribution.get("trigger") is None:
        attribution["trigger"] = "base"
    if attribution.get("detect_gap") is None:
        attribution["detect_gap"] = "base"
    if attribution.get("best_intervention_point") is None:
        attribution["best_intervention_point"] = "base"
    contributing = attribution.get("contributing", [])
    if not isinstance(contributing, list) or any(not isinstance(item, str) or not ROLE_RE.fullmatch(item) for item in contributing):
        raise ValueError("attribution.contributing must contain semantic roles")
    intervention = _mapping(data.get("intervention", {}), "intervention")
    if intervention.get("kind") not in INTERVENTION_KINDS:
        raise ValueError("intervention.kind is invalid")
    exposure = _mapping(data.get("exposure", {}), "exposure")
    samples = exposure.get("samples", 0)
    min_samples = exposure.get("min_samples", 5)
    if not isinstance(samples, int) or isinstance(samples, bool) or samples < 0:
        raise ValueError("exposure.samples must be a non-negative integer")
    if not isinstance(min_samples, int) or isinstance(min_samples, bool) or min_samples < 5:
        raise ValueError("exposure.min_samples must be an integer >= 5")
    coverage = _mapping(data.get("coverage", {}), "coverage")
    coverage_status = coverage.get("status", "partial")
    if coverage_status not in {"complete", "partial", "unavailable"}:
        raise ValueError("coverage.status is invalid")
    key = _mapping(data.get("key", {}), "key")
    key = {name: key.get(name) for name in ("goal_id", "spec_sha", "pr", "release", "cohort")}
    for field in ("node_id", "grain", "scope"):
        _require_text(data.get(field), field)
    grain, scope = str(data["grain"]), str(data["scope"])
    if grain not in {"task", "project"} or scope not in {"single_stage", "cross_stage"}:
        raise ValueError("grain or scope is invalid")
    if data.get("verdict_source") not in {"deterministic", "model", "owner"}:
        raise ValueError("verdict_source is invalid")
    if data.get("confidence") not in {"corroborated", "correlated", "mechanism", "controlled"}:
        raise ValueError("confidence is invalid")
    claim = _require_text(finding.get("claim"), "finding.claim", max_length=200)
    cleaned_refs = [_require_text(ref, "finding.evidence_refs item", max_length=500) for ref in refs]
    reason = _require_text(data.get("state_reason"), "state_reason", max_length=300)
    identifier_seed = json.dumps({"unit": unit, "node_id": data["node_id"], "created_at": created, "claim": claim}, sort_keys=True)
    outcome_id = f"oc-{hashlib.sha256(identifier_seed.encode()).hexdigest()[:12]}"
    return {
        "schema_version": "outcome/v1",
        "outcome_id": outcome_id,
        "created_at": created,
        "updated_at": created,
        "unit": unit,
        "node_id": data["node_id"],
        "grain": grain,
        "scope": scope,
        "key": key,
        "finding": {"kind": kind, "claim": claim, "evidence_refs": cleaned_refs},
        "attribution": attribution,
        "verdict_source": data["verdict_source"],
        "confidence": data["confidence"],
        "intervention": {"kind": intervention["kind"], "target_path": intervention.get("target_path")},
        "exposure": {"min_samples": min_samples, "samples": samples, "as_of": exposure.get("as_of")},
        "coverage": {"status": coverage_status, "as_of": coverage.get("as_of"), "reason": coverage.get("reason")},
        "state": "observed",
        "state_reason": reason,
        "pii_scan": "pass",
    }


def _ensure_private_file(path: Path) -> int:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f"refusing symlinked outcome ledger: {path}")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    os.fchmod(fd, 0o600)
    return fd


def _read_latest(path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    latest: dict[str, dict[str, Any]] = {}
    path = path.expanduser()
    if not path.exists():
        return records, latest
    if path.is_symlink():
        raise ValueError(f"refusing symlinked outcome ledger: {path}")
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid outcome ledger JSON at line {number}") from exc
            if not isinstance(row, dict) or row.get("schema_version") != "outcome/v1" or not row.get("outcome_id"):
                raise ValueError(f"invalid outcome ledger row at line {number}")
            records.append(row)
            if str(row.get("state")) in STATES:
                latest[str(row["outcome_id"])] = row
    return records, latest


def append_outcome(raw: Mapping[str, Any], path: Path | None = None) -> dict[str, Any]:
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    row = _clean_record(raw)
    fd = _ensure_private_file(target)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _, latest = _read_latest(target)
        if row["outcome_id"] in latest:
            raise ValueError("outcome_id collision; retry append")
        os.lseek(fd, 0, os.SEEK_END)
        os.write(fd, (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
    finally:
        os.close(fd)
    return row


def advance_outcome(
    outcome_id: str,
    target_state: str,
    *,
    state_reason: str,
    path: Path | None = None,
    owner: bool = False,
    samples: int | None = None,
    min_samples: int | None = None,
    exposure_as_of: str | None = None,
) -> dict[str, Any]:
    if target_state not in STATES:
        raise ValueError(f"unknown state: {target_state}")
    target = (path or DEFAULT_OUTCOME_PATH).expanduser()
    fd = _ensure_private_file(target)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _, latest = _read_latest(target)
        current = latest.get(outcome_id)
        if current is None:
            raise ValueError(f"outcome not found: {outcome_id}")
        old_state = str(current.get("state"))
        allowed = TRANSITIONS.get(old_state, set())
        if target_state not in allowed:
            raise ValueError(f"illegal transition: {old_state} -> {target_state}")
        if target_state == "retired" and not owner:
            raise ValueError("retired transition requires --owner")
        updated = json.loads(json.dumps(current))
        current_min = int((updated.get("exposure") or {}).get("min_samples", 5))
        next_min = current_min if min_samples is None else min_samples
        if not isinstance(next_min, int) or isinstance(next_min, bool) or next_min < max(5, current_min):
            raise ValueError("min_samples may only be raised and cannot be below 5")
        if min_samples is not None and next_min > current_min:
            updated["exposure"]["min_samples"] = next_min
        if samples is not None:
            if not isinstance(samples, int) or isinstance(samples, bool) or samples < 0:
                raise ValueError("samples must be a non-negative integer")
            updated["exposure"]["samples"] = samples
        if target_state == "verified":
            if int(updated["exposure"].get("samples", 0)) < next_min:
                raise ValueError(f"sample lock: exposure.samples must be >= {next_min}")
            if not (exposure_as_of or updated["exposure"].get("as_of")):
                raise ValueError("verified requires a real exposure timestamp")
            if updated.get("coverage", {}).get("status") != "complete":
                raise ValueError("verified requires complete coverage")
        updated["exposure"]["min_samples"] = next_min
        if exposure_as_of is not None:
            _validate_zero_pii(exposure_as_of, "exposure_as_of")
            updated["exposure"]["as_of"] = exposure_as_of
        updated["state"] = target_state
        updated["state_reason"] = _require_text(state_reason, "state_reason", max_length=300)
        updated["updated_at"] = _now()
        updated["transition_actor"] = "owner" if owner else "system"
        validation_record = dict(updated)
        validation_record.pop("outcome_id", None)
        _validate_zero_pii(validation_record, "updated_record")
        os.lseek(fd, 0, os.SEEK_END)
        os.write(fd, (json.dumps(updated, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
    finally:
        os.close(fd)
    return updated


def list_outcomes(path: Path | None = None, *, state: str | None = None) -> list[dict[str, Any]]:
    _, latest = _read_latest(path or DEFAULT_OUTCOME_PATH)
    values = list(latest.values())
    if state:
        values = [row for row in values if row.get("state") == state]
    return sorted(values, key=lambda row: (str(row.get("created_at")), str(row.get("outcome_id"))))


def precheck_exposure(path: Path | None = None) -> dict[str, Any]:
    pending = list_outcomes(path, state="awaiting_exposure")
    as_of = _now()
    if not pending:
        return {"action": "skip", "reason": "no_awaiting_exposure", "as_of": as_of,
                "coverage": {"status": "complete", "as_of": as_of, "reason": "no_awaiting_exposure"}}
    return {"action": "run", "pending": pending, "as_of": as_of,
            "coverage": {"status": "complete", "as_of": as_of, "reason": None}}
