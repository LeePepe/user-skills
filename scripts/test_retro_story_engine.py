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
        class FixtureClock(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = cls(2026, 10, 20, 12, tzinfo=timezone.utc)
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        # Keep the fixed October observations inside the live metric window.
        clock = mock.patch.object(ENGINE, "datetime", FixtureClock)
        clock.start()
        self.addCleanup(clock.stop)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wh_stale = root / "warehouse-stale.db"
            wh_missing = root / "warehouse-missing.db"
            cp = root / "session-store.db"
            proposals = root / "proposals.jsonl"
            skills_root = root / "skills"
            dev_root = root / "dev"
            dev_root.mkdir(parents=True)

            # Create a skill with high repair loop and a bloated zero-trigger skill
            sk_repair = skills_root / "my-designer"
            (sk_repair / "scripts").mkdir(parents=True)
            (sk_repair / "references").mkdir(parents=True)
            (sk_repair / "SKILL.md").write_text("---\nname: my-designer\n---\n# Designer\n", encoding="utf-8")
            (sk_repair / "scripts" / "verify_design_cases.py").write_text("#!/usr/bin/env python3\n", encoding="utf-8")

            sk_bloat = skills_root / "heavy-idle-skill"
            (sk_bloat / "references").mkdir(parents=True)
            (sk_bloat / "SKILL.md").write_text(
                "---\nname: heavy-idle-skill\n---\n" + "\n".join(f"line {i}" for i in range(135)) + "\n",
                encoding="utf-8",
            )

            with contextlib.closing(sqlite3.connect(wh_stale)) as conn:
                conn.execute(
                    """
                    CREATE TABLE fact_turn (
                        session_id TEXT,
                        attribution_skill TEXT,
                        skill_names TEXT,
                        tool_calls TEXT,
                        input_tokens INTEGER,
                        output_tokens INTEGER,
                        cache_read INTEGER,
                        cst_day TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_task_run (
                        goal_id TEXT,
                        task_id TEXT,
                        role_name TEXT,
                        round_no INTEGER,
                        v5_verdict TEXT,
                        status TEXT,
                        cst_day TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_event (
                        goal_id TEXT,
                        evt_type TEXT,
                        note_preview TEXT
                    )
                    """
                )
                conn.execute("CREATE TABLE skill_day (skill TEXT, day TEXT, calls INTEGER)")
                # Stale October snapshot
                conn.execute(
                    "INSERT INTO fact_turn VALUES ('s1', 'my-designer', '[\"my-designer\"]', '[\"Read\",\"Read\",\"Read\",\"Read\"]', 12000, 1000, 500, '2026-10-15')"
                )
                conn.execute(
                    "INSERT INTO fact_gtt_task_run VALUES ('ui-design-goal', 'T1', 'code_reviewer', 1, 'FAIL', 'failed', '2026-10-15')"
                )
                conn.execute(
                    "INSERT INTO fact_gtt_event VALUES ('ui-design-goal', 'REVIEW_FAIL', '[IMPL_BUG] broken layout')"
                )
                conn.execute("INSERT INTO skill_day VALUES ('my-designer', '2026-10-16', 3)")
                conn.commit()

            stale_report = ENGINE.compute_skill_roi_diagnostics(
                warehouse_db=wh_stale,
                copilot_db=cp,
                skills_root=skills_root,
                dev_root=dev_root,
                auto_propose=True,
                proposals_path=proposals,
            )
            self.assertEqual(stale_report["query_id"], "retro/skill_roi_diagnostics")
            self.assertEqual(stale_report["window_anchor"]["source_as_of"], "2026-10-16")
            self.assertIsNotNone(stale_report["staleness_days"])
            self.assertGreater(stale_report["staleness_days"], 2)
            self.assertEqual(stale_report["window_anchor"]["coverage_status"], "stale")
            # Historical source watermark is not substituted for current metric observations.
            anchor = stale_report["window_anchor"]
            self.assertEqual(anchor["source_as_of"], "2026-10-16")
            self.assertEqual(anchor["coverage_status"], "stale")
            self.assertEqual(anchor["window_days_7d"], 7)
            self.assertEqual(anchor["window_days_30d"], 30)

            recs = stale_report["recommendations"]
            self.assertGreaterEqual(len(recs), 1)
            rec_by_id = {r["id"]: r for r in recs}
            self.assertIn("skill-roi-my-designer", rec_by_id)
            self.assertEqual(rec_by_id["skill-roi-my-designer"]["ref"], "retro://skill-roi/my-designer")
            self.assertEqual(rec_by_id["skill-roi-my-designer"]["scope"], "personal")
            self.assertGreater(stale_report["proposals_written"], 0)

            # Second run via CLI must skip already-written proposals
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = ENGINE.main(
                    [
                        "skill-roi",
                        "--warehouse-db",
                        str(wh_stale),
                        "--copilot-db",
                        str(cp),
                        "--skills-root",
                        str(skills_root),
                        "--dev-root",
                        str(dev_root),
                        "--auto-propose",
                        "--proposals-path",
                        str(proposals),
                    ]
                )
            self.assertEqual(rc, 0)
            cli_out = json.loads(buf.getvalue())
            self.assertEqual(cli_out["proposals_written"], 0)
            self.assertGreater(cli_out["proposals_skipped"], 0)

            # Missing warehouse DB returns coverage_status == "missing" and source_as_of is None
            missing_report = ENGINE.compute_skill_roi_diagnostics(
                warehouse_db=wh_missing,
                copilot_db=cp,
                skills_root=skills_root,
                dev_root=dev_root,
            )
            self.assertIsNone(missing_report["source_as_of"])
            self.assertIsNone(missing_report["staleness_days"])
            self.assertEqual(missing_report["coverage_status"], "missing")
            missing_details = {d["skill"]: d for d in missing_report["skill_details"]}
            self.assertIsNone(missing_details["my-designer"]["scripts"][0]["calls_30d"])

    def test_skill_details_global_and_repo_bound_with_t_timestamp_usage_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wh = root / "warehouse.db"
            cp = root / "missing-copilot.db"
            mp = root / "usage.jsonl"
            skills_root = root / "skills"
            dev_root = root / "dev"

            # Global skill with references, scripts, EV + DC cases
            sk_global = skills_root / "aidash-metrics"
            (sk_global / "references" / "defect-cases").mkdir(parents=True)
            (sk_global / "scripts").mkdir(parents=True)
            (sk_global / "SKILL.md").write_text(
                "---\nname: aidash-metrics\ndescription: Evidence-first AI metric contract for AIDash.\n---\n# aidash-metrics\nBody line 1\nBody line 2\n",
                encoding="utf-8",
            )
            (sk_global / "references" / "aidata-l1-l5-lineage.md").write_text(
                "# Lineage\nLine 1\nLine 2\n",
                encoding="utf-8",
            )
            (sk_global / "references" / "unhit-drawer.md").write_text(
                "# Never read\n",
                encoding="utf-8",
            )
            (sk_global / "scripts" / "inspect_aidata_pipeline.py").write_text(
                "#!/usr/bin/env python3\nprint('ok')\n",
                encoding="utf-8",
            )
            (sk_global / "scripts" / "unused_helper.sh").write_text(
                "#!/usr/bin/env bash\necho noop\n",
                encoding="utf-8",
            )
            (sk_global / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v2",
                        "skill": "aidash-metrics",
                        "active_cases": [
                            {
                                "id": "EV-001",
                                "title": "Inspector CLI help check",
                                "cmd": f"python3 {sk_global}/scripts/inspect_aidata_pipeline.py --help",
                                "expect_stdout_contains": ["--aidata-root"],
                            },
                            {
                                "id": "EV-002",
                                "title": "Contract clause check",
                                "file": "skills/aidash-metrics/SKILL.md",
                                "must_contain": ["Four mandatory gates", ("/" + "Users/secretuser/private")],
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (sk_global / "references" / "defect-cases" / "index.json").write_text(
                json.dumps(
                    {
                        "schema": "apple-design-defect-cases/v1",
                        "active_cases": [
                            {
                                "id": "DC-001",
                                "title": "Forbid bare academic codes",
                                "forbidden_regex": "S1[0-2]?_",
                                "bad_snippet": "Text(\"S1_pin_drift\")",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # Repo-bound skill under dev_root/AIDash/.claude/skills/aidash-content
            sk_repo = dev_root / "AIDash" / ".claude" / "skills" / "aidash-content"
            (sk_repo / "references").mkdir(parents=True)
            (sk_repo / "SKILL.md").write_text(
                "---\nname: aidash-content\ndescription: Layer-through briefing card contract.\n---\n# aidash-content\n",
                encoding="utf-8",
            )
            (sk_repo / "references" / "payload-shapes.md").write_text("# Shapes\n", encoding="utf-8")

            now_iso = datetime.now(timezone.utc).isoformat()
            # Usage records using key "t" (as emitted by ~/.config/magpie/usage.jsonl)
            mp.write_text(
                json.dumps(
                    {
                        "t": now_iso,
                        "req": "group/steering",
                        "status": 200,
                        "in": 2000,
                        "out": 300,
                        "cache_read": 8000,
                        "tries": 1,
                        "ttft_ms": 420,
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            with contextlib.closing(sqlite3.connect(wh)) as conn:
                conn.execute(
                    """
                    CREATE TABLE fact_turn (
                        session_id TEXT,
                        attribution_skill TEXT,
                        skill_names TEXT,
                        tool_calls TEXT,
                        input_tokens INTEGER,
                        output_tokens INTEGER,
                        cache_read INTEGER,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE reference_hits (
                        source TEXT,
                        session_id TEXT,
                        turn_uuid TEXT,
                        skill TEXT,
                        reference_path TEXT,
                        byte_len INTEGER,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE script_call (
                        source TEXT,
                        session_id TEXT,
                        turn_uuid TEXT,
                        skill TEXT,
                        script_path TEXT,
                        exit_code INTEGER,
                        duration_ms REAL,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_task_run (
                        goal_id TEXT,
                        task_id TEXT,
                        role_name TEXT,
                        skills_used TEXT,
                        round_no INTEGER,
                        v5_verdict TEXT,
                        status TEXT,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_event (
                        goal_id TEXT,
                        evt_type TEXT,
                        skills_used TEXT,
                        note_preview TEXT,
                        eval_case TEXT,
                        interception INTEGER,
                        "escape" INTEGER,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO fact_turn VALUES ('sess-a', 'aidash-metrics', '[\"aidash-metrics\"]', '[\"Read\", \"Bash\"]', 4000, 500, 12000, ?)",
                    (now_iso,),
                )
                conn.executemany(
                    "INSERT INTO reference_hits VALUES ('copilot_cli', ?, ?, 'aidash-metrics', 'skills/aidash-metrics/references/aidata-l1-l5-lineage.md', 640, ?)",
                    [
                        ("sess-a", "t1", now_iso),
                        ("sess-b", "t2", now_iso),
                    ],
                )
                conn.executemany(
                    "INSERT INTO script_call VALUES ('copilot_cli', ?, ?, 'aidash-metrics', 'skills/aidash-metrics/scripts/inspect_aidata_pipeline.py', ?, ?, ?)",
                    [
                        ("sess-a", "c1", 0, 120.0, now_iso),
                        ("sess-a", "c2", 0, 240.0, now_iso),
                        ("sess-b", "c3", 1, 980.0, now_iso),
                    ],
                )
                conn.execute(
                    "INSERT INTO fact_gtt_task_run VALUES ('g1', 'T1', 'code_reviewer', '[\"aidash-metrics\"]', 1, 'PASS', 'completed', ?)",
                    (now_iso,),
                )
                conn.executemany(
                    "INSERT INTO fact_gtt_event VALUES ('g1', 'EVAL_GATE', '[\"aidash-metrics\"]', '', ?, ?, ?, ?)",
                    [
                        ("EV-001", 1, 0, now_iso),
                        ("EV-001", 1, 0, now_iso),
                        ("DC-001", 0, 1, now_iso),
                    ],
                )
                conn.commit()

            report = ENGINE.compute_skill_roi(
                warehouse_db=wh,
                copilot_db=cp,
                skills_root=skills_root,
                dev_root=dev_root,
                magpie_usage=mp,
            )
            self.assertTrue(report["ok"])
            details_by_skill = {item["skill"]: item for item in report["skill_details"]}
            self.assertIn("aidash-metrics", details_by_skill)
            self.assertIn("aidash-content", details_by_skill)

            gm = details_by_skill["aidash-metrics"]
            self.assertEqual(gm["scope"], "global")
            self.assertEqual(gm["repo"], "user-skills")
            self.assertEqual(gm["skill_dir"], "~/Development/user-skills/skills/aidash-metrics")
            self.assertEqual(gm["skill_md_path"], "SKILL.md")
            self.assertGreater(gm["skill_md_lines"], 0)
            self.assertGreater(gm["frontmatter_tokens_est"], 0)
            self.assertGreaterEqual(gm["body_tokens_est"], gm["frontmatter_tokens_est"])
            self.assertGreaterEqual(gm["loads_30d"], 2)
            self.assertEqual(gm["status_label"], "active")
            self.assertGreater(gm["source_breakdown"]["claude"], 0)
            self.assertGreater(gm["source_breakdown"]["copilot"], 0)
            self.assertEqual(gm["kv_cache_hit_pct"], 75.0)

            refs_by_path = {r["rel_path"]: r for r in gm["references"]}
            self.assertEqual(refs_by_path["references/aidata-l1-l5-lineage.md"]["hits_30d"], 2)
            self.assertEqual(refs_by_path["references/aidata-l1-l5-lineage.md"]["sessions_30d"], 2)
            self.assertFalse(refs_by_path["references/aidata-l1-l5-lineage.md"]["is_unhit"])
            self.assertEqual(refs_by_path["references/unhit-drawer.md"]["hits_30d"], 0)
            self.assertTrue(refs_by_path["references/unhit-drawer.md"]["is_unhit"])

            scripts_by_path = {s["rel_path"]: s for s in gm["scripts"]}
            insp_sc = scripts_by_path["scripts/inspect_aidata_pipeline.py"]
            self.assertEqual(insp_sc["calls_30d"], 3)
            self.assertAlmostEqual(insp_sc["success_rate"], 0.6667, places=4)
            self.assertEqual(insp_sc["p95_ms"], 980.0)
            self.assertFalse(insp_sc["is_unpracticed"])
            unused_sc = scripts_by_path["scripts/unused_helper.sh"]
            self.assertEqual(unused_sc["calls_30d"], 0)
            self.assertIsNone(unused_sc["success_rate"])
            self.assertIsNone(unused_sc["p95_ms"])
            self.assertTrue(unused_sc["is_unpracticed"])

            cases_by_id = {c["id"]: c for c in gm["eval_cases"]}
            self.assertEqual(cases_by_id["EV-001"]["kind"], "cli")
            self.assertEqual(cases_by_id["EV-001"]["interceptions_30d"], 2)
            self.assertEqual(cases_by_id["EV-001"]["escapes_30d"], 0)
            self.assertEqual(cases_by_id["EV-002"]["kind"], "contract")
            self.assertEqual(cases_by_id["DC-001"]["kind"], "regex")
            self.assertEqual(cases_by_id["DC-001"]["escapes_30d"], 1)

            rb = details_by_skill["aidash-content"]
            self.assertEqual(rb["scope"], "repo_bound")
            self.assertEqual(rb["repo"], "AIDash")
            self.assertEqual(rb["skill_dir"], "~/Development/AIDash/.claude/skills/aidash-content")
            self.assertEqual(rb["status_label"], "zombie_30d")

            # Verify _usage_records timestamp key "t" works in compute_agent_efficiency M3/M4
            eff = ENGINE.compute_agent_efficiency(warehouse_db=wh, magpie_usage=mp, copilot_db=cp)
            self.assertEqual(eff["metrics"]["M3_flow_and_blockers"]["sampled_requests"], 1)
            self.assertEqual(eff["metrics"]["M4_cache_efficiency"]["overall_cache_hit_rate"], 0.8)

            # Verify zero macOS user home path leaks in serialized report
            serialized = json.dumps(report, ensure_ascii=False)
            self.assertNotIn("/" + "Users/", serialized)
            self.assertTrue(str(report.get("generated_at") or "").endswith("Z"))

    def test_skill_details_doc_preview_redaction_and_icloud_mirror(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills_root = root / "skills"
            dev_root = root / "dev"
            icloud_sync = root / "AIDashSync"
            dev_root.mkdir(parents=True)

            mac_secret = "/" + "Users/secretmac/Development/private-repo/config.json"
            linux_secret = "/" + "home/secretlinux/.config/secret.yaml"

            sk = skills_root / "sync-probe-skill"
            (sk / "references" / "nested").mkdir(parents=True)
            (sk / "SKILL.md").write_text(
                f"---\nname: sync-probe-skill\ndescription: Probe skill.\n---\n# Sync Probe\nPath A: {mac_secret}\nPath B: {linux_secret}\n"
                + ("X" * 35000),
                encoding="utf-8",
            )
            (sk / "references" / "guide.md").write_text(
                f"# Guide\nInspect {mac_secret} and {linux_secret}\n" + ("Y" * 18000),
                encoding="utf-8",
            )
            (sk / "references" / "nested" / "policy.yaml").write_text(
                f"owner_home: {mac_secret}\nlinux_home: {linux_secret}\n",
                encoding="utf-8",
            )
            (sk / "references" / "binary.bin").write_bytes(b"\x00\x01\x02\x03")

            # Without explicit icloud_sync_dir or env var under unittest, host iCloud must not be touched
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AIDASH_ICLOUD_SYNC_DIR", None)
                hermetic_res = ENGINE.mirror_skills_to_icloud([])
                self.assertFalse(hermetic_res["mirrored"])

            report = ENGINE.compute_skill_roi(
                warehouse_db=root / "missing-wh.db",
                copilot_db=root / "missing-cp.db",
                skills_root=skills_root,
                dev_root=dev_root,
                magpie_usage=root / "missing-mp.jsonl",
                dsh_sessions=root / "missing-dsh",
                icloud_sync_dir=icloud_sync,
            )
            self.assertTrue(report["ok"])
            self.assertIn("generated_at", report)
            self.assertTrue(str(report["generated_at"]).endswith("Z"))

            details_by_skill = {item["skill"]: item for item in report["skill_details"]}
            detail = details_by_skill["sync-probe-skill"]
            self.assertIn("doc_preview", detail)
            self.assertEqual(len(detail["doc_preview"]), 32768)
            self.assertNotIn("/" + "Users/", detail["doc_preview"])
            self.assertNotIn("/" + "home/", detail["doc_preview"])
            self.assertIn("~/Development/private-repo/config.json", detail["doc_preview"])
            self.assertIn("~/.config/secret.yaml", detail["doc_preview"])

            refs_by_path = {r["rel_path"]: r for r in detail["references"]}
            self.assertEqual(len(refs_by_path["references/guide.md"]["doc_preview"]), 16384)
            self.assertNotIn("/" + "Users/", refs_by_path["references/guide.md"]["doc_preview"])
            self.assertNotIn("/" + "home/", refs_by_path["references/guide.md"]["doc_preview"])
            self.assertIn("~/.config/secret.yaml", refs_by_path["references/nested/policy.yaml"]["doc_preview"])
            self.assertNotIn("doc_preview", refs_by_path["references/binary.bin"])

            # Verify mirror_skills_to_icloud wrote SKILL.md and text references atomically
            mirrored_skill_md = icloud_sync / "skills-mirror" / "sync-probe-skill" / "SKILL.md"
            mirrored_guide = icloud_sync / "skills-mirror" / "sync-probe-skill" / "references" / "guide.md"
            mirrored_yaml = icloud_sync / "skills-mirror" / "sync-probe-skill" / "references" / "nested" / "policy.yaml"
            mirrored_bin = icloud_sync / "skills-mirror" / "sync-probe-skill" / "references" / "binary.bin"

            self.assertTrue(mirrored_skill_md.is_file())
            self.assertTrue(mirrored_guide.is_file())
            self.assertTrue(mirrored_yaml.is_file())
            self.assertFalse(mirrored_bin.exists())
            self.assertEqual(mirrored_skill_md.read_text(encoding="utf-8"), detail["doc_preview"])
            self.assertEqual(mirrored_guide.read_text(encoding="utf-8"), refs_by_path["references/guide.md"]["doc_preview"])
            self.assertNotIn("/" + "Users/", mirrored_yaml.read_text(encoding="utf-8"))

    def test_five_skill_roi_fixes_non_null_metrics_bundle_sizes_script_filtering_ghosts_and_eval_titles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            aidata_root = root / "aidata"
            l2_clean = aidata_root / "L2_normalize" / "clean"
            l3_merge = aidata_root / "L3_merge"
            l2_clean.mkdir(parents=True)
            l3_merge.mkdir(parents=True)
            wh = l3_merge / "warehouse.db"
            cp = root / "session-store.db"
            skills_root = root / "skills"
            dev_root = root / "dev"
            dev_root.mkdir(parents=True)

            # 1. Skill A: primary orchestrator skill with scripts, __pycache__, __init__.py, test_*.py, scripts/data/, and eval cases
            sk_lead = skills_root / "team-lead"
            (sk_lead / "scripts" / "__pycache__").mkdir(parents=True)
            (sk_lead / "scripts" / "data").mkdir(parents=True)
            (sk_lead / "references").mkdir(parents=True)
            (sk_lead / "SKILL.md").write_text("---\nname: team-lead\n---\n# Team Lead\nCore contract.\n", encoding="utf-8")
            (sk_lead / "references" / "ledger.md").write_text("# Ledger\nR8 state machine.\n", encoding="utf-8")
            (sk_lead / "references" / "unhit-sop.md").write_text("# Unhit SOP\nUnused drawer.\n", encoding="utf-8")
            (sk_lead / "scripts" / "goal-queue.py").write_text("#!/usr/bin/env python3\nprint('queue')\n", encoding="utf-8")
            (sk_lead / "scripts" / "feedback_guard.py").write_text("#!/usr/bin/env python3\nprint('guard')\n", encoding="utf-8")
            # Noise artifacts that MUST be filtered out of inventory & observed script calls
            (sk_lead / "scripts" / "__init__.py").write_text("", encoding="utf-8")
            (sk_lead / "scripts" / "test_goal_queue.py").write_text("def test_noop(): pass\n", encoding="utf-8")
            (sk_lead / "scripts" / "__pycache__" / "goal-queue.cpython-314.pyc").write_bytes(b"\x00\x01\x02")
            (sk_lead / "scripts" / "data" / "seed_helper.py").write_text("SEED = 1\n", encoding="utf-8")
            (sk_lead / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v2",
                        "skill": "team-lead",
                        "active_cases": [
                            {
                                "id": "EV-001",
                                # Missing "title" field — uses "description" instead; must NOT degrade to "EV-001"
                                "description": "Pre-review guard rejects out-of-bounds worktree edits",
                                "cmd": "python3 scripts/feedback_guard.py --help",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # 2. Skill B: symlink-sharing skill (m2-dispatcher/scripts/goal-queue.py -> ../../team-lead/scripts/goal-queue.py)
            sk_m2 = skills_root / "m2-dispatcher"
            (sk_m2 / "scripts").mkdir(parents=True)
            (sk_m2 / "references").mkdir(parents=True)
            (sk_m2 / "SKILL.md").write_text("---\nname: m2-dispatcher\n---\n# M2 Dispatcher\n", encoding="utf-8")
            (sk_m2 / "scripts" / "goal-queue.py").symlink_to(sk_lead / "scripts" / "goal-queue.py")
            (sk_m2 / "references" / "eval-cases.json").write_text(
                json.dumps(
                    {
                        "schema": "skill-eval-cases/v2",
                        "skill": "m2-dispatcher",
                        "active_cases": [
                            {
                                "id": "EV-013",
                                "title": "Subtractive Mandate Gate: Concrete Obsolete Test Manifest",
                                "file": "SKILL.md",
                                "must_contain": ["M2 Dispatcher"],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            # 3. Skill C: L2-only interactive skill (no scripts, no GTT reviewer row, no explicit billing row)
            sk_digest = skills_root / "knowledge-digest"
            (sk_digest / "references").mkdir(parents=True)
            (sk_digest / "SKILL.md").write_text("---\nname: knowledge-digest\n---\n# Knowledge Digest\n", encoding="utf-8")
            (sk_digest / "references" / "card-template.md").write_text("# Template\n", encoding="utf-8")

            now_dt = datetime.now(timezone.utc)
            now_iso = now_dt.isoformat()
            ten_days_ago_iso = (now_dt - ENGINE.timedelta(days=10)).isoformat()
            today_str = ENGINE._cst_today_str()

            # L2 channel DB with activity for knowledge-digest
            with contextlib.closing(sqlite3.connect(l2_clean / "codex_prompts.db")) as conn:
                conn.execute("CREATE TABLE skill_use (skill TEXT, day TEXT)")
                conn.executemany(
                    "INSERT INTO skill_use VALUES (?, ?)",
                    [("knowledge-digest", today_str), ("knowledge-digest", today_str)],
                )
                conn.commit()

            # Copilot session-store.db with turns (no input_tokens column) + assistant_usage_events + ghost skill mention
            with contextlib.closing(sqlite3.connect(cp)) as conn:
                conn.execute("CREATE TABLE session_files (session_id TEXT, file_path TEXT, tool_name TEXT, first_seen_at TEXT)")
                conn.execute("CREATE TABLE turns (session_id TEXT, turn_index INTEGER, user_message TEXT, assistant_response TEXT, timestamp TEXT)")
                conn.execute(
                    """
                    CREATE TABLE assistant_usage_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT,
                        input_tokens INTEGER,
                        output_tokens INTEGER,
                        cache_read_tokens INTEGER,
                        created_at TEXT
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO turns VALUES ('cp-sess-1', 0, 'Run /team-lead and python3 goal-queue.py next-wave', 'Running feedback_guard.py now', ?)",
                    (now_iso,),
                )
                conn.execute(
                    "INSERT INTO turns VALUES ('cp-sess-ghost', 0, 'Invoke <skill-context name=\"legacy-deleted-ghost\">', 'ok', ?)",
                    (now_iso,),
                )
                conn.execute(
                    "INSERT INTO assistant_usage_events (session_id, input_tokens, output_tokens, cache_read_tokens, created_at) VALUES ('cp-sess-1', 6000, 800, 18000, ?)",
                    (now_iso,),
                )
                conn.commit()

            # Warehouse DB: 10-day-old GTT task where writer had m2-dispatcher in skills_used and reviewer had empty skills_used,
            # plus noisy script_call paths (__pycache__, __init__.py, scripts/data/) and cross-skill EV-013 + unknown EV-099 events
            with contextlib.closing(sqlite3.connect(wh)) as conn:
                conn.execute(
                    """
                    CREATE TABLE fact_turn (
                        session_id TEXT,
                        attribution_skill TEXT,
                        skill_names TEXT,
                        tool_calls TEXT,
                        input_tokens INTEGER,
                        output_tokens INTEGER,
                        cache_read INTEGER,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE reference_hits (
                        source TEXT,
                        session_id TEXT,
                        turn_uuid TEXT,
                        skill TEXT,
                        reference_path TEXT,
                        byte_len INTEGER,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE script_call (
                        source TEXT,
                        session_id TEXT,
                        turn_uuid TEXT,
                        skill TEXT,
                        script_path TEXT,
                        exit_code INTEGER,
                        duration_ms REAL,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_task_run (
                        goal_id TEXT,
                        task_id TEXT,
                        role_name TEXT,
                        skills_used TEXT,
                        round_no INTEGER,
                        v5_verdict TEXT,
                        status TEXT,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE fact_gtt_event (
                        goal_id TEXT,
                        evt_type TEXT,
                        skills_used TEXT,
                        note_preview TEXT,
                        eval_case TEXT,
                        interception INTEGER,
                        "escape" INTEGER,
                        ts TEXT
                    )
                    """
                )
                conn.execute(
                    "INSERT INTO reference_hits VALUES ('copilot_cli', 'cp-sess-1', 't0', 'team-lead', 'skills/team-lead/references/ledger.md', 256, ?)",
                    (now_iso,),
                )
                conn.executemany(
                    "INSERT INTO script_call VALUES ('copilot_cli', 'cp-sess-1', ?, 'team-lead', ?, 0, 95.0, ?)",
                    [
                        ("sc1", "skills/team-lead/scripts/__pycache__", now_iso),
                        ("sc2", "skills/team-lead/scripts/__init__.py", now_iso),
                        ("sc3", "skills/team-lead/scripts/data/seed_helper.py", now_iso),
                        ("sc4", "skills/team-lead/scripts/test_goal_queue.py", now_iso),
                    ],
                )
                conn.executemany(
                    "INSERT INTO fact_gtt_task_run VALUES ('goal-10d', 'T1', ?, ?, 1, ?, 'completed', ?)",
                    [
                        ("writer", '["m2-dispatcher"]', "", ten_days_ago_iso),
                        ("code_reviewer", "[]", "PASS", ten_days_ago_iso),
                    ],
                )
                conn.executemany(
                    "INSERT INTO fact_gtt_event VALUES ('goal-10d', 'EVAL_GATE', '[\"team-lead\"]', '', ?, 1, 0, ?)",
                    [
                        ("EV-013", now_iso),
                        ("EV-099", now_iso),
                    ],
                )
                conn.commit()

            report = ENGINE.compute_skill_roi(
                warehouse_db=wh,
                copilot_db=cp,
                skills_root=skills_root,
                dev_root=dev_root,
                magpie_usage=root / "missing-usage.jsonl",
            )
            self.assertTrue(report["ok"])
            details = {d["skill"]: d for d in report["skill_details"]}

            # Fix 4: Managed physical skills have is_ghost=False; historical deleted skill has is_ghost=True & status_label='ghost', sorted last
            self.assertFalse(details["team-lead"]["is_ghost"])
            self.assertFalse(details["m2-dispatcher"]["is_ghost"])
            self.assertFalse(details["knowledge-digest"]["is_ghost"])
            self.assertTrue(details["legacy-deleted-ghost"]["is_ghost"])
            self.assertEqual(details["legacy-deleted-ghost"]["status_label"], "ghost")
            self.assertEqual(report["skill_details"][-1]["skill"], "legacy-deleted-ghost")

            # Fix 1: Every active skill (loads_30d > 0) has non-null roi_score, r1_pass_rate, avg_context_tokens, unpracticed_rate
            for active_sk in ("team-lead", "m2-dispatcher", "knowledge-digest", "legacy-deleted-ghost"):
                d = details[active_sk]
                self.assertGreater(d["loads_30d"], 0, active_sk)
                self.assertIsNotNone(d["roi_score"], active_sk)
                self.assertIsNotNone(d["r1_pass_rate"], active_sk)
                self.assertIsNotNone(d["avg_context_tokens"], active_sk)
                self.assertGreater(d["avg_context_tokens"], 0, active_sk)
                self.assertIsNotNone(d["unpracticed_rate"], active_sk)

            # Copilot assistant_usage_events populated team-lead tokens & kv_cache_hit_pct
            self.assertEqual(details["team-lead"]["avg_context_tokens"], 24800)
            self.assertEqual(details["team-lead"]["kv_cache_hit_pct"], 75.0)
            # 10-day-old (goal_id, task_id) writer->reviewer skill propagation credited m2-dispatcher R1 pass
            self.assertEqual(details["m2-dispatcher"]["r1_pass_rate"], 1.0)

            # Fix 2: Static bundle metrics & unhit reference ratios (3 refs: ledger.md [hit], unhit-sop.md [unhit], eval-cases.json [unhit])
            tl = details["team-lead"]
            self.assertGreater(tl["bundle_kb"], 0.0)
            self.assertGreater(tl["refs_kb"], 0.0)
            self.assertGreater(tl["refs_tokens_est"], 0)
            self.assertEqual(tl["unhit_refs_count"], 2)
            self.assertEqual(tl["unhit_refs_ratio"], round(2 / 3, 4))
            self.assertEqual(details["knowledge-digest"]["unpracticed_rate"], 0.0)

            # Fix 3: Strict script filtering (__pycache__, __init__.py, test_*, scripts/data/* excluded) + basename/symlink attribution
            tl_scripts = {s["rel_path"]: s for s in tl["scripts"]}
            self.assertEqual(set(tl_scripts.keys()), {"scripts/feedback_guard.py", "scripts/goal-queue.py"})
            self.assertGreaterEqual(tl_scripts["scripts/goal-queue.py"]["calls_30d"], 1)
            self.assertGreaterEqual(tl_scripts["scripts/feedback_guard.py"]["calls_30d"], 1)
            m2_scripts = {s["rel_path"]: s for s in details["m2-dispatcher"]["scripts"]}
            self.assertIn("scripts/goal-queue.py", m2_scripts)
            # Symlinked goal-queue.py also receives attribution from the shared realpath call
            self.assertGreaterEqual(m2_scripts["scripts/goal-queue.py"]["calls_30d"], 1)

            # Fix 5: Human-readable eval_cases titles (never cid == title) + gate script interception attribution
            tl_cases = {c["id"]: c for c in tl["eval_cases"]}
            self.assertEqual(tl_cases["EV-001"]["title"], "Pre-review guard rejects out-of-bounds worktree edits")
            self.assertGreaterEqual(tl_cases["EV-001"]["interceptions_30d"], 1)
            # Cross-skill EV-013 resolved from m2-dispatcher's global_eval_catalog
            self.assertEqual(tl_cases["EV-013"]["title"], "Subtractive Mandate Gate: Concrete Obsolete Test Manifest")
            # Unknown EV-099 synthesized human-readable fallback title != 'EV-099'
            self.assertNotEqual(tl_cases["EV-099"]["title"], "EV-099")
            self.assertIn("EV-099 —", tl_cases["EV-099"]["title"])
            for sk_item in report["skill_details"]:
                for ev in sk_item["eval_cases"]:
                    self.assertNotEqual(ev["title"], ev["id"])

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
