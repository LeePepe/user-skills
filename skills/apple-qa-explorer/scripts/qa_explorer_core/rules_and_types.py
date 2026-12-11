"""Shared rule metadata, scalar parsing, and finding construction for apple-qa-explorer."""
from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

RULES: tuple[dict[str, Any], ...] = (
    {"rule_id": "QA-001", "code": "CROSS_SURFACE_DATA_DRIFT", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["overall", "statusBar", "goalWorkbench"], "summary": "Cross-surface token totals, CLI outputTokens sums, CPU/CLI health, or sidebar Goal badges drift from ground-truth workspace state."},
    {"rule_id": "QA-002", "code": "STATUSBAR_STATE_OR_TITLE_ANOMALY", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["statusBar"], "summary": "MenuBar buttonTitle is empty/garbled while populated, tooltip/menu claims 'Status unavailable' despite live CLI data, or open panel bounds are <=10pt / off-screen."},
    {"rule_id": "QA-003", "code": "GOAL_STREAM_INVARIANT_MISMATCH", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["goalWorkbench"], "summary": "Goal Workbench pulse/filter/bucket counts contradict totalGoalsInArray, focus anomaly bucket retains terminal goals, or filter switching fails to update state."},
    {"rule_id": "QA-004", "code": "DEAD_INTERACTION_OR_FORMAT_LEAK", "kind": "[FUNC_BUG]", "severity": "high", "surfaces": ["overall", "goalWorkbench", "statusBar", "axSnapshot", "interactionLog"], "summary": "Rendered text or snapshot leaks NaN/inf/null/undefined, raw printf/Objective-C format specifiers, raw localization keys, or dead zero-delta interactions."},
    {"rule_id": "QA-005", "code": "UI_DESIGNER_BRIDGE_DEFECT", "kind": "[UI_DEFECT]", "severity": "high", "surfaces": ["screenshots", "geometry", "runtimeLogs", "platformScores"], "summary": "my-designer bridge detected dead-space, collision, clipping, or visual defects, or runtime console logs / worst_of_platforms vetoed a clean screenshot."},
    {"rule_id": "QA-006", "code": "UI_PERF_HITCH_AND_REDRAW_STORM", "kind": "[PERF_BUG]", "severity": "high", "surfaces": ["perfMetrics", "scrollTrace", "interactionLog"], "summary": "Scroll/transition frames hitch, UI actions exceed latency or main-thread budgets, or view-body work redraws excessively."},
    {"rule_id": "QA-007", "code": "BEHAVIOR_STATE_MACHINE_DESYNC", "kind": "[BEHAVIOR_BUG]", "severity": "high", "surfaces": ["navigationState", "loadingState", "selectionState", "overall", "goalWorkbench", "statusBar"], "summary": "Loading, empty/error, or navigation/selection state contradicts rendered data and detail context."},
    {"rule_id": "QA-008", "code": "INTERACTION_CLOSED_LOOP_FAILURE", "kind": "[INTERACTION_BUG]", "severity": "high", "surfaces": ["interactionLog", "axSnapshot", "focusState", "scrollState"], "summary": "Toggle round-trips, scroll anchors, scroll movement, hit targets, or focus reachability fail their closed-loop contract."},
    {"rule_id": "QA-009", "code": "FIRST_TIME_DISCOVERABILITY_OR_UNDERSTATED_CONTROL", "kind": "[DISCOVERABILITY_BUG]", "severity": "high", "surfaces": ["discoverabilityAudit", "firstTimeObservation", "controls", "axSnapshot"], "summary": "No-Walkthrough silent cold-start audit caught interactive controls disguised as static labels/captions, >3s first-time signifier hesitation, or coach-mark/walkthrough crutches."},
)

FORMAT_SPECIFIER_RE = re.compile(r"%(?:\d+\$)?[-+#0 ]*\d*(?:\.\d+)?(?:ll|l|hh|h|z|t)?[dDuUxXoOfFeEgGcCsSpa@]")
NAN_OR_RAW_VALUE_RE = re.compile(r"(?<![A-Za-z0-9_/-])(?:NaN|-?inf|-?Infinity|null|undefined|\(null\)|<null>)(?![A-Za-z0-9_/-])")
RAW_L10N_KEY_RE = re.compile(r"\b(?:menubar|dashboard|workbench|statusbar)\.[a-z][A-Za-z0-9_.-]{2,}\b")
TERMINAL_GOAL_STATES = frozenset({"done", "completed", "delivered", "merged", "closed", "archived", "cancelled", "canceled"})
IGNORED_TEXT_KEYS = frozenset({
    "id", "selectedSection", "selectedFilter", "selectedCohortID", "stateKind",
    "coverageStatus", "badgeMetricPreference", "memoryPressure", "health", "action",
    "target", "schema", "runtimeLogs", "consoleLogs", "consoleErrors", "agenticSteps",
    "iosAgenticSteps", "platformScores", "platform_scores", "compressedTree", "accessibilityTree",
    "discoverabilityAudit", "firstTimeObservation", "controls",
    "affordanceStyle", "affordanceSignifier", "signifierKind",
    "blankSurfaceProbe", "keyboardCornerProbe", "qaMatrixAudit",
    "statusBarContrastProbe", "flightABProbe",
})


def as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(round(value))
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip().replace(",", "")):
        return int(value.strip().replace(",", ""))
    return None


def as_float(value: Any) -> float | None:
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


def compact_token_variants(tokens: int) -> tuple[str, ...]:
    variants = {str(tokens), f"{tokens:,}"}
    if abs(tokens) >= 1_000_000:
        variants.update({f"{tokens / 1_000_000:.1f}M", f"{round(tokens / 1_000_000)}M"})
    if abs(tokens) >= 1_000:
        variants.update({f"{tokens / 1_000:.1f}K", f"{tokens / 1_000:.1f}k", f"{round(tokens / 1_000)}K", f"{round(tokens / 1_000)}k"})
    return tuple(sorted(variants))


def finding(rule_id: str, code: str, kind: str, surface: str, title: str, detail: str, remediation: str, *, severity: str = "high", evidence: Mapping[str, Any] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"rule_id": rule_id, "code": code, "kind": kind, "severity": severity, "surface": surface, "title": title, "detail": detail, "remediation": remediation}
    if evidence:
        item["evidence"] = dict(evidence)
    return item


def iter_text_leaves(value: Any, prefix: str = "") -> Iterable[tuple[str, str]]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            name = str(key)
            if name not in IGNORED_TEXT_KEYS:
                yield from iter_text_leaves(child, f"{prefix}.{name}" if prefix else name)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from iter_text_leaves(child, f"{prefix}[{index}]")
    elif isinstance(value, str):
        yield prefix, value


def load_json_source(state_file: str | None, spec_json: str | None) -> tuple[dict[str, Any] | None, str | None]:
    import json
    from pathlib import Path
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
