#!/usr/bin/env python3
"""Unit tests for linear-board Valve-1 Kanban layout & write guardrails."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD_SCRIPT = ROOT / "skills" / "linear-board" / "scripts" / "kanban_guard.py"


def _load_guard():
    spec = importlib.util.spec_from_file_location("linear_kanban_guard_test_mod", GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class LinearKanbanGuardTests(unittest.TestCase):
    def _run(self, args: list[str], *, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(GUARD_SCRIPT), *args],
            cwd=str(ROOT),
            input=stdin_text,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_valid_three_layer_card_passes_and_rewrites_cindy_uri(self) -> None:
        mod = _load_guard()
        uri = "cindy://session/00000000-0000-0000-0000-000000000001?device=sample-device"
        bridge = mod.cindy_uri_to_bridge_url(uri)
        self.assertEqual(
            bridge,
            "http://127.0.0.1:18789/cindy/00000000-0000-0000-0000-000000000001?device=sample-device",
        )
        rewritten = mod.rewrite_cindy_uris_to_markdown(f"会话：`{uri}`")
        self.assertIn(f"[打开 Cindy 会话]({bridge})", rewritten)
        self.assertNotIn("cindy://", rewritten)

        good_card = (
            "### 目标\n补齐修复对比图并完成验收。\n\n"
            "### 下一步\n- [ ] 检查 [PR #42](https://git.example.com/org/repo/pull/42)\n\n"
            "---\n\n### 进展记录与指针\n"
            f"* 快捷入口：[打开 Cindy 会话]({bridge}) ｜ [Tracker #1001](https://tracker.example.com/item/1001)\n\n"
            "<!-- topic-node:demo:card-1 -->\n"
        )
        proc = self._run(["check-card", "--file", "-", "--require-anchor", "--json"], stdin_text=good_card)
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["violation_count"], 0)

    def test_card_rejects_html_raw_cindy_flightbook_missing_anchor_and_needs_me_downgrade(self) -> None:
        bad_card = (
            "<details><summary>Log</summary>old log</details>\n"
            "会话：`cindy://session/00000000-0000-0000-0000-000000000002`\n"
            "参考：https://git.example.com/gim-home/flights/blob/main/exp.md\n"
        )
        proc = self._run(
            [
                "check-card",
                "--file",
                "-",
                "--current-state",
                "In Review",
                "--target-state",
                "In Progress",
                "--current-assignee",
                "@current_user",
                "--require-anchor",
                "--json",
            ],
            stdin_text=bad_card,
        )
        self.assertEqual(proc.returncode, 2)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        codes = {v["code"] for v in data["violations"]}
        self.assertEqual(
            codes,
            {
                "no-html-details",
                "no-raw-cindy-uri",
                "link-isolation-flightbook",
                "needs-me-downgrade-lock",
                "missing-idempotent-anchor",
            },
        )

        # Explicit Owner approval unlocks leaving In Review on an otherwise clean card.
        clean_card = "### 目标\n推进下一阶段。\n<!-- card-key:demo:1 -->\n"
        ok_proc = self._run(
            [
                "check-card",
                "--file",
                "-",
                "--current-state",
                "In Review",
                "--target-state",
                "In Progress",
                "--current-assignee",
                "@current_user",
                "--owner-approved",
                "--json",
            ],
            stdin_text=clean_card,
        )
        self.assertEqual(ok_proc.returncode, 0, msg=ok_proc.stdout)

    def test_workflow_project_accepts_plain_mermaid_with_human_gate_and_styled_milestones(self) -> None:
        good_overview = (
            "### 目标\n建立自动巡检与人工验收闭环。\n\n"
            "```mermaid\n"
            "flowchart LR\n"
            "  T1[\"模拟器多场景巡检\"] --> H1{{\"👤 人工判断：真假 / 设计预期\"}}\n"
            "  H1 --> F1[\"自动修复 + 录屏验真\"] --> H2{{\"👤 人工判断：验收合入\"}}\n"
            "  classDef human fill:#FFF7ED,stroke:#D97706,stroke-width:2.5px,color:#7C2D12\n"
            "  class H1,H2 human\n"
            "```\n"
        )
        good_milestones = [
            {
                "name": "Phase 1 · 跑通闭环",
                "description": "**目标**：跑通最小闭环。\n\n**过关清单**\n- [x] 单测全绿\n- [ ] 首轮巡检通过",
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ov = Path(tmp) / "overview.md"
            ms = Path(tmp) / "milestones.json"
            ov.write_text(good_overview, encoding="utf-8")
            ms.write_text(json.dumps(good_milestones, ensure_ascii=False), encoding="utf-8")
            proc = self._run(["check-project", "--overview-file", str(ov), "--milestones-json", str(ms), "--template", "workflow", "--json"])
            self.assertEqual(proc.returncode, 0, msg=proc.stdout)
            self.assertTrue(json.loads(proc.stdout)["ok"])

    def test_workflow_project_rejects_jargon_missing_human_gate_and_unstyled_milestone(self) -> None:
        bad_overview = (
            "```mermaid\n"
            "flowchart LR\n"
            "  A[\"5 Profiles×9 Surfaces\"] --> B[\"verify_fix.py Lane A\"]\n"
            "```\n"
        )
        bad_milestones = [{"name": "Phase 2", "description": "完成首批 PR 验收"}]
        with tempfile.TemporaryDirectory() as tmp:
            ov = Path(tmp) / "overview.md"
            ms = Path(tmp) / "milestones.json"
            ov.write_text(bad_overview, encoding="utf-8")
            ms.write_text(json.dumps(bad_milestones, ensure_ascii=False), encoding="utf-8")
            proc = self._run(["check-project", "--overview-file", str(ov), "--milestones-json", str(ms), "--template", "workflow", "--json"])
            self.assertEqual(proc.returncode, 2)
            codes = {v["code"] for v in json.loads(proc.stdout)["violations"]}
            self.assertIn("human-gate-highlight-required", codes)
            self.assertIn("diagram-jargon:internal-script-name", codes)
            self.assertIn("diagram-jargon:internal-matrix-shorthand", codes)
            self.assertIn("diagram-jargon:internal-lane-code", codes)
            self.assertIn("milestone-checklist-required", codes)
            self.assertIn("milestone-style-required", codes)

    def test_check_stale_ideas_and_setup_views_dry_run_and_l2_flags(self) -> None:
        issues = [
            {"identifier": "TIA-10", "title": "Old idea", "state": {"name": "Backlog", "type": "backlog"}, "updatedAt": "2026-10-01T00:00:00Z"},
            {"identifier": "TIA-11", "title": "Fresh idea", "state": {"name": "Backlog", "type": "backlog"}, "updatedAt": "2026-12-01T00:00:00Z"},
            {"identifier": "TIA-12", "title": "Active task", "state": {"name": "In Progress", "type": "started"}, "updatedAt": "2026-09-01T00:00:00Z"},
        ]
        views_cfg = {
            "team_id": "team-1",
            "owner_id": "user-1",
            "in_review_state_id": "state-review",
            "workflow_project_ids": ["proj-wf-1"],
            "feature_project_ids": ["proj-feat-1"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            issues_path = Path(tmp) / "issues.json"
            cfg_path = Path(tmp) / "views.json"
            issues_path.write_text(json.dumps(issues), encoding="utf-8")
            cfg_path.write_text(json.dumps(views_cfg), encoding="utf-8")

            stale_proc = self._run(["check-stale-ideas", "--input-json", str(issues_path), "--days", "30", "--now", "2026-12-11T00:00:00Z", "--json"])
            self.assertEqual(stale_proc.returncode, 0, msg=stale_proc.stdout)
            stale_data = json.loads(stale_proc.stdout)
            self.assertEqual(stale_data["active_idea_count"], 2)
            self.assertEqual(stale_data["stale_count"], 1)
            self.assertEqual(stale_data["stale_ideas"][0]["identifier"], "TIA-10")

            views_proc = self._run(["setup-views", "--config-json", str(cfg_path), "--summary", "--handoff-dir", tmp])
            self.assertEqual(views_proc.returncode, 0, msg=views_proc.stdout)
            views_data = json.loads(views_proc.stdout)
            self.assertEqual(views_data["view_count"], 4)
            names = [v["name"] for v in views_data["views"]]
            self.assertEqual(names, ["⚡ Needs Me", "⚙️ 工作流", "📦 项目 / Feature", "🗂️ 其他"])

        summary_proc = self._run(["--summary"])
        self.assertEqual(summary_proc.returncode, 0, msg=summary_proc.stdout)
        self.assertTrue(json.loads(summary_proc.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
