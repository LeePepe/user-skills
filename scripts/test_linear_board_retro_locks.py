#!/usr/bin/env python3
"""Regression tests for linear-board progressive evolution physical locks (Positive + Counter-Case Replay)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINEAR_SYNC_WRAPPER = ROOT / "skills" / "linear-board" / "scripts" / "linear-sync.py"
DAILY_BRIEF = ROOT / "skills" / "linear-board" / "scripts" / "daily-brief.py"
BOT_BRIDGE = ROOT / "skills" / "linear-board" / "scripts" / "linear-bot-bridge.py"
BACKLOG_GROOMER = ROOT / "skills" / "linear-board" / "scripts" / "backlog_groomer.py"
EMAIL_PIPELINE = ROOT / "skills" / "linear-board" / "scripts" / "email-action-pipeline.py"
ROOT_TRACKER = ROOT / "skills" / "linear-board" / "scripts" / "root_tracker.py"


class LinearBoardRetroLocksTests(unittest.TestCase):
    def _run_cli(self, script: Path, args: list[str], *, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args],
            cwd=str(ROOT),
            input=stdin_text,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_wrapper_stays_within_thin_wrapper_line_cap(self) -> None:
        lines = LINEAR_SYNC_WRAPPER.read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 25, "linear-sync.py wrapper must remain <=25 lines for Valve 4 S3")
        self.assertIn("CANONICAL", "\n".join(lines))

    def test_positive_replay_idea_accepts_milestone_parent_and_legacy_project_alias(self) -> None:
        proc = self._run_cli(
            LINEAR_SYNC_WRAPPER,
            [
                "idea",
                "--title",
                "[Replay] Test Idea",
                "--description",
                "Verify historical exit=2 flags are softened",
                "--project",
                "Agent Workflow",
                "--milestone",
                "Skills Workflow",
                "--parent-issue",
                "TIA-478",
                "--mode",
                "observe",
                "--json",
            ],
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "observe")

    def test_positive_replay_ensure_goal_ignores_ledger_derived_title_and_description_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff_dir = Path(tmp) / "handoff" / "demo-goal"
            handoff_dir.mkdir(parents=True)
            (handoff_dir / "ledger.md").write_text(
                "# Goal: demo-goal\n"
                "- 目标: Verify ensure-goal flag compatibility\n"
                "- Owner: tianpei · TL: demo-goal-tl-r1\n"
                "- 合同版本: team-lead@HEAD\n\n"
                "## Tasks\n"
                "| ID | 依赖 | 标题 | 负责 | 状态 | PR/head |\n"
                "|---|---|---|---|---|---|\n"
                "| T1 | — | Demo | demo-goal-tl-r1 | in_progress | — |\n\n"
                "## Events\n",
                encoding="utf-8",
            )
            snapshot = {
                "team": {
                    "id": "team-tia",
                    "key": "TIA",
                    "states": {"nodes": [{"id": "st-todo", "name": "Todo", "type": "unstarted"}]},
                    "labels": {"nodes": []},
                    "projects": {"nodes": [{"id": "proj-us", "name": "user-skills"}]},
                },
                "issue": {},
            }
            snap_file = Path(tmp) / "snapshot.json"
            snap_file.write_text(json.dumps(snapshot), encoding="utf-8")

            proc = self._run_cli(
                LINEAR_SYNC_WRAPPER,
                [
                    "ensure-goal",
                    "--handoff-dir",
                    str(handoff_dir),
                    "--title",
                    "Ignored CLI Title",
                    "--description",
                    "Ignored CLI Description",
                    "--project",
                    "Agent Workflow",
                    "--parent-issue",
                    "TIA-478",
                    "--offline-snapshot",
                    str(snap_file),
                    "--mode",
                    "observe",
                    "--json",
                ],
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            create_muts = [m for m in payload["planned_mutations"] if m.get("operation") == "CreateIssue"]
            self.assertEqual(len(create_muts), 1)
            self.assertEqual(create_muts[0]["variables"]["input"].get("projectId"), "proj-us")

    def test_positive_replay_update_issue_maps_legacy_project_names_in_equals_and_space_forms(self) -> None:
        for flag_tokens, expected_proj in (
            (["--project", "Agent Workflow"], "user-skills"),
            (["--project=Personal project"], "Personal Products & Home"),
            (["--project", "Bing"], "Work Business"),
        ):
            proc = self._run_cli(
                LINEAR_SYNC_WRAPPER,
                ["update-issue", "--id", "TIA-463", "--state", "In Progress", *flag_tokens, "--mode", "observe", "--json"],
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["planned_mutations"][0]["variables"]["input"]["projectId"], expected_proj)

    def test_counter_case_idea_preserves_required_title_and_description_passthrough(self) -> None:
        # Counter-case 1: idea WITHOUT --title MUST still fail with exit=2 (not silently stripped!)
        missing_title = self._run_cli(LINEAR_SYNC_WRAPPER, ["idea", "--description", "No title", "--mode", "observe"])
        self.assertEqual(missing_title.returncode, 2)
        self.assertIn("skills/linear-board/references/daily-brief-and-bot.md", missing_title.stderr)

        # Counter-case 2: idea WITH --title and --description preserves both in planned CreateIssue mutation
        valid_idea = self._run_cli(
            LINEAR_SYNC_WRAPPER,
            ["idea", "--title", "Kept Title", "--description", "Kept Body", "--project", "Personal Core & Gateways", "--mode", "observe"],
        )
        self.assertEqual(valid_idea.returncode, 0, msg=valid_idea.stderr)
        payload = json.loads(valid_idea.stdout)
        inp = payload["planned_mutations"][0]["variables"]["input"]
        self.assertEqual(inp["title"], "Kept Title")
        self.assertEqual(inp["description"], "Kept Body")

    def test_counter_case_token_pair_parsing_guards_subcommand_names_and_dash_values(self) -> None:
        # 1) Pre-subcommand --title "sync" on `idea` must NOT be misidentified as `sync` subcommand
        pre_sub = self._run_cli(
            LINEAR_SYNC_WRAPPER,
            ["--title", "sync", "idea", "--description", "ensure-goal", "--mode", "observe"],
        )
        self.assertEqual(pre_sub.returncode, 0, msg=pre_sub.stderr)
        p1 = json.loads(pre_sub.stdout)
        self.assertEqual(p1["planned_mutations"][0]["variables"]["input"]["title"], "sync")
        self.assertEqual(p1["planned_mutations"][0]["variables"]["input"]["description"], "ensure-goal")

        # 2) Bare dropped flag immediately before another `--flag` must NOT swallow `--mode`
        bare_drop = self._run_cli(
            LINEAR_SYNC_WRAPPER,
            ["idea", "--title", "Test", "--milestone", "--mode", "observe"],
        )
        self.assertEqual(bare_drop.returncode, 0, msg=bare_drop.stderr)
        p2 = json.loads(bare_drop.stdout)
        self.assertEqual(p2["mode"], "observe")

        # 3a) Flag value equal to `--milestone` or `---` (non-canonical dash text) is preserved verbatim and never drops `--mode observe`
        dash_val = self._run_cli(
            LINEAR_SYNC_WRAPPER,
            ["update-issue", "--id", "TIA-463", "--description", "--milestone", "--title", "---", "--mode", "observe"],
        )
        self.assertEqual(dash_val.returncode, 0, msg=dash_val.stderr)
        p3 = json.loads(dash_val.stdout)
        self.assertEqual(p3["mode"], "observe")
        inp3 = p3["planned_mutations"][0]["variables"]["input"]
        self.assertEqual(inp3["description"], "--milestone")
        self.assertEqual(inp3["title"], "---")

        # 3b) Missing value before another known CLI flag (e.g. `idea --title --mode observe`) must STILL fail with exit=2
        missing_val = self._run_cli(
            LINEAR_SYNC_WRAPPER,
            ["idea", "--title", "--mode", "observe"],
        )
        self.assertEqual(missing_val.returncode, 2)

    def test_counter_case_all_linear_board_clis_emit_self_disclosing_drawer_pointer_on_exit_2(self) -> None:
        for script in (LINEAR_SYNC_WRAPPER, DAILY_BRIEF, BOT_BRIDGE, BACKLOG_GROOMER, EMAIL_PIPELINE, ROOT_TRACKER):
            proc = self._run_cli(script, ["--definitely-invalid-flag-xyz"])
            self.assertEqual(proc.returncode, 2, msg=f"{script.name} expected exit=2")
            self.assertIn(
                "skills/linear-board/references/daily-brief-and-bot.md",
                proc.stderr,
                msg=f"{script.name} stderr missing self-disclosing reference pointer: {proc.stderr!r}",
            )
            err_lines = [line for line in proc.stderr.splitlines() if line.strip()]
            if script != LINEAR_SYNC_WRAPPER:
                self.assertLessEqual(len(err_lines), 3, msg=f"{script.name} stderr too verbose: {proc.stderr!r}")
            self.assertTrue(any("Fix:" in line for line in err_lines), msg=f"{script.name} missing Fix:")
            self.assertTrue(any("Reference:" in line for line in err_lines), msg=f"{script.name} missing Reference:")

    def test_positive_replay_summary_and_handoff_aliases_exit_zero_and_bound_output(self) -> None:
        oversized = {"blob": "X" * 40000}
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            huge_json = temp_root / "huge.json"
            huge_json.write_text(json.dumps(oversized), encoding="utf-8")
            commands = (
                (DAILY_BRIEF, ["--summary", "--json", "--dir", str(temp_root), "--groomed-top3-json", str(huge_json)]),
                (BACKLOG_GROOMER, ["--summary", "--dir", str(temp_root), "--issues-json", str(huge_json)]),
                (EMAIL_PIPELINE, ["--summary", "--handoff-dir", str(temp_root)]),
                (BOT_BRIDGE, ["--summary", "--handoff-root", str(temp_root)]),
                (ROOT_TRACKER, ["--summary", "--dir", str(temp_root)]),
            )
            for script, args in commands:
                proc = self._run_cli(script, args)
                self.assertEqual(proc.returncode, 0, msg=f"{script.name}: {proc.stderr}")
                self.assertLessEqual(len(proc.stdout.encode("utf-8")), 15_500, msg=f"{script.name} summary output overflow")
                payload = json.loads(proc.stdout)
                self.assertTrue(payload.get("ok"), msg=f"{script.name} summary payload not ok")

    def test_positive_replay_root_tracker_and_backlog_subcommands_support_summary_and_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            commands = (
                (ROOT_TRACKER, ["collect", "--summary"]),
                (ROOT_TRACKER, ["refresh", "--summary"]),
                (ROOT_TRACKER, ["classify-jev", "--summary"]),
                (ROOT_TRACKER, ["render-html", "--dir", str(temp_root), "--summary"]),
                (ROOT_TRACKER, ["sync-teams-timeline", "--dir", str(temp_root), "--summary"]),
                (BACKLOG_GROOMER, ["scan", "--dir", str(temp_root), "--summary"]),
                (BACKLOG_GROOMER, ["groom", "--summary"]),
                (BACKLOG_GROOMER, ["top3", "--summary"]),
                (BACKLOG_GROOMER, ["loop-check", "--summary"]),
            )
            for script, args in commands:
                proc = self._run_cli(script, args)
                self.assertEqual(proc.returncode, 0, msg=f"{script.name} {args}: {proc.stderr}")
                self.assertLessEqual(len(proc.stdout.encode("utf-8")), 15_500)

    def test_positive_and_counter_email_pipeline_subcommand_summary_and_required_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temp_root = Path(tmp)
            for args in (["ingest-workiq", "--summary"], ["ingest-workiq", "--dir", str(temp_root), "--summary"]):
                proc = self._run_cli(EMAIL_PIPELINE, args)
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertLessEqual(len(proc.stdout.encode("utf-8")), 15_500)
            missing = self._run_cli(EMAIL_PIPELINE, ["ingest-workiq"])
            self.assertEqual(missing.returncode, 2)
            lines = [line for line in missing.stderr.splitlines() if line.strip()]
            self.assertLessEqual(len(lines), 3)
            self.assertTrue(any("Fix:" in line for line in lines))
            self.assertTrue(any("Reference:" in line for line in lines))

    def test_counter_root_tracker_classify_jev_requires_item_json_without_summary(self) -> None:
        proc = self._run_cli(ROOT_TRACKER, ["classify-jev"])
        self.assertEqual(proc.returncode, 2)
        lines = [line for line in proc.stderr.splitlines() if line.strip()]
        self.assertLessEqual(len(lines), 3)
        self.assertTrue(any("Fix:" in line for line in lines))
        self.assertTrue(any("Reference:" in line for line in lines))

    def test_positive_replay_daily_brief_core_window_bytes_are_bounded(self) -> None:
        core_dir = ROOT / "skills" / "linear-board" / "scripts" / "daily_brief_core"
        files = sorted(core_dir.glob("*.py"))
        self.assertTrue(files)
        for path in files:
            lines = path.read_text(encoding="utf-8").splitlines()
            windows = [lines] if len(lines) <= 260 else [lines[start : start + 260] for start in range(0, len(lines) - 259)]
            for chunk in windows:
                payload = ("\n".join(chunk) + "\n").encode("utf-8")
                self.assertLess(len(payload), 20_000, msg=f"{path.name} has >20KB 260-line window")

    def test_counter_case_daily_brief_verify_markdown_still_fails_on_malformed_markdown(self) -> None:
        proc = self._run_cli(DAILY_BRIEF, ["--verify-markdown", "-"], stdin_text="# malformed\n")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Markdown verification failed", proc.stderr)

    def test_counter_case_daily_brief_verify_markdown_rejects_empty_or_oversized_proactive_cards(self) -> None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("db_retro_lock_check", DAILY_BRIEF)
        assert spec and spec.loader
        db_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(db_mod)
        from datetime import date

        base_md, _ = db_mod.render_brief(date(2026, 11, 15), [], [], [], [])
        self.assertEqual(db_mod.validate_markdown(base_md), [])

        empty_filler_md = base_md.replace(
            "- 无已核实待办。",
            "- 无已核实待办。\n\n---\n\n## 正向讨论主动沉淀候选（Top-0 待拍板）\n\n暂无候选",
            1,
        )
        self.assertIn(
            "proactive distillation section must omit empty filler when 0 cards",
            db_mod.validate_markdown(empty_filler_md),
        )

        four_cards_block = "\n".join(
            f"- **[inst-{i}] 规则/能力**：规则 {i}\n  - **来源证据**：2 次复现 · sess-{i}\n  - **建议落点**：`AGENTS.md`（批准：`python3 skills/skill-retro/scripts/skill_retro_probe.py instincts approve inst-{i}` ｜ 驳回：`python3 skills/skill-retro/scripts/skill_retro_probe.py instincts reject inst-{i}`）"
            for i in range(1, 5)
        )
        four_cards_md = base_md.replace(
            "- 无已核实待办。",
            f"- 无已核实待办。\n\n---\n\n## 正向讨论主动沉淀候选（Top-4 待拍板）\n\n{four_cards_block}",
            1,
        )
        self.assertIn(
            "proactive distillation section exceeds 3 cards",
            db_mod.validate_markdown(four_cards_md),
        )

    def test_cli_output_bounded_json_retains_preview_items_and_hint_under_budget(self) -> None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("cli_output_test", ROOT / "skills/linear-board/scripts/cli_output.py")
        assert spec and spec.loader
        cli_output = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli_output)

        large_payload = {
            "ok": True,
            "date": "2026-12-04",
            "top3_push_candidates": [{"identifier": f"TIA-{i}", "title": f"Item {i} " + ("x" * 300)} for i in range(60)],
            "warnings": ["warn-1"],
        }
        rendered = cli_output.bounded_json(large_payload, max_bytes=4096, keep=("date", "warnings"))
        self.assertLessEqual(len(rendered.encode("utf-8")), 4096)
        parsed = json.loads(rendered)
        self.assertTrue(parsed["ok"])
        self.assertTrue(parsed["_truncated"])
        self.assertIn("_hint", parsed)
        self.assertEqual(parsed["top3_push_candidates_total"], 60)
        self.assertTrue(len(parsed["top3_push_candidates"]) >= 1)
        self.assertEqual(parsed["top3_push_candidates"][0]["identifier"], "TIA-0")


if __name__ == "__main__":
    unittest.main()
