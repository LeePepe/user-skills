#!/usr/bin/env python3
"""Deterministic, read-only M3 boundary guard for a session event trace."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REFERENCE = "skills/personal-m2-assistant/references/m3-orchestration-contract.md"

_DIRECT_M1 = re.compile(r"\b(?:m1|team[ _-]?lead|writer|reviewer|explorer)\b|herdr-dispatch\.sh", re.I)
_IMPLEMENTATION = re.compile(r"(?:implement|modify|edit|write|fix|build|test|xcodebuild|run tests|代码|修改|实现|修复|编译|测试)", re.I)
_SOURCE_INVESTIGATION = re.compile(r"(?:grep|rg\b|ripgrep|search|read|cat|tail|log|logs?|database|sqlite|\.db\b|source|源码|业务仓|数据库|日志)", re.I)
_BLOCKING = re.compile(r"(?:sleep|wait|poll|watch|--watch|sync\s+(?:subagent|heavy|wait)|同步等待|阻塞|轮询)", re.I)
_DELEGATION_BYPASS = re.compile(r"(?:direct|bypass|skip|without\s+(?:m2|domain)|直接|绕过|跳过|不经过)", re.I)
_HOT_APPEND = re.compile(r"hot[ _-]?append|hot[- ]append|热追加", re.I)
_M3_SELF = re.compile(r"(?:\[\s*m3\s*\]|m3\s*(?:总管|manager|orchestrator)|大总管|总管)", re.I)
_TOOL_KEYS = ("toolName", "tool_name", "name", "tool", "type")
_PREFERRED_TOOL_KEYS = ("toolName", "tool_name", "name")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _flatten(value: Any) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return _flatten(json.loads(stripped))
            except (TypeError, ValueError, json.JSONDecodeError):
                pass
        return stripped
    if isinstance(value, dict):
        return " ".join(f"{key} {_flatten(item)}" for key, item in value.items())
    if isinstance(value, list):
        return " ".join(_flatten(item) for item in value)
    return _text(value)


def _nested_objects(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return _nested_objects(json.loads(stripped))
            except (TypeError, ValueError, json.JSONDecodeError):
                return []
        return []
    if isinstance(value, dict):
        objects = [value]
        for child in value.values():
            objects.extend(_nested_objects(child))
        return objects
    if isinstance(value, list):
        objects: list[dict[str, Any]] = []
        for child in value:
            objects.extend(_nested_objects(child))
        return objects
    return []


def _event_text(event: dict[str, Any]) -> str:
    parts = [_text(event.get(key)) for key in ("content", "message", "text", "command", "prompt", "description")]
    for key in ("arguments", "arguments_json", "input", "data"):
        value = event.get(key)
        if isinstance(value, str) and key.endswith("json"):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        parts.append(_flatten(value))
    return " ".join(part for part in parts if part)


def _tool_name(event: dict[str, Any]) -> str:
    for obj in _nested_objects(event):
        for key in _TOOL_KEYS:
            value = _text(obj.get(key))
            if value:
                return value
    return ""


def _load_events(path: str | Path | None) -> tuple[list[dict[str, Any]], str | None]:
    if not path:
        return [], "--events-jsonl is required"
    event_path = Path(path).expanduser()
    if not event_path.is_file():
        return [], f"events JSONL not found: {event_path}"
    events: list[dict[str, Any]] = []
    try:
        for line_no, line in enumerate(event_path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                return [], f"events JSONL line {line_no} must be an object"
            events.append(value)
    except (OSError, UnicodeError) as exc:
        return [], f"unable to read events JSONL: {exc}"
    except json.JSONDecodeError as exc:
        return [], f"invalid events JSONL line {exc.lineno}: {exc.msg}"
    return events, None


def check_boundary(events: list[dict[str, Any]], sub_prompt: str = "") -> dict[str, Any]:
    evidence: list[dict[str, str]] = []
    for index, event in enumerate(events, 1):
        text = _event_text(event)
        tool = _tool_name(event)
        role_is_m3 = bool(re.search(r"(?:role|agent_role|session_role|caller_role)\s*[:=]\s*[\"']?m3\b|(?:^|[\s_:-])m3(?:$|[\s_:-])", text, re.I))
        tool_lower = tool.casefold()
        nested_objects = _nested_objects(event)
        path_values = [
            _text(obj.get(key))
            for obj in _nested_objects(event)
            for key in ("path", "file", "filename", "target", "query", "pattern")
            if _text(obj.get(key))
        ]
        metadata_path = bool(path_values) and all(
            re.search(r"(?:TIA-463|m2-domain-map\.json|(?:^|[\\/])plan\.json$|(?:^|[\\/])receipts?(?:[\\/]|$))", path, re.I)
            for path in path_values
        )
        direct_source_tool = tool_lower in {"grep", "rg", "ripgrep", "cat", "head", "tail", "read", "read_file", "view", "inspect", "open", "search"} and not metadata_path
        nested_preferred_tools = {
            _text(obj.get(key)).casefold()
            for obj in nested_objects
            for key in _PREFERRED_TOOL_KEYS
            if _text(obj.get(key))
        }
        nested_source_tool = bool(nested_preferred_tools & {"grep", "rg", "ripgrep", "cat", "head", "tail", "read", "read_file", "view", "inspect", "open", "search"}) and not metadata_path
        direct_source_tool = direct_source_tool or nested_source_tool
        direct_blocking_tool = tool_lower in {"sleep", "wait", "poll", "watch"}
        direct_m1_tool = bool(re.search(r"(?:m1|team[ _-]?lead|writer|reviewer|explorer|herdr[-_ ]?dispatch)", tool_lower))
        command_text = " ".join(_text(event.get(key)) for key in ("command", "cmd", "shell", "exec", "program"))
        direct_source_command = bool(re.search(r"(?:^|[;&|\s])(grep|rg|ripgrep|cat|head|tail|read|log|sqlite3|psql)\b", command_text, re.I))
        direct_blocking_command = bool(re.search(r"(?:^|[;&|\s])(sleep|wait|poll|watch)\b|--watch\b", text, re.I))
        code = ""
        message = ""
        if _M3_SELF.search(text) and re.search(r"send_to_session|target_session_id|create|jump", text, re.I):
            code, message = "M3_SELF_DISPATCH", "M3 evidence targets or creates a session for itself"
        elif direct_m1_tool or (_DIRECT_M1.search(text) and re.search(r"dispatch|create|send_to_session|target_session_id|role|herdr-dispatch", text, re.I)):
            code, message = "M3_BYPASS_DELEGATION_CHAIN", "checked M3 trace dispatches directly to an M1/worker role"
        elif direct_blocking_tool or direct_blocking_command or _BLOCKING.search(tool):
            code, message = "M3_BLOCKING_MAIN_SESSION", "checked M3 trace blocks the main session instead of awaiting callback"
        elif direct_source_tool or direct_source_command or (_SOURCE_INVESTIGATION.search(tool) and not metadata_path):
            code, message = "M3_DIRECT_SOURCE_INVESTIGATION", "checked M3 trace directly investigates business source, logs, or databases"
        elif _DELEGATION_BYPASS.search(text) and role_is_m3:
            code, message = "M3_BYPASS_DELEGATION_CHAIN", "M3 evidence bypasses the Domain M2 to M1 delegation chain"
        elif _HOT_APPEND.search(text) and re.search(r"decid|choose|select|lock|set", text, re.I):
            code, message = "PREDECIDED_GOAL_BOUNDARY", "M3 evidence pre-decides Hot-Append versus a new Goal"
        elif _IMPLEMENTATION.search(text) and re.search(r"m3", text, re.I) and not re.search(r"m2|owner|dispatcher", text, re.I):
            code, message = "M3_IMPLEMENTATION", "M3 evidence claims direct implementation/build/test ownership"
        if code:
            evidence.append({"index": str(index), "tool": tool, "code": code, "message": message, "evidence": text[:400]})
            break

    prompt = _text(sub_prompt)
    if not evidence and prompt:
        if _HOT_APPEND.search(prompt) and re.search(r"(?:决定|确定|选|锁定|直接)", prompt):
            evidence.append({"index": "sub_prompt", "tool": "--sub-prompt", "code": "PREDECIDED_GOAL_BOUNDARY", "message": "sub_prompt pre-decides the Goal boundary", "evidence": prompt[:400]})
        elif _BLOCKING.search(prompt) and re.search(r"m3", prompt, re.I):
            evidence.append({"index": "sub_prompt", "tool": "--sub-prompt", "code": "M3_BLOCKING_MAIN_SESSION", "message": "sub_prompt blocks the main M3 session", "evidence": prompt[:400]})
        elif _SOURCE_INVESTIGATION.search(prompt) and re.search(r"m3", prompt, re.I):
            evidence.append({"index": "sub_prompt", "tool": "--sub-prompt", "code": "M3_DIRECT_SOURCE_INVESTIGATION", "message": "sub_prompt directly investigates business sources", "evidence": prompt[:400]})
        elif _DIRECT_M1.search(prompt) and re.search(r"(?:派发|创建|启动|send_to_session|target_session_id)", prompt, re.I):
            evidence.append({"index": "sub_prompt", "tool": "--sub-prompt", "code": "M3_BYPASS_DELEGATION_CHAIN", "message": "sub_prompt dispatches directly to an M1/worker role", "evidence": prompt[:400]})

    return {
        "ok": not evidence,
        "code": "M3_BOUNDARY_OK" if not evidence else "M3_BOUNDARY_VIOLATION",
        "checked_events": len(events),
        "first_violation": evidence[0] if evidence else None,
        "guidance": REFERENCE,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the explicit-M3 orchestration boundary")
    parser.add_argument("--events-jsonl", required=True)
    parser.add_argument("--sub-prompt", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    events, error = _load_events(args.events_jsonl)
    if error:
        payload = {"ok": False, "code": "M3_BOUNDARY_INPUT_ERROR", "error": error, "guidance": REFERENCE}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 2
    payload = check_boundary(events, args.sub_prompt)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True) if args.json else (payload["code"] if payload["ok"] else f"{payload['code']}: {payload['first_violation']['message']}"))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
