"""Cindy agent session telemetry collector (`source_kind = 'cindy_session'`).

Supports both incremental JSONL trace files (single-FD atomic reader) and
read-only SQLite sources (`file:<path>?mode=ro` + `PRAGMA query_only = ON`).
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .base import (
    EMPTY_SHA256,
    QUARANTINE_SCOPE,
    CollectorOutput,
    IngestWatermarkRecord,
    SessionRecord,
    SkillExposureRecord,
    SourceGenerationRecord,
    ToolEventRecord,
    build_generation_and_watermark,
    build_logical_pointer_uri,
    build_logical_source_key,
    build_sqlite_status_output,
    canonical_sqlite_json_bytes,
    categorize_tool_command,
    classify_exposure_evidence,
    encode_tool_call_natural_id,
    extract_row_explicit_scopes,
    extract_skill_exposures_from_text,
    finalize_session_artifacts,
    inspect_routing_session_ids,
    next_generation_token,
    now_epoch_utc_ms,
    open_readonly_sqlite,
    parse_timestamp_utc_ms,
    quarantine_conflicting_exposures,
    read_incremental_file,
    resolve_scope_pure_span_with_truncation,
    resolve_sqlite_row_artifact,
    sha256_bytes,
    sha256_text,
    tool_event_attribution_metadata,
    utc_ms_to_cst_date,
)

_SQLITE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})


@dataclass
class _CindySessionAcc:
    external_session_id: str
    repo_id: str | None = None
    privacy_tier: str = "work"
    scope_id: str = "work_quarantine"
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


class CindyCollectorAdapter:
    """Collector for Cindy sessions from read-only SQLite or JSONL traces."""

    source_kind: str = "cindy_session"
    agent_host: str = "cindy"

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
        if source_path.suffix.lower() in _SQLITE_SUFFIXES:
            return self._collect_sqlite(
                source_path,
                device_id=device_id,
                prev_generation=prev_generation,
                prev_watermark=prev_watermark,
                ingested_at=ingested_at,
                logical_source_key=logical_source_key,
            )
        return self._collect_jsonl(
            source_path,
            device_id=device_id,
            prev_generation=prev_generation,
            prev_watermark=prev_watermark,
            ingested_at=ingested_at,
            logical_source_key=logical_source_key,
        )

    def _collect_sqlite(
        self,
        source_path: Path,
        *,
        device_id: str,
        prev_generation: SourceGenerationRecord | None,
        prev_watermark: IngestWatermarkRecord | None,
        ingested_at: int,
        logical_source_key: str | None = None,
    ) -> CollectorOutput:
        natural_key = build_logical_source_key(
            self.source_kind, source_path, logical_source_key=logical_source_key
        )
        pointer_uri = build_logical_pointer_uri(
            device_id, self.source_kind, natural_key, kind="sqlite_row"
        )

        try:
            st = os.stat(source_path)
            inode_token = f"{st.st_dev}:{st.st_ino}"
            file_size = int(st.st_size)
            file_mtime_ms = int(st.st_mtime_ns // 1_000_000)

            conn = open_readonly_sqlite(source_path)
            try:
                conn.execute("BEGIN")
                try:
                    tables = {
                        str(r[0])
                        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
                    }
                    session_table = next(
                        (name for name in ("sessions", "session", "session_records") if name in tables), None
                    )
                    tool_table = next(
                        (name for name in ("tool_events", "events", "tool_calls") if name in tables), None
                    )
                    message_tables = [
                        name for name in ("turns", "messages") if name in tables
                    ]
                    all_sess_rows = (
                        [dict(r) for r in conn.execute(
                            f"SELECT rowid AS _rowid, * FROM {session_table} ORDER BY rowid ASC"
                        ).fetchall()]
                        if session_table else []
                    )
                    all_tool_rows = (
                        [dict(r) for r in conn.execute(
                            f"SELECT rowid AS _rowid, * FROM {tool_table} ORDER BY rowid ASC"
                        ).fetchall()]
                        if tool_table else []
                    )
                    all_message_rows = []
                    message_cursor_offset = 0
                    for message_table in message_tables:
                        table_rows = [
                            dict(r)
                            for r in conn.execute(
                                f"SELECT rowid AS _rowid, * FROM {message_table} ORDER BY rowid ASC"
                            ).fetchall()
                        ]
                        for row in table_rows:
                            row["_rowid"] = message_cursor_offset + int(row["_rowid"])
                            row["_source_msg_table"] = message_table
                            row["_source_table"] = message_table
                        all_message_rows.extend(table_rows)
                        if table_rows:
                            message_cursor_offset = max(
                                int(row["_rowid"]) for row in table_rows
                            )
                finally:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
            finally:
                conn.close()
        except FileNotFoundError:
            return build_sqlite_status_output(
                device_id=device_id,
                source_kind=self.source_kind,
                agent_host=self.agent_host,
                natural_key=natural_key,
                pointer_uri=pointer_uri,
                status="missing",
                prev_generation=prev_generation,
                prev_watermark=prev_watermark,
                ingested_at=ingested_at,
            )
        except PermissionError:
            return build_sqlite_status_output(
                device_id=device_id,
                source_kind=self.source_kind,
                agent_host=self.agent_host,
                natural_key=natural_key,
                pointer_uri=pointer_uri,
                status="permission_denied",
                prev_generation=prev_generation,
                prev_watermark=prev_watermark,
                ingested_at=ingested_at,
            )
        except sqlite3.OperationalError:
            try:
                still_exists = source_path.exists()
            except OSError:
                still_exists = True
            return build_sqlite_status_output(
                device_id=device_id,
                source_kind=self.source_kind,
                agent_host=self.agent_host,
                natural_key=natural_key,
                pointer_uri=pointer_uri,
                status="permission_denied" if still_exists else "missing",
                prev_generation=prev_generation,
                prev_watermark=prev_watermark,
                ingested_at=ingested_at,
            )

        def _session_id(row: dict[str, Any], cursor: int) -> str:
            value = (row.get("session_id") or row.get("sessionId") or row.get("id")
                     or row.get("session_uuid") or row.get("conversation_id"))
            return str(value) if value is not None and str(value).strip() else f"cindy-sess-{cursor}"

        first_sig = (
            sha256_text(f"cindy-sqlite:{all_sess_rows[0]['_rowid']}:{_session_id(all_sess_rows[0], int(all_sess_rows[0]['_rowid']))}")
            if all_sess_rows
            else EMPTY_SHA256
        )
        max_sess_cursor = int(all_sess_rows[-1]["_rowid"]) if all_sess_rows else 0
        max_tool_cursor = int(all_tool_rows[-1]["_rowid"]) if all_tool_rows else 0
        max_message_cursor = int(all_message_rows[-1]["_rowid"]) if all_message_rows else 0
        for row in all_tool_rows:
            row.setdefault("_source_table", "tool_events")
        for row in all_message_rows:
            row.setdefault("_source_table", row.get("_source_msg_table") or "messages")
        max_cursor = max_sess_cursor + max_tool_cursor + max_message_cursor
        snapshot_sha256 = (
            sha256_bytes(
                canonical_sqlite_json_bytes(
                    {"sessions": all_sess_rows, "tool_events": all_tool_rows, "messages": all_message_rows}
                )
            )
            if (all_sess_rows or all_tool_rows or all_message_rows)
            else None
        )

        rotated = False
        rotation_reason: str | None = None
        gen_token = "gen-1"
        if prev_generation is not None and prev_generation.retention_status != "available":
            rotated = True
            rotation_reason = "prior_generation_retired"
        elif prev_generation is not None and prev_watermark is not None:
            if inode_token != prev_generation.file_inode_token:
                rotated = True
                rotation_reason = "inode_changed"
            elif (
                prev_generation.first_line_sha256 != EMPTY_SHA256
                and first_sig != prev_generation.first_line_sha256
            ):
                rotated = True
                rotation_reason = "first_line_changed"
            elif max_cursor < int(prev_watermark.watermark_byte_offset):
                rotated = True
                rotation_reason = "cursor_regressed"
            else:
                gen_token = prev_generation.generation_token

        if rotated and prev_generation is not None:
            gen_token = next_generation_token(prev_generation.generation_token)

        generation = SourceGenerationRecord(
            device_id=device_id,
            source_kind=self.source_kind,
            agent_host=self.agent_host,
            source_natural_key=natural_key,
            first_line_sha256=first_sig,
            file_inode_token=inode_token,
            generation_token=gen_token,
            pointer_uri=pointer_uri,
            last_known_size_bytes=max(prev_generation.last_known_size_bytes, file_size)
            if (prev_generation is not None and not rotated)
            else file_size,
            first_seen_utc_ms=prev_generation.first_seen_utc_ms
            if (prev_generation is not None and not rotated)
            else ingested_at,
            retention_status="available",
            generation_id=prev_generation.generation_id if (prev_generation is not None and not rotated) else None,
        )
        watermark = IngestWatermarkRecord(
            device_id=device_id,
            source_kind=self.source_kind,
            source_natural_key=natural_key,
            watermark_byte_offset=max_cursor,
            consumed_prefix_sha256=snapshot_sha256,
            file_mtime_epoch_ms=file_mtime_ms,
            collection_status="rotated" if rotated else "ok",
            updated_at_utc_ms=ingested_at,
            current_generation_id=generation.generation_id,
        )

        # If nothing changed in this SQLite snapshot, remain 100% idempotent.
        if (
            not rotated
            and prev_watermark is not None
            and prev_watermark.consumed_prefix_sha256 == snapshot_sha256
        ):
            return CollectorOutput(
                source_kind=self.source_kind,
                agent_host=self.agent_host,
                generation=generation,
                watermark=watermark,
                rotated=False,
                rotation_reason=None,
            )

        sessions_list: list[SessionRecord] = []
        tool_events: list[ToolEventRecord] = []
        skill_exposures: list[SkillExposureRecord] = []

        # Pre-pass: classify every session row AND every tool row per session_id.
        message_counts: dict[str, int] = {}
        for td in all_message_rows:
            sid = str(td.get("session_id") or td.get("sessionId") or td.get("session_uuid") or td.get("conversation_id") or "")
            if sid:
                message_counts[sid] = message_counts.get(sid, 0) + 1
        # Any conflict across duplicate session rows or child tool rows quarantines
        # the entire session and all of its tool events & skill exposures fail-closed.
        seen_scopes_by_session: dict[str, set[tuple[str, str]]] = {}

        for row_dict in all_sess_rows:
            cursor_val = int(row_dict["_rowid"])
            sess_id = _session_id(row_dict, cursor_val)
            row_scopes = extract_row_explicit_scopes(
                row_dict,
                known_public_skills=self._known_public_skills,
                trusted_public_repos=self._trusted_public_repos,
                trusted_public_scopes=self._trusted_public_scopes,
                always_classify_top_level=True,
            )
            seen_scopes_by_session.setdefault(sess_id, set()).update(row_scopes)

        for td in [*all_tool_rows, *all_message_rows]:
            sess_id = str(td.get("session_id") or td.get("sessionId") or td.get("session_uuid") or td.get("conversation_id") or "")
            if sess_id not in seen_scopes_by_session:
                continue
            tool_scopes = extract_row_explicit_scopes(
                td,
                known_public_skills=self._known_public_skills,
                trusted_public_repos=self._trusted_public_repos,
                trusted_public_scopes=self._trusted_public_scopes,
                always_classify_top_level=False,
            )
            if tool_scopes:
                seen_scopes_by_session[sess_id].update(tool_scopes)

        sess_scope_map: dict[str, tuple[str, str]] = {
            sid: (next(iter(scopes)) if len(scopes) == 1 else QUARANTINE_SCOPE)
            for sid, scopes in seen_scopes_by_session.items()
        }

        for row_dict in all_sess_rows:
            cursor_val = int(row_dict["_rowid"])
            sess_id = _session_id(row_dict, cursor_val)
            repo_id_val = str(row_dict["repo_id"]) if row_dict.get("repo_id") else None
            tier, scope = sess_scope_map[sess_id]
            started_ms = parse_timestamp_utc_ms(
                row_dict.get("started_at_utc_ms") or row_dict.get("started_at") or row_dict.get("created_at") or row_dict.get("createdAt") or row_dict.get("timestamp"),
                fallback_utc_ms=ingested_at,
            )
            ended_raw = row_dict.get("ended_at_utc_ms") or row_dict.get("ended_at")
            ended_ms = (
                parse_timestamp_utc_ms(ended_raw, fallback_utc_ms=started_ms)
                if ended_raw is not None
                else started_ms
            )
            row_bytes = canonical_sqlite_json_bytes(row_dict)
            excerpt_sha = sha256_bytes(row_bytes)

            sessions_list.append(
                SessionRecord(
                    device_id=device_id,
                    agent_host=self.agent_host,
                    external_session_id=sess_id,
                    repo_id=repo_id_val,
                    privacy_tier=tier,
                    scope_id=scope,
                    harness_type="cindy",
                    model_id=str(row_dict.get("model_id") or row_dict.get("model") or "unknown"),
                    provider_family=str(row_dict.get("provider_family") or row_dict.get("provider") or "unknown"),
                    reasoning_level=str(row_dict.get("reasoning_level") or "default"),
                    started_at_utc_ms=started_ms,
                    ended_at_utc_ms=max(started_ms, ended_ms),
                    ingested_at_utc_ms=ingested_at,
                    event_date_cst=utc_ms_to_cst_date(started_ms),
                    is_bare_chat=0,
                    topic_cluster=row_dict.get("topic_cluster"),
                    turn_count=max(0, int(row_dict.get("turn_count") or row_dict.get("turns") or row_dict.get("message_count") or message_counts.get(sess_id, 0))),
                    total_input_tokens=max(0, int(row_dict.get("input_tokens") or 0)),
                    total_output_tokens=max(0, int(row_dict.get("output_tokens") or 0)),
                    byte_offset_start=0,
                    byte_offset_end=len(row_bytes),
                    excerpt_sha256=excerpt_sha,
                )
            )

        exp_seq = 0
        seen_sqlite_calls: dict[tuple[str, str], int] = {}
        canonical_by_call = {(str(td.get("session_id") or td.get("sessionId") or td.get("session_uuid") or td.get("conversation_id") or ""), str(td.get("call_id") or td.get("tool_use_id") or td.get("toolUseId") or "")): td for td in all_tool_rows}
        for msg in sorted(
            all_message_rows,
            key=lambda row: (row.get("role") != "tool_use", int(row["_rowid"])),
        ):
            if msg.get("role") not in {"tool_use", "tool_result"}: continue
            content = msg.get("content")
            if isinstance(content, str):
                try: content = json.loads(content)
                except json.JSONDecodeError: content = {}
            if not isinstance(content, dict): content = {}
            meta = msg.get("agentMeta")
            if isinstance(meta, str):
                try: meta = json.loads(meta)
                except json.JSONDecodeError: meta = {}
            if not isinstance(meta, dict): meta = {}
            sid = str(msg.get("session_id") or msg.get("sessionId") or msg.get("session_uuid") or msg.get("conversation_id") or "")
            call = content.get("toolUseId") or msg.get("toolUseId")
            if call is None: continue
            key=(sid,str(call)); target=canonical_by_call.get(key)
            code = content.get("exitCode")
            msg_is_error = 1 if (bool(content.get("isError")) or meta.get("agentTaskStatus") == "failed" or (isinstance(code, int) and code != 0)) else 0
            if target is not None:
                target["is_error"] = max(int(target.get("is_error") or 0), msg_is_error)
                if target.get("exit_code") is None and isinstance(code, int): target["exit_code"] = int(code)
                continue
            if msg.get("role") == "tool_use":
                inp=content.get("input") if isinstance(content.get("input"),dict) else {}
                target={"session_id":sid,"call_id":str(call),"tool_name":content.get("toolName") or meta.get("toolName") or "unknown","arguments_json":json.dumps({k:v for k,v in inp.items() if k != "task"},sort_keys=True),"createdAt":msg.get("createdAt"),"is_error":msg_is_error,"exit_code":int(code) if isinstance(code, int) else None,"_rowid":max_tool_cursor + int(msg["_rowid"]),"_source_table":msg.get("_source_msg_table") or "messages"}
                all_tool_rows.append(target); canonical_by_call[key]=target
        for td in all_tool_rows:
            sess_id = str(td.get("session_id") or td.get("sessionId") or td.get("session_uuid") or td.get("conversation_id") or "")
            if sess_id not in sess_scope_map:
                continue
            tier, scope = sess_scope_map[sess_id]
            t_cursor = int(td["_rowid"])
            ts_ms = parse_timestamp_utc_ms(
                td.get("occurred_at_utc_ms") or td.get("occurred_at") or td.get("created_at") or td.get("createdAt") or td.get("timestamp") or td.get("ts"),
                fallback_utc_ms=ingested_at,
            )
            tool_name = str(td.get("tool_name") or td.get("name") or td.get("tool") or "unknown")
            args_text = str(td.get("arguments_json") or td.get("arguments") or "")
            row_bytes = canonical_sqlite_json_bytes({k: v for k, v in td.items() if k != "_source_table"})
            excerpt_sha = sha256_bytes(row_bytes)
            exit_code = td.get("exit_code")
            is_err = 1 if (td.get("is_error") or (isinstance(exit_code, int) and exit_code != 0)) else 0
            encoded_call_id = encode_tool_call_natural_id(
                f"cindy_sqlite:{td.get('_source_table', 'tool_events')}:rowid:{t_cursor}",
                ("sqlite", "row"),
                is_generated=False,
            )
            seen_sqlite_calls[(sess_id, str(td.get("call_id") or td.get("tool_use_id") or td.get("toolUseId") or encoded_call_id))] = len(tool_events)
            tool_events.append(
                ToolEventRecord(
                    device_id=device_id,
                    agent_host=self.agent_host,
                    external_session_id=sess_id,
                    tool_call_natural_id=encoded_call_id,
                    occurred_at_utc_ms=ts_ms,
                    ingested_at_utc_ms=ingested_at,
                    event_date_cst=utc_ms_to_cst_date(ts_ms),
                    tool_name=tool_name,
                    command_category=categorize_tool_command(tool_name, args_text),
                    is_error=is_err,
                    is_retry_loop=1 if td.get("is_retry_loop") else 0,
                    exit_code=int(exit_code) if isinstance(exit_code, int) else None,
                    duration_ms=max(0, int(td["duration_ms"])) if isinstance(td.get("duration_ms"), (int, float)) else None,
                    byte_offset_start=0,
                    byte_offset_end=len(row_bytes),
                    excerpt_sha256=excerpt_sha,
                    **tool_event_attribution_metadata(
                        td, tool_name=tool_name, command_text=args_text
                    ),
                )
            )
            for slug, exp_kind, rel_path in extract_skill_exposures_from_text(
                args_text, event=td
            ):
                exp_seq += 1
                skill_exposures.append(
                    SkillExposureRecord(
                        device_id=device_id,
                        agent_host=self.agent_host,
                        external_session_id=sess_id,
                        exposure_natural_id=f"cindy-exp-{t_cursor}-{exp_seq}-{slug}-{exp_kind}",
                        skill_slug=slug,
                        privacy_tier=tier,
                        scope_id=scope,
                        version_resolution_status="unknown_historical",
                        rule_id=td.get("rule_id"),
                        exposure_kind=exp_kind,
                        artifact_rel_path=rel_path,
                        occurred_at_utc_ms=ts_ms,
                        ingested_at_utc_ms=ingested_at,
                        event_date_cst=utc_ms_to_cst_date(ts_ms),
                        post_exposure_errors=0,
                        edit_churn_lines=0,
                        exposure_tokens=0,
                        byte_offset_start=0,
                        byte_offset_end=len(row_bytes),
                        excerpt_sha256=excerpt_sha,
                        exposure_evidence_kind=classify_exposure_evidence(
                            td, skill_slug=slug, artifact_rel_path=rel_path
                        ),
                        tool_call_natural_id=encoded_call_id,
                    )
                )

        sessions, tools, exposures = finalize_session_artifacts(
            sessions=sessions_list,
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
            rotated=rotated,
            rotation_reason=rotation_reason,
        )

    def _collect_jsonl(
        self,
        source_path: Path,
        *,
        device_id: str,
        prev_generation: SourceGenerationRecord | None,
        prev_watermark: IngestWatermarkRecord | None,
        ingested_at: int,
        logical_source_key: str | None = None,
    ) -> CollectorOutput:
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

        sessions_map: dict[str, _CindySessionAcc] = {}
        tool_events: list[ToolEventRecord] = []
        skill_exposures: list[SkillExposureRecord] = []
        default_session_id = f"cindy-{generation.source_natural_key}"
        exp_seq = 0
        tool_seq = 0

        lines = read_res.all_chunks or read_res.chunks
        file_bytes = b"".join(raw_line for _, _, raw_line in lines)
        line_scopes: list[tuple[int, int, tuple[str, str] | None, str | None]] = []
        seen_call_scopes: dict[tuple[str, bool, str], tuple[str, str]] = {}
        event_index: dict[tuple[str, tuple[str, str], str], int] = {}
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

            nested_content = obj.get("content") if isinstance(obj.get("content"), dict) else {}
            nested_input = nested_content.get("input") if isinstance(nested_content.get("input"), dict) else {}
            nested_meta = obj.get("agentMeta") if isinstance(obj.get("agentMeta"), dict) else {}
            nested_tool = nested_content.get("toolName")
            if nested_tool and not obj.get("tool_name"):
                obj["tool_name"] = nested_tool
                if nested_content.get("toolUseId") is not None: obj["call_id"] = nested_content["toolUseId"]
                obj["arguments"] = {k: v for k, v in nested_input.items() if k != "task"}
                obj["is_error"] = bool(nested_content.get("isError", False)) or nested_meta.get("agentTaskStatus") == "failed"
                if "exitCode" in nested_content: obj["exit_code"] = nested_content["exitCode"]
            if "createdAt" in obj and not any(obj.get(k) is not None for k in ("timestamp_utc_ms", "timestamp", "ts")): obj["timestamp"] = obj["createdAt"]

            routing_ids, has_malformed_routing = inspect_routing_session_ids(stripped)
            has_routing_conflict = len(routing_ids) > 1 or has_malformed_routing
            if routing_ids:
                sess_id = routing_ids[0]
            elif has_malformed_routing:
                sess_id = f"quar-malformed-route-{line_idx}"
            else:
                sess_id = default_session_id
            ts_ms = parse_timestamp_utc_ms(
                obj.get("timestamp_utc_ms") or obj.get("timestamp") or obj.get("ts"),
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
                        sessions_map[rid] = _CindySessionAcc(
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
                acc = _CindySessionAcc(
                    external_session_id=sess_id,
                    repo_id=repo_id_val,
                    privacy_tier=tier,
                    scope_id=scope,
                    model_id=str(obj.get("model") or obj.get("model_id") or "unknown"),
                    provider_family=str(obj.get("provider") or "unknown"),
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

            if obj.get("event") in {"turn", "message"} or obj.get("role") in {"user", "assistant"}:
                acc.turn_count += 1
            usage = obj.get("usage")
            if isinstance(usage, dict):
                acc.total_input_tokens += max(0, int(usage.get("input_tokens") or 0))
                acc.total_output_tokens += max(0, int(usage.get("output_tokens") or 0))

            exposure_call_id: str | None = None
            nested = obj.get("content") if isinstance(obj.get("content"), dict) else {}
            nested_meta = obj.get("agentMeta") if isinstance(obj.get("agentMeta"), dict) else {}
            nested_call = nested.get("toolUseId") or obj.get("toolUseId")
            nested_tool = nested.get("toolName") or obj.get("tool_name")
            if obj.get("role") == "tool_result" and nested_call is not None:
                for key in ((sess_id, line_scope, str(nested_call)), (sess_id, line_scope, str(nested_call),)):
                    prior_idx = event_index.get(key)
                    if prior_idx is not None:
                        prior = tool_events[prior_idx]
                        code = nested.get("exitCode", obj.get("exitCode"))
                        err = nested.get("isError", obj.get("isError"))
                        failed = (
                            bool(err)
                            or nested_meta.get("agentTaskStatus") == "failed"
                            or (type(code) is int and code != 0)
                        )
                        tool_events[prior_idx] = replace(prior, is_error=max(prior.is_error, int(failed)), exit_code=prior.exit_code if prior.exit_code is not None else (code if type(code) is int else None))
                        break
            if obj.get("tool_name") or nested_tool:
                tool_seq += 1
                tool_name = str(obj.get("tool_name") or nested_tool or "unknown")
                raw_call_val = obj.get("call_id") or nested_call
                has_real_call_id = raw_call_val is not None and str(raw_call_val) != ""
                raw_call_id = str(raw_call_val) if has_real_call_id else f"cindy-call-{start_off}-{tool_seq}"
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
                args_str = json.dumps(obj.get("arguments") or {}, sort_keys=True)
                exit_code = obj.get("exit_code")
                is_err = 1 if (obj.get("is_error") or (isinstance(exit_code, int) and exit_code != 0)) else 0
                dedup_key = (sess_id, line_scope, raw_call_id)
                prior_idx = event_index.get(dedup_key)
                if prior_idx is not None:
                    prior = tool_events[prior_idx]
                    tool_events[prior_idx] = replace(
                        prior,
                        is_error=max(prior.is_error, is_err),
                        exit_code=prior.exit_code if prior.exit_code is not None else (int(exit_code) if isinstance(exit_code, int) else None),
                        duration_ms=prior.duration_ms if prior.duration_ms is not None else (max(0, int(obj["duration_ms"])) if isinstance(obj.get("duration_ms"), (int, float)) else None),
                    )
                    exposure_call_id = prior.tool_call_natural_id
                else:
                    event_index[dedup_key] = len(tool_events)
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
                        command_category=categorize_tool_command(tool_name, args_str),
                        is_error=is_err,
                        is_retry_loop=1 if obj.get("is_retry_loop") else 0,
                        exit_code=int(exit_code) if isinstance(exit_code, int) else None,
                        duration_ms=max(0, int(obj["duration_ms"])) if isinstance(obj.get("duration_ms"), (int, float)) else None,
                        byte_offset_start=start_off,
                        byte_offset_end=end_off,
                        excerpt_sha256=line_sha,
                        **tool_event_attribution_metadata(
                            obj,
                            tool_name=tool_name,
                            command_text=str(obj.get("command") or ""),
                        ),
                    )
                    )

            scan_blob = json.dumps(obj, sort_keys=True)
            for slug, exp_kind, rel_path in extract_skill_exposures_from_text(
                scan_blob, event=obj
            ):
                exp_seq += 1
                skill_exposures.append(
                    SkillExposureRecord(
                        device_id=device_id,
                        agent_host=self.agent_host,
                        external_session_id=sess_id,
                        exposure_natural_id=f"cindy-exp-{start_off}-{exp_seq}-{slug}-{exp_kind}",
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
                    harness_type="cindy",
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
