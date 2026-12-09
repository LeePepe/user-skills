"""Deterministic, zero-PII information-flow checks for local email and Teams state."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping

from . import outcome_ledger

INFO_FLOW_DEFAULT_EMAIL_DIR = Path.home() / ".local/state/wat-email"
INFO_FLOW_DEFAULT_TEAMS_DIR = Path.home() / ".local/state/wat-teams"
INFO_FLOW_REPLY_HOURS = 24
INFO_FLOW_DUPLICATE_HOURS = 24
INFO_FLOW_LOOKBACK_DAYS = 14
_INFO_FLOW_CLOSED = {"done", "closed", "complete", "completed", "cancelled", "canceled", "dismissed", "sent", "replied"}
_INFO_FLOW_REPLY_STATES = {"needs reply", "needs_reply", "reply_required", "awaiting_reply", "awaiting response"}
_INFO_FLOW_REPLY_DECISIONS = {"web_done_by_owner", "edited_and_sent", "sent", "replied", "done", "completed"}
_INFO_FLOW_REPLY_REQUIREMENTS = {"needs_chat_reply", "needs_reply", "reply_required", "awaiting_reply"}
_INFO_FLOW_SOURCE_FIELDS = ("sourceText", "messageText", "body", "bodyPreview", "content", "text", "snippet", "originalText", "keySummary")
_INFO_FLOW_NEGATIONS = {"not", "no", "never", "cannot", "can't", "won't", "without", "neither", "否", "不", "未", "无", "没有", "并非", "禁止"}
_INFO_FLOW_DATE_RE = re.compile(r"(?<!\d)(?:20\d{2}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}/\d{1,2}/20\d{2})(?!\d)")
_INFO_FLOW_NUMBER_RE = re.compile(r"(?<![\w/.-])-?\d+(?:[,.]\d+)?%?(?![\w/.-])")
_INFO_FLOW_OWNER_RE = re.compile(r"(?i)(?:owner|assignee|responsible(?: person)?|assigned to|负责人|负责(?:人)?|责任人)\s*[:：=]\s*([^,;；。\n]+)")
_INFO_FLOW_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z'-]*|[\u4e00-\u9fff]+")
_INFO_FLOW_RESPONSIBILITY_RE = re.compile(
    r"(?i)\b([A-Z][\w.-]*)\s+(?:is\s+)?(?:responsible\s+for|owns|will\s+handle)\s+([^,.;，；。\n]+)"
    r"|([^，,;；。、\s]{1,16})负责([^，,;；。、\n]+)"
)
_INFO_FLOW_RELATIVE_DAY_RE = re.compile(r"(?i)\b(today|tomorrow|yesterday)\b|今天|明天|昨天")
_INFO_FLOW_KNOWN_FACT_RE = re.compile(r"(?<![\w/.-])-?\d+(?:[,.]\d+)?%?|20\d{2}[-/]\d{1,2}[-/]\d{1,2}")


def _info_flow_parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _info_flow_read_jsonl(path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not path.exists():
        return [], False
    if path.is_symlink() or not path.is_file():
        raise ValueError("unsafe information-flow source")
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError("invalid information-flow JSONL") from exc
            if isinstance(row, dict):
                rows.append(row)
    return rows, True


def _info_flow_hash_ref(row: Mapping[str, Any]) -> str | None:
    for key in ("messageRef", "sourceMessageId"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()
    return None


def _info_flow_fact_tuples(value: str, *, now: datetime) -> tuple[list[dict[str, Any]], str]:
    """Extract facts with offsets and normalized temporal values, failing closed on ambiguity."""
    if len(value) > 1600:
        return [], "unverifiable"
    facts: list[dict[str, Any]] = []
    for match in _INFO_FLOW_RESPONSIBILITY_RE.finditer(value):
        subject = (match.group(1) or match.group(3) or "").casefold()
        object_value = re.sub(r"\s+", " ", (match.group(2) or match.group(4) or "").strip()).casefold()
        if not subject or not object_value:
            continue
        negated = bool(re.search(r"(?i)\b(not|never|no|cannot|won't)\b|不|未|无|没有|并非|禁止",
                                 value[max(0, match.start()-24):match.start()]))
        facts.append({"subject": subject, "predicate": "responsible_for", "value": object_value,
                      "unit": None, "time_norm": None, "negation_scope": negated,
                      "source_offset": match.start()})
    date_spans: list[tuple[int, int]] = []
    for match in _INFO_FLOW_DATE_RE.finditer(value):
        token = match.group(0)
        try:
            parsed_date = datetime.strptime(token.replace("/", "-"), "%Y-%m-%d").date()
        except ValueError:
            continue
        date_spans.append(match.span())
        facts.append({"subject": "document", "predicate": "date", "value": parsed_date.isoformat(),
                      "unit": None, "time_norm": parsed_date.isoformat(), "negation_scope": False,
                      "source_offset": match.start()})
    number_source = list(value)
    for begin, finish in date_spans:
        number_source[begin:finish] = " " * (finish - begin)
    for match in _INFO_FLOW_NUMBER_RE.finditer("".join(number_source)):
        token = match.group(0)
        normalized = token.replace(",", "")
        facts.append({"subject": "document", "predicate": "contains_value", "value": normalized,
                      "unit": "%" if token.endswith("%") else None, "time_norm": None,
                      "negation_scope": bool(re.search(r"(?i)\b(not|never|no|cannot|won't)\b|不|未|无|没有|并非|禁止",
                                                        value[max(0, match.start()-24):match.start()])),
                      "source_offset": match.start()})
    for match in _INFO_FLOW_RELATIVE_DAY_RE.finditer(value):
        token = next((part for part in match.groups() if part), match.group(0)).casefold()
        offsets = {"today": 0, "今天": 0, "tomorrow": 1, "明天": 1, "yesterday": -1, "昨天": -1}
        norm = (now.date() + timedelta(days=offsets.get(token, 0))).isoformat()
        facts.append({"subject": "document", "predicate": "date", "value": norm, "unit": None,
                      "time_norm": norm, "negation_scope": False, "source_offset": match.start()})
    return facts, "verified" if facts else "unverifiable"


def _info_flow_summary_compare(summary: str, source: str, *, now: datetime) -> str:
    summary_facts, summary_status = _info_flow_fact_tuples(summary, now=now)
    source_facts, source_status = _info_flow_fact_tuples(source, now=now)
    if summary_status != "verified" or source_status != "verified":
        return "unverifiable"
    def key(fact: Mapping[str, Any]) -> tuple[Any, ...]:
        return (fact["subject"], fact["predicate"], fact["unit"], fact["time_norm"])
    source_by_key: dict[tuple[Any, ...], list[Mapping[str, Any]]] = defaultdict(list)
    for fact in source_facts:
        source_by_key[key(fact)].append(fact)
    for fact in summary_facts:
        candidates = source_by_key.get(key(fact), [])
        if not candidates:
            return "unverifiable"
        if not any((item["value"], item["negation_scope"]) == (fact["value"], fact["negation_scope"]) for item in candidates):
            return "mismatch"
    return "match"


def _info_flow_summary_mismatch(row: Mapping[str, Any], *, now: datetime | None = None) -> bool:
    summary = row.get("summary")
    source = next((row.get(field) for field in _INFO_FLOW_SOURCE_FIELDS if isinstance(row.get(field), str) and row.get(field).strip()), None)
    if not isinstance(summary, str) or not summary.strip() or not isinstance(source, str):
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return _info_flow_summary_compare(summary, source, now=current) == "mismatch"


def _info_flow_summary_verdict(row: Mapping[str, Any], *, now: datetime) -> str:
    summary = row.get("summary")
    source = next((row.get(field) for field in _INFO_FLOW_SOURCE_FIELDS if isinstance(row.get(field), str) and row.get(field).strip()), None)
    if not isinstance(summary, str) or not isinstance(source, str):
        return "unverifiable"
    return _info_flow_summary_compare(summary, source, now=now)


def _info_flow_deadline_values(value: Any, parent: str = "") -> list[datetime]:
    found: list[datetime] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            label = str(key).casefold()
            if label in {"deadline", "due", "expiresat", "duedate"}:
                parsed = _info_flow_parse_time(child)
                if parsed is not None:
                    found.append(parsed)
            elif label in {"draft", "evaluation"} and isinstance(child, str):
                explicit = re.search(r"(?i)(?:deadline|due|截止)\D{0,16}(20\d{2}-\d{1,2}-\d{1,2}(?:[t ]\d{1,2}:\d{2}(?::\d{2})?(?:z|[+-]\d{2}:?\d{2})?)?)", child)
                if explicit:
                    parsed = _info_flow_parse_time(explicit.group(1))
                    if parsed is not None:
                        found.append(parsed)
            if isinstance(child, Mapping):
                found.extend(_info_flow_deadline_values(child, label))
    return found


def _info_flow_is_closed(row: Mapping[str, Any], decisions: Mapping[str, set[str]]) -> bool:
    status = str(row.get("status") or "").strip().casefold()
    key = str(row.get("dedupKey") or "")
    decision_closed = bool(decisions.get(key, set()) & _INFO_FLOW_REPLY_DECISIONS)
    send_receipt = row.get("receipt")
    receipt_closed = isinstance(send_receipt, Mapping) and bool(
        send_receipt.get("alreadySent") or send_receipt.get("sentAt") or send_receipt.get("sentMessageId")
    )
    return status in _INFO_FLOW_CLOSED or decision_closed or receipt_closed


def _info_flow_priority_bucket(row: Mapping[str, Any]) -> str:
    priority = str(row.get("priority") or row.get("importance") or row.get("priorityLevel") or "").casefold()
    recipient_role = str(row.get("recipientRole") or row.get("audience") or "").casefold()
    explicit_mention = any(row.get(field) is True for field in
                           ("explicit_mention", "explicitMention", "isExplicitMention", "mentioned"))
    if (priority in {"high", "urgent", "critical", "1", "p1"}
            or recipient_role in {"manager", "1:1_direct"} or explicit_mention):
        return "high_priority"
    return "standard"


def _info_flow_delivery_receipts(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return only explicit delivery receipts; item snapshots alone are not sends."""
    values: list[Any] = []
    for field in ("receipt", "deliveryReceipt", "pushReceipt", "sendReceipt"):
        value = row.get(field)
        if isinstance(value, Mapping):
            values.append(value)
        elif isinstance(value, list):
            values.extend(value)
    if not values and row.get("dedupKey") and (row.get("alreadySent") or row.get("sentAt") or row.get("sentMessageId")):
        values.append({"receiptId": row.get("sentMessageId") or row.get("dedupKey"),
                       "deliveredAt": row.get("sentAt") or row.get("createdAt")})
    receipts: list[Mapping[str, Any]] = []
    for value in values:
        if not isinstance(value, Mapping):
            continue
        receipt_id = value.get("receiptId") or value.get("deliveryId") or value.get("sentMessageId") or value.get("pushId")
        timestamp = value.get("deliveredAt") or value.get("sentAt") or value.get("createdAt")
        if isinstance(receipt_id, str) and receipt_id.strip() and _info_flow_parse_time(timestamp):
            receipts.append(value)
    return receipts


