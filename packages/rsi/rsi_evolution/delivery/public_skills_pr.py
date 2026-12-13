"""Public-skill repository delivery adapter."""

from __future__ import annotations

from typing import Any

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import PrivacyGuard

from .base import (
    DeliveryPolicy,
    DeliveryPrivacyError,
    DeliveryReceipt,
    PrOpener,
    _call_pr_opener,
    _opened_pr_url,
    _patch_sha256,
    _verify_delivery_preconditions,
)


class PublicSkillsRepoPRAdapter:
    adapter_name = "public_skills_repo_pr"
    sink_kind = "public_skills_repo"
    _TARGET_KINDS = ("public_skill", "whole_skill_create", "whole_skill_retire")

    def __init__(self, pr_opener: PrOpener | None = None, *, privacy_guard: PrivacyGuard | None = None) -> None:
        self._pr_opener = pr_opener
        self._privacy_guard = privacy_guard or PrivacyGuard()

    def supports(self, candidate: Any) -> bool:
        return (
            getattr(candidate, "privacy_tier", None) == "public"
            and getattr(candidate, "scope_id", None) == "global_public"
            and getattr(candidate, "target_kind", None) in self._TARGET_KINDS
        )

    def deliver(
        self,
        candidate: Any,
        bundle: EvidenceBundle,
        patch_text: str,
        policy: DeliveryPolicy,
    ) -> DeliveryReceipt:
        if candidate.privacy_tier != "public" or candidate.privacy_tier in ("work", "single_repo"):
            raise DeliveryPrivacyError("work/single_repo candidates can never enter public_skills_repo")
        if candidate.scope_id != "global_public":
            raise DeliveryPrivacyError("public delivery requires scope_id='global_public'")
        if not self.supports(candidate):
            raise DeliveryPrivacyError("candidate is not a supported public-skill delivery")

        auto_merge, blocked = _verify_delivery_preconditions(
            candidate,
            bundle,
            patch_text,
            policy,
            privacy_guard=self._privacy_guard,
            expected_privacy_tiers=("public",),
            expected_target_kinds=self._TARGET_KINDS,
        )
        digest = _patch_sha256(patch_text)
        if policy.dry_run:
            return DeliveryReceipt(
                adapter_name=self.adapter_name,
                candidate_id=candidate.candidate_id,
                sink_kind=self.sink_kind,
                target_ref=candidate.target_ref,
                privacy_tier=candidate.privacy_tier,
                scope_id=candidate.scope_id,
                status="dry_run",
                auto_merge_enabled=auto_merge,
                auto_merge_blocked_by_trial=blocked,
                pr_url=None,
                patch_sha256=digest,
                worktree_path=None,
                reason="dry-run: no PR or repository side effects",
            )
        if self._pr_opener is None:
            return DeliveryReceipt(
                adapter_name=self.adapter_name,
                candidate_id=candidate.candidate_id,
                sink_kind=self.sink_kind,
                target_ref=candidate.target_ref,
                privacy_tier=candidate.privacy_tier,
                scope_id=candidate.scope_id,
                status="patch_prepared",
                auto_merge_enabled=auto_merge,
                auto_merge_blocked_by_trial=blocked,
                pr_url=None,
                patch_sha256=digest,
                worktree_path=None,
                reason="patch audited and prepared; no pr_opener configured",
            )

        result = _call_pr_opener(
            self._pr_opener,
            candidate=candidate,
            bundle=bundle,
            patch_text=patch_text,
            policy=policy,
            auto_merge_enabled=auto_merge,
            target_repo_url=policy.target_repo_url,
        )
        return DeliveryReceipt(
            adapter_name=self.adapter_name,
            candidate_id=candidate.candidate_id,
            sink_kind=self.sink_kind,
            target_ref=candidate.target_ref,
            privacy_tier=candidate.privacy_tier,
            scope_id=candidate.scope_id,
            status="pr_opened",
            auto_merge_enabled=auto_merge,
            auto_merge_blocked_by_trial=blocked,
            pr_url=_opened_pr_url(result),
            patch_sha256=digest,
            worktree_path=None,
            reason="PR opened after source and patch privacy audit",
        )
