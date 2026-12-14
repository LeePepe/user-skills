"""Claude Code agent session telemetry collector (`source_kind = 'claude_code_session'`)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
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
    span_is_scope_pure,
    tool_event_attribution_metadata,
    utc_ms_to_cst_date,
)


@dataclass
class _ClaudeSessionAcc:
    external_session_id: str
    repo_id: str | None = None
    privacy_tier: str = "work"
    scope_id: str = "work_quarantine"
    model_id: str = "unknown"
    provider_family: str = "anthropic"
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


class ClaudeCodeCollectorAdapter:
    """Incremental JSONL collector for Claude Code session transcripts."""

    source_kind: str = "claude_code_session"
    agent_host: str = "claude_code"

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

        sessions_map: dict[str, _ClaudeSessionAcc] = {}
        pending_tools: dict[tuple[str, bool, tuple[str, str], str], ToolEventRecord] = {}
        paired_tools: list[tuple[ToolEventRecord, int, str, int]] = []
        tool_events: list[ToolEventRecord] = []
        skill_exposures: list[SkillExposureRecord] = []
        default_session_id = f"claude-{generation.source_natural_key}"
        exp_seq = 0
        tool_seq = 0

        lines = read_res.all_chunks or read_res.chunks
        file_bytes = b"".join(raw_line for _, _, raw_line in lines)
        line_scopes: list[tuple[int, int, tuple[str, str] | None, str | None]] = []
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

            routing_ids, has_malformed_routing = inspect_routing_session_ids(
                stripped, include_nested_keys=("message",)
            )
            has_routing_conflict = len(routing_ids) > 1 or has_malformed_routing
            if routing_ids:
                sess_id = routing_ids[0]
            elif has_malformed_routing:
                sess_id = f"quar-malformed-route-{line_idx}"
            else:
                sess_id = default_session_id
            ts_ms = parse_timestamp_utc_ms(
                obj.get("timestamp") or obj.get("timestamp_utc_ms"),
                fallback_utc_ms=ingested_at,
            )
            line_sha = sha256_bytes(raw_line)
            event_date = utc_ms_to_cst_date(ts_ms)
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}

            raw_repo_id = obj.get("repo_id") or obj.get("repoId")
            repo_id_str = str(raw_repo_id) if raw_repo_id else None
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
                        sessions_map[rid] = _ClaudeSessionAcc(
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

            has_unambiguous_scope = len(row_scopes) == 1 and not has_routing_conflict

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
                acc = _ClaudeSessionAcc(
                    external_session_id=sess_id,
                    repo_id=repo_id_str,
                    privacy_tier=tier,
                    scope_id=scope,
                    model_id=str(msg.get("model") or obj.get("model") or "unknown"),
                    provider_family="anthropic",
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
                    elif repo_id_str:
                        acc.repo_id = repo_id_str
                else:
                    line_scope = (acc.privacy_tier, acc.scope_id)
                acc.started_at_utc_ms = min(acc.started_at_utc_ms, ts_ms)
                acc.ended_at_utc_ms = max(acc.ended_at_utc_ms or ts_ms, ts_ms)
                acc.byte_offset_end = max(acc.byte_offset_end, end_off)
                if msg.get("model"):
                    acc.model_id = str(msg["model"])
            acc.raw_chunks.append(raw_line)
            acc.line_spans.append((start_off, end_off))
            recorded_scope = (
                QUARANTINE_SCOPE
                if (len(acc.seen_scopes) > 1 or QUARANTINE_SCOPE in acc.seen_scopes)
                else line_scope
            )
            acc.line_scope_indices.append(len(line_scopes))
            line_scopes.append((start_off, end_off, recorded_scope, sess_id))

            ev_type = str(obj.get("type") or msg.get("role") or "").lower()
            if ev_type in {"user", "assistant"}:
                acc.turn_count += 1

            usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else obj.get("usage")
            if isinstance(usage, dict):
                in_toks = int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0)
                out_toks = int(usage.get("output_tokens") or 0)
                acc.total_input_tokens += max(0, in_toks)
                acc.total_output_tokens += max(0, out_toks)

            content: Any = msg.get("content") if "content" in msg else obj.get("content")
            exposure_sources: list[tuple[str, Any, str | None]] = []
            if isinstance(content, str):
                exposure_sources.append((content, None, None))
            elif isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        if isinstance(block, str):
                            exposure_sources.append((block, None, None))
                        continue
                    btype = str(block.get("type") or "").lower()
                    if btype == "text" and isinstance(block.get("text"), str):
                        exposure_sources.append((block["text"], None, None))
                    elif btype == "tool_use":
                        tool_seq += 1
                        t_name = str(block.get("name") or "unknown")
                        raw_call_val = block.get("id")
                        has_real_call_id = raw_call_val is not None and str(raw_call_val) != ""
                        raw_call_id = str(raw_call_val) if has_real_call_id else f"claude-call-{start_off}-{tool_seq}"
                        is_generated = not has_real_call_id
                        call_id = encode_tool_call_natural_id(
                            raw_call_id, line_scope, is_generated=is_generated
                        )
                        t_input = block.get("input") or {}
                        input_str = json.dumps(t_input, sort_keys=True) if isinstance(t_input, dict) else str(t_input)
                        cmd_text = t_input.get("command") if isinstance(t_input, dict) else None
                        block_event = {
                            "type": "tool.execution_complete",
                            "tool_name": t_name,
                            "arguments": t_input,
                        }
                        exposure_sources.append((input_str, block_event, call_id))
                        ev = ToolEventRecord(
                            device_id=device_id,
                            agent_host=self.agent_host,
                            external_session_id=sess_id,
                            tool_call_natural_id=call_id,
                            occurred_at_utc_ms=ts_ms,
                            ingested_at_utc_ms=ingested_at,
                            event_date_cst=event_date,
                            tool_name=t_name,
                            command_category=categorize_tool_command(t_name, cmd_text),
                            is_error=0,
                            is_retry_loop=0,
                            exit_code=None,
                            duration_ms=None,
                            byte_offset_start=start_off,
                            byte_offset_end=end_off,
                            excerpt_sha256=line_sha,
                            **tool_event_attribution_metadata(
                                {
                                    "type": "tool_call",
                                    "tool_name": t_name,
                                    "arguments": t_input,
                                    "data": obj,
                                },
                                tool_name=t_name,
                                command_text=cmd_text,
                            ),
                        )
                        pending_tools[(sess_id, is_generated, line_scope, raw_call_id)] = ev
                    elif btype == "tool_result":
                        ref_id = str(block.get("tool_use_id") or "")
                        is_err = 1 if block.get("is_error") else 0
                        result_content = block.get("content")
                        if isinstance(result_content, str):
                            result_text = result_content
                        elif isinstance(result_content, (dict, list)):
                            result_text = json.dumps(result_content, sort_keys=True)
                        else:
                            result_text = ""
                        if result_text:
                            exposure_sources.append((result_text, None, None))
                        pending_key = (sess_id, False, line_scope, ref_id)
                        if (
                            ref_id
                            and not has_routing_conflict
                            and (has_unambiguous_scope or len(acc.seen_scopes) == 1)
                            and pending_key in pending_tools
                        ):
                            prev = pending_tools.pop(pending_key)
                            paired_tools.append(
                                (
                                    replace(
                                        prev,
                                        is_error=is_err,
                                        exit_code=1 if is_err else 0,
                                        duration_ms=max(0, ts_ms - prev.occurred_at_utc_ms),
                                    ),
                                    prev.byte_offset_end,
                                    prev.excerpt_sha256,
                                    end_off,
                                )
                            )

            evidence_rank = {
                "text_mention": 1,
                "doc_read": 2,
                "skill_invocation": 3,
                "script_execution": 3,
            }
            message_exposures: dict[
                tuple[str, str, str | None], SkillExposureRecord
            ] = {}
            for scan_text, evidence_event, call_id in exposure_sources:
                for slug, exp_kind, rel_path in extract_skill_exposures_from_text(
                    scan_text, event=evidence_event
                ):
                    evidence_kind = classify_exposure_evidence(
                        evidence_event,
                        skill_slug=slug,
                        artifact_rel_path=rel_path,
                    )
                    key = (slug, exp_kind, rel_path)
                    prior = message_exposures.get(key)
                    if prior is not None and evidence_rank[evidence_kind] <= evidence_rank[
                        prior.exposure_evidence_kind
                    ]:
                        continue
                    exp_seq += 1
                    message_exposures[key] = SkillExposureRecord(
                        device_id=device_id,
                        agent_host=self.agent_host,
                        external_session_id=sess_id,
                        exposure_natural_id=f"claude-exp-{start_off}-{exp_seq}-{slug}-{exp_kind}",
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
                        edit_churn_lines=0,
                        exposure_tokens=0,
                        byte_offset_start=start_off,
                        byte_offset_end=end_off,
                        excerpt_sha256=line_sha,
                        exposure_evidence_kind=evidence_kind,
                        tool_call_natural_id=call_id,
                    )
            skill_exposures.extend(message_exposures.values())

        # Finalize paired tool spans against final (post-quarantine) line_scopes.
        for paired_ev, prev_end, prev_sha, cand_end in paired_tools:
            sess_acc = sessions_map[paired_ev.external_session_id]
            final_scope = (sess_acc.privacy_tier, sess_acc.scope_id)
            if span_is_scope_pure(
                paired_ev.byte_offset_start,
                cand_end,
                final_scope,
                line_scopes,
                target_session_id=paired_ev.external_session_id,
            ):
                span_end = cand_end
                span_sha = sha256_bytes(file_bytes[paired_ev.byte_offset_start:cand_end])
            else:
                span_end = prev_end
                span_sha = prev_sha
            tool_events.append(
                replace(paired_ev, byte_offset_end=span_end, excerpt_sha256=span_sha)
            )

        # Flush any tool_use blocks that had no valid same-scope tool_result in this batch.
        tool_events.extend(pending_tools.values())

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
                    harness_type="claude_code",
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
