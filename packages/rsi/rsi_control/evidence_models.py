"""Shared immutable promoted value types for RSI v2 (W1-C leaf module).

Zero external dependencies and zero upward imports. Promoted wire types here
align 100% with:
- rsi/schemas/rsi-common.schema.json#/$defs/evidenceRef
- rsi/schemas/rsi-evidence-bundle.schema.json (root & #/$defs/sessionDossier)
- rsi/schemas/rsi-candidate.schema.json (#/$defs/scorerResult & #/$defs/scorerReport)
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import hmac
import json
import math
import re
from types import MappingProxyType
from typing import Any, Iterator, Literal, Mapping, TypeVar

__all__ = [
    "SCHEMA_VERSION_V1",
    "validate_logical_pointer_uri",
    "SessionKey",
    "EvidenceRef",
    "ToolSummary",
    "SkillExposure",
    "ToolEvent",
    "SkillVersionRef",
    "EvidenceArtifacts",
    "SessionDossier",
    "EvidenceBundle",
    "ScorerResult",
    "ScorerReport",
]

_T = TypeVar("_T")

SCHEMA_VERSION_V1 = "rsi-spec/v1"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_FORBIDDEN_ENCODED_SEP_RE = re.compile(r"%(?:2f|5c|2e|00)", re.IGNORECASE)
_CANONICAL_URI_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_FORBIDDEN_POINTER_SEGMENTS_RE = re.compile(
    r"(?:^|/)(?:Users|home|Volumes|private/var)/",
    re.IGNORECASE,
)


@dataclass
class _SingleMintAuthorization:
    expected_digest: str
    consumed: bool = False


_SINGLE_MINT_AUTH: ContextVar[_SingleMintAuthorization | None] = ContextVar(
    "_rsi_single_mint_auth", default=None
)


def _freeze_nested(value: Any) -> Any:
    """Recursively snapshot and detach mutable containers into deeply immutable structures."""
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze_nested(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_nested(v) for v in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze_nested(v) for v in value)
    return value


def _canonical_payload_digest(kind: str, payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        {"kind": kind, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _compute_dossier_mint_digest(wire: Mapping[str, Any]) -> str:
    return _canonical_payload_digest("SessionDossier", wire)


def _compute_bundle_mint_digest(
    wire: Mapping[str, Any],
    *,
    incomplete_reason: str | None = None,
) -> str:
    return _canonical_payload_digest(
        "EvidenceBundle",
        {"wire": wire, "incompleteReason": incomplete_reason},
    )


@contextmanager
def _authorize_single_mint(expected_digest: str) -> Iterator[None]:
    """Internal single-use, payload-bound mint authorization entered ONLY by PrivacyGuard.promote_draft()."""
    if type(expected_digest) is not str or not _SHA256_RE.fullmatch(expected_digest):
        raise ValueError("expected_digest must be a 64-char lowercase hex SHA-256")
    auth = _SingleMintAuthorization(expected_digest=expected_digest, consumed=False)
    token = _SINGLE_MINT_AUTH.set(auth)
    try:
        yield
    finally:
        auth.consumed = True
        _SINGLE_MINT_AUTH.reset(token)


def _consume_mint_authorization(actual_digest: str, *, entity_name: str) -> None:
    auth = _SINGLE_MINT_AUTH.get()
    if auth is None or auth.consumed:
        raise PermissionError(
            f"{entity_name} verified mint requires an unconsumed single-use PrivacyGuard authorization"
        )
    auth.consumed = True
    _SINGLE_MINT_AUTH.set(None)
    if not hmac.compare_digest(auth.expected_digest, actual_digest):
        raise PermissionError(
            f"{entity_name} payload digest does not match authorized single-use PrivacyGuard mint digest"
        )


def _require_strict_bool(value: Any, field_name: str) -> None:
    if type(value) is not bool:
        raise ValueError(f"{field_name} must be a strict bool, got {type(value).__name__}")


def _require_non_empty(value: Any, field_name: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")


def _require_optional_str(value: Any, field_name: str) -> None:
    if value is not None and type(value) is not str:
        raise ValueError(f"{field_name} must be a string or None, got {type(value).__name__}")


def _require_strict_int(value: Any, field_name: str, *, min_value: int | None = None) -> None:
    if type(value) is not int:
        raise ValueError(f"{field_name} must be an exact int, got {type(value).__name__}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{field_name} must be >= {min_value}, got {value}")


def _require_optional_int(value: Any, field_name: str, *, min_value: int | None = None) -> None:
    if value is not None:
        _require_strict_int(value, field_name, min_value=min_value)


def _require_optional_non_neg_int(value: Any, field_name: str) -> None:
    _require_optional_int(value, field_name, min_value=0)


def _require_optional_finite_number(value: Any, field_name: str) -> None:
    if value is not None:
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError(f"{field_name} must be a finite number or None, got {type(value).__name__}")


def _freeze_non_empty_str_tuple(
    values: Any,
    field_name: str,
    *,
    allow_empty: bool = True,
) -> tuple[str, ...]:
    if type(values) not in (tuple, list):
        raise ValueError(f"{field_name} must be a tuple or list of non-empty strings")
    detached: list[str] = []
    for idx, item in enumerate(values):
        if type(item) is not str or not item.strip():
            raise ValueError(
                f"{field_name}[{idx}] must be a non-empty string, got {type(item).__name__}"
            )
        detached.append(item)
    if not allow_empty and not detached:
        raise ValueError(f"{field_name} must contain at least one non-empty string")
    return tuple(detached)


def _freeze_typed_tuple(values: Any, expected_type: type[_T], field_name: str) -> tuple[_T, ...]:
    if type(values) not in (tuple, list):
        raise ValueError(f"{field_name} must be a tuple or list of {expected_type.__name__}")
    detached: list[_T] = []
    for idx, item in enumerate(values):
        if type(item) is not expected_type:
            raise ValueError(
                f"{field_name}[{idx}] must be exact {expected_type.__name__}, got {type(item).__name__}"
            )
        detached.append(item)
    return tuple(detached)


def _validate_canonical_segments(segments: list[str], pointer_uri: str, *, kind: str) -> None:
    for seg in segments:
        if seg in ("", ".", "..") or ".." in seg:
            raise ValueError(f"pointer_uri contains invalid {kind} segment: {pointer_uri!r}")
        if not _CANONICAL_URI_SEGMENT_RE.fullmatch(seg):
            raise ValueError(f"pointer_uri contains non-canonical {kind} segment {seg!r}: {pointer_uri!r}")


def validate_logical_pointer_uri(pointer_uri: str) -> str:
    """Validate that pointer_uri is a Zero-PII canonical logical pointer or clean repo-relative path."""
    if type(pointer_uri) is not str or not pointer_uri.strip():
        raise ValueError("pointer_uri must be a non-empty string")
    if any(ch.isspace() for ch in pointer_uri):
        raise ValueError(f"pointer_uri must not contain whitespace: {pointer_uri!r}")
    if "\\" in pointer_uri or "\x00" in pointer_uri:
        raise ValueError(f"pointer_uri must not contain backslashes or NUL bytes: {pointer_uri!r}")
    if _FORBIDDEN_ENCODED_SEP_RE.search(pointer_uri) or "%" in pointer_uri:
        raise ValueError(f"pointer_uri must not contain percent-encoding: {pointer_uri!r}")

    if pointer_uri.startswith("rsi-source://"):
        body = pointer_uri[len("rsi-source://") :]
        if not body or body.startswith("/"):
            raise ValueError(f"pointer_uri has empty or absolute rsi-source:// body: {pointer_uri!r}")
        segments = body.split("/")
        if len(segments) < 3:
            raise ValueError(
                f"pointer_uri must follow rsi-source://<device_id>/<source_kind>/<logical_id>: {pointer_uri!r}"
            )
        _validate_canonical_segments(segments, pointer_uri, kind="rsi-source://")
        if _FORBIDDEN_POINTER_SEGMENTS_RE.search(body):
            raise ValueError(f"pointer_uri contains forbidden host/home path segment: {pointer_uri!r}")
        return pointer_uri

    if "://" in pointer_uri:
        raise ValueError(f"pointer_uri uses unsupported URI scheme (only rsi-source:// is allowed): {pointer_uri!r}")
    if pointer_uri.startswith(("/", "~")) or _WIN_DRIVE_RE.match(pointer_uri):
        raise ValueError(f"pointer_uri must be a logical or repo-relative path, not absolute/home: {pointer_uri!r}")
    segments = pointer_uri.split("/")
    _validate_canonical_segments(segments, pointer_uri, kind="relative path")
    if _FORBIDDEN_POINTER_SEGMENTS_RE.search(pointer_uri):
        raise ValueError(f"pointer_uri contains forbidden host/home path segment: {pointer_uri!r}")
    return pointer_uri


@dataclass(frozen=True)
class SessionKey:
    """Composite session key aligned with fact_session(device_id, agent_host, external_session_id)."""

    device_id: str
    agent_host: str
    external_session_id: str

    def __post_init__(self) -> None:
        _require_non_empty(self.device_id, "device_id")
        _require_non_empty(self.agent_host, "agent_host")
        _require_non_empty(self.external_session_id, "external_session_id")

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "deviceId": self.device_id,
            "agentHost": self.agent_host,
            "externalSessionId": self.external_session_id,
        }

    @classmethod
    def from_wire_dict(cls, data: Mapping[str, Any]) -> SessionKey:
        return cls(
            device_id=data["deviceId"],
            agent_host=data["agentHost"],
            external_session_id=data["externalSessionId"],
        )


@dataclass(frozen=True)
class EvidenceRef:
    """Lossless Zero-PII pointer aligned with rsi-common.schema.json#/$defs/evidenceRef."""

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
    captured_at: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.kind, "kind")
        _require_non_empty(self.ref_id, "ref_id")
        _require_non_empty(self.source_generation_id, "source_generation_id")
        if type(self.pointer_uri) is not str:
            raise ValueError(f"pointer_uri must be a string, got {type(self.pointer_uri).__name__}")
        validate_logical_pointer_uri(self.pointer_uri)
        if type(self.content_sha256) is not str or not _SHA256_RE.fullmatch(self.content_sha256):
            raise ValueError(f"content_sha256 must be 64-char lowercase hex, got {self.content_sha256!r}")
        _require_optional_int(self.byte_start, "byte_start", min_value=0)
        _require_optional_int(self.byte_end, "byte_end", min_value=0)
        _require_optional_int(self.line_start, "line_start", min_value=1)
        _require_optional_int(self.line_end, "line_end", min_value=1)
        _require_optional_non_neg_int(self.captured_at_utc_ms, "captured_at_utc_ms")
        _require_optional_str(self.captured_at, "captured_at")
        if (self.byte_start is None) != (self.byte_end is None):
            raise ValueError("EvidenceRef requires both byte_start and byte_end when either is provided")
        if (self.line_start is None) != (self.line_end is None):
            raise ValueError("EvidenceRef requires both line_start and line_end when either is provided")
        has_bytes = self.byte_start is not None and self.byte_end is not None
        has_lines = self.line_start is not None and self.line_end is not None
        if has_bytes:
            assert self.byte_start is not None and self.byte_end is not None
            if self.byte_start < 0 or self.byte_end < self.byte_start:
                raise ValueError(
                    f"EvidenceRef requires 0 <= byte_start <= byte_end, got ({self.byte_start}, {self.byte_end})"
                )
        if has_lines:
            assert self.line_start is not None and self.line_end is not None
            if self.line_start < 1 or self.line_end < self.line_start:
                raise ValueError(
                    f"EvidenceRef requires 1 <= line_start <= line_end, got ({self.line_start}, {self.line_end})"
                )
        if not (has_bytes or has_lines):
            raise ValueError("EvidenceRef requires either (byte_start, byte_end) or (line_start, line_end)")

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "refId": self.ref_id,
            "sourceGenerationId": self.source_generation_id,
            "contentSha256": self.content_sha256,
            "pointerUri": self.pointer_uri,
        }
        if self.byte_start is not None:
            out["byteStart"] = self.byte_start
        if self.byte_end is not None:
            out["byteEnd"] = self.byte_end
        if self.line_start is not None:
            out["lineStart"] = self.line_start
        if self.line_end is not None:
            out["lineEnd"] = self.line_end
        if self.captured_at_utc_ms is not None:
            out["capturedAtUtcMs"] = self.captured_at_utc_ms
        if self.captured_at is not None:
            out["capturedAt"] = self.captured_at
        return out

    @classmethod
    def from_wire_dict(cls, data: Mapping[str, Any]) -> EvidenceRef:
        return cls(
            kind=data["kind"],
            ref_id=data["refId"],
            source_generation_id=data["sourceGenerationId"],
            content_sha256=data["contentSha256"],
            pointer_uri=data["pointerUri"],
            byte_start=data.get("byteStart"),
            byte_end=data.get("byteEnd"),
            line_start=data.get("lineStart"),
            line_end=data.get("lineEnd"),
            captured_at_utc_ms=data.get("capturedAtUtcMs"),
            captured_at=data.get("capturedAt"),
        )


