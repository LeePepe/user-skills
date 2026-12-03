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


if __name__ == "__main__":
    unittest.main()
