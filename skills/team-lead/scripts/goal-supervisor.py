#!/usr/bin/env python3
"""Deterministic supervision checks for concurrent Goal handoffs."""
from __future__ import annotations
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
SCRIPT_DIR = Path(__file__).resolve().parent
import sys
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from feedback_guard import _receipt_summary  # noqa: E402
from jev_client import jev_decide  # noqa: E402
from skill_runtime.cli_contract import SelfDisclosingArgumentParser  # noqa: E402
from workflow_state import _load_queue, authorization_budget, reduce_events, state_summary, notification_once, notification_result  # noqa: E402
from goal_supervisor_cache import (  # noqa: E402
    EVENT_RE,
    _extract_task_ids,
    UNRESOLVED_EVENT_TYPES,
    dedupe_attention_items,
    iter_goal_files,
    ledger_attention as _ledger_attention,
    parse_time,
    queue_tasks as _queue_tasks,
    read_or_compute,
    task_age_seconds,
    watch_root_snapshot,
)
from summary_runtime import emit_json  # noqa: E402
ROLE_TTL_SECONDS = {
    "explorer": 600,
    "pr_monitor": 600,
    "reviewer": 900,
    "designer": 900,
    "writer": 1800,
    "team_lead": 2400,
}
VALID_MODES = {"off", "observe", "auto"}
VISIBLE_ACTIVITY_RE = re.compile(
    r"(?:[○◎●⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]\s*(?:Working|Thinking|Running(?:\s+tests)?)\b"
    r"|(?m:^\s*(?:Working|Thinking|Running\s+tests)(?:…|\.{3})?(?=\s|$|[.…]))"
    r"|\b\d+\s+background\s+/?tasks?\b"
    r"|\bWaiting\s+for\s+[A-Za-z0-9_.-]+"
    r"|\b(?:esc|ctrl\+c)(?:\s*/\s*(?:esc|ctrl\+c))?\s+(?:to\s+)?interrupt\b)",
    re.IGNORECASE,
)
def json_output(value: Any, as_json: bool, summary: bool = False) -> None:
    if as_json and summary:
        emit_json(value, True, scalar_keys=("command", "mode", "goal_id", "healthy", "needs_a_person_count", "status", "ok", "reason", "goal_done", "event_count", "events", "auto_unblocked", "unblock_action"), list_keys=("goals", "anomalies", "needs_a_person", "active_agents", "unresolved_events", "unblock_events"))
    elif as_json:
        print(json.dumps(value, sort_keys=True))
    else:
        print(json.dumps(value, indent=2, sort_keys=True))
def agent_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        value = payload.get("result", payload)
        if isinstance(value, dict):
            value = value.get("agents", [])
    else:
        value = payload
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
def agent_name(agent: dict[str, Any]) -> str:
    return str(agent.get("name") or agent.get("agent_name") or "")
def agent_status(agent: dict[str, Any]) -> str:
    return str(agent.get("agent_status") or agent.get("status") or "").lower()
def role_for(name: str) -> str:
    m = re.search(r"(?:^|-)(?:t(?:k)?\d+[a-z0-9]*-)?(goal-tl|team-lead|team_lead|pr-monitor|pr_monitor|prmon|reviewer|rev|designer|des|explorer|exp|writer)(?:-r\d+)?$", name.lower())
    if m:
        return {"goal-tl": "team_lead", "team-lead": "team_lead", "pr-monitor": "pr_monitor", "prmon": "pr_monitor",
                "rev": "reviewer", "des": "designer", "exp": "explorer"}.get(m.group(1), m.group(1))
    for role, markers in (("team_lead", ("-goal-tl-", "-team-lead-")), ("pr_monitor", ("-prmon-", "-pr-monitor-")),
                          ("reviewer", ("-rev-", "-reviewer-")), ("designer", ("-des-", "-designer-")),
                          ("explorer", ("-exp-", "-explorer-")), ("writer", ("-writer-",))):
        if any(marker in name for marker in markers):
            return role
    return "reviewer"
def goal_events(ledger: Path) -> list[tuple[dt.datetime, str]]:
    events: list[tuple[dt.datetime, str]] = []
    for line in ledger.read_text(encoding="utf-8").splitlines():
        match = EVENT_RE.search(line)
        if match:
            events.append((parse_time(match.group("timestamp")), match.group("event")))
    return events
def receipt_exists(goal: Path, name: str) -> bool:
    """Bind grounded R10 evidence to an agent/task, never just a role substring."""
    receipts, name, g_name = goal / "receipts", name.lower(), goal.name.lower()
    identity = re.search(r"(?:^|-)(?:(?P<task>t(?:k)?\d+[a-z0-9]*)-)?(?P<role>goal-tl|team-lead|team_lead|pr-monitor|pr_monitor|prmon|reviewer|rev|designer|des|explorer|exp|writer)(?:-(?P<round>r\d+))?$", name)
    task, raw_role, round_id = identity.group("task", "role", "round") if identity else (None, None, None)
    role = role_for(raw_role) if raw_role else role_for(name)
    role_pattern = {"team_lead": "(?:team_lead|team-lead|goal-tl)", "pr_monitor": "(?:pr_monitor|pr-monitor|prmon)",
                    "reviewer": "(?:reviewer|rev)", "explorer": "(?:explorer|exp)", "designer": "(?:designer|des)"}.get(role, role)
    goal_prefix = name[:identity.start()].rstrip("-") if identity else ""
    for path in receipts.glob("*"):
        stem = path.stem.lower(); relative = stem.removeprefix(g_name + "-")
        if relative == stem and goal_prefix and stem_matches_goal(goal_prefix, g_name):
            relative = stem.removeprefix(goal_prefix + "-")
        exact = stem == name or stem.startswith(name + "-") or stem.endswith("-" + name)
        bound = identity and re.fullmatch(rf"{re.escape(task) if task else role_pattern}(?:-({role_pattern}))?(?:[-_](r\d+))?", relative)
        matched = exact or bool(bound and (bound.group(2) in {None, round_id} or
                                          bound.group(2) == "r10" and (not task or not bound.group(1))))
        if not path.is_file() or not matched:
            continue
        try:
            summary = _receipt_summary(path)
            recorded = str(summary.get("role") or "").removeprefix("magpie/").removeprefix("group/")
            recorded = {"coding": "writer", "writer_escalated": "writer", "reviewing": "reviewer", "code_reviewer": "reviewer", "steering": "team_lead", "team-lead": "team_lead", "m1_tl": "team_lead"}.get(recorded, recorded)
            if summary.get("valid") is True and recorded == role:
                return True
        except (OSError, UnicodeError, ValueError):
            continue
    return False
def _unacknowledged_receipts(handoff: Path, ledger_text: str, min_age_sec: float = 15.0, now: float | None = None) -> list[str]:
    """Match receipt rounds to explicit references or subsequent terminal events."""
    receipts = handoff / "receipts"
    if receipts.is_symlink() or not receipts.is_dir(): return []
    event_lines: list[tuple[str, str, float | None, set[str]]] = []
    section = ""
    for line in ledger_text.splitlines():
        heading = re.match(r"^##\s+(.+)", line.strip())
        if heading: section = heading.group(1).lower()
        if "tasks" in section and line.lstrip().startswith("|"): continue
        match, timestamp = re.search(r"\bEVT=([A-Z0-9_]+)\b", line), EVENT_RE.search(line)
        if not match or (section != "events" and not timestamp): continue
        event = match.group(1)
        if event in {"GOAL_DONE", "GOAL_SUPERSEDED"}: return []
        try: epoch = parse_time(timestamp.group("timestamp")).timestamp() if timestamp else None
        except ValueError: epoch = None
        event_lines.append((line, event, epoch, {item.lower() for item in _extract_task_ids(line)}))
    now_epoch = time.time() if now is None else (now.timestamp() if isinstance(now, dt.datetime) else float(now))
    pending: list[str] = []
    for receipt in sorted(receipts.glob("*.md")):
        try:
            if receipt.is_symlink() or not receipt.is_file(): continue
            mtime = receipt.stat().st_mtime
        except OSError: continue
        if now_epoch - mtime < min_age_sec or any(receipt.name in line for line, _, _, _ in event_lines): continue
        stem = receipt.stem.lower().removeprefix(handoff.name.lower() + "-")
        task = re.search(r"(?:^|[-_])(t(?:k)?\d+[a-z0-9]*)(?=[-_]|$)", stem)
        review = bool(re.search(r"(?:^|[-_])(?:review|reviewer|rev)(?=[-_]|$)", stem))
        # Ledger timestamps rounded to seconds may precede mtime by <1s.
        acknowledged = any(
            epoch is not None and epoch >= mtime - 1.0 and
            (task.group(1) in task_ids and (event in {"DONE", "TASK_DONE"} or (review and event == "REVIEW_PASS"))
             if task else review and not task_ids and event == "REVIEW_PASS")
            for _, event, epoch, task_ids in event_lines
        )
        if not acknowledged: pending.append(receipt.name)
    return pending
def load_agents(path: Path | None) -> list[dict[str, Any]]:
    if path:
        return agent_items(json.loads(path.read_text(encoding="utf-8")))
    try:
        result = subprocess.run(
            ["herdr", "agent", "list"], capture_output=True, text=True, check=True
        )
        return agent_items(json.loads(result.stdout))
    except (OSError, ValueError, subprocess.CalledProcessError):
        return []
TL_MARKERS = ("-goal-tl-", "-team-lead-")
_CWD_KEYS = ("cwd", "workdir", "work_dir", "working_directory", "pane_cwd")
def agent_cwd(agent: dict[str, Any]) -> str:
    for key in _CWD_KEYS:
        value = agent.get(key)
        if isinstance(value, str) and value.strip():
            return value
    pane = agent.get("pane")
    if isinstance(pane, dict):
        for key in _CWD_KEYS:
            value = pane.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""
def ledger_tl_name(text: str) -> str:
    for line in text.splitlines():
        if "TL:" in line:
            token = line.split("TL:", 1)[1].strip().split()
            return token[0] if token else ""
    return ""
def ledger_agent_names(text: str) -> set[str]:
    names: set[str] = set()
    tl_name = ledger_tl_name(text)
    if tl_name:
        names.add(tl_name)
    for match in re.finditer(r"\b(?:from|to)=([a-z][a-z0-9_-]{0,31})\b", text):
        token = match.group(1)
        if "-" in token:
            names.add(token)
    return names
def tl_stem(name: str) -> str:
    for marker in TL_MARKERS:
        index = name.find(marker)
        if index > 0:
            return name[:index]
    return ""
def hyphen_prefixed(name: str, prefix: str) -> bool:
    return bool(prefix) and (name == prefix or name.startswith(prefix + "-"))
def stem_matches_goal(stem: str, goal_name: str) -> bool:
    """True when `stem` is the goal folder or a same-shape truncation of its last segment.
    `good-des` matches folder `good-designer`. Dropping a whole segment (`good`)
    does not, and a last-segment prefix shorter than 3 characters does not.
    """
    if not stem or not goal_name:
        return False
    if stem == goal_name:
        return True
    stem_parts = stem.split("-")
    goal_parts = goal_name.split("-")
    if len(stem_parts) != len(goal_parts) or stem_parts[:-1] != goal_parts[:-1]:
        return False
    last_stem, last_goal = stem_parts[-1], goal_parts[-1]
    return len(last_stem) >= 3 and last_goal.startswith(last_stem)
def cwd_within(cwd: str, goal: Path) -> bool:
    if not cwd:
        return False
    try:
        resolved_cwd = Path(cwd).expanduser().resolve()
        resolved_goal = goal.expanduser().resolve()
    except OSError:
        return False
    return resolved_cwd == resolved_goal or resolved_goal in resolved_cwd.parents
def unique_name(hits: list[str]) -> str:
    if len(hits) == 1:
        return hits[0]
    return ""
def choose_goal_name(name: str, cwd: str, goals: list[dict[str, Any]]) -> str:
    """Bind one agent to one goal without using the folder name as the only key."""
    cwd_hits = [goal["name"] for goal in goals if cwd_within(cwd, goal["path"])]
    if len(cwd_hits) == 1:
        return cwd_hits[0]
    if len(cwd_hits) > 1:
        return max(cwd_hits, key=len)
    if not name:
        return ""
    exact = [
        goal["name"]
        for goal in goals
        if name == goal.get("tl_name", "") or name in (goal.get("ledger_names") or goal.get("agent_names") or set())
    ]
    chosen = unique_name(exact)
    if chosen:
        return chosen
    stem_hits = [
        goal["name"]
        for goal in goals
        if any(hyphen_prefixed(name, stem) for stem in (goal.get("stems") or set()))
    ]
    chosen = unique_name(stem_hits)
    if chosen:
        return chosen
    prefix_hits = [goal["name"] for goal in goals if goal["name"] and name.startswith(goal["name"])]
    if prefix_hits:
        return max(prefix_hits, key=len)
    return ""
