"""Saber Speak Design: 9-Row Recipe, 6-Dim Dual-Track Verification, 8-Symptom Menu & 3-Layer Funnel."""
from __future__ import annotations

import re
from typing import Any

SABER_NINE_ROW_RECIPE: dict[str, Any] = {
    "rows": ["WHAT", "STYLE", "LAYOUT", "TYPE", "COLOR", "SURFACE", "MOTION", "INTERACTION", "CONSTRAINTS"],
    "template": {
        "WHAT": "Single primary job & focal P0 hierarchy per viewport",
        "STYLE": "1 named style (no conflicting style mashups) + Ref A (composition/proportion) & Ref B (texture/color) with conflict pre-check",
        "LAYOUT": "Grid rhythm, platform-diverged navigation, and spatial breathing budget",
        "TYPE": "Headline / Body / Label hierarchy with zero truncation or AABB overlap (advisory: 1.25 scale, 50-75ch measure, 1.4-1.6 line-height)",
        "COLOR": "Canvas / Structure / Single Accent roles + WCAG AA >=4.5:1 body / >=3:1 large text (advisory: 60:30:10 ratio)",
        "SURFACE": "Solid task content vs functional-only Liquid Glass chrome and tactile elevation",
        "MOTION": "Pose/state change through movement + prefers-reduced-motion fallback; forbid full-screen mechanical linear easing (advisory: 150-200ms micro, 500-700ms reveal, 60-80ms stagger, <=2 signature motions)",
        "INTERACTION": "Direct Manipulation First on the object (keep unselected state quiet, avoid redundant bottom control bars) + Default/Active/Disabled discoverability + In-App Tunable Tokens (Expose -> Tune -> Save -> Lock in)",
        "CONSTRAINTS": "Preserve boundary list ('Protect what already works' — untouched geometry, size, padding, position, and behavior) + Negative DOM/View Assertions + Obsolete Test Manifest",
    },
    "ref_ab_conflict_check": {
        "ref_a": "Ref A governs composition, layout proportion, and spatial hierarchy",
        "ref_b": "Ref B governs surface texture, material warmth, and color palette",
        "rule": "When pairing Ref A + Ref B, explicitly pre-check and resolve structural vs surface conflicts so Ref B never overrides Ref A's layout geometry.",
    },
    "preserve_contract": "Protect what already works: local refinements MUST list untouched geometry, size, padding, position, and behavior in a Preserve boundary block.",
    "direct_manipulation_first": "Put interaction in the object (tap/drag/corner-handle directly on the canvas item; keep unselected state quiet; eliminate redundant detached bottom control bars).",
    "in_app_tunable_tokens": "Expose -> Tune -> Save -> Lock in: declare an In-App Tunable Tokens table (token, default, min..max, locked output) for dynamic/sensory native tasks.",
}


def build_three_layer_funnel(*, skip_layer2_native_demo: bool = False) -> dict[str, Any]:
    return {
        "skip_layer2_native_demo": bool(skip_layer2_native_demo),
        "active_path": "Layer 1 -> Layer 3 (Layer 2 bypassed via --skip-layer2-native-demo)" if skip_layer2_native_demo else "Layer 1 -> Layer 2 -> Layer 3",
        "layers": {
            "layer_1_html_fast_explore": {
                "stage": "Layer 1 · HTML Fast-Explore",
                "artifact": "v01..v04 single-file HTML/CSS/Three.js fast-exploration prototypes",
                "purpose": "Rapid visual, layout, and 2+1+1 direction exploration before native commitment",
            },
            "layer_2_ios_native_preview": {
                "stage": "Layer 2 · iOS Native PreviewHostKit + #Preview (DC-018)",
                "status": "bypassed" if skip_layer2_native_demo else "required",
                "bypass_flag": "--skip-layer2-native-demo",
                "purpose": "Single-viewport native 120Hz PreviewHostKit + #Preview verification for winning 1-2 candidates (bypassable when Layer 1 -> Layer 3 direct conversion quality is sufficient)",
            },
            "layer_3_production_and_in_app_tune": {
                "stage": "Layer 3 · Production Implementation + In-App Fine-Tuning Panel",
                "workflow": "Expose -> Tune -> Save -> Lock in",
                "purpose": "Direct product/shared-design-system implementation with live tunable spring/opacity/radius tokens locked back into source",
            },
        },
    }