@dataclass(frozen=True)
class ToolSummary:
    """Session-level tool summary aligned with rsi-evidence-bundle.schema.json#/$defs/toolSummary."""

    total_calls: int
    error_calls: int
    timeout_calls: int | None = None
    distinct_tools: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        _require_strict_int(self.total_calls, "total_calls", min_value=0)
        _require_strict_int(self.error_calls, "error_calls", min_value=0)
        _require_optional_non_neg_int(self.timeout_calls, "timeout_calls")
        if self.distinct_tools is not None:
            object.__setattr__(
                self,
                "distinct_tools",
                _freeze_non_empty_str_tuple(self.distinct_tools, "distinct_tools", allow_empty=True),
            )

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "totalCalls": self.total_calls,
            "errorCalls": self.error_calls,
        }
        if self.timeout_calls is not None:
            out["timeoutCalls"] = self.timeout_calls
        if self.distinct_tools is not None:
            out["distinctTools"] = list(self.distinct_tools)
        return out

    @classmethod
    def from_wire_dict(cls, data: Mapping[str, Any]) -> ToolSummary:
        distinct = data.get("distinctTools")
        if distinct is not None and type(distinct) not in (list, tuple):
            raise ValueError("distinctTools must be a list of non-empty strings")
        return cls(
            total_calls=data["totalCalls"],
            error_calls=data["errorCalls"],
            timeout_calls=data.get("timeoutCalls"),
            distinct_tools=tuple(distinct) if distinct is not None else None,
        )


