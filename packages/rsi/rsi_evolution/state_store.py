"""Canonical StateStore seam with file, SQLite, and in-memory adapters."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
from typing import Any, Protocol
from uuid import uuid4

from rsi_control.spec_validator import Draft202012SchemaValidator
from rsi_warehouse.store import SQLiteWALStore, utc_ms_to_cst_date
from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import DraftPromotionError, PrivacyGuard, PrivacyViolationError

from .models import CandidateRecord, OutcomeEvent, OutcomeLedgerEntry, TrialPolicySnapshot


class StateStore(Protocol):
    def save_candidate(self, candidate: CandidateRecord) -> CandidateRecord: ...
    def get_candidate(self, candidate_id: str) -> CandidateRecord | None: ...
    def list_candidates(self, *, status: str | None = None, privacy_tier: str | None = None) -> tuple[CandidateRecord, ...]: ...
    def preview_pending_candidates(self, *, owner_cycle: str, limit: int = 5, now_utc_ms: int | None = None, recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(), extra_candidates: tuple[CandidateRecord, ...] = ()) -> tuple[CandidateRecord, ...]: ...
    def plan_daily_relay_lanes(self, *, limit: int = 5, now_utc_ms: int | None = None, recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(), extra_candidates: tuple[CandidateRecord, ...] = ()) -> dict[str, tuple[CandidateRecord, ...]]: ...
    def claim_candidate_handoff_batch(self, batch_id: str, owner_cycle: str, candidate_ids: tuple[str, ...] | list[str], *, now_utc_ms: int, lease_duration_ms: int = 300_000, recoverable_candidate_ids: set[str] | frozenset[str] = frozenset()) -> Mapping[str, Any]: ...
    def record_relay_updates(self, candidate_ids: tuple[str, ...] | list[str], *, status_by_candidate: Mapping[str, str], now_utc_ms: int, batch_id: str | None = None, outcome_by_candidate: Mapping[str, str] | None = None, fingerprint_by_candidate: Mapping[str, str] | None = None, recovery_by_candidate: Mapping[str, str] | None = None, baseline_candidate_ids: frozenset[str] = frozenset(), deferred_candidate_ids: frozenset[str] = frozenset()) -> None: ...
    def list_relays(self) -> tuple[Mapping[str, Any], ...]: ...
    def load_evidence_bundle(self, bundle_id: str, *, privacy_tier: str, scope_id: str, guard: PrivacyGuard, resolver: Any) -> EvidenceBundle | None: ...
    def confirm_candidate_handoff_batch(self, batch_id: str, *, now_utc_ms: int | None = None) -> Mapping[str, Any]: ...
    def release_candidate_handoff_batch(self, batch_id: str) -> Mapping[str, Any]: ...
    def recover_candidate_handoff_claims(self, *, now_utc_ms: int) -> tuple[str, ...]: ...
    def candidate_handoff_cycles(self, candidate_id: str) -> tuple[str, ...]: ...
    def candidate_l1_source_batch(self, candidate_id: str) -> str | None: ...
    def save_outcome(self, entry: OutcomeLedgerEntry) -> OutcomeLedgerEntry: ...
    def get_outcome(self, outcome_id: str) -> OutcomeLedgerEntry | None: ...
    def list_outcomes(self, *, evaluation_state: str | None = None, deployment_state: str | None = None) -> tuple[OutcomeLedgerEntry, ...]: ...
    def append_outcome_event(self, outcome_id: str, event: OutcomeEvent, *, new_evaluation_state: str | None = None, new_deployment_state: str | None = None) -> OutcomeLedgerEntry: ...
    def record_verification_exposure(self, outcome_id: str, exposure_id: str) -> OutcomeLedgerEntry: ...


def _copy_candidate(candidate: CandidateRecord) -> CandidateRecord:
    return CandidateRecord.from_wire_dict(candidate.to_wire_dict())


def _copy_outcome(entry: OutcomeLedgerEntry) -> OutcomeLedgerEntry:
    return OutcomeLedgerEntry.from_wire_dict(entry.to_wire_dict())


_HANDOFF_CYCLES = ("fast_heal", "daily", "weekly", "monthly")
_UNRESOLVED_CANDIDATE_STATUSES = frozenset(
    {"discovered", "draft_evidence", "incomplete_evidence", "pending_eval"}
)
_CONFIDENCE_PRIORITY = {"unverified": 0, "low": 1, "medium": 2, "high": 3}
_DAY_MS = 24 * 60 * 60 * 1000


def _new_handoff_state() -> dict[str, Any]:
    return {"batches": {}, "claims": {}, "confirmed": [], "relays": {}, "nativeCycles": {}}


_RELAY_STATUSES = frozenset({"pending", "deferred", "waiting_new_evidence", "resolved", "closed"})
_L1_RELAY_STATUSES = frozenset({"incomplete_evidence", "pending_eval"})


def _track_native_cycle(candidate: CandidateRecord, state: dict[str, Any]) -> None:
    if candidate.status == "discovered" and candidate.owner_cycle != "fast_heal":
        state["nativeCycles"].setdefault(candidate.candidate_id, candidate.owner_cycle)


def _is_known_l1_relay_candidate(
    candidate: CandidateRecord, state: Mapping[str, Any], *, now_utc_ms: int | None = None,
) -> bool:
    if candidate.owner_cycle != "daily" or candidate.origin_source == "manual":
        return False
    cid = candidate.candidate_id
    batches = state["batches"]
    claimed = batches.get(state["claims"].get(cid), {})
    if claimed.get("ownerCycle") == "fast_heal" and claimed.get("status") == "claimed":
        if now_utc_ms is None or _lease_active(claimed, now_utc_ms):
            return False
    record = state["relays"].get(cid, {})
    if record.get("fromCycle") == "fast_heal":
        return True
    confirmed_cycles = {entry.get("ownerCycle") for entry in state["confirmed"]
                        if isinstance(entry, Mapping) and entry.get("candidateId") == cid}
    if "fast_heal" in confirmed_cycles:
        return True
    native_daily = (
        state["nativeCycles"].get(cid) == "daily"
        or "daily" in confirmed_cycles
        or candidate.origin_source in {"manual", "slow_semantic", "skillopt_mine"}
    )
    for batch in batches.values():
        if cid not in batch.get("candidateIds", ()):
            continue
        if batch.get("ownerCycle") == "fast_heal" and (
            batch.get("status") == "released"
            or (now_utc_ms is not None and batch.get("status") == "claimed" and not _lease_active(batch, now_utc_ms))
        ):
            return True
        native_daily |= batch.get("ownerCycle") == "daily"
    return (not native_daily and candidate.status in _L1_RELAY_STATUSES
            and candidate.next_action == "escalate_l2_daily")


def _is_l1_relay_candidate(candidate: CandidateRecord, state: Mapping[str, Any], *, now_utc_ms: int) -> bool:
    return (_is_known_l1_relay_candidate(candidate, state, now_utc_ms=now_utc_ms)
            and candidate.status in _L1_RELAY_STATUSES and candidate.next_action != "close_unprovable")


def _relay_record(candidate: CandidateRecord, *, now_utc_ms: int, status: str = "pending") -> dict[str, Any]:
    return {
        "candidateId": candidate.candidate_id,
        "dedupKey": _candidate_dedup_key(candidate),
        "fromCycle": "fast_heal",
        "toCycle": "daily",
        "sourceBatchId": None,
        "originSource": candidate.origin_source,
        "privacyTier": candidate.privacy_tier,
        "scopeId": candidate.scope_id,
        "evidenceGaps": list(candidate.evidence_gaps),
        "nextAction": candidate.next_action,
        "transferredAtUtcMs": now_utc_ms,
        "status": status,
        "lastProcessedAtUtcMs": None,
        "lastProcessedBatchId": None,
        "lastOutcome": None,
        "lastEvidenceFingerprint": None,
        "recoveryCondition": "new_same_scope_verified_evidence",
    }


def _copy_handoff_value(value: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(value, sort_keys=True))


def _candidate_dedup_key(candidate: CandidateRecord) -> str:
    return candidate.handoff_dedup_key or candidate.candidate_id


def _handoff_order(candidate: CandidateRecord, now_utc_ms: int) -> tuple[int, int, str]:
    confidence = candidate.confidence
    confidence_score = (
        _CONFIDENCE_PRIORITY.get(confidence, 0)
        if isinstance(confidence, str)
        else int(float(confidence) * 4)
    )
    age_ms = max(0, now_utc_ms - (candidate.created_at_utc_ms or 0))
    aging_boost = min(30, age_ms // (2 * _DAY_MS))
    anomaly_boost = 24 if candidate.attribution_status == "dispatch_runtime_anomaly" else 0
    return (
        -(confidence_score + aging_boost + anomaly_boost),
        candidate.created_at_utc_ms or 0,
        candidate.candidate_id,
    )


def _lease_active(batch: Mapping[str, Any], now_utc_ms: int) -> bool:
    return (batch.get("status") == "claimed" and type(batch.get("leaseExpiresAtUtcMs")) is int
            and batch["leaseExpiresAtUtcMs"] > now_utc_ms)


def _active_claims(state: Mapping[str, Any], now_utc_ms: int) -> set[str]:
    batches = state["batches"]
    return {cid for cid, batch_id in state["claims"].items()
            if _lease_active(batches.get(batch_id, {}), now_utc_ms)}


def _unique_candidates(candidates: tuple[CandidateRecord, ...]) -> tuple[CandidateRecord, ...]:
    by_id: dict[str, CandidateRecord] = {}
    for candidate in candidates:
        by_id.setdefault(candidate.candidate_id, candidate)
    return tuple(by_id.values())


def _eligible_handoff_candidates(
    candidates: tuple[CandidateRecord, ...],
    state: Mapping[str, Any],
    *,
    owner_cycle: str,
    limit: int,
    now_utc_ms: int,
    recoverable_candidate_ids: set[str] | frozenset[str],
) -> Iterator[CandidateRecord]:
    if owner_cycle not in _HANDOFF_CYCLES:
        raise ValueError(f"owner_cycle must be one of {_HANDOFF_CYCLES!r}")
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be an integer >= 1")
    if type(now_utc_ms) is not int or now_utc_ms < 0:
        raise ValueError("now_utc_ms must be a non-negative integer")
    active = _active_claims(state, now_utc_ms)
    assigned: set[str] = set()
    dedup_owners: dict[str, set[str]] = {}
    for entry in state.get("confirmed", ()):
        if isinstance(entry, Mapping):
            dedup_owners.setdefault(entry.get("dedupKey"), set()).add(entry.get("candidateId"))
            if entry.get("ownerCycle") == owner_cycle:
                assigned.add(entry.get("candidateId"))
    for candidate_id in active:
        batch = state["batches"][state["claims"][candidate_id]]
        for entry_id, key in zip(batch["candidateIds"], batch["dedupKeys"]):
            if entry_id == candidate_id:
                dedup_owners.setdefault(key, set()).add(candidate_id)
    for candidate in candidates:
        candidate_id = candidate.candidate_id
        if (
            candidate.owner_cycle != owner_cycle
            or candidate.status not in _UNRESOLVED_CANDIDATE_STATUSES
            or candidate.next_action == "close_unprovable"
            or candidate_id in active
            or (candidate_id in assigned and candidate_id not in recoverable_candidate_ids)
            or dedup_owners.get(_candidate_dedup_key(candidate), set()) - {candidate_id}
        ):
            continue
        yield candidate


def _unique_handoffs(candidates: list[CandidateRecord]) -> Iterator[CandidateRecord]:
    seen: set[str] = set()
    for candidate in candidates:
        key = _candidate_dedup_key(candidate)
        if key not in seen:
            seen.add(key)
            yield candidate


def _plan_daily_relay_lanes(
    candidates: tuple[CandidateRecord, ...],
    state: Mapping[str, Any],
    *,
    limit: int,
    now_utc_ms: int,
    recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
) -> dict[str, tuple[CandidateRecord, ...]]:
    candidates = _unique_candidates(candidates)
    known_l1 = tuple(c for c in candidates if _is_known_l1_relay_candidate(c, state, now_utc_ms=now_utc_ms))
    known_ids = {c.candidate_id for c in known_l1}
    eligible = sorted(_eligible_handoff_candidates(
        candidates, state, owner_cycle="daily", limit=limit, now_utc_ms=now_utc_ms,
        recoverable_candidate_ids=recoverable_candidate_ids,
    ), key=lambda c: (c.candidate_id not in known_ids, _handoff_order(c, now_utc_ms)))
    relay: list[CandidateRecord] = []
    autonomous: list[CandidateRecord] = []
    for candidate in _unique_handoffs(eligible):
        (relay if candidate.candidate_id in known_ids else autonomous).append(candidate)
    autonomous_floor = max(1, limit // 5) if limit >= 2 else 0
    relay_count = min(len(relay), limit - min(autonomous_floor, len(autonomous)))
    autonomous_count = min(len(autonomous), limit - relay_count)
    selected_l1 = tuple(relay[:relay_count])
    selected_autonomous = tuple(autonomous[:autonomous_count])
    return {
        "known_l1": known_l1,
        "selected_l1": selected_l1,
        "deferred_l1": tuple(relay[relay_count:]),
        "selected_autonomous": selected_autonomous,
        "deferred_autonomous": tuple(autonomous[autonomous_count:]),
        "selected": selected_l1 + selected_autonomous,
    }


def _preview_handoff_candidates(
    candidates: tuple[CandidateRecord, ...],
    state: Mapping[str, Any],
    *,
    owner_cycle: str,
    limit: int,
    now_utc_ms: int,
    recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
) -> tuple[CandidateRecord, ...]:
    if owner_cycle == "daily":
        return _plan_daily_relay_lanes(
            candidates, state, limit=limit, now_utc_ms=now_utc_ms,
            recoverable_candidate_ids=recoverable_candidate_ids,
        )["selected"]
    eligible = sorted(_eligible_handoff_candidates(
        _unique_candidates(candidates), state, owner_cycle=owner_cycle,
        limit=limit, now_utc_ms=now_utc_ms, recoverable_candidate_ids=recoverable_candidate_ids,
    ), key=lambda c: _handoff_order(c, now_utc_ms))
    return tuple(_unique_handoffs(eligible))[:limit]


def _expire_handoff_claims(state: dict[str, Any], now_utc_ms: int) -> tuple[str, ...]:
    expired: set[str] = set()
    for candidate_id, batch_id in tuple(state["claims"].items()):
        batch = state["batches"].get(batch_id)
        if (
            not isinstance(batch, Mapping)
            or batch.get("status") != "claimed"
            or type(batch.get("leaseExpiresAtUtcMs")) is not int
            or batch["leaseExpiresAtUtcMs"] <= now_utc_ms
        ):
            state["claims"].pop(candidate_id, None)
            if isinstance(batch, dict) and batch.get("status") == "claimed":
                batch["status"] = "released"
                batch["releaseReason"] = "lease_expired"
            expired.add(batch_id)
    return tuple(sorted(expired))


def _register_l1_relays(
    state: dict[str, Any],
    candidates: Mapping[str, CandidateRecord],
    candidate_ids: tuple[str, ...] | list[str],
    *,
    batch_id: str,
    now_utc_ms: int,
) -> None:
    relays = state.setdefault("relays", {})
    for candidate_id in candidate_ids:
        candidate = candidates.get(candidate_id)
        if candidate is None or candidate.origin_source == "manual":
            continue
        if candidate.owner_cycle != "daily" or candidate.status not in _L1_RELAY_STATUSES:
            continue
        if candidate.next_action == "close_unprovable":
            continue
        record = relays.get(candidate_id)
        if not isinstance(record, dict):
            record = _relay_record(candidate, now_utc_ms=now_utc_ms)
            relays[candidate_id] = record
        record["sourceBatchId"] = batch_id
        record["status"] = "pending"
        record["evidenceGaps"] = list(candidate.evidence_gaps)
        record["nextAction"] = candidate.next_action


def _record_relay_updates(
    state: dict[str, Any],
    candidates: Mapping[str, CandidateRecord],
    candidate_ids: tuple[str, ...] | list[str],
    *,
    now_utc_ms: int,
    status_by_candidate: Mapping[str, str],
    batch_id: str | None = None,
    outcome_by_candidate: Mapping[str, str] | None = None,
    fingerprint_by_candidate: Mapping[str, str] | None = None,
    recovery_by_candidate: Mapping[str, str] | None = None,
    baseline_candidate_ids: frozenset[str] = frozenset(),
    deferred_candidate_ids: frozenset[str] = frozenset(),
) -> None:
    relays = state.setdefault("relays", {})
    for candidate_id in candidate_ids:
        candidate = candidates.get(candidate_id)
        if candidate is None or not _is_known_l1_relay_candidate(candidate, state, now_utc_ms=now_utc_ms):
            continue
        status = status_by_candidate.get(candidate_id, "pending")
        if status not in _RELAY_STATUSES:
            raise ValueError(f"invalid relay status: {status!r}")
        record = relays.get(candidate_id)
        baseline = candidate_id in baseline_candidate_ids
        if baseline and (
            record is not None or not _is_l1_relay_candidate(candidate, state, now_utc_ms=now_utc_ms)
            or not any(entry.get("candidateId") == candidate_id and entry.get("ownerCycle") == "daily"
                       for entry in state["confirmed"] if isinstance(entry, Mapping))
        ):
            continue
        if not isinstance(record, dict):
            record = _relay_record(candidate, now_utc_ms=now_utc_ms)
            record["sourceBatchId"] = _l1_source_batch(state, candidate_id)
            relays[candidate_id] = record
        # sourceBatchId belongs to the original fast-heal transfer. Daily processing
        # is tracked separately so native daily candidates cannot become relays.
        record["status"] = status
        if candidate_id in deferred_candidate_ids:
            continue
        if fingerprint_by_candidate is not None and candidate_id in fingerprint_by_candidate:
            record["lastEvidenceFingerprint"] = fingerprint_by_candidate[candidate_id]
        record.update({
            "recoveryCondition": (recovery_by_candidate or {}).get(candidate_id, record.get("recoveryCondition")),
            "evidenceGaps": list(candidate.evidence_gaps),
            "nextAction": candidate.next_action,
        })

        if not baseline:
            record.update({
                "lastProcessedAtUtcMs": now_utc_ms,
                "lastProcessedBatchId": batch_id,
                "lastOutcome": (outcome_by_candidate or {}).get(candidate_id),
            })


def _l1_source_batch(state: Mapping[str, Any], candidate_id: str) -> str | None:
    confirmed = next((entry.get("batchId") for entry in state["confirmed"]
                      if isinstance(entry, Mapping) and entry.get("candidateId") == candidate_id
                      and entry.get("ownerCycle") == "fast_heal"), None)
    if confirmed is not None:
        return confirmed
    return next((batch_id for batch_id, batch in state["batches"].items()
                 if batch.get("ownerCycle") == "fast_heal" and batch.get("status") == "released"
                 and candidate_id in batch.get("candidateIds", ())), None)


def _claim_handoff_batch(
    candidates: tuple[CandidateRecord, ...],
    state: dict[str, Any],
    batch_id: str,
    owner_cycle: str,
    candidate_ids: tuple[str, ...] | list[str],
    *,
    now_utc_ms: int,
    lease_duration_ms: int,
    recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise ValueError("batch_id must be non-empty")
    if owner_cycle not in _HANDOFF_CYCLES:
        raise ValueError(f"owner_cycle must be one of {_HANDOFF_CYCLES!r}")
    if type(now_utc_ms) is not int or now_utc_ms < 0:
        raise ValueError("now_utc_ms must be a non-negative integer")
    if type(lease_duration_ms) is not int or lease_duration_ms < 1:
        raise ValueError("lease_duration_ms must be an integer >= 1")
    ids = tuple(candidate_ids)
    if not ids or any(type(candidate_id) is not str or not candidate_id.strip() for candidate_id in ids):
        raise ValueError("candidate_ids must contain non-empty IDs")
    if len(set(ids)) != len(ids):
        raise ValueError("candidate_ids must be unique")
    _expire_handoff_claims(state, now_utc_ms)
    existing_batch = state["batches"].get(batch_id)
    if existing_batch is not None:
        if (
            existing_batch.get("ownerCycle") != owner_cycle
            or existing_batch.get("candidateIds") != list(ids)
        ):
            raise ValueError(f"handoff batch replay conflicts with {batch_id!r}")
        if existing_batch.get("status") in ("claimed", "confirmed"):
            return _copy_handoff_value(existing_batch)
    by_id = {candidate.candidate_id: candidate for candidate in _unique_candidates(candidates)}
    expected_ids = tuple(
        candidate.candidate_id
        for candidate in _preview_handoff_candidates(
            candidates,
            state,
            owner_cycle=owner_cycle,
            limit=len(ids),
            now_utc_ms=now_utc_ms,
            recoverable_candidate_ids=recoverable_candidate_ids,
        )
    )
    if expected_ids != ids:
        raise ValueError("handoff batch must claim the current priority-ordered preview")
    for candidate_id in ids:
        candidate = by_id.get(candidate_id)
        if candidate is None or candidate.status not in _UNRESOLVED_CANDIDATE_STATUSES:
            raise ValueError(f"candidate {candidate_id!r} is not unresolved")
        if candidate.owner_cycle != owner_cycle:
            raise ValueError(f"candidate {candidate_id!r} is owned by {candidate.owner_cycle!r}")
        if candidate_id in state["claims"]:
            raise ValueError(f"candidate {candidate_id!r} is already claimed")
    requested_dedup_keys: set[str] = set()
    confirmed = state["confirmed"]
    for candidate_id in ids:
        candidate = by_id[candidate_id]
        dedup_key = _candidate_dedup_key(candidate)
        if dedup_key in requested_dedup_keys:
            raise ValueError("a handoff batch cannot contain duplicate dedup keys")
        requested_dedup_keys.add(dedup_key)
        if any(
            entry.get("dedupKey") == dedup_key
            and entry.get("candidateId") != candidate_id
            for entry in confirmed
            if isinstance(entry, Mapping)
        ):
            raise ValueError(f"dedup key {dedup_key!r} was already handed off")
    batch = {
        "batchId": batch_id,
        "ownerCycle": owner_cycle,
        "candidateIds": list(ids),
        "dedupKeys": [_candidate_dedup_key(by_id[candidate_id]) for candidate_id in ids],
        "claimedAtUtcMs": now_utc_ms,
        "leaseExpiresAtUtcMs": now_utc_ms + lease_duration_ms,
        "status": "claimed",
    }
    if owner_cycle == "daily":
        # Preserve direct escalations before a daily claim becomes part of their history.
        for candidate_id in ids:
            candidate = by_id[candidate_id]
            if candidate_id not in state["relays"] and _is_l1_relay_candidate(candidate, state, now_utc_ms=now_utc_ms):
                record = _relay_record(candidate, now_utc_ms=now_utc_ms)
                record["sourceBatchId"] = _l1_source_batch(state, candidate_id)
                state["relays"][candidate_id] = record
    state["batches"][batch_id] = batch
    for candidate_id in ids:
        state["claims"][candidate_id] = batch_id
    return _copy_handoff_value(batch)


def _confirm_handoff_batch(
    state: dict[str, Any],
    batch_id: str,
    *,
    now_utc_ms: int,
    candidates: Mapping[str, CandidateRecord] | None = None,
) -> dict[str, Any]:
    batch = state["batches"].get(batch_id)
    if batch is None:
        raise KeyError(f"unknown handoff batch: {batch_id}")
    if batch.get("status") == "confirmed":
        return _copy_handoff_value(batch)
    if type(batch.get("leaseExpiresAtUtcMs")) is int and batch["leaseExpiresAtUtcMs"] <= now_utc_ms:
        _expire_handoff_claims(state, now_utc_ms)
        raise ValueError(f"handoff batch {batch_id!r} lease has expired")
    if batch.get("status") != "claimed":
        raise ValueError(f"cannot confirm handoff batch in state {batch.get('status')!r}")
    for candidate_id, dedup_key in zip(batch["candidateIds"], batch["dedupKeys"]):
        if state["claims"].get(candidate_id) != batch_id:
            raise ValueError(f"candidate {candidate_id!r} is no longer claimed by this batch")
        if not any(
            entry.get("candidateId") == candidate_id
            and entry.get("ownerCycle") == batch["ownerCycle"]
            for entry in state["confirmed"]
            if isinstance(entry, Mapping)
        ):
            state["confirmed"].append(
                {
                    "candidateId": candidate_id,
                    "ownerCycle": batch["ownerCycle"],
                    "dedupKey": dedup_key,
                    "batchId": batch_id,
                }
            )
        state["claims"].pop(candidate_id, None)
    if batch["ownerCycle"] == "fast_heal" and candidates is not None:
        _register_l1_relays(
            state,
            candidates,
            tuple(batch["candidateIds"]),
            batch_id=batch_id,
            now_utc_ms=now_utc_ms,
        )
    batch["status"] = "confirmed"
    return _copy_handoff_value(batch)


def _release_handoff_batch(state: dict[str, Any], batch_id: str) -> dict[str, Any]:
    batch = state["batches"].get(batch_id)
    if batch is None:
        raise KeyError(f"unknown handoff batch: {batch_id}")
    if batch.get("status") == "confirmed":
        return _copy_handoff_value(batch)
    for candidate_id in batch.get("candidateIds", []):
        if state["claims"].get(candidate_id) == batch_id:
            state["claims"].pop(candidate_id, None)
    batch["status"] = "released"
    return _copy_handoff_value(batch)


def _append_event_entry(entry: OutcomeLedgerEntry, event: OutcomeEvent, new_evaluation_state: str | None, new_deployment_state: str | None) -> OutcomeLedgerEntry:
    replay = next((existing for existing in entry.events if existing.event_id == event.event_id), None)
    if replay is not None:
        if replay != event:
            raise ValueError(f"Conflicting replay for existing event_id {event.event_id!r}")
        return _copy_outcome(entry)
    expected_seq = len(entry.events) + 1
    if event.event_seq != expected_seq:
        raise ValueError(f"event_seq must be {expected_seq}, got {event.event_seq}")
    if expected_seq == 1:
        if event.from_evaluation_state is not None or event.from_deployment_state is not None:
            raise ValueError("first OutcomeEvent from-states must be null")
    elif event.from_evaluation_state != entry.evaluation_state or event.from_deployment_state != entry.deployment_state:
        raise ValueError("event from-states must match the current outcome")
    next_eval = new_evaluation_state or event.to_evaluation_state
    next_deploy = new_deployment_state or event.to_deployment_state
    if next_eval != event.to_evaluation_state or next_deploy != event.to_deployment_state:
        raise ValueError("new-state overrides must equal event to-states")
    if (
        entry.evidence_bundle_id is not None
        and event.evidence_bundle_id is not None
        and event.evidence_bundle_id != entry.evidence_bundle_id
    ):
        raise ValueError("event evidence_bundle_id conflicts with parent outcome")
    return replace(entry, evaluation_state=next_eval, deployment_state=next_deploy,
                   evidence_bundle_id=event.evidence_bundle_id or entry.evidence_bundle_id,
                   events=entry.events + (event,))


def _record_exposure_entry(entry: OutcomeLedgerEntry, exposure_id: str) -> OutcomeLedgerEntry:
    if not isinstance(exposure_id, str) or not exposure_id.strip():
        raise ValueError("exposure_id must be a non-empty string")
    if exposure_id in entry.unique_exposure_ids:
        return _copy_outcome(entry)
    ids = entry.unique_exposure_ids + (exposure_id,)
    return replace(entry, unique_exposure_ids=ids, observed_samples=len(ids))


def _validate_outcome_upsert(existing: OutcomeLedgerEntry | None, incoming: OutcomeLedgerEntry) -> None:
    if existing is None:
        return
    if existing.candidate_id != incoming.candidate_id:
        raise ValueError("an outcome's candidate_id is immutable")
    if existing.evidence_bundle_id is not None and incoming.evidence_bundle_id != existing.evidence_bundle_id:
        raise ValueError("an outcome's evidence_bundle_id is immutable once set")
    if tuple(event.event_id for event in incoming.events[: len(existing.events)]) != tuple(
        event.event_id for event in existing.events
    ):
        raise ValueError("OutcomeLedger events are append-only")
    if incoming.events[: len(existing.events)] != existing.events:
        raise ValueError("existing OutcomeLedger events are immutable")
    if not set(existing.unique_exposure_ids).issubset(incoming.unique_exposure_ids):
        raise ValueError("verification exposures cannot be removed")


def _restore_persisted_bundle(
    bundle_json: str, *, privacy_tier: str, scope_id: str, guard: PrivacyGuard, resolver: Any,
) -> EvidenceBundle | None:
    # Use the same evidence and privacy gates as initial promotion, not persisted flags alone.
    try:
        wire = json.loads(bundle_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(wire, dict) or not isinstance(wire.get("dossier"), dict) or not isinstance(wire.get("bundleId"), str):
        return None
    if wire.get("privacyTier") != privacy_tier or wire.get("scopeId") != scope_id:
        return None
    if not all(wire.get(key) is True for key in ("zeroPiiVerified", "evidenceComplete", "scorable")):
        return None
    draft = {
        **wire, "draftId": wire["bundleId"], "zeroPiiVerified": False, "scorable": False,
        "dossier": {**wire["dossier"], "zeroPiiVerified": False},
    }
    try:
        bundle = guard.promote_draft(draft, bundle_id=wire["bundleId"], evidence_resolver=resolver)
    except (DraftPromotionError, PrivacyViolationError):
        return None
    return bundle if bundle.to_wire_dict() == wire else None


class InMemoryStateStoreAdapter:
    """Deterministic in-memory implementation for fast contract tests."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._candidates: dict[str, CandidateRecord] = {}
        self._outcomes: dict[str, OutcomeLedgerEntry] = {}
        self._evidence_bundles: dict[str, Any] = {}
        self._handoff_state = _new_handoff_state()

    def record_relay_updates(
        self, candidate_ids: tuple[str, ...] | list[str], *, status_by_candidate: Mapping[str, str],
        now_utc_ms: int, batch_id: str | None = None,
        outcome_by_candidate: Mapping[str, str] | None = None,
        fingerprint_by_candidate: Mapping[str, str] | None = None,
        recovery_by_candidate: Mapping[str, str] | None = None,
        baseline_candidate_ids: frozenset[str] = frozenset(),
        deferred_candidate_ids: frozenset[str] = frozenset(),
        candidate_records: tuple[CandidateRecord, ...] | None = None,
    ) -> None:
        with self._lock:
            candidates = {c.candidate_id: c for c in (candidate_records if candidate_records is not None else tuple(self._candidates.values()))}
            _record_relay_updates(
                self._handoff_state, candidates, candidate_ids,
                now_utc_ms=now_utc_ms, status_by_candidate=status_by_candidate,
                batch_id=batch_id, outcome_by_candidate=outcome_by_candidate,
                fingerprint_by_candidate=fingerprint_by_candidate,
                recovery_by_candidate=recovery_by_candidate,
                baseline_candidate_ids=baseline_candidate_ids,
                deferred_candidate_ids=deferred_candidate_ids,
            )

    def list_relays(self) -> tuple[Mapping[str, Any], ...]:
        with self._lock:
            return tuple(_copy_handoff_value(value) for _, value in sorted(self._handoff_state.get("relays", {}).items()))

    def register_evidence_bundle(self, bundle_json: str, promotion_proof: object) -> str:
        payload = json.loads(bundle_json)
        bundle_id = str(payload["bundleId"])
        self._evidence_bundles[bundle_id] = (bundle_json, promotion_proof)
        return bundle_id

    def load_evidence_bundle(
        self, bundle_id: str, *, privacy_tier: str, scope_id: str, guard: PrivacyGuard, resolver: Any,
    ) -> EvidenceBundle | None:
        raw = self._evidence_bundles.get(bundle_id)
        if raw is None:
            return None
        return _restore_persisted_bundle(raw[0], privacy_tier=privacy_tier, scope_id=scope_id,
                                         guard=guard, resolver=resolver)

    def save_candidate(self, candidate: CandidateRecord) -> CandidateRecord:
        with self._lock:
            value = _copy_candidate(candidate)
            if value.candidate_id not in self._candidates:
                _track_native_cycle(value, self._handoff_state)
            self._candidates[value.candidate_id] = value
            return _copy_candidate(value)

    def track_native_cycle(self, candidate: CandidateRecord) -> None:
        with self._lock:
            _track_native_cycle(candidate, self._handoff_state)

    def get_candidate(self, candidate_id: str) -> CandidateRecord | None:
        with self._lock:
            value = self._candidates.get(candidate_id)
            return None if value is None else _copy_candidate(value)

    def list_candidates(self, *, status: str | None = None, privacy_tier: str | None = None) -> tuple[CandidateRecord, ...]:
        with self._lock:
            return tuple(_copy_candidate(v) for v in sorted(self._candidates.values(), key=lambda x: x.candidate_id)
                         if (status is None or v.status == status) and (privacy_tier is None or v.privacy_tier == privacy_tier))

    def preview_pending_candidates(
        self,
        *,
        owner_cycle: str,
        limit: int = 5,
        now_utc_ms: int | None = None,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
        extra_candidates: tuple[CandidateRecord, ...] = (),
    ) -> tuple[CandidateRecord, ...]:
        now = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
        with self._lock:
            records = candidate_records if candidate_records is not None else tuple(self._candidates.values())
            return _preview_handoff_candidates(
                records + tuple(extra_candidates),
                self._handoff_state,
                owner_cycle=owner_cycle,
                limit=limit,
                now_utc_ms=now,
                recoverable_candidate_ids=recoverable_candidate_ids,
            )

    def plan_daily_relay_lanes(
        self, *, limit: int = 5, now_utc_ms: int | None = None,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
        extra_candidates: tuple[CandidateRecord, ...] = (),
    ) -> dict[str, tuple[CandidateRecord, ...]]:
        now = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
        with self._lock:
            records = candidate_records if candidate_records is not None else tuple(self._candidates.values())
            handoffs = self._handoff_state
            return _plan_daily_relay_lanes(
                records + tuple(extra_candidates), handoffs, limit=limit, now_utc_ms=now,
                recoverable_candidate_ids=recoverable_candidate_ids,
            )

    def claim_candidate_handoff_batch(
        self,
        batch_id: str,
        owner_cycle: str,
        candidate_ids: tuple[str, ...] | list[str],
        *,
        now_utc_ms: int,
        lease_duration_ms: int = 300_000,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
    ) -> Mapping[str, Any]:
        with self._lock:
            return _claim_handoff_batch(
                candidate_records if candidate_records is not None else tuple(self._candidates.values()),
                self._handoff_state,
                batch_id,
                owner_cycle,
                candidate_ids,
                now_utc_ms=now_utc_ms,
                lease_duration_ms=lease_duration_ms,
                recoverable_candidate_ids=recoverable_candidate_ids,
            )

    def confirm_candidate_handoff_batch(
        self,
        batch_id: str,
        *,
        now_utc_ms: int | None = None,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
    ) -> Mapping[str, Any]:
        now = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
        with self._lock:
            candidates = {c.candidate_id: c for c in (candidate_records if candidate_records is not None else tuple(self._candidates.values()))}
            return _confirm_handoff_batch(
                self._handoff_state, batch_id, now_utc_ms=now, candidates=candidates,
            )

    def release_candidate_handoff_batch(self, batch_id: str) -> Mapping[str, Any]:
        with self._lock:
            return _release_handoff_batch(self._handoff_state, batch_id)

    def recover_candidate_handoff_claims(self, *, now_utc_ms: int) -> tuple[str, ...]:
        with self._lock:
            return _expire_handoff_claims(self._handoff_state, now_utc_ms)

    def candidate_l1_source_batch(self, candidate_id: str) -> str | None:
        with self._lock:
            return _l1_source_batch(self._handoff_state, candidate_id)

    def candidate_handoff_cycles(self, candidate_id: str) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted({
                str(entry["ownerCycle"])
                for entry in self._handoff_state["confirmed"]
                if isinstance(entry, Mapping) and entry.get("candidateId") == candidate_id
            }))

    def save_outcome(self, entry: OutcomeLedgerEntry) -> OutcomeLedgerEntry:
        with self._lock:
            value = _copy_outcome(entry)
            _validate_outcome_upsert(self._outcomes.get(value.outcome_id), value)
            self._outcomes[value.outcome_id] = value
            return _copy_outcome(value)

    def get_outcome(self, outcome_id: str) -> OutcomeLedgerEntry | None:
        with self._lock:
            value = self._outcomes.get(outcome_id)
            return None if value is None else _copy_outcome(value)

    def list_outcomes(self, *, evaluation_state: str | None = None, deployment_state: str | None = None) -> tuple[OutcomeLedgerEntry, ...]:
        with self._lock:
            return tuple(_copy_outcome(v) for v in sorted(self._outcomes.values(), key=lambda x: x.outcome_id)
                         if (evaluation_state is None or v.evaluation_state == evaluation_state)
                         and (deployment_state is None or v.deployment_state == deployment_state))

    def append_outcome_event(self, outcome_id: str, event: OutcomeEvent, *, new_evaluation_state: str | None = None, new_deployment_state: str | None = None) -> OutcomeLedgerEntry:
        with self._lock:
            entry = self._outcomes.get(outcome_id)
            if entry is None:
                raise KeyError(f"unknown outcome_id: {outcome_id}")
            value = _append_event_entry(entry, event, new_evaluation_state, new_deployment_state)
            self._outcomes[outcome_id] = value
            return _copy_outcome(value)

    def record_verification_exposure(self, outcome_id: str, exposure_id: str) -> OutcomeLedgerEntry:
        with self._lock:
            entry = self._outcomes.get(outcome_id)
            if entry is None:
                raise KeyError(f"unknown outcome_id: {outcome_id}")
            value = _record_exposure_entry(entry, exposure_id)
            self._outcomes[outcome_id] = value
            return _copy_outcome(value)


