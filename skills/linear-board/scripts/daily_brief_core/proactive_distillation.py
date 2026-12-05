"""Read-only loader and 3-line approval card formatter for proactive instinct distillation."""

from __future__ import annotations

import json
import math
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from skill_runtime.cli_contract import redact_text

CST = timezone(timedelta(hours=8))
INSTINCT_POOL_ENV = "SKILL_RETRO_INSTINCT_POOL_PATH"
DEFAULT_INSTINCT_POOL_REL = Path(".local") / "state" / "skill-retro" / "candidate-instincts.jsonl"
PROACTIVE_CARD_CAP = 3
PROACTIVE_SECTION_PREFIX = "## 正向讨论主动沉淀候选"
WHOLE_SKILL_APPROVAL_TIERS = frozenset(
    {"tier_3_new_skill", "tier_3_new_skill_or_shared", "whole_skill_retire_merge"}
)


def requires_owner_approval_card(record: Mapping[str, Any]) -> bool:
    """Return True ONLY when a candidate proposes whole-skill creation or whole-skill deletion/merge."""
    if not isinstance(record, Mapping):
        return False
    if record.get("requires_owner_approval") is True:
        return True
    action_kind = str(record.get("action_kind") or "").strip().lower()
    tier_top = str(record.get("tier") or "").strip().lower()
    if action_kind in WHOLE_SKILL_APPROVAL_TIERS or tier_top in WHOLE_SKILL_APPROVAL_TIERS:
        return True
    verdict = record.get("sink_verdict")
    if isinstance(verdict, Mapping):
        if verdict.get("requires_owner_approval") is True:
            return True
        v_tier = str(verdict.get("tier") or "").strip().lower()
        v_action = str(verdict.get("action_kind") or "").strip().lower()
        if v_tier in WHOLE_SKILL_APPROVAL_TIERS or v_action in WHOLE_SKILL_APPROVAL_TIERS:
            return True
    return False


class ProactiveDistillationLoadResult(tuple):
    """2-tuple `(cards, ready_total)` with `.auto_applied_or_silent_count` metadata."""

    cards: list[dict[str, Any]]
    ready_total: int
    auto_applied_or_silent_count: int

    def __new__(
        cls,
        cards: list[dict[str, Any]],
        ready_total: int,
        auto_applied_or_silent_count: int = 0,
    ) -> "ProactiveDistillationLoadResult":
        obj = super().__new__(cls, (cards, ready_total))
        obj.cards = cards
        obj.ready_total = ready_total
        obj.auto_applied_or_silent_count = auto_applied_or_silent_count
        return obj

    def as_dict(self) -> dict[str, Any]:
        return {
            "cards": self.cards,
            "ready_total": self.ready_total,
            "auto_applied_or_silent_count": self.auto_applied_or_silent_count,
        }
_BARE_TIA_OR_PR_RE = re.compile(r"\bTIA-\d+\b|(?<![\w])(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+|PR)?#\d+\b")
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\([^)]*\)")
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*"
    r"@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+"
    r"(?![A-Za-z0-9._%+-])"
)


def resolve_instincts_pool_path(
    pool_override: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    use_default_home: bool = True,
) -> Path | None:
    """Resolve the candidate-instincts.jsonl path with explicit CLI > env > ~/.local fallback."""
    if pool_override is not None and str(pool_override).strip():
        return Path(pool_override).expanduser()
    environ = os.environ if env is None else env
    env_val = str(environ.get(INSTINCT_POOL_ENV) or "").strip()
    if env_val:
        return Path(env_val).expanduser()
    if not use_default_home:
        return None
    return Path.home() / DEFAULT_INSTINCT_POOL_REL


def _parse_instinct_ts(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=CST)).astimezone(CST)
    except ValueError:
        return None


def _is_instinct_expired(record: Mapping[str, Any], reference_now: datetime) -> bool:
    expires_raw = record.get("expires_at")
    parsed = _parse_instinct_ts(expires_raw)
    if parsed is None:
        return False
    return parsed <= reference_now


