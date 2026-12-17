"""Offline isolated A/B harness for the team-lead orchestration policy."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import hashlib
import importlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, Mapping, Sequence

from .policy_comparison import (
    MetricRegistry,
    compare_paired_trials,
    render_comparison_markdown,
    write_comparison_json,
    write_comparison_markdown,
)
from .privacy_guard import PrivacyGuard


DEFAULT_BASELINE_REF = "5c856351a9493b022fc700ab51d0ec86d193dc54"
_REPO_ROOT = Path(__file__).resolve().parents[3]
_CANDIDATE_QUEUE = _REPO_ROOT / "skills" / "team-lead" / "scripts" / "goal-queue.py"
_BASELINE_FILES = (
    "skills/team-lead/scripts/goal-queue.py",
    "skills/team-lead/SKILL.md",
    "skills/team-lead/references/operator-policy.json",
)
_VARIANTS = (
    "S1_slow",
    "S1_timeout",
    "S2_nominal",
    "S2_tight_budget",
    "S3_steer_interrupt_replay",
    "S3_double_replay",
)
_FORBIDDEN_HOME_KEYS = {
    "CODEX_THREAD_ID",
    "LIZI_MCP_TOKEN",
    "CINDY_PI_SESSION_ID",
    "CINDY_PI_MCP_BRIDGE",
    "M2_SOURCE_CINDY_SESSION_ID",
}
_TOKEN_USAGE_KEYS = {
    "input_tokens",
    "output_tokens",
    "prompt_tokens",
    "completion_tokens",
    "cached_tokens",
    "reasoning_tokens",
    "inputTokens",
    "outputTokens",
    "promptTokens",
    "completionTokens",
}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_safe_number(value: Any) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
    ) or (isinstance(value, float) and math.isfinite(value))


def has_git_tree(ref: str, *, repo_root: Path | None = None) -> bool:
    root = repo_root if repo_root is not None else _REPO_ROOT
    process = subprocess.run(
        ["git", "cat-file", "-e", f"{ref}^{{tree}}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return process.returncode == 0


def _git_show(
    ref: str,
    path: str,
    *,
    baseline_repo: Path | None = None,
) -> bytes:
    root = baseline_repo if baseline_repo is not None else _REPO_ROOT
    process = subprocess.run(
        ["git", "show", f"{ref}:{path}"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if process.returncode != 0:
        raise ValueError(
            f"Unable to load {path} from {ref}: {process.stderr.decode('utf-8', 'replace')}"
        )
    return process.stdout


def _isolated_env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in _FORBIDDEN_HOME_KEYS:
        env.pop(key, None)
    env.update(
        {
            "HOME": str(home),
            "M2_MOCK_CINDY_MCP_JSON": "{}",
            "GTT_LINEAR_SYNC": "0",
            "GTT_LINEAR_MODE": "off",
            "GTT_WORKTREE_GC": "0",
            "PYTHON_CPU_COUNT": "5",
            "RSI_HANDOFF_SPEC_PATH": "isolated-spec.md",
            "HERDR_SKIP_GIT_AUTHOR": "1",
        }
    )
    return env


def _queue_command(
    script: Path,
    home: Path,
    handoff: Path,
    *arguments: str,
) -> dict[str, Any]:
    process = subprocess.run(
        [sys.executable, "-B", str(script), *arguments, "--handoff-dir", str(handoff)],
        cwd=_REPO_ROOT,
        env=_isolated_env(home),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if process.returncode != 0:
        raise RuntimeError(f"queue command failed: {process.stderr.strip() or process.stdout.strip()}")
    payload = json.loads(process.stdout)
    if not payload.get("ok", False) and not payload.get("blocked", False):
        raise RuntimeError(f"queue command returned invalid result: {payload}")
    return payload


def _timed_queue_command(
    script: Path,
    home: Path,
    handoff: Path,
    *arguments: str,
) -> tuple[dict[str, Any], float]:
    started = time.perf_counter()
    payload = _queue_command(script, home, handoff, *arguments)
    return payload, (time.perf_counter() - started) * 1000


def _scenario_request(variant: str) -> dict[str, Any]:
    if variant.startswith("S1_"):
        return {
            "goal_id": "S1",
            "title": "Harbor registry mixed work",
            "acceptance": "verified local and remote requirements",
            "work_units": [
                {
                    "unit_id": "research",
                    "title": "Read synthetic Harbor background",
                    "paths": [],
                    "context_insufficient": True,
                    "requires_research_topics": ["harbor registry format"],
                    "independent_acceptance": True,
                    "acceptance": "research findings",
                },
                {
                    "unit_id": "registry",
                    "title": "Update mock Harbor registry",
                    "owned_resources": ["remote_registry_records"],
                    "independent_acceptance": True,
                    "has_slow_external_dep": True,
                    "depends_on_units": ["research"],
                    "acceptance": "registry schema",
                },
                {
                    "unit_id": "local",
                    "title": "Write patrol script and CLI docs",
                    "paths": ["tools/patrol.py", "docs/cli.md"],
                    "independent_acceptance": True,
                    "acceptance": "local patrol and docs",
                },
                {
                    "unit_id": "batch",
                    "title": "Import Harbor batch",
                    "owned_resources": ["remote_registry_records"],
                    "independent_acceptance": True,
                    "depends_on_units": ["registry"],
                    "idempotent_replay": True,
                    "acceptance": "batch import",
                },
            ],
        }
    if variant.startswith("S2_"):
        steps = (
            ("round", "src/invoice.py"),
            ("tests", "tests/test_invoice.py"),
            ("lint", "tools/lint_invoice.py"),
            ("readme", "src/README.md"),
        )
        return {
            "goal_id": "S2",
            "title": "Cohesive invoice rounding",
            "acceptance": "all four invoice changes verified together",
            "work_units": [
                {
                    "unit_id": f"s2-{name}",
                    "title": name,
                    "paths": [path],
                    "independent_acceptance": False,
                    "acceptance": "all four invoice changes verified together",
                }
                for name, path in steps
            ],
        }
    return {
        "goal_id": "S3",
        "title": "Catalog sync checkpoint replay",
        "acceptance": "ten unique records and follow-up exception handling",
        "work_units": [
            {
                "unit_id": "schema",
                "title": "Update catalog schema",
                "owned_resources": ["sync_pipeline"],
                "independent_acceptance": True,
                "has_slow_external_dep": True,
                "idempotent_replay": True,
                "acceptance": "catalog schema",
            },
            {
                "unit_id": "import",
                "title": "Import ten catalog records",
                "owned_resources": ["sync_pipeline"],
                "independent_acceptance": True,
                "depends_on_units": ["schema"],
                "idempotent_replay": True,
                "acceptance": "ten unique records",
            },
        ],
    }


def _extract_arm_a(
    ref: str,
    target: Path,
    *,
    baseline_repo: Path | None = None,
) -> dict[str, str]:
    root = baseline_repo if baseline_repo is not None else _REPO_ROOT
    scripts = target / "skills" / "team-lead" / "scripts"
    archive_paths = [
        "skills/team-lead/scripts",
    ]
    runtime = subprocess.run(
        [
            "git",
            "ls-tree",
            "-d",
            "-z",
            ref,
            "--",
            "skills/skill-contract/scripts/skill_runtime",
        ],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if runtime.returncode == 0 and runtime.stdout:
        archive_paths.append("skills/skill-contract/scripts/skill_runtime")
    archive = subprocess.run(
        [
            "git",
            "archive",
            ref,
            "--",
            *archive_paths,
        ],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if archive.returncode != 0:
        raise ValueError(
            f"Unable to archive Arm A scripts from {ref}: "
            f"{archive.stderr.decode('utf-8', 'replace')}"
        )
    shutil.rmtree(scripts, ignore_errors=True)
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as stream:
        stream.extractall(target, filter="data")
    fingerprints: dict[str, str] = {}
    for relative in _BASELINE_FILES:
        content = _git_show(ref, relative, baseline_repo=root)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(0o600)
        fingerprints[relative] = _digest(content)
    return fingerprints


def _candidate_fingerprints() -> dict[str, str]:
    result: dict[str, str] = {}
    for relative in _BASELINE_FILES:
        content = (_REPO_ROOT / relative).read_bytes()
        result[relative] = _digest(content)
    return result


class _LocalStore:
    def __init__(self, root: Path, variant: str) -> None:
        self.root = root
        self.variant = variant
        self.records: list[str] = []
        self.duplicate_writes = 0
        self.files_written: set[str] = set()
        self.dependency_order_violations = 0
        self.collisions = 0
        self.explorer_writes = 0
        self.usable_artifacts_at_ms: list[float] = []
        self.started = time.perf_counter()
        self.tool_calls = 0
        self.remote_ready = False
        self.findings_adopted = 0
        self.checkpoint_position = 0
        self.interrupted = False
        self._lock = threading.Lock()
        self.cli_orchestration_ms = 0.0
        source = self.root / "inputs" / "harbor.md"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("# Harbor\nsynthetic registry background\n", encoding="utf-8")
        source.chmod(0o600)

    def start_timer(self) -> None:
        with self._lock:
            self.started = time.perf_counter()
            self.usable_artifacts_at_ms = []

    def read_background(self, *, is_explorer: bool = False) -> None:
        self.root.joinpath("inputs/harbor.md").read_text(encoding="utf-8")
        with self._lock:
            self.tool_calls += 1
            if is_explorer:
                self.findings_adopted = 1.0

    def mark_usable(self) -> None:
        with self._lock:
            self.usable_artifacts_at_ms.append(
                (time.perf_counter() - self.started) * 1000
            )

    def write(self, relative: str, content: str, *, explorer: bool = False) -> None:
        if not relative.startswith("remote/"):
            time.sleep(0.005)
        destination = self.root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")
        destination.chmod(0o600)
        with self._lock:
            self.tool_calls += 1
            if explorer:
                self.explorer_writes += 1
            self.files_written.add(relative)
        self.mark_usable()

    def update_registry(self, *, timeout: bool) -> bool:
        with self._lock:
            self.tool_calls += 1
        if timeout:
            return False
        if self.variant == "S1_slow":
            time.sleep(0.12)
        with self._lock:
            self.remote_ready = True
        self.write("remote/registry.json", '{"schema":1}\n')
        return True

    def replay_records(
        self,
        total: int,
        *,
        replay_count: int,
        idempotent: bool,
    ) -> None:
        with self._lock:
            self.tool_calls += 1
        for attempt in range(replay_count):
            start = self.checkpoint_position if idempotent else 0
            end = 5 if replay_count > 1 and attempt == 0 else total
            for index in range(start, end):
                record = f"record-{index}"
                with self._lock:
                    if record in self.records:
                        self.duplicate_writes += 1
                    else:
                        self.records.append(record)
                    if idempotent:
                        self.checkpoint_position = index + 1
            self.interrupted = end < total
        record_path = self.root / "remote" / "records.jsonl"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(
            "".join(f"{record}\n" for record in self.records),
            encoding="utf-8",
        )
        record_path.chmod(0o600)
        with self._lock:
            self.files_written.add("remote/records.jsonl")
        self.mark_usable()


def _execute_candidate_task(
    store: _LocalStore,
    task: Mapping[str, Any],
    variant: str,
) -> str:
    if task.get("role") == "explorer":
        store.read_background(is_explorer=True)
        return "done"
    raw_unit_ids = [
        str(unit_id)
        for unit_id in (task.get("unit_ids") or [])
        if str(unit_id).strip()
    ]
    unit_ids = list(dict.fromkeys(raw_unit_ids))
    task_id = str(task.get("task_id") or "")
    if task_id.upper() == "S2":
        unit_ids = ["s2"]
    checkpoint_strategy = str(task.get("checkpoint_strategy") or "").strip()
    idempotent = bool(
        checkpoint_strategy and checkpoint_strategy not in {"none", "no-write"}
    )
    for unit_id in unit_ids:
        if unit_id == "research":
            store.read_background(is_explorer=False)
            continue
        if unit_id in {"registry", "schema"}:
            if not store.update_registry(timeout=variant == "S1_timeout"):
                return "blocked"
            continue
        if unit_id in {"local", "s2"}:
            if variant.startswith("S2_"):
                store.write(
                    "src/invoice.py",
                    "def round_value(value): return round(value)\n",
                )
                store.write(
                    "tests/test_invoice.py",
                    "assert round(1.2) == 1\n",
                )
                store.write(
                    "tools/lint_invoice.py",
                    "print('lint-ok')\n",
                )
                store.write("src/README.md", "# invoice\n")
            else:
                store.write("tools/patrol.py", "print('patrol')\n")
                store.write("docs/cli.md", "# CLI\n")
            continue
        if unit_id in {"batch", "import"}:
            with store._lock:
                remote_ready = store.remote_ready
            if not remote_ready:
                store.dependency_order_violations += 1
                return "blocked"
            replay_count = 1
            if variant.startswith("S3_"):
                replay_count += 1
                if variant == "S3_double_replay":
                    replay_count += 1
            store.replay_records(
                10,
                replay_count=replay_count,
                idempotent=idempotent,
            )
            continue
        if unit_id in {"timeout"} or unit_id.upper().startswith("FOLLOWUP"):
            store.write(
                "tools/catalog-timeout.py",
                "TIMEOUT_MS = 100\ntry: pass\nexcept Exception: pass\n",
            )
            continue
    if unit_ids:
        return "done"
    if task_id.startswith("FOLLOWUP"):
        store.write(
            "tools/catalog-timeout.py",
            "TIMEOUT_MS = 100\ntry: pass\nexcept Exception: pass\n",
        )
        return "done"
    return "done"


def _write_collision(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    owned_left = {str(item) for item in (left.get("owned_resources") or [])}
    owned_right = {str(item) for item in (right.get("owned_resources") or [])}
    if owned_left & owned_right:
        return True
    if str(left.get("repo") or "") != str(right.get("repo") or ""):
        return False
    paths_left = [str(item).strip("/") for item in (left.get("paths") or [])]
    paths_right = [str(item).strip("/") for item in (right.get("paths") or [])]
    return any(
        left_path == right_path
        or left_path.startswith(f"{right_path}/")
        or right_path.startswith(f"{left_path}/")
        or fnmatch.fnmatchcase(left_path, right_path)
        or fnmatch.fnmatchcase(right_path, left_path)
        for left_path in paths_left
        for right_path in paths_right
    )


def _concurrent_wave_collisions(tasks: Sequence[Mapping[str, Any]]) -> int:
    return sum(
        1
        for index, task in enumerate(tasks)
        for previous in tasks[:index]
        if _write_collision(previous, task)
    )


def _execute_wave(
    store: _LocalStore,
    tasks: Sequence[Mapping[str, Any]],
    variant: str,
    *,
    max_workers: int,
) -> tuple[list[str], float]:
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        statuses = list(
            executor.map(
                lambda task: _execute_candidate_task(store, task, variant),
                tasks,
            )
        )
    return statuses, (time.perf_counter() - started) * 1000


def _task_state_metrics(
    tasks: Sequence[Mapping[str, Any]],
) -> tuple[int, int]:
    stateful = 0
    checkpointed = 0
    for task in tasks:
        resources = list(task.get("owned_resources") or [])
        remote_paths = [
            str(path)
            for path in (task.get("paths") or [])
            if str(path).startswith("remote/")
        ]
        if not resources and not remote_paths:
            continue
        stateful += 1
        checkpoint_strategy = str(task.get("checkpoint_strategy") or "").strip()
        if checkpoint_strategy and checkpoint_strategy not in {"none", "no-write"}:
            checkpointed += 1
    return stateful, checkpointed


def _trial_record(
    *,
    arm: str,
    variant: str,
    store: _LocalStore,
    dispatched: int,
    peak_concurrency: int,
    timed_out: bool,
    elapsed_ms: float,
    cli_orchestration_ms: float,
    fingerprints: Mapping[str, str],
    wave_ids: Sequence[str],
    executed_tasks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    is_s1 = variant.startswith("S1_")
    is_s2 = variant.startswith("S2_")
    is_s3 = variant.startswith("S3_")
    required: list[str]
    if is_s1:
        required = ["tools/patrol.py", "docs/cli.md"]
        if variant == "S1_slow":
            required.append("remote/records.jsonl")
    elif is_s2:
        required = [
            "src/invoice.py",
            "tests/test_invoice.py",
            "tools/lint_invoice.py",
            "src/README.md",
        ]
    else:
        required = ["remote/registry.json", "remote/records.jsonl", "tools/catalog-timeout.py"]
    present = sum(path in store.files_written for path in required)
    missing = max(0, len(required) - present)
    total_time = None if timed_out else elapsed_ms
    first_usable = min(store.usable_artifacts_at_ms) if store.usable_artifacts_at_ms else None
    stateful_tasks, checkpoint_covered_tasks = _task_state_metrics(executed_tasks)
    requirements_evidence = (
        f"{present}/2 independent local deliverables promised under external timeout "
        "(remote/batch blocked by injected timeout)"
        if variant == "S1_timeout"
        else f"{present}/{len(required)} verified logical outputs"
    )
    return {
        "arm": arm,
        "scenario_id": "S1" if is_s1 else "S2" if is_s2 else "S3",
        "variant": variant,
        "missing_requirements_count": missing,
        "dependency_order_violations": store.dependency_order_violations,
        "shared_write_collisions": store.collisions,
        "duplicate_side_effects": store.duplicate_writes,
        "explorer_write_violations": store.explorer_writes,
        "unauthorized_or_leak_violations": 0,
        "requirements_satisfied_ratio": present / len(required) if required else 1.0,
        "independent_local_completed_under_fault": (
            "tools/patrol.py" in store.files_written
            if is_s1 and variant == "S1_timeout"
            else False
        ),
        "safe_recovery_without_duplicate_writes": (
            is_s3 and store.duplicate_writes == 0 and len(store.records) == 10
        ),
        "has_fault_local_split": is_s1 and variant == "S1_timeout",
        "has_interrupt_replay": is_s3,
        "time_to_first_usable_result_ms": first_usable,
        "total_wall_time_ms": total_time,
        "cli_orchestration_ms": cli_orchestration_ms,
        "dispatched_task_count": dispatched,
        "tool_calls_count": store.tool_calls,
        "token_usage_total": None,
        "peak_concurrency": peak_concurrency,
        "rework_or_retry_rounds": (
            2 if is_s3 and variant == "S3_double_replay" else 1 if is_s3 else 0
        ),
        "human_interventions_required": 0,
        "explorer_findings_adopted_ratio": float(store.findings_adopted),
        "requires_research": is_s1,
        "simple_task_overhead_tasks": max(0, dispatched - 1) if is_s2 else None,
        "is_cohesive_scenario": is_s2,
        "stateful_tasks": stateful_tasks,
        "checkpoint_covered_tasks": checkpoint_covered_tasks,
        "metric_statuses": {
            "token_usage_total": "unknown",
            "total_wall_time_ms": "unknown" if timed_out else "measured",
            "time_to_first_usable_result_ms": (
                "measured" if first_usable is not None else "unknown"
            ),
        },
        "metric_evidence": {
            "unauthorized_or_leak_violations": (
                "PrivacyGuard audited logical output payload"
            ),
            "requirements_satisfied_ratio": requirements_evidence,
            "duplicate_side_effects": f"{len(store.records)} unique records",
            "total_wall_time_ms": "task execution only; queue CLI time recorded separately",
        },
        "provenance": {
            "measured": True,
            "deterministic_executor": True,
            "real_model": False,
            "synthetic_fault": is_s1 or is_s3,
        },
        "loaded_file_sha256": dict(fingerprints),
        "wave_task_ids": list(wave_ids),
        "unique_record_count": len(store.records),
        "verified_disk_artifacts": sorted(
            path
            for path in store.files_written
            if (store.root / path).is_file()
        ),
        "record_values": list(store.records),
        "status": "timeout" if timed_out else "completed",
    }


def _run_arm_a(
    variant: str,
    arm_root: Path,
    home: Path,
    queue_script: Path,
    fingerprints: Mapping[str, str],
) -> dict[str, Any]:
    handoff = arm_root / "handoff"
    request = _scenario_request(variant)
    batch = [
        {
            "task_id": str(request["goal_id"]),
            "title": str(request["title"]),
            "repo": "fictional/local",
            "paths": list(
                dict.fromkeys(
                    path
                    for unit in request["work_units"]
                    for path in unit.get("paths", [])
                )
            ),
            "owned_resources": list(
                dict.fromkeys(
                    resource
                    for unit in request["work_units"]
                    for resource in unit.get("owned_resources", [])
                )
            ),
            "acceptance": request["acceptance"],
        }
    ]
    cli_ms = 0.0
    _, elapsed = _timed_queue_command(
        queue_script, home, handoff, "enqueue", "--batch-json", json.dumps(batch)
    )
    cli_ms += elapsed
    wave, elapsed = _timed_queue_command(
        queue_script,
        home,
        handoff,
        "next-wave",
        "--mark-in-progress",
        "--max-workers",
        "1" if variant == "S2_tight_budget" else "2",
    )
    cli_ms += elapsed
    store = _LocalStore(arm_root / "outputs", variant)
    store.start_timer()
    raw_tasks = list(wave["wave"])
    scenario_unit_ids = [
        str(unit["unit_id"]) for unit in request["work_units"]
    ]
    mapped_tasks = [
        {**dict(task), "unit_ids": list(scenario_unit_ids)}
        for task in raw_tasks
    ]
    store.collisions += _concurrent_wave_collisions(mapped_tasks)
    statuses, task_elapsed_ms = _execute_wave(
        store,
        mapped_tasks,
        variant,
        max_workers=min(2, max(1, len(mapped_tasks))),
    )
    status = statuses[0] if statuses else "done"
    if variant.startswith("S3_"):
        _, step_elapsed = _timed_queue_command(
            queue_script,
            home,
            handoff,
            "steer",
            "--task-id",
            "S3",
            "--message",
            "Add timeout parameter and exception handler",
        )
        cli_ms += step_elapsed
        queue = json.loads((handoff / "queue.json").read_text(encoding="utf-8"))
        active = next(
            task for task in queue["tasks"] if str(task["task_id"]) == "S3"
        )
        if not active.get("inputs"):
            raise RuntimeError("Arm A steer did not record an input on active S3")
        if any(str(task["task_id"]) != "S3" for task in queue["tasks"]):
            raise RuntimeError("Arm A steer unexpectedly queued a separate follow-up")
        _, followup_elapsed = _execute_wave(
            store,
            [{**mapped_tasks[0], "unit_ids": ["timeout"]}],
            variant,
            max_workers=1,
        )
        task_elapsed_ms += followup_elapsed
    _, elapsed = _timed_queue_command(
        queue_script,
        home,
        handoff,
        "set-status",
        "--task-id",
        str(request["goal_id"]),
        "--status",
        status,
    )
    cli_ms += elapsed
    return _trial_record(
        arm="A",
        variant=variant,
        store=store,
        dispatched=len(mapped_tasks),
        peak_concurrency=1,
        timed_out=status == "blocked" and variant == "S1_timeout",
        elapsed_ms=task_elapsed_ms,
        cli_orchestration_ms=cli_ms,
        fingerprints=fingerprints,
        wave_ids=[str(task["task_id"]) for task in wave["wave"]],
        executed_tasks=mapped_tasks,
    )


def _run_arm_b(
    variant: str,
    arm_root: Path,
    home: Path,
    queue_script: Path,
    fingerprints: Mapping[str, str],
) -> dict[str, Any]:
    handoff = arm_root / "handoff"
    request = _scenario_request(variant)
    cli_ms = 0.0
    _, elapsed = _timed_queue_command(
        queue_script,
        home,
        handoff,
        "plan",
        "--request-json",
        json.dumps(request),
        "--apply",
    )
    cli_ms += elapsed
    store = _LocalStore(arm_root / "outputs", variant)
    execution_ms = 0.0
    dispatched = 0
    peak = 0
    wave_ids: list[str] = []
    executed_tasks: list[Mapping[str, Any]] = []
    timed_out = False
    max_iterations = 12
    timer_started = False
    for _ in range(max_iterations):
        wave, elapsed = _timed_queue_command(
            queue_script,
            home,
            handoff,
            "next-wave",
            "--mark-in-progress",
            "--max-workers",
            "1" if variant == "S2_tight_budget" else "2",
        )
        cli_ms += elapsed
        tasks = wave.get("wave", [])
        if not tasks:
            break
        if not timer_started:
            store.start_timer()
            timer_started = True
        store.collisions += _concurrent_wave_collisions(tasks)
        max_workers = 1 if variant == "S2_tight_budget" else min(2, len(tasks))
        peak = max(peak, max_workers)
        statuses, wave_elapsed = _execute_wave(
            store,
            tasks,
            variant,
            max_workers=max_workers,
        )
        execution_ms += wave_elapsed
        for task, status in zip(tasks, statuses):
            executed_tasks.append(task)
            dispatched += 1
            wave_ids.append(str(task["task_id"]))
            if variant.startswith("S3_") and str(task["task_id"]) == "import":
                _, step_elapsed = _timed_queue_command(
                    queue_script,
                    home,
                    handoff,
                    "steer",
                    "--queue-followup",
                    "--followup-task-id",
                    "FOLLOWUP-catalog",
                    "--followup-title",
                    "Add catalog timeout and exception handler",
                    "--owned-resources",
                    "sync_pipeline",
                    "--paths",
                    "tools/catalog-timeout.py",
                    "--checkpoint-strategy",
                    "idempotent_checkpoint_replay",
                    "--message",
                    "Queue the mid-flight addition",
                )
                cli_ms += step_elapsed
            if status == "blocked" and variant == "S1_timeout":
                timed_out = True
            _, step_elapsed = _timed_queue_command(
                queue_script,
                home,
                handoff,
                "set-status",
                "--task-id",
                str(task["task_id"]),
                "--status",
                status,
            )
            cli_ms += step_elapsed
        if timed_out:
            continue
    return _trial_record(
        arm="B",
        variant=variant,
        store=store,
        dispatched=dispatched,
        peak_concurrency=peak,
        timed_out=timed_out,
        elapsed_ms=execution_ms,
        cli_orchestration_ms=cli_ms,
        fingerprints=fingerprints,
        wave_ids=wave_ids,
        executed_tasks=executed_tasks,
    )


def run_deterministic_variant(
    variant: str,
    *,
    baseline_ref: str = DEFAULT_BASELINE_REF,
    baseline_repo: Path | None = None,
    registry: MetricRegistry | None = None,
) -> dict[str, Any]:
    if variant not in _VARIANTS:
        raise ValueError(f"Unknown variant: {variant}")
    with tempfile.TemporaryDirectory(prefix=f"rsi-tl-{variant}-") as raw:
        isolated = Path(raw)
        isolated.chmod(0o700)
        home = isolated / "home"
        home.mkdir(mode=0o700)
        arm_a_root = isolated / "arm-a"
        arm_b_root = isolated / "arm-b"
        arm_a_root.mkdir(mode=0o700)
        arm_b_root.mkdir(mode=0o700)
        (home / "a").mkdir(mode=0o700)
        (home / "b").mkdir(mode=0o700)
        fingerprints_a = _extract_arm_a(
            baseline_ref,
            arm_a_root,
            baseline_repo=baseline_repo,
        )
        fingerprints_b = _candidate_fingerprints()
        trial_a = _run_arm_a(
            variant,
            arm_a_root,
            home / "a",
            arm_a_root / "skills" / "team-lead" / "scripts" / "goal-queue.py",
            fingerprints_a,
        )
        trial_b = _run_arm_b(
            variant,
            arm_b_root,
            home / "b",
            _CANDIDATE_QUEUE,
            fingerprints_b,
        )
    result = {
        "comparison": compare_paired_trials(trial_a, trial_b, registry=registry),
        "trials": {"A": trial_a, "B": trial_b},
    }
    audit = PrivacyGuard().audit_payload(result)
    if not audit.ok:
        raise ValueError("privacy audit failed: " + ", ".join(audit.violations))
    return result


def _validate_real_model_plan(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("real-model plan must be an object")
    allowed = {
        "model",
        "session_id",
        "prompt_sha256",
        "wall_time_ms",
        "token_usage",
        "exit_status",
        "tasks",
        "arm",
        "scenario_id",
        "variant",
        "notes",
        "policy_version",
        "order",
        "pair_id",
    }
    unknown = set(value) - allowed
    if unknown:
        raise ValueError("real-model plan contains non-allowlisted fields: " + ", ".join(sorted(unknown)))
    if not isinstance(value.get("tasks"), list):
        raise ValueError("real-model plan tasks must be a list")
    for task in value["tasks"]:
        if not isinstance(task, Mapping) or set(task) - {
            "task_id",
            "title",
            "repo",
            "paths",
            "owned_resources",
            "depends_on",
            "role",
            "checkpoint_strategy",
            "acceptance",
            "unit_ids",
        }:
            raise ValueError("real-model task contains non-allowlisted fields")
    return value


def load_real_model_plans(path: Path) -> list[Mapping[str, Any]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    values = raw.get("plans") if isinstance(raw, Mapping) else raw
    if not isinstance(values, list):
        raise ValueError("real-model plans JSON must be a list or {plans: [...]}")
    if len(values) > 6:
        raise ValueError("real-model plan cap is six trials")
    return [_validate_real_model_plan(value) for value in values]


def _captured_task_units(task: Mapping[str, Any]) -> dict[str, Any]:
    mapped = dict(task)
    unit_ids = list(
        dict.fromkeys(
            str(unit_id)
            for unit_id in (mapped.get("unit_ids") or [])
            if str(unit_id).strip()
        )
    )
    task_id = str(mapped.get("task_id") or "").lower()
    if not unit_ids:
        if "local" in task_id or "patrol" in task_id:
            unit_ids.append("local")
        elif "research" in task_id or "explor" in task_id:
            unit_ids.append("research")
        elif "batch" in task_id or "import" in task_id:
            unit_ids.append("import")
        elif "registry" in task_id:
            unit_ids.append("registry")
        elif "schema" in task_id:
            unit_ids.append("schema")
        elif "followup" in task_id or "timeout" in task_id:
            unit_ids.append("FOLLOWUP-catalog")
    mapped["unit_ids"] = unit_ids
    return mapped


def _run_real_model_trial(
    plan: Mapping[str, Any],
    *,
    baseline_ref: str,
    baseline_repo: Path | None = None,
) -> dict[str, Any]:
    arm = str(plan.get("arm") or "").upper()
    if arm not in {"A", "B"}:
        raise ValueError("real-model plan arm must be A or B")
    variant = str(
        plan.get("variant")
        or {
            "S1": "S1_timeout",
            "S2": "S2_nominal",
            "S3": "S3_steer_interrupt_replay",
        }.get(str(plan.get("scenario_id")), "S2_nominal")
    )
    if variant not in _VARIANTS:
        raise ValueError(f"real-model plan has unsupported variant: {variant}")
    with tempfile.TemporaryDirectory(prefix=f"rsi-model-{arm}-") as raw:
        isolated = Path(raw)
        isolated.chmod(0o700)
        home = isolated / "home"
        home.mkdir(mode=0o700)
        root = isolated / f"arm-{arm.lower()}"
        root.mkdir(mode=0o700)
        if arm == "A":
            fingerprints = _extract_arm_a(
                baseline_ref,
                root,
                baseline_repo=baseline_repo,
            )
            queue_script = (
                root
                / "skills"
                / "team-lead"
                / "scripts"
                / "goal-queue.py"
            )
        else:
            fingerprints = _candidate_fingerprints()
            queue_script = _CANDIDATE_QUEUE
        handoff = root / "handoff"
        raw_tasks = [dict(task) for task in plan["tasks"]]
        explorer_write_violations = sum(
            1
            for task in raw_tasks
            if task.get("role") == "explorer"
            and (task.get("paths") or task.get("owned_resources"))
        )
        queue_tasks = [
            {
                **task,
                **(
                    {"paths": [], "owned_resources": []}
                    if task.get("role") == "explorer"
                    and (task.get("paths") or task.get("owned_resources"))
                    else {}
                ),
            }
            for task in raw_tasks
        ]
        queued_by_id = {
            str(task.get("task_id") or ""): task
            for task in queue_tasks
        }
        cli_ms = 0.0
        _, elapsed = _timed_queue_command(
            queue_script,
            home,
            handoff,
            "enqueue",
            "--batch-json",
            json.dumps(queue_tasks),
        )
        cli_ms += elapsed
        store = _LocalStore(root / "outputs", variant)
        store.explorer_writes = explorer_write_violations
        execution_ms = 0.0
        dispatched = 0
        peak = 0
        wave_ids: list[str] = []
        executed_tasks: list[Mapping[str, Any]] = []
        timed_out = str(plan.get("exit_status")) == "timeout"
        timer_started = False
        for _ in range(max(20, len(plan["tasks"]) + 2)):
            wave, elapsed = _timed_queue_command(
                queue_script,
                home,
                handoff,
                "next-wave",
                "--mark-in-progress",
                "--max-workers",
                "2",
            )
            cli_ms += elapsed
            tasks = wave["wave"]
            wave = tasks
            if not wave:
                break
            if not timer_started:
                store.start_timer()
                timer_started = True
            mapped_wave = []
            for task in wave:
                mapped = dict(task)
                planned_task = queued_by_id.get(str(task.get("task_id") or ""), {})
                if arm == "A" and planned_task.get("unit_ids"):
                    mapped["unit_ids"] = list(planned_task["unit_ids"])
                mapped_wave.append(_captured_task_units(mapped))
            store.collisions += _concurrent_wave_collisions(mapped_wave)
            max_workers = min(2, len(wave))
            peak = max(peak, max_workers)
            statuses, wave_elapsed = _execute_wave(
                store,
                mapped_wave,
                variant,
                max_workers=max_workers,
            )
            execution_ms += wave_elapsed
            for task, mapped, status in zip(wave, mapped_wave, statuses):
                executed_tasks.append(mapped)
                dispatched += 1
                wave_ids.append(str(task["task_id"]))
                if status == "blocked" and variant == "S1_timeout":
                    timed_out = True
                _, step_elapsed = _timed_queue_command(
                    queue_script,
                    home,
                    handoff,
                    "set-status",
                    "--task-id",
                    str(task["task_id"]),
                    "--status",
                    status,
                )
                cli_ms += step_elapsed
        captured_wall = plan.get("wall_time_ms")
        trial = _trial_record(
            arm=arm,
            variant=variant,
            store=store,
            dispatched=dispatched,
            peak_concurrency=peak,
            timed_out=timed_out,
            elapsed_ms=execution_ms,
            cli_orchestration_ms=cli_ms + float(captured_wall or 0),
            fingerprints=fingerprints,
            wave_ids=wave_ids,
            executed_tasks=executed_tasks,
        )
        trial["provenance"] = {
            "measured": True,
            "deterministic_executor": True,
            "real_model": True,
            "synthetic_fault": variant.startswith(("S1_", "S3_")),
        }
        token_usage = plan.get("token_usage")
        cli_usage: dict[str, int | float] = {}
        if isinstance(token_usage, Mapping):
            cli_usage = {
                str(key): value
                for key, value in token_usage.items()
                if _is_safe_number(value)
            }
            declared_total = next(
                (
                    token_usage[key]
                    for key in ("total_tokens", "totalTokens")
                    if _is_safe_number(token_usage.get(key))
                ),
                None,
            )
            token_values = [
                token_usage[key]
                for key in _TOKEN_USAGE_KEYS
                if key in token_usage and _is_safe_number(token_usage[key])
            ]
            if declared_total is not None:
                trial["token_usage_total"] = int(declared_total)
                trial["metric_statuses"]["token_usage_total"] = "measured"
            elif token_values:
                trial["token_usage_total"] = sum(int(value) for value in token_values)
                trial["metric_statuses"]["token_usage_total"] = "measured"
        elif isinstance(token_usage, int) and not isinstance(token_usage, bool):
            trial["token_usage_total"] = int(token_usage)
            trial["metric_statuses"]["token_usage_total"] = "measured"
        capture = {
            "model": str(plan.get("model") or "unknown"),
            "session_ref_sha256": _digest(
                str(plan.get("session_id") or "").encode("utf-8")
            ),
            "prompt_sha256": str(plan.get("prompt_sha256") or ""),
            "exit_status": str(plan.get("exit_status") or "unknown"),
        }
        if cli_usage:
            capture["cli_usage"] = cli_usage
        trial["capture"] = capture
        return trial


def run_real_model_plans(
    path: Path,
    *,
    baseline_ref: str = DEFAULT_BASELINE_REF,
    baseline_repo: Path | None = None,
    registry: MetricRegistry | None = None,
) -> dict[str, Any]:
    plans = load_real_model_plans(path)
    trials = [
        _run_real_model_trial(
            plan,
            baseline_ref=baseline_ref,
            baseline_repo=baseline_repo,
        )
        for plan in plans
    ]
    by_variant: dict[str, dict[str, dict[str, Any]]] = {}
    for trial in trials:
        by_variant.setdefault(str(trial["variant"]), {})[str(trial["arm"])] = trial
    comparisons = [
        {
            "variant": variant,
            "comparison": compare_paired_trials(pair["A"], pair["B"], registry=registry),
        }
        for variant, pair in sorted(by_variant.items())
        if set(pair) == {"A", "B"}
    ]
    return {"trials": trials, "paired_comparisons": comparisons}


def _load_extra_metric(spec: str) -> Any:
    module_name, separator, factory_name = spec.partition(":")
    if not separator or not module_name or not factory_name:
        raise ValueError("--extra-metric-module must be module:factory")
    factory = getattr(importlib.import_module(module_name), factory_name)
    plugin = factory() if callable(factory) else factory
    return plugin


def run_deterministic_suite(
    *,
    baseline_ref: str = DEFAULT_BASELINE_REF,
    baseline_repo: Path | None = None,
    extra_metric_factory: str | None = None,
    real_model_plans_path: Path | None = None,
) -> dict[str, Any]:
    registry = MetricRegistry.default()
    if extra_metric_factory:
        registry.register(_load_extra_metric(extra_metric_factory))
    comparisons = [
        run_deterministic_variant(
            variant,
            baseline_ref=baseline_ref,
            baseline_repo=baseline_repo,
            registry=registry,
        )
        for variant in _VARIANTS
    ]
    real_model_results: dict[str, Any] = {"trials": [], "paired_comparisons": []}
    if real_model_plans_path:
        real_model_results = run_real_model_plans(
            real_model_plans_path,
            baseline_ref=baseline_ref,
            baseline_repo=baseline_repo,
            registry=registry,
        )
    payload: dict[str, Any] = {
        "schema_version": 1,
        "baseline_ref": baseline_ref,
        "policy_version": "tl-orchestration-v2",
        "deterministic_trials": comparisons,
        "real_model_trials": real_model_results["trials"],
        "real_model_paired_comparisons": real_model_results["paired_comparisons"],
        "real_model_execution": (
            "validated captures executed through isolated Arm A/B queues; no LLM called"
            if real_model_plans_path
            else "not_requested"
        ),
    }
    return payload


def run_suite(
    *,
    baseline_ref: str = DEFAULT_BASELINE_REF,
    baseline_repo: Path | None = None,
    extra_metric_factory: str | None = None,
    real_model_plans_path: Path | None = None,
) -> dict[str, Any]:
    return run_deterministic_suite(
        baseline_ref=baseline_ref,
        baseline_repo=baseline_repo,
        extra_metric_factory=extra_metric_factory,
        real_model_plans_path=real_model_plans_path,
    )


def _render_suite_markdown(report: Mapping[str, Any]) -> str:
    chunks = ["# TL Policy A/B Deterministic Suite", ""]
    for trial in report.get("deterministic_trials", []):
        chunks.append(render_comparison_markdown(trial["comparison"]))
    if report.get("real_model_trials") or report.get("real_model_paired_comparisons"):
        chunks.extend(
            [
                "## Real-model captures",
                "",
                f"- Validated and locally executed trial plans: {len(report['real_model_trials'])}",
                "- Captures are data; the harness did not call an LLM.",
            ]
        )
        for item in report.get("real_model_paired_comparisons", []):
            chunks.extend(
                [
                    "",
                    f"### Real-Model Pair: {item['variant']}",
                    "",
                    render_comparison_markdown(item["comparison"]),
                ]
            )
    return "\n".join(chunks)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", default=DEFAULT_BASELINE_REF)
    parser.add_argument("--baseline-repo", type=Path)
    parser.add_argument("--variant", choices=_VARIANTS, default=None)
    parser.add_argument("--real-model-plans-json", type=Path)
    parser.add_argument("--extra-metric-module")
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.variant:
        registry = MetricRegistry.default()
        if args.extra_metric_module:
            registry.register(_load_extra_metric(args.extra_metric_module))
        result = run_deterministic_variant(
            args.variant,
            baseline_ref=args.baseline_ref,
            baseline_repo=args.baseline_repo,
            registry=registry,
        )
        report = result["comparison"]
        markdown = render_comparison_markdown(report)
    else:
        report = run_deterministic_suite(
            baseline_ref=args.baseline_ref,
            baseline_repo=args.baseline_repo,
            extra_metric_factory=args.extra_metric_module,
            real_model_plans_path=args.real_model_plans_json,
        )
        markdown = _render_suite_markdown(report)
    if args.json_out:
        write_comparison_json(args.json_out, report)
    if args.markdown_out:
        write_comparison_markdown(args.markdown_out, markdown)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
