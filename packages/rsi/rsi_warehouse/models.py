"""Pure value models for the RSI v2 Data Plane (zero upward dependencies)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal

SCHEMA_VERSION: str = "rsi-spec/v1"

DisclosureLevel = Literal["L0", "L1", "L2"]


def _deep_freeze(value: Any) -> Any:
    """Recursively freeze nested mappings and sequences into immutable views/tuples."""
    if isinstance(value, Mapping):
        return MappingProxyType({k: _deep_freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_deep_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_deep_freeze(item) for item in value)
    return value


def _deep_thaw(value: Any) -> Any:
    """Recursively convert frozen structures into freshly detached mutable wire dicts/lists."""
    if isinstance(value, Mapping):
        return {k: _deep_thaw(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_deep_thaw(item) for item in value]
    if isinstance(value, (frozenset, set)):
        return [_deep_thaw(item) for item in value]
    return value


@dataclass(frozen=True)
class SessionKey:
    """Composite session key aligned 1:1 with fact_session(device_id, agent_host, external_session_id)."""

    device_id: str
    agent_host: str
    external_session_id: str

    def __post_init__(self) -> None:
        if not self.device_id or not self.device_id.strip():
            raise ValueError("SessionKey.device_id must be non-empty")
        if not self.agent_host or not self.agent_host.strip():
            raise ValueError("SessionKey.agent_host must be non-empty")
        if not self.external_session_id or not self.external_session_id.strip():
            raise ValueError("SessionKey.external_session_id must be non-empty")

    def to_wire_dict(self) -> dict[str, str]:
        return {
            "deviceId": self.device_id,
            "agentHost": self.agent_host,
            "externalSessionId": self.external_session_id,
        }


@dataclass(frozen=True)
class EvidenceRef:
    """Lossless logical pointer to an immutable raw evidence slice."""

    kind: str
    ref_id: str
    source_generation_id: str
    content_sha256: str
    pointer_uri: str
    byte_start: int | None = None
    byte_end: int | None = None
    line_start: int | None = None
    line_end: int | None = None
    captured_at_utc_ms: int | None = None

    def __post_init__(self) -> None:
        for field_name in ("byte_start", "byte_end", "line_start", "line_end", "captured_at_utc_ms"):
            val = getattr(self, field_name)
            if val is not None and type(val) is not int:
                raise ValueError(f"EvidenceRef.{field_name} must be an exact int or None")
        if (self.byte_start is None) != (self.byte_end is None):
            raise ValueError(
                "EvidenceRef byte_start and byte_end must either both be set or both be None"
            )
        if (self.line_start is None) != (self.line_end is None):
            raise ValueError(
                "EvidenceRef line_start and line_end must either both be set or both be None"
            )
        has_bytes = self.byte_start is not None and self.byte_end is not None
        has_lines = self.line_start is not None and self.line_end is not None
        if not has_bytes and not has_lines:
            raise ValueError(
                "EvidenceRef requires at least one complete coordinate pair (bytes or lines)"
            )
        if has_bytes:
            assert self.byte_start is not None and self.byte_end is not None
            if self.byte_start < 0 or self.byte_end < self.byte_start:
                raise ValueError("EvidenceRef requires 0 <= byte_start <= byte_end")
        if has_lines:
            assert self.line_start is not None and self.line_end is not None
            if self.line_start < 1 or self.line_end < self.line_start:
                raise ValueError("EvidenceRef requires 1 <= line_start <= line_end")
        if self.captured_at_utc_ms is not None and self.captured_at_utc_ms < 0:
            raise ValueError("EvidenceRef.captured_at_utc_ms must be >= 0")

    def to_wire_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": self.kind,
            "refId": self.ref_id,
            "sourceGenerationId": self.source_generation_id,
            "contentSha256": self.content_sha256,
            "pointerUri": self.pointer_uri,
        }
        if self.byte_start is not None and self.byte_end is not None:
            payload["byteStart"] = self.byte_start
            payload["byteEnd"] = self.byte_end
        if self.line_start is not None and self.line_end is not None:
            payload["lineStart"] = self.line_start
            payload["lineEnd"] = self.line_end
        if self.captured_at_utc_ms is not None:
            payload["capturedAtUtcMs"] = self.captured_at_utc_ms
        return payload


@dataclass(frozen=True)
class ToolSummary:
    """Aggregated tool invocation summary for a session dossier."""

    total_calls: int
    error_calls: int
    timeout_calls: int = 0
    distinct_tools: tuple[str, ...] = ()

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "totalCalls": self.total_calls,
            "errorCalls": self.error_calls,
            "timeoutCalls": self.timeout_calls,
            "distinctTools": list(self.distinct_tools),
        }


@dataclass(frozen=True)
class SkillExposureSummary:
    """Per-skill exposure summary inside a session dossier."""

    skill_slug: str
    exposure_count: int
    commit_sha: str | None = None
    content_sha256: str | None = None

    def to_wire_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "skillSlug": self.skill_slug,
            "exposureCount": self.exposure_count,
        }
        if self.commit_sha is not None:
            payload["commitSha"] = self.commit_sha
        if self.content_sha256 is not None:
            payload["contentSha256"] = self.content_sha256
        return payload


@dataclass(frozen=True)
class SessionDossierDraft:
    """Unverified session dossier draft emitted by rsi_warehouse (zeroPiiVerified is fixed False)."""

    dossier_id: str
    session_key: SessionKey
    privacy_tier: str
    scope_id: str
    user_intent: str | None
    tool_summary: ToolSummary
    skill_exposures: tuple[SkillExposureSummary, ...]
    raw_pointers: tuple[EvidenceRef, ...]
    schema_version: str = SCHEMA_VERSION
    host_role: str | None = None
    started_at_utc_ms: int | None = None
    ended_at_utc_ms: int | None = None
    turn_count: int = 0
    observation_ids: tuple[str, ...] = ()
    zero_pii_verified: Literal[False] = False

    def __post_init__(self) -> None:
        if self.zero_pii_verified is not False:
            raise ValueError(
                "SessionDossierDraft.zero_pii_verified MUST be False; "
                "only PrivacyGuard.promote_draft() may mint zeroPiiVerified=True"
            )
        if not isinstance(self.skill_exposures, Sequence) or isinstance(
            self.skill_exposures, (str, bytes)
        ):
            raise TypeError(
                "SessionDossierDraft.skill_exposures must be a sequence of SkillExposureSummary"
            )
        exposures = tuple(self.skill_exposures)
        if not all(isinstance(item, SkillExposureSummary) for item in exposures):
            raise TypeError(
                "SessionDossierDraft.skill_exposures items must be SkillExposureSummary instances"
            )
        object.__setattr__(self, "skill_exposures", exposures)

        if not isinstance(self.raw_pointers, Sequence) or isinstance(
            self.raw_pointers, (str, bytes)
        ):
            raise TypeError(
                "SessionDossierDraft.raw_pointers must be a sequence of EvidenceRef"
            )
        pointers = tuple(self.raw_pointers)
        if not all(isinstance(item, EvidenceRef) for item in pointers):
            raise TypeError(
                "SessionDossierDraft.raw_pointers items must be EvidenceRef instances"
            )
        object.__setattr__(self, "raw_pointers", pointers)

        if not isinstance(self.observation_ids, Sequence) or isinstance(
            self.observation_ids, (str, bytes)
        ):
            raise TypeError(
                "SessionDossierDraft.observation_ids must be a sequence of strings"
            )
        obs_ids = tuple(self.observation_ids)
        if not all(isinstance(item, str) for item in obs_ids):
            raise TypeError(
                "SessionDossierDraft.observation_ids items must be strings"
            )
        object.__setattr__(self, "observation_ids", obs_ids)

    @property
    def zeroPiiVerified(self) -> Literal[False]:
        return self.zero_pii_verified

    def to_wire_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schemaVersion": self.schema_version,
            "dossierId": self.dossier_id,
            "sessionKey": self.session_key.to_wire_dict(),
            "privacyTier": self.privacy_tier,
            "scopeId": self.scope_id,
            "userIntent": self.user_intent,
            "toolSummary": self.tool_summary.to_wire_dict(),
            "skillExposures": [item.to_wire_dict() for item in self.skill_exposures],
            "rawPointers": [ptr.to_wire_dict() for ptr in self.raw_pointers],
            "turnCount": self.turn_count,
            "zeroPiiVerified": False,
        }
        if self.host_role is not None:
            payload["hostRole"] = self.host_role
        if self.started_at_utc_ms is not None:
            payload["startedAtUtcMs"] = self.started_at_utc_ms
        if self.ended_at_utc_ms is not None:
            payload["endedAtUtcMs"] = self.ended_at_utc_ms
        if self.observation_ids:
            payload["observationIds"] = list(self.observation_ids)
        return payload


@dataclass(frozen=True)
class EvidenceDraft:
    """Unverified evidence draft emitted by rsi_warehouse (zeroPiiVerified=False, scorable=False)."""

    draft_id: str
    eval_kind: str
    device_id: str
    privacy_tier: str
    scope_id: str
    source_observation_ids: tuple[str, ...]
    assembled_at_utc_ms: int
    schema_version: str = SCHEMA_VERSION
    dossier: SessionDossierDraft | None = None
    user_intent: str | None = None
    tool_events: tuple[Mapping[str, Any], ...] = ()
    skill_versions: tuple[Mapping[str, Any], ...] = ()
    artifacts: Mapping[str, Any] = field(
        default_factory=lambda: MappingProxyType({"diff": None, "verifyOutput": None, "rawPointers": ()})
    )
    missing_artifacts: tuple[str, ...] = ()
    zero_pii_verified: Literal[False] = False
    scorable: Literal[False] = False

    def __post_init__(self) -> None:
        if self.zero_pii_verified is not False:
            raise ValueError(
                "EvidenceDraft.zero_pii_verified MUST be False; "
                "only PrivacyGuard.promote_draft() may mint zeroPiiVerified=True"
            )
        if self.scorable is not False:
            raise ValueError("EvidenceDraft.scorable MUST be False")
        if not self.source_observation_ids:
            raise ValueError("EvidenceDraft.source_observation_ids must be non-empty")

        object.__setattr__(self, "source_observation_ids", tuple(self.source_observation_ids))
        object.__setattr__(self, "missing_artifacts", tuple(self.missing_artifacts))
        object.__setattr__(self, "tool_events", _deep_freeze(tuple(self.tool_events)))
        object.__setattr__(self, "skill_versions", _deep_freeze(tuple(self.skill_versions)))

        raw_artifacts = dict(self.artifacts) if isinstance(self.artifacts, Mapping) else {}
        normalized_artifacts = {
            "diff": raw_artifacts.get("diff"),
            "verifyOutput": raw_artifacts.get("verifyOutput"),
            "rawPointers": raw_artifacts.get("rawPointers", ()),
        }
        for k, v in raw_artifacts.items():
            if k not in normalized_artifacts:
                normalized_artifacts[k] = v
        object.__setattr__(self, "artifacts", _deep_freeze(normalized_artifacts))

    @property
    def zeroPiiVerified(self) -> Literal[False]:
        return self.zero_pii_verified

    def to_wire_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schemaVersion": self.schema_version,
            "draftId": self.draft_id,
            "evalKind": self.eval_kind,
            "deviceId": self.device_id,
            "privacyTier": self.privacy_tier,
            "scopeId": self.scope_id,
            "sourceObservationIds": list(self.source_observation_ids),
            "dossier": self.dossier.to_wire_dict() if self.dossier is not None else None,
            "userIntent": self.user_intent,
            "toolEvents": _deep_thaw(self.tool_events),
            "skillVersions": _deep_thaw(self.skill_versions),
            "artifacts": _deep_thaw(self.artifacts),
            "zeroPiiVerified": False,
            "scorable": False,
            "missingArtifacts": list(self.missing_artifacts),
            "assembledAtUtcMs": self.assembled_at_utc_ms,
        }
        return payload


@dataclass(frozen=True)
class IngestReceipt:
    """Structured receipt returned by RSIWarehouse.ingest()."""

    batch_id: str
    source_id: str
    scanned_records: int
    inserted_rows: int
    updated_rows: int
    skipped_duplicates: int
    watermark_byte_offset: int
    elapsed_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "source_id": self.source_id,
            "scanned_records": self.scanned_records,
            "inserted_rows": self.inserted_rows,
            "updated_rows": self.updated_rows,
            "skipped_duplicates": self.skipped_duplicates,
            "watermark_byte_offset": self.watermark_byte_offset,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass(frozen=True)
class QueryResult:
    """Structured read-only query response supporting L0 / L1 / L2 progressive disclosure."""

    level: DisclosureLevel
    view: str
    columns: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]
    row_count: int
    summary: dict[str, Any]
    sample_sufficient: bool
    freshness_status: str
    grain_verified: bool = True
    raw_pointers: tuple[dict[str, Any], ...] = ()
    verified_artifacts: tuple[dict[str, Any], ...] = ()
    l2_status: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "level": self.level,
            "view": self.view,
            "columns": list(self.columns),
            "rows": [dict(row) for row in self.rows],
            "row_count": self.row_count,
            "summary": dict(self.summary),
            "sample_sufficient": self.sample_sufficient,
            "freshness_status": self.freshness_status,
            "grain_verified": self.grain_verified,
        }
        if self.level == "L2":
            payload["raw_pointers"] = [dict(ptr) for ptr in self.raw_pointers]
            payload["verified_artifacts"] = [dict(art) for art in self.verified_artifacts]
            payload["l2_status"] = (
                self.l2_status
                if self.l2_status is not None
                else (
                    "verified_evidence_available"
                    if self.raw_pointers
                    else "unavailable_unverified_evidence"
                )
            )
        return payload