class AtomicFlockFileStoreAdapter:
    """Crash-safe 0600 JSON store serialized by a sibling POSIX flock file."""

    def __init__(self, state_path: Path):
        self.state_path = Path(state_path)
        self.lock_path = self.state_path.with_name(f"{self.state_path.name}.lock")
        self._reject_symlinks()
        self._ensure_parent()

    def _reject_symlinks(self) -> None:
        for path in (self.state_path, self.lock_path):
            if os.path.lexists(path) and path.is_symlink():
                raise ValueError(f"StateStore refuses symlink path: {path}")

    def _ensure_parent(self) -> None:
        parent = self.state_path.parent
        if not parent.exists():
            parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            os.chmod(parent, 0o700)
        if not parent.is_dir():
            raise NotADirectoryError(str(parent))

    @staticmethod
    def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> Path:
        """Atomically replace *path* with private bytes and fsync the parent directory."""
        target = Path(path).expanduser()
        parent = target.parent
        if not parent.exists():
            parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            os.chmod(parent, 0o700)
        if not parent.is_dir() or target.is_symlink():
            raise ValueError(f"StateStore refuses unsafe path: {target}")
        tmp = parent / f".{target.name}.{os.getpid()}.{uuid4().hex}.tmp"
        fd: int | None = None
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
            os.fchmod(fd, mode)
            remaining = memoryview(data)
            while remaining:
                remaining = remaining[os.write(fd, remaining):]
            os.fsync(fd)
            os.close(fd)
            fd = None
            os.replace(tmp, target)
            if os.chmod in os.supports_follow_symlinks:
                os.chmod(target, mode, follow_symlinks=False)
            parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
            if stat.S_IMODE(os.stat(target, follow_symlinks=False).st_mode) != mode:
                raise PermissionError(f"StateStore mode drifted from {mode:o}")
            return target
        finally:
            if fd is not None:
                os.close(fd)
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass

    @staticmethod
    @contextmanager
    def file_lock(path: Path) -> Iterator[None]:
        """Exclusively lock *path*.lock without locking or rewriting the target."""
        target = Path(path).expanduser()
        parent = target.parent
        if not parent.exists():
            parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            os.chmod(parent, 0o700)
        lock_path = target.with_name(f"{target.name}.lock")
        if target.is_symlink() or lock_path.is_symlink():
            raise ValueError(f"StateStore refuses symlink path: {target}")
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._ensure_parent()
        self._reject_symlinks()
        with self.file_lock(self.state_path):
            yield

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {"candidates": {}, "outcomes": {}, "handoffState": _new_handoff_state()}

    def _load_unlocked(self) -> dict[str, Any]:
        self._reject_symlinks()
        if not self.state_path.exists():
            return self._empty()
        try:
            fd = os.open(self.state_path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "r", encoding="utf-8") as stream:
                payload = json.load(stream)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid StateStore file: {self.state_path}") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("candidates", {}), dict) or not isinstance(payload.get("outcomes", {}), dict):
            raise ValueError("invalid StateStore object layout")
        handoff_state = payload.get("handoffState", _new_handoff_state())
        if (
            not isinstance(handoff_state, dict)
            or not isinstance(handoff_state.get("batches", {}), dict)
            or not isinstance(handoff_state.get("claims", {}), dict)
            or not isinstance(handoff_state.get("confirmed", []), list)
            or not isinstance(handoff_state.get("relays", {}), dict)
            or not isinstance(handoff_state.get("nativeCycles", {}), dict)
        ):
            raise ValueError("invalid StateStore handoff state")
        return {
            "candidates": payload.get("candidates", {}),
            "outcomes": payload.get("outcomes", {}),
            "handoffState": {
                "batches": handoff_state.get("batches", {}),
                "claims": handoff_state.get("claims", {}),
                "confirmed": handoff_state.get("confirmed", []),
                "relays": handoff_state.get("relays", {}),
                "nativeCycles": handoff_state.get("nativeCycles", {}),
            },
        }

    def _atomic_write_unlocked(self, payload: Mapping[str, object]) -> None:
        data = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
        self._reject_symlinks()
        self.atomic_write_bytes(self.state_path, data, mode=0o600)

    def load_evidence_bundle(
        self, bundle_id: str, *, privacy_tier: str, scope_id: str, guard: PrivacyGuard, resolver: Any,
    ) -> EvidenceBundle | None:
        return None

    def save_candidate(self, candidate: CandidateRecord) -> CandidateRecord:
        value = _copy_candidate(candidate)
        with self._locked():
            state = self._load_unlocked()
            if value.candidate_id not in state["candidates"]:
                _track_native_cycle(value, state["handoffState"])
            state["candidates"][value.candidate_id] = value.to_wire_dict()
            self._atomic_write_unlocked(state)
        return _copy_candidate(value)

    def track_native_cycle(self, candidate: CandidateRecord) -> None:
        with self._locked():
            state = self._load_unlocked()
            _track_native_cycle(candidate, state["handoffState"])
            self._atomic_write_unlocked(state)

    def get_candidate(self, candidate_id: str) -> CandidateRecord | None:
        with self._locked():
            raw = self._load_unlocked()["candidates"].get(candidate_id)
            return None if raw is None else CandidateRecord.from_wire_dict(raw)

    def list_candidates(self, *, status: str | None = None, privacy_tier: str | None = None) -> tuple[CandidateRecord, ...]:
        with self._locked():
            records = [CandidateRecord.from_wire_dict(v) for v in self._load_unlocked()["candidates"].values()]
        return tuple(sorted((v for v in records if (status is None or v.status == status) and (privacy_tier is None or v.privacy_tier == privacy_tier)), key=lambda x: x.candidate_id))

    def preview_pending_candidates(
        self,
        *,
        owner_cycle: str,
        limit: int = 5,
        now_utc_ms: int | None = None,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
        extra_candidates: tuple[CandidateRecord, ...] = (),
    ) -> tuple[CandidateRecord, ...]:
        now = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
        with self._locked():
            state = self._load_unlocked()
            records = candidate_records if candidate_records is not None else tuple(
                CandidateRecord.from_wire_dict(value)
                for value in state["candidates"].values()
            )
            return _preview_handoff_candidates(
                records + tuple(extra_candidates),
                state["handoffState"],
                owner_cycle=owner_cycle,
                limit=limit,
                now_utc_ms=now,
                recoverable_candidate_ids=recoverable_candidate_ids,
            )

    def plan_daily_relay_lanes(
        self, *, limit: int = 5, now_utc_ms: int | None = None,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
        extra_candidates: tuple[CandidateRecord, ...] = (),
    ) -> dict[str, tuple[CandidateRecord, ...]]:
        now = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
        with self._locked():
            state = self._load_unlocked()
            records = candidate_records if candidate_records is not None else tuple(
                CandidateRecord.from_wire_dict(value) for value in state["candidates"].values()
            )
            handoffs = state["handoffState"]
            return _plan_daily_relay_lanes(
                records + tuple(extra_candidates), handoffs, limit=limit, now_utc_ms=now,
                recoverable_candidate_ids=recoverable_candidate_ids,
            )

    def claim_candidate_handoff_batch(
        self,
        batch_id: str,
        owner_cycle: str,
        candidate_ids: tuple[str, ...] | list[str],
        *,
        now_utc_ms: int,
        lease_duration_ms: int = 300_000,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
    ) -> Mapping[str, Any]:
        with self._locked():
            state = self._load_unlocked()
            records = candidate_records if candidate_records is not None else tuple(
                CandidateRecord.from_wire_dict(value)
                for value in state["candidates"].values()
            )
            batch = _claim_handoff_batch(
                records,
                state["handoffState"],
                batch_id,
                owner_cycle,
                candidate_ids,
                now_utc_ms=now_utc_ms,
                lease_duration_ms=lease_duration_ms,
                recoverable_candidate_ids=recoverable_candidate_ids,
            )
            self._atomic_write_unlocked(state)
            return batch

    def record_relay_updates(
        self, candidate_ids: tuple[str, ...] | list[str], *, status_by_candidate: Mapping[str, str],
        now_utc_ms: int, batch_id: str | None = None,
        outcome_by_candidate: Mapping[str, str] | None = None,
        fingerprint_by_candidate: Mapping[str, str] | None = None,
        recovery_by_candidate: Mapping[str, str] | None = None,
        baseline_candidate_ids: frozenset[str] = frozenset(),
        deferred_candidate_ids: frozenset[str] = frozenset(),
        candidate_records: tuple[CandidateRecord, ...] | None = None,
    ) -> None:
        with self._locked():
            state = self._load_unlocked()
            candidates = {
                candidate_id: CandidateRecord.from_wire_dict(raw)
                for candidate_id, raw in state["candidates"].items()
            } if candidate_records is None else {
                candidate.candidate_id: candidate for candidate in candidate_records
            }
            _record_relay_updates(
                state["handoffState"], candidates, candidate_ids,
                now_utc_ms=now_utc_ms, status_by_candidate=status_by_candidate,
                batch_id=batch_id, outcome_by_candidate=outcome_by_candidate,
                fingerprint_by_candidate=fingerprint_by_candidate,
                recovery_by_candidate=recovery_by_candidate,
                baseline_candidate_ids=baseline_candidate_ids,
                deferred_candidate_ids=deferred_candidate_ids,
            )
            self._atomic_write_unlocked(state)

    def list_relays(self) -> tuple[Mapping[str, Any], ...]:
        with self._locked():
            relays = self._load_unlocked()["handoffState"].get("relays", {})
            return tuple(_copy_handoff_value(value) for _, value in sorted(relays.items()))

    def confirm_candidate_handoff_batch(
        self,
        batch_id: str,
        *,
        now_utc_ms: int | None = None,
        candidate_records: tuple[CandidateRecord, ...] | None = None,
    ) -> Mapping[str, Any]:
        now = int(time.time() * 1000) if now_utc_ms is None else now_utc_ms
        with self._locked():
            state = self._load_unlocked()
            candidates = (
                {candidate.candidate_id: candidate for candidate in candidate_records}
                if candidate_records is not None else {
                    candidate_id: CandidateRecord.from_wire_dict(raw)
                    for candidate_id, raw in state["candidates"].items()
                }
            )
            batch = _confirm_handoff_batch(
                state["handoffState"], batch_id, now_utc_ms=now, candidates=candidates,
            )
            self._atomic_write_unlocked(state)
            return batch

    def release_candidate_handoff_batch(self, batch_id: str) -> Mapping[str, Any]:
        with self._locked():
            state = self._load_unlocked()
            batch = _release_handoff_batch(state["handoffState"], batch_id)
            self._atomic_write_unlocked(state)
            return batch

    def recover_candidate_handoff_claims(self, *, now_utc_ms: int) -> tuple[str, ...]:
        with self._locked():
            state = self._load_unlocked()
            recovered = _expire_handoff_claims(state["handoffState"], now_utc_ms)
            if recovered:
                self._atomic_write_unlocked(state)
            return recovered

    def candidate_l1_source_batch(self, candidate_id: str) -> str | None:
        with self._locked():
            return _l1_source_batch(self._load_unlocked()["handoffState"], candidate_id)

    def candidate_handoff_cycles(self, candidate_id: str) -> tuple[str, ...]:
        with self._locked():
            state = self._load_unlocked()["handoffState"]
            return tuple(sorted({
                str(entry["ownerCycle"])
                for entry in state["confirmed"]
                if isinstance(entry, Mapping) and entry.get("candidateId") == candidate_id
            }))

    def save_outcome(self, entry: OutcomeLedgerEntry) -> OutcomeLedgerEntry:
        value = _copy_outcome(entry)
        with self._locked():
            state = self._load_unlocked()
            old_raw = state["outcomes"].get(value.outcome_id)
            existing = None if old_raw is None else OutcomeLedgerEntry.from_wire_dict(old_raw)
            _validate_outcome_upsert(existing, value)
            state["outcomes"][value.outcome_id] = value.to_wire_dict()
            self._atomic_write_unlocked(state)
        return _copy_outcome(value)

    def get_outcome(self, outcome_id: str) -> OutcomeLedgerEntry | None:
        with self._locked():
            raw = self._load_unlocked()["outcomes"].get(outcome_id)
            return None if raw is None else OutcomeLedgerEntry.from_wire_dict(raw)

    def list_outcomes(self, *, evaluation_state: str | None = None, deployment_state: str | None = None) -> tuple[OutcomeLedgerEntry, ...]:
        with self._locked():
            records = [OutcomeLedgerEntry.from_wire_dict(v) for v in self._load_unlocked()["outcomes"].values()]
        return tuple(sorted((v for v in records if (evaluation_state is None or v.evaluation_state == evaluation_state) and (deployment_state is None or v.deployment_state == deployment_state)), key=lambda x: x.outcome_id))

    def append_outcome_event(self, outcome_id: str, event: OutcomeEvent, *, new_evaluation_state: str | None = None, new_deployment_state: str | None = None) -> OutcomeLedgerEntry:
        with self._locked():
            state = self._load_unlocked()
            raw = state["outcomes"].get(outcome_id)
            if raw is None:
                raise KeyError(f"unknown outcome_id: {outcome_id}")
            value = _append_event_entry(OutcomeLedgerEntry.from_wire_dict(raw), event, new_evaluation_state, new_deployment_state)
            if value.to_wire_dict() != raw:
                state["outcomes"][outcome_id] = value.to_wire_dict()
                self._atomic_write_unlocked(state)
        return _copy_outcome(value)

    def record_verification_exposure(self, outcome_id: str, exposure_id: str) -> OutcomeLedgerEntry:
        with self._locked():
            state = self._load_unlocked()
            raw = state["outcomes"].get(outcome_id)
            if raw is None:
                raise KeyError(f"unknown outcome_id: {outcome_id}")
            value = _record_exposure_entry(OutcomeLedgerEntry.from_wire_dict(raw), exposure_id)
            if value.to_wire_dict() != raw:
                state["outcomes"][outcome_id] = value.to_wire_dict()
                self._atomic_write_unlocked(state)
        return _copy_outcome(value)


