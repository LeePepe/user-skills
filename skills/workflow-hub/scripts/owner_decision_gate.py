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
_GOAL_QUEUE_SCRIPT = Path(__file__).resolve().parents[2] / "team-lead" / "scripts" / "goal-queue.py"
_PRIVATE_PATH_RE = re.compile(r"(?:/(?:Users|home)/[^/\s\"'<>]+|/Volumes/[^/\s\"'<>]+)")
_SECRET_RE = re.compile(r"(?i)\b(?:ghp_[A-Za-z0-9_-]{8,}|github_pat_[A-Za-z0-9_]{8,}|lin_api_[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{8,})\b")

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
_NEGATED_CLAUSE_RE = re.compile(r"(?i)\b(?:no|zero|without|never|avoid|prevent)\b|(?:不涉及|严禁|禁止|无)")


class DecisionGateParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        clean = " ".join(str(message).splitlines()).strip()
        sys.stderr.write(f"owner_decision_gate.py: {clean}\n")
        sys.stderr.write("Run `python3 skills/workflow-hub/scripts/owner_decision_gate.py --help` for usage.\n")
        sys.stderr.write("Reference: skills/workflow-hub/SKILL.md\n")
        raise SystemExit(2)


def _scrub(text: Any) -> str:
    val = _PRIVATE_PATH_RE.sub("~", str(text or ""))
    return _SECRET_RE.sub("<redacted>", val)


def _scrub_obj(value: Any) -> Any:
    if isinstance(value, str):
        return _scrub(value)
    if isinstance(value, list):
        return [_scrub_obj(v) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_obj(v) for k, v in value.items()}
    return value


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _ensure_ledger_parent(ledger_path: Path) -> Path:
    resolved = ledger_path.expanduser()
    resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(resolved.parent, 0o700)
    except OSError:
        pass
    return resolved


def _parse_options(raw_options: str | Sequence[Any] | None) -> list[dict[str, str]]:
    if raw_options is None or raw_options == "":
        return []
    parsed: Any = raw_options
    if isinstance(raw_options, str):
        stripped = raw_options.strip()
        if stripped.startswith(("[", "{")):
            parsed = json.loads(stripped)
        else:
            parsed = [part.strip() for part in stripped.split(",") if part.strip()]
    if isinstance(parsed, Mapping):
        return [{"id": str(k), "label": str(v)} for k, v in parsed.items()]
    out: list[dict[str, str]] = []
    if isinstance(parsed, Sequence) and not isinstance(parsed, (str, bytes)):
        for idx, item in enumerate(parsed):
            if isinstance(item, Mapping):
                oid = str(item.get("id") or item.get("key") or item.get("value") or f"opt_{idx}")
                label = str(item.get("label") or item.get("title") or oid)
                out.append({"id": oid, "label": label})
            elif str(item).strip():
                s = str(item).strip()
                out.append({"id": s, "label": s})
    return out


def detect_redlines(*, title: str = "", summary: str = "", redline_flags: str | Sequence[str] | None = None) -> list[str]:
    detected: list[str] = []
    raw_flags: list[str] = []
    if isinstance(redline_flags, str):
        raw_flags = [tok.strip() for tok in redline_flags.split(",") if tok.strip()]
    elif isinstance(redline_flags, Sequence):
        for item in redline_flags:
            raw_flags.extend(tok.strip() for tok in str(item).split(",") if tok.strip())
    for flag in raw_flags:
        norm = flag.casefold().replace("-", "_")
        if norm in REDLINE_CATEGORIES and norm not in detected:
            detected.append(norm)
        elif norm not in REDLINE_CATEGORIES:
            raise ValueError(f"Unknown redline category {flag!r}; allowed: {', '.join(REDLINE_CATEGORIES)}")
    combined = f"{title}\n{summary}"
    for cat in REDLINE_CATEGORIES:
        if cat not in detected:
            for match in _REDLINE_PATTERNS[cat].finditer(combined):
                if not _NEGATED_CLAUSE_RE.search(combined[max(0, match.start() - 20) : match.start()]):
                    detected.append(cat)
                    break
    return detected


def _read_ledger_entries(ledger_path: Path) -> list[dict[str, Any]]:
    if not ledger_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict) and obj.get("event_id"):
                entries.append(obj)
        except json.JSONDecodeError:
            continue
    return entries


