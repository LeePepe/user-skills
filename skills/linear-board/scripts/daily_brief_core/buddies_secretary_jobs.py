from __future__ import annotations

from .buddies_secretary_scope import *

def _buddy_rows(target: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]], ledger_active: list[dict[str, Any]], issue_urls: dict[str, str], aidash_jobs_root: Path | None, goal_objectives: dict[str, dict[str, Any]] | None = None, linear_titles: dict[str, str] | None = None) -> list[dict[str, Any]]:
    goal_objectives = goal_objectives or {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    linear_titles = linear_titles or {}
    yesterday = target - timedelta(days=1)
    grouped: dict[str, dict[str, Any]] = {}
    candidates: list[tuple[int, dict[str, Any]]] = []
    def add(items: Iterable[dict[str, Any]], tier: int, *, is_pr_source: bool = False, is_active_source: bool = False) -> None:
        for item in items:
            if not isinstance(item, dict): continue
            text = str(item.get("note") or item.get("subject") or item.get("title") or item.get("summary") or item.get("goal") or item.get("goal_id") or "完成交付")
            if _is_superseded_or_noise(text): continue
            item_tier = 12 if _low_signal_summary(text) and not is_pr_source else tier
            candidates.append((item_tier, {**item, "_buddy_text": text, "_is_pr_source": is_pr_source, "_is_active_source": is_active_source}))
    add((item for item in linear if _is_linear_done(item, yesterday)), 30)
    add((item for item in prs if not item.get("merged_at") or _on_date(item.get("merged_at"), yesterday)), 45, is_pr_source=True)
    for item in events:
        if item.get("timestamp") and not _on_date(item.get("timestamp"), yesterday): continue
        event_text = " ".join(str(item.get(key) or "") for key in ("EVT", "note", "title", "summary", "ref", "pr"))
        if re.search(r"(?i)\bstatus=HEALTHY_NO_ISSUES\b", event_text) or _is_superseded_or_noise(event_text): continue
        event_kind = str(item.get("EVT") or "").upper()
        tier = 35 if event_kind == "PR_MERGED" or re.search(r"(?<!\w)#\d+", event_text) else 28 if event_kind in {"DONE", "GOAL_DONE"} else 20
        add([item], tier)
    add((item for item in commits if not item.get("timestamp") or _on_date(item.get("timestamp"), yesterday)), 15)
    m3_has_hub = any(_is_m3_hub_issue(hub) for hub in linear)
    add((item for item in ledger_active if not (m3_has_hub and item.get("group") == "active")), 18, is_active_source=True)
    for hub in linear:
        if _is_m3_hub_issue(hub): add(_hub_structured_rows(hub), 18)
    if aidash_jobs_root:
        status = _read_json(aidash_jobs_root / "aidata-digest" / "work-status.json")
        goals = status.get("goals", []) if isinstance(status, dict) else []
        add((goal for goal in goals if isinstance(goal, dict) and not goal.get("is_unassigned_bucket") and (_on_date(goal.get("latest_activity_at"), yesterday) or _on_date(goal.get("latest_activity_at"), target))), 18)
    for tier, item in candidates:
        raw_space = _space(item)
        if not raw_space: continue
        space = re.sub(r"-v\d+(?:[-.]\d+)*$", "", _consolidate_buddy_space(raw_space), flags=re.I)
        row = grouped.setdefault(space, {"space": space, "refs": [], "summaries": [], "slugs": set(), "has_yesterday": False, "pr_count": 0, "high_impact_pr": False})
        if not item.get("_is_active_source"): row["has_yesterday"] = True
        is_pr = bool(item.get("_is_pr_source"))
        if is_pr:
            row["pr_count"] += 1
            if not item.get("_metrics_unavailable") and (int(item.get("changed_files") or 0) >= 6 or int(item.get("additions") or 0) >= 180):
                row["high_impact_pr"] = True
        text, slug = str(item.get("_buddy_text") or "完成交付"), str(item.get("goal") or item.get("goal_id") or "")
        pr_bonus = min(14, int(item.get("number") or 0) % 100 // 8 + (6 if re.search(r"(?i)(?:absorb 18|return bridge|saber design|4-orb|3-layer)", text) else 0)) if is_pr else 0
        for ref in _refs(item, issue_urls):
            is_pr_ref = ref.startswith("[#")
            ref_tier = (tier + pr_bonus + (5 if is_pr_ref else 0)) if is_pr else (tier - 10 if re.match(r"^\[[0-9a-f]{7,40}\]\(", ref) else tier)
            row["refs"].append((ref_tier, ref))
        obj_hint = "" if item.get("_skip_hub_objective") else _objective_for(item, goal_objectives, linear_titles)
        pr_direct = _humanize_summary(text, "", limit=65) if is_pr else ""
        if is_pr and "🌟" in pr_direct:
            summary = pr_direct
        else:
            summary = _humanize_summary(text, obj_hint, limit=65)
            if is_pr and pr_direct and re.search(r"[一-龥]", pr_direct) and pr_direct != "完成交付" and pr_direct != summary:
                row["summaries"].append((tier + pr_bonus - 2, pr_direct))
        summary_tier = 12 if _low_signal_summary(summary) else (tier + pr_bonus + (6 if "🌟" in summary else 0))
        row["summaries"].append((summary_tier, summary))
        if slug and text == slug: row["slugs"].add(summary)
    result = []
    circled = ("①", "②", "③")
    for space in sorted(grouped, key=str.casefold):
        row = grouped[space]
        substantive = any(tier >= 15 for tier, _ in row["summaries"])
        summaries = sorted(row["summaries"], key=lambda value: (-value[0], value[1].casefold()))
        refs = sorted(row["refs"], key=lambda value: (-value[0], value[1].casefold()))
        if substantive:
            summaries = [value for value in summaries if value[0] >= 15]
            refs = [value for value in refs if value[0] >= 15]
        informative = [value for value in summaries if value[1] not in row["slugs"] and not REFLESS_BASELINE_NOISE_RE.search(value[1])]
        summary_values = sorted(informative or [value for value in summaries if value[1] not in row["slugs"]] or summaries, key=lambda value: (-value[0], value[1].casefold()))
        selected: list[str] = []
        for _, value in summary_values:
            value = value.strip(" .。;；,，-")
            if not value or value in selected or value.casefold() in {item.casefold() for item in selected}: continue
            if any(value.casefold() in existing.casefold() or existing.casefold() in value.casefold() for existing in selected): continue
            candidate_join = "；".join([*selected, _truncate_boundary(value, 55)])
            if len(candidate_join) > 105 and selected: break
            selected.append(_truncate_boundary(value, 55))
            if len(selected) >= 3: break
        if selected and (row["pr_count"] >= 3 or (row["pr_count"] >= 2 and any("🌟" in s for s in selected))) and not any("🌟" in s for s in selected):
            selected[0] = f"🌟 亮点：{selected[0]}"
        if len(selected) >= 2:
            numbered = [f"{circled[idx]} {item}" for idx, item in enumerate(selected[:3])]
            final_summary = _truncate_boundary("；".join(numbered), 110)
        else:
            final_summary = _truncate_boundary(selected[0] if selected else "完成交付", 110)
        final_refs = list(dict.fromkeys(value for _, value in refs))[:4]
        if not final_refs and REFLESS_BASELINE_NOISE_RE.search(final_summary): continue
        result.append({"space": space, "refs": final_refs, "summary": final_summary})
    return result
def _read_json(path: Path | None) -> Any:
    if not path: return None
    try: return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): return None
def _status_label(entry: dict[str, Any], job_id: str = "") -> str:
    statuses = {str(entry.get(key) or "").casefold() for key in ("status", "lastResult", "result", "coverage", "coverage_status")}
    if statuses & {"failed", "failure", "error", "❌ 失败"} or entry.get("ok") is False or entry.get("lastExitCode", 0) not in (None, 0): return "❌ 失败"
    drift = entry.get("drift") or entry.get("degraded") or entry.get("has_drift")
    if job_id in {"local-herdr-worktree-gc", "autopilot-health-watchdog", "spec-code-drift-patrol"}:
        drift = drift or (entry.get("actionable") and entry.get("items")) or re.search(r"(?:发现 [1-9]\d* 项.*漂移|生命体征未通过|源采集降级)", str(entry.get("summary") or ""))
    return "⚠️ 降级" if (drift or statuses & {"degraded", "fallback", "warning", "warn", "⚠️ 降级"}) else "✅ 成功"
def _job_summary(entry: dict[str, Any]) -> str:
    duration = f"{entry['durationSec']}s" if entry.get("durationSec") is not None else entry.get("duration") or entry.get("duration_ms") or entry.get("elapsed")
    summary = entry.get("summary") or entry.get("overviewMd") or entry.get("lastSummary") or entry.get("detail") or entry.get("message") or entry.get("title") or (f"精选 {entry['delivered_count']} 项" if entry.get("delivered_count") is not None else "") or entry.get("lastResult") or "完成"
    return _summary((f"{duration} · " if duration is not None else "") + _plain(summary), 50)
def _state_on_date(state: dict[str, Any], target: date) -> bool:
    return _on_date(state["sourceAsOf"], target) if state.get("sourceAsOf") else any(_on_date(state.get(key), target) for key in ("lastDeliveredDate", "lastRunAt", "updatedAt"))
def _jobs(target: date, linear: list[dict[str, Any]], patrol_digest: dict[str, Any] | None, digest_buffer_path: Path | None, aidash_jobs_root: Path | None, use_host_sources: bool) -> list[dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    if isinstance(patrol_digest, dict):
        entries.update({str(k): v for k, v in patrol_digest.items() if isinstance(v, dict)})
    buffer = _read_json(digest_buffer_path)
    if isinstance(buffer, dict) and isinstance((selected := (buffer.get("entries") or {}).get(target.isoformat())), dict):
        entries.update({str(k): v for k, v in selected.items() if isinstance(v, dict)})
    series = []
    if aidash_jobs_root:
        for job_id in AIDASH_JOB_IDS:
            state = _read_json(aidash_jobs_root / job_id / "state.json")
            if isinstance(state, dict) and _state_on_date(state, target): entries[job_id] = state
        work_status = _read_json(aidash_jobs_root / "aidata-digest" / "work-status.json")
        series = work_status.get("time_series", []) if isinstance(work_status, dict) else []
    for issue in linear:
        title = str(issue.get("title") or "")
        if f"[Agent Retro {target.isoformat()}]" in title or f"[Skill Retro] {target.isoformat()}" in title:
            entries.setdefault("agent-retro-diagnostic" if "Agent Retro" in title else "skills-roi-diagnostic", issue)
    watchdog = entries.get("autopilot-health-watchdog")
    if isinstance(watchdog, dict):
        for job_id, aliases in (("aidata-digest", ("aidata",)), ("daily-learning", ("daily-learn", "daily-learning")), ("skills-roi-diagnostic", ("skill-retro",)), ("agent-retro-diagnostic", ("agent-retro",))):
            alerts = [item for item in watchdog.get("items", []) if isinstance(item, dict) and any(alias in str(item.get("what") or "") for alias in aliases)]
            historical = {"status": "degraded" if alerts else "success", "summary": "；".join(str(item.get("why") or item.get("what")) for item in alerts) if alerts else "历史日期由健康巡检回读"}
            if alerts or job_id != "aidata-digest" or not series: entries.setdefault(job_id, historical)
    for day in (target, target - timedelta(days=1)):
        if sample := next((row for row in series if isinstance(row, dict) and row.get("day") == day.isoformat()), None):
            entries.setdefault("aidata-digest", {"summary": f"历史数仓 {day.isoformat()}：完成 {sample.get('goals_completed', 0)} Goals"}); break
    return [{"job": j, "status": _status_label(entries[j], j), "summary": _job_summary(entries[j])} for j in JOB_IDS + AIDASH_JOB_IDS if isinstance(entries.get(j), dict)] if entries else []
def _frontmatter_and_body(text: str) -> tuple[dict[str, str], str]:
    if not (match := re.match(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", text, re.S)): return {}, text
    return {k.strip(): v.strip().strip("'\"") for line in match.group(1).splitlines() for k, sep, v in [line.partition(":")] if sep}, match.group(2)
def _is_blog_published(front_or_item: dict[str, Any], slug: str, dev_root: Path | None) -> bool:
    if str(front_or_item.get("blog_published") or "").strip().casefold() != "true": return False
    blog_root = dev_root / "leepepe.github.io" / "learn" if dev_root else None
    return not (blog_root and blog_root.is_dir()) or (blog_root / slug / "index.html").is_file()
def _learning(target: date, dev_root: Path | None, aidash_jobs_root: Path | None, linear: list[dict[str, Any]], issue_urls: dict[str, str], use_host_sources: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    learn_issues = [issue for issue in linear if f"[Daily Learn {target.isoformat()}]" in str(issue.get("title") or "")]
    learn_issue = next(iter(learn_issues), {})
    learn_id = str(learn_issue.get("identifier") or "")
    learn_url = _issue_url(learn_issue, learn_id) if learn_id else ""
    blog_root = dev_root / "leepepe.github.io" / "learn" if dev_root else None
    for root in ([dev_root / "Personal" / "knowledge-vault" / folder for folder in ("concepts", "craft")] if dev_root else []):
        if not root.exists(): continue
        for path in sorted(root.glob("*.md")):
            try: front, body = _frontmatter_and_body(path.read_text(encoding="utf-8"))
            except OSError: continue
            if front.get("updated") != target.isoformat(): continue
            title = front.get("title") or path.stem.replace("-", " ").title()
            tldr_match = re.search(r"##\s*⚡\s*一句话本质（TL;DR）\s*\n(?:>\s*)?([^\n]+)", body)
            tldr = tldr_match.group(1).strip() if tldr_match else "学习卡片已更新"
            source_url = next((_safe_url(front.get(key)) for key in ("source_repo", "source_url", "source") if _safe_url(front.get(key))), "")
            if _is_blog_published(front, path.stem, dev_root):
                url, category = _safe_url(front.get("published_url") or front.get("url")) or f"https://leepepe.github.io/learn/{path.stem}", "已发博客"
            else:
                url = source_url
                links = [x for x in (_link("原文", source_url), _link(learn_id, learn_url) if source_url else "") if x]
                category = "待发博客 · " + " / ".join(links) if links else "待发博客 · 本地卡片"
            rows.append({"title": _summary(title, 55), "url": url, "tldr": _summary(tldr, 55), "category": category, "refs": []})
    for issue in learn_issues:
        identifier = str(issue.get("identifier") or "")
        if any(row["title"].casefold() == _summary(issue.get("title"), 55).casefold() for row in rows): continue
        description = re.sub(r"\A(?:\s*<!--[^\n]*-->\s*\n?)+", "", str(issue.get("description") or "")).strip()
        first_line = next((ln.strip() for ln in description.splitlines() if ln.strip() and not ln.strip().startswith("<!--")), "Linear 学习事项")
        rows.append({"title": _summary(str(issue.get("title") or "Daily Learn").replace(f"[Daily Learn {target.isoformat()}]", "").strip(), 55), "url": _issue_url(issue, identifier), "tldr": _summary(first_line, 55), "category": _link(identifier, _issue_url(issue, identifier)) if identifier else "Linear", "refs": []})
    if use_host_sources and aidash_jobs_root and isinstance((state := _read_json(aidash_jobs_root / "daily-learning" / "state.json")), dict) and _state_on_date(state, target):
        state_items = list(state.get("items")) if isinstance(state.get("items"), list) else []
        if not state_items and isinstance(state.get("overviewMd"), str):
            raw_ov = re.sub(r"\A\s*#[^\n]*\n+", "", state["overviewMd"]).strip()
            try: state_items = [t for t in (json.loads(raw_ov).get("topics") or []) if isinstance(t, dict)]
            except (ValueError, AttributeError): state_items = []
        for item in state_items:
            if not isinstance(item, dict): continue
            title_s = _summary(item.get("title") or item.get("question") or "Daily Learning", 55)
            if any(row["title"].casefold() == title_s.casefold() for row in rows): continue
            url = _safe_url(item.get("url"))
            if (match := re.fullmatch(r"https://leepepe\.github\.io/learn/([^/?#]+)", url)) and not (blog_root and blog_root.is_dir() and (blog_root / match.group(1) / "index.html").is_file()): url = ""
            url = url or _safe_url(item.get("source_uri") or item.get("source_url")) or learn_url or ("https://leepepe.github.io/learn/" if blog_root and (blog_root / "index.html").is_file() else "")
            tldr_raw = item.get("tldr") or item.get("summary") or ((item.get("learning_brief") or {}).get("why_now") if isinstance(item.get("learning_brief"), dict) else "") or item.get("why_now") or "学习输出已生成"
            rows.append({"title": title_s, "url": url, "tldr": _summary(tldr_raw, 55), "category": "Daily Learning", "refs": []})
    return rows

__all__ = [name for name in globals() if not name.startswith("__")]
