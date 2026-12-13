"""Post-fix health and cold-archive safety regressions with repository-local fixtures."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills/skill-retro/scripts"))
sys.path.insert(0, str(ROOT / "packages/rsi"))

from retro_core.handoff_distill import handoff_distill
from rsi_warehouse.collectors.falcon_jev import FalconJevCollector


class T0ArchiveTests(unittest.TestCase):
    def test_nested_direct_path_and_cli_contract_use_canonical_facade(self):
        # The thin facade is the public inventory/CLI seam; do not reach into
        # implementation modules to discover files or parse argparse trees.
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            skill = root / "skills" / "fixture"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: Fixture\n---\nSee references/check.md.\n",
                encoding="utf-8",
            )
            (skill / "references").mkdir()
            (skill / "references/check.md").write_text("New nested contract\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(ROOT / "skills/skill-retro/scripts/skill_retro.py"),
                 "probe", "--skill", "fixture", "--skills-root", str(root / "skills"), "--json"],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["schema"], "skill-retro-probe/v1")
            self.assertEqual(payload["inventory"]["skills"][0]["skill"], "fixture")
            self.assertGreaterEqual(payload["inventory"]["skills"][0]["references"], 1)

        # The canonical contract CLI remains the executable parser/flag seam.
        contract = ROOT / "skills/skill-contract/scripts/skill_contract.py"
        help_result = subprocess.run(
            [sys.executable, str(contract), "audit", "--help"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--strict", help_result.stdout)

    def test_pre_fix_questions_do_not_alert_or_reenter_active_samples(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            skill = root / "skills/fixture"
            skill.mkdir(parents=True)
            source = skill / "SKILL.md"
            source.write_text("# Fixture\n")
            t0 = 1000.0004
            os.utime(source, (t0, t0))
            db = root / "falcon.sqlite"
            summary = json.dumps({"metadata": {"X-Falcon-Agent": "fixture"}})
            with closing(sqlite3.connect(db)) as con, con:
                con.executescript("""
                    CREATE TABLE requests (
                        id TEXT, source_id TEXT, received_at, status TEXT, review_state TEXT,
                        summary_json TEXT, received_request TEXT, upstream_response TEXT
                    );
                    CREATE TABLE questions (
                        request_id TEXT, question_id TEXT, type TEXT,
                        confidence REAL, margin REAL, numeric_value REAL
                    );
                """)
                for request_id, stamp, status in (
                    ("historical-rejected", 999, "rejected"),
                    ("historical-noul", str(t0), "accepted"),
                    ("historical-choice", datetime.fromtimestamp(t0 - 1, timezone.utc).isoformat(), "accepted"),
                    ("current-healthy", t0 + 1, "accepted"),
                ):
                    con.execute("INSERT INTO requests VALUES (?, '', ?, ?, '', ?, '{}', '{}')",
                                (request_id, stamp, status, summary))
                con.executemany("INSERT INTO questions VALUES (?, ?, ?, ?, ?, ?)", [
                    ("historical-noul", "noul", "noul", None, None, 0.5),
                    ("historical-choice", "choice", "choice", 0.1, 0.1, None),
                    ("current-healthy", "noul", "noul", None, None, 0.95),
                ])
            # RSI-v2's collector keeps the complete observation set and lets
            # callers apply their own time window; no legacy health probe is needed.
            collected = FalconJevCollector(known_public_skills=frozenset({"fixture"})).collect(
                db, device_id="fixture-device", now_utc_ms=int((t0 + 2) * 1000)
            )
            self.assertEqual(len(collected.jev_observations), 3)
            self.assertEqual({item.jev_band for item in collected.jev_observations}, {"grey_zone", "low_confidence"})
            self.assertTrue(all(item.privacy_tier == "work" for item in collected.jev_observations))
            with closing(sqlite3.connect(db)) as con, con:
                stamp = datetime.fromtimestamp(t0 + 2, timezone.utc).isoformat()
                con.execute("INSERT INTO requests VALUES ('current-bad', '', ?, 'rejected', '', ?, '{}', '{}')",
                            (stamp, summary))
                con.executemany("INSERT INTO questions VALUES ('current-bad', ?, ?, ?, ?, ?)", [
                    ("noul", "noul", None, None, 0.5),
                    ("choice", "choice", 0.1, 0.1, None),
                ])
            current = FalconJevCollector(known_public_skills=frozenset({"fixture"})).collect(
                db, device_id="fixture-device", now_utc_ms=int((t0 + 3) * 1000)
            )
            self.assertEqual(len(current.jev_observations), 5)
            self.assertTrue(all(item.privacy_tier == "work" for item in current.jev_observations))

    def test_active_goal_metadata_survives_partial_receipts_and_task_done(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            handoffs = root / "handoff"
            handoffs.mkdir()
            active = ["ready", "in_progress", "in_review", "blocked", "queue-active", "spec-active"]
            for name in [*active, "closed", "recent"]:
                goal = handoffs / name
                (goal / "receipts").mkdir(parents=True)
                (goal / "receipts/T1.md").write_text("Partial task receipt\n")
                if name == "queue-active":
                    (goal / "queue.json").write_text('{"status":"in_progress"}')
                elif name == "spec-active":
                    (goal / "spec.md").write_text("- **Status**: `IN_PROGRESS`\n")
                elif name in active:
                    (goal / "ledger.md").write_text(f"- **Status**: `{name}`\nEVT=DONE task=T1\n")
                elif name == "closed":
                    (goal / "ledger.md").write_text("EVT=GOAL_DONE\n")
                old = time.time() - (18 if name == "recent" else 30) * 3600
                for child in sorted(goal.rglob("*"), reverse=True):
                    os.utime(child, (old, old))
                os.utime(goal, (old, old))
            result = handoff_distill(handoffs, archive_tier_c=True, archive_dir=root / "archive")
            self.assertEqual(result["archived_dirs"], ["closed"])
            self.assertEqual(set(result["skipped_active_dirs"]), {*active, "recent"})
            self.assertEqual(handoff_distill(handoffs, archive_tier_c=True,
                                            archive_dir=root / "archive")["archived_count"], 0)

    def test_unsafe_idle_window_or_nested_archive_fails_before_moving(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            handoffs = Path(directory) / "handoff"
            goal = handoffs / "empty"
            goal.mkdir(parents=True)
            for hours in (12, -1, float("nan"), float("inf")):
                with self.subTest(hours=hours), self.assertRaises(ValueError):
                    handoff_distill(handoffs, archive_tier_c=True, min_idle_hours=hours)
            with self.assertRaises(ValueError):
                handoff_distill(handoffs, archive_tier_c=True, archive_dir=handoffs / "archive")
            self.assertTrue(goal.is_dir())

    def test_positive_co_creation_handoffs_classified_as_tier_a_not_tier_c(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            handoffs = root / "handoff"
            handoffs.mkdir()

            # 1) Smooth co-design handoff with <3 briefs, 0 friction, no literal ADR heading,
            #    but FINAL_REPORT.md contains Option A vs Option B comparison & explicit Redlines.
            g_report = handoffs / "us-smooth-codesign"
            (g_report / "briefs").mkdir(parents=True)
            (g_report / "receipts").mkdir(parents=True)
            (g_report / "spec.md").write_text("# Smooth Research Spec\nSummary of scope.\n", encoding="utf-8")
            (g_report / "briefs/T1.md").write_text("# Brief T1\nSingle clean brief.\n", encoding="utf-8")
            (g_report / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")
            (g_report / "receipts/FINAL_REPORT.md").write_text(
                "# Final Co-Creation Report\n"
                "| Dimension | Option A | Option B | Trade-offs |\n"
                "|---|---|---|---|\n"
                "| Latency | Sub-second | Batch | Pick Option A |\n\n"
                "## Hard Guardrail & Redlines\n"
                "- 铁律：严禁在只读探针里直接修改业务数据库。\n",
                encoding="utf-8",
            )

            # 2) Converged contract in spec.md without design.md or friction
            g_contract = handoffs / "us-converged-contract"
            g_contract.mkdir(parents=True)
            (g_contract / "spec.md").write_text(
                "# Goal Spec\n## Converged Contract\n- 拍板：以后都按增量水位线扫描。\n",
                encoding="utf-8",
            )
            (g_contract / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")

            # 3) Genuine empty/smooth Tier C handoff remains tier_c
            g_plain = handoffs / "us-plain-chore"
            g_plain.mkdir(parents=True)
            (g_plain / "spec.md").write_text("# Minor chore\nUpdate version bump.\n", encoding="utf-8")
            (g_plain / "ledger.md").write_text("EVT=GOAL_DONE\n", encoding="utf-8")

            old = time.time() - 36 * 3600
            for child in sorted(handoffs.rglob("*"), reverse=True):
                os.utime(child, (old, old))

            ledger_out = root / "ledger.json"
            result = handoff_distill(
                handoffs,
                write_ledger=ledger_out,
                archive_tier_c=True,
                archive_dir=root / "archive",
            )
            self.assertEqual(result["tier_counts"]["tier_a"], 2)
            self.assertEqual(result["tier_counts"]["tier_c"], 1)
            self.assertEqual(result["archived_dirs"], ["us-plain-chore"])
            self.assertTrue((handoffs / "us-smooth-codesign").is_dir())
            self.assertTrue((handoffs / "us-converged-contract").is_dir())

            ledger_doc = json.loads(ledger_out.read_text(encoding="utf-8"))
            by_goal = {e["goal"]: e for e in ledger_doc["entries"]}
            self.assertEqual(by_goal["us-smooth-codesign"]["tier"], "tier_a")
            self.assertIn(
                "positive_co_creation_crystallization",
                by_goal["us-smooth-codesign"]["architecture_signals"],
            )
            self.assertIn(
                "option_tradeoff_matrix",
                by_goal["us-smooth-codesign"]["architecture_signals"],
            )
            self.assertEqual(by_goal["us-converged-contract"]["tier"], "tier_a")


if __name__ == "__main__":
    unittest.main()
