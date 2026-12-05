"""R11/Phase-0 direct file read budget check for m2-dispatcher."""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

from skill_runtime import is_safe_local_dir, is_safe_local_file, redact_text, safe_read_text

REFERENCE = "skills/m2-dispatcher/references/pr-dag-auto-heal.md"
EVAL_REFERENCE = "skills/m2-dispatcher/references/eval-cases.json"
RECOMMENDATION_EXCEEDED = "Delegate >8 file explorations to fast read-only Explorer role via active runtime adapter"
RECOMMENDATION_WITHIN = "within_budget"

_DIRECT_READ_TOOLS = {"view", "read", "cat", "read_file", "view_file"}
_PATH_KEYS = ("path", "file", "filename", "target", "file_path", "filepath")
_ARG_KEYS = ("arguments", "arguments_json", "args", "toolArguments", "parameters", "input")
_CAT_CMD_RE = re.compile(r"(?:^|[;&|]\s*)\b(?:cat|head|tail|sed|less)\b\s+([^\n;&|]+)")
_SKILL_MD_RE = re.compile(r"(?:^|/)skills/[a-z0-9][a-z0-9_-]*/SKILL\.md$", re.IGNORECASE)
_EXCLUDED_ZONE_RE = re.compile(
    r"(?:^|/)(?:handoff/|\.copilot/session-state/|tmp/|private/tmp/|var/folders/|private/var/folders/)",
    re.IGNORECASE,
)


def register_read_budget_parser(subparsers, add_compat, suppress: bool = True) -> None:
    parser = subparsers.add_parser("check-read-budget", aliases=["check-context-read-budget"])
    add_compat(parser, suppress=suppress)
    parser.add_argument(
        "--events-jsonl",
        "--events",
        dest="events_jsonl",
        default=argparse.SUPPRESS if suppress else None,
    )
    parser.add_argument(
        "--session-dir",
        "--dir",
        "--handoff-dir",
        "--handoff-root",
        dest="session_dir",
        default=argparse.SUPPRESS if suppress else None,
    )
    parser.add_argument(
        "--direct-reads",
        type=int,
        dest="direct_reads",
        default=argparse.SUPPRESS if suppress else None,
    )
    parser.add_argument("--max-direct-reads", type=int, default=8)
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS if suppress else False)


def _cli_input_fail(message: str) -> int:
    sys.stderr.write(f"m2_preflight: {redact_text(message)}\nReference: {REFERENCE} · {EVAL_REFERENCE}\n")
    return 2


