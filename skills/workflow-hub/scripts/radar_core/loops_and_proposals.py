"""Read-only evidence probes for self-evolution loops and proposal JSONL."""
from __future__ import annotations
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence
from .sanitize_and_io import (
    file_mtime_utc,
    format_utc_iso,
    is_safe_regular_file,
    parse_any_timestamp_utc,
    sanitize_logical_path,
)
DEFAULT_STALE_AFTER_DAYS = 7
_JOIN_KEYS = ("goal_id", "spec_sha", "pr", "release", "cohort")
_COVERAGE_STATUSES = frozenset({"complete", "partial", "unavailable"})
_DEFAULT_LOOPS: tuple[dict[str, str], ...] = (
    {"id": "l1", "type": "core", "name": "① 演化 Skill 与门禁", "dest": "反哺 Stage 02/03/04"},
    {"id": "l2", "type": "core", "name": "② 演化 Falcon/Raven 快思考", "dest": "反哺 Stage 01/02"},
    {"id": "l3", "type": "core", "name": "③ 演化产品与设计审美库", "dest": "反哺 Stage 01/02/05"},
    {"id": "l4", "type": "core", "name": "④ 演化个人认知与博客", "dest": "反哺 Stage 03/05"},
    {"id": "l5", "type": "backlog", "name": "⑤ 演化 Shared 跨仓组件", "dest": "反哺 Stage 02/03"},
    {"id": "l6", "type": "backlog", "name": "⑥ 演化模型与 M2 路由", "dest": "反哺 Stage 01/03"},
    {"id": "l7", "type": "backlog", "name": "⑦ 真机异常转 QA 探针", "dest": "反哺 Stage 04"},
)
def _nonempty_safe_file(path: Path) -> tuple[Path, datetime] | None:
    if not is_safe_regular_file(path):
        return None
    try:
        with path.open("rb") as handle:
            if not handle.read(1):
                return None
    except OSError:
        return None
    mtime = file_mtime_utc(path)
    return (path, mtime) if mtime is not None else None

def _latest_nonempty_file(paths: Sequence[Path]) -> tuple[Path, datetime] | None:
    candidates: list[tuple[Path, datetime]] = []
    for path in paths:
        if path.is_file():
            candidate = _nonempty_safe_file(path)
            if candidate:
                candidates.append(candidate)
            continue
        if not path.is_dir():
            continue
        try:
            for root, dirs, files in os.walk(path, followlinks=False):
                dirs[:] = [name for name in dirs if name != ".git"]
                for name in files:
                    candidate = _nonempty_safe_file(Path(root) / name)
                    if candidate:
                        candidates.append(candidate)
        except OSError:
            continue
    return max(candidates, key=lambda item: item[1]) if candidates else None

def _normalized_record_coverage(value: Any, *, as_of: datetime | None) -> dict[str, Any]:
    if isinstance(value, Mapping) and str(value.get("status") or "") in _COVERAGE_STATUSES:
        status = str(value["status"])
        raw_as_of = value.get("as_of")
        parsed_as_of = parse_any_timestamp_utc(raw_as_of) or as_of
        reason = str(value.get("reason") or "ok")
        return {
            "status": status,
            "as_of": format_utc_iso(parsed_as_of) if parsed_as_of else None,
            "reason": reason,
        }
    return {
        "status": "complete",
        "as_of": format_utc_iso(as_of) if as_of else None,
        "reason": "ok",
    }

def _record_timestamp(record: Mapping[str, Any]) -> datetime | None:
    values: list[Any] = [record.get(key) for key in ("ts", "as_of", "updated_at", "created_at")]
    coverage = record.get("coverage")
    if isinstance(coverage, Mapping):
        values.append(coverage.get("as_of"))
    parsed = [dt for value in values if (dt := parse_any_timestamp_utc(value)) is not None]
    return max(parsed) if parsed else None

def read_proposals_jsonl(
    path: Path | str,
    *,
    now_dt: datetime | None = None,
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
) -> dict[str, Any]:
    """Read and summarize proposal JSONL without creating or modifying the source."""
    source = Path(path).expanduser()
    effective_now = (
        now_dt.astimezone(timezone.utc).replace(microsecond=0)
        if now_dt is not None and now_dt.tzinfo is not None
        else (now_dt.replace(tzinfo=timezone.utc, microsecond=0) if now_dt is not None
              else datetime.now(timezone.utc).replace(microsecond=0))
    )
    missing = {
        "records": [], "record_count": 0, "malformed_lines": 0,
        "join_keys_present": {key: 0 for key in _JOIN_KEYS},
        "coverage": {"status": "unavailable", "as_of": None, "reason": "missing_evidence"},
    }
    if not is_safe_regular_file(source):
        return missing
    records: list[dict[str, Any]] = []
    record_timestamps: list[datetime] = []
    malformed = 0
    try:
        with source.open("r", encoding="utf-8", errors="strict") as handle:
            for raw_line in handle:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    value = json.loads(line)
                except (json.JSONDecodeError, UnicodeError):
                    malformed += 1
                    continue
                if not isinstance(value, Mapping):
                    malformed += 1
                    continue
                timestamp = _record_timestamp(value)
                if timestamp:
                    record_timestamps.append(timestamp)
                records.append({
                    **{key: value.get(key) for key in _JOIN_KEYS},
                    "coverage": _normalized_record_coverage(value.get("coverage"), as_of=timestamp),
                })
    except (OSError, UnicodeError):
        return missing
    if not records:
        return missing

    as_of_dt = max(record_timestamps) if record_timestamps else file_mtime_utc(source)
    statuses = [str(record["coverage"]["status"]) for record in records]
    stale = bool(as_of_dt and (effective_now - as_of_dt).total_seconds() > stale_after_days * 86400)
    if stale:
        status, reason = "unavailable", "stale_evidence"
    elif statuses and all(value == "unavailable" for value in statuses):
        status, reason = "unavailable", "record_coverage_unavailable"
    elif malformed or any(value in {"partial", "unavailable"} for value in statuses):
        status, reason = "partial", (f"malformed_lines:{malformed}" if malformed else "partial_records")
    else:
        status, reason = "complete", "ok"
    return {
        "records": records,
        "record_count": len(records),
        "malformed_lines": malformed,
        "join_keys_present": {
            key: sum(1 for record in records if record.get(key) is not None) for key in _JOIN_KEYS
        },
        "coverage": {
            "status": status,
            "as_of": format_utc_iso(as_of_dt) if as_of_dt else None,
            "reason": reason,
        },
    }

