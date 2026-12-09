"""Read-only source health, decision coverage and due-edge prechecks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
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
MAX_AGE_HOURS = {"capability_radar": 26, "aidata_l1": 24, "dsat_pipeline": 168,
                 "wat_email": 26, "wat_teams": 26, "evolution_queue": 168}


def _freshness_parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _freshness_clock(value: datetime | str | None) -> datetime:
    parsed = _freshness_parse_time(value) if isinstance(value, str) else value
    if parsed is None:
        parsed = datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _freshness_collect_files(path: Path) -> list[Path]:
    if path.is_symlink() or not path.exists():
        return []
    if path.is_file():
        return [path]
    try:
        return [item for item in path.rglob("*") if item.is_file() and not item.is_symlink()]
    except OSError:
        return []


def _freshness_canonical_values(value: Any) -> tuple[list[datetime], int]:
    """Extract canonical timestamps from complete snapshots or JSONL records."""
    fields = {"watermark_at", "as_of", "snapshot_at", "generated_at", "lastObservedAt",
              "updatedAt", "updated_at", "createdAt", "created_at", "received_at", "event_at"}
    timestamps: list[datetime] = []
    records = 0
    if isinstance(value, Mapping):
        records += 1
        for key, child in value.items():
            if key in fields:
                candidate = _freshness_parse_time(child)
                if candidate is not None:
                    timestamps.append(candidate)
            elif isinstance(child, (Mapping, list)):
                nested, nested_records = _freshness_canonical_values(child)
                timestamps.extend(nested)
                records += nested_records
    elif isinstance(value, list):
        for child in value:
            nested, nested_records = _freshness_canonical_values(child)
            timestamps.extend(nested)
            records += nested_records
    return timestamps, records


def _freshness_watermark(path: Path) -> tuple[datetime | None, str | None, int]:
    """Prefer canonical embedded watermarks; fall back to source mtime when absent."""
    files = _freshness_collect_files(path)
    watermark: datetime | None = None
    signature_parts: list[str] = []
    records = 0
    for item in files:
        try:
            stat = item.stat()
            signature_parts.append(f"{item.name}:{stat.st_size}:{stat.st_mtime_ns}")
            text = item.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        values: list[Any] = []
        try:
            # Snapshot producers write one complete JSON document, often pretty-printed.
            values = [json.loads(text)]
        except json.JSONDecodeError:
            # JSONL producers write one complete object per line.
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    values.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        for value in values:
            timestamps, nested_records = _freshness_canonical_values(value)
            records += nested_records
            if timestamps:
                candidate = max(timestamps)
                if watermark is None or candidate > watermark:
                    watermark = candidate
    if watermark is None and files:
        mtimes = []
        for item in files:
            try:
                mtimes.append(datetime.fromtimestamp(item.stat().st_mtime, timezone.utc))
            except OSError:
                continue
        if mtimes:
            watermark = max(mtimes)
    return watermark, "|".join(sorted(signature_parts)), records


def _freshness_public_path(name: str) -> str:
    return f"source://{name}"


def _freshness_load_prior(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _freshness_save_prior(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError("refusing symlinked freshness watermark state")
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, json.dumps(value, separators=(",", ":")).encode("utf-8"))
    finally:
        os.close(fd)


def check_freshness(paths: Mapping[str, str | Path] | None = None, *, now: datetime | str | None = None,
                    outcome_path: Path | None = None, source_watermarks: Mapping[str, Any] | None = None,
                    watermark_state_path: Path | None = None) -> dict[str, Any]:
    instant = _freshness_clock(now)
    as_of = instant.isoformat(timespec="seconds").replace("+00:00", "Z")
    resolved = dict(DEFAULT_PATHS)
    for key, value in (paths or {}).items():
        if key not in resolved:
            raise ValueError(f"unknown freshness source: {key}")
        resolved[key] = Path(value).expanduser()
    supplied = source_watermarks or {}
    state_path = (watermark_state_path or (outcome_path or DEFAULT_OUTCOME_PATH).with_name("freshness-watermarks.json")).expanduser()
    prior_state = _freshness_load_prior(state_path)
    prior_watermarks = prior_state.get("watermarks", prior_state)
    reported_due_edges = set(prior_state.get("reported_due_edges", []))
    next_watermarks: dict[str, Any] = {}
    due_candidates: list[tuple[str, datetime]] = []
    changed_sources: list[str] = []
    sources: dict[str, dict[str, Any]] = {}
    stale: list[str] = []
    collector_ok: dict[str, bool] = {}
    decision_ok: dict[str, bool] = {}
    signatures: dict[str, str | None] = {}
    due_times: list[datetime] = []
    for name, path in resolved.items():
        data_watermark = _freshness_parse_time(supplied.get(name)) if name in supplied else None
        signature = None
        records = 0
        if name not in supplied:
            data_watermark, signature, records = _freshness_watermark(path)
        signature = signature if signature is not None else (str(supplied.get(name)) if name in supplied else None)
        signatures[name] = signature
        marker = {"as_of": data_watermark.isoformat() if data_watermark else None, "signature": signature}
        next_watermarks[name] = marker
        if marker["as_of"] is not None and prior_watermarks.get(name) != marker:
            changed_sources.append(name)
        collector = data_watermark is not None
        age = (instant - data_watermark).total_seconds() / 3600 if data_watermark else None
        fresh = bool(collector and age is not None and 0 <= age <= MAX_AGE_HOURS[name])
        due = data_watermark + timedelta(hours=MAX_AGE_HOURS[name]) if data_watermark else None
        if due:
            due_times.append(due)
            due_candidates.append((f"source:{name}:{data_watermark.isoformat()}", due))
        decision = "available" if fresh else "unavailable"
        reason = None if fresh else ("missing_decision_watermark" if not collector else "stale_or_future_watermark")
        collector_ok[name] = collector
        decision_ok[name] = fresh
        if not fresh:
            stale.append(name)
        sources[name] = {
            "source": name, "path": _freshness_public_path(name),
            "status": "fresh" if fresh else "unavailable", "collector_health": "available" if collector else "unavailable",
            "decision_coverage": decision, "as_of": data_watermark.isoformat(timespec="seconds").replace("+00:00", "Z") if data_watermark else None,
            "max_age_hours": MAX_AGE_HOURS[name], "age_hours": round(age, 2) if age is not None and age >= 0 else None,
            "reason": reason, "records_observed": records,
        }
    pending = list_outcomes(outcome_path or DEFAULT_OUTCOME_PATH, evaluation_state="awaiting_exposure")
    for row in pending:
        when = _freshness_parse_time(row.get("next_due_at"))
        if when:
            due_times.append(when)
            due_candidates.append((f"outcome:{row.get('outcome_id')}:{when.isoformat()}", when))
    next_due = min((due for _, due in due_candidates), default=None)
    newly_due = [key for key, due in due_candidates if instant >= due and key not in reported_due_edges]
    due_edge = bool(newly_due)
    active_due_keys = {key for key, _ in due_candidates}
    updated_reported = (reported_due_edges & active_due_keys) | set(newly_due)
    actionable_sources = [name for name in changed_sources if decision_ok.get(name)]
    actionable_delta = bool(pending or actionable_sources)
    action = "run" if due_edge or actionable_delta else "skip"
    reason = "next_due_at_reached" if due_edge else ("new_actionable_watermark" if actionable_sources else
             ("actionable_outcomes_pending" if pending else "no_new_watermark_or_due_edge"))
    _freshness_save_prior(state_path, {"schema": "freshness-watermark-state/v1", "watermarks": next_watermarks,
                                       "reported_due_edges": sorted(updated_reported)})
    coverage_status = "unavailable" if stale else "complete"
    return {
        "schema": "freshness/v2", "action": action, "as_of": as_of,
        "collector_health": {"status": "available" if all(collector_ok.values()) else "partial", "sources": collector_ok},
        "decision_coverage": {"status": coverage_status, "sources": decision_ok, "unavailable_sources": stale},
        "actionable_delta": {"status": "available" if actionable_delta else "none", "outcome_count": len(pending)},
        "coverage": {"status": coverage_status, "as_of": as_of, "reason": reason},
        "sources": sources, "pending_exposure_count": sum(row.get("evaluation_state") == "awaiting_exposure" for row in pending),
        "next_due_at": next_due.isoformat(timespec="seconds").replace("+00:00", "Z") if next_due else None,
        "due_edge": due_edge, "actionable_delta_count": len(pending) + len(actionable_sources),
        "actionable_sources": actionable_sources,
    }


def precheck_freshness(paths: Mapping[str, str | Path] | None = None, *, now: datetime | str | None = None,
                       outcome_path: Path | None = None, source_watermarks: Mapping[str, Any] | None = None,
                       watermark_state_path: Path | None = None) -> tuple[dict[str, Any], int]:
    result = check_freshness(paths, now=now, outcome_path=outcome_path, source_watermarks=source_watermarks,
                             watermark_state_path=watermark_state_path)
    return result, 2 if result["action"] == "skip" else 0
