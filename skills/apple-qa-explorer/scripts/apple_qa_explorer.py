#!/usr/bin/env python3
"""Non-intrusive macOS/iOS app explorer, deterministic QA-001..005 bug hunter, and my-designer visual bridge."""
from __future__ import annotations

import argparse
import binascii
import json
import math
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterable, Mapping
import zlib

SKILL_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SKILL_DIR.parents[1]
DESIGNER_VERIFY_SCRIPT = REPO_ROOT / "skills" / "my-designer" / "scripts" / "verify_design_cases.py"
RULES_REFERENCE_DRAWER = "skills/apple-qa-explorer/references/qa-bug-rules.md"

RULES: tuple[dict[str, Any], ...] = (
    {"rule_id": "QA-001", "code": "CROSS_SURFACE_DATA_DRIFT", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["overall", "statusBar", "goalWorkbench"],
     "summary": "Cross-surface token totals, CLI outputTokens sums, CPU/CLI health, or sidebar Goal badges drift from ground-truth workspace state."},
    {"rule_id": "QA-002", "code": "STATUSBAR_STATE_OR_TITLE_ANOMALY", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["statusBar"],
     "summary": "MenuBar buttonTitle is empty/garbled while populated, tooltip/menu claims 'Status unavailable' despite live CLI data, or open panel bounds are <=10pt / off-screen."},
    {"rule_id": "QA-003", "code": "GOAL_STREAM_INVARIANT_MISMATCH", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["goalWorkbench"],
     "summary": "Goal Workbench pulse/filter/bucket counts contradict totalGoalsInArray, focus anomaly bucket retains terminal goals, or filter switching fails to update state."},
    {"rule_id": "QA-004", "code": "DEAD_INTERACTION_OR_FORMAT_LEAK", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["overall", "goalWorkbench", "statusBar", "axSnapshot", "interactionLog"],
     "summary": "Rendered text or snapshot leaks NaN/inf/null/undefined, raw printf/Objective-C format specifiers (%lld, %@), raw l10n keys, or dead zero-delta interactions."},
    {"rule_id": "QA-005", "code": "UI_DESIGNER_BRIDGE_DEFECT", "kind": "[UI_DEFECT]", "severity": "high", "surfaces": ["screenshots", "geometry"],
     "summary": "my-designer bridge (verify_design_cases.py check-whitespace-ratio, audit-geometry, or vision-audit) detected dead-space, collision, clipping, or visual defects."},
)

FORMAT_SPECIFIER_RE = re.compile(r"%(?:\d+\$)?[-+#0 ]*\d*(?:\.\d+)?(?:ll|l|hh|h|z|t)?[dDuUxXoOfFeEgGcCsSpa@]")
NAN_OR_RAW_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9_/-])(?:NaN|-?inf|-?Infinity|null|undefined|\(null\)|<null>)(?![A-Za-z0-9_/-])"
)
RAW_L10N_KEY_RE = re.compile(r"\b(?:menubar|dashboard|workbench|statusbar)\.[a-z][A-Za-z0-9_.-]{2,}\b")
TERMINAL_GOAL_STATES = frozenset({"done", "completed", "delivered", "merged", "closed", "archived", "cancelled", "canceled"})
IGNORED_TEXT_KEYS = frozenset(
    {
        "id", "selectedSection", "selectedFilter", "selectedCohortID", "stateKind", "coverageStatus",
        "badgeMetricPreference", "memoryPressure", "health", "action", "target", "schema",
    }
)


def default_state_file_for_app(app_name: str) -> Path:
    clean = (app_name or "AIDash").strip() or "AIDash"
    return Path.home() / "Library" / "Application Support" / clean / "qa-runtime-state.json"


def default_screenshots_dir_for_app(app_name: str) -> Path:
    clean = (app_name or "AIDash").strip() or "AIDash"
    return Path.home() / "Library" / "Application Support" / clean / "qa-screenshots"


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(round(value))
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if re.fullmatch(r"-?\d+", cleaned):
            return int(cleaned)
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = float(value.strip().replace(",", ""))
            return parsed if math.isfinite(parsed) else None
        except ValueError:
            return None
    return None


def _compact_token_variants(tokens: int) -> tuple[str, ...]:
    variants = {str(tokens), f"{tokens:,}"}
    if abs(tokens) >= 1_000_000:
        variants.update({f"{tokens / 1_000_000:.1f}M", f"{round(tokens / 1_000_000)}M"})
    if abs(tokens) >= 1_000:
        variants.update({f"{tokens / 1_000:.1f}K", f"{tokens / 1_000:.1f}k", f"{round(tokens / 1_000)}K", f"{round(tokens / 1_000)}k"})
    return tuple(sorted(v for v in variants if v))


def _load_json_source(state_file: str | None, spec_json: str | None) -> tuple[dict[str, Any] | None, str | None]:
    if spec_json is not None:
        candidate = Path(spec_json).expanduser()
        raw = candidate.read_text(encoding="utf-8") if candidate.is_file() else spec_json
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("spec JSON root must be a JSON object")
        return data, str(candidate) if candidate.is_file() else "<inline-spec-json>"
    if state_file is not None:
        path = Path(state_file).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"state file not found: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"state file root must be a JSON object: {path}")
        return data, str(path)
    return None, None


