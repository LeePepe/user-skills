"""Base contracts, single-FD atomic incremental reader, and shared helpers for RSI v2 collectors.

All collectors in `rsi_warehouse.collectors` are pure producers: they NEVER write
to the warehouse SQLite database and NEVER forge promoted `EvidenceBundle` objects.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Protocol, Sequence
from urllib.parse import quote

CST_TZ = timezone(timedelta(hours=8))
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

VALID_PRIVACY_TIERS = frozenset({"work", "single_repo", "public"})
QUARANTINE_SCOPE: tuple[str, str] = ("work", "work_quarantine")
VALID_AGENT_HOSTS = frozenset({"pi", "cindy", "copilot_cli", "claude_code", "codex"})
VALID_SOURCE_KINDS = frozenset(
    {
        "pi_session",
        "cindy_session",
        "copilot_cli_session",
        "claude_code_session",
        "codex_session",
        "git_snapshot",
        "pr_event",
        "info_flow_event",
        "benchmark_run",
        "manual_entry",
        "falcon_jev",
    }
)

_SKILL_PATH_RE = re.compile(
    r"(?:^|[\s\"'(=:,\[])"
    r"(?:\.?\.?/)?"
    r"(?:(?:\.agents/)?skills/)"
    r"([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})/"
    r"(SKILL\.md|references/[A-Za-z0-9._/-]+\.md|scripts/[A-Za-z0-9._/-]+)",
)

_GEN_TOKEN_RE = re.compile(r"^gen-(\d+)$")
_DEVICE_ID_RE = re.compile(r"\A[a-zA-Z0-9._-]{1,64}\Z")
_SQL_IDENT_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
_MAX_JSON_INSPECT_DEPTH = 8
_MAX_SCOPE_COMBINATIONS = 64
_STRICT_JSON_CONTAINER_KEYS = frozenset(
    {
        "arguments_json",
        "payload_json",
        "metadata_json",
        "data_json",
    }
)
_STRUCTURED_JSON_CONTAINER_KEYS = frozenset(
    {
        "arguments",
        "payload",
        "metadata",
        "data",
    }
)
_SCOPE_CONTAINER_KEYS = (
    "arguments_json",
    "arguments",
    "payload_json",
    "payload",
    "metadata_json",
    "metadata",
    "data_json",
    "data",
    "content",
    "input",
    "message",
)
_SCOPE_CONTAINER_KEY_SET = frozenset(_SCOPE_CONTAINER_KEYS)
_SESSION_ROUTING_ID_KEYS = frozenset(
    {
        "session_id",
        "sessionId",
        "session",
        "conversation_id",
        "conversationId",
        "thread_id",
        "threadId",
    }
)


class _JsonObjectPairs:
    """Preserves duplicate keys from `json.loads(..., object_pairs_hook=...)`."""

    __slots__ = ("pairs",)

    def __init__(self, pairs: list[tuple[str, Any]]) -> None:
        self.pairs = pairs


class _ScopeBudgetExceeded(Exception):
    """Internal control-flow signal when scope candidate combinations exceed budget."""


def validate_device_id(device_id: str) -> str:
    """Validate device_id against `^[a-zA-Z0-9._-]{1,64}$` and reject path traversal (`..`)."""
    if not isinstance(device_id, str) or not _DEVICE_ID_RE.match(device_id) or ".." in device_id:
        raise ValueError(
            "Invalid device_id: must match ^[a-zA-Z0-9._-]{1,64}$ and must not contain '..'"
        )
    return device_id


def canonical_json_bytes(obj: Any) -> bytes:
    """Serialize an object to deterministic canonical UTF-8 JSON bytes."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")


def encode_sqlite_typed_value(val: Any) -> Any:
    """Losslessly encode any SQLite value with its exact storage class tag.

    Preserves SQLite storage-class distinctions (NULL vs TEXT vs INTEGER vs
    REAL vs BLOB vs bool) without ever falling back to lossy `str(...)`.
    """
    if isinstance(val, sqlite3.Row):
        val = dict(val)
    if val is None:
        return {"t": "null"}
    if isinstance(val, bool):
        return {"t": "bool", "v": val}
    if isinstance(val, int):
        return {"t": "int", "v": val}
    if isinstance(val, float):
        return {"t": "float", "v": repr(val)}
    if isinstance(val, str):
        return {"t": "text", "v": val}
    if isinstance(val, (bytes, bytearray, memoryview)):
        return {"t": "blob", "hex": bytes(val).hex()}
    if isinstance(val, dict):
        return {
            "t": "dict",
            "v": {
                str(k): encode_sqlite_typed_value(v)
                for k, v in sorted(val.items(), key=lambda kv: str(kv[0]))
            },
        }
    if isinstance(val, (list, tuple)):
        return [encode_sqlite_typed_value(item) for item in val]
    raise TypeError(f"Unsupported SQLite value type for lossless encoding: {type(val).__name__}")