def compact_saber_route_t3(t3: dict[str, Any]) -> None:
    """Compact Saber 9-Row Recipe and 3-Layer Funnel inside compact route payload."""
    t3["saber_nine_row_recipe"] = {
        "rows": SABER_NINE_ROW_RECIPE["rows"],
        "ref_ab_conflict_check": "Ref A (composition/proportion) + Ref B (texture/color) conflict pre-check",
        "preserve_contract": "Protect what already works (Preserve boundary list)",
        "direct_manipulation_first": "Put interaction in the object; keep unselected state quiet",
        "in_app_tunable_tokens": "Expose -> Tune -> Save -> Lock in",
    }
    f = t3.get("three_layer_prototype_funnel")
    if isinstance(f, dict):
        t3["three_layer_prototype_funnel"] = {
            "skip_layer2_native_demo": f.get("skip_layer2_native_demo", False),
            "active_path": f.get("active_path"),
            "layer_1": "HTML Fast-Explore (v01..v04)",
            "layer_2": "iOS Native PreviewHostKit + #Preview (DC-018) [--skip-layer2-native-demo]",
            "layer_3": "Production + In-App Fine-Tuning Panel (Expose -> Tune -> Save -> Lock in)",
        }


def _sym(
    sid: str,
    key: str,
    aliases: list[str],
    title: str,
    platforms: list[str],
    dimensions: list[str],
    containers: list[str],
    symptom: str,
    lever: str,
    fix_rule: str,
) -> dict[str, Any]:
    return {
        "id": sid, "symptom_key": key, "aliases": aliases, "title": title,
        "platforms": platforms, "dimensions": dimensions, "containers": containers,
        "symptom": symptom, "single_variable_lever": lever, "fix_rule": fix_rule,
        "reference_drawer": "skills/my-designer/references/breathing-and-clarity.md",
    }


