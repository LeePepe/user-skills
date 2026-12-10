#!/usr/bin/env python3
"""Deterministic, stdlib-only advisor for Cindy runtime plans."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SCENARIOS = {
    "ephemeral_check": {"primitive": "cindy_subagent", "parameters": {"async": True, "max_fan_out": 8}, "drawer": "references/concurrency-and-handoff.md"},
    "multi_worker_team": {"primitive": "cindy_orca", "parameters": {"create_workers": "2..32", "runtime_recovery": "set_worker_runtime"}, "drawer": "references/concurrency-and-handoff.md"},
    "cross_session_handoff": {"primitive": "cindy_helper.send_to_session", "parameters": {"existing_session": "jump", "new_workflow": "create", "delivery_id": True}, "drawer": "references/concurrency-and-handoff.md"},
    "delayed_check": {"primitive": "cindy_scheduler", "parameters": {"pre_run_hook": "exit 2 idle / exit 0 actionable", "closeout": "schedule_delete first"}, "drawer": "references/scheduling-and-remote.md"},
    "remote_compute": {"primitive": "cindy_ssh", "parameters": {"discover": "list_machines first", "identity": "device != provider_device_id"}, "drawer": "references/scheduling-and-remote.md"},
    "rich_delivery": {"primitive": "cindy-ui + cindy_docs", "parameters": {"capability_gate": "rich-answers", "questions": "ask_user_question_async"}, "drawer": "references/rich-delivery-and-questions.md"},
}

ANTI_PATTERNS = {
    "SYNC_POLL_LOOP": ("sleep", "wait", "poll", "--watch"),
    "SEND_TO_SESSION_CREATE_FOR_EPHEMERAL": ("send_to_session", "create", "ephemeral"),
    "ORCA_SERIAL_CREATE_WORKER": ("orca", "create_worker", "serial"),
    "ORCA_POLL_READ_WORKER": ("read_worker", "worker_status", "poll"),
    "DELIVERY_UNKNOWN_BLIND_RESEND": ("DELIVERY_UNKNOWN", "resend", "blind"),
    "RAW_SSH_COMMAND": ("ssh", "raw"),
    "SCHEDULER_NO_PRECHECK_FOR_POLL": ("scheduler", "poll"),
}


def _flatten(value: object) -> str:
    if isinstance(value, dict):
        return " ".join(f"{k} {_flatten(v)}" for k, v in value.items()).lower()
    if isinstance(value, list):
        return " ".join(_flatten(item) for item in value).lower()
    return str(value).lower()


_PRECHECK_KEYS = frozenset({"precheck", "pre_run_hook", "pre_run_hook_present", "schedule_set_pre_run_hook"})
_POLL_KEYS = frozenset({"action", "mode", "operation", "strategy", "behavior", "task", "scheduler"})


def _is_false(value: object) -> bool:
    return isinstance(value, bool) and not value or isinstance(value, str) and value.strip().casefold() in {"", "false", "no", "none", "null", "0"}


def _precheck_states(value: object) -> list[bool]:
    states: list[bool] = []
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = str(key).casefold()
            if normalized in _PRECHECK_KEYS:
                if normalized == "precheck" and isinstance(child, dict):
                    flags = [child[k] for k in ("enabled", "present", "precheck") if k in child]
                    states.append(not flags or any(not _is_false(flag) for flag in flags))
                    if not flags and not child:
                        states[-1] = False
                else:
                    states.append(not _is_false(child))
            states.extend(_precheck_states(child))
    elif isinstance(value, list):
        for child in value:
            states.extend(_precheck_states(child))
    return states


def _has_scheduler_precheck(plan: object) -> bool:
    states = _precheck_states(plan)
    return bool(states) and any(states)


def _has_polling(plan: object, text: str) -> bool:
    if isinstance(plan, dict):
        for key, value in plan.items():
            normalized = str(key).casefold()
            if normalized in _POLL_KEYS and "poll" in _flatten(value):
                return True
            if normalized in {"interval", "poll_interval", "watch", "polling"} and not _is_false(value):
                return True
        return any(_has_polling(value, _flatten(value)) for value in plan.values())
    if isinstance(plan, list):
        return any(_has_polling(value, _flatten(value)) for value in plan)
    return "poll" in text and "scheduler" in text


def _has_raw_ssh(plan: object) -> bool:
    text = _flatten(plan)
    if "cindy_ssh" in text or "cindy-ssh" in text:
        text = text.replace("cindy_ssh", "").replace("cindy-ssh", "")
    return bool(re.search(r"(?:^|[\s'\"`=:])ssh(?:[\s'\"`]|$)|raw\s+ssh", text, re.I))


def audit_plan(plan: object) -> list[dict[str, str]]:
    text = _flatten(plan)
    findings = []
    for code, terms in ANTI_PATTERNS.items():
        normalized_terms = tuple(term.lower() for term in terms)
        if code == "SYNC_POLL_LOOP":
            matched = sum(term in text for term in normalized_terms) >= 2
        elif code == "RAW_SSH_COMMAND":
            matched = _has_raw_ssh(plan)
        elif code == "SCHEDULER_NO_PRECHECK_FOR_POLL":
            matched = _has_polling(plan, text) and not _has_scheduler_precheck(plan)
        else:
            matched = all(term in text for term in normalized_terms)
        if matched:
            findings.append({"code": code, "message": f"plan contains forbidden Cindy anti-pattern: {code}"})
    return findings


def load_input(raw: str) -> object:
    if raw == "-":
        return json.load(sys.stdin)
    return json.loads(raw) if raw.lstrip().startswith(("{", "[")) else json.loads(Path(raw).read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Advise and audit Cindy runtime plans")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("recommend")
    rec.add_argument("--scenario", choices=sorted(SCENARIOS), required=True)
    rec.add_argument("--json", action="store_true")
    audit = sub.add_parser("audit-plan")
    audit.add_argument("--input", required=True, help="JSON object, JSON array, file path, or - for stdin")
    audit.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "recommend":
        payload = {"ok": True, "scenario": args.scenario, **SCENARIOS[args.scenario]}
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        return 0
    try:
        findings = audit_plan(load_input(args.input))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": f"invalid input: {exc}"}, ensure_ascii=False))
        return 1
    payload = {"ok": not findings, "findings": findings}
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
