"""RSI v2 Control Plane leaf foundations (W1-C).

Zero upward dependencies: exposes shared promoted evidence models,
SpecValidator (Stage 1 + Stage 2), PrivacyGuard (RG-01), and
CleanWorktreeManager (RG-04).
"""

from .evidence_models import (
    EvidenceArtifacts,
    EvidenceBundle,
    EvidenceRef,
    SCHEMA_VERSION_V1,
    ScorerReport,
    ScorerResult,
    SessionDossier,
    SessionKey,
    SkillExposure,
    SkillVersionRef,
    ToolEvent,
    ToolSummary,
)
from .privacy_guard import (
    DraftPromotionError,
    PrivacyAuditResult,
    PrivacyGuard,
    PrivacyViolationError,
    PromotionProof,
)
from .spec_models import (
    CompiledAutomationInstance,
    NormalizedRepoRef,
    OpenFactoryExecutionProfile,
    SpecValidationIssue,
    SpecValidationResult,
)
from .spec_validator import (
    DEFAULT_SCHEMAS_DIR,
    Draft202012SchemaValidator,
    GATE_STAGE_ORDER,
    HOST_TO_BUDDY_MAP,
    SpecValidator,
    UPSTREAM_SCHEMA_SHA256,
    compute_repo_refs_fingerprint,
)
from .control import RSIControl
from .gate_evaluator import (
    GateDecision,
    GateEvaluator,
    GateManifestError,
    HardGateResult,
    SoftAdvisoryResult,
)
from .scheduler_compiler import (
    CompiledScheduleInstance,
    CompiledSchedulePlan,
    RollbackSnapshotReceipt,
    SchedulerCompiler,
)
from .worktree_manager import (
    COMMIT_SHA40_RE,
    CleanWorktreeManager,
    CleanWorktreeReceipt,
    InvalidCommitShaError,
    WorktreeCleanlinessReport,
    WorktreeError,
    WorktreePlan,
    validate_commit_sha,
)

__all__ = [
    "COMMIT_SHA40_RE",
    "CleanWorktreeManager",
    "CleanWorktreeReceipt",
    "CompiledAutomationInstance",
    "CompiledScheduleInstance",
    "CompiledSchedulePlan",
    "GateDecision",
    "GateEvaluator",
    "GateManifestError",
    "HardGateResult",
    "RSIControl",
    "RollbackSnapshotReceipt",
    "SchedulerCompiler",
    "SoftAdvisoryResult",
    "DEFAULT_SCHEMAS_DIR",
    "Draft202012SchemaValidator",
    "DraftPromotionError",
    "EvidenceArtifacts",
    "EvidenceBundle",
    "EvidenceRef",
    "GATE_STAGE_ORDER",
    "HOST_TO_BUDDY_MAP",
    "InvalidCommitShaError",
    "NormalizedRepoRef",
    "OpenFactoryExecutionProfile",
    "PrivacyAuditResult",
    "PrivacyGuard",
    "PrivacyViolationError",
    "PromotionProof",
    "SCHEMA_VERSION_V1",
    "ScorerReport",
    "ScorerResult",
    "SessionDossier",
    "SessionKey",
    "SkillExposure",
    "SkillVersionRef",
    "SpecValidationIssue",
    "SpecValidationResult",
    "SpecValidator",
    "ToolEvent",
    "ToolSummary",
    "UPSTREAM_SCHEMA_SHA256",
    "WorktreeCleanlinessReport",
    "WorktreeError",
    "WorktreePlan",
    "compute_repo_refs_fingerprint",
    "validate_commit_sha",
]
