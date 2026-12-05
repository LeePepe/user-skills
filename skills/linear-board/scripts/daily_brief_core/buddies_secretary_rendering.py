from __future__ import annotations

from .buddies_secretary_radar import *
from .proactive_distillation import render_proactive_distillation_section

def collect_and_render_buddies_secretary(target: date, linear: Iterable[dict[str, Any]] | None = None, commits: Iterable[dict[str, Any]] | None = None, events: Iterable[dict[str, Any]] | None = None, prs: Iterable[dict[str, Any]] | None = None, ledger_active: Iterable[dict[str, Any]] | None = None, *, dev_root: Path | None = None, aidash_jobs_root: Path | None = None, digest_buffer_path: Path | None = None, patrol_digest: dict[str, Any] | None = None, issue_urls: dict[str, str] | None = None, use_host_sources: bool | None = None) -> tuple[str, dict[str, Any]]:
    linear_rows = [item for item in (linear or []) if isinstance(item, dict)]
    commit_rows = [item for item in (commits or []) if isinstance(item, dict)]
    event_rows = [item for item in (events or []) if isinstance(item, dict)]
    pr_rows = [item for item in (prs or []) if isinstance(item, dict)]
    active_rows = [item for item in (ledger_active or []) if isinstance(item, dict)]
    issue_urls = dict(issue_urls or {})
    for item in linear_rows:
        identifier = str(item.get("identifier") or "")
        if re.fullmatch(r"TIA-\d+", identifier) and _issue_url(item, identifier):
            issue_urls.setdefault(identifier, _issue_url(item, identifier))
    host_defaults = use_host_sources is True or bool(dev_root and dev_root.expanduser() == Path.home() / "Development")
    if use_host_sources is None:
        use_host_sources = bool(aidash_jobs_root or host_defaults)
    if use_host_sources and aidash_jobs_root is None:
        aidash_jobs_root = Path.home() / "Library" / "Application Support" / "AIDash" / "jobs"
    if use_host_sources and host_defaults and digest_buffer_path is None and patrol_digest is None:
        digest_buffer_path = Path.home() / ".local" / "share" / "multica-loops" / "daily-digest-buffer.json"
    yesterday = target - timedelta(days=1)
    goal_objectives = _goal_objectives(dev_root)
    linear_titles = {}
    for item in linear_rows:
        if _is_m3_hub_issue(item) or re.match(r"^\s*\[(?:Epic|Root|M2-Sync)\]", str(item.get("title") or ""), re.I): continue
        identifier = str(item.get("identifier") or "")
        title = re.sub(r"^\s*\[(?:Goal|Epic)\]\s*[A-Za-z0-9_-]+\s*:\s*", "", str(item.get("title") or "")).strip()
        if re.search(r"[一-龥]", title) and re.fullmatch(r"TIA-\d+", identifier):
            linear_titles[identifier] = title
    highlights = _highlights(yesterday, linear_rows, commit_rows, event_rows, pr_rows, issue_urls, goal_objectives, linear_titles, use_host_sources=bool(use_host_sources))
    buddies = _buddy_rows(target, linear_rows, commit_rows, event_rows, pr_rows, active_rows, issue_urls, aidash_jobs_root, goal_objectives, linear_titles)
    radar = _workflow_hub_radar(target, linear_rows, commit_rows, pr_rows, dev_root, issue_urls, bool(use_host_sources) and host_defaults)
    learning = _learning(target, dev_root, aidash_jobs_root, linear_rows, issue_urls, bool(use_host_sources))
    jobs = _jobs(target, linear_rows, patrol_digest, digest_buffer_path, aidash_jobs_root, bool(use_host_sources))
    if learning and not any(row["job"] == "daily-learning" for row in jobs):
        jobs.append({"job": "daily-learning", "status": "✅ 成功", "summary": f"历史学习输出回读：{len(learning)} 项"})
    lines = [f"## 🗂️ 每日秘书汇总（Cindy's Buddies Daily · {target:%m-%d}）", "", f"**🤖 各 Buddy 工作日报（{yesterday:%m-%d}）**", ""]
    if buddies:
        lines += ["| Buddy / Space | 关联单据 / PR | 工作进展与产出 |", "|---|---|---|"]
        lines += [f"| `{_plain(row['space'])}` | {' / '.join(row['refs']) or '—'} | {_plain(row['summary'])} |" for row in buddies]
    else:
        lines.append("_无_")
    if radar:
        lines += ["", "**🧭 /workflow-hub 全域推进与 Backlog 雷达**", "", "| 领域 / 方向 | 推进状态（距上次更新） | 之前推进 / 可继续的 Backlog 与下一步 |", "|---|---|---|"]
        lines += [f"| `{_plain(row['domain'])}` | {_plain(row['status'])} | {row['next_step']} |" for row in radar]
    lines += ["", f"**⏱️ 本机定时任务体检（{target:%m-%d} 00:00–06:00 CST）**", ""]
    if jobs:
        healthy_count = sum(1 for row in jobs if row["status"] == "✅ 成功")
        abnormal_jobs = [row for row in jobs if row["status"] != "✅ 成功"]
        if not abnormal_jobs: lines.append(f"- ✅ **全部正常（{healthy_count}/{len(jobs)} 项通过）**")
        else:
            lines += [f"- ✅ **{healthy_count}/{len(jobs)} 项正常**（仅列异常/降级项）：", "", "| 定时任务 | 状态 | 耗时 / 摘要 |", "|---|---|---|"]
            lines += [f"| `{_plain(row['job'])}` | {row['status']} | {_plain(row['summary'])} |" for row in abnormal_jobs]
    else: lines.append("_无_")
    lines += ["", f"**📚 今日学习链接（{target:%m-%d}）**", ""]
    if learning:
        for row in learning:
            category = str(row["category"]) if ("](" in str(row["category"]) or str(row["category"]).startswith(("待发博客", "已发博客"))) else _summary(row["category"], 55)
            lines.append(f"- **{_link(row['title'], row['url']) or _plain(row['title'])}**（{category}）：{_plain(row['tldr'])}")
    else:
        lines.append("_无_")
    payload = {"target": target.isoformat(), "yesterday": yesterday.isoformat(), "highlights": highlights, "buddies": buddies, "workflow_hub_radar": radar, "jobs": jobs, "learning": learning, "use_host_sources": bool(use_host_sources)}
    return "\n".join(lines), payload