def post_app_qa_command(
    app_name: str,
    cmd: str,
    params: Mapping[str, str] | None = None,
    *,
    timeout_sec: float = 8.0,
) -> dict[str, Any]:
    """Post a background DistributedNotificationCenter command without stealing user cursor focus."""
    payload: dict[str, str] = {"cmd": cmd, "action": cmd}
    if params:
        for key, val in params.items():
            if val is not None:
                payload[str(key)] = str(val)
    names = [f"com.leepepe.{app_name}.qa.command"]
    if app_name == "AIDash":
        names.append("com.leepepe.AIDash.qa.inspect")
    swift_code = (
        "import Foundation\n"
        "let args = CommandLine.arguments\n"
        "let raw = (try? JSONSerialization.jsonObject(with: Data(args[1].utf8))) as? [String: String] ?? [:]\n"
        "let center = DistributedNotificationCenter.default()\n"
        "for name in args.dropFirst(2) {\n"
        "  center.postNotificationName(NSNotification.Name(name), object: nil, userInfo: raw, deliverImmediately: true)\n"
        "}\n"
        "RunLoop.current.run(until: Date().addingTimeInterval(0.05))\n"
    )
    try:
        proc = subprocess.run(
            ["swift", "-e", swift_code, json.dumps(payload), *names],
            capture_output=True, text=True, check=False, timeout=timeout_sec,
        )
        return {
            "ok": proc.returncode == 0, "notifications": names, "payload": payload,
            "returncode": proc.returncode, "stderr": proc.stderr.strip()[:240] if proc.returncode != 0 else "",
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "notifications": names, "payload": payload, "error": str(exc)}


def query_macos_ax_snapshot(app_name: str, *, timeout_sec: float = 5.0) -> dict[str, Any]:
    """Read live process windows & menu-bar items via System Events JXA without moving the mouse."""
    jxa = (
        "function run(argv) {"
        "  const t = argv[0], se = Application('System Events');"
        "  const ps = se.applicationProcesses.whose({ name: t })();"
        "  if (!ps || ps.length === 0) return JSON.stringify({ running: false, app: t, windows: [], menuBarItems: [] });"
        "  const p = ps[0], windows = [], menuBarItems = [];"
        "  try { const ws = p.windows(); for (let i = 0; i < ws.length; i++) {"
        "    let pos = [0, 0], sz = [0, 0], title = '', role = '', subrole = '';"
        "    try { title = ws[i].name() || ''; } catch (e) {}"
        "    try { pos = ws[i].position(); sz = ws[i].size(); } catch (e) {}"
        "    try { role = ws[i].role() || ''; subrole = ws[i].subrole() || ''; } catch (e) {}"
        "    windows.push({ index: i, title, role, subrole, frame: { x: pos[0], y: pos[1], width: sz[0], height: sz[1] } });"
        "  } } catch (e) {}"
        "  try { const mbs = p.menuBars(); for (let m = 0; m < mbs.length; m++) {"
        "    const items = mbs[m].menuBarItems();"
        "    for (let j = 0; j < items.length; j++) {"
        "      let name = '', desc = '', pos = [0, 0], sz = [0, 0];"
        "      try { name = items[j].name() || ''; desc = items[j].description() || ''; } catch (e) {}"
        "      try { pos = items[j].position(); sz = items[j].size(); } catch (e) {}"
        "      menuBarItems.push({ menuBarIndex: m, title: name, description: desc, frame: { x: pos[0], y: pos[1], width: sz[0], height: sz[1] } });"
        "    }"
        "  } } catch (e) {}"
        "  return JSON.stringify({ running: true, app: t, backgroundOnly: Boolean(p.backgroundOnly()), windows, menuBarItems });"
        "}"
    )
    try:
        proc = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", jxa, app_name],
            capture_output=True, text=True, check=False, timeout=timeout_sec,
        )
        if proc.returncode != 0:
            return {"running": False, "app": app_name, "axError": proc.stderr.strip()[:240], "windows": [], "menuBarItems": []}
        parsed = json.loads(proc.stdout.strip() or "{}")
        return parsed if isinstance(parsed, dict) else {"running": False, "app": app_name, "windows": [], "menuBarItems": []}
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return {"running": False, "app": app_name, "axError": str(exc), "windows": [], "menuBarItems": []}


def capture_simulator_screenshot(sim_udid: str, out_png: Path, *, timeout_sec: float = 10.0) -> dict[str, Any]:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            ["xcrun", "simctl", "io", sim_udid, "screenshot", str(out_png)],
            capture_output=True, text=True, check=False, timeout=timeout_sec,
        )
        return {"ok": proc.returncode == 0 and out_png.is_file(), "path": str(out_png), "stderr": proc.stderr.strip()[:240]}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "path": str(out_png), "error": str(exc)}


