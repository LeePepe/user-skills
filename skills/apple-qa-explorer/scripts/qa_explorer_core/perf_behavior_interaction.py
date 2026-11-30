"""Deterministic UI performance, behavior, and interaction closed-loop gates."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .rules_and_types import TERMINAL_GOAL_STATES, as_float, as_int, finding


def _perf_record(rule: str, surface: str, title: str, detail: str, remediation: str, evidence: Mapping[str, Any]) -> dict[str, Any]:
    metadata = {
        "QA-006": ("UI_PERF_HITCH_AND_REDRAW_STORM", "[PERF_BUG]"),
        "QA-007": ("BEHAVIOR_STATE_MACHINE_DESYNC", "[BEHAVIOR_BUG]"),
        "QA-008": ("INTERACTION_CLOSED_LOOP_FAILURE", "[INTERACTION_BUG]"),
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


def _perf_trace_summary(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        merged: dict[str, Any] = {}
        for item in value:
            if not isinstance(item, Mapping):
                continue
            for key, candidate in item.items():
                number = as_float(candidate)
                if number is not None:
                    merged[key] = max(number, as_float(merged.get(key)) or number)
        return merged
    return {}


def audit_perf_metrics(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit frame budgets, action latency, main-thread stalls, and redraw storms."""
    findings: list[dict[str, Any]] = []
    metrics = state.get("perfMetrics") if isinstance(state.get("perfMetrics"), Mapping) else {}
    trace = _perf_trace_summary(state.get("scrollTrace"))
    sources: list[tuple[str, Mapping[str, Any]]] = [("perfMetrics", metrics), ("scrollTrace", trace)]
    seen: set[tuple[str, str]] = set()

    def threshold(key: str, limit: float, title: str, remediation: str) -> None:
        for surface, source in sources:
            value = _perf_number(source, key)
            if value is not None and value > limit and (surface, key) not in seen:
                seen.add((surface, key))
                findings.append(_perf_record("QA-006", surface, title, f"{surface}.{key}={value:g} exceeds the {limit:g} budget.", remediation, {key: value, "limit": limit}))

    hitch = None
    for surface, source in sources:
        value = as_int(source.get("hitchCount"))
        if value is not None and value > 0 and (surface, "hitchCount") not in seen:
            seen.add((surface, "hitchCount"))
            findings.append(_perf_record("QA-006", surface, "Scroll or transition hitch detected", f"{surface}.hitchCount={value} is non-zero.", "Remove the frame-time spike from the scroll/transition path and verify at the target refresh rate.", {"hitchCount": value}))
        if value is not None:
            hitch = value if hitch is None else max(hitch, value)
    threshold("hitchRateMsPerSec", 5.0, "Scroll hitch-rate budget exceeded", "Reduce work performed during scrolling or transitions so hitchRateMsPerSec stays at or below 5.0.")
    threshold("droppedFramePct", 5.0, "Dropped-frame budget exceeded", "Reduce main-thread work and verify dropped frames remain at or below 5%.")
    target_fps = as_int(metrics.get("targetFps")) or as_int(trace.get("targetFps")) or 60
    frame_limit = 8.33 if target_fps == 120 else 16.67
    threshold("p95FrameTimeMs", frame_limit, f"p95 frame time exceeds {target_fps}Hz budget", "Move expensive work off the UI path and keep p95 frame time within the display refresh budget.")
    threshold("mainThreadBlockedMs", 100.0, "Main-thread block budget exceeded", "Avoid synchronous I/O and long-running work on the main actor during UI actions.")
    threshold("viewBodyEvaluationsPerAction", 40.0, "View-body redraw storm detected", "Break observation or geometry feedback loops and scope invalidation to the changed row.")

    redundant = None
    for surface, source in sources:
        value = as_int(source.get("redundantStateMutations"))
        if value is not None and value > 0 and (surface, "redundantStateMutations") not in seen:
            seen.add((surface, "redundantStateMutations"))
            redundant = value if redundant is None else max(redundant, value)
    if redundant:
        findings.append(_perf_record("QA-006", "perfMetrics", "Redundant state mutations detected", f"redundantStateMutations={redundant} during the measured interaction.", "Remove timer/observation feedback loops that mutate identical state repeatedly.", {"redundantStateMutations": redundant}))

    latency_entries = _perf_entries(metrics.get("actionLatencies"))
    interactions = state.get("interactionLog") if isinstance(state.get("interactionLog"), list) else []
    for index, item in enumerate(latency_entries):
        latency = as_float(item.get("latencyMs"))
        if latency is None:
            latency = as_float(item.get("durationMs"))
        blocked = as_float(item.get("mainThreadBlockedMs"))
        if latency is not None and latency > 250.0:
            findings.append(_perf_record("QA-006", f"perfMetrics.actionLatencies[{index}]", "Action-to-paint latency budget exceeded", f"Measured latencyMs={latency:g}ms exceeds 250ms.", "Keep action-to-paint latency at or below 250ms and avoid blocking the UI actor.", {"latencyMs": latency, "action": item.get("action")}))
        if blocked is not None and blocked > 100.0:
            findings.append(_perf_record("QA-006", f"perfMetrics.actionLatencies[{index}]", "Action main-thread block exceeded budget", f"mainThreadBlockedMs={blocked:g}ms exceeds 100ms.", "Remove synchronous work from the action handler.", {"mainThreadBlockedMs": blocked, "action": item.get("action")}))
    for index, item in enumerate(interactions):
        if not isinstance(item, Mapping):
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


