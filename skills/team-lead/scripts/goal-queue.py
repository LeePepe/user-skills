#!/usr/bin/env python3
"""Atomic file-locked Goal task queue manager for Batch Mode (Posture 1) and Hot-Append (Posture 3).

Synchronizes `<handoff-dir>/queue.json` and `<handoff-dir>/ledger.md` under an
exclusive `fcntl.flock` lock on `<handoff-dir>/.queue.lock` so Domain Bots
(`Joy`, `Atlas`, `flower`, etc.) and `TL` can safely enqueue and drain tasks
concurrently without launching duplicate TLs or colliding on owned paths.
"""

from __future__ import annotations

import argparse
import contextlib
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import time
from typing import Any, Iterator, Mapping, Sequence

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))
_REPO_ROOT = _SCRIPT_DIR.parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
_RSI_ROOT = _REPO_ROOT / "packages" / "rsi"
if str(_RSI_ROOT) not in sys.path:
    sys.path.insert(0, str(_RSI_ROOT))
from skill_runtime.cli_contract import SelfDisclosingArgumentParser  # noqa: E402
from rsi_evolution.runtime_telemetry import (  # noqa: E402
    BudgetCheckpointTracker,
    deduplicate_records,
)

try:
    from feedback_guard import (
        FEEDBACK_VALIDATION_LEGACY,
        FEEDBACK_VALIDATION_VERIFIED,
        TRACKED_TASK_FIELDS,
        attach_task_mapping,
        mapping_pairs,
        parse_json_argument,
        validate_completion_evidence,
        validate_feedback_manifest,
        validate_manifest_preserves_original_entries,
    )
except ModuleNotFoundError as exc:
    if exc.name != "feedback_guard":
        raise
    _helper_spec = importlib.util.spec_from_file_location(
        "_goal_queue_feedback_guard",
        Path(__file__).with_name("feedback_guard.py"),
    )
    if _helper_spec is None or _helper_spec.loader is None:
        raise ImportError("Unable to load sibling feedback_guard.py") from exc
    _helper_module = importlib.util.module_from_spec(_helper_spec)
    _helper_spec.loader.exec_module(_helper_module)
    FEEDBACK_VALIDATION_LEGACY = _helper_module.FEEDBACK_VALIDATION_LEGACY
    FEEDBACK_VALIDATION_VERIFIED = _helper_module.FEEDBACK_VALIDATION_VERIFIED
    TRACKED_TASK_FIELDS = _helper_module.TRACKED_TASK_FIELDS
    attach_task_mapping = _helper_module.attach_task_mapping
    mapping_pairs = _helper_module.mapping_pairs
    parse_json_argument = _helper_module.parse_json_argument
    validate_completion_evidence = _helper_module.validate_completion_evidence
    validate_feedback_manifest = _helper_module.validate_feedback_manifest
    validate_manifest_preserves_original_entries = (
        _helper_module.validate_manifest_preserves_original_entries
    )

try:
    from state_store import Later, connect as connect_state, enqueue_effect, sync_to_sqlite, transaction as state_transaction
except ModuleNotFoundError as exc:
    if exc.name != "state_store":
        raise
    _state_spec = importlib.util.spec_from_file_location(
        "_goal_queue_state_store",
        Path(__file__).with_name("state_store.py"),
    )
    if _state_spec is None or _state_spec.loader is None:
        raise ImportError("Unable to load sibling state_store.py") from exc
    _state_module = importlib.util.module_from_spec(_state_spec)
    _state_spec.loader.exec_module(_state_module)
    Later = _state_module.Later
    connect_state = _state_module.connect
    enqueue_effect = _state_module.enqueue_effect
    sync_to_sqlite = _state_module.sync_to_sqlite
    state_transaction = _state_module.transaction


VALID_STATUSES: tuple[str, ...] = (
    "planned",
    "ready",
    "in_progress",
    "in_review",
    "changes_requested",
    "handback",
    "done",
    "blocked",
    "cancelled",
)
ACTIVE_STATUSES: frozenset[str] = frozenset(
    {"in_progress", "in_review", "changes_requested"}
)
LIVE_STEER_STATUSES: frozenset[str] = ACTIVE_STATUSES
PENDING_STATUSES: frozenset[str] = frozenset({"planned", "ready"})
TERMINAL_STATUSES: frozenset[str] = frozenset({"done", "cancelled"})
EVENT_ID_RE: re.Pattern[str] = re.compile(r"\bid=E(\d+)\b")
SPEC_SHA_RE: re.Pattern[str] = re.compile(r"^[0-9a-fA-F]{40,64}$")
PR_JOIN_KEY_RE: re.Pattern[str] = re.compile(r"^[^\s|#]+#[1-9][0-9]*@[0-9a-fA-F]{40,64}$")
GLOB_META_RE: re.Pattern[str] = re.compile(r"[*?\[\]]")
INPUT_SYSTEM_FIELDS: frozenset[str] = frozenset(
    {"status", "pr", "note", "superseded_by", "auto_depends_on", "mandate"}
)
FEEDBACK_INPUT_FIELDS: frozenset[str] = frozenset(
    {"feedback_ids", "acceptance_mapping", "common_root_cause_evidence"}
)


