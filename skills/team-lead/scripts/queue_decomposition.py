#!/usr/bin/env python3
"""Deterministic queue decomposition, dependency validation, and budget helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
_RSI_ROOT = _REPO_ROOT / "packages" / "rsi"
if str(_RSI_ROOT) not in sys.path:
    sys.path.insert(0, str(_RSI_ROOT))

from rsi_evolution.runtime_telemetry import (  # noqa: E402
    BudgetCheckpointTracker,
    deduplicate_records,
)


def _normalize_list(value: str | Sequence[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = value.split(",")
    else:
        raw_items = []
        for item in value:
            raw_items.extend(str(item).split(","))
    result: list[str] = []
    for item in raw_items:
        cleaned = item.strip()
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _budget_exhausted(queue_data: Mapping[str, Any]) -> bool:
    if queue_data.get("intent") != "evolve":
        return False
    budget = queue_data.get("budget")
    if not isinstance(budget, dict):
        return False
    elapsed = int(budget.get("elapsed_sec") or 0)
    consumed = int(budget.get("consumed_tokens") or 0)
    max_sec = budget.get("max_sec")
    max_tokens = budget.get("max_tokens")
    return (
        (max_sec is not None and elapsed >= int(max_sec))
        or (max_tokens is not None and consumed >= int(max_tokens))
        or int(budget.get("consecutive_discards") or 0) >= 2
    )


def _validate_dependency_graph(tasks: Sequence[Mapping[str, Any]]) -> None:
    """Reject missing dependency IDs and cycles before a queue can be persisted."""
    task_ids = [str(task.get("task_id") or "").strip() for task in tasks]
    if any(not task_id for task_id in task_ids):
        raise ValueError("task dependency graph contains a task without task_id")
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("task dependency graph contains duplicate task IDs")
    known = set(task_ids)
    graph: dict[str, list[str]] = {}
    for task, task_id in zip(tasks, task_ids):
        dependencies = _normalize_list(task.get("depends_on"))
        missing = [dependency for dependency in dependencies if dependency not in known]
        if missing:
            raise ValueError(
                f"task '{task_id}' has unknown dependencies: {', '.join(missing)}"
            )
        if task_id in dependencies:
            raise ValueError(f"task dependency cycle detected: {task_id} -> {task_id}")
        graph[task_id] = dependencies

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(task_id: str, trail: list[str]) -> None:
        if task_id in visiting:
            cycle_start = trail.index(task_id) if task_id in trail else 0
            cycle = trail[cycle_start:] + [task_id]
            raise ValueError("task dependency cycle detected: " + " -> ".join(cycle))
        if task_id in visited:
            return
        visiting.add(task_id)
        for dependency in graph[task_id]:
            visit(dependency, [*trail, task_id])
        visiting.remove(task_id)
        visited.add(task_id)

    for task_id in graph:
        visit(task_id, [])


def _intent_task_specs(payload: Any) -> tuple[list[dict[str, Any]], str]:
    """Convert an intent list into stable queue task specs without remote calls."""
    if isinstance(payload, dict):
        raw_intents = payload.get("intents", payload.get("tasks"))
        simple = bool(payload.get("simple_request"))
    else:
        raw_intents, simple = payload, False
    if not isinstance(raw_intents, list) or not raw_intents:
        raise ValueError("intent payload must contain a non-empty 'intents' list")
    if simple:
        raw_intents = [
            dict(raw_intents[0])
            if isinstance(raw_intents[0], dict)
            else {"title": str(raw_intents[0])}
        ]

    specs: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_intents, start=1):
        if isinstance(raw, str):
            raw = {"title": raw}
        if not isinstance(raw, dict):
            raise ValueError("each intent must be an object or string")
        intent_id = str(
            raw.get("id")
            or raw.get("intent_id")
            or raw.get("task_id")
            or f"I{index}"
        ).strip()
        task_id = str(
            raw.get("task_id") or raw.get("result_id") or f"T{index}"
        ).strip()
        dependencies = _normalize_list(raw.get("depends_on") or raw.get("dependencies"))
        dependencies = [
            str(
                next(
                    (
                        other.get("task_id")
                        or other.get("result_id")
                        or f"T{position}"
                        for position, other in enumerate(raw_intents, start=1)
                        if isinstance(other, dict)
                        and str(
                            other.get("id")
                            or other.get("intent_id")
                            or other.get("task_id")
                            or f"I{position}"
                        ).strip()
                        == dependency
                    ),
                    dependency,
                )
            )
            for dependency in dependencies
        ]
        acceptance = raw.get("acceptance") or raw.get("acceptance_criteria") or []
        if isinstance(acceptance, str):
            acceptance = [acceptance]
        specs.append(
            {
                "task_id": task_id,
                "intent_id": intent_id,
                "title": str(
                    raw.get("title")
                    or raw.get("outcome")
                    or raw.get("description")
                    or task_id
                ),
                "repo": str(raw.get("repo") or ""),
                "paths": _normalize_list(raw.get("paths") or raw.get("owned_paths")),
                "depends_on": dependencies,
                "acceptance": [str(item) for item in acceptance],
                "evidence": (
                    [str(item) for item in (raw.get("evidence") or [])]
                    if isinstance(raw.get("evidence") or [], list)
                    else [str(raw.get("evidence"))]
                ),
                "slow_investigation": bool(
                    raw.get("slow_investigation") or raw.get("slow")
                ),
                "priority": str(raw.get("priority") or "normal"),
            }
        )
    _validate_dependency_graph(specs)
    return specs, "deterministic"


def _update_budget_checkpoints(budget: dict[str, Any]) -> dict[str, Any]:
    tracker = BudgetCheckpointTracker(
        max_seconds=int(budget["max_sec"]) if budget.get("max_sec") else None,
        max_tokens=int(budget["max_tokens"]) if budget.get("max_tokens") else None,
    )
    checkpoints = tracker.observe(
        elapsed_seconds=budget.get("elapsed_sec"),
        consumed_tokens=budget.get("consumed_tokens"),
        phase="budget",
    )
    if checkpoints:
        budget["checkpoints"] = deduplicate_records(
            [*(budget.get("checkpoints") or []), *checkpoints]
        )
    return budget


__all__ = [
    "BudgetCheckpointTracker",
    "_budget_exhausted",
    "_intent_task_specs",
    "_normalize_list",
    "_update_budget_checkpoints",
    "_validate_dependency_graph",
]
