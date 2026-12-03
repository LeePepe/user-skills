"""Deterministic UI performance, behavior, and interaction closed-loop gates."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .rules_and_types import as_float, as_int, finding
from .state_auditor import normalize_runtime_state


def _perf_record(rule: str, surface: str, title: str, detail: str, remediation: str, evidence: Mapping[str, Any]) -> dict[str, Any]:
    metadata = {
        "QA-006": ("UI_PERF_HITCH_AND_REDRAW_STORM", "[PERF_BUG]"),
        "QA-007": ("BEHAVIOR_STATE_MACHINE_DESYNC", "[BEHAVIOR_BUG]"),
        "QA-008": ("INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]"),
        "QA-009": ("FIRST_TIME_DISCOVERABILITY_OR_UNDERSTATED_CONTROL", "[DISCOVERABILITY_BUG]"),
    }
    code, kind = metadata[rule]
    return finding(rule, code, kind, surface, title, detail, remediation, evidence=evidence)


def _perf_number(source: Mapping[str, Any], key: str) -> float | None:
    return as_float(source.get(key))


def _perf_entries(value: Any) -> list[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        if any(key in value for key in ("latencyMs", "durationMs", "mainThreadBlockedMs")):
            return [value]
        return [{"action": key, "latencyMs": item} for key, item in value.items() if as_float(item) is not None]
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def _perf_trace_sources(value: Any) -> list[tuple[str, Mapping[str, Any]]]:
    if isinstance(value, Mapping):
        return [("scrollTrace", value)]
    if isinstance(value, list):
        return [(f"scrollTrace[{index}]", item) for index, item in enumerate(value) if isinstance(item, Mapping)]
    return []


def audit_perf_metrics(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit frame budgets, action latency, main-thread stalls, and redraw storms."""
    findings: list[dict[str, Any]] = []
    metrics = state.get("perfMetrics") if isinstance(state.get("perfMetrics"), Mapping) else {}
    sources = [("perfMetrics", metrics), *_perf_trace_sources(state.get("scrollTrace"))]
    seen: set[tuple[str, str]] = set()

    def threshold(key: str, limit: float, title: str, remediation: str) -> None:
        for surface, source in sources:
            value = _perf_number(source, key)
            if value is not None and value > limit and (surface, key) not in seen:
                seen.add((surface, key))
                findings.append(_perf_record("QA-006", surface, title, f"{surface}.{key}={value:g} exceeds the {limit:g} budget.", remediation, {key: value, "limit": limit}))

    for surface, source in sources:
        value = as_int(source.get("hitchCount"))
        if value is not None and value > 0 and (surface, "hitchCount") not in seen:
            seen.add((surface, "hitchCount"))
            findings.append(_perf_record("QA-006", surface, "Scroll or transition hitch detected", f"{surface}.hitchCount={value} is non-zero.", "Remove the frame-time spike from the scroll/transition path and verify at the target refresh rate.", {"hitchCount": value}))
    threshold("hitchRateMsPerSec", 5.0, "Scroll hitch-rate budget exceeded", "Reduce work performed during scrolling or transitions so hitchRateMsPerSec stays at or below 5.0.")
    threshold("droppedFramePct", 5.0, "Dropped-frame budget exceeded", "Reduce main-thread work and verify dropped frames remain at or below 5%.")
    for surface, source in sources:
        target_fps = as_int(source.get("targetFps")) or as_int(metrics.get("targetFps")) or 60
        frame_limit = 8.33 if target_fps == 120 else 16.67
        frame_time = _perf_number(source, "p95FrameTimeMs")
        if frame_time is not None and frame_time > frame_limit:
            findings.append(_perf_record("QA-006", surface, f"p95 frame time exceeds {target_fps}Hz budget", f"{surface}.p95FrameTimeMs={frame_time:g} exceeds {frame_limit:g}ms.", "Keep p95 frame time within this source's display refresh budget.", {"p95FrameTimeMs": frame_time, "targetFps": target_fps, "limit": frame_limit}))
    threshold("mainThreadBlockedMs", 100.0, "Main-thread block budget exceeded", "Avoid synchronous I/O and long-running work on the main actor during UI actions.")
    threshold("viewBodyEvaluationsPerAction", 40.0, "View-body redraw storm detected", "Break observation or geometry feedback loops and scope invalidation to the changed row.")

    threshold("redundantStateMutations", 0.0, "Redundant state mutations detected", "Remove timer/observation feedback loops that mutate identical state repeatedly.")

    latency_entries = _perf_entries(metrics.get("actionLatencies"))
    interactions = state.get("interactionLog") if isinstance(state.get("interactionLog"), list) else []
    for index, item in enumerate(latency_entries):
        if item.get("ok") is False or item.get("latencySource") == "notification_roundtrip":
            continue
        latency = as_float(item.get("latencyMs"))
        if latency is None:
            latency = as_float(item.get("durationMs"))
        blocked = as_float(item.get("mainThreadBlockedMs"))
        if latency is not None and latency > 250.0:
            findings.append(_perf_record("QA-006", f"perfMetrics.actionLatencies[{index}]", "Action-to-paint latency budget exceeded", f"Measured latencyMs={latency:g}ms exceeds 250ms.", "Keep action-to-paint latency at or below 250ms and avoid blocking the UI actor.", {"latencyMs": latency, "action": item.get("action")}))
        if blocked is not None and blocked > 100.0:
            findings.append(_perf_record("QA-006", f"perfMetrics.actionLatencies[{index}]", "Action main-thread block exceeded budget", f"mainThreadBlockedMs={blocked:g}ms exceeds 100ms.", "Remove synchronous work from the action handler.", {"mainThreadBlockedMs": blocked, "action": item.get("action")}))
    for index, item in enumerate(interactions):
        if not isinstance(item, Mapping) or item.get("ok") is False or item.get("latencySource") == "notification_roundtrip" or item in latency_entries:
            continue
        latency = as_float(item.get("latencyMs"))
        if latency is None:
            latency = as_float(item.get("durationMs"))
        blocked = as_float(item.get("mainThreadBlockedMs"))
        if latency is not None and latency > 250.0:
            findings.append(_perf_record("QA-006", f"interactionLog[{index}]", "Interaction latency budget exceeded", f"Action {item.get('action', '<unknown>')!r} took {latency:g}ms (>250ms).", "Measure and reduce the action-to-paint path before shipping.", {"latencyMs": latency, "action": item.get("action")}))
        if blocked is not None and blocked > 100.0:
            findings.append(_perf_record("QA-006", f"interactionLog[{index}]", "Interaction main-thread block exceeded budget", f"Action {item.get('action', '<unknown>')!r} blocked the main thread for {blocked:g}ms.", "Move blocking work off the main actor and preserve cancellation.", {"mainThreadBlockedMs": blocked, "action": item.get("action")}))
    return findings