def _maybe_notify(handoff_dir: Path) -> None:
    enabled = os.environ.get("GTT_AUTO_NOTIFY") == "1"
    config: dict[str, Any] = {}
    config_path = Path("~/.config/aidata-sync/config.json").expanduser()
    if not enabled and config_path.is_file():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            enabled = bool(isinstance(config, dict) and config.get("auto_notify"))
        except (OSError, ValueError, json.JSONDecodeError):
            enabled = False
    if not enabled:
        return
    sync_dir = config.get("sync_state_dir") if isinstance(config, dict) else None
    target = str(sync_dir or Path("~/.config/aidata-sync").expanduser())
    exporter = Path(__file__).with_name("gtt-telemetry-export.py")
    try:
        subprocess.Popen(
            [sys.executable, str(exporter), "--sync-state-dir", target, "--notify"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def _linear_key_configured() -> bool:
    if os.environ.get("LINEAR_API_KEY", "").strip():
        return True
    for path in (
        Path(os.environ.get("GTT_LINEAR_CREDENTIALS_FILE", "~/.config/linear/credentials.json")).expanduser(),
        Path(os.environ.get("CLIP_HOME", "~/.clip")).expanduser() / "linear" / "credentials.json",
    ):
        if path.is_file() and not path.is_symlink() and not path.parent.is_symlink():
            return True
    key_pattern = re.compile(r"^\s*(?:export\s+)?LINEAR_API_KEY\s*=\s*['\"]?([^'\"#\s]+)", re.MULTILINE)
    for path in (Path("~/.zshenv").expanduser(), Path("~/.zshrc").expanduser()):
        try:
            if key_pattern.search(path.read_text(encoding="utf-8")):
                return True
        except OSError:
            continue
    return False


def _is_isolated_handoff_dir(handoff_dir: Path) -> bool:
    resolved = handoff_dir.expanduser().resolve()
    isolated_roots = (
        Path("/tmp"),
        Path("/private/tmp"),
        Path("/var/folders"),
        Path("/private/var/folders"),
    )
    if any(resolved == root or root in resolved.parents for root in isolated_roots):
        return True
    if any(part.lower().startswith(("tmp", ".tmp")) for part in resolved.parts):
        return True
    return resolved.parent.name != "handoff"


def _maybe_linear_sync(handoff_dir: Path) -> None:
    mode = os.environ.get("GTT_LINEAR_MODE", "").strip().lower()
    if mode == "off" or os.environ.get("GTT_LINEAR_SYNC") == "0":
        return
    if _is_isolated_handoff_dir(handoff_dir) and os.environ.get("GTT_LINEAR_SYNC") != "1" and mode not in {"observe", "auto"}:
        return
    if mode != "observe" and not _linear_key_configured():
        return
    syncer = Path(__file__).with_name("linear-sync.py")
    command = [sys.executable, str(syncer), "sync-ledger", "--handoff-dir", str(handoff_dir), "--quiet"]
    if mode in {"observe", "auto"}:
        command.extend(["--mode", mode])
    try:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def _maybe_gc_task(handoff_dir: Path, task: Mapping[str, Any]) -> None:
    if os.environ.get("GTT_WORKTREE_GC") == "0":
        return
    if _is_isolated_handoff_dir(handoff_dir) and os.environ.get("GTT_WORKTREE_GC") != "1":
        return
    repo = str(task.get("repo") or "").strip()
    worktree = str(task.get("worktree") or "").strip()
    branch = str(task.get("branch") or "").strip()
    pr = str(task.get("pr") or "").strip()
    if not repo or not any((worktree, branch, pr)):
        return
    script = Path(__file__).with_name("git-gc.py")
    command = [sys.executable, str(script), "task-clean", "--repo", repo, "--handoff-dir", str(handoff_dir),
               "--task-id", str(task.get("task_id") or "")]
    if worktree:
        command.extend(["--worktree", worktree])
    if branch:
        command.extend(["--branch", branch])
    if pr:
        command.extend(["--pr", pr])
    try:
        subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError:
        pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    if not path.is_file():
        return ""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mandate_for(handoff_dir: Path, task_id: str, brief: str, paths: Sequence[str], spec: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "mandate_id": f"md_{task_id.lower()}",
        "strength": str(spec.get("strength") or "explicit"),
        "spec_sha": _sha256_file(handoff_dir / "spec.md"),
        "brief_sha": _sha256_file(handoff_dir / brief),
        "owned_paths": list(paths),
        "matched_rules": ["explicit_owner_request"],
        "rulings": [],
        "accepted_at": _now_iso(),
    }


def _revalidate_mandate(handoff_dir: Path, task: dict[str, Any]) -> tuple[bool, str]:
    mandate = task.get("mandate")
    if not isinstance(mandate, dict):
        return True, ""
    expected_spec = str(mandate.get("spec_sha") or "")
    current_spec = _sha256_file(handoff_dir / "spec.md")
    if expected_spec and current_spec != expected_spec:
        return False, f"spec_sha drift detected ({expected_spec[:8]} -> {current_spec[:8]}); run ack-spec"
    expected_brief = str(mandate.get("brief_sha") or "")
    current_brief = _sha256_file(handoff_dir / str(task.get("brief") or ""))
    if expected_brief and current_brief != expected_brief:
        return False, f"brief_sha drift detected ({expected_brief[:8]} -> {current_brief[:8]}); run ack-spec"
    return True, ""


def _max_workers(queue_data: Mapping[str, Any], args: argparse.Namespace | None = None) -> int | None:
    raw = getattr(args, "max_workers", None) if args is not None else None
    if raw is None:
        raw = queue_data.get("max_workers")
    if raw is None:
        raw = os.environ.get("GTT_MAX_WORKERS")
    if raw in (None, "", 0):
        return None
    value = int(raw)
    if value < 1:
        raise ValueError("max-workers must be at least 1")
    return value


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


def _sanitize_field(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").replace("|", "/").strip()


def _ensure_safe_dir(raw_dir: str | Path) -> Path:
    """Validate handoff directory against path traversal and symlinks."""
    raw_path = Path(raw_dir).expanduser()
    if ".." in raw_path.parts:
        raise ValueError(f"Refusing path traversal in handoff directory: {raw_dir}")

    current = raw_path
    checked: list[Path] = []
    while True:
        checked.append(current)
        if current.exists() or current.is_symlink():
            break
        parent = current.parent
        if parent == current:
            break
        current = parent

    for candidate in checked:
        if candidate.is_symlink():
            raise ValueError(f"Refusing symlinked path in handoff directory hierarchy: {candidate}")

    raw_path.mkdir(parents=True, exist_ok=True)
    if raw_path.is_symlink():
        raise ValueError(f"Refusing symlinked handoff directory: {raw_path}")

    resolved = raw_path.resolve()
    for child_name in (".queue.lock", "queue.json", "ledger.md"):
        child = resolved / child_name
        if child.is_symlink():
            raise ValueError(f"Refusing symlinked queue artifact: {child}")

    return resolved


def _atomic_write_text(directory: Path, filename: str, content: str) -> None:
    target = directory / filename
    if target.is_symlink():
        raise ValueError(f"Refusing to write to symlink: {target}")
    tmp_path = directory / f".{filename}.tmp.{os.getpid()}"
    if tmp_path.is_symlink():
        raise ValueError(f"Refusing symlinked temporary file: {tmp_path}")
    try:
        tmp_path.write_text(content, encoding="utf-8")
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


@contextlib.contextmanager
def _queue_lock(handoff_dir: Path) -> Iterator[None]:
    lock_path = handoff_dir / ".queue.lock"
    if lock_path.is_symlink():
        raise ValueError(f"Refusing symlinked lock file: {lock_path}")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(lock_path), flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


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


def _normalize_path_pattern(pattern: str) -> str:
    cleaned = pattern.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip("/")
    return cleaned or "*"


def _static_prefix_segments(pattern: str) -> tuple[list[str], bool]:
    """Return path segments before the first glob metacharacter and whether globbing exists."""
    norm = _normalize_path_pattern(pattern)
    if norm in ("*", "**"):
        return ([], True)
    segments = [seg for seg in norm.split("/") if seg]
    static: list[str] = []
    has_glob = False
    for seg in segments:
        if GLOB_META_RE.search(seg):
            has_glob = True
            break
        static.append(seg)
    return (static, has_glob)


def _single_path_overlap(pat_a: str, pat_b: str) -> bool:
    norm_a = _normalize_path_pattern(pat_a)
    norm_b = _normalize_path_pattern(pat_b)
    if norm_a in ("*", "**") or norm_b in ("*", "**"):
        return True
    if norm_a == norm_b:
        return True
    if fnmatch.fnmatchcase(norm_a, norm_b) or fnmatch.fnmatchcase(norm_b, norm_a):
        return True

    static_a, glob_a = _static_prefix_segments(norm_a)
    static_b, glob_b = _static_prefix_segments(norm_b)

    if not glob_a and not glob_b:
        min_len = min(len(static_a), len(static_b))
        return static_a[:min_len] == static_b[:min_len]

    if not static_a or not static_b:
        if (not static_a and norm_a.startswith("**/")) or (not static_b and norm_b.startswith("**/")):
            tail_a = norm_a.removeprefix("**/")
            tail_b = norm_b.removeprefix("**/")
            return (
                fnmatch.fnmatchcase(norm_b.split("/")[-1], tail_a)
                or fnmatch.fnmatchcase(norm_a.split("/")[-1], tail_b)
                or fnmatch.fnmatchcase(norm_b, tail_a)
                or fnmatch.fnmatchcase(norm_a, tail_b)
            )
        return not static_a or not static_b

    min_static = min(len(static_a), len(static_b))
    if static_a[:min_static] != static_b[:min_static]:
        return False

    if len(static_a) < len(static_b) and glob_a:
        suffix_a = "/".join(norm_a.split("/")[len(static_a) :])
        rem_b = "/".join(norm_b.split("/")[len(static_a) :])
        if suffix_a in ("*", "**") or suffix_a.startswith("**/"):
            return True
        return fnmatch.fnmatchcase(rem_b, suffix_a)

    if len(static_b) < len(static_a) and glob_b:
        suffix_b = "/".join(norm_b.split("/")[len(static_b) :])
        rem_a = "/".join(norm_a.split("/")[len(static_b) :])
        if suffix_b in ("*", "**") or suffix_b.startswith("**/"):
            return True
        return fnmatch.fnmatchcase(rem_a, suffix_b)

    if len(static_a) == len(static_b) and glob_a and glob_b:
        rem_a = "/".join(norm_a.split("/")[len(static_a) :])
        rem_b = "/".join(norm_b.split("/")[len(static_b) :])
        if rem_a in ("*", "**") or rem_b in ("*", "**"):
            return True
        return fnmatch.fnmatchcase(rem_a, rem_b) or fnmatch.fnmatchcase(rem_b, rem_a)

    return True


def _paths_overlap(paths_a: Sequence[str], paths_b: Sequence[str]) -> bool:
    eff_a = [_normalize_path_pattern(p) for p in paths_a if p.strip()] or ["*"]
    eff_b = [_normalize_path_pattern(p) for p in paths_b if p.strip()] or ["*"]
    for pat_a in eff_a:
        for pat_b in eff_b:
            if _single_path_overlap(pat_a, pat_b):
                return True
    return False


def _tasks_conflict(task_a: dict[str, Any], task_b: dict[str, Any]) -> bool:
    repo_a = str(task_a.get("repo") or "").strip()
    repo_b = str(task_b.get("repo") or "").strip()
    if repo_a != repo_b:
        return False
    paths_a = task_a.get("paths") or []
    paths_b = task_b.get("paths") or []
    return _paths_overlap(paths_a, paths_b)


def _load_queue(handoff_dir: Path) -> dict[str, Any]:
    queue_path = handoff_dir / "queue.json"
    if not queue_path.exists():
        return {"goal": handoff_dir.name, "version": 1, "tasks": []}
    data = json.loads(queue_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise ValueError(f"Corrupt queue.json in {handoff_dir}")
    return data


def _feedback_validation(
    queue_data: dict[str, Any],
    tasks: Sequence[dict[str, Any]],
) -> tuple[str, dict[str, dict[str, Any]] | None]:
    has_task_metadata = any(
        any(field in task for field in TRACKED_TASK_FIELDS)
        for task in tasks
    )
    manifest_present = "feedback_manifest" in queue_data
    manifest = queue_data.get("feedback_manifest")
    if not manifest_present and not has_task_metadata:
        return FEEDBACK_VALIDATION_LEGACY, None
    if manifest is None:
        raise ValueError("tracked feedback queue requires a non-null feedback_manifest")
    mappings = validate_feedback_manifest(manifest, tasks)
    return FEEDBACK_VALIDATION_VERIFIED, mappings


def _dependency_satisfied(
    task: dict[str, Any],
    dependency_id: str,
    tasks_by_id: dict[str, dict[str, Any]],
) -> bool:
    dependency = tasks_by_id.get(dependency_id)
    if dependency is None:
        return False
    status = str(dependency.get("status"))
    if status == "done":
        return True
    if status != "cancelled":
        return False
    auto_dependencies = {
        str(item)
        for item in (task.get("auto_depends_on") or [])
        if str(item).strip()
    }
    if dependency_id in auto_dependencies:
        return True

    visited: set[str] = set()
    current = dependency
    while str(current.get("status")) == "cancelled":
        current_id = str(current.get("task_id"))
        if current_id in visited:
            return False
        visited.add(current_id)
        replacement_id = str(current.get("superseded_by") or "").strip()
        if not replacement_id:
            return False
        current = tasks_by_id.get(replacement_id)
        if current is None:
            return False
    return str(current.get("status")) == "done"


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
        raw_intents = [dict(raw_intents[0]) if isinstance(raw_intents[0], dict) else {"title": str(raw_intents[0])}]

    ids = {
        str(item.get("id") or item.get("intent_id") or item.get("task_id") or "").strip()
        for item in raw_intents
        if isinstance(item, dict)
    }
    ids.discard("")
    specs: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_intents, start=1):
        if isinstance(raw, str):
            raw = {"title": raw}
        if not isinstance(raw, dict):
            raise ValueError("each intent must be an object or string")
        intent_id = str(raw.get("id") or raw.get("intent_id") or raw.get("task_id") or f"I{index}").strip()
        task_id = str(raw.get("task_id") or raw.get("result_id") or f"T{index}").strip()
        dependencies = _normalize_list(raw.get("depends_on") or raw.get("dependencies"))
        dependencies = [
            str(next(
                (
                    other.get("task_id") or other.get("result_id") or f"T{position}"
                    for position, other in enumerate(raw_intents, start=1)
                    if isinstance(other, dict)
                    and str(other.get("id") or other.get("intent_id") or other.get("task_id") or f"I{position}").strip() == dependency
                ),
                dependency,
            ))
            for dependency in dependencies
        ]
        acceptance = raw.get("acceptance") or raw.get("acceptance_criteria") or []
        if isinstance(acceptance, str):
            acceptance = [acceptance]
        spec = {
            "task_id": task_id,
            "intent_id": intent_id,
            "title": str(raw.get("title") or raw.get("outcome") or raw.get("description") or task_id),
            "repo": str(raw.get("repo") or ""),
            "paths": _normalize_list(raw.get("paths") or raw.get("owned_paths")),
            "depends_on": dependencies,
            "acceptance": [str(item) for item in acceptance],
            "evidence": [str(item) for item in (raw.get("evidence") or [])] if isinstance(raw.get("evidence") or [], list) else [str(raw.get("evidence"))],
            "slow_investigation": bool(raw.get("slow_investigation") or raw.get("slow")),
            "priority": str(raw.get("priority") or "normal"),
        }
        specs.append(spec)
    _validate_dependency_graph(specs)
    return specs, "deterministic"


def _save_queue(handoff_dir: Path, queue_data: dict[str, Any]) -> None:
    serialized = json.dumps(queue_data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(handoff_dir, "queue.json", serialized)


def _default_ledger_skeleton(goal_name: str) -> str:
    return (
        f"# Goal: {goal_name}\n"
        "- 目标: TBD\n"
        "- 验收: TBD\n"
        "- Owner: tianpei\n"
        "- 协调者 bot: joy\n"
        f"- TL: {goal_name}-goal-tl-r1 / 模型 group/steering (gemini-4-carbon)\n"
        f"- 机器: {os.environ.get('GTT_MACHINE', 'MacBook')}\n"
        "- 合同版本: team-lead@HEAD\n\n"
        "## Tasks\n"
        "| ID | 依赖 | 标题 | 负责 | 状态 | PR/head |\n"
        "|---|---|---|---|---|---|\n\n"
        "## Events\n"
    )


def _render_tasks_table(tasks: Sequence[dict[str, Any]]) -> str:
    lines = [
        "## Tasks",
        "| ID | 依赖 | 标题 | 负责 | 状态 | PR/head |",
        "|---|---|---|---|---|---|",
    ]
    for task in tasks:
        task_id = _sanitize_field(str(task.get("task_id", "")))
        deps_list = [str(d) for d in (task.get("depends_on") or []) if str(d).strip()]
        deps = _sanitize_field(", ".join(deps_list)) if deps_list else "—"
        title = _sanitize_field(str(task.get("title", task_id)))
        owner = _sanitize_field(str(task.get("owner") or "—"))
        status = _sanitize_field(str(task.get("status", "planned")))
        pr = _sanitize_field(str(task.get("pr") or "—"))
        lines.append(f"| {task_id} | {deps} | {title} | {owner} | {status} | {pr} |")
    return "\n".join(lines) + "\n"


def _parse_ledger_event_fields(ledger_text: str) -> list[dict[str, str]]:
    """Parse EVT rows while accepting historical rows without optional join keys."""
    parsed: list[dict[str, str]] = []
    for line in ledger_text.splitlines():
        if "EVT=" not in line:
            continue
        fields: dict[str, str] = {}
        for match in re.finditer(r"(?P<key>[A-Za-z_][A-Za-z0-9_-]*)=(?P<value>[^|\s]+)", line):
            fields[match.group("key")] = match.group("value").strip()
        if fields.get("EVT"):
            parsed.append(fields)
    return parsed


def _next_event_number(ledger_text: str) -> int:
    max_id = 0
    for event in _parse_ledger_event_fields(ledger_text):
        match = re.fullmatch(r"E(\d+)", event.get("id", ""))
        if match:
            max_id = max(max_id, int(match.group(1)))
    return max_id + 1


def _sync_ledger(
    handoff_dir: Path,
    tasks: Sequence[dict[str, Any]],
    new_events: Sequence[dict[str, str]],
) -> None:
    ledger_path = handoff_dir / "ledger.md"
    if ledger_path.exists():
        raw_text = ledger_path.read_text(encoding="utf-8")
    else:
        raw_text = _default_ledger_skeleton(handoff_dir.name)

    tasks_table_block = _render_tasks_table(tasks)

    if "## Tasks" in raw_text and "## Events" in raw_text:
        before_tasks, rest = raw_text.split("## Tasks", 1)
        _, events_part = rest.split("## Events", 1)
        rebuilt = f"{before_tasks.rstrip()}\n\n{tasks_table_block}\n## Events\n{events_part.lstrip()}"
    elif "## Events" in raw_text:
        before_events, events_part = raw_text.split("## Events", 1)
        rebuilt = f"{before_events.rstrip()}\n\n{tasks_table_block}\n## Events\n{events_part.lstrip()}"
    else:
        rebuilt = f"{raw_text.rstrip()}\n\n{tasks_table_block}\n## Events\n"

    next_num = _next_event_number(rebuilt)
    event_lines: list[str] = []
    ts = _now_iso()
    for evt in new_events:
        evt_id = f"E{next_num}"
        next_num += 1
        parts = [
            f"- {ts}",
            f"EVT={_sanitize_field(evt['evt'])}",
            f"id={evt_id}",
        ]
        if evt.get("task"):
            parts.append(f"task={_sanitize_field(evt['task'])}")
        if evt.get("ref"):
            parts.append(f"ref={_sanitize_field(evt['ref'])}")
        task_record = next((item for item in tasks if str(item.get("task_id")) == str(evt.get("task") or "")), {})
        mandate = task_record.get("mandate") if isinstance(task_record.get("mandate"), dict) else {}
        if evt.get("spec_sha") is not None:
            spec_sha = str(evt.get("spec_sha") or "").strip()
        else:
            spec_sha = str(mandate.get("spec_sha") or _sha256_file(handoff_dir / "spec.md") or "").strip()
        if spec_sha and SPEC_SHA_RE.fullmatch(spec_sha):
            parts.append(f"spec_sha={_sanitize_field(spec_sha)}")
        pr = str(evt.get("pr") or task_record.get("pr") or "").strip()
        if PR_JOIN_KEY_RE.fullmatch(pr):
            parts.append(f"pr={_sanitize_field(pr)}")
        if evt.get("note"):
            parts.append(f"note={_sanitize_field(evt['note'])}")
        event_lines.append(" | ".join(parts))

    if event_lines:
        if not rebuilt.endswith("\n"):
            rebuilt += "\n"
        rebuilt += "\n".join(event_lines) + "\n"

    _atomic_write_text(handoff_dir, "ledger.md", rebuilt)


def _refresh_ready_statuses(tasks: list[dict[str, Any]]) -> None:
    tasks_by_id = {str(t["task_id"]): t for t in tasks}
    for task in tasks:
        current_status = str(task.get("status", "planned"))
        if current_status not in PENDING_STATUSES:
            continue
        deps = [str(d) for d in (task.get("depends_on") or []) if str(d).strip()]
        if all(_dependency_satisfied(task, dep, tasks_by_id) for dep in deps):
            task["status"] = "ready"
        else:
            task["status"] = "planned"


def _queue_metrics(tasks: Sequence[dict[str, Any]]) -> tuple[int, int, bool]:
    in_progress_count = sum(1 for t in tasks if str(t.get("status")) in ACTIVE_STATUSES)
    pending_count = sum(1 for t in tasks if str(t.get("status")) in PENDING_STATUSES)
    blocked_count = sum(1 for t in tasks if str(t.get("status")) == "blocked")
    drained = (in_progress_count + pending_count + blocked_count) == 0
    return (in_progress_count, pending_count, drained)


def _parse_batch_payload(batch_arg: str) -> list[dict[str, Any]]:
    stripped = batch_arg.strip()
    if stripped.startswith(("[", "{")):
        raw = json.loads(stripped)
    else:
        batch_path = Path(stripped).expanduser()
        if ".." in batch_path.parts or batch_path.is_symlink():
            raise ValueError(f"Refusing unsafe batch JSON path: {batch_arg}")
        raw = json.loads(batch_path.read_text(encoding="utf-8"))

    if isinstance(raw, dict):
        items = raw.get("tasks") if isinstance(raw.get("tasks"), list) else [raw]
    elif isinstance(raw, list):
        items = raw
    else:
        raise ValueError("--batch-json must decode to a JSON list or object")

    validated: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each batch task entry must be a JSON object")
        validated.append(item)
    return validated


def _run_spec_eval_target_gate(handoff_dir: Path) -> dict[str, Any] | None:
    if os.environ.get("GTT_SKIP_SPEC_EVAL") == "1":
        return None
    if not (handoff_dir / "design.md").is_file():
        return None
    skill_contract_script = Path(__file__).resolve().parents[2] / "skill-contract" / "scripts" / "skill_contract.py"
    if not skill_contract_script.is_file():
        return None
    receipt_out = handoff_dir / "receipts" / "skill-eval-spec.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(skill_contract_script),
            "eval-target",
            "--skills",
            "auto",
            "--phase",
            "spec",
            "--handoff-dir",
            str(handoff_dir),
            "--receipt-out",
            str(receipt_out),
            "--strict",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        report = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except json.JSONDecodeError:
        report = {}
    if proc.returncode != 0 or not report.get("ok", True):
        failures = report.get("failures") or []
        reasons: list[str] = []
        for item in failures:
            if isinstance(item, dict):
                reasons.extend(str(r) for r in (item.get("reasons") or []))
        detail = "; ".join(reasons) if reasons else (proc.stderr.strip() or proc.stdout.strip() or "spec eval-target failed")
        raise ValueError(f"spec eval-target gate failed for {handoff_dir / 'design.md'}: {detail}")
    return report.get("skill_eval_summary") if isinstance(report, dict) else None


def cmd_enqueue(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    _run_spec_eval_target_gate(handoff_dir)
    raw_specs: list[dict[str, Any]] = []
    if args.batch_json:
        raw_specs.extend(_parse_batch_payload(args.batch_json))
    if args.task_id:
        raw_specs.append(
            {
                "task_id": args.task_id,
                "title": args.title or args.task_id,
                "repo": args.repo or "",
                "paths": _normalize_list(args.paths),
                "depends_on": _normalize_list(args.depends_on),
                "replacement_of": args.replacement_of or "",
                "brief": args.brief or "",
                "owner": args.owner or "",
                "priority": args.priority,
            }
        )
    if not raw_specs:
        raise ValueError("enqueue requires either --task-id or --batch-json")
    supplied_manifest = (
        parse_json_argument(args.feedback_manifest, "--feedback-manifest")
        if args.feedback_manifest
        else None
    )

    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        tasks: list[dict[str, Any]] = queue_data["tasks"]
        _validate_dependency_graph(tasks)
        feedback_validation, existing_mappings = _feedback_validation(queue_data, tasks)
        tracked = feedback_validation == FEEDBACK_VALIDATION_VERIFIED
        if tracked and supplied_manifest is None:
            raise ValueError(
                "tracked feedback queue requires --feedback-manifest for every enqueue; "
                "omitting it cannot downgrade validation"
            )
        existing_ids = {str(t["task_id"]) for t in tasks}
        existing_tasks = deepcopy(tasks)
        existing_manifest = queue_data.get("feedback_manifest")
        has_active_tasks = any(str(t.get("status")) in ACTIVE_STATUSES for t in tasks)

        enqueued_tasks: list[dict[str, Any]] = []
        auto_dependencies: dict[str, list[str]] = {}
        new_events: list[dict[str, str]] = []

        for spec in raw_specs:
            invalid_system_fields = sorted(INPUT_SYSTEM_FIELDS.intersection(spec))
            if invalid_system_fields:
                raise ValueError(
                    "task input cannot set queue-managed field(s): "
                    + ", ".join(invalid_system_fields)
                )
            invalid_feedback_fields = sorted(FEEDBACK_INPUT_FIELDS.intersection(spec))
            if invalid_feedback_fields:
                raise ValueError(
                    "task feedback metadata must be supplied through --feedback-manifest: "
                    + ", ".join(invalid_feedback_fields)
                )
            task_id = str(spec.get("task_id") or spec.get("id") or "").strip()
            if not task_id:
                raise ValueError("Task entry is missing required 'task_id'")
            if task_id in existing_ids:
                raise ValueError(f"Task '{task_id}' already exists in queue")

            title = str(spec.get("title") or task_id).strip()
            repo = str(spec.get("repo") or "").strip()
            paths = _normalize_list(spec.get("paths"))
            explicit_deps = _normalize_list(spec.get("depends_on"))
            brief = str(spec.get("brief") or f"briefs/{task_id}.md").strip()
            owner = str(spec.get("owner") or "—").strip()
            replacement_of = str(spec.get("replacement_of") or "").strip()
            if replacement_of:
                if replacement_of not in existing_ids or replacement_of == task_id:
                    raise ValueError("replacement_of must reference a different existing task")
                if str(next(t for t in tasks if str(t["task_id"]) == replacement_of).get("status")) in {
                    "done",
                    "cancelled",
                }:
                    raise ValueError("replacement_of cannot target a terminal task")

            candidate: dict[str, Any] = {
                key: value
                for key, value in spec.items()
                if key
                not in {
                    "id",
                    "task_id",
                    "title",
                    "repo",
                    "paths",
                    "depends_on",
                    "replacement_of",
                    "brief",
                    "owner",
                    "priority",
                }
            }
            candidate.update(
                {
                "task_id": task_id,
                "title": title,
                "repo": repo,
                "paths": paths,
                "depends_on": list(explicit_deps),
                "auto_depends_on": [],
                "brief": brief,
                "owner": owner,
                "status": "planned",
                "pr": "—",
                "priority": str(spec.get("priority") or "normal"),
                }
            )
            if candidate["priority"] not in {"normal", "human"}:
                raise ValueError("priority must be normal or human")
            candidate["mandate"] = _mandate_for(
                handoff_dir,
                task_id,
                brief,
                paths,
                spec,
            )
            if replacement_of:
                # TODO(deferred): auto-attach a wait edge on replacement_of even when Owned Paths
                # do not overlap, so a replacement task cannot become ready before predecessor
                # cancellation (--superseded-by).
                candidate["replacement_of"] = replacement_of

            auto_deps_for_task: list[str] = []
            for earlier in tasks:
                earlier_status = str(earlier.get("status", "planned"))
                if earlier_status in TERMINAL_STATUSES:
                    continue
                earlier_id = str(earlier["task_id"])
                if _tasks_conflict(earlier, candidate):
                    if earlier_id not in candidate["depends_on"]:
                        candidate["depends_on"].append(earlier_id)
                    if earlier_id not in explicit_deps and earlier_id not in auto_deps_for_task:
                        auto_deps_for_task.append(earlier_id)
            candidate["auto_depends_on"] = list(auto_deps_for_task)

            tasks.append(candidate)
            existing_ids.add(task_id)
            auto_dependencies[task_id] = auto_deps_for_task
            enqueued_tasks.append(candidate)

        _refresh_ready_statuses(tasks)
        _validate_dependency_graph(tasks)
        if supplied_manifest is not None:
            pending_replacements = {
                str(task["task_id"]): str(task["replacement_of"])
                for task in enqueued_tasks
                if str(task.get("replacement_of") or "")
            }
            if existing_manifest is not None:
                validate_manifest_preserves_original_entries(existing_manifest, supplied_manifest)
            mappings = validate_feedback_manifest(
                supplied_manifest,
                tasks,
                pending_replacements=pending_replacements,
            )
            if existing_mappings is not None:
                for existing_task in existing_tasks:
                    task_id = str(existing_task["task_id"])
                    if mapping_pairs(mappings[task_id]) != mapping_pairs(existing_mappings[task_id]):
                        raise ValueError(
                            f"hot-append cannot remap existing task '{task_id}'"
                        )
            queue_data["feedback_manifest"] = supplied_manifest
            for task in tasks:
                attach_task_mapping(task, mappings[str(task["task_id"])])
            feedback_validation = FEEDBACK_VALIDATION_VERIFIED

        evt_name = "HOT_APPEND" if has_active_tasks else "READY"
        for item in enqueued_tasks:
            t_id = str(item["task_id"])
            auto_deps = auto_dependencies.get(t_id, [])
            dep_note = (
                f"auto_depends_on={','.join(auto_deps)}"
                if auto_deps
                else "parallel_wave_ready"
            )
            new_events.append(
                {
                    "evt": evt_name,
                    "task": t_id,
                    "ref": str(item.get("brief") or ""),
                    "note": f"repo={item.get('repo') or 'default'}; {dep_note}",
                }
            )

        _save_queue(handoff_dir, queue_data)
        _sync_ledger(handoff_dir, tasks, new_events)
        sync_to_sqlite(handoff_dir, queue_data, new_events)
        in_progress_count, pending_count, drained = _queue_metrics(tasks)

    return {
        "ok": True,
        "hot_append": has_active_tasks,
        "enqueued": enqueued_tasks,
        "enqueued_ids": [str(t["task_id"]) for t in enqueued_tasks],
        "auto_dependencies": auto_dependencies,
        "in_progress_count": in_progress_count,
        "pending_count": pending_count,
        "drained": drained,
        "feedback_validation": feedback_validation,
    }


def cmd_next_wave(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        tasks: list[dict[str, Any]] = queue_data["tasks"]
        _validate_dependency_graph(tasks)
        feedback_validation, _ = _feedback_validation(queue_data, tasks)
        _refresh_ready_statuses(tasks)

        if _budget_exhausted(queue_data):
            queue_data["status"] = "done"
            _save_queue(handoff_dir, queue_data)
            _sync_ledger(
                handoff_dir,
                tasks,
                [{"evt": "GOAL_DONE", "note": "BUDGET_EXHAUSTED"}],
            )
            sync_to_sqlite(handoff_dir, queue_data, [{"evt": "GOAL_DONE", "note": "BUDGET_EXHAUSTED"}])
            return {
                "ok": True,
                "wave": [],
                "selected_wave": [],
                "in_progress_count": sum(1 for t in tasks if str(t.get("status")) in ACTIVE_STATUSES),
                "pending_count": sum(1 for t in tasks if str(t.get("status")) in PENDING_STATUSES),
                "drained": True,
                "budget_exhausted": True,
                "stop_reason": "BUDGET_EXHAUSTED",
                "feedback_validation": feedback_validation,
            }

        tasks_by_id = {str(t["task_id"]): t for t in tasks}
        active_tasks = [t for t in tasks if str(t.get("status")) in ACTIVE_STATUSES]
        new_events: list[dict[str, str]] = []
        for task in tasks:
            if str(task.get("status")) not in PENDING_STATUSES:
                continue
            valid, reason = _revalidate_mandate(handoff_dir, task)
            if not valid:
                task["status"] = "blocked"
                task["block_reason"] = "spec_drift"
                new_events.append(
                    {
                        "evt": "INPUT_BLOCKED",
                        "task": str(task["task_id"]),
                        "note": reason,
                    }
                )
        if new_events:
            active_tasks = [t for t in tasks if str(t.get("status")) in ACTIVE_STATUSES]

        max_workers = _max_workers(queue_data, args)
        normal_active = sum(
            1 for task in active_tasks if str(task.get("priority") or "normal") == "normal"
        )
        human_active = sum(
            1 for task in active_tasks if str(task.get("priority") or "normal") == "human"
        )
        human_slot_used = False

        selected_wave: list[dict[str, Any]] = []
        candidates = sorted(
            tasks,
            key=lambda task: 0 if str(task.get("priority") or "normal") == "human" else 1,
        )
        for task in candidates:
            if str(task.get("status")) not in PENDING_STATUSES:
                continue
            deps = [str(d) for d in (task.get("depends_on") or []) if str(d).strip()]
            if not all(_dependency_satisfied(task, dep, tasks_by_id) for dep in deps):
                continue
            if any(_tasks_conflict(active, task) for active in active_tasks):
                continue
            if any(_tasks_conflict(chosen, task) for chosen in selected_wave):
                continue
            if max_workers is not None:
                priority = str(task.get("priority") or "normal")
                if priority == "normal" and normal_active >= max_workers:
                    continue
                if priority == "human":
                    if human_active >= 1 or normal_active + human_active >= max_workers + 1:
                        continue
                    human_active += 1
                    if normal_active + human_active > max_workers:
                        human_slot_used = True
                    selected_wave.append(task)
                    continue
            selected_wave.append(task)
            if max_workers is not None:
                normal_active += 1

        if max_workers is not None:
            human_slot_used = (
                human_active > 0 and normal_active + human_active > max_workers
            )

        if args.mark_in_progress and selected_wave:
            wave_owner = str(getattr(args, "owner", "") or "").strip()
            for task in selected_wave:
                task["status"] = "in_progress"
                if wave_owner:
                    task["owner"] = wave_owner
                new_events.append(
                    {
                        "evt": "DISPATCHED",
                        "task": str(task["task_id"]),
                        "ref": str(task.get("brief") or ""),
                        "note": f"wave dispatch ({task.get('repo') or 'default'})",
                    }
                )
            _save_queue(handoff_dir, queue_data)
            _sync_ledger(handoff_dir, tasks, new_events)
        else:
            _save_queue(handoff_dir, queue_data)
            if new_events:
                _sync_ledger(handoff_dir, tasks, new_events)
        if new_events or selected_wave:
            sync_to_sqlite(handoff_dir, queue_data, new_events)

        in_progress_count, pending_count, drained = _queue_metrics(tasks)
        wave_payload = [
            {
                "task_id": str(t["task_id"]),
                "title": str(t.get("title") or t["task_id"]),
                "repo": str(t.get("repo") or ""),
                "paths": list(t.get("paths") or []),
                "depends_on": list(t.get("depends_on") or []),
                "brief": str(t.get("brief") or ""),
                "status": str(t.get("status") or "ready"),
                "priority": str(t.get("priority") or "normal"),
            }
            for t in selected_wave
        ]

    payload = {
        "ok": True,
        "wave": wave_payload,
        "selected_wave": wave_payload,
        "in_progress_count": in_progress_count,
        "pending_count": pending_count,
        "drained": drained,
        "feedback_validation": feedback_validation,
    }
    if max_workers is not None:
        payload.update(
            {
                "max_workers": max_workers,
                "normal_active_count": normal_active,
                "human_active_count": human_active,
                "human_slot_used": human_slot_used,
            }
        )
    return payload


def cmd_set_status(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    if args.status not in VALID_STATUSES:
        raise ValueError(f"Unsupported status: {args.status}")
    replacement_manifest = (
        parse_json_argument(args.feedback_manifest, "--feedback-manifest")
        if args.feedback_manifest
        else None
    )

    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        tasks: list[dict[str, Any]] = queue_data["tasks"]
        _validate_dependency_graph(tasks)
        feedback_validation, _ = _feedback_validation(queue_data, tasks)
        target_index = next(
            (
                index
                for index, task in enumerate(tasks)
                if str(task.get("task_id")) == args.task_id
            ),
            None,
        )
        if target_index is None:
            raise ValueError(f"Task '{args.task_id}' not found in {handoff_dir / 'queue.json'}")

        original_target = tasks[target_index]
        if (
            str(original_target.get("status")) == args.status
            and not any(
                getattr(args, field, None)
                for field in (
                    "pr", "owner", "note", "reason", "evidence_json",
                    "feedback_manifest", "superseded_by", "authorization",
                    "run_metrics_json", "trigger_id",
                )
            )
        ):
            in_progress_count, pending_count, drained = _queue_metrics(tasks)
            return {
                "ok": True,
                "task_id": args.task_id,
                "status": str(original_target.get("status")),
                "idempotent": True,
                "in_progress_count": in_progress_count,
                "pending_count": pending_count,
                "drained": drained,
                "feedback_validation": feedback_validation,
            }

        staged_tasks = deepcopy(tasks)
        target_task = staged_tasks[target_index]
        if getattr(args, "run_metrics_json", ""):
            metrics = parse_json_argument(args.run_metrics_json, "--run-metrics-json")
            if isinstance(metrics, dict):
                metrics = [metrics]
            if not isinstance(metrics, list):
                raise ValueError("--run-metrics-json must be an object or array")
            target_task["run_metrics"] = deduplicate_records(
                [*(target_task.get("run_metrics") or []), *metrics]
            )
        completion_evidence: Any | None = None
        if feedback_validation == FEEDBACK_VALIDATION_VERIFIED:
            dependencies = [
                str(dependency)
                for dependency in (original_target.get("depends_on") or [])
                if str(dependency).strip()
            ]
            tasks_by_id = {str(task["task_id"]): task for task in tasks}
            if args.status in {"in_progress", "in_review", "done"} and not all(
                _dependency_satisfied(original_target, dependency, tasks_by_id)
                for dependency in dependencies
            ):
                raise ValueError("tracked task dependencies must be done before this status transition")
            if args.status in TERMINAL_STATUSES:
                if not args.evidence_json:
                    raise ValueError(
                        f"tracked status={args.status} requires --evidence-json for every acceptance"
                    )
                if args.status == "cancelled" and args.note and any(
                    marker in args.note.lower()
                    for marker in (
                        "ci failure",
                        "ci failed",
                        "build failed",
                        "pipeline failed",
                        "check failed",
                    )
                ):
                    raise ValueError("CI/build/check failures cannot be used as cancellation evidence")
                completion_evidence = parse_json_argument(args.evidence_json, "--evidence-json")
                if replacement_manifest is not None:
                    if args.status != "cancelled" or not args.superseded_by:
                        raise ValueError(
                            "--feedback-manifest replacement updates require cancelled supersession"
                        )
                    validate_manifest_preserves_original_entries(
                        queue_data["feedback_manifest"],
                        replacement_manifest,
                    )
                if args.status == "cancelled":
                    target_task["status"] = "cancelled"
                    if args.superseded_by:
                        target_task["superseded_by"] = args.superseded_by
                        target_task.pop("cancellation_authorization", None)
                    elif args.authorization:
                        target_task["cancellation_authorization"] = args.authorization
                        target_task.pop("superseded_by", None)
                else:
                    target_task.pop("superseded_by", None)
                    target_task.pop("cancellation_authorization", None)
                validate_completion_evidence(
                    queue_data["feedback_manifest"],
                    tasks,
                    original_target,
                    args.status,
                    completion_evidence,
                    superseded_by=args.superseded_by,
                    authorization=args.authorization,
                    replacement_manifest=replacement_manifest,
                    replacement_tasks=staged_tasks,
                )
            elif args.evidence_json or args.superseded_by or args.authorization:
                raise ValueError(
                    "--evidence-json, --superseded-by, and --authorization are only valid for terminal tracked statuses"
                )
        elif args.evidence_json or args.superseded_by or args.authorization:
            raise ValueError("feedback completion metadata requires a tracked feedback manifest")
        elif replacement_manifest is not None:
            raise ValueError("--feedback-manifest is only valid for tracked supersession")

        effective_reason = args.reason if getattr(args, "reason", None) is not None else args.note
        if args.status == "handback":
            handback = {
                "trigger_id": str(args.trigger_id or "manual"),
                "reason": str(effective_reason or "out of scope"),
                "at": _now_iso(),
            }
            target_task.setdefault("handbacks", []).append(handback)
            target_task["status"] = "in_progress" if args.keep_working else "handback"
        else:
            target_task["status"] = args.status
        if args.pr is not None:
            target_task["pr"] = args.pr
        if getattr(args, "owner", None):
            target_task["owner"] = args.owner
        if effective_reason is not None:
            target_task["note"] = effective_reason
        if args.status not in TERMINAL_STATUSES:
            target_task.pop("superseded_by", None)
            target_task.pop("cancellation_authorization", None)
            target_task.pop("acceptance_evidence", None)
        elif args.status == "done":
            target_task.pop("superseded_by", None)
            target_task.pop("cancellation_authorization", None)
        if completion_evidence is not None:
            target_task["acceptance_evidence"] = completion_evidence["acceptance"]
        if replacement_manifest is not None:
            queue_data["feedback_manifest"] = replacement_manifest

        if feedback_validation == FEEDBACK_VALIDATION_VERIFIED:
            manifest = queue_data["feedback_manifest"]
            mappings = validate_feedback_manifest(manifest, staged_tasks)
            for task in staged_tasks:
                attach_task_mapping(task, mappings[str(task["task_id"])])

        _refresh_ready_statuses(staged_tasks)
        _validate_dependency_graph(staged_tasks)
        queue_data["tasks"] = staged_tasks
        if feedback_validation == FEEDBACK_VALIDATION_VERIFIED:
            _feedback_validation(queue_data, staged_tasks)

        status_to_evt = {
            "done": "DONE",
            "blocked": "TASK_BLOCKED",
            "in_progress": "DISPATCHED",
            "in_review": "DISPATCHED",
            "changes_requested": "REVIEW_FAIL",
            "ready": "READY",
            "planned": "READY",
            "cancelled": "RESOLVED",
            "handback": "HANDBACK",
        }
        evt_type = status_to_evt.get(args.status, "READY")
        evt_entry: dict[str, str] = {
            "evt": evt_type,
            "task": args.task_id,
            "ref": str(args.pr or target_task.get("pr") or target_task.get("brief") or ""),
            "note": str(effective_reason or f"status={args.status}"),
        }

        _save_queue(handoff_dir, queue_data)
        _sync_ledger(handoff_dir, staged_tasks, [evt_entry])
        sync_to_sqlite(handoff_dir, queue_data, [evt_entry])
        if args.status == "done":
            connection = connect_state(handoff_dir)
            try:
                with state_transaction(connection):
                    enqueue_effect(
                        connection,
                        "worktree_gc",
                        str(args.task_id),
                        {
                            "task_id": args.task_id,
                            "repo": target_task.get("repo", ""),
                            "worktree": target_task.get("worktree", ""),
                            "branch": target_task.get("branch", ""),
                            "pr": target_task.get("pr", ""),
                        },
                    )
            finally:
                connection.close()
            _maybe_gc_task(handoff_dir, target_task)
        in_progress_count, pending_count, drained = _queue_metrics(staged_tasks)

    return {
        "ok": True,
        "task_id": args.task_id,
        "status": str(target_task.get("status") or args.status),
        "in_progress_count": in_progress_count,
        "pending_count": pending_count,
        "drained": drained,
        "feedback_validation": feedback_validation,
    }


def _path_is_owned(requested: str, owned: Sequence[str]) -> bool:
    request = _normalize_path_pattern(requested)
    for pattern in owned:
        candidate = _normalize_path_pattern(pattern)
        if candidate in ("*", "**") or fnmatch.fnmatchcase(request, candidate):
            return True
        if not GLOB_META_RE.search(candidate) and (
            request == candidate or request.startswith(candidate.rstrip("/") + "/")
        ):
            return True
    return False


def _task_matches_paths(task: Mapping[str, Any], paths: Sequence[str]) -> bool:
    owned = task.get("mandate", {}).get("owned_paths") if isinstance(task.get("mandate"), dict) else None
    owned = owned or task.get("paths") or []
    return all(_path_is_owned(path, owned) for path in paths)


def _update_inbox_disposition(
    handoff_dir: Path,
    trigger_id: str,
    disposition: Mapping[str, Any],
) -> None:
    connection = connect_state(handoff_dir)
    try:
        with connection:
            connection.execute(
                "UPDATE inbox_triggers SET disposition_json = ? WHERE trigger_id = ?",
                (json.dumps(dict(disposition), ensure_ascii=False, sort_keys=True), trigger_id),
            )
    finally:
        connection.close()


def _enqueue_herdr_delivery(
    handoff_dir: Path,
    task: Mapping[str, Any],
    trigger_id: str,
    message: str,
    action: str,
) -> None:
    connection = connect_state(handoff_dir)
    try:
        with connection:
            enqueue_effect(
                connection,
                "herdr_deliver",
                f"{task['task_id']}:{trigger_id}",
                {
                    "task_id": str(task["task_id"]),
                    "trigger_id": trigger_id,
                    "owner": task.get("owner"),
                    "message": message,
                    "action": action,
                },
            )
    finally:
        connection.close()


def cmd_ack_spec(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    spec_eval_summary = _run_spec_eval_target_gate(handoff_dir)
    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        changed: list[str] = []
        for task in queue_data["tasks"]:
            if args.task_id and str(task.get("task_id")) != args.task_id:
                continue
            mandate = task.get("mandate")
            if not isinstance(mandate, dict):
                continue
            mandate["spec_sha"] = _sha256_file(handoff_dir / "spec.md")
            mandate["brief_sha"] = _sha256_file(handoff_dir / str(task.get("brief") or ""))
            if str(task.get("status")) == "blocked" and task.get("block_reason") == "spec_drift":
                task["status"] = "ready"
                task.pop("block_reason", None)
                changed.append(str(task["task_id"]))
        _refresh_ready_statuses(queue_data["tasks"])
        queue_data["tasks"] = queue_data["tasks"]
        ack_note = str(getattr(args, "note", "") or "spec mandate acknowledged").strip()
        event = {"evt": "RESOLVED", "task": args.task_id or "", "note": ack_note}
        _save_queue(handoff_dir, queue_data)
        _sync_ledger(handoff_dir, queue_data["tasks"], [event])
        sync_to_sqlite(handoff_dir, queue_data, [event])
    payload: dict[str, Any] = {"ok": True, "unblocked": changed}
    if spec_eval_summary is not None:
        payload["skill_eval_summary"] = spec_eval_summary
    return payload


def cmd_ruling(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        task = next((item for item in queue_data["tasks"] if str(item.get("task_id")) == args.task_id), None)
        if task is None:
            raise ValueError(f"Task '{args.task_id}' not found")
        mandate = task.setdefault("mandate", _mandate_for(
            handoff_dir, args.task_id, str(task.get("brief") or ""), task.get("paths") or [], task
        ))
        add_paths = _normalize_list(args.add_paths)
        task["paths"] = list(dict.fromkeys(list(task.get("paths") or []) + add_paths))
        mandate["owned_paths"] = list(dict.fromkeys(list(mandate.get("owned_paths") or []) + add_paths))
        mandate.setdefault("rulings", []).append(
            {
                "decision": args.decision,
                "why": args.why,
                "blast_radius": args.blast_radius,
                "add_paths": add_paths,
                "at": _now_iso(),
            }
        )
        event = {"evt": "RULING", "task": args.task_id, "note": args.decision}
        _save_queue(handoff_dir, queue_data)
        _sync_ledger(handoff_dir, queue_data["tasks"], [event])
        sync_to_sqlite(handoff_dir, queue_data, [event])
    return {"ok": True, "task_id": args.task_id, "paths": task["paths"], "mandate": mandate}


def cmd_steer(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    trigger_id = str(args.trigger_id or f"manual-{int(time.time() * 1000)}")
    requested_paths = _normalize_list(args.paths)
    if not args.task_id and not requested_paths:
        return {
            "ok": True,
            "trigger_id": trigger_id,
            "disposition": "needs_tl_eval",
            "target_task_id": None,
        }
    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        target = None
        for task in queue_data["tasks"]:
            if str(task.get("status")) not in ACTIVE_STATUSES:
                continue
            if args.task_id and str(task.get("task_id")) != args.task_id:
                continue
            if requested_paths and not _task_matches_paths(task, requested_paths):
                continue
            if any(str(item.get("trigger_id")) == trigger_id for item in task.get("handbacks", [])):
                continue
            target = task
            break
        if target is None:
            return {
                "ok": True,
                "trigger_id": trigger_id,
                "disposition": "needs_tl_eval",
                "target_task_id": None,
            }
        action = args.action if args.action != "auto" else "steer"
        target.setdefault("inputs", []).append(
            {"trigger_id": trigger_id, "message": args.message, "action": action, "at": _now_iso()}
        )
        event = {"evt": "STEERED", "task": str(target["task_id"]), "ref": trigger_id, "note": args.message}
        _save_queue(handoff_dir, queue_data)
        _sync_ledger(handoff_dir, queue_data["tasks"], [event])
        sync_to_sqlite(handoff_dir, queue_data, [event])
        _enqueue_herdr_delivery(handoff_dir, target, trigger_id, args.message, action)
        delivered, delivery_status = False, "not_delivered"
        warning = "Steering saved only; no automatic effects consumer delivers it. Use --deliver-herdr to prompt the owner."
        if not target.get("owner") or str(target["owner"]).strip() in {"", "—"}:
            delivery_status, warning = "no_owner", "Steering saved but not delivered: task has no active owner."
        elif args.deliver_herdr:
            try:
                proc = subprocess.run(
                    ["herdr", "agent", "prompt", str(target["owner"]), f"[STEER trigger={trigger_id}] {args.message}"],
                    check=False, capture_output=True, text=True, timeout=10,
                )
                delivered = proc.returncode == 0
                delivery_status = "delivered" if delivered else "failed"
                warning = "" if delivered else f"Herdr delivery failed (exit {proc.returncode}); steering saved only."
            except (OSError, subprocess.TimeoutExpired) as error:
                delivery_status, warning = "failed", f"Herdr delivery failed ({type(error).__name__}); steering saved only."
        if warning:
            print(f"WARNING: {warning}", file=sys.stderr)
        return {
            "ok": True,
            "trigger_id": trigger_id,
            "disposition": "steered",
            "target_task_id": str(target["task_id"]),
            "target_agent": target.get("owner"),
            "recipient_action": action,
            "delivered_herdr": delivered,
            "delivery_status": delivery_status,
            **({"delivery_warning": warning} if warning else {}),
            "mandate_valid": _revalidate_mandate(handoff_dir, target)[0],
        }


def cmd_init_goal(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        queue_data.update({"intent": args.intent, "readonly": bool(args.readonly), "status": queue_data.get("status", "planning")})
        budget = dict(queue_data.get("budget") or {})
        if args.budget_sec is not None:
            budget["max_sec"] = args.budget_sec
        if args.budget_tokens is not None:
            budget["max_tokens"] = args.budget_tokens
        if args.dimensions:
            budget["dimensions"] = _normalize_list(args.dimensions)
        if budget:
            queue_data["budget"] = budget
        if args.max_workers is not None:
            queue_data["max_workers"] = args.max_workers
        _save_queue(handoff_dir, queue_data)
        sync_to_sqlite(handoff_dir, queue_data)
    return {"ok": True, "intent": queue_data["intent"], "budget": queue_data.get("budget", {})}


def cmd_decompose(args: argparse.Namespace) -> dict[str, Any]:
    payload = parse_json_argument(args.intents_json, "--intents-json")
    specs, source = _intent_task_specs(payload)
    result: dict[str, Any] = {
        "ok": True,
        "decision_source": source,
        "task_count": len(specs),
        "tasks": specs,
        "waves": [],
    }
    remaining = {str(task["task_id"]): task for task in specs}
    completed: set[str] = set()
    while remaining:
        wave_ids = [
            task_id
            for task_id, task in remaining.items()
            if all(str(dep) in completed for dep in task.get("depends_on") or [])
        ]
        if not wave_ids:
            raise ValueError("task dependency cycle detected during wave planning")
        result["waves"].append(wave_ids)
        completed.update(wave_ids)
        for task_id in wave_ids:
            remaining.pop(task_id)
    if args.enqueue:
        if not args.handoff_dir:
            raise ValueError("--handoff-dir is required with --enqueue")
        enqueue_args = argparse.Namespace(
            handoff_dir=args.handoff_dir,
            batch_json=json.dumps(specs, ensure_ascii=False),
            task_id="", title="", repo="", paths="", depends_on="", brief="", owner="",
            priority="normal", feedback_manifest="", replacement_of="",
        )
        result["enqueue"] = cmd_enqueue(enqueue_args)
    return result


def cmd_budget(args: argparse.Namespace) -> dict[str, Any]:
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        budget = {} if args.clear else dict(queue_data.get("budget") or {})
        if args.set_total_sec is not None:
            budget["max_sec"] = args.set_total_sec
        elif args.extend_sec is not None:
            budget["max_sec"] = int(budget.get("max_sec") or 0) + args.extend_sec
        if args.add_tokens is not None:
            budget["max_tokens"] = int(budget.get("max_tokens") or 0) + args.add_tokens
        if args.consume_tokens is not None:
            budget["consumed_tokens"] = int(budget.get("consumed_tokens") or 0) + args.consume_tokens
        if args.elapsed_sec is not None:
            budget["elapsed_sec"] = args.elapsed_sec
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
        queue_data["budget"] = budget
        _save_queue(handoff_dir, queue_data)
        sync_to_sqlite(handoff_dir, queue_data)
    return {"ok": True, "budget": budget}


def cmd_experiment(args: argparse.Namespace) -> dict[str, Any]:
    if args.decision not in {"keep", "discard"}:
        raise ValueError("experiment decision must be keep or discard")
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    with _queue_lock(handoff_dir):
        queue_data = _load_queue(handoff_dir)
        experiment = {
            "exp_id": f"{args.task_id}-{int(time.time() * 1000)}",
            "task_id": args.task_id,
            "decision": args.decision,
            "baseline_metric": args.baseline_metric,
            "observed_metric": args.observed_metric,
            "evidence_ref": args.evidence_ref or "",
            "at": _now_iso(),
        }
        queue_data.setdefault("experiments", []).append(experiment)
        budget = queue_data.setdefault("budget", {})
        budget["consecutive_discards"] = 0 if args.decision == "keep" else int(budget.get("consecutive_discards") or 0) + 1
        _save_queue(handoff_dir, queue_data)
        connection = connect_state(handoff_dir)
        try:
            with connection:
                connection.execute(
                    "INSERT OR REPLACE INTO experiments(exp_id, task_id, decision, baseline_metric, observed_metric, evidence_ref, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    tuple(experiment.values()),
                )
        finally:
            connection.close()
        sync_to_sqlite(handoff_dir, queue_data)
    return {"ok": True, "experiment": experiment}


def cmd_receive(args: argparse.Namespace) -> dict[str, Any]:
    if args.file == "-":
        event = json.load(sys.stdin)
    else:
        event = json.loads(Path(args.file).expanduser().read_text(encoding="utf-8"))
    if not isinstance(event, dict):
        raise ValueError("Inbox event must be a JSON object")
    required = ("id", "source", "actor", "thread", "human", "addressed", "at", "text")
    missing = [key for key in required if key not in event]
    if missing:
        raise ValueError("Inbox event missing: " + ", ".join(missing))
    source = str(event["source"])
    actor = str(event["actor"])
    namespaced = actor if ":" in actor else f"{source}:{actor}"
    allowed = _normalize_list(args.allowed_actors or "")
    if not allowed:
        queue_data = _load_queue(_ensure_safe_dir(args.handoff_dir))
        allowed = _normalize_list(queue_data.get("allowed_actors"))
    if allowed and namespaced not in allowed:
        raise ValueError(f"Inbox actor is not allowed: {namespaced}")
    handoff_dir = _ensure_safe_dir(args.handoff_dir)
    connection = connect_state(handoff_dir)
    try:
        with connection:
            connection.execute(
                "INSERT OR REPLACE INTO inbox_triggers(trigger_id, source, actor, thread, human, addressed, at, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (str(event["id"]), source, namespaced, str(event["thread"]), int(bool(event["human"])),
                 str(event["addressed"]), str(event["at"]), str(event["text"])),
            )
    finally:
        connection.close()
    meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
    if meta.get("ambiguous_grey_zone"):
        result = {"ok": True, "trigger_id": str(event["id"]), "disposition": "needs_owner_decision"}
        with _queue_lock(handoff_dir):
            queue_data = _load_queue(handoff_dir)
            event_entry = {
                "evt": "NEED_OWNER_DECISION",
                "ref": str(event["id"]),
                "note": str(event["text"]),
            }
            _sync_ledger(handoff_dir, queue_data["tasks"], [event_entry])
            sync_to_sqlite(handoff_dir, queue_data, [event_entry])
            _update_inbox_disposition(handoff_dir, str(event["id"]), result)
        return result
    steer_args = argparse.Namespace(
        handoff_dir=str(handoff_dir),
        message=str(event["text"]),
        task_id="",
        paths=",".join(_normalize_list(meta.get("paths"))),
        trigger_id=str(event["id"]),
        action="auto",
        deliver_herdr=False,
    )
    if meta.get("paths"):
        routed = cmd_steer(steer_args)
        if routed.get("disposition") == "steered":
            _update_inbox_disposition(handoff_dir, str(event["id"]), routed)
            return routed
    enqueue_args = argparse.Namespace(
        handoff_dir=str(handoff_dir),
        batch_json=json.dumps(
            [{
                "task_id": str(event["id"]),
                "title": str(event["text"])[:120],
                "repo": str(meta.get("repo") or ""),
                "paths": _normalize_list(meta.get("paths")),
                "brief": str(meta.get("brief") or ""),
                "priority": "human" if bool(event["human"]) else "normal",
            }]
        ),
        task_id="", title="", repo="", paths="", depends_on="", brief="", owner="",
        priority="normal", feedback_manifest="", replacement_of="",
    )
    result = cmd_enqueue(enqueue_args)
    disposition = {
        "ok": True,
        "trigger_id": str(event["id"]),
        "disposition": "enqueued",
        "enqueued_ids": result["enqueued_ids"],
    }
    _update_inbox_disposition(handoff_dir, str(event["id"]), disposition)
    return disposition


SUBCOMMAND_ALIASES: dict[str, str] = {
    "enqueue": "enqueue",
    "add": "enqueue",
    "next-wave": "next-wave",
    "wave": "next-wave",
    "status": "next-wave",
    "list": "next-wave",
    "set-status": "set-status",
    "update-status": "set-status",
    "ack-spec": "ack-spec",
    "ack": "ack-spec",
    "ruling": "ruling",
    "steer": "steer",
    "init-goal": "init-goal",
    "init": "init-goal",
    "budget": "budget",
    "experiment": "experiment",
    "receive": "receive",
    "decompose": "decompose",
    "plan": "decompose",
}


class _SelfDisclosingQueueParser(SelfDisclosingArgumentParser):
    def error(self, message: str) -> None:
        pointer = (
            "Fix: run `python3 skills/team-lead/scripts/goal-queue.py --help`; "
            "see skills/team-lead/references/ledger.md and skills/team-lead/references/playbook.md"
        )
        sys.stderr.write(
            json.dumps(
                {
                    "ok": False,
                    "error": f"{self.prog}: error: {message}",
                    "fix": pointer,
                    "reference": "skills/team-lead/references/ledger.md",
                },
                ensure_ascii=False,
            )
            + "\n"
            f"  {pointer}\n"
        )
        raise SystemExit(2)


def _normalize_argv(argv: Sequence[str] | None) -> list[str]:
    tokens = list(sys.argv[1:] if argv is None else argv)
    cleaned: list[str] = []
    for tok in tokens:
        if tok == "--json":
            continue
        cleaned.append(tok)
    if not cleaned:
        return cleaned

    subcmd_index: int | None = None
    i = 0
    value_flags = {
        "--handoff-dir",
        "--handoff",
        "--dir",
        "--root",
        "--task-id",
        "--task",
        "--id",
        "--title",
        "--repo",
        "--paths",
        "--path",
        "--depends-on",
        "--dep",
        "--deps",
        "--brief",
        "--owner",
        "--owner-agent",
        "--agent",
        "--assignee",
        "--actor",
        "--batch-json",
        "--batch",
        "--feedback-manifest",
        "--replacement-of",
        "--priority",
        "--max-workers",
        "--status",
        "--pr",
        "--pr-ref",
        "--head",
        "--pr-head",
        "--head-sha",
        "--commit",
        "--sha",
        "--note",
        "--reason",
        "--evidence-json",
        "--superseded-by",
        "--authorization",
        "--run-metrics-json",
        "--trigger-id",
        "--add-paths",
        "--decision",
        "--why",
        "--blast-radius",
        "--message",
        "--action",
        "--intent",
        "--budget-sec",
        "--budget-tokens",
        "--dimensions",
        "--extend-sec",
        "--set-total-sec",
        "--add-tokens",
        "--consume-tokens",
        "--elapsed-sec",
        "--baseline-metric",
        "--observed-metric",
        "--evidence-ref",
        "--file",
        "--allowed-actors",
        "--intents-json",
    }
    while i < len(cleaned):
        tok = cleaned[i]
        if tok in {"-h", "--help"}:
            return cleaned
        if tok in SUBCOMMAND_ALIASES:
            subcmd_index = i
            break
        if tok.startswith("-"):
            if "=" not in tok and tok in value_flags and i + 1 < len(cleaned):
                i += 2
            else:
                i += 1
        else:
            break

    if subcmd_index is not None:
        canonical = SUBCOMMAND_ALIASES[cleaned[subcmd_index]]
        reordered = [canonical, *cleaned[:subcmd_index], *cleaned[subcmd_index + 1 :]]
        return reordered
    return cleaned


def _add_handoff_dir_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--handoff-dir",
        "--handoff",
        "--dir",
        "--root",
        dest="handoff_dir",
        required=True,
        help="Path to handoff/<goal> directory.",
    )
    p.add_argument("--json", action="store_true", default=True, help="Emit JSON output (default True).")


def build_parser() -> argparse.ArgumentParser:
    parser = _SelfDisclosingQueueParser(
        prog="goal-queue.py",
        description="Atomic file-locked Goal queue manager for Batch Mode and Hot-Append Mode.",
    )
    parser.add_argument("--json", action="store_true", default=True, help="Emit JSON output (default True).")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    enqueue_parser = subparsers.add_parser(
        "enqueue",
        aliases=["add"],
        help="Enqueue single or batch tasks with automatic conflict dependency detection.",
    )
    _add_handoff_dir_arg(enqueue_parser)
    enqueue_parser.add_argument("--task-id", "--task", "--id", dest="task_id", default="", help="Unique Task ID (e.g. TK1).")
    enqueue_parser.add_argument("--title", default="", help="Human-readable task title.")
    enqueue_parser.add_argument("--repo", default="", help="Target repository name or relative slug.")
    enqueue_parser.add_argument(
        "--paths",
        "--path",
        dest="paths",
        default="",
        help="Comma-separated owned paths or globs within the target repository.",
    )
    enqueue_parser.add_argument(
        "--depends-on",
        "--dep",
        "--deps",
        dest="depends_on",
        default="",
        help="Comma-separated explicit prerequisite Task IDs.",
    )
    enqueue_parser.add_argument("--brief", default="", help="Relative path to task brief.")
    enqueue_parser.add_argument(
        "--owner",
        "--owner-agent",
        "--agent",
        "--assignee",
        "--actor",
        dest="owner",
        default="",
        help="Assigned writer agent name.",
    )
    enqueue_parser.add_argument(
        "--batch-json",
        "--batch",
        dest="batch_json",
        default="",
        help="JSON array/object string or path to JSON file for Posture 1 batch intake.",
    )
    enqueue_parser.add_argument(
        "--feedback-manifest",
        default="",
        help="Structured original-feedback manifest JSON string or file path.",
    )
    enqueue_parser.add_argument(
        "--replacement-of",
        default="",
        help="Existing Task ID being replaced by this new Task.",
    )
    enqueue_parser.add_argument(
        "--priority", choices=("normal", "human"), default="normal",
        help="Scheduling priority for the task.",
    )
    enqueue_parser.add_argument(
        "--explicit-owner-request",
        "--Explicit-owner-request",
        dest="explicit_owner_request",
        action="store_true",
        default=False,
    )

    wave_parser = subparsers.add_parser(
        "next-wave",
        aliases=["wave", "status", "list"],
        help="Compute the next conflict-free parallel wave of ready tasks.",
    )
    _add_handoff_dir_arg(wave_parser)
    wave_parser.add_argument(
        "--mark-in-progress",
        action="store_true",
        help="Atomically mark selected wave tasks as in_progress and log EVT=DISPATCHED.",
    )
    wave_parser.add_argument(
        "--owner",
        "--owner-agent",
        "--agent",
        "--assignee",
        "--actor",
        dest="owner",
        default="",
        help="Optional owner/agent name to record when marking wave tasks in_progress.",
    )
    wave_parser.add_argument("--max-workers", type=int, default=None)

    status_parser = subparsers.add_parser(
        "set-status",
        aliases=["update-status"],
        help="Atomically update task status in queue.json and ledger.md.",
    )
    _add_handoff_dir_arg(status_parser)
    status_parser.add_argument("--task-id", "--task", "--id", dest="task_id", required=True, help="Task ID to update.")
    status_parser.add_argument(
        "--status",
        required=True,
        choices=VALID_STATUSES,
        help="New task status.",
    )
    status_parser.add_argument(
        "--pr",
        "--pr-ref",
        "--head",
        "--pr-head",
        "--head-sha",
        "--commit",
        "--sha",
        dest="pr",
        default=None,
        help="PR URL, number, receipt ref, or head SHA.",
    )
    status_parser.add_argument("--note", default=None, help="Short status transition note.")
    status_parser.add_argument(
        "--reason",
        default=None,
        help="Reason for handback/blocked transition (alias for --note).",
    )
    status_parser.add_argument(
        "--owner",
        "--owner-agent",
        "--agent",
        "--assignee",
        "--actor",
        dest="owner",
        default=None,
        help="Optional owner/agent name update.",
    )
    status_parser.add_argument(
        "--evidence-json",
        default="",
        help="Structured per-acceptance completion evidence JSON string or file path.",
    )
    status_parser.add_argument(
        "--feedback-manifest",
        default="",
        help="Replacement feedback manifest JSON string or file path for supersession.",
    )
    status_parser.add_argument(
        "--superseded-by",
        default=None,
        help="Replacement Task ID when cancelling a tracked task by supersession.",
    )
    status_parser.add_argument(
        "--authorization",
        default=None,
        help="Explicit authorization reference for an intentional tracked cancellation.",
    )
    status_parser.add_argument(
        "--run-metrics-json",
        default="",
        help="Run metrics JSON object/list to attach to the Task.",
    )
    status_parser.add_argument("--trigger-id", default=None)
    status_parser.add_argument("--keep-working", action="store_true")

    ack_parser = subparsers.add_parser("ack-spec", aliases=["ack"], help="Acknowledge current spec and brief hashes.")
    _add_handoff_dir_arg(ack_parser)
    ack_parser.add_argument("--task-id", "--task", "--id", dest="task_id", default="")
    ack_parser.add_argument("--note", "--reason", dest="note", default=None)

    ruling_parser = subparsers.add_parser("ruling", help="Record a TL ruling and expand owned paths.")
    _add_handoff_dir_arg(ruling_parser)
    ruling_parser.add_argument("--task-id", "--task", "--id", dest="task_id", required=True)
    ruling_parser.add_argument("--add-paths", "--paths", "--path", dest="add_paths", default="")
    ruling_parser.add_argument("--decision", required=True)
    ruling_parser.add_argument("--why", required=True)
    ruling_parser.add_argument("--blast-radius", required=True)

    steer_parser = subparsers.add_parser("steer", help="Deliver an in-scope live steering input.")
    _add_handoff_dir_arg(steer_parser)
    steer_parser.add_argument("--message", "--note", dest="message", required=True)
    steer_parser.add_argument("--task-id", "--task", "--id", dest="task_id", default="")
    steer_parser.add_argument("--paths", "--path", dest="paths", default="")
    steer_parser.add_argument("--trigger-id", default="")
    steer_parser.add_argument("--action", choices=("auto", "steer", "after_run", "restart"), default="auto")
    steer_parser.add_argument("--deliver-herdr", action="store_true", help="Deliver this input now; otherwise warn that it was saved only (no effects replay).")

    init_parser = subparsers.add_parser("init-goal", aliases=["init"], help="Initialize goal intent and budget.")
    _add_handoff_dir_arg(init_parser)
    init_parser.add_argument("--intent", choices=("deliver", "explore", "evolve", "debate", "implement"), default="deliver")
    init_parser.add_argument("--budget-sec", type=int, default=None)
    init_parser.add_argument("--budget-tokens", type=int, default=None)
    init_parser.add_argument("--dimensions", default="")
    init_parser.add_argument("--max-workers", type=int, default=None)
    init_parser.add_argument("--readonly", action="store_true")

    decompose_parser = subparsers.add_parser(
        "decompose",
        aliases=["plan"],
        help="Convert intent JSON into deterministic independent queue task specs.",
    )
    decompose_parser.add_argument(
        "--intents-json",
        "--intents",
        required=True,
        dest="intents_json",
        help="JSON object/list containing the intent records.",
    )
    decompose_parser.add_argument("--enqueue", action="store_true")
    decompose_parser.add_argument("--handoff-dir", "--handoff", "--dir", dest="handoff_dir", default="")

    budget_parser = subparsers.add_parser("budget", help="Adjust an evolve goal budget.")
    _add_handoff_dir_arg(budget_parser)
    budget_parser.add_argument("--extend-sec", type=int, default=None)
    budget_parser.add_argument("--set-total-sec", type=int, default=None)
    budget_parser.add_argument("--add-tokens", type=int, default=None)
    budget_parser.add_argument("--consume-tokens", type=int, default=None)
    budget_parser.add_argument("--elapsed-sec", type=int, default=None)
    budget_parser.add_argument("--clear", action="store_true")

    experiment_parser = subparsers.add_parser("experiment", help="Record keep/discard experiment results.")
    _add_handoff_dir_arg(experiment_parser)
    experiment_parser.add_argument("--task-id", "--task", "--id", dest="task_id", required=True)
    experiment_parser.add_argument("--decision", choices=("keep", "discard"), required=True)
    experiment_parser.add_argument("--baseline-metric", required=True)
    experiment_parser.add_argument("--observed-metric", required=True)
    experiment_parser.add_argument("--evidence-ref", default="")

    receive_parser = subparsers.add_parser("receive", help="Receive a standard JSON Inbox event.")
    _add_handoff_dir_arg(receive_parser)
    receive_parser.add_argument("--file", required=True)
    receive_parser.add_argument("--allowed-actors", default="")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        normalized_argv = _normalize_argv(argv)
        args = parser.parse_args(normalized_argv)
        subcmd = SUBCOMMAND_ALIASES.get(args.subcommand, args.subcommand)
        if subcmd == "enqueue":
            payload = cmd_enqueue(args)
        elif subcmd == "next-wave":
            payload = cmd_next_wave(args)
        elif subcmd == "set-status":
            payload = cmd_set_status(args)
        elif subcmd == "ack-spec":
            payload = cmd_ack_spec(args)
        elif subcmd == "ruling":
            payload = cmd_ruling(args)
        elif subcmd == "steer":
            payload = cmd_steer(args)
        elif subcmd == "init-goal":
            payload = cmd_init_goal(args)
        elif subcmd == "decompose":
            payload = cmd_decompose(args)
        elif subcmd == "budget":
            payload = cmd_budget(args)
        elif subcmd == "experiment":
            payload = cmd_experiment(args)
        elif subcmd == "receive":
            payload = cmd_receive(args)
        else:
            raise ValueError(f"Unknown subcommand: {args.subcommand}")
        _maybe_notify(Path(args.handoff_dir))
        if subcmd != "next-wave" or args.mark_in_progress:
            _maybe_linear_sync(Path(args.handoff_dir))
    except Exception as exc:  # noqa: BLE001
        pointer = (
            "Fix: run `python3 skills/team-lead/scripts/goal-queue.py --help`; "
            "see skills/team-lead/references/ledger.md and skills/team-lead/references/playbook.md"
        )
        sys.stderr.write(
            json.dumps(
                {
                    "ok": False,
                    "error": str(exc),
                    "fix": pointer,
                    "reference": "skills/team-lead/references/ledger.md",
                },
                ensure_ascii=False,
            )
            + "\n"
            f"  {pointer}\n"
        )
        return 2

    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