def _latest_by_event_id(entries: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for item in entries:
        eid = str(item.get("event_id") or "")
        if eid:
            latest[eid] = dict(item)
    return latest


def _append_ledger_locked(ledger_path: Path, record: Mapping[str, Any]) -> None:
    fd = os.open(str(ledger_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.chmod(ledger_path, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(_scrub_obj(dict(record)), ensure_ascii=False, sort_keys=True) + "\n")


def _unblock_handoff_task(
    handoff_dir_raw: str | Path | None,
    *,
    task_id: str,
    event_id: str,
    choice: str,
    mode: str,
) -> dict[str, Any]:
    if not handoff_dir_raw:
        return {"invoked": False, "reason": "no_handoff_dir"}
    handoff_dir = Path(handoff_dir_raw).expanduser().resolve()
    queue_file = handoff_dir / "queue.json"
    if not queue_file.is_file() or not _GOAL_QUEUE_SCRIPT.is_file():
        return {"invoked": False, "reason": "queue_or_script_absent", "handoff_dir": _scrub(str(handoff_dir))}
    try:
        qdoc = json.loads(queue_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"invoked": False, "reason": "queue_unreadable"}
    tasks = qdoc.get("tasks") if isinstance(qdoc, Mapping) else []
    target = next((t for t in (tasks or []) if isinstance(t, Mapping) and str(t.get("task_id")) == task_id), None)
    if target is None:
        return {"invoked": False, "reason": "task_not_in_queue", "task_id": task_id}

    t_status = str(target.get("status") or "")
    msg = f"[{mode}] {event_id} -> choice={choice}"
    env = {**os.environ, "GTT_LINEAR_SYNC": "0"}
    actions: list[str] = []

    if t_status in {"blocked", "handback"}:
        proc_set = subprocess.run(
            [sys.executable, str(_GOAL_QUEUE_SCRIPT), "set-status", "--handoff-dir", str(handoff_dir),
             "--task-id", task_id, "--status", "in_progress", "--note", msg],
            capture_output=True, text=True, env=env, check=False, timeout=10,
        )
        if proc_set.returncode == 0:
            actions.append("set_status_in_progress")
            t_status = "in_progress"

    if t_status in {"in_progress", "in_review", "changes_requested"}:
        proc_steer = subprocess.run(
            [sys.executable, str(_GOAL_QUEUE_SCRIPT), "steer", "--handoff-dir", str(handoff_dir),
             "--task-id", task_id, "--trigger-id", event_id, "--message", msg],
            capture_output=True, text=True, env=env, check=False, timeout=10,
        )
        if proc_steer.returncode == 0:
            actions.append("steered")

    return {"invoked": bool(actions), "actions": actions, "task_id": task_id, "choice": choice}


def evaluate_blocker(
    *,
    goal: str,
    task: str,
    blocker_id: str,
    title: str = "",
    summary: str = "",
    options: str | Sequence[Any] | None = None,
    recommended: str = "",
    redline_flags: str | Sequence[str] | None = None,
    true_fork: bool = False,
    handoff_dir: str | Path | None = None,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> dict[str, Any]:
    goal_clean, task_clean, blocker_clean = goal.strip(), task.strip(), blocker_id.strip()
    if not goal_clean or not task_clean or not blocker_clean:
        raise ValueError("goal, task, and blocker_id must all be non-empty")
    event_id = f"{goal_clean}:{task_clean}:{blocker_clean}"
    parsed_opts = _parse_options(options)
    redlines = detect_redlines(title=title, summary=summary, redline_flags=redline_flags)
    default_choice = recommended.strip() or (parsed_opts[0]["id"] if parsed_opts else "")

    resolved_ledger = _ensure_ledger_parent(ledger_path)
    lock_path = resolved_ledger.parent / ".owner-decision-ledger.lock"
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        entries = _read_ledger_entries(resolved_ledger)
        latest = _latest_by_event_id(entries)
        if event_id in latest:
            existing = dict(latest[event_id])
            existing["ok"] = True
            existing["deduplicated"] = True
            return existing

        is_escalation = bool(redlines) or bool(true_fork) or not default_choice
        if not is_escalation:
            unblock_receipt = _unblock_handoff_task(
                handoff_dir, task_id=task_clean, event_id=event_id, choice=default_choice, mode="auto_safe_default"
            )
            record: dict[str, Any] = {
                "event_id": event_id,
                "ts": _now_iso(),
                "goal": goal_clean,
                "task": task_clean,
                "blocker_id": blocker_clean,
                "title": _scrub(title),
                "status": "auto_resolved",
                "mode": "auto_safe_default",
                "selected_option": default_choice,
                "options": parsed_opts,
                "reason": "routine_safe_default_no_redlines",
                "redlines": [],
                "unblock_receipt": unblock_receipt,
            }
        else:
            handoff_flag = f" --handoff-dir {_scrub(str(handoff_dir))}" if handoff_dir else ""
            unblock_cmd = (
                f"python3 skills/workflow-hub/scripts/owner_decision_gate.py resolve "
                f"--event-id {event_id} --choice <option>{handoff_flag} --json"
            )
            record = {
                "event_id": event_id,
                "ts": _now_iso(),
                "goal": goal_clean,
                "task": task_clean,
                "blocker_id": blocker_clean,
                "title": _scrub(title),
                "summary": _scrub(summary),
                "status": "pending_owner",
                "mode": "cindy_single_exit",
                "recommended": default_choice or None,
                "options": parsed_opts,
                "true_fork": bool(true_fork),
                "redlines": redlines,
                "unblock_cmd": unblock_cmd,
            }
        _append_ledger_locked(resolved_ledger, record)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)

    return {"ok": True, "deduplicated": False, **_scrub_obj(record)}


def resolve_blocker(
    *, event_id: str, choice: str, note: str = "", handoff_dir: str | Path | None = None, ledger_path: Path = DEFAULT_LEDGER_PATH,
) -> dict[str, Any]:
    eid, picked = event_id.strip(), choice.strip()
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
        if prev.get("status") == "owner_resolved" and prev.get("selected_option") == picked:
            return {**dict(prev), "ok": True, "deduplicated": True}
        goal = str(prev.get("goal") or eid.split(":", 1)[0])
        task = str(prev.get("task") or (eid.split(":")[1] if ":" in eid else ""))
        blocker_id = str(prev.get("blocker_id") or eid.rsplit(":", 1)[-1])
        unblock_receipt = _unblock_handoff_task(handoff_dir, task_id=task, event_id=eid, choice=picked, mode="owner_resolved")
        record = {
            "event_id": eid, "ts": _now_iso(), "goal": goal, "task": task, "blocker_id": blocker_id,
            "title": prev.get("title", ""), "status": "owner_resolved", "mode": "cindy_single_exit",
            "selected_option": picked, "note": _scrub(note), "redlines": list(prev.get("redlines") or []),
            "unblock_receipt": unblock_receipt,
        }
        _append_ledger_locked(resolved_ledger, record)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)
    return {"ok": True, "deduplicated": False, **_scrub_obj(record)}


def list_decisions(*, pending_only: bool = False, goal: str = "", ledger_path: Path = DEFAULT_LEDGER_PATH) -> dict[str, Any]:
    resolved = ledger_path.expanduser()
    latest = _latest_by_event_id(_read_ledger_entries(resolved))
    items = list(latest.values())
    if goal:
        items = [it for it in items if str(it.get("goal")) == goal]
    if pending_only:
        items = [it for it in items if it.get("status") == "pending_owner"]
    counts = {
        "auto_resolved": sum(1 for it in latest.values() if it.get("status") == "auto_resolved"),
        "pending_owner": sum(1 for it in latest.values() if it.get("status") == "pending_owner"),
        "owner_resolved": sum(1 for it in latest.values() if it.get("status") == "owner_resolved"),
    }
    return {
        "ok": True,
        "schema": "owner-decision-gate/v1",
        "ledger_path": _scrub(str(resolved)),
        "counts": counts,
        "items": items,
    }


def build_parser() -> DecisionGateParser:
    p = DecisionGateParser(prog="owner_decision_gate.py", description="95% safe auto-default + 5% Cindy single-exit gate.")
    sub = p.add_subparsers(dest="subcommand", required=True, parser_class=DecisionGateParser)

    ev = sub.add_parser("evaluate", help="Evaluate a blocker against the 4 hard redlines.")
    ev.add_argument("--goal", required=True)
    ev.add_argument("--task", required=True)
    ev.add_argument("--blocker-id", required=True)
    ev.add_argument("--title", default="")
    ev.add_argument("--summary", default="")
    ev.add_argument("--options-json", default="")
    ev.add_argument("--recommended", default="")
    ev.add_argument("--redline-flags", default="")
    ev.add_argument("--true-fork", action="store_true")
    ev.add_argument("--handoff-dir", default="")
    ev.add_argument("--ledger-path", default=str(DEFAULT_LEDGER_PATH))
    ev.add_argument("--json", action="store_true")

    rs = sub.add_parser("resolve", help="Record Owner decision from Cindy and unblock waiting task.")
    rs.add_argument("--event-id", required=True)
    rs.add_argument("--choice", required=True)
    rs.add_argument("--note", default="")
    rs.add_argument("--handoff-dir", default="")
    rs.add_argument("--ledger-path", default=str(DEFAULT_LEDGER_PATH))
    rs.add_argument("--json", action="store_true")

    for name in ("status", "list-pending"):
        st = sub.add_parser(name, help="Inspect decision ledger status or pending owner forks.")
        st.add_argument("--goal", default="")
        st.add_argument("--pending-only", action="store_true", default=(name == "list-pending"))
        st.add_argument("--ledger-path", default=str(DEFAULT_LEDGER_PATH))
        st.add_argument("--json", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(list(argv) if argv is not None else None)
    try:
        if args.subcommand == "evaluate":
            out = evaluate_blocker(
                goal=args.goal, task=args.task, blocker_id=args.blocker_id, title=args.title,
                summary=args.summary, options=args.options_json, recommended=args.recommended,
                redline_flags=args.redline_flags, true_fork=args.true_fork,
                handoff_dir=args.handoff_dir or None, ledger_path=Path(args.ledger_path),
            )
        elif args.subcommand == "resolve":
            out = resolve_blocker(
                event_id=args.event_id, choice=args.choice, note=args.note,
                handoff_dir=args.handoff_dir or None, ledger_path=Path(args.ledger_path),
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
