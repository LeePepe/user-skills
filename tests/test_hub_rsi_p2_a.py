from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RETRO = ROOT / "skills/skill-retro/scripts/skill_retro.py"
CONTRACT = ROOT / "skills/skill-contract/scripts/skill_contract.py"
sys.path.insert(0, str(ROOT / "skills/skill-retro/scripts"))
sys.path.insert(0, str(ROOT / "skills/skill-contract/scripts"))
from retro_core.tolerance_budget import evaluate_budget
from skill_retro_core.verify_findings import verify_blind_review_findings
from contract_core.core_facts import audit_package_advisories, audit_package


class ArchitecturePoolTests(unittest.TestCase):
    def test_reproduced_architecture_smell_is_archived_not_task_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp) / "architecture.jsonl"
            ledger = Path(tmp) / "outcomes.jsonl"
            findings = [
                {"id": "arch-ok", "title": "Architecture note", "category": "architecture_smell",
                 "repro_cmd": [sys.executable, "-c", "raise SystemExit(1)"]},
                {"id": "arch-miss", "title": "Unreproduced note", "category": "architecture_smell",
                 "repro_cmd": [sys.executable, "-c", "raise SystemExit(0)"]},
            ]
            result = verify_blind_review_findings(findings, cwd=ROOT, record_outcome=True,
                                                  architecture_pool_path=pool, ledger_path=ledger)
            self.assertEqual(result["architecture_smell_pool"][0]["action"], "ARCHIVE_ARCHITECTURE_SMELL")
            self.assertEqual(result["architecture_smell_pool"][0]["classification"], "CLASS_B_ARCHITECTURE_SMELL")
            self.assertTrue(result["architecture_smell_pool"][0]["reproduced"])
            self.assertEqual(result["architecture_smell_pool"][1]["classification"], "CLASS_B_ARCHITECTURE_SMELL")
            self.assertFalse(result["architecture_smell_pool"][1]["reproduced"])
            self.assertEqual(result["architecture_smell_pool"][1]["action"], "ARCHIVE_ARCHITECTURE_SMELL")
            self.assertEqual(result["dropped_findings"], [])
            self.assertEqual(pool.stat().st_mode & 0o777, 0o600)
            pool_rows = [json.loads(line) for line in pool.read_text(encoding="utf-8").splitlines()]
            row = pool_rows[0]
            self.assertEqual(row["schema"], "architecture-smell-pool/v1")
            self.assertNotIn("title", row)
            self.assertNotIn("claim", row)
            self.assertTrue(row["finding_key"].startswith("hmac:"))
            self.assertTrue(row["project_key"].startswith("hmac:"))
            self.assertFalse(pool_rows[1]["reproduced"])
            self.assertEqual(pool_rows[1]["action"], "ARCHIVE_ARCHITECTURE_SMELL")
            verify_blind_review_findings(findings, cwd=ROOT, architecture_pool_path=pool, ledger_path=ledger)
            self.assertEqual(len(pool.read_text(encoding="utf-8").splitlines()), 2)
            other_project = [{**findings[0], "id": "arch-ok"}]
            verify_blind_review_findings(other_project, cwd=ROOT, architecture_pool_path=pool, project_id="another-project")
            pool_rows = [json.loads(line) for line in pool.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(pool_rows), 3)
            self.assertNotEqual(pool_rows[0]["finding_key"], pool_rows[2]["finding_key"])
            self.assertEqual(ledger.read_text(encoding="utf-8") if ledger.exists() else "", "")


