"""Pure aggregation of sanitized ledger, CI and review event sequences."""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import re
from typing import Any, Iterable

from .base import parse_timestamp_utc_ms, utc_ms_to_cst_date


def integer(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(str(value))
    except (ValueError, TypeError, OverflowError):
        return default


def flag(value: object) -> bool:
    return value is True or (isinstance(value, (str, int)) and str(value).lower() in {"true", "1", "yes"})


def event_timestamp(row: dict[str, Any], fallback: int = 0) -> int:
    try:
        value = parse_timestamp_utc_ms(
            row.get("occurred_at_utc_ms") or row.get("timestamp") or row.get("occurred_at"),
            fallback_utc_ms=fallback,
        )
        utc_ms_to_cst_date(value)
        return value
    except (ValueError, TypeError, OverflowError, OSError):
        return fallback


def parse_ledger_metadata(lines: Iterable[str], *, fallback_goal_id: str | None = None) -> dict[str, Any]:
    """Extract structured ledger header attribution without interpreting prose."""
    goal_id = contract_raw = baseline_sha = spec_sha = None
    in_header = True
    sha = r"[0-9a-fA-F]{7,40}"
    punctuation = "'\".,;:()``"
    sentinels = {"unknown", "none", "null", "n/a", "-", ""}
    for raw in lines:
        line = str(raw).rstrip("\r\n")
        if re.match(r"^\s*##\s+", line, re.IGNORECASE):
            in_header = False
            continue
        if in_header:
            goal = re.match(r"^\s*#\s*Goal\s*:\s*(.*?)\s*$", line, re.IGNORECASE)
            if goal:
                goal_id = goal.group(1).strip() or goal_id
            contract = re.search(
                r"(?:合同版本|contract)\s*:\s*[`'\"]?([^\s·|`'\"]+)",
                line,
                re.IGNORECASE,
            )
            if contract:
                value = contract.group(1).strip(punctuation)
                contract_raw = value or contract_raw
            base = re.search(
                r"(?:Baseline|基线)\s*:[^·|]*?\b(%s)\b" % sha,
                line,
                re.IGNORECASE,
            )
            if base:
                baseline_sha = base.group(1).lower()
        if not in_header and not re.search(r"\bEVT=", line, re.IGNORECASE):
            continue
        event_line = line.split("| note=", 1)[0]
        for key, value in re.findall(
            r"\b(spec_sha|contract|model)=([^\s|]+)", event_line, re.IGNORECASE
        ):
            value = value.strip(punctuation)
            if key.lower() == "spec_sha" and re.fullmatch(r"[0-9a-fA-F]{64}", value):
                spec_sha = value.lower()
            elif key.lower() == "contract" and not contract_raw:
                contract_raw = value
    goal_id = goal_id or fallback_goal_id or "unknown"
    skill_slug = None
    skill_version = "unknown"
    if contract_raw:
        raw = contract_raw.strip(punctuation)
        match = re.match(
            r"(?:skills/)?([^@/]+)(?:/SKILL\.md)?(?:@(.+))?$", raw, re.IGNORECASE
        )
        if match:
            skill_slug = match.group(1) or None
            skill_version = (match.group(2) or "unknown").strip(punctuation)
    if skill_slug and skill_slug.lower() in sentinels:
        skill_slug = None
        skill_version = "unknown"
    exact = bool(re.fullmatch(
        r"(?:[0-9a-fA-F]{7,40}|v?\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?)",
        skill_version,
    ))
    return {
        "goal_id": goal_id,
        "contract_raw": contract_raw,
        "skill_slug": skill_slug,
        "skill_version": skill_version,
        "skill_version_exact": exact,
        "baseline_sha": baseline_sha,
        "spec_sha": spec_sha,
    }

def parse_ledger_line(text: str) -> dict[str, Any] | None:
    """Read only key=value facts; never turn free-form prose into observations."""
    if not re.search(r"\bEVT=", text, re.IGNORECASE):
        return None
    obj: dict[str, Any] = {}
    for key, raw in re.findall(r"""\b([A-Za-z_]\w*)=("[^"]*"|'[^']*'|[^\s|]+)""", text):
        key = key.lower()
        if key in obj:
            return None
        try:
            obj[key] = json.loads(raw)
        except ValueError:
            obj[key] = raw.strip("'\"")
    obj["event"] = obj.pop("evt", "")
    for alias, canonical in {
        "goal": "goal_id", "task": "task_id", "pr": "pr_id", "head": "head_sha",
        "auth": "authorization_id", "authorization": "authorization_id", "rule": "rule_id",
        "ts": "timestamp", "time": "timestamp",
    }.items():
        if alias in obj:
            if canonical in obj and obj[canonical] != obj[alias]:
                return None
            obj[canonical] = obj.pop(alias)
    if "timestamp" not in obj:
        timestamp = re.search(r"\b\d{4}-\d{2}-\d{2}T[\d:.]+(?:Z|[+-]\d{2}:\d{2})", text)
        if timestamp:
            obj["timestamp"] = timestamp.group()
    if "event_id" not in obj:
        event_id = re.search(r"\bE\d+\b", text)
        if event_id:
            obj["event_id"] = event_id.group()
    return obj


def workflow_identity(obj: dict[str, Any], anomaly: str) -> str:
    identity = [
        str(obj.get("channel_name") or "other"), anomaly,
        *(str(obj.get(key) or "") for key in (
            "goal_id", "task_id", "pr_id", "head_sha", "authorization_id", "rule_id",
        )),
    ]
    return "infoflow-" + hashlib.sha256(
        json.dumps(identity, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()[:32]


def aggregate_workflow_events(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rebuild state in event-time order; delivery order and duplicate appends are irrelevant."""
    unique: dict[str, dict[str, Any]] = {}
    for row in records:
        raw_id = row.get("event_id") or row.get("id")
        domain = [row.get(k) for k in (
            "privacy_tier", "scope_id", "channel_name", "goal_id", "task_id",
            "pr_id", "head_sha", "authorization_id", "rule_id",
        )]
        body = raw_id if raw_id else {
            k: v for k, v in row.items()
            if not k.startswith("_") and k not in {"ingested_at", "ingested_at_utc_ms", "ts_ms"}
        }
        key = json.dumps([domain, body], sort_keys=True, default=str)
        unique.setdefault(key, row)
    ordered = sorted(
        unique.values(),
        key=lambda row: (
            event_timestamp(row),
            integer(row.get("_start")),
        ),
    )
    groups: dict[tuple[str, ...], dict[str, Any]] = {}
    goals: dict[tuple[str, ...], str] = {}
    epochs: dict[tuple[str, ...], int] = defaultdict(int)
    limits: dict[tuple[str, ...], int] = {}
    incidents: dict[str, dict[str, Any]] = {}

    def emit(row: dict[str, Any], anomaly: str) -> None:
        result = dict(row, anomaly_kind=anomaly)
        result["flow_event_natural_id"] = workflow_identity(result, anomaly)
        incidents.setdefault(result["flow_event_natural_id"], result)

    for row in ordered:
        event = str(row.get("event") or row.get("status") or "").upper()
        domain = tuple(str(row.get(k) or "") for k in ("privacy_tier", "scope_id", "channel_name", "goal_id"))
        authorization = domain + (str(row.get("authorization_id") or ""),)
        if event in {"GO_RECORDED", "OWNER_GO", "AUTHORIZED"}:
            epochs[authorization] += 1
            limits[authorization] = integer(row.get("authorization_limit"), 1)
            continue
        # A new explicit GO with the same authorization label is a new round too.
        scoped = dict(row)
        if epochs[authorization] > 1:
            scoped["authorization_id"] = f"{row.get('authorization_id') or 'owner-go'}:go-{epochs[authorization]}"
        elif epochs[authorization] and not row.get("authorization_id"):
            scoped["authorization_id"] = f"owner-go-{epochs[authorization]}"
        key = domain + tuple(str(scoped.get(k) or "") for k in (
            "task_id", "pr_id", "head_sha", "authorization_id", "rule_id", "issue_id",
        ))
        state = groups.setdefault(key, {
            "conclusions": 0, "fails": 0, "invalid_returns": 0,
            "ci_failures": 0, "reviews": 0, "fallbacks": 0,
        })
        if event == "GOAL_DONE":
            goals[domain] = "done"
        elif event in {"DISPATCHED", "GOAL_REOPENED", "REOPENED"} and goals.get(domain) == "done":
            goals[domain] = "reopened"
        elif event == "TASK_BLOCKED" and goals.get(domain) == "reopened":
            emit(scoped, "goal_reopen_after_done")
        elif event in {"RESOLVED", "GOAL_RESOLVED"}:
            goals.pop(domain, None)
            state["fails"] = state["invalid_returns"] = 0
        if (event in {"SIMPLE_REQUEST", "REQUEST"} or row.get("mode") == "simple_request") and (
            flag(row.get("intent_truncated"))
            or integer(row.get("required_intent_count")) > integer(row.get("extracted_intent_count"))
        ):
            emit(scoped, "simple_request_missing_intent")
        is_review = event in {
            "REVIEW_CONCLUSION", "REVIEW_COMPLETED", "REVIEW_FAIL", "REVIEW_FAILED",
            "REVIEW_PASS", "REVIEW_FALLBACK", "FULL_REVIEW_FALLBACK",
        }
        if is_review:
            probe = str(row.get("kind") or "").lower() == "probe"
            if not probe:
                state["conclusions"] += 1
            limit = integer(row.get("authorization_limit")) or limits.get(authorization, 0)
            if limit > 0 and state["conclusions"] > limit:
                emit(scoped, "authorization_overrun")
            state["reviews"] += 1
            state["fallbacks"] += int(
                str(row.get("mode") or "").lower() == "fallback"
                or event in {"REVIEW_FALLBACK", "FULL_REVIEW_FALLBACK"}
            )
            if state["fallbacks"] >= 3 and state["fallbacks"] / state["reviews"] >= 0.7:
                emit(scoped, "full_review_fallback")
        if event in {"REVIEW_FAIL", "REVIEW_FAILED"}:
            state["fails"] += 1
            state["invalid_returns"] += int(
                str(row.get("kind") or "").lower() == "probe"
                or ("p0_p1" in row and not flag(row["p0_p1"]))
            )
            if state["fails"] >= 20 or (state["fails"] >= 3 and state["invalid_returns"]):
                emit(scoped, "review_fail_storm")
        elif event in {"REVIEW_PASS", "REVIEW_COMPLETED", "RESOLVED"}:
            state["fails"] = state["invalid_returns"] = 0
        conclusion = str(row.get("conclusion") or "").lower()
        if conclusion or event == "STARTUP_FAILURE":
            failed = (conclusion == "startup_failure" or event == "STARTUP_FAILURE") and integer(row.get("jobs"), -1) == 0
            state["ci_failures"] = state["ci_failures"] + 1 if failed else 0
            if state["ci_failures"] >= 2:
                emit(scoped, "ci_startup_failure")
    return list(incidents.values())
