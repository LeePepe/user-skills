import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/apple-qa-explorer/scripts/apple_qa_explorer.py"
sys.path.insert(0, str(SCRIPT.parent))
from qa_explorer_core import (audit_behavior_state_machine, audit_interaction_closed_loop,
                              audit_perf_metrics, audit_runtime_state)


class AppleQAExplorerTests(unittest.TestCase):
    def test_clean_counter_case_has_no_findings(self):
        state = {
            "overall": {"todayGrandTotalTokens": 150, "periodGrandTotalTokens": 500, "cliEntries": [{"id": "cli", "inputTokens": 100, "outputTokens": 50, "cachedTokens": 0, "totalTokens": 150, "isAvailable": True}]},
            "goalWorkbench": {"pulseGoalsCount": 2, "totalGoalsInArray": 2, "focusAnomalyCount": 1, "steadyDeliveredCount": 1, "filterCounts": {"all": 2, "activeAndBlocked": 1, "needsOptimization": 0, "delivered": 1}},
            "statusBar": {"stateKind": "populated", "buttonTitle": "150", "toolTip": "Live", "statusBarTodayTotalTokens": 150, "statusBarPeriodTotalTokens": 500, "summaryMenuTitles": ["cli: 150"]},
        }
        self.assertEqual(audit_runtime_state(state), [])
        self.assertEqual(audit_perf_metrics(state), [])
        self.assertEqual(audit_behavior_state_machine(state), [])
        self.assertEqual(audit_interaction_closed_loop(state), [])

    def test_qa006_perf_positive_and_counter(self):
        bad = {"perfMetrics": {"hitchCount": 1, "droppedFramePct": 6, "p95FrameTimeMs": 18, "viewBodyEvaluationsPerAction": 41, "redundantStateMutations": 1, "actionLatencies": [{"latencyMs": 251}]}}
        findings = audit_perf_metrics(bad)
        self.assertTrue(findings)
        self.assertTrue(all(item["rule_id"] == "QA-006" and item["kind"] == "[PERF_BUG]" for item in findings))
        self.assertEqual(audit_perf_metrics({"perfMetrics": {"hitchCount": 0, "droppedFramePct": 1, "p95FrameTimeMs": 8}}), [])

    def test_qa007_behavior_positive_and_counter(self):
        bad = {"loadingState": {"isLoading": True, "loadingElapsedMs": 6000, "dataLoaded": True}, "selectionState": {"visibleItemCount": 3, "isEmptyStateVisible": True, "isContentVisible": True}}
        findings = audit_behavior_state_machine(bad)
        self.assertGreaterEqual(len(findings), 2)
        self.assertTrue(all(item["rule_id"] == "QA-007" for item in findings))
        self.assertEqual(audit_behavior_state_machine({"loadingState": {"isLoading": False}, "selectionState": {"visibleItemCount": 1, "isContentVisible": True}}), [])

    def test_qa008_interaction_positive_and_counter(self):
        bad = {"interactionLog": [
            {"action": "open_statusbar", "after": {"isPanelOpen": True}},
            {"action": "close_statusbar", "after": {"isPanelOpen": True}},
            {"action": "scroll", "contentHeight": 1000, "viewportHeight": 400, "scrollDelta": 0},
        ], "focusState": {"focusExpected": True, "focusedElement": None}, "axSnapshot": {"role": "AXButton", "frame": {"width": 20, "height": 20}}}
        findings = audit_interaction_closed_loop(bad)
        self.assertGreaterEqual(len(findings), 3)
        self.assertTrue(all(item["rule_id"] == "QA-008" for item in findings))
        self.assertEqual(audit_interaction_closed_loop({"interactionLog": [{"action": "scroll", "contentHeight": 100, "viewportHeight": 400, "scrollDelta": 0}], "focusState": {"focusExpected": False}}), [])

    def test_cli_reports_all_new_dimensions(self):
        state = {"perfMetrics": {"hitchCount": 1}, "loadingState": {"isLoading": True, "loadingElapsedMs": 6001}}
        proc = subprocess.run([sys.executable, str(SCRIPT), "inspect-app", "--app", "Test", "--spec-json", json.dumps(state), "--dimension", "perf", "--strict"], cwd=ROOT, text=True, capture_output=True)
        payload = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(payload["perf_bug_count"], 1)
        self.assertEqual(payload["behavior_bug_count"], 0)
        self.assertEqual(payload["total_findings"], 1)


if __name__ == "__main__":
    unittest.main()
