from __future__ import annotations

from .buddies_secretary_scope_phase1 import *

def _extract_m3_board_in_flight(linear: Iterable[dict[str, Any]] | None, *, by_identifier: dict[str, dict[str, Any]] | None = None, goal_objectives: dict[str, dict[str, Any]] | None = None) -> tuple[bool, list[dict[str, str]]]:
    linear_list = [item for item in (linear or []) if isinstance(item, dict)]
    hubs = [item for item in linear_list if _is_m3_hub_issue(item)]
    if not hubs: return False, []
    by_id = dict(by_identifier or {str(item.get("identifier")): item for item in linear_list if item.get("identifier")})
    objectives = goal_objectives or {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    hub = next((h for h in hubs if str(h.get("identifier") or "") == "TIA-463"), hubs[0])
    desc = str(hub.get("description") or "")
    state = _parse_m2_sync_state(desc)
    rows: list[dict[str, str]] = []; seen: set[tuple[str, str]] = set()
    def _readable_m3_summary(ident: str, topic_clean: str, stage: str) -> str:
        bound = by_id.get(ident) if ident else None
        if isinstance(bound, dict):
            raw_title = _plain(bound.get("title") or "")
            cleaned_title = re.sub(r"^\s*\[Goal\]\s*[A-Za-z0-9][A-Za-z0-9_.-]*(?:[:：]\s*|\s+[—–-]\s+|\s+(?=\S))", "", raw_title, flags=re.I).strip()
            if not cleaned_title or cleaned_title.startswith(("(", "（")):
                cleaned_title = re.sub(r"^\s*\[Goal\]\s*", "", raw_title, flags=re.I).strip()
            if cleaned_title and re.search(r"[一-龥]", cleaned_title):
                return cleaned_title
            obj = _objective_for(bound, objectives)
            if obj and re.search(r"[一-龥]", obj):
                return _humanize_summary(obj, "", limit=40)
            if cleaned_title:
                return _humanize_summary(cleaned_title, obj, limit=40)
        if ident and ident in objectives.get("by_tia", {}):
            obj = str(objectives["by_tia"][ident].get("objective") or "").strip()
            if obj:
                return _humanize_summary(obj, "", limit=40)
        stage_tail = re.sub(r"^(?:[A-Za-z0-9_-]+\s*\([a-z_]+\)\s*(?:\|\s*)?)+", "", stage, flags=re.I).strip(" -·:：,，;")
        if stage_tail and re.search(r"[一-龥]", stage_tail):
            return _truncate_boundary(stage_tail, 40)
        if stage_tail:
            humanized_tail = _humanize_summary(stage_tail, "", limit=40)
            if humanized_tail and humanized_tail != "完成交付":
                return f"{topic_clean}: {humanized_tail}" if topic_clean and not humanized_tail.casefold().startswith(topic_clean.casefold()) else humanized_tail
        topic_labels = {"learning-and-blog": "学习与写博客卡片沉淀", "skills-design": "设计技能契约更新", "skills-workflow": "工作流技能编排推进", "skills-retro-story": "技能复盘与叙事演进"}
        if topic_clean.casefold() in topic_labels:
            return topic_labels[topic_clean.casefold()]
        return ""
    def append_row(host: str, topic: str, session_id: str, issue_raw: str, stage_raw: str, scope: str = "", pane_id: str = "") -> None:
        if _is_m3_work_scope(scope, topic, session_id, issue_raw, stage_raw): return
        if _is_superseded_or_noise(f"{topic} {session_id} {issue_raw} {stage_raw}"): return
        m_tia = re.search(r"\bTIA-\d+\b", str(issue_raw or ""))
        ident = m_tia.group(0) if m_tia and m_tia.group(0) != "TIA-463" else ""
        stage = _clean_m3_stage(stage_raw)
        if re.fullmatch(r"(?:[A-Za-z0-9_-]+\s*\((?:done|completed|canceled|cancelled)\)\s*(?:\|\s*)?)+", stage, re.I): return
        topic_clean = _plain(topic).strip(" -—")
        if topic_clean in {"—", "-"}: topic_clean = ""
        host_clean = _plain(host).strip(" -—")
        if host_clean in {"—", "-"}: host_clean = ""
        session_clean = _plain(session_id).strip(" -—")
        pane_clean = _plain(pane_id).strip(" -—")
        if not (topic_clean or ident or stage): return
        dedup_key = ("issue", ident) if ident else ("topic", f"{topic_clean.casefold()}:{stage.casefold() or session_clean.casefold()}")
        if dedup_key in seen: return
        seen.add(dedup_key)
        rows.append({"host": host_clean, "topic_id": topic_clean, "session_id": session_clean, "pane_id": pane_clean,
                     "issue": ident, "stage_summary": stage, "readable_summary": _readable_m3_summary(ident, topic_clean, stage)})
    has_structured_in_flight = False
    if state is not None:
        devices = state.get("devices")
        if isinstance(devices, dict):
            has_structured_in_flight = True
            for host, shard in devices.items():
                if not isinstance(shard, dict): continue
                for entry in (shard.get("in_flight") if isinstance(shard.get("in_flight"), list) else []):
                    if isinstance(entry, dict):
                        append_row(str(host), str(entry.get("topic_id") or entry.get("slot_id") or ""), str(entry.get("session_id") or entry.get("target") or ""),
                                   str(entry.get("issue") or ""), str(entry.get("summary") or entry.get("m1_stage_summary") or entry.get("title") or ""),
                                   str(entry.get("scope") or ""), str(entry.get("pane_id") or ""))
        if isinstance(state.get("in_flight"), list):
            has_structured_in_flight = True
            for entry in state["in_flight"]:
                if isinstance(entry, dict):
                    append_row(str(entry.get("host") or ""), str(entry.get("topic_id") or entry.get("slot_id") or ""), str(entry.get("session_id") or entry.get("target") or ""),
                               str(entry.get("issue") or ""), str(entry.get("summary") or entry.get("m1_stage_summary") or entry.get("title") or ""),
                               str(entry.get("scope") or ""), str(entry.get("pane_id") or ""))
    if not has_structured_in_flight:
        in_sec = False
        for raw_line in desc.split("<details>", 1)[0].splitlines():
            stripped = raw_line.strip()
            if stripped.startswith("### "):
                in_sec = bool("2.2" in stripped or ("⏳" in stripped and ("non-work" in stripped.casefold() or "非工作" in stripped)))
                continue
            if in_sec and (stripped.startswith("## ") or stripped == "---"): break
            if not in_sec or not stripped.startswith("|") or stripped.count("|") < 5: continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if not cells or all(set(c) <= {"-", ":", " "} for c in cells) or "Host" in cells[0] or "设备" in cells[0]: continue
            host_val = cells[0].strip("` ").strip()
            if not host_val or host_val in {"—", "-"}: continue
            append_row(host_val, cells[1] if len(cells) > 1 else "", cells[2] if len(cells) > 2 else "", cells[3] if len(cells) > 3 else "", cells[4] if len(cells) > 4 else "", "non-work")
    return True, rows
def _hub_structured_rows(hub: dict[str, Any]) -> list[dict[str, Any]]:
    state = _parse_m2_sync_state(str(hub.get("description") or ""))
    if not state: return []
    rows: list[dict[str, Any]] = []
    sources: list[tuple[str, dict[str, Any]]] = [("", state)]
    devices = state.get("devices")
    if isinstance(devices, dict):
        sources.extend((str(h), s) for h, s in devices.items() if isinstance(s, dict))
    for host, container in sources:
        for key in ("in_flight", "recent_completed"):
            entries = container.get(key, [])
            for entry in (entries if isinstance(entries, list) else []):
                if not isinstance(entry, dict) or _is_m3_work_scope(entry.get("scope"), entry.get("topic_id"), entry.get("target_repo"), entry.get("slot_id"), entry.get("summary"), entry.get("title")): continue
                summary = _plain(entry.get("summary") or entry.get("title") or "")
                if not summary or summary.startswith(("{", "[")) or '"label"' in summary or '"workspace_label"' in summary: continue
                if _is_superseded_or_noise(summary) or re.fullmatch(r"(?:[A-Za-z0-9_-]+\s*\([a-z_]+\)\s*(?:\|\s*)?)+", summary, re.I): continue
                ident = str(entry.get("issue") or "")
                has_own_tia = bool(re.fullmatch(r"TIA-\d+", ident))
                hub_ident = str(hub.get("identifier") or "")
                row_ident = ident if has_own_tia else hub_ident
                row_url = (f"https://linear.app/tianpeili/issue/{ident}" if has_own_tia and ident != hub_ident else str(hub.get("url") or ""))
                merged = {k: v for k, v in entry.items() if k not in {"description"}}
                merged.update({"identifier": row_ident, "url": row_url, "project": entry.get("target_repo") or entry.get("topic_id") or "", "repo": entry.get("target_repo") or "", "note": summary, "title": summary, "_hub_kind": key, "_skip_hub_objective": not has_own_tia or ident == hub_ident})
                if host and not merged.get("host"): merged["host"] = host
                rows.append(merged)
    return rows
def _low_signal_summary(text: str) -> bool:
    return bool(re.search(r"(?i)(?:tl 已在 herdr|live work-status\.json refreshed|rebuilt & reinstalled|刷新 work-status 实时数仓快照|完成本地应用重编译安装|skill-retro-[\w-]+|apple-qa-explorer skill built|3 regex boundary findings|merged pr|pr\s+#?\d*\s*merged|all tasks done|r10 at receipts/|quiet-monitor:|status=(?:FIXED_AND_MERGED|HEALTHY_NO_ISSUES|PR_MERGED)|writer\s+r\d+\s+commit|(?:^|[;\s])commit\s+[0-9a-f]{6,}|pre-review-check,\s*audit,\s*eval,\s*verify|strict\s+audit/eval\s+\d+\s+advisories|historical\s+zombie\s+goal\s+cleaned\s+up|zombie\s+goal\s+cleaned\s+up|^\s*\.\s*$)", text))