def build_secretary_markdown(title_or_target: str | date, todos_or_title: list[dict[str, Any]] | str, buddies_or_todos: str | list[dict[str, Any]], buddies_section_or_issue: str | dict[str, Any] | None = None, linear_issue: dict[str, Any] | None = None, issue_urls: dict[str, str] | None = None, *, proactive_cards: list[dict[str, Any]] | None = None, proactive_ready_count: int | None = None) -> str:
    if isinstance(title_or_target, date):
        title, todos = str(todos_or_title), (buddies_or_todos if isinstance(buddies_or_todos, list) else [])
        buddies_section = str(buddies_section_or_issue or "") if isinstance(buddies_section_or_issue, str) else ""
    else:
        title, todos, buddies_section = str(title_or_target), (todos_or_title if isinstance(todos_or_title, list) else []), str(buddies_or_todos or "")
        if isinstance(buddies_section_or_issue, dict) and linear_issue is None: linear_issue = buddies_section_or_issue
    issue_urls = issue_urls or {}
    linked_refs = lambda value: re.sub(r"(?<![A-Za-z0-9_\[])TIA-\d+(?![A-Za-z0-9_\]])", lambda match: _link(match.group(0), issue_urls.get(match.group(0)) or f"https://linear.app/tianpeili/issue/{match.group(0)}"), str(value or ""))
    issue_identifier = str((linear_issue or {}).get("identifier") or "")
    issue_url = (issue_urls.get(issue_identifier, "") or _safe_url((linear_issue or {}).get("url")) or (_issue_url(linear_issue, issue_identifier) if issue_identifier else "")) if linear_issue else ""
    labels = {"needs": "🚨 待你拍板（Needs Decision）", "active": "🔨 在途跟进（In Progress）", "planned": "📌 今日计划（Planned & Learn）", "recommended": "💡 昨日完结顺推（Recommended Next-Hop）"}
    lines = [f"# {title}", *([f"> 📋 **Linear 日报原单**：{_link(issue_identifier or 'Daily Brief', issue_url)}"] if issue_url else []), "", "## 🎯 今日 Todo 摘要", ""]
    seq = 0
    for group, heading in labels.items():
        group_items = [item for item in todos if isinstance(item, dict) and item.get("group") == group]
        selected = group_items[: (5 if group == "active" else 3)]
        if not selected: continue
        if lines and lines[-1].startswith("- **"): lines.append("")
        overflow_note = f"（前 {len(selected)}/{len(group_items)} 项）" if len(group_items) > len(selected) else ""
        lines += [f"**{heading}{overflow_note}**", ""]
        for item in selected:
            seq += 1
            orig_num = item.get("number", seq)
            num_badge = f"[{seq}]" if orig_num == seq else f"[{seq} · 原单 #{orig_num}]"
            summary = _plain(item.get("full_summary") or item.get("summary") or item.get("text") or "待处理")
            refs = [item["ref"]] if isinstance(item.get("ref"), str) else (item.get("ref") if isinstance(item.get("ref"), list) else [])
            stage_items = [_plain(s) for s in (item.get("stages") or []) if _plain(s)] if group == "active" and isinstance(item.get("stages"), list) else []
            cleaned_refs = [linked_refs(c) for raw_ref in refs if (c := " / ".join(p.strip() for p in str(raw_ref).split(" / ") if p.strip() and (not stage_items or _plain(p.strip()) not in set(stage_items))))]
            ref_text = " / ".join(cleaned_refs)
            if stage_items:
                stage_text = " / ".join(f"`{s}`" for s in dict.fromkeys(stage_items))
                ref_text = f"{ref_text} · {stage_text}" if ref_text else stage_text
            url_match = re.search(r"(?:https?://|file:///)[^\s)>]+", str(item.get("action") or ""))
            direct_url = _safe_url(item.get("url")) or _safe_url(url_match.group(0) if url_match else "")
            if direct_url and not (re.search(r"\]\(" + re.escape(direct_url) + r"\)", ref_text) or (urlsplit(direct_url).hostname == "linear.app" and re.search(r"\[TIA-\d+\]\(", ref_text))):
                ref_text = f"{ref_text} · {_link('打开', direct_url)}" if ref_text else _link("打开", direct_url)
            if group == "needs":
                guide = f"👉 点「打开」看原邮件，回复 `@bot {orig_num}` 批准执行" if "outlook.office.com" in direct_url else "👉 点单据查看阻塞点并拍板"
            elif group == "active":
                pane_hint = _plain(item.get("m3_pane") or item.get("m3_topic") or "")
                guide = f"👉 在 Herdr `{pane_hint}` 窗格继续跟进" if pane_hint else "👉 在 Herdr 对应窗格继续跟进"
            elif group == "planned":
                guide = f"👉 回复 `@bot {orig_num}` 启动推进"
            else:
                guide = f"👉 回复 `@bot {orig_num}` 或在对应项目验收"
            lines.append(f"- **{num_badge} {_short(summary, 55)}**" + (f" · {ref_text}" if ref_text else "") + f" · {guide}")
    proactive_md = render_proactive_distillation_section(proactive_cards or [], ready_total=proactive_ready_count)
    if proactive_md: lines += ["", proactive_md]
    if buddies_section: lines += ["", buddies_section.strip()]
    return "\n".join(lines).strip() + "\n"