@dataclass(frozen=True)
class SkillExposure:
    """Skill exposure record aligned with rsi-evidence-bundle.schema.json#/$defs/skillExposure."""

    skill_slug: str
    exposure_count: int
    commit_sha: str | None = None
    content_sha256: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.skill_slug, "skill_slug")
        _require_strict_int(self.exposure_count, "exposure_count", min_value=1)
        if self.commit_sha is not None and (
            type(self.commit_sha) is not str or not _COMMIT_SHA40_RE.fullmatch(self.commit_sha)
        ):
            raise ValueError(f"commit_sha must be 40-char lowercase hex, got {self.commit_sha!r}")
        if self.content_sha256 is not None and (
            type(self.content_sha256) is not str or not _SHA256_RE.fullmatch(self.content_sha256)
        ):
            raise ValueError(f"content_sha256 must be 64-char lowercase hex, got {self.content_sha256!r}")

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "skillSlug": self.skill_slug,
            "exposureCount": self.exposure_count,
        }
        if self.commit_sha is not None:
            out["commitSha"] = self.commit_sha
        if self.content_sha256 is not None:
            out["contentSha256"] = self.content_sha256
        return out

    @classmethod
    def from_wire_dict(cls, data: Mapping[str, Any]) -> SkillExposure:
        return cls(
            skill_slug=data["skillSlug"],
            exposure_count=data["exposureCount"],
            commit_sha=data.get("commitSha"),
            content_sha256=data.get("contentSha256"),
        )


