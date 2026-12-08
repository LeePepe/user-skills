#!/usr/bin/env python3
"""Unit tests for Cindy 灵感猎手 visual effect/icon/font repo radar (`effect_repo_radar.py`)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RADAR_SCRIPT = ROOT / "skills" / "save-tool" / "scripts" / "effect_repo_radar.py"


def _load_radar_module():
    scripts_dir = str(RADAR_SCRIPT.parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    spec = importlib.util.spec_from_file_location("test_effect_repo_radar_mod", RADAR_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["test_effect_repo_radar_mod"] = module
    spec.loader.exec_module(module)
    return module


RADAR = _load_radar_module()


def _init_mock_cindy_db(db_path: Path) -> None:
    """Create a faithful CindyGlobal SQLite schema including FTS5 triggers on `messages`."""
    conn = sqlite3.connect(str(db_path))
    with conn:
        conn.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY NOT NULL,
                title TEXT DEFAULT 'New CCS' NOT NULL,
                working_dir TEXT,
                model TEXT DEFAULT 'claude-sonnet-4-6' NOT NULL,
                effort TEXT DEFAULT 'high' NOT NULL,
                permission_mode TEXT DEFAULT 'ask' NOT NULL,
                status TEXT DEFAULT 'active' NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                agent_kind TEXT DEFAULT 'cc' NOT NULL,
                source TEXT DEFAULT 'desktop' NOT NULL,
                workspace_kind TEXT DEFAULT 'project' NOT NULL,
                provider_id TEXT,
                last_activity_at INTEGER
            );
            CREATE TABLE bot_profiles (
                id TEXT PRIMARY KEY NOT NULL,
                display_name TEXT NOT NULL,
                description TEXT DEFAULT '' NOT NULL,
                avatar TEXT DEFAULT '🤖' NOT NULL,
                avatar_color TEXT DEFAULT 'violet' NOT NULL,
                status TEXT DEFAULT 'active' NOT NULL,
                current_version INTEGER DEFAULT 1 NOT NULL,
                canonical_session_id TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE bot_profile_versions (
                id TEXT PRIMARY KEY NOT NULL,
                bot_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                identity_source TEXT DEFAULT '' NOT NULL,
                capabilities_json TEXT DEFAULT '{}' NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE bot_session_links (
                id TEXT PRIMARY KEY NOT NULL,
                bot_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                profile_version INTEGER DEFAULT 1 NOT NULL,
                role TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE schedules (
                id TEXT PRIMARY KEY NOT NULL,
                name TEXT NOT NULL,
                prompt TEXT NOT NULL,
                kind TEXT DEFAULT 'cron' NOT NULL,
                cron_expr TEXT NOT NULL,
                timezone TEXT NOT NULL,
                recurring INTEGER DEFAULT 1 NOT NULL,
                agent_kind TEXT NOT NULL,
                model TEXT,
                effort TEXT,
                working_dir TEXT,
                use_worktree INTEGER DEFAULT 0 NOT NULL,
                target_session_id TEXT,
                notify_desktop INTEGER DEFAULT 1 NOT NULL,
                notify_feishu INTEGER DEFAULT 0 NOT NULL,
                status TEXT DEFAULT 'active' NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                next_fire_at INTEGER,
                workspace_kind TEXT DEFAULT 'project' NOT NULL,
                silent_when_idle INTEGER DEFAULT 0 NOT NULL,
                provider_id TEXT,
                execution_mode TEXT DEFAULT 'agent' NOT NULL,
                script_config TEXT
            );
            CREATE TABLE messages (
                id TEXT PRIMARY KEY NOT NULL,
                client_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                tool_use_id TEXT,
                created_at INTEGER NOT NULL,
                agent_meta TEXT,
                rewind_at INTEGER,
                agent_kind TEXT,
                UNIQUE(session_id, client_id)
            );
            CREATE TABLE messages_fts_rows (
                fts_rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT UNIQUE NOT NULL
            );
            CREATE VIRTUAL TABLE messages_fts USING fts5(
                message_id UNINDEXED,
                session_id UNINDEXED,
                role UNINDEXED,
                content
            );
            CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages
            WHEN new.rewind_at IS NULL AND new.role IN ('user', 'assistant')
            BEGIN
                INSERT OR IGNORE INTO messages_fts_rows(message_id) VALUES (new.id);
                INSERT OR REPLACE INTO messages_fts(rowid, message_id, session_id, role, content)
                    SELECT fts_rowid, new.id, new.session_id, new.role, new.content
                    FROM messages_fts_rows WHERE message_id = new.id;
            END;
            CREATE TRIGGER messages_fts_update AFTER UPDATE OF id, session_id, role, content, rewind_at ON messages
            BEGIN
                DELETE FROM messages_fts WHERE rowid = (
                    SELECT fts_rowid FROM messages_fts_rows WHERE message_id = old.id
                );
                INSERT OR IGNORE INTO messages_fts_rows(message_id) VALUES (new.id);
                INSERT OR REPLACE INTO messages_fts(rowid, message_id, session_id, role, content)
                    SELECT fts_rowid, new.id, new.session_id, new.role, new.content
                    FROM messages_fts_rows WHERE message_id = new.id;
            END;
            """
        )
    conn.close()


