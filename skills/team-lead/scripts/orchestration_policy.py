#!/usr/bin/env python3
"""Structural planning policy for team-lead queue decomposition."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import fnmatch
import hashlib
import json
import re
from typing import Any


POLICY_VERSION = "tl-orchestration-v2"
LEGACY_POLICY_VERSION = "tl-orchestration-legacy"

_POLICY_RULES: dict[str, Any] = {
    "cohesive_small_task_preservation": True,
    "explorer_before_plan_on_context_gap": True,
    "separate_slow_external_from_independent_local": True,
    "serialize_shared_write_resources": True,
    "preserve_true_dependencies": True,
    "queue_midflight_scope_expansion_as_followup": True,
}
POLICY_FINGERPRINT = hashlib.sha256(
    json.dumps(
        _POLICY_RULES,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()
LEGACY_POLICY_FINGERPRINT = hashlib.sha256(
    json.dumps(
        {"policy": LEGACY_POLICY_VERSION, "single_task_decomposition": True},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()
_GLOB_META_RE = re.compile(r"[*?\[\]]")


def _strings(value: Any) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else [value]
    result: list[str] = []
    for item in values:
        text = str(item).strip()
        if text and text not in result:
            result.append(text)
    return result


def normalize_path_pattern(pattern: str) -> str:
    cleaned = pattern.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip("/")
    return cleaned or "*"


def _static_prefix_segments(pattern: str) -> tuple[list[str], bool]:
    norm = normalize_path_pattern(pattern)
    if norm in ("*", "**"):
        return ([], True)
    static: list[str] = []
    has_glob = False
    for segment in [part for part in norm.split("/") if part]:
        if _GLOB_META_RE.search(segment):
            has_glob = True
            break
        static.append(segment)
    return (static, has_glob)


def _single_path_overlap(left: str, right: str) -> bool:
    norm_a = normalize_path_pattern(left)
    norm_b = normalize_path_pattern(right)
    if norm_a in ("*", "**") or norm_b in ("*", "**") or norm_a == norm_b:
        return True
    if fnmatch.fnmatchcase(norm_a, norm_b) or fnmatch.fnmatchcase(norm_b, norm_a):
        return True
    static_a, glob_a = _static_prefix_segments(norm_a)
    static_b, glob_b = _static_prefix_segments(norm_b)
    if not glob_a and not glob_b:
        length = min(len(static_a), len(static_b))
        return static_a[:length] == static_b[:length]
    if not static_a or not static_b:
        if (not static_a and norm_a.startswith("**/")) or (not static_b and norm_b.startswith("**/")):
            tail_a = norm_a.removeprefix("**/")
            tail_b = norm_b.removeprefix("**/")
            return any(
                (
                    fnmatch.fnmatchcase(norm_b.split("/")[-1], tail_a),
                    fnmatch.fnmatchcase(norm_a.split("/")[-1], tail_b),
                    fnmatch.fnmatchcase(norm_b, tail_a),
                    fnmatch.fnmatchcase(norm_a, tail_b),
                )
            )
        return not static_a or not static_b
    length = min(len(static_a), len(static_b))
    if static_a[:length] != static_b[:length]:
        return False
    if len(static_a) < len(static_b) and glob_a:
        suffix = "/".join(norm_a.split("/")[len(static_a):])
        remainder = "/".join(norm_b.split("/")[len(static_a):])
        return suffix in ("*", "**") or suffix.startswith("**/") or fnmatch.fnmatchcase(remainder, suffix)
    if len(static_b) < len(static_a) and glob_b:
        suffix = "/".join(norm_b.split("/")[len(static_b):])
        remainder = "/".join(norm_a.split("/")[len(static_b):])
        return suffix in ("*", "**") or suffix.startswith("**/") or fnmatch.fnmatchcase(remainder, suffix)
    if len(static_a) == len(static_b) and glob_a and glob_b:
        remainder_a = "/".join(norm_a.split("/")[len(static_a):])
        remainder_b = "/".join(norm_b.split("/")[len(static_b):])
        return (
            remainder_a in ("*", "**")
            or remainder_b in ("*", "**")
            or fnmatch.fnmatchcase(remainder_a, remainder_b)
            or fnmatch.fnmatchcase(remainder_b, remainder_a)
        )
    return True


def paths_overlap(left: Sequence[str], right: Sequence[str]) -> bool:
    left_paths = [normalize_path_pattern(path) for path in left if path.strip()] or ["*"]
    right_paths = [normalize_path_pattern(path) for path in right if path.strip()] or ["*"]
    return any(
        _single_path_overlap(left_path, right_path)
        for left_path in left_paths
        for right_path in right_paths
    )


def tasks_conflict(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    if left.get("role") == "explorer" or right.get("role") == "explorer":
        return False
    resources_left = set(_strings(left.get("owned_resources")))
    resources_right = set(_strings(right.get("owned_resources")))
    if resources_left & resources_right:
        return True
    if str(left.get("repo") or "").strip() != str(right.get("repo") or "").strip():
        return False
    paths_left = left.get("paths") or []
    paths_right = right.get("paths") or []
    if (not paths_left and resources_left) or (not paths_right and resources_right):
        return False
    return paths_overlap(paths_left, paths_right)


def _normalize_unit(raw: Mapping[str, Any], index: int) -> dict[str, Any]:
    unit_id = str(raw.get("unit_id") or raw.get("id") or f"unit-{index + 1}").strip()
    if not unit_id:
        raise ValueError("work unit unit_id must be non-empty")
    return {
        "unit_id": unit_id,
        "title": str(raw.get("title") or unit_id).strip(),
        "repo": str(raw.get("repo") or "").strip(),
        "paths": _strings(raw.get("paths")),
        "owned_resources": _strings(raw.get("owned_resources")),
        "independent_acceptance": bool(raw.get("independent_acceptance", True)),
        "has_slow_external_dep": bool(raw.get("has_slow_external_dep", False)),
        "context_insufficient": bool(raw.get("context_insufficient", False)),
        "requires_research_topics": _strings(raw.get("requires_research_topics")),
        "depends_on_units": _strings(raw.get("depends_on_units")),
        "checkpoint_strategy": str(raw.get("checkpoint_strategy") or "").strip(),
        "idempotent_replay": bool(raw.get("idempotent_replay", False)),
        "acceptance": str(raw.get("acceptance") or "").strip(),
    }


def _units_from_request(request: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_units = request.get("work_units", request.get("units"))
    if raw_units is None:
        raw_units = [request]
    if not isinstance(raw_units, Sequence) or isinstance(raw_units, (str, bytes)):
        raise ValueError("request work_units must be a list")
    units = [_normalize_unit(raw, index) for index, raw in enumerate(raw_units) if isinstance(raw, Mapping)]
    if len(units) != len(raw_units) or not units:
        raise ValueError("request work_units must contain at least one object")
    ids = [unit["unit_id"] for unit in units]
    if len(set(ids)) != len(ids):
        raise ValueError("work unit unit_id values must be unique")
    known = set(ids)
    for unit in units:
        missing = [dependency for dependency in unit["depends_on_units"] if dependency not in known]
        if missing:
            raise ValueError(
                f"unit {unit['unit_id']} depends on unknown unit(s): {', '.join(missing)}"
            )
    _validate_acyclic(units)
    return units


def _validate_acyclic(units: list[dict[str, Any]]) -> None:
    dependencies = {unit["unit_id"]: unit["depends_on_units"] for unit in units}
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(unit_id: str) -> None:
        if unit_id in visiting:
            raise ValueError(f"work unit dependency cycle includes {unit_id}")
        if unit_id in visited:
            return
        visiting.add(unit_id)
        for dependency in dependencies[unit_id]:
            visit(dependency)
        visiting.remove(unit_id)
        visited.add(unit_id)

    for unit_id in dependencies:
        visit(unit_id)


def _research_topics(units: Sequence[Mapping[str, Any]]) -> list[str]:
    topics: list[str] = []
    for unit in units:
        if unit.get("context_insufficient"):
            title = str(unit.get("title") or unit.get("unit_id") or "").strip()
            if title:
                topics.append(title)
        topics.extend(_strings(unit.get("requires_research_topics")))
    return list(dict.fromkeys(topics))


def _is_cohesive(units: Sequence[Mapping[str, Any]]) -> bool:
    if not units:
        return False
    if any(
        unit["context_insufficient"] or unit["requires_research_topics"]
        for unit in units
    ):
        return False
    slow_units = {str(unit["unit_id"]) for unit in units if unit["has_slow_external_dep"]}
    independent_local = {
        str(unit["unit_id"])
        for unit in units
        if not unit["has_slow_external_dep"] and unit["independent_acceptance"]
    }
    if slow_units and independent_local:
        return False
    independent_acceptances = {
        str(unit["acceptance"]).strip()
        for unit in units
        if unit["independent_acceptance"]
    }
    if len([unit for unit in units if unit["independent_acceptance"]]) > 1:
        if len(independent_acceptances) > 1 and "" not in independent_acceptances:
            return False
        resource_sets = {
            tuple(sorted(_strings(unit["owned_resources"])))
            for unit in units
            if unit["independent_acceptance"]
        }
        if len(resource_sets) > 1 and all(resource_sets):
            return False
    return True


def _task_from_units(
    request: Mapping[str, Any],
    units: Sequence[dict[str, Any]],
    *,
    task_id: str | None = None,
) -> dict[str, Any]:
    first = units[0]
    stateful = any(
        unit["has_slow_external_dep"]
        or unit["owned_resources"]
        or unit["idempotent_replay"]
        or unit["checkpoint_strategy"]
        for unit in units
    )
    checkpoints = _strings([unit["checkpoint_strategy"] for unit in units if unit["checkpoint_strategy"]])
    if any(unit["idempotent_replay"] for unit in units):
        checkpoint_strategy = "idempotent_checkpoint_replay"
    elif checkpoints:
        checkpoint_strategy = checkpoints[0]
    elif stateful:
        checkpoint_strategy = "idempotent_checkpoint_replay"
    else:
        checkpoint_strategy = "none"
    title = str(request.get("title") or request.get("goal") or first["title"]).strip()
    if len(units) == 1 and not request.get("title"):
        title = first["title"]
    repo = str(request.get("repo") or first["repo"]).strip()
    return {
        "task_id": str(task_id or request.get("goal_id") or request.get("task_id") or "TK1"),
        "title": title,
        "repo": repo,
        "role": "writer",
        "paths": list(dict.fromkeys(path for unit in units for path in unit["paths"])),
        "owned_resources": list(
            dict.fromkeys(resource for unit in units for resource in unit["owned_resources"])
        ),
        "independent_acceptance": all(unit["independent_acceptance"] for unit in units),
        "has_slow_external_dep": any(unit["has_slow_external_dep"] for unit in units),
        "checkpoint_strategy": checkpoint_strategy,
        "retry_boundary": "task" if stateful else "none",
        "idempotent_replay": any(unit["idempotent_replay"] for unit in units),
        "unit_ids": [str(unit["unit_id"]) for unit in units],
        "depends_on": [],
        "acceptance": str(
            request.get("acceptance")
            or " + ".join(
                filter(None, (str(unit["acceptance"]) for unit in units))
            )
            or title
        ),
    }


def _tasks_share_write_surface(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return tasks_conflict(dict(left), dict(right))


def _task_dependency_ids(task: Mapping[str, Any]) -> list[str]:
    values = list(task.get("depends_on") or []) + list(task.get("auto_depends_on") or [])
    return list(dict.fromkeys(str(value) for value in values if str(value).strip()))


def task_depends_on(
    tasks_by_id: Mapping[str, Mapping[str, Any]],
    task_id: str,
    ancestor_id: str,
) -> bool:
    pending = [task_id]
    seen: set[str] = set()
    while pending:
        current_id = pending.pop()
        if current_id in seen:
            continue
        seen.add(current_id)
        current = tasks_by_id.get(current_id)
        if current is None:
            continue
        dependencies = _task_dependency_ids(current)
        if ancestor_id in dependencies:
            return True
        pending.extend(dependencies)
    return False


def validate_queue_dependency_graph(
    tasks: Sequence[Mapping[str, Any]],
    terminal_statuses: set[str] | frozenset[str],
) -> None:
    by_id = {
        str(task["task_id"]): task
        for task in tasks
        if str(task.get("status")) not in terminal_statuses
    }
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(task_id: str) -> None:
        if task_id in visiting:
            raise ValueError("queue dependency graph contains a cycle")
        if task_id in visited:
            return
        visiting.add(task_id)
        for dependency_id in _task_dependency_ids(by_id[task_id]):
            if dependency_id in by_id:
                visit(dependency_id)
        visiting.remove(task_id)
        visited.add(task_id)

    for task_id in by_id:
        visit(task_id)


def _topological_waves(tasks: Sequence[Mapping[str, Any]]) -> list[list[str]]:
    by_id = {str(task["task_id"]): task for task in tasks}
    remaining = list(by_id)
    done: set[str] = set()
    waves: list[list[str]] = []
    while remaining:
        wave = [
            task_id
            for task_id in remaining
            if all(dependency in done for dependency in by_id[task_id].get("depends_on", []))
        ]
        if not wave:
            raise ValueError("planned task dependency graph contains a cycle")
        waves.append(wave)
        done.update(wave)
        remaining = [task_id for task_id in remaining if task_id not in done]
    return waves


def _explorer_task(topics: Sequence[str]) -> dict[str, Any]:
    return {
        "task_id": "EXPLORE-PLAN",
        "title": "Read-only plan research",
        "repo": "",
        "role": "explorer",
        "paths": [],
        "owned_resources": [],
        "independent_acceptance": True,
        "has_slow_external_dep": False,
        "checkpoint_strategy": "no-write",
        "retry_boundary": "none",
        "idempotent_replay": False,
        "unit_ids": [],
        "research_topics": list(topics),
        "depends_on": [],
        "acceptance": "Return plan evidence and limitations without writes",
    }


def _is_pure_read_only_research(unit: Mapping[str, Any]) -> bool:
    return bool(
        (unit["context_insufficient"] or unit["requires_research_topics"])
        and not unit["paths"]
        and not unit["owned_resources"]
        and not unit["has_slow_external_dep"]
        and not unit["depends_on_units"]
    )


def plan_goal_tasks(
    request: Mapping[str, Any],
    *,
    policy_version: str = POLICY_VERSION,
) -> dict[str, Any]:
    """Create a structural task DAG without executing or mutating queue state."""
    if policy_version not in {POLICY_VERSION, LEGACY_POLICY_VERSION}:
        raise ValueError(f"Unsupported policy_version: {policy_version}")
    units = _units_from_request(request)
    if policy_version == LEGACY_POLICY_VERSION:
        task = _task_from_units(request, units)
        return {
            "policy_version": policy_version,
            "policy_fingerprint": LEGACY_POLICY_FINGERPRINT,
            "cohesive_single_task": True,
            "explorer_planned": False,
            "tasks": [task],
            "waves": [[str(task["task_id"])]],
            "decisions": ["legacy_single_task_policy"],
        }

    if _is_cohesive(units):
        task = _task_from_units(request, units)
        return {
            "policy_version": policy_version,
            "policy_fingerprint": POLICY_FINGERPRINT,
            "cohesive_single_task": True,
            "explorer_planned": False,
            "tasks": [task],
            "waves": [[str(task["task_id"])]],
            "decisions": ["preserved_one_cohesive_acceptance_boundary"],
        }

    tasks: list[dict[str, Any]] = []
    unit_tasks: dict[str, dict[str, Any]] = {}
    topics = _research_topics(units)
    explorer = _explorer_task(topics) if topics else None
    pure_research_ids: set[str] = set()
    if explorer is not None:
        for unit in units:
            if _is_pure_read_only_research(unit):
                pure_research_ids.add(str(unit["unit_id"]))
                explorer["unit_ids"].append(str(unit["unit_id"]))
                unit_tasks[str(unit["unit_id"])] = explorer
        tasks.append(explorer)
    for unit in units:
        if str(unit["unit_id"]) in pure_research_ids:
            continue
        task = _task_from_units(request, [unit], task_id=unit["unit_id"])
        tasks.append(task)
        unit_tasks[unit["unit_id"]] = task

    by_unit = {unit["unit_id"]: unit for unit in units}
    for unit in units:
        if str(unit["unit_id"]) in pure_research_ids:
            continue
        task = unit_tasks[unit["unit_id"]]
        task["depends_on"].extend(
            str(unit_tasks[dependency]["task_id"])
            for dependency in unit["depends_on_units"]
            if dependency in unit_tasks
        )
        if (
            explorer is not None
            and (unit["context_insufficient"] or unit["requires_research_topics"])
        ):
            task["depends_on"].append(str(explorer["task_id"]))

    def depends_transitively_on(unit_id: str, predicate: Any, seen: set[str] | None = None) -> bool:
        seen = set() if seen is None else seen
        if unit_id in seen:
            return False
        seen.add(unit_id)
        unit = by_unit[unit_id]
        if predicate(unit):
            return True
        return any(
            depends_transitively_on(dependency, predicate, seen)
            for dependency in unit["depends_on_units"]
        )

    for unit in units:
        if str(unit["unit_id"]) in pure_research_ids:
            continue
        task = unit_tasks[unit["unit_id"]]
        if explorer is not None and depends_transitively_on(
            unit["unit_id"],
            lambda upstream: bool(
                upstream["context_insufficient"] or upstream["requires_research_topics"]
            ),
        ):
            if str(explorer["task_id"]) not in task["depends_on"]:
                task["depends_on"].append(str(explorer["task_id"]))
        if task["has_slow_external_dep"]:
            task["retry_boundary"] = "remote_operation"
            task["checkpoint_strategy"] = (
                "idempotent_checkpoint_replay"
                if task["idempotent_replay"]
                else task["checkpoint_strategy"]
            )

    unit_by_id = {str(unit["unit_id"]): unit for unit in units}
    remaining_units = [str(unit["unit_id"]) for unit in units]
    ordered_unit_ids: list[str] = []
    ordered_done: set[str] = set()
    while remaining_units:
        ready = [
            unit_id
            for unit_id in remaining_units
            if all(
                dependency in ordered_done
                for dependency in unit_by_id[unit_id]["depends_on_units"]
            )
        ]
        if not ready:
            raise ValueError("work unit dependency graph contains a cycle")
        ordered_unit_ids.extend(ready)
        ordered_done.update(ready)
        remaining_units = [
            unit_id for unit_id in remaining_units if unit_id not in ordered_done
        ]
    ordered_units = [unit_by_id[unit_id] for unit_id in ordered_unit_ids]
    for index, unit in enumerate(ordered_units):
        if str(unit["unit_id"]) in pure_research_ids:
            continue
        task = unit_tasks[unit["unit_id"]]
        for previous in ordered_units[:index]:
            if str(previous["unit_id"]) in pure_research_ids:
                continue
            previous_task = unit_tasks[previous["unit_id"]]
            if _tasks_share_write_surface(previous_task, task):
                if previous["unit_id"] not in task["depends_on"]:
                    task["depends_on"].append(previous["unit_id"])

    for task in tasks:
        task["depends_on"] = list(dict.fromkeys(task["depends_on"]))
    decisions = ["structural_decomposition"]
    if explorer is not None:
        decisions.append("read_only_explorer_before_dependent_work")
    if pure_research_ids:
        decisions.append("pure_read_only_research_folded_into_explorer")
    if any(
        unit["has_slow_external_dep"]
        and any(
            not other["has_slow_external_dep"] and other["independent_acceptance"]
            for other in units
        )
        for unit in units
    ):
        decisions.append("independent_local_work_not_waiting_on_slow_external")
    if any(
        len(task["owned_resources"]) > 0
        for task in tasks
        if task["role"] == "writer"
    ):
        decisions.append("shared_write_resources_serialized")
    waves = _topological_waves(tasks)
    tasks_by_id = {str(task["task_id"]): task for task in tasks}
    tasks = [
        tasks_by_id[task_id]
        for wave in waves
        for task_id in wave
    ]
    return {
        "policy_version": policy_version,
        "policy_fingerprint": POLICY_FINGERPRINT,
        "cohesive_single_task": False,
        "explorer_planned": explorer is not None,
        "tasks": tasks,
        "waves": waves,
        "decisions": decisions,
    }


def plan_midflight_expansion(
    active_queue: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    addition: Mapping[str, Any],
    *,
    policy_version: str = POLICY_VERSION,
) -> dict[str, Any]:
    """Plan a new Writer task behind current owners without changing the active queue."""
    if policy_version != POLICY_VERSION:
        raise ValueError(f"Unsupported policy_version: {policy_version}")
    if isinstance(active_queue, Mapping):
        tasks = active_queue.get("tasks")
    else:
        tasks = active_queue
    if not isinstance(tasks, Sequence) or isinstance(tasks, (str, bytes)):
        raise ValueError("active_queue tasks must be a list")
    normalized = {
        "task_id": str(addition.get("followup_task_id") or addition.get("task_id") or "FOLLOWUP").strip(),
        "title": str(addition.get("followup_title") or addition.get("title") or "Scope follow-up").strip(),
        "repo": str(addition.get("repo") or "").strip(),
        "role": "writer",
        "paths": _strings(addition.get("paths")),
        "owned_resources": _strings(addition.get("owned_resources")),
        "checkpoint_strategy": str(
            addition.get("checkpoint_strategy") or "idempotent_checkpoint_replay"
        ).strip(),
        "retry_boundary": "followup_task",
        "depends_on": _strings(addition.get("depends_on_tasks")),
    }
    for active in reversed(list(tasks)):
        status = str(active.get("status") or "")
        if status in {"cancelled", "done"}:
            continue
        if _tasks_share_write_surface(active, normalized):
            active_id = str(active.get("task_id") or "")
            if active_id and active_id not in normalized["depends_on"]:
                normalized["depends_on"].append(active_id)
    return {
        "policy_version": policy_version,
        "policy_fingerprint": POLICY_FINGERPRINT,
        "task": normalized,
        "decisions": ["queued_followup_behind_active_resource_owner"],
    }


def queue_wave_payload(task: Mapping[str, Any]) -> dict[str, Any]:
    payload = {
        key: value
        for key, value in {
            "task_id": str(task["task_id"]),
            "title": str(task.get("title") or task["task_id"]),
            "repo": str(task.get("repo") or ""),
            "paths": list(task.get("paths") or []),
            "depends_on": list(task.get("depends_on") or []),
            "brief": str(task.get("brief") or ""),
            "status": str(task.get("status") or "ready"),
            "priority": str(task.get("priority") or "normal"),
        }.items()
    }
    for key in (
        "role",
        "owned_resources",
        "checkpoint_strategy",
        "unit_ids",
        "idempotent_replay",
        "has_slow_external_dep",
    ):
        if key in task:
            payload[key] = task[key]
    return payload


def run_plan_command(
    args: argparse.Namespace,
    *,
    parse_request: Any,
    enqueue: Any,
    record_applied: Any,
) -> dict[str, Any]:
    request = parse_request(args.request_json, "--request-json")
    if not isinstance(request, dict):
        raise ValueError("--request-json must decode to a JSON object")
    plan = plan_goal_tasks(request, policy_version=args.policy_version)
    if not args.apply:
        return {"ok": True, **plan, "applied": False}
    if not plan["tasks"]:
        raise ValueError("plan produced no tasks")
    enqueue_args = argparse.Namespace(
        handoff_dir=args.handoff_dir,
        batch_json=json.dumps(plan["tasks"]),
        task_id="",
        title="",
        repo="",
        paths="",
        depends_on="",
        brief="",
        owner="",
        priority="normal",
        role="writer",
        owned_resources="",
        checkpoint_strategy="",
        has_slow_external_dep=False,
        feedback_manifest="",
        replacement_of="",
        explicit_owner_request=False,
    )
    result = enqueue(enqueue_args)
    record_applied(plan, result)
    persisted_tasks = list(result["enqueued"])
    persisted_ids = {str(task["task_id"]) for task in persisted_tasks}
    persisted_subgraph = [
        {
            **task,
            "depends_on": [
                str(dependency)
                for dependency in (task.get("depends_on") or [])
                if str(dependency) in persisted_ids
            ],
        }
        for task in persisted_tasks
    ]
    applied_waves = _topological_waves(persisted_subgraph)
    if applied_waves != plan["waves"]:
        raise ValueError("applied queue waves differ from planned task waves")
    return {
        "ok": True,
        **plan,
        "waves": applied_waves,
        "applied": True,
        "enqueued_ids": result["enqueued_ids"],
    }


def build_followup_task(
    queue_data: Mapping[str, Any],
    args: argparse.Namespace,
    *,
    normalize: Any,
    task_matches_paths: Any,
    mandate_for: Any,
    handoff_dir: Any,
) -> dict[str, Any]:
    if "feedback_manifest" in queue_data:
        raise ValueError(
            "queue-followup requires a tracked feedback replacement manifest"
        )
    requested_paths = normalize(args.paths)
    requested_resources = set(normalize(args.owned_resources))
    parent_id = str(getattr(args, "task_id", "") or "").strip()
    parent_task = None
    if parent_id:
        parent_task = next(
            (
                task
                for task in queue_data["tasks"]
                if str(task.get("task_id")) == parent_id
            ),
            None,
        )
        if parent_task is None:
            raise ValueError(f"parent task not found for followup: {parent_id}")
    explicit_repo = getattr(args, "repo", None)
    resolved_repo = str(explicit_repo or "").strip()
    if explicit_repo is None:
        if parent_task is not None:
            resolved_repo = str(parent_task.get("repo") or "").strip()
        if resolved_repo:
            matching_repos: set[str] = set()
        else:
            matching_repos = {
                str(task.get("repo") or "").strip()
                for task in queue_data["tasks"]
                if str(task.get("status")) not in {"cancelled", "done"}
                and str(task.get("repo") or "").strip()
                and (
                    requested_resources
                    & set(_strings(task.get("owned_resources")))
                    or (requested_paths and paths_overlap(task.get("paths") or [], requested_paths))
                )
            }
        if not resolved_repo and len(matching_repos) == 1:
            resolved_repo = next(iter(matching_repos))
        elif not resolved_repo:
            existing_repos = {
                str(task.get("repo") or "").strip()
                for task in queue_data["tasks"]
                if str(task.get("repo") or "").strip()
            }
            if len(existing_repos) == 1:
                resolved_repo = next(iter(existing_repos))
    planned = plan_midflight_expansion(
        queue_data,
        {
            "followup_task_id": args.followup_task_id,
            "followup_title": args.followup_title,
            "repo": resolved_repo,
            "paths": requested_paths,
            "owned_resources": sorted(requested_resources),
            "checkpoint_strategy": args.checkpoint_strategy,
            "depends_on_tasks": [parent_id] if parent_id else [],
        },
    )["task"]
    task_id = str(planned["task_id"])
    if not task_id:
        raise ValueError("--followup-task-id is required with --queue-followup")
    existing = {str(task.get("task_id")) for task in queue_data["tasks"]}
    if task_id in existing:
        raise ValueError(f"Task '{task_id}' already exists in queue")
    unknown_dependencies = [
        dependency for dependency in planned["depends_on"] if dependency not in existing
    ]
    if unknown_dependencies:
        raise ValueError(
            "follow-up references unknown task(s): " + ", ".join(unknown_dependencies)
        )
    brief = f"briefs/{task_id}.md"
    explicit_parents = {parent_id} if parent_id else set()
    auto_deps = [
        dep for dep in planned["depends_on"] if dep not in explicit_parents
    ]
    followup = {
        **planned,
        "brief": brief,
        "owner": "—",
        "status": "planned",
        "pr": "—",
        "priority": "normal",
        "auto_depends_on": auto_deps,
    }
    followup["mandate"] = mandate_for(
        handoff_dir, task_id, brief, followup["paths"], followup
    )
    return followup


def add_structural_plan_parser(
    subparsers: Any,
    add_handoff_dir_arg: Any,
) -> None:
    parser = subparsers.add_parser(
        "plan",
        help="Plan a structural task DAG and optionally apply it atomically.",
    )
    add_handoff_dir_arg(parser)
    parser.add_argument("--request-json", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--policy-version", default=POLICY_VERSION)


def add_enqueue_policy_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--role", choices=("writer", "explorer"), default="writer")
    parser.add_argument("--owned-resources", default="")
    parser.add_argument("--checkpoint-strategy", default="")
    parser.add_argument("--has-slow-external-dep", action="store_true")


def add_followup_policy_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--queue-followup", action="store_true")
    parser.add_argument("--repo", default=None)
    parser.add_argument("--followup-task-id", default="FOLLOWUP")
    parser.add_argument("--followup-title", default="Scope follow-up")
    parser.add_argument("--owned-resources", default="")
    parser.add_argument(
        "--checkpoint-strategy",
        default="idempotent_checkpoint_replay",
    )


__all__ = [
    "LEGACY_POLICY_VERSION",
    "LEGACY_POLICY_FINGERPRINT",
    "POLICY_VERSION",
    "POLICY_FINGERPRINT",
    "add_enqueue_policy_options",
    "add_followup_policy_options",
    "add_structural_plan_parser",
    "build_followup_task",
    "plan_goal_tasks",
    "plan_midflight_expansion",
    "normalize_path_pattern",
    "queue_wave_payload",
    "run_plan_command",
    "task_depends_on",
    "tasks_conflict",
    "validate_queue_dependency_graph",
]
