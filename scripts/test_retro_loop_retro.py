#!/usr/bin/env python3
"""Regression tests for the retro-loop and RSI-v2 evolution contracts."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RSI_PACKAGES = ROOT / "packages" / "rsi"
if str(RSI_PACKAGES) not in sys.path:
    sys.path.insert(0, str(RSI_PACKAGES))
from rsi_evolution import legacy_cli_compat as COMPAT  # noqa: E402

SCRIPT_DIR = ROOT / "skills" / "retro-loop" / "scripts"
ENGINE_PATH = SCRIPT_DIR / "retro_story_engine.py"
EXPORTER_PATH = SCRIPT_DIR / "trace_backfill_exporter.py"
SKILL_RETRO_PATH = ROOT / "skills" / "skill-retro" / "scripts" / "skill_retro.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class RetroLoopContractTests(unittest.TestCase):
    def test_compat_collect_bounded_json_and_skill_retro_alias(self) -> None:
        oversized = {
            "ok": True,
            "schema": "rsi-v2-compat/v1",
            "observed_report": {"items": ["x" * 2500 for _ in range(25)]},
        }
        rendered = COMPAT.render_json_payload(oversized, max_bytes=4096)
        self.assertLessEqual(len(rendered.encode("utf-8")), 4096)
        self.assertTrue(json.loads(rendered)["truncated"])

        with tempfile.TemporaryDirectory() as tmp:
            skills_root = Path(tmp) / "skills"
            (skills_root / "demo").mkdir(parents=True)
            (skills_root / "demo" / "SKILL.md").write_text(
                "---\nname: demo\ndescription: Fixture\n---\n", encoding="utf-8"
            )
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = COMPAT.main(["skill-retro", "--skills-root", str(skills_root), "--summary"])
        self.assertEqual(rc, 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["subcommand"], "skill-retro")
        self.assertEqual(payload["inventory"]["skill_count"], 1)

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
            ["discover", "--window-days", "7", "--summary"],
            ["skill-retro", "--summary"],
            ["probe", "--summary"],
            ["triage", "--summary"],
        ]
        for args in commands:
            proc = subprocess.run([sys.executable, str(ENGINE_PATH), *args], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, (args, proc.stderr))
        proc = subprocess.run(
            [sys.executable, str(SKILL_RETRO_PATH), "diagnose", "--skills-root", "/tmp/retro-loop-no-skills", "--summary"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for path, args, reference in (
            (ENGINE_PATH, ["discover", "--unknown-flag"], "skills/retro-loop/SKILL.md"),
            (EXPORTER_PATH, ["--unknown-flag"], "skills/retro-loop/SKILL.md"),
            (SKILL_RETRO_PATH, ["diagnose", "--unknown-flag"], "skills/skill-retro/references/progressive-evolution-playbook.md"),
        ):
            proc = subprocess.run([sys.executable, str(path), *args], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 2)
            self.assertLessEqual(len(proc.stderr.splitlines()), 3)
            self.assertTrue(proc.stderr.rstrip().endswith(f"Reference: {reference}"), proc.stderr)

    def test_compat_full_output_override_preserves_small_and_large_fields(self) -> None:
        small = {"schema": "rsi-v2-compat/v1", "ok": True, "observed_report": {"items": []}}
        self.assertEqual(json.loads(COMPAT.render_json_payload(small)), small)
        large = {"schema": "rsi-v2-compat/v1", "ok": True, "recommendations": [{"title": "y" * 4000} for _ in range(8)]}
        compact = json.loads(COMPAT.render_json_payload(large, max_bytes=1024))
        self.assertTrue(compact["truncated"])
        self.assertEqual(json.loads(COMPAT.render_json_payload(large, full=True)), large)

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
