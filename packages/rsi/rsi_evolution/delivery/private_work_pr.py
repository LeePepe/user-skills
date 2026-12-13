"""Primary-host-only private work-skill repository adapter."""

from __future__ import annotations

from typing import Any

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import PrivacyGuard
from rsi_control.privacy_policy import PrivacyPolicyMatrix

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


class PrivateWorkSkillsRepoPRAdapter:
    adapter_name = "private_work_skills_repo_pr"
    sink_kind = "private_work_skills_repo"
    _TARGET_KINDS = ("private_work_skill", "whole_skill_create", "whole_skill_retire")

    def __init__(self, pr_opener: PrOpener | None = None, *, privacy_guard: PrivacyGuard | None = None) -> None:
        self._pr_opener = pr_opener
        self._privacy_guard = privacy_guard or PrivacyGuard()

    def supports(self, candidate: Any) -> bool:
        return (
            getattr(candidate, "privacy_tier", None) == "work"
            and getattr(candidate, "target_kind", None) in self._TARGET_KINDS
        )

    def deliver(
        self,
        candidate: Any,
        bundle: EvidenceBundle,
        patch_text: str,
        policy: DeliveryPolicy,
    ) -> DeliveryReceipt:
        if candidate.privacy_tier == "public":
            raise DeliveryPrivacyError("public candidates cannot enter private_work_skills_repo")
        if candidate.privacy_tier != "work":
            raise DeliveryPrivacyError("private work delivery strictly requires privacy_tier='work'")
        if policy.host_role == "auxiliary":
            raise DeliveryPrivacyError("private_work_skills_repo is primary-host-only")
        if policy.host_role != "primary":
            raise DeliveryPrivacyError("private work delivery requires host_role='primary'")
        if not self.supports(candidate):
            raise DeliveryPrivacyError("candidate is not a supported private work-skill delivery")
        disposition = PrivacyPolicyMatrix().authorize_delivery(
            candidate_privacy_tier=candidate.privacy_tier,
            candidate_scope_id=getattr(candidate, "scope_id", ""),
            target_kind=candidate.target_kind,
            host_role=policy.host_role,
            has_private_work_repo=policy.effective_has_private_work_repo,
        )
        if not disposition.allowed:
            # Direct adapter calls retain their historical exception contract;
            # DeliveryRouter can opt into a terminal local-only receipt.
            raise DeliveryPrivacyError(disposition.reason)

        auto_merge, blocked = _verify_delivery_preconditions(
            candidate,
            bundle,
            patch_text,
            policy,
            privacy_guard=self._privacy_guard,
            expected_privacy_tiers=("work",),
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
                reason="dry-run: no private work repository side effects",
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
            reason="primary-host private work PR opened after privacy audit",
        )