def _info_flow_record(base: Mapping[str, Any], *, category: str, ref_hash: str | None, goal_id: str | None) -> dict[str, Any]:
    fingerprint = ref_hash or outcome_ledger.private_reference(f"{category}:{base.get('service')}", path=Path(base.get("ledger_path")) if base.get("ledger_path") else None)
    evidence = [ref_hash] if ref_hash else []
    return {
        "unit": "info", "node_id": f"{category}-{fingerprint[:16]}", "grain": "task", "scope": "cross_stage",
        "key": {"goal_id": goal_id, "spec_sha": None, "pr": None, "release": None, "cohort": None},
        "source_event_id": f"wat:{base['service']}:{category}-{fingerprint.removeprefix('hmac:')}:1",
        "finding": {"kind": base["finding_kind"], "claim": base["claim"], "evidence_refs": evidence},
        "attribution": {"trigger": "info", "contributing": [], "detect_stage": None, "recover_gap": None, "best_intervention_point": "info"},
        "verdict_source": "deterministic", "confidence": "corroborated",
        "intervention": {"kind": "automation", "target_path": None},
        "exposure_policy": {"min_samples": 5},
        "exposure": {"unique_exposure_ids": [], "samples": 0, "as_of": None},
        "coverage": {"status": "complete", "as_of": None, "reason": None},
        "state_reason": "Record a deterministic information-flow anomaly",
    }


