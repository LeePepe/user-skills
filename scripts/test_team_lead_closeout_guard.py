import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/team-lead/scripts/goal-queue.py"


def make_goal(events, *, pr=True):
    root = Path(tempfile.mkdtemp())
    task = {"task_id": "TK1", "status": "done", "title": "synthetic"}
    if pr:
        task["pr"] = "https://example.test/pull/42"
    (root / "queue.json").write_text(json.dumps({"goal": "synthetic", "problem_id": "problem-test", "tasks": [task]}))
    (root / "ledger.md").write_text("# Goal: synthetic\n- 合同版本: team-lead@HEAD\n\n## Events\n" + "\n".join(events) + "\n")
    return root


def run_closeout(root, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), "closeout", "--handoff-dir", str(root), *extra], text=True, capture_output=True)


class CloseoutGuardTests(unittest.TestCase):
    def test_premature_closeout_is_blocked_without_goal_done(self):
        root = make_goal(["- 2026-01-01T00:00:00Z | EVT=PR_MONITOR | id=E1 | ref=https://example.test/pull/42 | note=workflow_timeout pre-review-check exit=1"])
        result = run_closeout(root)
        self.assertEqual(result.returncode, 1)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["goal_done_written"])
        self.assertIn("missing_required_review_pass", payload["reasons"])
        self.assertIn("pre_review_blocked", payload["reasons"])
        self.assertNotIn("EVT=GOAL_DONE", (root / "ledger.md").read_text())

    def test_normal_pr_closeout_stamps_event(self):
        root = make_goal([
            "- 2026-01-01T00:00:00Z | EVT=DONE | id=E1",
            "- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E2 | note=PASS",
            "- 2026-01-01T00:02:00Z | EVT=PR_CHECKS_GREEN | id=E3 | ref=https://example.test/pull/42",
        ])
        result = run_closeout(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (root / "ledger.md").read_text()
        self.assertIn("EVT=GOAL_DONE", text)
        self.assertIn("runtime_skill_sha256=", text)
        self.assertIn("repo_baseline=", text)
        self.assertIn("contract=team-lead@", text)
        self.assertNotIn("contract=team-lead@HEAD", text)

    def test_local_only_does_not_require_ci(self):
        root = make_goal(["- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS"], pr=False)
        self.assertEqual(run_closeout(root).returncode, 0)

    def test_authorized_hold_allows_pending_monitor(self):
        root = make_goal([
            "- 2026-01-01T00:00:00Z | EVT=PR_MONITOR | id=E1 | ref=https://example.test/pull/42 | note=workflow_timeout",
            "- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E2 | note=PASS",
            "- 2026-01-01T00:02:00Z | EVT=OWNER_DECISION | id=E3 | note=HOLD_CLOSEOUT_AUTHORIZED",
        ])
        result = run_closeout(root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("HOLD_AUTHORIZED", (root / "ledger.md").read_text())


if __name__ == "__main__":
    unittest.main()
