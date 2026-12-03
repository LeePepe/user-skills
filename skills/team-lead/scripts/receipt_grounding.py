"""Receipt claim parsing and exact exit-code trace matching for team-lead gates."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

_RECEIPT_COMMAND_RE = re.compile(
    r"^\s*(?:(?:[-*]|\d+[.)])\s*)?(?:Verification(?:\s+commands?)?\s*:\s*)?`?((?:python3|pytest|unittest|swiftlint|xcodebuild)\b[^\n]*|(?:swift\s+(?:test|build)|(?:npm|cargo|go)\s+test)\b[^\n]*|(?:\./)?scripts/verify\b[^\n]*)"
)
_RECEIPT_INLINE_COMMAND_RE = re.compile(
    r"(?:\|\s*`?)((?:python3|pytest|unittest|swiftlint|xcodebuild)\b[^|`\n]*|(?:swift\s+(?:test|build)|(?:npm|cargo|go)\s+test)\b[^|`\n]*|(?:\./)?scripts/verify\b[^|`\n]*)"
)
_EXIT_ZERO_RE = re.compile(r"\bexit(?:\s*code)?\s*(?:=|:)\s*0\b", re.IGNORECASE)
_SUCCESSFUL_MONITOR_STATUS_RE = re.compile(r"\b(?:PR_MERGED|PR_CHECKS_GREEN|WORKFLOW_SUCCESS)\b")
_MONITOR_STATUS_RE = re.compile(
    r"\b(?:PR_MERGED|PR_CHECKS_GREEN|WORKFLOW_SUCCESS|PR_CHECK_CANCELLED|WORKFLOW_CANCELLED|PR_CHECK_FAILED|WORKFLOW_FAILED)\b",
    re.IGNORECASE,
)


def _receipt_status_claims(receipt_text: str) -> list[str]:
    """Return monitor statuses from explicit receipt fields/table cells, not prose."""
    seen: set[str] = set()
    claims: list[str] = []
    field_re = re.compile(r"(?i)(?:^|[|>*-])\s*[`*]*(?:status|result|outcome|conclusion)[`*]*\s*(?:[:|=-]|$)")
    for line in receipt_text.splitlines():
        if not field_re.search(line):
            continue
        for match in _MONITOR_STATUS_RE.finditer(line):
            status = match.group(0).upper()
            if status not in seen:
                seen.add(status)
                claims.append(status)
    return claims


def _receipt_cancelled_failure_conflict(receipt_text: str) -> bool:
    """Detect cancellation being recorded as a check failure, not explanatory text."""
    statuses = set(_receipt_status_claims(receipt_text))
    if "PR_CHECK_FAILED" not in statuses or not any("CANCELLED" in status for status in statuses):
        return False
    for line in receipt_text.splitlines():
        if re.search(r"(?i)status|result|outcome|conclusion|\|", line) and re.search(r"(?:\bCANCELLED\b|PR_CHECK_CANCELLED|WORKFLOW_CANCELLED).*\bPR_CHECK_FAILED\b", line):
            return True
    return True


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
        match = _RECEIPT_COMMAND_RE.match(line) or _RECEIPT_INLINE_COMMAND_RE.search(line)
        if match:
            command = _normalize_shell_command(match.group(1))
            if command:
                claims[command] = claims.get(command, False) or bool(_EXIT_ZERO_RE.search(line))
    return list(claims.items())


def _receipt_verification_commands(receipt_text: str) -> list[str]:
    return [command for command, _ in _receipt_verification_claims(receipt_text)]


def _receipt_success_statuses_missing_exit_zero(receipt_text: str) -> list[str]:
    missing: list[str] = []
    for status in _receipt_status_claims(receipt_text):
        lines = [line for line in receipt_text.splitlines() if re.search(rf"\b{re.escape(status)}\b", line, re.IGNORECASE)]
        if lines and not any(_EXIT_ZERO_RE.search(line) for line in lines):
            if status in {"PR_MERGED", "PR_CHECKS_GREEN", "WORKFLOW_SUCCESS"}:
                missing.append(status)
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


def _successful_event_statuses(events_path: Path) -> list[str]:
    statuses: list[str] = []
    seen: set[str] = set()
    for line in events_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        text = json.dumps(event, ensure_ascii=False)
        event_success = next((item["success"] for item in _event_values(event) if isinstance(item, dict) and isinstance(item.get("success"), bool)), None)
        exit_code = _event_exit_code(event)
        if event_success is False or (exit_code is not None and exit_code != 0):
            continue
        if exit_code != 0 and event_success is not True and not _EXIT_ZERO_RE.search(text):
            continue
        for match in _MONITOR_STATUS_RE.finditer(text):
            status = match.group(0).upper()
            if status not in seen:
                seen.add(status)
                statuses.append(status)
    return statuses


def _discover_events_jsonl(worktree: Path, receipt_path: Path | None = None) -> Path | None:
    """Find the current session trace without treating an absent explicit flag as proof."""
    candidates: list[Path] = []
    for key in ("TEAM_LEAD_EVENTS_JSONL", "COPILOT_EVENTS_JSONL", "COPILOT_AGENT_EVENTS_JSONL"):
        raw = os.environ.get(key, "").strip()
        if raw:
            candidates.append(Path(raw).expanduser())
    session_root = Path.home() / ".copilot" / "session-state"
    session_id = os.environ.get("COPILOT_AGENT_SESSION_ID", "").strip()
    if session_id:
        candidates.append(session_root / session_id / "events.jsonl")
    try:
        recent_sessions = sorted(
            (path / "events.jsonl" for path in session_root.iterdir() if (path / "events.jsonl").is_file()),
            key=lambda path: path.stat().st_mtime_ns,
            reverse=True,
        )
        candidates.extend(recent_sessions[:3])
    except OSError:
        pass
    candidates.extend((
        worktree / "events.jsonl",
        worktree / ".copilot" / "events.jsonl",
        worktree / ".copilot" / "session" / "events.jsonl",
    ))
    if receipt_path is not None:
        receipt_dir = receipt_path.expanduser().resolve().parent
        candidates.extend((receipt_dir / "events.jsonl", receipt_dir.parent / "events.jsonl"))
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            return resolved
    return None