SABER_SYMPTOM_MENU: list[dict[str, Any]] = [
    _sym(
        "SYMPTOM-GENERIC", "generic", ["generic", "ai slop", "template-like", "cookie-cutter"],
        "Saber 8-Symptom Menu · Generic (AI Template Feel)", ["desktop", "mobile", "web"],
        ["visual-style", "color-palette", "typography-copy"], ["NavigationStack", "NavigationSplitView", "WebViewport"],
        "Screen feels generic, template-like, or machine-generated because it lacks a concrete cross-domain reference or uses default saturated accents.",
        "STYLE + Ref A/B Cross-Domain Anchor",
        "Change one variable: bind STYLE to 1 named style + a physical/cross-domain Ref A (composition) and Ref B (surface/color) with conflict pre-check, and replace stock blue/purple with a measured 60:30:10 Canvas/Structure/Single Accent palette.",
    ),
    _sym(
        "SYMPTOM-CLUTTERED", "cluttered", ["cluttered", "crowded", "noisy", "busy", "overloaded"],
        "Saber 8-Symptom Menu · Cluttered (Competing Signals & Redundant Chrome)", ["desktop", "mobile", "web"],
        ["layout-navigation", "typography-copy", "component"], ["NavigationStack", "NavigationSplitView", "ScrollView", "WebViewport"],
        "Viewport feels cluttered or noisy due to multiple competing focal elements, repeated labels/borders, or detached bottom control bars.",
        "LAYOUT Whitespace & Direct Manipulation",
        "Change one variable: strip secondary borders/meta-labels to enforce 1 focal P0, keep unselected object states quiet, and move detached bottom toolbars into Direct Manipulation on the object.",
    ),
    _sym(
        "SYMPTOM-BORING", "boring", ["boring", "flat", "lifeless", "sterile", "monotone"],
        "Saber 8-Symptom Menu · Boring (Flat Hierarchy & Zero Pose Change)", ["desktop", "mobile", "web"],
        ["visual-style", "motion-interaction", "typography-copy"], ["NavigationStack", "NavigationSplitView", "WebViewport"],
        "Interface feels boring, flat, or lifeless because scale contrast is timid and transitions only fade opacity without spatial pose change.",
        "TYPE Scale Contrast or MOTION Pose Change",
        "Change one variable: increase Headline-to-Body scale contrast (>=1.25 ratio with dominant .monospacedDigit() focal readout) or add a single signature spring pose/state change (150-200ms micro / 500-700ms reveal) with prefers-reduced-motion fallback.",
    ),
    _sym(
        "SYMPTOM-CHEAP", "cheap", ["cheap", "plastic", "garish", "rainbow", "crude"],
        "Saber 8-Symptom Menu · Cheap (Rainbow Accents & Muddy Borders)", ["desktop", "mobile", "web"],
        ["color-palette", "glass-material", "visual-style"], ["NavigationStack", "NavigationSplitView", "WebViewport"],
        "UI looks cheap or plastic due to multiple competing saturated accent colors, heavy drop shadows, or glass applied to content cards.",
        "COLOR 60:30:10 Discipline & SURFACE Layering",
        "Change one variable: collapse multi-color accents into 1 Single Accent (~10%) over neutral Canvas (~60%) + Structure (~30%), restrict Liquid Glass strictly to functional chrome, and use subtle 1px inner hairline borders.",
    ),
    _sym(
        "SYMPTOM-TOO-SLOW", "too slow/floaty", ["too slow", "floaty", "too slow/floaty", "sluggish", "laggy", "slow motion"],
        "Saber 8-Symptom Menu · Too Slow / Floaty (Over-Damped or Long Duration)", ["desktop", "mobile", "web"],
        ["motion-interaction"], ["NavigationStack", "NavigationSplitView", "WebViewport"],
        "Interactions feel sluggish, floaty, or unresponsive because micro-interactions exceed 200ms or use mechanical linear/over-damped easing.",
        "MOTION Micro-Timing & Spring Response",
        "Change one variable: tighten micro-interaction timing to 150-200ms (reveal 500-700ms, stagger 60-80ms) with a crisp responsive spring, never full-screen linear easing, and tune live via In-App Tunable Tokens.",
    ),
    _sym(
        "SYMPTOM-CHAOTIC-MOTION", "chaotic motion", ["chaotic motion", "chaotic", "dizzying", "jittery", "bouncy", "over-animated"],
        "Saber 8-Symptom Menu · Chaotic Motion (>2 Signature Motions or Unclipped Jumps)", ["desktop", "mobile", "web"],
        ["motion-interaction", "layout-navigation"], ["NavigationStack", "NavigationSplitView", "ScrollView", "WebViewport"],
        "Screen motion feels chaotic or dizzying because >2 independent signature animations fire simultaneously or reveals shift persistent headers.",
        "MOTION Signature Cap (<=2) & Clipped Reveal",
        "Change one variable: cap signature motions at <=2 per screen, stagger list entrances by 60-80ms, keep persistent header pills fixed (DC-016), and provide a prefers-reduced-motion crossfade fallback.",
    ),
    _sym(
        "SYMPTOM-HARD-TO-READ", "hard to read", ["hard to read", "illegible", "low contrast", "cramped text", "wall of text"],
        "Saber 8-Symptom Menu · Hard to Read (Contrast, Measure, or Line-Height Drift)", ["desktop", "mobile", "web"],
        ["typography-copy", "color-palette"], ["NavigationStack", "NavigationSplitView", "ScrollView", "WebViewport"],
        "Copy or data is hard to read due to low text contrast (<4.5:1), wide/narrow line measure outside 50-75ch, or tight line-height outside 1.4-1.6.",
        "TYPE Hierarchy/Measure & WCAG AA Contrast",
        "Change one variable: enforce WCAG AA contrast (>=4.5:1 body, >=3:1 large text), lock Headline/Body/Label hierarchy at ~1.25 scale, constrain body measure to 50-75ch, and set line-height to 1.4-1.6.",
    ),
    _sym(
        "SYMPTOM-BAD-ON-PHONE", "bad on phone", ["bad on phone", "mobile broken", "cramped mobile", "thumb reach", "small tap targets"],
        "Saber 8-Symptom Menu · Bad on Phone (Desktop Chrome Cloned to Mobile or <44pt Targets)", ["mobile", "web"],
        ["layout-navigation", "component", "motion-interaction"], ["NavigationStack", "TabView", "ScrollView", "WebViewport"],
        "Layout feels cramped or broken on phone because multi-column desktop rails overflow 393pt width, tap targets are <44x44pt, or hover-only controls are used.",
        "LAYOUT Mobile Navigation & >=44pt Direct Touch Targets",
        "Change one variable: collapse multi-column rails to single-column NavigationStack/BottomDock, enforce >=44x44pt hit targets via internal label padding (DC-017), and replace hover/detached bars with Direct Manipulation.",
    ),
]


