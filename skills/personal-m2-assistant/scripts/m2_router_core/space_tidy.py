"""Jev-driven, optimistic-lock SpaceTidy background compaction for personal-m2-assistant.

Inspired by MiniMax Code Bunny's `space-tidy.service.ts`:
- Uses Jev (`team-lead/scripts/jev_client.py`) to classify whether non-locked history sections can be compacted.
- Enforces three non-negotiable publish gates before updating a Space summary:
  1. Optimistic revision lock (`expected_revision == current.revision`).
  2. Every locked section (`## Locked`, `## Owner Decisions`, `## Hard Constraints`, or explicit `locked_sections`) is preserved verbatim.
  3. Candidate summary must strictly shrink (`len(candidate) < len(original)`).
- Archives the previous summary into `space_archives` on every publish.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import re
from typing import Any

from .m2_store import M2LedgerStore, PERSONAL_LANE, PERSONAL_SSOT_BOARD, WORK_LANE, WORK_SSOT_BOARD

SPACE_SUMMARY_SOFT_LIMIT = 1200
DEFAULT_LOCKED_SECTION_HEADINGS = frozenset({
    "locked",
    "owner decisions",
    "hard constraints",
    "ssot",
})

_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_JEV_CLIENT_PATH = Path(__file__).resolve().parents[3] / "team-lead" / "scripts" / "jev_client.py"


def _tstr(value: Any, default: str = "") -> str:
    txt = str(value or "").strip()
    return txt if txt else default


def parse_space_sections(summary_md: str) -> list[tuple[str, str]]:
    """Split markdown summary into ordered (heading, body) pairs. Leading prose uses heading ''."""
    sections: list[tuple[str, str]] = []
    current_heading = ""
    buf: list[str] = []
    for line in (summary_md or "").splitlines():
        match = _HEADING_RE.match(line)
        if match:
            if buf or current_heading:
                sections.append((current_heading, "\n".join(buf).strip()))
            current_heading = match.group(1).strip()
            buf = []
        else:
            buf.append(line)
    if buf or current_heading:
        sections.append((current_heading, "\n".join(buf).strip()))
    return sections


def _is_locked_heading(heading: str, extra_locked: list[str] | None = None) -> bool:
    norm = _tstr(heading).casefold()
    if not norm:
        return False
    allowed = set(DEFAULT_LOCKED_SECTION_HEADINGS)
    for item in extra_locked or []:
        c = _tstr(item).casefold()
        if c:
            allowed.add(c)
    return norm in allowed


def extract_locked_sections(summary_md: str, extra_locked: list[str] | None = None) -> dict[str, str]:
    """Return {normalized_heading: exact_body} for all locked sections in summary_md."""
    locked: dict[str, str] = {}
    for heading, body in parse_space_sections(summary_md):
        if _is_locked_heading(heading, extra_locked):
            locked[heading.casefold()] = body
    return locked


def space_needs_tidy(space: dict[str, Any], *, soft_limit: int = SPACE_SUMMARY_SOFT_LIMIT) -> bool:
    """Return True when a space exceeds the summary soft limit or is flagged after assignment completion."""
    summary = _tstr(space.get("summary_md"))
    return bool(space.get("needs_tidy")) or len(summary) > int(soft_limit)


def validate_tidy_candidate(
    *,
    original_summary: str,
    candidate_summary: str,
    extra_locked: list[str] | None = None,
) -> tuple[bool, str]:
    """Enforce locked-section immutability and strict length reduction."""
    orig = original_summary or ""
    cand = (candidate_summary or "").strip()
    if not cand:
        return False, "TIDY_EMPTY_CANDIDATE"
    if len(cand) >= len(orig):
        return False, "TIDY_NOT_SHRUNK"

    orig_locked = extract_locked_sections(orig, extra_locked)
    cand_locked = extract_locked_sections(cand, extra_locked)
    for key, body in orig_locked.items():
        if cand_locked.get(key) != body:
            return False, f"TIDY_LOCKED_SECTION_MUTATED:{key}"
    return True, "OK"


def _jev_tidy_decision(
    space: dict[str, Any],
    *,
    mock_jev: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Ask Jev whether non-locked sections should be compacted aggressively or conservatively."""
    if mock_jev is not None:
        return mock_jev if isinstance(mock_jev, dict) else None
    if not _JEV_CLIENT_PATH.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("m2_space_tidy_jev_client", _JEV_CLIENT_PATH)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        state = {
            "space_id": _tstr(space.get("space_id")),
            "lane": _tstr(space.get("lane")),
            "ssot_board": _tstr(space.get("ssot_board")),
            "summary_len": len(_tstr(space.get("summary_md"))),
            "needs_tidy": bool(space.get("needs_tidy")),
            "summary_excerpt": _tstr(space.get("summary_md"))[:2400],
        }
        questions = {
            "tidy_mode": {
                "type": "choice",
                "instructions": (
                    "Choose how to compact non-locked history in this M2 Space summary while keeping "
                    "all locked sections verbatim."
                ),
                "criteria": {
                    "COMPACT_HISTORY": "Drop stale/duplicate status bullets and keep only the latest 2 bullets per unlocked section.",
                    "DEDUP_ONLY": "Remove duplicate lines and blank noise while keeping most recent context.",
                    "SKIP_ALREADY_CONCISE": "Summary is already concise and high-signal; do not rewrite.",
                },
            }
        }
        res = module.jev_decide(state, questions, agent_role="personal-m2-space-tidy")
        return res if isinstance(res, dict) else None
    except (OSError, ImportError, TypeError, AttributeError):
        return None


