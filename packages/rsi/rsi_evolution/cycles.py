"""Cycle policy and sanitized source-coverage diagnostics for RSI runs."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


_CYCLES = {
    "fast-heal": {
        "owner_cycle": "fast_heal",
        "cadence": "2h",
        "responsibility": "Incremental high-signal screening and confirmed local triage.",
        "handoff_target": "daily",
        "artifact": "l1-fast-heal-screen",
        "outputs": (
            "sanitized_event_basis",
            "occurrence_counts",
            "evidence_quality",
            "coverage_gaps",
        ),
    },
    "daily": {
        "owner_cycle": "daily",
        "cadence": "daily",
        "responsibility": "Cross-event causal reconstruction, evidence completion, and due verification.",
        "handoff_target": "weekly",
        "artifact": "l2-daily-causal-review",
        "outputs": (
            "causal_reconstruction",
            "pending_handoff_review",
            "semantic_discovery",
            "outcome_verification",
        ),
    },
    "weekly": {
        "owner_cycle": "weekly",
        "cadence": "weekly",
        "responsibility": "Recurring-incident trends, SkillOpt mining, and benchmark comparisons.",
        "handoff_target": "monthly",
        "artifact": "l3-weekly-pattern-audit",
        "outputs": (
            "recurrence_clusters",
            "historical_trends",
            "rule_slimming_recommendations",
            "benchmark_comparison",
        ),
    },
    "monthly": {
        "owner_cycle": "monthly",
        "cadence": "monthly",
        "responsibility": "Package lifecycle net benefit and RSI false-positive/negative audit for the Owner.",
        "handoff_target": "owner_decision",
        "artifact": "l4-monthly-lifecycle-audit",
        "outputs": (
            "package_lifecycle_recommendations",
            "version_net_benefit",
            "rsi_quality_cost_audit",
            "owner_decisions",
        ),
    },
}

_SOURCE_GUIDANCE = {
    "handoff": (
        "Connect a local sanitized handoff adapter and report only event IDs, "
        "cycle ownership, timestamps, and outcome states."
    ),
    "ci": (
        "Connect a local CI summary adapter that emits sanitized run IDs, "
        "workflow state, failure category, and coverage timestamps."
    ),
}


def classify_source_status(
    *,
    configured: bool,
    coverage: str | None = None,
    busy: bool = False,
    error: bool = False,
) -> str:
    """Map observed local adapter state to one of the five public status codes."""
    if error:
        return "failed"
    if busy:
        return "busy_lock"
    if not configured:
        return "not_configured"
    if coverage in {"stale", "partial", "missing", "unavailable", "disabled"}:
        return "missing_coverage"
    return "idle"


def source_coverage_diagnostics(
    coverage: Mapping[str, Mapping[str, Any]],
    configured_sources: Mapping[str, Mapping[str, Any]],
    *,
    busy_sources: Sequence[str] = (),
    failed_sources: Sequence[str] = (),
) -> dict[str, Any]:
    """Return sanitized statuses for configured collectors and expected local feeds."""
    diagnostics: dict[str, Any] = {}
    attention = False
    names = set(coverage) | set(configured_sources) | set(_SOURCE_GUIDANCE)
    for source in sorted(names):
        config = configured_sources.get(source, {})
        observed = coverage.get(source, {})
        configured = (
            bool(config.get("enabled"))
            if source in configured_sources
            else False
        )
        status = classify_source_status(
            configured=configured,
            coverage=str(observed.get("status", "")) or None,
            busy=source in busy_sources,
            error=source in failed_sources or bool(observed.get("errors")),
        )
        item: dict[str, Any] = {
            "status": status,
            "configured": configured,
            "new_records": int(observed.get("new_records", 0) or 0),
        }
        if status == "missing_coverage":
            item["reason"] = "source_coverage_stale_or_partial"
            attention = True
        elif status == "failed":
            item["reason"] = "source_adapter_failed"
            attention = True
        elif status == "not_configured":
            item["reason"] = "source_not_connected"
            if source in _SOURCE_GUIDANCE:
                item["ingestion_guidance"] = _SOURCE_GUIDANCE[source]
        diagnostics[source] = item
    return {"sources": diagnostics, "coverage_attention": attention}


def build_cycle_plan(
    mode: str,
    *,
    host_role: str = "primary",
    candidate_count: int = 0,
    pending_handoffs: int = 0,
    due_verifications: int = 0,
    due_grey_zone_items: int = 0,
    audit_due: bool = False,
    coverage_gaps: int = 0,
    deduplicated_event_count: int | None = None,
) -> dict[str, Any]:
    """Describe one cycle's own work without duplicating fixes across cycles."""
    if mode not in _CYCLES:
        raise ValueError("unsupported cycle")
    if host_role not in {"primary", "auxiliary"}:
        raise ValueError("unsupported host role")
    values = (
        candidate_count,
        pending_handoffs,
        due_verifications,
        due_grey_zone_items,
        coverage_gaps,
    )
    if any(type(value) is not int or value < 0 for value in values):
        raise ValueError("cycle counts must be non-negative integers")
    if type(audit_due) is not bool:
        raise TypeError("audit_due must be a bool")

    cycle = _CYCLES[mode]
    owner_gate = mode == "monthly"
    if owner_gate and host_role != "primary":
        return {
            **cycle,
            "status": "not_owner_host",
            "owner_gate": True,
            "candidate_count": 0,
            "fix_count": 0,
            "deduplicated_event_count": 0,
            "recommended_action": "skip_idle",
        }

    unique_events = (
        candidate_count
        if deduplicated_event_count is None
        else min(candidate_count, deduplicated_event_count)
    )
    fix_count = min(candidate_count, unique_events)
    cycle_work = (
        candidate_count > 0
        or pending_handoffs > 0
        or due_verifications > 0
        or due_grey_zone_items > 0
        or audit_due
    )
    return {
        **cycle,
        "status": "ready" if cycle_work else "idle",
        "owner_gate": owner_gate,
        "candidate_count": candidate_count,
        "pending_handoffs": pending_handoffs,
        "due_verifications": due_verifications,
        "due_grey_zone_items": due_grey_zone_items,
        "coverage_gaps": coverage_gaps,
        "deduplicated_event_count": unique_events,
        "fix_count": fix_count,
        "recommended_action": (
            "wake_agent" if cycle_work
            else "coverage_attention" if coverage_gaps
            else "skip_idle"
        ),
    }


__all__ = [
    "build_cycle_plan",
    "classify_source_status",
    "source_coverage_diagnostics",
]