def lookup_saber_symptoms(keyword: str) -> list[dict[str, Any]]:
    q = (keyword or "").strip().casefold()
    if not q:
        return []
    q_norm = re.sub(r"[-_/]+", " ", q)
    matched: list[dict[str, Any]] = []
    for entry in SABER_SYMPTOM_MENU:
        aliases = [a.casefold() for a in entry.get("aliases", [])]
        if q in aliases or q_norm in aliases or any(q_norm in a or a in q_norm for a in aliases):
            matched.append(dict(entry))
            continue
        haystack = " ".join(
            str(entry.get(k, ""))
            for k in ("id", "symptom_key", "title", "symptom", "single_variable_lever", "fix_rule")
        ).casefold()
        if q in haystack or q_norm in haystack:
            matched.append(dict(entry))
    return matched


STYLE_MASHUP_RE = re.compile(
    r"(?i)\bbrutalis(?:t|m)\s*(?:\+|/|&|,|\band\b|\bwith\b)\s*glassmorph(?:ic|ism)\s*(?:\+|/|&|,|\band\b|\bwith\b)\s*y2k\b"
    r"|\bglassmorph(?:ic|ism)\s*(?:\+|/|&|,|\band\b|\bwith\b)\s*brutalis(?:t|m)\s*(?:\+|/|&|,|\band\b|\bwith\b)\s*y2k\b"
)
NEGATION_PREFIX_RE = re.compile(
    r"(?i)(?:\b(?:no|never|forbid(?:den|s)?|prohibit(?:ed|s)?|ban(?:ned|s)?|avoid|without|do\s+not|must\s+not|reject)\b|严禁|禁止|避免|不要|不得)"
)
LINEAR_FULLSCREEN_RE = re.compile(
    r"(?i)\b(?:full[- ]?screen|page[- ]?transition|viewport|screen[- ]?wide|global)\b[^\n.;]{0,60}?\bmechanical\s+linear\b"
    r"|\b(?:full[- ]?screen|page[- ]?transition|viewport|screen[- ]?wide)\b[^\n.;]{0,60}?\blinear\s+easing\b"
    r"|\blinear\s+easing\b[^\n.;]{0,60}?\b(?:full[- ]?screen|page[- ]?transition|viewport)\b"
    r"|\.animation\s*\(\s*\.linear\b[^\n]{0,60}?\b(?:fullScreen|page|viewport)\b"
)
SABER_OPT_IN_RE = re.compile(
    r"(?im)(?:^#{1,6}\s*[^\n]*(?:9-Row|Nine-Row|Speak\s+Design|Saber\s+Recipe)[^\n]*$"
    r"|^\s*(?:[-*]\s*)?\*\*WHAT\*\*\s*[:：]|^\s*WHAT\s*[:：][^\n]+\n[^\n]*\bSTYLE\s*[:：])"
)


def _has_unnegated_match(text: str, pattern: re.Pattern[str]) -> str | None:
    for raw_line in text.splitlines():
        if "design-contract-allow" in raw_line:
            continue
        m = pattern.search(raw_line)
        if m:
            prefix = raw_line[: m.start()]
            if not NEGATION_PREFIX_RE.search(prefix):
                return raw_line.strip()[:200]
    return None


