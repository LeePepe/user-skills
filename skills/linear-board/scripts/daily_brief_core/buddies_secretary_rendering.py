from __future__ import annotations

from .buddies_secretary_radar import *
from .proactive_distillation import render_proactive_distillation_section


def collect_and_render_buddies_secretary(
    target: date,
    linear: Iterable[dict[str, Any]] | None = None,
    commits: Iterable[dict[str, Any]] | None = None,
    events: Iterable[dict[str, Any]] | None = None,
    prs: Iterable[dict[str, Any]] | None = None,
    ledger_active: Iterable[dict[str, Any]] | None = None,
    *,
    dev_root: Path | None = None,
    aidash_jobs_root: Path | None = None,
    digest_buffer_path: Path | None = None,
    patrol_digest: dict[str, Any] | None = None,
    issue_urls: dict[str, str] | None = None,
    use_host_sources: bool | None = None,
    capability_radar_path: Path | None = None,
) -> tuple[str, dict[str, Any]]:
    lin = [x for x in (linear or []) if isinstance(x, dict)]
    cms = [x for x in (commits or []) if isinstance(x, dict)]
    evs = [x for x in (events or []) if isinstance(x, dict)]
    pr_rows = [x for x in (prs or []) if isinstance(x, dict)]
    act_rows = [x for x in (ledger_active or []) if isinstance(x, dict)]
    issue_urls = dict(issue_urls or {})
    for x in lin:
        ident = str(x.get("identifier") or "")
        if re.fullmatch(r"TIA-\d+", ident) and _issue_url(x, ident):
            issue_urls.setdefault(ident, _issue_url(x, ident))
    host_def = use_host_sources is True or bool(dev_root and dev_root.expanduser() == Path.home() / "Development")
    if use_host_sources is None:
        use_host_sources = bool(aidash_jobs_root or host_def)
    if use_host_sources and aidash_jobs_root is None:
        aidash_jobs_root = Path.home() / "Library" / "Application Support" / "AIDash" / "jobs"
    if use_host_sources and host_def and digest_buffer_path is None and patrol_digest is None:
        digest_buffer_path = Path.home() / ".local" / "share" / "multica-loops" / "daily-digest-buffer.json"
    yday = target - timedelta(days=1)
    objs = _goal_objectives(dev_root)
    titles = {}
    for x in lin:
        if _is_m3_hub_issue(x) or re.match(r"^\s*\[(?:Epic|Root|M2-Sync)\]", str(x.get("title") or ""), re.I):
            continue
        ident = str(x.get("identifier") or "")
        t = re.sub(r"^\s*\[(?:Goal|Epic)\]\s*[A-Za-z0-9_-]+\s*:\s*", "", str(x.get("title") or "")).strip()
        if re.search(r"[一-龥]", t) and re.fullmatch(r"TIA-\d+", ident):
            titles[ident] = t
    use_host = bool(use_host_sources)
    highlights = _highlights(yday, lin, cms, evs, pr_rows, issue_urls, objs, titles, use_host_sources=use_host)
    buddies = _buddy_rows(target, lin, cms, evs, pr_rows, act_rows, issue_urls, aidash_jobs_root, objs, titles)
    radar = _workflow_hub_radar(target, lin, cms, pr_rows, dev_root, issue_urls, use_host and host_def)
    learning = _learning(target, dev_root, aidash_jobs_root, lin, issue_urls, use_host)
    jobs = _jobs(target, lin, patrol_digest, digest_buffer_path, aidash_jobs_root, use_host)
    if learning and not any(r["job"] == "daily-learning" for r in jobs):
        jobs.append({"job": "daily-learning", "status": "✅ 成功", "summary": f"历史学习输出回读：{len(learning)} 项"})
    cap_sum = _capability_radar_summary(
        use_host_sources=use_host and host_def,
        capability_radar_path=capability_radar_path,
        workflow_hub_radar=radar,
        read_json_fn=_read_json,
    )
    closed = _closed_items_for_secretary(yday, lin, pr_rows, buddies, issue_urls, objs, titles)
    lines = [
        f"## 🗂️ 每日秘书汇总（Cindy's Buddies Daily · {target:%m-%d}）",
        "",
        f"**🤖 各 Buddy 工作日报（{yday:%m-%d}）**",
        "",
    ]
    if buddies:
        lines += ["| Buddy / Space | 关联单据 / PR | 工作进展与产出 |", "|---|---|---|"]
        lines += [f"| `{_plain(r['space'])}` | {' / '.join(r['refs']) or '—'} | {_plain(r['summary'])} |" for r in buddies]
    else:
        lines.append("_无_")
    if radar:
        lines += [
            "",
            "**🧭 /workflow-hub 全域推进与 Backlog 雷达**",
            "",
            "| 领域 / 方向 | 推进状态（距上次更新） | 之前推进 / 可继续的 Backlog 与下一步 |",
            "|---|---|---|",
        ]
        lines += [f"| `{_plain(r['domain'])}` | {_plain(r['status'])} | {r['next_step']} |" for r in radar]
    lines += ["", f"**⏱️ 本机定时任务体检（{target:%m-%d} 00:00–06:00 CST）**", ""]
    if jobs:
        ok_cnt = sum(1 for r in jobs if r["status"] == "✅ 成功")
        bad_jobs = [r for r in jobs if r["status"] != "✅ 成功"]
        if not bad_jobs:
            lines.append(f"- ✅ **全部正常（{ok_cnt}/{len(jobs)} 项通过）**")
        else:
            lines += [f"- ✅ **{ok_cnt}/{len(jobs)} 项正常**（仅列异常/降级项）：", "", "| 定时任务 | 状态 | 耗时 / 摘要 |", "|---|---|---|"]
            lines += [f"| `{_plain(r['job'])}` | {r['status']} | {_plain(r['summary'])} |" for r in bad_jobs]
    else:
        lines.append("_无_")
    lines += ["", f"**📚 今日学习链接（{target:%m-%d}）**", ""]
    if learning:
        for r in learning:
            rc = str(r["category"])
            cat = rc if ("](" in rc or rc.startswith(("待发博客", "已发博客"))) else _summary(r["category"], 55)
            lines.append(f"- **{_link(r['title'], r['url']) or _plain(r['title'])}**（{cat}）：{_plain(r['tldr'])}")
    else:
        lines.append("_无_")
    payload = {
        "target": target.isoformat(),
        "yesterday": yday.isoformat(),
        "highlights": highlights,
        "buddies": buddies,
        "closed_items": closed,
        "workflow_hub_radar": radar,
        "capability_radar_summary": cap_sum,
        "jobs": jobs,
        "learning": learning,
        "use_host_sources": use_host,
    }
    return "\n".join(lines), payload


