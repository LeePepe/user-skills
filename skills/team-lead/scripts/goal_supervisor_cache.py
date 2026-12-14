"""Short-lived, ledger-watermarked cache and attention resolution helpers for goal-supervisor."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
from workflow_state import ReducedState, reduce_ledger, notification_result


DEFAULT_TTL_SECONDS = 10.0
DEFAULT_CACHE_PATH = Path.home() / ".cache" / "team-lead" / "goal-supervisor.json"
EVENT_RE = re.compile(
    r"(?P<timestamp>\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?)"
    r".*?\bEVT=(?P<event>[A-Z0-9_]+)"
)
UNRESOLVED_EVENT_TYPES = {
    "NEED_GO": "decision",
    "NEED_OWNER_DECISION": "decision",
    "TASK_BLOCKED": "blocked",
    "INPUT_BLOCKED": "blocked",
    "REVIEW_FAIL": "review",
    "HANDBACK": "handback",
    "AWAITING_AUTHORIZATION": "decision",
    "TEST_FAILED": "blocked",
    "PR_CHECK_FAILED": "blocked",
    "WORKFLOW_TIMEOUT": "blocked",
    "TOOL_UNAVAILABLE": "blocked",
}


def parse_time(value: str) -> dt.datetime:
    value = value.strip().replace("Z", "+00:00")
    if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        value = f"{value}T00:00:00+00:00"
    elif re.search(r"[+-]\d{4}$", value):
        value = f"{value[:-2]}:{value[-2:]}"
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _is_valid_goal_dir(goal_dir: Path) -> bool:
    name = goal_dir.name
    return bool(name) and name != "briefs" and not name.startswith((".", "_")) and not goal_dir.is_symlink()


def iter_goal_files(root: Path, filename: str = "ledger.md") -> list[Path]:
    return [path for path in sorted(root.glob(f"*/{filename}")) if _is_valid_goal_dir(path.parent)]


def _file_mtime_utc(path: Path, fallback: dt.datetime) -> dt.datetime:
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.timezone.utc)
    except OSError:
        return fallback


def _extract_task_ids(line: str) -> list[str]:
    match = re.search(r"\b(?:task|task_id)=([^\s|]+)", line, re.IGNORECASE)
    if not match:
        id_match = re.search(r"\bID=([^\s|]+)", line)
        raw = id_match.group(1) if id_match and not re.fullmatch(r"[EB]\d+", id_match.group(1)) else ""
    else:
        raw = match.group(1)
    tokens = [tok.strip().rstrip(".,;") for tok in raw.split(",") if tok.strip().rstrip(".,;")]
    if tokens:
        return tokens
    run_match = re.search(r"\b(?:run|lease|agent)=([A-Za-z0-9_-]+)", line)
    if run_match and "rename" in run_match.group(1).lower():
        return ["T-rename"]
    return []


def queue_tasks(goal: Path) -> list[dict[str, Any]]:
    queue = goal / "queue.json"
    if not queue.is_file():
        return []
    try:
        payload = json.loads(queue.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    tasks = payload.get("tasks", payload) if isinstance(payload, dict) else payload
    return [item for item in tasks if isinstance(item, dict)] if isinstance(tasks, list) else []


def ledger_attention(goal: Path, now: dt.datetime, reduced=None) -> list[dict[str, Any]]:
    state = reduced if reduced is not None else reduce_ledger(goal, now)
    if state.goal_is_done:
        return []
    fallback = _file_mtime_utc(goal / "ledger.md", now)
    return [{**item, "timestamp": parse_time(item["timestamp"]) if item["timestamp"] else fallback}
            for item in state.unresolved_events if item["epoch"] == state.epoch and item["event"] in UNRESOLVED_EVENT_TYPES]


def task_age_seconds(goal: Path, task: dict[str, Any] | None, now: dt.datetime, latest_ts: dt.datetime | None = None) -> int:
    candidates: list[str] = []
    if isinstance(task, dict):
        for key in ("updated_at", "completed_at", "started_at", "created_at"):
            if task.get(key):
                candidates.append(str(task[key]))
        mandate = task.get("mandate")
        if isinstance(mandate, dict) and mandate.get("accepted_at"):
            candidates.append(str(mandate["accepted_at"]))
    for raw in candidates:
        try:
            return max(1, int((now - parse_time(raw)).total_seconds()))
        except ValueError:
            continue
    if latest_ts is not None and latest_ts < now:
        return max(1, int((now - latest_ts).total_seconds()))
    for fname in ("queue.json", "ledger.md"):
        fpath = goal / fname
        if fpath.is_file():
            mtime = _file_mtime_utc(fpath, now)
            return max(1, int((now - mtime).total_seconds()))
    return 1


def dedupe_attention_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in items:
        key = (str(item.get("goal_id") or ""), str(item.get("task_id") or "").lower(), str(item.get("action") or ""))
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = dict(item)
            continue
        item_age = int(item.get("age_sec", 0))
        existing_age = int(existing.get("age_sec", 0))
        if item_age > 0 and (existing_age <= 0 or item_age <= existing_age):
            existing["age_sec"] = item_age
            if str(item.get("summary") or "").strip():
                existing["summary"] = item["summary"]
        elif len(str(item.get("summary") or "")) > len(str(existing.get("summary") or "")):
            existing["summary"] = item["summary"]
        if existing.get("waits_for") in {"", "unknown", "tl"} and item.get("waits_for") not in {"", "unknown"}:
            existing["waits_for"] = item["waits_for"]
    return list(by_key.values())


def _ttl() -> float:
    try:
        return max(0.0, float(os.environ.get("GOAL_SUPERVISOR_CACHE_TTL", str(DEFAULT_TTL_SECONDS))))
    except ValueError:
        return DEFAULT_TTL_SECONDS


def _path() -> Path:
    return Path(os.environ.get("GOAL_SUPERVISOR_CACHE_PATH", str(DEFAULT_CACHE_PATH))).expanduser()


def _key(command: str, args: Any) -> str:
    excluded = {"summary", "compact", "json", "no_cache"}
    values = {key: value for key, value in vars(args).items() if key not in excluded}
    return hashlib.sha256(json.dumps([command, values], sort_keys=True, default=str).encode()).hexdigest()


def _watermark(args: Any, resolve_root: Callable[[Any], tuple[Path, str | None]]) -> list[list[Any]]:
    root, target = resolve_root(args)
    if target:
        goal = root / target
        paths = [goal / "ledger.md", goal / "queue.json"]
    else:
        paths = iter_goal_files(root, "ledger.md") + iter_goal_files(root, "queue.json")
    result: list[list[Any]] = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        result.append([str(path), stat.st_mtime_ns, stat.st_size])
    return result


def read(
    command: str,
    args: Any,
    resolve_root: Callable[[Any], tuple[Path, str | None]],
) -> dict[str, Any] | None:
    if getattr(args, "no_cache", False) or getattr(args, "now", None):
        return None
    try:
        payload = json.loads(_path().read_text(encoding="utf-8"))
        entry = payload.get(_key(command, args), {})
        if (
            entry.get("command") == command
            and time.time() - float(entry.get("created_at", 0)) <= _ttl()
            and entry.get("watermark") == _watermark(args, resolve_root)
            and isinstance(entry.get("result"), dict)
        ):
            result = dict(entry["result"])
            result["cache"] = {"hit": True, "ttl_seconds": _ttl()}
            return result
    except (OSError, ValueError, TypeError):
        pass
    return None


def write(
    command: str,
    args: Any,
    result: dict[str, Any],
    resolve_root: Callable[[Any], tuple[Path, str | None]],
) -> None:
    if getattr(args, "no_cache", False) or getattr(args, "now", None):
        return
    target = _path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {}
        payload[_key(command, args)] = {
            "command": command,
            "created_at": time.time(),
            "watermark": _watermark(args, resolve_root),
            "result": result,
        }
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        return


def read_or_compute(
    command: str,
    args: Any,
    compute: Callable[[], dict[str, Any]],
    resolve_root: Callable[[Any], tuple[Path, str | None]],
) -> dict[str, Any]:
    result = read(command, args, resolve_root)
    if result is None:
        result = compute()
        write(command, args, result, resolve_root)
    return result


def watch_root_snapshot(
    root: Path,
    interval: int,
    max_wait: int,
    snapshot: Callable[[], tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, Any]:
    started = time.monotonic()
    while True:
        scan_result, status_result = snapshot()
        if status_result.get("needs_a_person_count", 0) or scan_result.get("anomalies") or not status_result.get("healthy", True):
            reason = "NEED_ATTENTION"
        elif max_wait == 0 or time.monotonic() - started >= max_wait:
            reason = "WATCH_SNAPSHOT"
        else:
            time.sleep(interval)
            continue
        notifications = []
        for state in status_result.get("states", []):
            goal = root / state["goal_id"]
            anomalies = [item for item in scan_result.get("anomalies", []) if item["goal_id"] == goal.name]
            if not state.get("unresolved_events") and not anomalies and state.get("healthy", True):
                continue
            payload = {"unresolved_events": state["unresolved_events"], "anomalies": anomalies, "reason": reason}
            notifications.append(notification_result(goal, ReducedState(**state), payload)["notification_count"])
        return {
            "handoff_root": str(root), "reason": reason,
            "goals": scan_result.get("goals", []),
            "anomalies": scan_result.get("anomalies", []),
            "status": status_result,
            "healthy": status_result.get("healthy", True), "notify": any(notifications), "notification_count": sum(notifications),
            **{key: status_result.get(key) for key in ("stalled", "stale_actor", "repeated_failure", "remaining_repair_rounds")},
        }
