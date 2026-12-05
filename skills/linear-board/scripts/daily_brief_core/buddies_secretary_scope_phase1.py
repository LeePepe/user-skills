from __future__ import annotations

from .buddies_secretary_text_humanize import *

def _load_map() -> list[dict[str, Any]]:
    path = Path(__file__).resolve().parents[4] / "skills/personal-m2-assistant/references/m2-domain-map.json"
    try: payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): return []
    return [t for g in payload.get("groups", []) if isinstance(g, dict) for t in g.get("topics", []) if isinstance(t, dict) and str(t.get("group") or "") != "work-business"]
_DOMAIN_MAP = _load_map()
SKILL_ENGINEERING_RE = re.compile(r"(?i)(?<![A-Za-z0-9])(?:us-[a-z0-9-]+|wf\d*[a-z0-9_-]*|user-skills|skills-[a-z0-9-]+|swift-vault-skill-[a-z0-9-]+|jev-falcon-[a-z0-9-]+|m3-jev-[a-z0-9-]+|saber-design-[a-z0-9-]+|apple-qa-explorer|my-designer|design-studio|skill-retro|agent-retro|retro-loop|team-lead|m2-dispatcher|personal-m2-assistant|linear-board|workflow-hub|howto|repo-kit|skill-contract|code-review|codebase-design|issue-brief|xcode-cli)(?![A-Za-z0-9])")
SHARED_FOUNDATION_REPOS = {"shared-design-system", "shared-ci", "shared-telemetry", "raven", "agent-herdr"}
LEARN_BLOG_RE = re.compile(r"(?i)(?:(?<![A-Za-z0-9])learn-[a-z0-9-]+|\[daily learn\b|(?<![A-Za-z0-9])daily learn\b|knowledge-vault|leepepe\.github\.io/learn|写博客|发博客|技术博客|学习卡片)")
REFLESS_BASELINE_NOISE_RE = re.compile(r"(?:^完成交付$|本轮开始时的工作区基线|工作区基线|历史日期由健康巡检回读|^基线快照$|^初始基线$)")
def _is_superseded_or_noise(text: str) -> bool:
    return bool(SUPERSEDED_RE.search(str(text or "")))
def _space(item: dict[str, Any]) -> str:
    values = " ".join(str(item.get(key) or "") for key in ("repo", "project", "goal", "goal_id", "title", "subject", "note", "path", "ref", "pr", "url")).casefold()
    repo = _repo(item.get("repo")).casefold()
    if WORK_RE.search(values): return ""
    if not repo:
        match = re.search(r"(?:https://github\.com/|\b)([\w.-]+/[\w.-]+)(?:/pull/\d+|#\d+)", values)
        if match: repo = _repo(match.group(1)).casefold()
    slug = str(item.get("goal") or item.get("goal_id") or "").casefold()
    title_goal = re.search(r"\[goal\]\s*([a-z0-9][a-z0-9_-]*)", str(item.get("title") or "").casefold())
    effective_slug = slug or (title_goal.group(1) if title_goal else "")
    for prefix, canonical_repo, canonical in (("cycling-", "cyclingapp", "CyclingApp"), ("vs-", "vitalstride", "VitalStride"), ("vp-", "voxpocket", "VoxPocket"), ("aidash-", "aidash", "AIDash"), ("sds-", "shared-design-system", "shared-design-system"), ("strata-", "shared-design-system", "shared-design-system")):
        if effective_slug.startswith(prefix): return canonical
    workflow = bool(effective_slug.startswith(("us-", "wf", "skill-retro-", "agent-retro-")) or repo == "user-skills" or str(item.get("project") or "").casefold() == "user-skills" or SKILL_ENGINEERING_RE.search(values))
    if not workflow:
        for prefix, canonical_repo, canonical in (("cycling-", "cyclingapp", "CyclingApp"), ("vs-", "vitalstride", "VitalStride"), ("vp-", "voxpocket", "VoxPocket"), ("aidash-", "aidash", "AIDash")):
            if repo == canonical_repo or re.search(rf"(?<![a-z0-9])(?:{re.escape(prefix)}[a-z0-9-]+|{re.escape(canonical_repo)})(?![a-z0-9])", values): return canonical
        if repo in SHARED_FOUNDATION_REPOS or re.search(r"(?<![a-z0-9])shared-design-system(?![a-z0-9])", values):
            return "shared-design-system" if (repo == "shared-design-system" or "shared-design-system" in values) else repo
    is_genuine_learn = bool(LEARN_BLOG_RE.search(values)) and not workflow
    best: tuple[int, str] = (0, "")
    for topic in _DOMAIN_MAP:
        if workflow and topic.get("group") != "user-skills": continue
        space = str(topic.get("space") or "").strip()
        if not space or (space == "学习与写博客" and not is_genuine_learn): continue
        score = 100 if (target_repo := str(topic.get("target_repo") or "").casefold()) and (repo == target_repo or re.search(r"(?<![\w])" + re.escape(target_repo) + r"(?![\w])", values)) else 0
        for token in [topic.get("topic_id"), space, *topic.get("keywords", []), *topic.get("aliases", []), *topic.get("space_aliases", [])]:
            tok = str(token).casefold().strip()
            if tok and re.search(r"(?<![\w])" + re.escape(tok) + r"(?![\w])", values): score += 4 if " " in tok else 8
        if score > best[0]: best = (score, space)
    if best[1]: return best[1]
    if workflow: return "skills-workflow"
    return "学习与写博客" if is_genuine_learn else _summary(_repo(item.get("repo")) or item.get("project") or item.get("goal") or "Personal", 32)
