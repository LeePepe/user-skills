"""Proof-of-Work (PoW) extraction, unified `/m2 library`, and `/m2 inbox` rendering."""
from __future__ import annotations

import re
from typing import Any

from .m2_store import (
    M2LedgerStore,
    PERSONAL_LANE,
    PERSONAL_SSOT_BOARD,
    WORK_LANE,
    WORK_SSOT_BOARD,
    resolve_board_lane,
)

_ARTIFACT_URL_RE = re.compile(r"https?://[^\s)\]>\"']+")
_HANDOFF_DOC_RE = re.compile(r"(?:handoff/[a-zA-Z0-9_./-]+/(?:spec|design|ledger|report)\.md)")
_PR_URL_RE = re.compile(r"(?:/pull/\d+|/pullrequest/\d+|PR\s*#\d+)", re.I)
_BUILD_URL_RE = re.compile(r"(?:buildId=\d+|/builds?/\d+|74848)", re.I)
_VERIFY_PASS_RE = re.compile(r"(?:\b(?:passed|ok|green|0\s+failed)\b|全部通过|测试通过|verify\s+passed)", re.I)
_VERIFY_FAIL_RE = re.compile(r"(?:\b(?:failed|error|broken|red)\b|失败|报错)", re.I)

VALID_POW_STATUSES = frozenset({"passed", "failed", "unverified"})
VALID_ARTIFACT_KINDS = frozenset({"spec", "design", "pr", "build", "report", "media"})


def _clean_str(value: Any, default: str = "") -> str:
    txt = str(value or "").strip()
    return txt if txt else default


def _infer_artifact_kind(uri: str) -> str:
    lower = uri.casefold()
    if "spec.md" in lower:
        return "spec"
    if "design.md" in lower:
        return "design"
    if _PR_URL_RE.search(uri):
        return "pr"
    if _BUILD_URL_RE.search(uri):
        return "build"
    if any(lower.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".mov")):
        return "media"
    return "report"


def extract_proof_of_work(source: dict[str, Any]) -> dict[str, Any]:
    """Normalize explicit or text-derived Proof-of-Work from a slot, handoff, or watch payload."""
    explicit = source.get("pow") if isinstance(source.get("pow"), dict) else None
    if explicit and explicit.get("summary"):
        return validate_proof_of_work(explicit)

    summary = _clean_str(
        source.get("summary")
        or source.get("m1_progress")
        or source.get("visible_summary")
        or source.get("sub_prompt")
    )
    session_url = _clean_str(source.get("sessionUrl") or source.get("session_url"))

    evidence: list[str] = []
    if isinstance(source.get("verification_evidence"), list):
        evidence.extend(_clean_str(x) for x in source["verification_evidence"] if _clean_str(x))
    verify_status = _clean_str(source.get("verification_status")).casefold()
    if verify_status not in VALID_POW_STATUSES:
        if _VERIFY_FAIL_RE.search(summary):
            verify_status = "failed"
        elif _VERIFY_PASS_RE.search(summary) or evidence:
            verify_status = "passed"
        else:
            verify_status = "unverified"

    artifacts: list[dict[str, Any]] = []
    seen_uris: set[str] = set()
    raw_artifacts = source.get("artifacts") if isinstance(source.get("artifacts"), list) else []
    for item in raw_artifacts:
        if not isinstance(item, dict):
            continue
        uri = _clean_str(item.get("uri") or item.get("path") or item.get("url"))
        if not uri or uri in seen_uris:
            continue
        seen_uris.add(uri)
        kind = _clean_str(item.get("kind")).casefold()
        if kind not in VALID_ARTIFACT_KINDS:
            kind = _infer_artifact_kind(uri)
        artifacts.append({
            "kind": kind,
            "title": _clean_str(item.get("title"), uri),
            "uri": uri,
            "source_session_url": _clean_str(item.get("source_session_url"), session_url),
        })

    for uri in _HANDOFF_DOC_RE.findall(summary) + _ARTIFACT_URL_RE.findall(summary):
        cleaned_uri = uri.rstrip(".,;:!?")
        if cleaned_uri in seen_uris:
            continue
        seen_uris.add(cleaned_uri)
        kind = _infer_artifact_kind(cleaned_uri)
        artifacts.append({
            "kind": kind,
            "title": cleaned_uri.rsplit("/", 1)[-1] or cleaned_uri,
            "uri": cleaned_uri,
            "source_session_url": session_url,
        })

    open_risks = [
        _clean_str(r) for r in (source.get("open_risks") or []) if _clean_str(r)
    ]
    blocked_reason = _clean_str(source.get("blocked_reason"))
    if blocked_reason and blocked_reason not in open_risks:
        open_risks.append(blocked_reason)

    needs_decision = bool(
        source.get("needs_owner_decision")
        or source.get("needs_owner_attention")
        or _clean_str(source.get("status")).casefold() in {"blocked", "needs_input"}
    )

    return validate_proof_of_work({
        "summary": summary or "No summary recorded",
        "verification": {
            "status": verify_status,
            "evidence": evidence,
        },
        "artifacts": artifacts,
        "open_risks": open_risks,
        "needs_owner_decision": needs_decision,
    })


