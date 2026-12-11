import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/apple-qa-explorer/scripts/apple_qa_explorer.py"
sys.path.insert(0, str(SCRIPT.parent))
import apple_qa_explorer as cli
from qa_explorer_core import (audit_behavior_state_machine, audit_first_time_discoverability,
                              audit_interaction_closed_loop, audit_perf_metrics,
                              audit_runtime_state, default_screenshots_path,
                              default_state_path, discover_qa_auth_token, normalize_runtime_state)
from qa_explorer_core import driver_and_bridge as driver


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def counter(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class AppleQAExplorerTests(unittest.TestCase):
    def run_cli(self, *args):
        proc = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT, text=True, capture_output=True)
        self.assertTrue(proc.stdout, proc.stderr)
        return proc.returncode, json.loads(proc.stdout)

    def capture_cli(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(list(args))
        return code, json.loads(output.getvalue())

    def assert_rule(self, auditor, state, rule, count=1, surface=None):
        findings = auditor(state)
        self.assertEqual(len(findings), count, findings)
        self.assertEqual({item["rule_id"] for item in findings}, {rule})
        if surface:
            self.assertEqual({item["surface"] for item in findings}, {surface})
        return findings

    def test_aidash_qa_subdir_paths_and_token_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"HOME": tmp}):
                base = Path(tmp) / "Library/Application Support/AIDash"
                (base / "qa").mkdir(parents=True)
                (base / "qa" / "qa-auth.token").write_text(" token-123 \n", encoding="utf-8")
                self.assertEqual(default_state_path("AIDash"), base / "qa" / "qa-runtime-state.json")
                self.assertEqual(default_screenshots_path("AIDash"), base / "qa" / "qa-screenshots")
                self.assertEqual(discover_qa_auth_token("AIDash"), "token-123")
                with patch.object(driver.subprocess, "run", return_value=type("Proc", (), {"returncode": 0, "stderr": "", "stdout": ""})()):
                    result = driver.post_app_qa_command("AIDash", "snapshot")
                self.assertEqual(result["payload"]["token"], "token-123")

    def test_flat_runtime_state_normalizes_without_mutation_and_catches_stale_detail(self):
        state = {"schema": "qa-runtime-state/v1", "selectedTab": "today", "readinessTotalScore": 80, "activeDetailDestination": "today"}
        original = copy.deepcopy(state)
        self.assertEqual(normalize_runtime_state(state)["platform"], "ios")
        self.assertEqual(state, original)
        self.assertEqual(audit_runtime_state(state), [])
        stale = {**state, "activeDetailDestination": "route"}
        self.assertEqual([item["rule_id"] for item in audit_behavior_state_machine(stale)], ["QA-007"])

    def test_legacy_rules_isolated_positive_and_counter_cases(self):
        cases = [
            ("QA-001", {"overall": {"todayGrandTotalTokens": 10}, "statusBar": {"stateKind": "empty", "todayTotalTokens": 9}}, {"overall": {"todayGrandTotalTokens": 10}, "statusBar": {"stateKind": "empty", "todayTotalTokens": 10}}),
            ("QA-001", {"overall": {"cliEntries": [{"inputTokens": 100, "outputTokens": 50, "cachedTokens": 10, "totalTokens": 110}]}}, {"overall": {"cliEntries": [{"inputTokens": 100, "outputTokens": 50, "cachedTokens": 10, "totalTokens": 160}]}}),
            ("QA-001", {"overall": {"cpuUsagePct": 10}, "statusBar": {"stateKind": "empty", "cpuUsagePct": 25.01}}, {"overall": {"cpuUsagePct": 10}, "statusBar": {"stateKind": "empty", "cpuUsagePct": 25}}),
            ("QA-002", {"statusBar": {"stateKind": "populated", "buttonTitle": ""}}, {"statusBar": {"stateKind": "populated", "buttonTitle": "Live"}}),
            ("QA-002", {"statusBar": {"isPanelOpen": True, "panelFrame": {"width": 10, "height": 20}}}, {"statusBar": {"isPanelOpen": True, "panelFrame": {"width": 10.01, "height": 20}}}),
            ("QA-003", {"goalWorkbench": {"pulseGoalsCount": 1, "totalGoalsInArray": 2}}, {"goalWorkbench": {"pulseGoalsCount": 2, "totalGoalsInArray": 2}}),
            ("QA-003", {"goalWorkbench": {"focusAnomalyGoals": [{"id": "A", "status": "completed"}]}}, {"goalWorkbench": {"focusAnomalyGoals": [{"id": "A", "status": "completed", "hasUnresolvedAnomaly": True}]}}),
            ("QA-004", {"overall": {"title": "NaN"}}, {"overall": {"title": "25%"}}),
            ("QA-004", {"interactionLog": [{"action": "expand_goal", "changed": False}]}, {"interactionLog": [{"action": "expand_goal", "changed": False, "allowNoOp": True}]}),
        ]
        for rule, bad, good in cases:
            with self.subTest(rule=rule, state=bad):
                self.assert_rule(audit_runtime_state, bad, rule)
                self.assertEqual(audit_runtime_state(good), [])

    def test_qa005_synthetic_and_clean_png_bridge(self):
        code, bad = self.run_cli("inspect-app", "--spec-json", "{}", "--with-designer", "--synthetic-dead-space-png", "--strict")
        self.assertEqual(code, 2)
        self.assertEqual(bad["counts_by_rule"], {"QA-005": 1})
        with tempfile.TemporaryDirectory() as tmp:
            png = Path(tmp) / "clean.png"
            png.write_bytes(driver._synthetic_dead_space_png(header_rows=500))
            code, good = self.run_cli("inspect-app", "--spec-json", "{}", "--with-designer", "--screenshot", str(png), "--strict")
        self.assertEqual(code, 0)
        self.assertTrue(good["designer_bridge"]["invoked"])
        self.assertEqual(good["findings"], [])

    def test_qa006_isolated_thresholds_and_exact_boundaries(self):
        gates = [("hitchCount", 0, 1), ("hitchRateMsPerSec", 5, 5.01), ("droppedFramePct", 5, 5.01),
                 ("p95FrameTimeMs", 16.67, 16.68), ("mainThreadBlockedMs", 100, 100.01),
                 ("viewBodyEvaluationsPerAction", 40, 41), ("redundantStateMutations", 0, 1)]
        for source in ("perfMetrics", "scrollTrace"):
            for key, limit, bad in gates:
                with self.subTest(source=source, gate=key):
                    findings = self.assert_rule(audit_perf_metrics, {source: {key: bad}}, "QA-006", surface=source)
                    self.assertEqual(findings[0]["evidence"][key], bad)
                    self.assertEqual(audit_perf_metrics({source: {key: limit}}), [])
        for source in ("interactionLog", "actionLatencies"):
            for key, limit in (("latencyMs", 250), ("durationMs", 250), ("mainThreadBlockedMs", 100)):
                for value, count in ((limit, 0), (limit + 0.01, 1)):
                    state = {source: [{key: value}]} if source == "interactionLog" else {"perfMetrics": {source: [{key: value}]}}
                    with self.subTest(source=source, key=key, value=value):
                        findings = audit_perf_metrics(state)
                        self.assertEqual(len(findings), count, findings)
                        if count:
                            self.assertEqual(findings[0]["rule_id"], "QA-006")

    def test_qa006_per_source_and_per_sample_refresh_budgets(self):
        for fps, limit in ((60, 16.67), (120, 8.33)):
            for source in ("perfMetrics", "scrollTrace"):
                with self.subTest(fps=fps, source=source):
                    self.assertEqual(audit_perf_metrics({source: {"targetFps": fps, "p95FrameTimeMs": limit}}), [])
                    self.assert_rule(audit_perf_metrics, {source: {"targetFps": fps, "p95FrameTimeMs": limit + 0.01}}, "QA-006", surface=source)
        for trace in ({"targetFps": 120, "p95FrameTimeMs": 10}, [{"targetFps": 120, "p95FrameTimeMs": 10}, {"targetFps": 60, "p95FrameTimeMs": 12}]):
            findings = self.assert_rule(audit_perf_metrics, {"perfMetrics": {"targetFps": 60}, "scrollTrace": trace}, "QA-006")
            self.assertEqual(findings[0]["evidence"]["targetFps"], 120)
            self.assertEqual(findings[0]["evidence"]["limit"], 8.33)
        self.assertEqual(audit_perf_metrics({"perfMetrics": {"targetFps": 120}, "scrollTrace": {"targetFps": 60, "p95FrameTimeMs": 12}}), [])
        self.assertEqual(audit_perf_metrics({"perfMetrics": {"targetFps": 120}, "scrollTrace": [{"targetFps": 60, "p95FrameTimeMs": 12}, {"p95FrameTimeMs": 8.33}]}), [])
        self.assert_rule(audit_perf_metrics, {"perfMetrics": {"targetFps": 120}, "scrollTrace": [{"p95FrameTimeMs": 10}]}, "QA-006", surface="scrollTrace[0]")

    def test_qa007_loading_surfaces_boundary_and_populated_data(self):
        for surface in ("loadingState", "overall", "goalWorkbench", "statusBar"):
            for flag in ({"isLoading": True}, {"stateKind": "loading"}):
                with self.subTest(surface=surface, flag=flag):
                    self.assert_rule(audit_behavior_state_machine, {surface: {**flag, "loadingElapsedMs": 5001}}, "QA-007", surface=surface)
                    self.assertEqual(audit_behavior_state_machine({surface: {**flag, "loadingElapsedMs": 5000}}), [])
                    for data in ({"dataLoaded": True}, {"totalGoalsInArray": 1}, {"cliEntries": [{"id": "CLI"}]}):
                        self.assert_rule(audit_behavior_state_machine, {surface: {**flag, **data}}, "QA-007", surface=surface)
            self.assert_rule(audit_behavior_state_machine, {surface: {"isLoading": True}, "dataLoaded": True}, "QA-007", surface=surface)

    def test_qa007_coherent_visibility_scopes(self):
        for surface in ("selectionState", "navigationState", "overall", "goalWorkbench", "statusBar", "state"):
            cases = [({"visibleItemCount": 1, "isEmptyStateVisible": True}, {"visibleItemCount": 1, "isContentVisible": True}),
                     ({"isEmptyStateVisible": True, "isContentVisible": True}, {"visibleItemCount": 0, "isEmptyStateVisible": True}),
                     ({"visibleItemCount": 0, "isContentVisible": True, "isEmptyStateVisible": True}, {"visibleItemCount": 1, "isContentVisible": True}),
                     ({"errorBannerVisible": True, "status": "healthy", "errorMessage": ""}, {"errorBannerVisible": True, "status": "healthy", "errorMessage": "Offline"}),
                     ({"visibleItemCount": 0, "isLoading": False, "isEmptyStateVisible": False, "errorBannerVisible": False}, {"visibleItemCount": 0, "isEmptyStateVisible": True})]
            for bad, good in cases:
                with self.subTest(surface=surface, bad=bad):
                    wrap = lambda value: value if surface == "state" else {surface: value}
                    self.assert_rule(audit_behavior_state_machine, wrap(bad), "QA-007", surface=surface)
                    self.assertEqual(audit_behavior_state_machine(wrap(good)), [])
        self.assertEqual(audit_behavior_state_machine({"overall": {"visibleItemCount": 4, "isContentVisible": True}, "goalWorkbench": {"visibleItemCount": 0, "isEmptyStateVisible": True}}), [])
        self.assert_rule(audit_behavior_state_machine, {"overall": {"visibleItemCount": 4}, "goalWorkbench": {"visibleItemCount": 2, "isEmptyStateVisible": True}}, "QA-007", surface="goalWorkbench")

    def test_qa007_navigation_pop_clear_and_top_route(self):
        for detail_key in ("detailPane", "renderedDetail"):
            cases = [({"navigationState": {"selectedSection": "A"}}, {"activeSection": "B"}, {"activeSection": "A"}),
                     ({"navigationState": {"navigationPath": []}}, {"detailSelectionID": "A"}, {}),
                     ({"navigationState": {"navigationPath": []}}, {"navigationPath": ["A"]}, {"navigationPath": []}),
                     ({"selectionState": {"selectedID": None}}, {"detailSelectionID": "A"}, {"detailSelectionID": None}),
                     ({"selectionState": {"selectedId": None}}, {"detailSelectionID": "A"}, {}),
                     ({"navigationState": {"navigationPath": ["A"]}}, {"detailSelectionID": "B"}, {"detailSelectionID": "A"}),
                     ({"navigationState": {"navigationPath": [{"selectionID": "A"}]}}, {"detailSelectionID": "B"}, {"detailSelectionID": "A"})]
            for context, bad, good in cases:
                with self.subTest(context=context, detail_key=detail_key):
                    expected = 2 if "navigationPath" in bad else 1
                    self.assert_rule(audit_behavior_state_machine, {**context, detail_key: bad}, "QA-007", count=expected)
                    self.assertEqual(audit_behavior_state_machine({**context, detail_key: good}), [])
            self.assertEqual(audit_behavior_state_machine({"navigationState": {"navigationPath": [{"id": "A"}]}, "selectionState": {"selectedID": "B"}, detail_key: {"detailSelectionID": "B"}}), [])
        self.assert_rule(audit_behavior_state_machine, {"navigationState": {"navigationPath": []}, "selectionState": {"selectedID": None}, "detailPane": {"detailSelectionID": "A"}}, "QA-007", count=2)

    def test_qa008_statusbar_and_target_paired_goal_restoration(self):
        for key in ("isPanelOpen", "isPopoverOpen"):
            for after in (True, False):
                log = [{"action": "open_statusbar", "before": {key: False}}, {"action": "close_statusbar", "after": {key: after}}]
                self.assertEqual(len(audit_interaction_closed_loop({"interactionLog": log})), int(after))
        for encoding in ("colon", "goal_id", "target", "params"):
            def event(cmd, target, **state):
                item = {"action": f"{cmd}:{target}" if encoding == "colon" else cmd, **state}
                if encoding == "params":
                    item["params"] = {"goal_id": target}
                elif encoding != "colon":
                    item[encoding] = target
                return item
            opening = event("expand_goal", "A", before={"expandedGoalIDs": ["B"]}, after={"expandedGoalIDs": ["A", "B"]})
            unrelated = event("collapse_goal", "B", after={"isExpanded": False})
            for final_ids, count in ((["B"], 0), (["A", "B"], 1)):
                log = [opening, unrelated, event("collapse_goal", "A", after={"expandedGoalIDs": final_ids})]
                with self.subTest(encoding=encoding, ids=final_ids):
                    self.assertEqual(len(audit_interaction_closed_loop({"interactionLog": log})), count)
            self.assert_rule(audit_interaction_closed_loop, {"interactionLog": [opening, event("collapse_goal", "A", after={"isExpanded": True})]}, "QA-008")
        self.assertEqual(audit_interaction_closed_loop({"interactionLog": [{"action": "expand_goal:A", "before": {"expandedGoalIDs": ["A", "B"]}}, {"action": "collapse_goal:A", "after": {"expandedGoalIDs": ["A", "B"]}}]}), [])

    def test_qa008_colon_and_separate_field_filter_roundtrips(self):
        for encoding in ("action", "cmd", "filter"):
            for final_count, count in ((5, 0), (3, 1)):
                log = []
                for target, visible in (("A", 5), ("a", 2), ("A", final_count)):
                    entry = {encoding: f"SELECT_GOAL_FILTER:{target}"} if encoding != "filter" else {"action": "select_goal_filter", "filter": target}
                    log.append({**entry, "after": {"visibleGoalsCount": visible}})
                with self.subTest(encoding=encoding, count=count):
                    findings = audit_interaction_closed_loop({"interactionLog": log})
                    self.assertEqual(len(findings), count, findings)
                    if count:
                        self.assertEqual(findings[0]["evidence"]["filter"], "A")

    def test_qa008_scroll_anchor_and_context_reset_exemptions(self):
        for offset, count in ((120, 0), (120.01, 1), (-120.01, 1)):
            item = {"action": "expand_goal:A", "before": {"scrollOffsetY": offset}, "after": {"scrollOffsetY": 0}}
            self.assertEqual(len(audit_interaction_closed_loop({"interactionLog": [item]})), count)
        for context in ("navigationPath", "activeRoute", "selectedSection", "activeTab", "selectedFilter", "filter"):
            before = {"navigationPath": [], "scrollOffsetY": 200, context: "A"}
            after = {"navigationPath": [], "scrollOffsetY": 0, context: "B"}
            self.assertEqual(audit_interaction_closed_loop({"interactionLog": [{"action": "expand_goal:A", "before": before, "after": after}]}), [])
        for action, key in (("select_goal_filter:B", "selectedFilter"), ("select_section:B", "selectedSection")):
            item = {"action": action, "before": {key: "A", "scrollOffsetY": 200}, "after": {key: "B", "scrollOffsetY": 0}}
            self.assertEqual(audit_interaction_closed_loop({"interactionLog": [item]}), [])
            item["action"] = action.replace(":B", ":A")
            item["after"][key] = "A"
            self.assert_rule(audit_interaction_closed_loop, {"interactionLog": [item]}, "QA-008")

    def test_qa008_dead_scroll_hit_target_and_focus_boundaries(self):
        self.assert_rule(audit_interaction_closed_loop, {"interactionLog": [{"cmd": "scroll", "contentHeight": 401, "viewportHeight": 400, "scrollDelta": 0}]}, "QA-008")
        for content, delta in ((400, 0), (401, 1)):
            self.assertEqual(audit_interaction_closed_loop({"interactionLog": [{"action": "scroll", "contentHeight": content, "viewportHeight": 400, "scrollDelta": delta}]}), [])
        for platform, minimum in (("macos", 24), ("ios", 44)):
            for role in ("AXButton", "AXPopUpButton", "AXDisclosureTriangle", "AXTextField", "AXCheckBox"):
                for side in ("width", "height"):
                    frame = {"width": minimum, "height": minimum}
                    state = {"platform": platform, "axSnapshot": {"children": [{"AXRole": role, "AXFrame": frame}]}}
                    self.assertEqual(audit_interaction_closed_loop(state), [])
                    frame[side] -= 0.01
                    self.assert_rule(audit_interaction_closed_loop, state, "QA-008", surface="axSnapshot")
        self.assert_rule(audit_interaction_closed_loop, {"focusState": {"focusExpected": True, "focusedElement": None}}, "QA-008", surface="focusState")
        self.assertEqual(audit_interaction_closed_loop({"focusState": {"focusExpected": True, "focusedElement": "button"}}), [])
        self.assertEqual(audit_interaction_closed_loop({"focusState": {"focusExpected": False, "focusedElement": None}}), [])

    def test_qa009_no_walkthrough_discoverability_and_understated_controls(self):
        understated_cases = (
            {"controls": [{"id": "soundSwitcher", "role": "StaticText", "isSwitch": True, "looksLikeStaticText": True, "affordanceStyle": "plain_text"}]},
            {"controls": [{"id": "soundSwitcher", "interactive": True, "hasVisualSignifier": False}]},
            {"axSnapshot": {"children": [{"AXIdentifier": "soundCaptionSwitch", "AXRole": "AXStaticText", "AXActions": ["AXPress"]}]}},
            {"discoverabilityAudit": {"controls": [{"id": "modePicker", "onTap": "cycle_mode", "distinctFromStaticCaption": False}]}},
        )
        for bad in understated_cases:
            with self.subTest(bad=bad):
                findings = self.assert_rule(audit_first_time_discoverability, bad, "QA-009")
                self.assertEqual(findings[0]["evidence"]["category"], "understated_control_as_static_label")

        breach_cases = (
            {"firstTimeObservation": {"flowTier": "primary", "id": "startPondSession", "firstActionHesitationMs": 3001}},
            {"discoverabilityAudit": {"primaryFlows": [{"id": "ambientEntry", "timeToFirstSignifierMs": 4200}]}},
            {"discoverabilityAudit": {"secondaryFlows": [{"id": "exportClip", "hasClearSignifierWithin3s": False}]}},
            {"firstTimeObservation": {"id": "soundOnboarding", "requiresWalkthroughHint": True, "coachMarkText": "Tap here to switch pond sound"}},
            {"controls": [{"id": "primaryStart", "flowTier": "primary", "interactive": True, "missingVisualSignifier": True}]},
        )
        for bad in breach_cases:
            with self.subTest(bad=bad):
                findings = [f for f in audit_first_time_discoverability(bad) if f["evidence"].get("category") == "three_second_discoverability_breach"]
                self.assertEqual(len(findings), 1, findings)
                self.assertEqual(findings[0]["rule_id"], "QA-009")
        self.assertEqual(audit_first_time_discoverability({"firstTimeObservation": {"flowTier": "primary", "id": "startPondSession", "firstActionHesitationMs": 3000}}), [])

        clean_state = {
            "controls": [
                {"id": "soundSwitcher", "role": "segmented_control", "interactive": True, "affordanceSignifier": "segmented_pill", "hesitationMs": 950, "requiresWalkthroughHint": False},
                {"id": "moreOptions", "role": "button", "interactive": True, "affordanceSignifier": "chevron_row", "firstSignifierLatencyMs": 3000, "requiresWalkthroughHint": False},
                {"id": "pondSubtitle", "role": "StaticText", "interactive": False, "affordanceStyle": "plain_text"},
            ],
            "axSnapshot": {
                "children": [
                    {"AXIdentifier": "staticHeader", "AXRole": "AXStaticText"},
                    {"AXIdentifier": "playBtn", "AXRole": "AXButton", "AXFrame": {"width": 44, "height": 44}, "affordanceSignifier": "icon_button"},
                ]
            },
            "discoverabilityAudit": {
                "firstActionHesitationMs": 1200,
                "hasClearSignifierWithin3s": True,
                "requiresWalkthroughHint": False,
                "primaryFlows": [{"id": "playSound", "hesitationMs": 3000, "hasClearSignifierWithin3s": True}],
                "secondaryFlows": [{"id": "timerSheet", "timeToFirstSignifierMs": 1800, "requiresWalkthroughHint": False}],
            },
        }
        self.assertEqual(audit_first_time_discoverability(clean_state), [])
        code_ok, payload_ok = self.run_cli("inspect-app", "--spec-json", json.dumps(clean_state), "--strict")
        self.assertEqual(code_ok, 0, payload_ok)
        self.assertEqual(payload_ok["discoverability_bug_count"], 0)
        self.assertEqual(payload_ok["total_findings"], 0)

        combined_bad = {
            "controls": [{"id": "daypondSoundSwitcher", "role": "StaticText", "onTap": "cycleSound", "affordanceSignifier": "plain_text"}],
            "firstTimeObservation": {"id": "homeColdStart", "firstActionHesitationMs": 3450, "walkthroughOverlayRequired": True},
        }
        code_bad, payload_bad = self.run_cli("inspect-app", "--spec-json", json.dumps(combined_bad), "--dimension", "discoverability", "--strict")
        self.assertEqual(code_bad, 2)
        self.assertEqual(payload_bad["discoverability_bug_count"], 2)
        self.assertEqual(payload_bad["counts_by_rule"], {"QA-009": 2})

    def test_cli_all_dimensions_and_legacy_alias(self):
        state = {
            "overall": {"title": "NaN"},
            "perfMetrics": {"hitchCount": 1},
            "statusBar": {"stateKind": "loading", "loadingElapsedMs": 5001},
            "focusState": {"focusExpected": True},
            "firstTimeObservation": {"id": "coldStart", "hesitationMs": 3100},
        }
        for dimension, rule in (("all", None), ("func", "QA-004"), ("perf", "QA-006"), ("behavior", "QA-007"), ("interaction", "QA-008"), ("discoverability", "QA-009"), ("ui", "QA-005")):
            with self.subTest(dimension=dimension):
                code, payload = self.run_cli("audit-bugs", "--spec-json", json.dumps(state), "--dimension", dimension, "--with-designer", "--synthetic-dead-space-png", "--json", "--strict")
                self.assertEqual(code, 2)
                self.assertEqual(payload["total_findings"], 6 if dimension == "all" else 1)
                if rule:
                    self.assertEqual(payload["counts_by_rule"], {rule: 1})
                for key in ("functional_bug_count", "ui_defect_count", "perf_bug_count", "behavior_bug_count", "interaction_bug_count", "discoverability_bug_count"):
                    self.assertIn(key, payload)
        code, payload = self.run_cli("inspect-app", "--spec-json", json.dumps(state), "--dimension", "ui", "--strict")
        self.assertEqual(code, 0)
        self.assertEqual(payload["findings"], [])

    def test_cli_list_rules_snapshot_nested_json_and_action_encoding(self):
        code, rules = self.run_cli("list-rules", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(rules["rule_count"], 9)
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            state_file.write_text('{"overall": {"title": "Live"}}')
            out_file = Path(tmp) / "nested" / "snapshot.json"
            code, output = self.run_cli("snapshot", "--offline", "--state-file", str(state_file), "--out", str(out_file), "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out_file.read_text()), output)
            self.assertTrue(out_file.read_text().endswith("\n"))
        for command, parameter in (("SELECT_GOAL_FILTER", "filter"), ("EXPAND_GOAL", "goal_id"), ("COLLAPSE_GOAL", "target")):
            code, output = self.run_cli("act", "--action", f"{command}:CaseSensitiveID", "--dry-run", "--json")
            self.assertEqual(code, 0)
            self.assertEqual(output["cmd"], command.lower())
            self.assertEqual(output["params"], {parameter: "CaseSensitiveID"})

    def test_measure_perf_acknowledged_slow_fast_and_failed_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runtime.json"
            for delay, ok, expected in ((0.01, True, 0), (0.251, True, 1), (0.3, False, 0)):
                clock = FakeClock()
                path.write_text('{"selectedID": "A", "timestamp": 1}')
                def post(*_args):
                    clock.sleep(delay)
                    if ok:
                        path.write_text('{"selectedID": "B", "timestamp": 2}')
                    return {"ok": ok}
                with patch.object(driver, "post_app_qa_command", side_effect=post), patch.object(driver.time, "perf_counter", side_effect=clock.counter), patch.object(driver.time, "sleep", side_effect=clock.sleep):
                    result = driver.dispatch_timed_action("Test", "select_goal", state_file=path)
                self.assertEqual(result["ok"], ok)
                self.assertAlmostEqual(result["dispatchLatencyMs"], delay * 1000)
                if ok:
                    self.assertEqual(result["latencySource"], "state_ack")
                    self.assertTrue(result["changed"])
                    self.assertAlmostEqual(result["latencyMs"], delay * 1000)
                else:
                    self.assertNotIn("latencyMs", result)
                    self.assertNotIn("changed", result)
                audited, measured = driver.merge_measured_perf({}, [result])
                self.assertEqual(len(measured), int(ok))
                self.assertEqual(len(audit_perf_metrics(audited)), expected)
                self.assertEqual(audit_runtime_state(audited), [])

    def test_measure_perf_bounded_poll_creation_timestamp_and_no_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runtime.json"
            for mode in ("missing", "unchanged", "delayed", "timestamp_only"):
                clock = FakeClock()
                if path.exists():
                    path.unlink()
                if mode != "missing":
                    path.write_text('{"selectedID": "A", "timestamp": 1}')
                stamp = path.stat().st_mtime_ns if path.exists() else None
                def post(*_args):
                    clock.sleep(0.26)
                    if mode in {"missing", "timestamp_only"}:
                        path.write_text('{"selectedID": "A", "timestamp": 2}')
                        if stamp is not None:
                            os.utime(path, ns=(stamp, stamp))
                    return {"ok": True}
                def sleep(seconds):
                    clock.sleep(seconds)
                    if mode == "delayed" and clock.now >= 0.36:
                        path.write_text('{"selectedID": "B", "timestamp": 2}')
                with patch.object(driver, "post_app_qa_command", side_effect=post), patch.object(driver.time, "perf_counter", side_effect=clock.counter), patch.object(driver.time, "sleep", side_effect=sleep):
                    result = driver.dispatch_timed_action("Test", "select_goal", state_file=path)
                self.assertLessEqual(clock.now - 0.26, 0.300001)
                if mode == "unchanged":
                    self.assertEqual(result["latencySource"], "notification_roundtrip")
                    self.assertNotIn("changed", result)
                    self.assertTrue(result["allowNoOp"])
                    self.assertEqual(audit_perf_metrics({"interactionLog": [result]}), [])
                else:
                    self.assertEqual(result["latencySource"], "state_ack")
                if mode == "missing":
                    self.assertNotIn("changed", result)
                    self.assertTrue(result["allowNoOp"])
                if mode == "timestamp_only":
                    self.assertFalse(result["changed"])
                    self.assert_rule(audit_runtime_state, {"interactionLog": [result]}, "QA-004")
                if mode == "delayed":
                    self.assertTrue(result["changed"])
                    self.assertGreaterEqual(result["latencyMs"], 360)

    def test_measured_perf_preserves_state_and_existing_latency_formats(self):
        sample = {"ok": True, "action": "select_goal", "latencyMs": 251, "latencySource": "state_ack"}
        for original in ({"perfMetrics": None, "interactionLog": None},
                         {"perfMetrics": {"actionLatencies": {"open_statusbar": 250}}},
                         {"perfMetrics": {"actionLatencies": {"mainThreadBlockedMs": 100}}}):
            before = copy.deepcopy(original)
            audited, measured = driver.merge_measured_perf(original, [sample])
            self.assertEqual(original, before)
            self.assert_rule(audit_perf_metrics, audited, "QA-006")
            self.assertNotIn("allowNoOp", sample)
            self.assertTrue(measured[0]["allowNoOp"])
            self.assertEqual(audit_runtime_state(audited), [])

    def test_measure_perf_cli_replay_and_offline_dry_run_safety(self):
        samples = [{"ok": True, "action": "select_section", "latencyMs": 251, "dispatchLatencyMs": 10, "latencySource": "state_ack"},
                   {"ok": True, "action": "select_section", "latencyMs": 10, "dispatchLatencyMs": 10, "latencySource": "state_ack"},
                   {"ok": False, "action": "select_goal_filter", "dispatchLatencyMs": 300}]
        samples += [{"ok": True, "action": "snapshot", "latencyMs": 300, "dispatchLatencyMs": 300, "latencySource": "notification_roundtrip"}] * 5
        with patch.object(cli, "dispatch_timed_action", side_effect=samples) as dispatch, patch.object(cli, "_load_state", return_value=({}, "mock-state", None, {})), patch.object(cli.time, "sleep"):
            code, output = self.capture_cli("explore", "--measure-perf", "--json", "--strict")
        self.assertEqual(dispatch.call_count, 8)
        self.assertEqual(code, 2)
        self.assertEqual(output["counts_by_rule"], {"QA-006": 1})
        self.assertEqual(len(output["actions_dispatched"]), 8)
        self.assertEqual(len(output["measured_action_latencies"]), 7)
        self.assertEqual(output["measured_perf"]["actionLatencies"], output["measured_action_latencies"])
        for sample in output["measured_action_latencies"]:
            self.assertTrue(sample["ok"])
            self.assertTrue(sample["allowNoOp"])
            self.assertNotIn("changed", sample)
        replay_code, replay = self.capture_cli("inspect-app", "--spec-json", json.dumps(output["audited_state"]), "--strict")
        self.assertEqual(replay_code, code)
        self.assertEqual(replay["findings"], output["findings"])
        with patch.object(cli, "dispatch_timed_action") as dispatch, patch.object(cli, "post_app_qa_command") as post:
            for args in (("explore", "--spec-json", "{}"), ("inspect-app", "--spec-json", "{}", "--trigger-actions")):
                code, result = self.capture_cli(*args, "--measure-perf")
                self.assertEqual(code, 0)
                self.assertEqual(result["measured_action_latencies"], [])
            with patch.object(cli, "_load_state", return_value=({}, "mock-state", None, {})):
                self.capture_cli("explore", "--dry-run", "--measure-perf")
            dispatch.assert_not_called()
            post.assert_not_called()
        with patch.object(cli, "dispatch_timed_action", return_value={"ok": False, "dispatchLatencyMs": 300}) as dispatch, patch.object(cli, "_load_state", return_value=({}, "mock-state", None, {})), patch.object(cli.time, "sleep"):
            _, result = self.capture_cli("inspect-app", "--trigger-actions", "--measure-perf")
        self.assertEqual(dispatch.call_count, 4)
        self.assertEqual(result["measured_action_latencies"], [])
        self.assertEqual(result["findings"], [])

    def test_simulator_software_keyboard_domain_and_video_helper(self):
        calls = []
        class FakeProc:
            returncode = 0
            stderr = ""
        def fake_run(cmd, **_kwargs):
            calls.append(cmd)
            return FakeProc()
        with patch.object(driver.subprocess, "run", side_effect=fake_run):
            res = driver.enable_simulator_software_keyboard("SIM-UDID-123")
        self.assertTrue(res["ok"])
        self.assertEqual(res["domain"], "com.apple.keyboard.preferences")
        self.assertTrue(any("com.apple.keyboard.preferences" in cmd and "AutomaticMinimizationEnabled" in cmd for cmd in calls))
        self.assertFalse(any("com.apple.Preferences" in cmd for cmd in calls))
        vid_cmd = driver.simulator_record_video_command("SIM-UDID-123", Path("/tmp/repro.mp4"))
        self.assertEqual(vid_cmd[:4], ["xcrun", "simctl", "io", "SIM-UDID-123"])
        self.assertIn("recordVideo", vid_cmd)
        self.assertIn("--codec=h264", vid_cmd)

    def test_qa005_composited_blank_surface_and_keyboard_corner_bleed(self):
        # Clean rendered WKWebView stays 0 findings (prevents drawHierarchy FP on AI Mode entry)
        clean_web = {
            "blankSurfaceProbe": {
                "screenshotSource": "simctl_composited",
                "visibleWebViewCount": 1,
                "visibleWebViewLoading": False,
                "visibleWebViewTextLength": 124,
                "meaningfulNativeText": False,
                "compositedBodyUniformRatio": 0.998,
            },
            "keyboardCornerProbe": {
                "screenshotSource": "simctl_composited",
                "keyboardFrameHeight": 302,
                "L_bg": 0.106,
                "L_topLeft": 0.0,
                "L_topRight": 0.0,
            },
        }
        self.assertEqual(audit_runtime_state(clean_web), [])

        # True Flight blank page (composited 1.0 uniform + 0 DOM text) triggers QA-005
        blank_flight = {
            "blankSurfaceProbe": {
                "screenshotSource": "simctl_composited",
                "visibleWebViewCount": 1,
                "visibleWebViewLoading": False,
                "visibleWebViewTextLength": 0,
                "meaningfulNativeText": False,
                "compositedBodyUniformRatio": 1.0,
            }
        }
        self.assert_rule(audit_runtime_state, blank_flight, "QA-005")

        # drawHierarchy on WKWebView or UIKeyboard is explicitly flagged
        bad_draw = {
            "blankSurfaceProbe": {"screenshotSource": "drawHierarchy", "visibleWebViewCount": 1},
            "keyboardCornerProbe": {"screenshotSource": "drawHierarchy", "keyboardFrameHeight": 302},
        }
        draw_findings = audit_runtime_state(bad_draw)
        self.assertEqual(len([f for f in draw_findings if f["rule_id"] == "QA-005"]), 2)

        # Private+Light QF keyboard corner white bleed (L_bg=0.106, L_topLeft=1.000, L_topRight=1.000)
        kb_bleed = {
            "keyboardCornerProbe": {
                "screenshotSource": "simctl_composited",
                "keyboardFrameHeight": 302,
                "L_bg": 0.106,
                "L_topLeft": 1.0,
                "L_topRight": 1.0,
            }
        }
        bleed_findings = audit_runtime_state(kb_bleed)
        self.assertTrue(any(f["rule_id"] == "QA-005" and "keyboard_corner_light_bleed" in f["title"] for f in bleed_findings))

        # Minimized 55pt hardware-keyboard bar must NEVER be graded Auto_PASS / Auto_BUG
        minimized_claim = {
            "keyboardCornerProbe": {
                "screenshotSource": "simctl_composited",
                "keyboardFrameHeight": 55,
                "claimedVerdict": "Auto_PASS",
            }
        }
        self.assert_rule(audit_runtime_state, minimized_claim, "QA-008")

    def test_qa_matrix_honesty_and_receipt_drift_guards(self):
        honest = {
            "qaMatrixAudit": {
                "receiptAutoBugCount": 1,
                "sourceFindingsAutoBugCount": 1,
                "scenarios": [
                    {"scenarioId": "TC-1", "verdict": "Auto_PASS", "actionSucceeded": True, "sceneActivationState": "foregroundActive", "requiresMSA": False},
                    {"scenarioId": "SC-MSA", "verdict": "INCONCLUSIVE", "actionSucceeded": True, "sceneActivationState": "foregroundActive", "requiresMSA": True, "isSignedInMSA": False},
                ],
            }
        }
        self.assertEqual(audit_runtime_state(honest), [])

        dishonest = {
            "qaMatrixAudit": {
                "receiptAutoBugCount": 2,
                "sourceFindingsAutoBugCount": 0,
                "scenarios": [
                    {"scenarioId": "SC-FAIL-ACT", "verdict": "Auto_PASS", "actionSucceeded": False, "sceneActivationState": "foregroundActive"},
                    {"scenarioId": "SC-NUM-SCENE", "verdict": "Auto_PASS", "actionSucceeded": True, "sceneActivationState": "1"},
                    {"scenarioId": "SC-NO-MSA", "verdict": "Auto_PASS", "actionSucceeded": True, "sceneActivationState": "foregroundActive", "requiresMSA": True, "isSignedInMSA": False},
                ],
            }
        }
        findings = audit_runtime_state(dishonest)
        self.assertEqual(len([f for f in findings if f["rule_id"] == "QA-008"]), 3)
        self.assertEqual(len([f for f in findings if f["rule_id"] == "QA-001"]), 1)

    def test_flight_ab_attribution_locale_args_and_statusbar_contrast(self):
        # Locale / RTL + Flight launch argument builder
        args = driver.simulator_locale_launch_args(
            language="ar", locale="ar_SA", market="ar-SA", flights=["flightA", "flightB"]
        )
        self.assertEqual(
            args,
            ["-AppleLanguages", "(ar)", "-AppleLocale", "ar_SA", "--qa-market", "ar-SA", "--qa-flights", "-,flightA,flightB"],
        )
        ctrl_args = driver.simulator_locale_launch_args(flights=[])
        self.assertEqual(ctrl_args, ["--qa-flights", "-"])

        # Flight A/B differential attribution matrix
        self.assertEqual(driver.compute_flight_ab_attribution("CLEAR", "DETECTED", flight_name="f1")["attribution"], "FLIGHT_REGRESSION")
        self.assertEqual(driver.compute_flight_ab_attribution("DETECTED", "DETECTED", flight_name="f1")["attribution"], "BASELINE_ISSUE")
        self.assertEqual(driver.compute_flight_ab_attribution("DETECTED", "CLEAR", flight_name="f1")["attribution"], "FLIGHT_FIXED")
        self.assertEqual(driver.compute_flight_ab_attribution("CLEAR", "CLEAR", flight_name="f1")["attribution"], "CLEAN")
        self.assertEqual(driver.compute_flight_ab_attribution("UNREACHABLE", "DETECTED", flight_name="f1")["attribution"], "INCONCLUSIVE")

        # Weather Light-mode invisible black status bar on dark navy sky -> QA-005
        dark_on_dark = {
            "statusBarContrastProbe": {
                "clockBg": 0.132, "clockP98": 0.136, "clockP02": 0.0,
                "rightBg": 0.132, "rightP98": 0.136, "rightP02": 0.0,
            }
        }
        sb_findings = audit_runtime_state(dark_on_dark)
        self.assertTrue(any(f["rule_id"] == "QA-005" and "dark_on_dark_status_bar" in f["title"] for f in sb_findings))

        # Dark-mode control with crisp white status bar -> 0 findings
        clean_dark = {
            "statusBarContrastProbe": {
                "clockBg": 0.098, "clockP98": 1.0, "clockP02": 0.093,
                "rightBg": 0.099, "rightP98": 1.0, "rightP02": 0.093,
            }
        }
        self.assertEqual(audit_runtime_state(clean_dark), [])

        # Flight A/B audit catches genuine regression and vetoes bogus attribution on unreachable Control
        reg = {"flightABProbe": {"flight": "exp_card_v2", "controlStatus": "CLEAR", "treatmentStatus": "DETECTED"}}
        self.assert_rule(audit_runtime_state, reg, "QA-005")
        bogus = {"flightABProbe": {"flight": "exp_card_v2", "controlStatus": "UNREACHABLE", "treatmentStatus": "DETECTED", "claimedAttribution": "FLIGHT_REGRESSION"}}
        self.assert_rule(audit_runtime_state, bogus, "QA-001")


if __name__ == "__main__":
    unittest.main()