def _finding(
    rule_id: str, code: str, kind: str, surface: str, title: str, detail: str, remediation: str,
    *, severity: str = "high", evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {"rule_id": rule_id, "code": code, "kind": kind, "severity": severity, "surface": surface, "title": title, "detail": detail, "remediation": remediation}
    if evidence:
        item["evidence"] = dict(evidence)
    return item


def _iter_text_leaves(value: Any, prefix: str = "") -> Iterable[tuple[str, str]]:
    if isinstance(value, Mapping):
        for k, child in value.items():
            ks = str(k)
            if ks not in IGNORED_TEXT_KEYS:
                yield from _iter_text_leaves(child, f"{prefix}.{ks}" if prefix else ks)
    elif isinstance(value, list):
        for idx, child in enumerate(value):
            yield from _iter_text_leaves(child, f"{prefix}[{idx}]")
    elif isinstance(value, str):
        yield prefix, value


def audit_runtime_state(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run deterministic QA-001..QA-004 checks against a runtime state object."""
    findings: list[dict[str, Any]] = []
    overall = state.get("overall") if isinstance(state.get("overall"), Mapping) else {}
    goal_wb = state.get("goalWorkbench") if isinstance(state.get("goalWorkbench"), Mapping) else {}
    status_bar = state.get("statusBar") if isinstance(state.get("statusBar"), Mapping) else {}

    sb_today = _as_int(status_bar.get("statusBarTodayTotalTokens") if "statusBarTodayTotalTokens" in status_bar else status_bar.get("todayTotalTokens"))
    ov_today = _as_int(overall.get("todayGrandTotalTokens"))
    if sb_today is not None and ov_today is not None and sb_today != ov_today:
        findings.append(_finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "statusBar <-> overall", "StatusBar todayTotalTokens drifts from Overall todayGrandTotalTokens",
                                 f"statusBar reported {sb_today:,} today tokens while overall.todayGrandTotalTokens is {ov_today:,}.",
                                 "Bind MenuBarController and Overview workspace token totals to the same canonical snapshot total (including outputTokens).",
                                 evidence={"statusBarTodayTotalTokens": sb_today, "overallTodayGrandTotalTokens": ov_today}))

    sb_period = _as_int(status_bar.get("statusBarPeriodTotalTokens") if "statusBarPeriodTotalTokens" in status_bar else status_bar.get("periodTotalTokens"))
    ov_period = _as_int(overall.get("periodGrandTotalTokens"))
    if sb_period is not None and ov_period is not None and sb_period != ov_period:
        findings.append(_finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "statusBar <-> overall", "StatusBar periodTotalTokens drifts from Overall periodGrandTotalTokens",
                                 f"statusBar reported {sb_period:,} period tokens while overall.periodGrandTotalTokens is {ov_period:,}.",
                                 "Align period window and token aggregation across MenuBarController and Overview workspace.",
                                 evidence={"statusBarPeriodTotalTokens": sb_period, "overallPeriodGrandTotalTokens": ov_period}))

    ov_cpu, sb_cpu = _as_float(overall.get("cpuUsagePct")), _as_float(status_bar.get("cpuUsagePct"))
    if ov_cpu is not None and sb_cpu is not None and abs(ov_cpu - sb_cpu) > 15.0:
        findings.append(_finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "statusBar <-> overall", "StatusBar CPU percentage diverges sharply from Overall telemetry",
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
        in_tok, out_tok = _as_int(cli_item.get("inputTokens")), _as_int(cli_item.get("outputTokens"))
        cache_tok = _as_int(cli_item.get("cachedTokens")) or 0
        declared_total = _as_int(cli_item.get("totalTokens"))
        expected_total = (in_tok + out_tok + cache_tok) if (in_tok is not None and out_tok is not None) else declared_total
        without_out = (in_tok + cache_tok) if (in_tok is not None and out_tok is not None and out_tok > 0) else None

        if declared_total is not None and expected_total is not None and out_tok and declared_total == without_out:
            findings.append(_finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", f"overall.cliEntries[{cli_id or disp}]", f"CLI token total for {disp} drops outputTokens",
                                     f"{disp} totalTokens={declared_total:,} equals input+cached ({without_out:,}) and omits outputTokens={out_tok:,}.",
                                     "Include outputTokens in active token totals (inputTokens + outputTokens + cachedTokens).",
                                     evidence={"cli": disp, "totalTokens": declared_total, "expectedTotalTokens": expected_total, "outputTokens": out_tok}))

        sb_match = sb_cli_by_id.get(cli_id.lower()) or sb_cli_by_id.get(disp.lower())
        if isinstance(sb_match, Mapping):
            sb_cli_total = _as_int(sb_match.get("totalTokens"))
            if sb_cli_total is not None and expected_total is not None and sb_cli_total != expected_total:
                note = f" (drops outputTokens={out_tok:,})" if without_out is not None and sb_cli_total == without_out else ""
                findings.append(_finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", f"statusBar.cliEntries[{cli_id or disp}]", f"StatusBar CLI token summary for {disp} drifts from Overall",
                                         f"StatusBar reported {sb_cli_total:,} tokens for {disp}, expected {expected_total:,}{note}.",
                                         "Ensure MenuBarController.cliTokenSummary includes outputTokens and matches main-window CLI usage.",
                                         evidence={"cli": disp, "statusBarTokens": sb_cli_total, "expectedTokens": expected_total}))

        if without_out is not None and expected_total is not None and summary_titles:
            for line in summary_titles:
                if disp.lower() not in line.lower() and (not cli_id or cli_id.lower() not in line.lower()):
                    continue
                has_expected = any(tok in line for tok in _compact_token_variants(expected_total))
                has_dropped = any(re.search(rf"(?<![0-9,]){re.escape(tok)}(?![0-9,])", line) for tok in _compact_token_variants(without_out))
                if has_dropped and not has_expected:
                    findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.summaryMenuTitles", f"MenuBarController summary for {disp} drops outputTokens",
                                             f"Summary title {line!r} reflects input-only tokens ({without_out:,}) instead of {expected_total:,} (outputTokens={out_tok:,}).",
                                             "Include outputTokens when formatting MenuBarController.cliTokenSummary active token counts.",
                                             evidence={"summaryTitle": line, "withoutOutputTokens": without_out, "expectedTokens": expected_total}))

    sidebar_badges = overall.get("sidebarBadges") if isinstance(overall.get("sidebarBadges"), Mapping) else {}
    filter_counts = goal_wb.get("filterCounts") if isinstance(goal_wb.get("filterCounts"), Mapping) else {}
    if "goalWorkStream" in sidebar_badges and goal_wb:
        badge_val = _as_int(sidebar_badges.get("goalWorkStream"))
        active_blocked = _as_int(filter_counts.get("activeAndBlocked"))
        needs_opt = _as_int(filter_counts.get("needsOptimization"))
        focus_cnt = _as_int(goal_wb.get("focusAnomalyCount"))
        valid_badges = {c for c in (active_blocked, focus_cnt, (active_blocked + needs_opt) if (active_blocked is not None and needs_opt is not None) else None) if c is not None}
        if badge_val is not None and valid_badges and badge_val not in valid_badges:
            findings.append(_finding("QA-001", "CROSS_SURFACE_DATA_DRIFT", "[FUNC_BUG]", "overall.sidebarBadges.goalWorkStream <-> goalWorkbench",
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
            findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.buttonTitle", "StatusBar buttonTitle is empty while state is populated",
                                     f"statusBar.stateKind={state_kind or 'populated'} with live telemetry, but buttonTitle is empty.",
                                     "Ensure NSStatusBarButton title updates immediately when MenuBarStatusViewState transitions to .populated.",
                                     evidence={"stateKind": state_kind or "populated", "buttonTitle": btn_title}))
        if "\ufffd" in btn_title or "\x00" in btn_title:
            findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.buttonTitle", "StatusBar buttonTitle contains garbled replacement/control characters",
                                     f"statusBar.buttonTitle={btn_title!r} contains invalid glyph encoding.",
                                     "Sanitize formatted units and use monospaced numeric symbols without truncated UTF-8 byte slicing."))

        avail_clis = [str(x.get("displayName") or x.get("id") or "") for x in ov_cli_entries if isinstance(x, Mapping) and (x.get("isAvailable") is True or (_as_int(x.get("totalTokens")) or 0) > 0)]
        if avail_clis:
            if "status unavailable" in tooltip.lower():
                findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.toolTip", "StatusBar toolTip says 'Status unavailable' while Overall has live CLI data",
                                         f"toolTip={tooltip!r}, but overall.cliEntries has available CLIs: {avail_clis}.",
                                         "Refresh statusItem.button.toolTip whenever LiveMenuBarSystemStatusProvider receives populated CLI snapshots.",
                                         evidence={"toolTip": tooltip, "availableCLIs": avail_clis}))
            for line in summary_titles:
                lower_line = line.lower()
                if "status unavailable" in lower_line:
                    findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.summaryMenuTitles", "StatusBar summary menu item stuck on 'Status unavailable' while main window has data",
                                             f"Menu item {line!r} reports unavailable despite live CLI entries {avail_clis}.",
                                             "Rebuild or update summaryMenuItems on refreshStatus() when live CLI usage arrives.",
                                             evidence={"menuTitle": line, "availableCLIs": avail_clis}))
                    break
                for cli_item in ov_cli_entries:
                    if not isinstance(cli_item, Mapping):
                        continue
                    is_av = cli_item.get("isAvailable") is True or (_as_int(cli_item.get("totalTokens")) or 0) > 0
                    disp, cid = str(cli_item.get("displayName") or "").strip(), str(cli_item.get("id") or "").strip()
                    if is_av and "unavailable" in lower_line and ((disp and disp.lower() in lower_line) or (cid and cid.lower() in lower_line)):
                        findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.summaryMenuTitles", f"StatusBar menu marks {disp or cid} unavailable while Overall shows live usage",
                                                 f"Menu item {line!r} marks {disp or cid} unavailable although overall.cliEntries reports active data.",
                                                 "Pass live usage payload for every configured AgentCLIKind into MenuBarController.cliTokenSummary.",
                                                 evidence={"menuTitle": line, "cli": disp or cid}))

        is_open = bool(status_bar.get("isPanelOpen") or status_bar.get("isPopoverOpen"))
        panel_frame = status_bar.get("panelFrame") if isinstance(status_bar.get("panelFrame"), Mapping) else None
        if is_open and panel_frame is not None:
            pw, ph = _as_float(panel_frame.get("width")) or 0.0, _as_float(panel_frame.get("height")) or 0.0
            px, py = _as_float(panel_frame.get("x")) or 0.0, _as_float(panel_frame.get("y")) or 0.0
            if pw <= 10.0 or ph <= 10.0:
                findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.panelFrame", "Open StatusBar popover panel has collapsed dimensions (<= 10pt)",
                                         f"isPanelOpen=true but panelFrame width={pw}, height={ph}.",
                                         "Compute fittingSize after hosting layout pass and enforce minimum non-zero panel content size.",
                                         evidence={"panelFrame": dict(panel_frame)}))
            scr = status_bar.get("screenVisibleFrame") if isinstance(status_bar.get("screenVisibleFrame"), Mapping) else None
            if scr is not None and pw > 10.0 and ph > 10.0:
                sx, sy = _as_float(scr.get("x")) or 0.0, _as_float(scr.get("y")) or 0.0
                sw, sh = _as_float(scr.get("width")) or 0.0, _as_float(scr.get("height")) or 0.0
                if sw > 0 and sh > 0 and (px < sx - 4 or py < sy - 4 or px + pw > sx + sw + 4 or py + ph > sy + sh + 4):
                    findings.append(_finding("QA-002", "STATUSBAR_STATE_OR_TITLE_ANOMALY", "[FUNC_BUG]", "statusBar.panelFrame", "Open StatusBar popover extends outside screen visible bounds",
                                             f"panelFrame={dict(panel_frame)} overflows screenVisibleFrame={dict(scr)}.",
                                             "Clamp NSPanel origin against screen.visibleFrame before ordering front.",
                                             evidence={"panelFrame": dict(panel_frame), "screenVisibleFrame": dict(scr)}))

    if goal_wb:
        total_goals = _as_int(goal_wb.get("totalGoalsInArray"))
        pulse_goals = _as_int(goal_wb.get("pulseGoalsCount"))
        focus_cnt = _as_int(goal_wb.get("focusAnomalyCount"))
        steady_cnt = _as_int(goal_wb.get("steadyDeliveredCount"))
        unassigned_cnt = _as_int(goal_wb.get("unassignedSessionsCount")) or 0
        all_cnt = _as_int(filter_counts.get("all"))
        active_cnt = _as_int(filter_counts.get("activeAndBlocked"))
        opt_cnt = _as_int(filter_counts.get("needsOptimization"))
        deliv_cnt = _as_int(filter_counts.get("delivered"))
        extra_bucket = 1 if unassigned_cnt > 0 else 0

        if pulse_goals is not None and total_goals is not None and pulse_goals not in {total_goals, total_goals + extra_bucket}:
            findings.append(_finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.pulseGoalsCount", "Goal Workbench pulseGoalsCount contradicts totalGoalsInArray",
                                     f"pulseGoalsCount={pulse_goals} does not match totalGoalsInArray={total_goals} (unassignedSessionsCount={unassigned_cnt}).",
                                     "Compute header pulse goal count from the same deduplicated Goal array rendered in the workbench.", evidence={"pulseGoalsCount": pulse_goals, "totalGoalsInArray": total_goals}))
        if all_cnt is not None and total_goals is not None and all_cnt != total_goals:
            findings.append(_finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.filterCounts.all", "Goal Workbench 'all' filter chip count disagrees with totalGoalsInArray",
                                     f"filterCounts['all']={all_cnt} != totalGoalsInArray={total_goals}.",
                                     "Compute filterCounts['all'] directly from the active cohort's goal list.", evidence={"filterAll": all_cnt, "totalGoalsInArray": total_goals}))
        if focus_cnt is not None and steady_cnt is not None and total_goals is not None:
            bucket_sum = focus_cnt + steady_cnt
            if bucket_sum != total_goals and (bucket_sum + extra_bucket) != total_goals:
                findings.append(_finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.buckets", "Goal Workbench focus + steadyDelivered partition does not conserve totalGoalsInArray",
                                         f"focusAnomalyCount ({focus_cnt}) + steadyDeliveredCount ({steady_cnt}) = {bucket_sum}, expected {total_goals}.",
                                         "Ensure every goal in totalGoalsInArray lands in exactly one tier without double counting or dropping items.",
                                         evidence={"focusAnomalyCount": focus_cnt, "steadyDeliveredCount": steady_cnt, "totalGoalsInArray": total_goals}))
        if total_goals is not None and active_cnt is not None and opt_cnt is not None and deliv_cnt is not None and (active_cnt > total_goals or opt_cnt > total_goals or deliv_cnt > total_goals or (active_cnt + deliv_cnt) > total_goals):
            findings.append(_finding("QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.filterCounts", "Goal Workbench sub-filter counts exceed totalGoalsInArray or overlap mutually exclusive states",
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
            findings.append(_finding(
                "QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.focusAnomalyGoals",
                "Focus anomaly bucket retains already-delivered/completed goals",
                f"Terminal goals still pinned in focus anomaly bucket: {stale_focus}.",
                "Demote terminal goals without active unresolved anomalies into the steady/delivered collapsible group.",
                evidence={"staleFocusGoals": stale_focus},
            ))

        sel_filter = str(goal_wb.get("selectedFilter") or "").strip()
        vis_cnt = _as_int(goal_wb.get("visibleGoalsCount"))
        if sel_filter and sel_filter in filter_counts and vis_cnt is not None:
            exp_vis = _as_int(filter_counts.get(sel_filter))
            if exp_vis is not None and vis_cnt != exp_vis:
                findings.append(_finding(
                    "QA-003", "GOAL_STREAM_INVARIANT_MISMATCH", "[FUNC_BUG]", "goalWorkbench.selectedFilter",
                    f"Selected Goal filter {sel_filter!r} did not update visible goal rows",
                    f"selectedFilter={sel_filter!r} expects {exp_vis} rows from filterCounts, but visibleGoalsCount={vis_cnt}.",
                    "Recompute filteredGoalItems when selectedFilter state changes instead of caching stale row slices.",
                    evidence={"selectedFilter": sel_filter, "expectedVisible": exp_vis, "visibleGoalsCount": vis_cnt},
                ))

    for path_key, text_val in _iter_text_leaves(state):
        if not text_val:
            continue
        fmt_m = FORMAT_SPECIFIER_RE.search(text_val)
        if fmt_m:
            findings.append(_finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", path_key, f"Uninterpolated format specifier {fmt_m.group(0)!r} leaked into UI/state text",
                                     f"{path_key} contains raw format placeholder {fmt_m.group(0)!r} in {text_val!r}.",
                                     "Use String(localized:) / String(format:) with matching argument types instead of raw printf templates.",
                                     evidence={"field": path_key, "token": fmt_m.group(0), "value": text_val[:160]}))
            continue
        nan_m = NAN_OR_RAW_VALUE_RE.search(text_val)
        if nan_m:
            findings.append(_finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", path_key, f"Invalid numeric/null literal {nan_m.group(0)!r} leaked into UI/state text",
                                     f"{path_key} contains {nan_m.group(0)!r} in {text_val!r}.",
                                     "Guard zero-denominator ratios (value.isFinite) and nil optionals with explicit '—' placeholders.",
                                     evidence={"field": path_key, "token": nan_m.group(0), "value": text_val[:160]}))
            continue
        l10n_m = RAW_L10N_KEY_RE.search(text_val)
        if l10n_m and not path_key.endswith("accessibilityIdentifier"):
            findings.append(_finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", path_key, f"Raw localization key {l10n_m.group(0)!r} leaked into rendered text",
                                     f"{path_key} exposes raw key {l10n_m.group(0)!r} in {text_val!r}.",
                                     "Resolve localization keys against Bundle.module Localizable.xcstrings with a human-readable fallback.",
                                     evidence={"field": path_key, "token": l10n_m.group(0), "value": text_val[:160]}))

    interactions = state.get("interactionLog") if isinstance(state.get("interactionLog"), list) else []
    for idx, item in enumerate(interactions):
        if isinstance(item, Mapping) and item.get("changed") is False and not bool(item.get("allowNoOp", False)):
            act_name, target = str(item.get("action") or f"step-{idx}"), str(item.get("target") or "control")
            findings.append(_finding("QA-004", "DEAD_INTERACTION_OR_FORMAT_LEAK", "[FUNC_BUG]", f"interactionLog[{idx}]", f"Dead interaction: {act_name} on {target} produced zero state change",
                                     f"Action {act_name!r} targeting {target!r} left state unchanged (before={item.get('before')!r}, after={item.get('after')!r}).",
                                     "Wire control action/notification observer to mutate store state or disable inert controls.", evidence=dict(item)))

    return findings


def _discover_pngs(screenshots_dir: Path | None, explicit_pngs: Iterable[str] = ()) -> list[Path]:
    found, seen = [], set()
    candidates: list[Path] = []
    for raw in explicit_pngs:
        p = Path(raw).expanduser()
        if p.is_file() and p.suffix.lower() == ".png":
            candidates.append(p)
        elif p.is_dir():
            candidates.extend(sorted(p.rglob("*.png")))
    if screenshots_dir and screenshots_dir.is_dir():
        candidates.extend(sorted(screenshots_dir.rglob("*.png")))
    for item in candidates:
        if item.is_file():
            rp = item.resolve()
            if rp not in seen:
                seen.add(rp)
                found.append(item)
    return found


def run_designer_bridge(
    png_files: list[Path], *, persona: str = "compact", geometry_json: str | None = None, vision_mock_response: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Invoke skills/my-designer/scripts/verify_design_cases.py on captured screenshots/geometry."""
    meta: dict[str, Any] = {"invoked": False, "verifier": str(DESIGNER_VERIFY_SCRIPT), "images_checked": [str(p) for p in png_files], "persona": persona, "checks": {}}
    findings: list[dict[str, Any]] = []
    if not DESIGNER_VERIFY_SCRIPT.is_file():
        meta["error"] = f"my-designer verifier not found: {DESIGNER_VERIFY_SCRIPT}"
        return findings, meta

    if png_files:
        meta["invoked"] = True
        ws_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "check-whitespace-ratio", "--persona", persona, *[str(p) for p in png_files]]
        proc = subprocess.run(ws_cmd, capture_output=True, text=True, check=False, timeout=30)
        ws_payload = json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {"ok": proc.returncode == 0}
        meta["checks"]["whitespace_ratio"] = {"ok": bool(ws_payload.get("ok", proc.returncode == 0)), "returncode": proc.returncode, "errors": ws_payload.get("errors", []), "metrics": ws_payload.get("metrics", [])}
        for err in ws_payload.get("errors") or []:
            findings.append(_finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", "screenshots",
                                     "my-designer check-whitespace-ratio flagged excessive contiguous dead space", str(err),
                                     "Tighten container height/spacing or switch layout density per my-designer breathing-and-whitespace rules.",
                                     evidence={"persona": persona, "error": str(err)}))

        if vision_mock_response:
            v_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "vision-audit", "--platform", "desktop", "--mock-response", vision_mock_response, *[arg for p in png_files for arg in ("--image", str(p))]]
            v_proc = subprocess.run(v_cmd, capture_output=True, text=True, check=False, timeout=30)
            v_payload = json.loads(v_proc.stdout) if v_proc.stdout.strip().startswith("{") else {"ok": v_proc.returncode == 0}
            meta["checks"]["vision_audit"] = {"ok": bool(v_payload.get("ok", v_proc.returncode == 0)), "returncode": v_proc.returncode}
            if not v_payload.get("ok", v_proc.returncode == 0):
                for res in v_payload.get("results") or []:
                    for defect in res.get("defects") or []:
                        findings.append(_finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", str(res.get("image") or "screenshots"),
                                                 f"my-designer vision-audit {defect.get('severity', 'P1')} {defect.get('category', 'visual')} defect",
                                                 str(defect.get("description") or "Visual defect detected"),
                                                 "Resolve visual alignment/overlap/clipping defect via my-designer Visual Traceback.", evidence=dict(defect)))

    if geometry_json:
        geom_path = Path(geometry_json).expanduser()
        meta["invoked"] = True
        g_cmd = [sys.executable, str(DESIGNER_VERIFY_SCRIPT), "audit-geometry", "--platform", "desktop", str(geom_path)]
        g_proc = subprocess.run(g_cmd, capture_output=True, text=True, check=False, timeout=20)
        g_payload = json.loads(g_proc.stdout) if g_proc.stdout.strip().startswith("{") else {"ok": g_proc.returncode == 0}
        meta["checks"]["audit_geometry"] = {"ok": bool(g_payload.get("ok", g_proc.returncode == 0)), "returncode": g_proc.returncode, "errors": g_payload.get("errors", [])}
        for err in g_payload.get("errors") or []:
            findings.append(_finding("QA-005", "UI_DESIGNER_BRIDGE_DEFECT", "[UI_DEFECT]", str(geom_path),
                                     "my-designer audit-geometry detected AABB collision or bounds overflow", str(err),
                                     "Eliminate overlapping leaf frames or clipped fixed-width containers per my-designer navigation-evidence-contract.",
                                     evidence={"geometryJson": str(geom_path), "error": str(err)}))

    return findings, meta


