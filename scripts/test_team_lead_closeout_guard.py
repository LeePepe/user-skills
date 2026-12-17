import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/team-lead/scripts/goal-queue.py"
SCRIPTS = ROOT / "skills/team-lead/scripts"
sys.path.insert(0, str(SCRIPTS))
from closeout_guard import parse_contract_stamp  # noqa: E402
import workflow_state  # noqa: E402


def make_goal(directory, events, *, pr=True):
    root = Path(directory)
    task = {"task_id": "TK1", "status": "done", "title": "synthetic"}
    if pr:
        task["pr"] = "https://example.test/pull/42"
    (root / "queue.json").write_text(json.dumps({"goal": "synthetic", "problem_id": "problem-test", "tasks": [task]}))
    header = "# Goal: synthetic\n- 合同版本: team-lead@HEAD\n\n## Events\n"
    (root / "ledger.md").write_text(header + "\n".join(events) + "\n")
    return root


def run_closeout(root, *extra):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "closeout", "--handoff-dir", str(root), *extra],
        text=True, capture_output=True,
    )


class CloseoutGuardTests(unittest.TestCase):
    def test_premature_closeout_blocked_all_three_reasons(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=PR_MONITOR | id=E1 | ref=https://example.test/pull/42 | note=workflow_timeout pre-review-check exit=1"])
            result = run_closeout(root)
            payload = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(payload["ok"])
            self.assertFalse(payload["goal_done_written"])
            self.assertNotIn("EVT=GOAL_DONE", (root / "ledger.md").read_text())
            for reason in ("missing_required_review_pass", "pre_review_blocked", "ci_pending_or_timeout"):
                self.assertIn(reason, payload["reasons"])

    def test_missing_review_and_prereview_blocked_without_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=DISPATCHED | id=E1 | note=pre-review-check exit=1"])
            payload = json.loads(run_closeout(root).stdout)
            self.assertEqual(payload["ok"], False)
            self.assertIn("missing_required_review_pass", payload["reasons"])
            self.assertIn("pre_review_blocked", payload["reasons"])
            self.assertNotIn("ci_pending_or_timeout", payload["reasons"])

    def test_normal_pr_closeout_stamps_iso_timestamp_and_runtime_sha(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS", "- 2026-01-01T00:02:00Z | EVT=PR_CHECKS_GREEN | id=E2 | ref=https://example.test/pull/42"])
            result = run_closeout(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            line = next(line for line in (root / "ledger.md").read_text().splitlines() if "EVT=GOAL_DONE" in line)
            self.assertRegex(line, r"^- \\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:[+-]\\d{2}:\\d{2}|Z) \\| EVT=GOAL_DONE \\|")
            self.assertRegex(line, r"runtime_skill_sha256=[0-9a-f]{64}")
            self.assertIn("repo_baseline=", line)
            self.assertIn("skill_version=", line)
            self.assertIn("contract=team-lead@", line)
            self.assertNotIn("contract=team-lead@HEAD", line)
            self.assertNotIn("team-lead@team-lead@", line)

    def test_unblocked_after_resolution_allows_closeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=PR_MONITOR | id=E1 | ref=https://example.test/pull/42 | note=workflow_timeout pre-review-check exit=1", "- 2026-01-01T00:01:00Z | EVT=RESOLVED | id=E2 | note=pre-review-check exit=0", "- 2026-01-01T00:02:00Z | EVT=REVIEW_PASS | id=E3 | note=PASS", "- 2026-01-01T00:03:00Z | EVT=PR_CHECKS_GREEN | id=E4 | ref=https://example.test/pull/42"])
            result = run_closeout(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["goal_done_written"])

    def test_no_pr_local_only_and_no_review_required_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS"], pr=False)
            self.assertEqual(run_closeout(root).returncode, 0)
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, [], pr=False)
            self.assertEqual(run_closeout(root, "--no-review-required").returncode, 0)

    def test_authorized_hold_allows_pending_ci_and_reduces_done(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=PR_MONITOR | id=E1 | ref=https://example.test/pull/42 | note=workflow_timeout", "- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E2 | note=PASS", "- 2026-01-01T00:02:00Z | EVT=OWNER_DECISION | id=E3 | note=HOLD_CLOSEOUT_AUTHORIZED"])
            payload = json.loads(run_closeout(root).stdout)
            reduced = workflow_state.reduce_ledger(root)
            self.assertEqual(payload["returncode"] if "returncode" in payload else 0, 0)
            self.assertTrue(payload["authorized_hold"])
            self.assertEqual(reduced.status, "done")
            self.assertTrue(reduced.goal_is_done)

    def test_goal_level_review_pass_clears_goal_level_review_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=REVIEW_FAIL | id=E1 | note=goal review failed", "- 2026-01-01T00:01:00Z | EVT=REVIEW_FAIL | id=E2 | note=goal review failed", "- 2026-01-01T00:02:00Z | EVT=REVIEW_PASS | id=E3 | note=goal review passed"])
            result = run_closeout(root)
            self.assertEqual(workflow_state.reduce_ledger(root).failures, [])
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_version_traceability_and_legacy_read_compat(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = subprocess.run([sys.executable, str(SCRIPT), "enqueue", "--handoff-dir", str(root), "--task-id", "TK1", "--title", "synthetic"], text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = (root / "ledger.md").read_text()
            self.assertRegex(text, r"runtime_skill_sha256=[0-9a-f]{64}")
            self.assertIn("repo_baseline=", text)
            self.assertNotIn("team-lead@HEAD", text)
            original = (ROOT / "skills/team-lead/SKILL.md").read_text()
            altered = root / "SKILL.md"
            altered.write_text(original + "\\ntraceability-test\\n")
            from closeout_guard import resolve_team_lead_contract_stamp
            self.assertNotEqual(resolve_team_lead_contract_stamp(ROOT / "skills/team-lead")["runtime_skill_sha256"], resolve_team_lead_contract_stamp(root)["runtime_skill_sha256"])
        parsed = parse_contract_stamp(["# Goal: x", "- 合同版本: team-lead@HEAD", "## Events"])
        self.assertEqual(parsed["declared_contract"], "team-lead@HEAD")
        self.assertIsNone(parsed["runtime_skill_sha256"])
        self.assertFalse(parsed["exact"])


if __name__ == "__main__":
    unittest.main()