class SQLiteStateStoreAdapter:
    """SQLite adapter; all database work goes through SQLiteWALStore's connection."""

    _DEVICE_ID = "rsi-state-store-device"
    _BATCH_ID = "rsi-state-store-batch-v1"

    def __init__(self, warehouse_store: SQLiteWALStore, *, handoff_path: Path | None = None, read_only: bool = False):
        if not isinstance(warehouse_store, SQLiteWALStore):
            raise TypeError("warehouse_store must be SQLiteWALStore")
        self.warehouse_store = warehouse_store
        if handoff_path is not None:
            self._handoff_store = AtomicFlockFileStoreAdapter(handoff_path)
        elif str(warehouse_store.db_path) == ":memory:":
            self._handoff_store: InMemoryStateStoreAdapter | AtomicFlockFileStoreAdapter = (
                InMemoryStateStoreAdapter()
            )
        else:
            db_path = Path(warehouse_store.db_path)
            self._handoff_store = AtomicFlockFileStoreAdapter(
                db_path.with_name(f"{db_path.name}.rsi-handoffs.json")
            )
        if not read_only:
            self._initialize()

    def _initialize(self) -> None:
        now = self._now_ms()
        with self.warehouse_store.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO dim_device (device_id, host_role, os_family, timezone_name, collection_status, last_heartbeat_utc_ms, created_at_utc_ms, updated_at_utc_ms) VALUES (?, 'primary', 'unknown', 'UTC', 'active', ?, ?, ?)", (self._DEVICE_ID, now, now, now))
            conn.execute("INSERT OR IGNORE INTO ods_ingest_batch (batch_id, device_id, collector_name, collector_version, started_at_utc_ms, finished_at_utc_ms, status, files_scanned, records_upserted, error_summary) VALUES (?, ?, 'rsi_state_store', '1', ?, ?, 'committed', 0, 0, NULL)", (self._BATCH_ID, self._DEVICE_ID, now, now))
            conn.execute("INSERT OR IGNORE INTO ods_trial_policy (policy_id, trial_status, trial_period_days, auto_merge_enabled, updated_at_utc_ms) VALUES (1, 'active', 14, 0, ?)", (now,))

    @staticmethod
    def _json_text(value: Mapping[str, Any]) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def _now_ms() -> int:
        return int(time.time() * 1000)

    @staticmethod
    def _trial_policy(conn: Any) -> tuple[int, int]:
        row = conn.execute("SELECT trial_status, trial_period_days, auto_merge_enabled FROM ods_trial_policy WHERE policy_id = 1").fetchone()
        if row is None:
            raise RuntimeError("ods_trial_policy is missing")
        auto_merge_enabled = int(row[2])
        if str(row[0]) == "active" and auto_merge_enabled != 0:
            raise RuntimeError("active ods_trial_policy cannot enable auto-merge")
        return int(row[1]), int(auto_merge_enabled == 0)

    @classmethod
    def _trial_days(cls, conn: Any) -> int:
        return cls._trial_policy(conn)[0]

    @staticmethod
    def _skill_slug(target_ref: str) -> str:
        normalized = target_ref.replace("\\", "/").strip("/")
        match = re.search(r"(?:^|/)skills/([^/]+)(?:/|$)", normalized)
        if match:
            return match.group(1)
        stem = normalized.rsplit("/", 1)[-1]
        if stem.endswith(".md"):
            stem = stem[:-3]
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")
        if not slug:
            raise ValueError(f"cannot derive skill_slug from target_ref {target_ref!r}")
        return slug

    @staticmethod
    def _parse_utc_ms(value: str) -> int:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("trial_deadline must include a timezone")
        return int(parsed.astimezone(timezone.utc).timestamp() * 1000)


    def save_candidate(self, candidate: CandidateRecord) -> CandidateRecord:
        value = _copy_candidate(candidate)
        discovered_at = value.created_at_utc_ms if value.created_at_utc_ms is not None else self._now_ms()
        updated_at = value.updated_at_utc_ms if value.updated_at_utc_ms is not None else discovered_at
        slug = self._skill_slug(value.target_ref)
        with self.warehouse_store.transaction() as conn:
            self._trial_days(conn)
            existing_row = conn.execute("SELECT discovered_at_utc_ms FROM fact_candidate WHERE candidate_id = ?", (value.candidate_id,)).fetchone()
            effective_discovered = int(existing_row[0]) if existing_row is not None else discovered_at
            projected_bundle_id = None
            if value.evidence_bundle_id is not None:
                bundle_row = conn.execute(
                    "SELECT evidence_bundle_id FROM dwd_evidence_bundle "
                    "WHERE evidence_bundle_id = ? AND privacy_tier = ? AND scope_id = ?",
                    (value.evidence_bundle_id, value.privacy_tier, value.scope_id),
                ).fetchone()
                if bundle_row is not None:
                    projected_bundle_id = value.evidence_bundle_id
            if value.status in {
                "pending_eval", "scored_ready", "needs_owner_decision", "promoted_to_outcome",
            } and projected_bundle_id is None:
                raise ValueError(
                    f"{value.status} candidate requires a registered EvidenceBundle "
                    "with matching privacy scope"
                )
            warehouse_status = {
                "pending_eval": "draft_evidence",
                "privacy_blocked": "discovered",
            }.get(value.status, value.status)
            if value.status == "scored_ready" and projected_bundle_id is None:
                warehouse_status = "draft_evidence"
            outcome_id = None
            promoted_at = None
            if value.status == "promoted_to_outcome":
                outcome = conn.execute("SELECT outcome_id FROM fact_evolution_outcome WHERE candidate_id = ?", (value.candidate_id,)).fetchone()
                if outcome is None:
                    raise ValueError("Cannot save promoted_to_outcome candidate without an existing outcome in fact_evolution_outcome")
                outcome_id = str(outcome[0])
                promoted_at = max(effective_discovered, updated_at)
            expired_at = max(effective_discovered, updated_at) if value.status == "expired" else None
            wire_json = json.dumps(value.to_wire_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            conn.execute("""
                INSERT INTO fact_candidate (
                    candidate_id, origin_source, discovery_method, skill_slug, privacy_tier,
                    scope_id, target_kind, action_scope, requires_owner, taste_scope,
                    constraint_tier, status, jev_request_id, jev_band, owner_decision,
                    evidence_bundle_id, outcome_id, duration_ms, cost_usd, token_count,
                    discovered_at_utc_ms, owner_decided_at_utc_ms, promoted_at_utc_ms,
                    expired_at_utc_ms, event_date_cst, ingest_batch_id, wire_payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending',
                          ?, ?, 0, 0.0, 0, ?, NULL, ?, ?, ?, ?, ?)
                ON CONFLICT(candidate_id) DO UPDATE SET
                    origin_source = excluded.origin_source,
                    discovery_method = excluded.discovery_method,
                    skill_slug = excluded.skill_slug,
                    privacy_tier = excluded.privacy_tier,
                    scope_id = excluded.scope_id,
                    target_kind = excluded.target_kind,
                    action_scope = excluded.action_scope,
                    requires_owner = excluded.requires_owner,
                    taste_scope = excluded.taste_scope,
                    constraint_tier = excluded.constraint_tier,
                    status = excluded.status,
                    jev_request_id = excluded.jev_request_id,
                    jev_band = excluded.jev_band,
                    evidence_bundle_id = excluded.evidence_bundle_id,
                    outcome_id = excluded.outcome_id,
                    promoted_at_utc_ms = COALESCE(fact_candidate.promoted_at_utc_ms, excluded.promoted_at_utc_ms),
                    expired_at_utc_ms = COALESCE(fact_candidate.expired_at_utc_ms, excluded.expired_at_utc_ms),
                    wire_payload_json = excluded.wire_payload_json
                """, (
                    value.candidate_id, value.origin_source, value.discovery_method, slug,
                    value.privacy_tier, value.scope_id, value.target_kind, value.action_scope,
                    int(value.requires_owner), value.taste_scope, value.constraint_tier or "soft_advisory",
                    warehouse_status,
                    None if value.jev_precheck is None else value.jev_precheck.get("jevRequestId"),
                    None if value.jev_precheck is None else value.jev_precheck.get("band"),
                    projected_bundle_id, outcome_id, effective_discovered, promoted_at, expired_at,
                    utc_ms_to_cst_date(effective_discovered), self._BATCH_ID, wire_json,
                ))
            if existing_row is None and value.status == "discovered" and value.owner_cycle != "fast_heal":
                self._handoff_store.track_native_cycle(value)
        return _copy_candidate(value)

    def register_evidence_bundle(self, bundle_json: str, promotion_proof: object) -> str:
        """Persist a guard-promoted bundle using its authoritative local source batch."""
        if type(bundle_json) is not str:
            raise TypeError("bundle_json must be an exact string")
        try:
            payload = json.loads(bundle_json)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError("bundle_json must be valid JSON") from exc
        if not isinstance(payload, Mapping):
            raise ValueError("bundle_json must contain an object")

        bundle_id = payload.get("bundleId")
        _, existing = self.warehouse_store.query_readonly(
            """
            SELECT evidence_bundle_id, privacy_tier, scope_id, bundle_json, is_revoked
            FROM dwd_evidence_bundle
            WHERE evidence_bundle_id = ?
            """,
            (bundle_id,),
        )
        if existing:
            row = existing[0]
            if (
                row.get("bundle_json") == bundle_json
                and row.get("privacy_tier") == payload.get("privacyTier")
                and row.get("scope_id") == payload.get("scopeId")
                and int(row.get("is_revoked", 0) or 0) == 0
            ):
                return str(row["evidence_bundle_id"])
            raise ValueError("EvidenceBundle registration conflicts with an existing bundle")

        dossier = payload.get("dossier")
        session_key = dossier.get("sessionKey") if isinstance(dossier, Mapping) else None
        session_sk: int | None = None
        batch_id: str | None = None
        if isinstance(session_key, Mapping):
            _, sessions = self.warehouse_store.query_readonly(
                """
                SELECT s.session_sk, g.first_batch_id
                FROM fact_session AS s
                INNER JOIN ods_source_generation AS g
                    ON g.generation_id = s.source_generation_id
                WHERE s.device_id = ? AND s.agent_host = ?
                  AND s.external_session_id = ?
                """,
                (
                    session_key.get("deviceId"),
                    session_key.get("agentHost"),
                    session_key.get("externalSessionId"),
                ),
            )
            if not sessions:
                raise ValueError("EvidenceBundle source session is not present in the warehouse")
            session_sk = int(sessions[0]["session_sk"])
            batch_id = str(sessions[0]["first_batch_id"])
        if batch_id is None:
            artifacts = payload.get("artifacts")
            pointers = artifacts.get("rawPointers") if isinstance(artifacts, Mapping) else None
            if isinstance(pointers, list):
                for pointer in pointers:
                    if not isinstance(pointer, Mapping):
                        continue
                    raw_generation_id = pointer.get("sourceGenerationId")
                    try:
                        generation_id = int(raw_generation_id)
                    except (TypeError, ValueError):
                        continue
                    _, generations = self.warehouse_store.query_readonly(
                        "SELECT first_batch_id FROM ods_source_generation WHERE generation_id = ?",
                        (generation_id,),
                    )
                    if generations:
                        batch_id = str(generations[0]["first_batch_id"])
                        break
        if batch_id is None:
            raise ValueError("EvidenceBundle has no registered source ingest batch")
        register = getattr(self.warehouse_store, "register_evidence_bundle", None)
        if callable(register):
            return str(
                register(
                    bundle_json,
                    batch_id,
                    promotion_proof=promotion_proof,
                    source_session_sk=session_sk,
                )
            )
        return self.warehouse_store.record_evidence_bundle(
            bundle_json,
            batch_id,
            promotion_proof=promotion_proof,
            source_session_sk=session_sk,
        )

    @staticmethod
    def _candidate_from_row(row: Any) -> CandidateRecord:
        status = str(row["status"])
        wire: dict[str, Any] = {}
        raw_wire = row["wire_payload_json"] if "wire_payload_json" in row.keys() else None
        if isinstance(raw_wire, str) and raw_wire:
            parsed = json.loads(raw_wire)
            if isinstance(parsed, dict):
                wire = parsed
        wire_status = wire.get("status")
        status_aliases = {
            "pending_eval": "draft_evidence",
            "privacy_blocked": "discovered",
            "scored_ready": "draft_evidence",
        }
        if isinstance(wire_status, str) and status_aliases.get(wire_status, wire_status) == status:
            status = wire_status
        jev_precheck = wire.get("jevPrecheck")
        if not isinstance(jev_precheck, dict) or Draft202012SchemaValidator().validate(
            jev_precheck, "rsi-candidate.schema.json", "#/$defs/jevPrecheck"
        ):
            jev_precheck = None
        return CandidateRecord(
            candidate_id=str(row["candidate_id"]),
            origin_source=str(row["origin_source"]),
            discovery_method=str(row["discovery_method"]),
            scope_id=str(row["scope_id"]),
            target_kind=str(row["target_kind"]),
            target_ref=str(wire["targetRef"]) if isinstance(wire.get("targetRef"), str) else str(row["skill_slug"]),
            action_scope=str(row["action_scope"]),
            privacy_tier=str(row["privacy_tier"]),
            requires_owner=bool(row["requires_owner"]),
            imperative_rule=str(wire["imperativeRule"]) if isinstance(wire.get("imperativeRule"), str) else str(row["skill_slug"]),
            status=status,
            evidence_bundle_id=(
                str(row["evidence_bundle_id"])
                if row["evidence_bundle_id"] is not None
                else (
                    str(wire["evidenceBundleId"])
                    if isinstance(wire.get("evidenceBundleId"), str)
                    else None
                )
            ),
            scorer_result=wire.get("scorerResult") if isinstance(wire.get("scorerResult"), Mapping) else None,
            ttl_expires_at=wire.get("ttlExpiresAt"),
            ttl_expires_at_utc_ms=wire.get("ttlExpiresAtUtcMs"),
            created_at=wire.get("createdAt"),
            created_at_utc_ms=wire.get("createdAtUtcMs") if wire else int(row["discovered_at_utc_ms"]),
            updated_at=wire.get("updatedAt"),
            updated_at_utc_ms=wire.get("updatedAtUtcMs") if wire else int(row["discovered_at_utc_ms"]),
            evidence_refs=tuple(wire.get("evidenceRefs", ())),
            taste_scope=None if row["taste_scope"] is None else str(row["taste_scope"]),
            constraint_tier=wire.get("constraintTier") if wire else str(row["constraint_tier"]),
            jev_precheck=jev_precheck,
            confidence=wire.get("confidence", "unverified"),
            evidence_gaps=tuple(wire.get("evidenceGaps", ())),
            next_action=wire.get("nextAction", "escalate_l2_daily"),
            owner_cycle=wire.get("ownerCycle", "fast_heal"),
            attribution_status=wire.get("attributionStatus", "legacy_unverified"),
            evidence_summary=wire.get("evidenceSummary", {}),
            evaluation_input=wire.get("evaluationInput"),
            handoff_dedup_key=wire.get("handoffDedupKey"),
        )

    def get_candidate(self, candidate_id: str) -> CandidateRecord | None:
        with self.warehouse_store.transaction() as conn:
            row = conn.execute("SELECT * FROM fact_candidate WHERE candidate_id = ?", (candidate_id,)).fetchone()
        return None if row is None else self._candidate_from_row(row)

    def list_candidates(self, *, status: str | None = None, privacy_tier: str | None = None) -> tuple[CandidateRecord, ...]:
        with self.warehouse_store.transaction() as conn:
            rows = conn.execute("SELECT * FROM fact_candidate ORDER BY candidate_id").fetchall()
        records = tuple(self._candidate_from_row(row) for row in rows)
        return tuple(
            candidate
            for candidate in records
            if (status is None or candidate.status == status)
            and (privacy_tier is None or candidate.privacy_tier == privacy_tier)
        )

    def preview_pending_candidates(
        self,
        *,
        owner_cycle: str,
        limit: int = 5,
        now_utc_ms: int | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
        extra_candidates: tuple[CandidateRecord, ...] = (),
    ) -> tuple[CandidateRecord, ...]:
        with self.warehouse_store.transaction() as conn:
            rows = conn.execute("SELECT * FROM fact_candidate ORDER BY candidate_id").fetchall()
            candidates = tuple(self._candidate_from_row(row) for row in rows)
            return self._handoff_store.preview_pending_candidates(
                owner_cycle=owner_cycle,
                limit=limit,
                now_utc_ms=now_utc_ms,
                candidate_records=candidates,
                recoverable_candidate_ids=recoverable_candidate_ids,
                extra_candidates=extra_candidates,
            )

    def plan_daily_relay_lanes(
        self, *, limit: int = 5, now_utc_ms: int | None = None,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
        extra_candidates: tuple[CandidateRecord, ...] = (),
    ) -> dict[str, tuple[CandidateRecord, ...]]:
        return self._handoff_store.plan_daily_relay_lanes(
            limit=limit, now_utc_ms=now_utc_ms, candidate_records=self.list_candidates(),
            recoverable_candidate_ids=recoverable_candidate_ids, extra_candidates=extra_candidates,
        )

    def claim_candidate_handoff_batch(
        self,
        batch_id: str,
        owner_cycle: str,
        candidate_ids: tuple[str, ...] | list[str],
        *,
        now_utc_ms: int,
        lease_duration_ms: int = 300_000,
        recoverable_candidate_ids: set[str] | frozenset[str] = frozenset(),
    ) -> Mapping[str, Any]:
        with self.warehouse_store.transaction() as conn:
            rows = conn.execute("SELECT * FROM fact_candidate ORDER BY candidate_id").fetchall()
            candidates = tuple(self._candidate_from_row(row) for row in rows)
            return self._handoff_store.claim_candidate_handoff_batch(
                batch_id,
                owner_cycle,
                candidate_ids,
                now_utc_ms=now_utc_ms,
                lease_duration_ms=lease_duration_ms,
                candidate_records=candidates,
                recoverable_candidate_ids=recoverable_candidate_ids,
            )

    def record_relay_updates(
        self, candidate_ids: tuple[str, ...] | list[str], *, status_by_candidate: Mapping[str, str],
        now_utc_ms: int, batch_id: str | None = None,
        outcome_by_candidate: Mapping[str, str] | None = None,
        fingerprint_by_candidate: Mapping[str, str] | None = None,
        recovery_by_candidate: Mapping[str, str] | None = None,
        baseline_candidate_ids: frozenset[str] = frozenset(),
        deferred_candidate_ids: frozenset[str] = frozenset(),
    ) -> None:
        with self.warehouse_store.transaction() as conn:
            rows = conn.execute("SELECT * FROM fact_candidate ORDER BY candidate_id").fetchall()
            candidates = tuple(self._candidate_from_row(row) for row in rows)
        self._handoff_store.record_relay_updates(
            candidate_ids, status_by_candidate=status_by_candidate, now_utc_ms=now_utc_ms,
            batch_id=batch_id, outcome_by_candidate=outcome_by_candidate,
            fingerprint_by_candidate=fingerprint_by_candidate,
            recovery_by_candidate=recovery_by_candidate,
            baseline_candidate_ids=baseline_candidate_ids,
            deferred_candidate_ids=deferred_candidate_ids,
            candidate_records=candidates,
        )

    def load_evidence_bundle(
        self, bundle_id: str, *, privacy_tier: str, scope_id: str, guard: PrivacyGuard, resolver: Any,
    ) -> EvidenceBundle | None:
        _, rows = self.warehouse_store.query_readonly(
            """SELECT bundle_json, bundle_sha256 FROM dwd_evidence_bundle
               WHERE evidence_bundle_id = ? AND privacy_tier = ? AND scope_id = ?
                 AND is_revoked = 0 AND zero_pii_verified = 1 AND evidence_complete = 1 AND scorable = 1""",
            (bundle_id, privacy_tier, scope_id),
        )
        if not rows:
            return None
        bundle_json = rows[0]["bundle_json"]
        if not isinstance(bundle_json, str) or sha256(bundle_json.encode("utf-8")).hexdigest() != rows[0]["bundle_sha256"]:
            return None
        return _restore_persisted_bundle(bundle_json, privacy_tier=privacy_tier, scope_id=scope_id,
                                         guard=guard, resolver=resolver)

    def list_relays(self) -> tuple[Mapping[str, Any], ...]:
        return self._handoff_store.list_relays()

    def confirm_candidate_handoff_batch(
        self,
        batch_id: str,
        *,
        now_utc_ms: int | None = None,
    ) -> Mapping[str, Any]:
        with self.warehouse_store.transaction() as conn:
            rows = conn.execute("SELECT * FROM fact_candidate ORDER BY candidate_id").fetchall()
            candidates = tuple(self._candidate_from_row(row) for row in rows)
        return self._handoff_store.confirm_candidate_handoff_batch(
            batch_id,
            now_utc_ms=now_utc_ms,
            candidate_records=candidates,
        )

    def release_candidate_handoff_batch(self, batch_id: str) -> Mapping[str, Any]:
        return self._handoff_store.release_candidate_handoff_batch(batch_id)

    def recover_candidate_handoff_claims(self, *, now_utc_ms: int) -> tuple[str, ...]:
        return self._handoff_store.recover_candidate_handoff_claims(now_utc_ms=now_utc_ms)

    def candidate_l1_source_batch(self, candidate_id: str) -> str | None:
        return self._handoff_store.candidate_l1_source_batch(candidate_id)

    def candidate_handoff_cycles(self, candidate_id: str) -> tuple[str, ...]:
        return self._handoff_store.candidate_handoff_cycles(candidate_id)

    def _sync_events(self, conn: Any, entry: OutcomeLedgerEntry) -> None:
        for event in entry.events:
            existing = conn.execute(
                "SELECT event_id, outcome_id, event_seq, actor, reason, from_evaluation_state, "
                "to_evaluation_state, from_deployment_state, to_deployment_state, evidence_bundle_id, "
                "evidence_ref_json, occurred_at_utc_ms FROM fact_outcome_event WHERE event_id = ?",
                (event.event_id,),
            ).fetchone()
            if existing is not None:
                if str(existing["outcome_id"]) != entry.outcome_id or self._event_from_row(existing) != event:
                    raise ValueError(f"Conflicting replay or cross-outcome reuse for event_id {event.event_id!r}")
                continue
            conn.execute("""
                INSERT INTO fact_outcome_event (
                    event_id, outcome_id, event_seq, actor, has_reason, reason,
                    from_evaluation_state, to_evaluation_state, from_deployment_state,
                    to_deployment_state, evidence_bundle_id, has_evidence_ref,
                    evidence_ref_json, occurred_at_utc_ms, ingested_at_utc_ms,
                    ingest_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    event.event_id, entry.outcome_id, event.event_seq, event.actor,
                    int(event.reason is not None), event.reason,
                    event.from_evaluation_state, event.to_evaluation_state,
                    event.from_deployment_state, event.to_deployment_state,
                    event.evidence_bundle_id, int(event.evidence_ref is not None),
                    None if event.evidence_ref is None else self._json_text(event.evidence_ref),
                    event.occurred_at_utc_ms, self._now_ms(), self._BATCH_ID,
                ))

    @staticmethod
    def _event_from_row(row: Any) -> OutcomeEvent:
        return OutcomeEvent(
            event_id=str(row["event_id"]), event_seq=int(row["event_seq"]), actor=str(row["actor"]),
            from_evaluation_state=None if row["from_evaluation_state"] is None else str(row["from_evaluation_state"]),
            to_evaluation_state=str(row["to_evaluation_state"]),
            from_deployment_state=None if row["from_deployment_state"] is None else str(row["from_deployment_state"]),
            to_deployment_state=str(row["to_deployment_state"]),
            evidence_bundle_id=None if row["evidence_bundle_id"] is None else str(row["evidence_bundle_id"]),
            occurred_at_utc_ms=int(row["occurred_at_utc_ms"]),
            reason=None if row["reason"] is None else str(row["reason"]),
            evidence_ref=None if row["evidence_ref_json"] is None else json.loads(str(row["evidence_ref_json"])),
        )

    def _ensure_exposure_relation(self, conn: Any, entry: OutcomeLedgerEntry, exposure_id: str) -> None:
        existing = conn.execute(
            "SELECT 1 FROM fact_outcome_verification_exposure WHERE outcome_id = ? AND exposure_id = ?",
            (entry.outcome_id, exposure_id),
        ).fetchone()
        if existing is not None:
            return
        numeric_id = int(exposure_id) if re.fullmatch(r"[1-9][0-9]*", exposure_id) else None
        exposure = conn.execute("""
            SELECT skill_exposure_sk, exposure_natural_id, occurred_at_utc_ms
            FROM fact_skill_exposure
            WHERE (exposure_natural_id = ? OR (? IS NOT NULL AND skill_exposure_sk = ?))
              AND privacy_tier = ? AND scope_id = ?
            ORDER BY CASE WHEN exposure_natural_id = ? THEN 0 ELSE 1 END
            LIMIT 1
            """, (exposure_id, numeric_id, numeric_id, entry.privacy_tier, entry.scope_id, exposure_id)).fetchone()
        if exposure is None:
            raise ValueError(
                "Verification exposure does not exist in warehouse fact_skill_exposure "
                f"for exposure_id={exposure_id!r}, privacy_tier={entry.privacy_tier!r}, scope_id={entry.scope_id!r}"
            )
        skill_exposure_sk = int(exposure["skill_exposure_sk"])
        if conn.execute(
            "SELECT 1 FROM fact_outcome_verification_exposure WHERE outcome_id = ? AND skill_exposure_sk = ?",
            (entry.outcome_id, skill_exposure_sk),
        ).fetchone() is not None:
            return
        conn.execute("""
            INSERT INTO fact_outcome_verification_exposure (
                outcome_id, exposure_id, skill_exposure_sk, privacy_tier, scope_id,
                occurred_at_utc_ms, ingested_at_utc_ms, ingest_batch_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                entry.outcome_id, exposure_id, skill_exposure_sk,
                entry.privacy_tier, entry.scope_id, int(exposure["occurred_at_utc_ms"]),
                self._now_ms(), self._BATCH_ID,
            ))

    @staticmethod
    def _outcome_from_rows(conn: Any, row: Any) -> OutcomeLedgerEntry:
        outcome_id = str(row["outcome_id"])
        event_rows = conn.execute("""
            SELECT event_id, outcome_id, event_seq, actor, reason,
                   from_evaluation_state, to_evaluation_state, from_deployment_state,
                   to_deployment_state, evidence_bundle_id, evidence_ref_json,
                   occurred_at_utc_ms
            FROM fact_outcome_event WHERE outcome_id = ? ORDER BY event_seq
            """, (outcome_id,)).fetchall()
        events = tuple(SQLiteStateStoreAdapter._event_from_row(item) for item in event_rows)
        exposures = tuple(str(item[0]) for item in conn.execute(
            "SELECT exposure_id FROM fact_outcome_verification_exposure WHERE outcome_id = ? ORDER BY occurred_at_utc_ms, exposure_id",
            (outcome_id,),
        ).fetchall())
        evidence_refs = () if row["evidence_refs_json"] is None else tuple(json.loads(str(row["evidence_refs_json"])))
        return OutcomeLedgerEntry(
            outcome_id=outcome_id, candidate_id=str(row["candidate_id"]),
            origin_source=str(row["origin_source"]), privacy_tier=str(row["privacy_tier"]),
            scope_id=str(row["scope_id"]), target_kind=str(row["target_kind"]),
            action_scope=str(row["action_scope"]), requires_owner=bool(row["requires_owner"]),
            evidence_bundle_id=None if row["evidence_bundle_id"] is None else str(row["evidence_bundle_id"]),
            evaluation_state=str(row["evaluation_state"]), deployment_state=str(row["deployment_state"]),
            fixed_commit_sha=None if row["fixed_commit_sha"] is None else str(row["fixed_commit_sha"]),
            min_verification_samples=int(row["min_verification_samples"]),
            observed_samples=len(exposures), unique_exposure_ids=exposures,
            trial_deadline=str(row["trial_deadline_rfc3339"]),
            trial_policy_snapshot=TrialPolicySnapshot(
                auto_merge_blocked_by_trial=bool(row["auto_merge_blocked_by_trial"]),
                trial_period_days=int(row["trial_period_days"]), enforced_at_stage="pre_merge",
            ),
            events=events, created_at_utc_ms=int(row["observed_at_utc_ms"]),
            updated_at_utc_ms=int(row["updated_at_utc_ms"]),
            evidence_refs=evidence_refs, notes=None if row["notes"] is None else str(row["notes"]),
        )

    @staticmethod
    def _read_outcome(conn: Any, outcome_id: str) -> OutcomeLedgerEntry | None:
        row = conn.execute("SELECT * FROM fact_evolution_outcome WHERE outcome_id = ?", (outcome_id,)).fetchone()
        return None if row is None else SQLiteStateStoreAdapter._outcome_from_rows(conn, row)

    def save_outcome(self, entry: OutcomeLedgerEntry) -> OutcomeLedgerEntry:
        value = _copy_outcome(entry)
        observed_at = value.created_at_utc_ms if value.created_at_utc_ms is not None else self._now_ms()
        with self.warehouse_store.transaction() as conn:
            days, auto_merge_blocked = self._trial_policy(conn)
            existing = self._read_outcome(conn, value.outcome_id)
            _validate_outcome_upsert(existing, value)
            if existing is None:
                if (value.evaluation_state, value.deployment_state) != ("observed", "unchanged") and not value.events:
                    raise ValueError("advanced outcomes require real fact_outcome_event transitions")
                candidate = conn.execute("SELECT skill_slug FROM fact_candidate WHERE candidate_id = ?", (value.candidate_id,)).fetchone()
                if candidate is None:
                    raise ValueError(f"cannot derive skill_slug: candidate_id {value.candidate_id!r} is not in fact_candidate")
                slug = self._skill_slug(str(candidate[0]))
                trial_deadline_ms = self._parse_utc_ms(value.trial_deadline)
                conn.execute("""
                    INSERT INTO fact_evolution_outcome (
                        outcome_id, candidate_id, origin_source, skill_slug, privacy_tier,
                        scope_id, target_kind, action_scope, requires_owner,
                        baseline_skill_version_sk, target_skill_version_sk, rule_id,
                        evaluation_state, deployment_state, priority_rank,
                        min_verification_samples, observed_samples, fixed_commit_sha,
                        auto_merge_blocked_by_trial, evidence_bundle_id, event_date_cst,
                        observed_at_utc_ms, deployed_at_utc_ms, trial_deadline_utc_ms,
                        trial_deadline_rfc3339, trial_period_days, evidence_refs_json,
                        notes, verified_at_utc_ms, closed_at_utc_ms, ingest_batch_id,
                        updated_at_utc_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                              ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        value.outcome_id, value.candidate_id, value.origin_source, slug,
                        value.privacy_tier, value.scope_id, value.target_kind, value.action_scope,
                        int(value.requires_owner), None, None, None, "observed", "unchanged", 50,
                        value.min_verification_samples, 0, value.fixed_commit_sha,
                        auto_merge_blocked,
                        value.evidence_bundle_id, utc_ms_to_cst_date(observed_at), observed_at,
                        None, trial_deadline_ms, value.trial_deadline, days,
                        json.dumps([json.loads(self._json_text(ref)) for ref in value.evidence_refs], separators=(",", ":")) if value.evidence_refs else None,
                        value.notes, None, None, self._BATCH_ID, value.updated_at_utc_ms or observed_at,
                    ))
                for exposure_id in value.unique_exposure_ids:
                    self._ensure_exposure_relation(conn, value, exposure_id)
                self._sync_events(conn, value)
            else:
                # Publish verification prerequisites before exposure/event triggers inspect the parent.
                conn.execute("""
                    UPDATE fact_evolution_outcome SET
                        fixed_commit_sha = ?,
                        evidence_bundle_id = COALESCE(fact_evolution_outcome.evidence_bundle_id, ?),
                        trial_deadline_rfc3339 = ?, trial_deadline_utc_ms = ?, updated_at_utc_ms = ?
                    WHERE outcome_id = ?
                    """, (
                        value.fixed_commit_sha, value.evidence_bundle_id, value.trial_deadline,
                        self._parse_utc_ms(value.trial_deadline), self._now_ms(), value.outcome_id,
                    ))
                conn.execute("""
                    UPDATE fact_evolution_outcome SET
                        trial_period_days = ?, evidence_refs_json = ?, notes = ?
                    WHERE outcome_id = ?
                    """, (
                        days,
                        json.dumps([json.loads(self._json_text(ref)) for ref in value.evidence_refs], separators=(",", ":")) if value.evidence_refs else None,
                        value.notes, value.outcome_id,
                    ))
                for exposure_id in value.unique_exposure_ids:
                    self._ensure_exposure_relation(conn, value, exposure_id)
                self._sync_events(conn, value)
            persisted = self._read_outcome(conn, value.outcome_id)
        assert persisted is not None
        if (persisted.evaluation_state, persisted.deployment_state) != (value.evaluation_state, value.deployment_state):
            raise ValueError("OutcomeLedger events do not project the requested terminal state")
        return persisted

    def get_outcome(self, outcome_id: str) -> OutcomeLedgerEntry | None:
        with self.warehouse_store.transaction() as conn:
            return self._read_outcome(conn, outcome_id)

    def list_outcomes(self, *, evaluation_state: str | None = None, deployment_state: str | None = None) -> tuple[OutcomeLedgerEntry, ...]:
        with self.warehouse_store.transaction() as conn:
            ids = conn.execute("SELECT outcome_id FROM fact_evolution_outcome ORDER BY outcome_id").fetchall()
            values = tuple(self._read_outcome(conn, str(row[0])) for row in ids)
        return tuple(value for value in values if value is not None and (evaluation_state is None or value.evaluation_state == evaluation_state) and (deployment_state is None or value.deployment_state == deployment_state))

    def append_outcome_event(self, outcome_id: str, event: OutcomeEvent, *, new_evaluation_state: str | None = None, new_deployment_state: str | None = None) -> OutcomeLedgerEntry:
        with self.warehouse_store.transaction() as conn:
            current = self._read_outcome(conn, outcome_id)
            if current is None:
                raise KeyError(f"unknown outcome_id: {outcome_id}")
            updated = _append_event_entry(current, event, new_evaluation_state, new_deployment_state)
            if updated == current:
                return _copy_outcome(current)
            self._sync_events(conn, updated)
            persisted = self._read_outcome(conn, outcome_id)
        assert persisted is not None
        return persisted

    def record_verification_exposure(self, outcome_id: str, exposure_id: str) -> OutcomeLedgerEntry:
        with self.warehouse_store.transaction() as conn:
            current = self._read_outcome(conn, outcome_id)
            if current is None:
                raise KeyError(f"unknown outcome_id: {outcome_id}")
            _record_exposure_entry(current, exposure_id)
            self._ensure_exposure_relation(conn, current, exposure_id)
            persisted = self._read_outcome(conn, outcome_id)
        assert persisted is not None
        return persisted


__all__ = ["AtomicFlockFileStoreAdapter", "InMemoryStateStoreAdapter", "SQLiteStateStoreAdapter", "StateStore"]
