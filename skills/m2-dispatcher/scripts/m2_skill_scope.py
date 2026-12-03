"""R4 session skill scope preflight lock."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from skill_runtime import is_safe_local_dir, is_safe_local_file, is_valid_skill_slug, redact_text, safe_read_text

REFERENCE = "skills/m2-dispatcher/references/pr-dag-auto-heal.md"
R4_CODE = "R4_SESSION_SKILL_POLLUTION"
_SKILL_DOC_RE = re.compile(r"(?:^|[^A-Za-z0-9_-])skills/([a-z0-9][a-z0-9_-]*)/SKILL\.md\b")
_SPLIT_RE = re.compile(r"[\s,]+")
_READ_TOOLS = {"view", "read", "cat", "bash"}
_READ_KEYS = ("path", "file", "filename", "target", "command", "cmd")
_ARG_KEYS = ("arguments", "arguments_json", "args", "toolArguments", "parameters")


def register_skill_scope_parser(subparsers, add_compat, suppress: bool = True) -> None:
    parser = subparsers.add_parser("check-skill-scope", aliases=["check-session-skills"])
    add_compat(parser, suppress=suppress)
    parser.add_argument("--skills", action="append", default=argparse.SUPPRESS if suppress else [])
    parser.add_argument("--events-jsonl", "--events", dest="events_jsonl", default=argparse.SUPPRESS if suppress else None)
    parser.add_argument("--session-dir", "--dir", "--handoff-dir", "--handoff-root", dest="session_dir", default=argparse.SUPPRESS if suppress else None)
    parser.add_argument("--max-skills", type=int, default=3)
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS if suppress else False)


def _cli_input_fail(message: str) -> int:
    sys.stderr.write(f"m2_preflight: {redact_text(message)}\nReference: {REFERENCE}\n")
    return 2


def _pollution_pointer() -> None:
    sys.stderr.write(f"m2_preflight: {R4_CODE} detected; split waves to <= max skills.\nReference: {REFERENCE}\n")


def _append_slug(slug: str, seen: set[str], target: list[str]) -> None:
    value = str(slug or "").strip().lower()
    if is_valid_skill_slug(value) and value not in seen:
        seen.add(value)
        target.append(value)


def _path_skills(value: str) -> list[str]:
    return [match.group(1).lower() for match in _SKILL_DOC_RE.finditer(str(value or ""))]


def _parse_flag_skills(raw: list[str]) -> list[str]:
    seen: set[str] = set()
    values: list[str] = []
    for entry in raw:
        for token in (item.strip() for item in _SPLIT_RE.split(str(entry or "")) if item.strip()):
            _append_slug(token, seen, values)
    return values


def _as_json(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {}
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
        current = queue.pop()
        if isinstance(current, dict):
            yield current
            queue.extend(current.values())
        elif isinstance(current, list):
            queue.extend(current)


def _extract_from_node(node: dict[str, Any], seen: set[str], skills: list[str]) -> None:
    skill_obj = node.get("skill")
    if isinstance(skill_obj, dict):
        for key in ("invoked", "invoked_ref"):
            value = skill_obj.get(key)
            if isinstance(value, str):
                _append_slug(value, seen, skills)
                for slug in _path_skills(value):
                    _append_slug(slug, seen, skills)
    tool = _tool_name(node)
    if tool == "skill":
        args = _as_json(node.get("arguments") or node.get("arguments_json") or node.get("args") or node.get("parameters") or {})
        if isinstance(args, dict):
            _append_slug(str(args.get("skill", "")), seen, skills)
    if tool in _READ_TOOLS:
        for key in _READ_KEYS:
            value = node.get(key, "")
            if isinstance(value, str):
                for slug in _path_skills(value):
                    _append_slug(slug, seen, skills)
        for arg_key in _ARG_KEYS:
            value = _as_json(node.get(arg_key, ""))
            if isinstance(value, str):
                for slug in _path_skills(value):
                    _append_slug(slug, seen, skills)
            elif isinstance(value, dict):
                for key in _READ_KEYS:
                    nested = value.get(key, "")
                    if isinstance(nested, str):
                        for slug in _path_skills(nested):
                            _append_slug(slug, seen, skills)


def _skills_from_events(path: Path) -> list[str]:
    text = safe_read_text(path, default="") or ""
    seen: set[str] = set()
    skills: list[str] = []
    for line in text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        for node in _iter_nodes(event):
            _extract_from_node(node, seen, skills)
    return skills


def _wave_split(skills: list[str], max_skills: int) -> list[list[str]]:
    return [skills[index:index + max_skills] for index in range(0, len(skills), max_skills)]


def check_skill_scope(args: argparse.Namespace, emit) -> int:
    if args.max_skills < 1:
        return _cli_input_fail("--max-skills must be >= 1")
    explicit = _parse_flag_skills(getattr(args, "skills", []) or [])
    events_path = None
    session_dir_value = getattr(args, "session_dir", None)
    events_jsonl_value = getattr(args, "events_jsonl", None)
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
    elif not explicit:
        if getattr(args, "_compat", False):
            emit({"ok": True, "code": "R4_SCOPE_SUMMARY", "required_inputs": ["--skills", "--events-jsonl", "--session-dir"], "reference": REFERENCE}, bool(getattr(args, "json", False)))
            return 0
        return _cli_input_fail("check-skill-scope requires --skills and/or readable --events-jsonl/--session-dir")

    collected = list(explicit)
    seen = set(collected)
    if events_path:
        for slug in _skills_from_events(events_path):
            if slug not in seen:
                seen.add(slug)
                collected.append(slug)

    if len(collected) <= args.max_skills:
        emit({"ok": True, "polluted": False, "code": "OK", "skill_count": len(collected), "max_skills": args.max_skills, "skills": collected, "recommended_action": "proceed"}, bool(getattr(args, "json", False)))
        return 0
    payload = {
        "ok": False,
        "polluted": True,
        "code": R4_CODE,
        "skill_count": len(collected),
        "max_skills": args.max_skills,
        "skills": collected,
        "excess_skills": collected[args.max_skills:],
        "recommended_action": "split_waves",
        "wave_split": _wave_split(collected, args.max_skills),
        "reference": REFERENCE,
    }
    emit(payload, bool(getattr(args, "json", False)))
    _pollution_pointer()
    return 1