def _compact_unlocked_body(body: str, *, mode: str) -> str:
    """Deterministic compaction of an unlocked markdown section body."""
    seen: set[str] = set()
    cleaned_lines: list[str] = []
    for raw in (body or "").splitlines():
        line = re.sub(r"[ \t]+", " ", raw).strip()
        if not line:
            continue
        norm = line.casefold()
        if norm in seen:
            continue
        seen.add(norm)
        cleaned_lines.append(line)

    if mode == "COMPACT_HISTORY" and len(cleaned_lines) > 2:
        bullets = [ln for ln in cleaned_lines if ln.startswith(("-", "*"))]
        non_bullets = [ln for ln in cleaned_lines if not ln.startswith(("-", "*"))]
        kept_bullets = bullets[-2:]
        kept_non = non_bullets[-1:] if non_bullets else []
        merged = kept_non + kept_bullets
        if len(merged) < len(cleaned_lines):
            merged.append(f"- _(archived {len(cleaned_lines) - len(merged)} prior lines)_")
        return "\n".join(merged)
    return "\n".join(cleaned_lines)


def build_tidy_candidate(
    summary_md: str,
    *,
    extra_locked: list[str] | None = None,
    mode: str = "COMPACT_HISTORY",
) -> str:
    """Build a compacted markdown summary preserving every locked section verbatim."""
    out_blocks: list[str] = []
    for heading, body in parse_space_sections(summary_md):
        if _is_locked_heading(heading, extra_locked):
            out_blocks.append(f"## {heading}\n{body}" if body else f"## {heading}")
        else:
            compacted = _compact_unlocked_body(body, mode=mode)
            if heading:
                out_blocks.append(f"## {heading}\n{compacted}" if compacted else f"## {heading}")
            elif compacted:
                out_blocks.append(compacted)
    return "\n\n".join(out_blocks).strip()


