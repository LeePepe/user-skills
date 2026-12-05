from __future__ import annotations

from .buddies_secretary_radar import *
from .proactive_distillation import render_proactive_distillation_section


def collect_and_render_buddies_secretary(target: date, linear: Iterable[dict[str, Any]] | None = None, commits: Iterable[dict[str, Any]] | None = None, events: Iterable[dict[str, Any]] | None = None, prs: Iterable[dict[str, Any]] | None = None, ledger_active: Iterable[dict[str, Any]] | None = None, *, dev_root: Path | None = None, aidash_jobs_root: Path | None = None, digest_buffer_path: Path | None = None, patrol_digest: dict[str, Any] | None = None, issue_urls: dict[str, str] | None = None, use_host_sources: bool | None = None, capability_radar_path: Path | None = None) -> tuple[str, dict[str, Any]]:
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
    cap_summary = _capability_radar_summary(use_host_sources=bool(use_host_sources) and host_defaults, capability_radar_path=capability_radar_path, workflow_hub_radar=radar, read_json_fn=_read_json)
    closed_items = _closed_items_for_secretary(yesterday, linear_rows, pr_rows, buddies, issue_urls, goal_objectives, linear_titles)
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
    payload = {"target": target.isoformat(), "yesterday": yesterday.isoformat(), "highlights": highlights, "buddies": buddies, "closed_items": closed_items, "workflow_hub_radar": radar, "capability_radar_summary": cap_summary, "jobs": jobs, "learning": learning, "use_host_sources": bool(use_host_sources)}
    return "\n".join(lines), payload


