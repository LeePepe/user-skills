#!/usr/bin/env python3
"""Regression tests for the retro-loop skill evolution contract."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_DIR = ROOT / "skills" / "retro-loop" / "scripts"
ENGINE_PATH = SCRIPT_DIR / "retro_story_engine.py"
EXPORTER_PATH = SCRIPT_DIR / "trace_backfill_exporter.py"
AUTOPILOT_PATH = SCRIPT_DIR / "multica_skills_autopilot.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RetroLoopContractTests(unittest.TestCase):
    def test_multica_collect_bounded_stdout_and_aliases(self) -> None:
        autopilot = _load(AUTOPILOT_PATH, "multica_autopilot_contract_test")
        artifact_dir = ROOT / ".test-artifacts"
        artifact_dir.mkdir(exist_ok=True)
        out_path = artifact_dir / "autopilot-collect.json"
        big_snapshot = {
            "schema": "multica-skill-retro-collect/v2",
            "ok": True,
            "collected_at": "2026-01-01T00:00:00+08:00",
            "collected_date": "2026-01-01",
            "dedup_key": "k",
            "cohort_gate": {"has_delta": True},
            "target_priority": {"label": "P3"},
            "top_findings": [{"skill": f"skill-{i}"} for i in range(10)],
            "recommendations": [{"skill": "retro-loop", "title": "x" * 2500} for _ in range(25)],
            "markdown_brief": "ok",
            "skill_retro": {"proposals": [{"skill": "retro-loop", "title": "x" * 2500} for _ in range(25)]},
        }
        with mock.patch.object(autopilot, "collect_skill_retro_snapshot", return_value=big_snapshot):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = autopilot.main(["collect", "--output", str(out_path), "--dir", str(ROOT)])
        self.assertEqual(rc, 0)
        stdout_payload = output.getvalue().encode("utf-8")
        self.assertLess(len(stdout_payload), 16_000)
        stdout_json = json.loads(output.getvalue())
        self.assertTrue(stdout_json["summary_truncated"])
        self.assertEqual(stdout_json["output_path"], str(out_path))
        full = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertGreater(len(out_path.read_bytes()), 20_000)
        self.assertEqual(len(full["recommendations"]), 25)
        self.assertTrue(autopilot._build_parser().parse_args(["file-issue", "--update-existing"]).refresh_existing)
        out_path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            artifact_dir.rmdir()

    def test_trace_modules_and_shared_runtime_fit_budgets(self) -> None:
        self.assertLessEqual(len(EXPORTER_PATH.read_text().splitlines()), 220)
        core_files = sorted((SCRIPT_DIR / "trace_backfill_core").glob("*.py"))
        self.assertTrue(core_files)
        for path in core_files:
            self.assertLessEqual(len(path.read_text().splitlines()), 750, path.name)
        runtime = SCRIPT_DIR / "skill_runtime"
        self.assertTrue(runtime.is_symlink())
        self.assertEqual(runtime.readlink(), Path("../../skill-contract/scripts/skill_runtime"))

    def test_patch_object_on_facade_reaches_core_cli(self) -> None:
        exporter = _load(EXPORTER_PATH, "trace_backfill_exporter_contract_test")
        replacement = ([], [])
        with mock.patch.object(exporter, "collect_historical_traces", return_value=replacement) as patched:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = exporter.main(["--target", "both", "--limit-goals", "0", "--limit-sessions", "0", "--dry-run", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(patched.called)
        self.assertEqual(json.loads(output.getvalue())["summary"]["total_traces"], 0)

    def test_live_cli_flags_and_self_disclosing_unknown_flags(self) -> None:
        commands = [
            ["discover", "--days", "7", "--no-auto-propose"],
            ["agent-efficiency", "--days", "7", "--no-auto-propose"],
            ["skill-roi", "--days", "7", "--no-auto-propose", "--skills-root", "/tmp/retro-loop-no-skills", "--dev-root", "/tmp/retro-loop-no-dev", "--dsh-sessions", "/tmp/retro-loop-no-sessions", "--no-icloud-mirror"],
            ["discover", "--window-days", "7", "--summary"],
            ["agent-efficiency", "--window-days", "7", "--summary"],
            ["skill-roi", "--window-days", "7", "--summary", "--skills-root", "/tmp/retro-loop-no-skills", "--dev-root", "/tmp/retro-loop-no-dev", "--dsh-sessions", "/tmp/retro-loop-no-sessions", "--no-icloud-mirror"],
        ]
        for args in commands:
            proc = subprocess.run([sys.executable, str(ENGINE_PATH), *args], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, (args, proc.stderr))
        for path, args in ((ENGINE_PATH, ["discover", "--unknown-flag"]), (EXPORTER_PATH, ["--unknown-flag"]), (AUTOPILOT_PATH, ["collect", "--unknown-flag"])):
            proc = subprocess.run([sys.executable, str(path), *args], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertLessEqual(len(proc.stderr.splitlines()), 3)
            self.assertTrue(proc.stderr.rstrip().endswith("Reference: skills/retro-loop/SKILL.md"))

    def test_multica_collect_counter_case_full_fields_and_full_override(self) -> None:
        autopilot = _load(AUTOPILOT_PATH, "multica_autopilot_counter_case_test")
        small_snapshot = {"schema": "multica-skill-retro-collect/v2", "ok": True, "top_findings": [], "skill_retro": {"proposals": []}, "markdown_brief": "ok"}
        with mock.patch.object(autopilot, "collect_skill_retro_snapshot", return_value=small_snapshot):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = autopilot.main(["collect"])
        self.assertEqual(rc, 0)
        payload = json.loads(output.getvalue())
        self.assertIn("markdown_brief", payload)
        self.assertNotIn("summary_truncated", payload)
        with mock.patch.object(autopilot, "collect_skill_retro_snapshot", return_value={**small_snapshot, "recommendations": [{"title": "y" * 4000} for _ in range(8)]}):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = autopilot.main(["collect", "--full"])
        self.assertEqual(rc, 0)
        self.assertIn("recommendations", json.loads(output.getvalue()))

    def test_default_report_output_is_bounded_without_truncating_small_reports(self) -> None:
        engine = _load(ENGINE_PATH, "retro_story_engine_output_budget_test")
        oversized = {
            "ok": True,
            "window_days": 7,
            "low_roi_proposals": [{"detail": "x" * 20_000}],
            "unbounded_detail": "y" * 20_000,
        }
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            engine._emit_cli_report(oversized, False, ("ok", "window_days", "low_roi_proposals"))
        self.assertLess(len(output.getvalue().encode("utf-8")), 16_000)
        self.assertEqual(json.loads(output.getvalue()), {"summary": True, "truncated": True})

        bounded = {"ok": True, "window_days": 7, "findings": ["first", "second"]}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            engine._emit_cli_report(bounded, False, ("ok", "window_days", "findings"))
        self.assertEqual(json.loads(output.getvalue()), bounded)

    def test_eval_drawer_and_plugin_contract(self) -> None:
        drawer = json.loads((ROOT / "skills/retro-loop/references/eval-cases.json").read_text())
        cases = drawer["active_cases"]
        self.assertGreaterEqual(len(cases), 8)
        self.assertLessEqual(len(cases), 12)
        counter_cases = [case for case in cases if case.get("expect_exit", 0) != 0 or case.get("should_trigger") is False or case.get("forbidden_regex") or case.get("negative_cmd")]
        self.assertGreaterEqual(len(counter_cases) / len(cases), 0.33)
        plugin = json.loads((ROOT / "skills/retro-loop/.claude-plugin/plugin.json").read_text())
        self.assertEqual(plugin["version"], "2.0.2")


if __name__ == "__main__":
    unittest.main()
