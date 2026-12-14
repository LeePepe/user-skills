#!/usr/bin/env python3
"""95% Safe Auto-Default + 5% Cindy Single-Exit Blocker Gate (`TK-12`)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Mapping, Sequence

REDLINE_CATEGORIES: tuple[str, ...] = ("destructive_mutation", "external_spend", "public_publish", "cross_arch_pivot")
DEFAULT_LEDGER_PATH = Path.home() / ".local" / "state" / "workflow-hub" / "owner-decision-ledger.jsonl"
_SKILLS_DIR = Path(__file__).resolve().parents[2]
_GOAL_QUEUE_SCRIPT = _SKILLS_DIR / "team-lead" / "scripts" / "goal-queue.py"
for _p in (str(_SKILLS_DIR / "team-lead" / "scripts"), str(_SKILLS_DIR / "skill-contract" / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from skill_runtime.cli_contract import redact_payload, redact_text  # noqa: E402
from contract_core.core_common import load_private_relation_terms, scan_text_for_pii  # noqa: E402

_PATH_SCRUB_RE = re.compile(r"(?:(?:file://)?/(?:Users|home)/[^/\s\"'<>]+|(?:file://)?/Volumes/[^/\s\"'<>]+)")
_EMAIL_SCRUB_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@"
    r"(?!(?:example\.(?:com|org|net|invalid)|(?:users\.)?noreply\.github\.com|multica\.local)\b)"
    r"[A-Za-z0-9.-]+\.(?!example\b|invalid\b|test\b|localhost\b)[A-Za-z]{2,}(?![A-Za-z0-9._%+-])",
    re.IGNORECASE,
)
_BEARER_SCRUB_RE = re.compile(r"(?i)(Bearer\s+)(?!<(?:redacted|secret)>)[A-Za-z0-9._~+/=-]{6,}")
_CRED_KV_RE = re.compile(
    r"(?i)\b(api[_-]?key|auth[_-]?token|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"token|secret|password|passwd|authorization)(\s*[:=]\s*)(?:Bearer\s+)?(?!<(?:redacted|secret)>)[A-Za-z0-9._~+/=-]{6,}"
)
_SECRET_RE = re.compile(
    r"(?:\bsk-[A-Za-z0-9_-]{8,}\b|\bgh[pousr]_[A-Za-z0-9]{8,}\b|\bgithub_pat_[A-Za-z0-9_]{8,}\b|"
    r"\bxox[baprs]-[A-Za-z0-9-]{8,}\b|\bAIza[0-9A-Za-z_-]{16,}\b|\bAKIA[0-9A-Z]{12,}\b|"
    r"\b(?:lin_api|falcon)_[A-Za-z0-9_-]{8,}\b)"
)

_REDLINE_PATTERNS: dict[str, re.Pattern[str]] = {
    "destructive_mutation": re.compile(
        r"(?i)(?:\brm\s+-rf\b|\bdrop\s+(?:table|database|schema)\b|\btruncate\s+table\b|"
        r"\bgit\s+push\s+--force\b|\bforce[- ]push\b|\birreversible\s+(?:delete|wipe|purge)\b|"
        r"删库|强制覆盖主干|不可逆删除|清空生产)"
    ),
    "external_spend": re.compile(
        r"(?i)(?:\b(?:paid\s+subscription|billing\s+upgrade|purchase\s+license|stripe\s+charge|"
        r"credit[- ]card\s+charge|incur\s+cloud\s+cost|paid\s+api\s+tier)\b|付费订阅|产生外部账单|扣费采购)"
    ),
    "public_publish": re.compile(
        r"(?i)(?:\b(?:publish\s+to\s+production\s+blog|deploy\s+public\s+site|app\s+store\s+submit|"
        r"public\s+release\s+publish|push\s+to\s+leepepe\.github\.io|npm\s+publish|pypi\s+upload)\b|"
        r"公开发布外网|自动发博客|提审上架)"
    ),
    "cross_arch_pivot": re.compile(
        r"(?i)(?:\b(?:cross[- ]repo\s+breaking\s+migration|replace\s+primary\s+database|"
        r"rewrite\s+core\s+architecture|change\s+ci\s+gate\s+contract|pivot\s+product\s+direction)\b|"
        r"跨仓破坏性重构|推翻核心架构|更改核心目标)"
    ),
}
_CLAUSE_SPLIT_RE = re.compile(
    r"(?i)[;,\n!?\u3002\uff1b\uff0c]+|\.(?=\s|$)|\b(?:and|but|however|yet|then|or)\b|(?:并且|而且|但是|然而|或者)"
)
_DIRECT_NEGATOR_RE = re.compile(
    r"(?i)(?:(?:^|\b)(?:no|not|never|without|zero|avoid|prevent|do\s+not|don't|must\s+not)\s+"
    r"(?:(?:auto|automatic|manual|public|external|destructive|live|production|prod|remote|force|hard|"
    r"db|database|table|branch|file|files|blog|site|pages|package|release|deploy|deployment|publish|"
    r"publishing|push|pushing|spend|billing|paid|payment|pivot|migration|run|running|execute|executing|"
    r"perform|performing|do|doing|allow|allowing|trigger|triggering|make|making)\s+){0,2}|"
    r"(?:不涉及|严禁|禁止|不执行|切勿|不得)\s*)$"
)
_CLAUSE_CONNECTOR_OR_UNRELATED_RE = re.compile(
    r"(?i)\b(?:while|when|during|before|after|until|unless|if|though|although|with|for|from|into|upon|by|"
    r"downtime|schema|change|error|issue|test|tests|warning|delay|outage|interruption)\b"
)


class DecisionGateParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        clean = " ".join(str(message).splitlines()).strip()
        sys.stderr.write(f"owner_decision_gate.py: {clean}\n")
        sys.stderr.write("Run `python3 skills/workflow-hub/scripts/owner_decision_gate.py --help` for usage.\n")
        sys.stderr.write("Reference: skills/workflow-hub/SKILL.md\n")
        raise SystemExit(2)


def _scrub(text: Any) -> str:
    raw = str(text or "")
    val = _PATH_SCRUB_RE.sub("<path>", raw)
    val = _BEARER_SCRUB_RE.sub(r"\1<secret>", val)
    val = _SECRET_RE.sub("<secret>", val)
    val = _CRED_KV_RE.sub(r"\1\2<secret>", val)
    val = _EMAIL_SCRUB_RE.sub("<email>", val)
    val = redact_text(val)
    for term in load_private_relation_terms():
        val = re.compile(re.escape(term), re.IGNORECASE).sub("<redacted-role>", val)
    return val


def _scrub_obj(value: Any) -> Any:
    if isinstance(value, str):
        return _scrub(value)
    if isinstance(value, list):
        return [_scrub_obj(v) for v in value]
    if isinstance(value, dict):
        return {_scrub(k): _scrub_obj(v) for k, v in value.items()}
    return redact_payload(value)


def _assert_zero_pii(record: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = _scrub_obj(dict(record))
    serialized = json.dumps(cleaned, ensure_ascii=False, sort_keys=True)
    findings = scan_text_for_pii(serialized)
    bad = [str(f.get("code")) for f in findings]
    for label, rx in (("raw_secret", _SECRET_RE), ("raw_bearer", _BEARER_SCRUB_RE), ("raw_path", _PATH_SCRUB_RE), ("raw_email", _EMAIL_SCRUB_RE)):
        if rx.search(serialized):
            bad.append(label)
    if bad:
        raise ValueError(f"Zero-PII gate blocked decision record ({', '.join(bad)})")
    return cleaned
_enforce_zero_pii_record = _assert_zero_pii


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _ensure_ledger_parent(ledger_path: Path) -> Path:
    resolved = ledger_path.expanduser(); resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try: os.chmod(resolved.parent, 0o700)
    except OSError: pass
    return resolved


def _parse_options(raw_options: str | Sequence[Any] | None) -> list[dict[str, str]]:
    if raw_options is None or raw_options == "":
        return []
    parsed: Any = json.loads(raw_options.strip()) if isinstance(raw_options, str) and raw_options.strip().startswith(("[", "{")) else (
        [part.strip() for part in raw_options.split(",") if part.strip()] if isinstance(raw_options, str) else raw_options
    )
    if isinstance(parsed, Mapping):
        return [{"id": str(k), "label": str(v)} for k, v in parsed.items()]
    out: list[dict[str, str]] = []
    if isinstance(parsed, Sequence) and not isinstance(parsed, (str, bytes)):
        for idx, item in enumerate(parsed):
            if isinstance(item, Mapping):
                oid = str(item.get("id") or item.get("key") or item.get("value") or f"opt_{idx}")
                out.append({"id": oid, "label": str(item.get("label") or item.get("title") or oid)})
            elif (s := str(item).strip()):
                out.append({"id": s, "label": s})
    return out


def _is_negated(clause: str, match_start: int) -> bool:
    prefix = clause[:match_start]
    m = _DIRECT_NEGATOR_RE.search(prefix)
    return bool(m and not _CLAUSE_CONNECTOR_OR_UNRELATED_RE.search(m.group(0)))


def _scan_clauses_for_redlines(texts: Sequence[str], detected: list[str]) -> None:
    for raw_text in texts:
        for clause in (c.strip() for c in _CLAUSE_SPLIT_RE.split(str(raw_text or "")) if c.strip()):
            for cat in REDLINE_CATEGORIES:
                if cat not in detected:
                    for match in _REDLINE_PATTERNS[cat].finditer(clause):
                        if not _is_negated(clause, match.start()):
                            detected.append(cat)
                            break


def detect_redlines(
    *, title: str = "", summary: str = "", options: str | Sequence[Any] | None = None,
    selected_option: str = "", redline_flags: str | Sequence[str] | None = None,
) -> list[str]:
    detected: list[str] = []
    raw_flags = [tok.strip() for tok in redline_flags.split(",") if tok.strip()] if isinstance(redline_flags, str) else [
        tok.strip() for item in (redline_flags or ()) for tok in str(item).split(",") if tok.strip()
    ]
    for flag in raw_flags:
        norm = flag.casefold().replace("-", "_")
        if norm not in REDLINE_CATEGORIES:
            raise ValueError(f"Unknown redline category {flag!r}; allowed: {', '.join(REDLINE_CATEGORIES)}")
        if norm not in detected:
            detected.append(norm)
    parsed_opts = _parse_options(options)
    opt_texts = [f"{opt.get('id', '')} {opt.get('label', '')}" for opt in parsed_opts]
    _scan_clauses_for_redlines([title, summary, selected_option, *opt_texts], detected)
    return detected


def _read_ledger_entries(ledger_path: Path) -> list[dict[str, Any]]:
    if not ledger_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in filter(str.strip, ledger_path.read_text(encoding="utf-8").splitlines()):
        try:
            if isinstance(obj := json.loads(line), dict) and obj.get("event_id"):
                entries.append(obj)
        except json.JSONDecodeError:
            continue
    return entries


def _latest_by_event_id(entries: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(it["event_id"]): dict(it) for it in entries if it.get("event_id")}


def _append_ledger_locked(ledger_path: Path, record: Mapping[str, Any]) -> dict[str, Any]:
    cleaned = _enforce_zero_pii_record(record)
    with os.fdopen(os.open(str(ledger_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as fh:
        os.chmod(ledger_path, 0o600); fh.write(json.dumps(cleaned, ensure_ascii=False, sort_keys=True) + "\n")
    return cleaned


def _parse_proc_json(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    try: return parsed if isinstance(parsed := json.loads(proc.stdout), dict) else {}
    except json.JSONDecodeError: return {}


def _unblock_handoff_task(
    handoff_dir_raw: str | Path | None, *, task_id: str, event_id: str, choice: str, mode: str, deliver_herdr: bool | None = None,
) -> dict[str, Any]:
    empty = {"invoked": False, "queue_updated": False, "steer_saved": False, "herdr_delivered": False}
    if not handoff_dir_raw:
        return {**empty, "reason": "no_handoff_dir"}
    handoff_dir = Path(handoff_dir_raw).expanduser().resolve()
    queue_file = handoff_dir / "queue.json"
    if not queue_file.is_file() or not _GOAL_QUEUE_SCRIPT.is_file():
        return {**empty, "reason": "queue_or_script_absent", "handoff_dir": _scrub(str(handoff_dir))}
    try:
        qdoc = json.loads(queue_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {**empty, "reason": "queue_unreadable"}
    target = next((t for t in (qdoc.get("tasks") or [] if isinstance(qdoc, Mapping) else []) if isinstance(t, Mapping) and str(t.get("task_id")) == task_id), None)
    if target is None:
        return {**empty, "reason": "task_not_in_queue", "task_id": task_id}
    if target.get("write_locked") or (qdoc.get("authorization_budget") or {}).get("awaiting_authorization"):
        return {**empty, "reason": "requires_repair_authorization", "task_id": task_id}

    prev_status = t_status = str(target.get("status") or "")
    has_active_owner = bool(str(target.get("owner") or "").strip() and str(target.get("owner")).strip() != "—")
    msg, env = _scrub(f"[{mode}] {event_id} -> choice={choice}"), {**os.environ, "GTT_LINEAR_SYNC": "0"}
    actions, queue_updated, status_transition, steer_saved, herdr_delivered = [], False, None, False, False
    delivery_status = "not_attempted"
    should_deliver = bool(deliver_herdr) if deliver_herdr is not None else bool(os.environ.get("HERDR_SOCKET_PATH") or has_active_owner)

    if t_status in {"blocked", "handback"}:
        ruling = _parse_proc_json(subprocess.run(
            [sys.executable, str(_GOAL_QUEUE_SCRIPT), "ruling", "--handoff-dir", str(handoff_dir), "--task-id", task_id,
             "--decision", msg, "--why", event_id, "--blast-radius", "task"],
            capture_output=True, text=True, env=env, check=False, timeout=10,
        ))
        if ruling.get("ok") is not True:
            return {**empty, "reason": "resolution_not_recorded", "task_id": task_id}
        proc_set = subprocess.run(
            [sys.executable, str(_GOAL_QUEUE_SCRIPT), "set-status", "--handoff-dir", str(handoff_dir), "--task-id", task_id, "--status", "in_progress", "--note", msg],
            capture_output=True, text=True, env=env, check=False, timeout=10,
        )
        set_json = _parse_proc_json(proc_set)
        if set_json.get("ok") is True and set_json.get("status") == "in_progress":
            queue_updated, status_transition, t_status = True, f"{prev_status}->in_progress", "in_progress"
            actions.append("set_status_in_progress")

    if t_status in {"in_progress", "in_review", "changes_requested"}:
        steer_cmd = [sys.executable, str(_GOAL_QUEUE_SCRIPT), "steer", "--handoff-dir", str(handoff_dir), "--task-id", task_id, "--trigger-id", event_id, "--message", msg]
        if should_deliver:
            steer_cmd.append("--deliver-herdr")
        steer_json = _parse_proc_json(subprocess.run(steer_cmd, capture_output=True, text=True, env=env, check=False, timeout=10))
        if steer_json.get("ok") is True and steer_json.get("disposition") == "steered":
            steer_saved = True
            herdr_delivered = bool(steer_json.get("delivered_herdr"))
            delivery_status = str(steer_json.get("delivery_status") or ("delivered" if herdr_delivered else "not_delivered"))
            actions.append("steered_delivered" if herdr_delivered else "steer_saved")
        elif steer_json:
            delivery_status = str(steer_json.get("disposition") or "not_steered")

    invoked = bool((queue_updated or steer_saved) and (herdr_delivered if has_active_owner else True))
    return {
        "invoked": invoked, "queue_updated": queue_updated, "status_transition": status_transition,
        "steer_saved": steer_saved, "herdr_delivered": herdr_delivered, "delivery_status": delivery_status,
        "has_active_owner": has_active_owner, "actions": actions, "task_id": task_id, "choice": _scrub(choice),
    }
_unblock_handoff = _unblock_handoff_task


def evaluate_blocker(
    *, goal: str, task: str, blocker_id: str, title: str = "", summary: str = "",
    options: str | Sequence[Any] | None = None, recommended: str = "", redline_flags: str | Sequence[str] | None = None,
    true_fork: bool = False, handoff_dir: str | Path | None = None, deliver_herdr: bool | None = None, ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> dict[str, Any]:
    goal_clean = _scrub(goal).strip() if goal.strip() else ""
    task_clean = _scrub(task).strip() if task.strip() else ""
    blocker_clean = _scrub(blocker_id).strip() if blocker_id.strip() else ""
    if not goal_clean or not task_clean or not blocker_clean:
        raise ValueError("goal, task, and blocker_id must all be non-empty")
    event_id, parsed_opts = _scrub(f"{goal_clean}:{task_clean}:{blocker_clean}"), _parse_options(options)
    default_choice = recommended.strip() or (parsed_opts[0]["id"] if parsed_opts else "")
    selected_opt_obj = next((o for o in parsed_opts if o["id"] == default_choice), None)
    selected_text = f"{default_choice} {selected_opt_obj['label']}" if selected_opt_obj else default_choice
    redlines = detect_redlines(title=title, summary=summary, options=parsed_opts, selected_option=selected_text, redline_flags=redline_flags)

    resolved_ledger = _ensure_ledger_parent(ledger_path)
    lock_fd = os.open(str(resolved_ledger.parent / ".owner-decision-ledger.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        latest = _latest_by_event_id(_read_ledger_entries(resolved_ledger))
        if event_id in latest:
            existing = dict(latest[event_id])
            prev_receipt = existing.get("unblock_receipt") if isinstance(existing.get("unblock_receipt"), Mapping) else {}
            if handoff_dir and existing.get("status") == "auto_resolved" and not prev_receipt.get("invoked"):
                existing["unblock_receipt"] = _unblock_handoff(
                    handoff_dir, task_id=task_clean, event_id=event_id,
                    choice=str(existing.get("selected_option") or default_choice), mode="auto_safe_default", deliver_herdr=deliver_herdr,
                )
                existing["ts"] = _now_iso()
                return {"ok": True, "deduplicated": True, "retried_unblock": True, **_append_ledger_locked(resolved_ledger, existing)}
            return {"ok": True, "deduplicated": True, **_enforce_zero_pii_record(existing)}

        if not (bool(redlines) or bool(true_fork) or not default_choice):
            unblock_receipt = _unblock_handoff(handoff_dir, task_id=task_clean, event_id=event_id, choice=default_choice, mode="auto_safe_default", deliver_herdr=deliver_herdr)
            record: dict[str, Any] = {
                "event_id": event_id, "ts": _now_iso(), "goal": goal_clean, "task": task_clean, "blocker_id": blocker_clean,
                "title": title, "summary": summary, "status": "auto_resolved", "mode": "auto_safe_default",
                "selected_option": default_choice, "options": parsed_opts, "reason": "routine_safe_default_no_redlines",
                "redlines": [], "unblock_receipt": unblock_receipt,
            }
        else:
            handoff_flag = f" --handoff-dir {_scrub(str(handoff_dir))}" if handoff_dir else ""
            unblock_cmd = f"python3 skills/workflow-hub/scripts/owner_decision_gate.py resolve --event-id {event_id} --choice <option>{handoff_flag} --json"
            record = {
                "event_id": event_id, "ts": _now_iso(), "goal": goal_clean, "task": task_clean, "blocker_id": blocker_clean,
                "title": title, "summary": summary, "status": "pending_owner", "mode": "cindy_single_exit",
                "recommended": default_choice or None, "options": parsed_opts, "true_fork": bool(true_fork),
                "redlines": redlines, "unblock_cmd": unblock_cmd,
            }
        persisted = _append_ledger_locked(resolved_ledger, record)
    finally:
        try: fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally: os.close(lock_fd)
    return {"ok": True, "deduplicated": False, **persisted}


def resolve_blocker(
    *, event_id: str, choice: str, note: str = "", handoff_dir: str | Path | None = None,
    deliver_herdr: bool | None = None, ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> dict[str, Any]:
    eid, picked = _scrub(event_id).strip() if event_id.strip() else "", _scrub(choice).strip() if choice.strip() else ""
    if not eid or not picked:
        raise ValueError("event_id and choice are required")
    resolved_ledger = _ensure_ledger_parent(ledger_path)
    lock_fd = os.open(str(resolved_ledger.parent / ".owner-decision-ledger.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        latest = _latest_by_event_id(_read_ledger_entries(resolved_ledger))
        if eid not in latest:
            raise KeyError(f"event_id not found in ledger: {eid}")
        prev = latest[eid]
        prev_receipt = prev.get("unblock_receipt") if isinstance(prev.get("unblock_receipt"), Mapping) else {}
        if prev.get("status") == "owner_resolved" and prev.get("selected_option") == picked:
            if handoff_dir and not prev_receipt.get("invoked"):
                task = str(prev.get("task") or (eid.split(":")[1] if ":" in eid else ""))
                retry_rec = _unblock_handoff(handoff_dir, task_id=task, event_id=eid, choice=picked, mode="owner_resolved", deliver_herdr=deliver_herdr)
                return {"ok": True, "deduplicated": True, "retried_unblock": True, **_append_ledger_locked(resolved_ledger, {**dict(prev), "ts": _now_iso(), "unblock_receipt": retry_rec})}
            return {"ok": True, "deduplicated": True, **_enforce_zero_pii_record(prev)}
        goal, task = str(prev.get("goal") or eid.split(":", 1)[0]), str(prev.get("task") or (eid.split(":")[1] if ":" in eid else ""))
        blocker_id = str(prev.get("blocker_id") or eid.rsplit(":", 1)[-1])
        unblock_receipt = _unblock_handoff(handoff_dir, task_id=task, event_id=eid, choice=picked, mode="owner_resolved", deliver_herdr=deliver_herdr)
        record = {
            "event_id": eid, "ts": _now_iso(), "goal": goal, "task": task, "blocker_id": blocker_id,
            "title": prev.get("title", ""), "status": "owner_resolved", "mode": "cindy_single_exit",
            "selected_option": picked, "note": note, "resolution_note": note,
            "redlines": list(prev.get("redlines") or []), "unblock_receipt": unblock_receipt,
        }
        persisted = _append_ledger_locked(resolved_ledger, record)
    finally:
        try: fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally: os.close(lock_fd)
    return {"ok": True, "deduplicated": False, **persisted}


def list_decisions(*, pending_only: bool = False, goal: str = "", ledger_path: Path = DEFAULT_LEDGER_PATH) -> dict[str, Any]:
    resolved = ledger_path.expanduser()
    latest = {k: _enforce_zero_pii_record(v) for k, v in _latest_by_event_id(_read_ledger_entries(resolved)).items()}
    items = list(latest.values())
    if goal:
        items = [it for it in items if str(it.get("goal")) == goal]
    if pending_only:
        items = [it for it in items if it.get("status") == "pending_owner"]
    counts = {st: sum(1 for it in latest.values() if it.get("status") == st) for st in ("auto_resolved", "pending_owner", "owner_resolved")}
    return {"ok": True, "schema": "owner-decision-gate/v1", "ledger_path": _scrub(str(resolved)), "counts": counts, "items": items}


def build_parser() -> DecisionGateParser:
    p = DecisionGateParser(prog="owner_decision_gate.py", description="95% safe auto-default + 5% Cindy single-exit gate.")
    sub = p.add_subparsers(dest="subcommand", required=True, parser_class=DecisionGateParser)
    ev = sub.add_parser("evaluate", help="Evaluate a blocker against the 4 hard redlines.")
    ev.add_argument("--goal", required=True); ev.add_argument("--task", required=True); ev.add_argument("--blocker-id", required=True)
    ev.add_argument("--title", default=""); ev.add_argument("--summary", default=""); ev.add_argument("--options-json", default="")
    ev.add_argument("--recommended", default=""); ev.add_argument("--redline-flags", default=""); ev.add_argument("--handoff-dir", default="")
    ev.add_argument("--true-fork", action="store_true"); ev.add_argument("--deliver-herdr", action="store_true", default=None)
    ev.add_argument("--ledger-path", default=str(DEFAULT_LEDGER_PATH)); ev.add_argument("--json", action="store_true")

    rs = sub.add_parser("resolve", help="Record Owner decision from Cindy and unblock waiting task.")
    rs.add_argument("--event-id", required=True); rs.add_argument("--choice", required=True)
    rs.add_argument("--note", default=""); rs.add_argument("--handoff-dir", default="")
    rs.add_argument("--deliver-herdr", action="store_true", default=None)
    rs.add_argument("--ledger-path", default=str(DEFAULT_LEDGER_PATH)); rs.add_argument("--json", action="store_true")

    for name in ("status", "list-pending"):
        st = sub.add_parser(name, help="Inspect decision ledger status or pending owner forks.")
        st.add_argument("--goal", default=""); st.add_argument("--pending-only", action="store_true", default=(name == "list-pending"))
        st.add_argument("--ledger-path", default=str(DEFAULT_LEDGER_PATH)); st.add_argument("--json", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        if args.subcommand == "evaluate":
            out = evaluate_blocker(
                goal=args.goal, task=args.task, blocker_id=args.blocker_id, title=args.title,
                summary=args.summary, options=args.options_json, recommended=args.recommended,
                redline_flags=args.redline_flags, true_fork=args.true_fork,
                handoff_dir=args.handoff_dir or None, deliver_herdr=args.deliver_herdr,
                ledger_path=Path(args.ledger_path),
            )
        elif args.subcommand == "resolve":
            out = resolve_blocker(
                event_id=args.event_id, choice=args.choice, note=args.note,
                handoff_dir=args.handoff_dir or None, deliver_herdr=args.deliver_herdr,
                ledger_path=Path(args.ledger_path),
            )
        else:
            out = list_decisions(pending_only=bool(args.pending_only), goal=args.goal, ledger_path=Path(args.ledger_path))
    except (ValueError, KeyError, json.JSONDecodeError, OSError) as exc:
        err = {"ok": False, "error": _scrub(str(exc)), "reference": "skills/workflow-hub/SKILL.md"}
        sys.stderr.write(f"owner_decision_gate.py: {err['error']}\nReference: skills/workflow-hub/SKILL.md\n")
        if getattr(args, "json", False):
            print(json.dumps(err, ensure_ascii=False))
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2 if getattr(args, "json", False) else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