@dataclass(frozen=True)
class ToolEvent:
    """Ordered tool invocation event aligned with rsi-evidence-bundle.schema.json#/$defs/toolEvent."""

    sequence: int
    tool_name: str
    status: str
    timestamp: str | None = None
    timestamp_utc_ms: int | None = None
    duration_ms: int | None = None
    exit_code: int | None = None
    summary: str | None = None

    def __post_init__(self) -> None:
        _require_strict_int(self.sequence, "sequence", min_value=0)
        _require_non_empty(self.tool_name, "tool_name")
        if type(self.status) is not str or self.status not in ("ok", "error", "timeout", "skipped"):
            raise ValueError(f"Invalid tool event status: {self.status!r}")
        _require_optional_str(self.timestamp, "timestamp")
        _require_optional_non_neg_int(self.timestamp_utc_ms, "timestamp_utc_ms")
        _require_optional_non_neg_int(self.duration_ms, "duration_ms")
        _require_optional_int(self.exit_code, "exit_code")
        _require_optional_str(self.summary, "summary")

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "sequence": self.sequence,
            "toolName": self.tool_name,
            "status": self.status,
        }
        if self.timestamp is not None:
            out["timestamp"] = self.timestamp
        if self.timestamp_utc_ms is not None:
            out["timestampUtcMs"] = self.timestamp_utc_ms
        if self.duration_ms is not None:
            out["durationMs"] = self.duration_ms
        if self.exit_code is not None:
            out["exitCode"] = self.exit_code
        if self.summary is not None:
            out["summary"] = self.summary
        return out

    @classmethod
    def from_wire_dict(cls, data: Mapping[str, Any]) -> ToolEvent:
        return cls(
            sequence=data["sequence"],
            tool_name=data["toolName"],
            status=data["status"],
            timestamp=data.get("timestamp"),
            timestamp_utc_ms=data.get("timestampUtcMs"),
            duration_ms=data.get("durationMs"),
            exit_code=data.get("exitCode"),
            summary=data.get("summary"),
        )


