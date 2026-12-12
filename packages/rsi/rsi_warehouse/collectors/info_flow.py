"""Information-flow patrol anomaly collector (`source_kind = 'info_flow_event'`).

Aligns formally with current `email-digest` and `work-context` patrol names while
remaining backward-compatible with legacy `wat-email`, `wat-teams`, and `wat-context`
aliases. Emits `InfoFlowEventRecord` items (`agent_host = None`).
"""

from __future__ import annotations

import json
from pathlib import Path

from .base import (
    QUARANTINE_SCOPE,
    CollectorOutput,
    InfoFlowEventRecord,
    IngestWatermarkRecord,
    SourceGenerationRecord,
    _JsonObjectPairs,
    build_generation_and_watermark,
    extract_row_explicit_scopes,
    now_epoch_utc_ms,
    parse_timestamp_utc_ms,
    read_incremental_file,
    sha256_bytes,
    utc_ms_to_cst_date,
)

_INFO_FLOW_CHANNEL_KEYS = frozenset(
    {"channel", "channel_name", "source", "channelName", "patrol"}
)

VALID_CHANNEL_NAMES = frozenset({"email_digest", "teams", "pr_review", "daily_brief", "issue_sync", "other"})
VALID_ANOMALY_KINDS = frozenset(
    {"missed_reply", "duplicate_push", "summary_mismatch", "ring5_escape", "routing_miss", "stale_feed"}
)
VALID_SEVERITIES = frozenset({"p0", "p1", "p2", "info"})

# Canonical current names + legacy alias mapping -> schema.sql `channel_name` enum.
CHANNEL_ALIAS_MAP: dict[str, str] = {
    "email-digest": "email_digest",
    "email_digest": "email_digest",
    "wat-email": "email_digest",
    "work-context": "daily_brief",
    "work_context": "daily_brief",
    "wat-context": "daily_brief",
    "teams": "teams",
    "teams-send": "teams",
    "wat-teams": "teams",
    "pr-review": "pr_review",
    "pr_review": "pr_review",
    "daily-brief": "daily_brief",
    "daily_brief": "daily_brief",
    "issue-sync": "issue_sync",
    "issue_sync": "issue_sync",
    "other": "other",
}


def normalize_info_flow_channel(raw_channel: str | None) -> tuple[str, str | None]:
    """Normalize current or legacy info-flow patrol channel name to schema enum."""
    raw = (raw_channel or "").strip().lower()
    if not raw:
        return ("other", None)
    mapped = CHANNEL_ALIAS_MAP.get(raw)
    if mapped is not None:
        return (mapped, raw)
    if raw in VALID_CHANNEL_NAMES:
        return (raw, raw)
    return ("other", raw)


def inspect_info_flow_channels(
    raw_json: str | bytes | bytearray | memoryview,
) -> tuple[str, str | None, bool]:
    """Inspect ALL occurrences of channel keys from duplicate-preserving `_JsonObjectPairs`.

    Returns `(channel_name, source_alias, has_channel_conflict)`:
    - Flags `has_channel_conflict=True` on JSON parse/decode failure, duplicate
      channel keys, conflicting channel aliases/values across
      `channel`/`channel_name`/`source`/`channelName`/`patrol`, non-string values,
      or empty/null channel values alongside non-empty ones.
    """
    if isinstance(raw_json, (bytes, bytearray, memoryview)):
        try:
            text = bytes(raw_json).decode("utf-8").strip()
        except UnicodeDecodeError:
            return ("other", None, True)
    elif isinstance(raw_json, str):
        text = raw_json.strip()
    else:
        return ("other", None, True)

    if not text:
        return ("other", None, True)

    try:
        parsed = json.loads(text, object_pairs_hook=_JsonObjectPairs)
    except (ValueError, TypeError, RecursionError):
        return ("other", None, True)

    if not isinstance(parsed, _JsonObjectPairs):
        return ("other", None, True)

    seen_keys: set[str] = set()
    found: list[tuple[str, str | None]] = []
    has_conflict = False
    saw_empty = False

    for k, v in parsed.pairs:
        if k not in _INFO_FLOW_CHANNEL_KEYS:
            continue
        if k in seen_keys:
            has_conflict = True
        seen_keys.add(k)
        if v is None:
            saw_empty = True
            continue
        if not isinstance(v, str):
            has_conflict = True
            continue
        cleaned = v.strip()
        if not cleaned:
            saw_empty = True
            continue
        found.append(normalize_info_flow_channel(cleaned))

    if saw_empty and found:
        has_conflict = True
    if len({m for m, _ in found}) > 1 or len({a for _, a in found}) > 1:
        has_conflict = True

    if found:
        channel_name, source_alias = found[0]
        return (channel_name, source_alias, has_conflict)
    return ("other", None, has_conflict)


