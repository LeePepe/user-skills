"""Sole canonical PrivacyGuard (RG-01) for RSI v2 (W1-C leaf foundation).

Provides:
- Three-channel Zero-PII payload auditing (`raw`, `urllib.parse.unquote`, and
  per-quote `json.JSONDecoder.raw_decode` catching `\\u002f`, `\\/`, and escaped
  Unicode Windows paths even after stray Markdown quotes).
- Sole legal promotion path `PrivacyGuard.promote_draft() -> EvidenceBundle`
  setting `zero_pii_verified=True` and computing `evidence_complete`, `scorable`,
  and `missing_artifacts`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
import hashlib
import hmac
import json
import re
import secrets
from typing import Any, Iterable, Mapping, Protocol, Sequence
from urllib.parse import unquote
from weakref import WeakKeyDictionary

from .evidence_models import (
    EvidenceArtifacts,
    EvidenceBundle,
    EvidenceRef,
    SCHEMA_VERSION_V1,
    SessionDossier,
    SessionKey,
    SkillExposure,
    SkillVersionRef,
    ToolEvent,
    ToolSummary,
    _authorize_single_mint,
    _compute_bundle_mint_digest,
    _compute_dossier_mint_digest,
    validate_logical_pointer_uri,
)


_DEFAULT_ALLOWED_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {"example.com", "example.org", "example.net"}
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_PATH_SEP_RUN_RE = re.compile(r"[\\/]+")
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("home_path_mac", re.compile(r"/us" r"ers/[^\s/\"'`]+", re.I)),
    ("home_path_linux", re.compile(r"/ho" r"me/[^\s/\"'`]+", re.I)),
    ("local_path_volumes", re.compile(r"/vol" r"umes/[^\s/\"'`]+", re.I)),
    ("local_path_private_var", re.compile(r"/private/" r"var/[^\s/\"'`]+", re.I)),
    ("local_path_win", re.compile(r"[a-z]:/us" r"ers/[^\s/\"'`]+", re.I)),
    ("bot_id", re.compile(r"bot_\d{10,}", re.I)),
    ("ipv4_192", re.compile(r"\b192\.168\.\d{1,3}\.\d{1,3}\b")),
    ("ipv4_10", re.compile(r"\b10\.\d{1,3}\.\d{1,3}\.\d{1,3}\b")),
    ("ipv4_172", re.compile(r"\b172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}\b")),
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_VALID_PRIVACY_TIERS: frozenset[str] = frozenset({"work", "single_repo", "public"})
_VALID_EVAL_KINDS: frozenset[str] = frozenset(
    {
        "candidate_admission",
        "skill_edit_review",
        "pr_quality_review",
        "benchmark_trial",
        "info_flow_audit",
    }
)
_DIFF_AND_VERIFY_REQUIRED_EVAL_KINDS: frozenset[str] = frozenset(
    {"skill_edit_review", "pr_quality_review"}
)
_VALID_AGENT_HOSTS: frozenset[str] = frozenset(
    {"pi", "cindy", "copilot_cli", "claude_code", "codex"}
)
_VALID_EVIDENCE_REF_KINDS: frozenset[str] = frozenset(
    {
        "observation",
        "session_dossier",
        "evidence_bundle",
        "diff",
        "verify_output",
        "raw_pointer",
        "commit",
        "pr",
        "scorer_run",
    }
)


class PrivacyViolationError(ValueError):
    """Raised when RG-01 Zero-PII audit rejects a payload or draft."""

    def __init__(self, message: str, *, violations: tuple[str, ...]) -> None:
        super().__init__(message)
        self.violations = violations


class DraftPromotionError(ValueError):
    """Raised when an EvidenceDraft violates structural or integrity promotion contracts."""


@dataclass(frozen=True)
class PromotionProof:
    """Guard-issued, payload-bound HMAC proof for a PrivacyGuard-promoted EvidenceBundle."""

    bundle_id: str
    canonical_payload_sha256: str
    signature: str

    def __post_init__(self) -> None:
        for field_name, val in (
            ("bundle_id", self.bundle_id),
            ("canonical_payload_sha256", self.canonical_payload_sha256),
            ("signature", self.signature),
        ):
            if type(val) is not str:
                raise ValueError(f"{field_name} must be an exact str, got {type(val).__name__}")


_PROMOTION_HMAC_KEY: bytes = secrets.token_bytes(32)
_PROMOTED_BUNDLES: WeakKeyDictionary[EvidenceBundle, tuple[str, str]] = WeakKeyDictionary()


def _canonicalize_wire_payload(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _compute_promotion_signature(bundle_id: str, canonical_payload_sha256: str) -> str:
    return hmac.new(
        _PROMOTION_HMAC_KEY,
        f"{bundle_id}:{canonical_payload_sha256}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


@dataclass(frozen=True)
class PrivacyAuditResult:
    """Result of a non-mutating Zero-PII audit."""

    ok: bool
    violations: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResolvedEvidenceSlice:
    """Result of resolving a logical EvidenceRef against an authoritative evidence store."""

    available: bool
    retention_status: str
    content_bytes: bytes | None = None
    actual_sha256: str | None = None
    device_id: str | None = None
    privacy_tier: str | None = None
    scope_id: str | None = None

    def __post_init__(self) -> None:
        if type(self.available) is not bool:
            raise ValueError(f"available must be a strict bool, got {type(self.available).__name__}")
        if type(self.retention_status) is not str:
            raise ValueError(
                f"retention_status must be an exact str, got {type(self.retention_status).__name__}"
            )
        if self.content_bytes is not None and type(self.content_bytes) is not bytes:
            raise ValueError(
                f"content_bytes must be exact bytes or None, got {type(self.content_bytes).__name__}"
            )
        if self.actual_sha256 is not None and type(self.actual_sha256) is not str:
            raise ValueError(
                f"actual_sha256 must be an exact str or None, got {type(self.actual_sha256).__name__}"
            )
        for field_name, val in (
            ("device_id", self.device_id),
            ("privacy_tier", self.privacy_tier),
            ("scope_id", self.scope_id),
        ):
            if val is not None and type(val) is not str:
                raise ValueError(f"{field_name} must be an exact str or None, got {type(val).__name__}")


class EvidenceResolver(Protocol):
    """Protocol for verifying logical EvidenceRef pointers against raw evidence storage."""

    def resolve(self, ref: EvidenceRef) -> ResolvedEvidenceSlice:
        """Resolve a logical EvidenceRef and return its availability and raw bytes."""
        ...


class InMemoryEvidenceResolver:
    """Deterministic in-memory EvidenceResolver helper for unit tests."""

    def __init__(
        self,
        slices: Mapping[str, bytes | ResolvedEvidenceSlice] | None = None,
        *,
        device_id: str | None = None,
        privacy_tier: str | None = None,
        scope_id: str | None = None,
    ) -> None:
        self._slices: dict[str, ResolvedEvidenceSlice] = {}
        self._default_device_id = device_id
        self._default_privacy_tier = privacy_tier
        self._default_scope_id = scope_id
        if slices is not None:
            for key, value in slices.items():
                self.register(
                    key,
                    value,
                    device_id=device_id,
                    privacy_tier=privacy_tier,
                    scope_id=scope_id,
                )

    def register(
        self,
        key: str,
        content: bytes | ResolvedEvidenceSlice,
        *,
        device_id: str | None = None,
        privacy_tier: str | None = None,
        scope_id: str | None = None,
    ) -> None:
        eff_device_id = device_id if device_id is not None else self._default_device_id
        eff_privacy_tier = privacy_tier if privacy_tier is not None else self._default_privacy_tier
        eff_scope_id = scope_id if scope_id is not None else self._default_scope_id
        if type(content) is ResolvedEvidenceSlice:
            self._slices[key] = content
        elif type(content) is bytes:
            digest = hashlib.sha256(content).hexdigest()
            self._slices[key] = ResolvedEvidenceSlice(
                available=True,
                retention_status="available",
                content_bytes=content,
                actual_sha256=digest,
                device_id=eff_device_id,
                privacy_tier=eff_privacy_tier,
                scope_id=eff_scope_id,
            )
        else:
            raise ValueError(
                f"InMemoryEvidenceResolver.register expects exact bytes or ResolvedEvidenceSlice, "
                f"got {type(content).__name__}"
            )

    def resolve(self, ref: EvidenceRef) -> ResolvedEvidenceSlice:
        for lookup in (ref.ref_id, ref.pointer_uri):
            if lookup in self._slices:
                return self._slices[lookup]
        return ResolvedEvidenceSlice(
            available=False,
            retention_status="missing",
            content_bytes=None,
            actual_sha256=None,
        )


def _serialize_payload(payload: str | Mapping[str, Any] | Sequence[Any] | object) -> str:
    if isinstance(payload, str):
        return payload
    if hasattr(payload, "to_wire_dict") and callable(getattr(payload, "to_wire_dict")):
        payload = payload.to_wire_dict()
    elif is_dataclass(payload) and not isinstance(payload, type):
        payload = asdict(payload)
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _normalize_draft_to_wire(draft: Mapping[str, Any] | object) -> dict[str, Any]:
    if isinstance(draft, Mapping):
        return dict(draft)
    if hasattr(draft, "to_wire_dict") and callable(getattr(draft, "to_wire_dict")):
        wire = draft.to_wire_dict()
        if isinstance(wire, Mapping):
            return dict(wire)
    if is_dataclass(draft) and not isinstance(draft, type):
        raw = asdict(draft)
        return _snake_dict_to_camel(raw)
    raise DraftPromotionError(f"Unsupported draft type: {type(draft).__name__}")


def _snake_to_camel(key: str) -> str:
    parts = key.split("_")
    return parts[0] + "".join(p.capitalize() for p in parts[1:])


def _snake_dict_to_camel(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {_snake_to_camel(str(k)): _snake_dict_to_camel(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_snake_dict_to_camel(v) for v in obj]
    return obj


def _validate_scope_privacy_rule(privacy_tier: Any, scope_id: Any, *, context: str) -> None:
    if type(privacy_tier) is not str or privacy_tier not in _VALID_PRIVACY_TIERS:
        raise DraftPromotionError(f"{context}: invalid privacyTier {privacy_tier!r}")
    if type(scope_id) is not str or not scope_id.strip():
        raise DraftPromotionError(f"{context}: scopeId must be a non-empty string")
    if privacy_tier == "public" and scope_id != "global_public":
        raise DraftPromotionError(f"{context}: privacyTier='public' requires scopeId='global_public'")
    if privacy_tier != "public" and scope_id == "global_public":
        raise DraftPromotionError(f"{context}: privacyTier={privacy_tier!r} must not use scopeId='global_public'")


def _extract_rsi_source_device_id(pointer_uri: str) -> str | None:
    if not pointer_uri.startswith("rsi-source://"):
        return None
    body = pointer_uri[len("rsi-source://") :]
    return body.split("/", 1)[0]


def _assert_pointer_uri_device_matches(
    pointer: EvidenceRef,
    *,
    expected_device_id: str,
    resolved_device_id: str | None = None,
) -> None:
    uri_device = _extract_rsi_source_device_id(pointer.pointer_uri)
    if uri_device is None:
        return
    if uri_device != expected_device_id:
        raise PrivacyViolationError(
            f"RG-01 pointer URI device mismatch for {pointer.ref_id}: "
            f"pointer_uri device={uri_device!r}, envelope deviceId={expected_device_id!r}",
            violations=("scope_mismatch:pointer_uri_device",),
        )
    if resolved_device_id is not None and uri_device != resolved_device_id:
        raise PrivacyViolationError(
            f"RG-01 pointer URI device mismatch for {pointer.ref_id}: "
            f"pointer_uri device={uri_device!r}, resolved deviceId={resolved_device_id!r}",
            violations=("scope_mismatch:pointer_uri_device",),
        )


def _parse_evidence_ref(raw_ptr: Any, *, context: str) -> EvidenceRef:
    if not isinstance(raw_ptr, Mapping):
        raise DraftPromotionError(f"{context}: rawPointer must be an object")
    sha = raw_ptr.get("contentSha256")
    if type(sha) is not str or not _SHA256_RE.fullmatch(sha):
        raise DraftPromotionError(f"{context}: invalid contentSha256 {sha!r}")
    kind = raw_ptr.get("kind")
    if type(kind) is not str or kind not in _VALID_EVIDENCE_REF_KINDS:
        raise DraftPromotionError(f"{context}: invalid evidenceRef kind {kind!r}")
    pointer_uri = raw_ptr.get("pointerUri")
    try:
        validate_logical_pointer_uri(pointer_uri)  # type: ignore[arg-type]
    except ValueError as exc:
        raise DraftPromotionError(f"{context}: invalid pointerUri: {exc}") from exc
    try:
        ref = EvidenceRef.from_wire_dict(raw_ptr)
    except (KeyError, TypeError, ValueError) as exc:
        raise DraftPromotionError(f"{context}: invalid evidenceRef: {exc}") from exc
    if (ref.byte_start is None) != (ref.byte_end is None):
        raise DraftPromotionError(f"{context}: byteStart and byteEnd must both be present or both omitted")
    if (ref.line_start is None) != (ref.line_end is None):
        raise DraftPromotionError(f"{context}: lineStart and lineEnd must both be present or both omitted")
    if ref.byte_start is not None and ref.byte_end is not None:
        if ref.byte_start < 0 or ref.byte_end < ref.byte_start:
            raise DraftPromotionError(f"{context}: invalid byte range ({ref.byte_start}, {ref.byte_end})")
    if ref.line_start is not None and ref.line_end is not None:
        if ref.line_start < 1 or ref.line_end < ref.line_start:
            raise DraftPromotionError(f"{context}: invalid line range ({ref.line_start}, {ref.line_end})")
    return ref


def _normalize_path_separators(text: str) -> str:
    return _PATH_SEP_RUN_RE.sub("/", text)


_MAX_SQLITE_BLOB_JSON_DEPTH = 16


def decode_auditable_slice_candidates(raw_bytes: bytes) -> list[str]:
    """Decode resolved raw slice bytes into RG-01 auditable text candidates.

    Returns an empty list when bytes cannot be safely decoded as valid UTF-8 or
    UTF-16 text so callers fail closed rather than certifying unaudited bytes.
    """
    candidates: list[str] = []

    def _add(text: str) -> None:
        if text not in candidates:
            candidates.append(text)
        stripped_bom = text.lstrip("\ufeff")
        if stripped_bom != text and stripped_bom not in candidates:
            candidates.append(stripped_bom)
        if "\x00" in text:
            no_nul = text.replace("\x00", "")
            if no_nul not in candidates:
                candidates.append(no_nul)
            stripped_no_nul = no_nul.lstrip("\ufeff")
            if stripped_no_nul != no_nul and stripped_no_nul not in candidates:
                candidates.append(stripped_no_nul)

    try:
        utf8_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        utf8_text = None
    if utf8_text is not None:
        _add(utf8_text)

    if b"\x00" in raw_bytes:
        nul_stripped = raw_bytes.replace(b"\x00", b"")
        try:
            nul_stripped_utf8 = nul_stripped.decode("utf-8")
        except UnicodeDecodeError:
            nul_stripped_utf8 = None
        if nul_stripped_utf8 is not None:
            _add(nul_stripped_utf8)

    if len(raw_bytes) > 0 and len(raw_bytes) % 2 == 0:
        if raw_bytes.startswith(b"\xff\xfe"):
            utf16_encodings: tuple[str, ...] = ("utf-16-le",)
        elif raw_bytes.startswith(b"\xfe\xff"):
            utf16_encodings = ("utf-16-be",)
        elif b"\x00" in raw_bytes:
            utf16_encodings = ("utf-16-le", "utf-16-be")
        else:
            utf16_encodings = ()
        for encoding in utf16_encodings:
            try:
                decoded = raw_bytes.decode(encoding)
            except UnicodeDecodeError:
                continue
            _add(decoded)

    return candidates


_decode_auditable_slice_candidates = decode_auditable_slice_candidates


def _extract_canonical_sqlite_blob_bytes(
    decoded_text: str,
    *,
    pointer_ref_id: str,
) -> list[bytes]:
    """Extract raw bytes from canonical SQLite typed BLOB nodes (`{"t": "blob", "hex": ...}`).

    Fails closed with PrivacyViolationError if JSON nesting exceeds
    `_MAX_SQLITE_BLOB_JSON_DEPTH` or any typed BLOB node has missing/malformed hex.
    """
    stripped = decoded_text.lstrip()
    if not stripped or stripped[0] not in ("{", "["):
        return []
    try:
        parsed = json.loads(decoded_text)
    except json.JSONDecodeError:
        return []
    except RecursionError as exc:
        raise PrivacyViolationError(
            f"RG-01 SQLite JSON nesting depth exceeded in {pointer_ref_id}",
            violations=(f"sqlite_blob_depth_exceeded:{pointer_ref_id}",),
        ) from exc

    if not isinstance(parsed, (dict, list)):
        return []

    blobs: list[bytes] = []

    def _walk(node: Any, depth: int) -> None:
        if depth > _MAX_SQLITE_BLOB_JSON_DEPTH:
            raise PrivacyViolationError(
                f"RG-01 SQLite JSON nesting depth exceeded (>{_MAX_SQLITE_BLOB_JSON_DEPTH}) in {pointer_ref_id}",
                violations=(f"sqlite_blob_depth_exceeded:{pointer_ref_id}",),
            )
        if isinstance(node, dict):
            if node.get("t") == "blob":
                raw_hex = node.get("hex")
                if type(raw_hex) is not str:
                    raise PrivacyViolationError(
                        f"RG-01 malformed SQLite BLOB node (non-string hex) in {pointer_ref_id}",
                        violations=(f"malformed_sqlite_blob:{pointer_ref_id}",),
                    )
                try:
                    blob_bytes = bytes.fromhex(raw_hex)
                except ValueError as exc:
                    raise PrivacyViolationError(
                        f"RG-01 malformed SQLite BLOB hex in {pointer_ref_id}",
                        violations=(f"malformed_sqlite_blob:{pointer_ref_id}",),
                    ) from exc
                blobs.append(blob_bytes)
            for val in node.values():
                if isinstance(val, (dict, list)):
                    _walk(val, depth + 1)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, (dict, list)):
                    _walk(item, depth + 1)

    _walk(parsed, 0)
    return blobs


def _validate_dossier_draft(
    raw_dossier: Mapping[str, Any],
    *,
    expected_device_id: str,
    expected_privacy_tier: str,
    expected_scope_id: str,
) -> tuple[dict[str, Any] | None, list[str], tuple[EvidenceRef, ...]]:
    """Validate a SessionDossierDraft and return (dossier_kwargs, missing, dossier_pointers). Raises on spoofed/corrupted integrity or scope mismatch."""
    if raw_dossier.get("zeroPiiVerified") is True:
        raise DraftPromotionError("SessionDossierDraft must not pre-declare zeroPiiVerified=True")

    missing: list[str] = []
    dossier_id = raw_dossier.get("dossierId")
    if type(dossier_id) is not str or not dossier_id.strip():
        missing.append("dossier.dossierId")

    raw_sk = raw_dossier.get("sessionKey")
    session_key: SessionKey | None = None
    if not isinstance(raw_sk, Mapping):
        missing.append("dossier.sessionKey")
    else:
        dev_id = raw_sk.get("deviceId")
        agent_host = raw_sk.get("agentHost")
        ext_id = raw_sk.get("externalSessionId")
        if (
            type(dev_id) is not str
            or not _SLUG_RE.fullmatch(dev_id)
            or type(agent_host) is not str
            or agent_host not in _VALID_AGENT_HOSTS
            or type(ext_id) is not str
            or not ext_id.strip()
        ):
            missing.append("dossier.sessionKey")
        else:
            if dev_id != expected_device_id:
                raise PrivacyViolationError(
                    f"Envelope/dossier deviceId mismatch: envelope={expected_device_id!r}, dossier={dev_id!r}",
                    violations=("scope_mismatch:dossier_device_id",),
                )
            session_key = SessionKey(device_id=dev_id, agent_host=agent_host, external_session_id=ext_id)

    d_tier = raw_dossier.get("privacyTier")
    d_scope = raw_dossier.get("scopeId")
    if d_tier is None or d_scope is None:
        raise PrivacyViolationError(
            "Dossier must explicitly declare privacyTier and scopeId matching envelope",
            violations=("scope_mismatch:dossier_missing_scope",),
        )
    _validate_scope_privacy_rule(d_tier, d_scope, context="dossier")
    if d_tier != expected_privacy_tier or d_scope != expected_scope_id:
        raise PrivacyViolationError(
            f"Envelope/dossier scope mismatch: envelope=({expected_privacy_tier!r}, {expected_scope_id!r}), "
            f"dossier=({d_tier!r}, {d_scope!r})",
            violations=("scope_mismatch:dossier_privacy_scope",),
        )

    d_intent = raw_dossier.get("userIntent")
    if type(d_intent) is not str or not d_intent.strip():
        missing.append("dossier.userIntent")

    raw_ts = raw_dossier.get("toolSummary")
    tool_summary: ToolSummary | None = None
    if not isinstance(raw_ts, Mapping):
        missing.append("dossier.toolSummary")
    else:
        try:
            tool_summary = ToolSummary.from_wire_dict(raw_ts)
        except (KeyError, TypeError, ValueError):
            missing.append("dossier.toolSummary")

    raw_exposures = raw_dossier.get("skillExposures")
    skill_exposures: list[SkillExposure] = []
    if not isinstance(raw_exposures, list):
        missing.append("dossier.skillExposures")
    else:
        for item in raw_exposures:
            if not isinstance(item, Mapping):
                missing.append("dossier.skillExposures")
                break
            try:
                skill_exposures.append(SkillExposure.from_wire_dict(item))
            except (KeyError, TypeError, ValueError):
                missing.append("dossier.skillExposures")
                break

    raw_ptrs = raw_dossier.get("rawPointers")
    dossier_ptrs: list[EvidenceRef] = []
    if not isinstance(raw_ptrs, list):
        missing.append("dossier.rawPointers")
    else:
        for idx, ptr in enumerate(raw_ptrs):
            parsed = _parse_evidence_ref(ptr, context=f"dossier.rawPointers[{idx}]")
            _assert_pointer_uri_device_matches(parsed, expected_device_id=expected_device_id)
            dossier_ptrs.append(parsed)

    if missing:
        return None, missing, tuple(dossier_ptrs)

    assert session_key is not None and tool_summary is not None
    raw_obs_ids = raw_dossier.get("observationIds")
    obs_tuple: tuple[str, ...] | None = None
    if raw_obs_ids is not None:
        if type(raw_obs_ids) is not list or not all(
            type(x) is str and x.strip() for x in raw_obs_ids
        ):
            raise DraftPromotionError("dossier.observationIds must be a list of non-empty strings")
        obs_tuple = tuple(raw_obs_ids) if raw_obs_ids else None
    schema_version = raw_dossier.get("schemaVersion", SCHEMA_VERSION_V1)
    if type(schema_version) is not str or not schema_version.strip():
        raise DraftPromotionError("dossier.schemaVersion must be a non-empty string")
    host_role = raw_dossier.get("hostRole")
    if host_role is not None and type(host_role) is not str:
        raise DraftPromotionError("dossier.hostRole must be a string or null")
    for int_field in ("startedAtUtcMs", "endedAtUtcMs", "turnCount"):
        val = raw_dossier.get(int_field)
        if val is not None and (type(val) is not int or val < 0):
            raise DraftPromotionError(f"dossier.{int_field} must be a non-negative integer or null")
    return (
        {
            "schema_version": schema_version,
            "dossier_id": str(dossier_id),
            "session_key": session_key,
            "privacy_tier": d_tier,
            "scope_id": d_scope,
            "user_intent": str(d_intent),
            "tool_summary": tool_summary,
            "skill_exposures": tuple(skill_exposures),
            "raw_pointers": tuple(dossier_ptrs),
            "zero_pii_verified": True,
            "host_role": host_role,
            "started_at_utc_ms": raw_dossier.get("startedAtUtcMs"),
            "ended_at_utc_ms": raw_dossier.get("endedAtUtcMs"),
            "turn_count": raw_dossier.get("turnCount"),
            "observation_ids": obs_tuple,
        },
        [],
        tuple(dossier_ptrs),
    )


class PrivacyGuard:
    """Unique authoritative RG-01 Zero-PII auditor and EvidenceBundle promoter."""

    def __init__(
        self,
        *,
        allowed_literals: Iterable[str] = (),
        allowed_email_domains: Iterable[str] = _DEFAULT_ALLOWED_EMAIL_DOMAINS,
    ) -> None:
        self._allowed_literals: tuple[str, ...] = tuple(allowed_literals)
        self._allowed_email_domains: frozenset[str] = frozenset(d.lower() for d in allowed_email_domains)

    def audit_text(
        self,
        text: str,
        *,
        allowed_literals: Iterable[str] = (),
    ) -> PrivacyAuditResult:
        """Convenience wrapper running 3-channel Zero-PII audit on raw text."""
        return self.audit_payload(text, allowed_literals=allowed_literals)

    def audit_payload(
        self,
        payload: str | Mapping[str, Any] | Sequence[Any] | object,
        *,
        allowed_literals: Iterable[str] = (),
    ) -> PrivacyAuditResult:
        """Run 3-channel Zero-PII scan (raw, URL-decoded, JSON-string raw_decode)."""
        text = _serialize_payload(payload)
        for literal in (*self._allowed_literals, *allowed_literals):
            if literal:
                text = text.replace(literal, "<ALLOWED_SYNTHETIC_LITERAL>")

        decoded = unquote(text)
        json_strings: list[str] = []
        decoder = json.JSONDecoder()
        pos = text.find('"')
        while pos != -1:
            try:
                val, _end = decoder.raw_decode(text, pos)
                if isinstance(val, str):
                    json_strings.append(val)
            except json.JSONDecodeError:
                pass
            pos = text.find('"', pos + 1)
        json_raw_corpus = "\n".join(json_strings)
        json_unquoted_corpus = "\n".join(unquote(s) for s in json_strings)
        json_nul_then_unquoted_corpus = (
            "\n".join(unquote(s.replace("\x00", "")) for s in json_strings)
            if "\x00" in json_raw_corpus
            else json_unquoted_corpus
        )
        json_variants = tuple(
            dict.fromkeys(
                (
                    json_raw_corpus,
                    json_raw_corpus.replace("\x00", ""),
                    json_unquoted_corpus,
                    json_unquoted_corpus.replace("\x00", ""),
                    json_nul_then_unquoted_corpus,
                    json_nul_then_unquoted_corpus.replace("\x00", ""),
                )
            )
        )

        hits: set[str] = set()
        channel_variants: tuple[tuple[str, tuple[str, ...]], ...] = (
            ("raw", tuple(dict.fromkeys((text, text.replace("\x00", ""))))),
            ("decoded", tuple(dict.fromkeys((decoded, decoded.replace("\x00", ""))))),
            ("json_string", json_variants),
        )
        for label, variants in channel_variants:
            for variant in variants:
                normalized = _normalize_path_separators(variant)
                for kind, pat in _PII_PATTERNS:
                    if pat.search(normalized):
                        hits.add(f"{label}:{kind}")
                if _UUID_RE.search(variant):
                    hits.add(f"{label}:uuid")
                for match in _EMAIL_RE.finditer(variant):
                    domain = match.group(1).lower()
                    if domain not in self._allowed_email_domains:
                        hits.add(f"{label}:email_domain:{domain}")

        ordered = tuple(sorted(hits))
        return PrivacyAuditResult(ok=(len(ordered) == 0), violations=ordered)

    def _verify_pointer_integrity(
        self,
        pointer: EvidenceRef,
        resolver: EvidenceResolver,
        *,
        expected_device_id: str,
        expected_privacy_tier: str,
        expected_scope_id: str,
    ) -> str | None:
        """Verify pointer availability, authoritative scope/ownership, byte-exact SHA-256, and RG-01 Zero-PII slice audit."""
        _assert_pointer_uri_device_matches(pointer, expected_device_id=expected_device_id)
        resolved = resolver.resolve(pointer)
        if (
            type(resolved) is not ResolvedEvidenceSlice
            or type(resolved.available) is not bool
            or type(resolved.retention_status) is not str
            or (resolved.content_bytes is not None and type(resolved.content_bytes) is not bytes)
            or (resolved.actual_sha256 is not None and type(resolved.actual_sha256) is not str)
            or (resolved.device_id is not None and type(resolved.device_id) is not str)
            or (resolved.privacy_tier is not None and type(resolved.privacy_tier) is not str)
            or (resolved.scope_id is not None and type(resolved.scope_id) is not str)
        ):
            return f"invalid_resolved_slice:{pointer.ref_id}"

        if not resolved.available or resolved.retention_status != "available":
            return f"pointer_unavailable:{pointer.ref_id}:{resolved.retention_status}"

        # Authoritative scope & ownership verification (RG-01)
        # 1. Any explicitly provided non-empty scope field that mismatches envelope -> PrivacyViolationError
        has_device = type(resolved.device_id) is str and bool(resolved.device_id.strip())
        has_tier = type(resolved.privacy_tier) is str and bool(resolved.privacy_tier.strip())
        has_scope = type(resolved.scope_id) is str and bool(resolved.scope_id.strip())
        if (
            (has_device and resolved.device_id != expected_device_id)
            or (has_tier and resolved.privacy_tier != expected_privacy_tier)
            or (has_scope and resolved.scope_id != expected_scope_id)
        ):
            raise PrivacyViolationError(
                f"RG-01 pointer scope mismatch for {pointer.ref_id}: "
                f"expected=({expected_device_id!r}, {expected_privacy_tier!r}, {expected_scope_id!r}), "
                f"got=({resolved.device_id!r}, {resolved.privacy_tier!r}, {resolved.scope_id!r})",
                violations=("scope_mismatch:resolved_pointer",),
            )
        # 2. Missing authoritative scope/ownership metadata -> fail closed
        if not (has_device and has_tier and has_scope):
            return "unverified_pointer_scope"

        _assert_pointer_uri_device_matches(
            pointer,
            expected_device_id=expected_device_id,
            resolved_device_id=resolved.device_id,
        )

        if resolved.content_bytes is None:
            return f"pointer_missing_bytes:{pointer.ref_id}"
        computed_sha256 = hashlib.sha256(resolved.content_bytes).hexdigest()
        if resolved.actual_sha256 is not None and resolved.actual_sha256 != computed_sha256:
            return f"pointer_sha256_inconsistent:{pointer.ref_id}"
        if computed_sha256 != pointer.content_sha256:
            return f"pointer_sha256_mismatch:{pointer.ref_id}"

        # 3. Audit resolved raw evidence slice bytes through RG-01 BEFORE certifying zeroPiiVerified=True
        candidates = decode_auditable_slice_candidates(resolved.content_bytes)
        if not candidates:
            raise PrivacyViolationError(
                f"RG-01 resolved evidence slice bytes cannot be safely audited for {pointer.ref_id}",
                violations=(f"unauditable_resolved_slice:{pointer.ref_id}",),
            )
        slice_violations: set[str] = set()
        for candidate in candidates:
            audit = self.audit_text(candidate)
            if not audit.ok:
                slice_violations.update(audit.violations)
        if slice_violations:
            ordered_violations = tuple(sorted(slice_violations))
            raise PrivacyViolationError(
                f"RG-01 PII detected in resolved raw evidence slice {pointer.ref_id}: "
                f"{', '.join(ordered_violations)}",
                violations=ordered_violations,
            )
        for candidate in candidates:
            self._audit_canonical_sqlite_blobs(candidate, pointer_ref_id=pointer.ref_id)

        return None

    def _audit_canonical_sqlite_blobs(
        self,
        decoded_text: str,
        *,
        pointer_ref_id: str,
    ) -> None:
        """Decode and RG-01 audit all canonical SQLite typed BLOBs inside a JSON artifact."""
        for blob_bytes in _extract_canonical_sqlite_blob_bytes(
            decoded_text,
            pointer_ref_id=pointer_ref_id,
        ):
            blob_candidates = decode_auditable_slice_candidates(blob_bytes)
            if not blob_candidates:
                raise PrivacyViolationError(
                    f"RG-01 unauditable SQLite BLOB in {pointer_ref_id}",
                    violations=(f"unauditable_sqlite_blob:{pointer_ref_id}",),
                )
            blob_violations: set[str] = set()
            for blob_candidate in blob_candidates:
                audit = self.audit_text(blob_candidate)
                if not audit.ok:
                    blob_violations.update(audit.violations)
            if blob_violations:
                ordered_violations = tuple(sorted(blob_violations))
                raise PrivacyViolationError(
                    f"RG-01 PII detected inside SQLite BLOB {pointer_ref_id}: "
                    f"{', '.join(ordered_violations)}",
                    violations=ordered_violations,
                )

    def promote_draft(
        self,
        draft: Mapping[str, Any] | object,
        *,
        bundle_id: str | None = None,
        evidence_resolver: EvidenceResolver | None = None,
    ) -> EvidenceBundle:
        """Sole legal constructor promoting an EvidenceDraft into a Zero-PII EvidenceBundle."""
        wire = _normalize_draft_to_wire(draft)

        # 1. Fail-closed RG-01 Zero-PII audit before any promotion
        audit = self.audit_payload(wire)
        if not audit.ok:
            raise PrivacyViolationError(
                f"RG-01 Zero-PII audit rejected draft: {', '.join(audit.violations)}",
                violations=audit.violations,
            )

        # 2. Anti-spoof check: drafts must never pre-claim zeroPiiVerified=True or scorable=True
        if wire.get("zeroPiiVerified") is True:
            raise DraftPromotionError("EvidenceDraft must not pre-declare zeroPiiVerified=True")
        if wire.get("scorable") is True:
            raise DraftPromotionError("EvidenceDraft must not pre-declare scorable=True")

        # 3. Validate base envelope and scopePrivacyRule
        schema_version = wire.get("schemaVersion", SCHEMA_VERSION_V1)
        if type(schema_version) is not str or schema_version != SCHEMA_VERSION_V1:
            raise DraftPromotionError(f"Unsupported schemaVersion: {schema_version!r}")

        draft_id = wire.get("draftId")
        if type(draft_id) is not str or not draft_id.strip():
            raise DraftPromotionError("draftId must be a non-empty string")

        eval_kind = wire.get("evalKind")
        if type(eval_kind) is not str or eval_kind not in _VALID_EVAL_KINDS:
            raise DraftPromotionError(f"Invalid evalKind: {eval_kind!r}")

        device_id = wire.get("deviceId")
        if type(device_id) is not str or not _SLUG_RE.fullmatch(device_id):
            raise DraftPromotionError(f"deviceId must be a valid slug, got {device_id!r}")

        privacy_tier = wire.get("privacyTier")
        scope_id = wire.get("scopeId")
        _validate_scope_privacy_rule(privacy_tier, scope_id, context="draft")

        raw_obs_ids = wire.get("sourceObservationIds")
        if type(raw_obs_ids) is not list or not raw_obs_ids or not all(type(x) is str and x.strip() for x in raw_obs_ids):
            raise DraftPromotionError("sourceObservationIds must be a non-empty list of non-empty strings")
        # Deduplicate preserving order
        source_obs_ids = tuple(dict.fromkeys(raw_obs_ids))

        assembled_at = wire.get("assembledAtUtcMs")
        if type(assembled_at) is not int or assembled_at < 0:
            raise DraftPromotionError("assembledAtUtcMs must be a non-negative integer")

        # 4. Inspect required evidence artifacts & dossier completeness
        missing: list[str] = []
        prior_missing = wire.get("missingArtifacts")
        if type(prior_missing) is list:
            for item in prior_missing:
                if type(item) is str and item.strip():
                    missing.append(item)

        raw_intent = wire.get("userIntent")
        if type(raw_intent) is not str or not raw_intent.strip():
            missing.append("userIntent")
            user_intent = "[missing_user_intent]"
        else:
            user_intent = raw_intent

        # Parse artifacts & verify rawPointers SHA-256 + logical pointerUri format
        raw_artifacts = wire.get("artifacts")
        diff_val: str | None = None
        verify_val: str | None = None
        parsed_pointers: list[EvidenceRef] = []
        if not isinstance(raw_artifacts, Mapping):
            missing.append("artifacts.rawPointers")
        else:
            diff_val = raw_artifacts.get("diff")
            if diff_val is not None and type(diff_val) is not str:
                raise DraftPromotionError("artifacts.diff must be a string or null")
            verify_val = raw_artifacts.get("verifyOutput")
            if verify_val is not None and type(verify_val) is not str:
                raise DraftPromotionError("artifacts.verifyOutput must be a string or null")
            raw_ptrs = raw_artifacts.get("rawPointers")
            if not isinstance(raw_ptrs, list) or len(raw_ptrs) == 0:
                missing.append("artifacts.rawPointers")
            else:
                for idx, ptr in enumerate(raw_ptrs):
                    parsed = _parse_evidence_ref(ptr, context=f"artifacts.rawPointers[{idx}]")
                    _assert_pointer_uri_device_matches(parsed, expected_device_id=device_id)
                    parsed_pointers.append(parsed)

        if eval_kind in _DIFF_AND_VERIFY_REQUIRED_EVAL_KINDS:
            if type(diff_val) is not str or not diff_val.strip():
                missing.append("artifacts.diff")
            if type(verify_val) is not str or not verify_val.strip():
                missing.append("artifacts.verifyOutput")

        # Parse & validate dossier if present (enforcing envelope <-> dossier consistency)
        raw_dossier = wire.get("dossier")
        dossier_kwargs: dict[str, Any] | None = None
        dossier_pointers: tuple[EvidenceRef, ...] = ()
        if raw_dossier is None:
            missing.append("dossier")
        elif isinstance(raw_dossier, Mapping):
            dossier_kwargs, dossier_missing, dossier_pointers = _validate_dossier_draft(
                raw_dossier,
                expected_device_id=device_id,
                expected_privacy_tier=privacy_tier,
                expected_scope_id=scope_id,
            )
            missing.extend(dossier_missing)
        else:
            raise DraftPromotionError("dossier must be an object or null")

        # 5. Enforce exact single-session pointer slice lineage & verify evidence integrity/scope (fail-closed!)
        # Enforced whenever raw_dossier is supplied, even if the dossier itself is incomplete.
        if raw_dossier is not None:
            authorized_lineage: set[
                tuple[str, str, int | None, int | None, int | None, int | None, str]
            ] = {
                (
                    ptr.pointer_uri,
                    ptr.source_generation_id,
                    ptr.byte_start,
                    ptr.byte_end,
                    ptr.line_start,
                    ptr.line_end,
                    ptr.content_sha256,
                )
                for ptr in dossier_pointers
            }
            for ptr in parsed_pointers:
                ptr_slice = (
                    ptr.pointer_uri,
                    ptr.source_generation_id,
                    ptr.byte_start,
                    ptr.byte_end,
                    ptr.line_start,
                    ptr.line_end,
                    ptr.content_sha256,
                )
                if ptr_slice not in authorized_lineage:
                    raise PrivacyViolationError(
                        "RG-01 cross-session artifact pointer rejected in single-session bundle: "
                        f"refId={ptr.ref_id!r}, pointerUri={ptr.pointer_uri!r}, "
                        f"sourceGenerationId={ptr.source_generation_id!r}, "
                        f"bytes=({ptr.byte_start}, {ptr.byte_end}), "
                        f"lines=({ptr.line_start}, {ptr.line_end}), "
                        f"contentSha256={ptr.content_sha256!r} not authorized by dossier.rawPointers",
                        violations=(f"cross_session_pointer:{ptr.ref_id}",),
                    )

        all_pointers: list[EvidenceRef] = list(parsed_pointers)
        if dossier_pointers:
            all_pointers.extend(dossier_pointers)

        if evidence_resolver is None:
            missing.append("evidence_resolver_required")
        else:
            for ptr in all_pointers:
                err = self._verify_pointer_integrity(
                    ptr,
                    evidence_resolver,
                    expected_device_id=device_id,
                    expected_privacy_tier=privacy_tier,
                    expected_scope_id=scope_id,
                )
                if err is not None:
                    missing.append(err)

        # Parse optional toolEvents & skillVersions
        raw_tool_events = wire.get("toolEvents")
        if raw_tool_events is not None and (
            isinstance(raw_tool_events, (str, bytes)) or not isinstance(raw_tool_events, (list, tuple))
        ):
            raise DraftPromotionError("toolEvents must be a list of objects")
        tool_events: list[ToolEvent] = []
        for idx, ev in enumerate(raw_tool_events or ()):
            if not isinstance(ev, Mapping):
                raise DraftPromotionError(f"toolEvents[{idx}] must be an object")
            try:
                tool_events.append(ToolEvent.from_wire_dict(ev))
            except (KeyError, TypeError, ValueError) as exc:
                raise DraftPromotionError(f"toolEvents[{idx}] invalid: {exc}") from exc

        raw_skill_versions = wire.get("skillVersions")
        if raw_skill_versions is not None and (
            isinstance(raw_skill_versions, (str, bytes)) or not isinstance(raw_skill_versions, (list, tuple))
        ):
            raise DraftPromotionError("skillVersions must be a list of objects")
        skill_versions: list[SkillVersionRef] = []
        for idx, sv in enumerate(raw_skill_versions or ()):
            if not isinstance(sv, Mapping):
                raise DraftPromotionError(f"skillVersions[{idx}] must be an object")
            try:
                skill_versions.append(SkillVersionRef.from_wire_dict(sv))
            except (KeyError, TypeError, ValueError) as exc:
                raise DraftPromotionError(f"skillVersions[{idx}] invalid: {exc}") from exc

        dedup_missing = tuple(dict.fromkeys(missing))
        evidence_complete = len(dedup_missing) == 0
        scorable = evidence_complete
        incomplete_reason = None if evidence_complete else ", ".join(dedup_missing)

        resolved_bundle_id = bundle_id if bundle_id is not None else (wire.get("bundleId") or f"bundle-{draft_id}")
        if type(resolved_bundle_id) is not str or not resolved_bundle_id.strip():
            raise DraftPromotionError("bundle_id must be a non-empty string")

        host_role = wire.get("hostRole")
        agent_host = wire.get("agentHost")
        captured_at = wire.get("capturedAt")
        if host_role is not None and type(host_role) is not str:
            raise DraftPromotionError("hostRole must be a string or null")
        if agent_host is not None and type(agent_host) is not str:
            raise DraftPromotionError("agentHost must be a string or null")
        if captured_at is not None and type(captured_at) is not str:
            raise DraftPromotionError("capturedAt must be a string or null")

        artifacts_obj = EvidenceArtifacts(
            diff=diff_val,
            verify_output=verify_val,
            raw_pointers=tuple(parsed_pointers),
        )
        tool_events_tuple = tuple(tool_events)
        skill_versions_tuple = tuple(skill_versions)

        # Build exact canonical wire payloads BEFORE minting so final RG-01 audit
        # and single-use payload-bound mint authorization cover 100% of the final object.
        dossier_wire: dict[str, Any] | None = None
        if dossier_kwargs is not None:
            preview_dossier = SessionDossier(**{**dossier_kwargs, "zero_pii_verified": False})
            dossier_wire = preview_dossier.to_wire_dict()
            dossier_wire["zeroPiiVerified"] = True

        bundle_wire: dict[str, Any] = {
            "schemaVersion": SCHEMA_VERSION_V1,
            "bundleId": resolved_bundle_id,
            "evalKind": eval_kind,
            "deviceId": device_id,
            "privacyTier": privacy_tier,
            "scopeId": scope_id,
            "sourceObservationIds": list(source_obs_ids),
            "dossier": dossier_wire,
            "userIntent": user_intent,
            "toolEvents": [ev.to_wire_dict() for ev in tool_events_tuple],
            "skillVersions": [sv.to_wire_dict() for sv in skill_versions_tuple],
            "artifacts": artifacts_obj.to_wire_dict(),
            "zeroPiiVerified": True,
            "evidenceComplete": evidence_complete,
            "scorable": scorable,
            "missingArtifacts": list(dedup_missing),
            "assembledAtUtcMs": assembled_at,
        }
        if host_role is not None:
            bundle_wire["hostRole"] = host_role
        if agent_host is not None:
            bundle_wire["agentHost"] = agent_host
        if captured_at is not None:
            bundle_wire["capturedAt"] = captured_at

        # 6. Audit the COMPLETE FINAL payload (including caller-provided bundle_id!) BEFORE minting
        final_audit = self.audit_payload(bundle_wire)
        if not final_audit.ok:
            raise PrivacyViolationError(
                f"RG-01 Zero-PII audit rejected promoted bundle payload: {', '.join(final_audit.violations)}",
                violations=final_audit.violations,
            )

        promoted_dossier: SessionDossier | None = None
        if dossier_kwargs is not None:
            assert dossier_wire is not None
            dossier_digest = _compute_dossier_mint_digest(dossier_wire)
            with _authorize_single_mint(dossier_digest):
                promoted_dossier = SessionDossier(**dossier_kwargs)

        bundle_digest = _compute_bundle_mint_digest(
            bundle_wire,
            incomplete_reason=incomplete_reason,
        )
        with _authorize_single_mint(bundle_digest):
            bundle = EvidenceBundle(
                schema_version=SCHEMA_VERSION_V1,
                bundle_id=resolved_bundle_id,
                eval_kind=eval_kind,
                device_id=device_id,
                privacy_tier=privacy_tier,
                scope_id=scope_id,
                source_observation_ids=source_obs_ids,
                dossier=promoted_dossier,
                user_intent=user_intent,
                tool_events=tool_events_tuple,
                skill_versions=skill_versions_tuple,
                artifacts=artifacts_obj,
                zero_pii_verified=True,
                evidence_complete=evidence_complete,
                scorable=scorable,
                missing_artifacts=dedup_missing,
                assembled_at_utc_ms=assembled_at,
                host_role=host_role,
                agent_host=agent_host,
                captured_at=captured_at,
                incomplete_reason=incomplete_reason,
            )

        canonical_bundle_json = _canonicalize_wire_payload(bundle.to_wire_dict())
        canonical_payload_sha256 = hashlib.sha256(canonical_bundle_json.encode("utf-8")).hexdigest()
        _PROMOTED_BUNDLES[bundle] = (canonical_bundle_json, canonical_payload_sha256)

        return bundle

    def issue_promotion_proof(self, bundle: EvidenceBundle) -> tuple[str, PromotionProof]:
        """Issue a canonical JSON string and payload-bound PromotionProof for a Guard-promoted bundle."""
        if (
            type(bundle) is not EvidenceBundle
            or bundle.zero_pii_verified is not True
            or bundle not in _PROMOTED_BUNDLES
        ):
            raise PermissionError(
                "Only bundles minted by PrivacyGuard.promote_draft() may receive a PromotionProof"
            )

        _recorded_json, recorded_digest = _PROMOTED_BUNDLES[bundle]
        canonical_json = _canonicalize_wire_payload(bundle.to_wire_dict())
        digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(digest, recorded_digest):
            raise PermissionError(
                "Only bundles minted by PrivacyGuard.promote_draft() may receive a PromotionProof"
            )

        sig = _compute_promotion_signature(bundle.bundle_id, digest)
        return (
            canonical_json,
            PromotionProof(
                bundle_id=bundle.bundle_id,
                canonical_payload_sha256=digest,
                signature=sig,
            ),
        )

    def verify_promotion_proof(self, bundle_json: str, proof: object) -> bool:
        """Verify that canonical bundle_json matches a Guard-issued payload-bound PromotionProof."""
        if type(bundle_json) is not str or type(proof) is not PromotionProof:
            return False

        try:
            payload = json.loads(bundle_json)
        except (json.JSONDecodeError, ValueError):
            return False

        if type(payload) is not dict:
            return False
        if type(payload.get("bundleId")) is not str or payload.get("bundleId") != proof.bundle_id:
            return False
        if payload.get("zeroPiiVerified") is not True:
            return False

        try:
            recanonical = _canonicalize_wire_payload(payload)
            if bundle_json != recanonical:
                return False
            digest = hashlib.sha256(bundle_json.encode("utf-8")).hexdigest()
        except ValueError:
            return False

        if not hmac.compare_digest(digest, proof.canonical_payload_sha256):
            return False

        expected_sig = _compute_promotion_signature(proof.bundle_id, digest)
        return hmac.compare_digest(expected_sig, proof.signature)
