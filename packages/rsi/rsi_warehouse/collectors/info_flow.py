"""Information-flow patrol anomaly collector (`source_kind = 'info_flow_event'`).

Aligns formally with current `email-digest` and `work-context` patrol names while
remaining backward-compatible with legacy `wat-email`, `wat-teams`, and `wat-context`
aliases. Emits `InfoFlowEventRecord` items (`agent_host = None`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .workflow_ledger import (
    aggregate_workflow_events, event_timestamp, flag, integer, parse_ledger_line, workflow_identity,
)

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
    read_incremental_file,
    sha256_bytes,
    utc_ms_to_cst_date,
)

_INFO_FLOW_CHANNEL_KEYS = frozenset(
    {"channel", "channel_name", "source", "channelName", "patrol"}
)

VALID_CHANNEL_NAMES = frozenset({"email_digest", "teams", "pr_review", "daily_brief", "issue_sync", "other"})
VALID_ANOMALY_KINDS = frozenset(
    {
        "missed_reply", "duplicate_push", "summary_mismatch", "ring5_escape",
        "routing_miss", "stale_feed",
        # Sanitized workflow/CI evidence. These are facts, not free-form text.
        "authorization_overrun", "review_fail_storm", "goal_reopen_after_done",
        "simple_request_missing_intent", "ci_startup_failure", "full_review_fallback",
    }
)
VALID_SEVERITIES = frozenset({"p0", "p1", "p2", "info"})


def classify_workflow_record(obj: dict[str, object]) -> str:
    """Classify sanitized ledger/CI facts without trusting a pre-labelled anomaly."""
    explicit = str(obj.get("anomaly_kind") or obj.get("anomaly") or "").strip().lower()
    if explicit in VALID_ANOMALY_KINDS:
        return explicit
    status = str(obj.get("status") or obj.get("event") or "").lower()
    fallbacks, total = integer(obj.get("fallbacks")), integer(obj.get("total"))
    if fallbacks >= 3 and total >= fallbacks and fallbacks / total >= 0.7:
        return "full_review_fallback"
    if status == "goal_done" and flag(obj.get("reopened")) and flag(obj.get("blocked")):
        return "goal_reopen_after_done"
    if status in {"simple_request", "request"} and flag(obj.get("intent_truncated")):
        return "simple_request_missing_intent"
    if status in {"review_fail", "review_failed"} and integer(obj.get("review_fail_count") or obj.get("count")) >= 20:
        return "review_fail_storm"
    if integer(obj.get("conclusions")) > integer(obj.get("authorization_limit")) > 0 and not flag(obj.get("new_authorization")):
        return "authorization_overrun"
    return explicit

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
        read_res = read_incremental_file(
            source_path, prev_generation, prev_watermark, include_full_lines_on_delta=True,
        )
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

        records: list[dict[str, Any]] = []
        explicit_records: list[dict[str, Any]] = []
        for start_off, end_off, raw_line in (read_res.all_chunks or read_res.chunks):
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                text = stripped.decode("utf-8")
                obj = parse_ledger_line(text) if source_path.suffix == ".md" else json.loads(text)
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                continue
            if not isinstance(obj, dict):
                continue

            routing_json = json.dumps(obj).encode("utf-8") if source_path.suffix == ".md" else stripped
            channel_name, source_alias, has_channel_conflict = inspect_info_flow_channels(
                routing_json
            )
            row_scopes = extract_row_explicit_scopes(
                obj,
                known_public_skills=self._known_public_skills,
                trusted_public_scopes=self._trusted_public_scopes,
                trusted_public_channels=self._trusted_public_channels,
                channel_name=channel_name,
                always_classify_top_level=True,
                raw_json=routing_json,
            )
            if (
                has_channel_conflict
                or len(row_scopes) != 1
                or QUARANTINE_SCOPE in row_scopes
            ):
                tier, scope = QUARANTINE_SCOPE
            else:
                tier, scope = next(iter(row_scopes))
            obj.update(
                channel_name=channel_name, privacy_tier=tier, scope_id=scope,
                _source_alias=source_alias, _start=start_off, _end=end_off,
                _excerpt_sha256=sha256_bytes(raw_line),
            )
            records.append(obj)
            if classify_workflow_record(obj) in VALID_ANOMALY_KINDS:
                explicit_records.append(obj)

        events: list[InfoFlowEventRecord] = []
        for obj in [*explicit_records, *aggregate_workflow_events(records)]:
            anomaly = classify_workflow_record(obj)
            severity = str(obj.get("severity") or "p2").strip().lower()
            if severity not in VALID_SEVERITIES:
                severity = "p2"
            ts_ms = event_timestamp(obj, ingested_at)
            explicit_id = obj.get("flow_event_natural_id")
            if not explicit_id and (obj.get("anomaly_kind") or obj.get("anomaly")):
                explicit_id = obj.get("event_id") or obj.get("id")
            if explicit_id is not None and str(explicit_id).strip():
                natural_id = str(explicit_id).strip()
            else:
                natural_id = workflow_identity(obj, anomaly)

            events.append(
                InfoFlowEventRecord(
                    device_id=device_id,
                    channel_name=str(obj["channel_name"]),
                    flow_event_natural_id=natural_id,
                    anomaly_kind=anomaly,
                    severity=severity,
                    privacy_tier=str(obj["privacy_tier"]),
                    scope_id=str(obj["scope_id"]),
                    rule_id=str(obj["rule_id"]) if obj.get("rule_id") else None,
                    occurred_at_utc_ms=ts_ms,
                    ingested_at_utc_ms=ingested_at,
                    event_date_cst=utc_ms_to_cst_date(ts_ms),
                    byte_offset_start=int(obj["_start"]),
                    byte_offset_end=int(obj["_end"]),
                    excerpt_sha256=str(obj["_excerpt_sha256"]),
                    source_alias=obj["_source_alias"],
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
