"""Shared DiscoveryTrack contract and deterministic candidate construction."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import json
from typing import Any, Protocol

from rsi_warehouse.models import SessionDossierDraft

from ..models import CandidateRecord

CandidateSynthesizer = Callable[..., Any]


class DiscoveryTrack(Protocol):
    """Local-host discovery seam. Adapters never score or promote evidence."""

    track_name: str

    def discover(self, *args: Any, **kwargs: Any) -> tuple[CandidateRecord, ...]: ...


def stable_candidate_id(origin_source: str, natural_key: Mapping[str, Any]) -> str:
    payload = {"originSource": origin_source, "naturalKey": dict(natural_key)}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"candidate-{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


def skill_target_ref(privacy_tier: str, skill_slug: str | None) -> str:
    """Return a delivery path for a skill, or the repo root policy path."""
    if privacy_tier == "single_repo" or not skill_slug or not skill_slug.strip():
        return "AGENTS.md"
    slug = skill_slug.strip().strip("/")
    if slug.startswith("skills/") and slug.endswith("/SKILL.md"):
        return slug
    if slug.endswith("/SKILL.md"):
        return slug
    return f"skills/{slug}/SKILL.md"


def candidate_target(
    privacy_tier: str,
    scope_id: str,
    target_ref: str | None,
) -> tuple[str, str, str, bool]:
    if privacy_tier not in ("work", "single_repo", "public"):
        raise ValueError(f"invalid privacy_tier: {privacy_tier!r}")
    if not scope_id:
        raise ValueError("scope_id is required")
    if privacy_tier == "public" and scope_id != "global_public":
        raise ValueError("public candidates require global_public scope")
    if privacy_tier != "public" and scope_id == "global_public":
        raise ValueError("non-public candidates cannot use global_public scope")
    effective_ref = target_ref.strip() if isinstance(target_ref, str) else ""
    if effective_ref == "AGENTS.md":
        return "repo_agents_md", effective_ref, "in_skill_autonomous", False
    if privacy_tier == "work":
        return "private_work_skill", effective_ref or "AGENTS.md", "in_skill_autonomous", False
    if privacy_tier == "public":
        return "public_skill", effective_ref or "public-rsi-advisory", "in_skill_autonomous", False
    # A single-repo deliverable is always a clean repository-relative AGENTS.md path.
    # Invalid or ambiguous refs are intentionally collapsed to the safe root target.
    if not effective_ref or effective_ref.startswith("/") or ".." in effective_ref.split("/") or effective_ref.split("/")[-1] != "AGENTS.md":
        effective_ref = "AGENTS.md"
    elif "\\" in effective_ref or any(part in ("", ".") for part in effective_ref.split("/")):
        effective_ref = "AGENTS.md"
    return "repo_agents_md", effective_ref, "in_skill_autonomous", False


def candidate_from_discovery(
    *,
    origin_source: str,
    discovery_method: str,
    privacy_tier: str,
    scope_id: str,
    target_ref: str,
    imperative_rule: str,
    natural_key: Mapping[str, Any],
    evidence_refs: tuple[Mapping[str, Any], ...] = (),
    **extra: Any,
) -> CandidateRecord:
    if not isinstance(imperative_rule, str) or not imperative_rule.strip():
        raise ValueError("imperative_rule must be non-empty")
    target_kind, target_ref, action_scope, requires_owner = candidate_target(
        privacy_tier, scope_id, target_ref
    )
    extra.setdefault("attribution_status", "pending_verification")
    extra.setdefault("owner_cycle", "fast_heal")
    extra.setdefault("confidence", "unverified")
    extra.setdefault("evidence_summary", {})
    return CandidateRecord(
        candidate_id=stable_candidate_id(origin_source, natural_key),
        origin_source=origin_source,
        discovery_method=discovery_method,
        privacy_tier=privacy_tier,
        scope_id=scope_id,
        target_kind=target_kind,
        target_ref=target_ref,
        action_scope=action_scope,
        requires_owner=requires_owner,
        imperative_rule=imperative_rule.strip(),
        status="discovered",
        evidence_bundle_id=None,
        scorer_result=None,
        evidence_refs=evidence_refs,
        **extra,
    )


def dossier_natural_key(dossier: SessionDossierDraft) -> dict[str, Any]:
    key = dossier.session_key
    return {
        "dossierId": dossier.dossier_id,
        "deviceId": key.device_id,
        "agentHost": key.agent_host,
        "externalSessionId": key.external_session_id,
        "privacyTier": dossier.privacy_tier,
        "scopeId": dossier.scope_id,
    }


__all__ = [
    "CandidateSynthesizer",
    "DiscoveryTrack",
    "candidate_from_discovery",
    "dossier_natural_key",
    "skill_target_ref",
    "stable_candidate_id",
]