def _as_json(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return value
    return value


def _tool_name(node: dict[str, Any]) -> str:
    for key in ("toolName", "tool_name", "name", "tool_start_name"):
        value = node.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return ""


def _iter_nodes(value: Any):
    queue = [value]
    while queue:
        current = queue.pop(0)
        if isinstance(current, dict):
            yield current
            queue.extend(current.values())
        elif isinstance(current, list):
            queue.extend(current)


def _normalize_candidate_path(raw: str) -> str:
    cleaned = str(raw or "").strip().strip("'\"`")
    if not cleaned or cleaned.startswith("-"):
        return ""
    norm = cleaned.replace("\\", "/")
    if _SKILL_MD_RE.search(norm) or _EXCLUDED_ZONE_RE.search(norm):
        return ""
    return redact_text(norm)


def _record_path(raw: str, seen: set[str], target: list[str]) -> None:
    norm = _normalize_candidate_path(raw)
    if norm and norm not in seen:
        seen.add(norm)
        target.append(norm)


def _extract_cat_paths(command_str: str, seen: set[str], target: list[str]) -> None:
    for match in _CAT_CMD_RE.finditer(str(command_str or "")):
        segment = match.group(1).strip()
        try:
            tokens = shlex.split(segment)
        except ValueError:
            tokens = segment.split()
        for token in tokens:
            if token.startswith("-") or token in {"|", ">", ">>", "<", "2>", "2>&1"}:
                continue
            if "/" in token or "." in token:
                _record_path(token, seen, target)


def _extract_from_node(node: dict[str, Any], seen: set[str], paths: list[str]) -> None:
    tool = _tool_name(node)
    if tool in _DIRECT_READ_TOOLS:
        for key in _PATH_KEYS:
            value = node.get(key)
            if isinstance(value, str):
                _record_path(value, seen, paths)
        for arg_key in _ARG_KEYS:
            parsed = _as_json(node.get(arg_key))
            if isinstance(parsed, dict):
                for key in _PATH_KEYS:
                    nested = parsed.get(key)
                    if isinstance(nested, str):
                        _record_path(nested, seen, paths)
    elif tool in {"bash", "shell", "run_shell_command"}:
        for key in ("command", "cmd"):
            value = node.get(key)
            if isinstance(value, str):
                _extract_cat_paths(value, seen, paths)
        for arg_key in _ARG_KEYS:
            parsed = _as_json(node.get(arg_key))
            if isinstance(parsed, dict):
                for key in ("command", "cmd"):
                    nested = parsed.get(key)
                    if isinstance(nested, str):
                        _extract_cat_paths(nested, seen, paths)


def _paths_from_events(path: Path) -> list[str]:
    text = safe_read_text(path, default="") or ""
    seen: set[str] = set()
    paths: list[str] = []
    for line in text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        for node in _iter_nodes(event):
            _extract_from_node(node, seen, paths)
    return paths


def check_read_budget(args: argparse.Namespace, emit) -> int:
    max_reads = int(getattr(args, "max_direct_reads", 8))
    if max_reads < 1:
        return _cli_input_fail("--max-direct-reads must be >= 1")

    explicit_reads = getattr(args, "direct_reads", None)
    if explicit_reads is not None and int(explicit_reads) < 0:
        return _cli_input_fail("--direct-reads must be >= 0")

    events_path: Path | None = None
    events_jsonl_value = getattr(args, "events_jsonl", None)
    session_dir_value = getattr(args, "session_dir", None)
    if events_jsonl_value:
        events_path = Path(events_jsonl_value).expanduser()
        if not is_safe_local_file(events_path):
            return _cli_input_fail(f"missing or unreadable --events-jsonl: {events_path}")
    elif session_dir_value:
        session_dir = Path(session_dir_value).expanduser()
        if not is_safe_local_dir(session_dir):
            return _cli_input_fail(f"missing or unreadable --session-dir: {session_dir}")
        events_path = session_dir / "events.jsonl"
        if not is_safe_local_file(events_path):
            return _cli_input_fail(f"missing or unreadable events.jsonl under --session-dir: {session_dir}")
    elif explicit_reads is None:
        if getattr(args, "_compat", False):
            emit(
                {
                    "ok": True,
                    "gate_tier": "soft_advisory_exit_0",
                    "code": "READ_BUDGET_SUMMARY",
                    "exceeded": False,
                    "direct_read_count": 0,
                    "max_direct_reads": max_reads,
                    "direct_read_paths": [],
                    "recommendation": RECOMMENDATION_WITHIN,
                    "required_inputs": ["--direct-reads", "--events-jsonl", "--session-dir"],
                    "reference": REFERENCE,
                },
                bool(getattr(args, "json", False)),
            )
            return 0
        return _cli_input_fail(
            "check-read-budget requires --direct-reads and/or readable --events-jsonl/--session-dir"
        )

    direct_read_paths = _paths_from_events(events_path) if events_path is not None else []
    explicit_count = int(explicit_reads) if explicit_reads is not None else 0
    direct_read_count = max(explicit_count, len(direct_read_paths))
    exceeded = direct_read_count > max_reads
    payload = {
        "ok": True,
        "gate_tier": "soft_advisory_exit_0",
        "exceeded": exceeded,
        "direct_read_count": direct_read_count,
        "max_direct_reads": max_reads,
        "direct_read_paths": direct_read_paths,
        "recommendation": RECOMMENDATION_EXCEEDED if exceeded else RECOMMENDATION_WITHIN,
        "reference": REFERENCE,
    }
    emit(payload, bool(getattr(args, "json", False)))
    return 0
