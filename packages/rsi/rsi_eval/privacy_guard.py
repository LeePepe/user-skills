"""Zero-duplication facade for the sole W1-C PrivacyGuard implementation."""

from rsi_control.privacy_guard import (
    EvidenceResolver,
    InMemoryEvidenceResolver,
    PrivacyAuditResult,
    PrivacyGuard,
    PrivacyViolationError,
    PromotionProof,
    ResolvedEvidenceSlice,
)

# Compatibility spelling; both names identify the canonical exception object.
PrivacyViolation = PrivacyViolationError

__all__ = [
    "PrivacyGuard",
    "PromotionProof",
    "EvidenceResolver",
    "InMemoryEvidenceResolver",
    "ResolvedEvidenceSlice",
    "PrivacyAuditResult",
    "PrivacyViolation",
    "PrivacyViolationError",
]