def _loop_status(
    *, evidence: tuple[Path, datetime] | None, now_dt: datetime, home_dir: Path,
    stale_after_days: int,
) -> dict[str, Any]:
    if evidence is None:
        return {"status": "unavailable", "as_of": None, "reason": "missing_evidence"}
    path, as_of_dt = evidence
    stale = (now_dt - as_of_dt).total_seconds() > stale_after_days * 86400
    return {
        "status": "unavailable" if stale else "active",
        "as_of": format_utc_iso(as_of_dt),
        "reason": "stale_evidence" if stale else "ok",
        "evidence_source": sanitize_logical_path(path, home_dir=home_dir),
    }

def _probe_self_evolution_loops(
    howto_mod: Any,
    *,
    home_dir: Path | None = None,
    dev_root: Path | None = None,
    now_dt: datetime | None = None,
    profile: str = "personal",
    stale_after_days: int = DEFAULT_STALE_AFTER_DAYS,
) -> list[dict[str, Any]]:
    """Probe loop watermarks without creating, changing, or trusting static status strings."""
    effective_home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    effective_dev = Path(dev_root).expanduser() if dev_root is not None else effective_home / "Development"
    effective_now = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    raw_loops: Sequence[Mapping[str, Any]] = getattr(howto_mod, "SELF_EVOLUTION_LOOPS", ()) if howto_mod else ()
    metadata = {str(item.get("id") or ""): item for item in raw_loops if isinstance(item, Mapping)}
    evidence_candidates = {
        "l1": (
            effective_home / ".local/state/skill-contract/evolution-queue.json",
            effective_home / ".local/state/skill-retro",
            effective_home / ".skillopt-sleep",
        ),
        "l2": (
            effective_home / ".local/share/falcon/falcon.sqlite",
            effective_home / ".cache/magpie/models/raven-decide.json",
        ),
        "l4": (
            effective_home / ".agents/vault/knowledge",
            effective_dev / "Personal",
            effective_home / ".local/state/story-craft/candidates.jsonl",
        ),
    }
    proposals_path = effective_dev / "AIDash/aidata/L5_apps/digest/state/proposals.jsonl"
    loops: list[dict[str, Any]] = []
    for fallback in _DEFAULT_LOOPS:
        lid = fallback["id"]
        raw = metadata.get(lid, fallback)
        entry: dict[str, Any] = {
            "loop_id": lid,
            "name": str(raw.get("name") or fallback["name"]),
            "tier": "backlog" if fallback["type"] == "backlog" else "core",
            "status": "backlog",
            "as_of": None,
            "reason": "backlog",
            "backlog_issue": "TIA-1174" if fallback["type"] == "backlog" else None,
            "destination": str(raw.get("dest") or fallback["dest"]),
        }
        if entry["tier"] == "backlog":
            loops.append(entry)
            continue
        if lid == "l4" and profile == "work":
            entry.update(status="unavailable", reason="excluded_by_profile")
        elif lid == "l3":
            proposals = read_proposals_jsonl(
                proposals_path, now_dt=effective_now, stale_after_days=stale_after_days
            )
            coverage = proposals["coverage"]
            entry.update(
                status="active" if coverage["reason"] not in {"missing_evidence", "stale_evidence", "record_coverage_unavailable"} else "unavailable",
                as_of=coverage["as_of"],
                reason=coverage["reason"],
                evidence_source=sanitize_logical_path(proposals_path, home_dir=effective_home),
                proposals_summary={
                    "record_count": proposals["record_count"],
                    "malformed_lines": proposals["malformed_lines"],
                    "join_keys_present": proposals["join_keys_present"],
                    "coverage": coverage,
                },
            )
        else:
            evidence = _latest_nonempty_file(evidence_candidates[lid])
            entry.update(_loop_status(
                evidence=evidence, now_dt=effective_now, home_dir=effective_home,
                stale_after_days=stale_after_days,
            ))
        loops.append(entry)
    return loops
