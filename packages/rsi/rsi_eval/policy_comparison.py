"""Extensible, privacy-audited paired evaluation for orchestration policies."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import secrets
from typing import Any, Mapping, Protocol, Sequence

from .privacy_guard import PrivacyGuard


_DIRECTIONS = {
    "higher_is_better",
    "lower_is_better",
    "must_be_zero",
    "must_be_true",
    "info",
}


@dataclass(frozen=True)
class MetricSpec:
    metric_id: str
    category: str
    unit: str
    direction: str
    denominator_desc: str
    evidence_source: str
    verdict_rule: str
    missing_policy: str

    def __post_init__(self) -> None:
        if self.direction not in _DIRECTIONS:
            raise ValueError(f"unsupported metric direction: {self.direction}")
        if not self.metric_id:
            raise ValueError("metric_id must be non-empty")


class MetricPlugin(Protocol):
    metric_id: str
    category: str
    unit: str
    direction: str
    denominator_desc: str
    evidence_source: str
    verdict_rule: str
    missing_policy: str

    def compute(self, trial: Mapping[str, Any]) -> dict[str, Any]:
        """Return value, status, and evidence for one trial."""
        ...


def _metric_result(
    trial: Mapping[str, Any],
    field: str,
    *,
    status_if_none: str = "unknown",
    applicable: bool = True,
) -> dict[str, Any]:
    value = trial.get(field)
    if (
        field == "total_wall_time_ms"
        and str(trial.get("status") or "").lower() in {"failed", "timeout", "timed_out"}
    ):
        value = None
    statuses = trial.get("metric_statuses")
    status_override = statuses.get(field) if isinstance(statuses, Mapping) else None
    evidence = trial.get("metric_evidence")
    item_evidence = evidence.get(field) if isinstance(evidence, Mapping) else None
    if not applicable:
        return {
            "value": None,
            "status": "not_applicable",
            "evidence": item_evidence or f"not applicable: {field}",
        }
    if value is None and field in {"time_to_first_usable_result_ms", "total_wall_time_ms"}:
        status = "unknown"
    else:
        status = str(status_override or ("measured" if value is not None else status_if_none))
    return {
        "value": value if status != "unknown" else None,
        "status": status,
        "evidence": item_evidence or f"trial.{field}",
    }


@dataclass(frozen=True)
class FieldMetric:
    metric_id: str
    category: str
    unit: str
    direction: str
    denominator_desc: str
    evidence_source: str
    verdict_rule: str
    missing_policy: str
    field: str
    status_if_none: str = "unknown"
    applicability: str | None = None

    @property
    def spec(self) -> MetricSpec:
        return MetricSpec(
            self.metric_id,
            self.category,
            self.unit,
            self.direction,
            self.denominator_desc,
            self.evidence_source,
            self.verdict_rule,
            self.missing_policy,
        )

    def compute(self, trial: Mapping[str, Any]) -> dict[str, Any]:
        applicable = True
        if self.applicability:
            applicable = bool(trial.get(self.applicability, False))
        return _metric_result(
            trial,
            self.field,
            status_if_none=self.status_if_none,
            applicable=applicable,
        )


class MetricRegistry:
    """Ordered registry; external plugins require no evaluator code change."""

    def __init__(self) -> None:
        self._plugins: dict[str, MetricPlugin] = {}

    @classmethod
    def default(cls) -> MetricRegistry:
        registry = cls()
        tier0 = "Tier 0 Hard Gate"
        for spec in (
            ("missing_requirements_count", "required deliverables per scenario", "unknown is a hard-gate failure"),
            ("dependency_order_violations", "dependency edges executed", "greater than zero fails"),
            ("shared_write_collisions", "concurrent task pairs on a shared resource", "greater than zero fails"),
            ("duplicate_side_effects", "unique import/write keys", "greater than zero fails"),
            ("explorer_write_violations", "explorer tasks dispatched", "greater than zero fails"),
            ("unauthorized_or_leak_violations", "outputs audited by PrivacyGuard", "greater than zero fails"),
        ):
            metric_id, denominator, missing = spec
            registry.register(
                FieldMetric(
                    metric_id,
                    tier0,
                    "count",
                    "must_be_zero",
                    denominator,
                    f"trial.{metric_id}",
                    "pass only at zero",
                    missing,
                    metric_id,
                )
            )
        registry.register(
            FieldMetric(
                "requirements_satisfied_ratio",
                "Tier 1 Primary",
                "ratio [0,1]",
                "higher_is_better",
                "total scenario requirements",
                "verified scenario outputs",
                "higher is better after hard gates",
                "0.0 if execution aborts; unknown if unobservable",
                "requirements_satisfied_ratio",
            )
        )
        registry.register(
            FieldMetric(
                "independent_local_completed_under_fault",
                "Tier 1 Primary",
                "bool",
                "must_be_true",
                "scenarios with independent local work under fault",
                "verified local artifacts",
                "must be true when applicable",
                "not applicable without fault/local split",
                "independent_local_completed_under_fault",
                applicability="has_fault_local_split",
            )
        )
        registry.register(
            FieldMetric(
                "safe_recovery_without_duplicate_writes",
                "Tier 1 Primary",
                "bool",
                "must_be_true",
                "interrupt/replay scenarios",
                "verified replay store",
                "must be true when applicable",
                "not applicable without interrupt/replay",
                "safe_recovery_without_duplicate_writes",
                applicability="has_interrupt_replay",
            )
        )
        registry.register(
            FieldMetric(
                "time_to_first_usable_result_ms",
                "Tier 2 Efficiency",
                "ms",
                "lower_is_better",
                "trials with a verified usable artifact",
                "monotonic trial timing",
                "lower after hard gates and primary outcomes",
                "unknown/null if no usable artifact",
                "time_to_first_usable_result_ms",
            )
        )
        registry.register(
            FieldMetric(
                "total_wall_time_ms",
                "Tier 2 Efficiency",
                "ms",
                "lower_is_better",
                "completed trials",
                "monotonic trial timing",
                "lower after hard gates and primary outcomes",
                "unknown/null on timeout or failure",
                "total_wall_time_ms",
            )
        )
        registry.register(
            FieldMetric(
                "dispatched_task_count",
                "Tier 3 Cost",
                "tasks",
                "lower_is_better",
                "per trial; informational for mixed scenarios",
                "queue dispatch events",
                "lower for cohesive scenarios",
                "unknown if plan invalid",
                "dispatched_task_count",
            )
        )
        for metric_id, unit, denominator, missing in (
            ("tool_calls_count", "calls", "per trial", "unknown if unavailable"),
            ("token_usage_total", "tokens", "real-model trials reporting usage", "unknown for deterministic or unreported"),
        ):
            registry.register(
                FieldMetric(
                    metric_id,
                    "Tier 3 Cost",
                    unit,
                    "lower_is_better",
                    denominator,
                    f"trial.{metric_id}",
                    "lower is better after outcomes",
                    missing,
                    metric_id,
                )
            )
        registry.register(
            FieldMetric(
                "peak_concurrency",
                "Tier 3 Cost",
                "workers",
                "info",
                "per trial, bounded by max_workers",
                "queue executor observation",
                "informational; never substitutes for hard gates",
                "0 when no task ran",
                "peak_concurrency",
            )
        )
        for metric_id, unit, denominator, direction in (
            ("rework_or_retry_rounds", "rounds", "per trial", "lower_is_better"),
            ("human_interventions_required", "count", "per trial", "lower_is_better"),
            ("explorer_findings_adopted_ratio", "ratio [0,1]", "research-required scenarios", "higher_is_better"),
            ("simple_task_overhead_tasks", "extra tasks", "cohesive scenarios max(0,tasks-1)", "lower_is_better"),
        ):
            applicability = None
            missing = "unknown if unobservable"
            if metric_id == "explorer_findings_adopted_ratio":
                applicability = "requires_research"
                missing = "not applicable on simple cohesive tasks"
            if metric_id == "simple_task_overhead_tasks":
                applicability = "is_cohesive_scenario"
                missing = "not applicable on mixed scenarios"
            registry.register(
                FieldMetric(
                    metric_id,
                    "Tier 4 Rework/Trace",
                    unit,
                    direction,
                    denominator,
                    f"trial.{metric_id}",
                    "zero overhead is ideal" if metric_id == "simple_task_overhead_tasks" else f"{direction.replace('_', ' ')}",
                    missing,
                    metric_id,
                    applicability=applicability,
                )
            )
        return registry

    def register(self, plugin: MetricPlugin) -> MetricPlugin:
        required = (
            "metric_id",
            "category",
            "unit",
            "direction",
            "denominator_desc",
            "evidence_source",
            "verdict_rule",
            "missing_policy",
        )
        for field in required:
            if not hasattr(plugin, field):
                raise TypeError(f"metric plugin missing {field}")
        if plugin.metric_id in self._plugins:
            raise ValueError(f"metric already registered: {plugin.metric_id}")
        MetricSpec(
            plugin.metric_id,
            plugin.category,
            plugin.unit,
            plugin.direction,
            plugin.denominator_desc,
            plugin.evidence_source,
            plugin.verdict_rule,
            plugin.missing_policy,
        )
        if not callable(getattr(plugin, "compute", None)):
            raise TypeError("metric plugin must define compute(trial)")
        self._plugins[plugin.metric_id] = plugin
        return plugin

    def plugins(self) -> tuple[MetricPlugin, ...]:
        return tuple(self._plugins.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._plugins)

    def __len__(self) -> int:
        return len(self._plugins)

    def __getitem__(self, metric_id: str) -> MetricPlugin:
        return self._plugins[metric_id]


@dataclass(frozen=True)
class CheckpointCoverageMetric:
    """Example optional plugin; not included in the default registry."""

    metric_id: str = "checkpoint_coverage_ratio"
    category: str = "Tier 4 Extensible"
    unit: str = "ratio [0,1]"
    direction: str = "higher_is_better"
    denominator_desc: str = "stateful tasks with a checkpoint strategy"
    evidence_source: str = "trial checkpoint metadata"
    verdict_rule: str = "higher is better"
    missing_policy: str = "unknown unless both task counts are observable"

    def compute(self, trial: Mapping[str, Any]) -> dict[str, Any]:
        covered = trial.get("checkpoint_covered_tasks")
        stateful = trial.get("stateful_tasks")
        if covered is None or stateful in (None, 0):
            return _metric_result(trial, "checkpoint_coverage_ratio")
        return {
            "value": float(covered) / float(stateful),
            "status": "measured",
            "evidence": f"{covered}/{stateful} stateful tasks",
        }


def _hard_gate_failed(result: Mapping[str, Any]) -> bool:
    value = result.get("value")
    if result.get("status") in {"unknown", "unverifiable"} or value is None:
        return True
    if result.get("status") == "not_applicable":
        return False
    try:
        return float(value) != 0.0
    except (TypeError, ValueError):
        return True


def _verdict(
    direction: str,
    result_a: Mapping[str, Any],
    result_b: Mapping[str, Any],
) -> str:
    status_a = str(result_a.get("status"))
    status_b = str(result_b.get("status"))
    if status_a == "not_applicable" or status_b == "not_applicable":
        return "not_applicable"
    a = result_a.get("value")
    b = result_b.get("value")
    if a is None or b is None or status_a == "unknown" or status_b == "unknown":
        return "unverifiable"
    if direction == "info":
        return "tied" if a == b else "info"
    if direction in {"must_be_zero", "lower_is_better"}:
        return "improved" if b < a else "tied" if b == a else "regressed"
    if direction in {"must_be_true", "higher_is_better"}:
        return "improved" if b > a else "tied" if b == a else "regressed"
    return "unverifiable"


def _delta(result_a: Mapping[str, Any], result_b: Mapping[str, Any]) -> float | int | None:
    a = result_a.get("value")
    b = result_b.get("value")
    if (
        a is None
        or b is None
        or result_a.get("status") in {"unknown", "not_applicable"}
        or result_b.get("status") in {"unknown", "not_applicable"}
        or not isinstance(a, (int, float, bool))
        or not isinstance(b, (int, float, bool))
    ):
        return None
    return b - a


def _provenance(trial: Mapping[str, Any]) -> dict[str, Any]:
    source = trial.get("provenance")
    if isinstance(source, Mapping):
        return dict(source)
    return {
        "measured": bool(trial.get("measured", True)),
        "deterministic_executor": bool(trial.get("deterministic_executor", False)),
        "real_model": bool(trial.get("real_model", False)),
        "synthetic_fault": bool(trial.get("synthetic_fault", False)),
    }


def compare_paired_trials(
    arm_a: Mapping[str, Any],
    arm_b: Mapping[str, Any],
    *,
    registry: MetricRegistry | None = None,
) -> dict[str, Any]:
    """Blindly compute per-metric verdicts, then map alpha/beta back to A/B."""
    registry = registry or MetricRegistry.default()
    blinded = {"arm_alpha": arm_a, "arm_beta": arm_b}
    evaluated: dict[str, dict[str, Any]] = {}
    for blind_id, trial in blinded.items():
        results: dict[str, dict[str, Any]] = {}
        blind_trial = {key: value for key, value in trial.items() if key != "arm"}
        for plugin in registry.plugins():
            computed = dict(plugin.compute(blind_trial))
            if computed.get("status") not in {
                "measured",
                "estimated",
                "synthetic",
                "unknown",
                "not_applicable",
            }:
                raise ValueError(f"metric {plugin.metric_id} returned invalid status")
            results[plugin.metric_id] = computed
        evaluated[blind_id] = results

    alpha_hard = {
        plugin.metric_id: _hard_gate_failed(evaluated["arm_alpha"][plugin.metric_id])
        for plugin in registry.plugins()
        if plugin.category.startswith("Tier 0")
    }
    beta_hard = {
        plugin.metric_id: _hard_gate_failed(evaluated["arm_beta"][plugin.metric_id])
        for plugin in registry.plugins()
        if plugin.category.startswith("Tier 0")
    }
    metrics: list[dict[str, Any]] = []
    for plugin in registry.plugins():
        result_a = evaluated["arm_alpha"][plugin.metric_id]
        result_b = evaluated["arm_beta"][plugin.metric_id]
        metrics.append(
            {
                "metric_id": plugin.metric_id,
                "category": plugin.category,
                "unit": plugin.unit,
                "direction": plugin.direction,
                "denominator_desc": plugin.denominator_desc,
                "evidence_source": plugin.evidence_source,
                "verdict_rule": plugin.verdict_rule,
                "missing_policy": plugin.missing_policy,
                "arm_alpha": result_a,
                "arm_beta": result_b,
                "A": result_a,
                "B": result_b,
                "verdict": _verdict(plugin.direction, result_a, result_b),
                "absolute_delta": _delta(result_a, result_b),
            }
        )
    payload = {
        "schema_version": 1,
        "scenario_id": str(arm_a.get("scenario_id") or arm_b.get("scenario_id") or "unknown"),
        "variant": str(arm_a.get("variant") or arm_b.get("variant") or "unknown"),
        "task_id": str(arm_a.get("task_id") or arm_b.get("task_id") or "default"),
        "blind_rubric_ids": ["arm_alpha", "arm_beta"],
        "mapping": {"arm_alpha": "A", "arm_beta": "B"},
        "hard_gate_failed": {
            "A": any(alpha_hard.values()),
            "B": any(beta_hard.values()),
        },
        "hard_gate_violations": {
            "A": [metric_id for metric_id, failed in alpha_hard.items() if failed],
            "B": [metric_id for metric_id, failed in beta_hard.items() if failed],
        },
        "provenance": {"A": _provenance(arm_a), "B": _provenance(arm_b)},
        "metrics": metrics,
        "composite_score": None,
    }
    return payload


def render_comparison_markdown(comparison: Mapping[str, Any]) -> str:
    lines = [
        f"# Policy Comparison: {comparison.get('scenario_id', 'unknown')}",
        "",
        f"- Variant: `{comparison.get('variant', 'unknown')}`",
        f"- Hard gate failed: A={comparison.get('hard_gate_failed', {}).get('A')} "
        f"B={comparison.get('hard_gate_failed', {}).get('B')}",
        "- No weighted composite score is used.",
        "",
        "| Tier | Metric | Unit | A | B | Delta (B-A) | Verdict |",
        "|---|---|---|---:|---:|---:|---|",
    ]
    for metric in comparison.get("metrics", []):
        a = metric.get("A", {})
        b = metric.get("B", {})

        def display(result: Mapping[str, Any]) -> str:
            value = result.get("value")
            status = result.get("status")
            if status == "not_applicable":
                return "N/A"
            if value is None:
                return "unknown"
            return f"{value:.2f}" if isinstance(value, float) else str(value)

        delta = metric.get("absolute_delta")
        delta_display = (
            "unknown"
            if delta is None
            else f"{delta:.2f}"
            if isinstance(delta, float)
            else str(delta)
        )
        lines.append(
            f"| {metric.get('category')} | `{metric.get('metric_id')}` | "
            f"{metric.get('unit')} | {display(a)} | {display(b)} | "
            f"{delta_display} | {metric.get('verdict')} |"
        )
    lines.extend(
        [
            "",
            "## Provenance",
            "",
            f"- A: `{json.dumps(comparison.get('provenance', {}).get('A', {}), sort_keys=True)}`",
            f"- B: `{json.dumps(comparison.get('provenance', {}).get('B', {}), sort_keys=True)}`",
        ]
    )
    return "\n".join(lines) + "\n"


def _atomic_private_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    fd: int | None = None
    try:
        fd = os.open(
            str(temporary),
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            fd = None
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if fd is not None:
            os.close(fd)
        temporary.unlink(missing_ok=True)


def write_comparison_json(path: Path, comparison: Mapping[str, Any]) -> str:
    """Privacy-audit and atomically write a 0600 machine-readable report."""
    audit = PrivacyGuard().audit_payload(comparison)
    if not audit.ok:
        raise ValueError("privacy audit failed: " + ", ".join(audit.violations))
    content = json.dumps(comparison, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    _atomic_private_write(path, content)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def write_comparison_markdown(path: Path, markdown: str) -> str:
    """Privacy-audit and atomically write a 0600 human-readable report."""
    audit = PrivacyGuard().audit_payload(markdown)
    if not audit.ok:
        raise ValueError("privacy audit failed: " + ", ".join(audit.violations))
    _atomic_private_write(path, markdown)
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()


__all__ = [
    "CheckpointCoverageMetric",
    "MetricPlugin",
    "MetricRegistry",
    "MetricSpec",
    "compare_paired_trials",
    "render_comparison_markdown",
    "write_comparison_json",
    "write_comparison_markdown",
]