class InfoFlowCollectorAdapter:
    """Incremental JSONL collector for sanitized info-flow patrol anomalies."""

    source_kind: str = "info_flow_event"
    agent_host: str | None = None

    def __init__(
        self,
        *,
        known_public_skills: frozenset[str] = frozenset(),
        trusted_public_scopes: frozenset[str] = frozenset(),
        trusted_public_channels: frozenset[str] = frozenset(),
    ) -> None:
        self._known_public_skills = known_public_skills
        self._trusted_public_scopes = trusted_public_scopes
        self._trusted_public_channels = trusted_public_channels

    def collect(
        self,
        source_path: Path,
        *,
        device_id: str,
        prev_generation: SourceGenerationRecord | None = None,
        prev_watermark: IngestWatermarkRecord | None = None,
        now_utc_ms: int | None = None,
        logical_source_key: str | None = None,
    ) -> CollectorOutput:
        ingested_at = now_utc_ms if now_utc_ms is not None else now_epoch_utc_ms()
        read_res = read_incremental_file(source_path, prev_generation, prev_watermark)
        generation, watermark = build_generation_and_watermark(
            device_id=device_id,
            source_kind=self.source_kind,
            agent_host=self.agent_host,
            source_path=source_path,
            read_result=read_res,
            prev_generation=prev_generation,
            now_utc_ms=ingested_at,
            logical_source_key=logical_source_key,
        )
        if not read_res.chunks:
            return CollectorOutput(
                source_kind=self.source_kind,
                agent_host=self.agent_host,
                generation=generation,
                watermark=watermark,
                rotated=read_res.rotated,
                rotation_reason=read_res.rotation_reason,
            )

        events: list[InfoFlowEventRecord] = []
        seq = 0
        for start_off, end_off, raw_line in read_res.chunks:
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(obj, dict):
                continue

            channel_name, source_alias, has_channel_conflict = inspect_info_flow_channels(
                stripped
            )

            anomaly = str(obj.get("anomaly_kind") or obj.get("anomaly") or "").strip().lower()
            if anomaly not in VALID_ANOMALY_KINDS:
                continue

            severity = str(obj.get("severity") or "p2").strip().lower()
            if severity not in VALID_SEVERITIES:
                severity = "p2"

            row_scopes = extract_row_explicit_scopes(
                obj,
                known_public_skills=self._known_public_skills,
                trusted_public_scopes=self._trusted_public_scopes,
                trusted_public_channels=self._trusted_public_channels,
                channel_name=channel_name,
                always_classify_top_level=True,
                raw_json=stripped,
            )
            if (
                has_channel_conflict
                or len(row_scopes) != 1
                or QUARANTINE_SCOPE in row_scopes
            ):
                tier, scope = QUARANTINE_SCOPE
            else:
                tier, scope = next(iter(row_scopes))

            ts_ms = parse_timestamp_utc_ms(
                obj.get("occurred_at_utc_ms") or obj.get("timestamp") or obj.get("occurred_at"),
                fallback_utc_ms=ingested_at,
            )
            seq += 1
            natural_id = str(
                obj.get("flow_event_natural_id")
                or obj.get("event_id")
                or obj.get("id")
                or f"infoflow-{start_off}"
            ).strip()

            events.append(
                InfoFlowEventRecord(
                    device_id=device_id,
                    channel_name=channel_name,
                    flow_event_natural_id=natural_id,
                    anomaly_kind=anomaly,
                    severity=severity,
                    privacy_tier=tier,
                    scope_id=scope,
                    rule_id=str(obj["rule_id"]) if obj.get("rule_id") else None,
                    occurred_at_utc_ms=ts_ms,
                    ingested_at_utc_ms=ingested_at,
                    event_date_cst=utc_ms_to_cst_date(ts_ms),
                    byte_offset_start=start_off,
                    byte_offset_end=end_off,
                    excerpt_sha256=sha256_bytes(raw_line),
                    source_alias=source_alias,
                )
            )

        return CollectorOutput(
            source_kind=self.source_kind,
            agent_host=self.agent_host,
            generation=generation,
            watermark=watermark,
            info_flow_events=tuple(events),
            rotated=read_res.rotated,
            rotation_reason=read_res.rotation_reason,
        )
