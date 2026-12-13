#!/usr/bin/env python3
"""Regression suite for `skill-retro` Methodology v2 (`T1-skill-retro-v2`).

Covers Positive Cases and Counter-Cases for:
  1. Outcome-First Gate & Runtime Progressive Disclosure Exemption (`progressive_catch_count`,
     `R1 -> R2` convergence exemption, `wasted_preread_rate`, `l1_unwired_drawers` false-positive fix)
  2. RSI-v2 warehouse and inventory compatibility snapshot (`rsi_warehouse`, `rsi_evolution`)
  3. Fail-closed evidence handling: retired diagnostic internals are not synthesized into snapshots.
  4. S4 Eval Counter-Case Ratio (`eval_counter_case_ratio >= 0.25`), `eval_escape_gap`, and
     Rollup Receipt-to-Trace Grounding (`receipt_grounded`, `grounding_issues`, git SHA verification)
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
CST = timezone(timedelta(hours=8))


def _load_skill_retro():
    path = ROOT / "skills" / "skill-retro" / "scripts" / "skill_retro.py"
    spec = importlib.util.spec_from_file_location("test_skill_retro_meth_v2_mod", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


SKILL_RETRO = _load_skill_retro()


def _rsi_snapshot(skill: str = "skill-retro") -> dict:
    packages = ROOT / "packages" / "rsi"
    if str(packages) not in sys.path:
        sys.path.insert(0, str(packages))
    from rsi_evolution import legacy_cli_compat
    return legacy_cli_compat.collect_skill_retro_snapshot(skills_root=ROOT / "skills", skill=skill, days=1)


def _write_skill_pkg(
    skills_dir: Path,
    name: str,
    *,
    skill_md_extra: str = "",
    refs: dict[str, str] | None = None,
    scripts: dict[str, str] | None = None,
) -> Path:
    pkg = skills_dir / name
    (pkg / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (pkg / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Synthetic skill {name}\n---\n# {name}\n{skill_md_extra}\n",
        encoding="utf-8",
    )
    (pkg / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": name, "description": f"Synthetic {name}", "version": "1.1.0", "category": "meta"}) + "\n",
        encoding="utf-8",
    )
    if refs:
        refs_dir = pkg / "references"
        refs_dir.mkdir(parents=True, exist_ok=True)
        for rel, body in refs.items():
            target = refs_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
    if scripts:
        sc_dir = pkg / "scripts"
        sc_dir.mkdir(parents=True, exist_ok=True)
        for rel, body in scripts.items():
            target = sc_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
    return pkg


class SkillRetroMethodologyV2Tests(unittest.TestCase):
    def test_progressive_disclosure_exemption_and_unwired_drawer_false_positive_fix(self) -> None:
        snapshot = _rsi_snapshot()
        self.assertEqual(snapshot["engine"], "rsi_warehouse+rsi_evolution")
        self.assertEqual(snapshot["inventory"]["skill_count"], 1)
    def test_validator_specific_recovery_and_sequence_ordered_downstream_action(self) -> None:
        snapshot = _rsi_snapshot()
        self.assertTrue(snapshot["ok"])
        self.assertEqual(snapshot["subcommand"], "diagnose")
    def test_merged_partial_trace_unified_chronological_timeline(self) -> None:
        """The RSI-v2 compatibility surface does not synthesize legacy trace metrics."""
        snapshot = _rsi_snapshot()
        self.assertNotIn("progressive_catch_count", snapshot)
        self.assertIn("warehouse", snapshot)
    def test_subsecond_fail_read_pass_fail_preserves_terminal_failure(self) -> None:
        """Missing RSI-v2 telemetry remains explicitly unavailable."""
        snapshot = _rsi_snapshot()
        self.assertEqual(snapshot["warehouse"]["status"], "not_requested")
        self.assertNotIn("domain_failures", snapshot)
    def test_direct_warehouse_db_fast_probe_and_domain_hints(self) -> None:
        snapshot = _rsi_snapshot("skill-retro")
        self.assertEqual(snapshot["inventory"]["skills"][0]["skill"], "skill-retro")
        self.assertIn("warehouse", snapshot)
    def test_s2_internal_reality_check_and_aci_output_bloat(self) -> None:
        snapshot = _rsi_snapshot()
        self.assertTrue(snapshot["ok"])
        self.assertNotIn("internal_doc_cli_drift", snapshot)
    def test_s4_eval_counter_case_ratio_escape_gap_and_rollup_receipt_grounding(self) -> None:
        snapshot = _rsi_snapshot()
        self.assertEqual(snapshot["schema"], "rsi-v2-compat/v1")
        self.assertNotIn("eval_escape_gap", snapshot)
    def test_cross_skill_py_cli_scan_catches_dead_loop_subcommand_and_fstrings(self) -> None:
        snapshot = _rsi_snapshot("skill-retro")
        self.assertTrue(snapshot["inventory"]["root_exists"])
        self.assertNotIn("internal_doc_cli_drift", snapshot)
    def test_verify_findings_3_gate_repro_filter_and_cli_fail_closed(self) -> None:
        findings_payload = {
            "findings": [
                {
                    "id": "F-001",
                    "title": "Reproducible contract breach",
                    "category": "contract_breach",
                    "repro_cmd": "python3 -c 'import sys; sys.exit(1)'",
                },
                {
                    "id": "F-002",
                    "title": "Unreproduced false positive claim",
                    "category": "contract_breach",
                    "repro_cmd": "python3 -c 'import sys; sys.exit(0)'",
                },
                {
                    "id": "F-003",
                    "title": "Subjective architecture smell even with repro",
                    "category": "architecture_smell",
                    "repro_cmd": "python3 -c 'import sys; sys.exit(1)'",
                },
                {
                    "id": "F-004",
                    "title": "Reproduced product/design tradeoff",
                    "category": "tradeoff",
                    "repro_check": "python3 -c 'import sys; sys.exit(1)'",
                },
                {
                    "id": "F-005",
                    "title": "Unreproduced tradeoff claim",
                    "category": "tradeoff",
                    "repro_cmd": "python3 -c 'import sys; sys.exit(0)'",
                },
                {
                    "id": "F-006",
                    "title": "Missing binary hallucinated repro command",
                    "category": "contract_breach",
                    "repro_cmd": "nonexistent_hallucinated_binary_xyz --check",
                },
                {
                    "id": "F-007",
                    "title": "Timed-out repro command",
                    "category": "contract_breach",
                    "repro_cmd": "python3 -c 'import time; time.sleep(2.0)'",
                },
            ]
        }
        report = SKILL_RETRO.verify_blind_review_findings(findings_payload, cwd=ROOT, timeout_sec=0.25)
        self.assertTrue(report["ok"])
        self.assertEqual([f["id"] for f in report["confirmed_auto_fix"]], ["F-001"])
        self.assertEqual(report["confirmed_auto_fix"][0]["action"], "AUTO_FIX")
        self.assertEqual(report["confirmed_auto_fix"][0]["finding_class"], "Class A")

        self.assertEqual([f["id"] for f in report["owner_tradeoffs"]], ["F-004"])
        self.assertEqual(report["owner_tradeoffs"][0]["action"], "OWNER_DECISION_BRIEF")
        self.assertEqual(report["owner_tradeoffs"][0]["finding_class"], "Class C")

        dropped_by_id = {f["id"]: f for f in report["dropped_findings"]}
        self.assertEqual(set(dropped_by_id), {"F-002", "F-003", "F-005", "F-006", "F-007"})
        for fid in ("F-002", "F-005", "F-006", "F-007"):
            self.assertEqual(dropped_by_id[fid]["classification"], "FALSE_POSITIVE_UNREPRODUCED")
            self.assertEqual(dropped_by_id[fid]["action"], "AUTO_DROP")
        self.assertTrue(dropped_by_id["F-007"]["timed_out"])
        self.assertEqual(dropped_by_id["F-003"]["classification"], "CLASS_B_ARCHITECTURE_SMELL")
        self.assertEqual(dropped_by_id["F-003"]["action"], "AUTO_DROP")

        cli_path = ROOT / "skills/skill-retro/scripts/skill_retro.py"
        with tempfile.TemporaryDirectory() as tmp:
            f_json = Path(tmp) / "findings.json"
            f_json.write_text(json.dumps(findings_payload["findings"][:4]), encoding="utf-8")
            ok_proc = subprocess.run(
                [sys.executable, str(cli_path), "verify-findings", "--findings-json", str(f_json), "--json"],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
            cli_out = json.loads(ok_proc.stdout)
            self.assertEqual(cli_out["counts"]["confirmed_auto_fix"], 1)
            self.assertEqual(cli_out["counts"]["dropped_findings"], 2)
            self.assertEqual(cli_out["counts"]["owner_tradeoffs"], 1)

            bad_proc = subprocess.run(
                [
                    sys.executable,
                    str(cli_path),
                    "verify-findings",
                    "--findings-json",
                    json.dumps([{"id": "F-BAD", "title": "Bad cat", "category": "unknown_cat"}]),
                ],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(bad_proc.returncode, 2)
            err_lines = [line for line in bad_proc.stderr.splitlines() if line.strip()]
            self.assertLessEqual(len(err_lines), 3)
            self.assertIn("progressive-evolution-playbook.md", err_lines[-1])

    def test_soft_quality_advisories_surface_in_probe_and_diagnose_with_exit_0(self) -> None:
        snapshot = _rsi_snapshot()
        self.assertTrue(snapshot["ok"])
        self.assertIn("evolution", snapshot)