def validate_proof_of_work(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and canonicalize a Proof-of-Work dictionary."""
    ver = payload.get("verification") if isinstance(payload.get("verification"), dict) else {}
    status = _clean_str(ver.get("status"), "unverified").casefold()
    if status not in VALID_POW_STATUSES:
        status = "unverified"
    evidence = [_clean_str(x) for x in (ver.get("evidence") or []) if _clean_str(x)]

    artifacts: list[dict[str, Any]] = []
    for item in payload.get("artifacts") or []:
        if not isinstance(item, dict):
            continue
        uri = _clean_str(item.get("uri") or item.get("path") or item.get("url"))
        if not uri:
            continue
        kind = _clean_str(item.get("kind")).casefold()
        if kind not in VALID_ARTIFACT_KINDS:
            kind = _infer_artifact_kind(uri)
        artifacts.append({
            "kind": kind,
            "title": _clean_str(item.get("title"), uri),
            "uri": uri,
            "source_session_url": _clean_str(item.get("source_session_url")),
        })

    return {
        "summary": _clean_str(payload.get("summary"), "No summary recorded"),
        "verification": {
            "status": status,
            "evidence": evidence,
        },
        "artifacts": artifacts,
        "open_risks": [_clean_str(r) for r in (payload.get("open_risks") or []) if _clean_str(r)],
        "needs_owner_decision": bool(payload.get("needs_owner_decision")),
    }


def ingest_assignment_pow(
    store: M2LedgerStore,
    *,
    assignment_id: str,
    space_id: str,
    topic_id: str = "",
    domain_map: dict[str, Any] | None = None,
    lane_hint: str = "",
    ssot_ref: str = "",
    session_url: str = "",
    status: str = "done",
    pow_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist an assignment's Proof-of-Work, register its artifacts into Library, and enqueue Inbox if needed."""
    lane, ssot_board = resolve_board_lane(topic_id or space_id, domain_map, lane_hint=lane_hint)
    pow_obj = extract_proof_of_work(pow_source or {})
    verified = pow_obj["verification"]["status"] == "passed"

    store.upsert_space(
        space_id=space_id,
        topic_id=topic_id or space_id,
        lane=lane,
        ssot_board=ssot_board,
        ssot_ref=ssot_ref,
        needs_tidy=(status == "done"),
    )
    assignment = store.upsert_assignment(
        assignment_id=assignment_id,
        space_id=space_id,
        lane=lane,
        ssot_board=ssot_board,
        ssot_ref=ssot_ref,
        session_url=session_url,
        status=status,
        pow_payload=pow_obj,
    )

    stored_artifacts: list[dict[str, Any]] = []
    for art in pow_obj["artifacts"]:
        stored_artifacts.append(
            store.add_artifact(
                space_id=space_id,
                assignment_id=assignment_id,
                lane=lane,
                ssot_board=ssot_board,
                ssot_ref=ssot_ref,
                kind=art["kind"],
                title=art["title"],
                uri=art["uri"],
                source_session_url=_clean_str(art.get("source_session_url"), session_url),
                verified=verified,
            )
        )

    decision: dict[str, Any] | None = None
    if pow_obj["needs_owner_decision"]:
        question = pow_obj["open_risks"][0] if pow_obj["open_risks"] else pow_obj["summary"]
        decision = store.enqueue_decision(
            space_id=space_id,
            assignment_id=assignment_id,
            lane=lane,
            ssot_board=ssot_board,
            ssot_ref=ssot_ref,
            question=question,
            options=["Approve & Continue", "Request Changes", "Hold"],
            source_session_url=session_url,
        )

    return {
        "ok": True,
        "lane": lane,
        "ssot_board": ssot_board,
        "assignment": assignment,
        "pow": pow_obj,
        "artifacts_recorded": len(stored_artifacts),
        "artifacts": stored_artifacts,
        "decision_enqueued": decision,
    }


def sync_supervision_slots_to_store(
    store: M2LedgerStore,
    slots: list[dict[str, Any]],
    *,
    domain_map: dict[str, Any] | None = None,
    device_id: str = "",
) -> dict[str, Any]:
    """Mirror local supervision slots into the SQLite runtime cache respecting dual-lane SSOT isolation."""
    synced_slots = 0
    synced_artifacts = 0
    for slot in slots:
        if not isinstance(slot, dict):
            continue
        topic_id = _clean_str(slot.get("topic_id") or slot.get("target_repo") or slot.get("slot_id"))
        if not topic_id:
            continue
        space_id = _clean_str(slot.get("workspace_label") or slot.get("space") or topic_id)
        lane, ssot_board = resolve_board_lane(topic_id, domain_map)
        ssot_ref = _clean_str(slot.get("linear_issue")) if lane == PERSONAL_LANE else _clean_str(slot.get("work_board_ref"))
        session_url = _clean_str(slot.get("sessionUrl") or slot.get("session_url"))
        status = _clean_str(slot.get("status"), "idle")
        slot_id = _clean_str(slot.get("slot_id") or f"{space_id}:{_clean_str(slot.get('target'), 'slot')}")

        store.upsert_space(
            space_id=space_id,
            topic_id=topic_id,
            lane=lane,
            ssot_board=ssot_board,
            ssot_ref=ssot_ref,
            repo=_clean_str(slot.get("target_repo")),
            active_session_id=_clean_str(slot.get("target") or slot.get("pane_id")),
            transport=_clean_str(slot.get("transport")),
            device_id=device_id,
        )
        res = ingest_assignment_pow(
            store,
            assignment_id=slot_id,
            space_id=space_id,
            topic_id=topic_id,
            domain_map=domain_map,
            lane_hint=lane,
            ssot_ref=ssot_ref,
            session_url=session_url,
            status=status,
            pow_source=slot,
        )
        synced_slots += 1
        synced_artifacts += int(res["artifacts_recorded"])

    return {"ok": True, "synced_slots": synced_slots, "synced_artifacts": synced_artifacts}


def render_library_view(
    store: M2LedgerStore,
    *,
    lane: str = "all",
    space_id: str = "",
    limit: int = 40,
) -> dict[str, Any]:
    """Render `/m2 library` grouped by Work (work-board SSOT) and Personal (linear-board SSOT)."""
    items = store.list_artifacts(lane=lane, space_id=space_id, limit=limit)
    work_items = [x for x in items if x["lane"] == WORK_LANE]
    personal_items = [x for x in items if x["lane"] == PERSONAL_LANE]

    lines = ["# M2 Delivery Library (`/m2 library`)"]
    if space_id:
        lines.append(f"- Filter space: `{space_id}`")
    if not items:
        lines.append("\n_No recorded deliverables yet._")
    else:
        for header, group in (
            (f"## Work Deliverables (SSOT: `{WORK_SSOT_BOARD}`)", work_items),
            (f"## Personal Deliverables (SSOT: `{PERSONAL_SSOT_BOARD}`)", personal_items),
        ):
            if not group:
                continue
            lines.append(f"\n{header}")
            for art in group:
                badge = "verified" if art["verified"] else "unverified"
                ref = f" · `{art['ssot_ref']}`" if art["ssot_ref"] else ""
                sess = f" · [Session]({art['source_session_url']})" if art["source_session_url"] else ""
                lines.append(f"- **[{art['kind']}]** `{art['space_id']}` — {art['title']} (`{art['uri']}`) [{badge}]{ref}{sess}")

    return {
        "ok": True,
        "command": "library",
        "lane": lane,
        "space_id": space_id,
        "total": len(items),
        "work_count": len(work_items),
        "personal_count": len(personal_items),
        "artifacts": items,
        "markdown": "\n".join(lines),
    }


def render_inbox_view(
    store: M2LedgerStore,
    *,
    lane: str = "all",
    status: str = "pending",
    limit: int = 40,
) -> dict[str, Any]:
    """Render `/m2 inbox` Owner decision queue separated by Work and Personal SSOT."""
    items = store.list_decisions(lane=lane, status=status, limit=limit)
    work_items = [x for x in items if x["lane"] == WORK_LANE]
    personal_items = [x for x in items if x["lane"] == PERSONAL_LANE]

    lines = ["# M2 Owner Inbox (`/m2 inbox`)"]
    if not items:
        lines.append("\n_No pending Owner decisions._")
    else:
        for header, group in (
            (f"## Work Decisions (SSOT: `{WORK_SSOT_BOARD}`)", work_items),
            (f"## Personal Decisions (SSOT: `{PERSONAL_SSOT_BOARD}`)", personal_items),
        ):
            if not group:
                continue
            lines.append(f"\n{header}")
            for dec in group:
                ref = f" · `{dec['ssot_ref']}`" if dec["ssot_ref"] else ""
                opts = f" · options: {', '.join(dec['options'])}" if dec["options"] else ""
                sess = f" · [Session]({dec['source_session_url']})" if dec["source_session_url"] else ""
                lines.append(f"- **`{dec['decision_id']}`** `{dec['space_id']}` [{dec['status']}] — {dec['question']}{opts}{ref}{sess}")

    return {
        "ok": True,
        "command": "inbox",
        "lane": lane,
        "status": status,
        "total": len(items),
        "work_count": len(work_items),
        "personal_count": len(personal_items),
        "decisions": items,
        "markdown": "\n".join(lines),
    }
