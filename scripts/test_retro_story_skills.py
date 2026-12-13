#!/usr/bin/env python3
"""Unit tests for the surviving RSI-v2 skill-retro and compatibility contracts."""

from __future__ import annotations

from contextlib import redirect_stdout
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
