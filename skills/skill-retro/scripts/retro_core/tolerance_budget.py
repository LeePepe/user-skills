"""Deterministic hard-floor and cumulative tolerance budget evaluator."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

DEFAULT_BUDGET_PATH = Path.home() / ".local/state/skill-retro/tolerance-budget.jsonl"
BUDGET_PATH_ENV = "SKILL_RETRO_BUDGET_PATH"
_REQUIRED_REGISTRATION = ("metric_version", "cohort", "unit", "anchor_id", "accumulation_formula", "offset_rule")
_FORMULAS = {"relative_compound", "percentage_points_additive"}


def _budget_parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _budget_now(value: str | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    parsed = _budget_parse_time(value)
    if parsed is None:
        raise ValueError("now must be an ISO-8601 timestamp")
    return parsed


def _path(path: Path | str | None) -> Path:
    raw = os.environ.get(BUDGET_PATH_ENV, "").strip() if path is None else ""
    return Path(raw).expanduser() if raw else Path(path).expanduser() if path is not None else DEFAULT_BUDGET_PATH.expanduser()


def _load_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    if path.is_symlink() or not path.is_file():
        raise ValueError("unsafe tolerance budget source")
    rows = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError("invalid tolerance budget JSONL") from exc
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _validate_registration(raw: Mapping[str, Any]) -> dict[str, Any]:
    missing = [key for key in _REQUIRED_REGISTRATION if not isinstance(raw.get(key), str) or not str(raw[key]).strip()]
    if missing:
        raise ValueError("registration missing required keys: " + ",".join(missing))
    row = {key: str(raw[key]).strip() for key in _REQUIRED_REGISTRATION}
    if row["accumulation_formula"] not in _FORMULAS:
        raise ValueError("accumulation_formula must be relative_compound or percentage_points_additive")
    if row["offset_rule"] not in {"none", "matured_improvement_capped"}:
        raise ValueError("offset_rule must be none or matured_improvement_capped")
    return row


def _event_delta(event: Mapping[str, Any]) -> float:
    value = event.get("delta")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError("each delta must be a finite number")
    return float(value)


def _dedupe_events(events: Sequence[Mapping[str, Any]], *, now: datetime, months: int | None = None) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    cutoff = now - timedelta(days=7 if months is None else 366 * months // 12)
    for event in events:
        if not isinstance(event, Mapping):
            raise ValueError("events must contain objects")
        event_id = str(event.get("source_event_id") or "").strip()
        if not event_id:
            raise ValueError("events require source_event_id")
        at = _budget_parse_time(event.get("at"))
        if at is None:
            raise ValueError("events require ISO-8601 at")
        if at > now or at < cutoff or event_id in seen:
            continue
        seen.add(event_id)
        result.append({**dict(event), "source_event_id": event_id, "at": at.isoformat()})
    result.sort(key=lambda row: (row["at"], row["source_event_id"]))
    return result


def _hard_floors(inputs: Mapping[str, Any], now: datetime) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    alerts: list[dict[str, Any]] = []
    availability: list[dict[str, Any]] = []
    tasks = [row for row in inputs.get("tasks", []) if isinstance(row, Mapping) and
             (at := _budget_parse_time(row.get("at"))) is not None and now - timedelta(days=7) <= at <= now]
    availability.append({"metric": "one_shot_success_rate", "status": "available" if len(tasks) >= 10 else "collecting",
                         "denominator": len(tasks), "minimum": 10, "window": "7d"})
    if len(tasks) >= 10:
        success = sum(row.get("success") is True for row in tasks) / len(tasks)
        if success < 0.60:
            alerts.append({"metric": "one_shot_success_rate", "value": round(success, 6), "floor": 0.60, "action": "pause_exposure"})

    runs = [row for row in inputs.get("script_runs", []) if isinstance(row, Mapping)]
    eligible_runs = [row for row in runs if row.get("exit_code") != 2]
    recent_runs = eligible_runs[-20:]
    availability.append({"metric": "script_crash_rate", "status": "available" if len(recent_runs) >= 20 else "collecting",
                         "denominator": len(recent_runs), "minimum": 20, "window": "last_20_non_exit_2"})
    unexpected = [row for row in recent_runs if row.get("exit_code") == 1 or row.get("timed_out") is True
                  or row.get("signal_exit") is True]
    if len(recent_runs) >= 20:
        crash_rate = len(unexpected) / len(recent_runs)
        if crash_rate > 0.05:
            alerts.append({"metric": "script_crash_rate", "value": round(crash_rate, 6), "ceiling": 0.05, "action": "pause_exposure"})

    reminders = inputs.get("high_priority_reminders", [])
    if not isinstance(reminders, Sequence) or isinstance(reminders, (str, bytes)):
        raise ValueError("high_priority_reminders must be a list")
    eligible_reminders = [event for event in reminders if isinstance(event, Mapping) and (
        str(event.get("recipient_role", event.get("recipientRole", ""))).casefold() in {"manager", "1:1_direct"}
        or event.get("explicit_mention") is True or event.get("explicitMention") is True
    )]
    overdue: list[Mapping[str, Any]] = []
    for event in eligible_reminders:
        created = _budget_parse_time(event.get("created_at", event.get("createdAt")))
        reminded = _budget_parse_time(event.get("reminded_at", event.get("remindedAt")))
        if created and (now - created > timedelta(hours=24)) and (reminded is None or reminded > created + timedelta(hours=24)):
            overdue.append(event)
    if overdue:
        alerts.append({"metric": "high_priority_missed_reminders", "count": len(overdue), "denominator": len(eligible_reminders), "action": "stop_immediately"})
    return alerts, availability


def _matching(registration: Mapping[str, Any], events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    matched = []
    for event in events:
        if all(event.get(key) == registration[key] for key in ("metric_version", "cohort", "unit")):
            matured = bool(event.get("matured") is True and event.get("improvement") is True)
            matched.append({**dict(event), "_matured_improvement": matured})
    return matched


def _net_accumulation(events: Sequence[Mapping[str, Any]], registration: Mapping[str, Any], cap: float) -> tuple[float, float]:
    formula = registration["accumulation_formula"]
    net = 0.0
    offset_total = 0.0
    for event in events:
        delta = _event_delta(event)
        if delta < 0:
            if event.get("_matured_improvement") and registration["offset_rule"] == "matured_improvement_capped":
                offset = min(-delta, max(0.0, cap - offset_total))
                offset_total += offset
                delta = -(-delta - offset)
            else:
                delta = 0.0
        if formula == "relative_compound":
            if delta < -1:
                raise ValueError("relative delta cannot be below -1")
            net = (1 + net) * (1 + delta) - 1
        else:
            net += delta
    return net, offset_total


def _budget_for(registration: Mapping[str, Any], budgets: Mapping[str, Any]) -> float | None:
    value = budgets.get(registration["metric_version"], budgets.get("default"))
    if isinstance(value, Mapping):
        value = value.get(registration["cohort"], value.get("default"))
    if value is None:
        return None
    try:
        budget = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("budget values must be finite numbers") from exc
    if not math.isfinite(budget) or budget < 0:
        raise ValueError("budget values must be finite non-negative numbers")
    return budget


def evaluate_budget(
    data: Mapping[str, Any], *, now: str | None = None, ledger_path: Path | str | None = None,
) -> dict[str, Any]:
    """Evaluate hard floors, rolling error windows, and registered long-horizon budgets."""
    if not isinstance(data, Mapping):
        raise ValueError("budget input must be an object")
    instant = _budget_now(now or data.get("now"))
    inputs = data.get("hard_floors", {})
    if not isinstance(inputs, Mapping):
        raise ValueError("hard_floors must be an object")
    hard_alerts, hard_floor_availability = _hard_floors(inputs, instant)

    raw_events = data.get("events", [])
    if not isinstance(raw_events, Sequence) or isinstance(raw_events, (str, bytes)):
        raise ValueError("events must be a list")
    weekly_events = _dedupe_events(raw_events, now=instant)
    counts = Counter(str(event.get("kind", "error")) for event in weekly_events)
    exposures = [event for event in weekly_events if event.get("kind") == "exposure"]
    degradations = [event for event in weekly_events if event.get("kind", "error") != "exposure"]
    rate = len(degradations) / len(exposures) * 100 if exposures else None
    windows = data.get("error_windows", [])
    downward_windows = 0
    if not isinstance(windows, Sequence) or isinstance(windows, (str, bytes)):
        raise ValueError("error_windows must be a list")
    normalized_windows = []
    for window in windows:
        if not isinstance(window, Mapping):
            raise ValueError("error_windows must contain objects")
        start, end = _budget_parse_time(window.get("start")), _budget_parse_time(window.get("end"))
        if start is None or end is None or start >= end or end > instant:
            continue
        value = window.get("value")
        baseline = window.get("baseline")
        if not all(isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(float(item)) for item in (value, baseline)):
            raise ValueError("error window value and baseline must be finite numbers")
        normalized_windows.append((start, end, float(value), float(baseline)))
    normalized_windows.sort(key=lambda row: row[1])
    if len(normalized_windows) >= 2:
        first, second = normalized_windows[-2:]
        if first[1] == second[0] and first[2] < first[3] and second[2] < second[3]:
            downward_windows = 2
    rate_budget = data.get("error_rate_budget_per_100")
    try:
        rate_limit = float(rate_budget) if rate_budget is not None else None
    except (TypeError, ValueError) as exc:
        raise ValueError("error_rate_budget_per_100 must be a non-negative number") from exc
    if rate_limit is not None and (not math.isfinite(rate_limit) or rate_limit < 0):
        raise ValueError("error_rate_budget_per_100 must be a non-negative number")
    rate_exceeded = rate is not None and rate_limit is not None and rate > rate_limit
    error_budget = {
        "deduplicated_errors_7d": len(degradations),
        "errors_by_kind": {key: counts[key] for key in sorted(counts) if key != "exposure"},
        "exposures_7d": len(exposures),
        "per_100_exposures": round(rate, 6) if rate is not None else None,
        "per_100_exposure_budget": rate_limit,
        "budget_exceeded": len(degradations) >= 3 or rate_exceeded,
        "consecutive_downward_windows": downward_windows,
        "repair_triggered": len(degradations) >= 3 or rate_exceeded or downward_windows == 2,
    }
    efficiency = []
    efficiency_inputs = data.get("efficiency", [])
    if not isinstance(efficiency_inputs, Sequence) or isinstance(efficiency_inputs, (str, bytes)):
        raise ValueError("efficiency must be a list")
    for item in efficiency_inputs:
        if not isinstance(item, Mapping):
            raise ValueError("efficiency entries must be objects")
        metric = str(item.get("metric", ""))
        if metric not in {"duration_ms", "tokens"}:
            raise ValueError("efficiency metric must be duration_ms or tokens")
        before, after = item.get("baseline"), item.get("observed")
        if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and float(value) >= 0 for value in (before, after)):
            raise ValueError("efficiency baseline and observed must be finite non-negative numbers")
        delta = float(after) - float(before)
        relative = delta / float(before) if float(before) else (0.0 if delta == 0 else math.inf)
        tolerated = (delta < 300 or relative <= 0.20) if metric == "duration_ms" else relative <= 0.25
        efficiency.append({"metric": metric, "single_event_change": round(relative, 6) if math.isfinite(relative) else None,
                           "absolute_change": round(delta, 6), "unit": "ms" if metric == "duration_ms" else "tokens",
                           "status": "within_tolerance" if tolerated else "degradation"})

    registrations = data.get("registrations", [])
    if not isinstance(registrations, Sequence) or isinstance(registrations, (str, bytes)):
        raise ValueError("registrations must be a list")
    event_path = _path(ledger_path)
    stored_rows = _load_rows(event_path)
    for stored in stored_rows:
        if stored.get("source_event_key"):
            stored["source_event_id"] = stored["source_event_key"]
            stored["_stored_event_key"] = stored["source_event_key"]
            stored["source_event_id"] = stored["source_event_key"]
        else:
            from .outcome_ledger import private_reference
            if stored.get("source_event_id"):
                stored["_stored_event_key"] = private_reference(str(stored["source_event_id"]), path=event_path)
    all_events = _dedupe_events(stored_rows + [dict(row) for row in data.get("history", []) if isinstance(row, Mapping)], now=instant, months=12)
    from .outcome_ledger import private_reference
    known_ids = {str(row.get("_stored_event_key") or private_reference(str(row.get("source_event_id")), path=event_path)) for row in all_events if row.get("source_event_id")}
    incoming = [dict(row) for row in raw_events if isinstance(row, Mapping)]
    fresh_events = []
    for row in incoming:
        event_id = str(row.get("source_event_id") or "")
        event_key = private_reference(event_id, path=event_path) if event_id else ""
        if event_id and event_key not in known_ids:
            fresh_events.append(row)
            known_ids.add(event_key)
    if fresh_events:
        event_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(event_path.parent, 0o700)
        fd = os.open(event_path, os.O_CREAT | os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            locked_rows = _load_rows(event_path)
            locked_ids = {str(row.get("source_event_key")) for row in locked_rows if row.get("source_event_key")}
            fields = ("source_event_id", "metric_version", "cohort", "unit", "anchor_id", "delta", "at", "kind", "matured", "improvement")
            for event in fresh_events:
                event_id = str(event.get("source_event_id") or "")
                event_key = private_reference(event_id, path=event_path) if event_id else ""
                if not event_key or event_key in locked_ids:
                    continue
                clean = {key: event[key] for key in fields if key in event and key != "source_event_id"}
                clean["source_event_key"] = event_key
                encoded = json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
                os.write(fd, encoded)
                locked_ids.add(event_key)
            os.fsync(fd)
        finally:
            os.close(fd)
    all_events.extend(fresh_events)
    budgets = data.get("cumulative_budgets", {})
    if not isinstance(budgets, Mapping):
        raise ValueError("cumulative_budgets must be an object")
    cumulative: list[dict[str, Any]] = []
    flags: list[str] = []
    for raw in registrations:
        if not isinstance(raw, Mapping):
            raise ValueError("registrations must contain objects")
        registration = _validate_registration(raw)
        formula = registration["accumulation_formula"]
        events = _matching(registration, all_events)
        baseline_value = raw.get("initial_baseline")
        if baseline_value is not None and (isinstance(baseline_value, bool) or not isinstance(baseline_value, (int, float)) or not math.isfinite(float(baseline_value))):
            raise ValueError("initial_baseline must be a finite number")
        baseline_available = raw.get("baseline_available", baseline_value is not None)
        if not baseline_available:
            cumulative.append({**registration, "initial_baseline": raw.get("initial_baseline"), "status": "unavailable", "reason": "missing_historical_baseline", "long_term_accumulation": None, "monthly_display": None})
            continue
        twelve_month = []
        display = []
        for event in events:
            at = _budget_parse_time(event.get("at"))
            if at is None:
                continue
            event["_matured_improvement"] = event.get("_matured_improvement") or bool(event.get("matured") is True and event.get("improvement") is True)
            if at >= instant - timedelta(days=365):
                twelve_month.append(event)
            month_start = instant.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            if event.get("anchor_id") == registration["anchor_id"] and month_start <= at <= instant:
                display.append(event)
        offset_cap = float(raw.get("offset_cap", 0) or 0)
        if not math.isfinite(offset_cap) or offset_cap < 0:
            raise ValueError("offset_cap must be a finite non-negative number")
        total, offset = _net_accumulation(twelve_month, registration, offset_cap)
        monthly_total, _ = _net_accumulation(display, registration, offset_cap)
        budget = _budget_for(registration, budgets)
        over = budget is not None and total > budget
        if over:
            flags.append("review_required")
        cumulative.append({
            **registration, "initial_baseline": baseline_value, "status": "available", "long_term_accumulation": round(total, 10),
            "monthly_display": {"anchor_id": registration["anchor_id"], "accumulation": round(monthly_total, 10)},
            "offset_applied": round(offset, 10), "budget": budget, "over_budget": over,
            "pause_same_direction_auto_optimization": over, "event_count_12m": len(twelve_month),
        })
    hard_floor_metrics = {item["metric"] for item in hard_alerts}
    pareto_decisions = []
    exchanges = data.get("pareto_exchanges", [])
    if not isinstance(exchanges, Sequence) or isinstance(exchanges, (str, bytes)):
        raise ValueError("pareto_exchanges must be a list")
    for exchange in exchanges:
        if not isinstance(exchange, Mapping):
            raise ValueError("pareto_exchanges must contain objects")
        metric = str(exchange.get("metric") or "").strip()
        benefit_metric = str(exchange.get("benefit_metric") or "").strip()
        delta = exchange.get("degradation_pp")
        min_gain = exchange.get("min_benefit_gain")
        observed_gain = exchange.get("observed_benefit_gain")
        reason = "accepted"
        accepted = True
        if not metric or not benefit_metric:
            accepted, reason = False, "benefit_and_metric_must_be_declared"
        elif any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in (delta, min_gain, observed_gain)):
            accepted, reason = False, "finite_degradation_and_benefit_gains_required"
        elif float(delta) < 0 or float(delta) > 5:
            accepted, reason = False, "degradation_exceeds_5_percentage_points"
        elif float(min_gain) <= 0 or float(observed_gain) < float(min_gain):
            accepted, reason = False, "declared_minimum_benefit_not_met"
        else:
            direction = str(exchange.get("hard_floor_direction") or "minimum")
            bound = exchange.get("hard_floor")
            projected = exchange.get("projected_value")
            projected_crossing = False
            if bound is not None or projected is not None:
                if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)) for v in (bound, projected)):
                    accepted, reason = False, "finite_hard_floor_and_projected_value_required"
                elif direction == "minimum":
                    projected_crossing = float(projected) < float(bound)
                elif direction == "maximum":
                    projected_crossing = float(projected) > float(bound)
                else:
                    accepted, reason = False, "hard_floor_direction_must_be_minimum_or_maximum"
            if accepted and (exchange.get("crosses_hard_floor") is True or metric in hard_floor_metrics or projected_crossing):
                accepted, reason = False, "hard_floor_crossing_forbidden"
        pareto_decisions.append({"metric": metric or None, "benefit_metric": benefit_metric or None,
                                 "accepted": accepted, "reason": reason})

    return {
        "schema": "skill-retro-budget-eval/v1",
        "as_of": instant.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "hard_floors": {"checks": hard_alerts, "availability": hard_floor_availability, "blocked": bool(hard_alerts)},
        "pareto_exchanges": pareto_decisions,
        "error_budget": error_budget,
        "efficiency_tolerance": {"single_event_changes": efficiency, "duration_relative": 0.20, "duration_absolute_ms": 300, "token_relative": 0.25},
        "cumulative_budgets": cumulative,
        "control_flags": sorted(set(flags)),
        "coverage": {"status": "complete" if registrations or raw_events or inputs else "unavailable", "reason": None if registrations or raw_events or inputs else "no_baseline_data"},
    }


def stable_metric_key(registration: Mapping[str, Any]) -> str:
    """Return a deterministic opaque registration key for private ledger integrations."""
    clean = _validate_registration(registration)
    return hashlib.sha256(json.dumps(clean, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