def audit_saber_dual_track(
    content: str,
    source: str = "<spec>",
    *,
    strict_saber: bool = False,
    skip_layer2_native_demo: bool = False,
) -> dict[str, Any]:
    """Evaluate 6-Dimension Dual-Track Verification (Hard Structural Gate vs Soft Ratio Advisory)."""
    opt_in = bool(strict_saber or SABER_OPT_IN_RE.search(content))
    hard_violations: list[dict[str, Any]] = []
    soft_advisories: list[dict[str, Any]] = []

    # Redline 1 (Always active): Conflicting style mashup (e.g. Brutalist + Glassmorphic + Y2K)
    mashup_line = _has_unnegated_match(content, STYLE_MASHUP_RE)
    if mashup_line:
        hard_violations.append({
            "dimension": "style_and_ref",
            "code": "SABER_HARD_STYLE_MASHUP_CONFLICT",
            "tier": "hard_structural_gate",
            "file": source,
            "message": f"Style & Ref hard gate: forbid conflicting style mashups ('Brutalist + Glassmorphic + Y2K'); declare exactly 1 named style. Match: {mashup_line}",
            "reference_drawer": "skills/my-designer/references/design-flow-architecture.md",
        })

    # Redline 2 (Always active): Full-screen mechanical linear easing
    linear_line = _has_unnegated_match(content, LINEAR_FULLSCREEN_RE)
    if linear_line:
        hard_violations.append({
            "dimension": "motion",
            "code": "SABER_HARD_FULLSCREEN_LINEAR_EASING",
            "tier": "hard_structural_gate",
            "file": source,
            "message": f"Motion hard gate: forbid full-screen mechanical linear easing; declare spring/pose state change and prefers-reduced-motion fallback. Match: {linear_line}",
            "reference_drawer": "skills/my-designer/references/interaction-layering.md",
        })

    # Check the 6 Hard Structural Contracts when strict_saber or Saber 9-Row opt-in is active
    has_color_roles = bool(
        re.search(r"(?i)\bcanvas\b", content)
        and re.search(r"(?i)\bstructure\b", content)
        and re.search(r"(?i)\b(?:single\s+accent|accent)\b", content)
    )
    has_wcag = bool(
        re.search(r"(?i)\bwcag(?:\s*aa)?\b", content)
        or (re.search(r"4\.5\s*:\s*1", content) and re.search(r"3(?:\.0)?\s*:\s*1", content))
    )
    has_named_style = bool(re.search(r"(?i)(?:\bstyle\s*[:：-]\s*\S+|\bnamed\s+style\b|\bstyle\s+direction\b)", content))
    has_ref = bool(re.search(r"(?i)(?:\bref(?:erence)?\s*[ab12]?\s*[:：-]|\bconcrete\s+reference\b|\bref\s+a\b)", content))
    has_both_ref_ab = bool(re.search(r"(?i)\bref\s*a\b", content) and re.search(r"(?i)\bref\s*b\b", content))
    has_ref_conflict_check = bool(
        re.search(r"(?i)(?:conflict\s*(?:pre-?check|check|resolution|free)|no\s+conflict|composition\s+vs\s+(?:texture|surface|color)|冲突(?:预检|检查))", content)
    )
    has_type_hierarchy = bool(
        re.search(r"(?i)\bheadline\b", content)
        and re.search(r"(?i)\bbody\b", content)
        and re.search(r"(?i)\blabel\b", content)
    )
    has_no_truncation = bool(
        re.search(r"(?i)(?:zero\s+truncation|no\s+truncation|zero\s+(?:numeric/cjk\s+)?truncation|aabb|no\s+overlap|零截断|无截断)", content)
    )
    has_reduced_motion = bool(re.search(r"(?i)(?:prefers-reduced-motion|reduced[- ]motion|reduce\s+motion|减弱动态)", content))
    has_pose_change = bool(re.search(r"(?i)(?:pose|state\s+change|spring|choreograph|姿态|状态位移)", content))
    is_local_refinement = bool(re.search(r"(?i)(?:local\s+refinement|local\s+edit|refine\s+only|targeted\s+refinement|局部精修|局部修改)", content))
    has_preserve = bool(re.search(r"(?i)(?:\bpreserve\s*[:：-]|\bpreserve\s+boundary\b|##\s*preserve\b|protect\s+what\s+already\s+works)", content))
    has_discoverability_states = bool(
        re.search(r"(?i)\bdefault\b", content)
        and re.search(r"(?i)\bactive\b", content)
        and re.search(r"(?i)\bdisabled\b", content)
    )
    is_dynamic_native = not bool(re.search(r"(?i)\bplatform\s*[:：]\s*web\b", content)) or bool(
        re.search(r"(?i)(?:dynamic|sensory|native|ios|macos|swiftui)", content)
    )
    has_tunable_tokens = bool(
        re.search(r"(?i)(?:in-app\s+(?:tunable|fine-tuning)\s+tokens?|tunable\s+tokens?|expose\s*(?:->|→)\s*tune\s*(?:->|→)\s*save\s*(?:->|→)\s*lock\s+in)", content)
    )

    if opt_in:
        if not (has_color_roles and has_wcag):
            hard_violations.append({
                "dimension": "color",
                "code": "SABER_HARD_COLOR_ROLES_OR_WCAG_MISSING",
                "tier": "hard_structural_gate",
                "file": source,
                "message": "Color hard gate: must declare Canvas / Structure / Single Accent roles and WCAG AA contrast (>=4.5:1 body, >=3:1 large text).",
                "reference_drawer": "skills/my-designer/references/appearance-ledger.md",
            })
        if not (has_named_style and has_ref) or (has_both_ref_ab and not has_ref_conflict_check):
            hard_violations.append({
                "dimension": "style_and_ref",
                "code": "SABER_HARD_STYLE_OR_REF_CONFLICT_CHECK_MISSING",
                "tier": "hard_structural_gate",
                "file": source,
                "message": "Style & Ref hard gate: must specify 1 named style + >=1 concrete reference, and include a Ref A + Ref B conflict check when both are present.",
                "reference_drawer": "skills/my-designer/references/design-flow-architecture.md",
            })
        if not (has_type_hierarchy and has_no_truncation):
            hard_violations.append({
                "dimension": "typography",
                "code": "SABER_HARD_TYPOGRAPHY_HIERARCHY_MISSING",
                "tier": "hard_structural_gate",
                "file": source,
                "message": "Typography hard gate: must declare Headline / Body / Label hierarchy and zero truncation/AABB overlap.",
                "reference_drawer": "skills/my-designer/references/breathing-and-clarity.md",
            })
        if not (has_reduced_motion and has_pose_change):
            hard_violations.append({
                "dimension": "motion",
                "code": "SABER_HARD_MOTION_CONTRACT_MISSING",
                "tier": "hard_structural_gate",
                "file": source,
                "message": "Motion hard gate: must declare pose/state change and prefers-reduced-motion fallback.",
                "reference_drawer": "skills/my-designer/references/interaction-layering.md",
            })
        if not has_discoverability_states or (is_local_refinement and not has_preserve) or not has_preserve:
            hard_violations.append({
                "dimension": "interaction_and_refine",
                "code": "SABER_HARD_PRESERVE_OR_DISCOVERABILITY_MISSING",
                "tier": "hard_structural_gate",
                "file": source,
                "message": "Interaction & Refine hard gate: must include a Preserve boundary list and declare Default/Active/Disabled discoverability states.",
                "reference_drawer": "skills/my-designer/references/interaction-layering.md",
            })
        if is_dynamic_native and not has_tunable_tokens:
            hard_violations.append({
                "dimension": "in_app_tune",
                "code": "SABER_HARD_IN_APP_TUNABLE_TOKENS_MISSING",
                "tier": "hard_structural_gate",
                "file": source,
                "message": "In-App Tune hard gate: dynamic/sensory native tasks must declare an In-App Tunable Tokens table (Expose -> Tune -> Save -> Lock in).",
                "reference_drawer": "skills/my-designer/references/interaction-layering.md",
            })

    # Soft Advisories (Always non-blocking: tier = soft_advisory_exit_0)
    # 1. Color ratio deviating from 60:30:10
    for ratio_match in re.finditer(r"\b(\d{1,2})\s*:\s*(\d{1,2})\s*:\s*(\d{1,2})\b", content):
        r1, r2, r3 = int(ratio_match.group(1)), int(ratio_match.group(2)), int(ratio_match.group(3))
        if (r1 + r2 + r3 == 100) and (r1, r2, r3) != (60, 30, 10):
            soft_advisories.append({
                "dimension": "color",
                "code": "SABER_SOFT_COLOR_RATIO_DEVIATION",
                "tier": "soft_advisory_exit_0",
                "file": source,
                "message": f"Color ratio {r1}:{r2}:{r3} deviates from recommended 60:30:10 (Canvas:Structure:Single Accent).",
            })
            break
    if re.search(r"(?i)\brainbow\s+multi[- ]domain\s+accents?\b", content):
        soft_advisories.append({
            "dimension": "color",
            "code": "SABER_SOFT_COLOR_RATIO_DEVIATION",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": "Color advisory: avoid rainbow multi-domain accents; prefer a single ~10% focal accent.",
        })

    # 2. Reference is a direct competitor app rather than a physical/cross-domain artifact
    if re.search(r"(?i)\b(?:direct\s+competitor\s+app|competitor\s+app\s+clone|same[- ]category\s+competitor\s+app)\b", content):
        soft_advisories.append({
            "dimension": "style_and_ref",
            "code": "SABER_SOFT_COMPETITOR_APP_REFERENCE",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": "Style & Ref advisory: reference cites a direct competitor app; prefer physical/cross-domain artifacts (book covers, Braun/Dieter Rams hardware, museum catalogues, zines).",
        })

    # 3. Type scale deviating from 1.25, measure outside 50-75ch, or line-height outside 1.4-1.6
    type_dev: list[str] = []
    for scale_m in re.finditer(r"(?i)\btype\s+scale\s*[:=]?\s*(\d+\.\d+)\b", content):
        val = float(scale_m.group(1))
        if abs(val - 1.25) > 0.01:
            type_dev.append(f"type scale {val} != 1.25")
    for ch_m in re.finditer(r"\b(\d{2,3})\s*ch\b", content):
        ch_val = int(ch_m.group(1))
        if ch_val < 50 or ch_val > 75:
            type_dev.append(f"measure {ch_val}ch outside 50-75ch")
    for lh_m in re.finditer(r"(?i)\bline[- ]height\s*[:=]?\s*(\d+\.\d+)\b", content):
        lh_val = float(lh_m.group(1))
        if lh_val < 1.4 or lh_val > 1.6:
            type_dev.append(f"line-height {lh_val} outside 1.4-1.6")
    if type_dev:
        soft_advisories.append({
            "dimension": "typography",
            "code": "SABER_SOFT_TYPOGRAPHY_RATIO_DEVIATION",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": "Typography advisory: " + "; ".join(type_dev) + " (recommended: 1.25 scale, 50-75ch measure, 1.4-1.6 line-height).",
        })

    # 4. Motion timing deviating from 150-200ms (micro), 500-700ms (reveal), 60-80ms (stagger), or >2 signature motions
    motion_dev: list[str] = []
    for micro_m in re.finditer(r"(?i)\bmicro(?:-interaction)?\s*(?:timing|duration)?\s*[:=]?\s*(\d{2,4})\s*ms\b", content):
        ms = int(micro_m.group(1))
        if ms < 150 or ms > 200:
            motion_dev.append(f"micro timing {ms}ms outside 150-200ms")
    for rev_m in re.finditer(r"(?i)\breveal\s*(?:timing|duration)?\s*[:=]?\s*(\d{2,4})\s*ms\b", content):
        ms = int(rev_m.group(1))
        if ms < 500 or ms > 700:
            motion_dev.append(f"reveal timing {ms}ms outside 500-700ms")
    for stag_m in re.finditer(r"(?i)\bstagger\s*(?:timing|delay)?\s*[:=]?\s*(\d{1,4})\s*ms\b", content):
        ms = int(stag_m.group(1))
        if ms < 60 or ms > 80:
            motion_dev.append(f"stagger timing {ms}ms outside 60-80ms")
    for sig_m in re.finditer(r"(?i)\b([3-9]|\d{2,})\s+signature\s+motions?\b", content):
        motion_dev.append(f"{sig_m.group(1)} signature motions (>2 per screen)")
    if motion_dev:
        soft_advisories.append({
            "dimension": "motion",
            "code": "SABER_SOFT_MOTION_TIMING_DEVIATION",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": "Motion advisory: " + "; ".join(motion_dev) + " (recommended: 150-200ms micro, 500-700ms reveal, 60-80ms stagger, <=2 signature motions).",
        })

    # 5. Detached control bars where Direct Manipulation on the object is feasible
    detached_line = _has_unnegated_match(
        content,
        re.compile(r"(?i)\b(?:detached\s+(?:bottom\s+)?control\s+bar|redundant\s+bottom\s+(?:control\s+|tool)?bar|floating\s+inspector\s+slider\s+bar)\b"),
    )
    if detached_line:
        soft_advisories.append({
            "dimension": "interaction_and_refine",
            "code": "SABER_SOFT_DETACHED_CONTROL_BAR",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": "Interaction advisory: detached control bar proposed where Direct Manipulation on the object (tap/drag/corner-handle) keeps unselected state quiet.",
        })

    # 6. Initial default token values outside Speak Design recommended ranges
    if re.search(r"(?i)\b(?:outside\s+speak\s+design\s+recommended\s+range|token\s+default\s+outside\s+recommended|damping\s*[:=]\s*0\.[1-4]\d?\b|stiffness\s*[:=]\s*(?:[1-4]\d|[89]\d{2})\b)", content):
        soft_advisories.append({
            "dimension": "in_app_tune",
            "code": "SABER_SOFT_TOKEN_DEFAULT_RANGE_DEVIATION",
            "tier": "soft_advisory_exit_0",
            "file": source,
            "message": "In-App Tune advisory: initial default token values deviate from Speak Design recommended ranges (soft_advisory_exit_0).",
        })

    return {
        "saber_mode_active": opt_in,
        "gate_tier": "hard_structural_gate" if hard_violations else "soft_advisory_exit_0",
        "hard_violations": hard_violations,
        "soft_advisories": soft_advisories,
        "three_layer_funnel": build_three_layer_funnel(skip_layer2_native_demo=skip_layer2_native_demo),
    }