@dataclass(frozen=True)
class SkillVersionRef:
    """Active skill version ref aligned with rsi-evidence-bundle.schema.json#/$defs/skillVersionRef."""

    skill_slug: str
    version: str | None = None
    commit_sha: str | None = None
    content_sha256: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.skill_slug, "skill_slug")
        _require_optional_str(self.version, "version")
        if self.commit_sha is not None and (
            type(self.commit_sha) is not str or not _COMMIT_SHA40_RE.fullmatch(self.commit_sha)
        ):
            raise ValueError(f"commit_sha must be 40-char lowercase hex, got {self.commit_sha!r}")
        if self.content_sha256 is not None and (
            type(self.content_sha256) is not str or not _SHA256_RE.fullmatch(self.content_sha256)
        ):
            raise ValueError(f"content_sha256 must be 64-char lowercase hex, got {self.content_sha256!r}")

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"skillSlug": self.skill_slug}
        if self.version is not None:
            out["version"] = self.version
        if self.commit_sha is not None:
            out["commitSha"] = self.commit_sha
        if self.content_sha256 is not None:
            out["contentSha256"] = self.content_sha256
        return out

    @classmethod
    def from_wire_dict(cls, data: Mapping[str, Any]) -> SkillVersionRef:
        return cls(
            skill_slug=data["skillSlug"],
            version=data.get("version"),
            commit_sha=data.get("commitSha"),
            content_sha256=data.get("contentSha256"),
        )


@dataclass(frozen=True)
class EvidenceArtifacts:
    """Structured evidence payloads aligned with rsi-evidence-bundle.schema.json#/$defs/evidenceArtifacts."""

    diff: str | None = None
    verify_output: str | None = None
    raw_pointers: tuple[EvidenceRef, ...] = ()

    def __post_init__(self) -> None:
        _require_optional_str(self.diff, "diff")
        _require_optional_str(self.verify_output, "verify_output")
        object.__setattr__(
            self,
            "raw_pointers",
            _freeze_typed_tuple(self.raw_pointers, EvidenceRef, "raw_pointers"),
        )

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "diff": self.diff,
            "verifyOutput": self.verify_output,
            "rawPointers": [ptr.to_wire_dict() for ptr in self.raw_pointers],
        }

    @classmethod
    def from_wire_dict(cls, data: Mapping[str, Any]) -> EvidenceArtifacts:
        raw_ptrs_in = data.get("rawPointers", ())
        if type(raw_ptrs_in) not in (list, tuple):
            raise ValueError("rawPointers must be a list or tuple")
        raw_ptrs = tuple(EvidenceRef.from_wire_dict(p) for p in raw_ptrs_in)
        return cls(
            diff=data.get("diff"),
            verify_output=data.get("verifyOutput"),
            raw_pointers=raw_ptrs,
        )


