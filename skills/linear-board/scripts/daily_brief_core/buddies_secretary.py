"""Cindy's Buddies daily secretary summary.

This module is deliberately file- and fixture-friendly: callers provide the
already-collected Linear, Git, PR, and handoff rows, while optional host paths
are read only when explicitly enabled or when running from ~/Development.
"""
from __future__ import annotations

import json
import re
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

CST = timezone(timedelta(hours=8))
REFERENCE_RE = re.compile(r"(?<![A-Za-z0-9_])(?:TIA-\d+|(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+)(?![A-Za-z0-9_])")
PR_RE = re.compile(r"(?:https://github\.com/([^/\s()]+/[^/\s()]+)/pull/(\d+)|(?<![A-Za-z0-9_.-])(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#(\d+))")
WORK_RE = re.compile(r"(?i)(?:sapphire[-_ ]|flightbook|webiq[-_ ]|work[-_ ]business|work-recruitment|bing-growth|devsync)")
JOB_IDS = ("spec-code-drift-patrol", "local-herdr-worktree-gc", "skills-roi-diagnostic", "agent-retro-diagnostic", "backlog-grooming-and-push", "design-taste-evolution", "autopilot-health-watchdog")
AIDASH_JOB_IDS = ("aidata-digest", "daily-learning", "linear-bot-bridge", "teams-digest")


def _timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=CST)
        return parsed.astimezone(CST)
    except (TypeError, ValueError):
        return None


def _on_date(value: Any, target: date) -> bool:
    parsed = _timestamp(value)
    return parsed is not None and parsed.date() == target


def _plain(value: Any) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", str(value or ""))
    return re.sub(r"\s+", " ", re.sub(r"[*`<>|]", "", text)).strip()


def _short(value: Any, limit: int) -> str:
    text = _plain(value)
    return text if len(text) <= limit else text[: max(1, limit - 1)].rstrip() + "…"


def _safe_url(value: Any) -> str:
    text = str(value or "").strip()
    return text if re.match(r"^(?:https?://|file:///)[^\s<>]+$", text) else ""


def _link(label: Any, url: Any) -> str:
    destination = _safe_url(url)
    return f"[{_plain(label)}]({destination})" if destination else ""


def _repo(value: Any) -> str:
    text = str(value or "").rstrip("/")
    return text.rsplit("/", 1)[-1] if text else ""


def _issue_url(item: dict[str, Any], identifier: str) -> str:
    url = _safe_url(item.get("url"))
    if str(item.get("identifier") or "") == identifier and urlsplit(url).hostname == "linear.app":
        return url
    return f"https://linear.app/tianpeili/issue/{identifier}" if re.fullmatch(r"TIA-\d+", identifier) else ""


def _reference_links(item: dict[str, Any], issue_urls: dict[str, str] | None = None) -> list[str]:
    issue_urls = issue_urls or {}
    values = " ".join(str(item.get(key) or "") for key in ("identifier", "ref", "pr", "note", "title", "subject", "url"))
    links: list[str] = []
    for match in REFERENCE_RE.finditer(values):
        token = match.group(0)
        if token.startswith("TIA-"):
            url = issue_urls.get(token) or _issue_url(item, token) or f"https://linear.app/tianpeili/issue/{token}"
            rendered = _link(token, url)
        else:
            repo = token.split("#", 1)[0] if "#" in token and "/" in token.split("#", 1)[0] else ""
            number = token.rsplit("#", 1)[-1]
            if not repo:
                repo = str(item.get("repo") or "")
                if repo and repo.count("/") != 1:
                    repo = ""
            rendered = _link(f"#{number}", f"https://github.com/{repo}/pull/{number}" if repo else "")
        if rendered and rendered not in links:
            links.append(rendered)
    for match in re.finditer(r"(?i)(?<![A-Za-z0-9_])(?:PR)?#(\d+)", values):
        number = match.group(1)
        repo = str(item.get("repo") or "")
        if repo.count("/") != 1: repo = ""
        rendered = _link(f"#{number}", f"https://github.com/{repo}/pull/{number}" if repo else "")
        if rendered and rendered not in links: links.append(rendered)
    for match in PR_RE.finditer(values):
        if match.group(1):
            rendered = _link(f"#{match.group(2)}", match.group(0))
            if rendered not in links: links.append(rendered)
    return links


