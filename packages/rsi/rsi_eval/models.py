"""Public RSI evaluation value types.

Promoted evidence types are owned by :mod:`rsi_control.evidence_models`; the
remaining classes are immutable outputs specific to the evaluation plane.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from types import MappingProxyType
from typing import Any, Literal, Mapping

from rsi_control.evidence_models import (
    EvidenceArtifacts,
    EvidenceBundle,
    EvidenceRef,
    ScorerReport,
    ScorerResult,
    SessionDossier,
    SessionKey,
    SkillExposure,
    SkillVersionRef,
    ToolEvent,
    ToolSummary,
)

EvalStatus = Literal["pass", "fail", "incomplete_evidence"]
JevBand = Literal["high_confidence", "grey_zone", "low_confidence"]
TasteBucket = Literal["universal_taste", "product_taste", "one_off_context"]
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _freeze_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError("mapping value must implement Mapping")
    return MappingProxyType(dict(value))


def _freeze_strings(values: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if type(values) not in (tuple, list):
        raise TypeError("values must be a tuple or list")
    out = tuple(values)
    if not all(type(item) is str and item for item in out):
        raise ValueError("values must contain non-empty strings")
    return out


@dataclass(frozen=True)
class EvalCheckResult:
    name: str
    passed: bool
    message: str = ""
    missing_artifacts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("name must be non-empty")
        if type(self.passed) is not bool:
            raise ValueError("passed must be a strict bool")
        object.__setattr__(self, "missing_artifacts", _freeze_strings(self.missing_artifacts))


@dataclass(frozen=True)
class EvalVerdict:
    status: EvalStatus
    checks: tuple[EvalCheckResult, ...]
    missing_artifacts: tuple[str, ...]
    duration_ms: int

    def __post_init__(self) -> None:
        if self.status not in ("pass", "fail", "incomplete_evidence"):
            raise ValueError(f"invalid status: {self.status!r}")
        object.__setattr__(self, "checks", tuple(self.checks))
        if not all(type(item) is EvalCheckResult for item in self.checks):
            raise TypeError("checks must contain EvalCheckResult values")
        object.__setattr__(self, "missing_artifacts", _freeze_strings(self.missing_artifacts))
        if type(self.duration_ms) is not int or self.duration_ms < 0:
            raise ValueError("duration_ms must be a non-negative int")


@dataclass(frozen=True)
class BenchmarkVerdict:
    task_slug: str
    repo_refs_fingerprint_sha256: str
    status: EvalStatus
    metrics: Mapping[str, Any]
    worktree_receipt: Mapping[str, Any] | object | None
    cleanliness: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if type(self.task_slug) is not str or not self.task_slug:
            raise ValueError("task_slug must be a non-empty string")
        if type(self.repo_refs_fingerprint_sha256) is not str or not _SHA256_RE.fullmatch(
            self.repo_refs_fingerprint_sha256
        ):
            raise ValueError("repo_refs_fingerprint_sha256 must be lowercase SHA-256 hex")
        if self.status not in ("pass", "fail", "incomplete_evidence"):
            raise ValueError(f"invalid status: {self.status!r}")
        object.__setattr__(self, "metrics", _freeze_mapping(self.metrics))
        if isinstance(self.worktree_receipt, Mapping):
            object.__setattr__(self, "worktree_receipt", _freeze_mapping(self.worktree_receipt))
        if self.cleanliness is not None:
            object.__setattr__(self, "cleanliness", _freeze_mapping(self.cleanliness))

    @staticmethod
    def _detached_wire(value: Any) -> Any:
        if isinstance(value, Mapping):
            return {str(key): BenchmarkVerdict._detached_wire(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [BenchmarkVerdict._detached_wire(item) for item in value]
        if hasattr(value, "to_wire_dict") and callable(value.to_wire_dict):
            return BenchmarkVerdict._detached_wire(value.to_wire_dict())
        return value

    def _cleanliness_wire(self) -> dict[str, Any] | None:
        cleanliness = self.cleanliness
        if cleanliness is None:
            return None
        return self._detached_wire(cleanliness)

    def to_wire_dict(self) -> dict[str, Any]:
        receipt = self.worktree_receipt
        if isinstance(receipt, Mapping):
            receipt_wire: Any = self._detached_wire(receipt)
        elif receipt is None:
            receipt_wire = None
        else:
            cleanliness = getattr(receipt, "cleanliness", None)
            if cleanliness is not None and not isinstance(cleanliness, Mapping):
                cleanliness = {
                    "isClean": cleanliness.is_clean,
                    "headSha": cleanliness.head_sha,
                    "isDetached": cleanliness.is_detached,
                    "dirtyEntries": list(cleanliness.dirty_entries),
                }
            receipt_wire = {
                "repoRoot": str(receipt.repo_root),
                "worktreeDir": str(receipt.worktree_dir),
                "commitSha": receipt.commit_sha,
                "dryRun": receipt.dry_run,
                "plannedCommands": [list(cmd) for cmd in receipt.planned_commands],
                "cleanliness": self._detached_wire(cleanliness),
            }
        out: dict[str, Any] = {
            "taskSlug": self.task_slug,
            "repoRefsFingerprintSha256": self.repo_refs_fingerprint_sha256,
            "status": self.status,
            "metrics": self._detached_wire(self.metrics),
            "worktreeReceipt": receipt_wire,
        }
        cleanliness_wire = self._cleanliness_wire()
        if cleanliness_wire is not None:
            out["cleanliness"] = cleanliness_wire
        return out


@dataclass(frozen=True)
class JevFastDecision:
    question_id: str
    question_type: Literal["noul", "choice", "score"]
    label: str
    confidence: float
    margin: float
    band: JevBand
    latency_ms: int
    escalate_to_l2: bool
    fingerprint_sha256: str

    def __post_init__(self) -> None:
        if type(self.question_id) is not str or not self.question_id:
            raise ValueError("question_id must be a non-empty string")
        if type(self.label) is not str or not self.label:
            raise ValueError("label must be a non-empty string")
        if self.question_type not in ("noul", "choice", "score"):
            raise ValueError("question_type must be noul, choice, or score")
        if self.band not in ("high_confidence", "grey_zone", "low_confidence"):
            raise ValueError("invalid Jev band")
        if not 0.0 <= self.confidence <= 1.0 or not 0.0 <= self.margin <= 1.0:
            raise ValueError("confidence and margin must be unit intervals")
        if type(self.escalate_to_l2) is not bool:
            raise ValueError("escalate_to_l2 must be a strict bool")
        if type(self.latency_ms) is not int or self.latency_ms < 0:
            raise ValueError("latency_ms must be non-negative")
        if type(self.fingerprint_sha256) is not str or not _SHA256_RE.fullmatch(
            self.fingerprint_sha256
        ):
            raise ValueError("fingerprint_sha256 must be lowercase SHA-256 hex")


@dataclass(frozen=True)
class TasteClassificationResult:
    bucket: TasteBucket
    domain: Literal["architecture_code", "ui_design", "prose_spec"]
    confidence: float
    margin: float
    band: JevBand
    persistable_as_rubric: bool
    target_privacy_tier: Literal["public", "single_repo", "work"]
    reason: str

    def __post_init__(self) -> None:
        if self.bucket not in ("universal_taste", "product_taste", "one_off_context"):
            raise ValueError("invalid taste bucket")
        if self.domain not in ("architecture_code", "ui_design", "prose_spec"):
            raise ValueError("invalid taste domain")
        if not 0.0 <= self.confidence <= 1.0 or not 0.0 <= self.margin <= 1.0:
            raise ValueError("confidence and margin must be unit intervals")
        if self.band not in ("high_confidence", "grey_zone", "low_confidence"):
            raise ValueError("invalid Jev band")
        if type(self.persistable_as_rubric) is not bool:
            raise ValueError("persistable_as_rubric must be a strict bool")
        if self.bucket == "one_off_context" and self.persistable_as_rubric is not False:
            raise ValueError("one_off_context is physically non-persistable")
        if self.bucket == "universal_taste":
            if self.target_privacy_tier != "public":
                raise ValueError("universal_taste requires public privacy")
        elif self.target_privacy_tier == "public":
            raise ValueError("non-universal taste cannot use public privacy")


__all__ = [
    "EvidenceBundle",
    "SessionDossier",
    "ScorerReport",
    "ScorerResult",
    "EvidenceRef",
    "SessionKey",
    "ToolEvent",
    "ToolSummary",
    "SkillExposure",
    "SkillVersionRef",
    "EvidenceArtifacts",
    "EvalCheckResult",
    "EvalVerdict",
    "BenchmarkVerdict",
    "JevFastDecision",
    "TasteClassificationResult",
]
