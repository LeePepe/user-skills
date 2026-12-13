"""Pure-stdlib, fail-closed privacy authorization for RSI evaluation and delivery.

This module is deliberately a leaf: it contains no imports from the evaluation,
evolution, or evidence planes.  Callers pass only privacy metadata and never
payload contents, keeping policy decisions free of PII.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


PrivacyTier = Literal["public", "single_repo", "work"]
ProviderLocality = Literal["local_loopback", "work_authorized", "external_public"]

_VALID_PRIVACY_TIERS = frozenset(("public", "single_repo", "work"))
_VALID_PROVIDER_LOCALITIES = frozenset(("local_loopback", "work_authorized", "external_public"))
_VALID_HOST_ROLES = frozenset(("primary", "auxiliary"))


class PrivacyPolicyDeniedError(ValueError):
    """Raised when a privacy matrix cell is not authorized."""

    def __init__(
        self,
        reason_code: str,
        privacy_tier: str | None = None,
        target_locality: str | None = None,
    ) -> None:
        self.reason_code = reason_code
        self.privacy_tier = privacy_tier
        self.target_locality = target_locality
        super().__init__(reason_code)


@dataclass(frozen=True, slots=True)
class ModelProviderProfile:
    provider_id: str
    locality: ProviderLocality
    allowed_privacy_tiers: tuple[str, ...]
    allows_unverified_draft: bool = False

    def __post_init__(self) -> None:
        if type(self.provider_id) is not str or not self.provider_id.strip():
            raise ValueError("provider_id must be a non-empty string")
        if self.locality not in _VALID_PROVIDER_LOCALITIES:
            raise ValueError("locality is not a recognized provider locality")
        if type(self.allowed_privacy_tiers) is not tuple:
            raise TypeError("allowed_privacy_tiers must be a tuple")
        if any(type(tier) is not str or tier not in _VALID_PRIVACY_TIERS for tier in self.allowed_privacy_tiers):
            raise ValueError("allowed_privacy_tiers contains an unknown privacy tier")
        if type(self.allows_unverified_draft) is not bool:
            raise TypeError("allows_unverified_draft must be an exact bool")


LOCAL_JEV_LOOPBACK_PROFILE = ModelProviderProfile(
    provider_id="jev-loopback",
    locality="local_loopback",
    allowed_privacy_tiers=("public", "single_repo", "work"),
    allows_unverified_draft=True,
)
EXTERNAL_PUBLIC_LLM_PROFILE = ModelProviderProfile(
    provider_id="external-public-llm",
    locality="external_public",
    allowed_privacy_tiers=("public",),
    allows_unverified_draft=False,
)
WORK_AUTHORIZED_LLM_PROFILE = ModelProviderProfile(
    provider_id="work-authorized-llm",
    locality="work_authorized",
    allowed_privacy_tiers=("public", "single_repo", "work"),
    allows_unverified_draft=False,
)


# Named constructors keep callers from having to duplicate the canonical
# profiles while retaining immutable profile values.
def local_jev_loopback_profile() -> ModelProviderProfile:
    return LOCAL_JEV_LOOPBACK_PROFILE


def external_public_llm_profile() -> ModelProviderProfile:
    return EXTERNAL_PUBLIC_LLM_PROFILE


def work_authorized_llm_profile() -> ModelProviderProfile:
    return WORK_AUTHORIZED_LLM_PROFILE


@dataclass(frozen=True, slots=True)
class TargetRepoBinding:
    repo_id: str
    privacy_tier: PrivacyTier
    scope_id: str

    def __post_init__(self) -> None:
        if type(self.repo_id) is not str or not self.repo_id.strip():
            raise ValueError("repo_id must be a non-empty string")
        if self.privacy_tier not in _VALID_PRIVACY_TIERS:
            raise ValueError("target repo privacy_tier is unknown")
        if type(self.scope_id) is not str:
            raise TypeError("scope_id must be an exact string")


@dataclass(frozen=True, slots=True)
class DeliveryDisposition:
    allowed: bool
    status: str
    retryable: bool
    reason: str

    def __post_init__(self) -> None:
        if type(self.allowed) is not bool or type(self.retryable) is not bool:
            raise TypeError("allowed and retryable must be exact bools")
        if type(self.status) is not str or not self.status:
            raise ValueError("status must be a non-empty string")
        if type(self.reason) is not str or not self.reason:
            raise ValueError("reason must be a non-empty string")


class PrivacyPolicyMatrix:
    """The single authorization matrix used before model calls and delivery."""

    def authorize_model_call(
        self,
        *,
        privacy_tier: str,
        zero_pii_verified: bool,
        provider: ModelProviderProfile,
    ) -> None:
        if privacy_tier not in _VALID_PRIVACY_TIERS:
            raise PrivacyPolicyDeniedError(
                "unknown_privacy_tier", privacy_tier, getattr(provider, "locality", None)
            )
        if type(zero_pii_verified) is not bool:
            # This is intentionally the same external-model denial as any
            # unverified draft; truthiness must never widen authorization.
            if not (
                provider.locality == "local_loopback"
                and provider.allows_unverified_draft is True
            ):
                raise PrivacyPolicyDeniedError(
                    "unverified_draft_external_model_denied", privacy_tier, provider.locality
                )
        elif zero_pii_verified is not True and not (
            provider.locality == "local_loopback" and provider.allows_unverified_draft is True
        ):
            raise PrivacyPolicyDeniedError(
                "unverified_draft_external_model_denied", privacy_tier, provider.locality
            )
        if privacy_tier not in provider.allowed_privacy_tiers:
            raise PrivacyPolicyDeniedError(
                "privacy_tier_model_provider_denied", privacy_tier, provider.locality
            )

    def authorize_delivery(
        self,
        *,
        candidate_privacy_tier: str,
        candidate_scope_id: str,
        target_kind: str,
        host_role: str,
        has_private_work_repo: bool,
        target_repo: TargetRepoBinding | None = None,
    ) -> DeliveryDisposition:
        if candidate_privacy_tier not in _VALID_PRIVACY_TIERS:
            raise PrivacyPolicyDeniedError("unknown_privacy_tier", candidate_privacy_tier, host_role)
        if host_role not in _VALID_HOST_ROLES:
            raise PrivacyPolicyDeniedError("unknown_host_role", candidate_privacy_tier, host_role)
        if type(has_private_work_repo) is not bool:
            raise TypeError("has_private_work_repo must be an exact bool")
        if type(candidate_scope_id) is not str:
            raise TypeError("candidate_scope_id must be an exact string")

        if candidate_privacy_tier == "public" and candidate_scope_id != "global_public":
            raise PrivacyPolicyDeniedError("public_scope_mismatch")
        if candidate_privacy_tier != "public" and target_kind == "public_skill":
            raise PrivacyPolicyDeniedError(
                f"{candidate_privacy_tier}_to_public_denied", candidate_privacy_tier, host_role
            )
        if candidate_privacy_tier != "work" and target_kind == "private_work_skill":
            raise PrivacyPolicyDeniedError(
                "private_work_skill_requires_work", candidate_privacy_tier, host_role
            )

        if target_kind == "repo_agents_md":
            if target_repo is not None:
                if target_repo.privacy_tier != candidate_privacy_tier or (
                    candidate_privacy_tier == "single_repo"
                    and target_repo.scope_id != candidate_scope_id
                ):
                    raise PrivacyPolicyDeniedError(
                        "repo_agents_md_target_tier_mismatch", candidate_privacy_tier, host_role
                    )
            elif candidate_privacy_tier == "work":
                # A work AGENTS.md target is never inferred from the host or
                # adapter; its work-tier binding must be explicit.  This is a
                # hard target-parity denial, not a retryable local-only route.
                raise PrivacyPolicyDeniedError(
                    "repo_agents_md_target_tier_mismatch", candidate_privacy_tier, host_role
                )

        if target_repo is not None and (
            not target_repo.scope_id.strip()
            or target_repo.scope_id != candidate_scope_id
            or (
                candidate_privacy_tier == "public"
                and candidate_scope_id != "global_public"
            )
            or (
                target_repo.privacy_tier == "public"
                and target_repo.scope_id != "global_public"
            )
        ):
            raise PrivacyPolicyDeniedError(
                "repo_agents_md_target_tier_mismatch", candidate_privacy_tier, host_role
            )

        private_work_target = target_kind == "private_work_skill" or (
            candidate_privacy_tier == "work"
            and target_kind in {"whole_skill_create", "whole_skill_retire"}
        )
        if private_work_target and (host_role != "primary" or not has_private_work_repo):
            return DeliveryDisposition(
                allowed=False,
                status="local_only_deploy_blocked",
                retryable=False,
                reason="no_private_work_repo" if not has_private_work_repo else "private_work_repo_primary_host_only",
            )

        return DeliveryDisposition(allowed=True, status="allowed", retryable=False, reason="authorized")


__all__ = [
    "DeliveryDisposition",
    "EXTERNAL_PUBLIC_LLM_PROFILE",
    "LOCAL_JEV_LOOPBACK_PROFILE",
    "ModelProviderProfile",
    "PrivacyPolicyDeniedError",
    "PrivacyPolicyMatrix",
    "TargetRepoBinding",
    "WORK_AUTHORIZED_LLM_PROFILE",
    "external_public_llm_profile",
    "local_jev_loopback_profile",
    "work_authorized_llm_profile",
]