def _commit_link(item: dict[str, Any]) -> str:
    sha = str(item.get("sha") or "").strip()
    repo = str(item.get("repo") or "").strip()
    if not sha or not repo:
        return ""
    owner_repo = repo if repo.count("/") == 1 else f"LeePepe/{_repo(repo)}"
    return _link(sha, f"https://github.com/{owner_repo}/commit/{sha}")


def _refs(item: dict[str, Any], issue_urls: dict[str, str]) -> list[str]:
    refs = _reference_links(item, issue_urls)
    if item.get("number") and item.get("repo"):
        repo = str(item["repo"])
        repo = repo if repo.count("/") == 1 else f"LeePepe/{_repo(repo)}"
        link = _link(f"#{item['number']}", f"https://github.com/{repo}/pull/{item['number']}")
        if link not in refs:
            refs.append(link)
    commit = _commit_link(item)
    if commit and not refs:
        refs.append(commit)
    return refs


def _summary(value: Any, limit: int) -> str:
    text = _plain(value)
    text = REFERENCE_RE.sub("", text)
    text = re.sub(r"(?i)(?:[A-Za-z0-9_.-]+/)?(?:PR)?#\d+", "", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -·:：,，")
    return _short(text or "完成交付", limit)


def _load_map() -> list[dict[str, Any]]:
    root = Path(__file__).resolve().parents[4]
    path = root / "skills" / "personal-m2-assistant" / "references" / "m2-domain-map.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [topic for group in payload.get("groups", []) if isinstance(group, dict) for topic in group.get("topics", []) if isinstance(topic, dict)]


_DOMAIN_MAP = _load_map()


def _space(item: dict[str, Any]) -> str:
    values = " ".join(str(item.get(key) or "") for key in ("repo", "project", "goal", "goal_id", "title", "subject", "note", "path", "ref", "pr", "url")).casefold()
    repo = _repo(item.get("repo")).casefold()
    if WORK_RE.search(values):
        return ""
    if not repo:
        match = re.search(r"(?:https://github\.com/|\b)([\w.-]+/[\w.-]+)(?:/pull/\d+|#\d+)", values)
        if match:
            repo = _repo(match.group(1)).casefold()
    slug = str(item.get("goal") or item.get("goal_id") or "").casefold()
    workflow = slug.startswith(("us-", "wf")) or repo == "user-skills"
    for prefix, canonical in (("vs-", "VitalStride"), ("cycling-", "CyclingApp"), ("vp-", "VoxPocket")):
        if slug.startswith(prefix) and not repo:
            return canonical
    best: tuple[int, str] = (0, "")
    for topic in _DOMAIN_MAP:
        if workflow and topic.get("group") != "user-skills":
            continue
        space = str(topic.get("space") or "").strip()
        if not space:
            continue
        score = 0
        target_repo = str(topic.get("target_repo") or "").casefold()
        if target_repo and (repo == target_repo or re.search(r"(?<![\w])" + re.escape(target_repo) + r"(?![\w])", values)):
            score += 100
        for token in [topic.get("topic_id"), space, *topic.get("keywords", []), *topic.get("aliases", []), *topic.get("space_aliases", [])]:
            token = str(token).casefold().strip()
            if token and re.search(r"(?<![\w])" + re.escape(token) + r"(?![\w])", values):
                score += 4 if " " in token else 8
        if score > best[0]:
            best = (score, space)
    if best[1]:
        return best[1]
    if workflow or "user-skills" in values:
        return "skills-workflow"
    return _summary(_repo(item.get("repo")) or item.get("project") or item.get("goal") or "Personal", 32)


def _is_linear_done(item: dict[str, Any], target: date) -> bool:
    state = item.get("state") or {}
    if str(state.get("type") or state.get("name") or "").casefold() in {"canceled", "cancelled"}:
        return False
    completed = item.get("completedAt") or item.get("completed_at")
    if completed:
        return _on_date(completed, target)
    return str(state.get("type") or "").casefold() == "completed" and _on_date(item.get("updatedAt"), target)


def _dated_rows(target: date, linear: Iterable[dict[str, Any]], commits: Iterable[dict[str, Any]], events: Iterable[dict[str, Any]], prs: Iterable[dict[str, Any]]) -> list[tuple[int, str, dict[str, Any], str]]:
    rows: list[tuple[int, str, dict[str, Any], str]] = []
    for item in linear:
        if _is_linear_done(item, target):
            rows.append((20, "linear", item, str(item.get("title") or item.get("identifier") or "完成 Linear 事项")))
    for item in prs:
        if not item.get("merged_at") or _on_date(item.get("merged_at"), target):
            bonus = min(9, int(item.get("changed_files") or 0) + int(item.get("additions") or 0) // 100)
            rows.append((30 + bonus, "pr", item, str(item.get("title") or "合并 PR")))
    for item in events:
        if not item.get("timestamp") or _on_date(item.get("timestamp"), target):
            if str(item.get("EVT") or "DONE").upper() in {"DONE", "PR_MERGED", "GOAL_DONE"}:
                rows.append((20, "event", item, str(item.get("note") or item.get("title") or item.get("goal") or "完成交付")))
    for item in commits:
        if not item.get("timestamp") or _on_date(item.get("timestamp"), target):
            rows.append((10, "commit", item, str(item.get("subject") or "提交变更")))
    return rows


def _highlights(target: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]], issue_urls: dict[str, str]) -> list[dict[str, Any]]:
    ranked = _dated_rows(target, linear, commits, events, prs)
    ranked.sort(key=lambda row: (-row[0], _space(row[2]), _summary(row[3], 90).casefold()))
    chosen: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for score, source, item, text in ranked:
        identity = (_space(item), str(item.get("identifier") or item.get("number") or item.get("sha") or text).casefold())
        if identity in seen:
            continue
        seen.add(identity)
        refs = _refs(item, issue_urls)
        if source == "pr" and not refs and item.get("number") and item.get("repo"):
            repo = str(item["repo"])
            refs = [_link(f"#{item['number']}", f"https://github.com/{repo}/pull/{item['number']}")]
        chosen.append({"space": _space(item) or "Personal", "summary": _summary(text, 45), "refs": refs[:2], "source": source, "score": score})
        if len(chosen) >= 5:
            break
    return chosen