def _synthetic_dead_space_png(width: int = 400, height: int = 500, header_rows: int = 60) -> bytes:
    rows = [
        b"\x00" + (b"".join(bytes(((x * 7 + y * 13) % 200 + 30, 90, 160, 255)) for x in range(width)) if y < header_rows else b"\x18\x1a\x20\xff" * width)
        for y in range(height)
    ]
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", binascii.crc32(tag + body) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"".join(rows), 6)) + chunk(b"IEND", b"")


def command_list_rules(_args: argparse.Namespace) -> int:
    print(json.dumps({"ok": True, "skill": "apple-qa-explorer", "rule_count": len(RULES), "rules": list(RULES), "reference": RULES_REFERENCE_DRAWER}, ensure_ascii=False, indent=2))
    return 0


def command_inspect_app(args: argparse.Namespace) -> int:
    app_name = (args.app or "AIDash").strip() or "AIDash"
    actions_dispatched: list[dict[str, Any]] = []
    if getattr(args, "trigger_actions", False) and not args.state_file and args.spec_json is None:
        for cmd_name in ("snapshot", "open_statusbar", "render_live_surfaces", "close_statusbar"):
            actions_dispatched.append(post_app_qa_command(app_name, cmd_name))
        time.sleep(0.25)

    try:
        explicit_state, state_source = _load_json_source(args.state_file, args.spec_json)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "app": app_name, "error": str(exc), "reference": RULES_REFERENCE_DRAWER}, ensure_ascii=False, indent=2))
        return 2

    ax_snapshot: dict[str, Any] | None = None
    if explicit_state is not None:
        state = dict(explicit_state)
    else:
        default_path = default_state_file_for_app(app_name)
        if default_path.is_file():
            try:
                loaded = json.loads(default_path.read_text(encoding="utf-8"))
                state, state_source = (dict(loaded) if isinstance(loaded, dict) else {}), str(default_path)
            except (OSError, json.JSONDecodeError) as exc:
                print(json.dumps({"ok": False, "app": app_name, "error": f"invalid default state file {default_path}: {exc}"}, ensure_ascii=False, indent=2))
                return 2
        else:
            state, state_source = {}, "live-ax-only"
        if not getattr(args, "no_ax", False):
            ax_snapshot = query_macos_ax_snapshot(app_name)
            state.setdefault("axSnapshot", ax_snapshot)
            if not state.get("overall") and not ax_snapshot.get("running"):
                print(json.dumps({
                    "ok": False, "app": app_name,
                    "error": f"No runtime state file at {default_path} and process {app_name!r} is not running in System Events.",
                    "hint": "Launch the app or pass --state-file <json> / --spec-json <json> for offline inspection.",
                    "reference": RULES_REFERENCE_DRAWER,
                }, ensure_ascii=False, indent=2))
                return 2

    func_findings = audit_runtime_state(state)
    ui_findings: list[dict[str, Any]] = []
    designer_bridge: dict[str, Any] = {"invoked": False}
    screenshots_dir = (
        Path(args.screenshots_dir).expanduser() if getattr(args, "screenshots_dir", None)
        else (default_screenshots_dir_for_app(app_name) if explicit_state is None else None)
    )
    temp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
    try:
        explicit_pngs = list(getattr(args, "screenshots", None) or [])
        if getattr(args, "synthetic_dead_space_png", False):
            temp_dir_obj = tempfile.TemporaryDirectory(prefix="apple-qa-synth-")
            synth_png = Path(temp_dir_obj.name) / "synthetic-dead-space.png"
            synth_png.write_bytes(_synthetic_dead_space_png())
            explicit_pngs.append(str(synth_png))
        if getattr(args, "sim_udid", None) and screenshots_dir is not None:
            sim_shot = capture_simulator_screenshot(args.sim_udid, screenshots_dir / f"sim-{args.sim_udid}.png")
            if sim_shot.get("ok"):
                explicit_pngs.append(sim_shot["path"])
        if getattr(args, "with_designer", False):
            pngs = _discover_pngs(screenshots_dir, explicit_pngs)
            ui_findings, designer_bridge = run_designer_bridge(
                pngs,
                persona=getattr(args, "persona", "compact") or "compact",
                geometry_json=getattr(args, "geometry_json", None),
                vision_mock_response=getattr(args, "vision_mock_response", None),
            )
    finally:
        if temp_dir_obj is not None:
            temp_dir_obj.cleanup()

    all_findings = func_findings + ui_findings
    counts_by_rule: dict[str, int] = {}
    for item in all_findings:
        rid = str(item.get("rule_id", "UNKNOWN"))
        counts_by_rule[rid] = counts_by_rule.get(rid, 0) + 1

    ok = len(all_findings) == 0
    payload: dict[str, Any] = {
        "ok": ok, "app": app_name, "state_source": state_source,
        "functional_bug_count": len(func_findings), "ui_defect_count": len(ui_findings),
        "total_findings": len(all_findings), "counts_by_rule": counts_by_rule,
        "findings": all_findings, "designer_bridge": designer_bridge, "reference": RULES_REFERENCE_DRAWER,
    }
    if actions_dispatched:
        payload["actions_dispatched"] = actions_dispatched
    if ax_snapshot is not None:
        payload["ax_summary"] = {
            "running": bool(ax_snapshot.get("running")),
            "window_count": len(ax_snapshot.get("windows") or []),
            "menubar_item_count": len(ax_snapshot.get("menuBarItems") or []),
        }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 2 if (not ok and getattr(args, "strict", False)) else 0


