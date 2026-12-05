"""Read-only `aidata` `warehouse.db` bare-chat hotspot & unattributed telemetry probe."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping, Sequence

from .sanitize_and_io import (
    RadarInputError,
    build_freshness_entry,
    file_mtime_utc,
    format_utc_iso,
    is_safe_regular_file,
    open_readonly_sqlite,
    parse_any_timestamp_utc,
    sanitize_radar_text,
)

_SAFE_SLUG_RE = re.compile(r"[^a-z0-9_.-]+")
_GENERIC_BUCKET_SLUGS = frozenset(
    {
        "",
        "none",
        "null",
        "unknown",
        "workdir",
        "development",
        "handoff",
        "users",
        "home",
        "tmp",
        "private",
        "var",
        "volumes",
        "ssd",
        "root",
        "workspace",
    }
)
_MEASURED_TURN_SOURCES = frozenset({"claude_jsonl", "copilot_cli", "copilot_jsonl", "codex_jsonl"})


def _unavailable_bare_chat_payload(
    *,
    window_days: int,
    reason: str,
    now_dt: datetime,
) -> tuple[dict[str, Any], dict[str, Any]]:
    freshness = build_freshness_entry(
        status="unavailable",
        now_dt=now_dt,
        as_of_dt=None,
        reason=reason,
    )
    payload: dict[str, Any] = {
        "collection_status": "unavailable",
        "reason": reason,
        "window_days": window_days,
        "count": None,
        "confirmed_bare_sessions": None,
        "unattributed_telemetry": None,
        "hotspots": [],
    }
    return payload, freshness


def _existing_tables_and_cols(conn: sqlite3.Connection) -> dict[str, set[str]]:
    tables = {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        ).fetchall()
    }
    schema: dict[str, set[str]] = {}
    for tbl in tables:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tbl):
            continue
        cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        schema[tbl] = cols
    return schema


def _sanitize_repo_or_project_slug(
    raw_value: Any,
    *,
    home_dir: Path,
) -> str:
    """Extract a clean repo/project slug without leaking usernames or home-directory paths."""
    raw = str(raw_value or "").strip()
    if not raw:
        return "unscoped-workspace"
    home_name = home_dir.name.lower()
    real_home_name = Path.home().name.lower()

    # Handle `owner/repo` forms such as `octo/my-repo` -> `my-repo`
    cleaned = raw.replace("\\", "/").strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    parts = [p for p in cleaned.split("/") if p]
    if not parts:
        return "unscoped-workspace"

    # Strip macOS/POSIX home or external volume prefixes before taking tail component
    if len(parts) >= 2 and parts[0].lower() in {"users", "home", "volumes"}:
        parts = parts[2:]
    if not parts:
        return "unscoped-workspace"

    candidate = parts[-1].strip()
    lowered = candidate.lower()
    if lowered in _GENERIC_BUCKET_SLUGS or lowered in {home_name, real_home_name}:
        return "unscoped-workspace"

    slug = _SAFE_SLUG_RE.sub("-", lowered).strip("-.")
    if not slug or slug in _GENERIC_BUCKET_SLUGS or slug in {home_name, real_home_name}:
        return "unscoped-workspace"
    return sanitize_radar_text(slug[:64], home_dir=home_dir)


def _match_topic_for_slug(
    slug: str,
    *,
    raw_branch: str,
    raw_goal: str,
    topics: Sequence[Mapping[str, Any]],
) -> str | None:
    if not slug or slug == "unscoped-workspace":
        return None
    slug_low = slug.lower()
    hints_low = f"{slug_low} {raw_branch.lower()} {raw_goal.lower()}"

    # 1. Exact target_repo or topic_id match
    same_repo_topics: list[Mapping[str, Any]] = []
    for t in topics:
        tid = str(t.get("topic_id") or "")
        target_repo = str(t.get("target_repo") or "").lower()
        if slug_low == tid.lower():
            return tid
        if target_repo and slug_low == target_repo:
            same_repo_topics.append(t)

    if len(same_repo_topics) == 1:
        return str(same_repo_topics[0]["topic_id"])
    if len(same_repo_topics) > 1:
        for t in same_repo_topics:
            for kw in [*t.get("keywords", []), *t.get("aliases", [])]:
                kw_s = str(kw).strip().lower()
                if len(kw_s) >= 3 and kw_s in hints_low:
                    return str(t["topic_id"])
        return str(same_repo_topics[0]["topic_id"])

    # 2. Keyword / alias match for well-known project slugs (e.g. `leepepe.github.io` -> `learning-and-blog`)
    for t in topics:
        for kw in [*t.get("keywords", []), *t.get("aliases", [])]:
            kw_s = str(kw).strip().lower()
            if len(kw_s) >= 4 and (slug_low == kw_s or kw_s in slug_low):
                return str(t["topic_id"])

    # 3. Prefix heuristics for handoff/project slugs (`vs-*` -> vitalstride, `webiq-*` -> webiq-search, etc.)
    prefix_map = (
        ("vs-", "vitalstride"),
        ("vitalstride", "vitalstride"),
        ("voxpocket", "voxpocket"),
        ("webiq", "webiq-search"),
        ("aidash", "aidash-aidata"),
        ("aidata", "aidash-aidata"),
        ("pew", "pew-telemetry"),
        ("dsh-", "dsh-plugins"),
        ("sapphire", "sapphire-notification"),
        ("flightbook", "flightbook-status"),
        ("cycling", "cyclingapp"),
        ("financial", "financial"),
        ("github.io", "learning-and-blog"),
        ("blog", "learning-and-blog"),
    )
    topic_ids = {str(t.get("topic_id")) for t in topics}
    for pfx, tid in prefix_map:
        if pfx in slug_low and tid in topic_ids:
            return tid
    return None


def _topic_bound_domain_skills_count(topic_entry: Mapping[str, Any] | None) -> int:
    if topic_entry is None:
        return 0
    workflow_meta = {
        "workflow-hub",
        "howto",
        "team-lead",
        "m2-dispatcher",
        "personal-m2-assistant",
        "linear-board",
        "issue-brief",
        "grilling",
        "grill-me",
        "codebase-design",
    }
    if str(topic_entry.get("group") or "") == "user-skills":
        return len(topic_entry.get("canonical_skills", [])) + len(topic_entry.get("repo_local_skills", []))
    dom_canonical = [s for s in topic_entry.get("canonical_skills", []) if s not in workflow_meta]
    return len(dom_canonical) + len(topic_entry.get("repo_local_skills", []))


def _topic_hits_orange_or_red_node(
    topic_entry: Mapping[str, Any] | None,
    node_lamp_by_id: Mapping[str, str],
) -> bool:
    if topic_entry is None:
        return False
    return any(
        node_lamp_by_id.get(str(nid)) in {"orange", "red"}
        for nid in topic_entry.get("mapped_node_ids", [])
    )


def collect_bare_chat_gaps(
    *,
    aidata_db: Path | str | None,
    explicit_aidata_db: bool,
    no_aidata: bool,
    window_days: int,
    now_dt: datetime,
    home_dir: Path,
    topic_join_matrix: Mapping[str, Any],
    nodes_and_edges: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Collect Section 5 (`bare_chat_gaps`) from read-only `warehouse.db`."""
    if window_days <= 0:
        raise RadarInputError(f"--window-days must be a positive integer, got {window_days}")

    if no_aidata:
        return _unavailable_bare_chat_payload(
            window_days=window_days,
            reason="disabled_by_no_aidata_flag",
            now_dt=now_dt,
        )

    db_path = Path(aidata_db).expanduser() if aidata_db is not None else None
    if db_path is None or not is_safe_regular_file(db_path):
        if explicit_aidata_db:
            raise RadarInputError(
                f"explicit --aidata-db does not exist or is unreadable: {sanitize_radar_text(str(aidata_db), home_dir=home_dir)}"
            )
        return _unavailable_bare_chat_payload(
            window_days=window_days,
            reason="aidata_warehouse_db_absent",
            now_dt=now_dt,
        )

    try:
        conn = open_readonly_sqlite(db_path)
    except RadarInputError:
        if explicit_aidata_db:
            raise
        return _unavailable_bare_chat_payload(
            window_days=window_days,
            reason="aidata_warehouse_db_unreadable",
            now_dt=now_dt,
        )

    try:
        schema = _existing_tables_and_cols(conn)
        window_start_dt = now_dt - timedelta(days=window_days)
        window_start_iso = format_utc_iso(window_start_dt)
        window_end_iso = format_utc_iso(now_dt)
        window_start_ms = int(window_start_dt.timestamp() * 1000)
        window_end_ms = int(now_dt.timestamp() * 1000)

        topics_list = list(topic_join_matrix.get("topics", []))
        topic_by_id = {str(t["topic_id"]): t for t in topics_list if isinstance(t, Mapping) and t.get("topic_id")}
        node_lamp_by_id = {
            str(n["node_id"]): str(n.get("overall_lamp") or "")
            for n in nodes_and_edges.get("nodes", [])
            if isinstance(n, Mapping) and n.get("node_id")
        }

        bucket_agg: dict[str, dict[str, Any]] = {}
        seen_session_ids: set[str] = set()
        measured_sessions_total = 0
        multica_filtered_count = 0
        unattributed_turn_count = 0
        unattributed_session_count = 0
        unattributed_request_count = 0
        unattributed_sources: set[str] = set()

        # 1. `fact_session_work_summary`: measured session-level skill attribution (`skills_json`)
        #    IMPORTANT: Never select raw `summary_label` text into Python; evaluate Multica boilerplate inside SQL!
        if "fact_session_work_summary" in schema:
            fsws_cols = schema["fact_session_work_summary"]
            has_summary_col = "summary_label" in fsws_cols
            has_source_col = "source" in fsws_cols
            has_goal_col = "goal_id" in fsws_cols
            has_branch_col = "branch_name" in fsws_cols
            has_role_col = "role_key" in fsws_cols
            has_short_col = "session_id_short" in fsws_cols

            multica_expr_parts = ["LOWER(COALESCE(repo_name, '')) LIKE '%multica%'"]
            if has_branch_col:
                multica_expr_parts.append("LOWER(COALESCE(branch_name, '')) LIKE '%multica%'")
            if has_goal_col:
                multica_expr_parts.append("LOWER(COALESCE(goal_id, '')) LIKE '%multica%'")
            if has_summary_col:
                multica_expr_parts.append(
                    "(LOWER(COALESCE(summary_label, '')) LIKE '%multica workspace%' "
                    "OR LOWER(COALESCE(summary_label, '')) LIKE '%heartbeat%')"
                )
            multica_sql = " OR ".join(multica_expr_parts)

            query = f"""
                SELECT
                    COALESCE(session_uid, '') AS session_uid,
                    {"COALESCE(session_id_short, '')" if has_short_col else "''"} AS session_id_short,
                    {"COALESCE(source, 'copilot_cli')" if has_source_col else "'copilot_cli'"} AS source,
                    COALESCE(repo_name, '') AS repo_name,
                    {"COALESCE(branch_name, '')" if has_branch_col else "''"} AS branch_name,
                    {"COALESCE(goal_id, '')" if has_goal_col else "''"} AS goal_id,
                    {"COALESCE(role_key, '')" if has_role_col else "''"} AS role_key,
                    COALESCE(started_at, '') AS started_at,
                    COALESCE(turn_count, 0) AS turn_count,
                    COALESCE(total_tokens, 0) AS total_tokens,
                    CASE
                        WHEN skills_json IS NULL THEN 'NULL'
                        WHEN TRIM(skills_json) IN ('', '[]') THEN 'EMPTY'
                        ELSE 'ATTRIBUTED'
                    END AS skill_state,
                    CASE WHEN ({multica_sql}) THEN 1 ELSE 0 END AS is_multica_boilerplate
                FROM fact_session_work_summary
            """
            for row in conn.execute(query).fetchall():
                started_dt = parse_any_timestamp_utc(row["started_at"])
                if started_dt is None or not (window_start_dt <= started_dt <= now_dt):
                    continue
                src = str(row["source"] or "copilot_cli").strip().lower()
                is_multica = bool(row["is_multica_boilerplate"])
                turns = int(row["turn_count"] or 0)
                tokens = int(row["total_tokens"] or 0)
                skill_state = str(row["skill_state"])
                suid = str(row["session_uid"] or "")
                sshort = str(row["session_id_short"] or "")
                if suid:
                    seen_session_ids.add(suid)
                if sshort:
                    seen_session_ids.add(sshort)

                if src in {"state_db", "raven", "unattributed"} or skill_state == "NULL":
                    unattributed_session_count += 1
                    unattributed_turn_count += max(turns, 1)
                    unattributed_sources.add(src or "state_db")
                    continue

                if is_multica:
                    multica_filtered_count += 1
                    continue

                measured_sessions_total += 1
                if turns < 3 or skill_state != "EMPTY":
                    continue

                slug = _sanitize_repo_or_project_slug(
                    row["repo_name"] or row["goal_id"],
                    home_dir=home_dir,
                )
                mapped_tid = _match_topic_for_slug(
                    slug,
                    raw_branch=str(row["branch_name"] or ""),
                    raw_goal=str(row["goal_id"] or ""),
                    topics=topics_list,
                )
                bucket_key = mapped_tid or slug
                rec = bucket_agg.setdefault(
                    bucket_key,
                    {
                        "bucket_id": bucket_key,
                        "bucket_kind": "m2_topic" if mapped_tid else "repo_slug",
                        "mapped_topic_id": mapped_tid,
                        "session_count": 0,
                        "turn_count": 0,
                        "total_tokens": 0,
                    },
                )
                rec["session_count"] += 1
                rec["turn_count"] += turns
                rec["total_tokens"] += tokens

        # 2. `fact_turn`: aggregate turns by `session_id` for sessions not already in `fact_session_work_summary`
        if "fact_turn" in schema:
            ft_cols = schema["fact_turn"]
            has_source_ft = "source" in ft_cols
            has_attr_ft = "attribution_skill" in ft_cols
            has_snames_ft = "skill_names" in ft_cols
            has_branch_ft = "git_branch" in ft_cols
            has_proj_ft = "project" in ft_cols
            has_in_tok = "input_tokens" in ft_cols
            has_out_tok = "output_tokens" in ft_cols
            has_cread = "cache_read" in ft_cols
            has_cwrite = "cache_creation" in ft_cols

            ft_query = f"""
                SELECT
                    COALESCE(session_id, '') AS session_id,
                    {"COALESCE(source, '')" if has_source_ft else "''"} AS source,
                    {"COALESCE(project, '')" if has_proj_ft else "''"} AS project,
                    {"COALESCE(git_branch, '')" if has_branch_ft else "''"} AS git_branch,
                    COALESCE(ts, '') AS ts,
                    {"attribution_skill" if has_attr_ft else "''"} AS attribution_skill,
                    {"skill_names" if has_snames_ft else "'[]'"} AS skill_names,
                    ({"COALESCE(input_tokens, 0)" if has_in_tok else "0"}
                     + {"COALESCE(output_tokens, 0)" if has_out_tok else "0"}
                     + {"COALESCE(cache_read, 0)" if has_cread else "0"}
                     + {"COALESCE(cache_creation, 0)" if has_cwrite else "0"}) AS turn_tokens
                FROM fact_turn
            """
            per_ft_session: dict[str, dict[str, Any]] = {}
            for row in conn.execute(ft_query).fetchall():
                ts_dt = parse_any_timestamp_utc(row["ts"])
                if ts_dt is None or not (window_start_dt <= ts_dt <= now_dt):
                    continue
                sid = str(row["session_id"] or "").strip()
                if sid and (sid in seen_session_ids or sid[:8] in seen_session_ids):
                    continue
                src_ft = str(row["source"] or "").strip().lower()
                raw_attr = row["attribution_skill"]
                raw_snames = row["skill_names"]
                # Unattributed source check (e.g. state_db / raven or both columns NULL)
                if src_ft in {"state_db", "raven", "unattributed"} or (raw_attr is None and raw_snames is None):
                    unattributed_turn_count += 1
                    unattributed_sources.add(src_ft or "fact_turn_unattributed")
                    continue

                proj_raw = str(row["project"] or "")
                branch_raw = str(row["git_branch"] or "")
                if "multica" in proj_raw.lower() or "multica" in branch_raw.lower():
                    multica_filtered_count += 1
                    continue

                sess_key = sid or f"anon-turn-{len(per_ft_session)}"
                s_rec = per_ft_session.setdefault(
                    sess_key,
                    {
                        "project": proj_raw,
                        "git_branch": branch_raw,
                        "turn_count": 0,
                        "total_tokens": 0,
                        "has_skill": False,
                    },
                )
                s_rec["turn_count"] += 1
                s_rec["total_tokens"] += int(row["turn_tokens"] or 0)
                attr_s = str(raw_attr or "").strip()
                snames_s = str(raw_snames or "").strip()
                if attr_s or (snames_s and snames_s != "[]"):
                    s_rec["has_skill"] = True

            for s_rec in per_ft_session.values():
                measured_sessions_total += 1
                if s_rec["turn_count"] < 3 or s_rec["has_skill"]:
                    continue
                slug = _sanitize_repo_or_project_slug(s_rec["project"], home_dir=home_dir)
                mapped_tid = _match_topic_for_slug(
                    slug,
                    raw_branch=s_rec["git_branch"],
                    raw_goal="",
                    topics=topics_list,
                )
                bucket_key = mapped_tid or slug
                rec = bucket_agg.setdefault(
                    bucket_key,
                    {
                        "bucket_id": bucket_key,
                        "bucket_kind": "m2_topic" if mapped_tid else "repo_slug",
                        "mapped_topic_id": mapped_tid,
                        "session_count": 0,
                        "turn_count": 0,
                        "total_tokens": 0,
                    },
                )
                rec["session_count"] += 1
                rec["turn_count"] += int(s_rec["turn_count"])
                rec["total_tokens"] += int(s_rec["total_tokens"])

        # 3. `fact_request`: gateway-level raw requests without skill attribution (reported strictly separately!)
        if "fact_request" in schema:
            fr_cols = schema["fact_request"]
            if "ts" in fr_cols:
                client_expr = "COALESCE(client, 'gateway')" if "client" in fr_cols else "'gateway'"
                fr_rows = conn.execute(
                    f"""
                    SELECT {client_expr} AS client_name, COUNT(*) AS req_cnt
                    FROM fact_request
                    WHERE (typeof(ts) IN ('integer', 'real') AND ts >= ? AND ts <= ?)
                       OR (typeof(ts) = 'text' AND ts >= ? AND ts <= ?)
                    GROUP BY {client_expr}
                    """,
                    (window_start_ms, window_end_ms, window_start_iso, window_end_iso),
                ).fetchall()
                for fr in fr_rows:
                    cnt = int(fr["req_cnt"] or 0)
                    if cnt > 0:
                        unattributed_request_count += cnt
                        cname = sanitize_radar_text(str(fr["client_name"] or "gateway"), home_dir=home_dir)
                        unattributed_sources.add(f"fact_request:{cname}")

        hotspots: list[dict[str, Any]] = []
        total_bare_sessions = 0
        total_bare_turns = 0
        total_bare_tokens = 0

        for bucket_key, rec in bucket_agg.items():
            s_cnt = int(rec["session_count"])
            t_cnt = int(rec["turn_count"])
            tok_cnt = int(rec["total_tokens"])
            total_bare_sessions += s_cnt
            total_bare_turns += t_cnt
            total_bare_tokens += tok_cnt

            mapped_tid = rec["mapped_topic_id"]
            topic_entry = topic_by_id.get(mapped_tid) if mapped_tid else None
            bound_cnt = _topic_bound_domain_skills_count(topic_entry)
            hits_weak_node = _topic_hits_orange_or_red_node(topic_entry, node_lamp_by_id)
            orthogonal_signal = bool(s_cnt >= 3 and (bound_cnt == 0 or hits_weak_node))

            hotspots.append(
                {
                    "bucket_id": sanitize_radar_text(str(bucket_key), home_dir=home_dir),
                    "bucket_kind": rec["bucket_kind"],
                    "mapped_topic_id": mapped_tid,
                    "session_count": s_cnt,
                    "turn_count": t_cnt,
                    "total_tokens": tok_cnt,
                    "bound_skills_count": bound_cnt,
                    "hits_weak_node": hits_weak_node,
                    "orthogonal_candidate_signal": orthogonal_signal,
                }
            )

        hotspots.sort(key=lambda item: (-item["session_count"], -item["turn_count"], item["bucket_id"]))

        db_mtime = file_mtime_utc(db_path) or now_dt
        freshness = build_freshness_entry(
            status="observed",
            now_dt=now_dt,
            as_of_dt=db_mtime,
            reason="queried_aidata_warehouse_readonly",
            stale_after_days=14,
        )
        payload = {
            "collection_status": freshness["status"],
            "window_days": window_days,
            "window_start": window_start_iso,
            "window_end": window_end_iso,
            "count": total_bare_sessions,
            "confirmed_bare_sessions": {
                "session_count": total_bare_sessions,
                "turn_count": total_bare_turns,
                "total_tokens": total_bare_tokens,
                "measured_sessions_in_window": measured_sessions_total,
                "multica_boilerplate_filtered": multica_filtered_count,
                "min_turns_threshold": 3,
            },
            "unattributed_telemetry": {
                "unattributed_turn_count": unattributed_turn_count,
                "unattributed_session_count": unattributed_session_count,
                "unattributed_request_count": unattributed_request_count,
                "sources": sorted(unattributed_sources),
                "note": "Sources without L1 skill extraction are isolated here and never counted as bare chat.",
            },
            "hotspots": hotspots,
        }
        return payload, freshness
    finally:
        conn.close()
