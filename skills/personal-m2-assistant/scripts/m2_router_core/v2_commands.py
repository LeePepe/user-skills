"""CLI command handlers for v2 coordinator surfaces (`space`, `library`, `inbox`, `pow`, `reaction`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .library_and_pow import ingest_assignment_pow, render_inbox_view, render_library_view
from .m2_store import M2LedgerStore, sync_work_board_cache
from .reactions import evaluate_reaction
from .space_tidy import render_spaces_view, run_space_tidy


def _load_json_arg(raw: str | None) -> Any:
    if not raw:
        return None
    txt = str(raw).strip()
    if not txt:
        return None
    if txt.startswith(("{", "[")):
        return json.loads(txt)
    p = Path(txt).expanduser()
    return json.loads(p.read_text(encoding="utf-8"))


def dispatch_v2_command(args: Any, *, domain_map: dict[str, Any] | None = None) -> tuple[bool, Any]:
    """Handle v2 coordinator commands. Returns (handled, output_payload_or_text)."""
    is_space = bool(getattr(args, "space", False))
    is_library = bool(getattr(args, "library", False))
    is_inbox = bool(getattr(args, "inbox", False))
    record_pow_raw = getattr(args, "record_pow", None)
    eval_reaction_raw = getattr(args, "evaluate_reaction", None)

    if not (is_space or is_library or is_inbox or record_pow_raw or eval_reaction_raw):
        return False, None

    store = M2LedgerStore(getattr(args, "db_file", None))
    lane = str(getattr(args, "lane", "all") or "all").strip().casefold()
    space_id = str(getattr(args, "space_id", "") or "").strip()

    wb_raw = getattr(args, "work_board_json", None)
    if wb_raw or bool(getattr(args, "sync_work_board", False)):
        wb_payload = _load_json_arg(wb_raw) if wb_raw else None
        sync_work_board_cache(
            store,
            work_board_payload=wb_payload,
            allow_live_pull=bool(getattr(args, "sync_work_board", False)) and wb_payload is None,
        )

    if record_pow_raw:
        payload = _load_json_arg(record_pow_raw)
        if not isinstance(payload, dict):
            raise ValueError("--record-pow must be a JSON object or path to JSON object")
        res = ingest_assignment_pow(
            store,
            assignment_id=str(payload.get("assignment_id") or payload.get("slot_id") or "adhoc-assignment"),
            space_id=str(payload.get("space_id") or space_id or payload.get("topic_id") or "default-space"),
            topic_id=str(payload.get("topic_id") or ""),
            domain_map=domain_map,
            lane_hint=str(payload.get("lane") or ("" if lane == "all" else lane)),
            ssot_ref=str(payload.get("ssot_ref") or payload.get("linear_issue") or payload.get("work_board_ref") or ""),
            session_url=str(payload.get("session_url") or payload.get("sessionUrl") or ""),
            status=str(payload.get("status") or "done"),
            pow_source=payload,
        )
        return True, res if args.json else f"Recorded PoW for {res['assignment']['assignment_id']} ({res['lane']} / {res['ssot_board']}, {res['artifacts_recorded']} artifacts)"

    if eval_reaction_raw:
        event = _load_json_arg(eval_reaction_raw)
        if not isinstance(event, dict):
            raise ValueError("--evaluate-reaction must be a JSON object or path to JSON object")
        grok_flag = str(getattr(args, "caller_bot", "") or "").strip().casefold() == "grok" or bool(getattr(args, "no_supervision", False))
        res = evaluate_reaction(
            event,
            store=store,
            domain_map=domain_map,
            grok_protected=grok_flag,
            has_valid_apply_receipt=bool(getattr(args, "apply_receipt_file", None) or event.get("has_valid_apply_receipt")),
        )
        return True, res if args.json else f"{res['action']} ({res['event_key']})"

    if is_space:
        if bool(getattr(args, "tidy", False)):
            mock_jev = _load_json_arg(getattr(args, "mock_jev_json", None))
            targets = [space_id] if space_id else [s["space_id"] for s in store.list_spaces(lane=lane)]
            results = [
                run_space_tidy(
                    store,
                    sid,
                    mock_jev=mock_jev,
                    use_jev=True,
                    force=bool(space_id),
                )
                for sid in targets
            ]
            res = {"ok": all(r.get("ok") for r in results) if results else True, "command": "space_tidy", "results": results}
            return True, res if args.json else "\n".join(f"- {r.get('space_id')}: {r.get('code')}" for r in results) or "No spaces to tidy."
        res = render_spaces_view(store, lane=lane, space_id=space_id)
        return True, res if args.json else res["markdown"]

    if is_library:
        res = render_library_view(store, lane=lane, space_id=space_id)
        return True, res if args.json else res["markdown"]

    # inbox
    resolve_id = str(getattr(args, "resolve_decision", "") or "").strip()
    if resolve_id:
        resolution = str(getattr(args, "resolution", "") or "approved").strip()
        updated = store.resolve_decision(resolve_id, resolution)
        if updated is None:
            raise ValueError(f"decision not found: {resolve_id}")
        res = {"ok": True, "command": "inbox_resolve", "decision": updated}
        return True, res if args.json else f"Resolved decision `{resolve_id}`: {resolution}"

    res = render_inbox_view(store, lane=lane)
    return True, res if args.json else res["markdown"]