@dataclass(frozen=True)
class SessionDossier:
    """PrivacyGuard-promoted SessionDossier aligned with rsi-evidence-bundle.schema.json#/$defs/sessionDossier."""

    dossier_id: str
    session_key: SessionKey
    privacy_tier: str
    scope_id: str
    user_intent: str
    tool_summary: ToolSummary
    skill_exposures: tuple[SkillExposure, ...]
    raw_pointers: tuple[EvidenceRef, ...]
    zero_pii_verified: bool = False
    schema_version: str = SCHEMA_VERSION_V1
    host_role: str | None = None
    started_at_utc_ms: int | None = None
    ended_at_utc_ms: int | None = None
    turn_count: int | None = None
    observation_ids: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        _require_strict_bool(self.zero_pii_verified, "zero_pii_verified")
        _require_non_empty(self.schema_version, "schema_version")
        _require_non_empty(self.dossier_id, "dossier_id")
        if type(self.session_key) is not SessionKey:
            raise ValueError(f"session_key must be exact SessionKey, got {type(self.session_key).__name__}")
        _require_non_empty(self.privacy_tier, "privacy_tier")
        _require_non_empty(self.scope_id, "scope_id")
        _require_non_empty(self.user_intent, "user_intent")
        if type(self.tool_summary) is not ToolSummary:
            raise ValueError(f"tool_summary must be exact ToolSummary, got {type(self.tool_summary).__name__}")
        object.__setattr__(
            self,
            "skill_exposures",
            _freeze_typed_tuple(self.skill_exposures, SkillExposure, "skill_exposures"),
        )
        object.__setattr__(
            self,
            "raw_pointers",
            _freeze_typed_tuple(self.raw_pointers, EvidenceRef, "raw_pointers"),
        )
        _require_optional_str(self.host_role, "host_role")
        _require_optional_non_neg_int(self.started_at_utc_ms, "started_at_utc_ms")
        _require_optional_non_neg_int(self.ended_at_utc_ms, "ended_at_utc_ms")
        _require_optional_non_neg_int(self.turn_count, "turn_count")
        if self.observation_ids is not None:
            object.__setattr__(
                self,
                "observation_ids",
                _freeze_non_empty_str_tuple(self.observation_ids, "observation_ids", allow_empty=True),
            )
        if self.zero_pii_verified is True:
            _consume_mint_authorization(
                _compute_dossier_mint_digest(self.to_wire_dict()),
                entity_name="SessionDossier",
            )

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schemaVersion": self.schema_version,
            "dossierId": self.dossier_id,
            "sessionKey": self.session_key.to_wire_dict(),
            "privacyTier": self.privacy_tier,
            "scopeId": self.scope_id,
            "userIntent": self.user_intent,
            "toolSummary": self.tool_summary.to_wire_dict(),
            "skillExposures": [exp.to_wire_dict() for exp in self.skill_exposures],
            "rawPointers": [ptr.to_wire_dict() for ptr in self.raw_pointers],
            "zeroPiiVerified": self.zero_pii_verified,
        }
        if self.host_role is not None:
            out["hostRole"] = self.host_role
        if self.started_at_utc_ms is not None:
            out["startedAtUtcMs"] = self.started_at_utc_ms
        if self.ended_at_utc_ms is not None:
            out["endedAtUtcMs"] = self.ended_at_utc_ms
        if self.turn_count is not None:
            out["turnCount"] = self.turn_count
        if self.observation_ids is not None:
            out["observationIds"] = list(self.observation_ids)
        return out