def _info_flow_write_private_report(path: Path, payload: Mapping[str, Any]) -> None:
    target = path.expanduser()
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.is_symlink():
        raise ValueError("refusing symlinked report output")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
    finally:
        os.close(fd)


def scan_info_flow(
    *, email_dir: Path | str | None = None, teams_dir: Path | str | None = None,
    ledger_path: Path | str | None = None, now: datetime | str | None = None,
    reply_hours: float = INFO_FLOW_REPLY_HOURS, duplicate_hours: float = INFO_FLOW_DUPLICATE_HOURS,
    lookback_days: int = INFO_FLOW_LOOKBACK_DAYS, dry_run: bool = False,
    report_path: Path | str | None = None, goal_id: str | None = None,
) -> dict[str, Any]:
    """Scan local source records; public output contains only allowlisted aggregate fields."""
    if reply_hours < 0 or duplicate_hours < 0 or lookback_days < 0:
        raise ValueError("time windows and lookback-days must be non-negative")
    current = _info_flow_parse_time(now) if isinstance(now, str) else now
    if current is None:
        current = datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    roots = {"wat-email": Path(email_dir).expanduser() if email_dir else INFO_FLOW_DEFAULT_EMAIL_DIR,
             "wat-teams": Path(teams_dir).expanduser() if teams_dir else INFO_FLOW_DEFAULT_TEAMS_DIR}
    all_rows: dict[str, list[dict[str, Any]]] = {}
    decision_maps: dict[str, dict[str, set[str]]] = {}
    source_available: dict[str, bool] = {}
    for service, root in roots.items():
        items, items_ok = _info_flow_read_jsonl(root / "items.jsonl")
        decisions, decisions_ok = _info_flow_read_jsonl(root / "decisions.jsonl")
        decision_map: dict[str, set[str]] = defaultdict(set)
        for decision in decisions:
            key = decision.get("dedupKey")
            if isinstance(key, str) and key:
                decision_map[key].add(str(decision.get("decision") or "").casefold())
        all_rows[service] = items
        decision_maps[service] = decision_map
        source_available[service] = items_ok and decisions_ok

    anomalies: list[dict[str, str]] = []
    emitted_keys: set[tuple[str, str, str]] = set()
    counts: Counter[str] = Counter()
    priority_counts: Counter[str] = Counter()
    lookback_start = current - timedelta(days=lookback_days)
    for service, rows in all_rows.items():
        decisions = decision_maps[service]
        for row in rows:
            reference_hash = _info_flow_hash_ref(row)
            created = _info_flow_parse_time(row.get("createdAt") or row.get("created_at"))
            status = str(row.get("status") or "").strip().casefold()
            reply_requirement = str(row.get("replyRequirement") or "").strip().casefold()
            requires_reply = (status in _INFO_FLOW_REPLY_STATES or reply_requirement in _INFO_FLOW_REPLY_REQUIREMENTS
                              or row.get("needsReplyDraft") is True)
            priority_bucket = _info_flow_priority_bucket(row)
            if (requires_reply and not _info_flow_is_closed(row, decisions) and created is not None
                    and lookback_start <= created <= current
                    and (current - created).total_seconds() >= reply_hours * 3600):
                anomalies.append({"service": service, "category": "missed_reply", "priority_bucket": priority_bucket,
                                  **({"message_ref_sha256": reference_hash} if reference_hash else {})})
                counts["missed_reply"] += 1
                priority_counts[priority_bucket] += 1
            deadlines = _info_flow_deadline_values(row)
            if not _info_flow_is_closed(row, decisions) and any(deadline < current for deadline in deadlines):
                anomalies.append({"service": service, "category": "overdue", **({"message_ref_sha256": reference_hash} if reference_hash else {})})
                counts["overdue"] += 1
            has_summary = isinstance(row.get("summary"), str) and bool(row.get("summary", "").strip())
            summary_verdict = _info_flow_summary_verdict(row, now=current) if has_summary else None
            if summary_verdict == "mismatch":
                anomalies.append({"service": service, "category": "summary_mismatch", "fact_status": "mismatch",
                                  **({"message_ref_sha256": reference_hash} if reference_hash else {})})
                counts["summary_mismatch"] += 1
            elif summary_verdict == "unverifiable":
                # Preserve the signal for local diagnostics, but do not display or auto-record it.
                anomalies.append({"service": service, "category": "summary_unverifiable", "fact_status": "unverifiable",
                                  **({"message_ref_sha256": reference_hash} if reference_hash else {})})
                counts["summary_unverifiable"] += 1

        by_key: dict[str, list[tuple[datetime, dict[str, Any], str]]] = defaultdict(list)
        seen_receipt_ids: set[str] = set()
        for row in rows:
            key = row.get("dedupKey")
            receipts = _info_flow_delivery_receipts(row)
            if not isinstance(key, str) or not key:
                continue
            for receipt in receipts:
                receipt_id = receipt.get("receiptId") or receipt.get("deliveryId") or receipt.get("sentMessageId") or receipt.get("pushId")
                receipt_at = _info_flow_parse_time(receipt.get("deliveredAt") or receipt.get("sentAt") or receipt.get("createdAt"))
                if receipt_at is None or not isinstance(receipt_id, str) or not receipt_id.strip():
                    continue
                if receipt_id in seen_receipt_ids:
                    continue
                seen_receipt_ids.add(receipt_id)
                by_key[key].append((receipt_at, row, receipt_id))
        window = timedelta(hours=duplicate_hours)
        for keyed_rows in by_key.values():
            keyed_rows.sort(key=lambda pair: pair[0])
            window_start = 0
            for index, (created, row, receipt_id) in enumerate(keyed_rows):
                while window_start < index and created - keyed_rows[window_start][0] > window:
                    window_start += 1
                if index > window_start:
                    reference_hash = _info_flow_hash_ref(row)
                    anomalies.append({"service": service, "category": "duplicate_push",
                                      "message_ref_sha256": reference_hash or hashlib.sha256(receipt_id.encode()).hexdigest()})
                    counts["duplicate_push"] += 1

    unique_anomalies: list[dict[str, str]] = []
    for anomaly in anomalies:
        fingerprint = (anomaly["service"], anomaly["category"], anomaly.get("message_ref_sha256", ""))
        if fingerprint in emitted_keys:
            continue
        emitted_keys.add(fingerprint)
        unique_anomalies.append(anomaly)
    existing_refs: set[str] = set()
    if not dry_run:
        for prior in outcome_ledger.list_outcomes(ledger_path):
            existing_refs.update(str(ref) for ref in prior.get("finding", {}).get("evidence_refs", []))
    recorded: list[str] = []
    if not dry_run:
        for anomaly in unique_anomalies:
            if anomaly["category"] == "summary_unverifiable":
                continue
            ref_hash = anomaly.get("message_ref_sha256")
            evidence_ref = outcome_ledger.private_reference(ref_hash, path=Path(ledger_path) if ledger_path else None) if ref_hash else None
            if evidence_ref and evidence_ref in existing_refs:
                continue
            kinds = {"missed_reply": ("miss", "Record an overdue response gap"), "overdue": ("miss", "Record an overdue information-flow item"),
                     "summary_mismatch": ("stale_data", "Record a summary fidelity mismatch"), "duplicate_push": ("no_op", "Record a duplicate notification")}
            finding_kind, claim = kinds[anomaly["category"]]
            base = {"service": anomaly["service"], "finding_kind": finding_kind, "claim": claim}
            base["ledger_path"] = str(ledger_path) if ledger_path else None
            row = _info_flow_record(base, category=anomaly["category"], ref_hash=evidence_ref, goal_id=goal_id)
            stored = outcome_ledger.append_outcome(row, Path(ledger_path).expanduser() if ledger_path else None)
            confirmed = outcome_ledger.advance_outcome(stored["outcome_id"], "confirmed", path=Path(ledger_path).expanduser() if ledger_path else None,
                                                       state_reason="Deterministic signal confirmed from local records")
            recorded.append(confirmed["outcome_id"])
            if evidence_ref:
                existing_refs.add(evidence_ref)
    actionable_count = sum(1 for item in unique_anomalies if item["category"] != "summary_unverifiable")
    output = {
        "schema": "info-flow-retro/v2", "as_of": current.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "coverage": {"status": "complete" if all(source_available.values()) else "partial", "sources_available": source_available},
        "counts": {"items_scanned": sum(len(rows) for rows in all_rows.values()),
                   "actionable_anomalies": actionable_count,
                   "unverifiable_facts": counts.get("summary_unverifiable", 0),
                   "by_category": {key: counts.get(key, 0) for key in
                                   ("missed_reply", "overdue", "summary_mismatch", "summary_unverifiable", "duplicate_push")},
                   "missed_reply_priority": {key: priority_counts.get(key, 0) for key in ("high_priority", "standard")}},
        "lookback_days": lookback_days,
        "recorded_outcome_ids": recorded,
        "new_anomalies": actionable_count if dry_run else len(recorded), "dry_run": bool(dry_run),
    }
    if report_path is not None:
        _info_flow_write_private_report(Path(report_path), output)
    return output
