"""Fail-closed bridge from discovery observations to promoted evidence and scoring."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import (
    DraftPromotionError,
    EvidenceResolver,
    PrivacyGuard,
    PrivacyViolationError,
)
from rsi_eval.eval_engine import RSIEvalEngine

from .models import CandidateRecord
from .state_machine import EvolutionStateMachine


_LOGICAL_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


@dataclass(frozen=True, slots=True)
class EvidenceBridgeResult:
    candidate: CandidateRecord
    bundle: EvidenceBundle | None
    blocked_reason: str | None = None


class EvidenceInputError(ValueError):
    def __init__(self, gap: str):
        super().__init__(gap)
        self.gap = gap


def _stable_suffix(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]


def _safe_observation_id(value: object) -> str:
    if type(value) is not str or not _LOGICAL_ID_RE.fullmatch(value):
        raise EvidenceInputError("observation_id_missing_or_invalid")
    return value


def _count(value: object, field: str) -> int:
    if type(value) is not int or value < 0:
        raise EvidenceInputError(f"invalid_{field}")
    return value


class EvidenceBridge:
    """Promote only resolver-backed, privacy-checked observations for a candidate."""

    def __init__(
        self,
        state_machine: EvolutionStateMachine,
        *,
        eval_engine: RSIEvalEngine | None = None,
        privacy_guard: PrivacyGuard | None = None,
        evidence_resolver: EvidenceResolver | None = None,
        scorer_specs: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        if type(state_machine) is not EvolutionStateMachine:
            raise TypeError("state_machine must be an EvolutionStateMachine")
        self.state_machine = state_machine
        if eval_engine is not None and privacy_guard is not None:
            raise ValueError("provide either eval_engine or privacy_guard, not both")
        if eval_engine is None:
            guard = privacy_guard or PrivacyGuard()
            eval_engine = RSIEvalEngine(privacy_guard=guard)
        else:
            guard = privacy_guard or PrivacyGuard()
        self.eval_engine = eval_engine
        self.privacy_guard = guard
        self.evidence_resolver = evidence_resolver
        self.scorer_specs = tuple(scorer_specs)
        if any(not isinstance(spec, Mapping) for spec in self.scorer_specs):
            raise TypeError("scorer_specs must contain mappings")
        if len(self.scorer_specs) > 1:
            raise ValueError("one candidate bridge run accepts exactly one scorer spec")

    @staticmethod
    def _summary(observation: Mapping[str, Any], observation_id: str) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "observationCount": 1,
            "eventRefs": [
                f"event-{hashlib.sha256(observation_id.encode('utf-8')).hexdigest()[:16]}"
            ],
        }
        raw_tools = observation.get("tool_summary")
        if isinstance(raw_tools, Mapping):
            total = raw_tools.get("totalCalls", raw_tools.get("total_calls"))
            errors = raw_tools.get("errorCalls", raw_tools.get("error_calls"))
            if total is not None and errors is not None:
                total_count = _count(total, "tool_call_count")
                error_count = _count(errors, "tool_error_count")
                if error_count > total_count:
                    raise EvidenceInputError("invalid_tool_error_count")
                summary.update(
                    {
                        "sampleSize": total_count,
                        "denominator": total_count,
                        "errorEventCount": error_count,
                    }
                )
        return summary

    @staticmethod
    def build_draft(
        candidate: CandidateRecord,
        observation: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Create a stable draft using only fields supplied by one observation."""
        if not isinstance(observation, Mapping):
            raise EvidenceInputError("observation_missing")
        observation_id = _safe_observation_id(observation.get("observation_id"))
        device_id = observation.get("device_id")
        if type(device_id) is not str or not _LOGICAL_ID_RE.fullmatch(device_id):
            raise EvidenceInputError("device_id_missing_or_invalid")
        agent_host = observation.get("agent_host")
        session_id = observation.get("session_id")
        raw_pointers = observation.get("raw_pointers", ())
        if type(raw_pointers) not in (list, tuple):
            raise EvidenceInputError("raw_pointers_invalid")
        raw_pointers = [dict(pointer) for pointer in raw_pointers if isinstance(pointer, Mapping)]
        if len(raw_pointers) != len(observation.get("raw_pointers", ())):
            raise EvidenceInputError("raw_pointer_invalid")
        assembled_at = observation.get("assembled_at_utc_ms")
        if assembled_at is None:
            raise EvidenceInputError("assembled_at_missing")
        if type(assembled_at) is not int or assembled_at < 0:
            raise EvidenceInputError("assembled_at_invalid")

        dossier = {
            "schemaVersion": "rsi-spec/v1",
            "dossierId": f"dossier-{_stable_suffix(candidate.candidate_id, observation_id)}",
            "sessionKey": {
                "deviceId": device_id,
                "agentHost": agent_host,
                "externalSessionId": session_id,
            },
            "privacyTier": observation.get("privacy_tier"),
            "scopeId": observation.get("scope_id"),
            "userIntent": observation.get("user_intent"),
            "toolSummary": dict(observation.get("tool_summary", {}))
            if isinstance(observation.get("tool_summary", {}), Mapping)
            else observation.get("tool_summary"),
            "skillExposures": observation.get("skill_exposures", []),
            "rawPointers": raw_pointers,
            "observationIds": [observation_id],
            "zeroPiiVerified": False,
        }
        return {
            "schemaVersion": "rsi-spec/v1",
            "draftId": f"draft-{_stable_suffix(candidate.candidate_id, observation_id)}",
            "evalKind": "candidate_admission",
            "deviceId": device_id,
            "privacyTier": candidate.privacy_tier,
            "scopeId": candidate.scope_id,
            "sourceObservationIds": [observation_id],
            "dossier": dossier,
            "userIntent": observation.get("user_intent"),
            "toolEvents": observation.get("tool_events", []),
            "skillVersions": observation.get("skill_versions", []),
            "artifacts": {
                "diff": None,
                "verifyOutput": None,
                "rawPointers": raw_pointers,
            },
            "zeroPiiVerified": False,
            "scorable": False,
            "missingArtifacts": [],
            "assembledAtUtcMs": assembled_at,
        }

    def process(
        self,
        candidate_id: str,
        observation: Mapping[str, Any] | None,
    ) -> EvidenceBridgeResult:
        candidate = self.state_machine.store.get_candidate(candidate_id)
        if candidate is None:
            raise KeyError(f"unknown candidate_id: {candidate_id}")
        if candidate.status in (
            "privacy_blocked", "scored_ready", "needs_owner_decision",
            "promoted_to_outcome", "rejected", "expired",
        ):
            return EvidenceBridgeResult(candidate, None, "candidate_not_bridgeable")
        if candidate.status == "incomplete_evidence" and candidate.next_action == "close_unprovable":
            return EvidenceBridgeResult(candidate, None, "candidate_closed_unprovable")
        if isinstance(observation, Mapping) and (
            observation.get("privacy_tier") != candidate.privacy_tier
            or observation.get("scope_id") != candidate.scope_id
        ):
            blocked = self.state_machine.block_privacy(candidate_id, ("privacy_guard_rejected",))
            return EvidenceBridgeResult(blocked, None, "privacy_guard_rejected")
        if candidate.status == "pending_eval" and candidate.evidence_bundle_id is not None:
            if observation is not None:
                try:
                    if not isinstance(observation, Mapping):
                        raise EvidenceInputError("observation_invalid")
                    summary = self._summary(observation, _safe_observation_id(observation.get("observation_id")))
                except EvidenceInputError:
                    return EvidenceBridgeResult(candidate, None, "pending_eval_evidence_immutable")
                if candidate.to_wire_dict()["evidenceSummary"] != summary:
                    return EvidenceBridgeResult(candidate, None, "pending_eval_evidence_immutable")
            loader = getattr(self.state_machine.store, "load_evidence_bundle", None)
            bundle = loader(
                candidate.evidence_bundle_id, privacy_tier=candidate.privacy_tier,
                scope_id=candidate.scope_id, guard=self.privacy_guard, resolver=self.evidence_resolver,
            ) if callable(loader) else None
            if not self.scorer_specs:
                return EvidenceBridgeResult(candidate, bundle, "scorer_not_configured")
            if bundle is not None:
                if bundle.privacy_tier != candidate.privacy_tier or bundle.scope_id != candidate.scope_id:
                    return EvidenceBridgeResult(candidate, bundle, "privacy_scope_mismatch")
                if not (bundle.zero_pii_verified and bundle.evidence_complete and bundle.scorable):
                    return EvidenceBridgeResult(candidate, bundle, "persisted_bundle_incomplete")
                return self._score(candidate, bundle)
            if observation is None:
                return EvidenceBridgeResult(candidate, None, "persisted_bundle_missing_or_incomplete")
        if candidate.status == "incomplete_evidence":
            if observation is None:
                return EvidenceBridgeResult(candidate, None, "source_observation_missing")
            if candidate.attribution_status != "confirmed":
                return EvidenceBridgeResult(candidate, None, "attribution_not_confirmed")
            candidate = self.state_machine.resume_evidence_collection(candidate_id)
        if candidate.attribution_status != "confirmed":
            if candidate.attribution_status == "unattributed":
                action = "close_unprovable"
            elif (
                candidate.attribution_status == "dispatch_runtime_anomaly"
                and candidate.owner_cycle == "fast_heal"
            ):
                action = "park_incomplete_evidence"
            else:
                action = "escalate_l2_daily"
            parked = self.state_machine.park_incomplete_evidence(
                candidate_id,
                ("attribution_not_confirmed",),
                next_action=action,
            )
            return EvidenceBridgeResult(parked, None, "attribution_not_confirmed")
        if observation is None:
            parked = self.state_machine.park_incomplete_evidence(
                candidate_id,
                ("source_observation_missing",),
            )
            return EvidenceBridgeResult(parked, None, "source_observation_missing")
        if not isinstance(observation, Mapping):
            parked = self.state_machine.park_incomplete_evidence(
                candidate_id,
                ("observation_invalid",),
            )
            return EvidenceBridgeResult(parked, None, "observation_invalid")

        try:
            observation_id = _safe_observation_id(observation.get("observation_id"))
            summary = self._summary(observation, observation_id)
            if (
                candidate.status == "pending_eval"
                and candidate.to_wire_dict()["evidenceSummary"] != summary
            ):
                return EvidenceBridgeResult(
                    candidate,
                    None,
                    "pending_eval_evidence_immutable",
                )
            candidate = self.state_machine.record_evidence_summary(candidate_id, summary)
            draft = self.build_draft(candidate, observation)
        except EvidenceInputError as exc:
            parked = self.state_machine.park_incomplete_evidence(candidate_id, (exc.gap,))
            return EvidenceBridgeResult(parked, None, exc.gap)

        self.state_machine.attach_draft_evidence(candidate_id, draft["draftId"])
        draft_fingerprint = hashlib.sha256(
            json.dumps(draft, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        try:
            bundle = self.eval_engine.promote_draft(
                draft,
                evidence_resolver=self.evidence_resolver,
                bundle_id=f"bundle-{_stable_suffix(candidate_id, observation_id, draft_fingerprint)}",
            )
        except PrivacyViolationError:
            blocked = self.state_machine.block_privacy(
                candidate_id,
                ("privacy_guard_rejected",),
            )
            return EvidenceBridgeResult(blocked, None, "privacy_guard_rejected")
        except DraftPromotionError:
            parked = self.state_machine.park_incomplete_evidence(
                candidate_id,
                ("invalid_evidence_draft",),
            )
            return EvidenceBridgeResult(parked, None, "invalid_evidence_draft")

        if not (bundle.zero_pii_verified and bundle.evidence_complete and bundle.scorable):
            parked = self.state_machine.attach_evidence_and_score(candidate_id, bundle, None)
            return EvidenceBridgeResult(parked, bundle, "evidence_incomplete")

        register_bundle = getattr(self.state_machine.store, "register_evidence_bundle", None)
        if callable(register_bundle):
            bundle_json, promotion_proof = self.privacy_guard.issue_promotion_proof(bundle)
            try:
                register_bundle(bundle_json, promotion_proof)
            except ValueError as exc:
                gap = (
                    "source_observation_missing"
                    if "source session" in str(exc) or "source ingest batch" in str(exc)
                    else "evidence_bundle_persistence_failed"
                )
                parked = self.state_machine.park_incomplete_evidence(candidate_id, (gap,))
                return EvidenceBridgeResult(parked, bundle, gap)

        if not self.scorer_specs:
            scoring_input = {
                "inputKind": "evidence_bundle",
                "evidenceBundleId": bundle.bundle_id,
                "requestedTier": "L1_deterministic",
                "scorerConfiguration": "pending",
            }
            pending = self.state_machine.attach_pending_evaluation(
                candidate_id,
                bundle,
                scoring_input,
            )
            return EvidenceBridgeResult(pending, bundle)

        return self._score(candidate, bundle)

    def _score(self, candidate: CandidateRecord, bundle: EvidenceBundle) -> EvidenceBridgeResult:
        candidate_id = candidate.candidate_id
        report = self.eval_engine.run_l2_scorers(
            bundle,
            scorer_specs=self.scorer_specs,
        )
        result = report.scorer_results[0]
        if result.verdict == "scored":
            candidate = self.state_machine.attach_evidence_and_score(
                candidate_id,
                bundle,
                result,
            )
            return EvidenceBridgeResult(candidate, bundle)
        if result.verdict == "incomplete_evidence":
            parked = self.state_machine.park_incomplete_evidence(
                candidate_id,
                ("scorer_input_incomplete",),
            )
            return EvidenceBridgeResult(parked, bundle, "scorer_input_incomplete")

        if candidate.status == "pending_eval":
            return EvidenceBridgeResult(candidate, bundle, "scorer_error")
        pending = self.state_machine.attach_pending_evaluation(
            candidate_id,
            bundle,
            {
                "inputKind": "evidence_bundle",
                "evidenceBundleId": bundle.bundle_id,
                "requestedTier": "L1_deterministic",
                "scorerConfiguration": "retry_after_scorer_error",
            },
        )
        return EvidenceBridgeResult(pending, bundle, "scorer_error")


__all__ = ["EvidenceBridge", "EvidenceBridgeResult", "EvidenceInputError"]