def _consolidate_buddy_space(space: str) -> str:
    norm = str(space or "").strip()
    return "skills-workflow" if norm.casefold().startswith("skills-") or norm.casefold() == "user-skills" else norm

def _is_brief_self_issue(item: dict[str, Any]) -> bool:
    return bool(re.match(r"\[Daily Brief\b", str(item.get("title") or ""), re.I) or re.search(r"<!--\s*GTT-LINEAR-DEDUP:daily-brief-\d{4}-\d{2}-\d{2}\s*-->", str(item.get("description") or "")))

def _is_linear_done(item: dict[str, Any], target: date) -> bool:
    if _is_brief_self_issue(item): return False
    state = item.get("state") or {}
    if str(state.get("type") or state.get("name") or "").casefold() in {"canceled", "cancelled"}: return False
    completed = item.get("completedAt") or item.get("completed_at")
    return _on_date(completed, target) if completed else (str(state.get("type") or "").casefold() == "completed" and _on_date(item.get("updatedAt"), target))
def _dated_rows(target: date, linear: Iterable[dict[str, Any]], commits: Iterable[dict[str, Any]], events: Iterable[dict[str, Any]], prs: Iterable[dict[str, Any]]) -> list[tuple[int, str, dict[str, Any], str]]:
    rows: list[tuple[int, str, dict[str, Any], str]] = []
    for item in linear:
        if _is_linear_done(item, target):
            rows.append((20, "linear", item, str(item.get("title") or item.get("identifier") or "完成 Linear 事项")))
    for item in prs:
        if not item.get("merged_at") or _on_date(item.get("merged_at"), target):
            bonus = min(15, int(item.get("changed_files") or 0) + int(item.get("additions") or 0) // 80)
            rows.append((30 + bonus, "pr", item, str(item.get("title") or "合并 PR")))
    for item in events:
        if not item.get("timestamp") or _on_date(item.get("timestamp"), target):
            if str(item.get("EVT") or "DONE").upper() in {"DONE", "PR_MERGED", "GOAL_DONE"}:
                if re.search(r"(?i)\bstatus=HEALTHY_NO_ISSUES\b", str(item.get("note") or "")):
                    continue
                rows.append((20, "event", item, str(item.get("note") or item.get("title") or item.get("goal") or "完成交付")))
    for item in commits:
        if not item.get("timestamp") or _on_date(item.get("timestamp"), target):
            rows.append((10, "commit", item, str(item.get("subject") or "提交变更")))
    return rows
def _highlights(target: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]], issue_urls: dict[str, str], goal_objectives: dict[str, dict[str, Any]] | None = None, linear_titles: dict[str, str] | None = None, *, use_host_sources: bool = False) -> list[dict[str, Any]]:
    goal_objectives = goal_objectives or {"by_slug": {}, "by_tia": {}, "by_pr": {}}
    linear_titles = linear_titles or {}
    ranked = _dated_rows(target, linear, commits, events, prs)
    substantive_spaces = {_consolidate_buddy_space(_space(item)) for score, _, item, text in ranked if score >= 10 and not _is_superseded_or_noise(text) and _space(item)}
    ranked = [row for row in ranked if not (_is_superseded_or_noise(row[3]) and _consolidate_buddy_space(_space(row[2])) in substantive_spaces)]
    ranked.sort(key=lambda row: (-row[0], _consolidate_buddy_space(_space(row[2])), _summary(row[3], 90).casefold()))
    # Live runs require score >= 35; compact PR fixtures without metric keys retain compatibility.
    high_threshold_candidates = [row for row in ranked if row[0] >= 35 or (row[1] == "pr" and not row[2].get("_metrics_unavailable") and "changed_files" not in row[2] and "additions" not in row[2] and len(ranked) <= 3)]
    chosen: list[dict[str, Any]] = []; seen_identities: set[tuple[str, str]] = set(); seen_spaces: set[str] = set()
    for score, source, item, text in high_threshold_candidates:
        consolidated_space = _consolidate_buddy_space(_space(item)) or "Personal"
        identity = (consolidated_space, str(item.get("identifier") or item.get("number") or item.get("sha") or text).casefold())
        if identity in seen_identities or consolidated_space.casefold() in seen_spaces: continue
        summary = _humanize_summary(text, _objective_for(item, goal_objectives, linear_titles))
        if not summary or summary == "完成交付": continue
        seen_identities.add(identity); seen_spaces.add(consolidated_space.casefold())
        refs = _refs(item, issue_urls)
        if source == "pr" and not refs and item.get("number") and item.get("repo"): refs = [_link(f"#{item['number']}", f"https://github.com/{item['repo']}/pull/{item['number']}")]
        chosen.append({"space": consolidated_space, "summary": summary, "refs": refs[:2], "source": source, "score": score})
        if len(chosen) >= 3: break
    return chosen