@dataclass(frozen=True)
class EvidenceBundle:
    """PrivacyGuard-promoted EvidenceBundle aligned 100% with rsi-evidence-bundle.schema.json."""

    bundle_id: str
    eval_kind: str
    device_id: str
    privacy_tier: str
    scope_id: str
    source_observation_ids: tuple[str, ...]
    dossier: SessionDossier | None
    user_intent: str
    tool_events: tuple[ToolEvent, ...]
    skill_versions: tuple[SkillVersionRef, ...]
    artifacts: EvidenceArtifacts
    zero_pii_verified: bool
    evidence_complete: bool
    scorable: bool
    missing_artifacts: tuple[str, ...]
    assembled_at_utc_ms: int
    schema_version: str = SCHEMA_VERSION_V1
    host_role: str | None = None
    agent_host: str | None = None
    truncated: Literal[False] | None = None
    captured_at: str | None = None
    incomplete_reason: str | None = None

    def __post_init__(self) -> None:
        _require_strict_bool(self.zero_pii_verified, "zero_pii_verified")
        _require_strict_bool(self.evidence_complete, "evidence_complete")
        _require_strict_bool(self.scorable, "scorable")
        _require_non_empty(self.schema_version, "schema_version")
        _require_non_empty(self.bundle_id, "bundle_id")
        _require_non_empty(self.eval_kind, "eval_kind")
        _require_non_empty(self.device_id, "device_id")
        _require_non_empty(self.privacy_tier, "privacy_tier")
        _require_non_empty(self.scope_id, "scope_id")
        _require_non_empty(self.user_intent, "user_intent")
        if self.dossier is not None and type(self.dossier) is not SessionDossier:
            raise ValueError(f"dossier must be exact SessionDossier or None, got {type(self.dossier).__name__}")
        if type(self.artifacts) is not EvidenceArtifacts:
            raise ValueError(f"artifacts must be exact EvidenceArtifacts, got {type(self.artifacts).__name__}")
        _require_strict_int(self.assembled_at_utc_ms, "assembled_at_utc_ms", min_value=0)
        _require_optional_str(self.host_role, "host_role")
        _require_optional_str(self.agent_host, "agent_host")
        _require_optional_str(self.captured_at, "captured_at")
        _require_optional_str(self.incomplete_reason, "incomplete_reason")
        object.__setattr__(
            self,
            "source_observation_ids",
            _freeze_non_empty_str_tuple(
                self.source_observation_ids,
                "source_observation_ids",
                allow_empty=False,
            ),
        )
        object.__setattr__(
            self,
            "tool_events",
            _freeze_typed_tuple(self.tool_events, ToolEvent, "tool_events"),
        )
        object.__setattr__(
            self,
            "skill_versions",
            _freeze_typed_tuple(self.skill_versions, SkillVersionRef, "skill_versions"),
        )
        object.__setattr__(
            self,
            "missing_artifacts",
            _freeze_non_empty_str_tuple(
                self.missing_artifacts,
                "missing_artifacts",
                allow_empty=True,
            ),
        )
        if self.zero_pii_verified is True or self.scorable is True:
            _consume_mint_authorization(
                _compute_bundle_mint_digest(
                    self.to_wire_dict(),
                    incomplete_reason=self.incomplete_reason,
                ),
                entity_name="EvidenceBundle",
            )
        if self.zero_pii_verified is not True:
            if self.scorable is True:
                raise ValueError("EvidenceBundle cannot be scorable=True without zero_pii_verified=True")
        else:
            if self.scorable != self.evidence_complete:
                raise ValueError("EvidenceBundle requires scorable == evidence_complete")
        if self.evidence_complete:
            if self.missing_artifacts:
                raise ValueError("Complete EvidenceBundle must have empty missing_artifacts")
            if self.dossier is None:
                raise ValueError("Complete EvidenceBundle must include a promoted SessionDossier")
            if not self.artifacts.raw_pointers:
                raise ValueError("Complete EvidenceBundle must include at least one rawPointer")
        else:
            if not self.missing_artifacts:
                raise ValueError("Incomplete EvidenceBundle must list at least one missing_artifacts entry")
        if self.truncated is not None and (type(self.truncated) is not bool or self.truncated is not False):
            raise ValueError("EvidenceBundle.truncated must be False or None")

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schemaVersion": self.schema_version,
            "bundleId": self.bundle_id,
            "evalKind": self.eval_kind,
            "deviceId": self.device_id,
            "privacyTier": self.privacy_tier,
            "scopeId": self.scope_id,
            "sourceObservationIds": list(self.source_observation_ids),
            "dossier": self.dossier.to_wire_dict() if self.dossier is not None else None,
            "userIntent": self.user_intent,
            "toolEvents": [ev.to_wire_dict() for ev in self.tool_events],
            "skillVersions": [sv.to_wire_dict() for sv in self.skill_versions],
            "artifacts": self.artifacts.to_wire_dict(),
            "zeroPiiVerified": self.zero_pii_verified,
            "evidenceComplete": self.evidence_complete,
            "scorable": self.scorable,
            "missingArtifacts": list(self.missing_artifacts),
            "assembledAtUtcMs": self.assembled_at_utc_ms,
        }
        if self.host_role is not None:
            out["hostRole"] = self.host_role
        if self.agent_host is not None:
            out["agentHost"] = self.agent_host
        if self.truncated is not None:
            out["truncated"] = False
        if self.captured_at is not None:
            out["capturedAt"] = self.captured_at
        return out