def command_snapshot(args: argparse.Namespace) -> int:
    app_name = (args.app or "AIDash").strip() or "AIDash"
    notif = None
    if not getattr(args, "offline", False):
        notif = post_app_qa_command(app_name, "snapshot")
        if getattr(args, "render_surfaces", False):
            post_app_qa_command(app_name, "render_live_surfaces")
        time.sleep(0.15)
    state_path = Path(args.state_file).expanduser() if getattr(args, "state_file", None) else default_state_file_for_app(app_name)
    state_data = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else None
    if not isinstance(state_data, dict):
        state_data = None
    ax = query_macos_ax_snapshot(app_name) if not getattr(args, "offline", False) else {"running": False, "windows": [], "menuBarItems": []}
    out_payload: dict[str, Any] = {
        "ok": bool(state_data is not None or ax.get("running")),
        "app": app_name, "state_file": str(state_path) if state_path.is_file() else None,
        "has_runtime_state": state_data is not None, "ax": ax,
    }
    if notif is not None:
        out_payload["notification"] = notif
    if state_data is not None:
        out_payload["runtime_state_keys"] = sorted(state_data.keys())
        out_payload["runtime_state"] = state_data
    if getattr(args, "out", None):
        out_file = Path(args.out).expanduser()
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps(out_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out_payload, ensure_ascii=False, indent=2))
    return 0 if out_payload["ok"] else 2


