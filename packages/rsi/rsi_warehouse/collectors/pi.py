"""Pi agent session telemetry collector (`source_kind = 'pi_session'`)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import (
    QUARANTINE_SCOPE,
    CollectorOutput,
    IngestWatermarkRecord,
    SessionRecord,
    SkillExposureRecord,
    SourceGenerationRecord,
    ToolEventRecord,
    build_generation_and_watermark,
    categorize_tool_command,
    classify_exposure_evidence,
    encode_tool_call_natural_id,
    extract_row_explicit_scopes,
    extract_skill_exposures_from_text,
    finalize_session_artifacts,
    inspect_routing_session_ids,
    now_epoch_utc_ms,
    parse_timestamp_utc_ms,
    quarantine_conflicting_exposures,
    read_incremental_file,
    resolve_scope_pure_span_with_truncation,
    sha256_bytes,
    tool_event_attribution_metadata,
    utc_ms_to_cst_date,
)


@dataclass
class _SessionAcc:
    external_session_id: str
    repo_id: str | None = None
    privacy_tier: str = "work"
    scope_id: str = "work_quarantine"
    harness_type: str = "pi"
    model_id: str = "unknown"
    provider_family: str = "unknown"
    reasoning_level: str = "default"
    started_at_utc_ms: int = 0
    ended_at_utc_ms: int | None = None
    topic_cluster: str | None = None
    turn_count: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    byte_offset_start: int = 0
    byte_offset_end: int = 0
    raw_chunks: list[bytes] = field(default_factory=list)
    line_spans: list[tuple[int, int]] = field(default_factory=list)
    seen_scopes: set[tuple[str, str]] = field(default_factory=set)
    line_scope_indices: list[int] = field(default_factory=list)


def _flatten_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                for key in ("text", "content", "path", "command"):
                    val = item.get(key)
                    if isinstance(val, str):
                        parts.append(val)
                args = item.get("arguments") or item.get("input")
                if isinstance(args, dict):
                    parts.append(json.dumps(args, sort_keys=True))
                elif isinstance(args, str):
                    parts.append(args)
        return "\n".join(parts)
    if isinstance(content, dict):
        return json.dumps(content, sort_keys=True)
    return ""


class PiCollectorAdapter:
    """Incremental JSONL collector for Pi agent sessions."""

    source_kind: str = "pi_session"
    agent_host: str = "pi"

    def __init__(
        self,
        *,
        known_public_skills: frozenset[str] = frozenset(),
        trusted_public_repos: frozenset[str] = frozenset(),
        trusted_public_scopes: frozenset[str] = frozenset(),
    ) -> None:
        self._known_public_skills = known_public_skills
        self._trusted_public_repos = trusted_public_repos
        self._trusted_public_scopes = trusted_public_scopes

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
            source_path,
            prev_generation,
            prev_watermark,
            include_full_lines_on_delta=True,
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

        sessions_map: dict[str, _SessionAcc] = {}
        tool_events: list[ToolEventRecord] = []
        skill_exposures: list[SkillExposureRecord] = []
        default_session_id = f"pi-{generation.source_natural_key}"
        exposure_seq = 0
        tool_seq = 0

        lines = read_res.all_chunks or read_res.chunks
        file_bytes = b"".join(raw_line for _, _, raw_line in lines)
        line_scopes: list[tuple[int, int, tuple[str, str] | None, str | None]] = []
        seen_call_scopes: dict[tuple[str, bool, str], tuple[str, str]] = {}
        quarantined_routing_ids: set[str] = set()

        for line_idx, (start_off, end_off, raw_line) in enumerate(lines):
            stripped = raw_line.strip()
            if not stripped:
                line_scopes.append((start_off, end_off, None, None))
                continue
            try:
                obj = json.loads(stripped.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                line_scopes.append((start_off, end_off, None, None))
                continue
            if not isinstance(obj, dict):
                line_scopes.append((start_off, end_off, None, None))
                continue

            routing_ids, has_malformed_routing = inspect_routing_session_ids(stripped)
            has_routing_conflict = len(routing_ids) > 1 or has_malformed_routing
            if routing_ids:
                sess_id = routing_ids[0]
            elif has_malformed_routing:
                sess_id = f"quar-malformed-route-{line_idx}"
            else:
                sess_id = default_session_id

            ts_ms = parse_timestamp_utc_ms(
                obj.get("timestamp_utc_ms") or obj.get("timestamp") or obj.get("created_at"),
                fallback_utc_ms=ingested_at,
            )
            line_sha = sha256_bytes(raw_line)
            event_date = utc_ms_to_cst_date(ts_ms)

            raw_repo_id = obj.get("repo_id") or obj.get("repoId")
            repo_id_val = str(raw_repo_id) if raw_repo_id else None
            row_scopes = extract_row_explicit_scopes(
                obj,
                known_public_skills=self._known_public_skills,
                trusted_public_repos=self._trusted_public_repos,
                trusted_public_scopes=self._trusted_public_scopes,
                always_classify_top_level=False,
                raw_json=stripped,
            )
            if has_routing_conflict:
                quarantined_routing_ids.update(routing_ids)
                quarantined_routing_ids.add(sess_id)
                row_scopes.add(QUARANTINE_SCOPE)
                for rid in routing_ids:
                    existing_acc = sessions_map.get(rid)
                    if existing_acc is not None:
                        existing_acc.seen_scopes.add(QUARANTINE_SCOPE)
                        existing_acc.privacy_tier, existing_acc.scope_id = QUARANTINE_SCOPE
                        for prev_idx in existing_acc.line_scope_indices:
                            ls, le, _, lsid = line_scopes[prev_idx]
                            line_scopes[prev_idx] = (ls, le, QUARANTINE_SCOPE, lsid)
                    elif rid != sess_id:
                        q_tier, q_scope = QUARANTINE_SCOPE
                        sessions_map[rid] = _SessionAcc(
                            external_session_id=rid,
                            privacy_tier=q_tier,
                            scope_id=q_scope,
                            started_at_utc_ms=ts_ms,
                            ended_at_utc_ms=ts_ms,
                            byte_offset_start=start_off,
                            byte_offset_end=end_off,
                            raw_chunks=[raw_line],
                            line_spans=[(start_off, end_off)],
                            seen_scopes={QUARANTINE_SCOPE},
                        )
            elif sess_id in quarantined_routing_ids:
                row_scopes.add(QUARANTINE_SCOPE)

            acc = sessions_map.get(sess_id)
            if acc is None:
                if row_scopes:
                    if len(row_scopes) > 1 or QUARANTINE_SCOPE in row_scopes:
                        line_scope = QUARANTINE_SCOPE
                        initial_seen = set(row_scopes) | {QUARANTINE_SCOPE}
                    else:
                        line_scope = next(iter(row_scopes))
                        initial_seen = set(row_scopes)
                else:
                    line_scope = QUARANTINE_SCOPE
                    initial_seen = {QUARANTINE_SCOPE}
                tier, scope = line_scope
                acc = _SessionAcc(
                    external_session_id=sess_id,
                    repo_id=repo_id_val,
                    privacy_tier=tier,
                    scope_id=scope,
                    model_id=str(obj.get("model") or obj.get("model_id") or "unknown"),
                    provider_family=str(obj.get("provider") or obj.get("provider_family") or "unknown"),
                    reasoning_level=str(obj.get("reasoning_level") or "default"),
                    started_at_utc_ms=ts_ms,
                    ended_at_utc_ms=ts_ms,
                    topic_cluster=obj.get("topic_cluster"),
                    byte_offset_start=start_off,
                    byte_offset_end=end_off,
                    seen_scopes=initial_seen,
                )
                sessions_map[sess_id] = acc
            else:
                if row_scopes:
                    if len(row_scopes) > 1 or QUARANTINE_SCOPE in row_scopes:
                        line_scope = QUARANTINE_SCOPE
                    else:
                        line_scope = next(iter(row_scopes))
                    acc.seen_scopes.update(row_scopes)
                    if (
                        len(row_scopes) > 1
                        or QUARANTINE_SCOPE in row_scopes
                        or len(acc.seen_scopes) > 1
                    ):
                        acc.seen_scopes.add(QUARANTINE_SCOPE)
                        acc.privacy_tier, acc.scope_id = QUARANTINE_SCOPE
                        for prev_idx in acc.line_scope_indices:
                            ls, le, _, lsid = line_scopes[prev_idx]
                            line_scopes[prev_idx] = (ls, le, QUARANTINE_SCOPE, lsid)
                    elif repo_id_val:
                        acc.repo_id = repo_id_val
                else:
                    line_scope = (acc.privacy_tier, acc.scope_id)
                if obj.get("model") or obj.get("model_id"):
                    acc.model_id = str(obj.get("model") or obj.get("model_id"))
                if obj.get("provider") or obj.get("provider_family"):
                    acc.provider_family = str(obj.get("provider") or obj.get("provider_family"))
                if obj.get("reasoning_level"):
                    acc.reasoning_level = str(obj["reasoning_level"])
                if obj.get("topic_cluster"):
                    acc.topic_cluster = str(obj["topic_cluster"])
                acc.started_at_utc_ms = min(acc.started_at_utc_ms, ts_ms)
                acc.ended_at_utc_ms = max(acc.ended_at_utc_ms or ts_ms, ts_ms)
                acc.byte_offset_end = max(acc.byte_offset_end, end_off)

            acc.raw_chunks.append(raw_line)
            acc.line_spans.append((start_off, end_off))
            recorded_scope = (
                QUARANTINE_SCOPE
                if (len(acc.seen_scopes) > 1 or QUARANTINE_SCOPE in acc.seen_scopes)
                else line_scope
            )
            acc.line_scope_indices.append(len(line_scopes))
            line_scopes.append((start_off, end_off, recorded_scope, sess_id))

            ev_type = str(obj.get("type") or "").lower()
            role = str(obj.get("role") or "").lower()
            if ev_type == "message" or role in {"user", "assistant"}:
                acc.turn_count += 1

            usage = obj.get("usage")
            if isinstance(usage, dict):
                acc.total_input_tokens += max(0, int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0))
                acc.total_output_tokens += max(
                    0, int(usage.get("output_tokens") or usage.get("completion_tokens") or 0)
                )

            # Extract tool calls (top-level tool_call / tool_result or nested content tool_use)
            exposure_call_id: str | None = None
            if ev_type in {"tool_call", "tool_result"} or obj.get("tool_name"):
                tool_seq += 1
                tool_name = str(obj.get("tool_name") or obj.get("name") or "unknown")
                raw_call_val = obj.get("tool_call_id") or obj.get("id")
                has_real_call_id = raw_call_val is not None and str(raw_call_val) != ""
                raw_call_id = str(raw_call_val) if has_real_call_id else f"pi-call-{start_off}-{tool_seq}"
                call_key = (sess_id, has_real_call_id, raw_call_id)
                prev_call_scope = seen_call_scopes.get(call_key)
                if prev_call_scope is None:
                    seen_call_scopes[call_key] = line_scope
                    call_id = encode_tool_call_natural_id(
                        raw_call_id, line_scope, is_generated=not has_real_call_id
                    )
                elif prev_call_scope != line_scope:
                    call_id = encode_tool_call_natural_id(
                        raw_call_id,
                        line_scope,
                        cross_scope_line=line_idx,
                        is_generated=not has_real_call_id,
                    )
                else:
                    call_id = encode_tool_call_natural_id(
                        raw_call_id, line_scope, is_generated=not has_real_call_id
                    )
                exposure_call_id = call_id
                args = obj.get("arguments") or obj.get("input") or {}
                args_text = json.dumps(args, sort_keys=True) if isinstance(args, dict) else str(args)
                cmd_text = args.get("command") if isinstance(args, dict) else None
                exit_code = obj.get("exit_code")
                is_err = 1 if (obj.get("is_error") or (isinstance(exit_code, int) and exit_code != 0)) else 0
                duration_ms = obj.get("duration_ms")
                tool_events.append(
                    ToolEventRecord(
                        device_id=device_id,
                        agent_host=self.agent_host,
                        external_session_id=sess_id,
                        tool_call_natural_id=call_id,
                        occurred_at_utc_ms=ts_ms,
                        ingested_at_utc_ms=ingested_at,
                        event_date_cst=event_date,
                        tool_name=tool_name,
                        command_category=categorize_tool_command(tool_name, cmd_text),
                        is_error=is_err,
                        is_retry_loop=1 if obj.get("is_retry_loop") else 0,
                        exit_code=int(exit_code) if isinstance(exit_code, int) else None,
                        duration_ms=max(0, int(duration_ms)) if isinstance(duration_ms, (int, float)) else None,
                        byte_offset_start=start_off,
                        byte_offset_end=end_off,
                        excerpt_sha256=line_sha,
                        **tool_event_attribution_metadata(
                            obj, tool_name=tool_name, command_text=cmd_text
                        ),
                    )
                )
                scan_text = f"{args_text}\n{_flatten_content(obj.get('content'))}"
            else:
                scan_text = _flatten_content(obj.get("content"))

            for slug, exp_kind, rel_path in extract_skill_exposures_from_text(
                scan_text, event=obj
            ):
                exposure_seq += 1
                skill_exposures.append(
                    SkillExposureRecord(
                        device_id=device_id,
                        agent_host=self.agent_host,
                        external_session_id=sess_id,
                        exposure_natural_id=f"pi-exp-{start_off}-{exposure_seq}-{slug}-{exp_kind}",
                        skill_slug=slug,
                        privacy_tier=acc.privacy_tier,
                        scope_id=acc.scope_id,
                        version_resolution_status="unknown_historical",
                        rule_id=obj.get("rule_id"),
                        exposure_kind=exp_kind,
                        artifact_rel_path=rel_path,
                        occurred_at_utc_ms=ts_ms,
                        ingested_at_utc_ms=ingested_at,
                        event_date_cst=event_date,
                        post_exposure_errors=0,
                        edit_churn_lines=max(0, int(obj.get("edit_churn_lines") or 0)),
                        exposure_tokens=max(0, int(obj.get("exposure_tokens") or 0)),
                        byte_offset_start=start_off,
                        byte_offset_end=end_off,
                        excerpt_sha256=line_sha,
                        exposure_evidence_kind=classify_exposure_evidence(
                            obj, skill_slug=slug, artifact_rel_path=rel_path
                        ),
                        tool_call_natural_id=exposure_call_id,
                    )
                )

        quarantined_ids = {
            sid
            for sid, a in sessions_map.items()
            if len(a.seen_scopes) > 1 or QUARANTINE_SCOPE in a.seen_scopes
        } | quarantined_routing_ids
        skill_exposures = quarantine_conflicting_exposures(skill_exposures, quarantined_ids)

        raw_sessions: list[SessionRecord] = []
        for acc in sessions_map.values():
            s_start, s_end, s_sha, is_truncated = resolve_scope_pure_span_with_truncation(
                session_spans=acc.line_spans,
                target_scope=(acc.privacy_tier, acc.scope_id),
                line_scopes=line_scopes,
                file_bytes=file_bytes,
                target_session_id=acc.external_session_id,
            )
            raw_sessions.append(
                SessionRecord(
                    device_id=device_id,
                    agent_host=self.agent_host,
                    external_session_id=acc.external_session_id,
                    repo_id=acc.repo_id,
                    privacy_tier=acc.privacy_tier,
                    scope_id=acc.scope_id,
                    harness_type=acc.harness_type,
                    model_id=acc.model_id,
                    provider_family=acc.provider_family,
                    reasoning_level=acc.reasoning_level,
                    started_at_utc_ms=acc.started_at_utc_ms,
                    ended_at_utc_ms=acc.ended_at_utc_ms,
                    ingested_at_utc_ms=ingested_at,
                    event_date_cst=utc_ms_to_cst_date(acc.started_at_utc_ms),
                    is_bare_chat=0,
                    topic_cluster=acc.topic_cluster,
                    turn_count=acc.turn_count,
                    total_input_tokens=acc.total_input_tokens,
                    total_output_tokens=acc.total_output_tokens,
                    byte_offset_start=s_start,
                    byte_offset_end=s_end,
                    excerpt_sha256=s_sha,
                    span_truncated=1 if is_truncated else 0,
                )
            )

        sessions, tools, exposures = finalize_session_artifacts(
            sessions=raw_sessions,
            tool_events=tool_events,
            skill_exposures=skill_exposures,
        )
        return CollectorOutput(
            source_kind=self.source_kind,
            agent_host=self.agent_host,
            generation=generation,
            watermark=watermark,
            sessions=sessions,
            tool_events=tools,
            skill_exposures=exposures,
            rotated=read_res.rotated,
            rotation_reason=read_res.rotation_reason,
        )
