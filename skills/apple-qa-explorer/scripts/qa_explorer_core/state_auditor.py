"""Deterministic QA-001 through QA-005 runtime-state, console-log veto, and agentic protocol auditing."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
import re
from typing import Any

from .rules_and_types import (
    FORMAT_SPECIFIER_RE, IGNORED_TEXT_KEYS, NAN_OR_RAW_VALUE_RE, RAW_L10N_KEY_RE,
    TERMINAL_GOAL_STATES, as_float, as_int, compact_token_variants, finding, iter_text_leaves,
)

AGENTIC_8_ACTIONS = frozenset({
    "capture_screen",
    "tap_element",
    "fill_field",
    "swipe",
    "assert_visible",
    "assert_not_visible",
    "record_soft_assertion",
    "complete_step",
})
COMPRESSED_AX_NODE_RE = re.compile(r"@e\d+\s+\[[A-Za-z0-9_.-]+\]\s+'[^']*'")
LOG_CONSTRAINT_VETO_RE = re.compile(
    r"(?:UIViewAlertForUnsatisfiableConstraints|Unable to simultaneously satisfy constraints|Layout Constraint Violation)",
    re.IGNORECASE,
)
LOG_EXCEPTION_VETO_RE = re.compile(
    r"(?:Terminating app due to uncaught exception|Uncaught exception|Fatal error:|fatalError\()",
    re.IGNORECASE,
)
LOG_MISSING_ASSET_VETO_RE = re.compile(
    r"(?:CUICatalog:\s*Invalid asset name|No image named|No symbol named|missing asset)",
    re.IGNORECASE,
)


def _iter_log_lines(value: Any) -> list[str]:
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        lines: list[str] = []
        for item in value:
            if isinstance(item, Mapping):
                msg = item.get("message") or item.get("line") or item.get("text")
                if isinstance(msg, str) and msg.strip():
                    lines.append(msg.strip())
            else:
                lines.extend(_iter_log_lines(item))
        return lines
    return []


def compute_worst_of_platforms(state: Mapping[str, Any]) -> dict[str, Any] | None:
    """Aggregate multi-platform scores using min(platform_scores) (worst_of_platforms)."""
    raw = state.get("platformScores") or state.get("platform_scores")
    scores: dict[str, float] = {}
    if isinstance(raw, Mapping):
        for platform, val in raw.items():
            num = as_float(val.get("score") if isinstance(val, Mapping) else val)
            if num is not None:
                scores[str(platform)] = num
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        for idx, item in enumerate(raw):
            if isinstance(item, Mapping):
                plat = str(item.get("platform") or f"platform_{idx}")
                num = as_float(item.get("score"))
                if num is not None:
                    scores[plat] = num
    if not scores:
        return None
    worst_platform = min(scores, key=lambda key: scores[key])
    worst_score = scores[worst_platform]
    avg_score = round(sum(scores.values()) / len(scores), 4)
    reported = as_float(state.get("reportedOverallScore") if "reportedOverallScore" in state else state.get("overallScore"))
    return {
        "aggregation": "worst_of_platforms",
        "platform_scores": scores,
        "worst_platform": worst_platform,
        "overall_score": worst_score,
        "arithmetic_mean": avg_score,
        "reported_overall_score": reported,
    }


def audit_agentic_step_protocol(state: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Validate Compressed Accessibility Tree 8-action protocol, 1-Verify-1-Assertion, and fatal zeroing."""
    steps_raw = state.get("agenticSteps") or state.get("iosAgenticSteps")
    if not isinstance(steps_raw, Sequence) or isinstance(steps_raw, (str, bytes, bytearray)):
        return [], None
    findings: list[dict[str, Any]] = []
    step_summaries: list[dict[str, Any]] = []
    any_fatal_failed = False

    for idx, step in enumerate(steps_raw):
        if not isinstance(step, Mapping):
            continue
        surface = f"agenticSteps[{idx}]"
        tree = step.get("compressedTree") or step.get("accessibilityTree")
        if isinstance(tree, Sequence) and not isinstance(tree, (str, bytes, bytearray)):
            invalid_nodes = [str(n) for n in tree if not COMPRESSED_AX_NODE_RE.search(str(n))]
            if invalid_nodes:
                any_fatal_failed = True
                findings.append(finding(
                    "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", surface,
                    "Compressed Accessibility Tree node violates @eN [role] 'label' format",
                    f"{surface} contains malformed node(s): {invalid_nodes[:2]!r}.",
                    "Emit capture_screen nodes in canonical '@eN [role] \\'label\\'' format before driving actions.",
                    evidence={"surface": surface, "invalidNodes": invalid_nodes[:3]},
                ))
        actions = step.get("actions") if isinstance(step.get("actions"), Sequence) else []
        completed = bool(step.get("completed", False))
        for act in actions:
            act_name = str(act.get("action") or act.get("type") or act.get("cmd") if isinstance(act, Mapping) else act).split(":", 1)[0].strip()
            if act_name == "complete_step":
                completed = True
            if act_name and act_name not in AGENTIC_8_ACTIONS:
                any_fatal_failed = True
                findings.append(finding(
                    "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", surface,
                    f"Unsupported agentic primitive {act_name!r} outside the 8-action vocabulary",
                    f"{surface} invoked {act_name!r}; allowed primitives are {sorted(AGENTIC_8_ACTIONS)}.",
                    "Use only capture_screen, tap_element, fill_field, swipe, assert_visible, assert_not_visible, record_soft_assertion, and complete_step.",
                    evidence={"action": act_name, "allowed": sorted(AGENTIC_8_ACTIONS)},
                ))
        verify_lines = step.get("verifyLines") if isinstance(step.get("verifyLines"), Sequence) else step.get("verify_lines")
        assertions = step.get("assertions") if isinstance(step.get("assertions"), Sequence) else []
        step_fatal = False
        if isinstance(verify_lines, Sequence) and not isinstance(verify_lines, (str, bytes, bytearray)):
            if len(assertions) != len(verify_lines):
                step_fatal = True
                findings.append(finding(
                    "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", surface,
                    "1-Verify-1-Assertion cardinality violation in agentic step",
                    f"{surface} recorded {len(assertions)} assertion(s) for {len(verify_lines)} Verify line(s).",
                    "Map every Verify: line to exactly 1 assertion (1 Verify = 1 Assertion) without splitting or dropping checks.",
                    evidence={"verifyCount": len(verify_lines), "assertionCount": len(assertions)},
                ))
        for a_idx, assertion in enumerate(assertions):
            if not isinstance(assertion, Mapping):
                continue
            sev = str(assertion.get("severity") or "hard").lower()
            v_line = str(verify_lines[a_idx]) if isinstance(verify_lines, Sequence) and a_idx < len(verify_lines) else ""
            fatal = bool(assertion.get("fatal", "(non-fatal)" not in v_line.lower() and sev != "soft_advisory"))
            passed = bool(assertion.get("passed", True))
            if sev == "soft" and (not str(assertion.get("evidence") or "").strip() or not str(assertion.get("why_soft") or "").strip()):
                step_fatal = True
                findings.append(finding(
                    "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", surface,
                    "Soft assertion missing Compressed Accessibility Tree evidence or why_soft",
                    f"{surface}.assertions[{a_idx}] is soft but omits non-empty 'evidence' or 'why_soft'.",
                    "Provide compressed accessibility tree text evidence and why_soft on every record_soft_assertion call.",
                    evidence={"assertionIndex": a_idx, "assertion": dict(assertion)},
                ))
            if not passed and fatal:
                step_fatal = True
                findings.append(finding(
                    "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", surface,
                    "Fatal agentic assertion failed (step score zeroed)",
                    f"{surface}.assertions[{a_idx}] ({assertion.get('check') or assertion.get('type') or 'assertion'}) failed with fatal=True.",
                    "Fix the underlying UI/navigation defect so fatal assert_visible / assert_not_visible / soft checks pass.",
                    evidence={"assertionIndex": a_idx, "fatalFailed": True, "overallScore": 0},
                ))
        if actions and not completed:
            step_fatal = True
            findings.append(finding(
                "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", surface,
                "Agentic step did not call complete_step (timeout zeroing)",
                f"{surface} finished without complete_step; uncompleted steps earn 0 points.",
                "Always terminate each agentic flow step with complete_step before step timeout.",
                evidence={"completed": False, "overallScore": 0},
            ))
        pts = as_float(step.get("points")) or 1.0
        earned = 0.0 if step_fatal else pts
        if step_fatal:
            any_fatal_failed = True
        step_summaries.append({"step": idx, "completed": completed, "fatal_failed": step_fatal, "earned_points": earned})

    total_earned = 0.0 if any_fatal_failed else sum(item["earned_points"] for item in step_summaries)
    return findings, {"steps": step_summaries, "fatal_failed": any_fatal_failed, "overall_score": total_earned}