def _closed_domain_meta(space: str) -> tuple[str, str, str]:
    s = str(space or "").strip().casefold()
    if s.startswith("skills-") or s == "user-skills":
        return ("skills", "user-skills · 技能与工作流", "user-skills")
    if s == "aidash":
        return ("aidash", "AIDash · 数仓与驾驶舱", "AIDash")
    if s in {"voxpocket", "vitalstride", "cyclingapp", "financial", "shared-design-system"} or s.startswith(("vp-", "vs-", "cycling-")):
        return ("products", "产品端（VoxPocket / VitalStride）", space or "Product")
    return ("cindy", "Cindy 原生插件与协同收口", space or "Personal")


def build_secretary_markdown(
    title_or_target: str | date,
    todos_or_title: list[dict[str, Any]] | str,
    buddies_or_todos: str | list[dict[str, Any]],
    buddies_section_or_issue: str | dict[str, Any] | None = None,
    linear_issue: dict[str, Any] | None = None,
    issue_urls: dict[str, str] | None = None,
    *,
    proactive_cards: list[dict[str, Any]] | None = None,
    proactive_ready_count: int | None = None,
    buddies_daily: dict[str, Any] | None = None,
    completed_items: list[dict[str, Any]] | None = None,
    capability_radar_summary: dict[str, Any] | None = None,
) -> str:
    del proactive_ready_count
    if isinstance(title_or_target, date):
        title = str(todos_or_title)
        raw_todos = buddies_or_todos if isinstance(buddies_or_todos, list) else []
        b_sec = str(buddies_section_or_issue or "") if isinstance(buddies_section_or_issue, str) else ""
    else:
        title = str(title_or_target)
        raw_todos = todos_or_title if isinstance(todos_or_title, list) else []
        b_sec = str(buddies_or_todos or "")
        if isinstance(buddies_section_or_issue, dict) and linear_issue is None:
            linear_issue = buddies_section_or_issue
    issue_urls = dict(issue_urls or {})
    no_herdr = lambda s: re.sub(r"(?i)herdr[-_]?", "Cindy", str(s or "")).replace("Cindyworktree", "worktree")
    todos = [x for x in raw_todos if isinstance(x, dict) and not _is_personal_secretary_work_todo(x)]
    cards = [
        c
        for c in (proactive_cards or [])
        if isinstance(c, dict) and len(c.get("lines") or []) == 3 and not _is_personal_secretary_work_todo(c)
    ][:3]
    iss_id = str((linear_issue or {}).get("identifier") or "")
    iss_url = (
        issue_urls.get(iss_id, "")
        or _safe_url((linear_issue or {}).get("url"))
        or (_issue_url(linear_issue, iss_id) if iss_id else "")
    ) if linear_issue else ""
    p_closed, p_jobs, p_learn = _parse_legacy_buddies_section(b_sec)
    bd = buddies_daily if isinstance(buddies_daily, dict) else {}
    raw_closed = completed_items if completed_items is not None else (bd.get("closed_items") or bd.get("buddies") or p_closed)
    closed_rows = [r for r in (raw_closed or []) if isinstance(r, dict) and not _is_personal_secretary_work_todo(r)]
    raw_jobs = bd.get("jobs") if isinstance(bd.get("jobs"), list) else p_jobs
    jobs = [r for r in raw_jobs if isinstance(r, dict) and not WORK_RE.search(str(r.get("job") or ""))]
    raw_learn = bd.get("learning") if isinstance(bd.get("learning"), list) else p_learn
    learning = [r for r in raw_learn if isinstance(r, dict)]
    wf_radar = bd.get("workflow_hub_radar") if isinstance(bd.get("workflow_hub_radar"), list) else None
    cap = capability_radar_summary or bd.get("capability_radar_summary") or _capability_radar_summary(
        use_host_sources=False,
        workflow_hub_radar=wf_radar,
    )
    needs = [x for x in todos if x.get("group") == "needs"]
    d2_all = [x for x in todos if x.get("group") == "active"] + [
        x for x in todos if x.get("group") in {"planned", "recommended"}
    ]
    d1_n, d2_n, d3_n = len(needs) + len(cards), len(d2_all), len(closed_rows)
    bad_jobs = [r for r in jobs if str(r.get("status") or "") != "✅ 成功"]
    c_dict = cap if isinstance(cap, dict) else {}
    cap_g = int(c_dict.get("green") or 0)
    cap_t = int(c_dict.get("total_nodes") or 0)
    cap_y = int(c_dict.get("yellow") or 0)
    cap_r = int(c_dict.get("red") or 0)
    alert_cnt = len(bad_jobs) + (1 if cap_r > 0 else 0)
    dm = re.search(r"(?:\d{4}-)?(\d{2}-\d{2})", f"{title} {bd.get('target') or ''}")
    heading = f"### 🗓️ 每日秘书 · {dm.group(1)} 简报" if dm else f"### 🗓️ 每日秘书 · {_plain(title) or '今日简报'}"

    def _first_ref(x: Any) -> tuple[str, str]:
        if isinstance(x, dict):
            rr = x.get("ref")
            refs = [rr] if isinstance(rr, str) else (list(rr) if isinstance(rr, list) else [])
            am = re.search(r"(?:https?://|file:///)[^\s)>]+", str(x.get("action") or ""))
            direct = _safe_url(x.get("url")) or _safe_url(am.group(0) if am else "")
        else:
            refs, direct = [str(r) for r in (x or []) if str(r).strip()], ""
        blob = " / ".join(str(r) for r in refs if str(r).strip())
        mm = re.search(r"\[([^\]]+)\]\((https?://[^\s)]+|file:///[^\s)]+)\)", blob)
        if mm:
            return _plain(mm.group(1)), _safe_url(mm.group(2))
        tm = re.search(r"\b(TIA-\d+)\b", blob)
        if tm:
            tid = tm.group(1)
            t_url = issue_urls.get(tid) or (direct if "linear.app" in direct else "")
            return tid, t_url or f"https://linear.app/tianpeili/issue/{tid}"
        pm = re.search(r"(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+)\b", blob)
        if pm:
            rp, num = pm.group(1) or "", pm.group(2)
            return f"#{num}", f"https://github.com/{rp}/pull/{num}" if rp else direct
        if direct:
            return (_plain(blob.split("/")[0]) or "打开"), direct
        return (_plain(blob.split("/")[0]) or "—"), (iss_url or "https://linear.app/tianpeili")

    def _clean_todo(x: dict[str, Any]) -> tuple[str, str]:
        raw = no_herdr(_plain(x.get("full_summary") or x.get("summary") or x.get("text") or "待处理"))
        raw = re.sub(
            r"\s*[·|]\s*(?:leedeMac-Mini|MacBook-Pro|[A-Za-z0-9_-]*Mac[A-Za-z0-9_-]*)\b.*$",
            "",
            raw,
            flags=re.I,
        ).strip()
        pm = re.match(r"^([A-Za-z0-9_.-]+)\s*[:：]\s*(.+)$", raw)
        p_dom, body = (pm.group(1).strip(), pm.group(2).strip()) if pm else ("", raw)
        sm = re.search(r"\bskills/([A-Za-z0-9_.-]+)", f"{body} {' '.join(str(s) for s in (x.get('stages') or []))}")
        dom = no_herdr(_plain(x.get("m3_topic") or (sm.group(1) if sm else "") or p_dom or x.get("repo") or "Personal"))
        if sm and dom in {"skills-design", "skills-workflow", "user-skills", "Personal"}:
            dom = f"{sm.group(1)} ({dom})" if dom.startswith("skills-") else sm.group(1)
        if re.match(r"(?i)^update\s+skills/my-designer/skill\.md", body):
            cb = "更新 my-designer 技能契约并守住原生预览边界"
        else:
            cb = _humanize_summary(body, "", limit=48)
            if not cb or cb == "完成交付":
                cb = _short(body, 48)
        top = no_herdr(_plain(x.get("m3_topic") or p_dom or "").strip())
        grp = str(x.get("group") or "")
        hint = (
            f" · Cindy「{top}」"
            if (grp == "active" and top)
            else (f" · @bot {x.get('number', 1)}" if grp in {"needs", "planned", "recommended"} else "")
        )
        return _short(dom or "Personal", 28), no_herdr(f"{_short(cb, 46)}{hint}")

    def _clean_closed_summary(raw_summary: Any, space: str) -> str:
        rs = no_herdr(_plain(raw_summary or "完成交付"))
        rs = re.sub(r"^(?:[①②③④⑤]\s*(?:🌟\s*亮点[：:]\s*)?)", "", rs).strip()
        rs = re.split(r"\s*[；;]\s*[②③④]\s*", rs, maxsplit=1)[0].strip()
        if re.match(r"^\s*你是(?:重建后的)?\s*([A-Za-z0-9_.-]+)?\s*专属\s*M2", rs):
            m_role = re.match(r"^\s*你是(?:重建后的)?\s*([A-Za-z0-9_.-]+)?\s*专属\s*M2", rs)
            return f"完成 {m_role.group(1) or space or '专属'} 协同会话挂载与账本对齐"
        hs = _humanize_summary(rs, "", limit=54)
        cleaned = no_herdr(hs if (hs and hs != "完成交付") else _short(rs, 54))
        return re.sub(r"\s+抽屉", "抽屉", cleaned)

    ops: list[dict[str, Any]] = []

    def add_op(nid: str, kind: str, parent: str | None = None, props: dict[str, Any] | None = None) -> None:
        seq = len(ops) + 1
        op: dict[str, Any] = {
            "seq": seq,
            **({"version": 1} if seq == 1 else {}),
            "op": "create",
            "id": nid,
            "kind": kind,
        }
        if parent:
            op["parent"] = parent
        if props is not None:
            op["props"] = props
        ops.append(op)

    add_op("root_stack", "stack", props={"style": {"gap": 12}})
    add_op("kpi_grid", "grid", "root_stack", {"columns": 3, "mobileColumns": 3, "style": {"gap": 8}})
    add_op("stat_needs", "stat", "kpi_grid", {"label": "待你拍板", "value": d1_n, "suffix": " 项"})
    add_op("stat_active", "stat", "kpi_grid", {"label": "今日在途", "value": d2_n, "suffix": " 项"})
    add_op("stat_closed", "stat", "kpi_grid", {"label": "昨日闭环", "value": d3_n, "suffix": " 项"})

    def_tab = "tab_needs" if d1_n > 0 else ("tab_todo" if d2_n > 0 else "tab_closed")
    add_op("main_tabs", "tabs", "root_stack", {"default": def_tab})

    if d1_n > 0:
        add_op("tab_needs", "stack", "main_tabs", {"label": f"待拍板 ({d1_n})", "style": {"gap": 8}})
        n_rows: list[dict[str, Any]] = []
        for x in needs[: max(0, 5 - len(cards))]:
            rl, ru = _first_ref(x)
            _, cs = _clean_todo(x)
            if ("outlook.office.com" in ru or "outlook.office.com" in str(x.get("action") or "")) and "原邮件" not in cs:
                cs = f"{cs}（点单据看原邮件）"
            n_rows.append({"status": "待拍板", "summary": cs, "ref": rl, "url": ru})
        for c in cards[: max(0, 5 - len(n_rows))]:
            cid = no_herdr(_plain(c.get("id") or "instinct"))
            c_rule = no_herdr(_short(c.get("rule_summary") or (c.get("lines") or [""])[0], 42))
            c_tgt = no_herdr(_plain(c.get("target_path") or "skills/"))
            n_rows.append({
                "status": "沉淀审批",
                "summary": f"[{cid}] {c_rule} -> {c_tgt}",
                "ref": cid,
                "url": iss_url or "https://linear.app/tianpeili",
            })
        n_cols = [
            {"key": "status", "label": "状态"},
            {"key": "summary", "label": "事项摘要"},
            {"key": "ref", "label": "单据", "link": "url"},
        ]
        add_op("tbl_needs", "table", "tab_needs", {"columns": n_cols, "rows": n_rows[:5]})
        if d1_n > 5 or iss_url:
            add_op("needs_footer", "row", "tab_needs", {"style": {"gap": 8, "alignItems": "center"}})
            if d1_n > 5:
                add_op("needs_more_txt", "text", "needs_footer", {
                    "text": f"其余 {d1_n - 5} 项待拍板已收纳于 Linear 日报原单",
                    "style": {"color": "secondary", "fontSize": 13},
                })
            if iss_url:
                add_op("needs_open_btn", "button", "needs_footer", {
                    "label": f"打开 Linear 原单 ({iss_id or 'Daily Brief'})",
                    "open": iss_url,
                })

    add_op("tab_todo", "stack", "main_tabs", {"label": f"今日跟进 ({d2_n})", "style": {"gap": 8}})
    if d2_n > 0:
        t_rows: list[dict[str, Any]] = []
        for x in d2_all[:5]:
            grp = str(x.get("group") or "")
            badge = "进行中" if grp == "active" else ("待启动" if grp == "planned" else "顺推")
            dom, cs = _clean_todo(x)
            rl, ru = _first_ref(x)
            t_rows.append({"status": badge, "domain": dom, "summary": cs, "ref": rl, "url": ru})
        t_cols = [
            {"key": "status", "label": "状态"},
            {"key": "domain", "label": "项目 / 领域"},
            {"key": "summary", "label": "推进事项"},
            {"key": "ref", "label": "单据", "link": "url"},
        ]
        add_op("tbl_todo", "table", "tab_todo", {"columns": t_cols, "rows": t_rows})
        if d2_n > 5:
            add_op("todo_more_txt", "text", "tab_todo", {
                "text": f"其余 {d2_n - 5} 项跟进事项详见 Linear 原单",
                "style": {"color": "secondary", "fontSize": 13},
            })
    else:
        add_op("todo_empty", "text", "tab_todo", {
            "text": "今日暂无在途或顺推事项，保持轻装节奏。",
            "style": {"color": "secondary"},
        })

    add_op("tab_closed", "stack", "main_tabs", {"label": f"昨日闭环 ({d3_n})", "style": {"gap": 10}})
    if d3_n > 0:
        domain_order = ["skills", "aidash", "products", "cindy"]
        grouped: dict[str, dict[str, Any]] = {}
        flat_c_rows: list[dict[str, Any]] = []
        for r in closed_rows:
            raw_sp = no_herdr(_plain(r.get("space") or "Personal"))
            d_key, d_title, repo_disp = _closed_domain_meta(raw_sp)
            fs = _clean_closed_summary(r.get("summary"), raw_sp)
            rl, ru = _first_ref(r.get("refs") or [])
            row_obj = {"repo": repo_disp, "summary": fs, "ref": rl, "url": ru}
            flat_c_rows.append(row_obj)
            bucket = grouped.setdefault(d_key, {"title": d_title, "rows": []})
            bucket["rows"].append(row_obj)

        step_items: list[dict[str, Any]] = []
        for d_key in domain_order:
            bucket = grouped.get(d_key)
            if not bucket:
                continue
            b_rows = bucket["rows"]
            snippets: list[str] = []
            seen_s: set[str] = set()
            for br in b_rows:
                s_clean = br["summary"].rstrip("…")
                if s_clean in seen_s:
                    continue
                seen_s.add(s_clean)
                ref_tag = f" ({br['ref']})" if br["ref"] and br["ref"] != "—" else ""
                snippets.append(f"{_short(br['summary'], 34)}{ref_tag}")
                if len(snippets) >= 3:
                    break
            step_items.append({
                "label": f"{bucket['title']} · 闭环 {len(b_rows)} 项",
                "status": "done",
                "detail": "；".join(snippets),
            })
        add_op("closed_overview_steps", "steps", "tab_closed", {"items": step_items[:4]})

        c_cols = [
            {"key": "repo", "label": "领域 / 模块"},
            {"key": "summary", "label": "核心交付"},
            {"key": "ref", "label": "PR / 单据", "link": "url"},
        ]
        if d3_n <= 8:
            add_op("tbl_closed", "table", "tab_closed", {"columns": c_cols, "rows": flat_c_rows[:8]})
        else:
            first_open = True
            for d_key in domain_order:
                bucket = grouped.get(d_key)
                if not bucket:
                    continue
                b_rows = bucket["rows"]
                det_id = f"closed_det_{d_key}"
                tbl_id = f"tbl_closed_{d_key}"
                add_op(det_id, "details", "tab_closed", {
                    "summary": f"{bucket['title']}（{len(b_rows)} 项交付明细）",
                    "open": first_open,
                    "style": {"gap": 6},
                })
                add_op(tbl_id, "table", det_id, {"columns": c_cols, "rows": b_rows[:8]})
                first_open = False
    else:
        add_op("closed_empty", "text", "tab_closed", {
            "text": "昨日暂无记录在册的个人闭环单据。",
            "style": {"color": "secondary"},
        })
    if d3_n > 5 or iss_url:
        add_op("closed_footer", "row", "tab_closed", {"style": {"gap": 8, "alignItems": "center"}})
        if d3_n > 8:
            add_op("closed_more_txt", "text", "closed_footer", {
                "text": f"共 {d3_n} 项闭环交付，完整跨层账本已归档于 Linear 原单",
                "style": {"color": "secondary", "fontSize": 13},
            })
        elif d3_n > 5:
            add_op("closed_more_txt", "text", "closed_footer", {
                "text": f"共 {d3_n} 项闭环交付已同步至 Linear 原单",
                "style": {"color": "secondary", "fontSize": 13},
            })
        if iss_url:
            add_op("closed_open_btn", "button", "closed_footer", {
                "label": f"打开 Linear 原单 ({iss_id or 'Daily Brief'})",
                "open": iss_url,
            })

    if alert_cnt > 0:
        add_op("tab_alerts", "stack", "main_tabs", {"label": f"⚠️ 后台提醒 ({alert_cnt})", "style": {"gap": 8}})
        a_steps: list[dict[str, Any]] = []
        if cap_r > 0:
            a_steps.append({
                "label": f"工作流底盘雷达 · 红灯 {cap_r} 项（绿灯 {cap_g}/{cap_t}）",
                "status": "failed",
                "detail": f"黄灯 {cap_y} · 建议运行 capability_radar.py 排查阻塞节点",
            })
        for r in bad_jobs[:4]:
            rj = _plain(r.get("job") or "")
            dj = no_herdr(_DISPLAY_JOB_NAMES.get(rj, re.sub(r"(?i)herdr[-_]?", "", rj)))
            sr = str(r.get("status") or "")
            sc = "failed" if ("失败" in sr or "❌" in sr) else "current"
            a_steps.append({
                "label": f"定时任务 · {dj}",
                "status": sc,
                "detail": f"{sr} · {no_herdr(_short(r.get('summary') or '需排查日志或重跑验证', 64))}",
            })
        add_op("health_steps", "steps", "tab_alerts", {"items": a_steps[:5]})
    elif learning:
        add_op("quiet_footer", "text", "root_stack", {
            "text": f"💡 今日 {len(learning)} 项学习选题与灵感卡片已静默合流至 Cindy「灵感猎手」",
            "style": {"color": "secondary", "fontSize": 12},
        })

    j_lines = [no_herdr(json.dumps(op, ensure_ascii=False, separators=(",", ":"))) for op in ops]
    return "\n".join([heading, "```cindy-ui", *j_lines, "```"]) + "\n"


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
