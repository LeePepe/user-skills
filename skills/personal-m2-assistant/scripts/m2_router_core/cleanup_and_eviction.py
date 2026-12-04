from __future__ import annotations

from ._imports import *

from .constants_and_paths import _run_command

def _stale_candidates(target: dict[str, Any], sessions: list[dict[str, Any]], domain_map: dict[str, Any]) -> list[dict[str, Any]]:
    """Find only safe-to-close idle Herdr panes for the target topic/repo."""
    topic = _topic_by_id(domain_map).get(_text(target.get("topic_id")))
    match_target = dict(target)
    match_target.pop("session_id", None)
    match_target.pop("sessionId", None)
    matches = _matching_topic_sessions(match_target, topic, sessions, domain_map)
    if not matches:
        return []
    current_pane = _text(os.environ.get("HERDR_PANE_ID"))
    primary_id = _text(target.get("session_id")) if target.get("m2_status") == "EXISTING_M2" else ""
    candidates: list[dict[str, Any]] = []
    idle_primary_assigned = False
    for session in matches:
        if session.get("source") != "herdr" or _text(session.get("status"), "idle").casefold() not in {"idle", "done"}:
            continue
        pane_id = _text(session.get("pane_id"))
        if not pane_id or pane_id == current_pane or _gc_protected(session):
            continue
        is_primary_idle = session.get("session_id") == primary_id or not idle_primary_assigned
        reason = "idle_existing_m2" if is_primary_idle else "duplicate_m2"
        idle_primary_assigned = True
        candidates.append({"session_id": session.get("session_id", ""), "pane_id": pane_id, "title": session.get("title", ""), "status": session.get("status", "idle"), "target_repo": session.get("target_repo", ""), "topic_id": target.get("topic_id", ""), "reason": reason})
    return candidates

def _read_goal_state(session: dict[str, Any], *, handoff_root: str | Path | None = None) -> tuple[bool, str]:
    """Determine effective current completion from structured ledger state."""
    root = Path(handoff_root or os.environ.get("M2_HANDOFF_ROOT") or "~/Development/handoff").expanduser()
    explicit = _text(session.get("handoff_dir"))
    text = "\n".join(_text(session.get(k)) for k in ("target", "title", "summary", "visible_summary", "terminal_title", "linear_issue"))
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit) / "ledger.md")
    if _text(session.get("goal_id")):
        candidates.append(root / _text(session["goal_id"]) / "ledger.md")
    for match in re.finditer(r"(?:~/|/)[^\s`\"'<>|()]*handoff/([^/\s`\"'<>|()]+)", text):
        candidates.append(Path(match.group(0)).expanduser() / "ledger.md")
    if root.is_dir():
        candidates.extend(sorted(root.glob("*/ledger.md")))
    ranked: list[tuple[int, Path, str]] = []
    for path in dict.fromkeys(candidates):
        try:
            ledger = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        score = 100 if explicit and path.parent == Path(explicit).expanduser() else 0
        if path.parent.name and path.parent.name.casefold() in text.casefold():
            score += 30
        linear = re.search(r"\bTIA-\d+\b", ledger, re.I)
        if linear and linear.group(0).casefold() in text.casefold():
            score += 20
        if score or explicit or _text(session.get("goal_id")):
            ranked.append((score, path, ledger))
    for _, path, ledger in sorted(ranked, key=lambda item: item[0], reverse=True)[:1]:
        header = re.search(r"^\s*-?\s*(?:status|状态)\s*[:：]\s*([^\n|]+)", ledger, re.I | re.M)
        header_status = _text(header.group(1)).casefold() if header else ""
        tasks: list[str] = []
        in_tasks = False
        for line in ledger.splitlines():
            if line.startswith("## "):
                in_tasks = line.strip().casefold() == "## tasks"
            if in_tasks and line.startswith("|"):
                cells = [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]
                if len(cells) >= 5 and cells[4] in {"planned", "ready", "in_progress", "done", "blocked", "in_review", "changes_requested"}:
                    tasks.append(cells[4])
        events = [(idx, line) for idx, line in enumerate(ledger.splitlines()) if "EVT=" in line]
        done_idx = max((idx for idx, line in events if re.search(r"EVT=GOAL_DONE", line, re.I)), default=-1)
        later_active = any(idx > done_idx and re.search(r"EVT=(?:READY|IN_PROGRESS|IN_REVIEW|DISPATCHED|INPUT_BLOCKED)|NEED_OWNER_DECISION", line, re.I) for idx, line in events)
        active_status = header_status in {"in_progress", "planned", "ready", "blocked", "in_review", "changes_requested", "reopened", "needs_input"} or bool(re.search(r"need_owner_decision|in review", ledger, re.I))
        active_tasks = any(status != "done" for status in tasks)
        if later_active or active_status or active_tasks:
            return False, f"active_or_reopened:{path.parent.name}"
        if done_idx >= 0 or header_status in {"done", "completed", "complete"}:
            return True, f"ledger:{path.parent.name}"
        if re.search(r"\b(?:Done|Completed)\b", text, re.I):
            return True, f"linear_done:{path.parent.name}"
    if re.search(r"\b(?:Done|Completed)\b", text, re.I) and not re.search(r"in_progress|in review|blocked|needs_input", text, re.I):
        return True, "explicit_done_evidence"
    if session.get("goal_done") is True:
        return True, "session.goal_done"
    return False, "not_effectively_completed"