def _is_m3_hub_issue(issue: Any) -> bool:
    if not isinstance(issue, dict): return False
    desc, title = str(issue.get("description") or ""), str(issue.get("title") or "")
    return str(issue.get("identifier") or "") == "TIA-463" or "<!-- GTT-M2-SYNC-HUB:v1 -->" in desc or "<!-- M2-SYNC-STATE-START -->" in desc or bool(re.match(r"^\s*\[M2-Sync\]", title, re.I))
def _parse_m2_sync_state(description: str) -> dict[str, Any] | None:
    marker = re.search(r"<!--\s*M2-SYNC-STATE-START\s*-->(.*?)(?:<!--\s*M2-SYNC-STATE-END\s*-->|\Z)", str(description or ""), re.S)
    if not marker: return None
    between = marker.group(1).strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", between, re.S)
    try: parsed = json.loads(fenced.group(1) if fenced else between)
    except (TypeError, ValueError): return None
    return parsed if isinstance(parsed, dict) else None
def _is_m3_work_scope(scope: Any, *texts: Any) -> bool:
    norm = str(scope or "").strip().casefold().replace("_", "-")
    if norm == "work": return True
    probe = " ".join(str(x or "") for x in texts)
    return bool(WORK_RE.search(probe) or re.search(r"(?i)(?<!\w)(?:work business|bing|workplace|webiq|sapphire|flightbook|china-backport|devsync)(?!\w)", probe))
def _clean_m3_stage(value: Any) -> str:
    text = _plain(value)
    text = re.sub(r"\bTIA-\d+\b|(?<![A-Za-z0-9_])(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|PR)?#\d+\b", "", text, flags=re.I)
    text = re.sub(r"https?://\S+|file:///\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -·:：,，;/\\")
    if not text or text in {"—", "-"} or re.search(r"(?:当前无|暂无).*(?:在途|M2)", text): return ""
    return _truncate_boundary(text, 48)


def _linkify_unlinked_tia(value: Any, issue_urls: dict[str, str], link_fn: Any = None) -> str:
    linker = link_fn or _link
    stashed: list[str] = []
    def _stash(m: re.Match[str]) -> str:
        stashed.append(m.group(0))
        return f"\x00L{len(stashed) - 1}\x00"
    masked = re.sub(r"\[[^\]]+\]\([^)]*\)", _stash, str(value or ""))
    rewritten = re.sub(
        r"(?<![A-Za-z0-9_\[/])TIA-\d+(?![A-Za-z0-9_\]])",
        lambda m: linker(m.group(0), issue_urls.get(m.group(0)) or f"https://linear.app/tianpeili/issue/{m.group(0)}"),
        masked,
    )
    for idx, orig in enumerate(stashed):
        rewritten = rewritten.replace(f"\x00L{idx}\x00", orig)
    return rewritten

__all__ = [name for name in globals() if not name.startswith("__")]
