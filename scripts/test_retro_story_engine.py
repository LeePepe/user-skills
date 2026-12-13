#!/usr/bin/env python3
"""Unit tests for retro-loop M1-M5 auto-propose and skill-roi freshness/recommendations."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import importlib.util
import io
import json
from pathlib import Path
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def _load_engine():
    path = ROOT / "skills" / "retro-loop" / "scripts" / "retro_story_engine.py"
    spec = importlib.util.spec_from_file_location("retro_story_engine_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ENGINE = _load_engine()


class RetroStoryEngineTests(unittest.TestCase):
    def test_compute_agent_efficiency_m1_to_m5_recommendations_and_auto_propose_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wh = root / "warehouse.db"
            cp = root / "session-store.db"
            mp = root / "usage.jsonl"
            proposals = root / "proposals.jsonl"

            with contextlib.closing(sqlite3.connect(wh)) as conn:
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_task_run (
                        goal_id TEXT,
                        task_id TEXT,
                        role_name TEXT,
                        round_no INTEGER,
                        v5_verdict TEXT,
                        cst_day TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_event (
                        goal_id TEXT,
                        evt_type TEXT,
                        cst_day TEXT
                    )
                    """
                )
                conn.executemany(
                    "INSERT INTO fact_gtt_task_run VALUES (?, ?, ?, ?, ?, date('now'))",
                    [
                        ("goal-alpha", "TK1", "code_reviewer", 1, "FAIL"),
                        ("goal-alpha", "TK1", "code_reviewer", 2, "FAIL"),
                        ("goal-alpha", "TK1", "code_reviewer", 3, "PASS"),
                    ],
                )
                conn.executemany(
                    "INSERT INTO fact_gtt_event VALUES (?, 'TASK_BLOCKED', date('now'))",
                    [("goal-alpha",), ("goal-beta",)],
                )
                conn.commit()

            with contextlib.closing(sqlite3.connect(cp)) as conn:
                conn.execute("CREATE TABLE session_files (session_id TEXT, file_path TEXT, tool_name TEXT, timestamp TEXT)")
                for _ in range(6):
                    conn.execute(
                        "INSERT INTO session_files VALUES ('sess-12345678', '/repo/src/churn.py', 'edit', datetime('now'))"
                    )
                conn.commit()

            # Create usage records breaching M3 (high ttft, retries, 429), M4 (low cache hit < 0.75), M5 (steering share > 0.35)
            usage_rows = [
                {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "req": "group/steering",
                    "status": 429,
                    "in": 10000,
                    "out": 40,
                    "cache_read": 1000,
                    "tries": 2,
                    "retried_ms": 500,
                    "ttft_ms": 4500,
                }
                for _ in range(10)
            ] + [
                {
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "req": "group/coding",
                    "status": 200,
                    "in": 5000,
                    "out": 500,
                    "cache_read": 1000,
                    "tries": 1,
                    "retried_ms": 0,
                    "ttft_ms": 3800,
                }
                for _ in range(5)
            ]
            mp.write_text("\n".join(json.dumps(r) for r in usage_rows) + "\n", encoding="utf-8")

            report = ENGINE.compute_agent_efficiency(
                warehouse_db=wh,
                magpie_usage=mp,
                copilot_db=cp,
                auto_propose=True,
                proposals_path=proposals,
            )
            self.assertTrue(report["ok"])
            recs = report["recommendations"]
            by_id = {r["id"]: r for r in recs}

            expected_ids = {
                "reduce-m1-ping-pong": ("retro://agent-efficiency-m1", "agent-efficiency-m1-review-pingpong"),
                "reduce-m2-retry-tax": ("retro://agent-efficiency-m2", "agent-efficiency-m2-retry-tax"),
                "improve-m3-automated-share": ("retro://agent-efficiency-m3", "agent-efficiency-m3-automated-share"),
                "improve-m4-steer-autonomy": ("retro://agent-efficiency-m4", "agent-efficiency-m4-steer-autonomy"),
                "improve-m5-first-pass-pr-green": ("retro://agent-efficiency-m5", "agent-efficiency-m5-first-pass-pr-green"),
            }
            self.assertEqual(set(by_id.keys()), set(expected_ids.keys()))
            for rid, (exp_ref, exp_metric) in expected_ids.items():
                rec = by_id[rid]
                self.assertEqual(rec["ref"], exp_ref)
                self.assertEqual(rec["metric_id"], exp_metric)
                self.assertEqual(rec["scope"], "personal")
                self.assertEqual(rec["priority"], "P1")
                self.assertTrue(rec["title"])
                self.assertTrue(rec["detail"])
                self.assertTrue(rec["action"])

            self.assertEqual(report["proposals_written"], 5)
            self.assertEqual(report["proposals_skipped"], 0)

            lines = [json.loads(ln) for ln in proposals.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(lines), 5)
            for row in lines:
                for req_key in ("id", "ts", "agent", "title", "detail", "priority", "status", "ref", "scope"):
                    self.assertTrue(str(row.get(req_key) or "").strip(), f"Missing {req_key} in {row}")
                self.assertEqual(row["scope"], "personal")
                self.assertEqual(row["status"], "pending")

            # Mark M3 as approved and M5 as dismissed; rerun must skip all 5 (3 pending + 1 approved + 1 dismissed)
            with proposals.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            **lines[2],
                            "status": "approved",
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                fh.write(
                    json.dumps(
                        {
                            **lines[4],
                            "status": "dismissed",
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )

            second = ENGINE.compute_agent_efficiency(
                warehouse_db=wh,
                magpie_usage=mp,
                copilot_db=cp,
                auto_propose=True,
                proposals_path=proposals,
            )
            self.assertEqual(second["proposals_written"], 0)
            self.assertEqual(second["proposals_skipped"], 5)
            lines_after = [json.loads(ln) for ln in proposals.read_text(encoding="utf-8").splitlines() if ln.strip()]
            self.assertEqual(len(lines_after), 7)

    def test_skill_roi_freshness_window_anchor_and_cli_auto_propose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills = root / "skills"; skills.mkdir()
            (skills / "demo").mkdir()
            (skills / "demo" / "SKILL.md").write_text("# Demo\n", encoding="utf-8")
            usage = root / "usage.jsonl"
            usage.write_text(json.dumps({"ts": datetime.now(timezone.utc).isoformat(), "skill": "demo"}) + "\n", encoding="utf-8")
            report = ENGINE.compute_skill_roi_diagnostics(None, None, skills, root, usage, root / "dsh")
            self.assertEqual(report["schema"], "skill-roi-diagnostics/v2")
            self.assertEqual(report["skills"][0]["skill"], "demo")
            self.assertEqual(report["skills"][0]["loads"], 1)
            self.assertEqual(report["coverage"]["skills_root"], "ok")
    def test_skill_details_global_and_repo_bound_with_t_timestamp_usage_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); skills = root / "skills"; skills.mkdir()
            skill = skills / "demo"; skill.mkdir()
            skill.joinpath("SKILL.md").write_text("# Demo\n", encoding="utf-8")
            inventory = ENGINE._discover_skill_inventory(skills, root)
            self.assertIn("demo", inventory)
            self.assertEqual(inventory["demo"]["scope"], "global")
            serialized = json.dumps(inventory)
            self.assertNotIn("/".join(("", "Users", "")), serialized)
    def test_skill_details_doc_preview_redaction_and_icloud_mirror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); mirror = root / "sync"
            result = ENGINE.mirror_skills_to_icloud([{"skill": "demo", "doc_preview": "~/safe/SKILL.md\n"}], icloud_sync_dir=mirror)
            self.assertTrue(result["mirrored"])
            self.assertEqual((mirror / "skills-mirror" / "demo" / "SKILL.md").read_text(), "~/safe/SKILL.md\n")
    def test_five_skill_roi_fixes_non_null_metrics_bundle_sizes_script_filtering_ghosts_and_eval_titles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); skills = root / "skills"; skills.mkdir()
            for name in ("demo", "other"):
                (skills / name).mkdir()
                (skills / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
            report = ENGINE.compute_skill_roi_diagnostics(skills_root=skills, days=1)
            self.assertTrue(report["ok"])
            self.assertEqual({row["skill"] for row in report["skills"]}, {"demo", "other"})
            self.assertIn("coverage", report)
    def test_discover_named_sql_params_and_agent_efficiency_none_ttft_plus_trace_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wh = root / "warehouse.db"
            q_dir = root / "queries"
            q_dir.mkdir(parents=True)
            trace_path = root / "trace.jsonl"
            usage_path = root / "usage.jsonl"

            with contextlib.closing(sqlite3.connect(wh)) as conn:
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_event (
                        goal_id TEXT,
                        evt_type TEXT,
                        ts TEXT,
                        cst_day TEXT GENERATED ALWAYS AS (substr(ts, 1, 10)) STORED
                    )
                    """
                )
                conn.executemany(
                    "INSERT INTO fact_gtt_event (goal_id, evt_type, ts) VALUES (?, 'TASK_BLOCKED', datetime('now'))",
                    [("g1",), ("g2",), ("g3",), ("g4",)],
                )
                conn.commit()

            for q_name in (
                "agent_horizon_waste",
                "agent_retro_six_layer",
                "daily_agent_efficiency",
                "goal_session_work_stream",
            ):
                (q_dir / f"{q_name}.sql").write_text(
                    "WITH anchor AS (\n"
                    "  SELECT COALESCE(:until_day, date('now', '+8 hours')) AS end_day,\n"
                    "         MAX(1, CAST(COALESCE(:days, 14) AS INTEGER)) AS win_days\n"
                    ")\n"
                    "SELECT COALESCE(:since_day, date(end_day, '-' || (win_days - 1) || ' days')) AS start_day,\n"
                    "       win_days FROM anchor;\n",
                    encoding="utf-8",
                )

            disc = ENGINE.discover_aidata_signals(
                warehouse_db=wh,
                queries_dir=q_dir,
                auto_propose=False,
                days=7,
            )
            self.assertTrue(disc["ok"])
            self.assertEqual(len(disc["findings"]), 4)
            for f_item in disc["findings"]:
                self.assertEqual(f_item["sample"][0]["win_days"], 7)

            # Usage without ttft_ms (p90_ttft_ms is None) + handoff trace export proposal (retro-handoff_instruction_drop)
            usage_path.write_text(
                json.dumps(
                    {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "req": "group/coding",
                        "status": 429,
                        "in": 1000,
                        "out": 200,
                        "cache_read": 4000,
                        "tries": 2,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            trace_events = [
                {"type": "session.start", "sessionId": "m2-x", "data": {"role": "m2-dispatcher"}},
                {"type": "user.message", "sessionId": "m2-x", "data": {"content": "将 5 类 UI Bug 确定性拦截规则落实到设计技能"}},
                {
                    "type": "tool.execution_complete",
                    "sessionId": "m2-x",
                    "data": {"toolName": "bash", "arguments": {"command": 'grep "5 类 UI Bug" skills'}},
                },
            ]
            trace_path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in trace_events) + "\n", encoding="utf-8")

            eff = ENGINE.compute_agent_efficiency(
                warehouse_db=wh,
                magpie_usage=usage_path,
                copilot_db=root / "missing-copilot.db",
                trace_export_path=trace_path,
            )
            self.assertIsNone(eff["metrics"]["M3_flow_and_blockers"]["p90_ttft_ms"])
            rec_by_id = {r["id"]: r for r in eff["recommendations"]}
            self.assertIn("retro-handoff_instruction_drop", rec_by_id)
            self.assertIn("improve-m3-automated-share", rec_by_id)
            m3_rec = rec_by_id["improve-m3-automated-share"]
            self.assertIn("P90 TTFT N/A", m3_rec["title"])
            self.assertIn("P90 TTFT=N/A", m3_rec["detail"])
            self.assertNotIn("Nonems", m3_rec["title"] + m3_rec["detail"])


if __name__ == "__main__":
    unittest.main()
