from __future__ import annotations

from ._imports import *

DEFAULT_JSON_MAX_BYTES = 12_288
COMPACT_JSON_MAX_BYTES = 4_096

_PROTECTED_STRING_KEYS = {
    "sub_prompt",
    "instruction",
    "message",
    "topic_id",
    "target_repo",
    "session_id",
    "m2_action",
    "m2_status",
    "slot_id",
    "task_label",
}


def _json_size(payload: Any) -> int:
    return len(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _clip_budget_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    if max_bytes <= 3:
        return raw[:max_bytes].decode("utf-8", errors="ignore")
    return raw[: max_bytes - 3].decode("utf-8", errors="ignore") + "..."


def _compact_session(session: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "session_id", "topic_id", "target_repo", "title", "status", "agent_status",
        "phase", "source", "cwd", "workspace_id", "workspace_label", "pane_id",
        "herdr_target", "updated_at", "last_activity_at",
    )
    return {k: session.get(k) for k in keys if k in session}


def _compact_hit(hit: dict[str, Any]) -> dict[str, Any]:
    keys = ("doc_id", "title", "score", "jev_score", "path", "goal_id", "owned_paths")
    compact = {k: hit.get(k) for k in keys if k in hit}
    if isinstance(compact.get("owned_paths"), list):
        compact["owned_paths"] = compact["owned_paths"][:4]
    return compact


def _compact_target(target: dict[str, Any], *, compact_mode: bool) -> None:
    if isinstance(target.get("rag_hits"), list):
        hits = [h for h in target["rag_hits"] if isinstance(h, dict)]
        target["rag_hits_count"] = len(hits)
        target["rag_hits"] = [_compact_hit(h) for h in hits[: (1 if compact_mode else 2)]]
    if isinstance(target.get("context_pass"), dict):
        ctx = target["context_pass"]
        target["context_pass"] = {
            "enabled": bool(ctx.get("enabled")),
            "rag_hits_count": len([h for h in (ctx.get("rag_hits") or []) if isinstance(h, dict)]),
            "has_recent_session_context": bool(ctx.get("recent_session_context")),
            "hint_bytes": len(str(ctx.get("rag_context_hint") or "").encode("utf-8")),
        }
    if target.get("recent_session_context") is not None:
        payload = target["recent_session_context"]
        if isinstance(payload, (list, tuple)):
            target["recent_session_context"] = {"type": "list", "count": len(payload)}
        elif isinstance(payload, dict):
            target["recent_session_context"] = {"type": "dict", "keys": sorted(list(payload.keys()))[:8]}
        else:
            target["recent_session_context"] = {"type": type(payload).__name__}
    if isinstance(target.get("cleanup_candidates"), list):
        candidates = [c for c in target["cleanup_candidates"] if isinstance(c, dict)]
        target["cleanup_candidates_count"] = len(candidates)
        target["cleanup_candidates"] = candidates[: (1 if compact_mode else 2)]
    if isinstance(target.get("candidate_sessions"), list):
        sessions = [s for s in target["candidate_sessions"] if isinstance(s, dict)]
        target["candidate_sessions_count"] = len(sessions)
        target["candidate_sessions"] = [_compact_session(s) for s in sessions[: (1 if compact_mode else 2)]]


def _compact_board_rollup(board: dict[str, Any], *, compact_mode: bool) -> None:
    def compact_slot(slot: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "slot_id", "topic_id", "target_repo", "session_id", "status", "raw_status",
            "workspace_id", "workspace_label", "linear_issue", "blocked_reason", "m1_progress",
        )
        out = {k: slot.get(k) for k in keys if k in slot}
        if "m1_progress" in out and isinstance(out["m1_progress"], str):
            out["m1_progress"] = _clip_budget_utf8(out["m1_progress"], 120 if compact_mode else 240)
        return out

    slots = [s for s in (board.get("slots") or []) if isinstance(s, dict)]
    board["slot_count"] = len(slots)
    board["slots"] = [compact_slot(s) for s in slots[: (3 if compact_mode else 8)]]
    board["slots_truncated"] = max(0, len(slots) - len(board["slots"]))

    for key in ("running_targets", "completed_targets"):
        values = [v for v in (board.get(key) or []) if isinstance(v, str)]
        board[f"{key}_count"] = len(values)
        board[key] = values[: (3 if compact_mode else 8)]
        if len(values) > len(board[key]):
            board[f"{key}_truncated"] = len(values) - len(board[key])
    for key in ("running_labels", "completed_labels", "blocked_labels"):
        values = [v for v in (board.get(key) or []) if isinstance(v, str)]
        if not values:
            continue
        board[f"{key}_count"] = len(values)
        board[key] = values[: (3 if compact_mode else 8)]
        if len(values) > len(board[key]):
            board[f"{key}_truncated"] = len(values) - len(board[key])

    if isinstance(board.get("in_flight_details"), list):
        details = [d for d in board["in_flight_details"] if isinstance(d, dict)]
        board["in_flight_count"] = len(details)
        board["in_flight_details"] = details[: (3 if compact_mode else 8)]


def _cap_strings(payload: Any, *, limit: int, skip_keys: set[str] | None = None) -> Any:
    skip = skip_keys or set()
    if isinstance(payload, dict):
        out: dict[str, Any] = {}
        for key, value in payload.items():
            if isinstance(value, str) and key not in skip:
                out[key] = _clip_budget_utf8(value, limit)
            else:
                out[key] = _cap_strings(value, limit=limit, skip_keys=skip)
        return out
    if isinstance(payload, list):
        return [_cap_strings(v, limit=limit, skip_keys=skip) for v in payload]
    return payload


def bounded_json_payload(
    payload: dict[str, Any],
    *,
    max_bytes: int | None = None,
    compact_mode: bool = False,
    full: bool = False,
) -> dict[str, Any]:
    if full:
        return payload
    budget = int(max_bytes if max_bytes is not None else (COMPACT_JSON_MAX_BYTES if compact_mode else DEFAULT_JSON_MAX_BYTES))
    work = copy.deepcopy(payload)

    if isinstance(work.get("discovery"), dict):
        discovery = work["discovery"]
        sessions = [s for s in (discovery.get("sessions") or []) if isinstance(s, dict)]
        discovery["session_count"] = len(sessions)
        discovery["sessions"] = [_compact_session(s) for s in sessions[: (2 if compact_mode else 6)]]
        if len(sessions) > len(discovery["sessions"]):
            discovery["sessions_truncated"] = len(sessions) - len(discovery["sessions"])
        if isinstance(discovery.get("workspaces"), list):
            ws = [w for w in discovery["workspaces"] if isinstance(w, dict)]
            discovery["workspace_count"] = len(ws)
            discovery["workspaces"] = ws[: (2 if compact_mode else 4)]
        if isinstance(discovery.get("warnings"), list):
            warnings = [str(w) for w in discovery["warnings"]]
            discovery["warnings"] = warnings[: (2 if compact_mode else 4)]

    if isinstance(work.get("reuse_manifest"), dict):
        if len(work["reuse_manifest"].get("must_reuse_skills") or []) > 4:
            work["reuse_manifest"]["must_reuse_skills"] = work["reuse_manifest"]["must_reuse_skills"][:4]
        if len(work["reuse_manifest"].get("must_reuse_scripts") or []) > 3:
            work["reuse_manifest"]["must_reuse_scripts"] = work["reuse_manifest"]["must_reuse_scripts"][:3]

    for target in [t for t in (work.get("targets") or []) if isinstance(t, dict)]:
        _compact_target(target, compact_mode=compact_mode)

    top_list_limit = 3 if compact_mode else 8
    for key, value in list(work.items()):
        if not isinstance(value, list) or len(value) <= top_list_limit:
            continue
        work[f"{key}_count"] = len(value)
        work[key] = value[:top_list_limit]
        work[f"{key}_truncated"] = len(value) - len(work[key])

    if isinstance(work.get("receipts"), list):
        for receipt in [r for r in work["receipts"] if isinstance(r, dict)]:
            prompt = receipt.get("prompt")
            if isinstance(prompt, str):
                receipt["prompt_bytes"] = len(prompt.encode("utf-8"))
                receipt["prompt"] = _clip_budget_utf8(prompt, 320 if compact_mode else 720)

    if isinstance(work.get("board_rollup"), dict):
        _compact_board_rollup(work["board_rollup"], compact_mode=compact_mode)

    for key, cap in (
        ("preview_markdown", 1024 if compact_mode else 2048),
        ("summary_markdown", 1024 if compact_mode else 2048),
        ("unified_rollup_markdown", 1024 if compact_mode else 2048),
    ):
        if isinstance(work.get(key), str):
            work[key] = _clip_budget_utf8(work[key], cap)
    if isinstance(work.get("board_rollup"), dict) and isinstance(work["board_rollup"].get("unified_rollup_markdown"), str):
        work["board_rollup"]["unified_rollup_markdown"] = _clip_budget_utf8(
            work["board_rollup"]["unified_rollup_markdown"],
            1024 if compact_mode else 2048,
        )

    work = _cap_strings(work, limit=160 if compact_mode else 320, skip_keys=_PROTECTED_STRING_KEYS)
    if _json_size(work) <= budget:
        return work

    for key in ("preview_markdown", "summary_markdown", "unified_rollup_markdown"):
        if isinstance(work.get(key), str):
            work[key] = _clip_budget_utf8(work[key], 256)
    if isinstance(work.get("board_rollup"), dict):
        work["board_rollup"]["slots"] = []
        work["board_rollup"]["in_flight_details"] = []
        work["board_rollup"]["running_targets"] = []
        work["board_rollup"]["completed_targets"] = []

    work = _cap_strings(work, limit=96 if compact_mode else 160, skip_keys=_PROTECTED_STRING_KEYS)
    if _json_size(work) <= budget:
        return work

    work["output_budget"] = {
        "applied": True,
        "budget_bytes": budget,
        "payload_bytes_estimate": _json_size(payload),
        "truncated": True,
    }
    if _json_size(work) <= budget:
        return work

    essential_target_keys = {
        "topic_id", "target_repo", "sub_prompt", "wave_order", "m2_action", "m2_status",
        "session_id", "space", "slot_id", "task_label", "target_workspace_id",
    }
    if isinstance(work.get("targets"), list):
        compact_targets: list[dict[str, Any]] = []
        for target in [t for t in work["targets"] if isinstance(t, dict)]:
            compact_targets.append({k: target.get(k) for k in essential_target_keys if k in target})
        work["targets"] = compact_targets
    for key in (
        "discovery",
        "board_rollup",
        "running_labels",
        "completed_labels",
        "blocked_labels",
        "running_targets",
        "completed_targets",
        "blocked_targets",
        "in_flight_details",
        "slots",
        "remote_devices",
        "backlog",
        "watchdog_tasks",
        "target_issue_writes",
        "cleanup_receipts",
        "pruned_cleanup_slots",
        "post_apply_sync_task",
        "post_apply_sync_cmd",
        "linear_sync",
        "receipts",
        "preview_markdown",
        "summary_markdown",
        "unified_rollup_markdown",
    ):
        if key in work and _json_size(work) > budget:
            work.pop(key, None)

    work = _cap_strings(work, limit=72, skip_keys=_PROTECTED_STRING_KEYS)
    if _json_size(work) > budget and isinstance(work.get("targets"), list) and len(work["targets"]) > 3:
        work["targets_count"] = len(work["targets"])
        work["targets"] = work["targets"][:3]
        work["output_budget"]["targets_truncated"] = True
    return work