class OpsDrillTests(unittest.TestCase):
    def test_cli_record_list_permissions_and_public_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool = Path(tmp) / "drills.jsonl"
            env = {**os.environ, "SKILL_RETRO_OPS_DRILL_PATH": str(pool)}
            command = [sys.executable, str(RETRO), "ops-drill", "record", "--object", "database", "--scenario", "restore", "--duration-seconds", "42", "--result", "partial", "--gap", "backup validation", "--drilled-at", "2026-12-09T08:00:00Z"]
            recorded = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True)
            self.assertEqual(recorded.returncode, 0, recorded.stderr)
            listed = subprocess.run([sys.executable, str(RETRO), "ops-drill", "list", "--json"], cwd=ROOT, env=env, text=True, capture_output=True)
            self.assertEqual(listed.returncode, 0, listed.stderr)
            payload = json.loads(listed.stdout)
            self.assertEqual(payload["coverage"]["status"], "partial")
            self.assertEqual(payload["stats"]["drill_count"], 1)
            self.assertEqual(payload["stats"]["result_counts"]["partial"], 1)
            self.assertEqual(pool.stat().st_mode & 0o777, 0o600)
            public = recorded.stdout + listed.stdout
            self.assertNotIn(tmp, public)
            self.assertNotRegex(public, r"(?i)(?<![0-9a-f])[0-9a-f]{7,}(?![0-9a-f])")
            self.assertNotIn("database", public)
            private_record = json.loads(pool.read_text(encoding="utf-8"))
            self.assertEqual(private_record["object"], "database")
            self.assertEqual(private_record["scenario"], "restore")
            self.assertEqual(private_record["gap_items"], ["backup validation"])

    def test_record_rejects_personal_names_and_free_form_gap_text(self) -> None:
        from retro_core.ops_drill import record_drill
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "drills.jsonl"
            for kwargs in (
                {"object_label": "Alice", "scenario": "restore", "gap_items": []},
                {"object_label": "database", "scenario": "restore", "gap_items": ["Alice owns recovery"]},
            ):
                with self.assertRaisesRegex(ValueError, "semantic label"):
                    record_drill(duration_seconds=1, result="passed", pool_path=path, **kwargs)
            self.assertFalse(path.exists())