def canonical_sqlite_json_bytes(obj: Any) -> bytes:
    """Serialize SQLite rows/snapshots to deterministic type-preserving UTF-8 JSON bytes."""
    encoded = encode_sqlite_typed_value(obj)
    return json.dumps(
        encoded,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    """Return 64-char lowercase hex SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Return 64-char lowercase hex SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def now_epoch_utc_ms() -> int:
    """Return current UTC epoch time in integer milliseconds."""
    return int(time.time_ns() // 1_000_000)


def utc_ms_to_cst_date(utc_ms: int) -> str:
    """Convert integer UTC epoch milliseconds to CST (UTC+8) YYYY-MM-DD."""
    dt = datetime.fromtimestamp(utc_ms / 1000.0, tz=timezone.utc).astimezone(CST_TZ)
    return dt.strftime("%Y-%m-%d")


def parse_timestamp_utc_ms(value: Any, fallback_utc_ms: int = 0) -> int:
    """Normalize ISO-8601 strings or numeric epoch values into integer UTC-ms >= 0."""
    if value is None:
        return max(0, int(fallback_utc_ms))
    if isinstance(value, bool):
        return max(0, int(fallback_utc_ms))
    if isinstance(value, (int, float)):
        num = float(value)
        if num < 0:
            return max(0, int(fallback_utc_ms))
        # Heuristic: values below 1e11 are epoch seconds; above are epoch milliseconds.
        if num < 100_000_000_000:
            return int(round(num * 1000.0))
        return int(round(num))
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return max(0, int(fallback_utc_ms))
        if raw.isdigit():
            return parse_timestamp_utc_ms(int(raw), fallback_utc_ms=fallback_utc_ms)
        try:
            iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return max(0, int(round(dt.timestamp() * 1000.0)))
        except ValueError:
            return max(0, int(fallback_utc_ms))
    return max(0, int(fallback_utc_ms))


def open_readonly_sqlite(path: Path) -> sqlite3.Connection:
    """Open an external SQLite source strictly read-only with PRAGMA query_only = ON."""
    resolved = path.resolve()
    uri_path = quote(resolved.as_posix(), safe="/:")
    conn = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    row = conn.execute("PRAGMA query_only").fetchone()
    if row is None or int(row[0]) != 1:
        conn.close()
        raise RuntimeError(f"Failed to enforce PRAGMA query_only = ON for {resolved.name}")
    return conn


def resolve_sqlite_row_artifact(
    db_path: Path,
    table: str,
    key_col: str,
    key_val: str | int,
    *,
    rowid: int | None = None,
    expected_sha256: str | None = None,
    cursor_alias: str | None = None,
) -> bytes:
    """Resolve a single SQLite row into the exact canonical JSON artifact bytes.

    Opens `db_path` strictly read-only via `open_readonly_sqlite` and returns
    `canonical_sqlite_json_bytes(dict(row))` matching the collector's
    `[byte_offset_start:byte_offset_end]` and `excerpt_sha256` contract.

    - When `rowid` is provided: queries `SELECT rowid AS _rowid, * FROM <table> WHERE rowid = ?`
      directly.
    - When `rowid` is omitted: queries all matching rows `WHERE <key_col> = ? ORDER BY rowid DESC`
      (matching last-row-wins upsert semantics for duplicate keys).
    - When `expected_sha256` is supplied: selects the exact row whose
      `sha256_bytes(canonical_sqlite_json_bytes(row)) == expected_sha256`, raising `ValueError`
      if no matching row satisfies the digest.
    """
    if not _SQL_IDENT_RE.match(table):
        raise ValueError(f"Invalid SQLite table identifier: {table!r}")
    if not _SQL_IDENT_RE.match(key_col):
        raise ValueError(f"Invalid SQLite column identifier: {key_col!r}")
    alias = cursor_alias if cursor_alias is not None else "_rowid"
    if not _SQL_IDENT_RE.match(alias):
        raise ValueError(f"Invalid SQLite cursor alias identifier: {alias!r}")

    conn = open_readonly_sqlite(db_path)
    try:
        if rowid is not None:
            row = conn.execute(
                f"SELECT rowid AS {alias}, * FROM {table} WHERE rowid = ?",
                (int(rowid),),
            ).fetchone()
            if row is None:
                raise LookupError(f"SQLite row not found: {table}.rowid={rowid!r}")
            raw_bytes = canonical_sqlite_json_bytes(dict(row))
            if expected_sha256 is not None:
                actual_sha = sha256_bytes(raw_bytes)
                if actual_sha != expected_sha256:
                    raise ValueError(
                        f"SQLite row SHA-256 mismatch for {table}.rowid={rowid!r}: "
                        f"expected {expected_sha256}, got {actual_sha}"
                    )
            return raw_bytes

        rows = conn.execute(
            f"SELECT rowid AS {alias}, * FROM {table} WHERE {key_col} = ? ORDER BY rowid DESC",
            (key_val,),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        raise LookupError(f"SQLite row not found: {table}.{key_col}={key_val!r}")

    if expected_sha256 is not None:
        for r in rows:
            cand = canonical_sqlite_json_bytes(dict(r))
            if sha256_bytes(cand) == expected_sha256:
                return cand
        raise ValueError(
            f"SQLite row SHA-256 mismatch for {table}.{key_col}={key_val!r}: "
            f"none of {len(rows)} row(s) matched expected_sha256={expected_sha256}"
        )

    return canonical_sqlite_json_bytes(dict(rows[0]))


def classify_privacy_scope(
    *,
    privacy_tier: str | None = None,
    scope_id: str | None = None,
    repo_id: str | None = None,
    channel_name: str | None = None,
    source_name: str | None = None,
    known_public_skills: frozenset[str] = frozenset(),
    trusted_public_repos: frozenset[str] = frozenset(),
    trusted_public_scopes: frozenset[str] = frozenset(),
    trusted_public_channels: frozenset[str] = frozenset(),
    default_work_scope: str = "work_quarantine",
) -> tuple[str, str]:
    """Fail-closed PrivacyTier & scope_id classifier.

    - Untrusted self-declared `privacy_tier="public"` is NEVER trusted; `public`
      requires an explicit trusted registration match (`known_public_skills`,
      `trusted_public_repos`, `trusted_public_scopes`, or `trusted_public_channels`).
    - Trusted `public` always maps to `scope_id = "global_public"`.
    - Reserved scope `"work_quarantine"` ALWAYS maps to `("work", "work_quarantine")`
      regardless of `privacy_tier` or trusted registrations.
    - `single_repo` and `work` never use `"global_public"`.
    - Unknown or unregistered sources ALWAYS fail closed to `("work", default_work_scope)`.
    """
    tier = (privacy_tier or "").strip().lower()
    raw_scope = (scope_id or "").strip()
    candidate_repo = (repo_id or "").strip()
    candidate_channel = (channel_name or "").strip()
    candidate_source = (source_name or "").strip()

    if raw_scope.lower() == "work_quarantine":
        return QUARANTINE_SCOPE

    is_trusted_public = (
        (bool(candidate_source) and candidate_source in known_public_skills)
        or (bool(candidate_repo) and candidate_repo in trusted_public_repos)
        or (bool(raw_scope) and raw_scope in trusted_public_scopes)
        or (bool(candidate_channel) and candidate_channel in trusted_public_channels)
    )

    if tier == "public":
        if is_trusted_public:
            return ("public", "global_public")
        return ("work", default_work_scope)
    if tier == "single_repo":
        safe_scope = raw_scope if raw_scope and raw_scope != "global_public" else "repo_local"
        return ("single_repo", safe_scope)
    if tier == "work":
        safe_scope = raw_scope if raw_scope and raw_scope != "global_public" else default_work_scope
        return ("work", safe_scope)

    if is_trusted_public:
        return ("public", "global_public")

    safe_scope = raw_scope if raw_scope and raw_scope != "global_public" else default_work_scope
    return ("work", safe_scope)


def has_explicit_scope_fields(
    *,
    privacy_tier: Any = None,
    scope_id: Any = None,
    repo_id: Any = None,
) -> bool:
    """Return True if any scope/privacy/repo field is explicitly present and non-empty."""
    for val in (privacy_tier, scope_id, repo_id):
        if val is not None and str(val).strip() != "":
            return True
    return False


def encode_tool_call_natural_id(
    raw_id: str,
    scope: tuple[str, str],
    *,
    cross_scope_line: int | None = None,
    is_generated: bool = False,
) -> str:
    """Encode a tool call natural ID in a 100% injective length-prefixed namespace.

    - Real same-scope IDs use prefix `"raw:"`.
    - Generated fallback IDs use prefix `"gen:"`.
    - Cross-scope conflicting events use prefix `"xscope:{cross_scope_line}:"`.
    Because `tier` and `scope_id` are explicitly length-prefixed, no combination of
    colons in `scope_id` or `raw_id` can ever collide, and generated fallback IDs
    never collide with real literal IDs.
    """
    tier, scope_id = scope
    framed = f"{len(tier)}:{tier}:{len(scope_id)}:{scope_id}:{raw_id}"
    if cross_scope_line is not None:
        return f"xscope:{cross_scope_line}:{framed}"
    if is_generated:
        return f"gen:{framed}"
    return f"raw:{framed}"


def _decode_scoped_tool_call_id(call_id: str) -> tuple[tuple[str, str], str] | None:
    namespace, _, rest = call_id.partition(":")
    if namespace not in {"raw", "gen"}:
        return None
    fields = []
    for _ in range(2):
        size, sep, rest = rest.partition(":")
        if not sep or not size.isascii() or not size.isdecimal() or len(size) > len(str(len(rest))):
            return None
        end = int(size)
        if rest[end:end + 1] != ":":
            return None
        fields.append(rest[:end])
        rest = rest[end + 1:]
    return ((fields[0], fields[1]), rest) if rest else None


def extract_row_explicit_scopes(
    row: dict[str, Any],
    *,
    known_public_skills: frozenset[str] = frozenset(),
    trusted_public_repos: frozenset[str] = frozenset(),
    trusted_public_scopes: frozenset[str] = frozenset(),
    trusted_public_channels: frozenset[str] = frozenset(),
    channel_name: str | None = None,
    always_classify_top_level: bool = False,
    raw_json: str | bytes | bytearray | memoryview | None = None,
) -> set[tuple[str, str]]:
    """Inspect top-level columns and JSON payload/arguments fields for scope declarations.

    Returns the set of classified `(privacy_tier, scope_id)` tuples found on `row`.
    - Parses JSON containers with `object_pairs_hook` so duplicate keys inside any
      JSON object (e.g. `{"privacy_tier": "public", "privacy_tier": "work"}`) are
      NEVER silently collapsed; every occurrence is classified and any disagreement
      adds `QUARANTINE_SCOPE` fail-closed.
    - Never short-circuits to the first non-empty alias (`privacy_tier` vs `privacyTier`,
      `scope_id` vs `scopeId`, `repo_id` vs `repoId`): any disagreement across aliases
      adds all classified scopes AND `QUARANTINE_SCOPE` fail-closed.
    - Recursively inspects JSON `list` arrays and nested objects up to bounded depth
      (`<= 8`); undecodable UTF-8, malformed JSON, unsupported non-dict/non-list
      top-level JSON shapes, or excessive nesting depth add `QUARANTINE_SCOPE`
      fail-closed.
    - When `always_classify_top_level=True` (used for session rows), the top-level
      columns are always classified fail-closed even when empty/NULL.
    """
    scopes: set[tuple[str, str]] = set()
    pt_keys = frozenset({"privacy_tier", "privacyTier"})
    sc_keys = frozenset({"scope_id", "scopeId"})
    rp_keys = frozenset({"repo_id", "repoId"})

    def _collect_alias_values_from_pairs(
        pairs: list[tuple[str, Any]], keys: frozenset[str]
    ) -> tuple[list[str], bool]:
        values: list[str] = []
        had_bad = False
        saw_empty = False
        for k, val in pairs:
            if k not in keys:
                continue
            if val is None:
                saw_empty = True
                continue
            if isinstance(val, (_JsonObjectPairs, dict, list)):
                had_bad = True
                continue
            if isinstance(val, (bytes, bytearray, memoryview)):
                try:
                    text = bytes(val).decode("utf-8").strip()
                except UnicodeDecodeError:
                    had_bad = True
                    continue
            else:
                text = str(val).strip()
            if text != "":
                values.append(text)
            else:
                saw_empty = True
        if saw_empty and values:
            had_bad = True
        return values, had_bad

    def _inspect_pairs(pairs: list[tuple[str, Any]], *, always_classify: bool) -> None:
        pt_vals, pt_bad = _collect_alias_values_from_pairs(pairs, pt_keys)
        sc_vals, sc_bad = _collect_alias_values_from_pairs(pairs, sc_keys)
        rp_vals, rp_bad = _collect_alias_values_from_pairs(pairs, rp_keys)

        if pt_bad or sc_bad or rp_bad:
            scopes.add(QUARANTINE_SCOPE)

        has_any = bool(pt_vals or sc_vals or rp_vals)
        if not always_classify and not has_any:
            return

        pt_vals = list(dict.fromkeys(v.strip().lower() for v in pt_vals))
        sc_vals = list(dict.fromkeys(v.strip() for v in sc_vals))
        rp_vals = list(dict.fromkeys(v.strip() for v in rp_vals))

        pt_disagree = len(pt_vals) > 1
        sc_disagree = len(sc_vals) > 1
        rp_disagree = len(rp_vals) > 1

        pt_candidates: list[str | None] = list(pt_vals) if pt_vals else [None]
        sc_candidates: list[str | None] = list(sc_vals) if sc_vals else [None]
        rp_candidates: list[str | None] = list(rp_vals) if rp_vals else [None]

        if (
            len(pt_candidates) * len(sc_candidates) * len(rp_candidates)
            > _MAX_SCOPE_COMBINATIONS
        ):
            raise _ScopeBudgetExceeded()

        for pt in pt_candidates:
            for sc in sc_candidates:
                for rp in rp_candidates:
                    scopes.add(
                        classify_privacy_scope(
                            privacy_tier=pt,
                            scope_id=sc,
                            repo_id=rp,
                            channel_name=channel_name,
                            known_public_skills=known_public_skills,
                            trusted_public_repos=trusted_public_repos,
                            trusted_public_scopes=trusted_public_scopes,
                            trusted_public_channels=trusted_public_channels,
                        )
                    )

        if pt_disagree or sc_disagree or rp_disagree:
            scopes.add(QUARANTINE_SCOPE)

    def _decode_json_container(raw_container: Any) -> tuple[Any, bool, bool]:
        """Decode str/bytes JSON with duplicate-key preservation; return (node, ok, recursion_error)."""
        if isinstance(raw_container, (bytes, bytearray, memoryview)):
            raw_bytes = bytes(raw_container)
            if not raw_bytes.strip():
                return (None, True, False)
            try:
                decoded = raw_bytes.decode("utf-8").strip()
            except UnicodeDecodeError:
                return (None, False, False)
            try:
                return (json.loads(decoded, object_pairs_hook=_JsonObjectPairs), True, False)
            except RecursionError:
                return (None, False, True)
            except (ValueError, TypeError):
                return (None, False, False)
        if isinstance(raw_container, str):
            stripped = raw_container.strip()
            if not stripped:
                return (None, True, False)
            try:
                return (json.loads(stripped, object_pairs_hook=_JsonObjectPairs), True, False)
            except RecursionError:
                return (None, False, True)
            except (ValueError, TypeError):
                return (None, False, False)
        return (raw_container, True, False)

    def _inspect_encoded_container(key: str, raw_container: Any, depth: int) -> None:
        if raw_container is None:
            return
        is_strict = key in _STRICT_JSON_CONTAINER_KEYS
        is_structured = key in _STRUCTURED_JSON_CONTAINER_KEYS
        is_blob = isinstance(raw_container, (bytes, bytearray, memoryview))

        if is_strict or is_blob:
            node, ok, _ = _decode_json_container(raw_container)
            if not ok:
                scopes.add(QUARANTINE_SCOPE)
                return
            if node is None:
                # Empty string / whitespace-only bytes -> skipped; explicit JSON "null" -> quarantine
                if isinstance(raw_container, str) and raw_container.strip() == "null":
                    scopes.add(QUARANTINE_SCOPE)
                elif is_blob and bytes(raw_container).strip() == b"null":
                    scopes.add(QUARANTINE_SCOPE)
                return
            if not isinstance(node, (_JsonObjectPairs, dict, list)):
                scopes.add(QUARANTINE_SCOPE)
                return
            _inspect_container_node(node, depth)
            return

        if isinstance(raw_container, str):
            stripped = raw_container.strip()
            if not stripped:
                return
            if not (stripped.startswith("{") or stripped.startswith("[")):
                return
            node, ok, is_rec = _decode_json_container(raw_container)
            if not ok:
                if is_structured or is_rec:
                    scopes.add(QUARANTINE_SCOPE)
                return
            if isinstance(node, (_JsonObjectPairs, dict, list)):
                _inspect_container_node(node, depth)

    def _inspect_container_node(
        node: Any,
        depth: int,
        *,
        always_classify: bool = False,
    ) -> None:
        if depth > _MAX_JSON_INSPECT_DEPTH:
            scopes.add(QUARANTINE_SCOPE)
            return
        if isinstance(node, _JsonObjectPairs):
            pairs = node.pairs
        elif isinstance(node, dict):
            pairs = list(node.items())
        elif isinstance(node, list):
            for elem in node:
                if isinstance(elem, (_JsonObjectPairs, dict, list)):
                    _inspect_container_node(elem, depth + 1)
            return
        else:
            return

        _inspect_pairs(pairs, always_classify=always_classify)
        for k, v in pairs:
            if isinstance(v, (_JsonObjectPairs, dict, list)):
                _inspect_container_node(v, depth + 1)
            elif k in _STRICT_JSON_CONTAINER_KEYS and v is not None:
                _inspect_encoded_container(k, v, depth + 1)
            elif k in _SCOPE_CONTAINER_KEY_SET and isinstance(
                v, (str, bytes, bytearray, memoryview)
            ):
                _inspect_encoded_container(k, v, depth + 1)

    try:
        if raw_json is not None:
            top_node, ok, _ = _decode_json_container(raw_json)
            if not ok or not isinstance(top_node, _JsonObjectPairs):
                scopes.add(QUARANTINE_SCOPE)
                return scopes
            _inspect_container_node(top_node, 0, always_classify=always_classify_top_level)
            return scopes

        _inspect_container_node(row, 0, always_classify=always_classify_top_level)
    except _ScopeBudgetExceeded:
        return {QUARANTINE_SCOPE}
    return scopes


def inspect_routing_session_ids(
    raw_json: str | bytes | bytearray | memoryview,
    *,
    include_nested_keys: tuple[str, ...] = (),
    include_meta_payload_id: bool = False,
) -> tuple[tuple[str, ...], bool]:
    """Inspect all session routing IDs from a duplicate-preserving JSON parse.

    Walks every top-level occurrence (and specified nested object containers) of
    session routing aliases (`session_id`, `sessionId`, `session`,
    `conversation_id`, `conversationId`, `thread_id`, `threadId`) using
    `_JsonObjectPairs` so duplicate keys are never silently collapsed.
    When `include_meta_payload_id=True` and top-level `type` is `"session_meta"`,
    also inspects every `"id"` inside nested `"payload"` objects directly from
    `_JsonObjectPairs`.

    Returns `(valid_ids, has_malformed_routing)`:
    - `valid_ids`: deduplicated non-empty string routing IDs in encounter order
      (preserving exact unstripped string identity, requiring `v.strip() != ""`).
    - `has_malformed_routing`: `True` whenever JSON parsing/decoding fails or
      hits `RecursionError`, top-level is not a JSON object, or ANY occurrence
      of a routing key has an empty/blank string (`""`, `"   "`), a non-string
      value (`123`, `True`, `[]`, `{}`), `None` for `session_meta` `payload.id`,
      or `None` alongside another routing key occurrence.
    """
    if isinstance(raw_json, (bytes, bytearray, memoryview)):
        try:
            text = bytes(raw_json).decode("utf-8").strip()
        except UnicodeDecodeError:
            return ((), True)
    elif isinstance(raw_json, str):
        text = raw_json.strip()
    else:
        return ((), True)

    if not text:
        return ((), True)

    try:
        parsed = json.loads(text, object_pairs_hook=_JsonObjectPairs)
    except (ValueError, TypeError, RecursionError):
        return ((), True)

    if not isinstance(parsed, _JsonObjectPairs):
        return ((), True)

    nested_keys = frozenset(include_nested_keys)
    is_session_meta = include_meta_payload_id and any(
        k == "type" and isinstance(v, str) and v.strip().lower() == "session_meta"
        for k, v in parsed.pairs
    )
    found: list[str] = []
    has_malformed = False
    null_routing_count = 0
    total_routing_occurrences = 0

    def _collect_from_pairs(
        pairs: list[tuple[str, Any]],
        *,
        allow_nested: bool,
        include_id: bool = False,
    ) -> None:
        nonlocal has_malformed, null_routing_count, total_routing_occurrences
        for k, v in pairs:
            if k in _SESSION_ROUTING_ID_KEYS or (include_id and k == "id"):
                total_routing_occurrences += 1
                if isinstance(v, str):
                    if v.strip():
                        found.append(v)
                    else:
                        has_malformed = True
                elif v is None:
                    null_routing_count += 1
                    if include_id and k == "id":
                        has_malformed = True
                else:
                    has_malformed = True
            if allow_nested and isinstance(v, _JsonObjectPairs):
                if k in nested_keys or (is_session_meta and k == "payload"):
                    _collect_from_pairs(
                        v.pairs,
                        allow_nested=False,
                        include_id=(is_session_meta and k == "payload"),
                    )

    _collect_from_pairs(
        parsed.pairs,
        allow_nested=bool(nested_keys) or is_session_meta,
    )
    if null_routing_count > 0 and total_routing_occurrences > 1:
        has_malformed = True
    return (tuple(dict.fromkeys(found)), has_malformed)


def inspect_codex_record_boundary(
    raw_json: str | bytes | bytearray | memoryview,
) -> tuple[bool, bool, tuple[str, ...], bool]:
    """Inspect Codex JSONL record boundary using duplicate-preserving `_JsonObjectPairs`.

    Returns `(is_session_meta_boundary, has_conflicting_types, routing_ids, has_malformed_routing)`:
    - Inspects EVERY top-level `"type"` occurrence in the JSON object.
    - `is_session_meta_boundary` is `True` if ANY top-level `"type"` is `"session_meta"`
      (case-insensitive), even if a duplicate `"type": "response_item"` follows.
    - `has_conflicting_types` is `True` if multiple distinct top-level `"type"` values
      appear, or if a malformed/empty `"type"` appears alongside a valid `"type"`.
    - `routing_ids` and `has_malformed_routing` are extracted from duplicate-preserving
      `inspect_routing_session_ids(..., include_nested_keys=("payload",), include_meta_payload_id=True)`.
    """
    if isinstance(raw_json, (bytes, bytearray, memoryview)):
        try:
            text = bytes(raw_json).decode("utf-8").strip()
        except UnicodeDecodeError:
            return (False, False, (), True)
    elif isinstance(raw_json, str):
        text = raw_json.strip()
    else:
        return (False, False, (), True)

    if not text:
        return (False, False, (), True)

    try:
        parsed = json.loads(text, object_pairs_hook=_JsonObjectPairs)
    except (ValueError, TypeError, RecursionError):
        return (False, False, (), True)

    if not isinstance(parsed, _JsonObjectPairs):
        return (False, False, (), True)

    top_level_types: list[str] = []
    has_malformed_type = False
    for k, v in parsed.pairs:
        if k == "type":
            if isinstance(v, str):
                normalized = v.strip().lower()
                if normalized:
                    top_level_types.append(normalized)
                else:
                    has_malformed_type = True
            else:
                has_malformed_type = True

    is_session_meta_boundary = any(t == "session_meta" for t in top_level_types)
    has_conflicting_types = len(set(top_level_types)) > 1 or (
        has_malformed_type and bool(top_level_types)
    )
    routing_ids, has_malformed_routing = inspect_routing_session_ids(
        text,
        include_nested_keys=("payload",),
        include_meta_payload_id=True,
    )
    return (
        is_session_meta_boundary,
        has_conflicting_types,
        routing_ids,
        has_malformed_routing,
    )


def extract_all_routing_session_ids(
    raw_json: str | bytes | bytearray | memoryview,
    *,
    include_nested_keys: tuple[str, ...] = (),
    include_meta_payload_id: bool = False,
) -> tuple[str, ...]:
    """Extract all non-empty session routing IDs from duplicate-preserving JSON parse.

    Backwards-compatible wrapper over `inspect_routing_session_ids(...)[0]`.
    """
    valid_ids, _ = inspect_routing_session_ids(
        raw_json,
        include_nested_keys=include_nested_keys,
        include_meta_payload_id=include_meta_payload_id,
    )
    return valid_ids


def select_routing_session_id(*candidates: Any, default: str) -> str:
    """Return the first non-blank session ID preserving exact unstripped string identity."""
    for candidate in candidates:
        if isinstance(candidate, str):
            if candidate.strip():
                return candidate
        elif candidate is not None:
            text = str(candidate)
            if text.strip():
                return text
    return default


def quarantine_conflicting_exposures(
    skill_exposures: Sequence[SkillExposureRecord],
    quarantined_session_ids: frozenset[str] | set[str],
) -> list[SkillExposureRecord]:
    """Force all skill exposures belonging to quarantined sessions to ('work', 'work_quarantine')."""
    if not quarantined_session_ids:
        return list(skill_exposures)
    result: list[SkillExposureRecord] = []
    for exp in skill_exposures:
        if exp.external_session_id in quarantined_session_ids and (
            exp.privacy_tier != "work" or exp.scope_id != "work_quarantine"
        ):
            exp = replace(
                exp,
                privacy_tier="work",
                scope_id="work_quarantine",
            )
        result.append(exp)
    return result


def extract_skill_exposures_from_text(
    text: str,
    *,
    event: Any = None,
) -> list[tuple[str, str, str]]:
    """Extract deduplicated `(skill_slug, exposure_kind, artifact_rel_path)` from text."""
    seen: set[tuple[str, str, str]] = set()
    results: list[tuple[str, str, str]] = []
    if text:
        for match in _SKILL_PATH_RE.finditer(text):
            slug = match.group(1).strip()
            rel_path = match.group(2).strip().rstrip(".,;:\"')]} ")
            if not slug or not rel_path:
                continue
            if rel_path == "SKILL.md":
                kind = "skill_md"
            elif rel_path.startswith("references/"):
                kind = "reference"
            elif rel_path.startswith("scripts/"):
                kind = "script"
            else:
                continue
            item = (slug, kind, rel_path)
            if item not in seen:
                seen.add(item)
                results.append(item)
    invoked_slug = extract_structured_skill_invocation(event)
    if invoked_slug:
        item = (invoked_slug, "skill_md", "SKILL.md")
        if item not in seen:
            results.append(item)
    return results


_EXPOSURE_EVIDENCE_KINDS = frozenset(
    {"text_mention", "doc_read", "skill_invocation", "script_execution"}
)
_VERIFIED_EXECUTION_KINDS = frozenset({"skill_invocation", "script_execution"})
_SKILL_SLUG_RE = re.compile(r"\A[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")


def _event_mappings(event: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(event, dict):
        return ()
    mappings = [event]
    for key in ("data", "payload", "message"):
        nested = event.get(key)
        if isinstance(nested, dict):
            mappings.append(nested)
    return tuple(mappings)


def extract_structured_skill_invocation(event: Any) -> str | None:
    """Return a skill slug only for a structured skill-invocation event."""
    root_type = (
        str(
            event.get("type")
            or event.get("eventType")
            or event.get("event_type")
            or event.get("event")
            or ""
        ).lower().replace("-", "_")
        if isinstance(event, dict)
        else ""
    )
    for item in _event_mappings(event):
        event_type = str(
            item.get("type")
            or item.get("eventType")
            or item.get("event_type")
            or item.get("event")
            or root_type
        ).lower().replace("-", "_")
        if "skill" in event_type and any(
            token in event_type for token in ("invok", "call")
        ):
            candidate = item.get("skill_name") or item.get("skillName") or item.get("name")
            skill_value = item.get("skill")
            if candidate is None and isinstance(skill_value, str):
                candidate = skill_value
            elif candidate is None and isinstance(skill_value, dict):
                candidate = skill_value.get("slug") or skill_value.get("name")
            if isinstance(candidate, str) and _SKILL_SLUG_RE.fullmatch(candidate.strip()):
                return candidate.strip()

        data = item.get("data") if isinstance(item.get("data"), dict) else item
        tool_name = str(
            data.get("toolName")
            or data.get("tool_name")
            or data.get("name")
            or item.get("toolName")
            or item.get("tool_name")
            or item.get("name")
            or ""
        ).strip().lower()
        if tool_name != "skill":
            continue
        arguments = (
            data.get("arguments")
            or data.get("arguments_json")
            or data.get("input")
            or data.get("args")
            or item.get("arguments")
            or item.get("arguments_json")
            or item.get("input")
            or {}
        )
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                continue
        if not isinstance(arguments, dict):
            continue
        candidate = arguments.get("skill") or arguments.get("name")
        if isinstance(candidate, dict):
            candidate = candidate.get("slug") or candidate.get("name")
        if isinstance(candidate, str) and _SKILL_SLUG_RE.fullmatch(candidate.strip()):
            return candidate.strip()
    return None


def classify_exposure_evidence(
    event: Any,
    *,
    skill_slug: str,
    artifact_rel_path: str | None = None,
) -> str:
    """Classify a discovered skill path by structured event evidence, never by prose alone."""
    invoked_slug = extract_structured_skill_invocation(event)
    if invoked_slug == skill_slug:
        return "skill_invocation"

    for item in _event_mappings(event):
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        tool_name = str(
            data.get("toolName")
            or data.get("tool_name")
            or item.get("toolName")
            or item.get("tool_name")
            or ""
        ).lower()
        arguments = (
            data.get("arguments")
            or data.get("arguments_json")
            or data.get("input")
            or data.get("args")
            or item.get("arguments")
            or item.get("arguments_json")
            or item.get("input")
            or {}
        )
        if isinstance(arguments, str):
            try:
                parsed_arguments = json.loads(arguments)
                arguments = parsed_arguments if isinstance(parsed_arguments, dict) else {}
            except json.JSONDecodeError:
                arguments = {"command": arguments}
        if not isinstance(arguments, dict):
            continue
        target = str(
            arguments.get("file_path")
            or arguments.get("path")
            or arguments.get("target")
            or arguments.get("file")
            or data.get("target_artifact")
            or ""
        ).replace("\\", "/")
        relative = str(artifact_rel_path or "").replace("\\", "/")
        target_matches = bool(
            target
            and f"skills/{skill_slug}/" in target
            and (
                not relative
                or relative in target
                or target.endswith(f"/skills/{skill_slug}/{relative}")
            )
        )
        if tool_name in {"read", "read_file", "view", "cat", "get_file"} and target_matches:
            return "doc_read"

        command = arguments.get("command")
        if isinstance(command, str):
            command = command.replace("\\", "/")
            execution_event = str(
                item.get("type")
                or item.get("eventType")
                or item.get("event_type")
                or item.get("event")
                or data.get("type")
                or ""
            ).lower()
            has_execution_result = any(
                key in data or key in item
                for key in ("exitCode", "exit_code", "success", "isError", "is_error")
            )
            target_is_script = (
                f"skills/{skill_slug}/scripts/" in command
                and (not relative or relative in command)
            )
            is_execution_tool = tool_name in {"bash", "shell", "terminal", "exec", "execute"}
            is_execution_event = (
                "tool.execution" in execution_event
                or execution_event in {"tool_call", "function_call", "function_call_output"}
                or has_execution_result
            )
            if target_is_script and is_execution_tool and is_execution_event:
                return "script_execution"
    return "text_mention"


def tool_event_attribution_metadata(
    event: Any,
    *,
    tool_name: str,
    command_text: str | None = None,
) -> dict[str, Any]:
    """Extract lifecycle and execution-boundary metadata from structured tool payloads."""
    metadata: dict[str, Any] = {
        "parent_call_id": None,
        "execution_scope": None,
        "target_artifact": None,
        "failure_category": None,
        "lifecycle_phase": None,
    }
    if not isinstance(event, dict):
        return metadata
    event_type = str(
        event.get("type")
        or event.get("eventType")
        or event.get("event_type")
        or event.get("event")
        or ""
    ).lower()
    if event_type in {
        "tool.execution_start",
        "tool_call_start",
        "tool_call",
        "function_call",
        "custom_tool_call",
    }:
        metadata["lifecycle_phase"] = "start"
    elif event_type in {
        "tool.execution_complete",
        "tool_call_end",
        "tool_result",
        "function_call_output",
        "custom_tool_call_output",
    }:
        metadata["lifecycle_phase"] = "end"

    for item in _event_mappings(event):
        for key in ("parent_call_id", "parentCallId", "parentToolCallId", "parent_id"):
            value = item.get(key)
            if value is not None and str(value).strip():
                metadata["parent_call_id"] = str(value)
                break
        if metadata["parent_call_id"]:
            break
    for item in _event_mappings(event):
        for key in ("execution_scope", "executionScope", "tool_scope"):
            value = item.get(key)
            if value is not None and str(value).strip():
                metadata["execution_scope"] = str(value)
                break
        if metadata["execution_scope"]:
            break

    command = command_text or ""
    for item in _event_mappings(event):
        data = item.get("data") if isinstance(item.get("data"), dict) else item
        arguments = (
            data.get("arguments")
            or data.get("arguments_json")
            or data.get("input")
            or data.get("args")
            or item.get("arguments")
            or item.get("arguments_json")
            or item.get("input")
        )
        if isinstance(arguments, str):
            try:
                parsed_arguments = json.loads(arguments)
                arguments = parsed_arguments if isinstance(parsed_arguments, dict) else {}
            except json.JSONDecodeError:
                arguments = {"command": arguments}
        if not isinstance(arguments, dict):
            arguments = {}
        if not command and isinstance(arguments.get("command"), str):
            command = arguments["command"]
        explicit_target = (
            arguments.get("file_path")
            or arguments.get("path")
            or arguments.get("target")
            or arguments.get("file")
            or data.get("target_artifact")
            or item.get("target_artifact")
        )
        if explicit_target and not metadata["target_artifact"]:
            metadata["target_artifact"] = str(explicit_target).replace("\\", "/")
        for key in ("failure_category", "failureCategory", "error_type", "errorType"):
            value = data.get(key) or item.get(key)
            if value is not None and str(value).strip():
                metadata["failure_category"] = str(value)
                break
        if metadata["failure_category"]:
            continue
        error = data.get("error") or item.get("error")
        if isinstance(error, dict):
            category = error.get("type") or error.get("category") or error.get("code")
            if category is not None and str(category).strip():
                metadata["failure_category"] = str(category)

    if not metadata["target_artifact"] and command:
        command = command.replace("\\", "/")
        match = _SKILL_PATH_RE.search(command)
        if match:
            metadata["target_artifact"] = f"skills/{match.group(1)}/{match.group(2)}"
    return metadata


def categorize_tool_command(tool_name: str, command_text: str | None = None) -> str:
    """Map raw tool name / command into a normalized command_category."""
    name = (tool_name or "").strip().lower()
    if name in {"read", "read_file", "view", "cat", "get_file"}:
        return "read"
    if name in {"edit", "write", "write_file", "apply_patch", "patch", "replace"}:
        return "edit"
    if name in {"grep", "search", "find", "glob", "ls", "list_dir"}:
        return "search"
    if name in {"bash", "shell", "exec", "run_command", "terminal", "powershell"}:
        cmd = (command_text or "").strip().lower()
        if any(tok in cmd for tok in ("pytest", "unittest", "swift test", "cargo test", "npm test")):
            return "test"
        if cmd.startswith("git ") or " git " in cmd:
            return "git"
        return "shell"
    if name.startswith("mcp_") or "mcp" in name:
        return "mcp"
    return "other"


def next_generation_token(prev_token: str | None) -> str:
    if not prev_token:
        return "gen-1"
    match = _GEN_TOKEN_RE.match(prev_token.strip())
    if match:
        return f"gen-{int(match.group(1)) + 1}"
    return f"{prev_token.strip()}-next"


_next_generation_token = next_generation_token


# ---------------------------------------------------------------------------
# Pure Value Records (aligned 1:1 with rsi/warehouse/schema.sql)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceGenerationRecord:
    device_id: str
    source_kind: str
    agent_host: str | None
    source_natural_key: str
    first_line_sha256: str
    file_inode_token: str
    generation_token: str
    pointer_uri: str
    last_known_size_bytes: int
    first_seen_utc_ms: int
    retention_status: str = "available"
    generation_id: int | None = None


@dataclass(frozen=True)
class IngestWatermarkRecord:
    device_id: str
    source_kind: str
    source_natural_key: str
    watermark_byte_offset: int
    consumed_prefix_sha256: str | None
    file_mtime_epoch_ms: int
    collection_status: str
    updated_at_utc_ms: int
    current_generation_id: int | None = None


@dataclass(frozen=True)
class IncrementalReadResult:
    status: Literal["ok", "rotated", "missing", "permission_denied", "empty"]
    rotated: bool
    rotation_reason: str | None
    file_inode_token: str
    first_line_sha256: str
    file_size_bytes: int
    file_mtime_epoch_ms: int
    read_start_offset: int
    new_watermark_offset: int
    new_consumed_prefix_sha256: str | None
    generation_token: str
    chunks: tuple[tuple[int, int, bytes], ...]
    raw_new_bytes: bytes
    all_chunks: tuple[tuple[int, int, bytes], ...] = ()


@dataclass(frozen=True)
class SessionRecord:
    device_id: str
    agent_host: str
    external_session_id: str
    repo_id: str | None
    privacy_tier: str
    scope_id: str
    harness_type: str
    model_id: str
    provider_family: str
    reasoning_level: str
    started_at_utc_ms: int
    ended_at_utc_ms: int | None
    ingested_at_utc_ms: int
    event_date_cst: str
    is_bare_chat: int
    topic_cluster: str | None
    turn_count: int
    total_input_tokens: int
    total_output_tokens: int
    byte_offset_start: int
    byte_offset_end: int
    excerpt_sha256: str
    span_truncated: int = 0


@dataclass(frozen=True)
class ToolEventRecord:
    device_id: str
    agent_host: str
    external_session_id: str
    tool_call_natural_id: str
    occurred_at_utc_ms: int
    ingested_at_utc_ms: int
    event_date_cst: str
    tool_name: str
    command_category: str | None
    is_error: int
    is_retry_loop: int
    exit_code: int | None
    duration_ms: int | None
    byte_offset_start: int
    byte_offset_end: int
    excerpt_sha256: str
    parent_call_id: str | None = None
    execution_scope: str | None = None
    target_artifact: str | None = None
    failure_category: str | None = None
    attribution_relation: str | None = None
    attributed_skill_slug: str | None = None
    attribution_reason: str | None = None
    attribution_version: str = "v1"
    lifecycle_phase: str | None = None


@dataclass(frozen=True)
class SkillExposureRecord:
    device_id: str
    agent_host: str
    external_session_id: str
    exposure_natural_id: str
    skill_slug: str
    privacy_tier: str
    scope_id: str
    version_resolution_status: str
    rule_id: str | None
    exposure_kind: str
    artifact_rel_path: str | None
    occurred_at_utc_ms: int
    ingested_at_utc_ms: int
    event_date_cst: str
    post_exposure_errors: int
    edit_churn_lines: int
    exposure_tokens: int
    byte_offset_start: int
    byte_offset_end: int
    excerpt_sha256: str
    exposure_evidence_kind: str = "text_mention"
    attribution_version: str = "v1"
    attribution_status: str = "unverified"
    attributable_error_count: int = 0
    unconfirmed_error_count: int = 0
    tool_call_natural_id: str | None = None
    execution_start_utc_ms: int | None = None
    execution_end_utc_ms: int | None = None


@dataclass(frozen=True)
class InfoFlowEventRecord:
    device_id: str
    channel_name: str
    flow_event_natural_id: str
    anomaly_kind: str
    severity: str
    privacy_tier: str
    scope_id: str
    rule_id: str | None
    occurred_at_utc_ms: int
    ingested_at_utc_ms: int
    event_date_cst: str
    byte_offset_start: int
    byte_offset_end: int
    excerpt_sha256: str
    source_alias: str | None = None


@dataclass(frozen=True)
class JevObservationRecord:
    device_id: str
    jev_request_id: str
    question_id: str
    source_name: str
    skill_slug: str
    privacy_tier: str
    scope_id: str
    jev_fingerprint_sha256: str
    question_type: str
    result_label: str | None
    confidence: float | None
    margin: float | None
    jev_band: str
    owner_review_status: str
    owner_override_label: str | None
    owner_agreed: int | None
    owner_reviewed_at_utc_ms: int | None
    latency_ms: int
    occurred_at_utc_ms: int
    ingested_at_utc_ms: int
    event_date_cst: str
    source_question_key: str | None = None


@dataclass(frozen=True)
class CollectorOutput:
    source_kind: str
    agent_host: str | None
    generation: SourceGenerationRecord
    watermark: IngestWatermarkRecord
    sessions: tuple[SessionRecord, ...] = ()
    tool_events: tuple[ToolEventRecord, ...] = ()
    skill_exposures: tuple[SkillExposureRecord, ...] = ()
    info_flow_events: tuple[InfoFlowEventRecord, ...] = ()
    jev_observations: tuple[JevObservationRecord, ...] = ()
    rotated: bool = False
    rotation_reason: str | None = None


class SourceCollector(Protocol):
    """Multi-Adapter Seam for incremental telemetry normalization."""

    source_kind: str
    agent_host: str | None

    def collect(
        self,
        source_path: Path,
        *,
        device_id: str,
        prev_generation: SourceGenerationRecord | None = None,
        prev_watermark: IngestWatermarkRecord | None = None,
        now_utc_ms: int | None = None,
        logical_source_key: str | None = None,
    ) -> CollectorOutput: ...


# ---------------------------------------------------------------------------
# Single-FD Atomic Incremental Reader (Blueprint Section 4.1)
# ---------------------------------------------------------------------------


def _stream_hash_prefix(fh: Any, target_bytes: int, already_read: bytes) -> hashlib._Hash:
    """Compute streaming SHA-256 over `[0, target_bytes)` on the already-open FD."""
    hasher = hashlib.sha256()
    if target_bytes <= 0:
        return hasher
    if len(already_read) >= target_bytes:
        hasher.update(already_read[:target_bytes])
        fh.seek(target_bytes)
        return hasher
    hasher.update(already_read)
    remaining = target_bytes - len(already_read)
    while remaining > 0:
        chunk = fh.read(min(65536, remaining))
        if not chunk:
            break
        hasher.update(chunk)
        remaining -= len(chunk)
    return hasher


def read_incremental_file(
    path: Path,
    prev_generation: SourceGenerationRecord | None = None,
    prev_watermark: IngestWatermarkRecord | None = None,
    *,
    include_full_lines_on_delta: bool = False,
) -> IncrementalReadResult:
    """Atomically validate continuity and read new lines using a SINGLE open() FD.

    Enforces Blueprint Section 4.1:
    1. Only ONE `open(path, "rb")` call; metadata comes from `os.fstat(fh.fileno())`.
    2. Same-generation append requires ALL four invariants:
       (a) `file_inode_token` unchanged (`st_dev:st_ino`),
       (b) `first_line_sha256` unchanged (exact SHA-256 of first complete `\\n`-terminated line),
       (c) `st_size >= max(watermark_byte_offset, last_known_size_bytes)`,
       (d) full consumed prefix `[0, watermark_byte_offset)` SHA-256 matches
           `consumed_prefix_sha256` (when `watermark_byte_offset == 0`, `None` or
           `EMPTY_SHA256` is accepted).
    3. Any unterminated trailing EOF fragment (no `\\n`) is retained unread: watermark
       and consumed-prefix hash advance ONLY through complete `\\n`-terminated records.
    4. Any violation (rotation, truncation, mid-file rewrite) triggers a new
       generation and re-reads cleanly from offset 0 on the SAME open FD.
    5. When `include_full_lines_on_delta=True` and new complete lines arrive,
       `all_chunks` contains all complete lines `[0, new_watermark_offset)` read
       from the SAME open FD for coherent session reconstruction.
    """
    try:
        fh = open(path, "rb")
    except FileNotFoundError:
        return IncrementalReadResult(
            status="missing",
            rotated=False,
            rotation_reason="file_missing",
            file_inode_token=prev_generation.file_inode_token if prev_generation else "inode-missing",
            first_line_sha256=prev_generation.first_line_sha256 if prev_generation else EMPTY_SHA256,
            file_size_bytes=prev_generation.last_known_size_bytes if prev_generation else 0,
            file_mtime_epoch_ms=prev_watermark.file_mtime_epoch_ms if prev_watermark else 0,
            read_start_offset=0,
            new_watermark_offset=prev_watermark.watermark_byte_offset if prev_watermark else 0,
            new_consumed_prefix_sha256=prev_watermark.consumed_prefix_sha256 if prev_watermark else None,
            generation_token=prev_generation.generation_token if prev_generation else "gen-1",
            chunks=(),
            raw_new_bytes=b"",
            all_chunks=(),
        )
    except PermissionError:
        return IncrementalReadResult(
            status="permission_denied",
            rotated=False,
            rotation_reason="permission_denied",
            file_inode_token=prev_generation.file_inode_token if prev_generation else "inode-denied",
            first_line_sha256=prev_generation.first_line_sha256 if prev_generation else EMPTY_SHA256,
            file_size_bytes=prev_generation.last_known_size_bytes if prev_generation else 0,
            file_mtime_epoch_ms=prev_watermark.file_mtime_epoch_ms if prev_watermark else 0,
            read_start_offset=0,
            new_watermark_offset=prev_watermark.watermark_byte_offset if prev_watermark else 0,
            new_consumed_prefix_sha256=prev_watermark.consumed_prefix_sha256 if prev_watermark else None,
            generation_token=prev_generation.generation_token if prev_generation else "gen-1",
            chunks=(),
            raw_new_bytes=b"",
            all_chunks=(),
        )

    with fh:
        st = os.fstat(fh.fileno())
        inode_token = f"{st.st_dev}:{st.st_ino}"
        file_size = int(st.st_size)
        file_mtime_ms = int(st.st_mtime_ns // 1_000_000)

        first_line_bytes = fh.readline()
        has_complete_first_line = first_line_bytes.endswith(b"\n")
        first_line_hash = sha256_bytes(first_line_bytes) if has_complete_first_line else EMPTY_SHA256

        rotated = False
        rotation_reason: str | None = None
        read_start_offset = 0
        generation_token = "gen-1"
        prefix_hasher = hashlib.sha256()

        if prev_generation is not None and prev_generation.retention_status != "available":
            rotated = True
            rotation_reason = "prior_generation_retired"
            generation_token = next_generation_token(prev_generation.generation_token)
            read_start_offset = 0
            prefix_hasher = hashlib.sha256()
            fh.seek(0)
        elif prev_generation is not None and prev_watermark is not None:
            wm_offset = int(prev_watermark.watermark_byte_offset)
            min_size = max(wm_offset, int(prev_generation.last_known_size_bytes))

            if inode_token != prev_generation.file_inode_token:
                rotated = True
                rotation_reason = "inode_changed"
            elif (
                prev_generation.first_line_sha256 != EMPTY_SHA256
                and first_line_hash != prev_generation.first_line_sha256
            ):
                rotated = True
                rotation_reason = "first_line_changed"
            elif file_size < min_size:
                rotated = True
                rotation_reason = "size_shrunk"
            elif wm_offset == 0:
                prev_prefix = prev_watermark.consumed_prefix_sha256
                if prev_prefix is not None and prev_prefix != EMPTY_SHA256:
                    rotated = True
                    rotation_reason = "zero_watermark_prefix_mismatch"
                else:
                    read_start_offset = 0
                    generation_token = prev_generation.generation_token
                    fh.seek(0)
            else:
                prev_prefix = prev_watermark.consumed_prefix_sha256
                if prev_prefix is None:
                    rotated = True
                    rotation_reason = "missing_consumed_prefix_sha256"
                else:
                    prefix_hasher = _stream_hash_prefix(fh, wm_offset, first_line_bytes)
                    if prefix_hasher.hexdigest() != prev_prefix:
                        rotated = True
                        rotation_reason = "prefix_sha256_mismatch"
                    else:
                        read_start_offset = wm_offset
                        generation_token = prev_generation.generation_token

            if rotated:
                generation_token = next_generation_token(prev_generation.generation_token)
                read_start_offset = 0
                prefix_hasher = hashlib.sha256()
                fh.seek(0)
        else:
            fh.seek(0)

        if file_size == 0 or not has_complete_first_line:
            provisional_token = (
                generation_token
                if rotated
                else (prev_generation.generation_token if prev_generation is not None else "gen-1")
            )
            return IncrementalReadResult(
                status="empty",
                rotated=rotated,
                rotation_reason=rotation_reason,
                file_inode_token=inode_token,
                first_line_sha256=first_line_hash,
                file_size_bytes=file_size,
                file_mtime_epoch_ms=file_mtime_ms,
                read_start_offset=0,
                new_watermark_offset=0,
                new_consumed_prefix_sha256=None,
                generation_token=provisional_token,
                chunks=(),
                raw_new_bytes=b"",
                all_chunks=(),
            )

        def _split_complete_lines(buf: bytes) -> list[tuple[int, int, bytes]]:
            out_lines: list[tuple[int, int, bytes]] = []
            c_pos = 0
            while c_pos < len(buf):
                nl_idx = buf.find(b"\n", c_pos)
                if nl_idx < 0:
                    break
                c_end = nl_idx + 1
                out_lines.append((c_pos, c_end, buf[c_pos:c_end]))
                c_pos = c_end
            return out_lines

        def _read_single_coherent_buffer() -> tuple[bytes, bytes]:
            raw_b = b""
            coh_b = b""
            for _attempt in range(2):
                # Flush any stale BufferedReader userspace cache before reading from 0.
                fh.seek(0, os.SEEK_END)
                fh.seek(0)
                raw_b = fh.read()
                last_nl = raw_b.rfind(b"\n")
                coh_b = raw_b[: last_nl + 1] if last_nl >= 0 else b""
                if coh_b:
                    break
            return (raw_b, coh_b)

        chunks: list[tuple[int, int, bytes]] = []
        raw_parts: list[bytes] = []
        all_chunks: tuple[tuple[int, int, bytes], ...] = ()

        if read_start_offset == 0:
            # Read once from byte 0 into ONE coherent buffer so first_line_sha256,
            # new_watermark_offset, new_consumed_prefix_sha256, chunks, and all_chunks
            # are guaranteed to come from the exact same file bytes.
            raw_buf, coherent_bytes = _read_single_coherent_buffer()
            file_size = len(raw_buf)
            if not coherent_bytes:
                if prev_generation is not None:
                    rotated = True
                    rotation_reason = "concurrent_in_place_rewrite"
                    generation_token = next_generation_token(prev_generation.generation_token)
                return IncrementalReadResult(
                    status="empty",
                    rotated=rotated,
                    rotation_reason=rotation_reason,
                    file_inode_token=inode_token,
                    first_line_sha256=EMPTY_SHA256,
                    file_size_bytes=file_size,
                    file_mtime_epoch_ms=file_mtime_ms,
                    read_start_offset=0,
                    new_watermark_offset=0,
                    new_consumed_prefix_sha256=None,
                    generation_token=generation_token,
                    chunks=(),
                    raw_new_bytes=b"",
                    all_chunks=(),
                )

            coherent_list = _split_complete_lines(coherent_bytes)
            buf_first_line_hash = sha256_bytes(coherent_list[0][2])
            if buf_first_line_hash != first_line_hash:
                if prev_generation is not None:
                    rotated = True
                    rotation_reason = "concurrent_in_place_rewrite"
                    generation_token = next_generation_token(prev_generation.generation_token)
                first_line_hash = buf_first_line_hash

            new_watermark_offset = len(coherent_bytes)
            new_prefix_sha256 = sha256_bytes(coherent_bytes)
            chunks = coherent_list
            raw_parts = [coherent_bytes]
            all_chunks = tuple(coherent_list)
        else:
            cursor = read_start_offset
            while True:
                line = fh.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    # Unterminated trailing EOF fragment: retain unread for next poll.
                    break
                end = cursor + len(line)
                chunks.append((cursor, end, line))
                raw_parts.append(line)
                prefix_hasher.update(line)
                cursor = end

            new_watermark_offset = cursor
            new_prefix_sha256 = prefix_hasher.hexdigest() if new_watermark_offset > 0 else None

            if chunks and include_full_lines_on_delta:
                fh.seek(0)
                full_list: list[tuple[int, int, bytes]] = []
                reread_hasher = hashlib.sha256()
                pos = 0
                while pos < new_watermark_offset:
                    line = fh.readline()
                    if not line or not line.endswith(b"\n"):
                        break
                    end_pos = pos + len(line)
                    if end_pos > new_watermark_offset:
                        break
                    full_list.append((pos, end_pos, line))
                    reread_hasher.update(line)
                    pos = end_pos

                if (
                    pos == new_watermark_offset
                    and reread_hasher.hexdigest() == new_prefix_sha256
                    and bool(full_list)
                    and sha256_bytes(full_list[0][2]) == first_line_hash
                ):
                    all_chunks = tuple(full_list)
                else:
                    # Concurrent in-place rewrite detected between pass 1 and pass 2.
                    # Re-read from byte 0 on the SAME open FD into ONE single bytes
                    # buffer (up to 2 attempts) so watermark, consumed-prefix SHA-256,
                    # first_line_sha256, chunks, and all_chunks are mathematically
                    # guaranteed to come from the exact same bytes.
                    raw_buf, coherent_bytes = _read_single_coherent_buffer()

                    rotated = True
                    rotation_reason = "concurrent_in_place_rewrite"
                    generation_token = (
                        next_generation_token(prev_generation.generation_token)
                        if prev_generation is not None
                        else "gen-1"
                    )
                    read_start_offset = 0
                    file_size = len(raw_buf)

                    if not coherent_bytes:
                        return IncrementalReadResult(
                            status="empty",
                            rotated=True,
                            rotation_reason=rotation_reason,
                            file_inode_token=inode_token,
                            first_line_sha256=EMPTY_SHA256,
                            file_size_bytes=file_size,
                            file_mtime_epoch_ms=file_mtime_ms,
                            read_start_offset=0,
                            new_watermark_offset=0,
                            new_consumed_prefix_sha256=None,
                            generation_token=generation_token,
                            chunks=(),
                            raw_new_bytes=b"",
                            all_chunks=(),
                        )

                    coherent_list = _split_complete_lines(coherent_bytes)
                    first_line_hash = sha256_bytes(coherent_list[0][2])
                    new_watermark_offset = len(coherent_bytes)
                    new_prefix_sha256 = sha256_bytes(coherent_bytes)
                    chunks = coherent_list
                    raw_parts = [coherent_bytes]
                    all_chunks = tuple(coherent_list)

        return IncrementalReadResult(
            status="rotated" if rotated else "ok",
            rotated=rotated,
            rotation_reason=rotation_reason,
            file_inode_token=inode_token,
            first_line_sha256=first_line_hash,
            file_size_bytes=file_size,
            file_mtime_epoch_ms=file_mtime_ms,
            read_start_offset=read_start_offset,
            new_watermark_offset=new_watermark_offset,
            new_consumed_prefix_sha256=new_prefix_sha256,
            generation_token=generation_token,
            chunks=tuple(chunks),
            raw_new_bytes=b"".join(raw_parts),
            all_chunks=all_chunks,
        )


def build_logical_source_key(
    source_kind: str,
    source_path: Path,
    *,
    logical_source_key: str | None = None,
) -> str:
    """Return an opaque, collision-resistant logical source ID (`src-<24 hex>`).

    Never embeds raw filenames, host paths, emails, UUIDs, or user identifiers.
    """
    seed = (
        f"{source_kind}:{logical_source_key}"
        if logical_source_key is not None
        else f"{source_kind}:{source_path.resolve().as_posix()}"
    )
    return f"src-{sha256_text(seed)[:24]}"


def build_logical_pointer_uri(
    device_id: str,
    source_kind: str,
    source_natural_key: str,
    *,
    kind: Literal["source", "sqlite_row"] = "source",
) -> str:
    """Return a Zero-PII logical pointer URI (never an absolute local host path or raw basename).

    - `kind="source"` (default): `rsi-source://{device_id}/{source_kind}/{source_natural_key}`
    - `kind="sqlite_row"`: `rsi-source://{device_id}/{source_kind}/sqlite-row-{digest[:24]}`
      distinguishing canonical SQLite row artifacts from raw file byte ranges.
    """
    validate_device_id(device_id)
    if kind == "sqlite_row":
        digest = sha256_text(f"sqlite-row:{source_kind}:{source_natural_key}")[:24]
        return f"rsi-source://{device_id}/{source_kind}/sqlite-row-{digest}"
    return f"rsi-source://{device_id}/{source_kind}/{source_natural_key}"


def build_sqlite_status_output(
    *,
    device_id: str,
    source_kind: str,
    agent_host: str | None,
    natural_key: str,
    pointer_uri: str,
    status: Literal["missing", "permission_denied"],
    prev_generation: SourceGenerationRecord | None,
    prev_watermark: IngestWatermarkRecord | None,
    ingested_at: int,
) -> CollectorOutput:
    """Construct a status-only `CollectorOutput` for missing/unreadable SQLite sources.

    Preserves `prev_generation` metadata (`retention_status`, `generation_id`,
    `generation_token`, `first_seen_utc_ms`, `last_known_size_bytes`) without reviving.
    """
    default_inode = "inode-missing" if status == "missing" else "inode-denied"
    generation = SourceGenerationRecord(
        device_id=device_id,
        source_kind=source_kind,
        agent_host=agent_host,
        source_natural_key=natural_key,
        first_line_sha256=prev_generation.first_line_sha256 if prev_generation else EMPTY_SHA256,
        file_inode_token=prev_generation.file_inode_token if prev_generation else default_inode,
        generation_token=prev_generation.generation_token if prev_generation else "gen-1",
        pointer_uri=pointer_uri,
        last_known_size_bytes=prev_generation.last_known_size_bytes if prev_generation else 0,
        first_seen_utc_ms=prev_generation.first_seen_utc_ms if prev_generation else ingested_at,
        retention_status=prev_generation.retention_status if prev_generation else "missing",
        generation_id=prev_generation.generation_id if prev_generation else None,
    )
    watermark = IngestWatermarkRecord(
        device_id=device_id,
        source_kind=source_kind,
        source_natural_key=natural_key,
        watermark_byte_offset=prev_watermark.watermark_byte_offset if prev_watermark else 0,
        consumed_prefix_sha256=prev_watermark.consumed_prefix_sha256 if prev_watermark else None,
        file_mtime_epoch_ms=prev_watermark.file_mtime_epoch_ms if prev_watermark else 0,
        collection_status=status,
        updated_at_utc_ms=ingested_at,
        current_generation_id=prev_generation.generation_id if prev_generation else None,
    )
    return CollectorOutput(
        source_kind=source_kind,
        agent_host=agent_host,
        generation=generation,
        watermark=watermark,
    )


def build_generation_and_watermark(
    *,
    device_id: str,
    source_kind: str,
    agent_host: str | None,
    source_path: Path,
    read_result: IncrementalReadResult,
    prev_generation: SourceGenerationRecord | None,
    now_utc_ms: int,
    logical_source_key: str | None = None,
) -> tuple[SourceGenerationRecord, IngestWatermarkRecord]:
    """Construct immutable generation & mutable watermark records from a single-FD read."""
    validate_device_id(device_id)
    natural_key = build_logical_source_key(
        source_kind, source_path, logical_source_key=logical_source_key
    )
    pointer_uri = build_logical_pointer_uri(device_id, source_kind, natural_key)

    is_missing_or_denied = read_result.status in ("missing", "permission_denied")
    is_empty_or_partial = read_result.status == "empty"
    prev_retired = (
        prev_generation is not None and prev_generation.retention_status != "available"
    )
    effective_rotated = (not is_missing_or_denied) and (read_result.rotated or prev_retired)

    if is_missing_or_denied:
        if prev_generation is not None:
            first_seen = prev_generation.first_seen_utc_ms
            last_known_size = prev_generation.last_known_size_bytes
            gen_id = prev_generation.generation_id
            gen_token = prev_generation.generation_token
            retention_status = prev_generation.retention_status
        else:
            first_seen = now_utc_ms
            last_known_size = read_result.file_size_bytes
            gen_id = None
            gen_token = "gen-1"
            retention_status = "missing"
    elif (
        prev_generation is not None
        and not effective_rotated
        and not is_empty_or_partial
    ):
        first_seen = prev_generation.first_seen_utc_ms
        last_known_size = max(prev_generation.last_known_size_bytes, read_result.file_size_bytes)
        gen_id = prev_generation.generation_id
        gen_token = read_result.generation_token
        retention_status = "available"
    else:
        if prev_generation is not None and not effective_rotated and is_empty_or_partial:
            first_seen = prev_generation.first_seen_utc_ms
            last_known_size = max(prev_generation.last_known_size_bytes, read_result.file_size_bytes)
        else:
            first_seen = now_utc_ms
            last_known_size = read_result.file_size_bytes
        gen_id = None
        gen_token = read_result.generation_token
        if (
            prev_retired
            and prev_generation is not None
            and not read_result.rotated
            and gen_token == prev_generation.generation_token
        ):
            gen_token = next_generation_token(prev_generation.generation_token)
        retention_status = "available"

    generation = SourceGenerationRecord(
        device_id=device_id,
        source_kind=source_kind,
        agent_host=agent_host,
        source_natural_key=natural_key,
        first_line_sha256=read_result.first_line_sha256,
        file_inode_token=read_result.file_inode_token,
        generation_token=gen_token,
        pointer_uri=pointer_uri,
        last_known_size_bytes=last_known_size,
        first_seen_utc_ms=first_seen,
        retention_status=retention_status,
        generation_id=gen_id,
    )

    collection_status = "ok"
    if read_result.status == "missing":
        collection_status = "missing"
    elif read_result.status == "permission_denied":
        collection_status = "permission_denied"
    elif is_empty_or_partial:
        collection_status = "partial"
    elif effective_rotated:
        collection_status = "rotated"

    watermark = IngestWatermarkRecord(
        device_id=device_id,
        source_kind=source_kind,
        source_natural_key=natural_key,
        watermark_byte_offset=read_result.new_watermark_offset,
        consumed_prefix_sha256=read_result.new_consumed_prefix_sha256,
        file_mtime_epoch_ms=read_result.file_mtime_epoch_ms,
        collection_status=collection_status,
        updated_at_utc_ms=now_utc_ms,
        current_generation_id=gen_id,
    )
    return generation, watermark


def span_is_scope_pure(
    start_off: int,
    end_off: int,
    target_scope: tuple[str, str],
    line_scopes: Sequence[
        tuple[int, int, tuple[str, str] | None]
        | tuple[int, int, tuple[str, str] | None, str | None]
    ],
    target_session_id: str | None = None,
) -> bool:
    """Return True iff every line overlapping `[start_off, end_off)` shares `target_scope` (and `target_session_id` if given)."""
    if start_off >= end_off:
        return False
    saw_overlap = False
    for entry in line_scopes:
        if len(entry) == 4:
            line_start, line_end, line_scope, line_session_id = entry
        else:
            line_start, line_end, line_scope = entry
            line_session_id = None
        if line_start < end_off and line_end > start_off:
            saw_overlap = True
            if line_scope != target_scope:
                return False
            if target_session_id is not None and line_session_id != target_session_id:
                return False
    return saw_overlap


def resolve_scope_pure_span_with_truncation(
    *,
    session_spans: Sequence[tuple[int, int]],
    target_scope: tuple[str, str],
    line_scopes: Sequence[
        tuple[int, int, tuple[str, str] | None]
        | tuple[int, int, tuple[str, str] | None, str | None]
    ],
    file_bytes: bytes,
    target_session_id: str | None = None,
) -> tuple[int, int, str, bool]:
    """Compute a byte-exact `(start, end, sha256, is_truncated)` enclosing ZERO foreign-scope or foreign-session bytes.

    - If all lines overlapping `[min_start, max_end)` share `target_scope` (and `target_session_id`
      when provided), keeps `(min_start, max_end, sha256_bytes(file_bytes[min_start:max_end]), False)`.
    - Otherwise narrows to the longest pure contiguous run of `session_spans`
      (ties broken by earliest start), hashes exact `file_bytes[run_start:run_end]`, and sets
      `is_truncated = True` whenever strictly fewer than `len(session_spans)` lines are covered.
    """
    if not session_spans:
        return (0, 0, EMPTY_SHA256, False)

    min_start = min(s for s, _ in session_spans)
    max_end = max(e for _, e in session_spans)
    if span_is_scope_pure(
        min_start,
        max_end,
        target_scope,
        line_scopes,
        target_session_id=target_session_id,
    ):
        return (min_start, max_end, sha256_bytes(file_bytes[min_start:max_end]), False)

    ordered = sorted(session_spans, key=lambda pair: (pair[0], pair[1]))
    runs: list[tuple[int, int]] = []
    run_start, run_end = ordered[0]
    for s_start, s_end in ordered[1:]:
        candidate_end = max(run_end, s_end)
        if span_is_scope_pure(
            run_start,
            candidate_end,
            target_scope,
            line_scopes,
            target_session_id=target_session_id,
        ):
            run_end = candidate_end
        else:
            runs.append((run_start, run_end))
            run_start, run_end = s_start, s_end
    runs.append((run_start, run_end))

    best_start, best_end = max(runs, key=lambda pair: (pair[1] - pair[0], -pair[0]))
    covered_lines = sum(
        1 for s_start, s_end in session_spans if s_start >= best_start and s_end <= best_end
    )
    is_truncated = covered_lines < len(session_spans)
    return (best_start, best_end, sha256_bytes(file_bytes[best_start:best_end]), is_truncated)


def resolve_scope_pure_span(
    *,
    session_spans: Sequence[tuple[int, int]],
    target_scope: tuple[str, str],
    line_scopes: Sequence[
        tuple[int, int, tuple[str, str] | None]
        | tuple[int, int, tuple[str, str] | None, str | None]
    ],
    file_bytes: bytes,
    target_session_id: str | None = None,
) -> tuple[int, int, str]:
    """Compute a byte-exact `(start, end, sha256)` enclosing ZERO foreign-scope or foreign-session bytes."""
    start, end, digest, _ = resolve_scope_pure_span_with_truncation(
        session_spans=session_spans,
        target_scope=target_scope,
        line_scopes=line_scopes,
        file_bytes=file_bytes,
        target_session_id=target_session_id,
    )
    return (start, end, digest)


def merge_tool_call_lifecycle(
    tool_events: Sequence[ToolEventRecord],
) -> list[ToolEventRecord]:
    """Merge explicit start/end records, retaining unmatched and differently scoped events."""
    unique: list[ToolEventRecord] = []
    seen: set[ToolEventRecord] = set()
    for event in tool_events:
        if event not in seen:
            seen.add(event)
            unique.append(event)

    passthrough: list[ToolEventRecord] = []
    lifecycle_groups: dict[
        tuple[str, str],
        list[ToolEventRecord],
    ] = {}
    for event in unique:
        phase = (event.lifecycle_phase or "").lower()
        if phase not in {"start", "end", "execution_start", "execution_complete"}:
            passthrough.append(event)
            continue
        key = (
            event.external_session_id,
            event.tool_call_natural_id,
        )
        lifecycle_groups.setdefault(key, []).append(event)

    merged = passthrough
    for group in lifecycle_groups.values():
        starts = sorted(
            (item for item in group if (item.lifecycle_phase or "").lower() in {"start", "execution_start"}),
            key=lambda item: (item.occurred_at_utc_ms, item.byte_offset_start),
        )
        ends = sorted(
            (item for item in group if (item.lifecycle_phase or "").lower() in {"end", "execution_complete"}),
            key=lambda item: (item.occurred_at_utc_ms, item.byte_offset_start),
        )
        used_ends: set[int] = set()
        for start in starts:
            compatible = [
                (idx, end)
                for idx, end in enumerate(ends)
                if idx not in used_ends
                and end.occurred_at_utc_ms >= start.occurred_at_utc_ms
                and (
                    start.execution_scope is None
                    or end.execution_scope is None
                    or start.execution_scope == end.execution_scope
                )
                and (
                    start.parent_call_id is None
                    or end.parent_call_id is None
                    or start.parent_call_id == end.parent_call_id
                )
            ]
            exact = [
                pair
                for pair in compatible
                if pair[1].execution_scope == start.execution_scope
                and pair[1].parent_call_id == start.parent_call_id
            ]
            matches = exact or (compatible if len(compatible) == 1 else [])
            match_index = (
                min(matches, key=lambda pair: pair[1].occurred_at_utc_ms)[0]
                if matches
                else None
            )
            if match_index is None:
                merged.append(replace(start, lifecycle_phase=None))
                continue
            used_ends.add(match_index)
            end = ends[match_index]
            merged.append(
                replace(
                    start,
                    ingested_at_utc_ms=max(start.ingested_at_utc_ms, end.ingested_at_utc_ms),
                    is_error=end.is_error,
                    is_retry_loop=max(start.is_retry_loop, end.is_retry_loop),
                    exit_code=end.exit_code if end.exit_code is not None else start.exit_code,
                    duration_ms=(
                        end.duration_ms
                        if end.duration_ms is not None
                        else max(0, end.occurred_at_utc_ms - start.occurred_at_utc_ms)
                    ),
                    byte_offset_end=max(start.byte_offset_end, end.byte_offset_end),
                    parent_call_id=end.parent_call_id or start.parent_call_id,
                    execution_scope=end.execution_scope or start.execution_scope,
                    target_artifact=end.target_artifact or start.target_artifact,
                    failure_category=end.failure_category or start.failure_category,
                    lifecycle_phase=None,
                )
            )
        for idx, end in enumerate(ends):
            if idx not in used_ends:
                merged.append(replace(end, lifecycle_phase=None))

    merged.sort(
        key=lambda item: (
            item.external_session_id,
            item.occurred_at_utc_ms,
            item.byte_offset_start,
            item.tool_call_natural_id,
        )
    )
    return merged


def _failure_is_dispatch_anomaly(event: ToolEventRecord) -> bool:
    category = re.sub(
        r"(?<=[a-z0-9])(?=[A-Z])",
        "_",
        event.failure_category or "",
    ).lower().replace("-", "_")
    tokens = set(filter(None, re.split(r"[^a-z0-9]+", category)))
    tool_tokens = set(
        filter(None, re.split(r"[^a-z0-9]+", event.tool_name.lower().replace("-", "_")))
    )
    if "dispatch_runtime_anomaly" in category:
        return True
    category_indicates_dispatch = (
        bool(tokens & {"dispatch", "orchestration"})
        and bool(tokens & {"limit", "depth", "runtime", "anomaly"})
    ) or (bool(tokens & {"subagent", "agent"}) and bool(tokens & {"limit", "depth"}))
    tool_is_dispatch_boundary = bool(
        tool_tokens & {"task", "delegate", "delegation", "orchestrator", "dispatch"}
    ) or (
        "subagent" in tool_tokens and not event.parent_call_id
    ) or (event.command_category or "").lower() in {"dispatch", "orchestration"}
    return category_indicates_dispatch or tool_is_dispatch_boundary


def _explicit_skill_owner(event: ToolEventRecord) -> tuple[str | None, str | None]:
    scope = (event.execution_scope or "").replace("\\", "/")
    scope_match = re.search(r"(?:^|[:/=])skill[s]?[:/=]([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})(?:$|[/#])", scope)
    if scope_match:
        return scope_match.group(1), "owned_chain"

    target = (event.target_artifact or "").replace("\\", "/")
    target_match = re.search(
        r"(?:^|/)skills/([a-zA-Z0-9][a-zA-Z0-9._-]{0,63})/(?:scripts|references)/",
        target,
    )
    if (
        target_match
        and event.tool_name.lower() in {"bash", "shell", "terminal", "exec", "execute"}
    ):
        return target_match.group(1), "direct_execution"
    return None, None


def _bind_tool_exposures(
    *,
    tool_events: Sequence[ToolEventRecord],
    exposures_by_session: dict[str, list[SkillExposureRecord]],
) -> None:
    """Attach structured tool exposures to their merged call span and remove duplicates."""
    events_by_call: dict[tuple[str, str], list[ToolEventRecord]] = {}
    for event in tool_events:
        events_by_call.setdefault(
            (event.external_session_id, event.tool_call_natural_id), []
        ).append(event)

    evidence_rank = {
        "text_mention": 1,
        "doc_read": 2,
        "skill_invocation": 3,
        "script_execution": 3,
    }
    for session_id, exposures in exposures_by_session.items():
        bound: list[SkillExposureRecord] = []
        for exposure in exposures:
            call_id = exposure.tool_call_natural_id
            matches = (
                events_by_call.get((session_id, call_id), ())
                if isinstance(call_id, str) and call_id
                else ()
            )
            if matches:
                def event_span(event: ToolEventRecord) -> tuple[int, int]:
                    start = event.occurred_at_utc_ms
                    end = start + max(0, event.duration_ms or 0)
                    return start, max(start, end, exposure.occurred_at_utc_ms)

                event = min(
                    matches,
                    key=lambda item: (
                        0
                        if event_span(item)[0]
                        <= exposure.occurred_at_utc_ms
                        <= event_span(item)[1]
                        else 1,
                        abs(item.occurred_at_utc_ms - exposure.occurred_at_utc_ms),
                        item.byte_offset_start,
                    ),
                )
                start, end = event_span(event)
                exposure = replace(
                    exposure,
                    execution_start_utc_ms=start,
                    execution_end_utc_ms=end,
                )
            bound.append(exposure)

        kept: list[SkillExposureRecord] = []
        by_execution_call: dict[str, int] = {}
        by_exposure_key: dict[tuple[str, str, str | None, str], int] = {}
        for exposure in bound:
            call_id = exposure.tool_call_natural_id
            is_execution = exposure.exposure_evidence_kind in _VERIFIED_EXECUTION_KINDS
            if is_execution and call_id:
                existing_index = by_execution_call.get(call_id)
                if existing_index is not None:
                    existing = kept[existing_index]
                    if evidence_rank.get(exposure.exposure_evidence_kind, 0) > evidence_rank.get(
                        existing.exposure_evidence_kind, 0
                    ):
                        kept[existing_index] = exposure
                    continue
                by_execution_call[call_id] = len(kept)
                kept.append(exposure)
                continue
            if call_id:
                key = (
                    call_id,
                    exposure.skill_slug,
                    exposure.artifact_rel_path,
                    exposure.exposure_kind,
                )
                existing_index = by_exposure_key.get(key)
                if existing_index is not None:
                    existing = kept[existing_index]
                    if evidence_rank.get(exposure.exposure_evidence_kind, 0) > evidence_rank.get(
                        existing.exposure_evidence_kind, 0
                    ):
                        kept[existing_index] = exposure
                    continue
                by_exposure_key[key] = len(kept)
            kept.append(exposure)
        exposures_by_session[session_id] = kept


def finalize_session_artifacts(
    *,
    sessions: list[SessionRecord],
    tool_events: list[ToolEventRecord],
    skill_exposures: list[SkillExposureRecord],
) -> tuple[tuple[SessionRecord, ...], tuple[ToolEventRecord, ...], tuple[SkillExposureRecord, ...]]:
    """Merge tool lifecycles, assign each failure at most one owner, and set bare-chat flags."""
    merged_events = merge_tool_call_lifecycle(tool_events)
    exposures_by_session: dict[str, list[SkillExposureRecord]] = {}
    for exposure in skill_exposures:
        evidence_kind = (
            exposure.exposure_evidence_kind
            if exposure.exposure_evidence_kind in _EXPOSURE_EVIDENCE_KINDS
            else "text_mention"
        )
        exposures_by_session.setdefault(exposure.external_session_id, []).append(
            replace(
                exposure,
                exposure_evidence_kind=evidence_kind,
                attribution_version="v1",
                attribution_status="unverified",
                attributable_error_count=0,
                unconfirmed_error_count=0,
                post_exposure_errors=0,
            )
        )
    _bind_tool_exposures(
        tool_events=merged_events,
        exposures_by_session=exposures_by_session,
    )

    session_events: dict[str, list[ToolEventRecord]] = {}
    for event in merged_events:
        session_events.setdefault(event.external_session_id, []).append(event)

    def eligible_exposure_indices(session_id: str, skill_slug: str) -> list[int]:
        return [
            idx
            for idx, exposure in enumerate(exposures_by_session.get(session_id, ()))
            if exposure.skill_slug == skill_slug
            and exposure.exposure_evidence_kind in _VERIFIED_EXECUTION_KINDS
        ]

    def latest_eligible(session_id: str, skill_slug: str, event_time: int) -> int | None:
        candidates = [
            idx
            for idx in eligible_exposure_indices(session_id, skill_slug)
            if (
                exposures_by_session[session_id][idx].occurred_at_utc_ms <= event_time
                or (
                    exposures_by_session[session_id][idx].execution_start_utc_ms
                    is not None
                    and exposures_by_session[session_id][idx].execution_end_utc_ms
                    is not None
                    and exposures_by_session[session_id][idx].execution_start_utc_ms
                    <= event_time
                    <= exposures_by_session[session_id][idx].execution_end_utc_ms
                )
            )
        ]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda idx: (
                exposures_by_session[session_id][idx].execution_start_utc_ms
                if exposures_by_session[session_id][idx].execution_start_utc_ms
                is not None
                else exposures_by_session[session_id][idx].occurred_at_utc_ms
            ),
        )

    def owner_for(event: ToolEventRecord) -> tuple[str | None, int | None, str | None]:
        slug, relation = _explicit_skill_owner(event)
        if slug is None or relation is None:
            return None, None, None
        index = latest_eligible(event.external_session_id, slug, event.occurred_at_utc_ms)
        if index is None:
            return None, None, None
        return slug, index, relation

    def parent_key(event: ToolEventRecord, scope: tuple[str, str], call_id: str) -> tuple[str, ...]:
        return (event.device_id, event.agent_host, event.external_session_id, *scope, call_id)

    parent_events: dict[tuple[str, ...], list[int]] = {}
    for idx, event in enumerate(merged_events):
        if not event.tool_call_natural_id.startswith("raw:"):
            continue
        decoded = _decode_scoped_tool_call_id(event.tool_call_natural_id)
        if decoded is not None:
            scope, raw_id = decoded
            for alias in (event.tool_call_natural_id, raw_id):
                parent_events.setdefault(parent_key(event, scope, alias), []).append(idx)

    error_counts: dict[tuple[str, int], int] = {}
    pending_counts: dict[tuple[str, int], int] = {}
    final_tool_events: list[ToolEventRecord] = []
    successful_parents: dict[int, tuple[str, str]] = {}
    retry_counts: dict[tuple[str, str], int] = {}
    for event in merged_events:
        key = (event.external_session_id, f"{event.tool_name}:{event.command_category or ''}")
        if not event.is_error:
            retry_counts[key] = 0
            final_tool_events.append(
                replace(
                    event,
                    attribution_relation=None,
                    attributed_skill_slug=None,
                    attribution_reason=None,
                    attribution_version="v1",
                    is_retry_loop=event.is_retry_loop,
                )
            )
            continue

        retry_counts[key] = retry_counts.get(key, 0) + 1
        is_retry = 1 if (event.is_retry_loop or retry_counts[key] >= 2) else 0
        if _failure_is_dispatch_anomaly(event):
            final_tool_events.append(
                replace(
                    event,
                    is_retry_loop=is_retry,
                    attribution_relation="dispatch_runtime_anomaly",
                    attributed_skill_slug=None,
                    attribution_reason="structured failure category identifies a dispatch/runtime boundary",
                    attribution_version="v1",
                )
            )
            continue

        slug, exposure_idx, relation = owner_for(event)
        if exposure_idx is not None and slug is not None:
            owner_key = (event.external_session_id, exposure_idx)
            error_counts[owner_key] = error_counts.get(owner_key, 0) + 1
            final_tool_events.append(
                replace(
                    event,
                    is_retry_loop=is_retry,
                    attribution_relation=relation,
                    attributed_skill_slug=slug,
                    attribution_reason="explicit execution target or scope matches a verified skill execution",
                    attribution_version="v1",
                )
            )
            continue

        parent_owner: tuple[str | None, int | None, str | None] = (None, None, None)
        decoded_child = _decode_scoped_tool_call_id(event.tool_call_natural_id)
        if event.parent_call_id and decoded_child is not None:
            parent_candidates = parent_events.get(
                parent_key(event, decoded_child[0], event.parent_call_id), ()
            )
            if len(parent_candidates) == 1:
                parent_index = parent_candidates[0]
                parent = merged_events[parent_index]
                parent_slug, parent_idx, parent_relation = owner_for(parent)
                if parent_idx is not None and parent_slug is not None and parent_relation is not None:
                    parent_owner = (parent_slug, parent_idx, "parent_child_task")
                    if not parent.is_error:
                        successful_parents[parent_index] = (parent_slug, parent_relation)
        parent_slug, parent_idx, parent_relation = parent_owner
        if parent_idx is not None and parent_slug is not None:
            owner_key = (event.external_session_id, parent_idx)
            error_counts[owner_key] = error_counts.get(owner_key, 0) + 1
            final_tool_events.append(
                replace(
                    event,
                    is_retry_loop=is_retry,
                    attribution_relation=parent_relation,
                    attributed_skill_slug=parent_slug,
                    attribution_reason="explicit parent call links this failure to a verified skill execution",
                    attribution_version="v1",
                )
            )
            continue

        pending_candidates = [
            idx
            for idx, exposure in enumerate(exposures_by_session.get(event.external_session_id, ()))
            if exposure.exposure_evidence_kind in _VERIFIED_EXECUTION_KINDS
            and exposure.occurred_at_utc_ms <= event.occurred_at_utc_ms
        ]
        if not pending_candidates:
            pending_candidates = [
                idx
                for idx, exposure in enumerate(exposures_by_session.get(event.external_session_id, ()))
                if exposure.exposure_evidence_kind == "doc_read"
                and exposure.occurred_at_utc_ms <= event.occurred_at_utc_ms
            ]
        if pending_candidates:
            # A documentation read can hold a single unresolved breadcrumb, but never
            # contributes to verified or failed execution counts.
            if any(
                exposures_by_session[event.external_session_id][idx].exposure_evidence_kind
                in _VERIFIED_EXECUTION_KINDS
                for idx in pending_candidates
            ):
                pending_idx = max(
                    pending_candidates,
                    key=lambda idx: exposures_by_session[event.external_session_id][idx].occurred_at_utc_ms,
                )
            else:
                pending_idx = min(
                    pending_candidates,
                    key=lambda idx: exposures_by_session[event.external_session_id][idx].occurred_at_utc_ms,
                )
            pending_key = (event.external_session_id, pending_idx)
            pending_counts[pending_key] = pending_counts.get(pending_key, 0) + 1
            relation_value = "session_correlated_unconfirmed"
            reason = "session timing is the only link; execution ownership is unconfirmed"
        else:
            relation_value = "unattributed"
            reason = "no explicit execution target, scope, or verified skill exposure"
        final_tool_events.append(
            replace(
                event,
                is_retry_loop=is_retry,
                attribution_relation=relation_value,
                attributed_skill_slug=None,
                attribution_reason=reason,
                attribution_version="v1",
            )
        )

    # Rebuilds need the successful parent's provenance to reconstruct child failures.
    for idx, (slug, relation) in successful_parents.items():
        final_tool_events[idx] = replace(
            final_tool_events[idx],
            attributed_skill_slug=slug,
            attribution_relation=relation,
            attribution_reason="explicit execution owns an attributed child failure",
        )

    final_exposures: list[SkillExposureRecord] = []
    exposures_by_session_count: dict[str, int] = {}
    for session_id, session_exposures in exposures_by_session.items():
        exposures_by_session_count[session_id] = len(session_exposures)
        for idx, exposure in enumerate(session_exposures):
            attributable_count = error_counts.get((session_id, idx), 0)
            pending_count = pending_counts.get((session_id, idx), 0)
            status = (
                "pending_verification"
                if pending_count
                else ("verified" if attributable_count else "unverified")
            )
            final_exposures.append(
                replace(
                    exposure,
                    attribution_status=status,
                    attribution_version="v1",
                    attributable_error_count=attributable_count,
                    unconfirmed_error_count=pending_count,
                    post_exposure_errors=0,
                )
            )

    # Finalize is_bare_chat on sessions (0 tool events AND 0 discovered exposures).
    final_sessions: list[SessionRecord] = []
    for sess in sessions:
        has_tools = bool(session_events.get(sess.external_session_id))
        has_exps = exposures_by_session_count.get(sess.external_session_id, 0) > 0
        bare = 1 if (not has_tools and not has_exps) else 0
        if bare != sess.is_bare_chat:
            sess = replace(sess, is_bare_chat=bare)
        final_sessions.append(sess)

    return tuple(final_sessions), tuple(final_tool_events), tuple(final_exposures)