def _buddy_rows(target: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]], ledger_active: list[dict[str, Any]], issue_urls: dict[str, str], aidash_jobs_root: Path | None) -> list[dict[str, Any]]:
    yesterday = target - timedelta(days=1)
    grouped: dict[str, dict[str, Any]] = {}
    source_rows: list[dict[str, Any]] = []
    source_rows.extend(item for item in linear if _is_linear_done(item, yesterday))
    source_rows.extend(item for item in commits if not item.get("timestamp") or _on_date(item.get("timestamp"), yesterday))
    source_rows.extend(item for item in prs if not item.get("merged_at") or _on_date(item.get("merged_at"), yesterday))
    source_rows.extend(item for item in events if not item.get("timestamp") or _on_date(item.get("timestamp"), yesterday))
    source_rows.extend(ledger_active)
    canonical_spaces = {str(topic.get("space")) for topic in _DOMAIN_MAP}
    for hub in linear:
        if hub.get("identifier") == "TIA-463":
            for line in str(hub.get("description") or "").splitlines():
                if _space({"note": line}) in canonical_spaces:
                    source_rows.append({**hub, "title": line, "note": line})
    if aidash_jobs_root:
        status = _read_json(aidash_jobs_root / "aidata-digest" / "work-status.json")
        for goal in status.get("goals", []) if isinstance(status, dict) else []:
            if isinstance(goal, dict) and not goal.get("is_unassigned_bucket") and (_on_date(goal.get("latest_activity_at"), yesterday) or _on_date(goal.get("latest_activity_at"), target)):
                source_rows.append(goal)
    for item in source_rows:
        space = _space(item)
        if not space:
            continue
        row = grouped.setdefault(space, {"space": space, "refs": [], "summaries": [], "slugs": []})
        row["refs"].extend(_refs(item, issue_urls))
        slug = str(item.get("goal") or item.get("goal_id") or "")
        text = item.get("note") or item.get("subject") or item.get("title") or slug or "完成交付"
        destination = "slugs" if str(text) == slug else "summaries"
        row[destination].append(_summary(text, 90))
    result = []
    for space in sorted(grouped, key=str.casefold):
        row = grouped[space]
        summaries = list(dict.fromkeys(row["summaries"] or row["slugs"]))
        result.append({"space": space, "refs": list(dict.fromkeys(row["refs"]))[:4], "summary": _summary("；".join(summaries), 45)})
    return result