class BudgetEvalTests(unittest.TestCase):
    def test_compound_accumulation_and_mature_improvement_offsets(self) -> None:
        base = {
            "now": "2026-12-09T00:00:00Z",
            "registrations": [{"metric_version": "v1", "cohort": "all", "unit": "ratio", "anchor_id": "dec",
                               "accumulation_formula": "relative_compound", "offset_rule": "matured_improvement_capped",
                               "baseline_available": True, "offset_cap": 0.05}],
            "cumulative_budgets": {"v1": 0.08},
            "events": [
                {"source_event_id": "one", "metric_version": "v1", "cohort": "all", "unit": "ratio", "anchor_id": "nov", "kind": "degradation", "delta": 0.06, "at": "2026-11-01T00:00:00Z"},
                {"source_event_id": "two", "metric_version": "v1", "cohort": "all", "unit": "ratio", "anchor_id": "dec", "kind": "degradation", "delta": 0.06, "at": "2026-12-01T00:00:00Z"},
                {"source_event_id": "three", "metric_version": "v1", "cohort": "all", "unit": "ratio", "anchor_id": "dec", "kind": "improvement", "delta": -0.08, "matured": True, "improvement": True, "at": "2026-12-02T00:00:00Z"},
                {"source_event_id": "three", "metric_version": "v1", "cohort": "all", "unit": "ratio", "anchor_id": "dec", "kind": "degradation", "delta": 0.9, "at": "2026-12-02T00:00:00Z"},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "budget.jsonl"
            result = evaluate_budget(base, ledger_path=ledger)
            self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)
            rows_before = ledger.read_text(encoding="utf-8").splitlines()
            evaluate_budget(base, ledger_path=ledger)
            self.assertEqual(ledger.read_text(encoding="utf-8").splitlines(), rows_before)
            rotated = {**base, "now": "2027-01-05T00:00:00Z", "events": [],
                       "registrations": [{**base["registrations"][0], "anchor_id": "jan"}]}
            rotated_result = evaluate_budget(rotated, ledger_path=ledger)
            rotated_metric = rotated_result["cumulative_budgets"][0]
            self.assertAlmostEqual(rotated_metric["long_term_accumulation"], result["cumulative_budgets"][0]["long_term_accumulation"])
            self.assertEqual(rotated_metric["monthly_display"], {"anchor_id": "jan", "accumulation": 0.0})
        state = result["cumulative_budgets"][0]
        expected = 1.06 * 1.06 * 0.97 - 1
        self.assertAlmostEqual(state["long_term_accumulation"], expected)
        self.assertEqual(state["offset_applied"], 0.05)
        self.assertEqual(state["monthly_display"]["anchor_id"], "dec")
        self.assertAlmostEqual(state["monthly_display"]["accumulation"], (1.06 * 0.97) - 1)
        self.assertIn("review_required", result["control_flags"])
        self.assertTrue(state["pause_same_direction_auto_optimization"])

    def test_insufficient_hard_floor_denominators_are_collecting_and_exit_one_is_crash(self) -> None:
        short = evaluate_budget({"hard_floors": {"tasks": [], "script_runs": []}})
        statuses = {row["metric"]: row for row in short["hard_floors"]["availability"]}
        self.assertEqual(statuses["one_shot_success_rate"]["status"], "collecting")
        self.assertEqual(statuses["one_shot_success_rate"]["denominator"], 0)
        self.assertEqual(statuses["script_crash_rate"]["status"], "collecting")
        self.assertNotIn("one_shot_success_rate", {row["metric"] for row in short["hard_floors"]["checks"]})

        runs = [{"exit_code": 2}, {"exit_code": 1}, {"exit_code": 1}, {"exit_code": 7}] + [{"exit_code": 0} for _ in range(17)]
        measured = evaluate_budget({"hard_floors": {"script_runs": runs}})
        crash = next(row for row in measured["hard_floors"]["checks"] if row["metric"] == "script_crash_rate")
        availability = next(row for row in measured["hard_floors"]["availability"] if row["metric"] == "script_crash_rate")
        self.assertEqual(availability["denominator"], 20)
        self.assertEqual(crash["value"], 0.1)

    def test_pareto_exchange_requires_benefit_cap_and_respects_hard_floors(self) -> None:
        result = evaluate_budget({
            "hard_floors": {"tasks": [{"at": "2026-12-08T00:00:00Z", "success": True} for _ in range(10)]},
            "pareto_exchanges": [
                {"metric": "edge_metric", "degradation_pp": 5, "benefit_metric": "latency", "min_benefit_gain": 3, "observed_benefit_gain": 3},
                {"metric": "edge_metric", "degradation_pp": 5.1, "benefit_metric": "latency", "min_benefit_gain": 1, "observed_benefit_gain": 2},
                {"metric": "edge_metric", "degradation_pp": 2, "benefit_metric": "latency", "min_benefit_gain": 2, "observed_benefit_gain": 1},
                {"metric": "edge_metric", "degradation_pp": 1, "benefit_metric": "latency", "min_benefit_gain": 1, "observed_benefit_gain": 2, "hard_floor": 0.6, "projected_value": 0.59},
            ],
        })
        decisions = result["pareto_exchanges"]
        self.assertTrue(decisions[0]["accepted"])
        self.assertEqual([row["reason"] for row in decisions[1:]], [
            "degradation_exceeds_5_percentage_points", "declared_minimum_benefit_not_met", "hard_floor_crossing_forbidden"
        ])

    def test_efficiency_dead_zones_error_dedupe_and_non_overlapping_windows(self) -> None:
        data = {
            "now": "2026-12-09T00:00:00Z",
            "efficiency": [
                {"metric": "duration_ms", "baseline": 1000, "observed": 1250},
                {"metric": "duration_ms", "baseline": 1000, "observed": 1300},
                {"metric": "tokens", "baseline": 100, "observed": 125},
            ],
            "error_rate_budget_per_100": 1,
            "events": [
                {"source_event_id": f"exp-{i}", "kind": "exposure", "metric_version": "v1", "cohort": "all", "unit": "count", "anchor_id": "dec", "delta": 0, "at": "2026-12-08T00:00:00Z"}
                for i in range(100)
            ] + [
                {"source_event_id": "err-1", "kind": "error", "metric_version": "v1", "cohort": "all", "unit": "count", "anchor_id": "dec", "delta": 0, "at": "2026-12-08T00:00:00Z"},
                {"source_event_id": "err-1", "kind": "error", "metric_version": "v1", "cohort": "all", "unit": "count", "anchor_id": "dec", "delta": 0, "at": "2026-12-08T00:00:00Z"},
                {"source_event_id": "err-2", "kind": "error", "metric_version": "v1", "cohort": "all", "unit": "count", "anchor_id": "dec", "delta": 0, "at": "2026-12-08T00:00:00Z"},
            ],
            "error_windows": [
                {"start": "2026-11-20T00:00:00Z", "end": "2026-11-27T00:00:00Z", "value": 0.04, "baseline": 0.03},
                {"start": "2026-11-27T00:00:00Z", "end": "2026-12-04T00:00:00Z", "value": 0.05, "baseline": 0.04},
            ],
        }
        result = evaluate_budget(data)
        self.assertEqual([row["status"] for row in result["efficiency_tolerance"]["single_event_changes"]],
                         ["within_tolerance", "degradation", "within_tolerance"])
        self.assertEqual(result["error_budget"]["deduplicated_errors_7d"], 2)
        self.assertEqual(result["error_budget"]["per_100_exposures"], 2.0)
        self.assertTrue(result["error_budget"]["repair_triggered"])
        self.assertEqual(result["error_budget"]["consecutive_downward_windows"], 0)

    def test_additive_formula_missing_baseline_and_hard_floor_single_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "budget.jsonl"
            result = evaluate_budget({
                "now": "2026-12-09T00:00:00Z",
                "hard_floors": {"high_priority_reminders": [{"recipient_role": "manager", "created_at": "2026-12-07T00:00:00Z", "reminded_at": None}]},
                "registrations": [
                    {"metric_version": "v1", "cohort": "a", "unit": "pp", "anchor_id": "dec", "accumulation_formula": "percentage_points_additive", "offset_rule": "none", "baseline_available": False},
                    {"metric_version": "v1", "cohort": "b", "unit": "pp", "anchor_id": "dec", "accumulation_formula": "percentage_points_additive", "offset_rule": "none", "baseline_available": True},
                ],
                "events": [{"source_event_id": "e1", "metric_version": "v1", "cohort": "b", "unit": "pp", "anchor_id": "dec", "delta": 0.03, "at": "2026-12-01T00:00:00Z"},
                           {"source_event_id": "e2", "metric_version": "v1", "cohort": "b", "unit": "pp", "anchor_id": "dec", "delta": 0.02, "at": "2026-12-02T00:00:00Z"}],
                "cumulative_budgets": {"v1": 0.04},
            }, ledger_path=ledger)
            self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)
        self.assertTrue(result["hard_floors"]["blocked"])
        self.assertEqual(result["hard_floors"]["checks"][0]["denominator"], 1)
        self.assertEqual(result["hard_floors"]["checks"][0]["action"], "stop_immediately")
        rows = {row["cohort"]: row for row in result["cumulative_budgets"]}
        self.assertEqual(rows["a"]["status"], "unavailable")
        self.assertAlmostEqual(rows["b"]["long_term_accumulation"], 0.05)
        self.assertIn("review_required", result["control_flags"])


