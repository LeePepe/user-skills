"""Deterministic runtime telemetry helpers for queue execution and RSI evidence."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence


CHECKPOINTS: tuple[int, ...] = (50, 70, 85, 95)
EvidenceMode = Literal["host_measured", "simulated", "unavailable"]
EVIDENCE_MODES: tuple[EvidenceMode, ...] = ("host_measured", "simulated", "unavailable")
_EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_HOME_RE = re.compile(r"(?:/Users|/home)/[^/\s]+")
_SECRET_RE = re.compile(
    r"(?i)(?:ghp_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+|"
    r"(?:api[_-]?key|token|password|secret)\s*[:=]\s*['\"]?[^'\"\s,;]+)"
)
_SENSITIVE_KEYS = re.compile(r"(?i)(token|secret|password|api[_-]?key|credential|email|path)")


def redact(value: Any) -> Any:
    """Return a JSON-compatible redacted copy without changing the input."""
    if isinstance(value, Mapping):
        return {
            str(key): "[REDACTED]" if _SENSITIVE_KEYS.search(str(key)) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        value = _HOME_RE.sub("~", value)
        value = _SECRET_RE.sub("[REDACTED]", value)
        return _EMAIL_RE.sub("[REDACTED_EMAIL]", value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def _record_key(record: Mapping[str, Any]) -> str:
    explicit = str(record.get("event_id") or record.get("dedup_key") or "").strip()
    if explicit:
        return explicit
    payload = json.dumps(redact(record), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_run_metrics(
    records: Mapping[str, Any] | Iterable[Mapping[str, Any]] | None,
) -> list[Mapping[str, Any]]:
    """Preserve legacy single-record metrics and modern record sequences."""
    if records is None:
        return []
    if isinstance(records, Mapping):
        return [records]
    if isinstance(records, (str, bytes)):
        raise ValueError("run metrics must be an object or record sequence")
    return [record for record in records if isinstance(record, Mapping)]


def deduplicate_records(
    records: Mapping[str, Any] | Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Redact and retain the first occurrence of each stable event key."""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in normalize_run_metrics(records):
        record = redact(raw)
        assert isinstance(record, dict)
        key = _record_key(record)
        if key in seen:
            continue
        seen.add(key)
        result.append(record)
    return result


@dataclass
class BudgetCheckpointTracker:
    """Emit each budget checkpoint once, using observed progress only."""

    max_seconds: int | None = None
    max_tokens: int | None = None
    checkpoints: tuple[int, ...] = CHECKPOINTS
    _emitted: set[int] = field(default_factory=set, init=False)

    def observe(
        self,
        *,
        elapsed_seconds: int | float | None = None,
        consumed_tokens: int | None = None,
        progress_pct: int | float | None = None,
        phase: str = "",
    ) -> list[dict[str, Any]]:
        candidates: list[float] = []
        if elapsed_seconds is not None and self.max_seconds and self.max_seconds > 0:
            candidates.append(float(elapsed_seconds) / self.max_seconds * 100)
        if consumed_tokens is not None and self.max_tokens and self.max_tokens > 0:
            candidates.append(float(consumed_tokens) / self.max_tokens * 100)
        if progress_pct is not None:
            candidates.append(float(progress_pct))
        if not candidates:
            return []
        progress = max(0.0, min(100.0, max(candidates)))
        emitted: list[dict[str, Any]] = []
        for checkpoint in self.checkpoints:
            if checkpoint in self._emitted or progress < checkpoint:
                continue
            self._emitted.add(checkpoint)
            emitted.append(
                {
                    "event": "budget_checkpoint",
                    "event_id": f"budget-checkpoint-{checkpoint}",
                    "checkpoint_pct": checkpoint,
                    "observed_progress_pct": round(progress, 2),
                    "phase": str(phase or ""),
                }
            )
        return emitted


def summarize_run_metrics(
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Produce bounded, idempotent execution evidence for queue and RSI consumers."""
    normalized = deduplicate_records(records)
    summary: dict[str, Any] = {
        "records": normalized,
        "record_count": len(normalized),
        "timeouts": 0,
        "requeues": 0,
        "retries": 0,
        "recoveries": 0,
        "over_split_signals": 0,
    }
    for record in normalized:
        event = str(record.get("event") or record.get("kind") or "").lower()
        if "timeout" in event:
            summary["timeouts"] += 1
        if "requeue" in event:
            summary["requeues"] += 1
        if "retry" in event:
            summary["retries"] += 1
        if "recover" in event:
            summary["recoveries"] += 1
        if "over_split" in event or "oversplit" in event:
            summary["over_split_signals"] += 1
    return summary


def classify_batch(
    candidates: Sequence[Mapping[str, Any]],
    *,
    enabled: bool = False,
    jev_batch: Callable[[Sequence[Mapping[str, Any]]], Any] | None = None,
    fallback: Callable[[Sequence[Mapping[str, Any]]], Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Use one optional JEV batch call and fall back on unavailable/uncertain output."""
    safe_candidates = [redact(item) for item in candidates if isinstance(item, Mapping)]
    safe_candidates = [item for item in safe_candidates if isinstance(item, dict)]

    def fallback_result(reason: str) -> dict[str, Any]:
        values = list(fallback(safe_candidates) if fallback is not None else safe_candidates)
        return {"source": "fallback", "reason": reason, "classifications": deduplicate_records(values)}

    if not enabled:
        return fallback_result("disabled")
    if jev_batch is None:
        return fallback_result("unavailable")
    try:
        raw = jev_batch(safe_candidates)
        if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
            return fallback_result("invalid_response")
        result = [item for item in raw if isinstance(item, Mapping)]
        if len(result) != len(safe_candidates) or any(
            not str(item.get("label") or item.get("classification") or "").strip()
            or bool(item.get("uncertain"))
            or str(item.get("label") or item.get("classification") or "").casefold()
            in {"grey_zone", "incomplete_evidence", "uncertain"}
            for item in result
        ):
            return fallback_result("uncertain")
        return {"source": "jev", "reason": "accepted", "classifications": deduplicate_records(result)}
    except (OSError, TimeoutError, ValueError, TypeError, RuntimeError):
        return fallback_result("unavailable")


def runtime_evidence(
    task_id: str,
    records: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    status: str | None = None,
    observed_at: str | None = None,
    evidence_mode: EvidenceMode = "unavailable",
) -> dict[str, Any]:
    """Build a redacted RSI-compatible evidence bundle for one queue task."""
    if not str(task_id).strip():
        raise ValueError("task_id must be non-empty")
    if evidence_mode not in EVIDENCE_MODES:
        raise ValueError(f"invalid evidence_mode: {evidence_mode!r}; expected {EVIDENCE_MODES}")
    summary = summarize_run_metrics(records)
    return {
        "schema": "runtime-telemetry/v1",
        "task_id": str(task_id),
        "status": str(status or ""),
        "evidence_mode": evidence_mode,
        "observed_at": observed_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {key: value for key, value in summary.items() if key != "records"},
        "records": summary["records"],
    }


__all__ = [
    "CHECKPOINTS",
    "EVIDENCE_MODES",
    "EvidenceMode",
    "BudgetCheckpointTracker",
    "classify_batch",
    "deduplicate_records",
    "normalize_run_metrics",
    "redact",
    "runtime_evidence",
    "summarize_run_metrics",
]