def _read_json(path: Path | None) -> Any:
    if not path:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _status_label(entry: dict[str, Any], job_id: str = "") -> str:
    statuses = {str(entry.get(key) or "").casefold() for key in ("status", "lastResult", "result", "coverage", "coverage_status")}
    if statuses & {"failed", "failure", "error", "❌ 失败"} or entry.get("ok") is False or entry.get("lastExitCode", 0) not in (None, 0):
        return "❌ 失败"
    drift = entry.get("drift") or entry.get("degraded") or entry.get("has_drift")
    if job_id in {"local-herdr-worktree-gc", "autopilot-health-watchdog", "spec-code-drift-patrol"}:
        drift = drift or (entry.get("actionable") and entry.get("items")) or re.search(r"(?:发现 [1-9]\d* 项.*漂移|生命体征未通过|源采集降级)", str(entry.get("summary") or ""))
    if drift or statuses & {"degraded", "fallback", "warning", "warn", "⚠️ 降级"}:
        return "⚠️ 降级"
    return "✅ 成功"


def _job_summary(entry: dict[str, Any]) -> str:
    duration = f"{entry['durationSec']}s" if entry.get("durationSec") is not None else entry.get("duration") or entry.get("duration_ms") or entry.get("elapsed")
    summary = entry.get("summary") or entry.get("overviewMd") or entry.get("lastSummary") or entry.get("detail") or entry.get("message") or entry.get("title") or entry.get("lastResult") or "完成"
    prefix = f"{duration} · " if duration is not None else ""
    return _summary(prefix + _plain(summary), 50)


def _state_on_date(state: dict[str, Any], target: date) -> bool:
    source = state.get("sourceAsOf")
    if source:
        return _on_date(source, target)
    return any(_on_date(state.get(key), target) for key in ("lastRunAt", "updatedAt"))


def _jobs(target: date, linear: list[dict[str, Any]], patrol_digest: dict[str, Any] | None, digest_buffer_path: Path | None, aidash_jobs_root: Path | None, use_host_sources: bool) -> list[dict[str, Any]]:
    entries: dict[str, dict[str, Any]] = {}
    if isinstance(patrol_digest, dict):
        for key, value in patrol_digest.items():
            if isinstance(value, dict):
                entries[str(key)] = value
    buffer = _read_json(digest_buffer_path)
    if isinstance(buffer, dict):
        selected = (buffer.get("entries") or {}).get(target.isoformat(), {})
        if isinstance(selected, dict):
            entries.update({str(key): value for key, value in selected.items() if isinstance(value, dict)})
    series = []
    if aidash_jobs_root:
        for job_id in AIDASH_JOB_IDS:
            state = _read_json(aidash_jobs_root / job_id / "state.json")
            if not isinstance(state, dict):
                continue
            if _state_on_date(state, target):
                entries[job_id] = state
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
            if alerts or job_id != "aidata-digest" or not series:
                entries.setdefault(job_id, historical)
    for day in (target, target - timedelta(days=1)):
        sample = next((row for row in series if isinstance(row, dict) and row.get("day") == day.isoformat()), None)
        if sample:
            entries.setdefault("aidata-digest", {"summary": f"历史数仓 {day.isoformat()}：完成 {sample.get('goals_completed', 0)} Goals"})
            break
    if not entries:
        return []
    rows = []
    for job_id in JOB_IDS + AIDASH_JOB_IDS:
        entry = entries.get(job_id)
        if isinstance(entry, dict):
            rows.append({"job": job_id, "status": _status_label(entry, job_id), "summary": _job_summary(entry)})
    return rows