class ContractAdvisoryTests(unittest.TestCase):
    def test_long_reference_code_is_soft_advisory_under_strict_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "skills" / "demo"
            (pkg / ".claude-plugin").mkdir(parents=True)
            (pkg / "references").mkdir()
            (pkg / "SKILL.md").write_text("---\nname: demo\ndescription: Demo\ndisable-model-invocation: true\n---\n# Demo\n\nSee [guide](references/guide.md).\n", encoding="utf-8")
            (pkg / ".claude-plugin/plugin.json").write_text(json.dumps({"name": "demo", "description": "Demo", "version": "1.0.0"}), encoding="utf-8")
            (pkg / "references/guide.md").write_text("# Guide\n\n```text\n" + "line\n" * 26 + "```\n", encoding="utf-8")
            self.assertEqual(audit_package(pkg), [])
            advisory = next(item for item in audit_package_advisories(pkg) if item["code"] == "fenced-code-lines")
            self.assertEqual(advisory["tier"], "soft_advisory_exit_0")
            self.assertEqual(advisory["lines"], 26)
            cli = subprocess.run([sys.executable, str(CONTRACT), "audit", "--root", str(pkg.parent), "--skills", "demo", "--strict", "--no-cache"], cwd=ROOT, text=True, capture_output=True)
            self.assertEqual(cli.returncode, 0, cli.stderr)
            report = json.loads(cli.stdout)
            self.assertEqual(report["findings"], [])
            self.assertTrue(any(item["code"] == "fenced-code-lines" for item in report["advisories"]))


if __name__ == "__main__":
    unittest.main()
