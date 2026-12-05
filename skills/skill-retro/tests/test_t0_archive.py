"""Post-fix health and cold-archive safety regressions with repository-local fixtures."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "skills/skill-retro/scripts"))

from retro_core.handoff_distill import handoff_distill
from skill_retro_core.falcon_jev import extract_falcon_jev_anomalies, probe_falcon_jev_health


class T0ArchiveTests(unittest.TestCase):
    def test_nested_direct_path_is_not_stale_and_match_case_cli_flags_are_seen(self):
        from skill_retro_core.reality_check import _extract_tree_cli_symbols
        from skill_retro_core.uptake_eval import _discover_target_files

        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            root = Path(directory)
            (root / "nested").mkdir()
            self.assertEqual(_discover_target_files(root, ["nested/check.md"]), [])
            target = root / "nested/check.md"
            target.write_text("New nested contract\n")
            self.assertEqual(_discover_target_files(root, ["nested/check.md"]), [("nested/check.md", target)])
        source = (
            "import argparse\np = argparse.ArgumentParser()\nmatch 'mode':\n"
            "    case 'mode':\n        if True:\n            p.add_argument('--safe')\n"
        )
        self.assertIn("--safe", _extract_tree_cli_symbols(source, "fixture.py")[2])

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
            report = probe_falcon_jev_health(db, skills_root=root / "skills", min_samples=1)
            self.assertEqual(report["anomaly_count"], 0)
            self.assertEqual(report["historical_rejected_before_t0"], 1)
            self.assertEqual(report["historical_question_count_before_t0"], 2)
            self.assertEqual(report["post_t0_question_count"], 1)
            self.assertEqual(report["agents"][0]["noul_grey_zone"]["questions"][0]["sample_count"], 1)
            with closing(sqlite3.connect(db)) as con, con:
                stamp = datetime.fromtimestamp(t0 + 2, timezone.utc).isoformat()
                con.execute("INSERT INTO requests VALUES ('current-bad', '', ?, 'rejected', '', ?, '{}', '{}')",
                            (stamp, summary))
                con.executemany("INSERT INTO questions VALUES ('current-bad', ?, ?, ?, ?, ?)", [
                    ("noul", "noul", None, None, 0.5),
                    ("choice", "choice", 0.1, 0.1, None),
                ])
            current = extract_falcon_jev_anomalies(db, skills_root=root / "skills", min_samples=1, limit=20)
            self.assertEqual(current["health"]["post_t0_rejected"], 1)
            self.assertEqual(current["health"]["anomaly_count"], 3)
            self.assertEqual({sample["request_id"] for sample in current["samples"]},
                             {"current-healthy", "current-bad"})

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
