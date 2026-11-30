"""Short-lived, ledger-watermarked cache for goal-supervisor read-only commands."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any, Callable


DEFAULT_TTL_SECONDS = 10.0
DEFAULT_CACHE_PATH = Path.home() / ".cache" / "team-lead" / "goal-supervisor.json"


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
        paths = sorted(root.glob("*/ledger.md")) + sorted(root.glob("*/queue.json"))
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
        if status_result.get("needs_a_person_count", 0) or scan_result.get("anomalies"):
            reason = "NEED_ATTENTION"
        elif max_wait == 0 or time.monotonic() - started >= max_wait:
            reason = "WATCH_SNAPSHOT"
        else:
            time.sleep(interval)
            continue
        return {
            "handoff_root": str(root), "reason": reason,
            "goals": scan_result.get("goals", []),
            "anomalies": scan_result.get("anomalies", []),
            "status": status_result,
        }