def associate_agent_to_goal(name: str, cwd: str, goals: list[dict[str, Any]]) -> str:
    """Use the supervisor's normal name/cwd association for bridge events."""
    return choose_goal_name(name, cwd, goals)
def bind_live_tl(name: str, cwd: str, goals: list[dict[str, Any]]) -> str:
    """Attach a shortened `<stem>-goal-tl-*` agent to the Goal folder it abbreviates."""
    stem = tl_stem(name)
    if not stem:
        return ""
    exact_stem = [goal["name"] for goal in goals if goal["name"] == stem]
    if len(exact_stem) == 1:
        return exact_stem[0]
    truncated = [goal["name"] for goal in goals if stem_matches_goal(stem, goal["name"])]
    chosen = unique_name(truncated)
    if chosen:
        return chosen
    return choose_goal_name(name, cwd, goals)
def apply_queue_blockers(goal: Path, reduced) -> None:
    queue = _load_queue(goal)
    reduced.epoch = int(queue.get("execution_epoch", 0))
    event_types = {"blocked": "TASK_BLOCKED", "failed": "TEST_FAILED", "changes_requested": "REVIEW_FAIL",
                   "handback": "HANDBACK", "awaiting_authorization": "AWAITING_AUTHORIZATION"}
    def add(status, task_id="", ref="queue.json"):
        reduced.unresolved_events.append({"event": event_types[status], "task_id": task_id, "ref": ref,
                                          "note": f"{ref}: {status}", "epoch": reduced.epoch,
                                          "problem_id": reduced.problem_id, "timestamp": ""})
    tasks = queue.get("tasks", [])
    for task in tasks:
        status = str(task.get("status", "")).lower()
        if status in event_types:
            add(status, str(task.get("task_id") or task.get("id") or ""))
    status = str(queue.get("status", "")).lower()
    budget = authorization_budget(queue)
    claimed = budget["initial_round_claimed"] and any(task.get("status") == "in_progress" and not task.get("write_locked") for task in tasks)
    if queue.get("awaiting_authorization") or budget.get("awaiting_authorization") or (budget["remaining_repair_rounds"] <= 0 and not claimed):
        status = "awaiting_authorization"
    if status in event_types or queue.get("workflow_dispatch_blocked"):
        add(status if status in event_types else "blocked")
    blocker = goal / "blocked.md"
    if blocker.is_file() and blocker.read_text(encoding="utf-8").strip():
        add("blocked", ref="blocked.md")
    if reduced.unresolved_events:
        reduced.healthy, reduced.status = False, "blocked"
        reduced.failures = sorted({item["event"] for item in reduced.unresolved_events})
def goal_metadata(root: Path, now=None, include_done=False) -> list[dict[str, Any]]:
    metadata: list[dict[str, Any]] = []
    goal_dirs = {path.parent for path in iter_goal_files(root, "ledger.md")}
    for filename in ("queue.json", "spec.md"):
        goal_dirs.update(path.parent for path in iter_goal_files(root, filename))
    for goal in sorted(goal_dirs):
        ledger = goal / "ledger.md"
        has_ledger = ledger.is_file()
        text = ledger.read_text(encoding="utf-8") if has_ledger else ""
        reduced = reduce_events(goal, text.splitlines(), now)
        if not has_ledger:
            apply_queue_blockers(goal, reduced)
        events = [(parse_time(item["timestamp"]), item["event"]) for item in reduced.events if item["timestamp"]]
        if not include_done and reduced.goal_is_done and reduced.healthy:
            continue
        tl_name = ledger_tl_name(text) if text else ""
        stems: set[str] = set()
        recorded_stem = tl_stem(tl_name)
        if recorded_stem:
            stems.add(recorded_stem)
        source = ledger if has_ledger else (goal / "queue.json" if (goal / "queue.json").is_file() else goal / "spec.md")
        latest = max((timestamp for timestamp, _ in events), default=dt.datetime.fromtimestamp(source.stat().st_mtime, tz=dt.timezone.utc))
        metadata.append({"path": goal, "name": goal.name, "tl_name": tl_name, "ledger_names": ledger_agent_names(text), "stems": stems, "events": events, "latest": latest, "reduced": reduced, "text": text, "has_ledger": has_ledger})
    return metadata
def nested_values(payload: dict[str, Any]) -> list[dict[str, Any]]:
    values: list[dict[str, Any]] = []
    pending = [payload]
    while pending:
        current = pending.pop(0)
        values.append(current)
        for key in ("params", "result", "data", "agent", "pane"):
            value = current.get(key)
            if isinstance(value, dict):
                pending.append(value)
    return values
def event_type(event: dict[str, Any]) -> str:
    candidates: list[str] = []
    for payload in nested_values(event):
        for key in ("type", "event", "method"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                candidates.append(value)
    if "pane.agent_status_changed" in candidates:
        return "pane.agent_status_changed"
    return candidates[0] if candidates else ""
def event_value(event: dict[str, Any], *keys: str) -> Any:
    for payload in nested_values(event):
        for key in keys:
            value = payload.get(key)
            if value not in (None, ""):
                return value
    return None
def event_agent_record(event: dict[str, Any]) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for payload in nested_values(event):
        for key in (
            "name", "agent", "agent_name", "agent_status", "status",
            "cwd", "workdir", "work_dir", "working_directory", "pane_cwd",
            "pane_id", "workspace_id", "visible", "visible_text",
        ):
            if payload.get(key) not in (None, ""):
                record[key] = payload[key]
    pane = event_value(event, "pane")
    if isinstance(pane, str):
        record["pane_id"] = record.get("pane_id") or pane
    elif isinstance(pane, dict):
        record["pane_id"] = record.get("pane_id") or pane.get("id") or pane.get("pane_id")
        record["workspace_id"] = record.get("workspace_id") or pane.get("workspace_id")
        for key in _CWD_KEYS:
            if pane.get(key):
                record["cwd"] = pane[key]
    record["name"] = str(record.get("name") or record.get("agent_name") or record.get("agent") or "")
    record["agent_status"] = str(record.get("agent_status") or record.get("status") or "").lower()
    record["cwd"] = str(record.get("cwd") or "")
    record["pane_id"] = str(record.get("pane_id") or "")
    return record
def visible_text(event: dict[str, Any]) -> str:
    value = event_value(event, "visible_text", "visible", "prompt_excerpt", "excerpt")
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True) if value is not None else ""
def read_visible_from_herdr(agent_name_value: str) -> str:
    if not agent_name_value: return ""
    try:
        result = subprocess.run(["herdr", "agent", "read", agent_name_value, "--source", "visible", "--lines", "40"], capture_output=True, text=True, check=True, timeout=5)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()
def coordinator_bot(goal: Path, text: str | None = None) -> str:
    try:
        text = (goal / "ledger.md").read_text(encoding="utf-8") if text is None else text
    except OSError:
        return "unknown"
    match = re.search(r"协调者\s*bot\s*[:：]\s*([^\s|]+)", text, re.IGNORECASE)
    if not match:
        match = re.search(r"coordinator[_ ]bot\s*[:：]\s*([^\s|]+)", text, re.IGNORECASE)
    return match.group(1) if match else "unknown"
def compact_timestamp(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
def write_blocked_alert(handoff_root: Path, goal_name: str, agent: dict[str, Any], trigger: str, visible: str, now: dt.datetime) -> str:
    goal = handoff_root / goal_name
    name = str(agent.get("name") or "unknown")
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "unknown"
    timestamp = now.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    pane_value = agent.get("pane_id") or agent.get("pane")
    pane = str(pane_value.get("id") or pane_value.get("pane_id") or "unknown") if isinstance(pane_value, dict) else str(pane_value or "unknown")
    workspace_value = agent.get("workspace_id") or (pane_value.get("workspace_id") if isinstance(pane_value, dict) else None)
    workspace = str(workspace_value or (pane.split(":", 1)[0] if ":" in pane else "unknown"))
    cwd = str(agent.get("cwd") or "")
    digest = hashlib.sha256(visible.encode("utf-8")).hexdigest()
    destination = goal / "alerts" / f"blocked-{safe_name}-{compact_timestamp(now)}.md"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        f"# Blocked agent alert\n\n- agent: `{name}`\n- goal: `{goal_name}`\n- coordinator_bot: `{coordinator_bot(goal)}`\n- trigger: `{trigger}`\n"
        f"- pane: `{pane}`\n- workspace: `{workspace}`\n- cwd: `{cwd}`\n- timestamp: `{timestamp}`\n- visible_sha256: `{digest}`\n\n"
        f"## Visible prompt excerpt\n\n```text\n{visible}\n```\n\n## Suggested commands\n\n"
        f"- `herdr agent get {name}`\n- `herdr agent read {name} --source visible --lines 40`\n- `herdr workspace close {workspace}`\n\n"
        "Notification only: the coordinator Bot must inspect this alert and make any manual/policy decision. 通知桥 ≠ 解卡；严禁 auto-Enter。 GOAL_DONE 关窗与 blocked alerts 两条独立。\n",
        encoding="utf-8",
    )
    return str(destination)
def load_json_input(value: str) -> Any:
    path = Path(value).expanduser()
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else json.loads(value)
def resolve_supervisor_mode(
    explicit_mode: str | None,
    write_alerts: bool = False,
    default: str = "observe",
) -> str:
    value = explicit_mode
    if value is None:
        value = os.environ.get("GTT_SUPERVISOR_MODE", "").strip().lower() or None
    if value is None:
        value = "auto" if write_alerts else default
    if value not in VALID_MODES:
        raise ValueError(f"invalid supervisor mode: {value}")
    return value
def _alert_target(root: Path, goal_name: str, agent: dict[str, Any], now: dt.datetime) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", str(agent.get("name") or "unknown")).strip("-") or "unknown"
    return str(root / goal_name / "alerts" / f"blocked-{name}-{compact_timestamp(now)}.md")
_TIER_B_REDLINE_RE = re.compile(
    r"(?:rm\s+-[A-Za-z]*(?:r|f)\b|sudo\s+\S+|herdr\s+server\s+stop\b"
    r"|git\s+(?:push\s+(?:--force|-f)|reset\s+--hard|clean\s+-[A-Za-z]*f)\b"
    r"|\b(?:mkfs|diskutil\s+erase|drop\s+table|truncate\s+table|gh\s+repo\s+delete)\b|\bdd\s+if="
    r"|(?:~|/)[^\s'\"`]*?\.(?:ssh|aws|gnupg|kube)(?:/|$|\b)|/etc/(?:passwd|shadow|sudoers)\b|\bid_(?:rsa|ed25519)\b"
    r"|\bEVT=NEED_(?:GO|OWNER_DECISION)\b|\b(?:ask_user|Ask\s+user|Question\s+for\s+user)\b"
    r"|\bWhich\s+(?:option|approach|variant|architecture)\b)",
    re.I,
)
_SENSITIVE_PATH_RE = re.compile(r"(?:^|/)(?:\.(?:ssh|aws|gnupg|kube|netrc|npmrc|pypirc)|id_(?:rsa|ed25519)|Keychains)(?:/|$)|^/(?:etc|System|private/etc)(?:/|$)", re.I)
_PATH_PROMPT_RE = re.compile(r"(?:Allow\s+(?:path|directory)\s+access|Read\s+access\s+covers\s+this\s+directory|Allow\s+access\s+to\b)", re.I)
_TRUST_PROMPT_RE = re.compile(r"(?:Confirm\s+folder\s+trust|Do\s+you\s+trust\s+the\s+files\s+in\s+this\s+folder|Trust\s+folder|Yes,\s*I\s+trust)", re.I)
_CMD_PROMPT_RE = re.compile(r"(?:Do\s+you\s+want\s+to\s+run(?:\s+this\s+command)?|Run\s+(?:shell\s+)?command|Allow\s+(?:running|command)|Confirm\s+command|Execute\s+command|\bCMD_CONFIRM\b)", re.I)
_TOOL_PROMPT_RE = re.compile(r"(?:Do\s+you\s+want\s+to\s+(?:allow\s+this|use\s+this\s+tool)\s*\?|Allow\s+tool\b|Allow\s+Copilot\s+to\b|Curate\s+Memory|curate\s+this\s+memory)", re.I)
_SAFE_PY_SCRIPTS: dict[str, set[str]] = {
    "skills/skill-contract/scripts/skill_contract.py": {"audit", "eval", "hygiene-facts", "inspect-json"},
    "skills/team-lead/scripts/feedback_guard.py": {"pre-review-check", "diff-check", "whitespace-check", "list-receipts", "inspect-receipts"},
    "skills/team-lead/scripts/goal-supervisor.py": {"status", "scan", "observe", "telemetry", "check-pins", "check-operator-policy"},
    "skills/m2-dispatcher/scripts/goal-supervisor.py": {"status", "scan", "observe", "telemetry", "check-pins", "check-operator-policy"},
    "skills/team-lead/scripts/goal-queue.py": {"next-wave"},
    "skills/m2-dispatcher/scripts/m2_preflight.py": {"ledger-delta", "facts", "check-write-path", "check-layer1-gate", "check-ui-closeout"},
}
def _strip_box_chrome(text: str) -> str:
    return "\n".join(s for raw in (text or "").splitlines() if (s := re.sub(r"^[\s│┃╭╮╰╯─━┌┐└┘├┤┬┴┼]+|[\s│┃╭╮╰╯─━┌┐└┘├┤┬┴┼]+$", "", raw)))
