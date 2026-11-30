"""Short-lived watermark cache for feedback_guard pre-review checks."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any, Callable


TTL_SECONDS = 30.0


def _cache_path() -> Path:
    return Path(os.environ.get("FEEDBACK_GUARD_CACHE_PATH", str(Path(tempfile.gettempdir()) / "team-lead-feedback-guard.json"))).expanduser()


def _git_fact(worktree: Path, args: list[str]) -> str:
    proc = subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True, check=False)
    return proc.stdout


def _file_watermark(path: Path | None) -> list[Any]:
    if path is None or not path.exists():
        return [str(path) if path else None, None, None, None]
    try:
        content = path.read_bytes()
        stat = path.stat()
        return [str(path), stat.st_mtime_ns, stat.st_size, hashlib.sha256(content).hexdigest()]
    except OSError:
        return [str(path), None, None, None]


def _key(kwargs: dict[str, Any]) -> str:
    worktree = Path(kwargs["worktree"]).expanduser().resolve()
    brief = Path(kwargs["brief_path"]).expanduser().resolve()
    receipt = kwargs.get("receipt_path")
    receipt_path = Path(receipt).expanduser().resolve() if receipt else None
    events = kwargs.get("events_jsonl")
    events_path = Path(events).expanduser().resolve() if events else None
    design = kwargs.get("design_spec")
    design_path = Path(design).expanduser().resolve() if design else None
    watermark = {
        "version": 2,
        "worktree": str(worktree),
        "head": _git_fact(worktree, ["rev-parse", "HEAD"]).strip(),
        "status": _git_fact(worktree, ["status", "--porcelain", "--untracked-files=all"]),
        "brief": _file_watermark(brief),
        "receipt": _file_watermark(receipt_path),
        "events": _file_watermark(events_path),
        "design": _file_watermark(design_path),
        "args": {key: str(value) for key, value in kwargs.items() if key not in {"worktree", "brief_path", "receipt_path"}},
    }
    return hashlib.sha256(json.dumps(watermark, sort_keys=True).encode()).hexdigest()


def run_cached(
    function: Callable[..., dict[str, Any]],
    *,
    no_cache: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    if no_cache:
        return function(**kwargs)
    key = _key(kwargs)
    path = _cache_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        entry = data.get(key) if isinstance(data, dict) else None
        if isinstance(entry, dict) and time.time() - float(entry.get("created_at", 0)) <= TTL_SECONDS:
            result = dict(entry["result"])
            result["cache"] = {"hit": True, "ttl_seconds": TTL_SECONDS}
            return result
    except (OSError, ValueError, TypeError, KeyError):
        pass
    result = function(**kwargs)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(data, dict):
            data = {}
        data[key] = {"created_at": time.time(), "result": result}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except (OSError, TypeError, ValueError):
        pass
    return result
