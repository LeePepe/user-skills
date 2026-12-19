#!/usr/bin/env python3
"""Canonical Goal reduction, authorization, diagnostics and notification identity."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Iterable

FAILURE_EVENTS = {
    "TASK_BLOCKED", "INPUT_BLOCKED", "HANDBACK", "REVIEW_FAIL", "PR_CHECK_FAILED",
    "TEST_FAILED", "WORKFLOW_TIMEOUT", "NEED_OWNER_DECISION", "NEED_GO",
    "AWAITING_AUTHORIZATION", "TOOL_UNAVAILABLE",
}
RESOLUTION_EVENTS = {
    "DONE", "TASK_DONE", "REVIEW_PASS", "RESOLVED", "RULING", "GO_RECORDED",
    "GOAL_RECORDED", "OWNER_DECISION", "DECISION", "CANCELLED", "ACK",
    "PR_MERGED", "PR_CHECKS_GREEN", "COVERAGE_APPROVED", "P3_CLOSED",
}
REOPENING_EVENTS = FAILURE_EVENTS | {"DISPATCHED", "READY", "HOT_APPEND"}
TASK_REACTIVATION_EVENTS = {"READY", "DISPATCHED", "HOT_APPEND", "ENQUEUED", "REOPENED"}
CALLBACK_EVENTS = RESOLUTION_EVENTS | {"GOAL_DONE"}
TERMINAL = {"done", "cancelled", "canceled"}
TIME_RE = re.compile(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")
_NEGATED_HOLD_RE = re.compile(
    r"\b(?:no|not|never|do\s+not|don't|without|refus\w*|den(?:y|ied)|disallow\w*|unauthoriz\w*|unapprov\w*)\b[^|;.\n]{0,40}\bhold\b"
    r"|\bhold\b[^|;.\n]{0,40}\b(?:not|never|denied|refused|disallowed|unauthorized|unapproved)\b",
    re.I,
)
_AUTHORIZED_HOLD_RE = re.compile(
    r"\b(?:HOLD_CLOSEOUT_AUTHORIZED|HOLD_AUTHORIZED|AUTHORIZED_HOLD|OWNER_HOLD)\b"
    r"|\bhold\b[^|;.\n]{0,40}\b(?:authorized|approved)\b"
    r"|\b(?:authorized|approved|authorize|approve)\s+(?:closeout\s+)?hold\b",
    re.I,
)


def is_authorized_hold_note(note: str) -> bool:
    text = str(note or "")
    if _NEGATED_HOLD_RE.search(text):
        return False
    return bool(_AUTHORIZED_HOLD_RE.search(text))


@dataclass
class ReducedState:
    goal_id: str
    problem_id: str
    epoch: int = 0
    event_seq: int = 0
    spec_sha: str = ""
    actor: str = ""
    status: str = "active"
    goal_is_done: bool = False
    healthy: bool = True
    stale_callbacks: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    unresolved_events: list[dict[str, Any]] = field(default_factory=list)
    stalled: bool = False
    stale_actor: bool = False
    repeated_failure: bool = False
    remaining_repair_rounds: int | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self):
        return asdict(self)


def _fields(line):
    fields = {}
    for segment in line.split("|"):
        match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_-]*)=(.*)", segment)
        if match:
            fields[match[1]] = match[2].strip().strip('"')
        elif "EVT=" in segment:
            fields.update(re.findall(r"\b([A-Za-z_][A-Za-z0-9_-]*)=([^\s]+)", segment))
            note = re.search(r"\bnote=(.*)", segment)
            if note:
                fields["note"] = note[1]
    return fields


def _event(line, seq):
    fields = _fields(line)
    if "EVT" not in fields:
        return None
    raw_epoch = fields.get("execution_epoch", fields.get("epoch"))
    timestamp = TIME_RE.search(line.split("|", 1)[0])
    return {
        **fields, "event": classify_event(fields["EVT"], fields.get("note", "")), "event_seq": int(fields.get("event_seq", seq)),
        "epoch": int(raw_epoch or 0), "explicit_epoch": raw_epoch is not None,
        "spec_sha": fields.get("spec_sha", ""), "actor": fields.get("actor", fields.get("owner", "")),
        "problem_id": fields.get("problem_id", ""),
        "task_id": fields.get("task_id", fields.get("task", "")),
        "event_id": fields.get("event_id", fields.get("id", "")),
        "note": fields.get("note", ""), "timestamp": timestamp[0] if timestamp else "",
        "line": line,
    }


def _load_queue(goal_dir):
    path = goal_dir / "queue.json"
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("tasks", []), list):
        raise ValueError("invalid queue.json")
    value.setdefault("tasks", [])
    return value


def load_lineage(goal_dir):
    path = goal_dir / ".problem-lineage.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _ledger_seed(lines):
    seed = {}
    for line in lines:
        if line.startswith("## "):
            break
        match = re.match(r"- (problem_id|authorization_budget):\s*(.*)", line)
        if match:
            seed[match[1]] = json.loads(match[2]) if match[1] == "authorization_budget" else match[2]
    return seed


def goal_seed(goal_dir):
    ledger = goal_dir / "ledger.md"
    seed = _ledger_seed(ledger.read_text(encoding="utf-8").splitlines()) if ledger.is_file() else {}
    return {**seed, **load_lineage(goal_dir)}


def stable_problem_id(goal_dir: Path, events=()):
    for value in (_load_queue(goal_dir), load_lineage(goal_dir)):
        if value.get("problem_id"):
            return str(value["problem_id"])
    for item in events:
        if item.get("problem_id"):
            return str(item["problem_id"])
    path = goal_dir / ".problem-id"
    if path.is_file() and path.read_text(encoding="utf-8").strip():
        return path.read_text(encoding="utf-8").strip()
    return "problem-" + hashlib.sha256(goal_dir.name.encode()).hexdigest()[:16]


def _queue_gate(queue):
    tasks = queue.get("tasks", [])
    complete = all(str(task.get("status", "")).lower() in TERMINAL for task in tasks)
    missing = any(
        task.get("status") == "done"
        and any(key in task for key in ("feedback_ids", "acceptance_mapping", "acceptance_evidence"))
        and not task.get("acceptance_evidence") for task in tasks
    )
    return {"present": bool(queue), "complete": complete, "missing_evidence": missing}


def _time(value):
    if not value:
        return None
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed


def review_is_blocking(note="", severity=None, blocking=None):
    text = str(note).lower()
    text = re.sub(r"\b(?:no|without|zero|0)\s+p[01](?:\s*[/,]\s*p[01])?", "", text)
    if re.search(r"\bp[01]\b|privacy|private.data|pii|隐私|必需验收|required.acceptance|mandatory.acceptance", text):
        return True
    if str(severity or "").upper() in {"P0", "P1"}:
        return True
    if blocking is not None:
        return str(blocking).lower() not in {"false", "0", "no"}
    return not (str(severity or "").upper() in {"P2", "P3"} or re.search(r"\bp[23]\b|suggestion|advisory|建议", text))


def classify_event(event, note):
    if event != "REVIEW_FAIL":
        return event
    if re.search(r"tool.unavailable|tool.not.found|command.not.found", note, re.I):
        return "TOOL_UNAVAILABLE"
    if re.search(r"PR_CHECK_FAILED|pr.checks?.fail", note, re.I):
        return "PR_CHECK_FAILED"
    if re.search(r"TEST_FAILED|(?:scripts/verify|verification|verify).*(?:probe|fail)|probe.*fail", note, re.I):
        return "TEST_FAILED"
    return event


def _pr_identity(item):
    for text in (item.get("pr", ""), item.get("ref", ""), item["note"]):
        match = re.search(r"(?:/pull/|#|\bPR[_ ]?)(\d+)", text, re.I)
        if match:
            return match[1]
    return "goal"


def _matches(prior, item):
    if prior["epoch"] != item["epoch"] or prior["problem_id"] != item["problem_id"]:
        return False
    task = item["task_id"]
    reference = item.get("resolves") or item.get("resolved_event_id") or item["event_id"]
    if task:
        targets = {part.strip().lower() for part in task.split(",")}
        if prior["task_id"].lower() not in targets:
            return False
        if item.get("resolves"):
            return prior["event_id"] == item["resolves"]
        if prior.get("spec_sha") and item.get("spec_sha") not in {"", prior.get("spec_sha")}:
            return False
        return True
    if item["event"] == "REVIEW_PASS" and (
        prior["event"] == "REVIEW_FAIL" or prior.get("EVT") == "REVIEW_FAIL"
    ) and not prior["task_id"]:
        return (not prior.get("spec_sha") or item.get("spec_sha") in {"", prior.get("spec_sha")})
    return bool(reference and prior["event_id"] == reference)


def reduce_events(goal_dir: Path, lines: Iterable[str], now=None, stall_seconds=1800):
    lines = list(lines)
    parsed = [item for index, line in enumerate(lines, 1) if (item := _event(line, index))]
    queue = _load_queue(goal_dir) or _ledger_seed(lines)
    state = ReducedState(goal_dir.name, queue.get("problem_id") or stable_problem_id(goal_dir, parsed))
    active, dispatches, counts = {}, {}, {}
    actors, retired_actors, retired_specs = set(), set(), set()
    pre_reopen_tasks, unverified_tasks = set(), set()
    saw_done = False
    superseded = False
    same_spec_reopen = False
    unverified_closeout = False
    cancelled = False
    authorized_hold = False
    pr_states = {}
    for item in parsed:
        event, declared = item["event"], item["epoch"]
        explicit = item["explicit_epoch"]
        if explicit and declared < state.epoch:
            state.stale_callbacks.append(item)
            continue
        reopening = event == "GOAL_REOPENED" or (saw_done and event in REOPENING_EVENTS)
        if reopening or (explicit and declared > state.epoch):
            retired_actors.update(actors)
            previous_spec = state.spec_sha
            same_spec_reopen = bool(previous_spec and item["spec_sha"] == previous_spec)
            if previous_spec and item.get("spec_sha") != previous_spec:
                retired_specs.add(previous_spec)
            pre_reopen_tasks.update(prior["task_id"].lower() for prior in active.values() if prior["task_id"])
            pre_reopen_tasks.update(task_id.lower() for task_id in dispatches if task_id)
            unverified_tasks.clear()
            unverified_closeout = False
            state.epoch = max(state.epoch + 1, declared)
            authorized_hold = False
            active, dispatches, counts, actors, pr_states = {}, {}, {}, set(), {}
            state.spec_sha = ""
            saw_done, cancelled, state.goal_is_done = False, False, False
        item["epoch"] = declared if explicit else state.epoch
        item["problem_id"] = item["problem_id"] or state.problem_id
        actor, spec, task = item["actor"], item["spec_sha"], item["task_id"]
        task_ids = {part.strip().lower() for part in task.split(",")} - {""} if task else set()
        current_actor = actor in actors
        if state.epoch and not explicit and event in CALLBACK_EVENTS | FAILURE_EVENTS and not reopening:
            old_identity = (actor in retired_actors and not current_actor) or (
                spec in retired_specs and (not current_actor if event in CALLBACK_EVENTS else spec != state.spec_sha)
            )
            frozen_tasks = task_ids & pre_reopen_tasks
            active_spec_tasks = {prior["task_id"] for prior in active.values() if prior.get("spec_sha")}
            unbound = event in CALLBACK_EVENTS and not current_actor and (
                frozen_tasks or (task in active_spec_tasks and not same_spec_reopen and not actor and not spec)
            )
            if old_identity or unbound or saw_done:
                state.stale_callbacks.append(item)
                if unbound:
                    unverified_tasks.update(frozen_tasks)
                continue
        if event in TASK_REACTIVATION_EVENTS:
            pre_reopen_tasks.difference_update(task_ids)
            unverified_tasks.difference_update(task_ids)
        if event in {"OWNER_DECISION", "GO_RECORDED", "DECISION"} and is_authorized_hold_note(item.get("note", "")):
            authorized_hold = True
        if spec and event not in CALLBACK_EVENTS:
            state.spec_sha = spec
            retired_specs.discard(spec)
        if actor and event not in CALLBACK_EVENTS:
            actors.add(actor)
        state.actor = actor or state.actor
        state.spec_sha = state.spec_sha or spec
        state.event_seq = max(state.event_seq, item["event_seq"])
        state.events.append(item)
        key = (state.epoch, item["problem_id"], task, item["event_id"] or item["event_seq"])
        stream = (state.epoch, item["problem_id"], task)
        if event in FAILURE_EVENTS and (
            event != "REVIEW_FAIL" or review_is_blocking(item["note"], item.get("severity"), item.get("blocking"))
        ):
            active[key] = item
            counts.setdefault(stream, set()).add((event, item["note"], actor, item.get("event_fingerprint", "")))
        if event == "GOAL_SUPERSEDED":
            active.clear()
            dispatches.clear()
            counts.clear()
            pr_states.clear()
            superseded = True
            saw_done = True
            state.goal_is_done = True
        elif event in RESOLUTION_EVENTS:
            for prior_key, prior in list(active.items()):
                if prior.get("spec_sha") and not same_spec_reopen and not item.get("spec_sha") and not item.get("actor") and not item.get("resolves"):
                    continue
                if _matches(prior, item):
                    active.pop(prior_key)
            if task:
                dispatches.pop(task, None)
                if explicit or current_actor:
                    unverified_tasks.difference_update(task_ids)
            if not any((prior["epoch"], prior["problem_id"], prior["task_id"]) == stream for prior in active.values()):
                counts.pop(stream, None)
            if event in {"COVERAGE_APPROVED", "GO_RECORDED", "P3_CLOSED"}:
                active = {key: prior for key, prior in active.items() if not (
                    prior["problem_id"] == item["problem_id"] and not prior["task_id"]
                    and prior["event"] in {"NEED_GO", "NEED_OWNER_DECISION"}
                )}
        if event == "DISPATCHED":
            dispatches[task] = item
        elif task and task in dispatches and event not in FAILURE_EVENTS:
            dispatches[task] = item
        pr_key = _pr_identity(item)
        if event == "PR_MONITOR":
            pr_states[pr_key] = bool(re.search(r"pending|workflow_timeout", item["note"], re.I))
        elif event in {"PR_MERGED", "PR_CHECKS_GREEN"}:
            pr_states[pr_key] = False
            if pr_key != "goal":
                pr_states.pop("goal", None)
        if event == "CANCELLED" and not task:
            cancelled = True
        if event == "GOAL_DONE":
            unverified_closeout = bool(unverified_tasks and not (explicit or current_actor))
            saw_done = state.goal_is_done = not unverified_closeout
            if actor and state.goal_is_done:
                actors.add(actor)
    # A legacy closed epoch is historical; a later reopen starts a clean stream.
    state.unresolved_events = list(active.values())
    state.failures = sorted({item["event"] for item in active.values()})
    gate, pending = _queue_gate(queue), any(pr_states.values()) and not authorized_hold
    state.status = "superseded" if superseded else ("done" if state.goal_is_done else "active")
    state.healthy = not active
    if active:
        state.status = "blocked"
    if state.goal_is_done and (active or not gate["complete"] or gate["missing_evidence"] or pending):
        state.goal_is_done, state.healthy, state.status = False, False, "needs_verification"
    if unverified_closeout and unverified_tasks and not active:
        state.healthy, state.status = False, "needs_verification"
    if cancelled and not state.goal_is_done:
        state.status, state.healthy = "cancelled", True
    if superseded:
        state.goal_is_done, state.healthy, state.status = True, True, "superseded"
    clock = _time(now) if isinstance(now, str) else (now or dt.datetime.now(dt.timezone.utc))
    latest = max((_time(item["timestamp"]) for item in dispatches.values() if item["timestamp"]), default=None)
    state.stalled = bool(latest and not state.goal_is_done and (clock - latest).total_seconds() >= stall_seconds)
    state.stale_actor = bool(state.stale_callbacks)
    state.repeated_failure = any(
        len(counts.get((item["epoch"], item["problem_id"], item["task_id"]), set())) > 1 for item in active.values()
    )
    state.remaining_repair_rounds = authorization_budget(queue)["remaining_repair_rounds"]
    state.diagnostics = {"queue": gate, "pr_monitor_pending": pending, "budget": resource_decision(queue)}
    return state


def reduce_ledger(goal_dir, now=None):
    path = goal_dir / "ledger.md"
    return reduce_events(goal_dir, path.read_text(encoding="utf-8").splitlines() if path.is_file() else [], now)


def refresh_queue_state(goal_dir, queue):
    state = reduce_ledger(goal_dir)
    queue["execution_epoch"] = max(int(queue.get("execution_epoch", 0)), state.epoch)
    repairs = {task["task_id"] for task in queue["tasks"] if task.get("pending_repair_round") and not task.get("write_locked")}
    queue["workflow_dispatch_blocked"] = state.status == "needs_verification" or any(
        item["event"] != "REVIEW_FAIL" or item["task_id"] not in repairs for item in state.unresolved_events
    )
    return queue


def state_summary(states):
    states = list(states)
    return {
        "healthy": all(state.healthy for state in states),
        "status": states[0].status if len(states) == 1 else ("blocked" if any(not s.healthy for s in states) else "active"),
        "stalled": any(state.stalled for state in states), "stale_actor": any(state.stale_actor for state in states),
        "repeated_failure": any(state.repeated_failure for state in states),
        "remaining_repair_rounds": min((s.remaining_repair_rounds for s in states if s.remaining_repair_rounds is not None), default=None),
    }


def authorization_budget(queue):
    value = dict(queue.get("authorization_budget") or {})
    rounds = int(value.get("authorized_rounds", 2))
    value.setdefault("authorized_rounds", rounds)
    value.setdefault("repair_rounds_used", 0)
    value.setdefault("initial_round_claimed", bool(value.get("active_round") or value["repair_rounds_used"]))
    remaining = max(0, rounds - int(value["initial_round_claimed"]) - int(value["repair_rounds_used"]))
    value["remaining_repair_rounds"] = min(int(value.get("remaining_repair_rounds", remaining)), remaining)
    value.setdefault("replan_rounds", 0)
    value.setdefault("max_replans", 2)
    value.setdefault("resource_budget", {"implementation": 60, "verification": 20, "recovery": 15, "handoff": 5})
    value.setdefault("checkpoints", [50, 70, 85, 95])
    value.setdefault("consumed_callbacks", {})
    if isinstance(value["consumed_callbacks"], list):
        value["consumed_callbacks"] = {key: True for key in value["consumed_callbacks"]}
    return value


def claim_initial_round(queue):
    budget = authorization_budget(queue)
    if not budget["initial_round_claimed"]:
        if budget["remaining_repair_rounds"] <= 0:
            raise ValueError("AWAITING_AUTHORIZATION: no authorized rounds")
        budget.update(initial_round_claimed=True, active_round=1)
        budget["remaining_repair_rounds"] -= 1
    queue["authorization_budget"] = budget
    return budget


def init_authorization(queue, rounds=None):
    budget = authorization_budget(queue)
    if rounds is not None:
        if rounds < 1:
            raise ValueError("authorized-rounds must be at least 1")
        if (budget["initial_round_claimed"] or budget["repair_rounds_used"]) and rounds != budget["authorized_rounds"]:
            raise ValueError("existing authorization cannot be reset by init-goal")
        used = int(budget["initial_round_claimed"]) + int(budget["repair_rounds_used"])
        budget.update(authorized_rounds=rounds, remaining_repair_rounds=max(0, rounds - used))
    queue["authorization_budget"] = budget


def ledger_metadata(text, queue):
    values = {"problem_id": queue["problem_id"], "authorization_budget": json.dumps(authorization_budget(queue), sort_keys=True)}
    for key, value in values.items():
        line = f"- {key}: {value}"
        pattern = rf"(?m)^- {key}:.*$"
        text = re.sub(pattern, lambda _: line, text, count=1) if re.search(pattern, text) else text.replace("\n", f"\n{line}\n", 1)
    return text


def consume_repair_round(queue, task_id="", epoch=0, event_fingerprint="", round_index=None):
    budget = authorization_budget(queue)
    round_index = int(round_index or budget.get("active_round", 1))
    key = json.dumps([task_id, epoch, round_index, event_fingerprint], separators=(",", ":"))
    if event_fingerprint and key in budget["consumed_callbacks"]:
        return budget["consumed_callbacks"][key]
    allowed = budget["remaining_repair_rounds"] > 0
    if allowed:
        budget["remaining_repair_rounds"] -= 1
        budget["repair_rounds_used"] += 1
    if event_fingerprint:
        budget["consumed_callbacks"][key] = allowed
    queue["authorization_budget"] = budget
    return allowed


def start_task_round(queue, task):
    if task.get("write_locked") or queue.get("workflow_dispatch_blocked") or authorization_budget(queue).get("awaiting_authorization") or queue.get("status") in {"awaiting_authorization", "blocked"}:
        raise ValueError("AWAITING_AUTHORIZATION: Writer is locked")
    if task.get("status") == "in_review" and not task.get("pending_repair_round"):
        raise ValueError("review round is closed; no Writer repair was authorized")
    budget = claim_initial_round(queue)
    task["round_index"] = int(task.pop("pending_repair_round", task.get("round_index") or budget["repair_rounds_used"] + 1))
    budget["active_round"] = max(int(budget.get("active_round", 1)), task["round_index"])


def classify_callback(args):
    note = str(getattr(args, "reason", None) or getattr(args, "note", None) or "")
    event = getattr(args, "event_type", None) or classify_event("REVIEW_FAIL", note)
    return event, review_is_blocking(note, getattr(args, "severity", None), getattr(args, "blocking", None))


def validate_callback_context(queue, task, args):
    epoch = int(queue.get("execution_epoch", 0))
    round_index = int(task.get("round_index") or authorization_budget(queue).get("active_round", 1))
    if getattr(args, "execution_epoch", None) not in {None, epoch} or getattr(args, "round_index", None) not in {None, round_index}:
        raise ValueError("stale callback: epoch/round does not match")
    return epoch, round_index


def apply_callback(queue, task, args):
    event, blocking = classify_callback(args)
    epoch, round_index = validate_callback_context(queue, task, args)
    if event == "CANCELLED":
        raise ValueError("cancellation requires --status cancelled and its acceptance evidence")
    digest = getattr(args, "event_id", None) or hashlib.sha256(json.dumps([
        event, getattr(args, "pr", None), getattr(args, "note", None),
        getattr(args, "reason", None), getattr(args, "severity", None), blocking,
    ], sort_keys=True).encode()).hexdigest()
    key = json.dumps([task["task_id"], epoch, round_index, digest])
    seen = queue.setdefault("callback_results", {})
    if key in seen:
        return {**seen[key], "duplicate": True}
    if event == "REVIEW_FAIL" and not blocking:
        task["status"] = "in_review"
    elif event == "REVIEW_FAIL":
        claim_initial_round(queue)
        if consume_repair_round(queue, task["task_id"], epoch, digest, round_index):
            task["status"] = "changes_requested"
            task["pending_repair_round"] = round_index + 1
        else:
            task.update(status="blocked", write_locked="AWAITING_AUTHORIZATION")
            queue["status"] = "awaiting_authorization"
            queue["authorization_budget"]["awaiting_authorization"] = True
            event = "AWAITING_AUTHORIZATION"
    else:
        task.update(status="blocked", write_locked=event)
        if event == "TOOL_UNAVAILABLE":
            retries = queue.setdefault("tool_retry_counts", {})
            previous = int(retries.get(queue["problem_id"], task.get("tool_retry_count", 0)))
            task["tool_retry_limit"] = 2
            task["tool_retry_count"] = min(previous + 1, task["tool_retry_limit"])
            retries[queue["problem_id"]] = task["tool_retry_count"]
            if previous >= task["tool_retry_limit"]:
                event = "NEED_OWNER_DECISION"
    result = {"evt": event, "blocking": str(blocking).lower(), "duplicate": False,
              "round_index": str(round_index), "event_fingerprint": hashlib.sha256(key.encode()).hexdigest()}
    seen[key] = result
    return result


def plan_fingerprint(task):
    return hashlib.sha256(json.dumps({
        key: sorted(task.get(key) or []) if key in {"paths", "depends_on"} else task.get(key, "")
        for key in ("repo", "paths", "depends_on", "approach", "acceptance")
    }, sort_keys=True).encode()).hexdigest()


def is_equivalent_replan(queue, fingerprint):
    return bool(fingerprint and fingerprint in {queue.get("replan_fingerprint"), *queue.get("replan_fingerprints", [])})


def replan_budget(queue, fingerprint, problem_id=""):
    budget = authorization_budget(queue)
    if is_equivalent_replan(queue, fingerprint):
        return False, "equivalent_replan"
    if budget["replan_rounds"] >= budget["max_replans"]:
        return False, "replan_budget_exhausted"
    budget["replan_rounds"] += 1
    queue["authorization_budget"] = budget
    queue.setdefault("replan_fingerprints", []).append(fingerprint)
    queue["replan_fingerprint"] = fingerprint
    queue.setdefault("problem_id", problem_id)
    return True, "ok"


def admit_replan(queue, candidate, replacement):
    fingerprint = plan_fingerprint(candidate)
    if not replacement:
        return
    queue.setdefault("replan_fingerprints", []).append(plan_fingerprint(replacement))
    if is_equivalent_replan(queue, fingerprint):
        raise ValueError("equivalent_replan: same problem and plan; hand back")
    allowed, reason = replan_budget(queue, fingerprint, queue["problem_id"])
    if not allowed:
        raise ValueError(reason)
    candidate["problem_id"] = queue["problem_id"]
    for key in ("round_index", "pending_repair_round", "write_locked", "tool_retry_count"):
        if key in replacement:
            candidate[key] = replacement[key]


def resource_decision(queue):
    budget = queue.get("budget") or {}
    auth = authorization_budget(queue)
    elapsed = budget.get("elapsed_sec")
    if elapsed is None and budget.get("started_at"):
        elapsed = max(0, (dt.datetime.now(dt.timezone.utc) - _time(budget["started_at"])).total_seconds())
    consumed = {"elapsed_sec": elapsed or 0, "consumed_tokens": budget.get("consumed_tokens", 0)}
    fractions = [
        float(consumed[used]) / float(budget[limit])
        for used, limit in (("elapsed_sec", "max_sec"), ("consumed_tokens", "max_tokens"))
        if budget.get(limit) is not None and float(budget[limit]) > 0
    ]
    percent = max(fractions, default=0) * 100
    stages = ("implementation", "verification", "recovery", "handoff")
    phase = stages[sum(percent >= boundary for boundary in (60, 80, 95))] if fractions else str(queue.get("phase") or (
        "recovery" if any(t.get("status") == "blocked" for t in queue.get("tasks", []))
        else "verification" if any(t.get("status") == "in_review" for t in queue.get("tasks", [])) else "implementation"
    ))
    return {
        "resource_budget": auth["resource_budget"], "percent_used": round(percent, 2) if fractions else None,
        "checkpoints_reached": [point for point in auth["checkpoints"] if percent >= point] if fractions else [],
        "next_checkpoint": next((point for point in auth["checkpoints"] if percent < point), None) if fractions else None,
        "phase": phase, "stage_check_required": not fractions,
        "writer_allowed": phase == "implementation", "decision": "continue" if phase == "implementation" else f"handoff_to_{phase}",
    }


@contextmanager
def _locked(goal_dir, name):
    path = goal_dir / name
    if path.is_symlink():
        raise ValueError(f"refusing symlinked state file: {name}")
    with path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _atomic_text(path, text):
    if path.is_symlink():
        raise ValueError("refusing symlinked state artifact")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _atomic_json(path, value):
    _atomic_text(path, json.dumps(value, sort_keys=True))


def persist_lineage(old, new_goal, queue):
    queue = {**goal_seed(old), **(queue or {})}
    target = old.parent / new_goal
    if target.is_symlink():
        raise ValueError("refusing symlinked successor Goal")
    target.mkdir(exist_ok=True)
    lineage = {
        "problem_id": queue.get("problem_id") or stable_problem_id(old),
        "authorization_budget": authorization_budget(queue),
        "execution_epoch": int(queue.get("execution_epoch", 0)) + 1,
        "replan_fingerprints": queue.get("replan_fingerprints", []),
        "tool_retry_counts": queue.get("tool_retry_counts", {}),
    }
    path = target / ".problem-lineage.json"
    if path.exists() and json.loads(path.read_text(encoding="utf-8")) != lineage:
        raise ValueError("successor lineage differs; refusing budget reset")
    _atomic_json(path, lineage)


def sync_supersession(old, new_goal, queue):
    queue = queue or {"tasks": []}
    queue.setdefault("problem_id", stable_problem_id(old))
    if not (old.parent / new_goal / ".problem-lineage.json").exists():
        persist_lineage(old, new_goal, queue)
    if (old / "queue.json").exists():
        _atomic_json(old / "queue.json", queue)
    ledger = old / "ledger.md"
    _atomic_text(ledger, ledger_metadata(ledger.read_text(encoding="utf-8"), queue))
    from state_store import sync_to_sqlite
    sync_to_sqlite(old, queue)


def notification_once(goal_dir, epoch, event):
    # Row IDs, poll times and render-only fields are not event identities.
    if isinstance(event, dict):
        if (event.get("event") or event.get("type")) == "BLOCKED_AGENT":
            event = {"event": "BLOCKED_AGENT", "agent": event.get("agent", ""),
                     "visible_sha256": event.get("visible_sha256") or hashlib.sha256(str(event.get("note", "")).encode()).hexdigest()[:16]}
        event = {key: event[key] for key in (
            "event", "task_id", "problem_id", "actor", "note", "ref", "event_fingerprint",
            "type", "agent", "visible_sha256", "prompt_kind", "unacknowledged_receipts",
        ) if key in event}
    fingerprint = hashlib.sha256(json.dumps(event, sort_keys=True).encode()).hexdigest()
    key = json.dumps([goal_dir.name, epoch, fingerprint])
    with _locked(goal_dir, ".notifications.lock"):
        path = goal_dir / ".notifications.json"
        seen = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if key in seen:
            return False
        seen[key] = True
        _atomic_json(path, seen)
    return True


def notification_result(goal_dir, state, payload):
    payload.update(state_summary([state]))
    payload["epoch"] = state.epoch
    if payload.get("anomalies"):
        payload.update(healthy=False, status="blocked")
    items = payload.get("unresolved_events") or payload.get("anomalies") or [{
        "event": payload.get("reason", ""), "unacknowledged_receipts": payload.get("unacknowledged_receipts", []),
    }]
    payload["notification_count"] = sum(notification_once(goal_dir, state.epoch, item) for item in items)
    payload["notify"] = payload["notification_count"] > 0
    return payload


def writer_dispatch_guard(handoff_dir, root, origin_goal, name, prompt=None, cwd=None):
    root = Path(root).expanduser()
    prompt = str(prompt if prompt is not None else os.environ.get("PROMPT", ""))
    cwd = str(cwd if cwd is not None else os.environ.get("CWD", ""))
    explicit = bool(handoff_dir)
    if explicit:
        target = Path(handoff_dir).expanduser()
    else:
        target = None
        candidates = []
        for source in (origin_goal, prompt, cwd):
            match = re.search(r"(?:^|[/ ])handoff/([^/\s]+)", str(source))
            if match:
                candidates.append(root / match.group(1))
        if origin_goal:
            candidates.append(root / origin_goal)
        candidates.extend(path.parent for path in root.glob("*/queue.json") if name.startswith(path.parent.name + "-"))
        target = next((candidate for candidate in candidates if candidate.is_dir() and any((candidate / name).is_file() for name in ("queue.json", "ledger.md"))), None)
    if target is None:
        if explicit:
            raise ValueError("writer dispatch refused: handoff directory lacks a valid queue.json or ledger.md")
        return
    if not target.is_dir() or not any((target / name).is_file() for name in ("queue.json", "ledger.md")):
        raise ValueError("writer dispatch refused: handoff directory lacks a valid queue.json or ledger.md")
    queue = _load_queue(target) if (target / "queue.json").is_file() else {"tasks": [], **goal_seed(target)}
    queue.setdefault("tasks", [])
    refresh_queue_state(target, queue)
    budget = authorization_budget(queue)
    tasks = queue.get("tasks", [])
    claimed = any(task.get("status") in {"in_progress", "changes_requested"} and not task.get("write_locked") for task in tasks)
    # A claimed initial/repair round remains valid even when no *additional* round is left.
    if queue.get("workflow_dispatch_blocked") or budget.get("awaiting_authorization") or queue.get("status", "").lower() in {"awaiting_authorization", "blocked"} or (
        budget["remaining_repair_rounds"] <= 0 and not (budget["initial_round_claimed"] and claimed)
    ) or not resource_decision(queue)["writer_allowed"]:
        raise ValueError("AWAITING_AUTHORIZATION: writer dispatch refused")


if __name__ == "__main__":
    import sys
    try:
        if len(sys.argv) not in {6, 8} or sys.argv[1] != "writer-guard":
            raise ValueError("usage: workflow_state.py writer-guard <handoff> <root> <goal> <name> [prompt cwd]")
        writer_dispatch_guard(*sys.argv[2:])
    except (OSError, ValueError, TypeError) as exc:
        sys.exit(f"writer guard: {exc}")
