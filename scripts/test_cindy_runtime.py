#!/usr/bin/env python3
"""Focused regression tests for the Cindy runtime skill and advisor CLI."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skills/cindy-runtime/scripts/cindy_runtime_advisor.py"
SKILL = ROOT / "skills/cindy-runtime/SKILL.md"
PLUGIN = ROOT / "skills/cindy-runtime/.claude-plugin/plugin.json"


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args], cwd=ROOT, text=True, capture_output=True, check=False
    )


class CindyRuntimeTests(unittest.TestCase):
    def test_package_shape_and_budgets(self) -> None:
        self.assertTrue(SKILL.exists())
        self.assertLessEqual(len(SKILL.read_text(encoding="utf-8").splitlines()), 140)
        self.assertLess(SKILL.stat().st_size, 8 * 1024)
        metadata = json.loads(PLUGIN.read_text(encoding="utf-8"))
        self.assertEqual(metadata["name"], "cindy-runtime")
        self.assertEqual(metadata["version"], "1.0.0")
        self.assertEqual(metadata["category"], "meta")
        self.assertEqual(metadata["description"], SKILL.read_text(encoding="utf-8").split('description: "', 1)[1].split('"', 1)[0])

    def test_recommendations_cover_all_scenarios(self) -> None:
        scenarios = ["ephemeral_check", "multi_worker_team", "cross_session_handoff", "delayed_check", "remote_compute", "rich_delivery"]
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                result = run_cli("recommend", "--scenario", scenario, "--json")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(json.loads(result.stdout)["ok"])

    def test_audit_plan_fails_closed_for_each_antipattern(self) -> None:
        plans = [
            {"sleep": True, "wait": True, "poll": True},
            {"send_to_session": "create ephemeral"},
            {"orca": "create_worker serial"},
            {"read_worker": True, "worker_status": True, "poll": True},
            {"delivery": "DELIVERY_UNKNOWN blind resend"},
            {"command": "raw ssh"},
            {"scheduler": "poll", "precheck": False},
        ]
        for plan in plans:
            with self.subTest(plan=plan):
                result = run_cli("audit-plan", "--input", json.dumps(plan), "--json")
                self.assertEqual(result.returncode, 1)
                self.assertFalse(json.loads(result.stdout)["ok"])

    def test_scheduler_poll_with_precheck_passes(self) -> None:
        result = run_cli(
            "audit-plan",
            "--input",
            json.dumps({"scheduler": "poll", "precheck": {"exit_code": 0, "hook": "schedule_set_pre_run_hook"}}),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"findings": [], "ok": True})

    def test_structured_raw_ssh_and_scheduler_semantics(self) -> None:
        for plan in (
            {"primitive": "cindy_ssh", "command": "ssh host"},
            {"scheduler": {"action": "poll", "precheck": False}},
        ):
            with self.subTest(plan=plan):
                result = run_cli("audit-plan", "--input", json.dumps(plan), "--json")
                self.assertEqual(result.returncode, 1)
                self.assertFalse(json.loads(result.stdout)["ok"])

        clean = run_cli("audit-plan", "--input", '{"primitive":"cindy_ssh","command":"cindy_ssh host"}', "--json")
        self.assertEqual(clean.returncode, 0, clean.stderr)

    def test_clean_plan_passes(self) -> None:
        result = run_cli("audit-plan", "--input", '{"primitive":"cindy_subagent","async":true}', "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"findings": [], "ok": True})


if __name__ == "__main__":
    unittest.main()
