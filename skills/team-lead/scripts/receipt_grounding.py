"""Receipt claim parsing and exact exit-code trace matching for team-lead gates."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

_RECEIPT_COMMAND_RE = re.compile(
    r"^\s*(?:(?:[-*]|\d+[.)])\s*)?(?:Verification(?:\s+commands?)?\s*:\s*)?`?((?:python3|pytest|unittest|swiftlint|xcodebuild)\b[^\n]*|(?:swift\s+(?:test|build)|(?:npm|cargo|go)\s+test)\b[^\n]*|(?:\./)?scripts/verify\b[^\n]*)"
)
_EXIT_ZERO_RE = re.compile(r"\bexit(?:\s*code)?\s*(?:=|:)\s*0\b", re.IGNORECASE)
_SUCCESSFUL_MONITOR_STATUS_RE = re.compile(r"\b(?:PR_MERGED|PR_CHECKS_GREEN|WORKFLOW_SUCCESS)\b")


def _normalize_shell_command(command: str) -> str:
    normalized = command.strip()
    while True:
        previous = normalized
        normalized = re.sub(r"\s*(?:\(\s*)?exit\s*=\s*0\s*\)?\s*$", "", normalized, flags=re.IGNORECASE)
        normalized = re.sub(r"\s*(?:—|--|:)\s*(?:PASS|OK)\b\s*$", "", normalized, flags=re.IGNORECASE)
        normalized = normalized.strip().strip("`").strip()
        if normalized == previous:
            return normalized


def _receipt_verification_claims(receipt_text: str) -> list[tuple[str, bool]]:
    claims: dict[str, bool] = {}
    for line in receipt_text.splitlines():
        match = _RECEIPT_COMMAND_RE.match(line)
        if match:
            command = _normalize_shell_command(match.group(1))
            if command:
                claims[command] = claims.get(command, False) or bool(_EXIT_ZERO_RE.search(line))
    return list(claims.items())


def _receipt_verification_commands(receipt_text: str) -> list[str]:
    return [command for command, _ in _receipt_verification_claims(receipt_text)]


def _receipt_success_statuses_missing_exit_zero(receipt_text: str) -> list[str]:
    missing: list[str] = []
    status_line = re.compile(r"(?i)^\s*(?:[-*>]+\s*)?(?:[`*]+)?(?:status|result|outcome)(?:[`*]+)?\s*[:|=-]\s*(.+)$")
    for line in receipt_text.splitlines():
        match = status_line.match(line)
        if match:
            status = _SUCCESSFUL_MONITOR_STATUS_RE.search(match.group(1))
            if status and not _EXIT_ZERO_RE.search(line):
                missing.append(status.group(0))
    return missing


def _event_values(value: Any) -> list[Any]:
    if isinstance(value, dict):
        return [value] + [nested for item in value.values() for nested in _event_values(item)]
    if isinstance(value, list):
        return [nested for item in value for nested in _event_values(item)]
    return [value]


def _event_command(event: Any) -> str:
    candidates: list[str] = []
    for item in _event_values(event):
        if isinstance(item, dict):
            candidates.extend(str(value) for key, value in item.items() if isinstance(value, str) and ("command" in key.lower() or key.lower() in {"cmd", "shell"}))
    return max(candidates, key=len, default="").strip()


def _event_exit_code(event: Any) -> int | None:
    for item in _event_values(event):
        if isinstance(item, dict):
            for key, value in item.items():
                if key.lower() in {"exitcode", "exit_code"} and not isinstance(value, bool):
                    try:
                        return int(value)
                    except (TypeError, ValueError):
                        pass
    for item in _event_values(event):
        if isinstance(item, str):
            match = re.search(r"completed with exit code\s+(\d+)", item, re.IGNORECASE)
            if match:
                return int(match.group(1))
    return None


def _successful_event_commands(events_path: Path) -> list[str]:
    records: dict[str, dict[str, Any]] = {}
    standalone: list[dict[str, Any]] = []
    for line in events_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        call_id = next((str(item.get(key) or "") for item in _event_values(event) if isinstance(item, dict) for key in ("toolCallId", "tool_call_id", "toolCallID") if item.get(key)), "")
        event_success = next((item["success"] for item in _event_values(event) if isinstance(item, dict) and isinstance(item.get("success"), bool)), None)
        command = _event_command(event)
        exit_code = _event_exit_code(event)
        record = records.setdefault(call_id, {}) if call_id else {"command": command}
        if command:
            record["command"] = command
        if exit_code is not None:
            record["exit_code"] = exit_code
        if event_success is not None:
            record["success"] = event_success
        if not call_id:
            standalone.append(record)
    return [str(record["command"]) for record in [*records.values(), *standalone] if record.get("command") and record.get("exit_code") == 0 and record.get("success") is not False]
