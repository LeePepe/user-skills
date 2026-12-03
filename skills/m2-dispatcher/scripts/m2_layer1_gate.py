"""Layer 1 Owner Taste Gate (`EVT=NEED_OWNER_DECISION`) preflight checks for m2-dispatcher."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any

from skill_runtime import is_safe_local_dir, is_safe_local_file, redact_text, safe_read_text
import sys

SKILL_GUIDANCE = "skills/m2-dispatcher/SKILL.md"
REFERENCE = "skills/m2-dispatcher/references/pr-dag-auto-heal.md"
EVAL_REFERENCE = "skills/m2-dispatcher/references/eval-cases.json"

_PLACEHOLDER_VARIANTS = {"", "tbd", "none", "null", "pending", "todo", "unset", "n/a", "-", "—"}
_LAYER1_DOC_RE = re.compile(
    r"(?:HTML\s+Fast-Explore|html-explore|--html-explore|\blayer\s*1\b[^\n]{0,60}\b(?:v0[1-4]|html|prototype|gallery)\b|"
    r"\bv01\b[^\n]{0,40}\bv02\b|\bselected_layer1_variant\b)",
    re.IGNORECASE,
)
_SELECTED_VARIANT_KEY_RE = re.compile(
    r"(?:\bselected_layer1_variant\b|\bselectedVariantID\b)\s*[:=]\s*['\"`]?([A-Za-z0-9_.-]+)['\"`]?",
    re.IGNORECASE,
)
_OWNER_DECISION_VARIANT_RE = re.compile(
    r"(?:EVT\s*=\s*(?:OWNER_DECISION|NEED_OWNER_DECISION|READY|GO|RESOLVED|OWNER_GO)|"
    r"\b(?:owner|selected|choice|pick|chose|approved)\b)[^\n]{0,80}\b(v0[1-9]|v\d+)\b",
    re.IGNORECASE,
)
_VARIANT_HTML_RE = re.compile(r"(?:^|[-_/])v0[1-9]\b.*\.html$|^index\.html$", re.IGNORECASE)
_CODE_TARGET_RE = re.compile(
    r"(?:\.(?:swift|tsx|jsx|vue|svelte)\b|\b(?:layer\s*[23]|Production\s+View|Native\s+Demo)\b|"
    r"(?:^|[\s`'\"/])(?:App|Sources|Views|Screens|Components)/)",
    re.IGNORECASE,
)


def _clean_variant(raw: Any) -> str | None:
    if raw is None:
        return None
    val = str(raw).strip().strip("`'\"")
    if not val or val.casefold() in _PLACEHOLDER_VARIANTS:
        return None
    return val


def _read_optional(path: Path) -> str:
    if not is_safe_local_file(path):
        return ""
    return safe_read_text(path, default="") or ""


def _find_preview_selection_files(handoff: Path) -> list[Path]:
    found: list[Path] = []
    candidates = [
        handoff / "preview-selection.json",
        handoff / "receipts" / "preview-selection.json",
    ]
    for sub in sorted(handoff.glob("r1*")):
        if is_safe_local_dir(sub):
            candidates.append(sub / "preview-selection.json")
            candidates.extend(sorted(sub.glob("**/preview-selection.json")))
    if is_safe_local_dir(handoff / "receipts"):
        candidates.extend(sorted((handoff / "receipts").glob("*preview-selection*.json")))
    seen: set[Path] = set()
    for item in candidates:
        if item not in seen and is_safe_local_file(item):
            seen.add(item)
            found.append(item)
    return found


def _find_html_prototypes(handoff: Path) -> list[str]:
    html_files: list[str] = []
    search_roots = [handoff]
    for sub in sorted(handoff.glob("r1*")):
        if is_safe_local_dir(sub):
            search_roots.append(sub)
    for sub_name in ("html-explore", "prototypes", "layer1", "previews", "snapshots"):
        sub = handoff / sub_name
        if is_safe_local_dir(sub):
            search_roots.append(sub)
    seen: set[str] = set()
    for root in search_roots:
        for html_path in sorted(root.glob("*.html")):
            if not is_safe_local_file(html_path):
                continue
            rel = html_path.relative_to(handoff).as_posix()
            if rel not in seen and (_VARIANT_HTML_RE.search(rel) or root != handoff):
                seen.add(rel)
                html_files.append(rel)
    return html_files


def _extract_selected_variant(
    *,
    cli_variant: str | None,
    spec_text: str,
    design_text: str,
    ledger_text: str,
    selection_files: list[Path],
) -> tuple[str | None, str | None]:
    cleaned_cli = _clean_variant(cli_variant)
    if cleaned_cli:
        return cleaned_cli, "cli"

    for sel_path in selection_files:
        try:
            doc = json.loads(_read_optional(sel_path) or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(doc, dict):
            for key in ("selectedVariantID", "selected_layer1_variant", "selected_variant"):
                picked = _clean_variant(doc.get(key))
                if picked:
                    return picked, sel_path.name

    for source_name, text in (("spec.md", spec_text), ("design.md", design_text), ("ledger.md", ledger_text)):
        for match in _SELECTED_VARIANT_KEY_RE.finditer(text):
            picked = _clean_variant(match.group(1))
            if picked:
                return picked, source_name

    for match in _OWNER_DECISION_VARIANT_RE.finditer(ledger_text):
        picked = _clean_variant(match.group(1))
        if picked:
            return picked, "ledger.md"

    return None, None


def evaluate_layer1_gate(
    handoff_dir: Path,
    *,
    target_layer: str | None = None,
    selected_variant: str | None = None,
) -> dict[str, Any]:
    """Evaluate Layer 1 Owner Taste Gate before Layer 2/3 code execution."""
    handoff = handoff_dir.expanduser()
    spec_text = _read_optional(handoff / "spec.md")
    design_text = _read_optional(handoff / "design.md")
    ledger_text = _read_optional(handoff / "ledger.md")
    queue_text = _read_optional(handoff / "queue.json")

    brief_texts: list[str] = []
    if is_safe_local_dir(handoff / "briefs"):
        for bp in sorted((handoff / "briefs").glob("*.md")):
            if is_safe_local_file(bp):
                brief_texts.append(_read_optional(bp))
    briefs_corpus = "\n".join(brief_texts)

    selection_files = _find_preview_selection_files(handoff)
    html_prototypes = _find_html_prototypes(handoff)

    doc_corpus = f"{spec_text}\n{design_text}\n{ledger_text}"
    has_layer1_funnel = bool(
        html_prototypes
        or selection_files
        or _LAYER1_DOC_RE.search(doc_corpus)
    )
    touches_layer2_or_code = bool(_CODE_TARGET_RE.search(f"{briefs_corpus}\n{queue_text}"))
    effective_layer = (target_layer or ("layer2" if touches_layer2_or_code or has_layer1_funnel else "layer1")).strip().lower()

    picked_variant, selection_source = _extract_selected_variant(
        cli_variant=selected_variant,
        spec_text=spec_text,
        design_text=design_text,
        ledger_text=ledger_text,
        selection_files=selection_files,
    )

    if not has_layer1_funnel or effective_layer == "layer1":
        return {
            "ok": True,
            "goal": handoff.name,
            "ui_layer1_funnel": has_layer1_funnel,
            "target_layer": effective_layer,
            "selected_layer1_variant": picked_variant,
            "gate_status": "not_applicable_or_layer1_only",
            "guidance": SKILL_GUIDANCE,
            "reference": REFERENCE,
        }

    if picked_variant:
        return {
            "ok": True,
            "goal": handoff.name,
            "ui_layer1_funnel": True,
            "target_layer": effective_layer,
            "selected_layer1_variant": picked_variant,
            "selection_source": selection_source,
            "html_prototypes": html_prototypes[:8],
            "gate_status": "UNLOCKED_BY_OWNER_SELECTION",
            "guidance": SKILL_GUIDANCE,
            "reference": REFERENCE,
        }

    return {
        "ok": False,
        "goal": handoff.name,
        "ui_layer1_funnel": True,
        "target_layer": effective_layer,
        "selected_layer1_variant": None,
        "html_prototypes": html_prototypes[:8],
        "gate_status": "BLOCKED_AWAITING_OWNER_DECISION",
        "error_code": "LAYER1_OWNER_TASTE_GATE_REQUIRED",
        "required_event": "EVT=NEED_OWNER_DECISION",
        "missing": ["selected_layer1_variant"],
        "message": (
            "Layer 1 Owner Taste Gate: open v01..v04 HTML comparison for Owner and pause at "
            "EVT=NEED_OWNER_DECISION before Layer 2/3 Swift/production code execution unless "
            "selected_layer1_variant is explicitly recorded."
        ),
        "guidance": SKILL_GUIDANCE,
        "reference": REFERENCE,
    }


def run_check_layer1_gate(args: argparse.Namespace, emit, fail) -> int:
    handoff = Path(args.handoff_dir).expanduser()
    if not is_safe_local_dir(handoff):
        if args.json:
            emit(
                {
                    "ok": False,
                    "error_code": "LAYER1_OWNER_TASTE_GATE_REQUIRED",
                    "required_event": "EVT=NEED_OWNER_DECISION",
                    "missing": ["handoff_dir_missing"],
                    "guidance": SKILL_GUIDANCE,
                    "reference": REFERENCE,
                },
                True,
            )
        return fail(f"handoff directory is missing/unreadable: {handoff}")
    payload = evaluate_layer1_gate(
        handoff,
        target_layer=args.target_layer,
        selected_variant=args.selected_variant,
    )
    emit(payload, args.json)
    if not payload["ok"]:
        sys.stderr.write(
            f"m2_preflight: {redact_text(payload.get('message') or 'Layer 1 Owner Taste Gate required')}\n"
            f"Reference: {REFERENCE} · {EVAL_REFERENCE}\n"
        )
        return 1
    return 0
