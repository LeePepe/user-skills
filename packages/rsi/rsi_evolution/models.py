"""Immutable, wire-aligned RSI evolution models."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
import json
import math
import re
from typing import Any

SCHEMA_VERSION = "rsi-spec/v1"
CANDIDATE_STATUSES: tuple[str, ...] = (
    "discovered",
    "draft_evidence",
    "incomplete_evidence",
    "scored_ready",
    "needs_owner_decision",
    "promoted_to_outcome",
    "rejected",
    "expired",
    "pending_eval",
    "privacy_blocked",
)
OWNER_CYCLES: tuple[str, ...] = ("fast_heal", "daily", "weekly", "monthly")
NEXT_ACTIONS: tuple[str, ...] = (
    "auto_route",
    "escalate_l2_daily",
    "park_incomplete_evidence",
    "park_privacy_blocked",
    "owner_decision",
    "close_unprovable",
)
ATTRIBUTION_STATUSES: tuple[str, ...] = (
    "confirmed",
    "pending_verification",
    "legacy_unverified",
    "dispatch_runtime_anomaly",
    "unattributed",
)
_ANON_EVENT_REF_RE = re.compile(r"^event-[0-9a-f]{16,64}$")
_HANDOFF_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_EVIDENCE_GAP_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
EVALUATION_STATES: tuple[str, ...] = (
    "observed",
    "confirmed",
    "intervened",
    "awaiting_exposure",
    "preliminary",
    "verified",
    "inconclusive",
    "no_action",
)
DEPLOYMENT_STATES: tuple[str, ...] = (
    "unchanged",
    "pr_opened",
    "deployed",
    "rollback_requested",
    "reverted",
    "deploy_blocked",
    "rollback_blocked",
)
ORIGIN_SOURCES = ("fast_sql", "slow_semantic", "skillopt_mine", "info_flow", "manual")
DISCOVERY_METHODS = (
    "deterministic_sql",
    "semantic_dossier_miner",
    "skillopt_readonly",
    "info_flow_scanner",
    "human_manual",
)
TARGET_KINDS = (
    "public_skill",
    "private_work_skill",
    "repo_agents_md",
    "whole_skill_create",
    "whole_skill_retire",
)
ACTION_SCOPES = ("in_skill_autonomous", "create_new_skill", "retire_whole_skill")
PRIVACY_TIERS = ("work", "single_repo", "public")
TASTE_SCOPES = ("universal_taste", "product_taste", "one_off_context")
CONSTRAINT_TIERS = ("hard_baseline", "soft_advisory", "shadow_trial")
_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")


def _nonempty(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _enum(value: object, allowed: tuple[str, ...], name: str) -> None:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {allowed!r}, got {value!r}")


def _freeze_json(value: object) -> object:
    if isinstance(value, Mapping):
        return _FrozenJSONMapping({str(k): _freeze_json(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item) for item in value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"wire value must be JSON-compatible, got {type(value).__name__}")


def _thaw_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _thaw_json(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


class _FrozenJSONMapping(Mapping[str, Any]):
    """A recursively frozen mapping that still compares like a normal dict."""

    __slots__ = ("__data",)

    def __init__(self, data: Mapping[str, object]) -> None:
        object.__setattr__(self, "_FrozenJSONMapping__data", dict(data))

    def __getitem__(self, key: str) -> Any:
        return self.__data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.__data)

    def __len__(self) -> int:
        return len(self.__data)

    def __repr__(self) -> str:
        return repr(dict(self.__data))


def _wire_mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")
    frozen = _freeze_json(value)
    assert isinstance(frozen, Mapping)
    return frozen


def _exact_str(value: object, name: str) -> str:
    if type(value) is not str:
        raise TypeError(f"{name} must be an exact string")
    return value


def _optional_exact_str(value: object, name: str) -> str | None:
    return None if value is None else _exact_str(value, name)


def _exact_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an exact integer")
    return value


def _optional_exact_int(value: object, name: str) -> int | None:
    return None if value is None else _exact_int(value, name)


def _exact_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be an exact bool")
    return value


def _validate_scorer_result(value: Mapping[str, Any]) -> None:
    verdict = _exact_str(value.get("verdict"), "scorer_result.verdict")
    if verdict not in ("scored", "incomplete_evidence", "error"):
        raise ValueError(f"invalid scorer_result verdict: {verdict!r}")
    _exact_str(value.get("scorerSlug"), "scorer_result.scorerSlug")
    score = value.get("score")
    passing = value.get("passingScore")
    passed = value.get("passed")
    label = value.get("label")
    if score is not None and (type(score) not in (int, float) or not math.isfinite(score)):
        raise TypeError("scorer_result.score must be a finite number or null")
    if passing is not None and (type(passing) not in (int, float) or not math.isfinite(passing)):
        raise TypeError("scorer_result.passingScore must be a finite number or null")
    if passed is not None and type(passed) is not bool:
        raise TypeError("scorer_result.passed must be an exact bool or null")
    if label is not None:
        _exact_str(label, "scorer_result.label")
    if verdict == "scored":
        if score is None or passing is None or passed is None or not label:
            raise ValueError("scored scorer_result requires score, passingScore, passed, and label")
        if not 0 <= score <= 1 or not 0 <= passing <= 1:
            raise ValueError("scorer_result score and passingScore must be in [0, 1]")
        if passed is not (score >= passing):
            raise ValueError("scorer_result passed must equal (score >= passingScore)")
    elif score is not None or passed is not None:
        raise ValueError(f"scorer_result verdict={verdict!r} requires null score and passed")


def _validate_scope(privacy_tier: str, scope_id: str) -> None:
    _enum(privacy_tier, PRIVACY_TIERS, "privacy_tier")
    _nonempty(scope_id, "scope_id")
    if privacy_tier == "public" and scope_id != "global_public":
        raise ValueError("public privacy_tier requires scope_id='global_public'")
    if privacy_tier != "public" and scope_id == "global_public":
        raise ValueError("non-public privacy_tier cannot use scope_id='global_public'")
    if scope_id == "work_quarantine" and privacy_tier != "work":
        raise ValueError("scope_id='work_quarantine' is reserved for privacy_tier='work'")


def _validate_target_action(
    target_kind: str,
    action_scope: str,
    requires_owner: bool,
    privacy_tier: str,
) -> None:
    _enum(target_kind, TARGET_KINDS, "target_kind")
    _enum(action_scope, ACTION_SCOPES, "action_scope")
    expected: tuple[str, bool]
    if target_kind == "public_skill":
        if privacy_tier != "public":
            raise ValueError("target_kind='public_skill' requires privacy_tier='public'")
        expected = ("in_skill_autonomous", False)
    elif target_kind == "private_work_skill":
        if privacy_tier != "work":
            raise ValueError("target_kind='private_work_skill' requires privacy_tier='work'")
        expected = ("in_skill_autonomous", False)
    elif target_kind == "repo_agents_md":
        expected = ("in_skill_autonomous", False)
    elif target_kind == "whole_skill_create":
        expected = ("create_new_skill", True)
    else:
        expected = ("retire_whole_skill", True)
    if action_scope != expected[0] or requires_owner is not expected[1]:
        raise ValueError(
            f"target_kind={target_kind!r} requires action_scope={expected[0]!r} "
            f"and requires_owner={expected[1]!r}"
        )
    if action_scope in ("create_new_skill", "retire_whole_skill") and requires_owner is not True:
        raise ValueError(f"{action_scope} physically requires requires_owner=True")
    if action_scope == "in_skill_autonomous" and requires_owner is not False:
        raise ValueError("in_skill_autonomous physically requires requires_owner=False")


@dataclass(frozen=True, slots=True)
class CandidateRecord:
    candidate_id: str
    origin_source: str
    discovery_method: str
    scope_id: str
    target_kind: str
    target_ref: str
    action_scope: str
    privacy_tier: str
    requires_owner: bool
    imperative_rule: str
    status: str
    evidence_bundle_id: str | None = None
    scorer_result: Mapping[str, Any] | None = None
    schema_version: str = SCHEMA_VERSION
    ttl_expires_at: str | None = None
    ttl_expires_at_utc_ms: int | None = None
    created_at: str | None = None
    created_at_utc_ms: int | None = None
    updated_at: str | None = None
    updated_at_utc_ms: int | None = None
    evidence_refs: tuple[Mapping[str, Any], ...] = ()
    taste_scope: str | None = None
    constraint_tier: str | None = None
    jev_precheck: Mapping[str, Any] | None = None
    confidence: float | str = "unverified"
    evidence_gaps: tuple[str, ...] = ()
    next_action: str = "escalate_l2_daily"
    owner_cycle: str = "fast_heal"
    attribution_status: str = "legacy_unverified"
    evidence_summary: Mapping[str, Any] | None = None
    evaluation_input: Mapping[str, Any] | None = None
    handoff_dedup_key: str | None = None

    def __post_init__(self) -> None:
        _nonempty(self.candidate_id, "candidate_id")
        _enum(self.schema_version, (SCHEMA_VERSION,), "schema_version")
        _enum(self.origin_source, ORIGIN_SOURCES, "origin_source")
        _enum(self.discovery_method, DISCOVERY_METHODS, "discovery_method")
        _nonempty(self.target_ref, "target_ref")
        _nonempty(self.imperative_rule, "imperative_rule")
        _enum(self.status, CANDIDATE_STATUSES, "status")
        _validate_scope(self.privacy_tier, self.scope_id)
        _validate_target_action(
            self.target_kind, self.action_scope, self.requires_owner, self.privacy_tier
        )
        if isinstance(self.confidence, str):
            _enum(self.confidence, ("high", "medium", "low", "unverified"), "confidence")
        elif type(self.confidence) in (int, float):
            if not math.isfinite(self.confidence) or not 0 <= self.confidence <= 1:
                raise ValueError("confidence must be a finite number in [0, 1]")
        else:
            raise TypeError("confidence must be a grade or finite number")
        _enum(self.next_action, NEXT_ACTIONS, "next_action")
        _enum(self.owner_cycle, OWNER_CYCLES, "owner_cycle")
        _enum(self.attribution_status, ATTRIBUTION_STATUSES, "attribution_status")
        gaps = tuple(self.evidence_gaps)
        if any(type(gap) is not str or not _EVIDENCE_GAP_RE.fullmatch(gap) for gap in gaps):
            raise ValueError("evidence_gaps must contain short reason codes without excerpts or PII")
        object.__setattr__(self, "evidence_gaps", tuple(dict.fromkeys(gaps)))
        if self.handoff_dedup_key is not None:
            _exact_str(self.handoff_dedup_key, "handoff_dedup_key")
            if not _HANDOFF_KEY_RE.fullmatch(self.handoff_dedup_key):
                raise ValueError("handoff_dedup_key must be a short logical key without PII")
        summary = self.evidence_summary or {}
        if not isinstance(summary, Mapping):
            raise TypeError("evidence_summary must be a mapping")
        allowed_summary_keys = {
            "observationCount", "errorEventCount", "sampleSize", "denominator", "eventRefs"
        }
        unknown_summary_keys = set(summary) - allowed_summary_keys
        if unknown_summary_keys:
            raise ValueError(f"evidence_summary has unsupported fields: {sorted(unknown_summary_keys)}")
        frozen_summary = _wire_mapping(summary, "evidence_summary")
        for key in ("observationCount", "errorEventCount", "sampleSize", "denominator"):
            if key in frozen_summary and (
                type(frozen_summary[key]) is not int or frozen_summary[key] < 0
            ):
                raise ValueError(f"evidence_summary.{key} must be a non-negative integer")
        if (
            frozen_summary.get("sampleSize", 0) > frozen_summary.get("denominator", 0)
            or frozen_summary.get("errorEventCount", 0) > frozen_summary.get("sampleSize", 0)
        ):
            raise ValueError("evidence_summary counts exceed their denominator")
        event_refs = frozen_summary.get("eventRefs", ())
        if type(event_refs) not in (tuple, list) or any(
            type(ref) is not str or not _ANON_EVENT_REF_RE.fullmatch(ref)
            for ref in event_refs
        ):
            raise ValueError("evidence_summary.eventRefs must be anonymized event hash references")
        object.__setattr__(self, "evidence_summary", frozen_summary)
        if self.evaluation_input is not None:
            evaluation_input = _wire_mapping(self.evaluation_input, "evaluation_input")
            required_evaluation_fields = {
                "inputKind", "evidenceBundleId", "requestedTier", "scorerConfiguration"
            }
            if set(evaluation_input) != required_evaluation_fields:
                raise ValueError("evaluation_input must match the closed scoring request contract")
            if evaluation_input.get("inputKind") != "evidence_bundle":
                raise ValueError("evaluation_input inputKind must be 'evidence_bundle'")
            _nonempty(evaluation_input.get("evidenceBundleId"), "evaluation_input.evidenceBundleId")
            _enum(
                evaluation_input.get("requestedTier"),
                ("L1_deterministic", "L15_jev", "L2_fast_semantic", "L3_frontier_review"),
                "evaluation_input.requestedTier",
            )
            _enum(
                evaluation_input.get("scorerConfiguration"),
                ("pending", "retry_after_scorer_error"),
                "evaluation_input.scorerConfiguration",
            )
            object.__setattr__(self, "evaluation_input", evaluation_input)
        if self.scorer_result is not None:
            if not isinstance(self.scorer_result, Mapping):
                raise TypeError("scorer_result must be a mapping or null")
            _validate_scorer_result(self.scorer_result)
        if self.status == "discovered" and self.scorer_result is not None:
            raise ValueError("discovered candidates must not fabricate scorer_result")
        if self.status in ("scored_ready", "needs_owner_decision", "promoted_to_outcome", "pending_eval"):
            _nonempty(self.evidence_bundle_id, "evidence_bundle_id")
        if self.status == "pending_eval":
            if self.scorer_result is not None:
                raise ValueError("pending_eval must not contain a scorer result")
            if self.evaluation_input is None:
                raise ValueError("pending_eval requires concrete evaluation_input")
            if self.evaluation_input.get("evidenceBundleId") != self.evidence_bundle_id:
                raise ValueError("pending_eval evaluation_input must reference its EvidenceBundle")
        if self.status == "privacy_blocked":
            if self.evidence_bundle_id is not None:
                raise ValueError("privacy_blocked candidates must not attach an EvidenceBundle")
            if not self.evidence_gaps or self.next_action != "park_privacy_blocked":
                raise ValueError("privacy_blocked requires an explicit privacy gap and park action")
        if self.status == "incomplete_evidence" and self.evidence_bundle_id is None:
            if not self.evidence_gaps or self.next_action not in (
                "escalate_l2_daily", "park_incomplete_evidence", "close_unprovable"
            ):
                raise ValueError("unbundled incomplete_evidence must be explicitly parked with evidence gaps")
        if self.status in ("scored_ready", "promoted_to_outcome"):
            if not isinstance(self.scorer_result, Mapping) or self.scorer_result.get("verdict") != "scored":
                raise ValueError(f"{self.status} requires a scored scorer_result")
        if self.status == "incomplete_evidence" and self.scorer_result is not None:
            if self.scorer_result.get("verdict") != "incomplete_evidence":
                raise ValueError("incomplete_evidence scorer_result must have verdict='incomplete_evidence'")
            if self.scorer_result.get("score") is not None or self.scorer_result.get("passed") is not None:
                raise ValueError("incomplete_evidence scorer_result must have null score and passed")
        if self.taste_scope is not None:
            _enum(self.taste_scope, TASTE_SCOPES, "taste_scope")
            if self.taste_scope == "universal_taste" and (
                self.privacy_tier != "public" or self.scope_id != "global_public"
            ):
                raise ValueError("universal_taste requires public/global_public")
            if self.taste_scope == "product_taste" and (
                self.privacy_tier == "public" or self.scope_id == "global_public"
            ):
                raise ValueError("product_taste cannot be public/global_public")
        if self.constraint_tier is not None:
            _enum(self.constraint_tier, CONSTRAINT_TIERS, "constraint_tier")
        if self.scorer_result is not None:
            frozen_scorer = _wire_mapping(self.scorer_result, "scorer_result")
            _validate_scorer_result(frozen_scorer)
            object.__setattr__(self, "scorer_result", frozen_scorer)
        if self.jev_precheck is not None:
            object.__setattr__(self, "jev_precheck", _wire_mapping(self.jev_precheck, "jev_precheck"))
        frozen_refs = tuple(_wire_mapping(ref, "evidence_refs item") for ref in self.evidence_refs)
        object.__setattr__(self, "evidence_refs", frozen_refs)

    def to_wire_dict(self) -> dict[str, Any]:
        wire: dict[str, Any] = {
            "schemaVersion": self.schema_version,
            "candidateId": self.candidate_id,
            "originSource": self.origin_source,
            "discoveryMethod": self.discovery_method,
            "scopeId": self.scope_id,
            "targetKind": self.target_kind,
            "targetRef": self.target_ref,
            "actionScope": self.action_scope,
            "privacyTier": self.privacy_tier,
            "requiresOwner": self.requires_owner,
            "imperativeRule": self.imperative_rule,
            "status": self.status,
            "evidenceBundleId": self.evidence_bundle_id,
            "scorerResult": _thaw_json(self.scorer_result),
            "confidence": self.confidence,
            "evidenceGaps": list(self.evidence_gaps),
            "nextAction": self.next_action,
            "ownerCycle": self.owner_cycle,
            "attributionStatus": self.attribution_status,
            "evidenceSummary": _thaw_json(self.evidence_summary),
        }
        if self.evaluation_input is not None:
            wire["evaluationInput"] = _thaw_json(self.evaluation_input)
        if self.handoff_dedup_key is not None:
            wire["handoffDedupKey"] = self.handoff_dedup_key
        optional = (
            ("ttlExpiresAt", self.ttl_expires_at),
            ("ttlExpiresAtUtcMs", self.ttl_expires_at_utc_ms),
            ("createdAt", self.created_at),
            ("createdAtUtcMs", self.created_at_utc_ms),
            ("updatedAt", self.updated_at),
            ("updatedAtUtcMs", self.updated_at_utc_ms),
            ("tasteScope", self.taste_scope),
            ("constraintTier", self.constraint_tier),
            ("jevPrecheck", _thaw_json(self.jev_precheck) if self.jev_precheck is not None else None),
        )
        for key, value in optional:
            if value is not None:
                wire[key] = value
        if self.evidence_refs:
            wire["evidenceRefs"] = [_thaw_json(ref) for ref in self.evidence_refs]
        return wire

    @classmethod
    def from_wire_dict(cls, wire: Mapping[str, Any]) -> CandidateRecord:
        data = dict(wire)
        required = (
            "schemaVersion", "candidateId", "originSource", "discoveryMethod", "scopeId",
            "targetKind", "targetRef", "actionScope", "privacyTier", "requiresOwner",
            "imperativeRule", "status", "evidenceBundleId", "scorerResult",
        )
        missing = [key for key in required if key not in data]
        if missing:
            raise ValueError(f"missing required candidate wire fields: {missing}")
        if data["evidenceBundleId"] is not None:
            _exact_str(data["evidenceBundleId"], "evidenceBundleId")
        if data["scorerResult"] is not None and not isinstance(data["scorerResult"], Mapping):
            raise TypeError("scorerResult must be a mapping or null")
        return cls(
            schema_version=_exact_str(data["schemaVersion"], "schemaVersion"),
            candidate_id=_exact_str(data["candidateId"], "candidateId"),
            origin_source=_exact_str(data["originSource"], "originSource"),
            discovery_method=_exact_str(data["discoveryMethod"], "discoveryMethod"),
            scope_id=_exact_str(data["scopeId"], "scopeId"),
            target_kind=_exact_str(data["targetKind"], "targetKind"),
            target_ref=_exact_str(data["targetRef"], "targetRef"),
            action_scope=_exact_str(data["actionScope"], "actionScope"),
            privacy_tier=_exact_str(data["privacyTier"], "privacyTier"),
            requires_owner=_exact_bool(data["requiresOwner"], "requiresOwner"),
            imperative_rule=_exact_str(data["imperativeRule"], "imperativeRule"),
            status=_exact_str(data["status"], "status"),
            evidence_bundle_id=_optional_exact_str(data["evidenceBundleId"], "evidenceBundleId"),
            scorer_result=data["scorerResult"],
            ttl_expires_at=_optional_exact_str(data.get("ttlExpiresAt"), "ttlExpiresAt"),
            ttl_expires_at_utc_ms=_optional_exact_int(data.get("ttlExpiresAtUtcMs"), "ttlExpiresAtUtcMs"),
            created_at=_optional_exact_str(data.get("createdAt"), "createdAt"),
            created_at_utc_ms=_optional_exact_int(data.get("createdAtUtcMs"), "createdAtUtcMs"),
            updated_at=_optional_exact_str(data.get("updatedAt"), "updatedAt"),
            updated_at_utc_ms=_optional_exact_int(data.get("updatedAtUtcMs"), "updatedAtUtcMs"),
            evidence_refs=tuple(_wire_mapping(x, "evidence ref") for x in data.get("evidenceRefs", [])),
            taste_scope=_optional_exact_str(data.get("tasteScope"), "tasteScope"),
            constraint_tier=_optional_exact_str(data.get("constraintTier"), "constraintTier"),
            jev_precheck=data.get("jevPrecheck"),
            confidence=data.get("confidence", "unverified"),
            evidence_gaps=tuple(data.get("evidenceGaps", ())),
            next_action=data.get("nextAction", "escalate_l2_daily"),
            owner_cycle=data.get("ownerCycle", "fast_heal"),
            attribution_status=data.get("attributionStatus", "legacy_unverified"),
            evidence_summary=data.get("evidenceSummary", {}),
            evaluation_input=data.get("evaluationInput"),
            handoff_dedup_key=_optional_exact_str(data.get("handoffDedupKey"), "handoffDedupKey"),
        )


@dataclass(frozen=True, slots=True)
class TrialPolicySnapshot:
    auto_merge_blocked_by_trial: bool = True
    trial_period_days: int | None = 14
    enforced_at_stage: str | None = "pre_merge"

    def __post_init__(self) -> None:
        if self.auto_merge_blocked_by_trial is not True:
            raise ValueError("active trial policy snapshot cannot enable auto-merge")
        if self.trial_period_days is not None and (
            type(self.trial_period_days) is not int or self.trial_period_days < 1
        ):
            raise ValueError("trial_period_days must be an integer >= 1")
        if self.enforced_at_stage not in (None, "pre_merge"):
            raise ValueError("enforced_at_stage must be 'pre_merge' when present")

    def to_wire_dict(self) -> dict[str, Any]:
        wire: dict[str, Any] = {"autoMergeBlockedByTrial": True}
        if self.trial_period_days is not None:
            wire["trialPeriodDays"] = self.trial_period_days
        if self.enforced_at_stage is not None:
            wire["enforcedAtStage"] = self.enforced_at_stage
        return wire

    @classmethod
    def from_wire_dict(cls, wire: Mapping[str, Any]) -> TrialPolicySnapshot:
        return cls(
            auto_merge_blocked_by_trial=wire["autoMergeBlockedByTrial"],
            trial_period_days=wire.get("trialPeriodDays"),
            enforced_at_stage=wire.get("enforcedAtStage"),
        )


@dataclass(frozen=True, slots=True)
class OutcomeEvent:
    event_id: str
    event_seq: int
    actor: str
    from_evaluation_state: str | None
    to_evaluation_state: str
    from_deployment_state: str | None
    to_deployment_state: str
    evidence_bundle_id: str | None
    occurred_at_utc_ms: int
    reason: str | None = None
    evidence_ref: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        _nonempty(self.event_id, "event_id")
        _nonempty(self.actor, "actor")
        if type(self.event_seq) is not int or self.event_seq < 1:
            raise ValueError("event_seq must be an integer >= 1")
        if self.from_evaluation_state is not None:
            _enum(self.from_evaluation_state, EVALUATION_STATES, "from_evaluation_state")
        _enum(self.to_evaluation_state, EVALUATION_STATES, "to_evaluation_state")
        if self.from_deployment_state is not None:
            _enum(self.from_deployment_state, DEPLOYMENT_STATES, "from_deployment_state")
        _enum(self.to_deployment_state, DEPLOYMENT_STATES, "to_deployment_state")
        if type(self.occurred_at_utc_ms) is not int or self.occurred_at_utc_ms < 0:
            raise ValueError("occurred_at_utc_ms must be a non-negative integer")
        if self.to_evaluation_state in ("confirmed", "intervened", "awaiting_exposure", "preliminary", "verified"):
            _nonempty(self.evidence_bundle_id, "evidence_bundle_id")
        if self.evidence_ref is not None:
            object.__setattr__(self, "evidence_ref", _wire_mapping(self.evidence_ref, "evidence_ref"))

    def to_wire_dict(self) -> dict[str, Any]:
        wire: dict[str, Any] = {
            "eventId": self.event_id,
            "eventSeq": self.event_seq,
            "actor": self.actor,
            "fromEvaluationState": self.from_evaluation_state,
            "toEvaluationState": self.to_evaluation_state,
            "fromDeploymentState": self.from_deployment_state,
            "toDeploymentState": self.to_deployment_state,
            "evidenceBundleId": self.evidence_bundle_id,
            "occurredAtUtcMs": self.occurred_at_utc_ms,
        }
        if self.reason is not None:
            wire["reason"] = self.reason
        if self.evidence_ref is not None:
            wire["evidenceRef"] = _thaw_json(self.evidence_ref)
        return wire

    @classmethod
    def from_wire_dict(cls, wire: Mapping[str, Any]) -> OutcomeEvent:
        data = dict(wire)
        return cls(
            event_id=_exact_str(data["eventId"], "eventId"),
            event_seq=_exact_int(data["eventSeq"], "eventSeq"),
            actor=_exact_str(data["actor"], "actor"),
            from_evaluation_state=_optional_exact_str(data["fromEvaluationState"], "fromEvaluationState"),
            to_evaluation_state=_exact_str(data["toEvaluationState"], "toEvaluationState"),
            from_deployment_state=_optional_exact_str(data["fromDeploymentState"], "fromDeploymentState"),
            to_deployment_state=_exact_str(data["toDeploymentState"], "toDeploymentState"),
            evidence_bundle_id=_optional_exact_str(data["evidenceBundleId"], "evidenceBundleId"),
            occurred_at_utc_ms=_exact_int(data["occurredAtUtcMs"], "occurredAtUtcMs"),
            reason=_optional_exact_str(data.get("reason"), "reason"),
            evidence_ref=data.get("evidenceRef"),
        )


@dataclass(frozen=True, slots=True)
class OutcomeLedgerEntry:
    outcome_id: str
    candidate_id: str
    origin_source: str
    privacy_tier: str
    scope_id: str
    target_kind: str
    action_scope: str
    requires_owner: bool
    evidence_bundle_id: str | None
    evaluation_state: str
    deployment_state: str
    fixed_commit_sha: str | None
    min_verification_samples: int
    observed_samples: int
    unique_exposure_ids: tuple[str, ...]
    trial_deadline: str
    trial_policy_snapshot: TrialPolicySnapshot
    events: tuple[OutcomeEvent, ...] = ()
    schema_version: str = SCHEMA_VERSION
    created_at: str | None = None
    created_at_utc_ms: int | None = None
    updated_at: str | None = None
    updated_at_utc_ms: int | None = None
    evidence_refs: tuple[Mapping[str, Any], ...] = ()
    notes: str | None = None

    def __post_init__(self) -> None:
        _nonempty(self.outcome_id, "outcome_id")
        _nonempty(self.candidate_id, "candidate_id")
        _enum(self.schema_version, (SCHEMA_VERSION,), "schema_version")
        _enum(self.origin_source, ORIGIN_SOURCES, "origin_source")
        _enum(self.evaluation_state, EVALUATION_STATES, "evaluation_state")
        _enum(self.deployment_state, DEPLOYMENT_STATES, "deployment_state")
        _validate_scope(self.privacy_tier, self.scope_id)
        _validate_target_action(
            self.target_kind, self.action_scope, self.requires_owner, self.privacy_tier
        )
        if self.evaluation_state in ("confirmed", "intervened", "awaiting_exposure", "preliminary", "verified"):
            _nonempty(self.evidence_bundle_id, "evidence_bundle_id")
        if type(self.min_verification_samples) is not int or self.min_verification_samples < 5:
            raise ValueError("min_verification_samples must be an integer >= 5")
        deduped: tuple[str, ...] = tuple(dict.fromkeys(self.unique_exposure_ids))
        for exposure_id in deduped:
            _nonempty(exposure_id, "unique_exposure_ids item")
        if type(self.observed_samples) is not int or self.observed_samples != len(deduped):
            raise ValueError("observed_samples must equal len(unique_exposure_ids) after deduplication")
        object.__setattr__(self, "unique_exposure_ids", deduped)
        if self.fixed_commit_sha is not None and not _SHA40_RE.fullmatch(self.fixed_commit_sha):
            raise ValueError("fixed_commit_sha must be exact 40-character lowercase hex")
        if self.evaluation_state in ("preliminary", "verified"):
            if self.deployment_state != "deployed" or self.fixed_commit_sha is None:
                raise ValueError("preliminary/verified require deployed state and fixed_commit_sha")
            if self.observed_samples < self.min_verification_samples:
                raise ValueError("verified/preliminary state requires sufficient verification samples")
        if not isinstance(self.trial_policy_snapshot, TrialPolicySnapshot):
            raise TypeError("trial_policy_snapshot must be TrialPolicySnapshot")
        event_tuple = tuple(self.events)
        if any(not isinstance(event, OutcomeEvent) for event in event_tuple):
            raise TypeError("events must contain only OutcomeEvent values")
        seqs = [event.event_seq for event in event_tuple]
        if seqs != list(range(1, len(event_tuple) + 1)):
            raise ValueError("events must be append-only with contiguous 1-based event_seq")
        ids = [event.event_id for event in event_tuple]
        if len(ids) != len(set(ids)):
            raise ValueError("events must have unique event_id values")
        object.__setattr__(self, "events", event_tuple)
        object.__setattr__(
            self,
            "evidence_refs",
            tuple(_wire_mapping(ref, "evidence_refs item") for ref in self.evidence_refs),
        )
        _nonempty(self.trial_deadline, "trial_deadline")
        if self.notes is not None:
            _nonempty(self.notes, "notes")

    def to_wire_dict(self) -> dict[str, Any]:
        wire: dict[str, Any] = {
            "schemaVersion": self.schema_version,
            "outcomeId": self.outcome_id,
            "candidateId": self.candidate_id,
            "originSource": self.origin_source,
            "privacyTier": self.privacy_tier,
            "scopeId": self.scope_id,
            "targetKind": self.target_kind,
            "actionScope": self.action_scope,
            "requiresOwner": self.requires_owner,
            "evidenceBundleId": self.evidence_bundle_id,
            "evaluationState": self.evaluation_state,
            "deploymentState": self.deployment_state,
            "fixedCommitSha": self.fixed_commit_sha,
            "minVerificationSamples": self.min_verification_samples,
            "observedSamples": self.observed_samples,
            "uniqueExposureIds": list(self.unique_exposure_ids),
            "trialDeadline": self.trial_deadline,
            "trialPolicySnapshot": self.trial_policy_snapshot.to_wire_dict(),
            "events": [event.to_wire_dict() for event in self.events],
        }
        optional = (
            ("createdAt", self.created_at),
            ("createdAtUtcMs", self.created_at_utc_ms),
            ("updatedAt", self.updated_at),
            ("updatedAtUtcMs", self.updated_at_utc_ms),
            ("notes", self.notes),
        )
        for key, value in optional:
            if value is not None:
                wire[key] = value
        if self.evidence_refs:
            wire["evidenceRefs"] = [_thaw_json(ref) for ref in self.evidence_refs]
        return wire

    @classmethod
    def from_wire_dict(cls, wire: Mapping[str, Any]) -> OutcomeLedgerEntry:
        data = dict(wire)
        required = (
            "schemaVersion", "outcomeId", "candidateId", "originSource", "privacyTier",
            "scopeId", "targetKind", "actionScope", "requiresOwner", "evidenceBundleId",
            "evaluationState", "deploymentState", "fixedCommitSha", "minVerificationSamples",
            "observedSamples", "uniqueExposureIds", "trialDeadline", "trialPolicySnapshot", "events",
        )
        missing = [key for key in required if key not in data]
        if missing:
            raise ValueError(f"missing required outcome wire fields: {missing}")
        if type(data["uniqueExposureIds"]) is not list or any(
            type(value) is not str for value in data["uniqueExposureIds"]
        ):
            raise TypeError("uniqueExposureIds must be a list of exact strings")
        if type(data["events"]) is not list:
            raise TypeError("events must be a list")
        return cls(
            schema_version=_exact_str(data["schemaVersion"], "schemaVersion"),
            outcome_id=_exact_str(data["outcomeId"], "outcomeId"),
            candidate_id=_exact_str(data["candidateId"], "candidateId"),
            origin_source=_exact_str(data["originSource"], "originSource"),
            privacy_tier=_exact_str(data["privacyTier"], "privacyTier"),
            scope_id=_exact_str(data["scopeId"], "scopeId"),
            target_kind=_exact_str(data["targetKind"], "targetKind"),
            action_scope=_exact_str(data["actionScope"], "actionScope"),
            requires_owner=_exact_bool(data["requiresOwner"], "requiresOwner"),
            evidence_bundle_id=_optional_exact_str(data["evidenceBundleId"], "evidenceBundleId"),
            evaluation_state=_exact_str(data["evaluationState"], "evaluationState"),
            deployment_state=_exact_str(data["deploymentState"], "deploymentState"),
            fixed_commit_sha=_optional_exact_str(data["fixedCommitSha"], "fixedCommitSha"),
            min_verification_samples=_exact_int(data["minVerificationSamples"], "minVerificationSamples"),
            observed_samples=_exact_int(data["observedSamples"], "observedSamples"),
            unique_exposure_ids=tuple(data["uniqueExposureIds"]),
            trial_deadline=_exact_str(data["trialDeadline"], "trialDeadline"),
            trial_policy_snapshot=TrialPolicySnapshot.from_wire_dict(data["trialPolicySnapshot"]),
            events=tuple(OutcomeEvent.from_wire_dict(x) for x in data["events"]),
            created_at=_optional_exact_str(data.get("createdAt"), "createdAt"),
            created_at_utc_ms=_optional_exact_int(data.get("createdAtUtcMs"), "createdAtUtcMs"),
            updated_at=_optional_exact_str(data.get("updatedAt"), "updatedAt"),
            updated_at_utc_ms=_optional_exact_int(data.get("updatedAtUtcMs"), "updatedAtUtcMs"),
            evidence_refs=tuple(_wire_mapping(x, "evidence ref") for x in data.get("evidenceRefs", [])),
            notes=_optional_exact_str(data.get("notes"), "notes"),
        )


# Canonical aliases used by the architecture prose.
Candidate = CandidateRecord
Outcome = OutcomeLedgerEntry
OutcomeLedger = OutcomeLedgerEntry


def detached_wire(value: CandidateRecord | OutcomeLedgerEntry) -> dict[str, Any]:
    """Return a detached JSON-safe copy, useful at persistence boundaries."""
    return json.loads(json.dumps(value.to_wire_dict(), sort_keys=True))


__all__ = [
    "ACTION_SCOPES",
    "ATTRIBUTION_STATUSES",
    "CANDIDATE_STATUSES",
    "Candidate",
    "CandidateRecord",
    "DEPLOYMENT_STATES",
    "EVALUATION_STATES",
    "NEXT_ACTIONS",
    "OWNER_CYCLES",
    "Outcome",
    "OutcomeLedger",
    "OutcomeEvent",
    "OutcomeLedgerEntry",
    "TrialPolicySnapshot",
    "detached_wire",
]
