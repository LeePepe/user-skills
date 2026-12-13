"""Live compatibility matrix for every RSI-v2 CLI surface."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
PYTHON = os.environ.get("PYTHON", sys.executable)


def run_script(path: str, *args: str, home: Path) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PYTHONPATH"] = str(ROOT / "packages" / "rsi")
    proc = subprocess.run(
        [PYTHON, "-B", path, *args], cwd=ROOT, env=env,
        text=True, capture_output=True, check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


class CLICompatMatrixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        skill = self.root / "skills" / "demo"
        (skill / ".claude-plugin").mkdir(parents=True)
        (skill / "references").mkdir()
        (skill / "SKILL.md").write_text(
            "---\nname: demo\ndescription: \"Demo fixture\"\n---\n\n# Demo\n",
            encoding="utf-8",
        )
        (skill / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "demo", "description": "Demo", "version": "1.0.0"}),
            encoding="utf-8",
        )
        self.db = self.root / "falcon.sqlite"
        with sqlite3.connect(self.db) as conn:
            conn.executescript(
                """
                create table sources (id integer primary key, name text);
                create table requests (
                    id integer primary key, source_id integer, summary_json text,
                    review_state text, received_request text, upstream_response text,
                    status text, received_at text
                );
                create table reviews (request_id integer, state text, note text);
                """
            )
        self.findings = json.dumps({
            "findings": [{
                "id": "F-1", "title": "fixture", "category": "contract_breach",
                "repro_cmd": [PYTHON, "-c", "import sys; sys.exit(1)"],
            }]
        })
        (self.root / "handoff").mkdir()
        (self.root / "sessions").mkdir()
        (self.root / "copilot").mkdir()
        (self.root / "legacy-clean").mkdir()
        self.pool = self.root / "candidate-instincts.jsonl"
        self.pool.write_text(json.dumps({
            "id": "inst-fixture", "status": "staging", "created_at": "2024-01-01T00:00:00Z",
            "updated_at": "2024-01-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z",
            "polarity": "repeated_improvisation", "rule_summary": "Keep the fixture rule",
            "raw_evidence": "fixture evidence", "evidence_refs": ["fixture-source"],
            "recurrence_count": 1, "domain_hint": "general", "target_hint": "general",
        }) + "\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _json(self, script: str, *args: str, rc: int = 0) -> dict:
        actual, stdout, stderr = run_script(script, *args, home=self.home)
        self.assertEqual(actual, rc, stderr)
        self.assertTrue(stdout.strip(), f"empty JSON stdout for {args!r}: {stderr}")
        payload = json.loads(stdout)
        self.assertTrue(payload, f"empty JSON payload for {args!r}")
        self.assertIsInstance(payload, dict)
        return payload

    def _skip_json(self, script: str, *args: str) -> dict:
        actual, stdout, stderr = run_script(script, *args, home=self.home)
        self.assertIn(actual, (0, 2), stderr)
        self.assertTrue(stdout.strip(), f"empty JSON stdout for allowed skip {args!r}")
        payload = json.loads(stdout)
        self.assertTrue(payload)
        self.assertIsInstance(payload, dict)
        self.assertTrue(payload.get("action") == "skip" or payload.get("new_anomalies") == 0, payload)
        return payload

    def test_all_legacy_commands_execute_and_reject_unknown_flags(self) -> None:
        script = "skills/skill-retro/scripts/skill_retro.py"
        common = ("--summary", "--skills-root", str(self.root / "skills"), "--state-path", str(self.root / "state.json"))
        commands = [
            ("probe",),
            ("triage",),
            ("falcon-health", "--db-path", str(self.db)),
            ("jev-health", "--db-path", str(self.db)),
            ("diagnose",),
            ("verify-findings", "--findings-json", self.findings, "--cwd", str(self.root), "--ledger-path", str(self.root / "legacy-outcomes.jsonl")),
            ("uptake-check", "--skills", "demo", "--target-dir", str(self.root)),
            ("emit-briefs", "--out-dir", str(self.root / "briefs")),
            ("emit-relay", "--from", "demo", "--to", "guest", "--requirement", "fixture", "--out-dir", str(self.root / "relay")),
            ("record-m1-receipt", "--skill", "demo", "--status", "HEALTHY_NO_ISSUES", "--handoff-root", str(self.root / "handoff"), "--dry-run"),
            ("rollup", "--handoff-root", str(self.root / "handoff")),
            ("skill-retro",),
            ("roi", "--db-path", str(self.db)),
            ("skill-roi", "--db-path", str(self.db)),
        ]
        for command in commands:
            with self.subTest(command=command[0]):
                payload = self._json(script, *command, *common)
                self.assertEqual(payload.get("subcommand"), command[0])

        payload = self._json(script, *common)
        self.assertEqual(payload.get("subcommand"), "diagnose")

        rc, stdout, stderr = run_script(script, "diagnose", "--unknown-compat-flag", home=self.home)
        self.assertEqual(rc, 2)
        self.assertFalse(stdout.strip())
        self.assertTrue(stderr.strip())

    def test_all_retro_core_commands_and_all_instinct_actions_are_strict(self) -> None:
        script = "skills/skill-retro/scripts/skill_retro.py"
        ledger = self.root / "outcomes.jsonl"
        archive = self.root / "archive"
        base = ("--summary",)

        self._json(script, "handoff-distill", "--handoff-root", str(self.root / "handoff"), "--archive-dir", str(archive), *base)
        self._json(script, "effectiveness-audit", *base)
        self._json(
            script, "harvest-positive", "--handoff-root", str(self.root / "handoff"),
            "--sessions-dir", str(self.root / "sessions"), "--copilot-dir", str(self.root / "copilot"),
            "--pool-path", str(self.pool),
            "--watermark-file", str(self.root / "harvest-watermark.json"), "--dry-run", *base,
        )
        self._json(script, "instincts", "list", "--pool-path", str(self.pool), *base)
        self._json(script, "instincts", "prune", "--pool-path", str(self.pool), "--dry-run", *base)
        self._json(script, "instincts", "approve", "inst-fixture", "--pool-path", str(self.pool), "--no-sink", "--dry-run", *base)
        self._json(script, "instincts", "reject", "inst-fixture", "--pool-path", str(self.pool), "--dry-run", *base)
        self._json(script, "weekly-declutter", "--pool-path", str(self.pool), "--archive-path", str(archive), "--skills-root", str(self.root / "skills"), "--repo-root", str(self.root), "--dry-run", *base)

        record = {
            "unit": "ring5", "node_id": "fixture-node", "grain": "task", "scope": "cross_stage",
            "key": {"scenario": "engineering", "fields": {"goal_id": "fixture-goal"}, "not_applicable": ["spec_sha", "pr", "merge_or_build_sha", "release", "deployment_id", "cohort"]},
            "finding": {"kind": "miss", "claim": "Record the fixture outcome", "evidence_refs": ["fixture-evidence"]},
            "attribution": {"trigger": "ring5", "contributing": [], "detect_stage": "L2", "recover_gap": None, "best_intervention_point": "ring5"},
            "verdict_source": "deterministic", "confidence": "corroborated",
            "intervention": {"kind": "hard_gate", "members": [], "consumers": []}, "deployment": {},
            "exposure_policy": {"min_samples": 5}, "coverage": {"status": "partial", "as_of": None, "reason": "fixture"},
            "state_reason": "Fixture outcome recorded",
        }
        record_json = json.dumps(record)
        appended = self._json(script, "append", "--record-json", record_json, "--path", str(ledger), *base)
        outcome_id = appended["outcome_id"]
        self._json(script, "advance", outcome_id, "confirmed", "--state-reason", "Fixture confirmed", "--path", str(ledger), *base)
        self._json(script, "attach-evidence", "--outcome-id", outcome_id, "--evidence-json", json.dumps({"evidence_refs": ["fixture-evidence-2"]}), "--ledger-path", str(ledger), *base)
        self._json(script, "advance-deployment", "--outcome-id", outcome_id, "--state", "change_requested", "--state-reason", "Fixture change requested", "--ledger-path", str(ledger), *base)
        self._json(script, "advance-deployment", "--outcome-id", outcome_id, "--state", "deployed", "--state-reason", "Fixture deployed", "--deployment-id", "dep-fixture", "--intervention-id", "int-fixture", "--activated-at", "2024-01-01T00:00:00Z", "--version", "v1", "--ledger-path", str(ledger), *base)
        self._json(script, "record-exposure", "--outcome-id", outcome_id, "--exposure-json", json.dumps({"exposure_id": "exposure-1", "intervention_id": "int-fixture", "deployment_id": "dep-fixture", "consumer_version": "v1", "event_at": "2024-01-02T00:00:00Z", "cohort": "fixture"}), "--ledger-path", str(ledger), *base)
        self._json(script, "advance", outcome_id, "intervened", "--state-reason", "Fixture intervention", "--path", str(ledger), *base)
        self._json(script, "list", "--path", str(ledger), *base)
        self._skip_json(script, "precheck-exposure", "--path", str(ledger), *base)
        self._skip_json(
            script, "precheck-freshness", "--capability-radar", str(self.root / "capability.json"),
            "--rsi-warehouse", str(self.root / "warehouse.db"), "--dsat-pipeline", str(self.root / "dsat"),
            "--wat-email", str(self.root / "email.jsonl"), "--wat-teams", str(self.root / "teams.jsonl"),
            "--evolution-queue", str(self.root / "evolution.jsonl"), "--outcome-path", str(ledger), *base,
        )
        self._json(script, "outcome-ledger", "list", "--path", str(ledger), *base)
        self._skip_json(script, "info-flow-retro", "--email-dir", str(self.root / "email"), "--teams-dir", str(self.root / "teams"), "--ledger-path", str(ledger), "--report-path", str(self.root / "info-report.json"), "--dry-run", *base)
        self._json(script, "ring5-escape", "--evidence-json", "{}", "--ledger-path", str(ledger), "--dry-run", *base)
        self._json(script, "record-outcome", "--record-json", record_json, "--ledger-path", str(ledger), "--dry-run", *base)
        self._json(script, "rebuild-outcome-index", "--ledger-path", str(ledger), *base)

        verify_args = ("--findings-json", self.findings, "--cwd", str(self.root), "--ledger-path", str(ledger), "--record-outcome", *base)
        self._json(script, "verify-findings-record-outcome", *verify_args)
        self._json(script, "verify-findings", *verify_args)

    def test_compat_exports_and_line_budget(self) -> None:
        retro = ROOT / "skills/skill-retro/scripts/skill_retro.py"
        contract = ROOT / "skills/skill-contract/scripts/skill_contract.py"
        self.assertLessEqual(len(retro.read_text(encoding="utf-8").splitlines()), 120)
        self.assertLessEqual(len(contract.read_text(encoding="utf-8").splitlines()), 120)
        legacy_import = "skill_" + "retro_core"
        self.assertNotIn(legacy_import, retro.read_text(encoding="utf-8"))
        self.assertNotIn(legacy_import, (retro.parent / "retro_core/cli.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
