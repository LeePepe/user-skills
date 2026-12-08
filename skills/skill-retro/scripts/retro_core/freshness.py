"""Zero-token freshness checks for the six RSI source watermarks."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Mapping

from .outcome_ledger import DEFAULT_OUTCOME_PATH, list_outcomes

DEFAULT_PATHS: dict[str, Path] = {
    "capability_radar": Path.home() / ".local/state/workflow-hub/capability-radar.json",
    "aidata_l1": Path.home() / "Development/AIDash/aidata/L1_collect/raw",
    "dsat_pipeline": Path.home() / ".local/state/dsat-pipeline",
    "wat_email": Path.home() / ".local/state/wat-email/items.jsonl",
    "wat_teams": Path.home() / ".local/state/wat-teams/items.jsonl",
    "evolution_queue": Path.home() / ".local/state/skill-contract/evolution-queue.jsonl",
}
MAX_AGE_HOURS = {
    "capability_radar": 26,
    "aidata_l1": 24,
    "dsat_pipeline": 24 * 7,
    "wat_email": 26,
    "wat_teams": 26,
    "evolution_queue": 24 * 7,
}


def _timestamp(value: datetime | str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _latest_mtime(path: Path) -> float | None:
    if path.is_symlink() or not path.exists():
        return None
    if path.is_file():
        try:
            return path.stat().st_mtime
        except OSError:
            return None
    latest: float | None = None
    try:
        for entry in path.rglob("*"):
            if entry.is_symlink() or not entry.is_file():
                continue
            try:
                current = entry.stat().st_mtime
            except OSError:
                continue
            latest = current if latest is None else max(latest, current)
    except OSError:
        return None
    return latest


def check_freshness(
    paths: Mapping[str, str | Path] | None = None,
    *,
    now: datetime | str | None = None,
    outcome_path: Path | None = None,
) -> dict[str, Any]:
    instant = _timestamp(now)
    as_of = instant.isoformat(timespec="seconds").replace("+00:00", "Z")
    resolved = dict(DEFAULT_PATHS)
    for key, value in (paths or {}).items():
        if key not in resolved:
            raise ValueError(f"unknown freshness source: {key}")
        resolved[key] = Path(value).expanduser()
    sources: dict[str, dict[str, Any]] = {}
    stale: list[str] = []
    for key, path in resolved.items():
        mtime = _latest_mtime(path)
        observed = datetime.fromtimestamp(mtime, timezone.utc) if mtime is not None else None
        age_hours = (instant - observed).total_seconds() / 3600 if observed else None
        is_fresh = age_hours is not None and age_hours <= MAX_AGE_HOURS[key] and age_hours >= 0
        status = "fresh" if is_fresh else "unavailable"
        reason = None if is_fresh else ("missing" if observed is None else "stale_or_future_timestamp")
        sources[key] = {
            "source": key,
            "path": str(path),
            "status": status,
            "as_of": observed.isoformat(timespec="seconds").replace("+00:00", "Z") if observed else None,
            "max_age_hours": MAX_AGE_HOURS[key],
            "age_hours": round(age_hours, 2) if age_hours is not None and age_hours >= 0 else None,
            "reason": reason,
        }
        if status != "fresh":
            stale.append(key)
    pending = list_outcomes(outcome_path or DEFAULT_OUTCOME_PATH, state="awaiting_exposure")
    coverage_status = "unavailable" if stale else "complete"
    reason = "stale_sources=" + ",".join(stale) if stale else None
    if stale or pending:
        action = "run"
    else:
        action = "skip"
        reason = "all_sources_fresh_no_pending_exposure"
    return {
        "action": action,
        "as_of": as_of,
        "coverage": {"status": coverage_status, "as_of": as_of, "reason": reason},
        "sources": sources,
        "pending_exposure_count": len(pending),
        "pending_outcome_ids": [str(row["outcome_id"]) for row in pending],
    }


def precheck_freshness(paths: Mapping[str, str | Path] | None = None, *, now: datetime | str | None = None,
                       outcome_path: Path | None = None) -> tuple[dict[str, Any], int]:
    result = check_freshness(paths, now=now, outcome_path=outcome_path)
    return result, 2 if result["action"] == "skip" else 0