def command_act(args: argparse.Namespace) -> int:
    app_name = (args.app or "AIDash").strip() or "AIDash"
    cmd_name, extra = args.action.strip(), {}
    if ":" in cmd_name:
        cmd_name, val = [part.strip() for part in cmd_name.split(":", 1)]
        key = {"select_section": "section", "select_goal_filter": "filter", "expand_goal": "goal_id"}.get(cmd_name, "target")
        extra[key] = val
    for attr, key in (("section", "section"), ("goal_filter", "filter"), ("goal_id", "goal_id")):
        if getattr(args, attr, None):
            extra[key] = getattr(args, attr)
    res = {"ok": True, "dry_run": True, "app": app_name, "cmd": cmd_name, "params": extra} if getattr(args, "dry_run", False) else post_app_qa_command(app_name, cmd_name, extra)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 2


def command_explore(args: argparse.Namespace) -> int:
    app_name = (args.app or "AIDash").strip() or "AIDash"
    steps = (
        ("select_section", {"section": "overview"}), ("select_section", {"section": "goalWorkStream"}),
        ("select_goal_filter", {"filter": "activeAndBlocked"}), ("select_goal_filter", {"filter": "all"}),
        ("open_statusbar", None), ("render_live_surfaces", None), ("snapshot", None), ("close_statusbar", None),
    )
    if not args.state_file and args.spec_json is None and not getattr(args, "dry_run", False):
        for cmd_name, extra in steps:
            post_app_qa_command(app_name, cmd_name, extra)
            time.sleep(0.08)
    args.trigger_actions = False
    return command_inspect_app(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="apple_qa_explorer.py",
        description="Drive macOS/iOS apps via AX + introspection hooks, audit QA-001..QA-005 bugs, and bridge screenshots to my-designer.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)
    p_rules = sub.add_parser("list-rules", help="List deterministic QA-001..QA-005 bug & UI bridge rules")
    p_rules.add_argument("--json", action="store_true", help="Emit JSON output (default)")
    p_rules.set_defaults(func=command_list_rules)

    def add_inspect_flags(target: argparse.ArgumentParser) -> None:
        target.add_argument("--app", default="AIDash", help="Target macOS application name (default: AIDash)")
        target.add_argument("--state-file", default=None, help="Offline or captured qa-runtime-state.json path")
        target.add_argument("--spec-json", default=None, help="Inline JSON or file path for deterministic offline audit")
        target.add_argument("--trigger-actions", action="store_true", help="Dispatch snapshot/statusbar/render commands before auditing")
        target.add_argument("--no-ax", action="store_true", help="Skip live System Events AX query")
        target.add_argument("--with-designer", action="store_true", help="Bridge screenshots/geometry into my-designer verify_design_cases.py")
        target.add_argument("--persona", default="compact", choices=["compact", "default", "breathing"], help="my-designer whitespace persona")
        target.add_argument("--screenshots-dir", default=None, help="Directory of PNG surface screenshots to pass to my-designer")
        target.add_argument("--screenshot", dest="screenshots", action="append", default=None, help="Explicit PNG screenshot path (repeatable)")
        target.add_argument("--geometry-json", default=None, help="Optional geometry JSON path for my-designer audit-geometry")
        target.add_argument("--vision-mock-response", default=None, help="Optional deterministic mock JSON for my-designer vision-audit")
        target.add_argument("--synthetic-dead-space-png", action="store_true", help="Generate deterministic high-dead-space PNG fixture to self-test QA-005 bridge")
        target.add_argument("--sim-udid", default=None, help="Optional iOS Simulator UDID (or 'booted') to capture via xcrun simctl io")
        target.add_argument("--json", action="store_true", help="Emit structured JSON report")
        target.add_argument("--strict", action="store_true", help="Exit with code 2 when any finding is detected")

    p_inspect = sub.add_parser("inspect-app", aliases=["audit-bugs"], help="Inspect live app or runtime state JSON for QA-001..QA-005 bugs")
    add_inspect_flags(p_inspect)
    p_inspect.set_defaults(func=command_inspect_app)

    p_snap = sub.add_parser("snapshot", help="Capture AX tree + runtime introspection state JSON without cursor hijack")
    p_snap.add_argument("--app", default="AIDash", help="Target macOS application name")
    p_snap.add_argument("--state-file", default=None, help="Explicit runtime state file path")
    p_snap.add_argument("--render-surfaces", action="store_true", help="Also request live PNG surface rendering")
    p_snap.add_argument("--offline", action="store_true", help="Read existing state file without querying AX or posting notifications")
    p_snap.add_argument("--out", default=None, help="Optional output file path for combined snapshot JSON")
    p_snap.add_argument("--json", action="store_true", help="Emit JSON output")
    p_snap.set_defaults(func=command_snapshot)

    p_act = sub.add_parser("act", help="Send a single non-intrusive background action to the target macOS app")
    p_act.add_argument("--app", default="AIDash", help="Target macOS application name")
    p_act.add_argument("--action", required=True, help="Action name, e.g. open_statusbar, close_statusbar, select_section:goalWorkStream")
    p_act.add_argument("--section", default=None, help="Section identifier when --action select_section")
    p_act.add_argument("--goal-filter", default=None, help="Filter identifier when --action select_goal_filter")
    p_act.add_argument("--goal-id", default=None, help="Goal identifier when --action expand_goal")
    p_act.add_argument("--dry-run", action="store_true", help="Validate and print notification payload without posting")
    p_act.add_argument("--json", action="store_true", help="Emit JSON output")
    p_act.set_defaults(func=command_act)

    p_explore = sub.add_parser("explore", help="Walk sections, filters, and StatusBar non-intrusively, then run full QA + optional designer audit")
    add_inspect_flags(p_explore)
    p_explore.add_argument("--dry-run", action="store_true", help="Skip live notification dispatch during offline exploration")
    p_explore.set_defaults(func=command_explore)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
