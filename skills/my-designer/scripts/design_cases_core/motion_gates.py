"""Apple HIG Motion, Emil Choreography, Modality Hover-Pollution, and SWR Spec Gates."""
from __future__ import annotations

import re
from typing import Any

from .semiotics_gates import SPEC_SCROLL_PROMPT_NEGATION_RE, _balanced_brace_end_local

_MOTION_PROPOSAL_LINE_RE = re.compile(
    r"(?:\b(?:animate|animation|spring|keyframe|choreograph\w*|stagger|oscillat\w*|pulse|breathing\s+(?:badge|prompt|indicator)|looping\s+(?:animation|motion|indicator))\b"
    r"|(?:\.spring\s*\(|cubic-bezier\s*\(|translate[XY]?\s*\(|scale\s*\(\s*0(?:\.\d+)?\s*\))"
    r"|(?:入场动效|退场动效|离场动效|弹窗动效|抽屉动效|弹簧动效|循环动效|呼吸灯|呼吸动效))",
    re.IGNORECASE,
)
_MOTION_COLUMNS_OK_RE = re.compile(
    r"(?:(?:目的|\bpurpose\b)[\s\S]{0,240}?(?:可取消(?:性)?|\bcancell?able\b|\binterruptible\b)[\s\S]{0,240}?(?:替代表现|Reduce\s*Motion))"
    r"|(?:(?:可取消(?:性)?|\bcancell?able\b|\binterruptible\b)[\s\S]{0,240}?(?:目的|\bpurpose\b)[\s\S]{0,240}?(?:替代表现|Reduce\s*Motion))",
    re.IGNORECASE,
)
_LOOP_PROPOSAL_LINE_RE = re.compile(
    r"(?:\b(?:looping\s+(?:animation|motion|indicator|badge)|continuous\s+oscillat\w*|repeatForever|breathing\s+(?:badge|prompt|pulse|animation))\b"
    r"|(?:循环动效|持续振荡|呼吸动效|呼吸提示|呼吸灯))",
    re.IGNORECASE,
)
_LOOP_TUPLE_OK_RE = re.compile(
    r"(?:(?=[\s\S]*(?:频率|\bfrequency\b))(?=[\s\S]*(?:幅度|\bamplitude\b))(?=[\s\S]*(?:持续时间|时长|\bduration\b))(?=[\s\S]*(?:关闭(?:方式)?|停止|\bstop\b|\bdismiss\b)))",
    re.IGNORECASE,
)
_VESTIBULAR_PROPOSAL_RE = re.compile(
    r"(?:\b0\.2\s*hz\b|(?:4|4\.5|5|5\.5|6)\s*(?:s|sec|秒)\s*(?:oscillat\w*|cycle|loop|pulse|呼吸|振荡|往复))",
    re.IGNORECASE,
)
_BALLOON_OR_SLOW_MOTION_SPEC_RE = re.compile(
    r"(?:\bscale(?:Effect)?\s*\(\s*(?:0(?:\.[0-8]\d*)?)\s*\)"
    r"|\btranslate[XY]?\s*\(\s*-?(?:[4-9]\d|\d{3,})\s*(?:px|pt)?\s*\)"
    r"|\b(?:exit|dismiss|close|离场|退场|关闭)[^\n.;。；]{0,32}?(?:3[1-9]\d|[4-9]\d{2}|\d{4,})\s*ms\b"
    r"|\b(?:tab|sidebar|shortcut|command\s+palette|context\s+menu|切\s*tab|侧边栏|快捷键)[^\n.;。；]{0,36}?(?:2[5-9]\d|[3-9]\d{2})\s*ms\b"
    r"|\bdelay\s*\(\s*(?:Double\s*\(\s*)?[ij]\s*\)?\s*\*\s*0\.[1-9])",
    re.IGNORECASE,
)
_SWR_WIPING_SPEC_RE = re.compile(
    r"(?:(?:refresh|pull-to-refresh|reload|下拉刷新|静默刷新|后台刷新)[^\n.;。；]{0,48}?(?:clear|wipe|reset|empty\s+out|清空|置空)[^\n.;。；]{0,36}?(?:spinner|loading|菊花|空白|暂无数据)"
    r"|(?:clear|wipe|清空)[^\n.;。；]{0,32}?(?:cached|existing|当前|旧)(?:数据|\s+items|\s+data)[^\n.;。；]{0,36}?(?:refresh|reload|刷新))",
    re.IGNORECASE,
)
_CSS_UNBOUNDED_HOVER_BLOCK_RE = re.compile(
    r"([^{}@\n]+:hover[^{}@]*)\{([^{}]*)\}",
    re.IGNORECASE,
)
_CSS_MEDIA_HOVER_GUARD_RE = re.compile(
    r"@media[^{]*\(\s*hover\s*:\s*hover\s*\)[^{]*\{",
    re.IGNORECASE,
)
_WEB_CHOREO_SLOP_RE = re.compile(
    r"(?:\bscale\s*\(\s*0(?:\.[0-8]\d*)?\s*\)"
    r"|\btranslate[XY3d]*\s*\([^)]*?(?<!\d)-?(?:[4-9]\d|\d{3,})(?:px|pt)\b"
    r"|\b(?:exit|leave|close|dismiss)[-\w]*\s*\{[^{}]*?\btransition(?:-duration)?\s*:[^;{}]*?\b(?:0\.[3-9]\d*|[1-9](?:\.\d+)?)s\b"
    r"|\b(?:exit|leave|close|dismiss)[-\w]*\s*\{[^{}]*?\btransition(?:-duration)?\s*:[^;{}]*?\b(?:3[1-9]\d|[4-9]\d{2}|\d{4,})ms\b)",
    re.IGNORECASE,
)


