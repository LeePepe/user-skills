"""Immutable models for SpecValidator 2-stage validation and Open-Factory profile (W1-C leaf)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


ValidationStage = Literal["syntax", "semantics", "profile", "upstream_integrity"]


@dataclass(frozen=True)
class SpecValidationIssue:
    """Single deterministic validation issue produced by Stage 1 or Stage 2."""

    stage: ValidationStage
    code: str
    message: str
    path: str = "$"


@dataclass(frozen=True)
class NormalizedRepoRef:
    """Canonicalized Open-Factory startingRepoRefs entry with 40-char lowercase hex SHA."""

    code_forge: str
    owner: str
    repo: str
    ref: str

    @property
    def canonical_string(self) -> str:
        return f"{self.code_forge}:{self.owner}/{self.repo}@{self.ref}"


@dataclass(frozen=True)
class CompiledAutomationInstance:
    """Host-bound schedule instance compiled from a validated rsi-automation template."""

    instance_id: str
    template_id: str
    host_scope: str
    host_role: str
    buddy_role: str
    offset_minutes: int
    cron: str | None
    timezone: str
    cadence_kind: str = "cron"
    interval_minutes: int | None = None


@dataclass(frozen=True)
class OpenFactoryExecutionProfile:
    """Fail-closed local execution profile for open-factory-spec v0.1 scorers and benchmarks."""

    allowed_runners: frozenset[str] = frozenset({"local", "local-worktree"})
    allowed_blueprint_stages: frozenset[str] = frozenset()
    allowed_workers: frozenset[str] = frozenset()
    supported_scope_modes: frozenset[str] = frozenset({"task"})


@dataclass(frozen=True)
class SpecValidationResult:
    """Structured output of SpecValidator Stage 1 + Stage 2 pipeline."""

    ok: bool
    schema_name: str
    issues: tuple[SpecValidationIssue, ...] = ()
    repo_refs: tuple[NormalizedRepoRef, ...] = ()
    repo_refs_fingerprint_sha256: str | None = None
    compiled_instances: tuple[CompiledAutomationInstance, ...] = ()

    @property
    def error_codes(self) -> tuple[str, ...]:
        return tuple(issue.code for issue in self.issues)

    @property
    def messages(self) -> tuple[str, ...]:
        return tuple(f"[{issue.stage}:{issue.code}] {issue.path}: {issue.message}" for issue in self.issues)