class EffectRepoRadarTests(unittest.TestCase):
    def test_visual_media_gate_accepts_gif_video_and_screenshot_demo_and_rejects_badges(self) -> None:
        gif_res = RADAR.verify_visual_media_gate(
            {"full_name": "acme/metal-glow", "default_branch": "main"},
            "![CI](https://img.shields.io/badge/build-passing-brightgreen)\n![Demo](./media/glow.gif)\n",
            check_http=True,
            probe_fn=lambda u: (True, "image/gif"),
        )
        self.assertTrue(gif_res["passed"])
        self.assertEqual(gif_res["primary_kind"], "gif")
        self.assertEqual(
            gif_res["primary_media_url"],
            "https://raw.githubusercontent.com/acme/metal-glow/main/media/glow.gif",
        )

        vid_res = RADAR.verify_visual_media_gate(
            {"full_name": "acme/fluid-sheet", "default_branch": "main"},
            "Watch demo:\nhttps://github.com/user-attachments/assets/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n",
            check_http=True,
            probe_fn=lambda u: (True, "video/mp4"),
        )
        self.assertTrue(vid_res["passed"])
        self.assertEqual(vid_res["primary_kind"], "video")
        self.assertIn("user-attachments/assets/", vid_res["video_url"])

        shot_res = RADAR.verify_visual_media_gate(
            {
                "full_name": "acme/shader-cards",
                "default_branch": "develop",
                "homepage": "https://shader-cards.vercel.app",
            },
            "<img src=\"docs/card-hero.png\" alt=\"Interactive Shader Card\" />",
            check_http=True,
            probe_fn=lambda u: (True, "image/png" if u.endswith(".png") else "text/html"),
        )
        self.assertTrue(shot_res["passed"])
        self.assertEqual(shot_res["primary_kind"], "screenshot")
        self.assertEqual(shot_res["live_demo_url"], "https://shader-cards.vercel.app")
        self.assertEqual(
            shot_res["embed_image_url"],
            "https://raw.githubusercontent.com/acme/shader-cards/develop/docs/card-hero.png",
        )

        badge_only = RADAR.verify_visual_media_gate(
            {"full_name": "acme/cli-only", "default_branch": "main", "homepage": "https://npmjs.com/package/cli-only"},
            "![Badge](https://img.shields.io/npm/v/cli-only)\n![Stars](https://api.star-history.com/svg?repos=acme/cli-only)\n",
            check_http=False,
        )
        self.assertFalse(badge_only["passed"])

        dead_link = RADAR.verify_visual_media_gate(
            {"full_name": "acme/broken-gif", "default_branch": "main"},
            "![Broken](./missing-demo.gif)",
            check_http=True,
            probe_fn=lambda _u: (False, ""),
        )
        self.assertFalse(dead_link["passed"])

        wechat_qr = RADAR.verify_visual_media_gate(
            {"full_name": "acme/qr-spam", "default_branch": "main"},
            "![Follow WeChat](./assets/wechat-qr.jpg)\n![Banner](./assets/banner.png)\n",
            check_http=True,
            probe_fn=lambda _u: (True, "image/jpeg"),
        )
        self.assertFalse(wechat_qr["passed"])
        self.assertEqual(wechat_qr["reason"], "no_verified_visual_media")

    def test_seen_repos_deduplication_and_trial_boundary_isolation(self) -> None:
        candidates = [
            {
                "full_name": f"studio/effect-repo-{idx}",
                "stargazers_count": 10 + idx,
                "language": "Swift" if idx % 3 == 0 else "TypeScript",
                "bucket_id": ("apple_native_motion", "web_3d_micro_interactions", "icon_font_libraries")[idx % 3],
                "readme": f"![Demo](./preview-{idx}.gif)",
            }
            for idx in range(1, 8)
        ]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            jobs_root = base / "jobs"
            personal_tools = base / "Personal" / "tools"
            personal_tools.mkdir(parents=True)
            fixtures_file = base / "fixtures.json"
            fixtures_file.write_text(json.dumps({"candidates": candidates}), encoding="utf-8")

            day1 = RADAR.run_effect_radar(
                date_arg="2026-12-03",
                count=3,
                jobs_root=jobs_root,
                fixtures_json=fixtures_file,
            )
            self.assertTrue(day1["ok"])
            self.assertEqual(day1["delivered_count"], 3)
            day1_slugs = {r["full_name"] for r in day1["repos"]}

            day2 = RADAR.run_effect_radar(
                date_arg="2026-12-04",
                count=3,
                jobs_root=jobs_root,
                fixtures_json=fixtures_file,
            )
            self.assertTrue(day2["ok"])
            self.assertEqual(day2["delivered_count"], 3)
            day2_slugs = {r["full_name"] for r in day2["repos"]}
            self.assertEqual(day1_slugs & day2_slugs, set(), "seen_repos must prevent cross-day duplicates")

            self.assertFalse((jobs_root / "daily-brief").exists(), "must never touch daily-brief (每日秘书)")
            self.assertEqual(list(personal_tools.iterdir()), [], "must never auto-write daily repos into Personal/tools")

            state = json.loads((jobs_root / "effect-radar" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(state["seen_repos"]), 6)
            self.assertEqual(state["schedule_id"], "effect-radar-0530")

    def test_cindy_buddy_provisioning_schedule_and_idempotent_fts_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cindy_root = base / "CindyGlobal"
            cindy_root.mkdir(parents=True)
            db_path = cindy_root / "cindy-cmw4dj3eb0owg2301hobqk176.db"
            _init_mock_cindy_db(db_path)

            jobs_root = base / "AIDash" / "jobs"
            fixtures = ROOT / "skills" / "save-tool" / "scripts" / "data" / "eval-fixtures.json"

            for run_idx in range(2):
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(RADAR_SCRIPT),
                        "--date",
                        "2026-12-03",
                        "--count",
                        "3",
                        "--publish-cindy-buddy",
                        "--cindy-root",
                        str(cindy_root),
                        "--jobs-root",
                        str(jobs_root),
                        "--fixtures-json",
                        str(fixtures),
                        "--force",
                        "--json",
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, f"run {run_idx} failed: {proc.stderr}")
                self.assertLessEqual(len(proc.stdout.encode("utf-8")), 12_000)
                out = json.loads(proc.stdout)
                self.assertTrue(out["ok"])
                self.assertTrue(out["cindy_delivered"])
                self.assertEqual(out["bot_id"], "bot_1796280000000_effectradar")
                self.assertEqual(out["canonical_session_id"], "79a1e3c4-0530-4c9a-8d77-202612030530")
                self.assertEqual(out["schedule_id"], "effect-radar-0530")

            bot_dir = cindy_root / "owners" / "43b21122600ef1840a9f" / "bots" / "bot_1796280000000_effectradar"
            self.assertTrue((bot_dir / "config.json").is_file())
            self.assertTrue((bot_dir / "SOUL.md").is_file())
            wrapper = bot_dir / "workspace" / ".cindy" / "effect-radar-script.py"
            self.assertTrue(wrapper.is_file())
            self.assertTrue(wrapper.stat().st_mode & 0o111)

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                bot_row = dict(conn.execute("SELECT * FROM bot_profiles WHERE id = 'bot_1796280000000_effectradar'").fetchone())
                self.assertEqual(bot_row["display_name"], "灵感猎手")
                self.assertEqual(bot_row["avatar"], "✨")
                self.assertEqual(bot_row["canonical_session_id"], "79a1e3c4-0530-4c9a-8d77-202612030530")

                sched_row = dict(conn.execute("SELECT * FROM schedules WHERE id = 'effect-radar-0530'").fetchone())
                self.assertEqual(sched_row["cron_expr"], "30 5 * * *")
                self.assertEqual(sched_row["timezone"], "Asia/Shanghai")
                self.assertEqual(sched_row["notify_desktop"], 0)
                self.assertEqual(sched_row["execution_mode"], "script")
                self.assertEqual(sched_row["target_session_id"], "79a1e3c4-0530-4c9a-8d77-202612030530")
                self.assertEqual(sched_row["status"], "active")

                msgs = conn.execute(
                    "SELECT id, role, content FROM messages WHERE session_id = '79a1e3c4-0530-4c9a-8d77-202612030530' ORDER BY created_at"
                ).fetchall()
                self.assertEqual(len(msgs), 2, "UPDATE-before-INSERT must stay idempotent without duplicate rows")
                self.assertEqual(msgs[0]["id"], "eradar_u_20261203")
                self.assertEqual(msgs[1]["id"], "eradar_a_20261203")
                self.assertIn("✨ 灵感猎手 · 每日视觉动效与图标字体雷达 (2026-12-03)", msgs[1]["content"])

                fts_hits = conn.execute("SELECT count(*) AS n FROM messages_fts WHERE messages_fts MATCH '灵感猎手'").fetchone()
                self.assertGreaterEqual(fts_hits["n"], 1)
            finally:
                conn.close()

    def test_daily_learning_confluence_merges_topics_and_vault_cards_and_stays_silent_on_no_new_topic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            jobs_root = base / "jobs"
            dev_root = base / "dev"
            personal_tools = dev_root / "Personal" / "tools"
            personal_tools.mkdir(parents=True)
            fixtures = ROOT / "skills" / "save-tool" / "scripts" / "data" / "eval-fixtures.json"

            # 1) status == "no_new_topic" -> Zero-Filler Silence (no learning section in markdown)
            learn_dir = jobs_root / "daily-learning"
            learn_dir.mkdir(parents=True, exist_ok=True)
            (learn_dir / "state.json").write_text(
                json.dumps(
                    {
                        "lastRunAt": "2026-12-03T04:15:00+08:00",
                        "overviewMd": "# Daily Learning\n" + json.dumps({"ok": True, "status": "no_new_topic", "topics": []}),
                    }
                ),
                encoding="utf-8",
            )
            res_silent = RADAR.run_effect_radar(
                date_arg="2026-12-03",
                count=3,
                jobs_root=jobs_root,
                dev_root=dev_root,
                fixtures_json=fixtures,
                force=True,
            )
            self.assertTrue(res_silent["ok"])
            self.assertEqual(res_silent["learning_count"], 0)
            self.assertEqual(res_silent["learning_items"], [])
            silent_md = (jobs_root / "effect-radar" / "latest-effect-radar.md").read_text(encoding="utf-8")
            self.assertNotIn("今日延伸学习精选", silent_md)
            self.assertNotIn("no_new_topic", silent_md)

            # 2) Selected topics + knowledge-vault card on target date -> merged (capped at <=3, deduplicated)
            concepts_dir = dev_root / "Personal" / "knowledge-vault" / "concepts"
            concepts_dir.mkdir(parents=True, exist_ok=True)
            (concepts_dir / "swiftui-mesh-gradient.md").write_text(
                "---\ntitle: SwiftUI MeshGradient 着色器插值原理\nupdated: 2026-12-03\nsource_url: https://developer.apple.com/documentation/swiftui/meshgradient\n---\n"
                "## ⚡ 一句话本质（TL;DR）\n> 通过双三次 Hermite 网格控制点实现 GPU 级平滑色彩流转\n",
                encoding="utf-8",
            )
            (learn_dir / "state.json").write_text(
                json.dumps(
                    {
                        "lastRunAt": "2026-12-03T04:15:00+08:00",
                        "overviewMd": "# Daily Learning\n"
                        + json.dumps(
                            {
                                "ok": True,
                                "status": "selected",
                                "topics": [
                                    {
                                        "title": "SwiftUI MeshGradient 着色器插值原理",
                                        "source_uri": "https://developer.apple.com/documentation/swiftui/meshgradient",
                                        "why_now": "Duplicate title should deduplicate",
                                    },
                                    {
                                        "title": "Three.js WebGPU Post-Processing 管线拆解",
                                        "source_uri": "https://threejs.org/docs/",
                                        "track": "Web & 3D",
                                        "why_now": "统一 Pass 节点组合降低多通道帧缓冲开销",
                                    },
                                ],
                            }
                        ),
                    }
                ),
                encoding="utf-8",
            )
            res_merged = RADAR.run_effect_radar(
                date_arg="2026-12-03",
                count=3,
                jobs_root=jobs_root,
                dev_root=dev_root,
                fixtures_json=fixtures,
                force=True,
            )
            self.assertTrue(res_merged["ok"])
            self.assertEqual(res_merged["learning_count"], 2)
            merged_md = (jobs_root / "effect-radar" / "latest-effect-radar.md").read_text(encoding="utf-8")
            self.assertIn("## 📚 今日延伸学习精选（04:15 Daily Learning 合流）", merged_md)
            self.assertIn("[SwiftUI MeshGradient 着色器插值原理](https://developer.apple.com/documentation/swiftui/meshgradient)", merged_md)
            self.assertIn("[Three.js WebGPU Post-Processing 管线拆解](https://threejs.org/docs/)", merged_md)
            self.assertFalse((jobs_root / "daily-brief").exists())
            self.assertEqual(list(personal_tools.iterdir()), [])

    def test_off_topic_game_client_rejected_in_offline_fixtures(self) -> None:
        fixtures = ROOT / "skills" / "save-tool" / "scripts" / "data" / "eval-fixtures.json"
        with tempfile.TemporaryDirectory() as tmp:
            result = RADAR.discover_daily_repos(
                RADAR.parse_target_date("2026-12-03"),
                count=3,
                jobs_root=Path(tmp) / "jobs",
                fixtures_json=fixtures,
                force=True,
            )
        slugs = {repo["full_name"] for repo in result["selected_repos"]}
        self.assertNotIn("stackotter/delta-client", slugs)
        self.assertIn("example-apple/swiftui-mesh-glass", slugs)

    def test_learning_render_imports_remain_backward_compatible_after_split(self) -> None:
        from effect_radar_core.discovery_and_render import (
            collect_daily_learning_items,
            render_digest_markdown,
            write_local_job_artifacts,
        )

        self.assertTrue(callable(collect_daily_learning_items))
        self.assertTrue(callable(render_digest_markdown))
        self.assertTrue(callable(write_local_job_artifacts))


if __name__ == "__main__":
    unittest.main()