def detect_motion_and_false_friend_spec_gaps(content: str, source: str, build_guidance_fn, spec_gap_warning_fn) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    scoped_motion_na = bool(re.search(r"(?im)^\s*(?:[-*]\s*)?(?:Motion|Animation|动效)\s*[:：-]\s*N/?A\b", content))
    active_lines = [
        ln for ln in content.splitlines()
        if "design-contract-allow" not in ln and not SPEC_SCROLL_PROMPT_NEGATION_RE.search(ln)
    ]
    if not scoped_motion_na:
        proposes_motion = any(_MOTION_PROPOSAL_LINE_RE.search(ln) for ln in active_lines)
        if proposes_motion and not _MOTION_COLUMNS_OK_RE.search(content):
            _, g = build_guidance_fn(["interaction"])
            warnings.append(spec_gap_warning_fn(
                "SPEC_GAP_MOTION_CONTRACT_COLUMNS", "motion_contract", source,
                "handoff specifies motion/springs/choreography without the mandatory 3-column motion spec ('目的 / 可取消性 / Reduce Motion 替代表现')",
                guidance=g,
            ))
        proposes_loop = any(_LOOP_PROPOSAL_LINE_RE.search(ln) for ln in active_lines)
        vestibular_bad = any(_VESTIBULAR_PROPOSAL_RE.search(ln) for ln in active_lines)
        if vestibular_bad or (proposes_loop and not _LOOP_TUPLE_OK_RE.search(content)):
            _, g = build_guidance_fn(["interaction"])
            warnings.append(spec_gap_warning_fn(
                "SPEC_GAP_LOOP_OR_VESTIBULAR_HAZARD", "motion_contract", source,
                "looping/oscillating motion must declare 4-tuple [频率, 幅度, 持续时间, 关闭方式] and avoid ~0.2 Hz (4–6s) vestibular oscillation or peripheral motion",
                guidance=g,
            ))
        if any(_BALLOON_OR_SLOW_MOTION_SPEC_RE.search(ln) for ln in active_lines):
            _, g = build_guidance_fn(["interaction"])
            warnings.append(spec_gap_warning_fn(
                "SPEC_GAP_HIGH_FREQ_OR_BALLOON_MOTION", "motion_choreography", source,
                "handoff violates Emil choreography budget (>20/day = 0ms, drawer 180–220ms/<300ms, scale floor 0.95–0.97 banning scale(0..0.89), exit = 70%–80% enter, translate 4–8px banning >=40px)",
                guidance=g,
            ))
    if any(_SWR_WIPING_SPEC_RE.search(ln) for ln in active_lines):
        _, g = build_guidance_fn(["modernization", "breathing"])
        warnings.append(spec_gap_warning_fn(
            "SPEC_GAP_SWR_SPINNER_WIPE", "state_matrix", source,
            "handoff wipes cached content during refresh; enforce 4-state separation (Loading != Empty != Error != Stale-While-Revalidate) keeping cached data visible",
            guidance=g,
        ))
    return warnings


def audit_web_motion_and_hover_gates(text: str, lines: list[str], path: str, ref_interaction: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    guarded_spans: list[tuple[int, int]] = []
    for media in _CSS_MEDIA_HOVER_GUARD_RE.finditer(text):
        brace_open = text.rfind("{", media.start(), media.end())
        if brace_open >= 0:
            guarded_spans.append((brace_open, _balanced_brace_end_local(text, brace_open)))
    for hover in _CSS_UNBOUNDED_HOVER_BLOCK_RE.finditer(text):
        if any(s <= hover.start() and hover.end() <= e for s, e in guarded_spans):
            continue
        body = hover.group(2)
        if not re.search(r"\b(?:transform|transition|translate|scale|opacity\s*:\s*1|visibility\s*:\s*visible|display\s*:\s*(?!none))\b", body, re.I):
            continue
        line = text.count("\n", 0, hover.start()) + 1
        if "design-contract-allow" in (lines[line - 1] if line <= len(lines) else ""):
            continue
        findings.append({
            "case_id": "DC-022",
            "title": "Unguarded Pointer :hover Motion or Affordance Polluting Touch Surfaces (UI_HOVER_POLLUTES_TOUCH)",
            "file": path,
            "line": line,
            "match": hover.group(0).replace("\n", " ")[:240],
            "reference_drawer": ref_interaction,
            "fix_rule": "Split Touch / Keyboard / Pointer modalities: wrap pointer-only CSS :hover transforms/reveals in @media (hover: hover) and (pointer: fine) and expose primary actions without hover.",
        })
    for slop in _WEB_CHOREO_SLOP_RE.finditer(text):
        line = text.count("\n", 0, slop.start()) + 1
        if "design-contract-allow" in (lines[line - 1] if line <= len(lines) else ""):
            continue
        findings.append({
            "case_id": "UI_MOTION_CHOREOGRAPHY_SLOP",
            "title": "Balloon Scale (<0.90), Dramatic >=40px Fly-In, or >=300ms Exit Transition Slop",
            "file": path,
            "line": line,
            "match": slop.group(0).replace("\n", " ")[:240],
            "reference_drawer": ref_interaction,
            "fix_rule": "Use Emil choreography bounds: 0.95–0.97 scale floor (0.96 -> 1.0), 4–8px translate + 2–4px blur, Exit = 70%–80% Enter (<300ms), and cubic-bezier(0.22, 1, 0.36, 1).",
        })
    return findings
