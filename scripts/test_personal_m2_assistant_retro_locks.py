from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ROUTER_PATH = ROOT / "skills/personal-m2-assistant/scripts/m2-router.py"


def _run(*args: str, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROUTER_PATH), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def _large_sessions_fixture() -> str:
    payload = {
        "sessions": [
            {
                "session_id": f"m2-session-{idx}",
                "topic_id": "aidash-aidata",
                "target_repo": "AIDash",
                "title": f"AIDash Worker {idx}",
                "status": "idle",
                "source": "herdr",
                "workspace_id": "w-aidash",
                "workspace_label": "AIDash",
                "pane_id": f"w-aidash:p{idx}",
                "cwd": "~/Development/AIDash",
                "notes": "x" * 800,
                "recent_session_context": {"events": ["evt"] * 40, "details": "y" * 600},
            }
            for idx in range(1, 25)
        ],
        "workspaces": [{"workspace_id": "w-aidash", "label": "AIDash", "summary": "z" * 600}],
    }
    return json.dumps(payload, ensure_ascii=False)


def _large_targets_fixture() -> str:
    return json.dumps(
        {
            "targets": [
                {
                    "topic_id": f"aidash-topic-{idx}",
                    "target_repo": "AIDash",
                    "sub_prompt": f"更新 AIDash 指标卡片与快照 SQL 第 {idx} 轮，保留验收与回归验证。",
                    "wave_order": 1,
                }
                for idx in range(1, 120)
            ]
        },
        ensure_ascii=False,
    )


class PersonalM2AssistantRetroLocksTests(unittest.TestCase):
    def test_positive_plan_and_apply_round_trip_stays_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            plan_path = root / "plan.json"
            apply_receipt = root / "apply-receipt.json"
            sessions_json = _large_sessions_fixture()

            plan_proc = _run(
                "--plan",
                "--message",
                "继续检查 AIDash 指标并补齐回执",
                "--sessions-json",
                sessions_json,
                "--targets-json",
                json.dumps({"targets": [{"topic_id": "aidash-aidata", "target_repo": "AIDash", "sub_prompt": "检查指标"}]}),
                "--no-herdr",
                "--no-dsh",
                "--transport",
                "stdout",
                "--plan-out",
                str(plan_path),
                "--json",
            )
            self.assertEqual(plan_proc.returncode, 0, plan_proc.stderr)
            self.assertLessEqual(len(plan_proc.stdout.encode("utf-8")), 12_288)
            compact_plan = json.loads(plan_proc.stdout)
            self.assertIn("targets", compact_plan)
            self.assertTrue(plan_path.is_file())

            apply_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--approve",
                "--transport",
                "stdout",
                "--apply-receipt-file",
                str(apply_receipt),
                "--json",
            )
            self.assertEqual(apply_proc.returncode, 0, apply_proc.stderr)
            self.assertLessEqual(len(apply_proc.stdout.encode("utf-8")), 12_288)
            apply_payload = json.loads(apply_proc.stdout)
            self.assertTrue(apply_payload.get("ok"))
            self.assertTrue(apply_receipt.is_file())

            summary_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--approve",
                "--transport",
                "stdout",
                "--summary",
                "--json",
            )
            self.assertEqual(summary_proc.returncode, 0, summary_proc.stderr)
            self.assertLessEqual(len(summary_proc.stdout.encode("utf-8")), 4_096)

            alias_proc = _run(
                "--plan",
                "--message",
                "先讨论一下方案，不改代码",
                "--dir",
                str(root / "handoff"),
                "--no-herdr",
                "--no-dsh",
                "--transport",
                "stdout",
                "--json",
            )
            self.assertEqual(alias_proc.returncode, 0, alias_proc.stderr)
            alias_proc_2 = _run(
                "--plan",
                "--message",
                "先讨论一下方案，不改代码",
                "--handoff-dir",
                str(root / "handoff"),
                "--no-herdr",
                "--no-dsh",
                "--transport",
                "stdout",
                "--json",
            )
            self.assertEqual(alias_proc_2.returncode, 0, alias_proc_2.stderr)

    def test_counter_cases_full_missing_approve_and_invalid_budget(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            plan_path = root / "big-plan.json"
            large_plan = {
                "schema_version": 1,
                "plan_id": "m2p-large",
                "message": "bulk apply",
                "targets": json.loads(_large_targets_fixture())["targets"],
            }
            plan_path.write_text(json.dumps(large_plan, ensure_ascii=False, indent=2), encoding="utf-8")

            full_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--approve",
                "--transport",
                "stdout",
                "--full",
                "--json",
            )
            self.assertEqual(full_proc.returncode, 0, full_proc.stderr)
            self.assertGreater(len(full_proc.stdout.encode("utf-8")), 12_288)

            deny_proc = _run(
                "--apply",
                "--plan-file",
                str(plan_path),
                "--transport",
                "stdout",
                "--json",
            )
            self.assertNotEqual(deny_proc.returncode, 0)

            bad_budget = _run(
                "--plan",
                "--message",
                "test",
                "--no-herdr",
                "--no-dsh",
                "--json",
                "--max-bytes",
                "0",
            )
            self.assertEqual(bad_budget.returncode, 2)
            lines = [line for line in bad_budget.stderr.splitlines() if line.strip()]
            self.assertLessEqual(len(lines), 3)
            self.assertIn("skills/personal-m2-assistant/SKILL.md", bad_budget.stderr)


if __name__ == "__main__":
    unittest.main()