def normalize_runtime_state(state: Mapping[str, Any]) -> dict[str, Any]:
    """Adapt flat qa-runtime-state/v1 snapshots without mutating their source keys."""
    normalized = copy.deepcopy(dict(state))
    flat = normalized.get("schema") == "qa-runtime-state/v1" or any(
        key in normalized for key in ("selectedTab", "readinessTotalScore", "isInActiveWorkoutSession", "activeWaypoints")
    )
    if not flat:
        return normalized
    if "platform" not in normalized and any(key in normalized for key in ("selectedTab", "isInActiveWorkoutSession", "activeWaypoints")):
        normalized["platform"] = "ios"
    selected_tab = normalized.get("selectedTab")
    active_detail = normalized.get("activeDetailDestination")
    if "navigationState" not in normalized and selected_tab is not None:
        normalized["navigationState"] = {"activeTab": selected_tab}
    if active_detail is not None and "detailPane" not in normalized:
        normalized["detailPane"] = {"activeSection": active_detail}
    return normalized


def audit_simulator_composited_evidence(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit iOS Simulator composited blank-surface, keyboard-corner bleed, and matrix-honesty invariants."""
    findings: list[dict[str, Any]] = []

    blank_probe = state.get("blankSurfaceProbe")
    if isinstance(blank_probe, Mapping):
        src = str(blank_probe.get("screenshotSource") or "").strip().lower()
        web_count = as_int(blank_probe.get("visibleWebViewCount")) or 0
        web_loading = bool(blank_probe.get("visibleWebViewLoading", False))
        dom_len = as_int(blank_probe.get("visibleWebViewTextLength")) or 0
        native_text = bool(blank_probe.get("meaningfulNativeText", False))
        uniform = as_float(blank_probe.get("compositedBodyUniformRatio"))
        if src == "drawhierarchy" and web_count > 0:
            findings.append(finding(
                "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "blankSurfaceProbe",
                "UIKit drawHierarchy cannot grade WKWebView blankness reliably",
                "blankSurfaceProbe used drawHierarchy on a visible WKWebView surface; GPU-composited WebKit layers can render blank in drawHierarchy and cause false positives.",
                "Capture post-settle `xcrun simctl io <udid> screenshot` (screenshotSource='simctl_composited') and corroborate with WKWebView DOM innerText length.",
                evidence=dict(blank_probe),
            ))
        elif src == "simctl_composited" and not web_loading and uniform is not None and uniform >= 0.96:
            if not native_text and (web_count == 0 or dom_len == 0):
                findings.append(finding(
                    "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "blankSurfaceProbe",
                    "Composited blank viewport detected after page settle",
                    f"compositedBodyUniformRatio={uniform:.3f} with meaningfulNativeText=false and visibleWebViewTextLength={dom_len} (loading=false).",
                    "Inspect destination URL/WebView load error and attach step screenshots plus MP4 repro video to an ADO/issue bug before modifying product code.",
                    evidence=dict(blank_probe),
                ))

    kb_probe = state.get("keyboardCornerProbe")
    if isinstance(kb_probe, Mapping):
        src = str(kb_probe.get("screenshotSource") or "").strip().lower()
        kb_h = as_float(kb_probe.get("keyboardFrameHeight")) or 0.0
        l_bg = as_float(kb_probe.get("L_bg"))
        l_tl = as_float(kb_probe.get("L_topLeft"))
        l_tr = as_float(kb_probe.get("L_topRight"))
        if src == "drawhierarchy":
            findings.append(finding(
                "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "keyboardCornerProbe",
                "drawHierarchy omits out-of-process iOS UIKeyboard window",
                "keyboardCornerProbe used drawHierarchy, which cannot observe system keyboard corners.",
                "Use composited `xcrun simctl io <udid> screenshot` after disabling hardware-keyboard minimization in `com.apple.keyboard.preferences`.",
                evidence=dict(kb_probe),
            ))
        elif kb_h <= 200 and str(kb_probe.get("claimedVerdict") or "").strip() in {"Auto_PASS", "Auto_BUG"}:
            findings.append(finding(
                "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", "keyboardCornerProbe",
                "Keyboard probe claimed pass/bug verdict while software keyboard was minimized",
                f"keyboardFrameHeight={kb_h:g}<=200 cannot prove software keyboard corner appearance; verdict must remain INCONCLUSIVE.",
                "Set `com.apple.keyboard.preferences` `AutomaticMinimizationEnabled=false` via `xcrun simctl spawn` and require keyboardFrameHeight > 200.",
                evidence=dict(kb_probe),
            ))
        elif src == "simctl_composited" and kb_h > 200 and l_bg is not None and l_tl is not None and l_tr is not None:
            if l_bg < 0.25 and (l_tl > 0.75 or l_tr > 0.75):
                findings.append(finding(
                    "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "keyboardCornerProbe",
                    "keyboard_corner_light_bleed behind dark rounded software keyboard",
                    f"Dark canvas (L_bg={l_bg:.3f}) shows bright light bleed at keyboard top corners (L_topLeft={l_tl:.3f}, L_topRight={l_tr:.3f}).",
                    "Align hosting controller overrideUserInterfaceStyle and root UIView background with the forced dark SwiftUI colorScheme.",
                    evidence={**dict(kb_probe), "defect": "keyboard_corner_light_bleed"},
                ))

    matrix_audit = state.get("qaMatrixAudit")
    if isinstance(matrix_audit, Mapping):
        scenarios = matrix_audit.get("scenarios") if isinstance(matrix_audit.get("scenarios"), Sequence) else []
        for idx, row in enumerate(scenarios):
            if not isinstance(row, Mapping):
                continue
            verdict = str(row.get("verdict") or "")
            if verdict != "Auto_PASS":
                continue
            sid = str(row.get("scenarioId") or f"scenarios[{idx}]")
            scene = str(row.get("sceneActivationState") or "foregroundActive")
            bad_action = row.get("actionSucceeded") is False
            bad_scene = scene != "foregroundActive"
            missing_msa = bool(row.get("requiresMSA")) and row.get("isSignedInMSA") is False
            if bad_action or bad_scene or missing_msa:
                findings.append(finding(
                    "QA-008", "INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]", sid,
                    "Honest 2x2 matrix violation: unverified scenario counted as Auto_PASS",
                    f"{sid} recorded Auto_PASS despite actionSucceeded={row.get('actionSucceeded')!r}, sceneActivationState={scene!r}, requiresMSA={row.get('requiresMSA')!r}, isSignedInMSA={row.get('isSignedInMSA')!r}.",
                    "Keep failed actions (UNREACHABLE), non-foregroundActive scenes, and unauthenticated MSA flows (ENV_BLOCKED) out of the 2x2 matrix.",
                    evidence=dict(row),
                ))
        receipt_bugs = as_int(matrix_audit.get("receiptAutoBugCount"))
        source_bugs = as_int(matrix_audit.get("sourceFindingsAutoBugCount"))
        if receipt_bugs is not None and source_bugs is not None and receipt_bugs != source_bugs:
            findings.append(finding(
                "QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "qaMatrixAudit",
                "Receipt verdict count contradicts wave-findings source of truth",
                f"receiptAutoBugCount={receipt_bugs} disagrees with sourceFindingsAutoBugCount={source_bugs}.",
                "Generate receipt.md programmatically from wave-findings.json so counts and per-scenario verdicts never drift.",
                evidence=dict(matrix_audit),
            ))

    sb_probe = state.get("statusBarContrastProbe")
    if isinstance(sb_probe, Mapping):
        c_bg = as_float(sb_probe.get("clockBg"))
        c_hi = as_float(sb_probe.get("clockP98"))
        c_lo = as_float(sb_probe.get("clockP02"))
        r_bg = as_float(sb_probe.get("rightBg"))
        r_hi = as_float(sb_probe.get("rightP98"))
        r_lo = as_float(sb_probe.get("rightP02"))
        if None not in (c_bg, c_hi, c_lo, r_bg, r_hi, r_lo):
            if c_bg < 0.22 and c_hi < 0.28 and c_lo < 0.05 and r_bg < 0.22 and r_hi < 0.28 and r_lo < 0.05:
                findings.append(finding(
                    "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "statusBarContrastProbe",
                    "dark_on_dark_status_bar: iOS status bar renders dark on dark top background",
                    f"Clock (bg={c_bg:.3f}, p98={c_hi:.3f}, p02={c_lo:.3f}) and right icons (bg={r_bg:.3f}, p98={r_hi:.3f}, p02={r_lo:.3f}) lack readable contrast.",
                    "Set preferredStatusBarStyle = .lightContent (or SwiftUI .toolbarColorScheme(.dark)) on dark-header controllers.",
                    evidence={**dict(sb_probe), "defect": "dark_on_dark_status_bar"},
                ))
            elif c_bg > 0.82 and c_lo > 0.75 and r_bg > 0.82 and r_lo > 0.75:
                findings.append(finding(
                    "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "statusBarContrastProbe",
                    "light_on_light_status_bar: iOS status bar renders light on light top background",
                    f"Clock (bg={c_bg:.3f}, p02={c_lo:.3f}) and right icons (bg={r_bg:.3f}, p02={r_lo:.3f}) blend into light header.",
                    "Set preferredStatusBarStyle = .darkContent on light-header controllers.",
                    evidence={**dict(sb_probe), "defect": "light_on_light_status_bar"},
                ))

    ab_probe = state.get("flightABProbe")
    if isinstance(ab_probe, Mapping):
        flight = str(ab_probe.get("flight") or "unknown")
        ctrl = str(ab_probe.get("controlStatus") or "").upper()
        treat = str(ab_probe.get("treatmentStatus") or "").upper()
        claimed = str(ab_probe.get("claimedAttribution") or "").upper()
        if ctrl == "CLEAR" and treat == "DETECTED":
            findings.append(finding(
                "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", f"flight:{flight}",
                f"FLIGHT_REGRESSION attributed to ExP flight {flight!r}",
                f"Control (flight OFF) was CLEAR while Treatment (flight={flight!r} ON) was DETECTED on the same matrix cell.",
                "Attach side-by-side Control vs Treatment screenshots and MP4 repro video to an ADO Bug before ramping the flight.",
                evidence={**dict(ab_probe), "attribution": "FLIGHT_REGRESSION"},
            ))
        elif claimed == "FLIGHT_REGRESSION" and (ctrl != "CLEAR" or treat != "DETECTED"):
            findings.append(finding(
                "QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", f"flight:{flight}",
                "Invalid FLIGHT_REGRESSION attribution without clean Control vs failing Treatment",
                f"claimedAttribution='FLIGHT_REGRESSION' requires controlStatus='CLEAR' and treatmentStatus='DETECTED', got control={ctrl!r}, treatment={treat!r}.",
                "Use compute_flight_ab_attribution(); mark BASELINE_ISSUE when both fail and INCONCLUSIVE if Control was unreachable.",
                evidence=dict(ab_probe),
            ))

    return findings


def audit_runtime_state(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run deterministic QA-001..QA-004 checks against a runtime state object."""
    state = normalize_runtime_state(state)
    findings: list[dict[str, Any]] = []
    overall = state.get("overall") if isinstance(state.get("overall"), Mapping) else {}
    goal_wb = state.get("goalWorkbench") if isinstance(state.get("goalWorkbench"), Mapping) else {}
    status_bar = state.get("statusBar") if isinstance(state.get("statusBar"), Mapping) else {}

    sb_today = as_int(status_bar.get("statusBarTodayTotalTokens") if "statusBarTodayTotalTokens" in status_bar else status_bar.get("todayTotalTokens"))
    ov_today = as_int(overall.get("todayGrandTotalTokens"))
    if sb_today is not None and ov_today is not None and sb_today != ov_today:
        findings.append(finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "statusBar <-> overall", "StatusBar todayTotalTokens drifts from Overall todayGrandTotalTokens",
                                 f"statusBar reported {sb_today:,} today tokens while overall.todayGrandTotalTokens is {ov_today:,}.",
                                 "Bind MenuBarController and Overview workspace token totals to the same canonical snapshot total (including outputTokens).",
                                 evidence={"statusBarTodayTotalTokens": sb_today, "overallTodayGrandTotalTokens": ov_today}))

    sb_period = as_int(status_bar.get("statusBarPeriodTotalTokens") if "statusBarPeriodTotalTokens" in status_bar else status_bar.get("periodTotalTokens"))
    ov_period = as_int(overall.get("periodGrandTotalTokens"))
    if sb_period is not None and ov_period is not None and sb_period != ov_period:
        findings.append(finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "statusBar <-> overall", "StatusBar periodTotalTokens drifts from Overall periodGrandTotalTokens",
                                 f"statusBar reported {sb_period:,} period tokens while overall.periodGrandTotalTokens is {ov_period:,}.",
                                 "Align period window and token aggregation across MenuBarController and Overview workspace.",
                                 evidence={"statusBarPeriodTotalTokens": sb_period, "overallPeriodGrandTotalTokens": ov_period}))

    ov_cpu, sb_cpu = as_float(overall.get("cpuUsagePct")), as_float(status_bar.get("cpuUsagePct"))
    if ov_cpu is not None and sb_cpu is not None and abs(ov_cpu - sb_cpu) > 15.0:
        findings.append(finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "statusBar <-> overall", "StatusBar CPU percentage diverges sharply from Overall telemetry",
                                 f"statusBar.cpuUsagePct={sb_cpu:.1f}% vs overall.cpuUsagePct={ov_cpu:.1f}% (>15% drift).",
                                 "Read CPU telemetry from a shared sampled snapshot so MenuBar and main window stay synchronized.",
                                 evidence={"statusBarCpuUsagePct": sb_cpu, "overallCpuUsagePct": ov_cpu}))

    ov_cli_entries = overall.get("cliEntries") if isinstance(overall.get("cliEntries"), list) else []
    sb_cli_entries = status_bar.get("cliEntries") if isinstance(status_bar.get("cliEntries"), list) else []
    summary_titles = [str(t) for t in (status_bar.get("summaryMenuTitles") or []) if isinstance(t, str)]
    sb_cli_by_id = {str(x.get("id") or x.get("displayName") or "").lower(): x for x in sb_cli_entries if isinstance(x, Mapping)}

    for cli_item in ov_cli_entries:
        if not isinstance(cli_item, Mapping):
            continue
        cli_id = str(cli_item.get("id") or "").strip()
        disp = str(cli_item.get("displayName") or cli_id or "CLI").strip()
        in_tok, out_tok = as_int(cli_item.get("inputTokens")), as_int(cli_item.get("outputTokens"))
        cache_tok = as_int(cli_item.get("cachedTokens")) or 0
        declared_total = as_int(cli_item.get("totalTokens"))
        expected_total = (in_tok + out_tok + cache_tok) if (in_tok is not None and out_tok is not None) else declared_total
        without_out = (in_tok + cache_tok) if (in_tok is not None and out_tok is not None and out_tok > 0) else None

        if declared_total is not None and expected_total is not None and out_tok and declared_total == without_out:
            findings.append(finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", f"overall.cliEntries[{cli_id or disp}]", f"CLI token total for {disp} drops outputTokens",
                                     f"{disp} totalTokens={declared_total:,} equals input+cached ({without_out:,}) and omits outputTokens={out_tok:,}.",
                                     "Include outputTokens in active token totals (inputTokens + outputTokens + cachedTokens).",
                                     evidence={"cli": disp, "totalTokens": declared_total, "expectedTotalTokens": expected_total, "outputTokens": out_tok}))

        sb_match = sb_cli_by_id.get(cli_id.lower()) or sb_cli_by_id.get(disp.lower())
        if isinstance(sb_match, Mapping):
            sb_cli_total = as_int(sb_match.get("totalTokens"))
            if sb_cli_total is not None and expected_total is not None and sb_cli_total != expected_total:
                note = f" (drops outputTokens={out_tok:,})" if without_out is not None and sb_cli_total == without_out else ""
                findings.append(finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", f"statusBar.cliEntries[{cli_id or disp}]", f"StatusBar CLI token summary for {disp} drifts from Overall",
                                         f"StatusBar reported {sb_cli_total:,} tokens for {disp}, expected {expected_total:,}{note}.",
                                         "Ensure MenuBarController.cliTokenSummary includes outputTokens and matches main-window CLI usage.",
                                         evidence={"cli": disp, "statusBarTokens": sb_cli_total, "expectedTokens": expected_total}))

        if without_out is not None and expected_total is not None and summary_titles:
            for line in summary_titles:
                if disp.lower() not in line.lower() and (not cli_id or cli_id.lower() not in line.lower()):
                    continue
                has_expected = any(tok in line for tok in compact_token_variants(expected_total))
                has_dropped = any(re.search(rf"(?<![0-9,]){re.escape(tok)}(?![0-9,])", line) for tok in compact_token_variants(without_out))
                if has_dropped and not has_expected:
                    findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.summaryMenuTitles", f"MenuBarController summary for {disp} drops outputTokens",
                                             f"Summary title {line!r} reflects input-only tokens ({without_out:,}) instead of {expected_total:,} (outputTokens={out_tok:,}).",
                                             "Include outputTokens when formatting MenuBarController.cliTokenSummary active token counts.",
                                             evidence={"summaryTitle": line, "withoutOutputTokens": without_out, "expectedTokens": expected_total}))

    sidebar_badges = overall.get("sidebarBadges") if isinstance(overall.get("sidebarBadges"), Mapping) else {}
    filter_counts = goal_wb.get("filterCounts") if isinstance(goal_wb.get("filterCounts"), Mapping) else {}
    if "goalWorkStream" in sidebar_badges and goal_wb:
        badge_val = as_int(sidebar_badges.get("goalWorkStream"))
        active_blocked = as_int(filter_counts.get("activeAndBlocked"))
        needs_opt = as_int(filter_counts.get("needsOptimization"))
        focus_cnt = as_int(goal_wb.get("focusAnomalyCount"))
        valid_badges = {c for c in (active_blocked, focus_cnt, (active_blocked + needs_opt) if (active_blocked is not None and needs_opt is not None) else None) if c is not None}
        if badge_val is not None and valid_badges and badge_val not in valid_badges:
            findings.append(finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "overall.sidebarBadges.goalWorkStream <-> goalWorkbench",
                                     "Sidebar goalWorkStream badge disagrees with Goal Workbench active/anomaly counts",
                                     f"sidebarBadges['goalWorkStream']={badge_val}, whereas Goal Workbench reports activeAndBlocked={active_blocked}, focusAnomalyCount={focus_cnt}.",
                                     "Derive sidebar Goal badge from the exact GoalWorkbench focusAnomalyCount / activeAndBlocked predicate.",
                                     evidence={"sidebarBadge": badge_val, "activeAndBlocked": active_blocked, "focusAnomalyCount": focus_cnt}))

    if status_bar:
        state_kind = str(status_bar.get("stateKind") or "").strip().lower()
        btn_title = str(status_bar.get("buttonTitle") if status_bar.get("buttonTitle") is not None else status_bar.get("statusBarButtonTitle") or "")
        tooltip = str(status_bar.get("toolTip") if status_bar.get("toolTip") is not None else status_bar.get("statusBarTooltip") or "")
        has_live = bool((sb_today and sb_today > 0) or (ov_today and ov_today > 0) or (sb_cpu and sb_cpu > 0))
        if (state_kind == "populated" or (not state_kind and has_live)) and not btn_title.strip():
            findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.buttonTitle", "StatusBar buttonTitle is empty while state is populated",
                                     f"statusBar.stateKind={state_kind or 'populated'} with live telemetry, but buttonTitle is empty.",
                                     "Ensure NSStatusBarButton title updates immediately when MenuBarStatusViewState transitions to .populated.",
                                     evidence={"stateKind": state_kind or "populated", "buttonTitle": btn_title}))
        if "\ufffd" in btn_title or "\x00" in btn_title:
            findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.buttonTitle", "StatusBar buttonTitle contains garbled replacement/control characters",
                                     f"statusBar.buttonTitle={btn_title!r} contains invalid glyph encoding.",
                                     "Sanitize formatted units and use monospaced numeric symbols without truncated UTF-8 byte slicing."))

        avail_clis = [str(x.get("displayName") or x.get("id") or "") for x in ov_cli_entries if isinstance(x, Mapping) and (x.get("isAvailable") is True or (as_int(x.get("totalTokens")) or 0) > 0)]
        if avail_clis:
            if "status unavailable" in tooltip.lower():
                findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.toolTip", "StatusBar toolTip says 'Status unavailable' while Overall has live CLI data",
                                         f"toolTip={tooltip!r}, but overall.cliEntries has available CLIs: {avail_clis}.",
                                         "Refresh statusItem.button.toolTip whenever LiveMenuBarSystemStatusProvider receives populated CLI snapshots.",
                                         evidence={"toolTip": tooltip, "availableCLIs": avail_clis}))
            for line in summary_titles:
                lower_line = line.lower()
                if "status unavailable" in lower_line:
                    findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.summaryMenuTitles", "StatusBar summary menu item stuck on 'Status unavailable' while main window has data",
                                             f"Menu item {line!r} reports unavailable despite live CLI entries {avail_clis}.",
                                             "Rebuild or update summaryMenuItems on refreshStatus() when live CLI usage arrives.",
                                             evidence={"menuTitle": line, "availableCLIs": avail_clis}))
                    break
                for cli_item in ov_cli_entries:
                    if not isinstance(cli_item, Mapping):
                        continue
                    is_av = cli_item.get("isAvailable") is True or (as_int(cli_item.get("totalTokens")) or 0) > 0
                    disp, cid = str(cli_item.get("displayName") or "").strip(), str(cli_item.get("id") or "").strip()
                    if is_av and "unavailable" in lower_line and ((disp and disp.lower() in lower_line) or (cid and cid.lower() in lower_line)):
                        findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.summaryMenuTitles", f"StatusBar menu marks {disp or cid} unavailable while Overall shows live usage",
                                                 f"Menu item {line!r} marks {disp or cid} unavailable although overall.cliEntries reports active data.",
                                                 "Pass live usage payload for every configured AgentCLIKind into MenuBarController.cliTokenSummary.",
                                                 evidence={"menuTitle": line, "cli": disp or cid}))

        is_open = bool(status_bar.get("isPanelOpen") or status_bar.get("isPopoverOpen"))
        panel_frame = status_bar.get("panelFrame") if isinstance(status_bar.get("panelFrame"), Mapping) else None
        if is_open and panel_frame is not None:
            pw, ph = as_float(panel_frame.get("width")) or 0.0, as_float(panel_frame.get("height")) or 0.0
            px, py = as_float(panel_frame.get("x")) or 0.0, as_float(panel_frame.get("y")) or 0.0
            if pw <= 10.0 or ph <= 10.0:
                findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.panelFrame", "Open StatusBar popover panel has collapsed dimensions (<= 10pt)",
                                         f"isPanelOpen=true but panelFrame width={pw}, height={ph}.",
                                         "Compute fittingSize after hosting layout pass and enforce minimum non-zero panel content size.",
                                         evidence={"panelFrame": dict(panel_frame)}))
            scr = status_bar.get("screenVisibleFrame") if isinstance(status_bar.get("screenVisibleFrame"), Mapping) else None
            if scr is not None and pw > 10.0 and ph > 10.0:
                sx, sy = as_float(scr.get("x")) or 0.0, as_float(scr.get("y")) or 0.0
                sw, sh = as_float(scr.get("width")) or 0.0, as_float(scr.get("height")) or 0.0
                if sw > 0 and sh > 0 and (px < sx - 4 or py < sy - 4 or px + pw > sx + sw + 4 or py + ph > sy + sh + 4):
                    findings.append(finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.panelFrame", "Open StatusBar popover extends outside screen visible bounds",
                                             f"panelFrame={dict(panel_frame)} overflows screenVisibleFrame={dict(scr)}.",
                                             "Clamp NSPanel origin against screen.visibleFrame before ordering front.",
                                             evidence={"panelFrame": dict(panel_frame), "screenVisibleFrame": dict(scr)}))

    if goal_wb:
        total_goals = as_int(goal_wb.get("totalGoalsInArray"))
        pulse_goals = as_int(goal_wb.get("pulseGoalsCount"))
        focus_cnt = as_int(goal_wb.get("focusAnomalyCount"))
        steady_cnt = as_int(goal_wb.get("steadyDeliveredCount"))
        unassigned_cnt = as_int(goal_wb.get("unassignedSessionsCount")) or 0
        all_cnt = as_int(filter_counts.get("all"))
        active_cnt = as_int(filter_counts.get("activeAndBlocked"))
        opt_cnt = as_int(filter_counts.get("needsOptimization"))
        deliv_cnt = as_int(filter_counts.get("delivered"))
        extra_bucket = 1 if unassigned_cnt > 0 else 0

        if pulse_goals is not None and total_goals is not None and pulse_goals not in {total_goals, total_goals + extra_bucket}:
            findings.append(finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.pulseGoalsCount", "Goal Workbench pulseGoalsCount contradicts totalGoalsInArray",
                                     f"pulseGoalsCount={pulse_goals} does not match totalGoalsInArray={total_goals} (unassignedSessionsCount={unassigned_cnt}).",
                                     "Compute header pulse goal count from the same deduplicated Goal array rendered in the workbench.", evidence={"pulseGoalsCount": pulse_goals, "totalGoalsInArray": total_goals}))
        if all_cnt is not None and total_goals is not None and all_cnt != total_goals:
            findings.append(finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.filterCounts.all", "Goal Workbench 'all' filter chip count disagrees with totalGoalsInArray",
                                     f"filterCounts['all']={all_cnt} != totalGoalsInArray={total_goals}.",
                                     "Compute filterCounts['all'] directly from the active cohort's goal list.", evidence={"filterAll": all_cnt, "totalGoalsInArray": total_goals}))
        if focus_cnt is not None and steady_cnt is not None and total_goals is not None:
            bucket_sum = focus_cnt + steady_cnt
            if bucket_sum != total_goals and (bucket_sum + extra_bucket) != total_goals:
                findings.append(finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.buckets", "Goal Workbench focus + steadyDelivered partition does not conserve totalGoalsInArray",
                                         f"focusAnomalyCount ({focus_cnt}) + steadyDeliveredCount ({steady_cnt}) = {bucket_sum}, expected {total_goals}.",
                                         "Ensure every goal in totalGoalsInArray lands in exactly one tier without double counting or dropping items.",
                                         evidence={"focusAnomalyCount": focus_cnt, "steadyDeliveredCount": steady_cnt, "totalGoalsInArray": total_goals}))
        if total_goals is not None and active_cnt is not None and opt_cnt is not None and deliv_cnt is not None and (active_cnt > total_goals or opt_cnt > total_goals or deliv_cnt > total_goals or (active_cnt + deliv_cnt) > total_goals):
            findings.append(finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.filterCounts", "Goal Workbench sub-filter counts exceed totalGoalsInArray or overlap mutually exclusive states",
                                     f"filterCounts={dict(filter_counts)} violates totalGoalsInArray={total_goals}.",
                                     "Keep activeAndBlocked and delivered mutually exclusive and bounded by totalGoalsInArray.", evidence={"filterCounts": dict(filter_counts), "totalGoalsInArray": total_goals}))

        focus_goals = goal_wb.get("focusAnomalyGoals") if isinstance(goal_wb.get("focusAnomalyGoals"), list) else []
        stale_focus = [
            str(g.get("id") or g.get("title") or "<goal>")
            for g in focus_goals
            if isinstance(g, Mapping)
            and str(g.get("status") or g.get("state") or "").strip().lower() in TERMINAL_GOAL_STATES
            and not bool(g.get("hasUnresolvedAnomaly", False))
        ]
        if stale_focus:
            findings.append(finding(
                "QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.focusAnomalyGoals",
                "Focus anomaly bucket retains already-delivered/completed goals",
                f"Terminal goals still pinned in focus anomaly bucket: {stale_focus}.",
                "Demote terminal goals without active unresolved anomalies into the steady/delivered collapsible group.",
                evidence={"staleFocusGoals": stale_focus},
            ))

        sel_filter = str(goal_wb.get("selectedFilter") or "").strip()
        vis_cnt = as_int(goal_wb.get("visibleGoalsCount"))
        if sel_filter and sel_filter in filter_counts and vis_cnt is not None:
            exp_vis = as_int(filter_counts.get(sel_filter))
            if exp_vis is not None and vis_cnt != exp_vis:
                findings.append(finding(
                    "QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.selectedFilter",
                    f"Selected Goal filter {sel_filter!r} did not update visible goal rows",
                    f"selectedFilter={sel_filter!r} expects {exp_vis} rows from filterCounts, but visibleGoalsCount={vis_cnt}.",
                    "Recompute filteredGoalItems when selectedFilter state changes instead of caching stale row slices.",
                    evidence={"selectedFilter": sel_filter, "expectedVisible": exp_vis, "visibleGoalsCount": vis_cnt},
                ))

    for path_key, text_val in iter_text_leaves(state):
        if not text_val:
            continue
        fmt_m = FORMAT_SPECIFIER_RE.search(text_val)
        if fmt_m:
            findings.append(finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", path_key, f"Uninterpolated format specifier {fmt_m.group(0)!r} leaked into UI/state text",
                                     f"{path_key} contains raw format placeholder {fmt_m.group(0)!r} in {text_val!r}.",
                                     "Use String(localized:) / String(format:) with matching argument types instead of raw printf templates.",
                                     evidence={"field": path_key, "token": fmt_m.group(0), "value": text_val[:160]}))
            continue
        nan_m = NAN_OR_RAW_VALUE_RE.search(text_val)
        if nan_m:
            findings.append(finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", path_key, f"Invalid numeric/null literal {nan_m.group(0)!r} leaked into UI/state text",
                                     f"{path_key} contains {nan_m.group(0)!r} in {text_val!r}.",
                                     "Guard zero-denominator ratios (value.isFinite) and nil optionals with explicit '—' placeholders.",
                                     evidence={"field": path_key, "token": nan_m.group(0), "value": text_val[:160]}))
            continue
        l10n_m = RAW_L10N_KEY_RE.search(text_val)
        if l10n_m and not path_key.endswith("accessibilityIdentifier"):
            findings.append(finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", path_key, f"Raw localization key {l10n_m.group(0)!r} leaked into rendered text",
                                     f"{path_key} exposes raw key {l10n_m.group(0)!r} in {text_val!r}.",
                                     "Resolve localization keys against Bundle.module Localizable.xcstrings with a human-readable fallback.",
                                     evidence={"field": path_key, "token": l10n_m.group(0), "value": text_val[:160]}))

    interactions = state.get("interactionLog") if isinstance(state.get("interactionLog"), list) else []
    for idx, item in enumerate(interactions):
        if isinstance(item, Mapping) and item.get("changed") is False and not bool(item.get("allowNoOp", False)):
            act_name, target = str(item.get("action") or f"step-{idx}"), str(item.get("target") or "control")
            findings.append(finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", f"interactionLog[{idx}]", f"Dead interaction: {act_name} on {target} produced zero state change",
                                     f"Action {act_name!r} targeting {target!r} left state unchanged (before={item.get('before')!r}, after={item.get('after')!r}).",
                                     "Wire control action/notification observer to mutate store state or disable inert controls.", evidence=dict(item)))

    log_lines: list[str] = []
    for log_key in ("runtimeLogs", "consoleLogs", "consoleErrors"):
        log_lines.extend(_iter_log_lines(state.get(log_key)))
    veto_specs = (
        ("constraint_violation", LOG_CONSTRAINT_VETO_RE, "Runtime console log × screenshot cross-veto: layout constraint violation",
         "Resolve conflicting Auto Layout / SwiftUI frame constraints so runtime logs emit zero UnsatisfiableConstraints warnings."),
        ("uncaught_exception", LOG_EXCEPTION_VETO_RE, "Runtime console log × screenshot cross-veto: uncaught exception or fatalError",
         "Eliminate uncaught runtime exceptions and fatalError paths before accepting visual screenshot evidence."),
        ("missing_asset", LOG_MISSING_ASSET_VETO_RE, "Runtime console log × screenshot cross-veto: missing image or SF Symbol asset",
         "Bundle the referenced asset catalog image or valid SF Symbol name so CUICatalog / missing-asset warnings are zero."),
    )
    seen_vetoes: set[str] = set()
    for line in log_lines:
        for category, pattern, title, remediation in veto_specs:
            match = pattern.search(line)
            if match and category not in seen_vetoes:
                seen_vetoes.add(category)
                findings.append(finding(
                    "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "runtimeLogs", title,
                    f"log_screenshot_veto ({category}): runtime console log matched {match.group(0)!r} in {line[:180]!r}.",
                    remediation,
                    evidence={"veto": "log_screenshot_veto", "category": category, "matched": match.group(0), "logLine": line[:200]},
                ))

    worst_summary = compute_worst_of_platforms(state)
    if worst_summary is not None:
        worst_score = worst_summary["overall_score"]
        reported = worst_summary["reported_overall_score"]
        min_pass = as_float(state.get("minPlatformScore"))
        if reported is not None and reported > worst_score + 1e-6:
            findings.append(finding(
                "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "platformScores",
                "Cross-platform score violates worst_of_platforms (min) aggregation",
                f"reportedOverallScore={reported:g} exceeds worst_of_platforms min={worst_score:g} on {worst_summary['worst_platform']!r} (mean={worst_summary['arithmetic_mean']:g}).",
                "Aggregate multi-platform QA scores as min(platform_scores) (worst_of_platforms); never average iPhone, iPad, and Mac scores to hide a broken target.",
                evidence=worst_summary,
            ))
        elif min_pass is not None and worst_score < min_pass:
            findings.append(finding(
                "QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "platformScores",
                f"Worst platform {worst_summary['worst_platform']!r} score {worst_score:g} is below minimum {min_pass:g}",
                f"worst_of_platforms score={worst_score:g} on {worst_summary['worst_platform']!r} fails minPlatformScore={min_pass:g}.",
                "Fix the lowest-scoring platform target before passing cross-platform QA.",
                evidence={**worst_summary, "minPlatformScore": min_pass},
            ))

    agentic_findings, _ = audit_agentic_step_protocol(state)
    findings.extend(agentic_findings)
    findings.extend(audit_simulator_composited_evidence(state))

    return findings
