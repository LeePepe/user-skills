"""Deterministic dispatch safety policy for RSI orchestration."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

_AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_ESCALATED = frozenset({"writer_escalated", "writer-escalated", "coding-escalated", "coding_escalated"})


@dataclass(frozen=True)
class DispatchPreflightVerdict:
    """The complete, side-effect-free result of dispatch preflight."""

    allowed: bool
    reason: str
    agent_name: str
    compacted_add_dirs: tuple[str, ...] = ()
    compacted_command: str = ""
    command_utf8_bytes: int = 0


def _is_subsumed(parent: str, child: str) -> bool:
    # Treat the filesystem root as a distinct explicit capability, not a reason
    # to erase every other add-dir entry.
    if Path(parent).anchor == Path(parent).as_posix() == os.path.sep:
        return False
    try:
        return Path(child).is_relative_to(Path(parent)) and Path(child) != Path(parent)
    except (OSError, ValueError):
        return False


def compact_add_dirs(dirs: Sequence[str]) -> tuple[str, ...]:
    """Normalize add-dir paths, preserving first appearance and explicit parents."""
    normalized: list[str] = []
    for raw in dirs:
        path = os.path.normpath(os.path.expanduser(str(raw)))
        if path not in normalized:
            normalized.append(path)
    return tuple(
        path for path in normalized
        if not any(_is_subsumed(parent, path) for parent in normalized)
    )


def _command_with_compacted_dirs(command: str, add_dirs: tuple[str, ...]) -> str:
    """Canonicalize add-dir options without interpreting the remaining command."""
    if not add_dirs:
        return command
    try:
        tokens = shlex.split(command)
    except ValueError:
        tokens = command.split()
    retained: list[str] = []
    i = 0
    while i < len(tokens):
        if tokens[i] == "--add-dir" and i + 1 < len(tokens):
            i += 2
            continue
        retained.append(tokens[i])
        i += 1
    retained.extend(item for path in add_dirs for item in ("--add-dir", path))
    return shlex.join(retained)


def evaluate_dispatch_preflight(
    *,
    agent_name: str,
    role: str,
    serialized_command: str,
    add_dirs: Sequence[str] = (),
    writer_round: int = 1,
    max_writer_rounds: int = 2,
    pty_canonical_byte_limit: int = 1000,
    exclude_vendor: str | None = None,
    resolved_vendor: str | None = None,
) -> DispatchPreflightVerdict:
    """Validate all deterministic guards before a pane split can occur."""
    compacted = compact_add_dirs(add_dirs)
    command = _command_with_compacted_dirs(serialized_command, compacted)
    base = dict(agent_name=agent_name, compacted_add_dirs=compacted, compacted_command=command,
                command_utf8_bytes=max((len(line.encode("utf-8")) for line in command.splitlines()), default=0))

    if role in _ESCALATED or agent_name in _ESCALATED:
        return DispatchPreflightVerdict(False, "forbidden_escalated_writer", **base)
    if not isinstance(writer_round, int) or not isinstance(max_writer_rounds, int) or writer_round < 1 or writer_round > max_writer_rounds:
        return DispatchPreflightVerdict(False, "writer_round_budget_exceeded", **base)
    if not isinstance(agent_name, str) or _AGENT_NAME_RE.fullmatch(agent_name) is None:
        return DispatchPreflightVerdict(False, "invalid_agent_name", **base)
    if exclude_vendor is not None and exclude_vendor == resolved_vendor:
        return DispatchPreflightVerdict(False, "vendor_exclusion_conflict", **base)
    if any(len(line.encode("utf-8")) >= pty_canonical_byte_limit for line in command.splitlines()):
        return DispatchPreflightVerdict(False, "pty_canonical_line_limit_exceeded", **base)
    return DispatchPreflightVerdict(True, "ok", **base)


def reconcile_post_split_start(*, split_pane_id: str | None, start_exit_code: int) -> dict[str, Any]:
    """Return the deterministic cleanup action after attempting agent start."""
    if start_exit_code == 0:
        return {"ok": True, "cleanup_pane_id": None}
    result: dict[str, Any] = {"ok": False, "cleanup_pane_id": None}
    if split_pane_id:
        result["cleanup_pane_id"] = split_pane_id
        result["cleanup_command"] = ["herdr", "pane", "close", split_pane_id]
    return result


def _paths_overlap(left: str, right: str) -> bool:
    left_path, right_path = Path(os.path.normpath(left)), Path(os.path.normpath(right))
    return left_path == right_path or _is_subsumed(str(left_path), str(right_path)) or _is_subsumed(str(right_path), str(left_path))


def plan_conflict_safe_waves(hypotheses: Sequence[Mapping[str, Any]]) -> list[list[str]]:
    """Topologically schedule non-conflicting hypotheses into deterministic waves."""
    entries = list(hypotheses)
    names = [str(item.get("id", item.get("name", item.get("hypothesis", "")))) for item in entries]
    if any(not name for name in names) or len(set(names)) != len(names):
        raise ValueError("hypotheses must have unique non-empty id/name values")
    index = {name: i for i, name in enumerate(names)}
    deps: list[set[str]] = []
    paths: list[tuple[str, ...]] = []
    for item in entries:
        raw_deps = item.get("depends_on", ())
        if isinstance(raw_deps, str):
            raw_deps = (raw_deps,)
        dep_set = {str(dep) for dep in raw_deps}
        if not dep_set <= index.keys():
            raise ValueError("unknown hypothesis dependency")
        deps.append(dep_set)
        raw_paths = item.get("owned_paths", ())
        if isinstance(raw_paths, str):
            raw_paths = (raw_paths,)
        paths.append(tuple(os.path.normpath(str(path)) for path in raw_paths))

    remaining = set(names)
    completed: set[str] = set()
    waves: list[list[str]] = []
    while remaining:
        ready = [name for name in names if name in remaining and deps[index[name]] <= completed]
        if not ready:
            raise ValueError("dependency cycle")
        wave: list[str] = []
        wave_paths: list[str] = []
        for name in ready:
            candidate = paths[index[name]]
            if any(_paths_overlap(existing, current) for existing in wave_paths for current in candidate):
                continue
            wave.append(name)
            wave_paths.extend(candidate)
        if not wave:
            raise ValueError("unable to schedule conflicting hypotheses")
        waves.append(wave)
        completed.update(wave)
        remaining.difference_update(wave)
    return waves


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="read one JSON request from stdin")
    args = parser.parse_args()
    if not args.json:
        parser.error("--json is required")
    request = json.load(__import__("sys").stdin)
    result = evaluate_dispatch_preflight(**request)
    print(json.dumps(result.__dict__, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