def _forbidden_roots() -> set[str]:
    home_exp = str(Path.home()).rstrip("/") or "/"
    home_real = os.path.realpath(home_exp).rstrip("/") or "/"
    return {"/", "/Volumes", "/System", "/Library", "/etc", "/var", "/private", "/private/etc", "/private/var", home_exp, home_real, os.path.dirname(home_real) or "/"}
def _canonical_safe_roots(cwd: str = "", *, include_cwd: bool = True) -> list[str]:
    home = Path.home(); forbidden = _forbidden_roots()
    raw_roots = [str(home / p) for p in ("Development", "orca", ".copilot", ".agents", ".codex", "Library/Mobile Documents/com~apple~CloudDocs/AIDashSync")]
    raw_roots.extend([str(Path(__file__).resolve().parents[3]), tempfile.gettempdir(), "/Volumes/SSD", "/Applications/Xcode.app", "/opt/homebrew", "/tmp", "/private/tmp", "/var/folders", "/private/var/folders"])
    raw_roots.extend(p.strip() for p in os.environ.get("HERDR_EXTRA_ADD_DIRS", "").split(":") if p.strip())
    canonical: list[str] = []
    for raw in raw_roots:
        exp = os.path.expanduser(raw).rstrip("/") or "/"; real = os.path.realpath(exp).rstrip("/") or "/"
        if exp in forbidden or real in forbidden or _SENSITIVE_PATH_RE.search(exp) or _SENSITIVE_PATH_RE.search(real):
            continue
        if real not in canonical: canonical.append(real)
    if include_cwd and cwd and not cwd.isspace():
        real_cwd = os.path.realpath(os.path.expanduser(cwd)).rstrip("/") or "/"
        if real_cwd not in forbidden and not _SENSITIVE_PATH_RE.search(real_cwd) and real_cwd not in canonical and any(os.path.commonpath([real_cwd, br]) == br for br in canonical):
            canonical.append(real_cwd)
    return canonical
def _unwrap_quoted_or_bare_path(raw: str) -> str | None:
    s = raw.strip()
    if not s: return None
    if s[0] in {"'", '"', "`"}:
        if len(s) < 2 or s[-1] != s[0]: return None
        inner = s[1:-1]
        return inner if inner and not inner.isspace() and s[0] not in inner and "\\" not in inner else None
    return None if any(ch.isspace() or ch in "'\"`\\" for ch in s) else s
def _is_canonical_safe_path(raw_path: str, cwd: str = "", *, already_unquoted: bool = False) -> bool:
    if not already_unquoted and ("->" in raw_path or "→" in raw_path):
        parts = re.split(r"\s*(?:->|→)\s*", raw_path)
        if len(parts) != 2: return False
        src, dst = (_unwrap_quoted_or_bare_path(p) for p in parts)
        if not src or not dst or not (src.startswith("/") or src == "~" or src.startswith("~/")): return False
        if not (dst.startswith("/") or dst == "~" or dst.startswith("~/")):
            dst = os.path.join(os.path.dirname(os.path.expanduser(src)), dst)
        return all(_is_canonical_safe_path(p, cwd, already_unquoted=True) for p in (src, dst))
    unwrapped = raw_path if already_unquoted else _unwrap_quoted_or_bare_path(raw_path)
    if not unwrapped or unwrapped.isspace() or any(c in unwrapped for c in ("\n", "\r", "\x00")) or "..." in unwrapped or "…" in unwrapped or re.search(r"[*?\[\]{}$`<>|;]", unwrapped): return False
    if not (unwrapped.startswith("/") or unwrapped == "~" or unwrapped.startswith("~/")): return False
    exp, forbidden = os.path.expanduser(unwrapped), _forbidden_roots()
    if (exp.rstrip("/") or "/") in forbidden or _SENSITIVE_PATH_RE.search(exp): return False
    try:
        if os.path.islink(exp) and _SENSITIVE_PATH_RE.search(os.readlink(exp)): return False
        real_cand = os.path.realpath(exp).rstrip("/") or "/"
    except (OSError, ValueError): return False
    if real_cand in forbidden or _SENSITIVE_PATH_RE.search(real_cand): return False
    for real_root in _canonical_safe_roots(cwd):
        try:
            if os.path.commonpath([real_cand, real_root]) == real_root: return True
        except ValueError: continue
    return False
def _extract_prompt_paths(unboxed: str, *, require_explicit: bool = True, cwd_fallback: str = "") -> list[str] | None:
    inline_re = re.compile(r"^(?:Allow\s+(?:path|directory)\s+access\s+to|Read\s+access\s+covers\s+this\s+directory\s*:?|Confirm\s+folder\s+trust\s*:?|Do\s+you\s+trust\s+the\s+files\s+in\s+this\s+folder\s*:?|Trust\s+folder\s*:?|Allow\s+access\s+to|(?:Path|Directory|Folder)\s*:)\s+(.+?)\s*$", re.I)
    hdr_only_re = re.compile(r"^(?:Allow\s+(?:path|directory)\s+access|Read\s+access\s+covers\s+this\s+directory|Confirm\s+folder\s+trust|Do\s+you\s+trust\s+the\s+files\s+in\s+this\s+folder|Trust\s+folder|Yes,\s*I\s+trust(?:\s+this\s+folder)?|Do\s+you\s+want\s+to\s+allow\s+this)\s*[:?]?\s*$", re.I)
    opt_re = re.compile(r"^(?:[>❯●◉▶]\s*)?(?:\d+[.)]\s+|\[[yn/]+\]$)", re.I)
    raw_lines = [ln.strip() for ln in unboxed.splitlines() if ln.strip()]
    merged, i = [], 0
    while i < len(raw_lines):
        if (raw_lines[i].endswith("->") or raw_lines[i].endswith("→")) and i + 1 < len(raw_lines):
            merged.append(f"{raw_lines[i]} {raw_lines[i + 1]}"); i += 2
        else: merged.append(raw_lines[i]); i += 1
    paths: list[str] = []
    for ln in merged:
        if opt_re.match(ln) or hdr_only_re.match(ln): continue
        m = inline_re.match(ln)
        cand = m.group(1).strip() if m else ln
        if cand.endswith("?"): cand = cand[:-1].rstrip()
        if not cand or "..." in cand or "…" in cand: return None
        if not m and not cand.startswith(("/", "~", "'/", '"/', "`/", "'~", '"~', "`~")): return None
        if cand not in paths: paths.append(cand)
    if paths: return paths
    return [f'"{cwd_fallback}"'] if (not require_explicit and cwd_fallback.strip() and not re.search(r"(?:^|[\s'\"`:])(?:~|/)", unboxed)) else None
def _extract_prompt_command(unboxed: str) -> str | None:
    opt_re = re.compile(r"^(?:[>❯●◉▶]\s*)?(?:\d+[.)]\s+|\[[yn/]+\]$|(?:Yes|No|Cancel)\b)", re.I)
    hdr_re = re.compile(r"^(?:Do\s+you\s+want\s+to\s+(?:run(?:\s+this\s+command)?|allow\s+this)|Run\s+(?:shell\s+)?command|Allow\s+(?:running|command)|Confirm\s+command|Execute\s+command|CMD_CONFIRM)\s*\??\s*$", re.I)
    kv_re = re.compile(r"^(?:CMD_CONFIRM|Command|Run(?:\s+command)?|Execute(?:\s+command)?|Allow\s+command|Confirm\s+command|Shell|bash|sh|zsh)\s*:\s*(.+)$", re.I)
    cmds: list[str] = []
    for raw in unboxed.splitlines():
        ln = raw.strip()
        if not ln or opt_re.match(ln) or hdr_re.match(ln): continue
        if m_kv := kv_re.match(ln): cmds.append(m_kv.group(1).strip())
        elif ln.startswith("$ "): cmds.append(ln[2:].strip())
        elif ln.endswith("?"): return None
        else: cmds.append(ln)
    return cmds[0] if len(cmds) == 1 and cmds[0] and not re.search(r"(?<![A-Za-z0-9_~^-])\.{3}|\.{3}(?![A-Za-z0-9_~^-])|…", cmds[0]) else None