def _frontmatter_and_body(text: str) -> tuple[dict[str, str], str]:
    front: dict[str, str] = {}
    match = re.match(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", text, re.S)
    if match:
        for line in match.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep:
                front[key.strip()] = value.strip().strip("'\"")
        return front, match.group(2)
    return front, text


def _learning(target: date, dev_root: Path | None, aidash_jobs_root: Path | None, linear: list[dict[str, Any]], issue_urls: dict[str, str], use_host_sources: bool) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    roots = []
    if dev_root:
        roots.extend([dev_root / "Personal" / "knowledge-vault" / "concepts", dev_root / "Personal" / "knowledge-vault" / "craft"])
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.glob("*.md")):
            try:
                front, body = _frontmatter_and_body(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            if front.get("updated") != target.isoformat():
                continue
            title = front.get("title") or path.stem.replace("-", " ").title()
            tldr_match = re.search(r"##\s*⚡\s*一句话本质（TL;DR）\s*\n(?:>\s*)?([^\n]+)", body)
            tldr = tldr_match.group(1).strip() if tldr_match else "学习卡片已更新"
            url = front.get("url") or front.get("published_url") or f"https://leepepe.github.io/learn/{path.stem}"
            rows.append({"title": _summary(title, 55), "url": _safe_url(url), "tldr": _summary(tldr, 55), "category": front.get("source_repo") or "知识卡片", "refs": []})
    learn_issues = [issue for issue in linear if f"[Daily Learn {target.isoformat()}]" in str(issue.get("title") or "")]
    for issue in learn_issues:
        identifier = str(issue.get("identifier") or "")
        if any(row["title"].casefold() == _summary(issue.get("title"), 55).casefold() for row in rows):
            continue
        description = str(issue.get("description") or "")
        rows.append({"title": _summary(str(issue.get("title") or "Daily Learn").replace(f"[Daily Learn {target.isoformat()}]", "").strip(), 55), "url": _issue_url(issue, identifier), "tldr": _summary(description.splitlines()[0] if description else "Linear 学习事项", 55), "category": _link(identifier, _issue_url(issue, identifier)) if identifier else "Linear", "refs": []})
    if use_host_sources and aidash_jobs_root:
        state = _read_json(aidash_jobs_root / "daily-learning" / "state.json")
        if isinstance(state, dict) and _state_on_date(state, target):
            for item in state.get("items", []) if isinstance(state.get("items"), list) else []:
                if isinstance(item, dict):
                    rows.append({"title": _summary(item.get("title") or "Daily Learning", 55), "url": _safe_url(item.get("url")) or "https://leepepe.github.io/learn/", "tldr": _summary(item.get("tldr") or item.get("summary") or "学习输出已生成", 55), "category": "Daily Learning", "refs": []})
    return rows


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
    highlights = _highlights(yesterday, linear_rows, commit_rows, event_rows, pr_rows, issue_urls)
    buddies = _buddy_rows(target, linear_rows, commit_rows, event_rows, pr_rows, active_rows, issue_urls, aidash_jobs_root)
    learning = _learning(target, dev_root, aidash_jobs_root, linear_rows, issue_urls, bool(use_host_sources))
    jobs = _jobs(target, linear_rows, patrol_digest, digest_buffer_path, aidash_jobs_root, bool(use_host_sources))
    if learning and not any(row["job"] == "daily-learning" for row in jobs):
        jobs.append({"job": "daily-learning", "status": "✅ 成功", "summary": f"历史学习输出回读：{len(learning)} 项"})
    lines = [f"## 🗂️ 每日秘书汇总（Cindy's Buddies Daily · {target:%m-%d}）", "", f"**🌟 昨日/今晨亮点（Top 3–5 · {yesterday:%m-%d}）**", ""]
    if highlights:
        for item in highlights:
            refs = " / ".join(item["refs"]) or "—"
            lines.append(f"- **[{_plain(item['space'])}]** {_plain(item['summary'])}（{refs}）")
    else:
        lines.append("- _无_")
    lines += ["", f"**🤖 各 Buddy 工作日报（{yesterday:%m-%d}）**", ""]
    if buddies:
        lines += ["| Buddy / Space | 关联单据 / PR | 工作进展与产出 |", "|---|---|---|"]
        lines += [f"| `{_plain(row['space'])}` | {' / '.join(row['refs']) or '—'} | {_plain(row['summary'])} |" for row in buddies]
    else:
        lines.append("_无_")
    lines += ["", f"**⏱️ 本机定时任务体检（{target:%m-%d} 00:00–06:00 CST）**", ""]
    if jobs:
        lines += ["| 定时任务 | 状态 | 耗时 / 摘要 |", "|---|---|---|"]
        lines += [f"| `{_plain(row['job'])}` | {row['status']} | {_plain(row['summary'])} |" for row in jobs]
    else:
        lines.append("_无_")
    lines += ["", f"**📚 今日学习链接（{target:%m-%d}）**", ""]
    if learning:
        for row in learning:
            category = row["category"] if (str(row["category"]).startswith("[") and "](" in str(row["category"])) else _summary(row["category"], 55)
            lines.append(f"- **{_link(row['title'], row['url']) or _plain(row['title'])}**（{category}）：{_plain(row['tldr'])}")
    else:
        lines.append("_无_")
    payload = {"target": target.isoformat(), "yesterday": yesterday.isoformat(), "highlights": highlights, "buddies": buddies, "jobs": jobs, "learning": learning, "use_host_sources": bool(use_host_sources)}
    return "\n".join(lines), payload


def _buddy_prompt(title: str, markdown: str, linear_issue: dict[str, Any] | None, latest_path: Path) -> str:
    todo_start = markdown.find("## 🎯 今日 Todo")
    separator = markdown.find("\n---", todo_start if todo_start >= 0 else 0)
    todo = markdown[todo_start:separator if separator >= 0 else len(markdown)] if todo_start >= 0 else ""
    secretary_start = markdown.find("## 🗂️ 每日秘书汇总")
    secretary = markdown[secretary_start:] if secretary_start >= 0 else ""
    issue_url = str((linear_issue or {}).get("url") or "").strip()
    identifier = str((linear_issue or {}).get("identifier") or "").strip()
    if not issue_url and re.fullmatch(r"TIA-\d+", identifier): issue_url = f"https://linear.app/tianpeili/issue/{identifier}"
    issue_line = f"\nLinear issue: {issue_url}" if issue_url else ""
    try:
        display_path = "~/" + str(latest_path.expanduser().relative_to(Path.home()))
    except ValueError:
        display_path = str(latest_path)
    return (f"请作为 buddies-daily 的每日秘书，展示并播报 {title}，然后待命回答 Owner 的后续问题。"
            f"\n本地快照：{display_path}{issue_line}\n\n{todo}\n\n{secretary}").strip()


def _buddy_process_data(process: Any) -> dict[str, Any]:
    raw = getattr(process, "stdout", process)
    try:
        value = json.loads(raw) if isinstance(raw, str) and raw.strip() else raw
    except (TypeError, ValueError):
        value = {}
    return value if isinstance(value, dict) else {}


def _buddy_find(data: Any, keys: tuple[str, ...]) -> Any:
    if isinstance(data, dict):
        for key in keys:
            if key in data and data[key] not in (None, ""):
                return data[key]
        for value in data.values():
            found = _buddy_find(value, keys)
            if found not in (None, ""):
                return found
    elif isinstance(data, list):
        for value in data:
            found = _buddy_find(value, keys)
            if found not in (None, ""):
                return found
    return None


def _buddy_run(runner: Any, command: list[str]) -> Any:
    kwargs = {"capture_output": True, "text": True, "check": False, "timeout": 120}
    try:
        return runner(command, **kwargs)
    except TypeError:
        return runner(command)


def publish_buddy_brief(
    target: date, *, title: str, markdown: str, linear_issue: dict[str, Any] | None = None,
    space_label: str = "buddies-daily", agent_name: str = "m2-buddies-daily-r1",
    cwd: Path | None = None, jobs_root: Path | None = None, dispatch_script: Path | None = None,
    dry_run: bool = False, force: bool = False, runner: Any | None = None,
) -> dict[str, Any]:
    dedup_key = f"daily-brief-{target.isoformat()}"
    base = {"buddy_space": space_label, "buddy_agent": agent_name, "dedup_key": dedup_key}
    if dry_run:
        return {"ok": True, "dry_run": True, **base, "created": False}
    root = (jobs_root or (Path.home() / "Library" / "Application Support" / "AIDash" / "jobs")).expanduser()
    daily_dir = root / "daily-brief"
    state_path = daily_dir / "state.json"
    get_runner = runner or subprocess.run
    try:
        get_proc = _buddy_run(get_runner, ["herdr", "agent", "get", agent_name])
        get_data = _buddy_process_data(get_proc)
        status = str(_buddy_find(get_data, ("agent_status", "status", "state")) or "").casefold()
        raw_status = str(getattr(get_proc, "stdout", "")).strip().casefold()
        alive = getattr(get_proc, "returncode", 0) == 0 and (status in {"working", "idle", "done"} or raw_status in {"working", "idle", "done"})
        prior = _read_json(state_path)
        if isinstance(prior, dict) and prior.get("lastDeliveredDate") == target.isoformat() and alive and not force:
            return {"ok": True, "skipped": "already_delivered", **base}
        latest_path = daily_dir / "latest-buddy-brief.md"
        daily_dir.mkdir(parents=True, exist_ok=True)
        latest_path.write_text(markdown, encoding="utf-8")
        (daily_dir / "archive" / f"{target.isoformat()}.md").parent.mkdir(parents=True, exist_ok=True)
        (daily_dir / "archive" / f"{target.isoformat()}.md").write_text(markdown, encoding="utf-8")
        prompt = _buddy_prompt(title, markdown, linear_issue, latest_path)
        if alive:
            proc = _buddy_run(get_runner, ["herdr", "agent", "prompt", agent_name, prompt])
        else:
            dispatch = dispatch_script or (Path(__file__).resolve().parents[3] / "team-lead" / "scripts" / "herdr-dispatch.sh")
            workdir = (cwd or (Path.home() / "Development" / "user-skills")).expanduser()
            proc = _buddy_run(get_runner, [str(dispatch), "--new-workspace", "--workspace-label", space_label, "--name", agent_name, "--kind", "copilot", "--cwd", str(workdir), "--prompt", prompt, "--", "--model", "gemini-4-argon", "--context", "long_context"])
        if getattr(proc, "returncode", 0) != 0:
            return {"ok": False, "error": "Herdr buddy delivery failed", **base}
        data = _buddy_process_data(proc)
        state = {"lastResult": "success", "lastDeliveredDate": target.isoformat(), "buddySpace": space_label, "buddyAgent": agent_name,
                 "paneId": _buddy_find(data, ("paneId", "pane_id")), "workspaceId": _buddy_find(data, ("workspaceId", "workspace_id"))}
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "created": not alive, **base, "pane_id": state["paneId"], "workspace_id": state["workspaceId"], "paneId": state["paneId"], "workspaceId": state["workspaceId"]}
    except (OSError, ValueError, TypeError):
        return {"ok": False, "error": "Herdr buddy delivery failed", **base}
