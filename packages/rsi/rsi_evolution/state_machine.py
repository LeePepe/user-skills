"""Fail-closed Candidate and OutcomeLedger state transitions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import time
from typing import Any

from rsi_control.evidence_models import EvidenceBundle, ScorerResult

from .models import CandidateRecord, OutcomeEvent, OutcomeLedgerEntry, TrialPolicySnapshot
from .state_store import StateStore

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_EVAL_TRANSITIONS = {
    "observed": {"confirmed", "inconclusive", "no_action"},
    "confirmed": {"intervened", "inconclusive", "no_action"},
    "intervened": {"awaiting_exposure", "inconclusive", "no_action"},
    "awaiting_exposure": {"preliminary", "inconclusive", "no_action"},
    "preliminary": {"verified", "inconclusive", "no_action"},
    "verified": {"inconclusive"},
    "inconclusive": set(),
    "no_action": set(),
}
_DEPLOY_TRANSITIONS = {
    "unchanged": {"pr_opened", "deploy_blocked"},
    "pr_opened": {"unchanged", "deployed", "deploy_blocked"},
    "deployed": {"rollback_requested", "reverted"},
    "rollback_requested": {"reverted", "rollback_blocked", "deployed"},
    "reverted": set(),
    "deploy_blocked": {"unchanged", "pr_opened"},
    "rollback_blocked": {"rollback_requested", "deployed"},
}
_SAFE_REASON_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _now_ms() -> int:
    return int(time.time() * 1000)


def _rfc3339(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


def _stable_id(prefix: str, payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}-{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


def _safe_gap_codes(gaps: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    codes: list[str] = []
    for gap in gaps:
        code = gap.split(":", 1)[0] if isinstance(gap, str) else ""
        codes.append(code if _SAFE_REASON_RE.fullmatch(code) else "evidence_gap")
    return tuple(dict.fromkeys(codes))


class EvolutionStateMachine:
    """Single facade over the injected canonical StateStore seam."""

    def __init__(self, store: StateStore) -> None:
        if store is None:
            raise TypeError("store is required")
        self.store = store

    @staticmethod
    def _require_status(candidate: CandidateRecord, expected: str) -> None:
        if candidate.status != expected:
            raise ValueError(
                f"illegal Candidate transition from {candidate.status!r}; expected {expected!r}"
            )

    def register_discovered(self, candidate: CandidateRecord) -> CandidateRecord:
        if type(candidate) is not CandidateRecord:
            raise TypeError("candidate must be an exact CandidateRecord")
        if candidate.status != "discovered" or candidate.scorer_result is not None:
            raise ValueError("discovery requires status='discovered' and scorer_result=None")
        existing = self.store.get_candidate(candidate.candidate_id)
        if existing is not None:
            discovery_fields = (
                "candidate_id", "origin_source", "discovery_method", "scope_id", "target_kind",
                "target_ref", "action_scope", "privacy_tier", "requires_owner", "imperative_rule",
                "owner_cycle", "attribution_status", "handoff_dedup_key",
            )
            if any(getattr(existing, field) != getattr(candidate, field) for field in discovery_fields):
                raise ValueError(f"candidate replay conflict for {candidate.candidate_id!r}")
            return existing
        return self.store.save_candidate(candidate)

    def confirm_attribution_from_evidence(
        self,
        candidate_id: str,
        evidence_summary: Mapping[str, Any],
    ) -> CandidateRecord:
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status not in {"discovered", "draft_evidence", "incomplete_evidence"}:
            raise ValueError(f"attribution cannot be confirmed from state {candidate.status!r}")
        if candidate.attribution_status not in {"pending_verification", "legacy_unverified", "confirmed"}:
            raise ValueError(f"attribution cannot be confirmed from {candidate.attribution_status!r}")
        if candidate.next_action == "close_unprovable":
            raise ValueError("closed unprovable candidates cannot be confirmed")
        if not isinstance(evidence_summary, Mapping):
            raise TypeError("evidence_summary must be a mapping")
        refs = evidence_summary.get("eventRefs")
        if type(refs) not in (list, tuple) or not refs or any(
            type(ref) is not str or not re.fullmatch(r"event-[0-9a-f]{16,64}", ref) for ref in refs
        ):
            raise ValueError("attribution confirmation requires valid eventRefs")
        updated = replace(candidate, attribution_status="confirmed", evidence_summary=evidence_summary)
        return self.store.save_candidate(updated)

    def record_evidence_summary(
        self,
        candidate_id: str,
        evidence_summary: Mapping[str, Any],
    ) -> CandidateRecord:
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status == "pending_eval":
            if candidate.evidence_summary != replace(candidate, evidence_summary=evidence_summary).evidence_summary:
                raise ValueError("pending evaluation evidence summary is immutable")
            return candidate
        if candidate.status not in ("discovered", "draft_evidence"):
            raise ValueError(f"cannot update evidence summary in state {candidate.status!r}")
        return self.store.save_candidate(replace(candidate, evidence_summary=evidence_summary))

    def resume_evidence_collection(self, candidate_id: str) -> CandidateRecord:
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status != "incomplete_evidence":
            raise ValueError("only incomplete_evidence candidates can resume evidence collection")
        if candidate.next_action == "close_unprovable":
            raise ValueError("closed unprovable candidates require an owner decision to reopen")
        if candidate.attribution_status != "confirmed":
            raise ValueError("evidence collection requires confirmed attribution")
        return self.store.save_candidate(
            replace(
                candidate,
                status="draft_evidence",
                evidence_bundle_id=None,
                scorer_result=None,
                evidence_gaps=(),
                next_action="escalate_l2_daily",
                owner_cycle="daily",
                evaluation_input=None,
            )
        )

    def attach_draft_evidence(self, candidate_id: str, draft_or_bundle_id: str) -> CandidateRecord:
        if not isinstance(candidate_id, str) or not candidate_id.strip():
            raise ValueError("candidate_id must be non-empty")
        if not isinstance(draft_or_bundle_id, str) or not draft_or_bundle_id.strip():
            raise ValueError("draft_or_bundle_id must be non-empty")
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status in ("rejected", "expired", "privacy_blocked"):
            raise ValueError(f"cannot attach draft evidence to terminal candidate state {candidate.status!r}")
        if candidate.status != "discovered":
            return candidate
        self._require_status(candidate, "discovered")
        return self.store.save_candidate(replace(candidate, status="draft_evidence"))

    def park_incomplete_evidence(
        self,
        candidate_id: str,
        evidence_gaps: tuple[str, ...] | list[str],
        *,
        next_action: str = "escalate_l2_daily",
    ) -> CandidateRecord:
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status in ("rejected", "expired", "promoted_to_outcome", "privacy_blocked"):
            raise ValueError(f"cannot park candidate in state {candidate.status!r}")
        gaps = _safe_gap_codes(evidence_gaps)
        if not gaps:
            raise ValueError("incomplete evidence requires at least one concrete evidence gap")
        return self.store.save_candidate(
            replace(
                candidate,
                status="incomplete_evidence",
                scorer_result=None,
                evidence_gaps=gaps,
                next_action=next_action,
                owner_cycle=(
                    "daily"
                    if next_action == "escalate_l2_daily"
                    else candidate.owner_cycle
                ),
                evaluation_input=None,
            )
        )

    def block_privacy(
        self,
        candidate_id: str,
        reasons: tuple[str, ...] | list[str],
    ) -> CandidateRecord:
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status in ("rejected", "expired", "promoted_to_outcome"):
            raise ValueError(f"cannot privacy-block candidate in state {candidate.status!r}")
        gaps = _safe_gap_codes(reasons)
        if not gaps:
            raise ValueError("privacy block requires an explicit reason")
        return self.store.save_candidate(
            replace(
                candidate,
                status="privacy_blocked",
                evidence_bundle_id=None,
                scorer_result=None,
                evidence_gaps=gaps,
                next_action="park_privacy_blocked",
                evaluation_input=None,
            )
        )

    def attach_pending_evaluation(
        self,
        candidate_id: str,
        bundle: EvidenceBundle,
        evaluation_input: Mapping[str, Any],
    ) -> CandidateRecord:
        if type(bundle) is not EvidenceBundle:
            raise TypeError("bundle must be an exact EvidenceBundle")
        if not isinstance(evaluation_input, Mapping):
            raise TypeError("evaluation_input must be a mapping")
        if evaluation_input.get("evidenceBundleId") != bundle.bundle_id:
            raise ValueError("evaluation_input must identify the promoted EvidenceBundle")
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if bundle.privacy_tier != candidate.privacy_tier or bundle.scope_id != candidate.scope_id:
            raise ValueError("EvidenceBundle privacy tier and scope must match the candidate")
        if not (bundle.scorable and bundle.evidence_complete and bundle.zero_pii_verified):
            return self.park_incomplete_evidence(
                candidate_id,
                _safe_gap_codes(tuple(bundle.missing_artifacts)) or ("bundle_not_scorable",),
            )
        if candidate.status == "pending_eval":
            if candidate.evidence_bundle_id != bundle.bundle_id:
                raise ValueError("pending evaluation replay conflicts with its EvidenceBundle")
            if dict(candidate.evaluation_input or {}) != dict(evaluation_input):
                raise ValueError("pending evaluation replay conflicts with its scoring input")
            return candidate
        self._require_status(candidate, "draft_evidence")
        return self.store.save_candidate(
            replace(
                candidate,
                status="pending_eval",
                evidence_bundle_id=bundle.bundle_id,
                scorer_result=None,
                evaluation_input=evaluation_input,
                evidence_gaps=(),
                next_action="escalate_l2_daily",
                owner_cycle="daily",
            )
        )

    def attach_evidence_and_score(
        self,
        candidate_id: str,
        bundle: EvidenceBundle,
        scorer_result: ScorerResult | None,
        *,
        review_requested: bool = False,
    ) -> CandidateRecord:
        if type(bundle) is not EvidenceBundle:
            raise TypeError("bundle must be an exact EvidenceBundle")
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if bundle.privacy_tier != candidate.privacy_tier or bundle.scope_id != candidate.scope_id:
            raise ValueError("EvidenceBundle privacy tier and scope must match the candidate")
        if candidate.status in (
            "incomplete_evidence", "scored_ready", "needs_owner_decision", "promoted_to_outcome"
        ):
            if candidate.evidence_bundle_id != bundle.bundle_id:
                raise ValueError("evidence replay conflicts with the candidate's attached bundle")
            incoming_wire = None
            if scorer_result is not None:
                if type(scorer_result) is not ScorerResult:
                    raise TypeError("scorer_result must be an exact ScorerResult or None")
                incoming_wire = scorer_result.to_wire_dict()
            if incoming_wire != candidate.scorer_result:
                raise ValueError("scorer replay conflicts with the candidate's stored scorer result")
            return candidate
        if candidate.status == "privacy_blocked":
            raise ValueError("cannot score a privacy-blocked candidate")
        if candidate.status not in ("draft_evidence", "pending_eval"):
                raise ValueError(
                    f"illegal Candidate transition from {candidate.status!r}; expected 'draft_evidence' or 'pending_eval'"
                )
        if (
            bundle.scorable is not True
            or bundle.evidence_complete is not True
            or bundle.zero_pii_verified is not True
        ):
            wire_result = None
            if scorer_result is not None:
                if type(scorer_result) is not ScorerResult or scorer_result.verdict != "incomplete_evidence":
                    raise ValueError("incomplete evidence only permits an incomplete_evidence scorer result")
                wire_result = scorer_result.to_wire_dict()
            return self.store.save_candidate(
                replace(
                    candidate,
                    status="incomplete_evidence",
                    evidence_bundle_id=bundle.bundle_id,
                    scorer_result=wire_result,
                    evidence_gaps=_safe_gap_codes(tuple(bundle.missing_artifacts)) or ("bundle_not_scorable",),
                    next_action="escalate_l2_daily",
                    owner_cycle="daily",
                    evaluation_input=None,
                )
            )
        if type(scorer_result) is not ScorerResult or scorer_result.verdict != "scored":
            raise ValueError("complete evidence requires a valid scored ScorerResult")
        needs_owner = candidate.requires_owner or (review_requested and scorer_result.passed is not True)
        return self.store.save_candidate(
            replace(
                candidate,
                status="needs_owner_decision" if needs_owner else "scored_ready",
                evidence_bundle_id=bundle.bundle_id,
                scorer_result=scorer_result.to_wire_dict(),
                evidence_gaps=(),
                next_action="owner_decision" if needs_owner else "auto_route",
                evaluation_input=None,
            )
        )

    def _create_outcome_entry(
        self,
        candidate: CandidateRecord,
        outcome_id: str,
        *,
        occurred_at_utc_ms: int,
        min_verification_samples: int,
        trial_period_days: int,
    ) -> OutcomeLedgerEntry:
        if type(min_verification_samples) is not int or min_verification_samples < 5:
            raise ValueError("min_verification_samples must be an integer >= 5")
        if trial_period_days != 14:
            raise ValueError("active trial lock requires the fixed 2-week trial period")
        deadline = occurred_at_utc_ms + trial_period_days * 24 * 60 * 60 * 1000
        return OutcomeLedgerEntry(
            outcome_id=outcome_id,
            candidate_id=candidate.candidate_id,
            origin_source=candidate.origin_source,
            privacy_tier=candidate.privacy_tier,
            scope_id=candidate.scope_id,
            target_kind=candidate.target_kind,
            action_scope=candidate.action_scope,
            requires_owner=candidate.requires_owner,
            evidence_bundle_id=candidate.evidence_bundle_id,
            evaluation_state="observed",
            deployment_state="unchanged",
            fixed_commit_sha=None,
            min_verification_samples=min_verification_samples,
            observed_samples=0,
            unique_exposure_ids=(),
            trial_deadline=_rfc3339(deadline),
            trial_policy_snapshot=TrialPolicySnapshot(True, 14, "pre_merge"),
            events=(),
            evidence_refs=candidate.evidence_refs,
            created_at_utc_ms=occurred_at_utc_ms,
            updated_at_utc_ms=occurred_at_utc_ms,
        )

    def create_outcome(
        self,
        candidate_id: str,
        outcome_id: str,
        *,
        occurred_at_utc_ms: int | None = None,
        min_verification_samples: int = 5,
        trial_period_days: int = 14,
        owner_approved: bool = False,
    ) -> OutcomeLedgerEntry:
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        requires_approval = candidate.requires_owner or candidate.status == "needs_owner_decision"
        if requires_approval and owner_approved is not True:
            raise ValueError("owner approval is required for this candidate")
        if candidate.status == "promoted_to_outcome":
            existing = self.store.get_outcome(outcome_id)
            if existing is None or existing.candidate_id != candidate_id:
                raise ValueError("promoted candidate replay conflicts with outcome linkage")
            return existing
        if candidate.status not in ("scored_ready", "needs_owner_decision"):
            raise ValueError("outcomes require a scored-ready or owner-approved candidate")
        now = _now_ms() if occurred_at_utc_ms is None else occurred_at_utc_ms
        entry = self._create_outcome_entry(
            candidate,
            outcome_id,
            occurred_at_utc_ms=now,
            min_verification_samples=min_verification_samples,
            trial_period_days=trial_period_days,
        )
        existing = self.store.get_outcome(outcome_id)
        if existing is not None:
            if existing != entry:
                raise ValueError("outcome replay conflict")
            # Recover the second half of a crash between save_outcome and save_candidate.
            self.store.save_candidate(replace(candidate, status="promoted_to_outcome"))
            return existing
        saved = self.store.save_outcome(entry)
        self.store.save_candidate(replace(candidate, status="promoted_to_outcome"))
        return saved

    def promote_to_outcome(
        self,
        candidate_id: str,
        outcome_id: str,
        *,
        owner_approved: bool = False,
        occurred_at_utc_ms: int | None = None,
        min_verification_samples: int = 5,
        trial_period_days: int = 14,
    ) -> CandidateRecord:
        existing_candidate = self.store.get_candidate(candidate_id)
        if existing_candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if (existing_candidate.requires_owner or existing_candidate.status == "needs_owner_decision") and owner_approved is not True:
            raise ValueError("owner approval is required for this candidate")
        if existing_candidate.status == "promoted_to_outcome":
            outcome = self.store.get_outcome(outcome_id)
            if outcome is None or outcome.candidate_id != candidate_id:
                raise ValueError("promoted candidate replay conflicts with outcome linkage")
            return existing_candidate
        self.create_outcome(
            candidate_id,
            outcome_id,
            occurred_at_utc_ms=occurred_at_utc_ms,
            min_verification_samples=min_verification_samples,
            trial_period_days=trial_period_days,
            owner_approved=owner_approved,
        )
        candidate = self.store.get_candidate(candidate_id)
        assert candidate is not None
        return candidate

    def reject_candidate(self, candidate_id: str, reason: str) -> CandidateRecord:
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be non-empty")
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status == "rejected":
            return candidate
        if candidate.status in ("promoted_to_outcome", "expired"):
            raise ValueError(f"cannot reject terminal candidate in state {candidate.status!r}")
        return self.store.save_candidate(replace(candidate, status="rejected"))

    def expire_candidate(self, candidate_id: str, now_utc_ms: int) -> CandidateRecord:
        if type(now_utc_ms) is not int or now_utc_ms < 0:
            raise ValueError("now_utc_ms must be a non-negative exact int")
        candidate = self.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status == "expired":
            return candidate
        if candidate.status in ("promoted_to_outcome", "rejected"):
            raise ValueError(f"cannot expire terminal candidate in state {candidate.status!r}")
        if candidate.ttl_expires_at_utc_ms is None or now_utc_ms < candidate.ttl_expires_at_utc_ms:
            raise ValueError("candidate TTL has not expired")
        return self.store.save_candidate(replace(candidate, status="expired"))

    def transition_outcome(
        self,
        outcome_id: str,
        to_evaluation_state: str,
        to_deployment_state: str,
        actor: str,
        evidence_bundle_id: str,
        occurred_at_utc_ms: int,
        reason: str,
        fixed_commit_sha: str | None = None,
    ) -> OutcomeLedgerEntry:
        entry = self.store.get_outcome(outcome_id)
        if entry is None:
            raise KeyError(f"unknown outcome_id: {outcome_id}")
        if fixed_commit_sha is not None and not _SHA40_RE.fullmatch(fixed_commit_sha):
            raise ValueError("fixed_commit_sha must be exact 40-character lowercase hex")
        for prior in entry.events:
            if (
                prior.to_evaluation_state == to_evaluation_state
                and prior.to_deployment_state == to_deployment_state
                and prior.actor == actor
                and prior.evidence_bundle_id == evidence_bundle_id
                and prior.occurred_at_utc_ms == occurred_at_utc_ms
                and prior.reason == reason
            ):
                if fixed_commit_sha is not None and entry.fixed_commit_sha != fixed_commit_sha:
                    raise ValueError("conflicting fixed_commit_sha on duplicate outcome event replay")
                return entry
        if entry.trial_policy_snapshot.auto_merge_blocked_by_trial is not True:
            raise ValueError("active trial auto-merge lock cannot be overridden")
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("actor must be non-empty")
        if evidence_bundle_id != entry.evidence_bundle_id:
            raise ValueError("evidence_bundle_id is immutable for an outcome")
        if to_evaluation_state not in _EVAL_TRANSITIONS:
            raise ValueError(f"unknown evaluation state: {to_evaluation_state!r}")
        if to_deployment_state not in _DEPLOY_TRANSITIONS:
            raise ValueError(f"unknown deployment state: {to_deployment_state!r}")
        if (to_evaluation_state, to_deployment_state) == (entry.evaluation_state, entry.deployment_state):
            return entry
        if to_evaluation_state != entry.evaluation_state and to_evaluation_state not in _EVAL_TRANSITIONS[entry.evaluation_state]:
            raise ValueError("illegal evaluation-axis transition")
        if (
            entry.evaluation_state == "verified"
            and to_evaluation_state == "inconclusive"
            and to_deployment_state not in ("rollback_requested", "reverted")
        ):
            raise ValueError("verified can become inconclusive only during rollback")
        if to_deployment_state != entry.deployment_state and to_deployment_state not in _DEPLOY_TRANSITIONS[entry.deployment_state]:
            raise ValueError("illegal deployment-axis transition")
        effective_sha = fixed_commit_sha if fixed_commit_sha is not None else entry.fixed_commit_sha
        if fixed_commit_sha is not None and entry.fixed_commit_sha is not None and entry.fixed_commit_sha != fixed_commit_sha:
            raise ValueError("fixed_commit_sha conflicts with the outcome's existing fixed commit")
        if to_evaluation_state in ("preliminary", "verified"):
            if to_deployment_state != "deployed":
                raise ValueError("preliminary/verified require deployment_state='deployed'")
            if effective_sha is None:
                raise ValueError("preliminary/verified require fixed_commit_sha")
            if entry.observed_samples < entry.min_verification_samples:
                raise ValueError("preliminary/verified require sufficient verification samples")
        event_id = _stable_id(
            "outcome-event",
            {
                "outcomeId": outcome_id,
                "fromEvaluation": entry.evaluation_state,
                "toEvaluation": to_evaluation_state,
                "fromDeployment": entry.deployment_state,
                "toDeployment": to_deployment_state,
                "actor": actor,
                "at": occurred_at_utc_ms,
                "reason": reason,
                "sha": effective_sha,
            },
        )
        first_event = not entry.events
        event = OutcomeEvent(
            event_id=event_id,
            event_seq=len(entry.events) + 1,
            actor=actor,
            from_evaluation_state=None if first_event else entry.evaluation_state,
            to_evaluation_state=to_evaluation_state,
            from_deployment_state=None if first_event else entry.deployment_state,
            to_deployment_state=to_deployment_state,
            evidence_bundle_id=evidence_bundle_id,
            occurred_at_utc_ms=occurred_at_utc_ms,
            reason=reason,
        )
        projected = replace(entry, fixed_commit_sha=effective_sha, updated_at_utc_ms=occurred_at_utc_ms)
        if projected != entry:
            self.store.save_outcome(projected)
        return self.store.append_outcome_event(
            outcome_id,
            event,
            new_evaluation_state=to_evaluation_state,
            new_deployment_state=to_deployment_state,
        )

    def record_verification_exposure(self, outcome_id: str, exposure_id: str) -> OutcomeLedgerEntry:
        return self.store.record_verification_exposure(outcome_id, exposure_id)


__all__ = ["EvolutionStateMachine"]
