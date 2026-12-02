#!/usr/bin/env python3
"""Saber 60-30-10 measured palette roles, cross-domain ref_role tagging, and Layer 1 html-explore scaffold."""
from __future__ import annotations

import argparse
from html import escape
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence

PALETTE_TARGET_PCT = {"canvas": 60.0, "structure": 30.0, "single_accent": 10.0}
REF_ROLE_META: dict[str, tuple[str, str]] = {
    "composition": ("Ref A", "composition, spatial proportion, and hierarchy rhythm"),
    "surface_color": ("Ref B", "surface material, tactile texture, and 60-30-10 color atmosphere"),
    "both": ("Ref A + Ref B", "unified composition/proportion and surface/texture/color (single cross-domain artifact)"),
}
REF_ROLE_ALIASES = {
    "composition": "composition", "ref_a": "composition", "ref-a": "composition",
    "surface_color": "surface_color", "surface-color": "surface_color", "ref_b": "surface_color", "ref-b": "surface_color",
    "both": "both",
}
LAYER1_QUOTA_SLOTS: tuple[tuple[str, str, str, str], ...] = (
    ("persona_1", "persona", "核心人设深化 1/2", "ambient-paper-grain-plane"),
    ("persona_2", "persona", "核心人设深化 2/2", "tactile-depth-ribbon"),
    ("cross_domain", "cross_domain_pollination", "跨界授粉（书籍/博物馆画册构图与材质）", "editorial-plinth-lighting"),
    ("wildcard", "wildcard", "破界奇点探索（Wildcard）", "kinetic-orbital-beacon"),
)


def normalize_ref_role(value: str | None) -> str | None:
    if value is None or not str(value).strip():
        return None
    resolved = REF_ROLE_ALIASES.get(str(value).strip().lower())
    if resolved is None:
        raise argparse.ArgumentTypeError(
            "expected --ref-role in ['composition', 'surface_color', 'both'] (Ref A = composition, Ref B = surface_color)"
        )
    return resolved


def ref_role_descriptor(ref_role: str | None) -> dict[str, str] | None:
    norm = normalize_ref_role(ref_role)
    if norm is None:
        return None
    slot, governs = REF_ROLE_META[norm]
    return {"ref_role": norm, "ref_slot": slot, "governs": governs}