@dataclass(frozen=True)
class ScorerResult:
    """Tri-state scorer result aligned with rsi-candidate.schema.json#/$defs/scorerResult."""

    scorer_slug: str
    verdict: Literal["scored", "incomplete_evidence", "error"]
    score: float | None
    passing_score: float | None
    passed: bool | None
    label: str | None
    evaluated_at_utc_ms: int | None = None
    rationale: str | None = None
    scored_at: str | None = None
    scored_at_utc_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.scorer_slug, "scorer_slug")
        if type(self.verdict) is not str:
            raise ValueError(f"Invalid scorer verdict: {self.verdict!r}")
        _require_optional_finite_number(self.score, "score")
        _require_optional_finite_number(self.passing_score, "passing_score")
        if self.passed is not None:
            _require_strict_bool(self.passed, "passed")
        _require_optional_str(self.label, "label")
        _require_optional_non_neg_int(self.evaluated_at_utc_ms, "evaluated_at_utc_ms")
        _require_optional_str(self.rationale, "rationale")
        _require_optional_str(self.scored_at, "scored_at")
        _require_optional_non_neg_int(self.scored_at_utc_ms, "scored_at_utc_ms")
        if self.verdict == "scored":
            if self.score is None or self.passing_score is None or self.passed is None or not self.label:
                raise ValueError("Scored ScorerResult requires non-null score, passing_score, passed, and label")
            if not (0.0 <= self.score <= 1.0) or not (0.0 <= self.passing_score <= 1.0):
                raise ValueError("score and passing_score must be in [0, 1]")
            if self.passed != (self.score >= self.passing_score):
                raise ValueError("ScorerResult invariant violated: passed must equal (score >= passing_score)")
        elif self.verdict in ("incomplete_evidence", "error"):
            if self.score is not None or self.passed is not None:
                raise ValueError(f"ScorerResult with verdict={self.verdict!r} must have score=None and passed=None")
        else:
            raise ValueError(f"Invalid scorer verdict: {self.verdict!r}")

    def to_wire_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "scorerSlug": self.scorer_slug,
            "verdict": self.verdict,
            "score": self.score,
            "passingScore": self.passing_score,
            "passed": self.passed,
            "label": self.label,
        }
        if self.evaluated_at_utc_ms is not None:
            out["evaluatedAtUtcMs"] = self.evaluated_at_utc_ms
        if self.rationale is not None:
            out["rationale"] = self.rationale
        if self.scored_at is not None:
            out["scoredAt"] = self.scored_at
        if self.scored_at_utc_ms is not None:
            out["scoredAtUtcMs"] = self.scored_at_utc_ms
        return out


@dataclass(frozen=True)
class ScorerReport:
    """Aggregated multi-scorer report aligned 100% with rsi-candidate.schema.json#/$defs/scorerReport."""

    evidence_bundle_id: str
    scorer_results: tuple[ScorerResult, ...]
    aggregate_status: Literal["pass", "fail", "incomplete_evidence", "error"]
    evaluated_at_utc_ms: int

    def __post_init__(self) -> None:
        _require_non_empty(self.evidence_bundle_id, "evidence_bundle_id")
        object.__setattr__(
            self,
            "scorer_results",
            _freeze_typed_tuple(self.scorer_results, ScorerResult, "scorer_results"),
        )
        if not self.scorer_results:
            raise ValueError("ScorerReport requires at least one ScorerResult")
        if type(self.aggregate_status) is not str or self.aggregate_status not in (
            "pass",
            "fail",
            "incomplete_evidence",
            "error",
        ):
            raise ValueError(f"Invalid aggregate_status: {self.aggregate_status!r}")
        if self.aggregate_status == "pass":
            for res in self.scorer_results:
                if res.verdict != "scored" or res.passed is not True:
                    raise ValueError("aggregate_status='pass' requires all scorer_results to be scored and passed=True")
        _require_strict_int(self.evaluated_at_utc_ms, "evaluated_at_utc_ms", min_value=0)

    def to_wire_dict(self) -> dict[str, Any]:
        return {
            "evidenceBundleId": self.evidence_bundle_id,
            "scorerResults": [res.to_wire_dict() for res in self.scorer_results],
            "aggregateStatus": self.aggregate_status,
            "evaluatedAtUtcMs": self.evaluated_at_utc_ms,
        }
