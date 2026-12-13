#!/usr/bin/env python3
"""Unit tests for the surviving RSI-v2 skill-retro and compatibility contracts."""

from __future__ import annotations

from contextlib import redirect_stdout
from datetime import datetime
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RSI_PACKAGES = ROOT / "packages" / "rsi"
if str(RSI_PACKAGES) not in sys.path:
    sys.path.insert(0, str(RSI_PACKAGES))

from rsi_evolution import legacy_cli_compat as COMPAT  # noqa: E402


def _load_skill_retro():
    path = ROOT / "skills" / "skill-retro" / "scripts" / "skill_retro.py"
    spec = importlib.util.spec_from_file_location("skill_retro_contract_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SKILL_RETRO = _load_skill_retro()
ISSUE_BRIEF = None
_issue_brief_path = ROOT / "skills" / "issue-brief" / "scripts" / "verify_issue_format.py"
_issue_brief_spec = importlib.util.spec_from_file_location("test_retro_issue_brief", _issue_brief_path)
assert _issue_brief_spec is not None and _issue_brief_spec.loader is not None
ISSUE_BRIEF = importlib.util.module_from_spec(_issue_brief_spec)
sys.modules[_issue_brief_spec.name] = ISSUE_BRIEF
_issue_brief_spec.loader.exec_module(ISSUE_BRIEF)


def _sample_observed_report() -> dict:
    return {
        "ok": True,
        "schema": "skill-retro-diagnostic/v1",
        "wall_clock_date": "2026-11-21",
        "sample_size": 2,
        "coverage_status": "healthy",
        "summary": {"slow_flywheel_ready": True, "observation_pool_count": 1},
        "proposals": [
            {
                "id": "proposal-1",
                "skill": "team-lead",
                "layer": "L2",
                "category": "rigid_roadblock",
                "title": "Soften a CLI roadblock",
                "action": "Add a self-disclosing usage hint.",
            }
        ],
    }


class SkillRetroCompatibilityTests(unittest.TestCase):
    def test_compat_snapshot_preserves_observed_rsi_report_without_synthetic_rewrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skills_root = Path(tmp) / "skills"
            skill_dir = skills_root / "alpha"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("---\nname: alpha\ndescription: Fixture\n---\n", encoding="utf-8")
            observed = _sample_observed_report()
            snapshot = COMPAT.collect_skill_retro_snapshot(
                skills_root=skills_root,
                days=14,
                skill_retro_fn=lambda **_kwargs: observed,
            )

        self.assertTrue(snapshot["ok"])
        self.assertEqual(snapshot["schema"], "rsi-v2-compat/v1")
        self.assertEqual(snapshot["subcommand"], "diagnose")
        self.assertEqual(snapshot["engine"], "rsi_warehouse+rsi_evolution")
        self.assertEqual(snapshot["window_days"], 14)
        self.assertEqual(snapshot["inventory"]["skill_count"], 1)
        self.assertEqual(snapshot["observed_report"], observed)
        self.assertNotIn("top_findings", snapshot)

    def test_snapshot_and_issue_markdown_emit_healthy_non_empty_telemetry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skills_root = Path(tmp) / "skills"
            skill_dir = skills_root / "alpha"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
            snapshot = COMPAT.collect_skill_retro_snapshot(skills_root=skills_root, days=7)
            snapshot["date"] = "2026-12-14"
            computed = COMPAT.compute_skill_retro(skills_root=skills_root, days=7)

        self.assertGreater(snapshot["sample_size"], 0)
        self.assertGreater(computed["sample_size"], 0)
        self.assertEqual(computed["coverage_status"], "healthy")
        self.assertEqual(computed["skill_retro"]["sample_size"], computed["sample_size"])
        self.assertEqual(snapshot["sessions"], snapshot["sample_size"])
        self.assertEqual(snapshot["coverage_status"], "healthy")
        self.assertEqual(snapshot["summary"]["coverage"], "healthy")
        self.assertEqual(snapshot["skill_retro"]["coverage_status"], "healthy")
        snapshot["skill_retro"]["proposals"] = [
            {"title": "Fix H1 and R10", "detail": "Run python3 ./scripts/verify"},
            {"title": "Review EV-001", "detail": "Run python3 ./scripts/verify"},
        ]
        markdown = COMPAT.build_issue_markdown(snapshot)
        verification = ISSUE_BRIEF.verify_dual_zone_issue(markdown)
        self.assertTrue(verification["ok"], verification)
        self.assertIn("sessions=1", markdown)
        self.assertIn("coverage=healthy", markdown)
        self.assertIn("<!-- multica-skills-autopilot:skill-retro-autopilot-2026-12-14 -->", markdown)

    def test_snapshot_marks_missing_root_as_missing_with_zero_samples(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = COMPAT.collect_skill_retro_snapshot(skills_root=Path(tmp) / "missing")
        self.assertEqual(snapshot["sample_size"], 0)
        self.assertEqual(snapshot["sessions"], 0)
        self.assertEqual(snapshot["coverage"], "missing")
        self.assertEqual(snapshot["skill_retro"]["coverage_status"], "missing")

    def test_skill_roi_diagnostics_emits_consumer_list_schema_and_cst_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skills_root = Path(tmp) / "skills"
            skill_dir = skills_root / "alpha"
            (skill_dir / "references" / "nested").mkdir(parents=True)
            (skill_dir / "scripts" / "data").mkdir(parents=True)
            (skill_dir / "scripts" / "__pycache__").mkdir()
            (skill_dir / "SKILL.md").write_text("# Alpha\n", encoding="utf-8")
            (skill_dir / "references" / "nested" / "guide.md").write_text("# Guide\n", encoding="utf-8")
            (skill_dir / "references" / "eval-cases.json").write_text(
                json.dumps({"active_cases": [{"id": "EV-1", "title": "EV-1"}, {"id": "EV-2"}]}),
                encoding="utf-8",
            )
            (skill_dir / "scripts" / "valid.py").write_text("print('ok')\n", encoding="utf-8")
            (skill_dir / "scripts" / "__init__.py").write_text("", encoding="utf-8")
            (skill_dir / "scripts" / "data" / "fixture.json").write_text("{}\n", encoding="utf-8")
            (skill_dir / "scripts" / "__pycache__" / "valid.pyc").write_bytes(b"x")
            report = COMPAT.compute_skill_roi_diagnostics(skills_root=skills_root, days=7)

        detail = report["skill_details"][0]
        self.assertIsInstance(report["skills"][0]["references"], int)
        self.assertIsInstance(report["skills"][0]["scripts"], int)
        self.assertEqual(detail["scope"], "global")
        self.assertTrue(detail["references"])
        self.assertEqual([row["rel_path"] for row in detail["scripts"]], ["scripts/valid.py"])
        self.assertTrue(detail["eval_cases"])
        self.assertTrue(all(row["title"] != row["id"] for row in detail["eval_cases"]))
        for key in ("window_cst", "window_start", "window_end", "source_as_of"):
            parsed = datetime.fromisoformat(report[key])
            self.assertEqual(parsed.utcoffset().total_seconds(), 8 * 60 * 60)
        self.assertGreater(report["sample_size"], 0)
        self.assertEqual(report["coverage_status"], "healthy")

    def test_rollup_deduplicates_receipts_filters_date_and_writes_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handoff = root / "handoff"
            alpha = handoff / "skill-retro-alpha"
            beta = handoff / "skill-retro-beta"
            (alpha / "receipts").mkdir(parents=True)
            beta.mkdir(parents=True)
            (alpha / "m1-receipt.json").write_text(
                json.dumps({"skill": "alpha", "status": "OLD", "recorded_at": "2026-12-13T20:00:00+08:00"}),
                encoding="utf-8",
            )
            (alpha / "receipts" / "m1-tl-receipt.json").write_text(
                json.dumps({"skill": "alpha", "status": "FIXED_AND_MERGED", "recorded_at": "2026-12-14T20:00:00+08:00"}),
                encoding="utf-8",
            )
            (beta / "m1-receipt.json").write_text(
                json.dumps({"skill": "beta", "status": "HEALTHY_NO_ISSUES", "date": "2026-12-13"}),
                encoding="utf-8",
            )
            output = root / "rollup.json"
            markdown_output = root / "rollup.md"
            report = COMPAT.rollup(
                handoff_root=handoff,
                skills_root=root / "missing-skills",
                date="2026-12-14",
                output=output,
                markdown_output=markdown_output,
            )
            saved = json.loads(output.read_text(encoding="utf-8"))
            markdown = markdown_output.read_text(encoding="utf-8")

        self.assertEqual(report["receipt_count"], 1)
        self.assertEqual(report["receipts"][0]["skill"], "alpha")
        self.assertEqual(report["sessions"], 1)
        self.assertEqual(report["coverage_status"], "healthy")
        self.assertEqual(saved["receipt_count"], 1)
        self.assertIn("sessions=1", markdown)
        self.assertIn("coverage=healthy", markdown)
        self.assertIn("alpha", markdown)

    def test_rollup_without_matching_date_keeps_discovered_receipts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff = Path(tmp) / "handoff"
            alpha = handoff / "skill-retro-alpha"
            alpha.mkdir(parents=True)
            (alpha / "m1-receipt.json").write_text(
                json.dumps({"skill": "alpha", "status": "HEALTHY_NO_ISSUES", "date": "2026-12-13"}),
                encoding="utf-8",
            )
            report = COMPAT.rollup(
                handoff_root=handoff,
                skills_root=Path(tmp) / "missing-skills",
                date="2026-12-14",
            )
        self.assertEqual(report["receipt_count"], 1)
        self.assertEqual(report["receipts"][0]["skill"], "alpha")

    def test_skill_retro_cli_diagnose_and_probe_are_json_contracts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            skills_root = Path(tmp) / "skills"
            skill_dir = skills_root / "alpha"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("---\nname: alpha\ndescription: Fixture\n---\n", encoding="utf-8")

            output = io.StringIO()
            with redirect_stdout(output):
                rc = SKILL_RETRO.main(["diagnose", "--skills-root", str(skills_root), "--summary"])
            self.assertEqual(rc, 0)
            diagnose = json.loads(output.getvalue())
            self.assertTrue(diagnose["ok"])
            self.assertEqual(diagnose["schema"], "rsi-v2-compat/v1")
            self.assertEqual(diagnose["inventory"]["skills"][0]["skill"], "alpha")

            output = io.StringIO()
            with redirect_stdout(output):
                rc = SKILL_RETRO.main(["probe", "--skills-root", str(skills_root), "--json"])
            self.assertEqual(rc, 0)
            probe = json.loads(output.getvalue())
            self.assertEqual(probe["subcommand"], "probe")
            self.assertEqual(probe["inventory"]["skill_count"], 1)

    def test_compat_blind_review_verification_classifies_reproduced_contract_breach(self) -> None:
        finding = {
            "id": "fixture-1",
            "title": "CLI contract breach",
            "category": "contract_breach",
            "repro_cmd": [sys.executable, "-c", "raise SystemExit(3)"],
            "expect_exit": 3,
        }
        report = COMPAT.verify_blind_review_findings([finding], cwd=ROOT, timeout_sec=1)
        self.assertTrue(report["ok"])
        self.assertEqual(report["counts"]["confirmed_auto_fix"], 1)
        self.assertEqual(report["confirmed_auto_fix"][0]["action"], "AUTO_FIX")
        self.assertEqual(report["confirmed_auto_fix"][0]["exit_code"], 3)

    def test_compat_json_renderer_is_bounded_and_full_mode_is_explicit(self) -> None:
        payload = {"ok": True, "schema": "fixture/v1", "items": ["x" * 800 for _ in range(20)]}
        compact = COMPAT.render_json_payload(payload, max_bytes=1024)
        self.assertLessEqual(len(compact.encode("utf-8")), 1024)
        compact_payload = json.loads(compact)
        self.assertTrue(compact_payload["summary"])
        self.assertTrue(compact_payload["truncated"])

        full = COMPAT.render_json_payload(payload, full=True)
        self.assertEqual(json.loads(full), payload)

    def test_record_m1_receipt_writes_only_the_requested_fixture_handoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            handoff_root = Path(tmp) / "handoff"
            output = io.StringIO()
            with redirect_stdout(output):
                rc = SKILL_RETRO.main(
                    [
                        "record-m1-receipt",
                        "--skill",
                        "alpha",
                        "--status",
                        "HEALTHY_NO_ISSUES",
                        "--handoff-root",
                        str(handoff_root),
                    ]
                )
            self.assertEqual(rc, 0)
            receipt = handoff_root / "skill-retro-alpha" / "m1-receipt.json"
            self.assertTrue(receipt.is_file())
            self.assertEqual(json.loads(receipt.read_text(encoding="utf-8"))["status"], "HEALTHY_NO_ISSUES")


if __name__ == "__main__":
    unittest.main()
