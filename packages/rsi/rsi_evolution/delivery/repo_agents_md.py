"""Repo-local AGENTS.md patch delivery adapter."""

from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
from typing import Any

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import PrivacyGuard
from rsi_control.privacy_policy import (
    PrivacyPolicyDeniedError,
    PrivacyPolicyMatrix,
)
from rsi_control.worktree_manager import CleanWorktreeManager, WorktreeError

from .base import (
    DeliveryPolicy,
    DeliveryPrivacyError,
    DeliveryReceipt,
    DeliveryViolationError,
    PrOpener,
    _call_pr_opener,
    _opened_pr_url,
    _patch_sha256,
    _resolve_target_repo_binding,
    _verify_delivery_preconditions,
)


class RepoLocalAgentsMDAdapter:
    adapter_name = "repo_local_agents_md"
    sink_kind = "repo_agents_md"

    def __init__(
        self,
        pr_opener: PrOpener | None = None,
        *,
        repo_root: str | Path | None = None,
        worktree_manager: CleanWorktreeManager | None = None,
        privacy_guard: PrivacyGuard | None = None,
        target_repo_privacy_tier: str | None = None,
        target_repo_scope_id: str | None = None,
    ) -> None:
        self._repo_root = Path(repo_root or Path.cwd()).absolute()
        if self._repo_root.is_symlink():
            raise DeliveryViolationError("configured repo_root must not be a symlink")
        self._worktree_manager = worktree_manager
        self._pr_opener = pr_opener
        self._privacy_guard = privacy_guard or PrivacyGuard()
        self._target_repo_privacy_tier = target_repo_privacy_tier
        self._target_repo_scope_id = target_repo_scope_id

    def supports(self, candidate: Any) -> bool:
        return (
            getattr(candidate, "target_kind", None) == "repo_agents_md"
            and getattr(candidate, "privacy_tier", None) in ("single_repo", "work", "public")
        )

    def _validated_target_path(self, target_ref: str) -> Path:
        if type(target_ref) is not str or not target_ref or target_ref != target_ref.strip():
            raise DeliveryViolationError("AGENTS.md target_ref must be a clean non-empty string")
        if "\\" in target_ref or "\x00" in target_ref or "%" in target_ref:
            raise DeliveryViolationError("AGENTS.md target_ref contains an encoded or unsupported separator")
        raw = Path(target_ref)
        components = target_ref.split("/")
        if raw.is_absolute() or target_ref.startswith("/") or PureWindowsPath(target_ref).drive:
            raise DeliveryViolationError("AGENTS.md target_ref must be repo-relative")
        if raw.name != "AGENTS.md" or target_ref.endswith(("/", "\\")) or any(
            part in ("", ".") for part in components
        ):
            raise DeliveryViolationError("target path must end cleanly with AGENTS.md")
        if ".." in raw.parts:
            raise DeliveryViolationError("AGENTS.md target_ref cannot contain '..' traversal")

        lexical = self._repo_root / raw
        root_resolved = self._repo_root.resolve()
        try:
            relative_parts = lexical.relative_to(self._repo_root).parts
        except ValueError as exc:
            raise DeliveryViolationError("AGENTS.md target escapes configured repo_root") from exc
        current = self._repo_root
        for part in relative_parts:
            current = current / part
            if os.path.lexists(current) and current.is_symlink():
                raise DeliveryViolationError(f"AGENTS.md target contains symlink component: {current}")
        resolved = lexical.resolve()
        if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
            raise DeliveryViolationError("AGENTS.md target escapes configured repo_root")
        return resolved

    def deliver(
        self,
        candidate: Any,
        bundle: EvidenceBundle,
        patch_text: str,
        policy: DeliveryPolicy,
    ) -> DeliveryReceipt:
        if not self.supports(candidate):
            raise DeliveryViolationError("candidate is not a repo_agents_md delivery")

        target_repo = _resolve_target_repo_binding(candidate, policy, self)
        try:
            disposition = PrivacyPolicyMatrix().authorize_delivery(
                candidate_privacy_tier=candidate.privacy_tier,
                candidate_scope_id=candidate.scope_id,
                target_kind="repo_agents_md",
                host_role=policy.host_role,
                has_private_work_repo=policy.effective_has_private_work_repo,
                target_repo=target_repo,
            )
        except PrivacyPolicyDeniedError as exc:
            raise DeliveryPrivacyError(exc.reason_code) from exc
        if not disposition.allowed:
            raise DeliveryPrivacyError(disposition.reason)

        auto_merge, blocked = _verify_delivery_preconditions(
            candidate,
            bundle,
            patch_text,
            policy,
            privacy_guard=self._privacy_guard,
            expected_privacy_tiers=("single_repo", "work", "public"),
            expected_target_kinds=("repo_agents_md",),
        )
        target_path = self._validated_target_path(candidate.target_ref)
        worktree_path = str(self._repo_root.resolve())
        if self._worktree_manager is not None and not policy.dry_run:
            try:
                report = self._worktree_manager.verify_clean(worktree_path)
            except (OSError, WorktreeError) as exc:
                raise DeliveryViolationError(f"AGENTS.md worktree cleanliness verification failed: {exc}") from exc
            if not report.is_clean:
                raise DeliveryViolationError("AGENTS.md target worktree is not clean")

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
                worktree_path=worktree_path,
                reason=f"dry-run patch prepared for {candidate.target_ref}",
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
                worktree_path=worktree_path,
                reason=f"AGENTS.md patch audited and prepared for {candidate.target_ref}",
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
            worktree_path=worktree_path,
            reason=f"repo-local AGENTS.md PR opened for {candidate.target_ref}",
        )
