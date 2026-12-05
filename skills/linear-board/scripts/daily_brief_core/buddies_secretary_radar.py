from __future__ import annotations

from .buddies_secretary_jobs import *

WORKFLOW_HUB_RADAR_DOMAINS: tuple[dict[str, Any], ...] = (
    {"id": "vitalstride", "label": "VitalStride（运动健康 App）", "repos": ("VitalStride",),
     "keywords": ("vitalstride", "vs-", "训练分化", "动作选择", "workout", "训练页"),
     "fallback": "推进动作分化推荐与真机/TestFlight 训练流验收"},
    {"id": "cyclingapp", "label": "CyclingApp（骑行 & Watch 伴侣）", "repos": ("CyclingApp",),
     "keywords": ("cyclingapp", "cycling-", "骑行", "watch-nav", "海拔曲线"),
     "fallback": "推进骑行暖色盘调优、海拔曲线与模拟器全视口回归"},
    {"id": "aidash", "label": "AIDash（效能与遥测驾驶舱 · SW5）", "repos": ("AIDash",),
     "keywords": ("aidash", "aidata", "双工作台", "驾驶舱", "遥测看板"),
     "fallback": "推进 SW5 日报/配额态势卡片与 aidata L1–L5 指标闭环"},
    {"id": "voxpocket", "label": "VoxPocket（随身语音 & WatchKit）", "repos": ("VoxPocket",),
     "keywords": ("voxpocket", "vp-", "eventkit", "ekreminder", "提醒事项", "watchkit", "voxkit"),
     "fallback": "随时可重启 R4 全端重设计或系统提醒事项双向同步"},
    {"id": "financial", "label": "Financial（个人资产与账单顾问）", "repos": ("Financial",),
     "keywords": ("financial", "bill-advisor", "portfolio-advisor", "asset-screener", "账单诊断", "全天候杠铃"),
     "fallback": "可继续推进月度账单诊断与全天候杠铃持仓再平衡"},
    {"id": "shared-foundations", "label": "Shared Foundations（SDS / 网关 · SW0/SW4）", "repos": ("shared-design-system", "shared-ci", "raven"),
     "keywords": ("shared-design-system", "strata", "shared-ci", "raven", "falcon", "magpie", "saber-design-guardrails", "跨仓组件下沉"),
     "fallback": "推进 Strata 跨端设计令牌对齐与 Falcon/Raven 网关巡检"},
    {"id": "workflows-and-blog", "label": "Engineering Workflows & Blog（SW1–SW3）", "repos": ("user-skills", "leepepe.github.io"),
     "keywords": ("user-skills", "workflow-hub", "自演化回路", "自进化", "leepepe.github.io", "个人技术博客", "skill-retro", "agent-retro", "personal-m2-assistant", "howto"),
     "fallback": "推进 M3/M2/M1 自演化飞轮与个人技术博客知识库发布"},
)
def _git_head_timestamp(repo_dir: Path) -> datetime | None:
    if not (repo_dir / ".git").exists(): return None
    try:
        out = subprocess.check_output(["git", "-C", str(repo_dir), "log", "-1", "--format=%cI"], text=True, stderr=subprocess.DEVNULL, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return _timestamp(out)
def _is_radar_backlog_candidate(issue: dict[str, Any]) -> bool:
    if _is_brief_self_issue(issue) or _is_m3_hub_issue(issue): return False
    state = issue.get("state") or {}
    st_type = str(state.get("type") or "").casefold()
    st_name = str(state.get("name") or "").casefold()
    if st_type in {"completed", "canceled", "cancelled"} or st_name in {"done", "canceled", "cancelled"}: return False
    title = _plain(issue.get("title") or "")
    proj = _plain((issue.get("project") or {}).get("name") or "")
    if not title or title.casefold() == "test" or WORK_RE.search(f"{title} {proj}"): return False
    if re.match(r"^\s*\[(?:Teams|Email(?:\s+Action)?|Agent Retro|Skill Retro|Daily Learn|Root)\b", title, re.I): return False
    is_epic_or_roadmap = bool(re.match(r"^\s*\[(?:Epic|Roadmap|Backlog)\]", title, re.I))
    is_backlog_or_todo = st_type in {"backlog", "unstarted"} or st_name in {"backlog", "todo"}
    return is_epic_or_roadmap or is_backlog_or_todo
def _workflow_hub_radar(target: date, linear_rows: list[dict[str, Any]], commits: list[dict[str, Any]], prs: list[dict[str, Any]], dev_root: Path | None, issue_urls: dict[str, str], use_host_sources: bool) -> list[dict[str, Any]]:
    has_git_repos = bool(dev_root and any((dev_root / repo / ".git").exists() for domain in WORKFLOW_HUB_RADAR_DOMAINS for repo in domain["repos"]))
    backlog_pool = [item for item in linear_rows if _is_radar_backlog_candidate(item)]
    has_domain_backlog = any(
        any(kw.casefold() in f"{iss.get('title') or ''} {(iss.get('project') or {}).get('name') or ''} {iss.get('description') or ''}".casefold() for domain in WORKFLOW_HUB_RADAR_DOMAINS for kw in domain["keywords"])
        for iss in backlog_pool
    )
    if not (use_host_sources or has_git_repos or has_domain_backlog):
        return []
    rows: list[dict[str, Any]] = []
    claimed_backlog_ids: set[str] = set()
    backlog_by_domain: dict[str, list[tuple[int, dict[str, Any]]]] = {d["id"]: [] for d in WORKFLOW_HUB_RADAR_DOMAINS}
    for iss in backlog_pool:
        ident = str(iss.get("identifier") or "").strip()
        title_str = str(iss.get("title") or "")
        title_proj = f"{title_str} {(iss.get('project') or {}).get('name') or ''}".casefold()
        desc_text = str(iss.get("description") or "").casefold()
        is_roadmap = bool(re.match(r"^\s*\[Roadmap\]", title_str, re.I))
        best_domain_id = ""
        best_score = (99, 0)
        for domain in WORKFLOW_HUB_RADAR_DOMAINS:
            title_hits = sum(1 for kw in domain["keywords"] if kw.casefold() in title_proj)
            desc_hits = 0 if is_roadmap else sum(1 for kw in domain["keywords"] if len(kw) >= 5 and kw.casefold() in desc_text)
            if not (title_hits or desc_hits): continue
            rank = 0 if (title_hits and re.match(r"^\s*\[(?:Backlog|Epic)\]", title_str, re.I)) else (1 if title_hits else 2)
            score = (rank, -(title_hits * 3 + desc_hits))
            if score < best_score:
                best_score = score
                best_domain_id = domain["id"]
        if best_domain_id and (not ident or ident not in claimed_backlog_ids):
            if ident: claimed_backlog_ids.add(ident)
            backlog_by_domain[best_domain_id].append((best_score[0], iss))
    for domain in WORKFLOW_HUB_RADAR_DOMAINS:
        latest_dt: datetime | None = None
        domain_has_git = False
        repo_set = {r.casefold() for r in domain["repos"]}
        if dev_root:
            for repo_name in domain["repos"]:
                if (dev_root / repo_name / ".git").exists():
                    domain_has_git = True
                ts = _git_head_timestamp(dev_root / repo_name)
                if ts and (latest_dt is None or ts > latest_dt): latest_dt = ts
        for c in commits:
            if _repo(c.get("repo")).casefold() in repo_set and (ts := _timestamp(c.get("timestamp"))) and (latest_dt is None or ts > latest_dt):
                latest_dt = ts
        for p in prs:
            if _repo(p.get("repo")).casefold() in repo_set and (ts := _timestamp(p.get("merged_at"))) and (latest_dt is None or ts > latest_dt):
                latest_dt = ts
        matched_issues = list(backlog_by_domain.get(domain["id"], []))
        for iss in linear_rows:
            if _is_brief_self_issue(iss) or _is_m3_hub_issue(iss): continue
            haystack = f"{iss.get('title') or ''} {(iss.get('project') or {}).get('name') or ''}".casefold()
            if any(kw.casefold() in haystack for kw in domain["keywords"]):
                ts = _timestamp(iss.get("completedAt"))
                if ts and ts.date() <= target and (latest_dt is None or ts > latest_dt):
                    latest_dt = ts
        if latest_dt is None:
            days = None
            status_text = "⏸️ 待盘点"
        else:
            days = max(0, (target - latest_dt.date()).days)
            status_text = "🔥 推进中（昨日/今日有交付）" if days <= 1 else (f"⏳ 距上次推进 {days} 天" if days <= 5 else f"❄️ 已停滞 {days} 天")
        matched_issues.sort(key=lambda pair: (pair[0], int(pair[1].get("priority") or 4), str(pair[1].get("identifier") or "")))
        backlog_snippets: list[str] = []
        seen_ids: set[str] = set()
        for _, iss in matched_issues:
            ident = str(iss.get("identifier") or "").strip()
            if not ident or ident in seen_ids: continue
            seen_ids.add(ident)
            url = issue_urls.get(ident) or _issue_url(iss, ident) or f"https://linear.app/tianpeili/issue/{ident}"
            issue_urls.setdefault(ident, url)
            clean_t = re.sub(r"^\s*(?:\[(?:Backlog|Epic|Roadmap|Goal|VoxPocket|VitalStride|AIDash|CyclingApp)\]\s*)+", "", _plain(iss.get("title") or ""), flags=re.I)
            clean_t = re.sub(r"^[A-Za-z0-9_.-]+:\s*", "", clean_t).strip()
            clean_t = REFERENCE_RE.sub("", clean_t).strip(" -·:：")
            backlog_snippets.append(f"{_link(ident, url)} {_truncate_boundary(clean_t or ident, 30)}")
            if len(backlog_snippets) >= 2: break
        next_step = "；".join(backlog_snippets) if backlog_snippets else f"👉 {domain['fallback']}"
        rows.append({"id": domain["id"], "domain": domain["label"], "days_since": days, "status": status_text, "next_step": next_step})
    return rows

def _capability_radar_summary(
    *,
    use_host_sources: bool = False,
    capability_radar_path: Path | None = None,
    workflow_hub_radar: list[dict[str, Any]] | None = None,
    read_json_fn: Any = None,
) -> dict[str, int] | None:
    reader = read_json_fn or _read_json
    path = capability_radar_path or (Path.home() / ".local" / "state" / "workflow-hub" / "capability-radar.json" if use_host_sources else None)
    if path is not None:
        raw = reader(Path(path).expanduser())
        counts = ((raw.get("nodes_and_edges") or {}).get("summary_counts") or raw.get("summary_counts")) if isinstance(raw, dict) else None
        if isinstance(counts, dict):
            lamps = counts.get("by_lamp") if isinstance(counts.get("by_lamp"), dict) else {}
            total = int(counts.get("total_nodes") or sum(int(lamps.get(k) or 0) for k in ("green", "yellow", "orange", "red")) or 0)
            if total > 0:
                return {
                    "green": int(lamps.get("green") or 0),
                    "yellow": int(lamps.get("yellow") or 0),
                    "orange": int(lamps.get("orange") or 0),
                    "red": int(lamps.get("red") or 0),
                    "total_nodes": total,
                }
    if workflow_hub_radar:
        total = len(workflow_hub_radar)
        green = sum(1 for r in workflow_hub_radar if isinstance(r, dict) and "🔥" in str(r.get("status") or ""))
        yellow = sum(1 for r in workflow_hub_radar if isinstance(r, dict) and "⏳" in str(r.get("status") or ""))
        red = sum(1 for r in workflow_hub_radar if isinstance(r, dict) and "❄️" in str(r.get("status") or ""))
        return {"green": green, "yellow": yellow, "orange": max(0, total - green - yellow - red), "red": red, "total_nodes": total}
    return None

def _cindy_db_path(cindy_root: Path | None = None) -> Path | None:
    root = (cindy_root or (Path.home() / "Library" / "Application Support" / "CindyGlobal")).expanduser()
    candidates = [path for path in root.glob("cindy-*.db") if path.is_file() and ".bak." not in path.name and not path.name.endswith(".lock.db")]
    return max(candidates, key=lambda path: (path.stat().st_mtime, path.name)) if candidates else None


def _deliver_to_cindy_buddy_db(target: date, markdown: str, cindy_root: Path | None = None, *, read_json_fn: Any = None) -> dict[str, Any]:
    del read_json_fn
    result = {"cindy_delivered": False, **CINDY_DELIVERY_INFO}
    db_path = _cindy_db_path(cindy_root)
    if db_path is None:
        return result
    now_ms = trigger_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    trigger_client_id = f"schedule-delivery:daily-brief-{target.isoformat()}"
    assistant_client_id = f"daily-brief-assistant-{target.isoformat()}"
    try:
        with contextlib.closing(sqlite3.connect(str(db_path), timeout=30)) as conn, conn:
            conn.execute(
                """INSERT INTO sessions (id, title, model, effort, permission_mode, status, created_at, updated_at, agent_kind, source, workspace_kind, last_activity_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET title = excluded.title, updated_at = excluded.updated_at, last_activity_at = excluded.last_activity_at""",
                (CINDY_SESSION_ID, "每日秘书", "gemini-4-argon", "medium", "auto", "active", now_ms, now_ms, "pi", "bot", "project", now_ms),
            )
            conn.execute(
                """INSERT INTO bot_profiles (id, display_name, description, avatar, avatar_color, status, current_version, canonical_session_id, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET display_name = excluded.display_name, avatar = excluded.avatar, canonical_session_id = excluded.canonical_session_id, updated_at = excluded.updated_at""",
                (CINDY_BOT_ID, "每日秘书", "Cindy's Buddies 每日秘书汇总（06:00 CST 自动播报昨日亮点、各 Buddy 日报、定时任务体检、今日学习与待办）", "🗂️", "violet", "active", 1, CINDY_SESSION_ID, now_ms, now_ms),
            )
            conn.execute("INSERT OR IGNORE INTO bot_profile_versions (id, bot_id, version, identity_source, capabilities_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (f"{CINDY_BOT_ID}:v1", CINDY_BOT_ID, 1, "daily-brief", json.dumps({"delivery": "scheduled", "route": "cindy_native_schedule"}), now_ms))
            conn.execute("INSERT OR IGNORE INTO bot_session_links (id, bot_id, session_id, profile_version, role, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (f"{CINDY_BOT_ID}:{CINDY_SESSION_ID}", CINDY_BOT_ID, CINDY_SESSION_ID, 1, "canonical", now_ms))
            for msg_id, c_id, role, body, ts, meta in (
                (f"dbrief_u_{target.strftime('%Y%m%d')}", trigger_client_id, "user",
                 json.dumps({"text": f"[UI_ACTION_TRIGGER] 每日秘书 06:00 CST 自动汇总 ({target.isoformat()})", "images": [], "files": [], "slashCommandRanges": []}, ensure_ascii=False),
                 trigger_ms, json.dumps({"delivery": "turn", "autoReviewUserText": {"kind": "scheduled-continuation"}, "executionModel": {"agentKind": "pi", "model": "gemini-4-argon"}}, ensure_ascii=False)),
                (f"dbrief_a_{target.strftime('%Y%m%d')}", assistant_client_id, "assistant", markdown, trigger_ms + 1000,
                 json.dumps({"model": "gemini-4-argon", "stopReason": "stop", "assistantPhase": "final_answer", "samplingAttemptPending": False, "turnCompleted": True, "replyToClientId": trigger_client_id}, ensure_ascii=False)),
            ):
                cur = conn.execute("UPDATE messages SET content = ?, created_at = ?, agent_meta = ? WHERE id = ? OR (session_id = ? AND client_id = ?)",
                                   (body, ts, meta, msg_id, CINDY_SESSION_ID, c_id))
                if cur.rowcount == 0:
                    conn.execute("INSERT INTO messages (id, client_id, session_id, role, content, created_at, agent_meta) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                 (msg_id, c_id, CINDY_SESSION_ID, role, body, ts, meta))
        return {"cindy_delivered": True, **CINDY_DELIVERY_INFO}
    except (OSError, sqlite3.Error):
        return result

__all__ = [name for name in globals() if not name.startswith("__")]
