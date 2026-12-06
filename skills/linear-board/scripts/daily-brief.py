#!/usr/bin/env python3
"""Render and optionally publish the personal Linear daily brief."""
from __future__ import annotations
import argparse, contextlib, importlib.util, json, os, re, subprocess, sys, time
from contextlib import contextmanager
from functools import lru_cache
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from cli_output import bounded_json
from daily_brief_core.next_hop import completion_scope, decide_next_hop, handoff_scope
from daily_brief_core.buddies_secretary import _extract_m3_board_in_flight, _goal_objectives, _humanize_summary, _is_superseded_or_noise, _objective_for, _truncate_boundary, build_secretary_markdown, collect_and_render_buddies_secretary, collect_git_parallel, collect_prs_parallel, collect_sources_parallel, list_issues_fast, prefetch_handoff_scopes, publish_buddy_brief, truncate_markdown_safe
from daily_brief_core.proactive_distillation import PROACTIVE_SECTION_PREFIX, load_proactive_distillation_cards, render_proactive_distillation_section, resolve_instincts_pool_path
CST = timezone(timedelta(hours=8))
OWNER_ID = "0680d5e4-720a-4724-a1d4-b9660c0d1495"
MULTICA_DEFAULT_SERVER_URL = "http://192.168.31.17:18080"
MULTICA_DEFAULT_WORKSPACE_ID = "6f6b9a0b-4375-4ebc-a997-ff0c99b2645c"
MULTICA_OWNER_ID = "1a895cfa-3ed5-45f5-aaf1-a24b10b502fc"
MULTICA_OWNER_EMAIL = "lee@multica.local"
DEFAULT_PARENT = ""
DEFAULT_PROJECT = "user-skills"
DEFAULT_MILESTONE = "Skills Workflow"
PERSONAL_REPOS = ("VitalStride", "CyclingApp", "VoxPocket", "AIDash", "Financial", "shared-design-system", "user-skills", "leepepe.github.io")
_LIVE_PR_MAX_PAGES = 50
EXCLUDED_TERMS = ("work business", "bing", "bingchina", "workplace", "webiq", "sapphire", "flightbook", "china-backport", "devsync", "intern-recruiting", "teams-digest", "my-pr-supervisor")
LEDGER_TOKENS = ("work", "mbp", "wat", "sapphire", "flightbook", "webiq", "bing", "devsync", "china-backport")
CONTAINER_ISSUE_PREFIX_RE = re.compile(r"^\s*\[(?:Epic|Root|M2-Sync)\]", re.I)
BLOCKING = {"NEED_GO", "NEED_OWNER_DECISION", "TASK_BLOCKED", "INPUT_BLOCKED", "REVIEW_FAIL"}
EVENT_RE = re.compile(r"^\s*[-*]\s+(?P<stamp>\S+)\s+\|\s+(?P<body>.*)$")
EMAIL_ACTION_MARKER_RE = re.compile(r"(?m)^[ \t]*<!--\s*GTT-EMAIL-ACTION:v1\s+(\{[^\n]*?\})\s*-->[ \t]*$")
def _extract_email_action(issue: dict[str, Any]) -> dict[str, Any] | None:
    text = str(issue.get("description") or "")
    if "GTT-EMAIL-ACTION:v1" not in text:
        return None
    in_fence = False
    for line in text.splitlines():
        if re.match(r"^\s*(?:```|~~~)", line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = EMAIL_ACTION_MARKER_RE.match(line)
        if not match:
            continue
        try:
            payload = json.loads(match.group(1))
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        item_id, plan_file = str(payload.get("email_item_id") or "").strip(), str(payload.get("plan_file") or "").strip()
        if item_id and plan_file and item_id != "..." and plan_file != "...":
            for key in ("email_url", "target_link"):
                raw_url = str(payload.get(key) or "").strip()
                url_match = re.fullmatch(r"\[[^\]]*\]\(<?(https?://[^>\s)]+)>?\)", raw_url)
                if url_match:
                    payload[key] = url_match.group(1).strip()
            return payload
    return None
def parse_date(value: str) -> date:
    return datetime.now(CST).date() if value == "today" else date.fromisoformat(value)
def _timestamp(value: str) -> datetime | None:
    if not value: return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None: parsed = parsed.replace(tzinfo=CST)
        return parsed.astimezone(CST)
    except (AttributeError, TypeError, ValueError): return None
def _date_in(value: str, target: date) -> bool:
    parsed = _timestamp(value)
    return parsed is not None and parsed.date() == target
def _excluded_text(values: list[str], root_self: bool = False) -> bool:
    text = " ".join(values)
    if root_self and re.search(r"(?<!\w)\[root\](?!\w)", text, re.I): return True
    pattern = r"(?<!\w)(?:" + "|".join(re.escape(x) for x in EXCLUDED_TERMS) + r"|mbp-[a-z0-9-]+|wat[-_ ]\w+|job[-_ ]skills)(?!\w)"
    return bool(re.search(pattern, text, re.I))
def _scope_complete(issue: Any) -> bool:
    return isinstance(issue, dict) and all(k in issue for k in ("title", "parent", "team", "project"))
def _scope_name(value: Any) -> str:
    if isinstance(value, dict): return str(value.get("name") or value.get("key") or "")
    return str(value or "")
def _scope_lookup(identifier: str, client: Any, cache: dict[str, Any], warnings: list[str]) -> dict[str, Any] | None:
    cached = cache.get(identifier)
    if _scope_complete(cached): return cached
    try:
        scope = client.issue_scope(identifier) if client is not None else None
        if not _scope_complete(scope): raise ValueError("Incomplete scope")
        for key in (identifier, scope.get("id"), scope.get("identifier")):
            if key: cache[str(key)] = scope
        return scope
    except Exception:
        warnings.append("Linear scope lookup unavailable or incomplete; affected items excluded")
        return None
def _excluded_issue(issue: dict[str, Any], client: Any = None, cache: dict[str, Any] | None = None, warnings: list[str] | None = None) -> bool:
    if isinstance(issue, dict) and _extract_email_action(issue) is not None: return False
    cache = {} if cache is None else cache
    warnings = [] if warnings is None else warnings
    current = issue
    seen = {str(issue.get("id") or "")} - {""}
    first = True
    while isinstance(current, dict):
        project, team = current.get("project") or {}, current.get("team") or {}
        if _excluded_text([str(current.get("title") or ""), _scope_name(project), _scope_name(team)], root_self=first): return True
        if first and str(current.get("identifier") or "") != "TIA-463" and re.search(r"(?i)(?:\bmbp-wave\d+\b|wat_work_context|intern-recruiting|private-relations\.json|job\s*skills/wat|sapphire-telemetry-analysis)", str(current.get("description") or "")): return True
        first = False
        parent = current.get("parent")
        if parent is None and current.get("parent_issue") is not None:
            parent = current.get("parent_issue")
        if parent is None and current.get("parent_issue_id"):
            parent = {"id": str(current.get("parent_issue_id"))}
        if parent is None: return False
        if not isinstance(parent, dict):
            warnings.append("Linear ancestor scope incomplete; affected items excluded")
            return True
        parent_id = str(parent.get("id") or parent.get("identifier") or "")
        if not parent_id or parent_id in seen:
            warnings.append("Linear ancestor scope incomplete or cyclic; affected items excluded")
            return True
        seen.add(parent_id)
        if not _scope_complete(parent):
            parent = _scope_lookup(parent_id, client, cache, warnings)
            if parent is None: return True
        current = parent
    warnings.append("Linear ancestor scope incomplete; affected items excluded")
    return True
def _issue_is_completed(issue: dict[str, Any], target: date) -> bool:
    state = str((issue.get("state") or {}).get("type") or "").casefold()
    name = str((issue.get("state") or {}).get("name") or "").casefold()
    if state in {"canceled", "cancelled"} or name in {"canceled", "cancelled"}: return False
    completed = str(issue.get("completedAt") or "")
    if completed: return _date_in(completed, target)
    return (state == "completed" or name == "done") and _date_in(str(issue.get("updatedAt") or ""), target)
def _call_with_retry(fn: Callable[[], Any], *, enabled: bool) -> Any:
    delays = (0.5, 1.5) if enabled else ()
    for attempt in range(len(delays) + 1):
        try: return fn()
        except Exception:
            if attempt >= len(delays): raise
            time.sleep(delays[attempt])
def collect_linear(client: Any, target: date, *, scope_cache: dict[str, Any] | None = None, raw_out: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    if client is None: return [], ["Linear source unavailable; no issue data was fabricated"]
    try: issues = _call_with_retry(lambda: list_issues_fast(client, "TIA", limit=None, include_comments=False), enabled=type(client).__name__ == "GraphQLClient")
    except Exception: return [], ["Linear source unavailable; no issue data was fabricated"]
    if raw_out is not None: raw_out[:] = [i for i in issues if isinstance(i, dict)]
    cache, warnings = (scope_cache if scope_cache is not None else {}), []
    for issue in issues:
        if _scope_complete(issue):
            for key in (issue.get("id"), issue.get("identifier")):
                if key: cache[str(key)] = issue
    return [i for i in issues if isinstance(i, dict) and not _excluded_issue(i, client, cache, warnings)], warnings
def _run(command: list[str], *, timeout: int = 15, runner: Callable[..., Any] = subprocess.check_output) -> str:
    return str(runner(command, text=True, stderr=subprocess.DEVNULL, timeout=timeout))
def collect_git(dev_root: Path, target: date, *, runner: Callable[..., Any] = subprocess.check_output) -> tuple[list[dict[str, str]], list[str]]:
    return collect_git_parallel(PERSONAL_REPOS, dev_root, target, run_fn=lambda cmd: _run(cmd, runner=runner), date_in_fn=_date_in, noise_fn=_is_superseded_or_noise, use_threads=(runner is subprocess.check_output))
def _repo_name(repo: str) -> str:
    return re.split(r"\s+", str(repo or "").strip(), maxsplit=1)[0].rstrip("/").rsplit("/", 1)[-1]
def collect_prs(repos: tuple[str, ...], target: date, *, runner: Callable[..., Any] | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    live, active_runner = (runner is None or runner is subprocess.check_output), (subprocess.check_output if runner is None else runner)
    return collect_prs_parallel(repos, target, live=live, run_fn=lambda cmd, timeout=15: _run(cmd, timeout=timeout, runner=active_runner), retry_fn=_call_with_retry, ts_fn=_timestamp, date_in_fn=_date_in, max_pages=_LIVE_PR_MAX_PAGES)

def _ledger_header(lines: list[str]) -> dict[str, str]:
    header = {}
    for line in lines:
        if line.startswith("## "): break
        goal = re.match(r"^#\s*Goal:\s*(.*)$", line, re.I)
        if goal: header["goal"] = goal[1].strip()
        match = re.match(r"^\s*(?:[-*+]\s*)?(project|repo|linear(?: issue)?|goal|status|state|stage|m1)\s*:\s*(.*)$", line, re.I)
        if match: header[match[1].casefold()] = match[2].strip()
    return header

def _ledger_excluded(path: Path, lines: list[str]) -> bool:
    name = path.parent.name.casefold()
    if name.startswith("_watch"): return True
    if re.match(r"^work(?:[-_]|$)", name) or any(name.startswith(token) for token in LEDGER_TOKENS if token != "work"): return True
    header = _ledger_header(lines)
    return any(_excluded_text([value]) or re.search(r"(?i)(?<!\w)(?:bing|sapphire|flightbook|webiq|devsync|china-backport)\w*", value)
               for key, value in header.items() if key in {"project", "repo", "linear", "linear issue", "goal"})

def _ledger_tasks(lines: list[str]) -> list[dict[str, str]]:
    tasks, columns = [], {}
    in_tasks = False
    aliases = {"id": "task", "task id": "task", "task": "task", "title": "title", "标题": "title",
               "status": "state", "状态": "state", "state": "state", "stage": "stage", "m1": "stage",
               "owner": "owner", "writer": "owner", "note": "note", "notes": "note",
               "pr": "ref", "pr/head": "ref", "receipts": "receipts", "ref": "ref"}
    for line in lines:
        if line.strip() == "## Tasks":
            in_tasks = True
            continue
        if in_tasks and line.startswith("## "):
            break
        if not in_tasks or not line.lstrip().startswith("|"): continue
        cells = [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]
        if all(not cell or set(cell) <= {"-", ":"} for cell in cells): continue
        if cells[0].casefold() in {"id", "task", "task id"}:
            columns = {aliases[cell.casefold()]: index for index, cell in enumerate(cells) if cell.casefold() in aliases}
            continue
        if not columns: continue
        row = {key: cells[index] for key, index in columns.items() if index < len(cells)}
        if row.get("task"):
            row["state"] = row.get("state", "").casefold().replace(" ", "_")
            tasks.append(row)
    return tasks

def _ledger_snapshot(path: Path, target: date, client: Any, cache: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    try: lines = path.read_text(encoding="utf-8").splitlines()
    except OSError: return None, ["Handoff ledger unreadable; affected goal excluded"]
    if _ledger_excluded(path, lines): return None, []
    header, warnings = _ledger_header(lines), []
    bound = re.search(r"\bTIA-\d+\b", header.get("linear issue", header.get("linear", "")))
    identifier = bound[0] if bound else ""
    has_yday = any((m_ev := EVENT_RE.match(ln)) and (st := _timestamp(m_ev["stamp"])) is not None and st.date() == target - timedelta(days=1) for ln in lines)
    inferred_done = bool(re.search(r"(?im)^\s*(?:[-*+]\s*)?(?:state|status)\s*:\s*(?:done|completed|canceled|cancelled)\b", "\n".join(lines[:15])) or any("EVT=GOAL_DONE" in ln or ("EVT=GOAL_STATE" in ln and re.search(r"\b(?:done|completed|canceled|cancelled)\b", ln, re.I)) for ln in lines))
    if bound and identifier not in cache and inferred_done and not has_yday: return None, []
    if identifier:
        scope = _scope_lookup(identifier, client, cache, warnings)
        if scope is None or _excluded_issue(scope, client, cache, warnings): return None, warnings
    title = next((line.split(":", 1)[1].strip() for line in lines if re.match(r"^#\s*Goal:", line)), path.parent.name)
    events = []
    remaining = handoff_scope(path, lines) if has_yday else []
    for line in lines:
        match = EVENT_RE.match(line)
        if not match: continue
        stamp = _timestamp(match["stamp"])
        if stamp is None or stamp.date() > target: continue
        fields = {k.strip(): v.strip() for k, v in (part.split("=", 1) for part in match["body"].split(" | ") if "=" in part)}
        if "EVT" not in fields: continue
        if not fields.get("note"):
            fields["note"] = " · ".join(part.strip() for part in match["body"].split(" | ") if "=" not in part)
        fields.update({"timestamp": stamp.isoformat(), "line": line.strip(), "goal": path.parent.name,
                       "title": title, "identifier": identifier, "ledger": path.as_uri(), "repo": header.get("repo", ""), "project": header.get("project", ""), "unfinished_scope": remaining})
        events.append(fields)
    events.sort(key=lambda event: _timestamp(event["timestamp"]))
    return {"goal": path.parent.name, "title": title, "identifier": identifier, "ledger": path.as_uri(),
            "header": header, "repo": header.get("repo", ""), "project": header.get("project", ""), "tasks": _ledger_tasks(lines), "events": events}, warnings

def _parse_ledger(path: Path, target: date) -> tuple[list[dict[str, str]], list[str]]:
    snapshot, warnings = _ledger_snapshot(path, target, None, {})
    return (snapshot["events"] if snapshot else []), warnings

def _active_events(events: list[dict[str, str]]) -> list[dict[str, str]]:
    active: dict[tuple[str, str, str], dict[str, str]] = {}
    for index, event in enumerate(events):
        typ, goal = event.get("EVT", "").upper(), event.get("goal", "")
        if typ in BLOCKING:
            key = (goal, event.get("id", ""), event.get("task") or ("" if event.get("id") else str(index)))
            active[key] = event
        elif typ == "GOAL_DONE":
            active = {key: item for key, item in active.items() if key[0] != goal}
        elif typ in {"ACK", "RESOLVED"} and event.get("id"):
            active = {key: item for key, item in active.items() if not (key[0] == goal and item.get("id") == event["id"])}
        elif typ in {"DONE", "TASK_DONE", "REVIEW_PASS", "PR_MERGED"} and event.get("task"):
            active = {key: item for key, item in active.items() if not (key[0] == goal and item.get("task") == event["task"])}
    return list(active.values())

def collect_handoff(handoff_root: Path, target: date, *, client: Any = None, scope_cache: dict[str, Any] | None = None) -> tuple[list[dict[str, str]], list[dict[str, str]], list[str]]:
    rollup, active, warnings = [], [], []
    cache = {} if scope_cache is None else scope_cache
    if not handoff_root.exists(): return [], [], ["Handoff ledger source unavailable"]
    prefetch_handoff_scopes(handoff_root, target, client, cache)
    stage_events = {"TASK_STARTED": "in_progress", "IN_PROGRESS": "in_progress", "REVIEW_STARTED": "in_review",
                    "IN_REVIEW": "in_review", "TASK_BLOCKED": "blocked", "REVIEW_FAIL": "blocked",
                    "TASK_PLANNED": "planned", "TASK_READY": "ready", "TASK_DONE": "done",
                    "DONE": "done", "REVIEW_PASS": "done", "PR_MERGED": "done"}
    for ledger in sorted(handoff_root.glob("*/ledger.md")):
        snapshot, warns = _ledger_snapshot(ledger.resolve(), target, client, cache)
        warnings.extend(warns)
        if snapshot is None: continue
        events = snapshot["events"]
        rollup.extend(event for event in events if _date_in(event["timestamp"], target - timedelta(days=1)) and event["EVT"].upper() in {"DONE", "PR_MERGED", "GOAL_DONE"} and not _is_superseded_or_noise(event.get("note", "")))
        goal_events = [event for event in events if event["EVT"].upper().startswith("GOAL_") or (not event.get("task") and (event.get("state") or event.get("status")))]
        latest = goal_events[-1] if goal_events else {}
        inferred_state = {"GOAL_STARTED": "in_progress", "GOAL_IN_PROGRESS": "in_progress", "GOAL_IN_REVIEW": "in_review", "GOAL_DONE": "done"}.get(latest.get("EVT", "").upper(), snapshot["header"].get("state", snapshot["header"].get("status", "")))
        goal_state = latest.get("state", latest.get("status", inferred_state)).casefold()
        if latest.get("EVT", "").upper() == "GOAL_DONE" or goal_state in {"done", "completed", "canceled", "cancelled"}: continue
        blockers = _active_events(events)
        for task in snapshot["tasks"]:
            task_events = [event for event in events if event.get("task") == task["task"]]
            stage = task["state"]
            for event in task_events:
                stage = event.get("state", event.get("status", stage_events.get(event["EVT"].upper(), stage))).casefold().replace(" ", "_")
            context = {key: str(snapshot[key]) for key in ("goal", "title", "identifier", "ledger", "repo", "project")}
            context.update(task)
            context["state"] = stage
            for field in ("stage", "note", "ref", "pr"):
                newest = next((event[field] for event in reversed(task_events) if event.get(field)), "")
                if newest: context[field] = newest
            context["stage"] = context.get("stage") or snapshot["header"].get("m1", snapshot["header"].get("stage", ""))
            if stage in {"in_progress", "in_review"} and not any(event.get("task") == task["task"] for event in blockers): active.append({**context, "group": "active"})
            elif stage == "blocked" and not any(event.get("task") == task["task"] for event in blockers):
                # Do not resurrect a resolved event from an older blocked task snapshot.
                if not any(event["EVT"].upper() in BLOCKING for event in task_events):
                    active.append({**context, "EVT": "TASK_BLOCKED", "group": "needs"})
        for event in blockers:
            task = next((task for task in snapshot["tasks"] if task["task"] == event.get("task")), {})
            context = {**task, **event, "state": "blocked", "group": "needs"}
            context["stage"] = event.get("stage") or task.get("stage") or snapshot["header"].get("m1", snapshot["header"].get("stage", ""))
            if task.get("title"): context["title"] = f"{snapshot['title']} / {task['title']}"
            active.append(context)
    return rollup, active, warnings

def collect_ledgers(handoff_root: Path, target: date) -> tuple[list[dict[str, str]], list[str]]:
    rollup, _, warnings = collect_handoff(handoff_root, target + timedelta(days=1))
    return rollup, warnings

def _closed_issue(issue: dict[str, Any]) -> bool:
    state = issue.get("state") or {}
    return str(state.get("type") or "").casefold() in {"completed", "canceled", "cancelled"} or str(state.get("name") or "").casefold() in {"done", "canceled", "cancelled"}

def _brief_issue(issue: dict[str, Any]) -> bool:
    return bool(re.match(r"\[Daily Brief\b", str(issue.get("title") or ""), re.I) or re.search(r"<!-- GTT-LINEAR-DEDUP:daily-brief-\d{4}-\d{2}-\d{2} -->", str(issue.get("description") or "")))

def _needs_decision(issue: dict[str, Any], labels: str, state: str) -> bool:
    if _extract_email_action(issue) is not None and state not in {"in progress", "inprogress", "started"}: return True
    title = str(issue.get("title") or "")
    if re.search(r"(?i)\b(blocked|needs decision|owner decision)\b|待拍板|待选型", f"{title} {labels} {state}"): return True
    clauses = f"{title}\n{issue.get('description') or ''}"
    return bool(re.search(r"(?i)(?:demo|gallery|选型)[^\n.!。]{0,100}(?:awaiting|waiting for|pending|待拍板|待选|待你选择)|(?:awaiting|waiting for|pending|待拍板|待选)[^\n.!。]{0,100}(?:demo|gallery|选型)", clauses))

def _ledger_context(item: dict[str, str]) -> str:
    stage = " / ".join(value for value in (item.get("state", ""), item.get("stage", "")) if value)
    details = " · ".join(str(item[key]) for key in ("task", "title", "EVT", "note", "ref", "pr", "receipts", "owner") if item.get(key))
    if not details: details = item.get("line", "")
    return f"{item.get('goal', 'goal')}: {details}" + (f" [M1: {stage}]" if stage else "") + f" {item.get('ledger', '')}"

def _item(text: str, source: str) -> str: return f"{text} _(source: {source})_"
def _issue_context(issue: dict[str, Any]) -> str:
    project = (issue.get("project") or {}).get("name") or "personal"
    return f"{issue.get('identifier', 'Linear')} {issue.get('title', '')} [{project}] {issue.get('url', '')}".strip()

def _plain(value: Any) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", str(value or ""))
    text = re.sub(r"<((?:https?://|file:///)[^>\s]+)>", r"\1", text)
    text = re.sub(r"</?[A-Za-z][^>]*>", "", text)
    text = re.sub(r"<(?!=)|(?<![<=!])>", "", text)
    return re.sub(r"\s+", " ", re.sub(r"[*`|]", "", text)).strip()

def _short(value: Any, limit: int) -> str:
    return _plain(value)[:limit].strip()

def _code(value: Any) -> str:
    return f"`{_plain(value)}`"

def _link(url: Any, label: str) -> str:
    url = str(url or "")
    if not re.match(r"^(?:https?://|file:///)", url) or re.search(r"[\s<>]", url): return ""
    return f"[{_plain(label)}]({url.replace('|', '%7C').replace('(', '%28').replace(')', '%29')})"

LAYERS = (
    ("Products & Apps", "产品与应用", ("voxpocket", "aidash", "financial", "vitalstride", "cyclingapp", "webiqsearch", "nas", "nascontrol")),
    ("Shared Foundations", "共享底座", ("shared-design-system", "designsystem", "shared-ci", "shared-telemetry", "raven", "agent-herdr")),
    ("Engineering Workflows", "工程工作流与技能", ("user-skills", "linear-board", "m2-dispatcher", "personal-m2-assistant", "team-lead", "my-designer", "design-studio", "code-review", "repo-kit", "skill-contract", "workflow-hub")),
    ("Knowledge & Narrative", "知识沉淀与叙事", ("knowledge-digest", "daily learn", "knowledge", "retro-loop", "story-craft", "save-tool", "leepepe.github.io", "blog demos")),
)
REFERENCE_RE = re.compile(r"\bTIA-\d+\b|(?<![\w])(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|PR)?#\d+\b")
PR_URL_RE = re.compile(r"https://github\.com/([^/\s()]+/[^/\s()]+)/pull/(\d+)\b")
EXPLICIT_PR_RE = re.compile(r"^(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)|PR)?#(\d+)$", re.I)


def _pr_url(reference: str, repo: str = "") -> str:
    match = EXPLICIT_PR_RE.fullmatch(reference)
    if not match: return ""
    owner_repo, number = match.groups()
    destination = owner_repo or repo
    return f"https://github.com/{destination}/pull/{number}" if destination else ""


def _reference_label(reference: str) -> str:
    match = EXPLICIT_PR_RE.fullmatch(reference)
    return f"#{match[2]}" if match else reference


def _has_reference_link(text: str, reference: str) -> bool:
    label = _reference_label(reference)
    return bool(re.search(r"\[" + re.escape(reference) + r"\]\([^)]*\)", text)
                or (label != reference and re.search(r"\[" + re.escape(label) + r"\]\([^)]*\)", text)))


def _layer(project: str, item: dict[str, Any]) -> int:
    def match(text: str, tokens: tuple[str, ...]) -> bool:
        return any(re.search(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])", text.casefold()) for token in tokens)
    # A concrete product/foundation/engineering/knowledge destination outranks incidental title mentions.
    destination = " ".join((project, str(item.get("repo") or ""), str(item.get("project") or "")))
    slug = str(item.get("goal") or project or "").casefold()
    if re.search(r"(?<![a-z0-9])user-skills(?![a-z0-9])", destination.casefold()) or slug.startswith(("us-", "wf", "skill-retro-", "agent-retro-")):
        return 2
    for index in (0, 1, 3):
        if match(destination, LAYERS[index][2]): return index
    if slug.startswith(("vs-", "cycling-", "vp-")): return 0
    if slug.startswith(("sds-", "strata-")): return 1
    context = " ".join(str(item.get(key) or "") for key in ("goal", "title", "subject", "note"))
    for index in (3, 0, 1, 2):
        if match(context, LAYERS[index][2]): return index
    if re.search(r"(?i)\b(?:demo gallery|ui gallery|gallery)\b", context): return 0
    return 2

def _reference_context(item: dict[str, Any], project: str = "") -> str:
    text = " ".join(str(item.get(key) or "") for key in ("url", "ref", "pr", "note", "title", "subject"))
    repo = re.split(r"\s+", str(item.get("repo") or "").strip(), maxsplit=1)[0]
    if repo and not repo.startswith(("/", "file://")) and repo.count("/") == 1: return repo
    known = PERSONAL_REPOS + ("VitalStride", "CyclingApp", "WebIQSearch", "Nas", "NasControl", "shared-ci", "shared-telemetry", "raven", "agent-herdr")
    if repo and _repo_name(repo).casefold() in {token.casefold() for token in known}: return f"LeePepe/{_repo_name(repo)}"
    match = PR_URL_RE.search(text)
    if match: return match[1]
    name = _repo_name(project)
    if name.casefold() in {token.casefold() for token in known}: return f"LeePepe/{name}"
    slug = str(item.get("goal") or project or "").casefold()
    for prefix, mapped in (("vs-", "VitalStride"), ("cycling-", "CyclingApp"), ("vp-", "VoxPocket"), ("sds-", "shared-design-system"), ("aidash-", "AIDash"), ("us-", "user-skills"), ("skill-retro-", "user-skills"), ("agent-retro-", "user-skills")):
        if slug.startswith(prefix): return f"LeePepe/{mapped}"
    context = " ".join((project, str(item.get("goal") or ""), str(item.get("title") or "")))
    matches = [token for token in known if re.search(r"(?<![a-z0-9])" + re.escape(token.casefold()) + r"(?![a-z0-9])", context.casefold())]
    return f"LeePepe/{matches[0]}" if len(matches) == 1 else ""

def _reference_urls(items: list[dict[str, Any]]) -> dict[str, str]:
    urls = {}
    for item in items:
        identifier = str(item.get("identifier") or "")
        if re.fullmatch(r"TIA-\d+", identifier) and _link(item.get("url"), identifier): urls[identifier] = item["url"]
        for value in item.values():
            if not isinstance(value, str): continue
            for label, url in re.findall(r"\[([^\]]+)\]\(([^)]+)\)", value):
                if re.fullmatch(r"TIA-\d+", label) and _link(url, label): urls.setdefault(label, url)
    return urls

def _trim_unclosed_parens(text: str) -> str:
    for o, c in (("(", ")"), ("（", "）"), ("[", "]")):
        while text.count(o) > text.count(c):
            idx = text.rfind(o)
            if idx < 0: break
            text = text[:idx].rstrip(" -·:：,，;") or (text[:idx] + text[idx + 1:])
    return text.rstrip(" -·:：,，;")

def _is_container_issue(issue: dict[str, Any] | None) -> bool:
    return bool(isinstance(issue, dict) and CONTAINER_ISSUE_PREFIX_RE.match(str(issue.get("title") or "")) and _extract_email_action(issue) is None)

def _clean_todo_title(value: Any) -> str:
    raw = _plain(value)
    if not raw: return ""
    stripped = re.sub(r"^\s*\[Goal\]\s*[A-Za-z0-9][A-Za-z0-9_.-]*(?:[:：]\s*|\s+[—–-]\s+|\s+(?=\S))", "", raw, flags=re.I)
    if stripped != raw and stripped.strip() and not stripped.lstrip().startswith(("(", "（")): return stripped.strip()
    return re.sub(r"^\s*\[Goal\]\s*", "", raw, flags=re.I).strip() or raw

def _linked_text(value: Any, issue_urls: dict[str, str], repo: str = "", *, limit: int | None = None, close_parens: bool = False, word_boundary: bool = False) -> str:
    text = _plain(value)
    pr_urls = {f"#{match[2]}": match[0] for match in PR_URL_RE.finditer(str(value or ""))}
    for reference in REFERENCE_RE.findall(text):
        url = _pr_url(reference, repo)
        if url: pr_urls[reference] = url
    if limit is not None:
        end = limit
        for match in REFERENCE_RE.finditer(text):
            if match.start() < end < match.end():
                end = match.start()
                break
        if word_boundary and len(text) > end:
            text = _truncate_boundary(text, end)
            if text.endswith("…") and len(text) > 1 and re.match(r"[A-Za-z0-9]", text[-2]) and re.match(r"[A-Za-z0-9]", _plain(value)[len(text) - 1:len(text)]):
                prefix = re.sub(r"[A-Za-z0-9]+$", "", text[:-1]).rstrip(" -·:：,，;")
                if prefix:
                    text = prefix + "…"
        else:
            text = text[:end].strip()
        if close_parens:
            text = _trim_unclosed_parens(text)
    def replace(match: re.Match[str]) -> str:
        label = match[0]
        if label.startswith("TIA-"):
            return _link(issue_urls.get(label) or f"https://linear.app/tianpeili/issue/{label}", label)
        url = pr_urls.get(label) or _pr_url(label, repo)
        return _link(url, _reference_label(label)) or "PR"
    # URLs are destinations, not text tokens to rewrite inside a destination.
    return "".join(_link(part, "链接") if re.match(r"^(?:https?://|file:///)", part) else REFERENCE_RE.sub(replace, part)
                   for part in re.split(r"((?:https?://|file:///)[^\s]+)", text))

def _source_refs(item: dict[str, Any], issue_urls: dict[str, str], repo: str) -> list[str]:
    text = " ".join(str(item.get(key) or "") for key in ("identifier", "task", "title", "subject", "note", "ref", "pr"))
    labels = list(dict.fromkeys(REFERENCE_RE.findall(text)))
    for match in PR_URL_RE.finditer(text):
        label = f"#{match[2]}"
        if label not in labels: labels.append(label)
    pr_urls = {f"#{match[2]}": match[0] for match in PR_URL_RE.finditer(text)}
    return [_link(pr_urls[label], label) if label in pr_urls else _linked_text(label, issue_urls, repo) for label in labels]

TODO_BUCKETS = {
    "needs": "🚨 待你拍板（Needs Decision）",
    "active": "🔨 在途跟进（In Progress）",
    "planned": "📌 今日计划（Planned & Learn）",
    "recommended": "💡 昨日完结顺推（Recommended Next-Hop）",
}

def _area(project: str, item: dict[str, Any]) -> str:
    generic = {"", "personal", "personal project", "agent workflow", "handoff"}
    layer = _layer(project, item)
    destination = _repo_name(str(item.get("repo") or project))
    context = " ".join(str(item.get(key) or "") for key in ("goal", "title", "subject"))
    if destination.casefold() not in generic | {"user-skills"}: context = destination + " " + context
    for token in LAYERS[layer][2]:
        if re.search(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])", context.casefold()):
            return {"voxpocket": "VoxPocket", "aidash": "AIDash", "financial": "Financial", "vitalstride": "VitalStride", "cyclingapp": "CyclingApp", "webiqsearch": "WebIQSearch", "nas": "Nas", "nascontrol": "NasControl"}.get(token, destination if destination.casefold() == token else token)
    return destination if destination.casefold() not in generic else _plain(item.get("goal") or item.get("title") or item.get("identifier") or "完成事项")

def _completed_sources(yesterday: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any], str]]:
    sources = [((item.get("project") or {}).get("name") or "Personal", item, "Linear")
               for item in linear if _issue_is_completed(item, yesterday) and not _brief_issue(item) and not _is_container_issue(item) and not _is_superseded_or_noise(f"{item.get('title') or ''} {item.get('description') or ''}") and not _excluded_text([str(item.get("title") or ""), str((item.get("project") or {}).get("name") or "")], root_self=True)]
    sources += [(_repo_name(item["repo"]), item, "Git") for item in commits if (not item.get("timestamp") or _date_in(item["timestamp"], yesterday)) and not _is_superseded_or_noise(item.get("subject", ""))]
    sources += [(_repo_name(item["repo"]), item, "PR") for item in prs if (not item.get("merged_at") or _date_in(item["merged_at"], yesterday)) and not _is_superseded_or_noise(item.get("title", ""))]
    sources += [(item.get("goal", "Handoff"), item, "ledger") for item in events
                if (not item.get("timestamp") or _date_in(item["timestamp"], yesterday)) and item.get("EVT", "DONE").upper() in {"DONE", "PR_MERGED", "GOAL_DONE"} and not _is_superseded_or_noise(f"{item.get('note') or ''} {item.get('title') or ''}")]
    return sources

@lru_cache(maxsize=1)
def _load_jev_runner() -> Callable[..., Any]:
    path = Path(__file__).resolve().parents[2] / "team-lead/scripts/jev_client.py"
    spec = importlib.util.spec_from_file_location("daily_brief_jev", path)
    if not spec or not spec.loader: raise ImportError("Canonical Jev client unavailable")
    module = importlib.util.module_from_spec(spec)
    old_flag = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally: sys.dont_write_bytecode = old_flag
    return module.jev_decide

def _terminal_next_hop(text: str) -> bool:
    return bool(re.search(r"(?i)(?:清理(?:归档)?|归档|archive|archival|cleanup|clean up|close stale|cancel stale).{0,60}(?:过期|旧单|obsolete|stale|tickets?|issues?|单据|工单)|(?:过期|obsolete|stale).{0,30}(?:归档|cleanup|archive)|(?:fix typo|修正错别字|纯治理)", text))

def _next_hop_decision(item: dict[str, Any], jev_runner: Callable[..., Any] | None) -> tuple[str, float, str] | None:
    try: runner = jev_runner if jev_runner is not None else _load_jev_runner()
    except Exception: runner = lambda **kwargs: None
    context = {**item, "parts": [_plain(part)[:500] for part in item["parts"]]}
    return decide_next_hop(context, runner, layer_name=LAYERS[item["layer"]][0])

def _recommendations(yesterday: date, linear: list[dict[str, Any]], commits: list[dict[str, Any]], events: list[dict[str, Any]], prs: list[dict[str, Any]], entries: dict[str, dict[str, Any]], issue_urls: dict[str, str], jev_runner: Callable[..., Any] | None = None) -> list[dict[str, Any]]:
    covered_ids = set(REFERENCE_RE.findall(" ".join(str(entry["ref"]) + " " + " ".join(entry["parts"]) for entry in entries.values())))
    covered_topics = {topic for entry in entries.values() for topic in entry["topics"]}
    areas: dict[str, dict[str, Any]] = {}
    for project, item, source in _completed_sources(yesterday, linear, commits, events, prs):
        area = _area(project, item)
        key = area.casefold()
        labels = _source_refs(item, issue_urls, _reference_context(item, project))
        identifiers = set(re.findall(r"\bTIA-\d+\b", " ".join(labels)))
        if key in covered_topics or identifiers & covered_ids:
            continue
        repo = _reference_context(item, project)
        pr_match = PR_URL_RE.search(" ".join(str(item.get(k) or "") for k in ("url", "ref", "pr")))
        identifier = str(item.get("identifier") or next(iter(sorted(identifiers)), ""))
        if source == "PR" or pr_match:
            number = str(item.get("number") or (pr_match[2] if pr_match else ""))
            url = pr_match[0] if pr_match else (f"https://github.com/{repo}/pull/{number}" if repo and number else "")
            action = _link(url, f"#{number}" if number else "PR")
            identity = identifier or url
            priority = 0
        elif identifier:
            action = _linked_text(identifier, issue_urls)
            identity = identifier
            priority = 1
        elif source == "Git" and repo and item.get("sha"):
            action = _link(f"https://github.com/{repo}/commit/{item['sha']}", str(item["sha"]))
            identity = f"{repo}:{item['sha']}"
            priority = 3
        else:
            action = _link(item.get("ledger"), "记录")
            identity = str(item.get("task") or item.get("id") or item.get("goal"))
            priority = 2
        if not action:
            continue
        layer = _layer(project, item)
        gallery = layer == 0 and bool(re.search(r"(?i)\b(?:demo|gallery)\b|画廊|原型", " ".join(str(item.get(k) or "") for k in ("goal", "title", "subject", "note"))))
        source_text = " ".join(str(item.get(k) or "") for k in ("title", "subject", "note")) or str(item.get("goal") or "")
        candidate = {"area": area, "layer": layer, "gallery": gallery, "terminal": _terminal_next_hop(source_text), "identities": {identity}, "priority": priority, "unfinished_scope": completion_scope(item),
                     "action": action, "ref": identifier or " · ".join(labels) or area, "repo": repo,
                     "parts": [_item(_issue_context(item) if source == "Linear" else _ledger_context(item) if source == "ledger" else f"{area}: {item.get('title') or item.get('subject') or ''} {action}", source)]}
        if key not in areas:
            areas[key] = candidate
            continue
        current = areas[key]
        current["gallery"] |= gallery
        current["terminal"] &= candidate["terminal"]
        current["identities"].add(identity)
        current["parts"].extend(candidate["parts"])
        current["unfinished_scope"] = list(dict.fromkeys(current["unfinished_scope"] + candidate["unfinished_scope"]))[:8]
        if (priority, action) < (current["priority"], current["action"]):
            for field in ("priority", "action", "ref", "repo"):
                current[field] = candidate[field]
    eligible = []
    for item in areas.values():
        decision = _next_hop_decision(item, jev_runner)
        if decision is None: continue
        item["next_hop_kind"], item["next_hop_priority"], item["decision_source"] = decision
        eligible.append(item)
    result = []
    for item in sorted(eligible, key=lambda row: (-row["next_hop_priority"], not row["gallery"], row["layer"], row["area"].casefold()))[:3]:
        area = item["area"]
        if item["next_hop_kind"] == "gallery_pick": summary = f"拍板 {area} 画廊并进实现"
        elif item["next_hop_kind"] == "story_or_retro": summary = f"提炼 {area} 复盘/技术博客"
        elif item["next_hop_kind"] == "downstream_adopt": summary = f"验证 {area} 下游接入与门禁"
        elif item["layer"] == 0: summary = f"验证 {area} 本地安装/构建读回"
        else: summary = f"实测 {area} 首轮端到端链路"
        result.append({**item, "group": "recommended", "summary": summary, "action": "源自昨日 " + item["action"], "stages": [], "topics": [area.casefold()],
                       "parts": [summary, *item["parts"]]})
    return result

def _brief_title(target: date) -> str:
    yesterday = target - timedelta(days=1)
    return f"[Daily Brief {target.isoformat()}] 昨日汇总 ({yesterday:%m-%d}) 与今日 Todo ({target:%m-%d})"

@lru_cache(maxsize=1)
def _load_backlog_groomer_module() -> Any:
    path = Path(__file__).resolve().parent / "backlog_groomer.py"
    spec = importlib.util.spec_from_file_location("daily_brief_backlog_groomer", path)
    if not spec or not spec.loader: return None
    module = importlib.util.module_from_spec(spec)
    old_flag = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally: sys.dont_write_bytecode = old_flag
    return module

def _normalize_groomed_top3_items(raw_items: list[dict[str, Any]] | None, entries: dict[str, dict[str, Any]], issue_urls: dict[str, str]) -> list[dict[str, Any]]:
    if not raw_items: return []
    out, seen_idents = [], set()
    for raw in raw_items:
        if not isinstance(raw, dict) or raw.get("ready_to_push") is False: continue
        ident = str(raw.get("identifier") or raw.get("ref") or "").strip()
        if ident and ident.casefold() in seen_idents: continue
        url = str(raw.get("url") or issue_urls.get(ident) or (f"https://linear.app/tianpeili/issue/{ident}" if re.fullmatch(r"TIA-\d+", ident) else "")).strip()
        if ident and url and re.fullmatch(r"TIA-\d+", ident): issue_urls.setdefault(ident, url)
        action = str(raw.get("action") or "").strip()
        if not action or not (re.search(r"\]\(", action) or action.startswith("`")):
            action = _link(url, "打开") if url else _code(f"@bot {ident or 'push'}")
        raw_title = _plain(raw.get("summary") or raw.get("title") or ident or "顺推待办")
        summary = (raw_title if raw_title.startswith("顺推") else f"顺推 {raw_title}")[:25].strip()
        project = str(raw.get("project") or "user-skills").strip()
        ref = ident if re.fullmatch(r"TIA-\d+", ident) else (str(raw.get("ref") or project).strip() or "backlog")
        repo, score = _reference_context(raw, project), float(raw.get("composite_score") or raw.get("roi_score") or raw.get("next_hop_priority") or 0.75)
        if ident: seen_idents.add(ident.casefold())
        out.append({"group": "recommended", "summary": summary, "action": action, "ref": ref, "repo": repo, "stages": [], "topics": [_area(project, raw).casefold()],
                    "parts": [summary, _item(f"{ident} {_plain(raw.get('title') or summary)} [{project}] {url}".strip(), "backlog groomer")],
                    "next_hop_kind": str(raw.get("readiness_choice") or "backlog_top3_push"), "next_hop_priority": score,
                    "decision_source": str(raw.get("decision_source") or "backlog_groomer"), "groomed_top3": True, "groomed_identifier": ident})
    return out

def _annotate_groomed_entry(entry: dict[str, Any], groomed: dict[str, Any], rank: int) -> None:
    entry.update({"groomed_top3": True, "groomed_rank": rank, "groomed_identifier": str(groomed.get("groomed_identifier") or groomed.get("identifier") or groomed.get("ref") or "").strip()})
    raw_summary = _plain(entry.get("summary") or "")
    if not raw_summary.startswith("Top3 "): entry["summary"] = f"Top3 {raw_summary}".strip()

def _canonical_rollup_project(project: str, item: dict[str, Any], repo: str) -> str:
    slug = str(item.get("goal") or project or "").strip().casefold()
    for prefix, mapped in (("vs-", "vitalstride"), ("cycling-", "cyclingapp"), ("vp-", "voxpocket"), ("sds-", "shared-design-system"), ("strata-", "shared-design-system"), ("aidash-", "aidash"), ("us-", "user-skills"), ("skill-retro-", "user-skills"), ("agent-retro-", "user-skills"), ("wf", "user-skills"), ("learn-", "leepepe.github.io")):
        if slug.startswith(prefix):
            if not repo or repo.startswith("file://") or _repo_name(repo).casefold() in {mapped, "personal"}:
                return mapped
    if repo and not repo.startswith("file://"): return _repo_name(repo).casefold()
    return _repo_name(project).casefold() or "personal"

def _rollup_identities(project: str, item: dict[str, Any], repo: str) -> tuple[set[str], set[str], set[str], str]:
    text = " ".join(str(item.get(k) or "") for k in ("identifier", "title", "subject", "note", "ref", "pr", "url", "sha", "line"))
    tias, prs, shas = set(re.findall(r"\bTIA-\d+\b", text)), {f"{m[1].casefold()}#{m[2]}" for m in PR_URL_RE.finditer(text)}, set()
    for token in REFERENCE_RE.findall(text):
        pr_match = None if token.startswith("TIA-") else EXPLICIT_PR_RE.fullmatch(token)
        if pr_match and (pr_match[1] or repo): prs.add(f"{(pr_match[1] or repo).casefold()}#{pr_match[2]}")
    if item.get("number") and repo: prs.add(f"{repo.casefold()}#{item['number']}")
    raw_sha = str(item.get("sha") or "").strip().casefold()
    if re.fullmatch(r"[0-9a-f]{7,40}", raw_sha): shas.add(raw_sha[:7])
    for m in re.finditer(r"(?i)(?:sha=|commit=|merge_sha=|head_sha=|merged(?:\s+to\s+main)?\s*\(|at\s+|->\s*|\bcommit\s+|\(\s*)([0-9a-f]{7,40})(?=\b|\s*\))", text): shas.add(m.group(1)[:7].casefold())
    goal = str(item.get("goal") or "").strip().casefold()
    if not goal:
        gm = re.search(r"(?i)\[Goal\]\s*([A-Za-z0-9][A-Za-z0-9_-]{2,})", text) or re.search(r"(?i)\bGoal\s+([a-z0-9]+(?:-[a-z0-9]+)+)\b", text)
        if gm: goal = gm.group(1).casefold()
    return tias, prs, shas, goal

def _format_rollup_result(raw_result: Any, item: dict[str, Any], repo: str, issue_urls: dict[str, str], goal_objectives: dict[str, dict[str, Any]], linear_titles: dict[str, str]) -> str:
    cleaned_raw = re.sub(r"(?i)\bPR\s+(?=(?:PR\b|#\d+\b))", "", str(raw_result or "")).strip()
    cleaned_plain = _plain(cleaned_raw)
    noise_re = r"(?i)(?:^\s*(?:feat|fix|refactor|perf|chore|docs|test|ci|build|[a-z][a-z0-9_-]*)\s*(?:\([^)]*\))?!?:|^\s*\[goal\]|\b(?:sha|commit)=[0-9a-f]{6,}|\bstatus=(?:FIXED_AND_MERGED|HEALTHY_NO_ISSUES|PR_MERGED)\b|\b(?:prior_pr|post_fix_count)=|\bwriter\s+r\d+\s+commit\b|\bmerged\s+pr\b|\bpr\s+#?\d*\s*merged\b|\ball\s+tasks\s+done\b|\bfolded\s+into\s+pr\b|\brecorded\s+fixed_and_merged\b|\bcommitted\s+[0-9a-f]{7,}\b|^merge\s+pull\s+request\b)"
    has_noise = bool(re.search(noise_re, cleaned_plain))
    objective = _objective_for(item, goal_objectives, linear_titles) if (goal_objectives.get("by_slug") or linear_titles) else ""
    if has_noise or objective:
        humanized = _humanize_summary(cleaned_plain, objective, limit=56)
        if humanized and humanized != "完成交付":
            return _trim_unclosed_parens(truncate_markdown_safe(humanized, 56))
        if has_noise:
            fallback_humanized = _humanize_summary(cleaned_plain, "", limit=56)
            if fallback_humanized and fallback_humanized != "完成交付":
                return _trim_unclosed_parens(truncate_markdown_safe(fallback_humanized, 56))
    fallback_source = cleaned_raw or cleaned_plain or str(item.get("title") or item.get("subject") or item.get("note") or item.get("goal") or "").strip()
    linked = re.sub(r"\bPR\s+PR\b", "PR", _linked_text(fallback_source, issue_urls, repo, limit=56, close_parens=True, word_boundary=True))
    if len(_plain(linked)) > 56:
        linked = _linked_text(_trim_unclosed_parens(_plain(linked)[:56]), issue_urls, repo, limit=56, close_parens=True, word_boundary=True)
    return linked or truncate_markdown_safe(cleaned_plain, 56)


def _summarize_completed(raw_result: Any, item: dict[str, Any] | None = None, repo: str = "", issue_urls: dict[str, str] | None = None, goal_objectives: dict[str, dict[str, Any]] | None = None, linear_titles: dict[str, str] | None = None) -> str:
    return _format_rollup_result(raw_result, item or {}, repo, issue_urls or {}, goal_objectives or {}, linear_titles or {})


def render_brief(target: date, linear: list[dict[str, Any]], commits: list[dict[str, str]], events: list[dict[str, str]], warnings: list[str], prs: list[dict[str, Any]] | None = None, ledger_active: list[dict[str, str]] | None = None, *, jev_runner: Callable[..., Any] | None = None, groomed_top3: list[dict[str, Any]] | None = None, buddies_section: str | None = None, dev_root: Path | None = None, aidash_jobs_root: Path | None = None, digest_buffer_path: Path | None = None, patrol_digest: dict[str, dict[str, Any]] | None = None, instincts_pool: Path | str | None = None, proactive_cards: list[dict[str, Any]] | None = None, proactive_ready_count: int | None = None) -> tuple[str, list[dict[str, Any]]]:
    if buddies_section is None:
        buddies_section, _ = collect_and_render_buddies_secretary(target, linear, commits, events, prs or [], ledger_active or [], dev_root=dev_root, aidash_jobs_root=aidash_jobs_root, digest_buffer_path=digest_buffer_path, patrol_digest=patrol_digest)
    yesterday = target - timedelta(days=1)
    lines = [f"<!-- GTT-LINEAR-DEDUP:daily-brief-{target.isoformat()} -->", "## 🎯 今日 Todo（直接勾 `[x]` 或评论 `@bot 1, 2`）", ""]
    entries: dict[str, dict[str, Any]] = {}
    by_identifier = {str(issue.get("identifier")): issue for issue in linear if issue.get("identifier")}
    issue_urls = _reference_urls([*linear, *commits, *events, *(prs or []), *(ledger_active or [])])
    goal_objectives = _goal_objectives(dev_root)
    linear_titles: dict[str, str] = {}
    for item in linear:
        ident = str(item.get("identifier") or "")
        cleaned_t = re.sub(r"^\s*\[(?:Goal|Epic)\]\s*[A-Za-z0-9_-]+\s*[:：]\s*", "", str(item.get("title") or "")).strip()
        if re.search(r"[一-龥]", cleaned_t) and re.fullmatch(r"TIA-\d+", ident):
            linear_titles[ident] = cleaned_t
    m3_has_hub, m3_in_flight = _extract_m3_board_in_flight(linear, by_identifier=by_identifier, goal_objectives=goal_objectives)
    for index, issue in enumerate(linear):
        if _closed_issue(issue) or _brief_issue(issue) or _is_container_issue(issue): continue
        title_str = str(issue.get("title") or "")
        state = str((issue.get("state") or {}).get("name") or (issue.get("state") or {}).get("type") or "").casefold()
        raw_labels = issue.get("labels") or {}
        label_nodes = raw_labels.get("nodes", []) if isinstance(raw_labels, dict) else raw_labels
        labels = " ".join(str(x.get("name", "")) for x in label_nodes)
        group = None
        if _needs_decision(issue, labels, state): group = "needs"
        elif not m3_has_hub and state in {"in progress", "in review", "started", "inprogress", "in_review"}: group = "active"
        elif (state in {"todo", "backlog"} and issue.get("priority") in {1, 2}) or re.match(rf"\[Daily Learn {re.escape(target.isoformat())}\]", title_str): group = "planned"
        if group:
            key = str(issue.get("identifier") or issue.get("id") or f"linear-{index}")
            email_meta = _extract_email_action(issue)
            email_url = str((email_meta or {}).get("email_url") or (email_meta or {}).get("target_link") or "").split("#", 1)[0].strip()
            action_link = _link(email_url, "📧 打开原邮件") if email_url else _link(issue.get("url") or issue_urls.get(key) or (f"https://linear.app/tianpeili/issue/{key}" if re.fullmatch(r"TIA-\d+", key) else ""), "打开")
            summary_text = _clean_todo_title((email_meta or {}).get("brief_summary") or title_str or key) or key
            entries[key] = {"group": group, "parts": [_item(_issue_context(issue), "Linear TIA")],
                            "summary": summary_text, "action": action_link,
                            "ref": key, "repo": _reference_context(issue, (issue.get("project") or {}).get("name", "")),
                            "topics": [_area((issue.get("project") or {}).get("name", ""), issue).casefold()], "stages": []}
    if m3_has_hub:
        hub_url = str((by_identifier.get("TIA-463") or {}).get("url") or issue_urls.get("TIA-463") or "https://linear.app/tianpeili/issue/TIA-463")
        issue_urls.setdefault("TIA-463", hub_url)
        for m3_idx, m3_item in enumerate(m3_in_flight):
            ident = m3_item["issue"]
            bound = by_identifier.get(ident) if ident else None
            if bound and (_closed_issue(bound) or _brief_issue(bound) or _is_container_issue(bound)): continue
            topic = m3_item["topic_id"]
            readable, bound_title = str(m3_item.get("readable_summary") or "").strip(), (_clean_todo_title(bound.get("title")) if bound else "")
            summary_text = readable or bound_title or (_truncate_boundary(f"{topic}: {m3_item['stage_summary']}", 25) if topic and m3_item["stage_summary"] and not re.match(r"^(?:T|TK)\d+\s*\(", m3_item["stage_summary"], re.I) else (topic or ident or "M3 在途任务"))
            ref = ident or "TIA-463"
            key = ident or f"m3:{topic or m3_item['session_id'] or m3_idx}"
            target_url = str((bound or {}).get("url") or issue_urls.get(ident) or (f"https://linear.app/tianpeili/issue/{ident}" if ident else hub_url))
            if ident and target_url: issue_urls.setdefault(ident, target_url)
            stage_label = " · ".join(v for v in (m3_item["host"], m3_item["stage_summary"]) if v)
            pane_hint = str(m3_item.get("pane_id") or m3_item.get("session_id") or topic or "").strip()
            repo = _reference_context(bound or {"title": topic}, ((bound or {}).get("project") or {}).get("name") or topic)
            parts = ([_item(_issue_context(bound), "Linear TIA")] if bound else []) + [_item(f"{topic or ref} [{m3_item['host'] or 'M3'}] {m3_item['stage_summary']} {target_url}".strip(), "M3 TIA-463")]
            if key in entries:
                if entries[key]["group"] != "needs": entries[key]["group"] = "active"
                entries[key]["parts"].extend(parts)
                if stage_label and stage_label not in entries[key]["stages"]: entries[key]["stages"].append(stage_label)
                if topic: entries[key]["topics"].append(topic.casefold())
                if pane_hint and not entries[key].get("m3_pane"): entries[key]["m3_pane"] = pane_hint
                if topic and not entries[key].get("m3_topic"): entries[key]["m3_topic"] = topic
            else:
                entries[key] = {"group": "active", "parts": parts, "summary": summary_text, "action": _link(target_url, "打开"),
                                "ref": ref, "repo": repo, "topics": [_area(topic, bound or {"title": topic}).casefold(), *( [topic.casefold()] if topic else [] )],
                                "stages": [stage_label] if stage_label else [], "m3_pane": pane_hint, "m3_topic": topic}
    rank = {"needs": 0, "active": 1, "planned": 2}
    for item in ledger_active or []:
        identifier = item.get("identifier", "")
        bound_issue = by_identifier.get(identifier)
        if bound_issue and (_closed_issue(bound_issue) or _brief_issue(bound_issue) or _is_container_issue(bound_issue)): continue
        if _is_container_issue(item): continue
        group = item.get("group", "needs")
        if group not in rank or (m3_has_hub and group == "active"): continue
        key = identifier or f"ledger:{item.get('goal', '')}"
        if key not in entries:
            parts = [_item(_issue_context(bound_issue), "Linear TIA")] if bound_issue else []
            raw_ledger_summary = (bound_issue or {}).get("title") or item.get("title") or item.get("goal")
            entries[key] = {"group": group, "parts": parts, "summary": _clean_todo_title(raw_ledger_summary) or str(raw_ledger_summary or ""),
                            "action": _link((bound_issue or {}).get("url") or item.get("ledger"), "打开"), "ref": identifier or item.get("goal", "goal"),
                            "repo": _reference_context(item, item.get("goal", "")), "topics": [], "stages": []}
        entry = entries[key]
        entry["topics"].append(_area(item.get("goal", ""), item).casefold())
        if not entry["repo"]: entry["repo"] = _reference_context(item, item.get("goal", ""))
        if rank[group] < rank[entry["group"]]: entry["group"] = group
        entry["parts"].append(_item(_ledger_context(item), "handoff ledger"))
        stage = "/".join(value for value in (item.get("state"), item.get("stage")) if value)
        if stage: entry["stages"].append(f"{item.get('task') or item.get('goal')}: {stage}")
    base_recommendations = list(_recommendations(yesterday, linear, commits, events, prs or [], entries, issue_urls, jev_runner))
    groomed_new: list[dict[str, Any]] = []
    if groomed_top3:
        closed_or_excluded_ids = {str(i.get("identifier") or "").strip().casefold() for i in linear if i.get("identifier") and (_closed_issue(i) or _brief_issue(i) or _is_container_issue(i))}
        selected_groomed = 0
        for groomed in _normalize_groomed_top3_items(groomed_top3, entries, issue_urls):
            if selected_groomed >= 3: break
            if CONTAINER_ISSUE_PREFIX_RE.match(str(groomed.get("summary") or "").removeprefix("顺推 ").strip()): continue
            ident = str(groomed.get("groomed_identifier") or groomed.get("identifier") or groomed.get("ref") or "").strip()
            if ident and ident.casefold() in closed_or_excluded_ids: continue
            existing = entries.get(ident) or (next((e for e in entries.values() if str(e.get("ref") or "").strip().casefold() == ident.casefold()), None) if ident else None)
            if existing is not None:
                if existing.get("group") in {"needs", "active"}:
                    continue
                selected_groomed += 1
                _annotate_groomed_entry(existing, groomed, selected_groomed)
            else:
                selected_groomed += 1
                groomed["groomed_rank"] = selected_groomed
                groomed_new.append(groomed)
        groomed_ids = {str(item.get("groomed_identifier") or item.get("identifier") or item.get("ref") or "").strip() for item in groomed_new}
        base_recommendations = [item for item in base_recommendations if str(item.get("ref") or "").strip() not in groomed_ids]
    rec_items = (groomed_new + base_recommendations)[:3]
    for index, item in enumerate(rec_items):
        entries[f"recommended:{index}"] = item
    todos = []
    for group, heading in TODO_BUCKETS.items():
        if not any(entry["group"] == group for entry in entries.values()): continue
        if lines[-1]: lines.append("")
        lines += [f"**{heading}**", ""]
        for entry in entries.values():
            if entry["group"] != group: continue
            number = len(todos) + 1
            summary = _linked_text(entry["summary"], issue_urls, entry["repo"], limit=25, close_parens=True) or "待办"
            refs = " / ".join([entry["ref"], *dict.fromkeys(entry["stages"])])
            reference = _linked_text(entry["ref"], issue_urls, entry["repo"])
            if not REFERENCE_RE.search(entry["ref"]): reference = _code(entry["ref"])
            for stage in dict.fromkeys(entry["stages"]):
                reference += " · " + (_linked_text(stage, issue_urls, entry["repo"]) if REFERENCE_RE.search(stage) else _code(stage))
            action = entry["action"] or _code(f"@bot {number}")
            lines.append(f"- [ ] **[{number}] {summary}** · {action} · {reference}")
            todos.append({"number": number, "text": " · ".join(dict.fromkeys(entry["parts"])), "summary": summary,
                          "full_summary": _plain(entry["summary"]) or _plain(summary),
                          "action": action, "ref": refs, "group": group, "stages": list(dict.fromkeys(entry["stages"])),
                          **{key: entry[key] for key in ("next_hop_kind", "next_hop_priority", "decision_source", "groomed_top3", "groomed_rank", "groomed_identifier", "m3_pane", "m3_topic") if key in entry}})
    if not todos: lines.append("- 无已核实待办。")
    resolved_proactive = proactive_cards
    resolved_proactive_total = proactive_ready_count
    if resolved_proactive is None and instincts_pool is not None:
        resolved_proactive, resolved_proactive_total = load_proactive_distillation_cards(Path(instincts_pool).expanduser(), reference_now=target, issue_urls=issue_urls)
    proactive_md = render_proactive_distillation_section(resolved_proactive or [], ready_total=resolved_proactive_total)
    if proactive_md:
        lines += ["", "---", "", *proactive_md.splitlines()]
    rollup_records: list[dict[str, Any]] = []

    def _find_matching_record(layer_idx: int, c_proj: str, tias: set[str], pr_keys: set[str], shas: set[str], goal_key: str, *, match_goal: bool) -> dict[str, Any] | None:
        same_scope = lambda r: r["layer"] == layer_idx and (r["c_proj"] == c_proj or "personal" in {r["c_proj"], c_proj})
        preds = (lambda r: same_scope(r) and bool(pr_keys and (r["prs"] & pr_keys)), lambda r: same_scope(r) and bool(tias and (r["tias"] & tias)),
                 lambda r: same_scope(r) and bool(shas and (r["shas"] & shas)), lambda r: same_scope(r) and bool(match_goal and goal_key and r["goal"] == goal_key),
                 lambda r: r["layer"] == layer_idx and c_proj not in {"personal", "agent workflow", "handoff", "unknown"} and r["c_proj"] == c_proj)
        return next((rec for pred in preds for rec in rollup_records if pred(rec)), None)

    def _upsert_rollup(source_kind: str, project: str, item: dict[str, Any], primary: str, raw_result: Any, extra_refs: list[str] | None = None) -> None:
        repo = _reference_context(item, project)
        layer_idx, c_proj = _layer(project, item), _canonical_rollup_project(project, item, repo)
        refs = [r for r in dict.fromkeys([primary, *_source_refs(item, issue_urls, repo), *(extra_refs or [])]) if r and r != "PR"]
        tias, pr_keys, shas, goal_key = _rollup_identities(project, item, repo)
        for detail in (goal_objectives.get("by_pr", {}).get(k) for k in {pk.rsplit("/", 1)[-1] for pk in pr_keys}):
            if detail:
                goal_key = goal_key or str(detail.get("slug") or "").casefold()
                tias.update(detail.get("tias", []))
                shas.update(detail.get("shas", []))
        for detail in (goal_objectives.get("by_tia", {}).get(k) for k in list(tias)):
            if detail and (c_proj == "personal" or not detail.get("repo_short") or detail.get("repo_short") == c_proj):
                goal_key = goal_key or str(detail.get("slug") or "").casefold()
                tias.update(detail.get("tias", []))
                shas.update(detail.get("shas", []))
        if goal_key and goal_key in goal_objectives.get("by_slug", {}):
            detail = goal_objectives["by_slug"][goal_key]
            if c_proj == "personal" or not detail.get("repo_short") or detail.get("repo_short") == c_proj:
                tias.update(detail.get("tias", []))
                shas.update(detail.get("shas", []))
        match_rec = _find_matching_record(layer_idx, c_proj, tias, pr_keys, shas, goal_key, match_goal=source_kind in {"event", "commit"})
        result_str = _format_rollup_result(raw_result, item, repo, issue_urls, goal_objectives, linear_titles)
        if match_rec is not None:
            for ref in refs:
                if ref not in match_rec["refs"]:
                    insert_at = len(match_rec["refs"]) if (ref.startswith("`") and match_rec["refs"]) else next((idx for idx, ex in enumerate(match_rec["refs"]) if ex.startswith("`")), len(match_rec["refs"]))
                    match_rec["refs"].insert(insert_at, ref)
            match_rec["tias"].update(tias)
            match_rec["prs"].update(pr_keys)
            match_rec["shas"].update(shas)
            match_rec["goal"] = match_rec["goal"] or goal_key
            if match_rec["c_proj"] == "personal" and c_proj != "personal":
                match_rec["c_proj"] = c_proj
            canonical_names = {"voxpocket": "VoxPocket", "aidash": "AIDash", "financial": "Financial", "vitalstride": "VitalStride", "cyclingapp": "CyclingApp", "shared-design-system": "shared-design-system", "shared-ci": "shared-ci", "user-skills": "user-skills", "leepepe.github.io": "leepepe.github.io"}
            if c_proj in canonical_names and match_rec["project"].casefold() not in canonical_names:
                match_rec["project"] = canonical_names[c_proj]
            if (match_rec["result"] in {"", "完成", "PR"} and result_str not in {"", "完成", "PR"}) or (source_kind == "linear" and re.search(r"[一-龥]", result_str) and not re.search(r"[一-龥]", match_rec["result"])):
                match_rec["result"] = result_str
            return
        rollup_records.append({"layer": layer_idx, "c_proj": c_proj, "project": _linked_text(project, issue_urls, repo), "refs": refs or ([primary] if primary else ["—"]),
                               "result": result_str, "tias": set(tias), "prs": set(pr_keys), "shas": set(shas), "goal": goal_key, "source": source_kind})

    for bridge_item in [*(events or []), *(commits or [])]:
        b_repo = _reference_context(bridge_item, str(bridge_item.get("goal") or bridge_item.get("repo") or ""))
        b_repo_short = _canonical_rollup_project(str(bridge_item.get("goal") or bridge_item.get("repo") or ""), bridge_item, b_repo)
        b_tias, b_prs, b_shas, b_goal = _rollup_identities(str(bridge_item.get("goal") or ""), bridge_item, b_repo)
        if not (b_tias or b_prs or b_shas):
            continue
        pr_shorts = {k.rsplit("/", 1)[-1] for k in b_prs}
        detail = goal_objectives["by_slug"].setdefault(b_goal, {"slug": b_goal, "repo_short": b_repo_short, "objective": "", "tias": [], "prs": [], "shas": []}) if b_goal else {"slug": "", "repo_short": b_repo_short, "objective": "", "tias": [], "prs": [], "shas": []}
        detail.setdefault("repo_short", b_repo_short)
        detail["tias"] = sorted(set(detail.get("tias", [])) | b_tias)
        detail["prs"] = sorted(set(detail.get("prs", [])) | pr_shorts)
        detail["shas"] = sorted(set(detail.get("shas", [])) | b_shas)
        for pr_short in detail["prs"]:
            cur = goal_objectives["by_pr"].setdefault(pr_short, detail)
            if cur is not detail and (not cur.get("repo_short") or cur.get("repo_short") == b_repo_short):
                cur["tias"] = sorted(set(cur.get("tias", [])) | set(detail["tias"]))
                cur["shas"] = sorted(set(cur.get("shas", [])) | set(detail["shas"]))
        for tia_id in detail["tias"]:
            existing_tia = goal_objectives["by_tia"].get(tia_id)
            if existing_tia is None:
                goal_objectives["by_tia"][tia_id] = detail
            elif existing_tia is not detail and b_goal and existing_tia.get("slug") == b_goal:
                existing_tia["prs"] = sorted(set(existing_tia.get("prs", [])) | set(detail["prs"]))
                existing_tia["shas"] = sorted(set(existing_tia.get("shas", [])) | set(detail["shas"]))
    for pr in prs or []:
        if _is_superseded_or_noise(pr.get("title", "")): continue
        repo = _reference_context(pr, pr["repo"])
        number = str(pr.get("number") or str(pr.get("url", "")).rstrip("/").rsplit("/", 1)[-1])
        ref = _link(pr.get("url"), f"#{number}" if number.isdigit() else "PR") or (_linked_text(f"#{number}", issue_urls, repo) if number.isdigit() else "PR")
        metrics = ", ".join(f"{k}={pr[k]}" for k in ("additions", "deletions", "changed_files") if pr.get(k) is not None)
        _upsert_rollup("pr", _repo_name(pr["repo"]), pr, ref, pr.get("title"), [_code(metrics)] if metrics else None)
    for issue in linear:
        if not _issue_is_completed(issue, yesterday) or _brief_issue(issue) or _is_container_issue(issue) or _is_superseded_or_noise(f"{issue.get('title') or ''} {issue.get('description') or ''}"): continue
        project = (issue.get("project") or {}).get("name") or "Personal"
        identifier = str(issue.get("identifier") or issue.get("id") or "Linear")
        ref = _linked_text(identifier, issue_urls) if REFERENCE_RE.search(identifier) else _link(issue.get("url"), identifier) or _code(identifier)
        _upsert_rollup("linear", project, issue, ref, issue.get("title"))
    for event in reversed(events):
        event_note = str(event.get("note") or "")
        if re.search(r"(?i)\bstatus=HEALTHY_NO_ISSUES\b", event_note) or _is_superseded_or_noise(f"{event_note} {event.get('title') or ''}"):
            continue
        ref = str(event.get("identifier") or event.get("task") or event.get("id") or event.get("EVT", "event"))
        repo = _reference_context(event, event.get("goal", ""))
        link = _linked_text(ref, issue_urls, repo) if REFERENCE_RE.search(ref) else _link(event.get("ref") or event.get("pr") or event.get("ledger"), ref) or _code(ref)
        result = event.get("note") or event.get("title") or event.get("EVT", "完成")
        _upsert_rollup("event", event.get("goal", "Handoff"), event, link, result)
    for commit in commits:
        if _is_superseded_or_noise(commit.get("subject", "")): continue
        _upsert_rollup("commit", _repo_name(commit["repo"]), commit, _code(commit["sha"]), str(commit.get("subject") or ""))
    rollup: list[list[tuple[str, str, str]]] = [[] for _ in LAYERS]
    for rec in rollup_records:
        # Cap visible refs per row (at most 4 core #PR/TIA links, prioritizing PR links before extra TIA mentions).
        clickable = sorted([r for r in rec["refs"] if "](" in r], key=lambda r: (0 if r.startswith("[#") else 1))
        other = [r for r in rec["refs"] if "](" not in r and not (clickable and re.fullmatch(r"`[0-9a-fA-F]{3,40}`", r))]
        metrics = [r for r in other if r.startswith("`additions=")]
        extra = ([f"`+{len(clickable) - 4}`"] if len(clickable) > 4 else []) + (metrics[:1] if metrics else ([] if clickable else other[: max(1, 3 - len(clickable[:4]))]))
        rollup[rec["layer"]].append((rec["project"], " · ".join(r for r in clickable[:4] + extra if r), rec["result"]))
    count = sum(len(rows) for rows in rollup)
    lines += ["", "---", "", f"## 📊 昨日完成 ({yesterday:%m-%d} · {count} 项 · workflow-hub 四大方向)"]
    for index, ((name, translation, _), rows) in enumerate(zip(LAYERS, rollup), 1):
        lines += ["", f"### {index}. {name}（{translation} · {len(rows)} 项）", ""]
        if not rows:
            lines.append("_无_")
            continue
        lines += ["| 项目 | 单据 / PR | 一句话结果 |", "|---|---|---|"]
        for project, ref, result in rows:
            lines.append(f"| **{project}** | {ref} | {result} |")
    lines += ["", "---", "", *buddies_section.splitlines()]
    if warnings:
        lines += ["", "**Source warnings:**", *[f"- {_linked_text(warning, issue_urls)}" for warning in sorted(set(warnings))]]
    return "\n".join(lines).rstrip() + "\n", todos


def _load_linear_module(*, dry_run: bool = False) -> Any:
    path = Path(__file__).resolve().parents[2] / "team-lead/scripts/linear-sync.py"
    spec = importlib.util.spec_from_file_location("linear_sync", path)
    if not spec or not spec.loader:
        return None
    module = importlib.util.module_from_spec(spec)
    old_bytecode_flag = sys.dont_write_bytecode
    try:
        if dry_run: sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old_bytecode_flag
    return module

def _load_linear_client(*, dry_run: bool = False) -> Any:
    module = _load_linear_module(dry_run=dry_run)
    if module is None: return None
    key = module.load_api_key()
    return module.GraphQLClient(key, allow_refresh=not dry_run) if key else None

@contextmanager
def _proposal_lock():
    import fcntl
    path = Path(os.environ.get("LINEAR_DAILY_BRIEF_LOCK", "~/.cache/linear-daily-brief/propose.lock")).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

def _canceled_issue(issue: dict[str, Any]) -> bool:
    state = issue.get("state") or {}
    return any(str(state.get(key) or "").casefold() in {"canceled", "cancelled"} for key in ("type", "name"))

def _prior_daily_brief_date(issue: dict[str, Any], current_date: str) -> bool:
    if not current_date: return False
    text = f"{issue.get('title') or ''} {issue.get('description') or ''}"
    match = re.search(r"<!--\s*GTT-LINEAR-DEDUP:daily-brief-(\d{4}-\d{2}-\d{2})\s*-->", text) or re.search(r"\[Daily Brief\s+(\d{4}-\d{2}-\d{2})\]", text, re.I)
    return bool(match and match.group(1) < current_date)

def propose(client: Any, title: str, markdown: str, parent: str | None = DEFAULT_PARENT, dedup_key: str | None = None, *, issues_override: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    if client is None: return None
    team = client.team_metadata("TIA")
    match = re.search(r"\d{4}-\d{2}-\d{2}", title)
    current_date = match[0] if match else ""
    marker = dedup_key or (f"daily-brief-{current_date}" if current_date else "")
    if not re.fullmatch(r"daily-brief-\d{4}-\d{2}-\d{2}", marker): raise ValueError("Invalid Daily Brief marker")
    if not current_date: current_date = marker.removeprefix("daily-brief-")
    exact_comment = f"<!-- GTT-LINEAR-DEDUP:{marker} -->"
    # Enumeration includes closed issues; narrower marker helpers can create duplicates.
    issues = list(issues_override) if issues_override is not None else list_issues_fast(client, "TIA", limit=None, include_comments=False)
    marker_matches = [issue for issue in issues if exact_comment in str(issue.get("description") or "")]
    candidates = marker_matches or [issue for issue in issues if issue.get("title") == title]
    existing = min(candidates, key=_canceled_issue) if candidates else None
    states = team.get("states", {}).get("nodes", [])
    todo = next((s for s in states if str(s.get("name", "")).casefold() == "todo" and s.get("id")), None)
    done = next((s for s in states if (str(s.get("name", "")).casefold() == "done" or str(s.get("type", "")).casefold() == "completed") and s.get("id")), None)
    if (not existing or _canceled_issue(existing)) and todo is None: raise ValueError("TIA Todo state unavailable")
    for old in issues:
        if existing and old.get("id") == existing.get("id"): continue
        if not _prior_daily_brief_date(old, current_date) or _canceled_issue(old): continue
        old_state = old.get("state") or {}
        is_done = str(old_state.get("name") or "").casefold() == "done" or str(old_state.get("type") or "").casefold() == "completed"
        has_assignee = bool((old.get("assignee") or {}).get("id"))
        if (done and not is_done) or has_assignee:
            retire_kwargs: dict[str, Any] = {"assignee_id": None, "clear_assignee": True}
            if done and not is_done: retire_kwargs["state_id"] = str(done["id"])
            client.update_issue(old["id"], **retire_kwargs)
    kwargs: dict[str, Any] = {"title": title, "description": markdown, "assignee_id": OWNER_ID}
    parent_key = str(parent or "").strip()
    if parent_key:
        parent_issue = client.issue(parent_key)
        parent_team = parent_issue.get("team") or {}
        if not parent_issue.get("id") or not (parent_team.get("key") == "TIA" or (not parent_team.get("key") and parent_team.get("id") == team["id"])):
            raise ValueError("Daily Brief parent is not verified in team TIA")
        kwargs["parent_id"] = parent_issue["id"]
    else:
        kwargs["parent_id"] = None
        projects = (team.get("projects") or {}).get("nodes") or []
        project = next((p for p in projects if str(p.get("name", "")).casefold() == DEFAULT_PROJECT.casefold() and p.get("id")), None)
        if project:
            kwargs["project_id"] = str(project["id"])
            if hasattr(client, "project_milestones"):
                ms = next((m for m in (client.project_milestones(str(project["id"])) or []) if str(m.get("name", "")).casefold() == DEFAULT_MILESTONE.casefold() and m.get("id")), None)
                if ms: kwargs["project_milestone_id"] = str(ms["id"])
    if existing:
        if _canceled_issue(existing):
            kwargs["state_id"] = todo["id"]
        if not parent_key:
            kwargs["clear_parent"] = True
        return client.update_issue(existing["id"], **kwargs)
    kwargs["team_id"] = team["id"]
    kwargs["state_id"] = todo["id"]
    return client.create_issue(**kwargs)

@lru_cache(maxsize=1)
def _load_issue_brief_module() -> Any:
    path = Path(__file__).resolve().parents[2] / "issue-brief/scripts/verify_issue_format.py"
    spec = importlib.util.spec_from_file_location("daily_brief_issue_brief", path)
    if not spec or not spec.loader: raise ImportError("Canonical verify_issue_format unavailable")
    module = importlib.util.module_from_spec(spec)
    old_flag = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally: sys.dont_write_bytecode = old_flag
    return module

def _command_script_token(match: re.Match[str]) -> str:
    raw = match.group(0).strip("`")
    script_m = re.search(r"([A-Za-z0-9_.-]+\.(?:py|sh|ts))\b", raw)
    if script_m: return f"`{script_m.group(1)}`"
    tool_m = re.match(r"^\s*([A-Za-z0-9_./-]+)", raw)
    return f"`{Path(tool_m.group(1)).name}`" if tool_m else ""

def _sanitize_human_zone_text(text: str) -> str:
    cleaned = re.sub(r"\[Skill Retro\s+L[0-3]\]\s*", "", str(text or ""), flags=re.I)
    cleaned = re.sub(r"(?<![A-Za-z0-9_-])(?:S(?:1[0-2]|[1-9])|M[1-5](?!\s*(?:Max|Pro|Ultra|芯片|机型|Mac|iPad)\b)|EV-\d{1,4}|DC-\d{1,4}|H[1-5]|R10|V[1-5])(?![A-Za-z0-9_-])", "", cleaned)
    cleaned = re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "", cleaned)
    cleaned = re.sub(r"(?<![A-Za-z0-9_-])[0-9a-f]{7,40}(?![A-Za-z0-9_-])", "", cleaned)
    cleaned = re.sub(r"`[^`\n]*(?:(?<![A-Za-z0-9_/-])(?:python3?|pytest|bash|sh|curl|gh|multica|git)\s+\S+|\./scripts/\S+)[^`\n]*`", _command_script_token, cleaned)
    cleaned = re.sub(r"(?:(?<![A-Za-z0-9_/-])(?:python3?|pytest|bash|sh|curl|gh|multica|git)\s+\S+(?:\s+--?[A-Za-z0-9_-]+|\s+\S+\.py\b)(?:\s+--?[A-Za-z0-9_=.-]+)*)|(?:\./scripts/[A-Za-z0-9_./-]+(?:\s+--?[A-Za-z0-9_=.-]+)*)", _command_script_token, cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" ·—-：:")

def _extract_skill_retro_digest_proposals(patrol_digest: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    roi_entry = patrol_digest.get("skill-retro-diagnostic") or patrol_digest.get("skills-roi-diagnostic")
    sr = roi_entry.get("skill_retro") if isinstance(roi_entry, dict) else None
    if not isinstance(sr, dict): return {}, []
    raw_props = sr.get("proposals")
    return (sr, [p for p in raw_props if isinstance(p, dict)]) if isinstance(raw_props, list) else (sr, [])

def _load_daily_patrol_digest_entries(target: date) -> dict[str, dict[str, Any]]:
    try:
        entries = (_load_multica_loop_runner().load_daily_digest_buffer() or {}).get("entries")
        if not isinstance(entries, dict): return {}
        today_map, prev_map = entries.get(target.isoformat()), entries.get((target - timedelta(days=1)).isoformat())
        merged = {lid: dict(e) for lid, e in (today_map.items() if isinstance(today_map, dict) else ()) if isinstance(e, dict)}
        for lid, e in (prev_map.items() if isinstance(prev_map, dict) else ()):
            if lid not in merged and isinstance(e, dict) and e.get("actionable"): merged[lid] = dict(e)
        return merged
    except Exception: return {}

def render_dual_zone_brief(target: date, plan_a_markdown: str, todos: list[dict[str, Any]], *, rollup_counts: dict[str, int] | None = None, patrol_digest: dict[str, dict[str, Any]] | None = None, proactive_cards: list[dict[str, Any]] | None = None) -> str:
    """Render a strict Dual-Zone issue body wrapping Plan A daily brief context inside <details>."""
    issue_brief = _load_issue_brief_module()
    completed_total = sum((rollup_counts or {}).values()) if rollup_counts else sum(1 for ln in plan_a_markdown.splitlines() if ln.startswith("| **"))
    todo_total = len(todos)
    resolved_patrol = patrol_digest if patrol_digest is not None else _load_daily_patrol_digest_entries(target)
    skill_retro_meta, skill_retro_proposals = _extract_skill_retro_digest_proposals(resolved_patrol)
    actionable_patrols = [(lid, e) for lid, e in sorted(resolved_patrol.items()) if isinstance(e, dict) and e.get("actionable") and (e.get("items") or (lid in {"skills-roi-diagnostic", "skill-retro-diagnostic"} and skill_retro_proposals))]
    bucket_label_map = {"needs": "待你拍板阻塞项，确认后才能继续推进", "active": "在途跟进任务，保持进度与质量验收", "planned": "今日高优计划与推荐学习事项", "recommended": "基于昨日完结成果顺推的下一步动作"}
    groomed = [row for row in todos if row.get("groomed_top3") and row.get("group") not in {"needs", "active"}][:3]
    if groomed:
        groomed_nums = {row.get("number") for row in groomed}
        ordinary = [row for row in todos if row.get("number") not in groomed_nums]
        display_rows = sorted(ordinary[: max(0, 8 - len(groomed))] + groomed, key=lambda r: int(r.get("number") or 0))[:8]
    else:
        display_rows = todos[:8]
    proactive_list = [c for c in (proactive_cards or []) if isinstance(c, dict)][:3]
    retro_note = f"、含 {len(skill_retro_proposals)} 项技能自演进提案" if skill_retro_proposals else ""
    proactive_note = f"、{len(proactive_list)} 项正向讨论沉淀候选" if proactive_list else ""
    patrol_note = f"（已聚合 {len(resolved_patrol)} 路工程自动巡检{retro_note}{proactive_note}）" if resolved_patrol else (f"（含 {len(proactive_list)} 项正向讨论沉淀候选）" if proactive_list else "")
    tldr = (f"昨日共完成 {completed_total} 项产出，今日聚焦 {todo_total} 项重点待办{patrol_note}，勾选或留言即可派发执行。" if (todo_total or actionable_patrols or proactive_list)
            else f"昨日共完成 {completed_total} 项产出{patrol_note}，今日暂无阻塞或待拍板事项。")
    items: list[str | dict[str, Any]] = []
    seen_human_what: set[str] = set()
    for idx, row in enumerate(display_rows, 1):
        is_groomed = bool(row.get("groomed_top3")) and row.get("group") not in {"needs", "active"}
        raw_sum = str(row.get("full_summary") or row.get("summary") or "待办事项")
        if is_groomed and not raw_sum.startswith(("顺推", "Top3")): raw_sum = f"顺推 {raw_sum}"
        summary = truncate_markdown_safe(_sanitize_human_zone_text(raw_sum) or "待办事项", 64)
        if is_groomed and not summary.startswith("Top3"): summary = truncate_markdown_safe(_sanitize_human_zone_text(f"Top3 {summary}") or "Top3 顺推待办", 64)
        link_tokens = [tok for tok in (str(row.get("action") or "").strip(), str(row.get("ref") or "").strip()) if tok and "](" in tok]
        what = f"{summary}（{link_tokens[0]}）" if (link_tokens and "](" not in summary) else summary
        number = int(row.get("number") or idx)
        bucket_desc = bucket_label_map.get(str(row.get("group") or ""), "今日重点跟进事项")
        why = f"Top3 顺推 #{number}：依赖已就绪，勾选或按编号派发" if is_groomed else f"#{number} {bucket_desc}"
        seen_human_what.add(_plain(what).casefold())
        items.append(f"- [ ] **[{number}] {what}** — {why}")
    next_num = len(items) + 1
    for prop in skill_retro_proposals[:2]:
        if len(items) >= 10:
            break
        p_what = truncate_markdown_safe(_sanitize_human_zone_text(str(prop.get("human_what") or prop.get("title") or "").strip()), 64)
        p_why = truncate_markdown_safe(_sanitize_human_zone_text(str(prop.get("human_why") or prop.get("plain_reason") or prop.get("action") or "").strip()), 80) or "技能四层自演进高信号防呆项"
        if p_what and _plain(p_what).casefold() not in seen_human_what:
            seen_human_what.add(_plain(p_what).casefold())
            items.append(f"- [ ] **[{next_num}] {p_what}** — {p_why}")
            next_num += 1
    for lid, entry in actionable_patrols[:3]:
        if len(items) >= 11:
            break
        if lid in {"skills-roi-diagnostic", "skill-retro-diagnostic"} and skill_retro_proposals:
            continue
        for cand in [it for it in (entry.get("items") or [])[:1] if isinstance(it, dict)]:
            p_what = truncate_markdown_safe(_sanitize_human_zone_text(str(cand.get("what") or lid)), 64)
            p_why = truncate_markdown_safe(_sanitize_human_zone_text(str(cand.get("why") or entry.get("summary") or "巡检聚合跟进")), 80)
            if p_what and _plain(p_what).casefold() not in seen_human_what:
                seen_human_what.add(_plain(p_what).casefold())
                items.append(f"- [ ] **[{next_num}] {p_what}** — {p_why}")
                next_num += 1
                break
    for card in proactive_list:
        if len(items) >= 12:
            break
        c_what = truncate_markdown_safe(_sanitize_human_zone_text(f"沉淀候选：{card.get('rule_summary') or ''}"), 64)
        c_why = truncate_markdown_safe(_sanitize_human_zone_text(f"{card.get('recurrence_count', 1)} 次复现 -> `{card.get('target_path') or ''}`"), 80)
        if c_what and _plain(c_what).casefold() not in seen_human_what:
            seen_human_what.add(_plain(c_what).casefold())
            items.append(f"- [ ] **[{next_num}] {c_what}** — {c_why}")
            next_num += 1
    if not items:
        items.append({"what": "保持常规巡检与节奏", "why": "当前无阻塞或高优待办事项"})
    stripped_plan_a = re.sub(r"\A<!--\s*GTT-LINEAR-DEDUP:[^\n]*-->\n?", "", plan_a_markdown).strip()
    if resolved_patrol:
        patrol_md_lines = ["", "## 🛡️ 工程自动巡检与自愈摘要（`auto_fix_and_digest_only`）", ""] + [
            f"- **`{lid}`** (`actionable={e.get('actionable')}`, `delta={e.get('delta_count', 0)}`): {e.get('summary') or 'clean'}"
            for lid, e in sorted(resolved_patrol.items()) if isinstance(e, dict)]
        if skill_retro_meta or skill_retro_proposals:
            patrol_md_lines += ["", "### 🧬 4-Layer Skill Retro Digest (`retro_story_engine.py skill-retro`)", "",
                                f"- **Cohort**: `sessions={skill_retro_meta.get('sample_size', 0)}` · `slow_flywheel_ready={skill_retro_meta.get('slow_flywheel_ready', False)}` · `proposals={len(skill_retro_proposals)}` · `observation_pool={skill_retro_meta.get('observation_pool_count', 0)}`"]
            patrol_md_lines += [f"- **`[{p.get('priority', 'P2')}][{p.get('layer', 'L0')}] {p.get('skill')}`** (`{p.get('category')}`): {p.get('plain_reason') or p.get('title') or ''} — {p.get('action') or ''}" for p in skill_retro_proposals[:4]]
        stripped_plan_a = (stripped_plan_a + "\n" + "\n".join(patrol_md_lines)).strip()
    dedup_key = f"daily-brief-{target.isoformat()}"
    rendered = issue_brief.render_dual_zone_issue(tldr=tldr, items=items, cursor=dedup_key, extra_comments=[f"<!-- GTT-LINEAR-DEDUP:{dedup_key} -->"], ai_context_md=stripped_plan_a or f"- `date`: `{target.isoformat()}`")
    verification = issue_brief.verify_dual_zone_issue(rendered)
    if not verification["ok"]: raise ValueError(f"Dual-Zone daily brief verification failed: {verification['violations']}")
    return rendered


@lru_cache(maxsize=1)
def _load_multica_loop_runner() -> Any:
    path = Path(__file__).resolve().parents[2] / "team-lead/scripts/multica_loop_runner.py"
    spec = importlib.util.spec_from_file_location("daily_brief_multica_loop", path)
    if not spec or not spec.loader:
        raise ImportError("Canonical multica_loop_runner unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    old_flag = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old_flag
    return module

def publish_multica_brief(target: date, *, title: str, dual_zone_markdown: str, server_url: str = MULTICA_DEFAULT_SERVER_URL, workspace_id: str = MULTICA_DEFAULT_WORKSPACE_ID, assignee_id: str = MULTICA_OWNER_ID, priority: str = "medium", status: str = "todo", dry_run: bool = False, multica_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None) -> dict[str, Any]:
    loop_mod = _load_multica_loop_runner()
    dedup_key = f"daily-brief-{target.isoformat()}"
    kwargs: dict[str, Any] = {"title": title, "description": dual_zone_markdown, "cursor": dedup_key, "assignee_id": assignee_id, "priority": priority, "status": status,
                              "retire_prior_prefix": "[Daily Brief", "current_date": target.isoformat(), "server_url": server_url, "workspace_id": workspace_id, "dry_run": dry_run}
    if multica_runner is not None:
        kwargs["runner"] = multica_runner
    return loop_mod.upsert_multica_dual_zone_issue(**kwargs)

def generate(target: date, *, dev_root: Path, handoff_root: Path, client: Any = None, propose_linear: bool = False, publish_multica: bool = False, publish_buddy: bool = False, force_buddy: bool = False, buddy_space: str = "buddies-daily", buddy_agent: str = "m2-buddies-daily-r1", dry_run: bool = False, parent: str | None = DEFAULT_PARENT, dual_zone: bool = False, multica_server_url: str = MULTICA_DEFAULT_SERVER_URL, multica_workspace_id: str = MULTICA_DEFAULT_WORKSPACE_ID, multica_assignee_id: str = MULTICA_OWNER_ID, multica_status: str = "todo", multica_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None, buddy_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None, runner: Callable[..., Any] = subprocess.check_output, jev_runner: Callable[..., Any] | None = None, groomed_top3: list[dict[str, Any]] | None = None, groom_backlog_on_generate: bool = False, patrol_digest: dict[str, dict[str, Any]] | None = None, aidash_jobs_root: Path | None = None, digest_buffer_path: Path | None = None, instincts_pool: Path | str | None = None) -> dict[str, Any]:
    yesterday = target - timedelta(days=1)
    scope_cache: dict[str, Any] = {}
    raw_issues: list[dict[str, Any]] = []
    available_repos = tuple(f"LeePepe/{r}" for r in PERSONAL_REPOS if (dev_root / r).exists())
    with (_proposal_lock() if (propose_linear and not dry_run) else contextlib.nullcontext()):
        (linear, w1), (commits, w2), (prs, w4), (events, ledger_active, w3) = collect_sources_parallel(
            target, yesterday, dev_root, handoff_root, available_repos,
            linear_fn=lambda: collect_linear(client, target, scope_cache=scope_cache, raw_out=raw_issues) if "raw_out" in getattr(collect_linear, "__code__", None).co_varnames else collect_linear(client, target, scope_cache=scope_cache),
            git_fn=lambda: collect_git(dev_root, yesterday, runner=runner),
            prs_fn=lambda: collect_prs(available_repos, yesterday, runner=runner),
            handoff_fn=lambda: collect_handoff(handoff_root, target, client=client, scope_cache=scope_cache),
            parallel=(runner is subprocess.check_output and type(client).__name__ == "GraphQLClient"),
        )
        resolved_groomed_top3 = groomed_top3
        groom_warnings: list[str] = []
        if resolved_groomed_top3 is None and groom_backlog_on_generate:
            groomer_mod = _load_backlog_groomer_module()
            if groomer_mod is not None:
                resolved_groomed_top3 = groomer_mod.load_groomed_top3_state(target_date=target)
                if not resolved_groomed_top3:
                    collected, groom_warnings = groomer_mod.collect_backlog_issues(linear_rows=linear, linear_client=client, linear_scope_cache=scope_cache, include_multica=True,
                        multica_server_url=multica_server_url, multica_workspace_id=multica_workspace_id, runner=multica_runner or groomer_mod._default_runner, dry_run=dry_run)
                    groom_warnings = list(groom_warnings)
                    groom_res = groomer_mod.groom_backlog(collected, target_date=target, top_k=3, jev_fn=jev_runner, write_state=not dry_run)
                    resolved_groomed_top3 = list(groom_res.get("top3_push_candidates") or [])
        issue_urls = _reference_urls([*linear, *commits, *events, *(prs or []), *(ledger_active or [])])
        use_default_pool = bool(dev_root and dev_root.expanduser() == Path.home() / "Development")
        resolved_pool_path = resolve_instincts_pool_path(instincts_pool, use_default_home=use_default_pool)
        proactive_cards, proactive_ready_count = load_proactive_distillation_cards(resolved_pool_path, reference_now=target, issue_urls=issue_urls)
        buddies_section, buddies_daily = collect_and_render_buddies_secretary(target, linear, commits, events, prs, ledger_active, dev_root=dev_root, aidash_jobs_root=aidash_jobs_root, digest_buffer_path=digest_buffer_path, patrol_digest=patrol_digest, issue_urls=issue_urls)
        plan_a_markdown, todos = render_brief(target, linear, commits, events, w1 + w2 + w3 + w4, prs, ledger_active, jev_runner=jev_runner, groomed_top3=resolved_groomed_top3, buddies_section=buddies_section, dev_root=dev_root, proactive_cards=proactive_cards, proactive_ready_count=proactive_ready_count)
        completed_rows_count = sum(1 for ln in plan_a_markdown.splitlines() if ln.startswith("| **"))
        rollup_counts = {"linear": sum(_issue_is_completed(i, yesterday) and not _brief_issue(i) for i in linear), "commits": len(commits), "prs": len(prs), "events": len(events), "dedup_total": completed_rows_count}
        use_dual_zone = bool(dual_zone or (publish_multica and not propose_linear))
        dual_zone_markdown = render_dual_zone_brief(target, plan_a_markdown, todos, rollup_counts={"dedup": completed_rows_count}, patrol_digest=patrol_digest, proactive_cards=proactive_cards) if (use_dual_zone or publish_multica) else ""
        markdown = dual_zone_markdown if use_dual_zone else plan_a_markdown
        issue = None
        multica_result = None
        ok = True
        warnings = w1 + w2 + w3 + w4 + groom_warnings
        archive_result = None
        if propose_linear and not dry_run:
            try:
                if client is None:
                    raise ValueError("Linear client unavailable")
                issue = propose(client, _brief_title(target), markdown, parent, f"daily-brief-{target.isoformat()}", issues_override=raw_issues or linear)
                if not isinstance(issue, dict) or not issue.get("id"):
                    raise ValueError("Publication not confirmed")
            except Exception:
                ok = False
                warning = "Linear publication failed; brief was not published"
                warnings.append(warning)
                markdown += f"\n**Publication warning:** {warning}\n"
            else:
                try:
                    if hasattr(client, "archive_issue"):
                        sync_mod = _load_linear_module(dry_run=False)
                        if sync_mod is not None and hasattr(sync_mod, "archive_completed_issues"):
                            arch_kw = {"issues_override": raw_issues or linear} if (raw_issues or linear) else {}
                            archive_result = sync_mod.archive_completed_issues(client, team_key="TIA", retention_days=2, max_active_issues=150, mode="auto", **arch_kw)
                except Exception:
                    pass
    if publish_multica:
        try:
            with _proposal_lock():
                multica_result = publish_multica_brief(target, title=_brief_title(target), dual_zone_markdown=dual_zone_markdown, server_url=multica_server_url,
                    workspace_id=multica_workspace_id, assignee_id=multica_assignee_id, status=multica_status, dry_run=dry_run, multica_runner=multica_runner)
            if not dry_run and (not isinstance(multica_result, dict) or not multica_result.get("ok")):
                raise ValueError("Multica publication not confirmed")
        except Exception:
            ok = False
            warnings.append("Multica publication failed; brief was not published to Multica")
    if isinstance(issue, dict):
        issue_urls.update(_reference_urls([issue]))
    brief_issue = issue or next((i for i in linear if f"daily-brief-{target.isoformat()}" in str(i.get("description") or "") or i.get("title") == _brief_title(target)), None)
    secretary_markdown = build_secretary_markdown(_brief_title(target), todos, buddies_section, linear_issue=brief_issue, issue_urls=issue_urls, proactive_cards=proactive_cards, proactive_ready_count=proactive_ready_count, buddies_daily=buddies_daily)
    buddies_daily["secretary_markdown"] = secretary_markdown
    buddy_result = None
    if publish_buddy:
        try:
            buddy_result = publish_buddy_brief(target, title=_brief_title(target), markdown=secretary_markdown, linear_issue=brief_issue, space_label=buddy_space, agent_name=buddy_agent, jobs_root=aidash_jobs_root, dry_run=dry_run, force=force_buddy, runner=buddy_runner)
            if not dry_run and (not isinstance(buddy_result, dict) or not buddy_result.get("ok")):
                raise ValueError("Buddy publication not confirmed")
        except Exception:
            ok = False
            warnings.append("Buddy snapshot publication failed; local snapshot was not written")
    payload = {"ok": ok, "date": target.isoformat(), "yesterday": yesterday.isoformat(), "title": _brief_title(target), "dedup_key": f"daily-brief-{target.isoformat()}", "markdown": markdown, "secretary_markdown": secretary_markdown, "rollup_counts": rollup_counts, "todo_items": todos, "proactive_distillation_cards": proactive_cards, "proactive_distillation_ready_count": proactive_ready_count, "buddies_daily": buddies_daily, "linear_issue": issue, "warnings": sorted(set(warnings))}
    if publish_multica: payload["multica_issue"] = multica_result
    if publish_buddy: payload["buddy_delivery"] = buddy_result
    if use_dual_zone: payload["plan_a_markdown"] = plan_a_markdown
    elif dual_zone_markdown: payload["dual_zone_markdown"] = dual_zone_markdown
    if archive_result is not None: payload["archive_completed"] = archive_result
    return payload

def validate_markdown(markdown: str) -> list[str]:
    """Validate the published Plan A sink without network, credentials, or Jev."""
    errors: list[str] = []
    lines = markdown.splitlines()
    if not lines or not re.fullmatch(r"<!-- GTT-LINEAR-DEDUP:daily-brief-\d{4}-\d{2}-\d{2} -->", lines[0] if lines else ""):
        errors.append("line 1 must be a dated GTT-LINEAR-DEDUP marker")
    todo_heading = "## 🎯 今日 Todo（直接勾 `[x]` 或评论 `@bot 1, 2`）"
    completed_match = next((match for line in lines if (match := re.fullmatch(r"## 📊 昨日完成 \((\d{2}-\d{2}) · (\d+) 项 · workflow-hub 四大方向\)", line))), None)
    if todo_heading not in lines:
        errors.append("missing Todo heading")
    if completed_match is None:
        errors.append("missing completed heading with date and total")
    elif lines.index(todo_heading) > lines.index(completed_match.group(0)):
        errors.append("Todo section must precede completed section")
    bucket_indexes = {label: index for index, label in enumerate(TODO_BUCKETS.values())}
    seen_buckets: list[int] = []
    todo_numbers: list[int] = []
    recommendation_count = 0
    current_bucket = ""
    todo_pattern = re.compile(r"^- \[[ x]\] \*\*\[(\d+)\] (.+?)\*\* · (.+?) · (.+)$")
    for line in lines:
        if line.startswith("**") and line.endswith("**"):
            label = line[2:-2]
            if label in bucket_indexes:
                current_bucket = label
                seen_buckets.append(bucket_indexes[label])
        match = todo_pattern.fullmatch(line)
        if not match: continue
        if current_bucket == TODO_BUCKETS["recommended"]: recommendation_count += 1
        number, summary, action, reference = int(match[1]), match[2], match[3], match[4]
        todo_numbers.append(number)
        if len(_plain(summary)) > 25: errors.append(f"Todo [{number}] summary exceeds 25 visible characters")
        if len(re.findall(r"\]\(", action)) > 1: errors.append(f"Todo [{number}] has multiple action links")
        if number > 0 and not re.search(r"\]\(", action) and not action.startswith("`"):
            errors.append(f"Todo [{number}] has no direct link or command")
        if number > 0 and not re.search(r"\]\(", reference) and REFERENCE_RE.search(reference):
            errors.append(f"Todo [{number}] reference is not clickable")
        if number > 0 and REFERENCE_RE.search(line):
            for token in REFERENCE_RE.findall(line):
                if not _has_reference_link(line, token): errors.append(f"Todo [{number}] reference {token} is not clickable")
    if seen_buckets != sorted(set(seen_buckets)):
        errors.append("Todo buckets must be nonempty and remain in fixed order")
    if todo_numbers and todo_numbers != list(range(1, len(todo_numbers) + 1)):
        errors.append("Todo numbering must be continuous from [1]")
    if recommendation_count > 3: errors.append("recommended Todo bucket exceeds 3 items")
    proactive_idx = next((idx for idx, line in enumerate(lines) if line.startswith(PROACTIVE_SECTION_PREFIX)), None)
    if proactive_idx is not None:
        p_end = next((idx for idx in range(proactive_idx + 1, len(lines)) if lines[idx] == "---" or lines[idx].startswith("## ")), len(lines))
        p_nonempty = [ln for ln in lines[proactive_idx + 1 : p_end] if ln.strip()]
        p_cards = [ln for ln in p_nonempty if ln.startswith("- **[")]
        if not p_cards: errors.append("proactive distillation section must omit empty filler when 0 cards")
        elif len(p_cards) > 3: errors.append("proactive distillation section exceeds 3 cards")
        elif len(p_nonempty) != len(p_cards) * 3: errors.append("each proactive distillation card must be strictly 3 lines")

    if completed_match:
        expected_total = int(completed_match.group(2))
        heading_indexes = []
        for number, (name, _, _) in enumerate(LAYERS, 1):
            prefix = f"### {number}. {name}（"
            matches = [i for i, line in enumerate(lines) if line.startswith(prefix)]
            if len(matches) != 1:
                errors.append(f"completed layer {number} heading missing or duplicated")
                continue
            heading_indexes.append(matches[0])
            start = matches[0] + 1
            end = next((i for i in range(start, len(lines)) if lines[i].startswith("### ") or lines[i].startswith("## ")), len(lines))
            section = lines[start:end]
            table_rows = [line for line in section if line.startswith("| **")]
            if not table_rows and "_无_" not in section: errors.append(f"completed layer {number} must contain a table or _无_")
            for row in table_rows:
                cells = row.strip("|").split("|")
                if len(cells) != 3:
                    errors.append(f"completed layer {number} has malformed table row")
                elif len(_plain(cells[2].strip())) > 56:
                    errors.append(f"completed layer {number} result exceeds 56 visible characters")
                for token in REFERENCE_RE.findall(row):
                    if not _has_reference_link(row, token):
                        errors.append(f"completed reference {token} is not clickable")
        if heading_indexes != sorted(heading_indexes): errors.append("completed layers must remain in fixed order")
        if sum(1 for line in lines if line.startswith("| **")) != expected_total:
            errors.append("completed heading total does not match table rows")

    secretary_match = next((match for line in lines if (match := re.fullmatch(r"## 🗂️ 每日秘书汇总（Cindy's Buddies Daily · (\d{2}-\d{2})）", line))), None)
    if secretary_match is None: errors.append("missing Cindy's Buddies secretary heading")
    elif completed_match and lines.index(secretary_match.group(0)) < lines.index(completed_match.group(0)): errors.append("secretary section must follow completed section")
    else:
        section_lines = lines[lines.index(secretary_match.group(0)) + 1:]
        prefixes = ("**🤖 各 Buddy 工作日报", "**⏱️ 本机定时任务体检", "**📚 今日学习链接")
        positions = [next((index for index, line in enumerate(section_lines) if line.startswith(prefix)), None) for prefix in prefixes]
        for prefix, position in zip(prefixes, positions):
            if position is None: errors.append(f"secretary subsection missing: {prefix.lstrip('*')}")
        if any(position is None for position in positions) is False and positions != sorted(positions): errors.append("secretary subsections must remain in fixed order")
        radar_pos = next((index for index, line in enumerate(section_lines) if line.startswith("**🧭 /workflow-hub 全域推进与 Backlog 雷达")), None)
        if radar_pos is not None and positions[0] is not None and positions[1] is not None and not (positions[0] < radar_pos < positions[1]):
            errors.append("workflow-hub radar subsection must appear between Buddy daily and scheduled jobs")
    # Code spans and fenced blocks are literal text: link-looking references inside
    # them are not clickable. Inspect line-local spans to avoid crossing newlines.
    in_fence = False
    fence_has_ref = False
    for line in lines:
        fence = re.match(r"^\s*(```|~~~)", line)
        if fence:
            if in_fence:
                if fence_has_ref:
                    errors.append("issue/PR links hidden in fenced code are not clickable")
                in_fence = False
                fence_has_ref = False
            else:
                in_fence = True
                fence_has_ref = bool(re.search(r"\[(?:TIA-\d+|#\d+)\]\([^)]*\)", line))
            continue
        if in_fence:
            fence_has_ref |= bool(re.search(r"\[(?:TIA-\d+|#\d+)\]\([^)]*\)", line))
            continue
        spans = re.findall(r"`([^`]*)`", line)
        if any(re.search(r"\[(?:TIA-\d+|#\d+)\]\([^)]*\)", span) for span in spans):
            errors.append("issue/PR links hidden in code spans are not clickable")
    if in_fence and fence_has_ref: errors.append("issue/PR links hidden in fenced code are not clickable")
    # Catch bare references anywhere in the rendered contract, including source rows.
    links_removed = re.sub(r"\[([^]]+)\]\([^)]*\)", "", markdown)
    if REFERENCE_RE.search(links_removed): errors.append("all displayed TIA/# references must be clickable")
    return list(dict.fromkeys(errors))

def _read_verification_input(path: str) -> str:
    if path == "-": return sys.stdin.read()
    return Path(path).read_text(encoding="utf-8")

class _SelfDisclosingDailyBriefParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"[daily-brief] CLI error: {message}\n"
            "  Fix: run `python3 skills/linear-board/scripts/daily-brief.py --date today --dry-run`\n"
            "  Reference: skills/linear-board/references/daily-brief-and-bot.md\n"
        )
        raise SystemExit(2)

def main(argv: list[str] | None = None) -> int:
    parser = _SelfDisclosingDailyBriefParser()
    parser.add_argument("--date", default="today")
    parser.add_argument("--summary", action="store_true", help="Emit bounded offline summary and exit")
    parser.add_argument("--max-bytes", type=int, default=15_500, help="Maximum JSON bytes when not using --full")
    parser.add_argument("--full", action="store_true", help="Disable bounded JSON truncation")
    parser.add_argument("--limit", "--head", type=int, default=3, dest="limit", help="Limit summary rows")
    parser.add_argument("--dir", default=None, help="Compatibility alias for handoff root")
    parser.add_argument("--handoff-dir", default=None, help="Compatibility alias for handoff root")
    parser.add_argument("--handoff-root", default=None, help="Override handoff root directory")
    parser.add_argument("--propose-linear", action="store_true")
    parser.add_argument("--publish-multica", action="store_true", help="Publish Dual-Zone Daily Brief to NAS Multica")
    parser.add_argument("--publish-buddy", action="store_true", help="Deliver Daily Brief to the dedicated buddies-daily Buddy")
    parser.add_argument("--target", choices=("linear", "multica", "buddy", "both", "all"), default=None, help="Target board(s) to publish")
    parser.add_argument("--buddy-space", default="buddies-daily")
    parser.add_argument("--buddy-agent", default="m2-buddies-daily-r1")
    parser.add_argument("--force-buddy", action="store_true", help="Redeliver today's brief to the Buddy")
    parser.add_argument("--multica-server-url", default=MULTICA_DEFAULT_SERVER_URL)
    parser.add_argument("--multica-workspace-id", default=MULTICA_DEFAULT_WORKSPACE_ID)
    parser.add_argument("--multica-assignee-id", default=MULTICA_OWNER_ID)
    parser.add_argument("--multica-status", default="todo")
    parser.add_argument("--parent-issue", default=DEFAULT_PARENT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--dual-zone", action="store_true", help="Render Daily Brief using Dual-Zone issue-brief contract")
    parser.add_argument("--groomed-top3-json", type=Path, default=None, help="Inject groomed Top-3 push candidates JSON from backlog_groomer.py")
    parser.add_argument("--groom-backlog", action="store_true", help="Auto-load or compute Loop 3B groomed Top-3 push items")
    parser.add_argument("--instincts-pool", type=Path, default=None, help="Override candidate-instincts.jsonl path for proactive distillation cards")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--verify-markdown", metavar="PATH")
    args = parser.parse_args(argv)
    handoff_override = next((v for v in (args.handoff_root, args.handoff_dir, args.dir) if v), None)
    handoff_root = Path(handoff_override).expanduser() if handoff_override else Path(os.environ.get("LINEAR_DAILY_BRIEF_HANDOFF_ROOT", "~/Development/handoff")).expanduser()
    if args.summary:
        payload = {"ok": True, "mode": "summary", "date": parse_date(args.date).isoformat(), "dry_run": bool(args.dry_run), "target": args.target or "default", "dual_zone": bool(args.dual_zone), "handoff_root": str(handoff_root), "limit": max(1, args.limit), "reference": "skills/linear-board/references/daily-brief-and-bot.md"}
        print(bounded_json(payload, max_bytes=max(1_024, int(args.max_bytes)), full=bool(args.full), keep=("mode", "date", "reference")))
        return 0
    if args.verify_markdown is not None:
        try:
            raw_md = _read_verification_input(args.verify_markdown)
            if args.dual_zone:
                dz_report = _load_issue_brief_module().verify_dual_zone_issue(raw_md)
                errors = [] if dz_report["ok"] else [v["message"] for v in dz_report["violations"]]
            else:
                errors = validate_markdown(raw_md)
        except (OSError, UnicodeError) as exc:
            errors = [f"cannot read Markdown input: {type(exc).__name__}"]
        if errors:
            print("Markdown verification failed: " + "; ".join(errors), file=sys.stderr)
            return 1
        print("Markdown verification passed")
        return 0
    propose_linear = bool(args.propose_linear or args.target in {"linear", "both", "all"})
    publish_multica = bool(args.publish_multica or args.target in {"multica", "both", "all"})
    publish_buddy = bool(args.publish_buddy or args.target in {"buddy", "all"})
    dual_zone = bool(args.dual_zone or (publish_multica and not propose_linear))
    try: client = _load_linear_client(dry_run=args.dry_run)
    except Exception: client = None
    groomed_top3 = None
    if args.groomed_top3_json is not None:
        groomer_mod = _load_backlog_groomer_module()
        if groomer_mod is not None:
            groomed_top3 = groomer_mod.load_groomed_top3_state(args.groomed_top3_json, target_date=parse_date(args.date))
    result = generate(
        parse_date(args.date),
        dev_root=Path(os.environ.get("LINEAR_DAILY_BRIEF_DEV_ROOT", "~/Development")).expanduser(),
        handoff_root=handoff_root,
        client=client,
        propose_linear=propose_linear,
        publish_multica=publish_multica,
        publish_buddy=publish_buddy, force_buddy=args.force_buddy, buddy_space=args.buddy_space, buddy_agent=args.buddy_agent,
        dry_run=args.dry_run,
        parent=args.parent_issue,
        dual_zone=dual_zone,
        multica_server_url=args.multica_server_url,
        multica_workspace_id=args.multica_workspace_id,
        multica_assignee_id=args.multica_assignee_id,
        multica_status=args.multica_status,
        groomed_top3=groomed_top3,
        groom_backlog_on_generate=bool(args.groom_backlog),
        instincts_pool=args.instincts_pool,
    )
    if args.json: print(bounded_json(result, max_bytes=max(1_024, int(args.max_bytes)), full=bool(args.full), keep=("mode", "date", "summary", "warnings", "secretary_markdown")), end="")
    else: print(result["markdown"], end="")
    return 0 if result["ok"] else 1
if __name__ == "__main__": raise SystemExit(main())