def _hex_to_rgb(hx: str) -> tuple[int, int, int]:
    clean = str(hx or "").strip().lstrip("#")
    if len(clean) == 3:
        clean = "".join(ch * 2 for ch in clean)
    if len(clean) < 6 or not re.fullmatch(r"[0-9A-Fa-f]{6,8}", clean):
        return (128, 128, 128)
    return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _chan(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _chan(r) + 0.7152 * _chan(g) + 0.0722 * _chan(b)


def _saturation(rgb: tuple[int, int, int]) -> float:
    hi, lo = max(rgb) / 255.0, min(rgb) / 255.0
    if hi == lo:
        return 0.0
    lum = (hi + lo) / 2.0
    denom = (1.0 - abs(2.0 * lum - 1.0)) or 1.0
    return min(1.0, (hi - lo) / denom)


def _contrast_ratio(hex_a: str | None, hex_b: str | None) -> float:
    if not hex_a or not hex_b:
        return 1.0
    lum_a = _relative_luminance(_hex_to_rgb(hex_a))
    lum_b = _relative_luminance(_hex_to_rgb(hex_b))
    bright, dark = (lum_a, lum_b) if lum_a >= lum_b else (lum_b, lum_a)
    return round((bright + 0.05) / (dark + 0.05), 2)


def _color_distance(hex_a: str, hex_b: str) -> float:
    ra, ga, ba = _hex_to_rgb(hex_a)
    rb, gb, bb = _hex_to_rgb(hex_b)
    return ((ra - rb) ** 2 + (ga - gb) ** 2 + (ba - bb) ** 2) ** 0.5


def classify_palette_roles(swatches: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    """Classify measured hex swatches into Saber 60-30-10 roles with soft_advisory_exit_0 guidance."""
    normalized: list[dict[str, Any]] = []
    for raw in swatches or ():
        if not isinstance(raw, Mapping):
            continue
        hx = str(raw.get("hex") or "").strip().upper()
        if not re.fullmatch(r"#[0-9A-F]{6}", hx):
            continue
        if "pct" in raw and isinstance(raw["pct"], (int, float)):
            pct = float(raw["pct"])
        elif "ratio" in raw and isinstance(raw["ratio"], (int, float)):
            pct = float(raw["ratio"]) * 100.0
        else:
            pct = 0.0
        normalized.append({"hex": hx, "pct": max(0.0, pct)})

    if not normalized:
        empty_role = {"hex": None, "pct": 0.0, "target_pct": 0.0, "swatches": []}
        return {
            "schema": "saber-palette-roles/v1", "target_ratio": "60:30:10", "measured_ratio": "0:0:0",
            "measured_percentages": {"canvas": 0.0, "structure": 0.0, "single_accent": 0.0},
            "palette_roles": {r: {**empty_role, "target_pct": PALETTE_TARGET_PCT[r]} for r in PALETTE_TARGET_PCT},
            "annotated_palette": [],
            "advisories": [{"code": "palette-unmeasured-or-empty", "tier": "soft_advisory_exit_0", "measured_ratio": "0:0:0",
                            "target_ratio": "60:30:10", "message": "No valid RGB/RGBA hex swatches measured; supply a readable screenshot for 60:30:10 role analysis."}],
        }

    total_pct = sum(item["pct"] for item in normalized)
    if total_pct <= 0.0:
        even = round(100.0 / len(normalized), 2)
        for item in normalized:
            item["pct"] = even
        total_pct = sum(item["pct"] for item in normalized)

    ranked = sorted(normalized, key=lambda s: (-s["pct"], s["hex"]))
    canvas_primary = ranked[0]

    accent_primary: dict[str, Any] | None = None
    structure_primary: dict[str, Any] | None = None
    remaining = ranked[1:]

    if len(remaining) == 1:
        only = remaining[0]
        sat = _saturation(_hex_to_rgb(only["hex"]))
        if only["pct"] <= 18.0 and (sat >= 0.28 or _contrast_ratio(canvas_primary["hex"], only["hex"]) >= 2.2):
            accent_primary = only
        else:
            structure_primary = only
    elif len(remaining) >= 2:
        def _accent_score(cand: dict[str, Any]) -> tuple[float, float]:
            sat = _saturation(_hex_to_rgb(cand["hex"]))
            contrast = _contrast_ratio(canvas_primary["hex"], cand["hex"])
            area_fit = max(0.0, 1.0 - abs(cand["pct"] - 10.0) / 25.0)
            score = sat * 3.0 + area_fit * 1.4 + min(contrast, 6.0) * 0.1
            return (round(score, 4), -cand["pct"])

        accent_candidates = [c for c in remaining if c is not remaining[0] or len(remaining) == 2]
        best_accent = max(accent_candidates, key=_accent_score)
        if _saturation(_hex_to_rgb(best_accent["hex"])) >= 0.18 or len(remaining) >= 2:
            accent_primary = best_accent
        leftover_for_structure = [c for c in remaining if c is not accent_primary]
        if leftover_for_structure:
            structure_primary = leftover_for_structure[0]

    buckets: dict[str, list[dict[str, Any]]] = {"canvas": [canvas_primary], "structure": [], "single_accent": []}
    if structure_primary is not None:
        buckets["structure"].append(structure_primary)
    if accent_primary is not None:
        buckets["single_accent"].append(accent_primary)

    assigned = {id(canvas_primary)}
    if structure_primary is not None:
        assigned.add(id(structure_primary))
    if accent_primary is not None:
        assigned.add(id(accent_primary))

    for extra in remaining:
        if id(extra) in assigned:
            continue
        anchors = [("canvas", canvas_primary["hex"])]
        if structure_primary is not None:
            anchors.append(("structure", structure_primary["hex"]))
        if accent_primary is not None:
            anchors.append(("single_accent", accent_primary["hex"]))
        nearest_role = min(anchors, key=lambda pair: _color_distance(extra["hex"], pair[1]))[0]
        buckets[nearest_role].append(extra)

    raw_sums = {role: sum(item["pct"] for item in items) for role, items in buckets.items()}
    norm_factor = (100.0 / total_pct) if total_pct > 0 else 1.0
    pcts = {role: round(raw_sums[role] * norm_factor, 1) for role in ("canvas", "structure", "single_accent")}
    rounded_ints = {role: int(round(pcts[role])) for role in ("canvas", "structure", "single_accent")}
    drift = 100 - sum(rounded_ints.values())
    if drift != 0 and sum(raw_sums.values()) > 0:
        largest_role = max(("canvas", "structure", "single_accent"), key=lambda r: pcts[r])
        rounded_ints[largest_role] += drift
    measured_ratio = f"{rounded_ints['canvas']}:{rounded_ints['structure']}:{rounded_ints['single_accent']}"

    annotated_palette: list[dict[str, Any]] = []
    role_by_hex: dict[str, str] = {}
    for role, items in buckets.items():
        for item in items:
            role_by_hex[item["hex"]] = role
    for item in swatches or ():
        if not isinstance(item, Mapping):
            continue
        hx = str(item.get("hex") or "").strip().upper()
        if not re.fullmatch(r"#[0-9A-F]{6}", hx):
            continue
        entry = dict(item)
        entry["hex"] = hx
        entry["role"] = role_by_hex.get(hx, "structure")
        if "pct" in entry and isinstance(entry["pct"], (int, float)):
            entry["ratio"] = round(float(entry["pct"]) / 100.0, 4)
        annotated_palette.append(entry)

    canvas_hex = buckets["canvas"][0]["hex"] if buckets["canvas"] else None
    structure_hex = buckets["structure"][0]["hex"] if buckets["structure"] else None
    accent_hex = buckets["single_accent"][0]["hex"] if buckets["single_accent"] else None
    accent_contrast = _contrast_ratio(canvas_hex, accent_hex) if accent_hex else 1.0

    advisories: list[dict[str, Any]] = []
    deviations = {r: round(pcts[r] - PALETTE_TARGET_PCT[r], 1) for r in PALETTE_TARGET_PCT}
    if abs(deviations["canvas"]) >= 10.0 or abs(deviations["structure"]) >= 10.0 or abs(deviations["single_accent"]) >= 5.0:
        advisories.append({"code": "palette-ratio-deviation", "tier": "soft_advisory_exit_0", "measured_ratio": measured_ratio,
                           "target_ratio": "60:30:10", "deviations_pct": deviations,
                           "message": f"Measured palette ratio {measured_ratio} deviates from Saber 60:30:10 baseline (canvas {pcts['canvas']}%, structure {pcts['structure']}%, single_accent {pcts['single_accent']}%)."})
    if accent_hex is None or pcts["single_accent"] < 2.0:
        advisories.append({"code": "palette-missing-single-accent", "tier": "soft_advisory_exit_0", "measured_ratio": measured_ratio,
                           "target_ratio": "60:30:10", "message": "Single accent covers <2% or is absent; reserve ~10% for one high-signal focal CTA/active token."})
    elif pcts["single_accent"] > 18.0:
        advisories.append({"code": "palette-excessive-accent-area", "tier": "soft_advisory_exit_0", "measured_ratio": measured_ratio,
                           "target_ratio": "60:30:10", "message": f"Single accent covers {pcts['single_accent']}% (>18%); quiet secondary chrome back into structure/canvas."})
    if accent_hex is not None and accent_contrast < 3.0:
        advisories.append({"code": "palette-low-accent-contrast", "tier": "soft_advisory_exit_0", "measured_ratio": measured_ratio,
                           "contrast_vs_canvas": accent_contrast, "message": f"Single accent {accent_hex} vs canvas {canvas_hex} contrast is {accent_contrast}:1 (<3.0:1 WCAG UI threshold)."})

    return {
        "schema": "saber-palette-roles/v1", "target_ratio": "60:30:10", "measured_ratio": measured_ratio,
        "measured_percentages": pcts,
        "palette_roles": {
            "canvas": {"hex": canvas_hex, "pct": pcts["canvas"], "target_pct": 60.0, "swatches": [s["hex"] for s in buckets["canvas"]]},
            "structure": {"hex": structure_hex, "pct": pcts["structure"], "target_pct": 30.0, "swatches": [s["hex"] for s in buckets["structure"]]},
            "single_accent": {"hex": accent_hex, "pct": pcts["single_accent"], "target_pct": 10.0, "contrast_vs_canvas": accent_contrast if accent_hex else None, "swatches": [s["hex"] for s in buckets["single_accent"]]},
        },
        "annotated_palette": annotated_palette, "advisories": advisories,
    }


def enrich_html_explore_variants(variants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach 2+1+1 Layer 1 Progressive Funnel slot metadata to v01..v04 variants."""
    for idx, variant in enumerate(variants):
        slot, role, label_zh, hook = LAYER1_QUOTA_SLOTS[idx] if idx < len(LAYER1_QUOTA_SLOTS) else (
            f"explore_{idx + 1}", "extra", f"扩展探索候选 #{idx + 1}", "ambient-paper-grain-plane"
        )
        variant.update(funnel_layer="layer1-html-explore", quota_slot=slot, quota_role=role, threejs_hook=hook)
        if not variant.get("summary"):
            variant["summary"] = (
                f"{variant['id']} · {label_zh}：围绕{variant.get('p0', '核心任务')}与"
                f"{variant.get('layout', '主布局')}构建单文件 HTML/CSS/Three.js 快速方向探索。"
            )
    return variants


def render_single_file_html_explore(
    base_html: str,
    *,
    tokens_css: str,
    screen_css: str,
    variant: Mapping[str, Any],
) -> str:
    """Inline tokens/screen CSS and mount a progressive Three.js/WebGL-ready canvas stage for single-file v01..v04 fast exploration."""
    hook = escape(str(variant.get("threejs_hook") or "ambient-stage"), quote=True)
    slot = escape(str(variant.get("quota_slot") or "reference"), quote=True)
    inline_stage_css = (
        ".layer1-stage-canvas{position:fixed;inset:0;width:100%;height:100%;pointer-events:none;z-index:0;opacity:.32}"
        ".preview>.mockup{position:relative;z-index:1}"
    )
    inlined = base_html.replace(
        '<link rel="stylesheet" href="tokens.css"><link rel="stylesheet" href="screen.css">',
        f"<style>{tokens_css}\n{screen_css}\n{inline_stage_css}</style>",
        1,
    )
    stage_canvas = (
        f'<canvas id="three-explore-stage" class="layer1-stage-canvas" '
        f'data-threejs-ready="true" data-funnel-layer="layer1-html-explore" '
        f'data-quota-slot="{slot}" data-threejs-hook="{hook}" aria-hidden="true"></canvas>'
    )
    inlined = inlined.replace('<body class="preview">', f'<body class="preview">{stage_canvas}', 1)
    three_boot = (
        "<script>(function(){const c=document.getElementById('three-explore-stage');"
        "if(!c||window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches)return;"
        "c.dataset.webglContext=typeof WebGLRenderingContext!=='undefined'?'available':'2d-fallback';"
        "window.__LAYER1_HTML_EXPLORE__={singleFile:true,threeJsReady:true,hook:c.dataset.threejsHook,slot:c.dataset.quotaSlot};"
        "})();</script></body>"
    )
    return inlined.replace("</body>", three_boot, 1)


class _SaberHelperParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        sys.stderr.write(
            f"saber_palette_scaffold.py error: {message}\n"
            "  Fix: run `python3 skills/design-studio/scripts/saber_palette_scaffold.py --self-check --json`.\n"
            "  References: skills/design-studio/references/toolchain-20-matrix.md · skills/design-studio/references/eval-cases.json\n"
        )
        raise SystemExit(2)


def main(argv: list[str] | None = None) -> int:
    ap = _SaberHelperParser(description="Saber 60-30-10 palette roles, ref_role, and Layer 1 html-explore helper.")
    ap.add_argument("--self-check", action="store_true", help="Run deterministic self-check")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    ap.parse_args(sys.argv[1:] if argv is None else argv)

    balanced = classify_palette_roles(
        [{"hex": "#FAF7F2", "pct": 60.0}, {"hex": "#242822", "pct": 30.0}, {"hex": "#C84B31", "pct": 10.0}]
    )
    skewed = classify_palette_roles(
        [{"hex": "#FAF7F2", "pct": 72.0}, {"hex": "#242822", "pct": 24.0}, {"hex": "#C84B31", "pct": 4.0}]
    )
    ok = (
        balanced["measured_ratio"] == "60:30:10"
        and not balanced["advisories"]
        and skewed["measured_ratio"] == "72:24:4"
        and any(a["tier"] == "soft_advisory_exit_0" for a in skewed["advisories"])
        and normalize_ref_role("composition") == "composition"
        and normalize_ref_role("surface_color") == "surface_color"
    )
    print(
        json.dumps(
            {
                "ok": ok,
                "module": "saber_palette_scaffold",
                "balanced_ratio": balanced["measured_ratio"],
                "skewed_advisory_tier": skewed["advisories"][0]["tier"] if skewed["advisories"] else None,
                "ref_roles": ["composition", "surface_color", "both"],
                "references": [
                    "skills/design-studio/references/toolchain-20-matrix.md",
                    "skills/design-studio/references/eval-cases.json",
                ],
            },
            ensure_ascii=False,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
