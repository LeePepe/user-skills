"""Codex agent session telemetry collector (`source_kind = 'codex_session'`)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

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
    encode_tool_call_natural_id,
    extract_row_explicit_scopes,
    extract_skill_exposures_from_text,
    finalize_session_artifacts,
    inspect_codex_record_boundary,
    now_epoch_utc_ms,
    parse_timestamp_utc_ms,
    quarantine_conflicting_exposures,
    read_incremental_file,
    resolve_scope_pure_span_with_truncation,
    sha256_bytes,
    span_is_scope_pure,
    utc_ms_to_cst_date,
)


@dataclass
class _CodexSessionAcc:
    external_session_id: str
    repo_id: str | None = None
    privacy_tier: str = "work"
    scope_id: str = "work_quarantine"
    model_id: str = "unknown"
    provider_family: str = "openai"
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


class CodexCollectorAdapter:
    """Incremental JSONL collector for Codex rollout logs."""

    source_kind: str = "codex_session"
    agent_host: str = "codex"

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

        sessions_map: dict[str, _CodexSessionAcc] = {}
        pending_calls: dict[tuple[str, bool, tuple[str, str], str], ToolEventRecord] = {}
        paired_calls: list[tuple[ToolEventRecord, int, str, int]] = []
        tool_events: list[ToolEventRecord] = []
        skill_exposures: list[SkillExposureRecord] = []
        current_session_id = f"codex-{generation.source_natural_key}"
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

            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            ev_type = str(obj.get("type") or "").lower()
            p_type = str(payload.get("type") or "").lower()

            (
                is_session_meta_boundary,
                has_conflicting_types,
                routing_ids,
                has_malformed_routing,
            ) = inspect_codex_record_boundary(stripped)
            has_boundary_conflict = is_session_meta_boundary and (
                has_conflicting_types
                or len(routing_ids) != 1
                or has_malformed_routing
            )
            has_routing_conflict = (
                len(routing_ids) > 1
                or has_malformed_routing
                or has_boundary_conflict
            )

            if is_session_meta_boundary:
                if has_boundary_conflict:
                    current_session_id = (
                        routing_ids[0]
                        if routing_ids
                        else f"quar-malformed-route-{line_idx}"
                    )
                else:
                    current_session_id = routing_ids[0]

            if routing_ids:
                sess_id = routing_ids[0]
            elif has_malformed_routing or has_boundary_conflict:
                sess_id = (
                    current_session_id
                    if is_session_meta_boundary
                    else f"quar-malformed-route-{line_idx}"
                )
            else:
                sess_id = current_session_id

            ts_ms = parse_timestamp_utc_ms(
                obj.get("timestamp") or obj.get("timestamp_utc_ms") or payload.get("timestamp"),
                fallback_utc_ms=ingested_at,
            )
            line_sha = sha256_bytes(raw_line)
            event_date = utc_ms_to_cst_date(ts_ms)

            raw_repo_id = (
                obj.get("repo_id")
                or obj.get("repoId")
                or payload.get("repo_id")
                or payload.get("repoId")
            )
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
                        sessions_map[rid] = _CodexSessionAcc(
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
                acc = _CodexSessionAcc(
                    external_session_id=sess_id,
                    repo_id=repo_id_str,
                    privacy_tier=tier,
                    scope_id=scope,
                    model_id=str(payload.get("model") or obj.get("model") or "unknown"),
                    provider_family=str(payload.get("provider") or "openai"),
                    reasoning_level=str(payload.get("reasoning_effort") or obj.get("reasoning_level") or "default"),
                    started_at_utc_ms=ts_ms,
                    ended_at_utc_ms=ts_ms,
                    topic_cluster=payload.get("topic_cluster") or obj.get("topic_cluster"),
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
                if payload.get("model"):
                    acc.model_id = str(payload["model"])
                if payload.get("reasoning_effort"):
                    acc.reasoning_level = str(payload["reasoning_effort"])
            acc.raw_chunks.append(raw_line)
            acc.line_spans.append((start_off, end_off))
            recorded_scope = (
                QUARANTINE_SCOPE
                if (len(acc.seen_scopes) > 1 or QUARANTINE_SCOPE in acc.seen_scopes)
                else line_scope
            )
            acc.line_scope_indices.append(len(line_scopes))
            line_scopes.append((start_off, end_off, recorded_scope, sess_id))

            if p_type in {"message", "user_message", "agent_message"} or ev_type == "turn":
                acc.turn_count += 1

            usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else obj.get("usage")
            if isinstance(usage, dict):
                acc.total_input_tokens += max(0, int(usage.get("input_tokens") or 0))
                acc.total_output_tokens += max(0, int(usage.get("output_tokens") or 0))
            elif p_type == "token_count" and isinstance(payload.get("info"), dict):
                info = payload["info"]
                acc.total_input_tokens += max(0, int(info.get("input_tokens") or 0))
                acc.total_output_tokens += max(0, int(info.get("output_tokens") or 0))

            if p_type in {"function_call", "custom_tool_call"} or ev_type == "function_call":
                tool_seq += 1
                t_name = str(payload.get("name") or obj.get("name") or "unknown")
                raw_call_val = payload.get("call_id") or payload.get("id")
                has_real_call_id = raw_call_val is not None and str(raw_call_val) != ""
                raw_call_id = str(raw_call_val) if has_real_call_id else f"codex-call-{start_off}-{tool_seq}"
                is_generated = not has_real_call_id
                call_id = encode_tool_call_natural_id(
                    raw_call_id, line_scope, is_generated=is_generated
                )
                raw_args = payload.get("arguments") or ""
                cmd_text: str | None = None
                if isinstance(raw_args, str):
                    try:
                        parsed = json.loads(raw_args)
                        if isinstance(parsed, dict) and isinstance(parsed.get("command"), str):
                            cmd_text = parsed["command"]
                    except json.JSONDecodeError:
                        cmd_text = raw_args
                elif isinstance(raw_args, dict) and isinstance(raw_args.get("command"), str):
                    cmd_text = raw_args["command"]
                pending_calls[(sess_id, is_generated, line_scope, raw_call_id)] = ToolEventRecord(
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
                )
            elif p_type in {"function_call_output", "custom_tool_call_output"} or ev_type == "function_call_output":
                call_id = str(payload.get("call_id") or "")
                exit_code = payload.get("exit_code")
                output_text = str(payload.get("output") or "")
                is_err = 1 if (
                    payload.get("is_error")
                    or (isinstance(exit_code, int) and exit_code != 0)
                    or "exit code: 1" in output_text.lower()
                ) else 0
                pending_key = (sess_id, False, line_scope, call_id)
                if (
                    call_id
                    and not has_routing_conflict
                    and (has_unambiguous_scope or len(acc.seen_scopes) == 1)
                    and pending_key in pending_calls
                ):
                    prev = pending_calls.pop(pending_key)
                    paired_calls.append(
                        (
                            ToolEventRecord(
                                device_id=prev.device_id,
                                agent_host=prev.agent_host,
                                external_session_id=prev.external_session_id,
                                tool_call_natural_id=prev.tool_call_natural_id,
                                occurred_at_utc_ms=prev.occurred_at_utc_ms,
                                ingested_at_utc_ms=prev.ingested_at_utc_ms,
                                event_date_cst=prev.event_date_cst,
                                tool_name=prev.tool_name,
                                command_category=prev.command_category,
                                is_error=is_err,
                                is_retry_loop=0,
                                exit_code=int(exit_code) if isinstance(exit_code, int) else (1 if is_err else 0),
                                duration_ms=max(0, ts_ms - prev.occurred_at_utc_ms),
                                byte_offset_start=prev.byte_offset_start,
                                byte_offset_end=prev.byte_offset_end,
                                excerpt_sha256=prev.excerpt_sha256,
                            ),
                            prev.byte_offset_end,
                            prev.excerpt_sha256,
                            end_off,
                        )
                    )

            scan_blob = json.dumps(obj, sort_keys=True)
            for slug, exp_kind, rel_path in extract_skill_exposures_from_text(scan_blob):
                exp_seq += 1
                skill_exposures.append(
                    SkillExposureRecord(
                        device_id=device_id,
                        agent_host=self.agent_host,
                        external_session_id=sess_id,
                        exposure_natural_id=f"codex-exp-{start_off}-{exp_seq}-{slug}-{exp_kind}",
                        skill_slug=slug,
                        privacy_tier=acc.privacy_tier,
                        scope_id=acc.scope_id,
                        version_resolution_status="unknown_historical",
                        rule_id=payload.get("rule_id") or obj.get("rule_id"),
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
                    )
                )

        # Finalize paired tool spans against final (post-quarantine) line_scopes.
        for paired_ev, prev_end, prev_sha, cand_end in paired_calls:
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
                ToolEventRecord(
                    device_id=paired_ev.device_id,
                    agent_host=paired_ev.agent_host,
                    external_session_id=paired_ev.external_session_id,
                    tool_call_natural_id=paired_ev.tool_call_natural_id,
                    occurred_at_utc_ms=paired_ev.occurred_at_utc_ms,
                    ingested_at_utc_ms=paired_ev.ingested_at_utc_ms,
                    event_date_cst=paired_ev.event_date_cst,
                    tool_name=paired_ev.tool_name,
                    command_category=paired_ev.command_category,
                    is_error=paired_ev.is_error,
                    is_retry_loop=paired_ev.is_retry_loop,
                    exit_code=paired_ev.exit_code,
                    duration_ms=paired_ev.duration_ms,
                    byte_offset_start=paired_ev.byte_offset_start,
                    byte_offset_end=span_end,
                    excerpt_sha256=span_sha,
                )
            )

        tool_events.extend(pending_calls.values())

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
                    harness_type="codex",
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
