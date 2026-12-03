"""Receipt claim parsing and exact exit-code trace matching for team-lead gates."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import time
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
_BLOCKED_TRACE_PARTS = {"handoff", "receipts"}
_TRACE_FILE_SIZE_LIMIT = 25 * 1024 * 1024
_TRACE_DISCOVERY_LIMIT = 25
_TRACE_DISCOVERY_WINDOW_SECONDS = 24 * 60 * 60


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
        normalized = re.sub(r"\s*(?:->|—|--)\s*exit\s*=\s*0\s*$", "", normalized, flags=re.IGNORECASE)
        normalized = re.sub(r"\s*(?:—|--|:)\s*(?:PASS|OK)\b\s*(?:\(\s*exit\s*=\s*0\s*\))?\s*$", "", normalized, flags=re.IGNORECASE)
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


def _dict_values(event: Any) -> list[dict[str, Any]]:
    return [item for item in _event_values(event) if isinstance(item, dict)]


def _event_type(event: Any) -> str:
    for item in _dict_values(event):
        value = item.get("type")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _event_session_id(event: Any) -> str:
    for item in _dict_values(event):
        for key in ("sessionId", "session_id", "session"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _event_call_id(event: Any) -> str:
    for item in _dict_values(event):
        for key in ("toolCallId", "tool_call_id", "toolCallID", "call_id", "callId", "tool_use_id"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _event_generic_id(event: Any) -> str:
    for item in _dict_values(event):
        value = item.get("id")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _event_command(event: Any) -> str:
    exact: list[str] = []
    generic: list[str] = []
    for item in _dict_values(event):
        for key in ("command", "cmd", "shell"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                exact.append(value.strip())
        for key, value in item.items():
            lowered = key.lower()
            if isinstance(value, str) and value.strip() and lowered not in {"command", "cmd", "shell"} and ("command" in lowered or lowered.endswith("_cmd")):
                generic.append(value.strip())
    if exact:
        return exact[0]
    return generic[0] if generic else ""


def _event_exit_code(event: Any) -> int | None:
    for item in _dict_values(event):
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


def _event_success(event: Any) -> bool | None:
    for item in _dict_values(event):
        value = item.get("success")
        if isinstance(value, bool):
            return value
        is_error = item.get("is_error")
        if isinstance(is_error, bool):
            return not is_error
    return None


def _strip_command_prefixes(command: str) -> str:
    normalized = command.strip()
    while True:
        previous = normalized
        normalized = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=(?:\"[^\"]*\"|'[^']*'|\S+)\s+)+", "", normalized)
        normalized = re.sub(r"^cd\s+[^;&|]+\s*&&\s*", "", normalized)
        normalized = normalized.strip()
        if normalized == previous:
            break
    return _normalize_shell_command(normalized)


def _is_restricted_trace_path(path: Path) -> bool:
    return any(part.lower() in _BLOCKED_TRACE_PARTS for part in path.parts)


def _is_dataless(path: Path) -> bool:
    try:
        flags = path.stat().st_flags
    except (AttributeError, OSError):
        return False
    dataless = getattr(stat, "UF_DATALESS", 0)
    return bool(dataless and (flags & dataless))


def _trace_mentions_worktree(events_path: Path, worktree: Path) -> bool:
    try:
        text = events_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    if not text:
        return False
    haystack = text.lower()
    worktree_norm = str(worktree.expanduser().resolve()).lower().replace("\\", "/")
    tokens = {
        worktree_norm,
        worktree.name.lower(),
        f"/worktrees/{worktree.name.lower()}",
        f"worktrees/{worktree.name.lower()}",
    }
    if "/worktrees/" in worktree_norm:
        tokens.add(worktree_norm[worktree_norm.rfind("/worktrees/"):])
    return any(token and token in haystack for token in tokens)


def _iter_trace_candidates(root: Path, pattern: str) -> list[Path]:
    if not root.exists():
        return []
    try:
        return [path for path in root.glob(pattern) if path.is_file()]
    except OSError:
        return []


def _discover_events_traces(worktree: Path, receipt_path: Path | None = None) -> list[Path]:
    candidates: list[tuple[float, Path]] = []
    seen: set[Path] = set()
    now = time.time()

    def _add(path: Path) -> None:
        resolved = path.expanduser().resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        if not resolved.is_file() or _is_restricted_trace_path(resolved) or _is_dataless(resolved):
            return
        try:
            st = resolved.stat()
        except OSError:
            return
        if st.st_size > _TRACE_FILE_SIZE_LIMIT:
            return
        if now - st.st_mtime > _TRACE_DISCOVERY_WINDOW_SECONDS:
            return
        candidates.append((st.st_mtime, resolved))

    for key in ("TEAM_LEAD_EVENTS_JSONL", "COPILOT_EVENTS_JSONL", "COPILOT_AGENT_EVENTS_JSONL"):
        raw = os.environ.get(key, "").strip()
        if raw:
            _add(Path(raw))

    session_root = Path(os.environ.get("COPILOT_SESSION_ROOT", "~/.copilot/session-state")).expanduser()
    session_id = os.environ.get("COPILOT_AGENT_SESSION_ID", "").strip()
    if session_id:
        _add(session_root / session_id / "events.jsonl")

    for path in _iter_trace_candidates(session_root, "*/events.jsonl"):
        _add(path)

    claude_root = Path(os.environ.get("CLAUDE_PROJECTS_ROOT", "~/.claude/projects")).expanduser()
    for path in _iter_trace_candidates(claude_root, "*/*.jsonl"):
        _add(path)

    codex_root = Path(os.environ.get("CODEX_SESSIONS_ROOT", "~/.codex/sessions")).expanduser()
    for path in _iter_trace_candidates(codex_root, "*/*/*/rollout-*.jsonl"):
        _add(path)

    for path in (
        worktree / "events.jsonl",
        worktree / ".copilot" / "events.jsonl",
        worktree / ".copilot" / "session" / "events.jsonl",
    ):
        _add(path)

    if receipt_path is not None:
        receipt_dir = receipt_path.expanduser().resolve().parent
        for path in (receipt_dir / "events.jsonl", receipt_dir.parent / "events.jsonl"):
            _add(path)

    matched = [path for _, path in sorted(candidates, key=lambda item: item[0], reverse=True) if _trace_mentions_worktree(path, worktree)]
    return matched[:_TRACE_DISCOVERY_LIMIT]


def _discover_events_jsonl(worktree: Path, receipt_path: Path | None = None) -> Path | None:
    """Find a recent authenticated trace tied to this worktree."""
    traces = _discover_events_traces(worktree, receipt_path)
    return traces[0] if traces else None


def _trace_has_authentic_runtime_envelope(events_path: Path) -> bool:
    if _is_restricted_trace_path(events_path):
        return False
    has_legacy_typed_event = False
    has_copilot_envelope = False
    has_claude_envelope = False
    has_codex_envelope = False
    try:
        lines = events_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return False
    for line in lines:
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        event_type = _event_type(event)
        if event_type in {"session.start", "tool.execution_start", "tool.execution_complete"}:
            has_legacy_typed_event = True
            if event_type == "session.start":
                has_copilot_envelope = True
            if event_type.startswith("tool.execution") and _event_call_id(event):
                has_copilot_envelope = True
        if event_type in {"assistant", "user"} and _event_session_id(event):
            text = json.dumps(event, ensure_ascii=False)
            if "tool_use" in text or "tool_result" in text:
                has_claude_envelope = True
        if event_type in {"session_meta", "function_call", "function_call_output", "exec_command"}:
            has_codex_envelope = True
    return has_copilot_envelope or has_claude_envelope or has_codex_envelope or has_legacy_typed_event


def _events_trace_authentication_error(events_path: Path) -> str | None:
    resolved = events_path.expanduser().resolve()
    if _is_restricted_trace_path(resolved):
        return "trace path is inside handoff/receipts and is not an authenticated runtime session trace"
    if not _trace_has_authentic_runtime_envelope(resolved):
        return "trace JSONL lacks authenticated runtime envelope events (tool/session metadata)"
    return None


def _successful_event_commands(events_path: Path) -> list[str]:
    records: dict[str, dict[str, Any]] = {}
    standalone: list[dict[str, Any]] = []
    if _events_trace_authentication_error(events_path) is not None:
        return []

    for line in events_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        command = _strip_command_prefixes(_event_command(event))
        exit_code = _event_exit_code(event)
        event_success = _event_success(event)
        event_type = _event_type(event)
        call_id = _event_call_id(event)
        if not call_id and event_type in {"function_call", "function_call_output"}:
            call_id = _event_generic_id(event)

        record = records.setdefault(call_id, {}) if call_id else {"command": command}
        if command:
            record["command"] = command
        if exit_code is not None:
            record["exit_code"] = exit_code
        if event_success is not None:
            record["success"] = event_success

        text = json.dumps(event, ensure_ascii=False)
        if event_type == "function_call_output" and "success" not in record:
            if exit_code is not None:
                record["success"] = exit_code == 0
        if event_type in {"assistant", "user"} and "tool_result" in text and "success" not in record:
            record["success"] = event_success is not False and (exit_code is None or exit_code == 0)

        if not call_id:
            standalone.append(record)

    merged = [*records.values(), *standalone]
    commands: list[str] = []
    seen: set[str] = set()
    for record in merged:
        command = str(record.get("command") or "").strip()
        if not command:
            continue
        if record.get("exit_code") != 0:
            continue
        if record.get("success") is False:
            continue
        if command not in seen:
            seen.add(command)
            commands.append(command)
    return commands


def _successful_event_statuses(events_path: Path) -> list[str]:
    if _events_trace_authentication_error(events_path) is not None:
        return []
    statuses: list[str] = []
    seen: set[str] = set()
    for line in events_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        text = json.dumps(event, ensure_ascii=False)
        event_success = _event_success(event)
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