def build_secretary_markdown(title_or_target: str | date, todos_or_title: list[dict[str, Any]] | str, buddies_or_todos: str | list[dict[str, Any]], buddies_section_or_issue: str | dict[str, Any] | None = None, linear_issue: dict[str, Any] | None = None, issue_urls: dict[str, str] | None = None, *, proactive_cards: list[dict[str, Any]] | None = None, proactive_ready_count: int | None = None, buddies_daily: dict[str, Any] | None = None, completed_items: list[dict[str, Any]] | None = None, capability_radar_summary: dict[str, Any] | None = None) -> str:
    del proactive_ready_count
    if isinstance(title_or_target, date):
        title, raw_todos = str(todos_or_title), (buddies_or_todos if isinstance(buddies_or_todos, list) else [])
        buddies_section = str(buddies_section_or_issue or "") if isinstance(buddies_section_or_issue, str) else ""
    else:
        title, raw_todos, buddies_section = str(title_or_target), (todos_or_title if isinstance(todos_or_title, list) else []), str(buddies_or_todos or "")
        if isinstance(buddies_section_or_issue, dict) and linear_issue is None: linear_issue = buddies_section_or_issue
    issue_urls = dict(issue_urls or {})
    todos = [item for item in raw_todos if isinstance(item, dict) and not _is_personal_secretary_work_todo(item)]
    valid_proactive_cards = [c for c in (proactive_cards or []) if isinstance(c, dict) and len(c.get("lines") or []) == 3 and not _is_personal_secretary_work_todo(c)][:3]
    linked_refs = lambda value: _linkify_unlinked_tia(value, issue_urls, link_fn=_link)
    issue_identifier = str((linear_issue or {}).get("identifier") or "")
    issue_url = (issue_urls.get(issue_identifier, "") or _safe_url((linear_issue or {}).get("url")) or (_issue_url(linear_issue, issue_identifier) if issue_identifier else "")) if linear_issue else ""
    parsed_closed, parsed_jobs, parsed_learning = _parse_legacy_buddies_section(buddies_section)
    bd = buddies_daily if isinstance(buddies_daily, dict) else {}
    raw_closed = completed_items if completed_items is not None else (bd.get("closed_items") or bd.get("buddies") or parsed_closed)
    closed_rows = [r for r in (raw_closed or []) if isinstance(r, dict) and not _is_personal_secretary_work_todo(r)]
    jobs = [r for r in (bd.get("jobs") if isinstance(bd.get("jobs"), list) else parsed_jobs) if isinstance(r, dict) and not WORK_RE.search(str(r.get("job") or ""))]
    learning = [r for r in (bd.get("learning") if isinstance(bd.get("learning"), list) else parsed_learning) if isinstance(r, dict)]
    cap_summary = capability_radar_summary or bd.get("capability_radar_summary") or _capability_radar_summary(use_host_sources=False, workflow_hub_radar=bd.get("workflow_hub_radar") if isinstance(bd.get("workflow_hub_radar"), list) else None)
    needs_items = [item for item in todos if item.get("group") == "needs"]
    active_items = [item for item in todos if item.get("group") == "active"]
    planned_rec_items = [item for item in todos if item.get("group") in {"planned", "recommended"}]
    d1_total = len(needs_items) + len(valid_proactive_cards)
    d2_all = active_items + planned_rec_items
    d2_total = len(d2_all)
    d3_total = len(closed_rows)
    healthy_jobs = sum(1 for r in jobs if str(r.get("status") or "") == "✅ 成功")
    abnormal_jobs = [r for r in jobs if str(r.get("status") or "") != "✅ 成功"]
    radar_str = f"{cap_summary['green']}/{cap_summary['total_nodes']}" if (isinstance(cap_summary, dict) and int(cap_summary.get("total_nodes") or 0) > 0) else "未采集"
    jobs_str = f"{healthy_jobs}/{len(jobs)} ({round(healthy_jobs * 100 / len(jobs))}%)" if jobs else "未采集"
    proactive_note = f"（含 {len(valid_proactive_cards)} 项沉淀审批）" if valid_proactive_cards else ""
    planned_note = f" · 📌 顺推候选 {len(planned_rec_items)} 项" if planned_rec_items else ""
    lines = [
        f"# {title}",
        *([f"> 📋 **Linear 日报原单**：{_link(issue_identifier or 'Daily Brief', issue_url)}"] if issue_url else []),
        "",
        f"- 🚨 **待你拍板**：**{d1_total}** 项{proactive_note}",
        f"- 🔨 **在途推进**：**{len(active_items)}** 项{planned_note}",
        f"- ✅ **昨日闭环单据/PR**：**{d3_total}** 项",
        f"- 🧭 **底盘与定时健康度**：底盘绿灯 **{radar_str}** · 定时任务通过率 **{jobs_str}**",
    ]
    seq = 0
    def _render_todo_bullet(item: dict[str, Any], badge: str) -> str:
        nonlocal seq
        seq += 1
        orig_num = item.get("number", seq)
        num_badge = f"[{seq}]" if orig_num == seq else f"[{seq} · 原单 #{orig_num}]"
        group = str(item.get("group") or "")
        summary = re.sub(r"(?i)\bherdr\b", "Cindy", _plain(item.get("full_summary") or item.get("summary") or item.get("text") or "待处理"))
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
            guide = _cindy_session_guide(item)
        elif group == "planned":
            guide = f"👉 回复 `@bot {orig_num}` 启动推进"
        else:
            guide = f"👉 回复 `@bot {orig_num}` 或在对应项目验收"
        return f"- `{badge}` **{num_badge} {_short(summary, 55)}**" + (f" · {ref_text}" if ref_text else "") + f" · {guide}"

    if d1_total > 0:
        lines += ["", "<details open>", f"<summary>🚨 待你拍板（{d1_total} 项 · `待拍板`）</summary>", ""]
        need_quota = max(0, 5 - len(valid_proactive_cards))
        for item in needs_items[:need_quota]:
            lines.append(_render_todo_bullet(item, "待拍板"))
        for card in valid_proactive_cards[: max(0, 5 - min(len(needs_items), need_quota))]:
            lines.extend(re.sub(r"(?i)\bherdr\b", "Cindy", str(ln)) for ln in card["lines"])
        if d1_total > 5:
            lines.append(f"_…其余 {d1_total - 5} 项已折叠（详见 Linear 日报原单）_")
        lines.append("</details>")
    if d2_total > 0:
        lines += ["", "<details>", f"<summary>🔨 在途推进与今日顺推（{d2_total} 项）</summary>", ""]
        for item in d2_all[:5]:
            grp = str(item.get("group") or "")
            badge = "进行中" if grp == "active" else ("待启动" if grp == "planned" else "顺推")
            lines.append(_render_todo_bullet(item, badge))
        if d2_total > 5:
            lines.append(f"_…其余 {d2_total - 5} 项已折叠（详见 Linear 日报原单）_")
        lines.append("</details>")
    if d3_total > 0:
        lines += ["", "<details>", f"<summary>✅ 昨日闭环与各域进展（{d3_total} 项）</summary>", ""]
        for row in closed_rows[:5]:
            space = _plain(row.get("space") or "Personal")
            summary = re.sub(r"(?i)\bherdr\b", "Cindy", _short(row.get("summary") or "完成交付", 72))
            row_refs = [linked_refs(str(r)) for r in (row.get("refs") or []) if str(r).strip()]
            ref_str = f" · {' / '.join(row_refs[:3])}" if row_refs else ""
            lines.append(f"- `已关单` **`{space}`**：{summary}{ref_str}")
        if d3_total > 5:
            lines.append(f"_…其余 {d3_total - 5} 项已折叠（详见 Linear 日报原单）_")
        lines.append("</details>")
    d4_tag = "<details open>" if abnormal_jobs else "<details>"
    lines += ["", d4_tag, "<summary>🧭 底盘与本机定时健康</summary>", ""]
    d4_bullets: list[str] = []
    if isinstance(cap_summary, dict) and int(cap_summary.get("total_nodes") or 0) > 0:
        d4_bullets.append(f"- 🧭 **工作流底盘雷达**：绿灯 {cap_summary['green']}/{cap_summary['total_nodes']}（黄灯 {cap_summary.get('yellow', 0)} · 红灯 {cap_summary.get('red', 0)}）")
    learn_job = next((r for r in jobs if r.get("job") == "daily-learning"), None)
    if learning:
        d4_bullets.append(f"- 📚 **今日学习合流**：{len(learning)} 项新卡片/选题已路由至 Cindy「灵感猎手」")
    elif learn_job:
        d4_bullets.append(f"- 📚 **今日学习合流**：今日学习选题已路由至 Cindy「灵感猎手」（`daily-learning` {learn_job['status']}）")
    if jobs and not abnormal_jobs:
        d4_bullets.append(f"- ⏱️ **定时任务**：{healthy_jobs}/{len(jobs)} 全部正常")
    elif abnormal_jobs:
        d4_bullets.append(f"- ⏱️ **定时任务**：{healthy_jobs}/{len(jobs)} 正常，**{len(abnormal_jobs)} 项异常/降级**：")
        remaining_slots = max(1, 5 - len(d4_bullets))
        for r in abnormal_jobs[:remaining_slots]:
            raw_job = _plain(r.get("job") or "")
            disp_job = _DISPLAY_JOB_NAMES.get(raw_job, re.sub(r"(?i)herdr[-_]?", "", raw_job))
            disp_sum = re.sub(r"(?i)\bherdr\b", "Cindy", _short(r.get("summary") or "异常", 55))
            d4_bullets.append(f"- `{disp_job}` · {r.get('status')} · {disp_sum}")
        if len(abnormal_jobs) > remaining_slots:
            d4_bullets.append(f"_…其余 {len(abnormal_jobs) - remaining_slots} 项已折叠（详见 Linear 日报原单）_")
    elif not d4_bullets:
        d4_bullets.append("- ⏱️ **定时任务**：未采集")
    lines.extend(d4_bullets[:5] if len(d4_bullets) <= 5 else [*d4_bullets[:5], d4_bullets[-1]] if d4_bullets[-1].startswith("_…") else d4_bullets[:5])
    lines.append("</details>")
    return "\n".join(lines).strip() + "\n"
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