def _answer_value(value: Any) -> Any:
    if isinstance(value, dict):
        for key in ("noul", "choice", "value", "score", "answer"):
            if key in value:
                return value[key]
    return value


PRIOR_CONTEXT_VALUE_CRITERIA: dict[str, str] = {
    "essential": "Direct rework, bug fix, or acceptance feedback on the exact completed Goal, where prior diffs/decisions are strictly required.",
    "helpful": "Sequential capability or philosophy evolution on the exact same Skill or module family (e.g., refining my-designer UI simplification rules right after adding visual semiotics to my-designer) when context usage is not bloated (<50%).",
    "noise_or_irrelevant": "Shifting to a different Skill, unrelated problem, or independent feature where old turns add noise, OR the session context is bloated (>=50%) or explicitly reset.",
}

_CONTEXT_PERCENT_RE = re.compile(
    r"(?:context\s*(?:\(\s*|\s+usage\s*[:=]?\s*|\s+))(\d{1,3})(?:\.\d+)?\s*%"
    r"|(\d{1,3})(?:\.\d+)?\s*%\s*context\b",
    re.I,
)
_SKILL_SLUG_RE = re.compile(
    r"\b(?:my-designer|design-studio|personal-m2-assistant|m2-dispatcher|team-lead|linear-board|"
    r"issue-brief|skill-contract|skill-retro|agent-retro|retro-loop|story-craft|knowledge-digest|"
    r"deep-research|save-tool|howto|grilling|grill-me|code-review|codebase-design|repo-kit|"
    r"xcode-cli|apple-qa-explorer|ios-concurrency-swiftui|ios-debugging-performance|"
    r"ios-architecture-testing|aidash-metrics|layered-data-warehouse|asset-screener|"
    r"portfolio-advisor|agent-bootstrap|nas-smart-home)\b"
    r"|skills/([a-z0-9][a-z0-9_-]+)",
    re.I,
)