def _cindy_db_path(cindy_root: Path | None = None) -> Path | None:
    root = (cindy_root or (Path.home() / "Library" / "Application Support" / "CindyGlobal")).expanduser()
    candidates = [path for path in root.glob("cindy-*.db") if path.is_file() and ".bak." not in path.name and not path.name.endswith(".lock.db")]
    return max(candidates, key=lambda path: (path.stat().st_mtime, path.name)) if candidates else None
def _deliver_to_cindy_buddy_db(target: date, markdown: str, cindy_root: Path | None = None) -> dict[str, Any]:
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
def publish_buddy_brief(
    target: date, *, title: str, markdown: str, linear_issue: dict[str, Any] | None = None,
    space_label: str = "buddies-daily", agent_name: str = "m2-buddies-daily-r1",
    cwd: Path | None = None, jobs_root: Path | None = None, dispatch_script: Path | None = None,
    cindy_root: Path | None = None, dry_run: bool = False, force: bool = False, runner: Any | None = None,
) -> dict[str, Any]:
    del title, linear_issue, cwd, dispatch_script, runner
    dedup_key = f"daily-brief-{target.isoformat()}"
    base = {"buddy_space": space_label, "buddy_agent": agent_name, "dedup_key": dedup_key, "route": "cindy_native_schedule", "herdr_spawn_disabled": True}
    if dry_run: return {"ok": True, "dry_run": True, **base, "created": False, **{"cindy_delivered": False, **CINDY_DELIVERY_INFO}}
    root = (jobs_root or (Path.home() / "Library" / "Application Support" / "AIDash" / "jobs")).expanduser()
    daily_dir = root / "daily-brief"
    state_path = daily_dir / "state.json"
    try:
        prior = _read_json(state_path)
        if isinstance(prior, dict) and prior.get("lastDeliveredDate") == target.isoformat() and not force and prior.get("cindyDelivered"):
            return {"ok": True, "skipped": "already_delivered", **base, "cindy_delivered": True, **CINDY_DELIVERY_INFO}
        cindy_info = _deliver_to_cindy_buddy_db(target, markdown, cindy_root) if cindy_root is not None or jobs_root is None else {"cindy_delivered": False, **CINDY_DELIVERY_INFO}
        if isinstance(prior, dict) and prior.get("lastDeliveredDate") == target.isoformat() and not force and not cindy_info["cindy_delivered"]:
            return {"ok": True, "skipped": "already_delivered", **base, **cindy_info}
        daily_dir.mkdir(parents=True, exist_ok=True)
        latest_path = daily_dir / "latest-buddy-brief.md"
        latest_path.write_text(markdown, encoding="utf-8")
        archive_path = daily_dir / "archive" / f"{target.isoformat()}.md"
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        archive_path.write_text(markdown, encoding="utf-8")
        state = {
            "lastResult": "success",
            "lastDeliveredDate": target.isoformat(),
            "buddySpace": space_label,
            "buddyAgent": agent_name,
            "route": "cindy_native_schedule",
            "herdr_spawn_disabled": True,
            "cindyDelivered": cindy_info["cindy_delivered"],
        }
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "created": True, **base, **cindy_info}
    except (OSError, ValueError, TypeError):
        return {"ok": False, "error": "Buddy snapshot write failed", **base, "cindy_delivered": False, **CINDY_DELIVERY_INFO}