def build_audit_spec_saber_summary(
    specs: list[tuple[str, str]],
    *,
    saber_gates: bool = False,
    skip_layer2_native_demo: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """Aggregate Saber dual-track results across one or more spec files for command_audit_spec."""
    saber_hard: list[dict[str, Any]] = []
    saber_soft: list[dict[str, Any]] = []
    saber_mode = bool(saber_gates)
    extra_drawers: list[str] = []
    for source_path, text in specs:
        rep = audit_saber_dual_track(text, source_path, strict_saber=saber_mode, skip_layer2_native_demo=skip_layer2_native_demo)
        saber_mode = saber_mode or bool(rep["saber_mode_active"])
        saber_hard.extend(rep["hard_violations"])
        saber_soft.extend(rep["soft_advisories"])
        for hv in rep["hard_violations"]:
            rd = hv.get("reference_drawer")
            if rd and rd not in extra_drawers:
                extra_drawers.append(rd)
    summary = {
        "saber_mode_active": saber_mode,
        "gate_tier": "hard_structural_gate" if saber_hard else "soft_advisory_exit_0",
        "hard_violations": saber_hard,
        "soft_advisories": saber_soft,
        "skip_layer2_native_demo": bool(skip_layer2_native_demo),
        "three_layer_funnel": build_three_layer_funnel(skip_layer2_native_demo=skip_layer2_native_demo),
    }
    return summary, saber_hard, extra_drawers
