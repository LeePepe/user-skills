"""Private, append-only register for manual operational recovery drills."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

DEFAULT_OPS_DRILL_PATH = Path.home() / ".local/state/skill-retro/ops-drills.jsonl"
OPS_DRILL_PATH_ENV = "SKILL_RETRO_OPS_DRILL_PATH"
_RESULTS = {"passed", "failed", "partial", "blocked"}
_OBJECT_LABELS = frozenset({"api", "backup", "client", "database", "deployment", "failover", "identity", "monitoring", "network", "notification", "pipeline", "queue", "recovery", "service", "storage", "workflow"})
_SCENARIOS = frozenset({"access-recovery", "backup-restore", "failover", "incident-response", "recovery", "restore", "rollback", "service-recovery"})
_GAP_LABELS = frozenset({"access verification", "alerting", "backup validation", "capacity", "communication", "data integrity", "dependency", "documentation", "failover", "monitoring", "permissions", "recovery time", "rollback", "runbook", "restore validation"})


def _timestamp(value: str | None) -> str:
    if not value:
        instant = datetime.now(timezone.utc)
    else:
        try:
            instant = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except (AttributeError, ValueError) as exc:
            raise ValueError("drilled_at must be an ISO-8601 timestamp") from exc
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
    return instant.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _label(value: Any, field: str, *, allowed: frozenset[str]) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a semantic label")
    text = " ".join(value.strip().casefold().replace("_", "-").split())
    if text not in allowed:
        raise ValueError(f"{field} must use a supported semantic label")
    return text


def _safe_path(path: Path | str | None) -> Path:
    raw = os.environ.get(OPS_DRILL_PATH_ENV, "").strip() if path is None else ""
    target = Path(raw).expanduser() if raw else Path(path).expanduser() if path is not None else DEFAULT_OPS_DRILL_PATH.expanduser()
    if target.is_symlink():
        raise ValueError("refusing symlinked drill pool")
    return target


def _read_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    if path.is_symlink() or not path.is_file():
        raise ValueError("unsafe drill pool")
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError("invalid drill pool JSONL") from exc
            if not isinstance(value, dict):
                raise ValueError("invalid drill pool record")
            records.append(value)
    return records


def _append_record(path: Path, record: Mapping[str, Any]) -> None:
    parent = path.parent
    parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(parent, 0o700)
    flags = os.O_CREAT | os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        payload = (json.dumps(dict(record), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)


def _summary(records: Sequence[Mapping[str, Any]], *, action: str) -> dict[str, Any]:
    results = Counter(str(row.get("result")) for row in records)
    durations = [float(row["duration_seconds"]) for row in records if isinstance(row.get("duration_seconds"), (int, float))]
    gaps = sum(len(row.get("gap_items", [])) for row in records if isinstance(row.get("gap_items"), list))
    as_of = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {
        "schema": "skill-retro-ops-drill/v1",
        "action": action,
        "coverage": {"status": "partial", "as_of": as_of, "reason": "local_manual_drills_only"},
        "stats": {
            "drill_count": len(records),
            "result_counts": {key: results.get(key, 0) for key in sorted(_RESULTS)},
            "gap_item_count": gaps,
            "duration_seconds_total": round(sum(durations), 3),
        },
    }


def record_drill(
    *, object_label: str, scenario: str, duration_seconds: float, result: str,
    gap_items: Sequence[str] = (), drilled_at: str | None = None,
    pool_path: Path | str | None = None,
) -> dict[str, Any]:
    """Record an operational drill privately and return allowlisted aggregate statistics."""
    object_value = _label(object_label, "object", allowed=_OBJECT_LABELS)
    scenario_value = _label(scenario, "scenario", allowed=_SCENARIOS)
    try:
        duration = float(duration_seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError("duration_seconds must be a finite non-negative number") from exc
    if not math.isfinite(duration) or duration < 0 or duration > 86400:
        raise ValueError("duration_seconds must be a finite non-negative number <= 86400")
    result_value = str(result).strip().lower()
    if result_value not in _RESULTS:
        raise ValueError("result must be passed, failed, partial, or blocked")
    if isinstance(gap_items, (str, bytes)) or not isinstance(gap_items, Sequence):
        raise ValueError("gap_items must be a list of short labels")
    gaps = sorted({_label(item, "gap_item", allowed=_GAP_LABELS) for item in gap_items})
    when = _timestamp(drilled_at)
    target = _safe_path(pool_path)
    record = {
        "schema": "skill-retro-ops-drill/v1", "object": object_value, "scenario": scenario_value,
        "duration_seconds": round(duration, 3), "result": result_value, "gap_items": gaps, "drilled_at": when,
    }
    _append_record(target, record)
    return _summary(_read_records(target), action="record")


def list_drills(*, pool_path: Path | str | None = None) -> dict[str, Any]:
    """Return allowlisted counts only; drill labels and gap text remain local."""
    return _summary(_read_records(_safe_path(pool_path)), action="list")
