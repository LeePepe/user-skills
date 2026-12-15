"""Declarative, idempotent reaction engine for personal-m2-assistant supervision events."""
from __future__ import annotations

import hashlib
import re
from typing import Any

from .library_and_pow import ingest_assignment_pow
from .m2_store import M2LedgerStore, resolve_board_lane

READONLY_AUTO_ALLOW_PATTERNS = (
    re.compile(r"allow\s+path\s+access", re.I),
    re.compile(r"curate\s+memory", re.I),
    re.compile(r"confirm\s+folder\s+trust", re.I),
)

DEFAULT_MAX_AUTO_RESUME = 2
DEFAULT_MAX_CI_RETRIES = 2


def _rstr(value: Any, default: str = "") -> str:
    txt = str(value or "").strip()
    return txt if txt else default


def is_readonly_permission_prompt(prompt_text: str) -> bool:
    """Return True only when the permission prompt matches the read-only auto-allow baseline."""
    txt = _rstr(prompt_text)
    return bool(txt) and any(pat.search(txt) for pat in READONLY_AUTO_ALLOW_PATTERNS)


def build_event_key(event: dict[str, Any]) -> str:
    """Build canonical idempotent event_key matching `{plan_id}:{slot_id}:r{run_seq}:{kind}`."""
    explicit = _rstr(event.get("event_key"))
    if explicit:
        return explicit
    plan_id = _rstr(event.get("plan_id"), "adhoc")
    slot_id = _rstr(event.get("slot_id") or event.get("assignment_id") or event.get("space_id"), "slot")
    run_seq = int(event.get("run_seq") or 1)
    kind = _rstr(event.get("kind"), "unknown").casefold()
    nonce = _rstr(event.get("nonce"))
    base = f"{plan_id}:{slot_id}:r{run_seq}:{kind}"
    if nonce:
        return f"{base}:{hashlib.sha256(nonce.encode('utf-8')).hexdigest()[:8]}"
    return base


def evaluate_reaction(
    event: dict[str, Any],
    *,
    store: M2LedgerStore | None = None,
    domain_map: dict[str, Any] | None = None,
    grok_protected: bool = False,
    has_valid_apply_receipt: bool = False,
    max_auto_resume: int = DEFAULT_MAX_AUTO_RESUME,
    max_ci_retries: int = DEFAULT_MAX_CI_RETRIES,
) -> dict[str, Any]:
    """Evaluate a supervision event against declarative reaction rules with idempotent dedup."""
    kind = _rstr(event.get("kind"), "unknown").casefold()
    space_id = _rstr(event.get("space_id") or event.get("topic_id") or event.get("slot_id"), "unknown-space")
    topic_id = _rstr(event.get("topic_id"), space_id)
    assignment_id = _rstr(event.get("assignment_id") or event.get("slot_id"), f"{space_id}:r{int(event.get('run_seq') or 1)}")
    session_url = _rstr(event.get("session_url") or event.get("sessionUrl"))
    ssot_ref = _rstr(event.get("ssot_ref") or event.get("linear_issue") or event.get("work_board_ref"))
    lane, ssot_board = resolve_board_lane(topic_id, domain_map, lane_hint=_rstr(event.get("lane")))
    event_key = build_event_key(event)

    if grok_protected:
        return {
            "ok": True,
            "event_key": event_key,
            "kind": kind,
            "lane": lane,
            "ssot_board": ssot_board,
            "action": "skipped_grok_quota",
            "deduplicated": False,
        }

    # Check prior retry counts before recording this event
    prior_resumes = store.count_events(assignment_id=assignment_id, kind="empty_response") + store.count_events(
        assignment_id=assignment_id, kind="transient_disconnect"
    ) if store else int(event.get("prior_retries") or 0)
    prior_ci = store.count_events(assignment_id=assignment_id, kind="m1_ci_failed") + store.count_events(
        assignment_id=assignment_id, kind="pr_review_requested"
    ) if store else int(event.get("prior_retries") or 0)

    action = "noop"
    details: dict[str, Any] = {}
    decision_record: dict[str, Any] | None = None
    pow_record: dict[str, Any] | None = None

    if kind == "permission_prompt":
        prompt_text = _rstr(event.get("prompt_text") or event.get("message"))
        if has_valid_apply_receipt and is_readonly_permission_prompt(prompt_text):
            action = "auto_allow_readonly"
            details["matched_baseline"] = prompt_text[:120]
        else:
            action = "enqueue_owner_decision"
            details["reason"] = "non_readonly_or_missing_apply_receipt"
    elif kind in {"empty_response", "transient_disconnect"}:
        if prior_resumes < max_auto_resume:
            action = "auto_resume_bounded"
            details["attempt"] = prior_resumes + 1
            details["max_attempts"] = max_auto_resume
        else:
            action = "escalate_to_inbox"
            details["reason"] = f"auto_resume_exhausted ({prior_resumes}/{max_auto_resume})"
    elif kind in {"m1_ci_failed", "pr_review_requested"}:
        if prior_ci < max_ci_retries:
            action = "route_back_to_domain_m2"
            details["attempt"] = prior_ci + 1
            details["max_attempts"] = max_ci_retries
            details["dispatch_target"] = "domain_m2"
            details["summary"] = _rstr(event.get("summary") or event.get("message"))[:300]
        else:
            action = "escalate_to_inbox"
            details["reason"] = f"ci_review_retries_exhausted ({prior_ci}/{max_ci_retries})"
    elif kind == "assignment_done":
        action = "ingest_pow_and_schedule_tidy"
    elif kind in {"blocked", "needs_owner_decision"}:
        action = "enqueue_owner_decision"
        details["reason"] = _rstr(event.get("reason") or event.get("message"), kind)
    else:
        action = "record_only"

    if store is not None:
        inserted = store.record_event_once(
            event_key=event_key,
            lane=lane,
            kind=kind,
            space_id=space_id,
            assignment_id=assignment_id,
            payload=event,
            reaction_taken=action,
        )
        if not inserted:
            return {
                "ok": True,
                "event_key": event_key,
                "kind": kind,
                "lane": lane,
                "ssot_board": ssot_board,
                "action": "skipped_dedup",
                "deduplicated": True,
            }

        if action in {"enqueue_owner_decision", "escalate_to_inbox"}:
            question = _rstr(
                event.get("question")
                or event.get("prompt_text")
                or event.get("message")
                or details.get("reason"),
                f"Space `{space_id}` requires Owner decision ({kind})",
            )
            decision_record = store.enqueue_decision(
                space_id=space_id,
                assignment_id=assignment_id,
                lane=lane,
                ssot_board=ssot_board,
                ssot_ref=ssot_ref,
                question=question,
                options=list(event.get("options") or ["Approve / Retry", "Redirect Domain M2", "Pause"]),
                source_session_url=session_url,
            )
        elif action == "ingest_pow_and_schedule_tidy":
            pow_record = ingest_assignment_pow(
                store,
                assignment_id=assignment_id,
                space_id=space_id,
                topic_id=topic_id,
                domain_map=domain_map,
                lane_hint=lane,
                ssot_ref=ssot_ref,
                session_url=session_url,
                status="done",
                pow_source=event.get("pow_source") if isinstance(event.get("pow_source"), dict) else event,
            )

    return {
        "ok": True,
        "event_key": event_key,
        "kind": kind,
        "lane": lane,
        "ssot_board": ssot_board,
        "space_id": space_id,
        "assignment_id": assignment_id,
        "action": action,
        "deduplicated": False,
        "details": details,
        "decision": decision_record,
        "pow_ingest": pow_record,
    }