def _coerce_instinct_confidence(record: Mapping[str, Any]) -> float:
    verdict = record.get("sink_verdict")
    candidates: list[Any] = []
    if isinstance(verdict, Mapping):
        candidates.append(verdict.get("confidence"))
    candidates.append(record.get("confidence"))
    for raw in candidates:
        if raw is None or isinstance(raw, bool):
            continue
        try:
            num = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(num):
            return num
    return 0.0


def _coerce_instinct_recurrence(record: Mapping[str, Any]) -> int:
    raw = record.get("recurrence_count")
    if isinstance(raw, bool) or raw is None:
        return 1
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 1


def _linkify_bare_refs_in_prose(text: str, issue_urls: Mapping[str, str] | None = None) -> str:
    """Ensure bare TIA-xxx / owner/repo#N tokens in non-code prose stay clickable for validate_markdown."""
    urls = issue_urls or {}
    parts = re.split(r"(`[^`]*`)", text)
    out: list[str] = []
    for idx, seg in enumerate(parts):
        if idx % 2 == 1:
            # Inside inline code span: validate_markdown checks links_removed across whole markdown!
            # Replace bare TIA-123 / #123 in code spans only if needed, or leave non-TIA paths untouched.
            out.append(_BARE_TIA_OR_PR_RE.sub(lambda m: m.group(0).replace("TIA-", "TIA\u2011").replace("#", "PR-"), seg))
            continue
        protected: list[str] = []

        def _stash_link(match: re.Match[str]) -> str:
            protected.append(match.group(0))
            return f"\x00L{len(protected) - 1}\x00"

        masked = _MD_LINK_RE.sub(_stash_link, seg)

        def _replace_ref(match: re.Match[str]) -> str:
            tok = match.group(0)
            if tok.startswith("TIA-"):
                dest = urls.get(tok) or f"https://linear.app/tianpeili/issue/{tok}"
                return f"[{tok}]({dest})"
            pr_m = re.fullmatch(r"(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)|PR)?#(\d+)", tok, re.I)
            if pr_m and pr_m.group(1):
                return f"[#{pr_m.group(2)}](https://github.com/{pr_m.group(1)}/pull/{pr_m.group(2)})"
            if pr_m:
                return f"PR-{pr_m.group(2)}"
            return tok

        rewritten = _BARE_TIA_OR_PR_RE.sub(_replace_ref, masked)
        for p_idx, orig in enumerate(protected):
            rewritten = rewritten.replace(f"\x00L{p_idx}\x00", orig)
        out.append(rewritten)
    return "".join(out)


def _scrub_instinct_text(value: Any, *, issue_urls: Mapping[str, str] | None = None, linkify_refs: bool = True) -> str:
    cleaned = redact_text(str(value or ""))
    cleaned = _EMAIL_RE.sub("<redacted-email>", cleaned)
    cleaned = re.sub(r"[\r\n]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if linkify_refs and cleaned:
        cleaned = _linkify_bare_refs_in_prose(cleaned, issue_urls)
    return cleaned


def _sanitize_instinct_id(raw_id: Any, fallback_idx: int) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.:-]", "", redact_text(str(raw_id or "")).strip())
    return cleaned or f"inst-{fallback_idx}"


def _format_evidence_line(record: Mapping[str, Any], recurrence: int, issue_urls: Mapping[str, str] | None) -> str:
    verdict = record.get("sink_verdict")
    if isinstance(verdict, Mapping):
        custom_ev = _scrub_instinct_text(verdict.get("line2_evidence"), issue_urls=issue_urls)
        if custom_ev:
            if f"{recurrence} 次复现" in custom_ev or "次复现" in custom_ev:
                return custom_ev
            return f"{recurrence} 次复现 · {custom_ev}"
    raw_refs = record.get("evidence_refs")
    refs: list[str] = []
    if isinstance(raw_refs, list):
        for item in raw_refs:
            token = _scrub_instinct_text(item, issue_urls=issue_urls, linkify_refs=False)
            if token and token not in refs:
                refs.append(token)
    if refs:
        shown = [_linkify_bare_refs_in_prose(r, issue_urls) for r in refs[:3]]
        suffix = f" (+{len(refs) - 3})" if len(refs) > 3 else ""
        return f"{recurrence} 次复现 · {', '.join(shown)}{suffix}"
    domain = _scrub_instinct_text(record.get("domain_hint"), issue_urls=issue_urls)
    return f"{recurrence} 次复现 · {domain}" if domain else f"{recurrence} 次复现"


