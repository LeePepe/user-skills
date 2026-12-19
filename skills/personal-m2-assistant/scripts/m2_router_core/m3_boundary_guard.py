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

DEFAULT_MAX_METADATA_ROUNDS = 2
_FREE_M3_TOOLS = frozenset({
    "ask_user",
    "ask_user_question",
    "ask_user_question_async",
    "send_to_session",
    "manage_user_questions",
    "m2_store_write",
    "m2_space_update",
    "orca_orchestration_send",
    "reply_to_user",
    "write_memory",
    "update_space",
})
_COUNTED_METADATA_TOOLS = frozenset({
    "list_sessions",
    "get_task_digest",
    "list_session_queue",
    "get_chat_history",
    "list_history_devices",
    "get_current_session_id",
    "orca_bot_list",
    "orca_bot_chats",
    "orca_worktree_ps",
})
_FREE_M3_ROUTER_RE = re.compile(
    r"(?:m2-router\.py\s+(?:--plan|--apply|--status|--space|--library|--inbox|status|space|library|inbox)\b"
    r"|orca\s+orchestration\s+(?:send|reply|ask|worker-start)\b)",
    re.I,
)
_COUNTED_ORCA_READ_RE = re.compile(
    r"orca\s+(?:bot\s+(?:list|chats|item\s+list)|worktree\s+ps)\b",
    re.I,
)
_HEAVY_DELEGATE_FIRST_RE = re.compile(
    r"(?:(?:查|读|翻|搜|grep|分析|排查)[^\n]{0,16}(?:源码|代码|仓库|日志|数据库|commit|diff|报错|堆栈)"
    r"|跨(?:时间窗|周|月|季度|多仓|设备)[^\n]{0,12}(?:盘点|汇总|分析|调研|统计)"
    r"|(?:生成|撰写|输出|写一篇|整理成)[^\n]{0,16}(?:完整报告|深度报告|方案文档|设计文档|博客|交付物|deck|spec\.md|design\.md)"
    r"|\b(?:deep\s+research|codebase\s+audit|full\s+inventory|generate\s+deliverable|read\s+source|grep\s+code)\b)",
    re.I,
)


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


def check_round_budget(
    events: list[dict[str, Any]],
    *,
    max_metadata_rounds: int = DEFAULT_MAX_METADATA_ROUNDS,
) -> dict[str, Any]:
    """Bunny-inspired runtime turn round budget for explicit M3 coordinators.

    - Free (0 rounds): dispatching (`send_to_session`), `m2-router.py --plan/--apply/--status/space/library/inbox`,
      Owner prompts (`ask_user*`), and ledger writes.
    - Counted (bounded by `max_metadata_rounds`): lightweight metadata reads (`list_sessions`, `get_task_digest`, etc.);
      parallel calls sharing the same `step_id` / `turn_step` count as a single round.
    """
    budget = max(0, int(max_metadata_rounds))
    free_calls: list[dict[str, str]] = []
    counted_calls: list[dict[str, str]] = []
    seen_steps: set[str] = set()
    rounds_used = 0

    for index, event in enumerate(events, 1):
        tool = _tool_name(event)
        tool_lower = tool.casefold()
        text = _event_text(event)
        nested_tools = {
            _text(obj.get(key)).casefold()
            for obj in _nested_objects(event)
            for key in _PREFERRED_TOOL_KEYS
            if _text(obj.get(key))
        }
        all_tools = ({tool_lower} if tool_lower else set()) | nested_tools

        if (all_tools & _FREE_M3_TOOLS) or _FREE_M3_ROUTER_RE.search(text):
            free_calls.append({"index": str(index), "tool": tool or "m2-router"})
            continue

        matched_meta = sorted(all_tools & _COUNTED_METADATA_TOOLS)
        if not matched_meta and _COUNTED_ORCA_READ_RE.search(text):
            matched_meta = ["orca_metadata_read"]
        if matched_meta:
            step_key = _text(event.get("step_id") or event.get("turn_step"))
            if step_key:
                if step_key not in seen_steps:
                    seen_steps.add(step_key)
                    rounds_used += 1
            else:
                rounds_used += 1
            counted_calls.append({"index": str(index), "tool": matched_meta[0], "step_id": step_key})

    refused = rounds_used > budget
    reminder = ""
    if refused:
        reminder = (
            f"M3 metadata round budget exceeded ({rounds_used}/{budget}). "
            "Stop probing and dispatch to the target Domain M2 or ask the Owner."
        )
    elif rounds_used == budget and budget > 0:
        reminder = (
            f"M3 metadata round budget reached ({rounds_used}/{budget}); "
            "next step should dispatch to Domain M2 or return the plan."
        )
    return {
        "ok": not refused,
        "code": "M3_ROUND_BUDGET_OK" if not refused else "M3_ROUND_BUDGET_EXCEEDED",
        "rounds_used": rounds_used,
        "max_rounds": budget,
        "free_calls": len(free_calls),
        "counted_calls": counted_calls,
        "refused": refused,
        "reminder": reminder,
    }


def check_boundary(
    events: list[dict[str, Any]],
    sub_prompt: str = "",
    *,
    max_metadata_rounds: int = DEFAULT_MAX_METADATA_ROUNDS,
    enforce_round_budget: bool = False,
) -> dict[str, Any]:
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

    round_budget = check_round_budget(events, max_metadata_rounds=max_metadata_rounds)
    if not evidence and enforce_round_budget and round_budget["refused"]:
        evidence.append({
            "index": "round_budget",
            "tool": "round_budget",
            "code": "M3_ROUND_BUDGET_EXCEEDED",
            "message": round_budget["reminder"],
            "evidence": f"rounds_used={round_budget['rounds_used']} max_rounds={round_budget['max_rounds']}",
        })

    return {
        "ok": not evidence,
        "code": "M3_BOUNDARY_OK" if not evidence else "M3_BOUNDARY_VIOLATION",
        "checked_events": len(events),
        "first_violation": evidence[0] if evidence else None,
        "round_budget": round_budget,
        "guidance": REFERENCE,
    }