def _extract_context_usage_pct(session: dict[str, Any], visible_text: str = "") -> float | None:
    for key in ("context_usage_pct", "context_percent", "context_pct", "context_usage"):
        raw = session.get(key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            val = float(raw)
            return val * 100.0 if 0.0 < val <= 1.0 and key == "context_usage" else val
        if isinstance(raw, str) and raw.strip():
            cleaned = raw.strip().rstrip("%").strip()
            try:
                return float(cleaned)
            except ValueError:
                pass
    blob = " ".join(
        _text(v)
        for v in (
            visible_text,
            session.get("visible"),
            session.get("visible_text"),
            session.get("summary"),
            session.get("title"),
        )
        if _text(v)
    )
    match = _CONTEXT_PERCENT_RE.search(blob)
    if match:
        pct_str = match.group(1) or match.group(2)
        try:
            return float(pct_str)
        except (TypeError, ValueError):
            return None
    return None


def _extract_skill_or_module_anchors(text: str) -> set[str]:
    anchors: set[str] = set()
    for match in _SKILL_SLUG_RE.finditer(text):
        slug = (match.group(1) or match.group(0)).strip().casefold()
        if slug.startswith("skills/"):
            slug = slug.split("/", 1)[1]
        if slug:
            anchors.add(slug)
    return anchors


def _same_skill_or_module_family(
    target: dict[str, Any],
    session: dict[str, Any],
    message: str,
    recent_session_context: dict[str, Any] | None = None,
) -> bool:
    new_blob = " ".join(_text(v) for v in (message, target.get("sub_prompt"), target.get("skill"), target.get("skill_name")))
    recent_summary = _text((recent_session_context or {}).get("summary"))
    old_blob = " ".join(_text(session.get(k)) for k in ("title", "summary")) + " " + recent_summary
    new_skills = _extract_skill_or_module_anchors(new_blob)
    old_skills = _extract_skill_or_module_anchors(old_blob)
    if new_skills and old_skills:
        return bool(new_skills & old_skills)
    return False

def _core_context_overlap(target: dict[str, Any], session: dict[str, Any], message: str, domain_map: dict[str, Any] | None) -> bool:
    topic = _topic_by_id(domain_map or {}).get(_text(target.get("topic_id"))) if domain_map else None
    terms = (
        list(topic.get("keywords") or [])
        + list(topic.get("aliases") or [])
        + [topic.get("title")]
        if topic else []
    )
    new_text = " ".join(_text(value) for value in (message, target.get("sub_prompt"), target.get("title")))
    old_text = " ".join(_text(session.get(key)) for key in ("title", "summary", "target_repo"))
    new_tokens = {token for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", new_text.casefold()) if len(token) > 1}
    old_tokens = {token for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", old_text.casefold()) if len(token) > 1}
    topic_tokens = {token for value in terms for token in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]{2,}", _text(value).casefold()) if len(token) > 1}
    if topic_tokens:
        new_tokens &= topic_tokens
        old_tokens &= topic_tokens
    return bool(new_tokens & old_tokens)

def _evaluate_m2_context_continuity(
    target: dict[str, Any], session: dict[str, Any], message: str, *,
    domain_map: dict[str, Any] | None = None, mock_jev: Any = None,
    handoff_root: str | Path | None = None, visible_text: str = "",
) -> dict[str, Any]:
    """Strict safety truth table: effective completion AND both unrelatedness answers."""
    old_done, completion_evidence = _read_goal_state(session, handoff_root=handoff_root)
    semantic: dict[str, Any] = {}
    if isinstance(mock_jev, dict):
        semantic = _decision_answers(mock_jev)
    relevant = any(key in semantic for key in ("is_same_goal_continuation", "prior_context_value", "prior_context_value_match"))
    old_goal_id = _text(session.get("goal_id"))
    if not old_goal_id:
        evidence_match = re.search(r"(?:ledger|active_or_reopened):([^\s/]+)", completion_evidence)
        old_goal_id = evidence_match.group(1) if evidence_match else ""
    recent_context = target.get("recent_session_context") if isinstance(target.get("recent_session_context"), dict) else session.get("recent_session_context")
    if isinstance(recent_context, dict):
        recent_session_context = {
            key: recent_context[key]
            for key in ("summary", "turns", "last_session_activity_at")
            if key in recent_context and recent_context[key]
        }
        if isinstance(recent_session_context.get("summary"), str):
            recent_session_context["summary"] = recent_session_context["summary"][:800]
        if isinstance(recent_session_context.get("turns"), list):
            recent_session_context["turns"] = [str(turn)[:400] for turn in recent_session_context["turns"][-4:]]
    else:
        recent_session_context = {}
    context_usage_pct = _extract_context_usage_pct(session, visible_text=visible_text)
    context_bloated = bool(context_usage_pct is not None and context_usage_pct >= 50.0)
    same_skill_evolution = _same_skill_or_module_family(target, session, message, recent_session_context)
    explicit_reset = _is_explicit_new_m2_request(message, target)
    if not relevant and mock_jev is None:
        try:
            jev_path = ROUTER_FILE.resolve().parents[2] / "team-lead" / "scripts" / "jev_client.py"
            spec = importlib.util.spec_from_file_location("m2_router_continuity_jev", jev_path)
            module = importlib.util.module_from_spec(spec); assert spec and spec.loader; spec.loader.exec_module(module)
            questions = {
                "m2_disposition": {
                    "type": "choice",
                    "criteria": {
                        "NEW_M2_EXPLICIT": "The user explicitly asks for a new task, Agent, or discussion.",
                        "NEW_M2_TOPIC_SHIFT": "Unrelated skill or business problem; preserve the active old window and open a new Space.",
                        "REUSE_EXISTING_M2": "Direct continuation OR sequential capability/philosophy refinement on the exact same Skill or module family when context usage is not bloated (<50%).",
                        "REPLACE_STALE_M2": "Old Goal is completed AND the new request shifts to an unrelated skill/problem or context usage is bloated (>=50%).",
                    },
                    "instructions": "Choose the M2 session disposition.",
                },
                "is_same_goal_continuation": {
                    "type": "noul",
                    "instructions": (
                        "Does this request directly continue, refine, or evolve the exact same Goal, Skill, or module "
                        "family from the existing session (when context usage <50%), rather than shifting to an unrelated "
                        "skill or independent feature?"
                    ),
                },
                "prior_context_value": {
                    "type": "choice",
                    "criteria": dict(PRIOR_CONTEXT_VALUE_CRITERIA),
                    "instructions": (
                        "Classify the value of the existing session context for the new request. If the previous Goal "
                        "in this Space is completed and the new request targets the exact same Skill or module family "
                        "for a follow-on capability or philosophy refinement while context usage is not bloated (<50%), "
                        "classify as helpful (do NOT evict as noise_or_irrelevant)."
                    ),
                },
                "prior_context_value_match": {
                    "type": "noul",
                    "instructions": "Is the prior session context essential or helpful for the new request (score >=0.50 for essential/helpful, <0.50 for noise_or_irrelevant)?",
                    "criteria": {
                        "true": "Prior context is essential or helpful (direct continuation or sequential evolution on the same Skill/module with context <50%).",
                        "false": "Prior context is noise_or_irrelevant (different Skill/problem or bloated context >=50%).",
                    },
                },
            }
            result = module.jev_decide({
                "old_goal_id": old_goal_id,
                "old_title": str(session.get("title", ""))[:240],
                "old_summary": str(session.get("summary", ""))[:400],
                "new_message": message[:1600],
                "topic_id": target.get("topic_id", ""),
                "completion_evidence": completion_evidence,
                "context_usage_pct": context_usage_pct,
                "context_bloated": context_bloated,
                "same_skill_or_module_family": same_skill_evolution,
                "recent_session_context": recent_session_context,
                "sub_prompt": str(target.get("sub_prompt") or message)[:1600],
            }, questions, agent_role="personal-m2-assistant", timeout_sec=1.5)
            semantic = _decision_answers(result) if isinstance(result, dict) else {}
        except (OSError, ImportError, TypeError, AssertionError):
            semantic = {}
    raw_same = _answer_value(semantic.get("is_same_goal_continuation"))
    try:
        same_score = float(raw_same) if raw_same is not None else None
    except (TypeError, ValueError):
        same_score = None
    value = _text(_answer_value(semantic.get("prior_context_value"))).lower() or None
    disposition = _text(_answer_value(semantic.get("m2_disposition"))).upper()
    if disposition not in {"NEW_M2_EXPLICIT", "NEW_M2_TOPIC_SHIFT", "REUSE_EXISTING_M2", "REPLACE_STALE_M2"}:
        disposition = ""
    match = _answer_value(semantic.get("prior_context_value_match"))
    preserve_same_skill = bool(same_skill_evolution and not context_bloated and not explicit_reset and disposition != "NEW_M2_EXPLICIT")
    if preserve_same_skill and value in {None, "noise_or_irrelevant"}:
        value = "helpful"
        if disposition in {"", "REPLACE_STALE_M2", "NEW_M2_TOPIC_SHIFT"}:
            disposition = "REUSE_EXISTING_M2"
    valid = same_score is not None and 0 <= same_score <= 1 and value in {"essential", "helpful", "noise_or_irrelevant"}
    match_conflict = False
    if match is not None:
        if isinstance(match, bool):
            match_conflict = match
        elif isinstance(match, (int, float)) and not isinstance(match, bool):
            threshold = 0.50 if value == "noise_or_irrelevant" and same_score is not None and same_score < 0.50 else 0.35
            match_conflict = not (0 <= float(match) < threshold)
        elif _text(match).casefold() in {"true", "yes", "essential", "helpful"}:
            match_conflict = True
        elif _text(match).casefold() not in {"", "false", "no", "noise_or_irrelevant"}:
            try:
                numeric_match = float(_text(match))
            except (TypeError, ValueError):
                match_conflict = True
            else:
                threshold = 0.50 if value == "noise_or_irrelevant" and same_score is not None and same_score < 0.50 else 0.35
                match_conflict = not (0 <= numeric_match < threshold)
    protected = _has_active_visible_tail(visible_text) or _gc_protected(session)
    zero_core_overlap = bool(
        not preserve_same_skill
        and same_score is not None
        and same_score < 0.55
        and not _core_context_overlap(target, session, message, domain_map)
    )
    unrelated = bool(
        not protected
        and not preserve_same_skill
        and (
            disposition in {"NEW_M2_TOPIC_SHIFT", "REPLACE_STALE_M2"}
            or zero_core_overlap
            or (valid and value == "noise_or_irrelevant" and not match_conflict and same_score < 0.50)
            or (context_bloated and old_done and same_score is not None and same_score < 0.70)
        )
    )
    if explicit_reset or (disposition == "NEW_M2_EXPLICIT" and not old_done):
        action = "NEW_M2_EXPLICIT"
        status = "NEW_M2"
    elif (unrelated or disposition == "NEW_M2_EXPLICIT") and old_done:
        action = "REPLACE_STALE_M2"
        status = "NEW_M2"
    elif unrelated:
        action = "NEW_M2_TOPIC_SHIFT"
        status = "NEW_M2"
    else:
        action = "REUSE_EXISTING_M2"
        status = "EXISTING_M2"
    return {
        "m2_action": action,
        "m2_status": status,
        "m2_disposition": disposition or ("REPLACE_STALE_M2" if action == "REPLACE_STALE_M2" else action),
        "old_goal_done": old_done,
        "completion_evidence": completion_evidence,
        "context_usage_pct": context_usage_pct,
        "context_bloated": context_bloated,
        "same_skill_evolution": same_skill_evolution,
        "is_same_goal_continuation": same_score,
        "prior_context_value": value,
        "prior_context_value_match": match,
        "semantic_evidence_valid": valid,
        "semantic_unrelated": unrelated,
        "zero_core_overlap": zero_core_overlap,
        "eviction_reason": (
            "completed_goal_context_bloated"
            if action == "REPLACE_STALE_M2" and context_bloated
            else "completed_goal_and_jev_unrelatedness"
            if action == "REPLACE_STALE_M2"
            else "preserve_old_window_topic_shift"
            if action == "NEW_M2_TOPIC_SHIFT"
            else "preserve_same_skill_evolution"
            if preserve_same_skill
            else "conservative_reuse"
        ),
        "stale_session_id": _text(session.get("session_id")),
        "stale_pane_id": _text(session.get("pane_id")),
    }

def _gc_protected(rec: dict[str, Any]) -> bool:
    if _text(rec.get("source")).lower() == "cindy":
        status = _text(rec.get("agent_status") or rec.get("status")).lower()
        return is_cindy_m3_session(rec) or status in {"working", "running", "blocked", "needs_input"} or _has_active_visible_tail(_text(rec.get("visible") or rec.get("visible_text")))
    pane = _text(rec.get("pane_id") or rec.get("paneId"))
    status = _text(rec.get("agent_status") or rec.get("status")).lower()
    hay = " ".join(_text(rec.get(k)) for k in ("workspace_label", "workspaceLabel", "space", "label", "title", "name"))
    return pane in {_text(os.environ.get("HERDR_PANE_ID")), "w1:p1", "w2J:p1"} or re.search(r"Cindy|大总管", hay, re.I) is not None or status in {"working", "running", "blocked", "needs_input"} or _has_active_visible_tail(_text(rec.get("visible") or rec.get("visible_text")))

def discover_gc_candidates(records: Iterable[dict[str, Any]], *, handoff_root: str | Path | None = None) -> list[dict[str, Any]]:
    records = [dict(r) for r in records if isinstance(r, dict)]
    candidates: list[dict[str, Any]] = []
    for rec in records:
        if _gc_protected(rec):
            continue
        pane = _text(rec.get("pane_id") or rec.get("paneId"))
        if not pane:
            continue
        status = _text(rec.get("agent_status") or rec.get("status"), "idle").lower()
        background = _herdr_background(rec)
        done, evidence = _read_goal_state(rec, handoff_root=handoff_root)
        workspace_ids = {_text(rec.get("workspace_id") or rec.get("workspaceId")), _text(rec.get("workspace_label") or rec.get("workspaceLabel"))}
        prefix = pane.split(":", 1)[0]
        active_child = any(
            other is not rec and (
                (workspace_ids - {""}) & {_text(other.get("workspace_id") or other.get("workspaceId")), _text(other.get("workspace_label") or other.get("workspaceLabel"))}
                or _text(other.get("pane_id") or other.get("paneId")).split(":", 1)[0] == prefix
            ) and (
                _text(other.get("agent_status") or other.get("status")).lower() in {"working", "running", "blocked", "needs_input"}
                or _has_active_visible_tail(_text(other.get("visible") or other.get("visible_text")))
            ) for other in records
        )
        if background and (status == "done" or done) and status in {"idle", "done", "exited", "stopped"} and not active_child:
            candidates.append({"category":"orphan_m1", "reason":"orphan_completed_m1", "pane_id":pane, "session_id":_session_id(rec), "title":_text(rec.get("title") or rec.get("name")), "completion_evidence":evidence})
        elif _looks_like_m2(rec, "herdr") and status in {"idle", "done"}:
            if done:
                candidates.append({"category":"completed_goal_m2", "reason":"completed_goal_m2", "pane_id":pane, "session_id":_session_id(rec), "title":_text(rec.get("title") or rec.get("name")), "completion_evidence":evidence, "topic_id":_text(rec.get("topic_id"))})
    groups: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        if _looks_like_m2(rec, "herdr") and not _gc_protected(rec) and _text(rec.get("agent_status") or rec.get("status"), "idle").lower() in {"idle", "done"}:
            space = _text(rec.get("workspace_label") or rec.get("workspaceLabel") or rec.get("space") or rec.get("target_repo") or rec.get("repo"), "M2").casefold()
            topic = _text(rec.get("topic_id") or rec.get("topicId") or rec.get("target_repo") or rec.get("repo"), "unknown").casefold()
            groups.setdefault(f"{space}|{topic}", []).append(rec)
    for key, group in groups.items():
        classified = {c.get("pane_id"): c for c in candidates if c.get("pane_id")}
        eligible = [rec for rec in group if classified.get(_text(rec.get("pane_id") or rec.get("paneId")), {}).get("reason") != "completed_goal_m2"]
        for rec in eligible[1:]:
            pane = _text(rec.get("pane_id") or rec.get("paneId"))
            if pane and not any(c.get("pane_id") == pane for c in candidates):
                candidates.append({"category":"duplicate_m2", "reason":"duplicate_m2", "pane_id":pane, "session_id":_session_id(rec), "title":_text(rec.get("title") or rec.get("name")), "topic_id":_text(rec.get("topic_id")), "space":key})
    return candidates

def _prune_closed_slots(state_path: Path | None, receipts: list[dict[str, Any]]) -> list[str]:
    if state_path is None:
        return []
    closed = [r for r in receipts if r.get("ok") and not r.get("skipped") and not r.get("simulated")]
    if not closed:
        return []
    pruned: list[str] = []
    def prune(state: dict[str, Any]) -> dict[str, Any]:
        kept = []
        for slot in state.get("slots", []):
            slot_pane = _text(slot.get("pane_id"))
            slot_sid = _text(slot.get("session_id") or slot.get("target"))
            match = next(
                (
                    r for r in closed
                    if (
                        (slot_pane and _text(r.get("pane_id")) == slot_pane)
                        or (not slot_pane and not _text(r.get("pane_id")) and slot_sid and _text(r.get("session_id")) == slot_sid)
                    )
                ),
                None,
            )
            if match and (not _text(match.get("session_id")) or not _text(slot.get("session_id")) or _text(match.get("session_id")) == _text(slot.get("session_id"))):
                pruned.append(_text(slot.get("slot_id") or slot.get("pane_id") or slot.get("session_id")))
            else:
                kept.append(slot)
        state["slots"] = kept
        return state
    _with_locked_supervision_state(state_path, prune)
    return pruned

def run_gc(
    records: Iterable[dict[str, Any]],
    *,
    approve: bool = False,
    state_file: str | Path | None = None,
    handoff_root: str | Path | None = None,
    plan_file: str | Path | None = None,
    apply_receipt_file: str | Path | None = None,
    sync_linear: bool = False,
    no_sync_linear: bool = False,
    hub_issue: str | None = None,
    local_hostname: str | None = None,
    linear_runner: CommandRunner | None = None,
    hub_issue_payload: dict[str, Any] | None = None,
    runner: CommandRunner = _run_command,
) -> dict[str, Any]:
    candidates = discover_gc_candidates(records, handoff_root=handoff_root)
    receipts = []
    if approve:
        for candidate in candidates:
            try:
                receipts.append({**candidate, **_close_herdr_pane(candidate, runner=runner)})
            except RouterError as error:
                receipts.append({**candidate, "ok": False, "error": str(error)})
    state_path = _resolve_supervision_state_path(state_file, plan_file=plan_file, apply_receipt_file=apply_receipt_file, persist_by_default=True) if approve else None
    pruned = _prune_closed_slots(state_path, receipts)
    result: dict[str, Any] = {"ok": True, "approved": approve, "dry_run": not approve, "gc_candidates": candidates, "closed_receipts": receipts, "pruned_state_slots": pruned}
    should_sync, sync_reason = _should_trigger_linear_sync(
        sync_linear=sync_linear,
        no_sync_linear=no_sync_linear,
        auto_trigger=bool(approve),
        state_path=state_path,
        linear_runner=linear_runner,
        hub_issue_payload=hub_issue_payload,
    )
    if should_sync:
        board_state = _with_locked_supervision_state(state_path, lambda s: s)
        board_rollup = _compute_board_rollup(board_state)
        cache_path = _resolve_cross_device_cache_path(state_file, plan_file=plan_file, apply_receipt_file=apply_receipt_file)
        result["linear_sync"] = sync_cross_device_hub(
            board_rollup,
            hub_issue=hub_issue,
            local_hostname=local_hostname,
            cache_path=cache_path,
            linear_runner=linear_runner,
            hub_issue_payload=hub_issue_payload,
        )
    elif approve or sync_linear or no_sync_linear:
        result["linear_sync"] = {"ok": False, "updated": False, "skipped_reason": sync_reason}
    return result
