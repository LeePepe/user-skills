"""Fail-closed delivery contracts for RSI candidate patches."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import inspect
import json
from pathlib import Path
from typing import Any, Literal, Protocol

from rsi_control.evidence_models import EvidenceBundle
from rsi_control.privacy_guard import PrivacyGuard
from rsi_evolution.models import CandidateRecord


_REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_GATES_PATH = _REPO_ROOT / "rsi" / "config" / "gates.json"


class DeliveryViolationError(ValueError):
    """Raised when a delivery violates an integrity or routing invariant."""


class DeliveryPrivacyError(DeliveryViolationError):
    """Raised when a delivery crosses a prohibited privacy boundary."""


def _load_authoritative_trial_policy(
    source: str | Path | Mapping[str, Any] | None,
) -> tuple[str, bool]:
    path_or_doc: str | Path | Mapping[str, Any] = (
        DEFAULT_GATES_PATH if source is None else source
    )
    try:
        if isinstance(path_or_doc, Mapping):
            document = path_or_doc
        else:
            with Path(path_or_doc).open("r", encoding="utf-8") as stream:
                document = json.load(stream)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise DeliveryViolationError(f"unable to load authoritative gates.json: {exc}") from exc
    if not isinstance(document, Mapping):
        raise DeliveryViolationError("authoritative gates.json must be a mapping")
    trial_policy = document.get("trialPolicy")
    if not isinstance(trial_policy, Mapping):
        raise DeliveryViolationError("authoritative gates.json must contain trialPolicy")
    trial_status = trial_policy.get("trialStatus")
    auto_merge_enabled = trial_policy.get("autoMergeEnabled")
    if trial_status not in ("active", "graduated"):
        raise DeliveryViolationError("authoritative trialPolicy.trialStatus is invalid")
    if type(auto_merge_enabled) is not bool:
        raise DeliveryViolationError("authoritative trialPolicy.autoMergeEnabled must be an exact bool")
    return trial_status, auto_merge_enabled


@dataclass(frozen=True, slots=True)
class DeliveryPolicy:
    host_role: Literal["primary", "auxiliary"]
    trial_status: Literal["active", "graduated"]
    auto_merge_enabled: bool
    dry_run: bool = False
    owner_approved: bool = False
    target_repo_url: str | None = None
    gates_path_or_doc: str | Path | Mapping[str, Any] | None = None
    _gates_trial_status: str = field(init=False, repr=False, compare=False)
    _gates_auto_merge_enabled: bool = field(init=False, repr=False, compare=False)
    _auto_merge_blocked_by_trial: bool = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.host_role not in ("primary", "auxiliary"):
            raise ValueError("host_role must be 'primary' or 'auxiliary'")
        if self.trial_status not in ("active", "graduated"):
            raise ValueError("trial_status must be 'active' or 'graduated'")
        for name in ("auto_merge_enabled", "dry_run", "owner_approved"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be an exact bool")
        if self.target_repo_url is not None and (
            type(self.target_repo_url) is not str or not self.target_repo_url.strip()
        ):
            raise ValueError("target_repo_url must be a non-empty string or None")

        gates_trial_status, gates_auto_merge_enabled = _load_authoritative_trial_policy(
            self.gates_path_or_doc
        )
        gates_lock = gates_trial_status == "active" or gates_auto_merge_enabled is False
        # A graduated policy with auto-merge enabled would override the
        # authoritative manifest, so reject it rather than silently accepting it.
        if gates_lock and self.trial_status == "graduated" and self.auto_merge_enabled:
            raise DeliveryViolationError(
                "authoritative gates.json trial policy locks auto-merge off"
            )
        blocked = gates_lock or self.trial_status == "active"
        object.__setattr__(self, "_gates_trial_status", gates_trial_status)
        object.__setattr__(self, "_gates_auto_merge_enabled", gates_auto_merge_enabled)
        object.__setattr__(self, "_auto_merge_blocked_by_trial", blocked)

    @property
    def effective_auto_merge_enabled(self) -> bool:
        return False if self.auto_merge_blocked_by_trial else self.auto_merge_enabled

    @property
    def auto_merge_blocked_by_trial(self) -> bool:
        return self._auto_merge_blocked_by_trial


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    adapter_name: str
    candidate_id: str
    sink_kind: str
    target_ref: str
    privacy_tier: str
    scope_id: str
    status: Literal["pr_opened", "patch_prepared", "dry_run", "blocked"]
    auto_merge_enabled: Literal[False] | bool
    auto_merge_blocked_by_trial: bool
    pr_url: str | None
    patch_sha256: str | None
    worktree_path: str | None
    reason: str

    def __post_init__(self) -> None:
        if type(self.auto_merge_enabled) is not bool:
            raise TypeError("auto_merge_enabled must be an exact bool")
        if type(self.auto_merge_blocked_by_trial) is not bool:
            raise TypeError("auto_merge_blocked_by_trial must be an exact bool")
        if self.auto_merge_blocked_by_trial and self.auto_merge_enabled:
            raise ValueError("active trial receipt cannot enable auto-merge")
        if self.status == "pr_opened" and not self.pr_url:
            raise ValueError("pr_opened receipt requires pr_url")


class DeliveryAdapter(Protocol):
    adapter_name: str

    def supports(self, candidate: Any) -> bool: ...

    def deliver(
        self,
        candidate: Any,
        bundle: EvidenceBundle,
        patch_text: str,
        policy: DeliveryPolicy,
    ) -> DeliveryReceipt: ...


PrOpener = Callable[..., str | Mapping[str, Any] | object | None]


def _require_allowed_audit(audit: Any, *, context: str) -> None:
    ok = getattr(audit, "ok", audit)
    if ok is not True:
        violations = getattr(audit, "violations", ())
        raise DeliveryPrivacyError(f"RG-01 blocked {context}: {tuple(violations)!r}")


def _verify_delivery_preconditions(
    candidate: Any,
    bundle: Any,
    patch_text: str,
    policy: DeliveryPolicy,
    *,
    privacy_guard: PrivacyGuard,
    expected_privacy_tiers: Sequence[str],
    expected_target_kinds: Sequence[str],
) -> tuple[bool, bool]:
    """Re-verify delivery evidence, privacy, ownership, routing and trial state."""
    if type(candidate) is not CandidateRecord:
        raise DeliveryViolationError("candidate must be an exact CandidateRecord")
    if type(policy) is not DeliveryPolicy:
        raise DeliveryViolationError("policy must be an exact DeliveryPolicy")
    if candidate.status not in ("scored_ready", "needs_owner_decision", "promoted_to_outcome"):
        raise DeliveryViolationError(
            f"candidate status {candidate.status!r} is not eligible for delivery"
        )
    if not isinstance(candidate.scorer_result, Mapping) or candidate.scorer_result.get("verdict") != "scored":
        raise DeliveryViolationError("candidate must have a scored scorer_result")
    if (
        candidate.requires_owner is True or candidate.status == "needs_owner_decision"
    ) and policy.owner_approved is not True:
        raise DeliveryViolationError("candidate requires explicit owner approval")
    if type(bundle) is not EvidenceBundle:
        raise DeliveryViolationError("bundle must be an exact EvidenceBundle")
    if type(patch_text) is not str or not patch_text.strip():
        raise DeliveryViolationError("patch_text must be a non-empty exact string")
    if bundle.zero_pii_verified is not True:
        raise DeliveryViolationError("bundle.zero_pii_verified must be exactly True")
    if bundle.evidence_complete is not True:
        raise DeliveryViolationError("bundle.evidence_complete must be exactly True")
    if bundle.scorable is not True:
        raise DeliveryViolationError("bundle.scorable must be exactly True")
    if bundle.bundle_id != getattr(candidate, "evidence_bundle_id", None):
        raise DeliveryViolationError("bundle.bundle_id does not match candidate.evidence_bundle_id")
    if bundle.privacy_tier != getattr(candidate, "privacy_tier", None):
        raise DeliveryViolationError("bundle.privacy_tier does not match candidate.privacy_tier")
    if bundle.scope_id != getattr(candidate, "scope_id", None):
        raise DeliveryViolationError("bundle.scope_id does not match candidate.scope_id")
    if candidate.privacy_tier not in expected_privacy_tiers:
        raise DeliveryPrivacyError(
            f"privacy_tier={candidate.privacy_tier!r} is not permitted for this adapter"
        )
    if candidate.target_kind not in expected_target_kinds:
        raise DeliveryViolationError(
            f"target_kind={candidate.target_kind!r} is not permitted for this adapter"
        )
    _require_allowed_audit(privacy_guard.audit_text(patch_text), context="patch_text")
    try:
        wire = candidate.to_wire_dict()
    except AttributeError as exc:
        raise DeliveryViolationError("candidate must provide to_wire_dict()") from exc
    _require_allowed_audit(privacy_guard.audit_payload(wire), context="candidate payload")

    blocked = policy.auto_merge_blocked_by_trial
    effective_auto_merge = False if blocked else policy.effective_auto_merge_enabled
    if blocked and effective_auto_merge is not False:
        raise DeliveryViolationError("active trial did not lock auto-merge off")
    return effective_auto_merge, blocked


def _patch_sha256(patch_text: str) -> str:
    return hashlib.sha256(patch_text.encode("utf-8")).hexdigest()


def _call_pr_opener(
    opener: PrOpener,
    *,
    candidate: Any,
    bundle: EvidenceBundle,
    patch_text: str,
    policy: DeliveryPolicy,
    auto_merge_enabled: bool,
    target_repo_url: str | None,
) -> Any:
    values: dict[str, Any] = {
        "candidate": candidate,
        "bundle": bundle,
        "patch_text": patch_text,
        "policy": policy,
        "auto_merge": auto_merge_enabled,
        "auto_merge_enabled": auto_merge_enabled,
        "dry_run": policy.dry_run,
        "target_repo_url": target_repo_url,
    }
    signature = inspect.signature(opener)
    has_var_kwargs = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in signature.parameters.values())
    kwargs = {k: v for k, v in values.items() if has_var_kwargs or k in signature.parameters}
    return opener(**kwargs)


def _opened_pr_url(result: Any) -> str:
    value: Any = None
    if isinstance(result, str):
        value = result
    elif isinstance(result, Mapping):
        value = result.get("pr_url", result.get("prUrl", result.get("url")))
    else:
        value = getattr(result, "pr_url", getattr(result, "url", None))
    if type(value) is not str or not value.strip():
        raise DeliveryViolationError("pr_opener did not return a non-empty PR URL")
    return value


class DeliveryRouter:
    """Select exactly one adapter, never a best-effort or priority fallback."""

    def __init__(self, adapters: Sequence[DeliveryAdapter]):
        self.adapters = tuple(adapters)
        if not self.adapters:
            raise ValueError("DeliveryRouter requires at least one adapter")

    def select(self, candidate: Any) -> DeliveryAdapter:
        matches = tuple(adapter for adapter in self.adapters if adapter.supports(candidate))
        if len(matches) != 1:
            raise DeliveryPrivacyError(
                f"expected exactly one delivery adapter for "
                f"({getattr(candidate, 'privacy_tier', None)!r}, "
                f"{getattr(candidate, 'target_kind', None)!r}); got {len(matches)}"
            )
        return matches[0]

    route = select

    def deliver(
        self,
        candidate: Any,
        bundle: EvidenceBundle,
        patch_text: str,
        policy: DeliveryPolicy,
    ) -> DeliveryReceipt:
        return self.select(candidate).deliver(candidate, bundle, patch_text, policy)


__all__ = [
    "DeliveryAdapter",
    "DeliveryPolicy",
    "DeliveryPrivacyError",
    "DeliveryReceipt",
    "DeliveryRouter",
    "DeliveryViolationError",
    "_call_pr_opener",
    "_opened_pr_url",
    "_patch_sha256",
    "_verify_delivery_preconditions",
]