def check_router_budget(
    *,
    events: list[dict[str, Any]] | None = None,
    message: str = "",
    max_lookup_rounds: int | None = None,
    surface_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bunny-style pre-flight & runtime router budget gate.

    - Zero-round actions: dispatching (`send_to_session`, `orca orchestration send`, `m2-router --plan/--apply`),
      ledger/Space/memory writes, and replying/asking the Owner.
    - Heavy research / source code reading / cross-window inventory / deliverable generation triggers a
      first-step `DISPATCH_FIRST` recommendation and enforces `policy.router_max_lookup_rounds`.
    """
    if max_lookup_rounds is None:
        cfg_rounds = None
        if isinstance(surface_config, dict):
            policy = surface_config.get("policy")
            if isinstance(policy, dict) and policy.get("router_max_lookup_rounds") is not None:
                try:
                    cfg_rounds = int(policy["router_max_lookup_rounds"])
                except (TypeError, ValueError):
                    cfg_rounds = None
        budget = DEFAULT_MAX_METADATA_ROUNDS if cfg_rounds is None else max(0, cfg_rounds)
    else:
        budget = max(0, int(max_lookup_rounds))

    ev_list = list(events or [])
    round_state = check_round_budget(ev_list, max_metadata_rounds=budget)
    clean_msg = _text(message)
    heavy_hit = bool(clean_msg and _HEAVY_DELEGATE_FIRST_RE.search(clean_msg))

    # Also detect direct source/code inspection inside events for pre-flight refusal.
    source_violation = None
    if ev_list:
        boundary_probe = check_boundary(ev_list, max_metadata_rounds=budget, enforce_round_budget=True)
        fv = boundary_probe.get("first_violation")
        if isinstance(fv, dict) and fv.get("code") in {
            "M3_DIRECT_SOURCE_INVESTIGATION",
            "M3_IMPLEMENTATION",
            "M3_ROUND_BUDGET_EXCEEDED",
        }:
            source_violation = fv

    if source_violation is not None:
        action = "REFUSE_AND_DISPATCH"
        code = str(source_violation.get("code") or "ROUTER_BUDGET_EXCEEDED")
        ok = False
        advice = (
            f"Router budget guard refused direct work ({code}): "
            "delegate immediately to the target Domain M2, specialist bot, or M1 code backend."
        )
    elif round_state["refused"]:
        action = "REFUSE_AND_DISPATCH"
        code = "M3_ROUND_BUDGET_EXCEEDED"
        ok = False
        advice = round_state["reminder"]
    elif heavy_hit and round_state["rounds_used"] >= budget and budget > 0:
        action = "REFUSE_AND_DISPATCH"
        code = "ROUTER_HEAVY_TASK_BUDGET_EXHAUSTED"
        ok = False
        advice = (
            f"Heavy research/code/deliverable task reached router_max_lookup_rounds ({round_state['rounds_used']}/{budget}). "
            "Do not do direct investigation; dispatch via m2-router --plan / --apply now."
        )
    elif heavy_hit:
        action = "DISPATCH_FIRST"
        code = "ROUTER_DISPATCH_FIRST_RECOMMENDED"
        ok = True
        advice = (
            f"First-step Bunny gate: heavy research/code/inventory/deliverable request detected. "
            f"Skip direct digging and dispatch on step 1 (remaining metadata lookup budget: {max(0, budget - round_state['rounds_used'])}/{budget})."
        )
    elif round_state["rounds_used"] == budget and budget > 0:
        action = "WARN_DISPATCH_NEXT"
        code = "ROUTER_BUDGET_LIMIT_REACHED"
        ok = True
        advice = round_state["reminder"]
    else:
        action = "ALLOW"
        code = "ROUTER_BUDGET_OK"
        ok = True
        advice = ""

    return {
        "ok": ok,
        "code": code,
        "action": action,
        "heavy_work_detected": heavy_hit,
        "rounds_used": round_state["rounds_used"],
        "max_lookup_rounds": budget,
        "remaining_rounds": max(0, budget - round_state["rounds_used"]),
        "free_calls": round_state["free_calls"],
        "counted_calls": round_state["counted_calls"],
        "refused": not ok,
        "first_violation": source_violation,
        "advice": advice,
        "guidance": REFERENCE,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the explicit-M3 orchestration boundary")
    parser.add_argument("--events-jsonl", required=True)
    parser.add_argument("--sub-prompt", default="")
    parser.add_argument("--max-metadata-rounds", type=int, default=DEFAULT_MAX_METADATA_ROUNDS)
    parser.add_argument("--enforce-round-budget", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    events, error = _load_events(args.events_jsonl)
    if error:
        payload = {"ok": False, "code": "M3_BOUNDARY_INPUT_ERROR", "error": error, "guidance": REFERENCE}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 2
    payload = check_boundary(
        events,
        args.sub_prompt,
        max_metadata_rounds=args.max_metadata_rounds,
        enforce_round_budget=args.enforce_round_budget,
    )
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True) if args.json else (payload["code"] if payload["ok"] else f"{payload['code']}: {payload['first_violation']['message']}"))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
