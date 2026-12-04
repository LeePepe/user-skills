"""Completion follow-ups require unfinished scope, not merely a merged change."""
from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any, Callable

_PENDING = re.compile(r"(?im)^\s*(?:[-*]\s*)?(?:\[ \]\s*\S.+|(?:deferred|remaining|backlog|follow[- ]?up|待办|遗留|后续|未完成|暂缓)\s*[:：]\s*\S.+)")
_EMPTY = re.compile(r"(?i)^(?:none|nothing|no remaining\b|n/a\b|无|没有|无需|已完成|已清空)")
_DISTRIBUTED = re.compile(
    r"(?i)(?:uploaded\s+(?:\S+\s+){0,3}to\s+testflight|testflight\s+(?:uploaded|distributed|upload\s+(?:complete|successful)|发布完成|上传完成)|"
    r"(?:deployed|released)\s+(?:\S+\s+){0,3}(?:service|production)|scheduled\s+job\s+cutover\s+(?:complete|live)|"
    r"(?:已上传|已发布).{0,15}testflight|(?:服务|定时任务).{0,10}(?:已上线|已切换))"
)
_VERIFIED = re.compile(r"(?i)(?:live|runtime|device|e2e).{0,25}(?:verified|passed|readback complete)|(?:真机|运行态|线上).{0,15}(?:验证通过|读回完成)")


def unfinished_scope(text: str) -> list[str]:
    scope = [match[0].strip()[:500] for match in _PENDING.finditer(text)
             if not _EMPTY.search(re.split(r"[:：]", match[0], maxsplit=1)[-1].strip())]
    deferred_section = False
    for line in text.splitlines():
        heading = re.match(r"^\s*#{1,6}\s+(.+)", line)
        if heading:
            deferred_section = bool(re.search(r"(?i)\b(?:deferred|remaining|backlog|follow[- ]?ups?)\b|待办|遗留|未完成|暂缓", heading[1]))
        elif deferred_section and re.match(r"^\s*[-*]\s+", line) and not re.match(r"^\s*[-*]\s+\[[xX]\]", line):
            value = re.sub(r"^\s*[-*]\s+(?:\[ \]\s*)?", "", line)
            if value.strip() and not _EMPTY.search(value.strip()):
                scope.append(line.strip()[:500])
    return list(dict.fromkeys(scope))[:8]


def handoff_scope(ledger: Path, lines: list[str]) -> list[str]:
    scope = unfinished_scope("\n".join(lines))
    spec = ledger.with_name("spec.md")
    try:
        if spec.stat().st_size <= 256_000:
            scope.extend(unfinished_scope(spec.read_text(encoding="utf-8")))
    except (OSError, UnicodeError):
        pass
    return list(dict.fromkeys(scope))[:8]


def completion_scope(source: dict[str, Any]) -> list[str]:
    text = "\n".join(str(source.get(key) or "") for key in ("description", "note", "title", "subject"))
    scope = unfinished_scope(text)
    for key in ("unfinished_scope", "remaining_items", "deferred_items", "open_followup_issues"):
        values = source.get(key)
        if isinstance(values, (list, tuple)):
            scope.extend(str(value)[:500] for value in values if value)
    # Distribution evidence is separate from backlog: no generic "shipped" inference.
    if _DISTRIBUTED.search(text) and not _VERIFIED.search(text):
        scope.append("Unverified live deployment: " + text[:500])
    return list(dict.fromkeys(scope))[:8]


def _probability(value: Any, key: str) -> float | None:
    if isinstance(value, dict):
        value = value.get(key, value.get("value"))
    if isinstance(value, bool):
        return None
    try:
        score = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if key == "score" and 1 < score <= 3:
        score /= 3
    return score if math.isfinite(score) and 0 <= score <= 1 else None


def decide_next_hop(item: dict[str, Any], runner: Callable[..., Any], *, layer_name: str) -> tuple[str, float, str] | None:
    scope = item.get("unfinished_scope", [])
    scope_text = " ".join(scope)
    priority = 1.0 if item["gallery"] else 0.8 - item["layer"] * 0.1
    kind = None
    if item["gallery"]:
        kind = "gallery_pick"
    elif not item["terminal"] and scope:
        if re.search(r"(?i)unverified live deployment|live.{0,15}(?:readback|verif)|真机.*验证", scope_text):
            kind = "live_e2e_verify"
        elif re.search(r"(?i)downstream|adopt|下游|接入", scope_text):
            kind = "downstream_adopt"
        elif re.search(r"(?i)story|retro|blog|narrative|复盘|博客|叙事", scope_text):
            kind = "story_or_retro"
    fallback = (kind, priority, "deterministic_evidence") if kind else None
    questions = {
        "has_actionable_next_hop": {"type": "noul", "instructions": "Check for concrete unfinished scope, deferred discussion branches, open follow-up issues, or an unverified live deployment. A clean self-contained merged PR/Skill with no remaining scope is false; never invent work to fill today's Todo.", "criteria": {
            "true": "Concrete unfinished backlog/deferred scope or a distributed live deployment still needs verification, or a completed gallery awaits selection.",
            "false": "The change is cleanly merged and self-contained; no unfinished scope, deferred branch, open follow-up or live readback remains. Completion alone is not actionable."}},
        "next_hop_kind": {"type": "choice", "instructions": "Classify only an evidenced unfinished/deferred branch or unverified live deployment, not hypothetical adoption or a story suggested merely by completion.", "criteria": {
            "gallery_pick": "A completed gallery actually awaits Owner selection.",
            "downstream_adopt": "A concrete open/deferred downstream adoption or gate verification remains.",
            "live_e2e_verify": "A real build/TestFlight/service/job was distributed and live device/runtime readback remains unverified.",
            "story_or_retro": "A concrete open/deferred narrative or retro deliverable remains, not just reusable evidence."}},
        "next_hop_kind_match": {"type": "noul", "instructions": "Does the selected category match concrete unfinished scope, a deferred branch, or unverified live deployment in the supplied evidence?", "criteria": {
            "true": "An actual remaining action fits the chosen category.", "false": "No remaining action fits; the category would manufacture work from a completed item."}},
        "next_hop_priority": {"type": "score", "criteria": ["none", "low", "medium", "high"], "instructions": "Score urgency of the remaining action from 0.0 (none) to 1.0 (highest)."},
    }
    try:
        response = runner(state={"area": item["area"], "layer": layer_name, "gallery": item["gallery"],
                                 "completed_items": len(item["identities"]), "source_context": item["parts"],
                                 "unfinished_scope": scope}, questions=questions, agent_role="linear_board",
                          goal_id="linear-daily-brief", timeout_sec=1.5, falcon_only=True)
    except Exception:
        return fallback
    if not isinstance(response, dict) or response.get("fallback_reason"):
        return fallback
    answers = response.get("answers", response)
    if not isinstance(answers, dict) or answers.get("fallback_reason"):
        return fallback
    actionable = _probability(answers.get("has_actionable_next_hop"), "noul")
    matched = _probability(answers.get("next_hop_kind_match"), "noul")
    kind = answers.get("next_hop_kind")
    if isinstance(kind, dict):
        kind = kind.get("choice")
    if actionable is None or matched is None:
        return fallback
    if actionable < 0.55 or matched < 0.55 or not isinstance(kind, str) or kind not in questions["next_hop_kind"]["criteria"]:
        return fallback
    score = _probability(answers.get("next_hop_priority"), "score")
    return kind, priority if score is None else score, "jev_truth_table"