def _resolve_target_display(record: Mapping[str, Any]) -> str:
    verdict = record.get("sink_verdict")
    tier_prefix = ""
    raw_target = ""
    if isinstance(verdict, Mapping):
        tier_val = _scrub_instinct_text(verdict.get("tier"), linkify_refs=False)
        raw_target = _scrub_instinct_text(
            verdict.get("target_path") or verdict.get("line3_target"),
            linkify_refs=False,
        )
        if tier_val and raw_target and tier_val not in raw_target:
            tier_prefix = f"{tier_val} -> "
    if not raw_target:
        raw_target = _scrub_instinct_text(
            record.get("target_hint") or record.get("domain_hint") or "skills/<skill>/references/",
            linkify_refs=False,
        )
    cleaned_target = raw_target.replace("`", "").strip() or "skills/<skill>/references/"
    cleaned_target = _BARE_TIA_OR_PR_RE.sub(
        lambda m: m.group(0).replace("TIA-", "TIA\u2011").replace("#", "PR-"),
        cleaned_target,
    )
    return f"{tier_prefix}{cleaned_target}"


def load_proactive_distillation_cards(
    pool_path: Path | None,
    *,
    reference_now: datetime | date | None = None,
    cap: int = PROACTIVE_CARD_CAP,
    issue_urls: Mapping[str, str] | None = None,
    only_whole_skill_gate: bool = True,
    stats_out: dict[str, int] | None = None,
) -> ProactiveDistillationLoadResult:
    """Load ready_for_review non-expired whole-skill gate instincts, sort by (recurrence, confidence) desc, and cap at <= 3."""
    if pool_path is None:
        if stats_out is not None:
            stats_out.update({"ready_total": 0, "auto_applied_or_silent_count": 0})
        return ProactiveDistillationLoadResult([], 0, 0)
    try:
        if not pool_path.is_file():
            if stats_out is not None:
                stats_out.update({"ready_total": 0, "auto_applied_or_silent_count": 0})
            return ProactiveDistillationLoadResult([], 0, 0)
        raw_lines = pool_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        if stats_out is not None:
            stats_out.update({"ready_total": 0, "auto_applied_or_silent_count": 0})
        return ProactiveDistillationLoadResult([], 0, 0)

    if isinstance(reference_now, datetime):
        now_dt = (reference_now if reference_now.tzinfo else reference_now.replace(tzinfo=CST)).astimezone(CST)
    elif isinstance(reference_now, date):
        now_dt = datetime(reference_now.year, reference_now.month, reference_now.day, 6, 0, tzinfo=CST)
    else:
        now_dt = datetime.now(CST)

    ready_rows: list[tuple[int, float, int, dict[str, Any]]] = []
    auto_applied_or_silent_count = 0
    seen_ids: set[str] = set()
    for idx, raw_line in enumerate(raw_lines):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        status = str(obj.get("status") or "").strip()
        if status == "auto_applied" or obj.get("auto_applied") is True:
            auto_applied_or_silent_count += 1
            continue
        if status != "ready_for_review":
            continue
        if _is_instinct_expired(obj, now_dt):
            continue
        inst_id = _sanitize_instinct_id(obj.get("id"), idx + 1)
        if inst_id in seen_ids:
            continue
        seen_ids.add(inst_id)
        if only_whole_skill_gate and not requires_owner_approval_card(obj):
            auto_applied_or_silent_count += 1
            continue
        verdict = obj.get("sink_verdict") if isinstance(obj.get("sink_verdict"), Mapping) else {}
        rule_text = _scrub_instinct_text(
            verdict.get("line1_rule") or obj.get("rule_summary"),
            issue_urls=issue_urls,
        )
        if not rule_text:
            continue
        recurrence = _coerce_instinct_recurrence(obj)
        confidence = _coerce_instinct_confidence(obj)
        ready_rows.append((recurrence, confidence, idx, {**obj, "_clean_id": inst_id, "_clean_rule": rule_text}))

    ready_total = len(ready_rows)
    if stats_out is not None:
        stats_out.update(
            {
                "ready_total": ready_total,
                "auto_applied_or_silent_count": auto_applied_or_silent_count,
            }
        )
    if ready_total == 0:
        return ProactiveDistillationLoadResult([], 0, auto_applied_or_silent_count)

    ready_rows.sort(key=lambda item: (-item[0], -item[1], item[2]))
    limit = max(0, min(int(cap), PROACTIVE_CARD_CAP))
    cards: list[dict[str, Any]] = []
    for recurrence, confidence, _idx, rec in ready_rows[:limit]:
        inst_id = rec["_clean_id"]
        rule_summary = rec["_clean_rule"]
        evidence_summary = _format_evidence_line(rec, recurrence, issue_urls)
        target_display = _resolve_target_display(rec)
        approve_cmd = f"python3 skills/skill-retro/scripts/skill_retro_probe.py instincts approve {inst_id}"
        reject_cmd = f"python3 skills/skill-retro/scripts/skill_retro_probe.py instincts reject {inst_id}"
        line1 = redact_text(f"- **[{inst_id}] 规则/能力**：{rule_summary}")
        line2 = redact_text(f"  - **来源证据**：{evidence_summary}")
        line3 = redact_text(
            f"  - **建议落点**：`{target_display}`（批准：`{approve_cmd}` ｜ 驳回：`{reject_cmd}`）"
        )
        verdict_map = rec.get("sink_verdict") if isinstance(rec.get("sink_verdict"), Mapping) else None
        tier = _scrub_instinct_text(
            (verdict_map or {}).get("tier") or rec.get("tier") or rec.get("action_kind"),
            linkify_refs=False,
        )
        cards.append(
            {
                "id": inst_id,
                "status": "ready_for_review",
                "polarity": _scrub_instinct_text(rec.get("polarity") or "positive_co_creation", linkify_refs=False),
                "rule_summary": rule_summary,
                "evidence_summary": evidence_summary,
                "evidence_refs": [
                    _scrub_instinct_text(r, linkify_refs=False)
                    for r in (rec.get("evidence_refs") or [])
                    if _scrub_instinct_text(r, linkify_refs=False)
                ],
                "recurrence_count": recurrence,
                "confidence": round(confidence, 4),
                "domain_hint": _scrub_instinct_text(rec.get("domain_hint"), linkify_refs=False),
                "tier": tier,
                "requires_owner_approval": True,
                "auto_applied_or_silent_count": auto_applied_or_silent_count,
                "target_path": target_display,
                "approve_cmd": approve_cmd,
                "reject_cmd": reject_cmd,
                "lines": [line1, line2, line3],
            }
        )
    return ProactiveDistillationLoadResult(cards, ready_total, auto_applied_or_silent_count)


def render_proactive_distillation_section(cards: list[dict[str, Any]], *, ready_total: int | None = None) -> str:
    """Render the Morning Brief proactive distillation section, or empty string when 0 cards (Zero-Filler Silence)."""
    valid_cards = [card for card in (cards or []) if isinstance(card, dict) and len(card.get("lines") or []) == 3]
    if not valid_cards:
        return ""
    selected = valid_cards[:PROACTIVE_CARD_CAP]
    total = ready_total if (ready_total is not None and ready_total >= len(selected)) else len(selected)
    suffix = f"Top-{len(selected)}/{total} 待拍板" if total > len(selected) else f"Top-{len(selected)} 待拍板"
    out_lines = [f"{PROACTIVE_SECTION_PREFIX}（{suffix}）", ""]
    for card in selected:
        out_lines.extend(str(ln) for ln in card["lines"])
    return "\n".join(out_lines)
