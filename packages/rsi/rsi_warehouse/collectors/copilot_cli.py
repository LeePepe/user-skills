"""Copilot CLI agent session telemetry collector (`source_kind = 'copilot_cli_session'`).

Supports both incremental JSONL event streams (single-FD atomic reader) and
read-only SQLite session stores (`file:<path>?mode=ro` + `PRAGMA query_only = ON`).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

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

_SHELL_EXIT_CODE_RE = re.compile(
    r"<shellId:\s*[^\s>]+\s+completed with exit code\s+(-?\d+)>"
)

_SQLITE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})


@dataclass
class _CopilotSessionAcc:
    external_session_id: str
    repo_id: str | None = None
    privacy_tier: str = "work"
    scope_id: str = "work_quarantine"
    model_id: str = "unknown"
    provider_family: str = "github_copilot"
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


class CopilotCLICollectorAdapter:
    """Collector for Copilot CLI sessions (JSONL or read-only SQLite)."""

    source_kind: str = "copilot_cli_session"
    agent_host: str = "copilot_cli"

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
                    all_sess_rows = (
                        [
                            dict(r)
                            for r in conn.execute(
                                "SELECT rowid AS _rowid, * FROM copilot_sessions ORDER BY rowid ASC"
                            ).fetchall()
                        ]
                        if "copilot_sessions" in tables
                        else []
                    )
                    child_table = (
                        "copilot_tool_events"
                        if "copilot_tool_events" in tables
                        else ("tool_events" if "tool_events" in tables else None)
                    )
                    all_tool_rows = (
                        [
                            dict(r)
                            for r in conn.execute(
                                f"SELECT rowid AS _rowid, * FROM {child_table} ORDER BY rowid ASC"
                            ).fetchall()
                        ]
                        if child_table is not None
                        else []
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

        first_sig = (
            sha256_text(f"copilot-sqlite:{all_sess_rows[0]['_rowid']}:{all_sess_rows[0].get('session_id')}")
            if all_sess_rows
            else EMPTY_SHA256
        )
        max_sess_cursor = int(all_sess_rows[-1]["_rowid"]) if all_sess_rows else 0
        max_tool_cursor = int(all_tool_rows[-1]["_rowid"]) if all_tool_rows else 0
        max_cursor = max_sess_cursor + max_tool_cursor
        snapshot_sha256 = (
            sha256_bytes(
                canonical_sqlite_json_bytes(
                    {
                        "child_table": child_table,
                        "sessions": all_sess_rows,
                        "tool_events": all_tool_rows,
                    }
                )
            )
            if (all_sess_rows or all_tool_rows)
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
        # Any conflict across duplicate session rows or child tool rows quarantines
        # the entire session and all of its tool events & skill exposures fail-closed.
        seen_scopes_by_session: dict[str, set[tuple[str, str]]] = {}
        for rd in all_sess_rows:
            cursor_val = int(rd["_rowid"])
            sess_id = str(rd.get("session_id") or f"copilot-sess-{cursor_val}")
            row_scopes = extract_row_explicit_scopes(
                rd,
                known_public_skills=self._known_public_skills,
                trusted_public_repos=self._trusted_public_repos,
                trusted_public_scopes=self._trusted_public_scopes,
                always_classify_top_level=True,
            )
            seen_scopes_by_session.setdefault(sess_id, set()).update(row_scopes)

        for td in all_tool_rows:
            sess_id = str(td.get("session_id") or "")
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

        for rd in all_sess_rows:
            cursor_val = int(rd["_rowid"])
            sess_id = str(rd.get("session_id") or f"copilot-sess-{cursor_val}")
            repo_id_val = str(rd["repo_id"]) if rd.get("repo_id") else None
            tier, scope = sess_scope_map[sess_id]
            started_ms = parse_timestamp_utc_ms(rd.get("started_at"), fallback_utc_ms=ingested_at)
            ended_ms = parse_timestamp_utc_ms(rd.get("ended_at"), fallback_utc_ms=started_ms)
            row_bytes = canonical_sqlite_json_bytes(rd)
            excerpt_sha = sha256_bytes(row_bytes)
            sessions_list.append(
                SessionRecord(
                    device_id=device_id,
                    agent_host=self.agent_host,
                    external_session_id=sess_id,
                    repo_id=repo_id_val,
                    privacy_tier=tier,
                    scope_id=scope,
                    harness_type="copilot_cli",
                    model_id=str(rd.get("model_id") or "unknown"),
                    provider_family="github_copilot",
                    reasoning_level=str(rd.get("reasoning_level") or "default"),
                    started_at_utc_ms=started_ms,
                    ended_at_utc_ms=max(started_ms, ended_ms),
                    ingested_at_utc_ms=ingested_at,
                    event_date_cst=utc_ms_to_cst_date(started_ms),
                    is_bare_chat=0,
                    topic_cluster=rd.get("topic_cluster"),
                    turn_count=max(0, int(rd.get("turn_count") or 0)),
                    total_input_tokens=max(0, int(rd.get("prompt_tokens") or 0)),
                    total_output_tokens=max(0, int(rd.get("completion_tokens") or 0)),
                    byte_offset_start=0,
                    byte_offset_end=len(row_bytes),
                    excerpt_sha256=excerpt_sha,
                )
            )

        for td in all_tool_rows:
            sess_id = str(td.get("session_id") or "")
            if sess_id not in sess_scope_map:
                continue
            tier, scope = sess_scope_map[sess_id]
            t_cursor = int(td["_rowid"])
            ts_ms = parse_timestamp_utc_ms(
                td.get("occurred_at_utc_ms") or td.get("occurred_at") or td.get("timestamp"),
                fallback_utc_ms=ingested_at,
            )
            tool_name = str(td.get("tool_name") or td.get("toolName") or "unknown")
            args_text = str(td.get("arguments_json") or td.get("arguments") or "")
            row_bytes = canonical_sqlite_json_bytes(td)
            excerpt_sha = sha256_bytes(row_bytes)
            exit_code = td.get("exit_code") if "exit_code" in td else td.get("exitCode")
            is_err = 1 if (td.get("is_error") or (isinstance(exit_code, int) and exit_code != 0)) else 0
            duration_raw = td.get("duration_ms") if "duration_ms" in td else td.get("durationMs")
            encoded_call_id = encode_tool_call_natural_id(
                f"copilot_sqlite:{child_table}:rowid:{t_cursor}",
                ("sqlite", "row"),
                is_generated=False,
            )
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
                    duration_ms=max(0, int(duration_raw)) if isinstance(duration_raw, (int, float)) else None,
                    byte_offset_start=0,
                    byte_offset_end=len(row_bytes),
                    excerpt_sha256=excerpt_sha,
                    **tool_event_attribution_metadata(
                        td, tool_name=tool_name, command_text=args_text
                    ),
                )
            )
            for exp_idx, (slug, exp_kind, rel_path) in enumerate(
                extract_skill_exposures_from_text(args_text, event=td), start=1
            ):
                skill_exposures.append(
                    SkillExposureRecord(
                        device_id=device_id,
                        agent_host=self.agent_host,
                        external_session_id=sess_id,
                        exposure_natural_id=f"copilot_sqlite:{child_table}:rowid:{t_cursor}:exp:{exp_idx}:{slug}:{exp_kind}",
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

        sessions_map: dict[str, _CopilotSessionAcc] = {}
        tool_events: list[ToolEventRecord] = []
        skill_exposures: list[SkillExposureRecord] = []
        default_session_id = f"copilot-{generation.source_natural_key}"
        exp_seq = 0
        tool_seq = 0

        lines = read_res.all_chunks or read_res.chunks
        file_bytes = b"".join(raw_line for _, _, raw_line in lines)
        line_scopes: list[tuple[int, int, tuple[str, str] | None, str | None]] = []
        seen_call_scopes: dict[tuple[str, bool, str], tuple[str, str]] = {}
        quarantined_routing_ids: set[str] = set()

        receipt_call_re = re.compile(
            r"(?:python3|bash|sh)\b[^\n`]*?\bskills/([a-z0-9_-]+)/scripts/([A-Za-z0-9_.-]+)"
            r"|(?:`|(?:^|\|\s*|[-*+]\s+))(feedback_guard\.py|goal-queue\.py|goal-supervisor\.py|skill_contract\.py|discover_review_context\.py|m2_preflight\.py)"
            r"\s+(pre-review-check|audit|eval|status|scan|enqueue|next-wave|set-status|--repo|--validate-findings)\b"
        )
        narration_re = re.compile(r"\b(?:earlier|previous|prior|historical|quoted|before\s+the\s+fix|without\s+the\s+fix|prior\s+to|previously|baseline\s+reproduction|counterexample|hypothetical)\b|\bif\s+|\bwhen\s+|修复前|基线复现|反例|此前|旧版|\b(?:summary\s+note|note)\s*:", re.IGNORECASE)
        receipt_skill_map = {"feedback_guard.py": "team-lead", "goal-queue.py": "team-lead", "goal-supervisor.py": "team-lead", "skill_contract.py": "skill-contract", "discover_review_context.py": "code-review", "m2_preflight.py": "m2-dispatcher"}
        exit_re = re.compile(r"(?:\|\s*(0|1|2)\s*(?:\||:)|exit(?:\s*code)?\s*(?:=|:|\s)\s*\*{0,2}(\d+)\*{0,2})", re.IGNORECASE)

        in_cmd_table = False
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

            if (
                obj.get("schema_version") == 1
                and obj.get("collector") == "gtt"
                and obj.get("record_type") == "receipt"
                and isinstance(obj.get("content"), str)
            ):
                trusted = obj.get("privacy_tier") == "public" and (
                    obj.get("scope_id") in self._trusted_public_scopes
                    or obj.get("repo") in self._trusted_public_repos
                )
                line_scope = ("public", "global_public") if trusted else QUARANTINE_SCOPE
                receipt_id = f"gtt-receipt-{obj.get('goal_id', 'goal')}-{str(obj.get('content_sha256', ''))[:12]}"
                ts_ms = parse_timestamp_utc_ms(
                    obj.get("timestamp") or obj.get("mtime_iso") or obj.get("observed_at"),
                    fallback_utc_ms=ingested_at,
                )
                line_sha = sha256_bytes(raw_line)
                acc = _CopilotSessionAcc(external_session_id=receipt_id, privacy_tier=line_scope[0], scope_id=line_scope[1], started_at_utc_ms=ts_ms, ended_at_utc_ms=ts_ms, byte_offset_start=start_off, byte_offset_end=end_off, seen_scopes={line_scope})
                acc.raw_chunks.append(raw_line); acc.line_spans.append((start_off, end_off)); acc.line_scope_indices.append(len(line_scopes))
                acc.turn_count = 1; sessions_map[receipt_id] = acc
                line_scopes.append((start_off, end_off, line_scope, receipt_id))
                content_lines = []
                in_cmd_table = False
                for line in obj["content"].splitlines():
                    s = line.strip()
                    if s.startswith("|"):
                        if re.match(r"^\|\s*(?:\*\*)?(?:command|cmd|check|验证项?|实际执行命令|执行命令|验证命令)(?:\*\*)?\s*\|", s, re.IGNORECASE):
                            in_cmd_table = True
                            continue
                        if re.match(r"^\|\s*[-:|\s]+$", s):
                            continue
                        if not in_cmd_table:
                            continue
                    else:
                        in_cmd_table = False
                    if any(marker in line for marker in ("如实记录", "自述", "实跑 `feedback_guard.py pre-review-check` 至", "记录 `feedback_guard.py")):
                        continue
                    if narration_re.search(line):
                        continue
                    content_lines.append(line)
                for match_index, content_line in enumerate(content_lines, 1):
                    match = receipt_call_re.search(content_line)
                    exit_match = exit_re.search(content_line)
                    if not match or not exit_match:
                        continue
                    script = match.group(2) or match.group(3)
                    slug = match.group(1) or receipt_skill_map.get(script or "")
                    if not slug or (self._known_public_skills and slug not in self._known_public_skills):
                        continue
                    exit_code = int(exit_match.group(1) if exit_match.group(1) is not None else exit_match.group(2))
                    failed = exit_code != 0 or ("FAIL" in content_line and not re.search(r"exit(?:\s*code)?\s*=?\s*0|\|\s*0\s*\|", content_line))
                    call_id = f"gtt-receipt-call-{line_idx}-{match_index}-{slug}"
                    rel_path = f"skills/{slug}/scripts/{script}"
                    tool_events.append(ToolEventRecord(device_id=device_id, agent_host=self.agent_host, external_session_id=receipt_id, tool_call_natural_id=call_id, occurred_at_utc_ms=ts_ms, ingested_at_utc_ms=ingested_at, event_date_cst=utc_ms_to_cst_date(ts_ms), tool_name="bash", command_category="shell", is_error=int(failed), is_retry_loop=0, exit_code=1 if failed else 0, duration_ms=None, byte_offset_start=start_off, byte_offset_end=end_off, excerpt_sha256=line_sha, target_artifact=rel_path, attribution_relation="direct", attributed_skill_slug=slug, attribution_reason="gtt_receipt_script_execution", attribution_version="v1") )
                    skill_exposures.append(SkillExposureRecord(device_id=device_id, agent_host=self.agent_host, external_session_id=receipt_id, exposure_natural_id=f"gtt-receipt-exp-{line_idx}-{match_index}-{slug}", skill_slug=slug, privacy_tier=line_scope[0], scope_id=line_scope[1], version_resolution_status="auto" if line_scope[0] == "public" else "unknown_historical", rule_id=None, exposure_kind="script", artifact_rel_path=rel_path, occurred_at_utc_ms=ts_ms, ingested_at_utc_ms=ingested_at, event_date_cst=utc_ms_to_cst_date(ts_ms), post_exposure_errors=0, edit_churn_lines=0, exposure_tokens=0, byte_offset_start=start_off, byte_offset_end=end_off, excerpt_sha256=line_sha, exposure_evidence_kind="script_execution", tool_call_natural_id=call_id))
                continue

            routing_ids, has_malformed_routing = inspect_routing_session_ids(
                stripped, include_nested_keys=("data",)
            )
            has_routing_conflict = len(routing_ids) > 1 or has_malformed_routing
            data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            if routing_ids:
                sess_id = routing_ids[0]
            elif has_malformed_routing:
                sess_id = f"quar-malformed-route-{line_idx}"
            else:
                sess_id = default_session_id
            ts_ms = parse_timestamp_utc_ms(
                obj.get("timestamp") or obj.get("timestamp_utc_ms") or data.get("timestamp"),
                fallback_utc_ms=ingested_at,
            )
            line_sha = sha256_bytes(raw_line)
            event_date = utc_ms_to_cst_date(ts_ms)
            ev_type = str(obj.get("type") or obj.get("eventType") or "").lower()

            repo_id_raw = obj.get("repo_id") or data.get("repoId") or obj.get("repoId") or data.get("repo_id")
            repo_id_val = str(repo_id_raw) if repo_id_raw else None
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
                        sessions_map[rid] = _CopilotSessionAcc(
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
                acc = _CopilotSessionAcc(
                    external_session_id=sess_id,
                    repo_id=repo_id_val,
                    privacy_tier=tier,
                    scope_id=scope,
                    model_id=str(obj.get("model") or data.get("model") or "unknown"),
                    provider_family=str(obj.get("provider") or "github_copilot"),
                    reasoning_level=str(obj.get("reasoning_level") or data.get("reasoningEffort") or "default"),
                    started_at_utc_ms=ts_ms,
                    ended_at_utc_ms=ts_ms,
                    topic_cluster=obj.get("topic_cluster") or data.get("topicCluster"),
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
                if data.get("model"):
                    acc.model_id = str(data["model"])
            acc.raw_chunks.append(raw_line)
            acc.line_spans.append((start_off, end_off))
            recorded_scope = (
                QUARANTINE_SCOPE
                if (len(acc.seen_scopes) > 1 or QUARANTINE_SCOPE in acc.seen_scopes)
                else line_scope
            )
            acc.line_scope_indices.append(len(line_scopes))
            line_scopes.append((start_off, end_off, recorded_scope, sess_id))

            if ev_type in {"user.message", "assistant.message", "message"}:
                acc.turn_count += 1

            usage = obj.get("usage") or data.get("usage")
            if isinstance(usage, dict):
                acc.total_input_tokens += max(
                    0, int(usage.get("promptTokens") or usage.get("input_tokens") or 0)
                )
                acc.total_output_tokens += max(
                    0, int(usage.get("completionTokens") or usage.get("output_tokens") or 0)
                )

            exposure_call_id: str | None = None
            if ev_type in {"tool.execution_complete", "tool.execution_start", "tool_call"} or data.get("toolName"):
                tool_seq += 1
                tool_name = str(data.get("toolName") or obj.get("toolName") or obj.get("tool_name") or "unknown")
                raw_call_val = data.get("toolCallId") or obj.get("toolCallId") or obj.get("id")
                has_real_call_id = raw_call_val is not None and str(raw_call_val) != ""
                raw_call_id = str(raw_call_val) if has_real_call_id else f"copilot-call-{start_off}-{tool_seq}"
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
                args = data.get("arguments") or obj.get("arguments") or {}
                args_str = json.dumps(args, sort_keys=True) if isinstance(args, dict) else str(args)
                cmd_text = args.get("command") if isinstance(args, dict) else None
                success_val = data.get("success") if "success" in data else obj.get("success")
                is_err = 1 if (success_val is False or data.get("isError") or obj.get("is_error")) else 0
                exit_code = data.get("exitCode") if "exitCode" in data else obj.get("exit_code")
                if exit_code is None and ev_type in {"tool.execution_complete", "tool_call"} and tool_name.lower() in {"unknown", "bash", "shell"}:
                    res_obj = data.get("result") if "result" in data else obj.get("result")
                    if isinstance(res_obj, str):
                        result_text = res_obj
                    elif isinstance(res_obj, dict):
                        result_text = " ".join(
                            str(res_obj[key])
                            for key in ("detailedContent", "content")
                            if res_obj.get(key) is not None
                        ) or json.dumps(res_obj, ensure_ascii=False)
                    else:
                        result_text = ""
                    matches = list(_SHELL_EXIT_CODE_RE.finditer(result_text))
                    if matches:
                        exit_code = int(matches[-1].group(1))
                if isinstance(exit_code, int) and exit_code != 0:
                    is_err = 1
                duration = data.get("durationMs") if "durationMs" in data else obj.get("duration_ms")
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
                        is_retry_loop=0,
                        exit_code=int(exit_code) if isinstance(exit_code, int) else None,
                        duration_ms=max(0, int(duration)) if isinstance(duration, (int, float)) else None,
                        byte_offset_start=start_off,
                        byte_offset_end=end_off,
                        excerpt_sha256=line_sha,
                        **tool_event_attribution_metadata(
                            obj, tool_name=tool_name, command_text=cmd_text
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
                        exposure_natural_id=f"copilot-exp-{start_off}-{exp_seq}-{slug}-{exp_kind}",
                        skill_slug=slug,
                        privacy_tier=acc.privacy_tier,
                        scope_id=acc.scope_id,
                        version_resolution_status="unknown_historical",
                        rule_id=data.get("ruleId") or obj.get("rule_id"),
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
                    harness_type="copilot_cli",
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