def _behavior_scalar(state: Mapping[str, Any], sections: Sequence[str], key: str) -> Any:
    for section in sections:
        source = state.get(section)
        if isinstance(source, Mapping) and key in source:
            return source.get(key)
    return state.get(key)


def audit_behavior_state_machine(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit loading, empty/error, and navigation/selection state-machine invariants."""
    findings: list[dict[str, Any]] = []
    loading = _behavior_section(state, "loadingState")
    overall = _behavior_section(state, "overall")
    goals = _behavior_section(state, "goalWorkbench")
    status = _behavior_section(state, "statusBar")
    loading_flag = loading.get("isLoading") is True or str(loading.get("stateKind") or state.get("stateKind") or "").lower() == "loading"
    elapsed = as_float(loading.get("loadingElapsedMs"))
    data_loaded = loading.get("dataLoaded") is True or overall.get("dataLoaded") is True
    populated = data_loaded or (as_int(goals.get("totalGoalsInArray")) or 0) > 0 or bool(overall.get("cliEntries"))
    if loading_flag and ((elapsed is not None and elapsed > 5000.0) or populated):
        findings.append(_perf_record("QA-007", "loadingState", "Loading state is stuck after data arrived", f"loading is active with elapsed={elapsed if elapsed is not None else 'unknown'}ms and populated={populated}.", "Transition loading to content/error as soon as the first coherent snapshot arrives and cap skeleton lifetime at 5 seconds.", {"isLoading": True, "loadingElapsedMs": elapsed, "dataPopulated": populated}))

    nav = _behavior_section(state, "navigationState")
    selection = _behavior_section(state, "selectionState")
    detail = state.get("detailPane") if isinstance(state.get("detailPane"), Mapping) else state.get("renderedDetail") if isinstance(state.get("renderedDetail"), Mapping) else {}
    visible = _behavior_scalar(state, ("navigationState", "selectionState", "overall", "goalWorkbench", "statusBar"), "visibleItemCount")
    empty_visible = _behavior_scalar(state, ("navigationState", "selectionState", "overall", "goalWorkbench", "statusBar"), "isEmptyStateVisible") is True
    content_visible = _behavior_scalar(state, ("navigationState", "selectionState", "overall", "goalWorkbench", "statusBar"), "isContentVisible") is True
    error_visible = _behavior_scalar(state, ("navigationState", "selectionState", "overall", "goalWorkbench", "statusBar"), "errorBannerVisible") is True
    status_value = str(_behavior_scalar(state, ("loadingState", "overall", "statusBar"), "status") or "").lower()
    error_message = str(_behavior_scalar(state, ("navigationState", "loadingState", "overall", "statusBar"), "errorMessage") or "").strip()
    visible_number = as_int(visible)
    if empty_visible and visible_number is not None and visible_number > 0:
        findings.append(_perf_record("QA-007", "selectionState", "Empty state contradicts visible content", f"isEmptyStateVisible=true while visibleItemCount={visible_number}.", "Render the empty state only when the filtered content count is zero.", {"visibleItemCount": visible_number, "isEmptyStateVisible": True}))
    if content_visible and visible_number == 0:
        findings.append(_perf_record("QA-007", "selectionState", "Content visibility contradicts empty item count", "isContentVisible=true while visibleItemCount=0.", "Derive content visibility and item count from one rendered collection snapshot.", {"visibleItemCount": 0, "isContentVisible": True}))
    if error_visible and status_value in {"ok", "healthy"} and not error_message:
        findings.append(_perf_record("QA-007", "statusBar", "Error banner contradicts healthy status", f"errorBannerVisible=true with status={status_value!r} and no error message.", "Clear the error banner when recovery succeeds, or expose a non-empty error state.", {"status": status_value, "errorMessage": error_message}))
    if visible_number == 0 and not loading_flag and not empty_visible and not error_visible:
        findings.append(_perf_record("QA-007", "selectionState", "Blank viewport has no state explanation", "visibleItemCount=0 while loading, empty, and error states are all hidden.", "Render a meaningful empty/error state or restore the content collection.", {"visibleItemCount": 0}))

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
    selected_id = selection.get("selectedID", selection.get("selectedId", state.get("selectedID", state.get("selectedId"))))
    detail_id = detail.get("detailSelectionID") if isinstance(detail, Mapping) else None
    if selected_id is not None and detail_id is not None and str(selected_id) != str(detail_id):
        findings.append(_perf_record("QA-007", "selectionState", "Selection detail is stale", f"selectedID={selected_id!r} but detailSelectionID={detail_id!r}.", "Drive the detail pane selection from the same selection store and clear stale detail IDs on navigation changes.", {"selectedID": selected_id, "detailSelectionID": detail_id}))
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
    return str(item.get("action") or item.get("cmd") or "").strip().lower()


def _interaction_target_value(item: Mapping[str, Any]) -> Any:
    return item.get("target") or item.get("goal_id") or item.get("filter") or item.get("value")


def audit_interaction_closed_loop(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Audit round-trip interactions, scroll continuity, AX target size, and focus reachability."""
    findings: list[dict[str, Any]] = []
    log = [item for item in (state.get("interactionLog") if isinstance(state.get("interactionLog"), list) else []) if isinstance(item, Mapping)]
    for index, item in enumerate(log):
        name = _interaction_name(item)
        before_offset = as_float(_interaction_before_value(item, "scrollOffsetY", "scrollOffsetBefore"))
        after_offset = as_float(_interaction_after_value(item, "scrollOffsetY", "scrollOffsetAfter"))
        if ("expand" in name or "collapse" in name or "toggle" in name or "select" in name) and before_offset is not None and after_offset is not None and before_offset - after_offset > 120.0 and after_offset == 0.0 and _interaction_before_value(item, "navigationPath", "selectedSection") == _interaction_after_value(item, "navigationPath", "selectedSection"):
            findings.append(_perf_record("QA-008", f"interactionLog[{index}]", "Scroll anchor jumped to the top", f"{name} moved scrollOffsetY from {before_offset:g} to 0 without a route/section change.", "Preserve the visible row anchor while disclosure or selection state changes.", {"scrollOffsetBefore": before_offset, "scrollOffsetAfter": after_offset, "action": name}))
        if name == "scroll":
            content_height = as_float(_interaction_after_value(item, "contentHeight")) or as_float(item.get("contentHeight"))
            viewport_height = as_float(_interaction_after_value(item, "viewportHeight")) or as_float(item.get("viewportHeight"))
            delta = as_float(_interaction_after_value(item, "scrollDelta"))
            if delta is None:
                delta = as_float(item.get("scrollDelta"))
            if content_height is not None and viewport_height is not None and content_height > viewport_height and delta == 0.0:
                findings.append(_perf_record("QA-008", f"interactionLog[{index}]", "Scrollable container did not move", f"contentHeight={content_height:g} exceeds viewportHeight={viewport_height:g}, but scrollDelta=0.", "Wire scroll actions to the scroll container and preserve its content offset.", {"contentHeight": content_height, "viewportHeight": viewport_height, "scrollDelta": delta}))

    for open_name, close_name, state_keys, title in (("open_statusbar", "close_statusbar", ("isPanelOpen", "isPopoverOpen"), "StatusBar close did not restore the closed state"), ("expand_goal", "collapse_goal", ("isExpanded", "expanded"), "Goal collapse did not restore the collapsed state")):
        for index, opening in enumerate(log):
            if _interaction_name(opening) != open_name:
                continue
            closing = next((candidate for candidate in log[index + 1:] if _interaction_name(candidate) == close_name), None)
            closing_state = _interaction_after_value(closing, *state_keys, "expandedGoalIDs", "expandedGoalId") if closing is not None else None
            if closing is not None and (closing_state is True or (isinstance(closing_state, (list, tuple, set)) and len(closing_state) > 0) or (closing_state not in (None, False, [], "") and close_name == "collapse_goal")):
                findings.append(_perf_record("QA-008", f"interactionLog[{index}]", title, f"{close_name} left {state_keys[0]}={True}.", "Make the closing action update the same presentation state that the opening action changed.", {"openAction": open_name, "closeAction": close_name, "after": closing.get("after")}))
                break

    filters: list[tuple[Any, Mapping[str, Any]]] = []
    for item in log:
        if _interaction_name(item) == "select_goal_filter":
            value = _interaction_after_value(item, "selectedFilter", "filter")
            if value is None:
                value = item.get("filter") or item.get("target") or item.get("value") or (item.get("after") if not isinstance(item.get("after"), Mapping) else None)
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