def _split_compound_command(cmd: str) -> list[str] | None:
    if any(tok in cmd for tok in ("\n", "\r", "\x00", "`", "$(", "${")) or re.search(r"[><()*?\[\]]", cmd): return None
    try: shlex.split(cmd, comments=False)
    except ValueError: return None
    segs, cur = [], ""
    for m in re.finditer(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|&&|\|\||[;|&]|#|[^'"\\;|&]+""", cmd):
        tok = m.group(0)
        if tok in {"#", "&"}: return None
        if tok in {"&&", "||", ";", "|"}:
            if not cur.strip(): return None
            segs.append(cur.strip()); cur = ""
        else: cur += tok
    return [*segs, cur.strip()] if cur.strip() else None
def _is_safe_command_segment(seg: str, cwd: str = "") -> bool:
    try: argv = shlex.split(seg, comments=False)
    except ValueError: return False
    while argv and "=" in argv[0] and not argv[0].startswith("-"):
        k, v = argv[0].split("=", 1)
        if k not in {"GTT_LINEAR_SYNC", "NO_COLOR", "TERM", "LANG", "LC_ALL", "CI", "TZ"} or not re.fullmatch(r"[A-Za-z0-9_.:/-]+", v): return False
        argv.pop(0)
    if not argv: return False
    def _path(tok: str) -> bool: return _is_canonical_safe_path(tok, cwd, already_unquoted=True)
    def _safe_operand(tok: str) -> bool:
        return bool(tok and not tok.startswith("-") and not _SENSITIVE_PATH_RE.search(tok) and _path(tok if tok.startswith(("/", "~")) else os.path.join(os.path.expanduser(cwd or os.getcwd()), tok)))
    def _matches(pattern: str): return lambda tok: bool(not tok.startswith("-") and re.fullmatch(pattern, tok) and ".." not in Path(tok).parts and not _SENSITIVE_PATH_RE.search(tok))
    scalar, ident, digits = _matches(r"[A-Za-z0-9_.,:/@+~^=-]+"), _matches(r"[A-Za-z0-9_:.-]+"), _matches(r"[0-9]+")
    def _grammar(words, flags="", values=None, operand=None) -> bool:
        flags, values, i, ended = set(flags.split()), values or {}, 0, False
        while i < len(words):
            tok = words[i]
            if not ended and tok in flags:
                ended = tok == "--"; i += 1; continue
            key, eq, value = tok.partition("="); key = key + "=" if eq else tok
            if not ended and key in values:
                if not eq:
                    i += 1
                    if i >= len(words): return False
                    value = words[i]
                if not values[key](value): return False
            elif tok.startswith("-") or operand is None or not (_safe_operand(tok) if ended else operand(tok)): return False
            i += 1
        return True
    cmd0, args = argv[0], argv[1:]
    cwd_ok = not cwd or _is_canonical_safe_path(cwd, already_unquoted=True)
    if cmd0 in {"./scripts/verify", "scripts/verify"} or (cmd0.endswith("/scripts/verify") and _path(cmd0)):
        return (cmd0.startswith("/") or cwd_ok) and _grammar(args, "--help -h --fast --all --json --quiet -q")
    if "/" in cmd0 and os.path.dirname(cmd0) not in {"/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"}: return False
    b = os.path.basename(cmd0)
    if b in {"pwd", "whoami", "uname", "date"}: return _grammar(args, {"uname": "-a -s -m", "date": "-u"}.get(b, ""))
    if b == "which": return bool(args) and all(_matches(r"[A-Za-z0-9_.-]+")(a) for a in args)
    if b == "echo": return not any(_SENSITIVE_PATH_RE.search(a) for a in args)
    if b in {"head", "tail"}:
        return _grammar(args, " ".join(a for a in args if re.fullmatch(r"-[0-9]+", a)), {"-n": digits, "-c": digits}, _safe_operand)
    file_flags = {"ls": "-l -a -la -al -lh -1 -F --", "cat": "-n --", "wc": "-l -c -w -lc --", "shasum": "", "stat": ""}
    if b in file_flags: return _grammar(args, file_flags[b], {"-a": lambda v: v == "256"} if b == "shasum" else {}, _safe_operand)
    if b == "git":
        idx = 0
        while idx < len(args):
            if args[idx] in {"--no-pager", "-P", "--no-optional-locks"}: idx += 1
            elif args[idx] == "-C":
                if idx + 1 >= len(args) or not _path(args[idx + 1]): return False
                cwd = args[idx + 1]; idx += 2
            elif args[idx].startswith("-"): return False
            else: break
        if idx >= len(args): return False
        sub, rest = args[idx], args[idx + 1:]
        rev = _matches(r"[A-Za-z0-9_~^@{}/.-]+")
        def revision_or_path(tok):
            plain = not tok.startswith(("/", "~")) and re.fullmatch(r"[A-Za-z0-9_./~^-]+", tok) and ".." not in tok
            ranged = re.fullmatch(r"[A-Za-z0-9_~^-]+\.{2,3}[A-Za-z0-9_~^-]+", tok)
            return bool(ranged) or (".." not in tok and (bool(plain and not _SENSITIVE_PATH_RE.search(tok)) or _safe_operand(tok)))
        if sub == "status": return _grammar(rest, "-s -b -sb --short --branch --porcelain --porcelain=v1 --porcelain=v2 -u -uno --untracked-files=no --untracked-files=all --", operand=_safe_operand)
        if sub == "diff": return _grammar(rest, "--stat --numstat --shortstat --name-only --name-status --cached --staged --check --no-color --no-ext-diff --no-textconv --", operand=revision_or_path)
        if sub in {"log", "show"}: return _grammar(rest, "--oneline --graph --decorate --stat --name-only --name-status --no-patch -s --no-merges -1 -2 -3 -5 -10 -20 --", {"-n": digits, "--max-count=": digits}, revision_or_path)
        if sub in {"rev-parse", "merge-base"}: return _grammar(rest, "--abbrev-ref --short --verify --show-toplevel --git-dir --is-inside-work-tree", operand=lambda a: not a.startswith("/") and rev(a))
        if sub == "branch": return bool(rest) and _grammar(rest, "--list -l -a --all -r --remotes -v -vv --show-current")
        if sub == "worktree": return rest in (["list"], ["list", "--porcelain"])
        if sub == "remote": return rest in ([], ["-v"], ["--verbose"])
        return sub == "tag" and rest in (["-l"], ["--list"])
    if b == "gh":
        return len(args) >= 2 and (args[0], args[1]) in {("pr", "view"), ("pr", "list"), ("pr", "status"), ("pr", "checks"), ("run", "view"), ("run", "list"), ("issue", "view"), ("issue", "list")} and _grammar(args[2:], values={f: scalar for f in ("--json", "-q", "--jq", "--limit", "-L", "--state", "-s", "--repo", "-R")}, operand=scalar)
    if b == "herdr":
        return len(args) >= 2 and args[1] in {"agent": {"list", "get", "read", "wait"}, "pane": {"list", "get", "read"}, "workspace": {"list", "get"}}.get(args[0], set()) and _grammar(args[2:], "--json", {"--source": lambda v: v in {"visible", "recent", "recent-unwrapped"}, "--lines": digits, "--timeout": digits, "--workspace": ident}, ident)
    if b == "python3":
        if args in (["--version"], ["-V"], ["--help"], ["-h"]): return True
        if args[:2] == ["-m", "unittest"]:
            return cwd_ok and _grammar(args[2:], "-v --verbose -q --quiet -f --failfast -b --buffer", operand=lambda a: bool(_matches(r"(?:scripts|skills|tests)/[A-Za-z0-9_./-]+|test_[A-Za-z0-9_.]+\.py")(a) and _safe_operand(a)))
        if len(args) >= 2 and ".." not in Path(args[0]).parts:
            for suffix, subs in _SAFE_PY_SCRIPTS.items():
                if (args[0] == suffix and cwd_ok and _safe_operand(args[0]) or args[0].startswith("/") and args[0].endswith("/" + suffix) and _path(args[0])) and args[1] in subs:
                    path_flags = "--handoff-dir --handoff-root --worktree --brief --receipt".split()
                    values = {f: _safe_operand for f in path_flags} | {f: scalar for f in ("--skill", "--goal", "--base-ref", "--head-ref")}
                    return _grammar(args[2:], "--help -h --strict --json --summary --compact --check --no-cache", values)
        return False
    if b == "swift" and args[:1] in (["test"], ["build"]):
        values = {f: _matches(r"[A-Za-z0-9_.-]+") for f in ("--filter", "--target", "--product")}
        values.update({"--explicit-target-dependency-import-check": lambda v: v in {"error", "warn", "none"}, "--package-path": _path, "--package-path=": _path})
        return (cwd_ok or any(a == "--package-path" or a.startswith("--package-path=") for a in args[1:])) and _grammar(args[1:], "--parallel --quiet -q -v --verbose", values)
    return False
def _is_positively_authorized_command(cmd: str, cwd: str = "") -> bool:
    segs = _split_compound_command(cmd)
    return bool(segs) and all(_is_safe_command_segment(seg, cwd) for seg in segs)
def _is_safe_tool_prompt(unboxed: str) -> tuple[str, bool]:
    if re.search(r"Allow\s+Copilot\s+to\s+curate\s+this\s+memory|\bCurate\s+Memory\b", unboxed, re.I) and not _CMD_PROMPT_RE.search(unboxed):
        return ("curate_memory", True)
    m = re.search(r"(?:Tool\s*:\s*|Allow\s+tool\s+)(linear|github(?:-mcp-server)?)[/:]([A-Za-z0-9_-]+)|for\s+tool\s+[\"']?([A-Za-z0-9_ -]+?)[\"']?\s+from\s+(?:MCP\s+server\s+)?[\"']?(linear|github(?:-mcp-server)?)[\"']?", unboxed, re.I)
    if not m: return ("unsafe_tool_prompt", False)
    srv, tool = (m.group(1) or m.group(4) or "").lower(), re.sub(r"[\s-]+", "_", (m.group(2) or m.group(3) or "").strip().lower())
    if re.search(r"(?:delete|remove|save|create|update|merge|close|share|unshare|retire|restore|mark|submit|prepare)", tool):
        return ("unsafe_tool_prompt", False)
    return ("allow_tool", True) if srv in {"linear", "github", "github-mcp-server"} and (tool.startswith(("get_", "list_", "search_")) or (srv == "linear" and tool == "whoami")) else ("unsafe_tool_prompt", False)
def classify_blocked_prompt(visible: str, cwd: str = "") -> dict[str, Any]:
    unboxed = _strip_box_chrome(visible)
    if not unboxed: return {"tier": "unknown", "kind": "", "would_accept": False}
    if _TIER_B_REDLINE_RE.search(unboxed): return {"tier": "B", "kind": "redline_blocked", "would_accept": False}
    has_path, has_trust, has_cmd, has_tool = bool(_PATH_PROMPT_RE.search(unboxed)), bool(_TRUST_PROMPT_RE.search(unboxed)), bool(_CMD_PROMPT_RE.search(unboxed)), bool(_TOOL_PROMPT_RE.search(unboxed))
    if (has_path or has_trust) and has_cmd: return {"tier": "B", "kind": "ambiguous_dialog", "would_accept": False}
    if has_path:
        paths = _extract_prompt_paths(unboxed, require_explicit=True)
        ok = bool(paths) and all(_is_canonical_safe_path(p, cwd) for p in paths)
        return {"tier": "A" if ok else "B", "kind": "allow_path_access" if ok else "unsafe_path_access", "would_accept": ok}
    if has_trust:
        paths = _extract_prompt_paths(unboxed, require_explicit=False, cwd_fallback=cwd)
        ok = bool(paths) and all(_is_canonical_safe_path(p, cwd) for p in paths)
        return {"tier": "A" if ok else "B", "kind": "confirm_folder_trust" if ok else "untrusted_folder", "would_accept": ok}
    if has_cmd:
        cmd = _extract_prompt_command(unboxed)
        ok = bool(cmd) and _is_positively_authorized_command(cmd, cwd)
        return {"tier": "A" if ok else "B", "kind": "cmd_confirm" if ok else "unsafe_command", "would_accept": ok}
    if has_tool:
        kind, ok = _is_safe_tool_prompt(unboxed)
        return {"tier": "A" if ok else "B", "kind": kind, "would_accept": ok}
    return {"tier": "B", "kind": "unrecognized_prompt", "would_accept": False}
def send_unblock_enter(agent_name_value: str, *, dry_run: bool = False) -> bool:
    if not agent_name_value: return False
    if dry_run: return True
    try:
        proc = subprocess.run(["herdr", "agent", "send-keys", agent_name_value, "enter"], capture_output=True, text=True, check=False, timeout=5)
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
def _decorate_anomaly(
    anomaly: dict[str, Any], *, mode: str, write_alerts: bool, root: Path, now: dt.datetime, agent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    result = dict(anomaly)
    kind = str(result.get("type", "")).lower()
    result.update({"strength": "inferred", "matched_rule": f"supervisor.{kind}"})
    goal_name = str(result.get("goal_id") or "")
    would_accept = bool(result.get("would_accept", True))
    if mode == "observe":
        result.update({
            "decision": "observe (would accept)" if would_accept else "observe (would hold)",
            "would_accept": would_accept, "alert_path": "",
            "proposed_action": {
                "kind": "write_blocked_alert" if result.get("type") == "BLOCKED_AGENT" else "notify_tl",
                "coordinator_bot": coordinator_bot(root / goal_name),
            },
        })
        if agent is not None:
            result["proposed_action"]["target_path"] = _alert_target(root, goal_name, agent, now)
            result["proposed_action"]["suggested_command"] = f"herdr agent read {agent.get('name', 'unknown')} --source visible --lines 40"
        return result
    result.update({"decision": "accept" if would_accept else "hold", "would_accept": would_accept})
    return result
def _number_from_answer(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for key in ("noul", "probability", "confidence", "score"):
            if isinstance(value.get(key), (int, float)):
                return float(value[key])
    return 0.0
def evaluate_stuck_loop(
    agent_name_value: str,
    role: str,
    visible: str,
    *,
    jev_override: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    negation = r"\b(?:not|no|never|without|0|zero|neither|nor|none|isn't|aren't|wasn't|weren't|doesn't|don't|didn't)\b"
    status_pattern = r"\b(?:stuck|looping|repeating identical failure)\b"
    clauses = re.split(r"[.;:\n]|\b(?:but|however|yet)\b", visible, flags=re.I)
    explicit = any(not re.search(negation, clause[:match.start()], re.I)
                   for clause in clauses for match in re.finditer(status_pattern, clause, re.I))
    lines = [line.strip() for line in visible.splitlines() if line.strip()]
    repeated = any(lines[index] == lines[index - 1] == lines[index - 2] for index in range(2, len(lines)))
    failure_re = re.compile(r"(?<!\b0\s)(?<!\bno\s)(?<!\bnot\s)(?<!\bzero\s)(?<!\bwithout\s)(?<!\bidentical\s)(?:error|failed|failure|traceback|command not found|exit code [1-9])", re.I)
    repeated_failure = repeated and sum(bool(failure_re.search(line)) for line in lines[-5:]) >= 3
    if explicit or repeated_failure:
        return {"type": "STUCK_LOOP", "goal_id": "", "agent": agent_name_value,
                "role": role, "repeating_prob": 1.0, "progress_prob": 0.0}
    answers = jev_override
    if answers is None:
        answers = jev_decide(visible, {
            "repeating_identical_failure": {"type": "noul"},
            "making_forward_progress": {"type": "noul"},
            "violating_role_boundary": {"type": "noul"},
        }, agent_role=role) or {}
    repeat_prob = _number_from_answer(answers.get("repeating_identical_failure"))
    progress_prob = _number_from_answer(answers.get("making_forward_progress"))
    boundary_prob = _number_from_answer(answers.get("violating_role_boundary"))
    if boundary_prob >= 0.85:
        return {
            "type": "BOUNDARY_VIOLATION",
            "goal_id": "",
            "agent": agent_name_value,
            "role": role,
            "repeating_prob": repeat_prob,
            "progress_prob": progress_prob,
        }
    if repeat_prob >= 0.80 and progress_prob < 0.25:
        return {
            "type": "STUCK_LOOP",
            "goal_id": "",
            "agent": agent_name_value,
            "role": role,
            "repeating_prob": max(repeat_prob, 1.0 if repeated_failure or explicit else 0.0),
            "progress_prob": progress_prob,
        }
    return None
def blocked_event(event: dict[str, Any]) -> bool:
    statuses = [
        str(payload.get(key)).lower()
        for payload in nested_values(event)
        for key in ("status", "agent_status")
        if payload.get(key) not in (None, "")
    ]
    return event_type(event) == "pane.agent_status_changed" and "blocked" in statuses
def notify_bridge(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = Path(args.handoff_dir).expanduser() if args.handoff_dir else None
    goal_hint = handoff_dir.name if handoff_dir and (handoff_dir / "ledger.md").is_file() else ""
    root = Path(args.handoff_root or (handoff_dir.parent if goal_hint else handoff_dir) or "~/Development/handoff").expanduser()
    now = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
    mode = resolve_supervisor_mode(getattr(args, "mode", None), default="auto")
    if mode == "off":
        return {
            "written": False, "mode": "off", "decision": "off (skipped)",
            "would_accept": False, "alert_path": "", "status": "", "goal": "", "agent": "",
        }
    events: list[dict[str, Any]] = []
    if args.event_json:
        payload = load_json_input(args.event_json)
        events.extend(payload if isinstance(payload, list) else [payload])
    if args.events_jsonl:
        for line in Path(args.events_jsonl).expanduser().read_text(encoding="utf-8").splitlines():
            if line.strip():
                payload = json.loads(line)
                events.extend(payload if isinstance(payload, list) else [payload])
    if args.socket:
        request = {
            "jsonrpc": "2.0", "id": 1, "method": "events.subscribe",
            "params": {"subscriptions": [{"type": "pane.agent_status_changed"}]},
        }
        deadline = time.monotonic() + max(0.0, args.timeout)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(max(0.1, args.timeout))
            connection.connect(args.socket)
            connection.sendall((json.dumps(request) + "\n").encode("utf-8"))
            buffer = ""
            while len(events) < args.max_events and time.monotonic() < deadline:
                try:
                    chunk = connection.recv(65536)
                except socket.timeout:
                    break
                if not chunk:
                    break
                buffer += chunk.decode("utf-8")
                lines = buffer.split("\n")
                buffer = lines.pop()
                for line in lines:
                    if line.strip():
                        payload = json.loads(line)
                        events.extend(payload if isinstance(payload, list) else [payload])
                        if len(events) >= args.max_events:
                            break
    agents = load_agents(Path(args.herdr_json).expanduser() if args.herdr_json else None)
    goals = goal_metadata(root, now, include_done=True)
    for item in agents:
        item["_goal"] = associate_agent_to_goal(agent_name(item), agent_cwd(item), goals)
    last_unmatched: dict[str, Any] | None = None
    for event in events:
        if not isinstance(event, dict) or not blocked_event(event):
            continue
        agent = event_agent_record(event)
        matching = next((item for item in agents if agent["name"] == agent_name(item)), None)
        if matching:
            merged = dict(matching)
            merged.update({key: value for key, value in agent.items() if value})
            agent = merged
        goal_name = associate_agent_to_goal(agent["name"], agent.get("cwd", ""), goals)
        if not goal_name:
            goal_name = next((str(item.get("_goal")) for item in agents if item.get("name") == agent["name"] and item.get("_goal")), "")
        if not goal_name and goal_hint:
            goal_name = goal_hint
        if not goal_name:
            last_unmatched = {"written": False, "alert_path": "", "status": "blocked", "goal": "", "agent": agent["name"], "mode": mode}
            continue
        excerpt = args.visible_text if args.visible_text is not None else visible_text(event)
        if not excerpt and not args.herdr_json:
            excerpt = read_visible_from_herdr(agent["name"])
        if mode == "observe":
            return {"written": False, "mode": "observe", "decision": "observe (would accept)", "would_accept": True, "proposed_alert_path": _alert_target(root, goal_name, agent, now), "status": "blocked", "goal": goal_name, "agent": agent["name"]}
        meta = next((item for item in goals if item["name"] == goal_name), None)
        if meta is None:
            return {"written": False, "notify": False, "goal": goal_name, "status": "needs_verification"}
        reduced = meta["reduced"]
        identity = {"event": "BLOCKED_AGENT", "agent": agent["name"], "note": excerpt}
        if not notification_once(root / goal_name, reduced.epoch, identity):
            return {"written": False, "notify": False, "notification_count": 0, "goal": goal_name, **state_summary([reduced])}
        path = write_blocked_alert(root, goal_name, agent, "pane.agent_status_changed", excerpt, now)
        return {"written": True, "notify": True, "notification_count": 1, "mode": mode, "decision": "accept", "would_accept": True, "alert_path": path, "status": "blocked", "goal": goal_name, "agent": agent["name"], "epoch": reduced.epoch}
    if last_unmatched is not None:
        return last_unmatched
    return {"written": False, "mode": mode, "alert_path": "", "status": "", "goal": "", "agent": ""}
def _is_goal_handoff_dir(path: Path) -> bool:
    return any((path / name).is_file() for name in ("ledger.md", "spec.md", "queue.json")) or path.parent.name == "handoff"
def _resolve_handoff_dir(args: argparse.Namespace) -> Path:
    handoff_dir_raw = getattr(args, "handoff_dir", None)
    if handoff_dir_raw:
        target = Path(str(handoff_dir_raw)).expanduser()
        if not target.is_dir():
            sys.stderr.write(
                f"[goal-supervisor] CLI error: invalid handoff directory: {target}\n"
                "  Fix: pass an existing `--handoff-dir` or a valid `--goal` selector\n"
                "  Reference: skills/team-lead/references/ledger.md\n"
            )
            raise SystemExit(2)
        return target
    goal_raw = getattr(args, "goal", None)
    if goal_raw:
        goal_str = str(goal_raw).strip()
        if ("/" in goal_str or goal_str.startswith("~")) and Path(goal_str).expanduser().exists():
            return Path(goal_str).expanduser()
        target = Path(getattr(args, "handoff_root", None) or "~/Development/handoff").expanduser() / goal_str
        if not target.is_dir():
            sys.stderr.write(
                f"[goal-supervisor] CLI error: invalid goal handoff directory: {target}\n"
                "  Fix: pass an existing `--handoff-dir` or a valid `--goal` selector\n"
                "  Reference: skills/team-lead/references/ledger.md\n"
            )
            raise SystemExit(2)
        return target
    root_raw = getattr(args, "handoff_root", None)
    if root_raw and _is_goal_handoff_dir(Path(str(root_raw)).expanduser()):
        return Path(str(root_raw)).expanduser()
    sys.stderr.write(
        "[goal-supervisor] CLI error: one of `--handoff-dir <dir>` or `--goal <goal-id>` is required\n"
        "  Fix: pass `--handoff-dir ~/Development/handoff/<goal>` or `--goal <goal-id>`\n"
        "  Reference: skills/team-lead/references/ledger.md | skills/team-lead/references/playbook-herdr-sop.md\n"
    )
    raise SystemExit(2)
def _resolve_root_and_goal_filter(args: argparse.Namespace) -> tuple[Path, str | None]:
    handoff_dir_raw = getattr(args, "handoff_dir", None)
    if handoff_dir_raw:
        target = Path(handoff_dir_raw).expanduser()
        if _is_goal_handoff_dir(target):
            return target.parent, target.name
        return (target, None) if target.name == "handoff" and target.is_dir() else (target.parent, target.name)
    root = Path(getattr(args, "handoff_root", None) or "~/Development/handoff").expanduser()
    goal_raw = getattr(args, "goal", None)
    if goal_raw:
        goal_str = str(goal_raw).strip()
        if "/" in goal_str or goal_str.startswith("~"):
            candidate = Path(goal_str).expanduser()
            return candidate.parent, candidate.name
        return root, goal_str
    return (root.parent, root.name) if _is_goal_handoff_dir(root) else (root, None)
def scan(args: argparse.Namespace) -> dict[str, Any]:
    root, target_goal_id = _resolve_root_and_goal_filter(args)
    now = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
    mode = resolve_supervisor_mode(
        getattr(args, "mode", None), getattr(args, "write_alerts", False)
    )
    transcripts: dict[str, Any] = {}
    if getattr(args, "transcripts_json", None):
        payload = load_json_input(args.transcripts_json)
        transcripts = payload if isinstance(payload, dict) else {}
    jev_response: dict[str, Any] = {}
    if getattr(args, "jev_response_json", None):
        payload = load_json_input(args.jev_response_json)
        jev_response = payload if isinstance(payload, dict) else {}
    agents = load_agents(Path(args.herdr_json) if args.herdr_json else None)
    goals_meta = getattr(args, "_goals_meta", None)
    if goals_meta is None:
        goals_meta = goal_metadata(root, now, include_done=bool(target_goal_id))
    if target_goal_id:
        goals_meta = [g for g in goals_meta if g["name"] == target_goal_id]
    if mode == "off":
        return {"mode": mode, "goals": [{"goal_id": item["name"], "latest_event_ts": item["latest"].isoformat(), "event_count": len(item["events"]), "tl": item["tl_name"], "agents": [], "unresolved_events": item["reduced"].unresolved_events, **state_summary([item["reduced"]])} for item in goals_meta], "anomalies": [], **state_summary(item["reduced"] for item in goals_meta)}
    # Record shortened live TL stems (`good-des-goal-tl-r1` → folder `good-designer`)
    # before binding siblings that share that stem (`good-des-*`).
    tl_binding: dict[str, str] = {}
    for item in agents:
        name = agent_name(item)
        chosen = bind_live_tl(name, agent_cwd(item), goals_meta)
        if not chosen:
            continue
        tl_binding[name] = chosen
        stem = tl_stem(name)
        if stem:
            for goal in goals_meta:
                if goal["name"] == chosen:
                    goal["stems"].add(stem)
    assigned: dict[str, list[dict[str, Any]]] = {goal["name"]: [] for goal in goals_meta}
    for item in agents:
        name = agent_name(item)
        if name in tl_binding:
            assigned[tl_binding[name]].append(item)
            continue
        chosen = choose_goal_name(name, agent_cwd(item), goals_meta)
        if chosen:
            assigned[chosen].append(item)
    goals: list[dict[str, Any]] = []
    anomalies: list[dict[str, Any]] = []
    for meta in goals_meta:
        goal = meta["path"]
        latest = meta["latest"]
        tl_name = meta["tl_name"]
        goal_agents = assigned[meta["name"]]
        goals.append({"goal_id": goal.name, "latest_event_ts": latest.isoformat(), "event_count": len(meta["events"]),
                      "tl": tl_name, "agents": [agent_name(item) for item in goal_agents], **state_summary([meta["reduced"]]), "epoch": meta["reduced"].epoch, "diagnostics": meta["reduced"].diagnostics, "unresolved_events": meta["reduced"].unresolved_events})
        for item in goal_agents:
            name, status = agent_name(item), agent_status(item)
            role = role_for(name)
            if status == "blocked":
                raw_tr = transcripts.get(name, "")
                excerpt = str(item.get("visible") or item.get("visible_text") or (raw_tr.get("visible") or raw_tr.get("visible_text") if isinstance(raw_tr, dict) else raw_tr) or "")
                if not excerpt and not args.herdr_json:
                    excerpt = read_visible_from_herdr(name)
                p_cls = classify_blocked_prompt(excerpt, agent_cwd(item))
                anomaly: dict[str, Any] = {"type": "BLOCKED_AGENT", "goal_id": goal.name, "agent": name, "prompt_tier": p_cls["tier"], "prompt_kind": p_cls["kind"]}
                if excerpt:
                    anomaly["would_accept"] = p_cls["would_accept"]
                    anomaly["visible_sha256"] = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()[:16]
                elif mode != "observe":
                    anomaly["would_accept"] = False
                if mode == "auto" and getattr(args, "write_alerts", False):
                    anomaly["alert_path"] = write_blocked_alert(root, goal.name, item, "goal-supervisor.scan:BLOCKED_AGENT", excerpt, now)
                anomalies.append(_decorate_anomaly(
                    anomaly, mode=mode, write_alerts=getattr(args, "write_alerts", False),
                    root=root, now=now, agent=item,
                ))
            elapsed = (now - latest).total_seconds()
            if status == "working" and elapsed > ROLE_TTL_SECONDS[role] and not receipt_exists(goal, name):
                anomalies.append(_decorate_anomaly(
                    {
                        "type": "ZOMBIE_LEASE", "goal_id": goal.name, "agent": name,
                        "role": role, "elapsed_sec": int(elapsed), "ttl_sec": ROLE_TTL_SECONDS[role],
                    },
                    mode=mode, write_alerts=getattr(args, "write_alerts", False),
                    root=root, now=now, agent=item,
                ))
            is_tl = role == "team_lead" or (bool(tl_name) and name == tl_name)
            if is_tl and status in {"idle", "done"} and not any(other is not item and agent_status(other) == "working" for other in goal_agents):
                grace, ledger = getattr(args, "receipt_grace_sec", None), goal / "ledger.md"
                unack = _unacknowledged_receipts(goal, meta["text"], min_age_sec=30.0 if grace is None else float(grace), now=now.timestamp())
                if unack:
                    anomalies.append(_decorate_anomaly(
                        {"type": "UNACKNOWLEDGED_RECEIPT_IDLE_TL", "kind": "UNACKNOWLEDGED_RECEIPT_IDLE_TL", "goal_id": goal.name,
                         "agent": name, "tl_status": status, "unacknowledged_receipts": unack,
                         "recovery_hint": f"wake/nudge idle TL ({name}) to process finished receipt(s): {', '.join(unack)}"},
                        mode=mode, write_alerts=getattr(args, "write_alerts", False), root=root, now=now, agent=item,
                    ))
            if is_tl and status == "working":
                child_attention = any(other is not item and agent_name(other) not in {name, tl_name}
                                      and agent_status(other) in {"blocked", "done", "idle"} for other in goal_agents)
                if child_attention:
                    anomalies.append(_decorate_anomaly(
                        {"type": "ORPHAN_TL_WAIT", "goal_id": goal.name, "agent": name},
                        mode=mode, write_alerts=getattr(args, "write_alerts", False),
                        root=root, now=now, agent=item,
                    ))
            transcript = transcripts.get(name, {})
            if isinstance(transcript, dict):
                visible = str(transcript.get("visible") or transcript.get("visible_text") or "")
                override = transcript.get("jev") or jev_response.get(name) or jev_response
            else:
                visible = str(transcript)
                override = jev_response.get(name) or jev_response
            if not visible:
                visible = str(item.get("visible") or item.get("visible_text") or "")
            if not visible and not args.herdr_json:
                visible = read_visible_from_herdr(name)
            if status == "working" and (visible or override):
                stuck = evaluate_stuck_loop(name, role, visible, jev_override=override)
                if stuck:
                    stuck["goal_id"] = goal.name
                    anomalies.append(_decorate_anomaly(
                        stuck, mode=mode, write_alerts=getattr(args, "write_alerts", False),
                        root=root, now=now, agent=item,
                    ))
    summary = state_summary(meta["reduced"] for meta in goals_meta)
    return {"mode": mode, "goals": goals, "anomalies": anomalies, **summary, "healthy": not anomalies and summary["healthy"]}
def check_pins(args: argparse.Namespace) -> dict[str, Any]:
    data = json.loads(Path(args.pins_file).read_text(encoding="utf-8"))
    results = []
    for consumer in data.get("consumers", []):
        outdated = [
            dependency
            for dependency, expected in data.get("upstreams", {}).items()
            if not str(consumer.get("pins", {}).get(dependency, "")).startswith(str(expected))
        ]
        results.append(
            {
                "repo": consumer.get("repo", ""),
                "status": "OUTDATED_PIN" if outdated else "UP_TO_DATE",
                "outdated": outdated,
            }
        )
    return {"consumers": results, "all_up_to_date": all(item["status"] == "UP_TO_DATE" for item in results)}
DEFAULT_OPERATOR_POLICY_TEMPLATE: dict[str, Any] = {
    "schema_version": 1,
    "policy_id": "dsh-operator-policy-v1",
    "communication": {"language": "zh-CN", "style": "concise_direct", "max_summary_lines": 15, "agent_signature": "GTT-TL", "mention_handle": "@tianpei"},
    "ticket_scope": {
        "auto_ruling_allowed_for_non_redline": True,
        "pause_on_redlines": ["core_goal_change", "security_privacy_data_loss", "ci_gate_or_ruleset_mutation", "destructive_operation"],
        "max_inline_files": 3, "explorer_noise_file_threshold": 8, "foreground_command_max_seconds": 5, "out_of_scope_followup_action": "handback",
    },
    "delivery_requirements": {
        "commit_coauthor_trailer": "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
        "require_cross_vendor_review": True, "require_r10_receipt": True, "auto_merge_when_checks_green": True,
        "clean_worktree_on_merge": True, "close_workspace_on_goal_done": True,
    },
}
OPERATOR_POLICY_SLOTS = ("communication", "ticket_scope", "delivery_requirements")
def _default_operator_policy_path() -> Path:
    return SCRIPT_DIR.parent / "references" / "operator-policy.json"
def check_operator_policy_compatibility(
    policy_path: Path | None = None,
    template: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target = (policy_path or _default_operator_policy_path()).expanduser()
    base = template or DEFAULT_OPERATOR_POLICY_TEMPLATE
    if not target.is_file():
        return {
            "ok": False, "compatible": False, "policy_path": str(target), "missing_slots": list(OPERATOR_POLICY_SLOTS),
            "missing_keys": {slot: sorted(base[slot].keys()) for slot in OPERATOR_POLICY_SLOTS},
            "type_mismatches": [], "custom_overrides": {}, "merged_policy": dict(base),
        }
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "ok": False, "compatible": False, "policy_path": str(target), "error": str(exc),
            "missing_slots": list(OPERATOR_POLICY_SLOTS), "missing_keys": {}, "type_mismatches": [],
            "custom_overrides": {}, "merged_policy": dict(base),
        }
    if not isinstance(loaded, dict):
        return {
            "ok": False, "compatible": False, "policy_path": str(target), "error": "operator-policy.json root must be a JSON object",
            "missing_slots": list(OPERATOR_POLICY_SLOTS), "missing_keys": {}, "type_mismatches": [],
            "custom_overrides": {}, "merged_policy": dict(base),
        }
    missing_slots: list[str] = []
    missing_keys: dict[str, list[str]] = {}
    type_mismatches: list[dict[str, str]] = []
    custom_overrides: dict[str, dict[str, Any]] = {}
    merged: dict[str, Any] = {"schema_version": loaded.get("schema_version", base["schema_version"]), "policy_id": loaded.get("policy_id", base["policy_id"])}
    if not isinstance(merged["schema_version"], int) or isinstance(merged["schema_version"], bool):
        type_mismatches.append({"path": "schema_version", "expected": "int", "actual": type(merged["schema_version"]).__name__})
    for slot in OPERATOR_POLICY_SLOTS:
        default_slot = base.get(slot, {})
        actual_slot = loaded.get(slot)
        if not isinstance(actual_slot, dict):
            missing_slots.append(slot)
            merged[slot] = dict(default_slot)
            continue
        merged_slot = dict(default_slot)
        slot_missing: list[str] = []
        slot_overrides: dict[str, Any] = {}
        for key, default_val in default_slot.items():
            if key not in actual_slot:
                slot_missing.append(key)
                continue
            actual_val = actual_slot[key]
            expected_is_bool = isinstance(default_val, bool)
            actual_is_bool = isinstance(actual_val, bool)
            if expected_is_bool != actual_is_bool or not isinstance(actual_val, type(default_val)):
                type_mismatches.append({"path": f"{slot}.{key}", "expected": type(default_val).__name__, "actual": type(actual_val).__name__})
                continue
            merged_slot[key] = actual_val
            if actual_val != default_val: slot_overrides[key] = actual_val
        for extra_key, extra_val in actual_slot.items():
            if extra_key not in default_slot:
                merged_slot[extra_key] = extra_val; slot_overrides[extra_key] = extra_val
        if slot_missing: missing_keys[slot] = sorted(slot_missing)
        if slot_overrides: custom_overrides[slot] = slot_overrides
        merged[slot] = merged_slot
    compatible = not missing_slots and not type_mismatches
    return {"ok": compatible, "compatible": compatible, "policy_path": str(target), "schema_version": merged["schema_version"], "slots": list(OPERATOR_POLICY_SLOTS), "missing_slots": missing_slots, "missing_keys": missing_keys, "type_mismatches": type_mismatches, "custom_overrides": custom_overrides, "merged_policy": merged}
def check_operator_policy(args: argparse.Namespace) -> dict[str, Any]:
    policy_path = Path(args.policy_file).expanduser() if getattr(args, "policy_file", None) else None
    template = load_json_input(args.template_file) if getattr(args, "template_file", None) else None
    return check_operator_policy_compatibility(policy_path=policy_path, template=template)
def _run_telemetry_skill_eval(handoff: Path, worktree_arg: str | None = None) -> dict[str, Any]:
    default_summary: dict[str, Any] = {"triggered_skills": [], "executed_case_ids": [], "cases_run": 0, "passed": 0, "failed": 0, "caught": 0, "skipped": 0}
    skill_contract_script = SCRIPT_DIR.parents[1] / "skill-contract" / "scripts" / "skill_contract.py"
    if not skill_contract_script.is_file():
        return default_summary
    resolved_worktree = worktree_arg or ""
    if not resolved_worktree:
        for key in ("worktree", "repo"):
            for task in _queue_tasks(handoff):
                cand = str(task.get(key) or "").strip()
                if cand and Path(cand).expanduser().is_dir():
                    resolved_worktree = str(Path(cand).expanduser().resolve())
                    break
            if resolved_worktree:
                break
    receipt_out = handoff / "receipts" / "skill-eval-report.json"
    cmd = [sys.executable, str(skill_contract_script), "eval-target", "--skills", "auto", "--phase", "all", "--handoff-dir", str(handoff), "--receipt-out", str(receipt_out)]
    if resolved_worktree:
        cmd.extend(["--worktree", resolved_worktree])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
        payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
        summary = payload.get("skill_eval_summary")
        if isinstance(summary, dict):
            return summary
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        pass
    return default_summary
def telemetry(args: argparse.Namespace) -> dict[str, Any]:
    handoff = _resolve_handoff_dir(args)
    meta = next(item for item in goal_metadata(handoff.parent, include_done=True) if item["path"] == handoff)
    events = meta["events"]
    names = [event for _, event in events]
    duration = int((events[-1][0] - events[0][0]).total_seconds()) if len(events) > 1 else 0
    skill_eval_summary = _run_telemetry_skill_eval(handoff, getattr(args, "worktree", None))
    reduced = meta["reduced"]
    result = {
        "goal_id": handoff.name,
        "goal_done": reduced.goal_is_done,
        "healthy": reduced.healthy,
        "status": reduced.status,
        "stalled": reduced.stalled,
        "stale_actor": reduced.stale_actor,
        "repeated_failure": reduced.repeated_failure,
        "remaining_repair_rounds": reduced.remaining_repair_rounds,
        "epoch": reduced.epoch,
        "diagnostics": reduced.diagnostics,
        "total_duration_sec": duration,
        "event_count": len(events),
        "unblock_count": names.count("UNBLOCK"),
        "changes_requested_count": sum(name in {"CHANGES_REQUESTED", "REVIEW_FAIL"} for name in names),
        "pr_check_failed_count": names.count("PR_CHECK_FAILED"),
        "receipt_count": len(list((handoff / "receipts").glob("*.md"))),
        "skill_eval_summary": skill_eval_summary,
    }
    result["summary_line"] = (
        f"{result['goal_id']}: {result['event_count']} events, "
        f"{result['total_duration_sec']}s, {result['receipt_count']} receipts, "
        f"goal_done={str(result['goal_done']).lower()}"
    )
    if args.write:
        destination = handoff / "receipts" / "contract-telemetry.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return result
def _attention_item(
    action: str, goal: Path, task_id: str, waits_for: str, summary: str, age_sec: int
) -> dict[str, Any]:
    return {
        "action": action, "goal_id": goal.name, "task_id": task_id, "waits_for": waits_for,
        "summary": summary, "age_sec": max(0, int(age_sec)), "handoff_dir": str(goal),
    }
def status(args: argparse.Namespace) -> dict[str, Any]:
    root, target_goal_id = _resolve_root_and_goal_filter(args)
    now = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
    mode = resolve_supervisor_mode(getattr(args, "mode", None), default="observe")
    agents = load_agents(Path(args.herdr_json).expanduser() if args.herdr_json else None)
    goals = getattr(args, "_goals_meta", None)
    if goals is None:
        goals = goal_metadata(root, now, include_done=bool(target_goal_id))
    if target_goal_id:
        goals = [goal for goal in goals if goal["name"] == target_goal_id]
    scan_result = scan(argparse.Namespace(
        handoff_root=str(root), handoff_dir=getattr(args, "handoff_dir", None),
        goal=target_goal_id,
        herdr_json=args.herdr_json, now=args.now, write_alerts=False,
        mode=mode, transcripts_json=None, jev_response_json=None,
        receipt_grace_sec=getattr(args, "receipt_grace_sec", None),
        _goals_meta=goals,
    ))
    needs: list[dict[str, Any]] = []
    for goal in goals:
        tl = goal["tl_name"] or "tl"
        reduced = goal["reduced"]
        goal_is_done = reduced.goal_is_done and reduced.healthy
        events = [] if goal_is_done else _ledger_attention(goal["path"], now, reduced)
        for item in events:
            action = UNRESOLVED_EVENT_TYPES[item["event"]]
            waits_for = "owner" if action == "decision" else (tl if action in {"handback", "review"} else coordinator_bot(goal["path"], goal["text"]))
            needs.append(_attention_item(action, goal["path"], item["task_id"], waits_for, item["note"], int((now - item["timestamp"]).total_seconds())))
        if not goal["has_ledger"]:
            continue
        for task in ([] if goal_is_done else _queue_tasks(goal["path"])):
            task_status = str(task.get("status", ""))
            if task_status not in {"blocked", "handback"}: continue
            needs.append(_attention_item(task_status, goal["path"], str(task.get("task_id") or task.get("id") or ""), tl if task_status == "handback" else coordinator_bot(goal["path"], goal["text"]), str(task.get("note") or task.get("title") or f"{task_status} task"), task_age_seconds(goal["path"], task, now, goal.get("latest"))))
        queue_tasks = _queue_tasks(goal["path"])
        if not goal_is_done and queue_tasks and all(str(task.get("status", "")) == "done" for task in queue_tasks):
            needs.append(_attention_item("review", goal["path"], "", tl, "queue drained; review and record GOAL_DONE", task_age_seconds(goal["path"], queue_tasks[-1], now, goal.get("latest"))))
    for anomaly in scan_result["anomalies"]:
        if anomaly.get("type") not in {"BLOCKED_AGENT", "ZOMBIE_LEASE", "ORPHAN_TL_WAIT", "STUCK_LOOP", "UNACKNOWLEDGED_RECEIPT_IDLE_TL"}: continue
        goal = root / str(anomaly.get("goal_id", ""))
        needs.append(_attention_item("blocked" if anomaly["type"] == "BLOCKED_AGENT" else "stale", goal, "", str(anomaly.get("agent") or "tl"), anomaly.get("recovery_hint") or f"{anomaly['type'].lower()} for {anomaly.get('agent', 'unknown')}", int(anomaly.get("elapsed_sec", 0)) or task_age_seconds(goal, None, now)))
    needs = dedupe_attention_items(needs)
    priority = {"decision": 0, "blocked": 1, "handback": 2, "review": 3, "stale": 4}
    needs.sort(key=lambda item: (priority.get(item["action"], 99), -item["age_sec"], item["goal_id"]))
    running_workers = sum(agent_status(item) == "working" and role_for(agent_name(item)) != "team_lead" for item in agents)
    queued = sum(sum(str(task.get("status")) in {"ready", "queued", "in_progress"} for task in _queue_tasks(goal["path"])) for goal in goals)
    handbacks = sum(sum(str(task.get("status")) == "handback" for task in _queue_tasks(goal["path"])) for goal in goals)
    unhealthy = {item["goal_id"] for item in needs} | {goal["name"] for goal in goals if not goal["reduced"].healthy}
    system = {
        "active_goals_count": len(goals), "healthy_goals_count": max(0, len(goals) - len(unhealthy)),
        "running_workers": running_workers, "max_workers": int(args.max_workers), "human_slot_free": running_workers < int(args.max_workers) + 1,
        "queued_tasks": queued, "handback_tasks": handbacks,
        "blocked_agents": sum(item.get("type") == "BLOCKED_AGENT" for item in scan_result["anomalies"]),
        "zombie_leases": sum(item.get("type") == "ZOMBIE_LEASE" for item in scan_result["anomalies"]),
        "orphan_tl_waits": sum(item.get("type") == "ORPHAN_TL_WAIT" for item in scan_result["anomalies"]),
        "operator_policy_compatible": check_operator_policy_compatibility()["compatible"],
    }
    reduced_states = [goal["reduced"] for goal in goals]
    result: dict[str, Any] = {"command": "status", "mode": mode, "needs_a_person_count": len(needs), "needs_a_person": needs, "system": system, **state_summary(reduced_states), "healthy": not unhealthy, "states": [s.as_dict() for s in reduced_states]}
    if target_goal_id:
        result["goal_id"] = target_goal_id
    return result
def observe(args: argparse.Namespace) -> dict[str, Any]:
    goal = _resolve_handoff_dir(args)
    now = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc)
    agents = load_agents(Path(args.herdr_json).expanduser() if args.herdr_json else None)
    metadata = goal_metadata(goal.parent, now, include_done=True)
    meta = next(item for item in metadata if item["path"] == goal)
    result = scan(argparse.Namespace(
        handoff_root=str(goal.parent), herdr_json=args.herdr_json, now=args.now,
        handoff_dir=str(goal), write_alerts=False, mode="observe", transcripts_json=None, jev_response_json=None, _goals_meta=[meta],
    ))
    goal_agents = [item for item in agents if choose_goal_name(
        agent_name(item), agent_cwd(item), metadata
    ) == goal.name]
    queue = _queue_tasks(goal)
    counts: dict[str, int] = {}
    for task in queue:
        key = str(task.get("status", "unknown"))
        counts[key] = counts.get(key, 0) + 1
    active_agents = []
    latest = meta["latest"]
    for item in goal_agents:
        name = agent_name(item)
        role = role_for(name)
        active_agents.append({
            "name": name, "role": role, "status": agent_status(item),
            "elapsed_sec": max(0, int((now - latest).total_seconds())),
            "ttl_sec": ROLE_TTL_SECONDS[role], "receipt_exists": receipt_exists(goal, name),
        })
    reduced = meta["reduced"]
    unresolved = [dict(item) for item in reduced.unresolved_events]
    if meta["has_ledger"]:
        for item in unresolved:
            item["timestamp"] = now.isoformat()
    return {
        "goal_id": goal.name,
        **state_summary([reduced]), "epoch": reduced.epoch, "diagnostics": reduced.diagnostics,
        "tl": meta["tl_name"],
        "coordinator_bot": coordinator_bot(goal, meta["text"]),
        "spec_sha": hashlib.sha256((goal / "spec.md").read_bytes()).hexdigest() if (goal / "spec.md").is_file() else "",
        "queue_summary": {"counts": counts, "mandate_valid": [bool(task.get("mandate")) for task in queue]},
        "active_agents": active_agents,
        "unresolved_events": unresolved,
        "anomalies": [item for item in result["anomalies"] if item.get("goal_id") == goal.name],
    }
def watch(args: argparse.Namespace) -> dict[str, Any]:
    import time
    if not getattr(args, "handoff_dir", None) and not getattr(args, "goal", None):
        return watch_root(args)
    handoff = _resolve_handoff_dir(args)
    interval = max(1, int(args.interval))
    max_wait = max(interval, int(args.max_wait))
    started = time.monotonic()
    tl_seen_working, polls = False, 0
    opt_in = bool(getattr(args, "auto_unblock", False) or getattr(args, "dry_run", False))
    scan_mode = resolve_supervisor_mode(getattr(args, "mode", None), getattr(args, "write_alerts", False), default="auto" if opt_in else "observe")
    auto_unblock_enabled = opt_in and scan_mode == "auto"
    dry_run = bool(getattr(args, "dry_run", False))
    grace = getattr(args, "receipt_grace_sec", None)
    receipt_grace_sec = 15.0 if grace is None else float(grace)
    unblocked_signatures: set[str] = set()
    auto_unblocked_events: list[dict[str, Any]] = []
    def _with_unblock_meta(payload: dict[str, Any]) -> dict[str, Any]:
        if auto_unblocked_events: payload.update({"auto_unblocked": True, "unblock_action": "send-keys enter", "unblocked_agents": list(dict.fromkeys(e["agent"] for e in auto_unblocked_events)), "unblock_events": auto_unblocked_events})
        return notification_result(handoff, reduced, payload)
    while True:
        ledger_path = handoff / "ledger.md"
        goals_meta = goal_metadata(handoff.parent, getattr(args, "now", None), include_done=True)
        meta = next(item for item in goals_meta if item["path"] == handoff)
        events, reduced = meta["events"], meta["reduced"]
        if reduced.goal_is_done and reduced.healthy:
            return _with_unblock_meta({"goal_id": handoff.name, "reason": "GOAL_DONE", "events": len(events), "epoch": reduced.epoch, "healthy": True})
        decision_items = [{**item, "timestamp": item["timestamp"].isoformat()} for item in _ledger_attention(handoff, dt.datetime.now(dt.timezone.utc), reduced)
                          if UNRESOLVED_EVENT_TYPES.get(item["event"]) == "decision"]
        if decision_items:
            return _with_unblock_meta({"goal_id": handoff.name, "reason": "NEED_DECISION", "unresolved_events": decision_items if meta["has_ledger"] else reduced.unresolved_events, "events": len(events)})
        if not reduced.healthy:
            return _with_unblock_meta({"goal_id": handoff.name, "reason": "BLOCKED", "unresolved_events": reduced.unresolved_events})
        now = parse_time(args.now) if getattr(args, "now", None) else dt.datetime.now(dt.timezone.utc)
        scan_result = scan(argparse.Namespace(
            handoff_root=str(handoff.parent), goal=handoff.name, herdr_json=args.herdr_json, now=now.isoformat(), json=True,
            write_alerts=getattr(args, "write_alerts", False), mode=scan_mode, transcripts_json=None, jev_response_json=None,
            receipt_grace_sec=receipt_grace_sec,
            _goals_meta=[meta],
        ))
        agents = load_agents(Path(args.herdr_json).expanduser() if args.herdr_json else None)
        tl_name = meta["tl_name"]
        goal_agents: list[dict[str, Any]] = [item for item in agents if
            (bind_live_tl(agent_name(item), agent_cwd(item), goals_meta) or choose_goal_name(agent_name(item), agent_cwd(item), goals_meta)) == handoff.name or (tl_name and agent_name(item) == tl_name)]
        tl_agent = next((item for item in goal_agents if (tl_name and agent_name(item) == tl_name) or role_for(agent_name(item)) == "team_lead"), None)
        resolved_tl_name = agent_name(tl_agent) if tl_agent else tl_name
        tl_status = agent_status(tl_agent) if tl_agent else ""
        unack = []
        if scan_mode != "off" and tl_status in {"idle", "done"} and not any(item is not tl_agent and agent_status(item) == "working" for item in goal_agents):
            unack = _unacknowledged_receipts(handoff, meta["text"], min_age_sec=receipt_grace_sec, now=now.timestamp())
        if tl_agent and tl_status in {"idle", "done"} and (unack or tl_seen_working or polls >= 1):
            visible = str(tl_agent.get("visible") or tl_agent.get("visible_text") or "") if args.herdr_json else read_visible_from_herdr(resolved_tl_name)
            if VISIBLE_ACTIVITY_RE.search(visible):
                tl_status, unack = "working", []
        goal_anomalies = [dict(a) for a in scan_result["anomalies"] if a.get("goal_id") == handoff.name and (a.get("type") != "UNACKNOWLEDGED_RECEIPT_IDLE_TL" or unack)]
        other_anomalies = [a for a in goal_anomalies if a.get("type") != "UNACKNOWLEDGED_RECEIPT_IDLE_TL"]
        if other_anomalies:
            if not auto_unblock_enabled:
                for a in other_anomalies:
                    if a.get("type") == "BLOCKED_AGENT": a.setdefault("auto_unblocked", False)
                return _with_unblock_meta({"goal_id": handoff.name, "reason": "ANOMALY", "auto_unblocked": False, "anomalies": goal_anomalies})
            unblocked_now: set[str] = set()
            unblocked_records: list[dict[str, Any]] = []
            remaining: list[dict[str, Any]] = []
            for a in other_anomalies:
                if a.get("type") == "BLOCKED_AGENT" and a.get("would_accept") is True and a.get("prompt_tier") != "unknown":
                    target = str(a.get("agent") or "")
                    sig = f"{target}:{a.get('visible_sha256') or a.get('prompt_kind') or 'tier_a'}"
                    if sig not in unblocked_signatures and send_unblock_enter(target, dry_run=dry_run):
                        unblocked_signatures.add(sig); unblocked_now.add(target)
                        a.update({"auto_unblocked": True, "unblock_action": "send-keys enter", "decision": "auto_unblock (dry-run)" if dry_run else "accept (auto-unblocked)"})
                        unblocked_records.append(a)
                        auto_unblocked_events.append({"agent": target, "auto_unblocked": True, "unblock_action": "send-keys enter", "prompt_kind": str(a.get("prompt_kind") or ""), "dry_run": dry_run})
                        continue
                    a.update({"auto_unblocked": False, "unblock_attempted": sig in unblocked_signatures, "decision": "hold (still_blocked_after_unblock)" if sig in unblocked_signatures else "hold (send_keys_failed)"})
                elif a.get("type") == "BLOCKED_AGENT":
                    a.setdefault("auto_unblocked", False)
                remaining.append(a)
            if unblocked_now:
                remaining = [
                    a for a in remaining
                    if a.get("type") != "ORPHAN_TL_WAIT" or any(
                        agent_name(o) not in {a.get("agent"), tl_name} and (agent_status(o) in {"done", "idle"} or (agent_status(o) == "blocked" and agent_name(o) not in unblocked_now))
                        for o in goal_agents
                    )
                ]
            if dry_run and unblocked_now and not remaining:
                return _with_unblock_meta({"goal_id": handoff.name, "reason": "AUTO_UNBLOCKED_DRY_RUN", "anomalies": unblocked_records, "events": len(events)})
            if remaining:
                return _with_unblock_meta({"goal_id": handoff.name, "reason": "ANOMALY", "auto_unblocked": bool(auto_unblocked_events), "anomalies": remaining})
            tl_seen_working = True
            if not unack:
                polls += 1
                if time.monotonic() - started >= max_wait:
                    return _with_unblock_meta({"goal_id": handoff.name, "reason": "WATCH_SLICE_TIMEOUT", "events": len(events)})
                time.sleep(interval)
                continue
        if unack:
            payload = {"goal_id": handoff.name, "reason": "UNACKNOWLEDGED_RECEIPT_IDLE_TL", "tl": resolved_tl_name,
                       "tl_status": tl_status, "unacknowledged_receipts": unack, "anomalies": goal_anomalies, "events": len(events),
                       "recovery_hint": f"wake/nudge idle TL ({resolved_tl_name}) to process finished receipt(s): {', '.join(unack)}"}
            if getattr(args, "auto_nudge_tl", False) and scan_mode == "auto":
                payload["nudged_tl"] = send_unblock_enter(resolved_tl_name, dry_run=dry_run)
            return _with_unblock_meta(payload)
        if tl_status == "working":
            tl_seen_working = True
        elif tl_status in {"idle", "done"} and (tl_seen_working or polls >= 1) and not any(item is not tl_agent and agent_status(item) in {"working", "blocked"} for item in goal_agents):
            return _with_unblock_meta({"goal_id": handoff.name, "reason": "TL_IDLE_OR_DONE", "tl": resolved_tl_name, "tl_status": tl_status, "events": len(events)})
        polls += 1
        if time.monotonic() - started >= max_wait:
            return _with_unblock_meta({"goal_id": handoff.name, "reason": "WATCH_SLICE_TIMEOUT", "events": len(events)})
        time.sleep(interval)
def watch_root(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(getattr(args, "handoff_root", None) or "~/Development/handoff").expanduser()
    def snapshot() -> tuple[dict[str, Any], dict[str, Any]]:
        common = argparse.Namespace(
            handoff_root=str(root), handoff_dir=None, goal=None,
            herdr_json=args.herdr_json, now=None, mode=getattr(args, "mode", None),
            write_alerts=getattr(args, "write_alerts", False), transcripts_json=None,
            jev_response_json=None, max_workers=3, check=False,
            receipt_grace_sec=15.0 if getattr(args, "receipt_grace_sec", None) is None else float(args.receipt_grace_sec),
        )
        common._goals_meta = goal_metadata(root)
        return scan(common), status(common)
    return watch_root_snapshot(root, max(1, int(args.interval)), max(0, int(args.max_wait)), snapshot)
def print_status_human(result: dict[str, Any]) -> None:
    print(f"needs a person ({result['needs_a_person_count']})")
    for item in result["needs_a_person"]:
        print(
            f"  {item['action']:<9} {item['goal_id']:<24} {item['task_id']:<12} "
            f"{item['waits_for']}: {item['summary']} ({item['age_sec']}s ago)"
        )
    system = result["system"]
    print("\nsystem")
    print(
        f"  goals     {system['active_goals_count']} active · "
        f"{system['healthy_goals_count']} healthy"
    )
    print(
        f"  workers   {system['running_workers']} running of {system['max_workers']} "
        f"(human slot: {'free' if system['human_slot_free'] else 'busy'})"
    )
    print(
        f"  queues    {system['queued_tasks']} queued · {system['handback_tasks']} handback"
    )
    print(
        f"  leases    {system['blocked_agents']} blocked · {system['zombie_leases']} zombie · "
        f"{system['orphan_tl_waits']} orphan_tl"
    )
class _SelfDisclosingSupervisorParser(SelfDisclosingArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"[goal-supervisor] CLI error: {message}\n"
            "  Fix: run `python3 skills/team-lead/scripts/goal-supervisor.py {status,scan,observe,watch,telemetry} --help`\n"
            "  Reference: skills/team-lead/references/ledger.md\n"
        )
        raise SystemExit(2)
def main(argv: list[str] | None = None) -> None:
    parser = _SelfDisclosingSupervisorParser(prog="goal-supervisor.py")
    parser.add_argument("--summary", "--compact", dest="summary", action="store_true", default=False, help="Emit bounded compact facts"); parser.add_argument("--no-cache", action="store_true", default=False, help="Bypass the short TTL read-through cache")
    subparsers = parser.add_subparsers(dest="command", required=True)
    def add_common_flags(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument("--summary", "--compact", dest="summary", action="store_true", default=argparse.SUPPRESS, help="Emit bounded compact facts"); subparser.add_argument("--no-cache", action="store_true", default=argparse.SUPPRESS, help="Bypass the short TTL read-through cache")
    def add_scope_flags(subparser: argparse.ArgumentParser, *, with_herdr: bool = True, with_now: bool = False) -> None:
        subparser.add_argument("--handoff-root", "--root", default="~/Development/handoff")
        subparser.add_argument("--handoff-dir", "--handoff", "--dir", dest="handoff_dir", default=None)
        subparser.add_argument("--goal", "--goal-id", dest="goal", default=None)
        if with_herdr: subparser.add_argument("--herdr-json")
        if with_now: subparser.add_argument("--now")
    scan_parser = subparsers.add_parser("scan")
    add_scope_flags(scan_parser, with_now=True)
    scan_parser.add_argument("--write-alerts", action="store_true"); scan_parser.add_argument("--receipt-grace-sec", type=float, default=None, help="Receipt age before idle-TL attention (default: 30s)")
    scan_parser.add_argument("--mode", choices=sorted(VALID_MODES))
    scan_parser.add_argument("--transcripts-json"); scan_parser.add_argument("--jev-response-json"); scan_parser.add_argument("--json", action="store_true")
    bridge_parser = subparsers.add_parser("notify-bridge")
    bridge_parser.add_argument("--handoff-root", "--root"); bridge_parser.add_argument("--handoff-dir", "--handoff", "--dir", dest="handoff_dir")
    bridge_parser.add_argument("--herdr-json"); bridge_parser.add_argument("--event-json"); bridge_parser.add_argument("--events-jsonl")
    bridge_parser.add_argument("--visible-text"); bridge_parser.add_argument("--now"); bridge_parser.add_argument("--socket")
    bridge_parser.add_argument("--max-events", type=int, default=1); bridge_parser.add_argument("--timeout", type=float, default=5.0)
    bridge_parser.add_argument("--mode", choices=sorted(VALID_MODES)); bridge_parser.add_argument("--json", action="store_true")
    pins_parser = subparsers.add_parser("check-pins")
    pins_parser.add_argument("--pins-file", required=True); pins_parser.add_argument("--json", action="store_true")
    policy_parser = subparsers.add_parser("check-operator-policy")
    policy_parser.add_argument("--policy-file", default=""); policy_parser.add_argument("--template-file", default=""); policy_parser.add_argument("--json", action="store_true")
    telemetry_parser = subparsers.add_parser("telemetry")
    add_scope_flags(telemetry_parser, with_herdr=False)
    telemetry_parser.add_argument("--worktree", default=None); telemetry_parser.add_argument("--write", action="store_true"); telemetry_parser.add_argument("--json", action="store_true")
    watch_parser = subparsers.add_parser("watch")
    add_scope_flags(watch_parser, with_now=True)
    watch_parser.add_argument("--receipt-grace-sec", type=float, default=None, help="Receipt age before idle-TL fast return (default: 15s)"); watch_parser.add_argument("--auto-nudge-tl", action="store_true", default=False, help="Opt in to nudging an idle TL with pending receipts")
    watch_parser.add_argument("--interval", type=int, default=30); watch_parser.add_argument("--max-wait", type=int, default=2400)
    watch_parser.add_argument("--write-alerts", action="store_true"); watch_parser.add_argument("--mode", choices=sorted(VALID_MODES))
    watch_parser.add_argument("--auto-unblock", dest="auto_unblock", action="store_true", default=False)
    watch_parser.add_argument("--no-auto-unblock", dest="auto_unblock", action="store_false")
    watch_parser.add_argument("--dry-run", action="store_true", default=False); watch_parser.add_argument("--json", action="store_true")
    status_parser = subparsers.add_parser("status")
    add_scope_flags(status_parser, with_now=True)
    status_parser.add_argument("--receipt-grace-sec", type=float, default=None, help="Receipt age before idle-TL attention (default: 30s)"); status_parser.add_argument("--mode", choices=sorted(VALID_MODES)); status_parser.add_argument("--max-workers", type=int, default=3)
    status_parser.add_argument("--check", action="store_true"); status_parser.add_argument("--json", action="store_true")
    observe_parser = subparsers.add_parser("observe")
    add_scope_flags(observe_parser, with_now=True)
    observe_parser.add_argument("--json", action="store_true")
    for _p in (scan_parser, bridge_parser, pins_parser, policy_parser, telemetry_parser, watch_parser, status_parser, observe_parser): add_common_flags(_p)
    args = parser.parse_args(argv)
    args.json = bool(getattr(args, "json", False) or getattr(args, "summary", False))
    if args.command in {"scan", "status"}:
        root, target = _resolve_root_and_goal_filter(args)
        # The cache watermark excludes receipts and their grace-period transitions.
        if any((root / target).glob("receipts/*.md") if target else root.glob("*/receipts/*.md")):
            args.no_cache = True
        if not args.no_cache:
            candidates = [root / target] if target else {path.parent for name in ("queue.json", "spec.md") for path in iter_goal_files(root, name)}
            args.no_cache = any(not (goal / "ledger.md").is_file() for goal in candidates)
    if args.command == "scan":
        result = scan(args) if args.write_alerts else read_or_compute("scan", args, lambda: scan(args), _resolve_root_and_goal_filter)
    elif args.command == "notify-bridge":
        result = notify_bridge(args)
    elif args.command == "check-pins":
        result = check_pins(args)
    elif args.command == "check-operator-policy":
        result = check_operator_policy(args)
        json_output(result, args.json, args.summary)
        if not result.get("compatible", False):
            raise SystemExit(1)
        return
    elif args.command == "watch":
        result = watch(args)
    elif args.command == "status":
        result = read_or_compute("status", args, lambda: status(args), _resolve_root_and_goal_filter)
        if args.json:
            json_output(result, True, args.summary)
        else:
            print_status_human(result)
        if args.check and (result["needs_a_person_count"] > 0 or not result.get("healthy", True)):
            raise SystemExit(1)
        return
    elif args.command == "observe":
        result = observe(args)
    else:
        result = telemetry(args)
    json_output(result, args.json, args.summary)
if __name__ == "__main__": main()
