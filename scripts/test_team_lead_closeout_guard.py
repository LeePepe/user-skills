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
            result = run_closeout(root)
            payload = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(payload["ok"])
            self.assertFalse(payload["goal_done_written"])
            self.assertNotIn("EVT=GOAL_DONE", (root / "ledger.md").read_text())
            self.assertIn("missing_required_review_pass", payload["reasons"])
            self.assertIn("pre_review_blocked", payload["reasons"])
            self.assertNotIn("ci_pending_or_timeout", payload["reasons"])

    def test_normal_pr_closeout_stamps_iso_timestamp_and_runtime_sha(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS", "- 2026-01-01T00:02:00Z | EVT=PR_CHECKS_GREEN | id=E2 | ref=https://example.test/pull/42"])
            result = run_closeout(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            line = next(line for line in (root / "ledger.md").read_text().splitlines() if "EVT=GOAL_DONE" in line)
            pattern = r"^- \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z) \| EVT=GOAL_DONE \|"
            self.assertRegex(line, pattern)
            self.assertIsNone(re.search(pattern, "TOTAL_GARBAGE"))
            timestamp = line.split(" | ", 1)[0][2:]
            from datetime import datetime
            datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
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

    def test_owner_repo_and_hyphenated_pr_monitor_block_pending_ci(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, [
                "- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS",
                "- 2026-01-01T00:01:00Z | EVT=PR_MONITOR | id=E2 | pr=example/replay#423 | note=workflow_timeout",
            ])
            payload = json.loads(run_closeout(root).stdout)
            self.assertEqual(run_closeout(root).returncode, 1)
            self.assertFalse(payload["ok"])
            self.assertFalse(payload["goal_done_written"])
            self.assertIn("ci_pending_or_timeout", payload["reasons"])
            self.assertNotIn("EVT=GOAL_DONE", (root / "ledger.md").read_text())
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, [
                "- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS",
                "- 2026-01-01T00:01:00Z | EVT=PR_MONITOR | id=E2 | ref=receipts/ci-monitor-pr-407.md | note=workflow_timeout",
            ])
            root.joinpath("queue.json").write_text(json.dumps({"goal": "synthetic", "problem_id": "problem-test", "tasks": [{"task_id": "TK1", "status": "done", "pr": "—"}]}))
            payload = json.loads(run_closeout(root).stdout)
            self.assertEqual(run_closeout(root).returncode, 1)
            self.assertIn("ci_pending_or_timeout", payload["reasons"])
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS"], pr=False)
            root.joinpath("queue.json").write_text(json.dumps({"goal": "synthetic", "problem_id": "problem-test", "tasks": [{"task_id": "TK1", "status": "done", "pr": "1d4575b"}]}))
            payload = json.loads(run_closeout(root).stdout)
            self.assertEqual(run_closeout(root).returncode, 0)
            self.assertFalse(payload["has_pr"])

    def test_negated_hold_notes_do_not_bypass_pending_ci(self):
        for note in ("Owner decision: do not hold; wait for CI before closeout", "hold not authorized", "no hold before closeout"):
            with self.subTest(note=note), tempfile.TemporaryDirectory() as directory:
                root = make_goal(directory, [
                    "- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS",
                    "- 2026-01-01T00:01:00Z | EVT=PR_MONITOR | id=E2 | ref=https://example.test/pull/42 | note=workflow_timeout",
                    f"- 2026-01-01T00:02:00Z | EVT=OWNER_DECISION | id=E3 | note={note}",
                ])
                payload = json.loads(run_closeout(root).stdout)
                self.assertEqual(run_closeout(root).returncode, 1)
                self.assertFalse(payload["ok"])
                self.assertFalse(payload["authorized_hold"])
                self.assertIn("ci_pending_or_timeout", payload["reasons"])
                self.assertNotIn("EVT=GOAL_DONE", (root / "ledger.md").read_text())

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
            result = run_closeout(root)
            payload = json.loads(result.stdout)
            reduced = workflow_state.reduce_ledger(root)
            self.assertEqual(result.returncode, 0)
            self.assertTrue(payload["ok"])
            self.assertTrue(payload["authorized_hold"])
            self.assertEqual(reduced.status, "done")
            self.assertTrue(reduced.goal_is_done)

    def test_goal_level_review_pass_clears_goal_level_review_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=REVIEW_FAIL | id=E1 | note=goal review failed", "- 2026-01-01T00:01:00Z | EVT=REVIEW_FAIL | id=E2 | note=goal review failed", "- 2026-01-01T00:02:00Z | EVT=REVIEW_PASS | id=E3 | note=goal review passed"])
            result = run_closeout(root)
            self.assertEqual(workflow_state.reduce_ledger(root).failures, [])
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_symlink_and_path_traversal_rejected_before_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "real").mkdir()
            real = make_goal(base / "real", [], pr=False)
            link = base / "link"
            link.symlink_to(real, target_is_directory=True)
            self.assertNotEqual(run_closeout(link).returncode, 0)
            self.assertFalse((real / ".queue.lock").exists())
            parent = base / "parent"
            parent.mkdir()
            (parent / "goal1").symlink_to(real, target_is_directory=True)
            self.assertNotEqual(run_closeout(parent / "goal1").returncode, 0)
            self.assertNotEqual(run_closeout(real / ".." / "real").returncode, 0)
            for name in ("ledger.md", "queue.json"):
                artifact = real / name
                saved = artifact.read_text()
                artifact.unlink()
                target = base / f"{name}.target"
                target.write_text(saved)
                artifact.symlink_to(target)
                self.assertNotEqual(run_closeout(real).returncode, 0)
                artifact.unlink()
                artifact.write_text(saved)

    def test_reopened_epoch_ignores_prior_epoch_review_and_hold(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, [
                "- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS",
                "- 2026-01-01T00:01:00Z | EVT=OWNER_DECISION | id=E2 | note=HOLD_CLOSEOUT_AUTHORIZED",
                "- 2026-01-01T00:02:00Z | EVT=GOAL_DONE | id=E3",
                "- 2026-01-01T00:03:00Z | EVT=GOAL_REOPENED | id=E4 | execution_epoch=1",
                "- 2026-01-01T00:04:00Z | EVT=DONE | id=E5 | execution_epoch=1",
                "- 2026-01-01T00:05:00Z | EVT=PR_MONITOR | id=E6 | ref=https://example.test/pull/42 | execution_epoch=1 | note=workflow_timeout",
            ])
            result = run_closeout(root)
            payload = json.loads(result.stdout)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(payload["ok"])
            self.assertIn("missing_required_review_pass", payload["reasons"])
            self.assertIn("ci_pending_or_timeout", payload["reasons"])
            self.assertNotIn("EVT=GOAL_DONE", (root / "ledger.md").read_text().split("execution_epoch=1")[-1])

    def test_negated_review_pass_and_reclassified_review_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=V5=PASS (0 blocking findings, 0 failures, nonblocking p2)"])
            self.assertEqual(run_closeout(root).returncode, 0)
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS", "- 2026-01-01T00:01:00Z | EVT=REVIEW_FAIL | id=E2 | task=TK1 | note=V5=FAIL P1; scripts/verify failed", "- 2026-01-01T00:02:00Z | EVT=DONE | id=E3 | task=TK1"])
            self.assertEqual(run_closeout(root).returncode, 1)
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=REVIEW_FAIL | id=E1 | note=V5=FAIL P1; scripts/verify failed", "- 2026-01-01T00:01:00Z | EVT=REVIEW_PASS | id=E2 | note=V5=PASS (0 failures)"])
            self.assertEqual(run_closeout(root).returncode, 0)
        with tempfile.TemporaryDirectory() as directory:
            root = make_goal(directory, ["- 2026-01-01T00:00:00Z | EVT=REVIEW_PASS | id=E1 | note=PASS; pre review check exit=1"])
            self.assertEqual(run_closeout(root).returncode, 1)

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
            altered.write_text(original + "\ntraceability-test\n")
            from closeout_guard import resolve_team_lead_contract_stamp
            self.assertNotEqual(resolve_team_lead_contract_stamp(ROOT / "skills/team-lead")["runtime_skill_sha256"], resolve_team_lead_contract_stamp(root)["runtime_skill_sha256"])
        parsed = parse_contract_stamp(["# Goal: x", "- 合同版本: team-lead@HEAD", "## Events"])
        self.assertEqual(parsed["declared_contract"], "team-lead@HEAD")
        self.assertIsNone(parsed["runtime_skill_sha256"])
        self.assertFalse(parsed["exact"])


if __name__ == "__main__":
    unittest.main()