def run_space_tidy(
    store: M2LedgerStore,
    space_id: str,
    *,
    mock_jev: dict[str, Any] | None = None,
    use_jev: bool = True,
    soft_limit: int = SPACE_SUMMARY_SOFT_LIMIT,
    force: bool = False,
    candidate_override: str | None = None,
    expected_revision_override: int | None = None,
) -> dict[str, Any]:
    """Run Jev-guided, optimistic-lock compaction for one Space."""
    space = store.get_space(space_id)
    if space is None:
        return {"ok": False, "code": "SPACE_NOT_FOUND", "space_id": space_id}

    if not force and not space_needs_tidy(space, soft_limit=soft_limit):
        return {
            "ok": True,
            "code": "TIDY_NOT_NEEDED",
            "space_id": space_id,
            "revision": space["revision"],
            "changed": False,
        }

    mode = "COMPACT_HISTORY"
    jev_used = False
    if use_jev and candidate_override is None:
        jev_res = _jev_tidy_decision(space, mock_jev=mock_jev)
        if isinstance(jev_res, dict):
            jev_used = True
            answers = jev_res.get("answers") if isinstance(jev_res.get("answers"), dict) else jev_res
            tm = answers.get("tidy_mode")
            choice = _tstr(tm.get("choice") if isinstance(tm, dict) else tm)
            if choice in {"COMPACT_HISTORY", "DEDUP_ONLY", "SKIP_ALREADY_CONCISE"}:
                mode = choice

    if mode == "SKIP_ALREADY_CONCISE" and candidate_override is None:
        return {
            "ok": True,
            "code": "TIDY_SKIPPED_BY_JEV",
            "space_id": space_id,
            "revision": space["revision"],
            "jev_used": jev_used,
            "changed": False,
        }

    original = space["summary_md"]
    extra_locked = list(space.get("locked_sections") or [])
    candidate = (
        candidate_override
        if candidate_override is not None
        else build_tidy_candidate(original, extra_locked=extra_locked, mode=mode)
    )
    valid, reason = validate_tidy_candidate(
        original_summary=original,
        candidate_summary=candidate,
        extra_locked=extra_locked,
    )
    if not valid:
        return {
            "ok": False,
            "code": reason,
            "space_id": space_id,
            "revision": space["revision"],
            "jev_used": jev_used,
            "changed": False,
        }

    expected_rev = space["revision"] if expected_revision_override is None else int(expected_revision_override)
    pub = store.publish_space_summary(
        space_id=space_id,
        expected_revision=expected_rev,
        new_summary_md=candidate,
    )
    pub["jev_used"] = jev_used
    pub["tidy_mode"] = mode
    pub["changed"] = bool(pub.get("ok"))
    return pub


def render_spaces_view(
    store: M2LedgerStore,
    *,
    lane: str = "all",
    space_id: str = "",
) -> dict[str, Any]:
    """Render `/m2 space` overview or single-space detail separated by Work and Personal SSOT."""
    if _tstr(space_id):
        one = store.get_space(_tstr(space_id))
        items = [one] if one else []
    else:
        items = store.list_spaces(lane=lane)

    work_items = [x for x in items if x["lane"] == WORK_LANE]
    personal_items = [x for x in items if x["lane"] == PERSONAL_LANE]

    lines = ["# M2 Spaces (`/m2 space`)"]
    if not items:
        lines.append("\n_No cached Spaces found._")
    else:
        for header, group in (
            (f"## Work Spaces (SSOT: `{WORK_SSOT_BOARD}`)", work_items),
            (f"## Personal Spaces (SSOT: `{PERSONAL_SSOT_BOARD}`)", personal_items),
        ):
            if not group:
                continue
            lines.append(f"\n{header}")
            for sp in group:
                tidy_flag = " · `needs-tidy`" if sp["needs_tidy"] else ""
                ref = f" · `{sp['ssot_ref']}`" if sp["ssot_ref"] else ""
                lines.append(
                    f"- **`{sp['space_id']}`** (rev `{sp['revision']}`, ctx `{sp['context_pct']:.0f}%`, "
                    f"summary `{len(sp['summary_md'])}B`){tidy_flag}{ref}"
                )

    return {
        "ok": True,
        "command": "space",
        "lane": lane,
        "space_id": _tstr(space_id),
        "total": len(items),
        "work_count": len(work_items),
        "personal_count": len(personal_items),
        "spaces": items,
        "markdown": "\n".join(lines),
    }