def _behavior_section(state: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = state.get(name)
    return value if isinstance(value, Mapping) else {}


def audit_behavior_state_machine(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit loading, empty/error, and navigation/selection state-machine invariants."""
    state = normalize_runtime_state(state)
    findings: list[dict[str, Any]] = []
    surfaces = [(name, _behavior_section(state, name)) for name in ("loadingState", "overall", "goalWorkbench", "statusBar", "selectionState", "navigationState")]
    surfaces.append(("state", state))
    populated = any(source.get("dataLoaded") is True or (as_int(source.get("totalGoalsInArray")) or 0) > 0 or bool(source.get("cliEntries")) for _, source in surfaces)
    for surface, source in surfaces:
        loading_flag = source.get("isLoading") is True or str(source.get("stateKind") or "").lower() == "loading"
        elapsed = as_float(source.get("loadingElapsedMs"))
        if loading_flag and ((elapsed is not None and elapsed > 5000.0) or populated):
            findings.append(_perf_record("QA-007", surface, "Loading state is stuck after data arrived", f"loading is active with elapsed={elapsed}ms and populated={populated}.", "Transition loading to content/error when data arrives and cap skeleton lifetime at 5 seconds.", {"isLoading": True, "loadingElapsedMs": elapsed, "dataPopulated": populated}))
        visible_number = as_int(source.get("visibleItemCount"))
        empty_visible = source.get("isEmptyStateVisible") is True
        content_visible = source.get("isContentVisible") is True
        error_visible = source.get("errorBannerVisible") is True
        status_value = str(source.get("status") or "").lower()
        error_message = str(source.get("errorMessage") or "").strip()
        if empty_visible and ((visible_number is not None and visible_number > 0) or content_visible):
            findings.append(_perf_record("QA-007", surface, "Empty state contradicts visible content", f"isEmptyStateVisible=true with visibleItemCount={visible_number} and isContentVisible={content_visible}.", "Derive empty and content visibility from the same local collection.", {"visibleItemCount": visible_number, "isEmptyStateVisible": True, "isContentVisible": content_visible}))
        elif content_visible and visible_number == 0:
            findings.append(_perf_record("QA-007", surface, "Content visibility contradicts empty item count", "isContentVisible=true while visibleItemCount=0.", "Derive content visibility and count from one rendered collection snapshot.", {"visibleItemCount": 0, "isContentVisible": True}))
        if error_visible and status_value in {"ok", "healthy"} and not error_message:
            findings.append(_perf_record("QA-007", surface, "Error banner contradicts healthy status", f"errorBannerVisible=true with status={status_value!r} and no error message.", "Clear the error banner when recovery succeeds.", {"status": status_value, "errorMessage": error_message}))
        if visible_number == 0 and not loading_flag and not empty_visible and not error_visible:
            findings.append(_perf_record("QA-007", surface, "Blank viewport has no state explanation", "visibleItemCount=0 while loading, empty, and error states are all hidden.", "Render a meaningful empty/error state or restore content.", {"visibleItemCount": 0}))

    nav = _behavior_section(state, "navigationState")
    selection = _behavior_section(state, "selectionState")
    detail = _behavior_section(state, "detailPane") or _behavior_section(state, "renderedDetail")

    selected_section = nav.get("selectedSection", state.get("selectedSection"))
    active_tab = nav.get("activeTab", state.get("activeTab"))
    active_route = nav.get("activeRoute", state.get("activeRoute"))
    route = nav.get("navigationPath", state.get("navigationPath"))
    detail_section = detail.get("activeSection") if isinstance(detail, Mapping) else None
    detail_route = detail.get("activeRoute") if isinstance(detail, Mapping) else None
    for label, expected, actual in (("selectedSection", selected_section, detail_section), ("activeTab", active_tab, detail_section), ("activeRoute", active_route, detail_route or detail_section)):
        if expected is not None and actual is not None and str(expected) != str(actual):
            findings.append(_perf_record("QA-007", "navigationState", "Navigation detail section is stale", f"{label}={expected!r} but detailPane.activeSection={actual!r}.", "Update the detail view from the same navigation state transaction as the section/tab change.", {label: expected, "detailActiveSection": actual}))
            break
    detail_path = detail.get("navigationPath") if isinstance(detail, Mapping) else None
    if route is not None and detail_path is not None and route != detail_path:
        findings.append(_perf_record("QA-007", "navigationState", "Navigation path disagrees with detail path", f"navigationPath={route!r} but detailPane.navigationPath={detail_path!r}.", "Pop or push the detail route atomically with navigation state.", {"navigationPath": route, "detailNavigationPath": detail_path}))
    selection_source = next((source for source in (selection, nav, state) if "selectedID" in source or "selectedId" in source), {})
    selected_id = selection_source.get("selectedID", selection_source.get("selectedId"))
    detail_id = detail.get("detailSelectionID")
    has_detail = detail_id not in (None, "")
    if selection_source and has_detail and (selected_id is None or str(selected_id) != str(detail_id)):
        findings.append(_perf_record("QA-007", "selectionState", "Selection detail is stale", f"selectedID={selected_id!r} but detailSelectionID={detail_id!r}.", "Clear stale detail IDs when selection changes or is cleared.", {"selectedID": selected_id, "detailSelectionID": detail_id}))
    if isinstance(route, list):
        if not route and (has_detail or detail_path):
            findings.append(_perf_record("QA-007", "navigationState", "Popped navigation retained a stale detail", "navigationPath is empty but rendered detail still has a selection or path.", "Clear the detail pane when the navigation stack is popped.", {"navigationPath": route, "detailSelectionID": detail_id, "detailNavigationPath": detail_path}))
        elif route and has_detail:
            top = route[-1]
            endpoint = top.get("id", top.get("selectionID")) if isinstance(top, Mapping) else top if isinstance(top, str) else None
            if endpoint is not None and str(endpoint) != str(detail_id) and not (selected_id is not None and str(selected_id) == str(detail_id)):
                findings.append(_perf_record("QA-007", "navigationState", "Top navigation route disagrees with detail selection", f"top route={endpoint!r} but detailSelectionID={detail_id!r}.", "Render detail from the top route or the explicit selection override.", {"navigationPath": route, "detailSelectionID": detail_id}))
    return findings


def _interaction_after_value(item: Mapping[str, Any], *keys: str) -> Any:
    after = item.get("after")
    if isinstance(after, Mapping):
        for key in keys:
            if key in after:
                return after.get(key)
    for key in keys:
        if key in item:
            return item.get(key)
    return None


def _interaction_before_value(item: Mapping[str, Any], *keys: str) -> Any:
    before = item.get("before")
    if isinstance(before, Mapping):
        for key in keys:
            if key in before:
                return before.get(key)
    for key in keys:
        if key in item:
            return item.get(key)
    return None


def _interaction_name(item: Mapping[str, Any]) -> str:
    return str(item.get("action") or item.get("cmd") or "").split(":", 1)[0].strip().lower()


def _interaction_target_value(item: Mapping[str, Any]) -> Any:
    params = item.get("params") or item.get("payload") or {}
    for source in (item, params):
        if isinstance(source, Mapping):
            for key in ("goal_id", "target", "filter", "section", "value"):
                if source.get(key) is not None:
                    return source[key]
    action = str(item.get("action") or item.get("cmd") or "")
    return action.split(":", 1)[1].strip() if ":" in action else None


def _interaction_context_changed(item: Mapping[str, Any]) -> bool:
    keys = ("navigationPath", "activeRoute", "selectedSection", "activeTab", "selectedFilter", "filter")
    if any(_interaction_before_value(item, key) != _interaction_after_value(item, key) for key in keys):
        return True
    context = {"select_section": ("selectedSection", "activeTab"), "select_goal_filter": ("selectedFilter", "filter")}.get(_interaction_name(item))
    target = _interaction_target_value(item)
    return bool(context and target is not None and _interaction_before_value(item, *context) != target)


def _interaction_toggle_state(item: Mapping[str, Any], phase: str, target: Any, keys: tuple[str, ...]) -> bool | None:
    values = item.get(phase)
    values = values if isinstance(values, Mapping) else item
    flags = [values[key] for key in keys if isinstance(values.get(key), bool)]
    ids = values.get("expandedGoalIDs", values.get("expandedGoalId"))
    if ids is not None:
        expanded = target in ids if target is not None and isinstance(ids, (list, tuple, set)) else ids == target if target is not None else bool(ids)
        return expanded or any(flags)
    return any(flags) if flags else None


def audit_interaction_closed_loop(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit round-trip interactions, scroll continuity, AX target size, and focus reachability."""
    findings: list[dict[str, Any]] = []
    log = [item for item in (state.get("interactionLog") if isinstance(state.get("interactionLog"), list) else []) if isinstance(item, Mapping)]
    for index, item in enumerate(log):
        name = _interaction_name(item)
        before_offset = as_float(_interaction_before_value(item, "scrollOffsetY", "scrollOffsetBefore"))
        after_offset = as_float(_interaction_after_value(item, "scrollOffsetY", "scrollOffsetAfter"))
        if ("expand" in name or "collapse" in name or "toggle" in name or "select" in name) and before_offset is not None and after_offset is not None and abs(before_offset - after_offset) > 120.0 and after_offset == 0.0 and not _interaction_context_changed(item):
            findings.append(_perf_record("QA-008", f"interactionLog[{index}]", "Scroll anchor jumped to the top", f"{name} moved scrollOffsetY from {before_offset:g} to 0 without a route/section change.", "Preserve the visible row anchor while disclosure or selection state changes.", {"scrollOffsetBefore": before_offset, "scrollOffsetAfter": after_offset, "action": name}))
        if name == "scroll":
            content_height = as_float(_interaction_after_value(item, "contentHeight")) or as_float(item.get("contentHeight"))
            viewport_height = as_float(_interaction_after_value(item, "viewportHeight")) or as_float(item.get("viewportHeight"))
            delta = as_float(_interaction_after_value(item, "scrollDelta"))
            if delta is None:
                delta = as_float(item.get("scrollDelta"))
            if content_height is not None and viewport_height is not None and content_height > viewport_height and delta == 0.0:
                findings.append(_perf_record("QA-008", f"interactionLog[{index}]", "Scrollable container did not move", f"contentHeight={content_height:g} exceeds viewportHeight={viewport_height:g}, but scrollDelta=0.", "Wire scroll actions to the scroll container and preserve its content offset.", {"contentHeight": content_height, "viewportHeight": viewport_height, "scrollDelta": delta}))

    for open_name, close_name, state_keys, title in (("open_statusbar", "close_statusbar", ("isPanelOpen", "isPopoverOpen"), "StatusBar close did not restore its pre-open state"), ("expand_goal", "collapse_goal", ("isExpanded", "expanded"), "Goal collapse did not restore its pre-open state")):
        pending: dict[Any, tuple[int, Mapping[str, Any]]] = {}
        for index, item in enumerate(log):
            name = _interaction_name(item)
            target = _interaction_target_value(item)
            if name == open_name:
                pending.setdefault(target, (index, item))
            elif name == close_name and target in pending:
                opening_index, opening = pending.pop(target)
                before = _interaction_toggle_state(opening, "before", target, state_keys)
                after = _interaction_toggle_state(item, "after", target, state_keys)
                expected = before if before is not None else False
                if after is not None and after != expected:
                    findings.append(_perf_record("QA-008", f"interactionLog[{opening_index}]", title, f"{close_name} restored expanded/open={after}, expected {expected} for {target!r}.", "Restore this target's pre-open state without collapsing unrelated rows.", {"openAction": open_name, "closeAction": close_name, "target": target, "expected": expected, "after": item.get("after")}))

    filters: list[tuple[Any, Mapping[str, Any]]] = []
    for item in log:
        if _interaction_name(item) == "select_goal_filter":
            value = _interaction_after_value(item, "selectedFilter", "filter")
            if value is None:
                value = _interaction_target_value(item) or (item.get("after") if not isinstance(item.get("after"), Mapping) else None)
            filters.append((value, item))
    if len(filters) >= 3:
        for idx in range(len(filters) - 2):
            first, _, third = filters[idx][0], filters[idx + 1][0], filters[idx + 2][0]
            if first is not None and third == first and third != filters[idx + 1][0]:
                first_count = _interaction_after_value(filters[idx][1], "visibleGoalsCount", "filterCount", "count")
                final_count = _interaction_after_value(filters[idx + 2][1], "visibleGoalsCount", "filterCount", "count")
                if first_count is not None and final_count is not None and first_count != final_count:
                    findings.append(_perf_record("QA-008", "interactionLog", "Goal filter round-trip did not restore its count", f"Filter {first!r} -> {filters[idx + 1][0]!r} -> {third!r} changed its count from {first_count!r} to {final_count!r}.", "Recompute the filtered collection on every filter transition and restore the original cohort on return.", {"filter": first, "initialCount": first_count, "finalCount": final_count}))
                    break

    platform = str(state.get("platform") or "macos").lower()
    minimum = 44.0 if platform == "ios" else 24.0
    roles = {"AXButton", "AXPopUpButton", "AXDisclosureTriangle", "AXTextField", "AXCheckBox"}
    def walk_ax(value: Any) -> list[Mapping[str, Any]]:
        found: list[Mapping[str, Any]] = []
        if isinstance(value, Mapping):
            if str(value.get("role") or value.get("AXRole") or "") in roles:
                found.append(value)
            for child in value.values():
                found.extend(walk_ax(child))
        elif isinstance(value, list):
            for child in value:
                found.extend(walk_ax(child))
        return found
    for element in walk_ax(state.get("axSnapshot")):
        frame = element.get("frame") if isinstance(element.get("frame"), Mapping) else element.get("AXFrame") if isinstance(element.get("AXFrame"), Mapping) else element
        if isinstance(frame, Mapping):
            width, height = as_float(frame.get("width")), as_float(frame.get("height"))
        else:
            width, height = None, None
        if width is not None and height is not None and (width < minimum or height < minimum):
            findings.append(_perf_record("QA-008", "axSnapshot", "Interactive AX hit target is below minimum", f"{element.get('role') or element.get('AXRole')} frame is {width:g}x{height:g}, below {minimum:g}pt for {platform}.", "Increase the hit target without shrinking the visible control.", {"role": element.get("role") or element.get("AXRole"), "width": width, "height": height, "minimum": minimum}))

    focus = state.get("focusState") if isinstance(state.get("focusState"), Mapping) else {}
    focus_expected = focus.get("focusExpected", state.get("focusExpected")) is True
    focused = focus.get("focusedElement", state.get("focusedElement"))
    if focus_expected and (focused is None or focused == ""):
        findings.append(_perf_record("QA-008", "focusState", "Expected focus was not reachable", "focusExpected=true but focusedElement is null.", "Restore focus to the intended control after the interaction and expose a stable AX focus target.", {"focusExpected": True, "focusedElement": focused}))
    return findings


_INTERACTIVE_DISCOVERABILITY_ROLES = frozenset({
    "button", "axbutton", "switch", "axcheckbox", "toggle", "picker", "axpopupbutton",
    "segmentedcontrol", "segmented_control", "switcher", "disclosure", "axdisclosuretriangle",
    "menuitem", "tab", "link",
})
_STATIC_TEXT_ROLES = frozenset({"statictext", "axstatictext", "label", "caption", "text"})
_PLAIN_AFFORDANCE_STYLES = frozenset({
    "none", "plain_text", "plaintext", "static_text", "statictext",
    "static_label", "staticlabel", "static_caption", "caption", "label_only", "text_only",
})
_CLEAR_SIGNIFIER_STYLES = frozenset({
    "pill", "icon_button", "segmented_control", "segmented_pill", "chevron_row",
    "elevated_surface", "button_surface", "recessed_track", "icon_badge",
    "contrast_elevation", "toggle_switch", "capsule", "bordered_button",
})
_HESITATION_KEYS = (
    "firstActionHesitationMs", "hesitationMs", "timeToFirstSignifierMs", "firstSignifierLatencyMs",
)
_HINT_CRUTCH_PATTERNS = ("tap here", "click here", "swipe here", "long press to", "double tap to")


def _has_non_text_signifier(node: Mapping[str, Any]) -> bool:
    for style_key in ("affordanceSignifier", "affordanceStyle", "signifier", "signifierKind", "visualStyle"):
        raw = str(node.get(style_key) or "").strip().lower().replace("-", "_").replace(" ", "_")
        if raw in _CLEAR_SIGNIFIER_STYLES:
            return True
    if node.get("hasVisualSignifier") is True or node.get("hasNonTextSignifier") is True:
        return True
    return any(
        bool(node.get(flag))
        for flag in (
            "hasChrome", "hasIcon", "hasPill", "hasChevron", "hasButtonSurface",
            "hasRecessedTrack", "hasContrastElevation", "distinctFromStaticCaption",
        )
    )


def _node_is_interactive(node: Mapping[str, Any]) -> bool:
    if node.get("interactive") is False or node.get("isInteractive") is False:
        return False
    if node.get("interactive") is True or node.get("isInteractive") is True:
        return True
    role = str(node.get("role") or node.get("AXRole") or "").strip().lower()
    if role in _INTERACTIVE_DISCOVERABILITY_ROLES:
        return True
    actions = node.get("AXActions") or node.get("actions")
    has_press = isinstance(actions, Sequence) and not isinstance(actions, (str, bytes, bytearray)) and any(
        str(a).strip() in {"AXPress", "press", "tap", "toggle", "select"} for a in actions
    )
    return bool(
        has_press
        or node.get("isSwitch") is True
        or node.get("isToggle") is True
        or node.get("isPicker") is True
        or node.get("hasTapHandler") is True
        or any(node.get(k) not in (None, "", False) for k in ("action", "onTap", "tapAction", "actionBinding"))
    )


def _control_id(node: Mapping[str, Any], fallback: str) -> str:
    for key in ("id", "controlId", "identifier", "AXIdentifier", "name", "title", "AXTitle", "label"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return fallback


def _understated_reason(node: Mapping[str, Any]) -> str | None:
    if not _node_is_interactive(node):
        return None
    role = str(node.get("role") or node.get("AXRole") or "").strip()
    role_lower = role.lower()
    style_vals = [
        str(node.get(k) or "").strip().lower().replace("-", "_").replace(" ", "_")
        for k in ("affordanceSignifier", "affordanceStyle", "signifier", "signifierKind", "visualStyle")
        if node.get(k) is not None
    ]
    if node.get("looksLikeStaticLabel") is True or node.get("looksLikeStaticText") is True:
        return "marked looksLikeStaticLabel/looksLikeStaticText=true despite interactive binding"
    if node.get("hasVisualSignifier") is False or node.get("hasNonTextSignifier") is False:
        return "interactive control reports hasVisualSignifier=false"
    if any(val in _PLAIN_AFFORDANCE_STYLES for val in style_vals):
        matched = next(val for val in style_vals if val in _PLAIN_AFFORDANCE_STYLES)
        return f"interactive control uses understated affordance style {matched!r}"
    if node.get("distinctFromStaticCaption") is False:
        return "interactive control has zero visual distinction from adjacent static captions"
    explicit_zero_chrome = (
        any(k in node for k in ("hasChrome", "hasIcon", "hasPill", "hasChevron", "hasButtonSurface", "hasContrastElevation"))
        and not _has_non_text_signifier(node)
    )
    if role_lower in _STATIC_TEXT_ROLES and not _has_non_text_signifier(node):
        return f"tap-bound {role or 'StaticText'} lacks pill/icon/chevron/surface signifiers"
    if explicit_zero_chrome:
        return "interactive control explicitly lacks chrome, icon, pill, chevron, and surface signifiers"
    return None


def _walkthrough_crutch_reason(item: Mapping[str, Any]) -> str | None:
    if item.get("requiresWalkthroughHint") is True:
        return "requiresWalkthroughHint=true"
    if item.get("walkthroughOverlayRequired") is True or item.get("coachMarkRequired") is True or item.get("onboardingHintRequired") is True:
        return "mandatory walkthrough/coach-mark overlay used instead of self-evident affordance"
    for text_key in ("coachMarkText", "walkthroughHint", "hintOverlayText", "onboardingTooltip"):
        raw = str(item.get(text_key) or "").strip()
        if raw and (any(pat in raw.lower() for pat in _HINT_CRUTCH_PATTERNS) or item.get("isBlockingHintOverlay") is True or text_key in {"coachMarkText", "walkthroughHint", "hintOverlayText"}):
            return f"{text_key}={raw[:80]!r} masks missing visual signifier"
    return None


def audit_first_time_discoverability(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit QA-009 'No Walkthrough, No Hints' silent cold-start discoverability and 3s budget."""
    findings: list[dict[str, Any]] = []
    seen_understated: set[str] = set()
    seen_breach: set[str] = set()

    disc = state.get("discoverabilityAudit") if isinstance(state.get("discoverabilityAudit"), Mapping) else {}
    obs = state.get("firstTimeObservation") if isinstance(state.get("firstTimeObservation"), Mapping) else {}

    control_lists: list[tuple[str, Sequence[Any]]] = []
    for surface, container in (("controls", state.get("controls")), ("discoverabilityAudit.controls", disc.get("controls")), ("firstTimeObservation.controls", obs.get("controls"))):
        if isinstance(container, Sequence) and not isinstance(container, (str, bytes, bytearray)):
            control_lists.append((surface, container))

    def walk_ax_nodes(value: Any, prefix: str = "axSnapshot") -> list[tuple[str, Mapping[str, Any]]]:
        acc: list[tuple[str, Mapping[str, Any]]] = []
        if isinstance(value, Mapping):
            if any(k in value for k in ("role", "AXRole", "interactive", "isInteractive", "action", "onTap", "looksLikeStaticLabel", "looksLikeStaticText", "affordanceSignifier", "affordanceStyle")):
                acc.append((prefix, value))
            for k, child in value.items():
                if k in {"children", "AXChildren", "windows", "nodes", "controls"}:
                    acc.extend(walk_ax_nodes(child, f"{prefix}.{k}"))
        elif isinstance(value, list):
            for idx, child in enumerate(value):
                acc.extend(walk_ax_nodes(child, f"{prefix}[{idx}]"))
        return acc

    candidate_controls: list[tuple[str, Mapping[str, Any]]] = []
    for surface, items in control_lists:
        for idx, item in enumerate(items):
            if isinstance(item, Mapping):
                candidate_controls.append((f"{surface}[{idx}]", item))
    candidate_controls.extend(walk_ax_nodes(state.get("axSnapshot")))

    for surface, ctrl in candidate_controls:
        cid = _control_id(ctrl, surface)
        reason = _understated_reason(ctrl)
        if reason and cid not in seen_understated:
            seen_understated.add(cid)
            findings.append(_perf_record(
                "QA-009", surface,
                f"Understated interactive control {cid!r} disguised as static label/caption",
                f"understated_control_as_static_label: {cid!r} on {surface} ({reason}).",
                "Give every interactive switcher/toggle/button a self-evident visual signifier (pill, icon badge, chevron, recessed track, or elevated surface) so it never reads as plain static text.",
                {"category": "understated_control_as_static_label", "control": cid, "reason": reason, "role": ctrl.get("role") or ctrl.get("AXRole")},
            ))
        flow_tier = str(ctrl.get("flowTier") or ctrl.get("tier") or ("primary" if ctrl.get("isPrimaryFlow") else "secondary" if ctrl.get("isSecondaryFlow") else "")).strip().lower()
        crutch = _walkthrough_crutch_reason(ctrl)
        hesitation = next((as_float(ctrl.get(k)) for k in _HESITATION_KEYS if as_float(ctrl.get(k)) is not None), None)
        clear_3s = ctrl.get("hasClearSignifierWithin3s")
        missing_flow_signifier = flow_tier in {"primary", "secondary"} and _node_is_interactive(ctrl) and (
            ctrl.get("missingVisualSignifier") is True
            or (not _has_non_text_signifier(ctrl) and any(k in ctrl for k in ("hasVisualSignifier", "hasNonTextSignifier", "affordanceSignifier", "affordanceStyle", "signifier", "hasButtonSurface", "hasIcon", "hasPill", "hasChevron")))
        )
        if (hesitation is not None and hesitation > 3000.0) or clear_3s is False or crutch is not None or missing_flow_signifier:
            if cid not in seen_breach:
                seen_breach.add(cid)
                why = (
                    f"hesitation={hesitation:g}ms > 3000ms" if hesitation is not None and hesitation > 3000.0
                    else crutch if crutch is not None
                    else "hasClearSignifierWithin3s=false" if clear_3s is False
                    else f"{flow_tier} flow control lacks non-text visual signifier"
                )
                findings.append(_perf_record(
                    "QA-009", surface,
                    f"First-time 3-second discoverability breach on {cid!r}",
                    f"three_second_discoverability_breach: {cid!r} failed No-Walkthrough cold-start audit ({why}).",
                    "Expose a clear visual signifier within 3000ms on cold start without onboarding coach-mark or walkthrough overlays.",
                    {"category": "three_second_discoverability_breach", "control": cid, "hesitationMs": hesitation, "budgetMs": 3000, "reason": why},
                ))

    flow_entries: list[tuple[str, Mapping[str, Any]]] = []
    for surface, root_map in (("discoverabilityAudit", disc), ("firstTimeObservation", obs)):
        if root_map:
            flow_entries.append((surface, root_map))
            for list_key in ("flows", "primaryFlows", "secondaryFlows", "entries", "screens"):
                seq = root_map.get(list_key)
                if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes, bytearray)):
                    for idx, elem in enumerate(seq):
                        if isinstance(elem, Mapping):
                            flow_entries.append((f"{surface}.{list_key}[{idx}]", elem))

    for surface, entry in flow_entries:
        fid = _control_id(entry, surface)
        hesitation = next((as_float(entry.get(k)) for k in _HESITATION_KEYS if as_float(entry.get(k)) is not None), None)
        clear_3s = entry.get("hasClearSignifierWithin3s")
        crutch = _walkthrough_crutch_reason(entry)
        flow_tier = str(entry.get("flowTier") or entry.get("tier") or ("primary" if "primary" in surface.lower() or entry.get("isPrimary") else "secondary" if "secondary" in surface.lower() or entry.get("isSecondary") else "primary")).strip().lower()
        missing_sig = entry.get("missingVisualSignifier") is True or entry.get("hasVisualSignifier") is False or entry.get("hasNonTextSignifier") is False
        if (hesitation is not None and hesitation > 3000.0) or clear_3s is False or crutch is not None or (flow_tier in {"primary", "secondary"} and missing_sig):
            dedup_key = f"{surface}:{fid}"
            if dedup_key not in seen_breach and fid not in seen_breach:
                seen_breach.add(dedup_key)
                why = (
                    f"hesitation={hesitation:g}ms > 3000ms" if hesitation is not None and hesitation > 3000.0
                    else crutch if crutch is not None
                    else "hasClearSignifierWithin3s=false" if clear_3s is False
                    else f"{flow_tier} flow lacks non-text visual signifiers within 3000ms"
                )
                findings.append(_perf_record(
                    "QA-009", surface,
                    f"No-Walkthrough 3-second discoverability breach on {fid!r}",
                    f"three_second_discoverability_breach: {fid!r} on {surface} ({why}).",
                    "Ensure primary/secondary flows present self-evident button surfaces, icons, chevrons, segmented pills, or contrast elevation within 3000ms with zero walkthrough hints.",
                    {"category": "three_second_discoverability_breach", "flow": fid, "flowTier": flow_tier, "hesitationMs": hesitation, "budgetMs": 3000, "reason": why},
                ))
    return findings
